import json
import subprocess
import time
from types import SimpleNamespace

import pytest

from songfinder import budget, cli, matcher, recognise, store, worker
from songfinder.presentation import _summarise
from songfinder.recognise import Hit
from test_web import client, create, verify


def test_fast_pass_returns_shazam_hint_without_audd_or_speed_sweep(monkeypatch):
    q = SimpleNamespace(F=None, duration=20, windows=[1, 2, 3], window_len=3, rates=[.7, 1.4])
    monkeypatch.setattr(cli, 'prepare_query', lambda *a, **kw: q)
    monkeypatch.setattr(cli, '_query_opts', lambda a: {})
    cache = SimpleNamespace(entries=lambda: pytest.fail('must not scan full index'), shortlist=lambda f: [])
    calls = []

    def shazam(*a, **kw):
        calls.append(('shazam', kw['rates'], kw['max_calls']))
        return [Hit('Stay With Me (Phonk)', 'Lunak', 'https://www.shazam.com/track/1', '',
                    'stretch', 1.0, 5.0, links=[('Apple Music', 'https://music.apple.com/track/1'),
                                                ('Spotify (search)', 'https://open.spotify.com/search/test')])], 1

    def audd(*a, **kw):
        calls.append(('audd', kw['rates'], kw['max_calls']))
        return [], 0

    monkeypatch.setattr(cli, 'recognise', shazam)
    monkeypatch.setattr(cli, 'recognise_audd', audd)
    options = SimpleNamespace(title=None, artist=None, urls=[], max_candidates=80,
                              exhaustive=False, workers=2, shazam=True, shazam_calls=2,
                              audd=True, audd_calls=1, index=False, fast=True)
    ranked, _, notes, _ = cli.run_identify(options, 'clip.m4a', cache, ['bandcamp'], log=lambda s: None, remaining=lambda: 40)
    assert calls == [('shazam', [1.0], 2)]
    assert ranked == []
    assert notes['mode'] == 'fast'
    assert notes['hints'][0]['title'] == 'Stay With Me (Phonk)'


def test_fast_pass_falls_back_to_single_audd_call_on_shazam_miss(monkeypatch):
    q = SimpleNamespace(F=None, duration=20, windows=[1, 2, 3], window_len=3, rates=[.7, 1.4])
    monkeypatch.setattr(cli, 'prepare_query', lambda *a, **kw: q)
    monkeypatch.setattr(cli, '_query_opts', lambda a: {})
    cache = SimpleNamespace(entries=lambda: iter(()), shortlist=lambda f: [])
    calls = []

    def shazam(*a, **kw):
        calls.append(('shazam', kw['rates'], kw['max_calls']))
        return [], 1

    def audd(*a, **kw):
        calls.append(('audd', kw['rates'], kw['max_calls']))
        return [Hit('Found By AudD', 'Indie Artist', 'https://lis.tn/x', '',
                    'stretch', 1.0, 2.0, links=[('Spotify', 'https://open.spotify.com/track/abc')],
                    service='AudD')], 1

    monkeypatch.setattr(cli, 'recognise', shazam)
    monkeypatch.setattr(cli, 'recognise_audd', audd)
    options = SimpleNamespace(title=None, artist=None, urls=[], max_candidates=80,
                              exhaustive=False, workers=2, shazam=True, shazam_calls=2,
                              audd=True, audd_calls=1, index=False, fast=True)
    _, _, notes, _ = cli.run_identify(options, 'clip.m4a', cache, ['bandcamp'], log=lambda s: None, remaining=lambda: 40)
    assert calls == [('shazam', [1.0], 2), ('audd', [], 1)]
    assert notes['hints'][0]['service'] == 'AudD'
    assert notes['route'] == 'AudD (quick)'


def test_unconfirmed_hint_surfaces_links_above_related_and_provider_issues():
    report = {
        'mode': 'fast',
        'shazam_hints': [{
            'title': 'Heavy Metal Lover',
            'artist': 'Lady Gaga',
            'service': 'Shazam',
            'url': 'https://www.shazam.com/track/99',
            'links': [
                ['Shazam', 'https://www.shazam.com/track/99'],
                ['Apple Music', 'https://music.apple.com/us/album/1?i=2'],
                ['Spotify (search)', 'https://open.spotify.com/search/Heavy'],
            ],
        }],
        'results': [{'decision': 'related', 'title': 'Random Bandcamp Track'}],
        'provider_issues': [{'source': 'audd', 'kind': 'budget'}],
        'search_limits': ['recordings already in the local index'],
    }
    summary = _summarise(report)
    assert summary['verdict'] == 'unconfirmed'
    assert summary['fast_pass'] is True
    assert summary['title'] == 'Heavy Metal Lover'
    assert summary['artist'] == 'Lady Gaga'
    assert [l['label'] for l in summary['links']] == ['Spotify', 'Apple Music']
    assert summary['links'][0]['search'] is True
    assert summary['links'][1]['search'] is False


