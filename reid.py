"""Daily appearance samples. Appearance alone never writes an attendance event."""
import hashlib
import urllib.request
from array import array

MODEL = 'osnet_x0_25_msmt17.onnx'
SHA256 = 'e78604f4ccda49b8f41cd0f8f7303800ce75d2361895ebb0729513c1bf53d277'


class Encoder:
    def __init__(self, directory):
        import onnxruntime as ort
        path = directory / MODEL
        if not path.exists() or hashlib.sha256(path.read_bytes()).hexdigest() != SHA256:
            for host in ('huggingface.co', 'hf-mirror.com'):
                url = f'https://{host}/anriha/osnet_x0_25_msmt17/resolve/main/{MODEL}'
                try:
                    with urllib.request.urlopen(url, timeout=45) as response:
                        data = response.read(2000000)
                    if hashlib.sha256(data).hexdigest() == SHA256:
                        tmp = path.with_suffix('.part')
                        tmp.write_bytes(data)
                        tmp.replace(path)
                        break
                except OSError:
                    continue
            else:
                raise ValueError('OSNet 下载或校验失败')
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        self.session = ort.InferenceSession(str(path), options, providers=['CPUExecutionProvider'])
        self.input = self.session.get_inputs()[0]

    def encode(self, crop):
        import cv2
        import numpy as np
        batch, channels, height, width = self.input.shape
        height = height if isinstance(height,int) else 256
        width = width if isinstance(width,int) else 128
        image = cv2.resize(crop, (width,height))[:,:,::-1].astype(np.float32)/255
        image -= np.array([.485,.456,.406],dtype=np.float32)
        image /= np.array([.229,.224,.225],dtype=np.float32)
        tensor = np.ascontiguousarray(image.transpose(2,0,1)[None])
        if isinstance(batch,int) and batch > 1:
            tensor = np.repeat(tensor,batch,axis=0)
        features = self.session.run(None,{self.input.name:tensor})[0][0].flatten()
        norm = np.linalg.norm(features)
        if not np.isfinite(norm) or norm < 1e-8:
            return None
        return (features/norm).astype(np.float32).tobytes()


def setup(db):
    db.execute('''CREATE TABLE IF NOT EXISTS outfits(
        id INTEGER PRIMARY KEY AUTOINCREMENT, person, stamp TEXT, vector BLOB, image BLOB)''')
    db.execute('CREATE INDEX IF NOT EXISTS outfit_person ON outfits(person,stamp)')


def prune(db, day):
    db.execute('DELETE FROM outfits WHERE stamp<?',(day,))


def save(db, person, stamp, vector, image):
    db.execute('INSERT INTO outfits(person,stamp,vector,image) VALUES(?,?,?,?)',
               (person,stamp,vector,image))
    db.execute('''DELETE FROM outfits WHERE person=? AND id NOT IN
        (SELECT id FROM outfits WHERE person=? ORDER BY id DESC LIMIT 5)''',(person,person))


def choose(db, stamp, vector, visible):
    latest = dict(db.execute('''SELECT name,kind FROM events WHERE stamp>=? AND stamp<=?
                               ORDER BY stamp,rowid''',(stamp[:10],stamp)))
    scores = {}
    query = array('f',vector)
    rows = db.execute('''SELECT o.person,o.vector,o.id FROM outfits o
        JOIN faces f ON f.name=o.person WHERE o.stamp>=? AND o.stamp<=?
        AND typeof(o.person)='text' ''',(stamp[:10],stamp))
    for name, blob, sample in rows:
        if len(blob)!=len(vector):
            continue
        score = sum(a*b for a,b in zip(query,array('f',blob)))
        scores[name] = max(scores.get(name,(-2,0)),(score,sample))
    ranked = sorted(scores.items(),key=lambda entry:entry[1][0],reverse=True)
    if not ranked:
        return None
    name,(score,sample) = ranked[0]
    # Keep excluded people as competitors: never promote a weaker lookalike.
    if name in visible or latest.get(name)!='in' or score<.72:
        return None
    if len(ranked)>1 and score-ranked[1][1][0]<.08:
        return None
    return name,round(score,3),sample


class Gallery:
    def __init__(self, encoder):
        self.encoder = encoder
        self.last = {}
        self.day = None

    def prepare(self, frame, bodies, tracked, observations, blocked, stamp, now, threshold):
        import cv2
        if stamp[:10]!=self.day:
            self.day = stamp[:10]
            self.last.clear()
        visible = {v[0] for v in observations.values()}
        visible.update(owner for _,owner,_,_ in tracked if owner is not None)
        samples, queries = [], {}
        height,width = frame.shape[:2]
        for tid,owner,score,kind in tracked:
            if tid in blocked:
                continue
            left,top,right,bottom = bodies[tid]
            if bottom-top<120 or right-left<40 or min(left,top,width-right,height-bottom)<2:
                continue
            if not 1.35 < (bottom-top)/(right-left) < 5:
                continue
            query = kind=='out' and owner is None and tid not in observations
            if not query:
                if owner is None or tid not in observations or now-self.last.get(owner,-100)<1:
                    continue
                if isinstance(owner,str) and score<max(.60,threshold):
                    continue
            crop = frame[top:bottom,left:right]
            vec = self.encoder.encode(crop)
            if vec is None:
                continue
            if query:
                queries[tid] = vec
            else:
                scale = min(1,270/(bottom-top))
                thumb = cv2.resize(crop,None,fx=scale,fy=scale)
                samples.append((owner,vec,cv2.imencode('.jpg',thumb)[1].tobytes()))
                self.last[owner] = now
        return samples, queries, visible

    def apply(self, db, stamp, samples, queries, visible):
        for owner,vec,image in samples:
            save(db,owner,stamp,vec,image)
        suggestions = {}
        for tid,vec in queries.items():
            match = choose(db,stamp,vec,visible)
            if match:
                suggestions[tid] = match
        # Simultaneous exits cannot both claim the same employee.
        names = [entry[0] for entry in suggestions.values()]
        return {tid:item for tid,item in suggestions.items() if names.count(item[0])==1}
