"""Visitor-safe result formatting and progress messages; no server or provider I/O."""
import re
from urllib.parse import urlsplit

from .retrieval import CLIP_ROUTE
from .sources import title_matches

STEPS = [
    (re.compile(r"^Asking (Shazam|AudD)"), "Checking the big music catalogues"),
    (re.compile(r"local index"), "Comparing with recordings we already know"),
    (re.compile(r"^Confirmed against a preview"), "Looking for a full-length link"),
    (re.compile(r"^Searching "), "Searching for versions of the song"),
    (re.compile(r"^Checking \d+ candidates"), "Checking candidate recordings"),
]

def _speed(rate: float, pitch: float) -> dict:
    if abs(rate - 1) < 0.015:
        return {"big": "Original speed", "note": "", "tip": ""}
    word = "Slowed down" if rate < 1 else "Sped up"
    how = "same pitch" if abs(pitch) < 0.3 else "pitch changed too"
    return {"big": f"{rate * 100:.1f}%", "note": f"{word}, {how}. Play the original at {rate:.2f}× to match your clip.", "tip": ""}


def _hint_links(hint: dict) -> list[dict]:
    """Format listening links from a recogniser hint, streaming platforms first."""
    streaming, fallback, seen = [], [], set()
    raw = list(hint.get("links") or [])
    if hint.get("url"):
        raw.append((hint.get("service") or "Shazam", hint["url"]))
    order = {"spotify": 0, "apple music": 1, "deezer": 2, "bandcamp": 3, "youtube": 4, "soundcloud": 5}
    for entry in raw:
        if isinstance(entry, dict):
            label = str(entry.get("label") or entry.get("platform") or "")
            url = str(entry.get("url") or "")
        elif isinstance(entry, (list, tuple)) and len(entry) >= 2:
            label, url = str(entry[0]), str(entry[1])
        else:
            continue
        if not url.startswith(("http://", "https://")):
            continue
        host = (urlsplit(url).hostname or "").lower()
        clean_label = re.sub(r"\s*\(search\)$", "", label).strip() or host
        key = clean_label.lower()
        if key in seen:
            continue
        seen.add(key)
        item = {"label": clean_label, "url": url, "search": "(search)" in label.lower() or "/search/" in url}
        if "shazam." in host or "audd." in host:
            fallback.append(item)
        else:
            streaming.append((order.get(key, 9), item))
    streaming.sort(key=lambda pair: pair[0])
    out = [item for _, item in streaming]
    return (out or fallback)[:6]


def related_evidence(result: dict, report: dict) -> bool:
    if result.get('decision') != 'related' or result.get('error'):
        return False
    if result.get('source') != 'bandcamp' or result.get('audio', 'full') != 'full':
        return True
    title = result.get('title', '')
    hints = report.get('shazam_hints') or []
    clues = [report.get('title')] + [h.get('title') for h in hints if isinstance(h, dict)]
    return any(title_matches(clue, title) for clue in clues) or (
        result.get('windows_on_one_line', 0) >= 3
        and result.get('coverage', 0) >= .65
        and result.get('holdout_similarity', 0) >= .40
        and result.get('detail_similarity', 0) >= .22
        and result.get('onset_similarity', 0) >= .40
        and result.get('timing_spread_s', float('inf')) <= .22
    )


def _hint_summary(hint, fast):
    return {
        'verdict': 'unconfirmed',
        'title': hint['title'],
        'artist': hint.get('artist') or '',
        'service': hint.get('service') or 'Recognition service',
        'links': _hint_links(hint),
        'fast_pass': fast,
        'message': (
            'Quick fingerprint match — not yet verified against the full audio. Listen to check, or run a verification check below for exact recording confirmation and playback speed.'
            if fast else
            'A recognition service suggested this track, but we could not confirm it against a full recording. Listen to check, or add a clue to search again.'
        ),
    }