def test_matcher_rescues_short_clip_and_ambient_exact_while_rejecting_covers():
    fit = matcher.Fit(rate=1.0, offset=0.0, shift=0, n_windows=4, score_sum=3.2)
    short_ver = matcher.Verification(
        rate=1.0, offset=0.0, pitch_bins=0.0, similarity=0.94, z=15.3,
        null_median=0.05, null_spread=0.05, coverage=1.0, overlap_s=6.6,
        holdout_similarity=0.92, detail_similarity=0.85, onset_similarity=0.80,
        holdout_seconds=3.8, holdout_windows=2, timing_spread=0.01,
    )
    assert matcher.decide(fit, short_ver) == 'probable'

    ambient_ver = matcher.Verification(
        rate=1.0, offset=0.0, pitch_bins=0.0, similarity=0.94, z=5.1,
        null_median=0.40, null_spread=0.10, coverage=1.0, overlap_s=74.9,
        holdout_similarity=0.94, detail_similarity=0.88, onset_similarity=0.82,
        holdout_seconds=15.0, holdout_windows=3, timing_spread=0.01,
    )
    assert matcher.decide(fit, ambient_ver) == 'exact'

    cover_ver = matcher.Verification(
        rate=1.0, offset=0.0, pitch_bins=0.0, similarity=0.94, z=15.3,
        null_median=0.05, null_spread=0.05, coverage=1.0, overlap_s=25.0,
        holdout_similarity=0.92, detail_similarity=0.85, onset_similarity=0.80,
        holdout_seconds=3.8, holdout_windows=2, timing_spread=0.12,
    )
    assert matcher.decide(fit, cover_ver) == 'related'


def test_expired_stage_budget_does_not_crash_generator(monkeypatch):
    q = SimpleNamespace(F=None, duration=20, windows=[1, 2, 3], window_len=3, rates=[.7, 1.4])
    monkeypatch.setattr(cli, 'prepare_query', lambda *a, **kw: q)
    monkeypatch.setattr(cli, '_query_opts', lambda a: {})
    cache = SimpleNamespace(entries=lambda: iter(()), shortlist=lambda f: [])
    options = SimpleNamespace(title=None, artist=None, urls=[], max_candidates=80,
                              exhaustive=False, workers=2, shazam=False, shazam_calls=0,
                              audd=False, audd_calls=0, index=False, fast=True)
    with budget.limit(-1):
        _, _, notes, _ = cli.run_identify(options, 'clip.m4a', cache, [], log=lambda s: None, remaining=lambda: 0)
    assert 'fingerprint retrieval' in notes['search_limits']


def test_variant_raises_budget_expired_instead_of_short_ffmpeg_timeout():
    with budget.limit(0.05):
        with pytest.raises(budget.Expired):
            recognise._variant('missing.m4a', 0.0, 'stretch', 1.0)


def test_hash_cache_reuses_fast_match_and_allows_opt_in_deep_verify(client, monkeypatch):
    verify(client)
    jid1 = create(client)
    assert store.get(jid1)['mode'] == 'fast'
    audio_bytes = b'identical-viral-clip-bytes'
    (store.ROOT / 'audio' / f'{jid1}.m4a').write_bytes(audio_bytes)
    import hashlib
    digest = hashlib.sha256(audio_bytes).hexdigest()
    quick_res = {'verdict': 'unconfirmed', 'title': 'Viral Song', 'artist': 'Artist', 'fast_pass': True, 'links': []}
    store.update(jid1, status='done', audio_hash=digest, result=json.dumps(quick_res),
                 report=json.dumps({'mode': 'fast', 'shazam_hints': [{'title': 'Viral Song', 'artist': 'Artist'}]}))

    # Second user uploads the exact same audio -> fast pass hits cache without spawning subprocess
    jid2 = create(client)
    (store.ROOT / 'audio' / f'{jid2}.m4a').write_bytes(audio_bytes)
    monkeypatch.setattr(worker, 'run_bounded', lambda *a, **kw: pytest.fail('must reuse cached fast result'))
    worker.process(store.get(jid2))
    j2 = store.get(jid2)
    assert j2['status'] == 'done'
    assert json.loads(j2['result'])['title'] == 'Viral Song'
    assert json.loads(j2['report'])['route'] == 'cached audio hash'

    # Opt-in deep verification must NOT short-circuit on an unconfirmed fast-pass cache entry
    r = client.post(f'/api/clips/{jid1}/retry', json={'title': '', 'artist': '', 'mode': 'deep'})
    assert r.status_code == 200
    deep_id = r.json()['id']
    assert store.get(deep_id)['mode'] == 'deep'
    ran = []
    def fake_run(cmd, *a, **kw):
        ran.append(cmd)
        return 0
    monkeypatch.setattr(worker, 'run_bounded', fake_run)
    worker.process(store.get(deep_id))
    assert len(ran) == 1


def test_short_clip_error_gives_friendly_file_message(client, monkeypatch):
    verify(client)
    jid = create(client)
    (store.ROOT / 'audio' / f'{jid}.m4a').write_bytes(b'short-clip-data')
    def fail_short(cmd, seconds, *, jid=None, stdout=None, stderr=None):
        stderr.write(b'Traceback...\nValueError: Clip is too short: need at least 6 seconds of audio\n')
        return 1
    monkeypatch.setattr(worker, 'run_bounded', fail_short)
    worker.process(store.get(jid))
    res = json.loads(store.get(jid)['result'])
    assert res['verdict'] == 'error'
    assert res['error_kind'] == 'file'
    assert '6 seconds' in res['message']
