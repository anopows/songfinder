import asyncio
import json
import subprocess
import time
from types import SimpleNamespace

import numpy as np
import pytest

from songfinder import job, kpi, recognise, store, telemetry, worker
from songfinder.presentation import _summarise
from songfinder.retrieval import CLIP_ROUTE
from test_web import client, create, verify


@pytest.mark.parametrize(('mode', 'shazam_calls', 'audd_calls'), [('fast', 1, 1), ('deep', 3, 2)])
def test_job_recognition_budgets(monkeypatch, mode, shazam_calls, audd_calls):
    row = {'mode': mode, 'hint': '', 'artist': '', 'audio_id': 'clip'}
    monkeypatch.setattr(store, 'get', lambda _: row)
    monkeypatch.setattr(recognise, 'REQUEST_GATE', None)
    monkeypatch.setattr(recognise, 'REQUEST_BLOCK', None)
    received = []
    monkeypatch.setattr(job, 'identify_clip', lambda *args, **kwargs: received.append(kwargs['options']))
    job.main('clip')
    options, = received
    assert (options.shazam_calls, options.audd_calls) == (shazam_calls, audd_calls)
    assert options.shazam_speed_calls == 2


def test_shazam_spacing_waits_at_25_but_skips_cooldowns(client, monkeypatch):
    assert recognise.MIN_GAP_S == 25.0
    sleeps, reservations = [], []
    delays = iter((25, 0, 25, 120))

    def delay(service, cap, gap):
        reservations.append((service, gap))
        return next(delays)

    assert store.budget_delay('shazam', 10, 25) == 0
    store.block('shazam', 10)
    assert store.budget_delay('shazam', 10, 25) == -1
    monkeypatch.setattr(store, 'budget_delay', delay)
    monkeypatch.setattr(job.budget, 'sleep', sleeps.append)
    assert job.wait_for_recognition_slot('shazam', time.monotonic()+30)
    assert not job.wait_for_recognition_slot('shazam', time.monotonic()+20)
    assert not job.wait_for_recognition_slot('shazam', time.monotonic()+300)
    assert sleeps == [1]
    assert reservations == [('shazam', 25.0)] * 4


def test_a_cached_shazam_miss_still_checks_only_the_middle(monkeypatch):
    from shazamio import Shazam

    variants = []

    def variant(clip, start, mode, rate):
        variants.append(start)
        return bytes(60_000)

    async def no_request(*args, **kwargs):
        pytest.fail('The cached miss must make no network request')

    monkeypatch.setattr(recognise, '_variant', variant)
    monkeypatch.setattr(recognise, 'cached_answer', lambda *args: {})
    monkeypatch.setattr(Shazam, 'recognize', no_request)
    hits, calls = asyncio.run(recognise._run('clip', 50, [1.0], 1, 0, lambda _: None, patience=0))
    assert (hits, calls) == ([], 0)
    assert variants == [pytest.approx((50 - recognise.SNIPPET_S * 1.4) / 2)]


def test_fast_local_comparison_limits_are_a_clean_miss():
    report = {'mode': 'fast', 'search_limits': ['fingerprint retrieval', 'fingerprint shortlist']}
    assert _summarise(report) == {'verdict': 'none'}
    assert _summarise(dict(report, provider_issues=[{'kind': 'budget'}]))['verdict'] == 'unavailable'
    assert _summarise(dict(report, search_limits=['Shazam clip as recorded']))['verdict'] == 'unavailable'
    assert _summarise(dict(report, mode='deep'))['verdict'] == 'unavailable'


def test_retention_and_watermark_prune_oldest_without_touching_active_audio(client, monkeypatch):
    now = time.time()
    day = 86400
    assert store.AUDIO_RETENTION_DAYS == 90
    floor = 12 * 1024**3
    monkeypatch.setattr(store.shutil, 'disk_usage', lambda _: SimpleNamespace(free=floor))

    def retained(name, age, status='done', audio_id=None):
        jid = store.reserve_job('owner', name, 1, name, '')
        shared_id = audio_id or jid
        store.update(jid, status=status)
        with store.db() as c:
            c.execute('UPDATE jobs SET audio_id=?,audio_created=? WHERE id=?', (shared_id, now-age*day, jid))
        path = store.ROOT/'audio'/f'{shared_id}.m4a'
        path.write_bytes(b'x' * 4)
        return jid, path

    expired, expired_path = retained('expired', 91)
    original, active_path = retained('active-original', 89)
    active_retry, _ = retained('active-retry', 89, 'working', original)
    _, expired_active_path = retained('expired-active', 92, 'queued')
    oldest, oldest_path = retained('oldest', 80)
    finished_retry, _ = retained('finished-retry', 80, audio_id=oldest)
    newest, newest_path = retained('newest', 1)
    _, upload_path = retained('uploading', 0, 'uploading')
    audio_root = store.ROOT/'audio'
    total = sum(p.stat().st_size for p in audio_root.glob('*.m4a'))
    monkeypatch.setattr(store.shutil, 'disk_usage', lambda _: SimpleNamespace(
        free=floor-8+total-sum(p.stat().st_size for p in audio_root.glob('*.m4a'))))
    store.purge(now)

    assert not expired_path.exists() and not oldest_path.exists()
    assert all(path.exists() for path in (active_path, expired_active_path, newest_path, upload_path))
    for jid in (expired, oldest, finished_retry):
        row = store.get(jid)
        assert (row['owner'], row['upload_ip']) == ('', '')
    assert all(store.get(jid)['owner'] == 'owner' for jid in (original, active_retry, newest))