def best_audio_result(report: dict) -> dict | None:
    order = {"exact": 2, "probable": 1}
    candidates = (r for r in report.get("results", []) if not r.get("error") and r.get("decision") in order)
    return max(candidates, key=lambda r: (order[r["decision"]],
               r["decision"] == "exact" and r.get("audio") == "full", r.get("similarity", 0)), default=None)


def _summarise(report: dict) -> dict:
    """Pick the best result from a songfinder JSON report and phrase it for the page."""
    hints = [h for h in (report.get('shazam_hints') or []) if isinstance(h, dict) and h.get('title')]
    fast = report.get('mode') == 'fast'
    if hints and fast and report.get('route') == CLIP_ROUTE:
        return _hint_summary(hints[0], fast)
    top = best_audio_result(report)
    if top is None:
        tunes = [r for r in report.get('results', []) if r.get('tune') and not r.get('error')]
        tunes.sort(key=lambda r: r['tune']['phrase_order_gain'], reverse=True)
        if tunes:
            top = tunes[0]
            return {'verdict':'tune', 'title':top['title'],
                    'reference_artist':top.get('artist',''), 'reference_url':top['url'],
                    'message':'The musical phrases resemble this song, but we could not confirm the same recording. Compare the reference below.'}
        if hints:
            return _hint_summary(hints[0], fast)
        if any(related_evidence(r, report) for r in report.get('results', [])):
            return {'verdict':'related','message':'We found a similar arrangement, but could not confirm the same recording. Add the performer or title to try again.'}
        limits = report.get('search_limits') or []
        issues = report.get('provider_issues') or []
        if fast and not issues and set(limits) <= {'fingerprint retrieval', 'fingerprint shortlist'}:
            return {'verdict': 'none'}
        if limits:
            return {'verdict':'unavailable','message':'We checked several recordings but reached the comparison limit without a match. Add a title or performer to focus the next search.'}
        if any(isinstance(issue,dict) and issue.get('kind') for issue in issues):
            return {'verdict':'unavailable','message':'Some music services were unavailable or at their request limit. We could not confirm a recording. Please retry later.'}
        return {"verdict": "none"}
    title, artist = top.get("title") or "Untitled", top.get("artist") or ""
    # Identity belongs to the audio-confirmed candidate. A recognizer can name
    # another performance of the same composition, so title agreement cannot
    # authorize replacing the winning artist or title.
    # The report's links are already ordered best first (Spotify first). One per
    # service, and never a recognition engine's own page.
    links, seen = [], set()
    for l in report.get("links", []):
        if not isinstance(l, dict) or not l.get("url"):
            continue
        platform = l.get("platform") or l.get("label", "")
        host = urlsplit(l["url"]).hostname or ""
        if platform == "recogniser" or "shazam." in host or "audd." in host or platform in seen:
            continue
        seen.add(platform)
        label = re.sub(r"\s*\(search\)$", "", l.get("label") or platform)
        links.append({"label": label, "url": l["url"], "search": l.get("how") == "search"})
    if not links:
        host = (urlsplit(top["url"]).hostname or "").removeprefix("www.")
        label = {"deezer.com": "Deezer", "youtube.com": "YouTube", "archive.org": "Internet Archive",
                 "soundcloud.com": "SoundCloud", "music.apple.com": "Apple Music",
                 "open.spotify.com": "Spotify"}.get(host, "Bandcamp" if host.endswith("bandcamp.com") else host)
        if "shazam." not in host:
            links.append({"label": label, "url": top["url"], "search": False})
    full = top.get("audio") == "full"
    off = max(top.get("reference_offset_s", 0.0), 0.0)
    return {"verdict": top["decision"], "title": title, "artist": artist, "album": top.get("album") or "",
            "links": links[:6], "preview_only": not full,
            "speed": _speed(top.get("rate", 1.0), top.get("clip_pitch_semitones", 0.0)),
            "starts_at": f"{int(off // 60)}:{int(off % 60):02d}" if full else "",
            "similarity": round(top.get("similarity", 0.0), 2)}
