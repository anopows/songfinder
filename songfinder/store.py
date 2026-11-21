"""Durable jobs, privacy retention and shared recognition budgets."""
from __future__ import annotations
import contextlib, hashlib, hmac, json, os, secrets, shutil, sqlite3, time
from pathlib import Path
from . import kpi, telemetry

ROOT = Path(os.environ.get('SONGFINDER_DATA', 'web-data-public')).resolve()
MAX_BYTES = 500 * 1024 * 1024
PART_BYTES = 8 * 1024 * 1024
MAX_WAITING = 10
BUDGET_DEFAULTS = {'shazam': 400, 'audd': 5}

def budget_cap(service):
    return int(os.environ.get('SONGFINDER_'+service.upper()+'_DAILY', BUDGET_DEFAULTS[service]))
DISK_FLOOR = 6 * 1024**3
AUDIO_RETENTION_DAYS = 90
AUDIO_PRUNE_FLOOR = 12 * 1024**3
MAX_UPLOADS_PER_IP = 3
MAX_UPLOADS = 20
CACHE_BYTES = 4 * 1024**3
AUDIO_HASH_ROUTE = 'cached audio hash'
EMPTY_UPLOAD_SECONDS = 180
IDLE_UPLOAD_SECONDS = 300

@contextlib.contextmanager
def db():
    con = sqlite3.connect(ROOT / 'jobs.sqlite3', timeout=30)
    con.row_factory = sqlite3.Row
    try:
        yield con
        con.commit()
    except BaseException:
        con.rollback()
        raise
    finally:
        con.close()

def init():
    ROOT.mkdir(parents=True, exist_ok=True)
    for name in ('uploads', 'audio', 'cache'):
        (ROOT / name).mkdir(exist_ok=True)
    with db() as c:
        c.executescript('''PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY, created REAL NOT NULL, updated REAL NOT NULL,
          status TEXT NOT NULL, owner TEXT NOT NULL, size INTEGER NOT NULL, received INTEGER NOT NULL DEFAULT 0,
          name TEXT NOT NULL, hint TEXT NOT NULL, steps TEXT NOT NULL DEFAULT '[]', result TEXT NOT NULL DEFAULT '{}',
          report TEXT NOT NULL DEFAULT '{}', feedback TEXT, error TEXT);
        CREATE INDEX IF NOT EXISTS jobs_status ON jobs(status,created);
        CREATE TABLE IF NOT EXISTS limits(key TEXT NOT NULL, ts REAL NOT NULL);
        CREATE INDEX IF NOT EXISTS limits_key ON limits(key,ts);
        CREATE TABLE IF NOT EXISTS service_budget(service TEXT PRIMARY KEY, day INTEGER NOT NULL,
          used INTEGER NOT NULL DEFAULT 0, next_at REAL NOT NULL DEFAULT 0, blocked_until REAL NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
        ''')
        c.execute('BEGIN IMMEDIATE')
        kpi.init(c)
        columns={r[1] for r in c.execute('PRAGMA table_info(jobs)')}
        for name,kind in [('artist',"TEXT NOT NULL DEFAULT ''"),('audio_id',"TEXT NOT NULL DEFAULT ''"),
                          ('audio_created','REAL NOT NULL DEFAULT 0'),('cancel_requested','INTEGER NOT NULL DEFAULT 0'),
                          ('started','REAL'),('finished','REAL'),('recoveries','INTEGER NOT NULL DEFAULT 0'),('upload_ip',"TEXT NOT NULL DEFAULT ''"),
                          ('mode',"TEXT NOT NULL DEFAULT 'deep'"),('audio_hash',"TEXT NOT NULL DEFAULT ''"),
                          ('meta',"TEXT NOT NULL DEFAULT '{}'")]:
            if name not in columns:c.execute(f'ALTER TABLE jobs ADD COLUMN {name} {kind}')
        c.execute('CREATE INDEX IF NOT EXISTS jobs_audio_hash ON jobs(audio_hash,created)')
        c.execute('CREATE INDEX IF NOT EXISTS jobs_audio_id ON jobs(audio_id,created)')
        c.execute("UPDATE jobs SET audio_id=id,audio_created=created WHERE audio_id=''")
        c.execute('INSERT OR IGNORE INTO meta VALUES (?,?)', ('ip_salt', secrets.token_hex(32)))

