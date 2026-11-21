"""One bounded search process. Parent kills its entire process group at deadline."""
import json, os, sys, time
from . import store, recognise, budget
from .service import identify_clip, Options
from .presentation import STEPS, _summarise

def wait_for_recognition_slot(service, deadline):
    # Cooldowns belong to later jobs; do not spend this search waiting them out.
    gap = recognise.MIN_GAP_S if service == 'shazam' else 2
    while time.monotonic() < deadline:
        budget.check()
        delay = store.budget_delay(service, store.budget_cap(service), gap)
        if delay < 0 or delay > gap or time.monotonic()+delay > deadline:
            return False
        if delay == 0:
            return True
        budget.sleep(min(delay, 1))
    return False


def main(jid):
    job=store.get(jid)
    mode=job.get('mode') or 'deep'
    limit_s=45 if mode=='fast' else 320
    deadline=time.monotonic()+limit_s
    gate = lambda service: wait_for_recognition_slot(service, deadline)
    recognise.REQUEST_GATE=gate;recognise.REQUEST_BLOCK=store.block
    def event(e):
        line=e.get('detail','')
        for pattern,text in STEPS:
            if pattern.search(line):store.event(jid,text);break
    def result(report):
        store.update(jid,result=json.dumps(_summarise(report)),report=json.dumps(report))
    raw_sources=os.environ.get('SONGFINDER_SOURCES','bandcamp,archive,deezer,itunes')
    sources=tuple(s.strip() for s in raw_sources.split(',') if s.strip())
    opts=Options(cache_dir=str(store.ROOT/'cache'),sources=sources,mode=mode,
                 shazam_calls=1 if mode=='fast' else 3,audd_calls=1 if mode=='fast' else 2,
                 seconds=limit_s,index=False,shazam_speed_calls=2)
    try:
        identify_clip(store.ROOT/'audio'/f"{job['audio_id']}.m4a",title=job['hint'] or None,artist=job['artist'] or None,options=opts,on_event=event,on_result=result)
    except TimeoutError:
        current=json.loads(store.get(jid)['result'])
        if current.get('verdict') not in ('exact','probable','tune','unconfirmed'):
            current={'verdict':'timeout','message':'We reached the search time limit. Add a title or performer and try again.'}
        store.update(jid,result=json.dumps(current),error='Search time limit reached')

if __name__=='__main__':main(sys.argv[1])
