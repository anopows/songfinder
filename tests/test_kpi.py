import json, sqlite3, sys, time
from test_web import client, verify, create
from songfinder import kpi, store, api

def totals():
    with store.db() as c: return dict(c.execute('SELECT metric,sum(value) FROM kpi_daily GROUP BY metric'))

def test_flow_finish_feedback_and_export(client, tmp_path, monkeypatch):
    verify(client); jid=create(client,10)
    assert client.put(f'/api/clips/{jid}/parts/0',content=b'0123456789').status_code==200
    assert client.post(f'/api/clips/{jid}/complete',json={}).status_code==200
    with store.db() as c:
        c.execute('UPDATE jobs SET started=? WHERE id=?',(time.time(),jid))
        assert store.finish(c,jid,result={'verdict':'exact'})
        assert not store.finish(c,jid,result={'verdict':'exact'})
    for answer in ('yes','yes','no'):
        assert client.post(f'/api/clips/{jid}/feedback',json={'answer':answer}).status_code==200
    got=totals()
    assert all(got[k]==1 for k in ('session.verified','uniq.verified','clip.reserved','clip.queued','job.done.exact','feedback.no'))
    assert got['clip.bytes']==10 and got['feedback.yes']==0
    assert sum(v for k,v in got.items() if k.startswith('process_s.le.'))==1
    from songfinder import kpi_export
    monkeypatch.setattr(sys,'argv',['kpi_export',str(tmp_path/'stats.json')]); kpi_export.main()
    payload=json.loads((tmp_path/'stats.json').read_text())
    assert payload['schema']==1 and payload['site']=='songfinder' and payload['gauges']['queue']==0
    assert payload['days'][kpi.day_at()]['job.done.exact']==1

def test_expired_and_instrumentation_failure(client, monkeypatch):
    verify(client);jid=create(client)
    with store.db() as c:
        c.execute('UPDATE jobs SET updated=? WHERE id=?',(time.time()-400,jid))
        store.expire_uploads(c,time.time())
    assert totals()['job.done.upload_expired']==1 and 'job.done.error' not in totals()
    monkeypatch.setattr(kpi,'bump',lambda *a,**kw: (_ for _ in ()).throw(RuntimeError('failed')))
    jid=create(client)
    assert store.get(jid)['status']=='uploading'
    assert client.post(f'/api/clips/{jid}/cancel',json={}).status_code==200

def test_home_when_database_write_locked(client):
    lock=sqlite3.connect(store.ROOT/'jobs.sqlite3');lock.execute('BEGIN IMMEDIATE')
    try:
        started=time.monotonic(); assert client.get('/').status_code==200
        assert time.monotonic()-started<2
    finally: lock.rollback();lock.close()


def test_purge_prunes_and_recovery_does_not_time_downtime(client):
    from songfinder import worker
    verify(client);jid=create(client)
    with store.db() as c:
        c.execute("INSERT INTO kpi_seen VALUES(?,?,?)",(kpi.day_at(time.time()-86400),'uniq.visitors','old'))
        c.execute("UPDATE jobs SET status='working',started=?,recoveries=2 WHERE id=?",(time.time()-3600,jid))
    worker.recover()
    got=totals();assert got['job.done.error']==1
    assert not any(k.startswith(('queue_s.le.','process_s.le.')) for k in got)
    store.purge()
    with store.db() as c: assert c.execute("SELECT 1 FROM kpi_seen WHERE hash='old'").fetchone() is None

def test_exporter_reports_configured_caps(client, tmp_path, monkeypatch):
    from songfinder import kpi_export
    monkeypatch.setenv('SONGFINDER_AUDD_DAILY','7')
    monkeypatch.setattr(sys,'argv',['kpi_export',str(tmp_path/'stats.json')]); kpi_export.main()
    g=json.loads((tmp_path/'stats.json').read_text())['gauges']
    assert g['queue_limit']==store.MAX_WAITING and g['budget_cap.audd']==7
    assert g['budget_cap.shazam']==400 and g['budget_blocked_until.shazam'] is None


