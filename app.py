import os
os.environ['OPENCV_FFMPEG_CAPTURE_OPTIONS'] = 'rtsp_transport;tcp'
os.environ['OPENCV_LOG_LEVEL'] = 'SILENT'
import threading, sqlite3, time, urllib.request, webbrowser
from pathlib import Path
from datetime import datetime, timezone, timedelta
from urllib.parse import urlsplit
from crossing import Crossing
import candidates
import attendance
from flask import Flask, request, abort, send_file, Response

root = Path(__file__).resolve().parent
data = root / 'local'
data.mkdir(mode=0o700, exist_ok=True)
app = Flask(__name__)
app.config['MAX_CONTENT_LENGTH'] = 16000000
lock = threading.RLock()
engine = threading.Lock()
db = sqlite3.connect(data/'door.db', check_same_thread=False)
db.executescript('''CREATE TABLE IF NOT EXISTS faces(name TEXT PRIMARY KEY, vec BLOB);
CREATE TABLE IF NOT EXISTS events(name TEXT, stamp TEXT, score REAL);''')
candidates.setup(db)
state = dict(status='待连接', live=False, active=False, direction='down', line=55, threshold=0.52, seen=[])
state.update(dict(db.execute('SELECT key,value FROM preferences')))
gate = Crossing()
seen_today = set()
picture = None
generation = 0
models = None
origin = 'http://127.0.0.1:8765'

@app.before_request
def local_only():
    if request.host != '127.0.0.1:8765':
        abort(403)
    if request.method == 'POST' and request.headers.get('Origin') != origin:
        abort(403)

@app.after_request
def private(response):
    response.headers['Cache-Control'] = 'no-store'
    response.headers['X-Frame-Options'] = 'DENY'
    return response

def load():
    global models, cv, np
    if models:
        return
    import cv2 as cv
    import numpy as np
    paths = []
    for family, version, minimum in [('face_detection_yunet','2023mar',200000),('face_recognition_sface','2021dec',30000000)]:
        filename = family+'_'+version+'.onnx'
        path = data/filename
        if not path.exists() or path.stat().st_size < minimum:
            temp = path.with_suffix('.part')
            for base in ['https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/'+family+'/',
                         'https://huggingface.co/opencv/'+family+'/resolve/main/']:
                try:
                    with urllib.request.urlopen(base+filename, timeout=30) as response:
                        temp.write_bytes(response.read())
                    if temp.stat().st_size >= minimum:
                        temp.replace(path)
                        break
                except OSError:
                    continue
            else:
                raise RuntimeError('模型下载失败')
        paths.append(str(path))
    models = (cv.FaceDetectorYN.create(paths[0],'',(320,320),0.82), cv.FaceRecognizerSF.create(paths[1],''))

def detect(frame):
    detector, recognizer = models
    detector.setInputSize(frame.shape[1::-1])
    rows = detector.detect(frame)[1]
    result = []
    for row in ([] if rows is None else rows):
        crop = recognizer.alignCrop(frame,row)
        vec = recognizer.feature(crop).flatten()
        result.append((row[:4].astype(int).tolist(), vec / max(np.linalg.norm(vec),1e-8)))
    return result

def shrink(frame):
    scale = min(1,1280/max(frame.shape[:2]))
    return cv.resize(frame,None,fx=scale,fy=scale) if scale < 1 else frame

@app.get('/')
def home():
    return send_file(root/'DoorLog.html')

@app.get('/state')
def status():
    with lock:
        return dict(state, pending=db.execute('SELECT id,first_seen,samples FROM pending WHERE samples>=3 ORDER BY id DESC').fetchall(),
                    people=[r[0] for r in db.execute('SELECT name FROM faces ORDER BY name')],
                    events=db.execute('SELECT * FROM events ORDER BY stamp DESC,rowid DESC LIMIT 200').fetchall())

@app.get('/attendance')
def daily():
    now = datetime.now(timezone(timedelta(hours=8))).replace(tzinfo=None)
    day = request.args.get('day',now.date().isoformat())
    minutes = request.args.get('minutes',30,type=int)
    if not 1<=minutes<=1440:
        abort(400)
    try:
        with lock:
            return dict(rows=attendance.report(db,day,minutes,now))
    except (ValueError, OverflowError):
        abort(400)


@app.get('/frame')
def frame():
    with lock:
        return Response(picture or b'',status=200 if picture else 204,mimetype='image/jpeg')