def kpi_count(c, fn, *args, **kwargs):
    """Roll back failed instrumentation without interrupting the enclosing write."""
    try:
        c.execute('SAVEPOINT kpi_count')
        fn(c, *args, **kwargs)
        c.execute('RELEASE kpi_count')
    except Exception:
        try:
            c.execute('ROLLBACK TO kpi_count'); c.execute('RELEASE kpi_count')
        except Exception: pass

def best_count(fn, *args):
    try:
        con=sqlite3.connect(ROOT/'jobs.sqlite3', timeout=0.05)
        try:
            fn(con, *args); con.commit()
        finally: con.close()
    except Exception: pass

def best_seen(kind, ip):
    try:
        con=sqlite3.connect(ROOT/'jobs.sqlite3', timeout=0.05)
        try:
            secret=con.execute("SELECT value FROM meta WHERE key='ip_salt'").fetchone()[0]
            key=hmac.new(secret.encode(),ip.encode(),hashlib.sha256).hexdigest()
            kpi.seen(con,kind,key,secret); con.commit()
        finally: con.close()
    except Exception: pass

def _job_metadata(c, row, result, report):
    job = dict(row)
    trigger = telemetry.json_object(job['meta']).get('deep_trigger')
    if trigger is None:
        parent = None
        if job['mode'] == 'deep' and not (job['hint'] or job['artist']) and job['audio_id'] != job['id']:
            parent = c.execute(
                "SELECT * FROM jobs WHERE audio_id=? AND created<? AND status='done' ORDER BY created DESC LIMIT 1",
                (job['audio_id'], job['created']),
            ).fetchone()
        trigger = telemetry.deep_trigger(job['mode'], job['hint'] or job['artist'], parent)
    path = ROOT/'audio'/f"{job['audio_id']}.m4a"
    return telemetry.collect(job, result, report, path, trigger=trigger, hash_route=AUDIO_HASH_ROUTE)


def finish(c, jid, *, result=None, outcome=None, now=None, timed=True):
    now=time.time() if now is None else now
    row=c.execute('SELECT * FROM jobs WHERE id=?',(jid,)).fetchone()
    if not row or row['status']=='done': return False
    stored=result if result is not None else row['result']
    if not isinstance(stored,str): stored=json.dumps(stored)
    result = telemetry.json_object(stored)
    report = telemetry.json_object(row['report'])
    verdict=outcome or result.get('verdict','other')
    if not isinstance(verdict,str) or verdict.lower() not in {'exact','probable','related','unavailable','unconfirmed','tune','none','timeout','error','cancelled','upload_expired'}: verdict='other'
    else: verdict=verdict.lower()
    metadata = {}
    serialized = '{}'
    if verdict not in ('cancelled', 'upload_expired') and not row['cancel_requested']:
        try:
            metadata = _job_metadata(c, row, result, report)
            serialized = json.dumps(metadata, allow_nan=False)
        except Exception:
            metadata = {}
    changed=c.execute("UPDATE jobs SET status='done',finished=?,updated=?,result=?,"
                      "meta=CASE WHEN cancel_requested=0 THEN ? ELSE '{}' END WHERE id=? AND status!='done'",
                      (now,now,stored,serialized,jid)).rowcount
    if not changed: return False

    def record(con):
        kpi.bump(con,'job.done.'+verdict,now=now)
        mode_metric = {'fast': 'job.mode.fast', 'deep': 'job.mode.deep'}.get(row['mode'])
        if row['started'] is not None and mode_metric:
            kpi.bump(con,mode_metric,now=now)
        if timed and row['started'] is not None:
            kpi.observe(con,'queue_s',max(0,row['started']-row['created']),now=now)
            kpi.observe(con,'process_s',max(0,now-row['started']),now=now)
        route = report.get('route')
        if verdict in ('exact', 'probable', 'unconfirmed') and route == AUDIO_HASH_ROUTE:
            kpi.bump(con,'cache.hit.hash',now=now)
        elif verdict == 'unconfirmed' and route == 'cached clip landmarks':
            kpi.bump(con,'cache.hit.clip_landmark',now=now)
        if any(isinstance(issue,dict) and issue.get('kind') for issue in report.get('provider_issues',[])):
            kpi.bump(con,'job.source_issue',now=now)
    kpi_count(c,record)
    if metadata and not c.execute('SELECT cancel_requested FROM jobs WHERE id=?',(jid,)).fetchone()[0]:
        def record_metadata(con):
            for metric in telemetry.metrics(metadata):
                kpi.bump(con,metric,now=now)
        kpi_count(c,record_metadata)
    return True

