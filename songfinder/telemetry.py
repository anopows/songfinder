"""Private clip metadata and fixed, aggregate-only counter names."""
from __future__ import annotations

import json
import math
import re
import subprocess
from pathlib import Path


SOURCE_MARKERS = (
    ('tiktok', ('v12044', 'v14044', 'v15044', 'v1c044', 'v09044', 'v24044',
                'tik', 'snaptik', 'ssstik')),
    ('screen_recording', ('screen', 'rpreplay')),
    ('instagram', ('insta', 'reel')),
    ('whatsapp', ('wa0', 'whatsapp')),
    ('camera_video', ('img_', 'vid_', 'video_', 'pxl_', 'mov_')),
)
AUDIO_EXTS = {'mp3', 'wav', 'm4a', 'ogg', 'aac', 'flac'}
EXTS = (AUDIO_EXTS - {'flac'}) | {'mp4', 'mov', 'webm'}
DURATION_BUCKETS = ('lt_6s', '6_15s', '15_30s', '30_60s', '60_180s', 'gt_180s')
AUDIO_FLAGS = ('bass_heavy', 'noisy_or_voice', 'quiet_or_silent', 'clipping')
PROVIDERS = {'shazam', 'audd', 'bandcamp', 'archive', 'deezer', 'itunes'}
SPEED_CLASSES = {'original', 'slowed', 'sped_up'}
COUNTED_STYLES = {'slowed_reverb', 'sped_up', 'remix_edit'}
RETRY_TRIGGERS = {'from_quick', 'from_miss'}
TITLE_STYLES = (
    ('slowed_reverb', r'\b(?:slowed|reverb|slow[\s-]+ver(?:sion)?)\b'),
    ('sped_up', r'\b(?:sped[\s_-]*up|speed[\s_-]*up|nightcore)\b'),
    ('remix_edit', r'\b(?:remix|edit|mash[\s-]*up)\b'),
    ('live_cover', r'\b(?:live|cover)\b'),
)
SR = 16_000
MAX_AUDIO_SECONDS = 60


def json_object(value):
    try:
        obj = json.loads(value)
    except (ValueError, TypeError):
        return {}
    return obj if isinstance(obj, dict) else {}


def infer_upload(filename):
    name = re.split(r'[/\\]', filename.lower())[-1]
    ext = Path(name).suffix.removeprefix('.')
    stem = Path(name).stem
    source = next((source for source, markers in SOURCE_MARKERS if any(m in stem for m in markers)),
                  'audio_file' if ext in AUDIO_EXTS else 'other')
    return source, ext if ext in EXTS else 'other'


def _number(value):
    return float(value) if type(value) in (float, int) and math.isfinite(value) else None


def duration_bucket(seconds):
    seconds = _number(seconds)
    if seconds is None or seconds <= 0:
        return None
    return DURATION_BUCKETS[sum(seconds >= limit for limit in (6, 15, 30, 60)) + (seconds > 180)]


def _probe_duration(path):
    try:
        result = subprocess.run(
            ['ffprobe', '-v', 'error', '-protocol_whitelist', 'file,pipe', '-f', 'mov',
             '-show_entries', 'format=duration', '-of', 'default=nw=1:nk=1', str(path)],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=3,
        )
        return float(result.stdout)
    except (ValueError, OSError, subprocess.SubprocessError):
        return None


