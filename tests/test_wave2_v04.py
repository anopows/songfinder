import json
import os
import sqlite3
import subprocess
import sys
import time
from dataclasses import replace

import numpy as np
import pytest
from scipy.io.wavfile import write

import synth
from songfinder import cli, kpi, kpi_export, retrieval, service, sources, store, worker
from songfinder.cache import FeatureCache, MetadataCache, META_TTL
from songfinder.features import features
from songfinder.pipeline import gather
from songfinder.presentation import _summarise
from songfinder.recognise import Hit
from test_web import client, create, verify


def test_reference_shortlist_caps_hot_hashes_on_both_sides(tmp_path, monkeypatch):
    index = retrieval.LandmarkIndex(tmp_path)
    index.init()
    hot_postings, hot_query, rare = 10, 20, 30
    cap = retrieval.MAX_HASH_POSTINGS
    with sqlite3.connect(index.path) as con:
        for rid in (1, 2):
            con.execute('INSERT INTO recordings VALUES (?,?,?,?)',
                        (rid, str(rid), json.dumps({'key': str(rid)}), retrieval.VERSION))
        con.executemany('INSERT INTO hashes VALUES (?, 1, 0, 30, 20)',
                        [(hot_postings,)] * (cap * 100) + [(hot_query,)])
        con.executemany('INSERT INTO hashes VALUES (?, 2, ?, 30, 20)', [(rare, 0), (rare, 25)])
    anchors = [(hot_postings, 0, 30, 20), (rare, 0, 30, 20), (rare, 25, 30, 20)]
    anchors += [(hot_query, 0, 30, 20)] * (cap + 1)
    monkeypatch.setattr(retrieval, 'landmarks', lambda *args, **kwargs: iter(anchors))
    assert index.shortlist(None) == [{'key': '2'}]


@pytest.mark.parametrize('provider', ['Shazam', 'AudD'])
def test_clip_cache_fast_hit_after_reencode_and_deep_verification(tmp_path, monkeypatch, provider):
    def audio(seed):
        return synth.render(synth.make_score(seed, bars=16))[:16*synth.SR]

    first, second = audio(19), audio(11)
    original = tmp_path/'mixed.wav'
    trimmed = tmp_path/'trimmed.m4a'
    unrelated = tmp_path/'unrelated.wav'
    write(original, synth.SR, np.concatenate([first, second]))
    write(unrelated, synth.SR, first)
    subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-ss', '17.137', '-i', str(original),
                    '-t', '10.6', '-c:a', 'aac', '-b:a', '48k', '-ar', '48000', str(trimmed)], check=True)
    cache_root = tmp_path/'cache'
    options = service.Options(cache_dir=str(cache_root), sources=(), audd_calls=1, mode='fast')
    calls = []
    hit = Hit('Example Tune', 'Example Artist', '', str(original), 'stretch', 1, 16,
              isrc='USAAA2600001', links=[('Spotify', 'https://open.spotify.com/track/example')], service=provider)

    def recognize(name):
        def ask(clip, *args, **kwargs):
            calls.append(name)
            return ([hit] if name == provider and clip == str(original) else []), 1
        return ask

    monkeypatch.setattr(cli, 'recognise', recognize('Shazam'))
    monkeypatch.setattr(cli, 'recognise_audd', recognize('AudD'))
    report = service.identify_clip(original, options=options)
    assert _summarise(report)['verdict'] == 'unconfirmed'
    assert report['route'] == f'{provider} (quick)'
    calls.clear()
    report = service.identify_clip(trimmed, options=options)
    summary = _summarise(report)
    assert report['route'] == retrieval.CLIP_ROUTE
    assert summary['verdict'] == 'unconfirmed' and summary['fast_pass']
    assert summary['links'][0]['label'] == 'Spotify'
    assert report['fingerprints_sent'] == report['audd_calls'] == 0
    assert calls == []
    assert FeatureCache(str(cache_root)).clip_match(features(first)) is None
    with sqlite3.connect(cache_root/'clip-landmarks.sqlite3') as con:
        (track,) = con.execute('SELECT track FROM clips').fetchone()
        assert set(json.loads(track)) == {'title', 'artist', 'isrc', 'links', 'service'}
        assert str(original) not in track  # provider's verification audio is excluded
        assert [row[1] for row in con.execute('PRAGMA table_info(hashes)')] == ['h', 'clip', 't']

    monkeypatch.setattr(FeatureCache, 'clip_match', lambda *a: pytest.fail('deep must bypass clip cache'))
    calls.clear()
    deep_hit = replace(hit, clip_start=0, service='Shazam')

    def deep_shazam(*args, **kwargs):
        calls.append('deep Shazam')
        return [deep_hit], 1

    monkeypatch.setattr(cli, 'recognise', deep_shazam)
    report = service.identify_clip(trimmed, options=replace(options, mode='deep', audd_calls=0))
    assert calls and calls[0] == 'deep Shazam'
    assert report['route'] != retrieval.CLIP_ROUTE
    assert report['results'][0]['source'] == 'shazam'
    assert report['results'][0]['decision'] in ('exact', 'probable')