def set_feedback(jid, answer):
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        row=c.execute('SELECT feedback FROM jobs WHERE id=?',(jid,)).fetchone()
        if not row or row['feedback']==answer:return
        c.execute('UPDATE jobs SET feedback=?,updated=? WHERE id=?',(answer,time.time(),jid))
        def record(con):
            kpi.bump(con,'feedback.'+answer)
            if row['feedback'] in ('yes','no'): kpi.bump(con,'feedback.'+row['feedback'],-1)
        kpi_count(c,record)

def get(jid):
    with db() as c:
        row = c.execute('SELECT * FROM jobs WHERE id=?', (jid,)).fetchone()
    return dict(row) if row else None

def update(jid, **values):
    allowed = {'status','received','steps','result','report','feedback','error','owner','cancel_requested','started','finished','audio_hash','mode'}
    if not values.keys() <= allowed: raise ValueError('Invalid fields')
    values['updated'] = time.time()
    with db() as c:
        c.execute('UPDATE jobs SET '+','.join(k+'=?' for k in values)+' WHERE id=?', (*values.values(),jid))


def cached_result_by_hash(audio_hash: str, mode: str = 'fast', max_age_s: float = 30 * 86400, exclude_id: str = ''):
    """Reuse a recent successful identification for an identical decoded audio hash."""
    if not audio_hash:
        return None
    cutoff = time.time() - max_age_s
    acceptable = ('exact', 'probable', 'unconfirmed') if mode == 'fast' else ('exact', 'probable')
    with db() as c:
        rows = c.execute(
            "SELECT result, report FROM jobs WHERE audio_hash=? AND id!=? AND status='done' AND created>=? AND hint='' AND artist='' ORDER BY created DESC LIMIT 10",
            (audio_hash, exclude_id, cutoff),
        ).fetchall()
    for row in rows:
        try:
            res = json.loads(row['result'] or '{}')
            rep = json.loads(row['report'] or '{}')
        except (ValueError, TypeError):
            continue
        if res.get('verdict') not in acceptable:
            continue
        sanitized_report = {
            k: rep[k] for k in ('clip_seconds', 'route', 'mode', 'shazam_hints', 'links', 'results')
            if k in rep
        }
        sanitized_report['route'] = AUDIO_HASH_ROUTE
        sanitized_report['mode'] = mode
        return res, sanitized_report
    return None

def event(jid, message):
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        row = c.execute('SELECT steps FROM jobs WHERE id=?',(jid,)).fetchone()
        if not row:return
        steps=json.loads(row[0])
        if not steps or steps[-1]!=message:
            steps=(steps+[message])[-20:]
            c.execute('UPDATE jobs SET steps=?,updated=? WHERE id=?',(json.dumps(steps),time.time(),jid))

def ip_key(ip):
    with db() as c:salt=c.execute("SELECT value FROM meta WHERE key='ip_salt'").fetchone()[0]
    return hmac.new(salt.encode(), ip.encode(), hashlib.sha256).hexdigest()

def allow(key, cap, seconds):
    now=time.time()
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        c.execute('DELETE FROM limits WHERE ts<?',(now-86400,))
        n=c.execute('SELECT count(*) FROM limits WHERE key=? AND ts>?',(key,now-seconds)).fetchone()[0]
        if n>=cap:return False
        c.execute('INSERT INTO limits VALUES (?,?)',(key,now))
        return True

