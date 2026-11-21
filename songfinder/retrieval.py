"""Lossy landmark retrieval; every returned reference still needs audio verification.

Reference triplets propose recordings for full audio verification. The separate
clip index can only reuse an unconfirmed recognizer lead.
"""
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from contextlib import closing
import hashlib, json, os, sqlite3, time
from pathlib import Path
import numpy as np
from . import budget
from scipy.ndimage import maximum_filter
from .features import BPO, FPS, FEATURE_VERSION

VERSION='triplet-v1:'+FEATURE_VERSION
MAX_HASH_POSTINGS = 256
MAX_QUERY_HASH_ANCHORS = 64
CLIP_VERSION = 'pair-v1:' + FEATURE_VERSION
CLIP_TTL = 30 * 86400
CLIP_LIMIT = 512
CLIP_ROUTE = 'cached clip landmarks'

def landmarks(f, expand=False):
    peaks=[]
    # Four prominent local peaks per second, independent of absolute loudness.
    maxima=(f==maximum_filter(f,size=(5,7))) & (f>.08)
    for a in range(0,f.shape[1],FPS):
        band,t=np.where(maxima[:,a:a+FPS]);amp=f[band,t+a]
        for i in np.argsort(amp)[-4:]:peaks.append((int(t[i]+a),int(band[i]),float(amp[i])))
    peaks.sort()
    for i,(ta,fa,_) in enumerate(peaks):
        nearby=[]
        for j in range(i+1, len(peaks)):
            tb,fb,amp = peaks[j]
            if tb-ta>3*FPS:break
            if 2<tb-ta and abs(fb-fa)<48:nearby.append((tb,fb,amp))
        ends=sorted((p for p in nearby if p[0]-ta>=FPS//2),key=lambda p:p[2],reverse=True)[:2]
        for tc,fc,_ in ends:
            middle=sorted((p for p in nearby if p[0]<tc),key=lambda p:p[2],reverse=True)[:2]
            for tb,fb,_ in middle:
                df1=round((fb-fa)*12/BPO)+32;df2=round((fc-fa)*12/BPO)+32
                ratio=round((tb-ta)/(tc-ta)*31)
                for r in range(max(0,ratio-1),min(31,ratio+1)+1) if expand else (ratio,):
                    yield (df1<<14 | df2<<6 | r,ta,fa,tc-ta)


def bounded_postings(con, statement, query, cap):
    """Probe each indexed hash at most cap + 1 times and ignore stop hashes."""
    cursor = con.cursor()
    for h, anchors in query.items():
        budget.check()
        if len(anchors) > MAX_QUERY_HASH_ANCHORS:
            continue
        rows = cursor.execute(statement, (h, cap + 1)).fetchall()
        if rows and len(rows) <= cap:
            yield h, anchors, rows

class LandmarkIndex:
    def __init__(self,root):self.root=Path(root);self.path=self.root/'retrieval.sqlite3'
    def connect(self):
        con=sqlite3.connect(self.path,timeout=20)
        con.execute('PRAGMA foreign_keys=ON');return con
    def init(self):
        with closing(self.connect()) as c, c:
            c.executescript('''PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS recordings(id INTEGER PRIMARY KEY, key TEXT UNIQUE, meta TEXT, version TEXT);
            CREATE TABLE IF NOT EXISTS hashes(h INTEGER, recording INTEGER REFERENCES recordings(id) ON DELETE CASCADE,t INTEGER,f INTEGER,dt INTEGER);
            CREATE INDEX IF NOT EXISTS hash_lookup ON hashes(h);
            CREATE INDEX IF NOT EXISTS hash_recording ON hashes(recording);
            ''')
    def put(self,key,f,meta):
        rows=list(landmarks(f));self.init()
        with closing(self.connect()) as c,c:
            c.execute('DELETE FROM recordings WHERE key=?',(key,))
            rid=c.execute('INSERT INTO recordings(key,meta,version) VALUES (?,?,?)',(key,json.dumps(meta),VERSION)).lastrowid
            c.executemany('INSERT INTO hashes VALUES (?,?,?,?,?)',((h,rid,t,b,dt) for h,t,b,dt in rows))
    def prune(self,live_keys=None):
        if not self.path.exists():return
        with closing(self.connect()) as c,c:
            c.execute('BEGIN IMMEDIATE')
            for key, in c.execute('SELECT key FROM recordings').fetchall():
                digest=hashlib.sha1(key.encode()).hexdigest()
                path=self.root/digest[:2]/(digest+'.npz')
                if not path.is_file():c.execute('DELETE FROM recordings WHERE key=?',(key,))

    def shortlist(self,f,limit=12):
        if not self.path.exists():return []
        query=defaultdict(list)
        for h,t,b,dt in landmarks(f,expand=True):query[h].append((t,b,dt))
        votes=defaultdict(Counter)
        with closing(self.connect()) as c:
            c.execute('BEGIN')
            postings = 'SELECT recording,t,f,dt FROM hashes WHERE h=? LIMIT ?'
            for _, anchors, rows in bounded_postings(c, postings, query, MAX_HASH_POSTINGS):
                for rid,t,b,dt in rows:
                    for qt,qb,qdt in anchors:
                        rate=dt/qdt
                        if not .69<=rate<=1.42 or abs(b-qb)>18:continue
                        votes[rid][(round(rate/.025),round((t-rate*qt)/FPS/.6))]+=1
            scored=[]
            for rid,bins in votes.items():
                (r,o),n=bins.most_common(1)[0]
                scored.append((n+bins[(r,o-1)]+bins[(r,o+1)],rid))
            out=[]
            for n,rid in sorted(scored,reverse=True)[:limit]:
                row=c.execute('SELECT meta FROM recordings WHERE id=? AND version=?',(rid,VERSION)).fetchone()
                if row and n>=2:out.append(json.loads(row[0]))
            return out


def clip_landmarks(f, *, query=False):
    """Hash short peak pairs. Only anchor frame numbers accompany stored hashes."""
    # Key the low-entropy pairs on hosted sites so a cache copy alone cannot
    # be used to enumerate original frequency and delay buckets.
    secret = os.environ.get('SONGFINDER_SESSION_SECRET')
    key = hashlib.sha256(secret.encode()).digest() if secret else b''
    mask = (f == maximum_filter(f, size=(5, 7))) & (f > .13)
    frames, bands = np.where(mask.T)
    strength = f[bands, frames]
    starts = np.searchsorted(frames, frames + 6)
    ends = np.searchsorted(frames, frames + 36)
    for i, (start, first, lo, hi) in enumerate(zip(frames, bands, starts, ends)):
        if i % 64 == 0:
            budget.check()
        for j in np.argsort(strength[lo:hi])[-4:] + lo:
            delta = int(frames[j] - start)
            # A one-frame perturbation may put the pair in an adjacent time bucket.
            delays = {(delta-1)//2, delta//2, (delta+1)//2} if query else (delta//2,)
            for delay in delays:
                packed = bytes((int(first)//2, int(bands[j])//2, delay))
                yield hashlib.blake2b(packed, key=key, person=b'sf-clip-pair-v1', digest_size=8).digest(), int(start)


class ClipLandmarkIndex:
    def __init__(self, root):
        self.path = Path(root) / 'clip-landmarks.sqlite3'

    def connect(self):
        con = sqlite3.connect(self.path, timeout=.25)
        con.execute('PRAGMA foreign_keys=ON')
        return con

    def put(self, f, track):
        rows = sorted(set(clip_landmarks(f)))
        if len({frame for _, frame in rows}) < 12:
            return
        meta = json.dumps(track, sort_keys=True)
        fingerprint = hashlib.sha256(meta.encode() + b''.join(
            h + frame.to_bytes(4, 'big') for h, frame in rows)).digest()
        now = time.time()
        with closing(self.connect()) as con, con:
            con.executescript('''PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS clips(
                    id INTEGER PRIMARY KEY, fingerprint BLOB UNIQUE,
                    created REAL NOT NULL, version TEXT NOT NULL, track TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS hashes(
                    h BLOB NOT NULL, clip INTEGER REFERENCES clips(id) ON DELETE CASCADE,
                    t INTEGER NOT NULL);
                CREATE INDEX IF NOT EXISTS clip_hash_lookup ON hashes(h);
                CREATE INDEX IF NOT EXISTS clip_hash_owner ON hashes(clip);
            ''')
            con.execute('BEGIN IMMEDIATE')
            self._prune(con, now)
            cursor = con.execute('INSERT OR IGNORE INTO clips(fingerprint,created,version,track) VALUES(?,?,?,?)',
                                 (fingerprint, now, CLIP_VERSION, meta))
            if cursor.rowcount:
                con.executemany('INSERT INTO hashes VALUES (?,?,?)',
                                ((h, cursor.lastrowid, t) for h, t in rows))
                self._prune(con, now)

    @staticmethod
    def _prune(con, now):
        con.execute('DELETE FROM clips WHERE created<=? OR version!=?', (now-CLIP_TTL, CLIP_VERSION))
        con.execute('''DELETE FROM clips WHERE id IN
                    (SELECT id FROM clips ORDER BY created DESC, id DESC LIMIT -1 OFFSET ?)''', (CLIP_LIMIT,))

    def prune(self, now):
        if self.path.is_file():
            with closing(self.connect()) as con, con:
                con.execute('BEGIN IMMEDIATE')
                self._prune(con, now)

    def lookup(self, f):
        if not self.path.is_file():
            return None
        with closing(self.connect()) as con:
            con.execute('BEGIN')
            live = dict(con.execute('SELECT id,track FROM clips WHERE version=? AND created>?',
                                    (CLIP_VERSION, time.time()-CLIP_TTL)))
            if not live:
                return None
            query = defaultdict(set)
            for h, frame in clip_landmarks(f, query=True):
                query[h].add(frame)
            votes = defaultdict(lambda: defaultdict(set))
            postings = 'SELECT clip,t FROM hashes WHERE h=? LIMIT ?'
            for h, anchors, rows in bounded_postings(con, postings, query, 64):
                for clip, t in rows:
                    if clip in live:
                        for qt in anchors:
                            votes[clip][round((t-qt)/2)].add((qt, h))

        expected = sorted({t for anchors in query.values() for t in anchors})
        matches = {}
        for clip, offsets in votes.items():
            budget.check()
            best = 0
            for offset in sorted(offsets, key=lambda o: len(offsets[o]), reverse=True)[:3]:
                aligned = offsets[offset] | offsets.get(offset-1, set()) | offsets.get(offset+1, set())
                frames = {frame for frame, _ in aligned}
                if len(frames) < 12 or max(frames)-min(frames) < 4*FPS:
                    continue
                if len({h for _, h in aligned}) < 12 or len({t//FPS for t in frames}) < 4:
                    continue
                # Estimate how much of the query's landmark activity supports this offset.
                support = bisect_right(expected, max(frames)) - bisect_left(expected, min(frames))
                if len(frames) >= .25 * support:
                    best = max(best, len(frames))
            if best:
                track = json.loads(live[clip])
                identity = (track['artist'].casefold(), track['title'].casefold())
                if identity not in matches or best > matches[identity][0]:
                    matches[identity] = (best, track)
        ranked = sorted(matches.values(), key=lambda item: item[0], reverse=True)
        if ranked and (len(ranked) == 1 or ranked[0][0] >= 2 * ranked[1][0]):
            return ranked[0][1]
        return None

def rebuild(root):
    """Explicit maintenance operation, outside the request's time budget."""
    from .cache import FeatureCache
    cache=FeatureCache(str(root));idx=LandmarkIndex(root);count=0;idx.init()
    live=set()
    for meta in cache.entries():
        hit=cache.get(meta['key'])
        if not hit:continue
        idx.put(meta['key'],hit[0],meta);live.add(meta['key']);count+=1
        if count%100==0:print(f'Indexed {count} references',flush=True)
    idx.prune()
    print(f'Indexed {count} references',flush=True)

if __name__=='__main__':
    import sys
    rebuild(sys.argv[1])