@app.post('/enroll')
def enroll():
    name = request.form.get('name','').strip()
    if not name or len(name)>24 or name=='未确认':
        return '请填写有效姓名',400
    try:
        raw = request.files['photo'].read()
        with engine:
            load()
            img = cv.imdecode(np.frombuffer(raw,np.uint8),cv.IMREAD_COLOR)
            if img is None:
                return '请使用 JPG 或 PNG 照片',400
            faces = detect(shrink(img))
    except Exception:
        return '加载失败，请检查联网、模型和照片格式',400
    if len(faces)!=1 or min(faces[0][0][2:])<80:
        return '需要一张清晰、单人、面部足够大的照片',400
    with lock, db:
        if db.execute('SELECT 1 FROM faces WHERE name=?',(name,)).fetchone():
            return '姓名已存在，请先删除旧档案或使用不同姓名',400
        db.execute('INSERT INTO faces VALUES(?,?)',(name,faces[0][1].tobytes()))
    return '已录入'

@app.post('/remove')
def remove():
    with lock, db:
        db.execute('DELETE FROM faces WHERE name=?',(request.json['name'],))
        gate.tracks.clear()
    return '已删除人脸档案，历史记录保留'

@app.post('/clear')
def clear():
    with lock, db:
        db.execute('DELETE FROM events')
        db.execute('DELETE FROM arrivals')
        db.execute('DELETE FROM sightings')
        gate.tracks.clear()
        gate.last.clear()
        seen_today.clear()
    return '记录已清空'

@app.post('/settings')
def settings():
    p = request.json
    if p['direction'] not in ('down','up','left','right') or not 10<=p['line']<=90 or not .35<=p['threshold']<=.85:
        abort(400)
    with lock, db:
        changes = {key:p[key] for key in ('direction','line','threshold')}
        db.executemany('INSERT OR REPLACE INTO preferences VALUES(?,?)',changes.items())
        state.update(changes)
        gate.tracks.clear()
    return '已应用'

@app.get('/portrait/<int:pid>')
def portrait(pid):
    with lock:
        row = db.execute('SELECT photo FROM pending WHERE id=? AND samples>=3',(pid,)).fetchone()
        if not row:
            abort(404)
        return Response(row[0], mimetype='image/jpeg')


@app.post('/tag')
def tag():
    pid = int(request.json['id'])
    name = request.json['name'].strip()
    if not name or len(name)>24 or name=='未确认':
        return '请填写有效姓名',400
    with lock:
        try:
            candidates.label(db,pid,name)
        except ValueError as error:
            return str(error),409
        if pid in gate.tracks:
            gate.tracks[name] = gate.tracks.pop(pid)
        if pid in gate.last:
            gate.last[name] = gate.last.pop(pid)
    return '已建档，历史进入记录已关联'


@app.post('/discard')
def discard():
    with lock, db:
        candidates.discard(db,int(request.json['id']))
    return '已移除抓拍'


def capture(frame,box,vec,stamp,used):
    x,y,w,h = box
    if min(w,h)<65:
        return None
    crop = frame[max(0,y):y+h,max(0,x):x+w]
    if crop.size==0:
        return None
    gray = cv.cvtColor(cv.resize(crop,(112,112)),cv.COLOR_BGR2GRAY)
    quality = cv.Laplacian(gray,cv.CV_64F).var()
    if quality<28 or not 30<gray.mean()<230:
        return None
    rows = db.execute('SELECT id,vec,samples,quality FROM pending').fetchall()
    scores = [(float(vec@np.frombuffer(ref,np.float32)),pid) for pid,ref,_,_ in rows]
    pid = candidates.match(scores,max(.53,state['threshold']))
    if pid in used or (pid is None and scores and max(scores)[0]>=max(.53,state['threshold'])):
        return None
    if pid is not None:
        _,_,samples,best = next(r for r in rows if r[0]==pid)
        if samples>=3 or quality<=best:
            if samples<3:
                db.execute('UPDATE pending SET samples=samples+1 WHERE id=?',(pid,))
            return pid
    pad = w//5
    face = frame[max(0,y-pad):y+h+pad,max(0,x-pad):x+w+pad]
    photo = cv.imencode('.jpg',cv.resize(face,(180,200)))[1].tobytes()
    if pid is not None:
        db.execute('UPDATE pending SET samples=samples+1,quality=?,photo=?,vec=? WHERE id=?',
                   (quality,photo,vec.tobytes(),pid))
        return pid
    if len(rows)>=200:
        old = db.execute('SELECT id FROM pending WHERE samples<3 ORDER BY id LIMIT 1').fetchone()
        if not old:
            return None
        candidates.discard(db,old[0])
    return db.execute('INSERT INTO pending(vec,photo,first_seen,samples,quality) VALUES(?,?,?,1,?)',
                      (vec.tobytes(),photo,stamp,quality)).lastrowid