def expire_uploads(c,now):
    stale=c.execute("SELECT id FROM jobs WHERE status='uploading' AND ((received=0 AND updated<?) OR updated<?)",
                    (now-EMPTY_UPLOAD_SECONDS,now-IDLE_UPLOAD_SECONDS)).fetchall()
    for row in stale:
        (ROOT/'uploads'/row['id']).unlink(missing_ok=True)
        finish(c,row['id'],result={'verdict':'error','message':'The upload stopped for too long. Please choose the file again.'},outcome='upload_expired',now=now)

def enqueue(jid):
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        job=c.execute('SELECT * FROM jobs WHERE id=?',(jid,)).fetchone()
        if job['status']!='uploading':return
        if job['received']!=job['size']:raise ValueError('Upload has not finished.')
        # Admission reserves completion too: never discard bytes already uploaded.
        c.execute("UPDATE jobs SET status='queued',updated=? WHERE id=?",(time.time(),jid))
        kpi_count(c,kpi.bump,'clip.queued')

def reserve_job(owner, iphash, size, name, hint, artist="", retry_from=None, mode=None):
    now=time.time()
    # Expiry commits even when the following admission is rate-limited.
    with db() as c:
        c.execute('BEGIN IMMEDIATE');expire_uploads(c,now)
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        c.execute('DELETE FROM limits WHERE ts<?',(now-86400,))
        limit_key=('retry:' if retry_from else 'clip:')+iphash
        for key,cap,window in [(limit_key,20 if retry_from else 5,3600),(limit_key,60 if retry_from else 20,86400),('global',100,86400)]:
            count=c.execute('SELECT count(*) FROM limits WHERE key=? AND ts>?',(key,now-window)).fetchone()[0]
            if count>=cap:raise ValueError("You've reached 5 searches this hour. Try again later." if not retry_from and window==3600 else 'You have reached the search limit. Try again later.')
        if c.execute("SELECT count(*) FROM jobs WHERE status IN ('queued','working')").fetchone()[0]>=MAX_WAITING:
            raise ValueError('Lots of searches right now. Try again in a few minutes.')
        if not retry_from:
            outstanding=c.execute("SELECT coalesce(sum(size-received),0) FROM jobs WHERE status='uploading'").fetchone()[0]
            if shutil.disk_usage(ROOT).free-outstanding-size<DISK_FLOOR:
                raise ValueError('Storage is busy. Please try again later.')
            if c.execute("SELECT count(*) FROM jobs WHERE status='uploading' AND upload_ip=?",(iphash,)).fetchone()[0]>=MAX_UPLOADS_PER_IP:
                raise ValueError('Finish or cancel another upload before starting one more.')
            if c.execute("SELECT count(*) FROM jobs WHERE status='uploading'").fetchone()[0]>=MAX_UPLOADS:
                raise ValueError('Uploads are busy. Please try again in a few minutes.')
        original=None
        if retry_from:
            original=c.execute('SELECT * FROM jobs WHERE id=?',(retry_from,)).fetchone()
            if not original or original['owner']!=owner or original['status']!='done':
                raise ValueError('This retry is unavailable.')
            if original['audio_created']<now-AUDIO_RETENTION_DAYS*86400 or not (ROOT/'audio'/f"{original['audio_id']}.m4a").is_file():
                raise ValueError('The retained audio has expired. Please upload again.')
        resolved_mode = mode if mode in ('fast', 'deep') else ('deep' if (retry_from or hint or artist) else 'fast')
        jid=secrets.token_urlsafe(16)
        c.execute('INSERT INTO jobs(id,created,updated,status,owner,size,name,hint) VALUES (?,?,?,?,?,?,?,?)',
                  (jid,now,now,'uploading',owner,size,name[:120],hint[:120]))
        context = json.dumps({'deep_trigger': telemetry.deep_trigger(resolved_mode, hint or artist, original)}) if original else '{}'
        c.execute('UPDATE jobs SET artist=?,audio_id=?,audio_created=?,status=?,upload_ip=?,mode=?,audio_hash=?,meta=? WHERE id=?',
                  (artist[:120],original['audio_id'] if original else jid,
                   original['audio_created'] if original else now,'queued' if original else 'uploading',iphash,
                   resolved_mode, original['audio_hash'] if original else '', context, jid))
        kpi_count(c,kpi.bump,'retry.reserved' if retry_from else 'clip.reserved')
        if not retry_from: kpi_count(c,kpi.bump,'clip.bytes',size)
        c.executemany('INSERT INTO limits VALUES (?,?)',[(limit_key,now),('global',now)])
    return jid