def test_clip_cache_deduplicates_rejects_conflicting_tracks_and_purges(tmp_path, monkeypatch):
    monkeypatch.setattr(store, 'ROOT', tmp_path)
    monkeypatch.setattr(retrieval, 'CLIP_LIMIT', 2)
    store.init()
    cache = FeatureCache(str(tmp_path/'cache'))
    f = features(synth.render(synth.make_score(9, bars=10)))
    hit = Hit('First', 'Band', '', '', 'stretch', 1, 0)
    cache.remember_clip(f, hit, 14)
    cache.remember_clip(f, hit, 14)
    index_path = tmp_path/'cache'/'clip-landmarks.sqlite3'
    with sqlite3.connect(index_path) as con:
        assert con.execute('SELECT count(*) FROM clips').fetchone()[0] == 1
    cache.remember_clip(f, replace(hit, title='Second'), 14)
    assert cache.clip_match(f) is None
    cache.remember_clip(f, replace(hit, title='Third'), 14)
    now = time.time()
    with sqlite3.connect(index_path) as con:
        assert con.execute('SELECT count(*) FROM clips').fetchone()[0] == 2
        con.execute('UPDATE clips SET created=?', (now-retrieval.CLIP_TTL-1,))
    assert cache.clip_match(f) is None
    store.purge(now=now)
    with sqlite3.connect(index_path) as con:
        assert con.execute('SELECT count(*) FROM clips').fetchone()[0] == 0
        assert con.execute('SELECT count(*) FROM hashes').fetchone()[0] == 0


def test_catalogue_metadata_cache_reuses_all_four_sources_and_expires(tmp_path, monkeypatch):
    monkeypatch.setattr(store, 'ROOT', tmp_path)
    store.init()
    root = tmp_path/'cache'
    names = ['bandcamp', 'archive', 'deezer', 'itunes']
    calls = []
    for name in names:
        def search(title, artist, source=name):
            calls.append((source, title, artist))
            return [sources.Candidate(source, 'https://example.test/track', title, artist)]
        monkeypatch.setattr(sources.SOURCES[name], 'search', search)

    def lookup(artist='An Artist'):
        return gather('A Tune', artist, names, lambda _: None, metadata_cache=MetadataCache(root))

    lookup()[0].artist = 'Local mutation'
    assert [row.artist for row in lookup()] == ['An Artist'] * 4
    assert len(calls) == 4
    now = time.time()
    for path in (root/'meta').glob('*.json'):
        os.utime(path, (now-META_TTL-1, now-META_TTL-1))
    assert MetadataCache(root).get(('search-v1', 'itunes', 'A Tune', 'An Artist')) is None
    lookup()
    assert len(calls) == 8
    lookup('Other Artist')
    assert len(calls) == 12
    stale = next((root/'meta').glob('*.json'))
    os.utime(stale, (now-META_TTL-1, now-META_TTL-1))
    store.purge(now=now)
    assert not stale.exists()
    assert len(list((root/'meta').glob('*.json'))) == 7
    monkeypatch.setattr(store, 'CACHE_BYTES', 1)
    store.purge(now=now)
    assert list((root/'meta').glob('*.json')) == []


