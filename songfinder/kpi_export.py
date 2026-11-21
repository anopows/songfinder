"""Export aggregate counters without exposing an HTTP endpoint."""
import argparse
from collections import Counter
from datetime import datetime, timezone
import shutil
import time
from . import kpi, store, telemetry

VERDICTS = frozenset(('exact', 'probable', 'unconfirmed', 'none', 'related', 'tune',
                      'unavailable', 'timeout', 'error', 'cancelled', 'upload_expired'))
ABANDONED = ('cancelled', 'upload_expired')
CACHE_ROUTES = {store.AUDIO_HASH_ROUTE: 'cache.hit.hash', 'cached clip landmarks': 'cache.hit.clip_landmark'}


def provider_calls(report, provider, legacy_key):
    recognition = report.get('recognition')
    stats = recognition.get(provider) if isinstance(recognition, dict) else None
    calls = stats.get('calls') if isinstance(stats, dict) else None
    if type(calls) is not int or calls < 0:
        calls = report.get(legacy_key)
    return calls if type(calls) is int and calls > 0 else 0


def hourly_counts(con, now):
    """Reconstruct fixed-name counters from the last 48 UTC hour buckets."""
    current = int(now // 3600)
    buckets = {hour: Counter() for hour in range(current - 47, current + 1)}
    cutoff = now - 48 * 3600
    rows = con.execute('''
        SELECT created, updated, finished, started, status, mode, size, received,
               (audio_id = id OR audio_id = '') AS original, result, report, feedback
        FROM jobs
        WHERE created >= ? OR finished >= ?
           OR (finished IS NULL AND status = 'done' AND updated >= ?)
    ''', (cutoff, cutoff, cutoff))
    for row in rows:
        created, updated, finished, started, status, mode, size, received, original, result, report, feedback = row
        verdict = None
        if status == 'done':
            result = telemetry.json_object(result)
            verdict = result.get('verdict')
            verdict = verdict.lower() if isinstance(verdict, str) else 'other'
            if verdict not in VERDICTS:
                verdict = 'other'
            # The expiry path historically kept the public verdict 'error'.
            if verdict == 'error' and result.get('message') == 'The upload stopped for too long. Please choose the file again.':
                verdict = 'upload_expired'

        reserved = buckets.get(int(created // 3600))
        if reserved is not None and created <= now and original:
            reserved['clip.reserved'] += 1
            # A cancellation before processing has no durable queue marker.
            queued_before_finish = started is not None or (received >= size and verdict not in ABANDONED)
            if status in ('queued', 'working') or (status == 'done' and queued_before_finish):
                reserved['clip.queued'] += 1

        if verdict is None:
            continue
        end = finished if finished is not None else updated
        bucket = buckets.get(int(end // 3600))
        if bucket is None or end > now:
            continue
        bucket[f'job.done.{verdict}'] += 1
        if verdict not in ABANDONED:
            if mode in ('fast', 'deep'):
                bucket[f'job.mode.{mode}'] += 1
            if finished is not None and started is not None:
                bound = next((b for b in kpi.BOUNDS if finished - started <= b), 'inf')
                bucket[f'process_s.le.{bound}'] += 1

        report = telemetry.json_object(report)
        for provider, legacy in (('shazam', 'fingerprints_sent'), ('audd', 'audd_calls')):
            calls = provider_calls(report, provider, legacy)
            if calls:
                bucket[f'budget.{provider}'] += calls
        issues = report.get('provider_issues')
        if isinstance(issues, list):
            for kind in ('throttled', 'budget'):
                if any(issue == f'shazam:{kind}' or (isinstance(issue, dict) and
                       issue.get('source') == 'shazam' and issue.get('kind') == kind) for issue in issues):
                    bucket[f'shazam.{kind}'] += 1
        route = report.get('route')
        if isinstance(route, str) and route in CACHE_ROUTES:
            bucket[CACHE_ROUTES[route]] += 1
        if feedback in ('yes', 'no'):
            bucket[f'feedback.{feedback}'] += 1

    return {datetime.fromtimestamp(hour * 3600, timezone.utc).strftime('%Y-%m-%dT%H'): dict(counts)
            for hour, counts in buckets.items()}

def main():
    parser=argparse.ArgumentParser(); parser.add_argument('path'); args=parser.parse_args()
    store.init(); now=time.time()
    with store.db() as c:
        c.execute('BEGIN')
        gauges={}
        gauges['queue']=c.execute("SELECT count(*) FROM jobs WHERE status IN ('queued','working')").fetchone()[0]
        gauges['uploading']=c.execute("SELECT count(*) FROM jobs WHERE status='uploading'").fetchone()[0]
        gauges['jobs_retained']=c.execute('SELECT count(*) FROM jobs').fetchone()[0]
        heartbeat=c.execute("SELECT value FROM meta WHERE key='worker_heartbeat'").fetchone()
        gauges['worker_heartbeat_age_s']=max(0,int(now-float(heartbeat[0]))) if heartbeat else None
        gauges['queue_limit']=store.MAX_WAITING
        for service in store.BUDGET_DEFAULTS:
            gauges['budget_cap.'+service]=store.budget_cap(service)
            gauges['budget_used.'+service]=0
            gauges['budget_blocked.'+service]=0
            gauges['budget_blocked_until.'+service]=None
        for row in c.execute('SELECT * FROM service_budget'):
            if row['service'] not in ('shazam','audd'): continue
            gauges['budget_used.'+row['service']]=row['used'] if row['day']==int(now//86400) else 0
            gauges['budget_blocked.'+row['service']]=int(row['blocked_until']>now)
            gauges['budget_blocked_until.'+row['service']]=row['blocked_until'] if row['blocked_until']>now else None
        gauges['disk_free_bytes']=shutil.disk_usage(store.ROOT).free
        payload=kpi.export(c,'songfinder',gauges)
        payload['generated']=int(now)
        payload['hours']=hourly_counts(c,now)
    kpi.write_json(args.path,payload)

if __name__=='__main__': main()