def budget_delay(service, cap, gap):
    """Reserve a real outbound call atomically, or return delay/-1 (daily cap)."""
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        now=time.time();day=int(now//86400)
        c.execute('INSERT OR IGNORE INTO service_budget(service,day) VALUES (?,?)',(service,day))
        r=dict(c.execute('SELECT * FROM service_budget WHERE service=?',(service,)).fetchone())
        used=r['used'] if r['day']==day else 0
        if used>=cap or r['blocked_until']>now:return -1
        wait=r['next_at']-now
        if wait>0:return wait
        c.execute('UPDATE service_budget SET day=?,used=?,next_at=? WHERE service=?',(day,used+1,now+gap,service))
        if service in ('shazam','audd'): kpi_count(c,kpi.bump,'budget.'+service)
        return 0

def block(service, seconds):
    with db() as c:c.execute('UPDATE service_budget SET blocked_until=max(blocked_until,?) WHERE service=?',(time.time()+seconds,service))

def _prune_audio(c, now):
    audio_root = ROOT/'audio'
    cutoff = now - AUDIO_RETENTION_DAYS*86400
    # A retry shares its original audio. The transaction also prevents admission
    # of a new retry between checking the active jobs and unlinking the file.
    retained = c.execute("""
        SELECT audio_id, MIN(audio_created) AS uploaded FROM jobs
        GROUP BY audio_id HAVING MAX(status IN ('uploading', 'queued', 'working')) = 0
        ORDER BY uploaded, audio_id
    """)
    for audio_id, uploaded in retained:
        path = audio_root/f'{audio_id}.m4a'
        if uploaded >= cutoff:
            if shutil.disk_usage(ROOT).free >= AUDIO_PRUNE_FLOOR:
                break
            if not path.is_file():
                continue
        path.unlink(missing_ok=True)
        c.execute("UPDATE jobs SET owner='',upload_ip='' WHERE audio_id=?", (audio_id,))


def purge(now=None):
    now=now or time.time()
    with db() as c:
        c.execute('BEGIN IMMEDIATE')
        kpi_count(c,kpi.prune,now=now)
        expire_uploads(c,now)
        _prune_audio(c, now)
        rows=c.execute('SELECT id FROM jobs').fetchall()
        c.execute("DELETE FROM jobs WHERE created<? AND status='done'",(now-90*86400,))
        c.execute('DELETE FROM limits WHERE ts<?',(now-86400,))
    known={r['id'] for r in rows}
    for path in (ROOT/'uploads').iterdir():
        if path.name not in known and path.stat().st_mtime<now-3600:
            if path.is_dir():shutil.rmtree(path)
            else:path.unlink(missing_ok=True)
    from .cache import META_TTL
    from .retrieval import ClipLandmarkIndex, LandmarkIndex
    cache_root = ROOT/'cache'
    files = []
    total = 0
    for path in cache_root.rglob('*'):
        if not path.is_file() or path.suffix == '.keep' or path.name.startswith('retrieval.sqlite3'):
            continue
        try:
            stat = path.stat()
        except FileNotFoundError:
            continue
        if path.name.startswith('clip-landmarks.sqlite3'):
            total += stat.st_size  # bounded separately; never unlink an active database
            continue
        if path.parent == cache_root/'meta' and stat.st_mtime <= now-META_TTL:
            path.unlink(missing_ok=True)
            continue
        files.append((stat.st_mtime, stat.st_size, path))
        total += stat.st_size
    for _, size, p in sorted(files):
        if total<=CACHE_BYTES:break
        if p.suffix=='.npz' and p.with_suffix('.keep').exists():continue
        total-=size;p.unlink(missing_ok=True)

    # Both indexes can be unavailable without interrupting job processing.
    for prune in (LandmarkIndex(cache_root).prune, lambda: ClipLandmarkIndex(cache_root).prune(now)):
        try:prune()
        except (OSError, sqlite3.Error):pass