def test_deezer_isrc_cache_shares_resolved_metadata_and_does_not_cache_failure(tmp_path, monkeypatch):
    cache = MetadataCache(tmp_path)
    calls = []
    replies = iter([{'error': {'code': 4}}, {'link': 'https://www.deezer.com/track/1',
                                           'title': 'A Tune', 'preview': 'https://example.test/sample'}])

    def fetch(url):
        calls.append(url)
        return next(replies)

    monkeypatch.setattr(sources, 'fetch_json', fetch)
    with pytest.raises(sources.NoAudio):
        sources.lookup_deezer_isrc('USAAA2600001', 'A Tune', cache)
    first = sources.lookup_deezer_isrc('USAAA2600001', 'A Tune', cache)
    second = sources.lookup_deezer_isrc('usaaa2600001', 'Another clue', MetadataCache(tmp_path))
    assert len(calls) == 2
    assert first.url == second.url and first.audio_url == second.audio_url
    assert second.wanted == 'Another clue'


def test_deezer_refreshes_an_expired_preview_from_cached_metadata(monkeypatch):
    calls = []
    fresh = 'https://preview.dzcdn.net/new'
    monkeypatch.setattr(sources, 'fetch_json', lambda url: calls.append(url) or {'preview': fresh})
    candidate = sources.Candidate('deezer', 'https://www.deezer.com/en/track/123',
                                  audio_url='https://preview.dzcdn.net/old?hdnea=exp=1~acl=foo')
    assert sources.SOURCES['deezer'].resolve(candidate) == fresh
    assert calls == ['https://api.deezer.com/track/123']


def test_bandcamp_related_requires_title_or_independent_alignment():
    weak = {'source': 'bandcamp', 'audio': 'full', 'title': 'Unexpected Track', 'decision': 'related',
            'windows_on_one_line': 2, 'holdout_similarity': .12, 'detail_similarity': .03}
    assert _summarise({'results': [weak]})['verdict'] == 'none'
    assert _summarise({'title': 'Unexpected Track', 'results': [weak]})['verdict'] == 'related'
    strong = dict(weak, windows_on_one_line=4, coverage=.94, holdout_similarity=.52,
                  detail_similarity=.38, onset_similarity=.50, timing_spread_s=.16)
    assert _summarise({'results': [strong]})['verdict'] == 'related'
    assert _summarise({'results': [dict(strong, timing_spread_s=.5)]})['verdict'] == 'none'


def test_worker_exports_schema_one_cache_and_mode_counters(client, tmp_path, monkeypatch):
    verify(client)
    seed, perceptual, exact = [create(client) for _ in range(3)]
    store.update(seed, status='done')
    (store.ROOT/'audio'/f'{seed}.m4a').write_bytes(b'different retained audio')
    response = client.post(f'/api/clips/{seed}/retry', json={'mode': 'deep'})
    assert response.status_code == 200
    deep = response.json()['id']
    for jid in (perceptual, exact):
        (store.ROOT/'audio'/f'{jid}.m4a').write_bytes(b'identical decoded audio')
    calls = []

    def fake_run(cmd, *args, **kwargs):
        jid = cmd[-1]
        calls.append(jid)
        route = retrieval.CLIP_ROUTE if jid == perceptual else 'audio verification'
        verdict = 'unconfirmed' if jid == perceptual else 'exact'
        store.update(jid, result=json.dumps({'verdict': verdict}), report=json.dumps({'route': route}))
        return 0

    monkeypatch.setattr(worker, 'run_bounded', fake_run)
    for jid in (perceptual, exact, deep):
        store.update(jid, status='working', started=time.time())
        worker.process(store.get(jid))
    assert calls == [perceptual, deep]
    assert json.loads(store.get(exact)['report'])['route'] == store.AUDIO_HASH_ROUTE
    with store.db() as con:
        assert not store.finish(con, exact)
    output = tmp_path/'stats.json'
    monkeypatch.setattr(sys, 'argv', ['kpi_export', str(output)])
    kpi_export.main()
    stats = json.loads(output.read_text())
    assert stats['schema'] == 1
    daily = stats['days'][kpi.day_at()]
    assert daily['job.mode.fast'] == 2
    assert daily['job.mode.deep'] == daily['cache.hit.hash'] == daily['cache.hit.clip_landmark'] == 1