def test_hourly_export_buckets_and_privacy(client, tmp_path, monkeypatch):
    from datetime import datetime, timezone
    from songfinder import kpi_export

    now = datetime(2026, 11, 21, 14, 45, tzinfo=timezone.utc).timestamp()
    top = now - 45 * 60
    private = ('secret-filename.m4a', 'secret-song-title', 'private-address.example', '198.51.100.73')

    def row(label, created, *, status='done', finished=None, updated=None, started=None,
            mode='fast', result=None, report=None, feedback=None, original=True, received=10):
        jid = 'private-job-' + label
        return (jid, created, now if updated is None else updated, status, private[2], 10, received,
                private[0], private[1], jid if original else 'private-job-parent', private[3],
                finished, started, mode, json.dumps(result), json.dumps(report), feedback)

    rows = [
        row('exact', top - 30, finished=top + 5, started=top + 2, feedback='yes',
            result={'verdict': 'EXACT', 'title': private[1]},
            report={'route': 'cached audio hash', 'path': private[0],
                    'recognition': {'shazam': {'calls': 2}, 'audd': {'calls': 0}},
                    'audd_calls': 99, 'fingerprints_sent': 99,
                    'provider_issues': [{'source': 'shazam', 'kind': 'throttled'}, 'shazam:throttled',
                                        'shazam:budget', {'source': 'audd', 'kind': 'budget'}]}),
        row('retry', top - 3750, original=False, finished=top - 120, started=top - 1930,
            result={'verdict': 'unconfirmed'}, report={'route': 'cached clip landmarks',
            'fingerprints_sent': 3, 'audd_calls': 2}, mode='deep', feedback='no'),
        row('queued', top + 20, status='queued'),
        row('uploading', top - 100, status='uploading', received=2),
        row('cancelled', top + 50, finished=top + 90, started=top + 60,
            result={'verdict': 'cancelled'}, report={'fingerprints_sent': 1}),
        row('expired', top + 70, finished=top + 100, received=0,
            result={'verdict': 'error', 'message': 'The upload stopped for too long. Please choose the file again.'}),
        row('legacy', top - 49 * 3600, updated=top + 220, started=top - 200,
            result={'verdict': private[1]}, report={'route': private[0]}, feedback=private[2], mode=private[0]),
        row('first-hour', top - 47 * 3600, finished=top - 47 * 3600, started=top - 47 * 3600 - 1,
            result={'verdict': 'none'}, mode='deep'),
        row('excluded-hour', top - 48 * 3600 + 3599, finished=top - 48 * 3600 + 3599,
            result={'verdict': 'probable'}),
        row('future', now + 1, finished=now + 1, result={'verdict': 'tune'}),
    ]
    with store.db() as con:
        con.executemany('''
            INSERT INTO jobs (id,created,updated,status,owner,size,received,name,hint,audio_id,upload_ip,
                              finished,started,mode,result,report,feedback)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        ''', rows)

    path = tmp_path / 'stats.json'
    monkeypatch.setattr(time, 'time', lambda: now)
    monkeypatch.setattr(sys, 'argv', ['kpi_export', str(path)])
    kpi_export.main()
    raw = path.read_text()
    payload = json.loads(raw)
    assert payload['schema'] == 1
    assert all(value not in raw for value in (*private, 'private-job-'))
    hours = payload['hours']
    assert len(hours) == 48
    assert list(hours)[0] == '2026-11-19T15'
    assert list(hours)[-1] == '2026-11-21T14'
    assert hours['2026-11-20T00'] == {}
    assert hours['2026-11-19T15'] == {
        'clip.reserved': 1, 'clip.queued': 1, 'job.done.none': 1, 'job.mode.deep': 1, 'process_s.le.1': 1,
    }
    assert hours['2026-11-21T12'] == {}
    assert hours['2026-11-21T13'] == {
        'clip.reserved': 2, 'clip.queued': 1, 'job.done.unconfirmed': 1, 'job.mode.deep': 1,
        'process_s.le.inf': 1, 'budget.shazam': 3, 'budget.audd': 2,
        'cache.hit.clip_landmark': 1, 'feedback.no': 1,
    }
    assert hours['2026-11-21T14'] == {
        'clip.reserved': 3, 'clip.queued': 2,
        'job.done.exact': 1, 'job.done.cancelled': 1, 'job.done.upload_expired': 1, 'job.done.other': 1,
        'job.mode.fast': 1, 'process_s.le.5': 1, 'budget.shazam': 3,
        'shazam.throttled': 1, 'shazam.budget': 1, 'cache.hit.hash': 1, 'feedback.yes': 1,
    }