@pytest.mark.parametrize(('name', 'source', 'ext'), [
    ('V1C044-saved.MP4', 'tiktok', 'mp4'), ('SSSTik.mp4', 'tiktok', 'mp4'),
    ('RPReplay123.MOV', 'screen_recording', 'mov'), ('Reel_123.webm', 'instagram', 'webm'),
    ('VID-20261121-WA0005.mp4', 'whatsapp', 'mp4'), ('PXL_55.mov', 'camera_video', 'mov'),
    ('song.FLAC', 'audio_file', 'other'), ('clip.ogg', 'audio_file', 'ogg'),
    ('/screen/private.ext', 'other', 'other'), ('C:\\private\\song.wav', 'audio_file', 'wav'),
])
def test_filename_inference_keeps_only_fixed_categories(name, source, ext):
    assert telemetry.infer_upload(name) == (source, ext)


@pytest.mark.parametrize(('seconds', 'bucket'), [
    (1, 'lt_6s'), (6, '6_15s'), (15, '15_30s'), (30, '30_60s'),
    (60, '60_180s'), (180, '60_180s'), (180.01, 'gt_180s'), (None, None),
])
def test_duration_boundaries(seconds, bucket):
    assert telemetry.duration_bucket(seconds) == bucket


def test_acoustic_stats_decode_local_m4a(tmp_path):
    path = tmp_path/'generated.m4a'
    sr = telemetry.SR
    t = np.arange(sr) / sr
    signal = np.concatenate((np.zeros(sr*12//10), .7*np.sin(2*np.pi*100*t), .2*np.sin(2*np.pi*1000*t),
                             .12*np.sin(2*np.pi*3200*t))).astype('<f4')
    subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-f', 'f32le', '-ar', str(sr), '-ac', '1',
                    '-i', 'pipe:0', '-c:a', 'aac', '-b:a', '96k', str(path)],
                   input=signal.tobytes(), check=True)
    stats = telemetry.acoustic_stats(path)
    assert stats['bass_heavy'] and stats['noisy_or_voice'] and stats['quiet_or_silent']
    assert not stats['clipping']
    assert stats['rms_db'] == pytest.approx(-11.67, abs=1)
    assert stats['silence_pct'] == pytest.approx(28.57, abs=3)
    assert stats['low_freq_pct'] > stats['mid_freq_pct'] > stats['high_freq_pct'] > 0
    assert sum(stats[k] for k in ('low_freq_pct', 'mid_freq_pct', 'high_freq_pct')) == pytest.approx(100, abs=.02)
    assert telemetry.acoustic_stats(tmp_path/'missing.m4a') == {}
    path.write_bytes(b'invalid audio')
    assert telemetry.acoustic_stats(path) == {}


def test_acoustic_stats_caps_at_first_minute_and_detects_clipping(tmp_path, monkeypatch):
    path = tmp_path/'generated.m4a'
    path.touch()
    sr = telemetry.SR
    pcm = np.concatenate((np.ones(sr*60), np.zeros(sr*30))).astype('<f4')

    def decode(cmd, **kwargs):
        assert cmd[cmd.index('-t')+1] == '60'
        return SimpleNamespace(stdout=pcm.tobytes())

    monkeypatch.setattr(telemetry.subprocess, 'run', decode)
    stats = telemetry.acoustic_stats(path)
    assert stats['clipping'] and stats['clip_pct'] == 100 and stats['silence_pct'] == 0