def analyse(frame, faces, now, stamp):
    global picture
    h,w = frame.shape[:2]
    known = [(n,np.frombuffer(v,np.float32)) for n,v in db.execute('SELECT * FROM faces')]
    original = frame.copy()
    used = set()
    seen = []
    for (x,y,bw,bh),vec in faces:
        scores = sorted(((float(vec@ref),name) for name,ref in known),reverse=True)
        score,name = scores[0] if scores else (0,'')
        valid = (min(bw,bh)>=55 and score>=state['threshold'] and name not in used
                 and (len(scores)<2 or score-scores[1][0]>=0.06))
        identity = name if valid else None
        if not valid and (not scores or score<state['threshold']):
            with db:
                identity = capture(original,(x,y,bw,bh),vec,stamp,used)
        if identity is not None:
            used.add(identity)
            direction = state['direction']
            pos = (x+bw/2)/w if direction in ('left','right') else (y+bh/2)/h
            dist = (pos-state['line']/100)*(-1 if direction in ('left','up') else 1)
            key = (identity,stamp[:10])
            if key not in seen_today:
                with db:
                    db.execute('INSERT OR IGNORE INTO sightings VALUES(?,?,?)',(*key,stamp))
                seen_today.add(key)
            kind = gate.update(identity,dist,now)
            if kind:
                with db:
                    if valid:
                        db.execute('INSERT INTO events(name,stamp,score,kind) VALUES(?,?,?,?)',(name,stamp,round(score,3),kind))
                    else:
                        db.execute('INSERT INTO arrivals(id,stamp,kind) VALUES(?,?,?)',(identity,stamp,kind))
        color = (155,230,60) if valid else (40,180,255)
        cv.rectangle(frame,(x,y),(x+bw,y+bh),color,2)
        cv.putText(frame,str(len(seen)+1),(x,max(18,y-5)),0,.65,color,2)
        seen.append(name+' · '+format(score,'.2f') if valid else (f'待标注 #{identity}' if identity else '未确认'))
    picture = cv.imencode('.jpg',frame,[cv.IMWRITE_JPEG_QUALITY,80])[1].tobytes()
    state.update(status='实时监看',live=True,seen=seen)

def stream(url,token):
    global picture
    try:
        with engine:
            load()
    except Exception:
        with lock:
            if token==generation:
                state.update(status='模型加载失败，请检查网络后重试',active=False)
        return
    while token==generation:
        cap = None
        reader = None
        stop = threading.Event()
        try:
            with lock:
                if token!=generation: return
                state.update(status='正在连接')
            cap = cv.VideoCapture(url,cv.CAP_FFMPEG,[cv.CAP_PROP_OPEN_TIMEOUT_MSEC,6000,cv.CAP_PROP_READ_TIMEOUT_MSEC,4000])
            if not cap.isOpened(): raise IOError()
            latest = [None]
            def read(camera,slot):
                while token==generation and not stop.is_set():
                    ok,img = camera.read()
                    if not ok: break
                    slot[0] = (time.monotonic(),img,datetime.now(timezone(timedelta(hours=8))).strftime('%Y-%m-%d %H:%M:%S'))
            reader = threading.Thread(target=read,args=(cap,latest),daemon=True)
            reader.start()
            while reader.is_alive() and token==generation:
                item = latest[0]
                if item is None:
                    time.sleep(.02)
                    continue
                latest[0] = None
                now,img,stamp = item
                img = shrink(img)
                with engine:
                    faces = detect(img)
                with lock:
                    if token!=generation: break
                    analyse(img,faces,now,stamp)
                time.sleep(.06)
        except Exception:
            pass
        finally:
            if cap is not None:
                stop.set()
                if reader and reader.is_alive():
                    reader.join()
                cap.release()
        with lock:
            if token!=generation: return
            picture=None
            gate.tracks.clear()
            state.update(status='连接中断，5 秒后重试',live=False,seen=[])
        time.sleep(5)

@app.post('/camera')
def camera():
    global generation,picture
    url=request.json.get('url','').strip()
    if url and (urlsplit(url).scheme!='rtsp' or urlsplit(url).hostname!='192.168.1.10'):
        return '请使用 192.168.1.10 的 RTSP 地址',400
    with lock:
        generation+=1
        picture=None
        gate.tracks.clear()
        state.update(status='正在加载模型' if url else '待连接',live=False,active=bool(url),seen=[])
        if url:
            threading.Thread(target=stream,args=(url,generation),daemon=True).start()
    return '正在启动' if url else '已断开'

if __name__=='__main__':
    import logging
    logging.getLogger('werkzeug').disabled=True
    threading.Timer(1,lambda:webbrowser.open(origin)).start()
    app.run('127.0.0.1',8765,threaded=True,use_reloader=False)