def acoustic_stats(path):
    """Measure at most 60 seconds of a locally generated M4A."""
    if not path.is_file():
        return {}
    import numpy as np

    try:
        decoded = subprocess.run(
            ['ffmpeg', '-nostdin', '-v', 'error', '-protocol_whitelist', 'file,pipe',
             '-f', 'mov', '-threads', '1', '-i', str(path), '-map', '0:a:0', '-vn',
             '-ac', '1', '-ar', str(SR), '-t', str(MAX_AUDIO_SECONDS), '-f', 'f32le', 'pipe:1'],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=3,
        )
        y = np.frombuffer(decoded.stdout, dtype='<f4')[:SR * MAX_AUDIO_SECONDS]
    except (ValueError, OSError, subprocess.SubprocessError):
        return {}
    if not y.size or not np.all(np.isfinite(y)):
        return {}

    frame_size = SR // 10
    frame_size = min(frame_size, y.size)
    frames = y[:y.size // frame_size * frame_size].reshape(-1, frame_size)
    power = np.square(np.abs(np.fft.rfft(frames * np.hanning(frame_size), axis=1))).sum(axis=0)
    power[1:-1] *= 2  # Account for the negative frequencies of a real signal.
    if frame_size % 2 and power.size > 1:
        power[-1] *= 2
    hz = np.fft.rfftfreq(frame_size, 1 / SR)
    total = float(power.sum())
    low, mid, high = (
        float(power[band].sum()) * 100 / total if total else 0.0
        for band in (hz < 250, (hz >= 250) & (hz <= 2000), hz > 2000)
    )

    frame_rms = np.sqrt(np.mean(np.square(frames), axis=1))
    p10, p90 = np.percentile(20 * np.log10(np.maximum(frame_rms, 1e-5)), [10, 90])
    dynamic = float(p90 - p10)
    rms_db = 20 * math.log10(max(float(np.sqrt(np.mean(np.square(y)))), 1e-5))
    silence = 100 * float(np.mean(frame_rms < .01))
    clip = 100 * float(np.mean(np.abs(y) > .98))
    return {
        'rms_db': round(rms_db, 2), 'silence_pct': round(silence, 2), 'clip_pct': round(clip, 2),
        'low_freq_pct': round(low, 2), 'mid_freq_pct': round(mid, 2), 'high_freq_pct': round(high, 2),
        'dyn_range_db': round(dynamic, 2),
        'bass_heavy': low >= 68, 'noisy_or_voice': dynamic >= 13,
        'quiet_or_silent': silence >= 25 or rms_db <= -30, 'clipping': clip >= 1.0,
    }


def deep_trigger(mode, clue, parent=None):
    if mode != 'deep':
        return 'none'
    if clue:
        return 'clue'
    if parent is not None and parent['mode'] == 'fast':
        verdict = json_object(parent['result']).get('verdict')
        if verdict in ('unconfirmed', 'exact', 'probable'):
            return 'from_quick'
        if verdict in ('none', 'related', 'tune', 'unavailable', 'timeout'):
            return 'from_miss'
    return 'direct'


def _isrc(top, hints):
    if top.get('isrc'):
        return top['isrc']
    return next((h['isrc'] for h in hints if h.get('isrc') and
                 all((h.get(k) or '').strip().casefold() == (top.get(k) or '').strip().casefold()
                     for k in ('title', 'artist'))), '')


def collect(job, result, report, path, *, trigger, hash_route):
    from .presentation import best_audio_result
    from .retrieval import CLIP_ROUTE

    source, ext = infer_upload(job['name'])
    top = best_audio_result(report) or {}
    hints = [h for h in report.get('shazam_hints') or [] if isinstance(h, dict) and h.get('title')]
    hint = hints[0] if hints else {}
    verdict, route = result.get('verdict'), report.get('route')
    identified = (top or result) if verdict in ('exact', 'probable') else (hint or top)
    if verdict == 'unconfirmed':
        identified = hint or result
    title, artist = identified.get('title') or '', identified.get('artist') or ''
    match_via = 'none'
    if verdict in ('exact', 'probable', 'unconfirmed'):
        provider = top.get('source') if verdict != 'unconfirmed' else (hint or result).get('service')
        provider = (provider or '').lower()
        if route == hash_route:
            match_via = 'cache_hash'
        elif route == CLIP_ROUTE:
            match_via = 'cache_clip'
        elif provider in PROVIDERS:
            match_via = provider

    rate = _number(top.get('rate'))
    pitch = _number(top.get('clip_pitch_semitones'))
    speed = 'unknown'
    if rate is not None:
        speed = 'slowed' if rate < .985 else 'sped_up' if rate > 1.015 else 'original'
    style = next((label for label, pattern in TITLE_STYLES if re.search(pattern, title.lower())), 'regular')
    bucket = duration_bucket(report.get('clip_seconds'))
    if bucket is None and path.is_file():
        bucket = duration_bucket(_probe_duration(path))
    return {
        'source': source, 'ext': ext, 'duration_bucket': bucket,
        **acoustic_stats(path),
        'detected_title': title, 'detected_artist': artist, 'detected_isrc': _isrc(identified, hints),
        'match_via': match_via,
        'bandcamp_exact': any(r.get('source') == 'bandcamp' and r.get('decision') == 'exact'
                              for r in report.get('results', [])),
        'measured_rate': rate, 'measured_pitch_semitones': pitch, 'speed_class': speed,
        'pitch_shifted': pitch is not None and abs(pitch) >= .3,
        'title_style': style, 'clue_provided': bool(job['hint'] or job['artist']), 'deep_trigger': trigger,
    }


def metrics(meta):
    """Only these bounded categories can enter the shared schema-1 export."""
    for field, prefix, choices in (
        ('source', 'meta.source.', {source for source, _ in SOURCE_MARKERS} | {'other', 'audio_file'}),
        ('duration_bucket', 'meta.dur.', DURATION_BUCKETS),
        ('match_via', 'match.via.', PROVIDERS | {'cache_hash', 'cache_clip'}),
        ('speed_class', 'meta.speed.', SPEED_CLASSES),
        ('title_style', 'meta.style.', COUNTED_STYLES),
        ('deep_trigger', 'meta.deep.', RETRY_TRIGGERS),
    ):
        if meta.get(field) in choices:
            yield prefix + meta[field]
    for flag in AUDIO_FLAGS:
        if meta.get(flag):
            yield 'meta.audio.' + flag
    for field, key in (('bandcamp_exact', 'meta.bandcamp_exact'),
                       ('pitch_shifted', 'meta.speed.pitch_shifted'), ('clue_provided', 'meta.clue.provided')):
        if meta.get(field):
            yield key