def test_worker_meta_is_private_and_kpis_are_fixed_and_count_once(client, monkeypatch):
    verify(client)
    owner = store.get(create(client))['owner']
    jid = store.reserve_job(owner, 'network', 1, 'RPReplay-personal-name.mov', 'entered clue')
    audio = store.ROOT/'audio'/f'{jid}.m4a'
    audio.write_bytes(b'decoded synth')
    store.update(jid, status='working')
    best = {'decision': 'exact', 'title': 'Example (Slowed + Reverb)', 'artist': 'Private Artist',
            'source': 'bandcamp', 'audio': 'full', 'rate': .976, 'clip_pitch_semitones': -.35,
            'isrc': 'USABC2600001', 'url': 'https://example.bandcamp.com/track/test'}
    report = {'clip_seconds': 22, 'results': [{'decision': 'exact', 'source': 'deezer', 'similarity': .99}, best],
              'shazam_hints': [{'title': 'Wrong recording', 'isrc': 'USABC2600002'}]}

    def search(*args, **kwargs):
        store.update(jid, result=json.dumps({'verdict': 'exact'}), report=json.dumps(report))
        return 0

    monkeypatch.setattr(worker, 'run_bounded', search)
    monkeypatch.setattr(telemetry, 'acoustic_stats', lambda _: {'rms_db': -32, 'quiet_or_silent': True})
    worker.process(store.get(jid))
    metadata = json.loads(store.get(jid)['meta'])
    assert metadata == {
        'source': 'screen_recording', 'ext': 'mov', 'duration_bucket': '15_30s', 'rms_db': -32,
        'quiet_or_silent': True, 'detected_title': best['title'], 'detected_artist': best['artist'],
        'detected_isrc': best['isrc'], 'match_via': 'bandcamp', 'bandcamp_exact': True,
        'measured_rate': .976, 'measured_pitch_semitones': -.35, 'speed_class': 'slowed',
        'pitch_shifted': True, 'title_style': 'slowed_reverb', 'clue_provided': True, 'deep_trigger': 'clue',
    }
    assert not (metadata.keys() & client.get(f'/api/clips/{jid}').json().keys())
    with store.db() as c:
        assert not store.finish(c, jid)
        exported = kpi.export(c, 'songfinder', {})
    assert exported['schema'] == 1
    metrics = exported['days'][kpi.day_at()]
    assert {k: v for k, v in metrics.items() if k.startswith(('meta.', 'match.via.'))} == {
        key: 1 for key in ('meta.source.screen_recording', 'meta.dur.15_30s', 'meta.audio.quiet_or_silent',
                           'match.via.bandcamp', 'meta.bandcamp_exact', 'meta.speed.slowed',
                           'meta.speed.pitch_shifted', 'meta.style.slowed_reverb', 'meta.clue.provided')
    }
    payload = json.dumps(exported)
    assert all(private not in payload for private in ('personal-name', 'Private Artist', best['isrc'], jid))


@pytest.mark.parametrize(('verdict', 'route', 'service', 'match', 'trigger'), [
    ('unconfirmed', 'AudD (quick)', 'AudD', 'audd', 'from_quick'),
    ('unconfirmed', CLIP_ROUTE, 'Shazam', 'cache_clip', 'from_quick'),
    ('unconfirmed', store.AUDIO_HASH_ROUTE, 'Shazam', 'cache_hash', 'from_quick'),
    ('unconfirmed', 'Shazam (quick)', 'Shazam', 'shazam', 'from_quick'),
    ('none', '', '', 'none', 'from_miss'),
])
def test_provider_and_retry_context_survive_parent_deletion(client, verdict, route, service, match, trigger):
    jid = store.reserve_job('owner', 'ip', 1, 'part.mp3', '')
    audio = store.ROOT/'audio'/f'{jid}.m4a'
    audio.write_bytes(b'invalid audio')
    hints = [{'service': service, 'title': 'Track (Sped Up)', 'isrc': 'USABC2600001'}] if service else []
    store.update(jid, report=json.dumps({'route': route, 'shazam_hints': hints}))
    with store.db() as c:
        store.finish(c, jid, result={'verdict': verdict})
    parent = json.loads(store.get(jid)['meta'])
    assert parent['match_via'] == match and parent['deep_trigger'] == 'none'
    assert parent['speed_class'] == 'unknown'
    if hints:
        assert parent['title_style'] == 'sped_up' and parent['detected_isrc'] == hints[0]['isrc']
    retry = store.reserve_job('owner', 'ip', 0, 'part.mp3', '', retry_from=jid)
    with store.db() as c:
        c.execute('DELETE FROM jobs WHERE id=?', (jid,))
        store.finish(c, retry, result={'verdict': 'none'})
        metrics = kpi.export(c, 'songfinder', {})['days'][kpi.day_at()]
    assert json.loads(store.get(retry)['meta'])['deep_trigger'] == trigger
    assert metrics['meta.deep.'+trigger] == 1


def test_cancelled_expired_and_instrumentation_failure_do_not_record_metadata(client, monkeypatch):
    ids = [store.reserve_job('owner', 'ip', 1, 'clip.wav', '') for _ in range(3)]

    def fail(*args, **kwargs):
        raise RuntimeError('telemetry unavailable')

    monkeypatch.setattr(telemetry, 'collect', fail)
    with store.db() as c:
        assert store.finish(c, ids[0], result={'verdict': 'cancelled'})
        assert store.finish(c, ids[1], result={'verdict': 'error'}, outcome='upload_expired')
        assert store.finish(c, ids[2], result={'verdict': 'none'})
        daily = kpi.export(c, 'songfinder', {})['days'][kpi.day_at()]
    assert all(store.get(jid)['status'] == 'done' and store.get(jid)['meta'] == '{}' for jid in ids)
    assert all(daily['job.done.'+v] == 1 for v in ('cancelled', 'upload_expired', 'none'))
    assert not any(metric.startswith(('meta.', 'match.via.')) for metric in daily)
