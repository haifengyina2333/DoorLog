import os
import atexit
import hashlib
import json
import decoding
import keychain
os.environ['OPENCV_FFMPEG_CAPTURE_OPTIONS'] = 'rtsp_transport;tcp'
os.environ['OPENCV_LOG_LEVEL'] = 'SILENT'
import threading, sqlite3, time, urllib.request, webbrowser
from collections import deque
from pathlib import Path
from datetime import datetime, timezone, timedelta
from urllib.parse import urlsplit
from tracking import BodyDetector, Passage, associate
import review
import reid
import candidates
import attendance
from flask import Flask, request, abort, send_file, Response

root = Path(__file__).resolve().parent
data = root / 'local'
data.mkdir(mode=0o700, exist_ok=True)
app = Flask(__name__)
app.config['MAX_CONTENT_LENGTH'] = 16000000
lock = threading.RLock()
# Serialize changes to identities and camera settings with each analysed frame.
# GET handlers only take lock, which is released during model and JPEG work.
writer = threading.Lock()
engine = threading.Lock()
camera_host = os.getenv('DOORLOG_CAMERA_HOST','').strip().lower() or '192.168.1.10'
decode_mode = os.getenv('DOORLOG_DECODE','auto').strip().lower()
if decode_mode not in ('auto','hw','soft'):
    decode_mode = 'auto'
db = sqlite3.connect(data/'door.db', check_same_thread=False)
db.execute('PRAGMA busy_timeout=5000')
db.execute('PRAGMA journal_mode=WAL')
db.executescript('''CREATE TABLE IF NOT EXISTS faces(name TEXT PRIMARY KEY, vec BLOB);
CREATE TABLE IF NOT EXISTS events(name TEXT, stamp TEXT, score REAL);''')
candidates.setup(db)
review.setup(db)
attendance.ensure_default_schedule(db)
def today():
    return datetime.now(timezone(timedelta(hours=8))).date().isoformat()


gallery_day = today()
with db:
    reid.prune(db,gallery_day)
state = dict(decoder=None, camera_host=camera_host, status='待连接', live=False, active=False,
             direction='down', line=55, line_points=None, threshold=0.52, seen=[], reid='未启动',
             saved_camera=False, last_backup=None)
state.update(dict(db.execute('SELECT key,value FROM preferences')))
if isinstance(state.get('line_points'), str):
    try:
        state['line_points'] = json.loads(state['line_points'])
    except ValueError:
        state['line_points'] = None
passage = Passage()
seen_today = set()
auto_sampled_today = set()
face_cache = None
picture = None
generation = 0
models = None
origin = 'http://127.0.0.1:8765'


def invalidate_faces():
    global face_cache
    face_cache = None


def get_face_cache():
    global face_cache
    if face_cache is None:
        grouped = {}
        for n, v in db.execute('SELECT name, vec FROM face_samples'):
            grouped.setdefault(n, []).append(np.frombuffer(v, np.float32))
        for n, v in db.execute('SELECT name, vec FROM faces'):
            if n not in grouped and v is not None:
                grouped[n] = [np.frombuffer(v, np.float32)]
        face_cache = grouped
    return face_cache


def backup_db(day=None, force=False):
    day = day or today()
    db_file = db.execute('PRAGMA database_list').fetchone()[2]
    if not db_file:
        return None
    folder = data / 'backups'
    folder.mkdir(mode=0o700, exist_ok=True)
    target = folder / f'door-{day}.db'
    if target.exists() and not force:
        state['last_backup'] = target.name
        return target.name
    tmp = target.with_suffix('.part')
    try:
        dest = sqlite3.connect(tmp)
        try:
            db.backup(dest)
        finally:
            dest.close()
        os.chmod(tmp, 0o600)
        tmp.replace(target)
        for old in sorted(folder.glob('door-*.db'))[:-14]:
            old.unlink(missing_ok=True)
        state['last_backup'] = target.name
        return target.name
    except OSError:
        tmp.unlink(missing_ok=True)
        return None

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
    for family, version, expected in [
            ('face_detection_yunet','2023mar','8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4'),
            ('face_recognition_sface','2021dec','0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79')]:
        filename = family+'_'+version+'.onnx'
        path = data/filename
        if not path.exists() or hashlib.sha256(path.read_bytes()).hexdigest()!=expected:
            temp = path.with_suffix('.part')
            for base in ['https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/'+family+'/',
                         'https://huggingface.co/opencv/'+family+'/resolve/main/']:
                try:
                    with urllib.request.urlopen(base+filename, timeout=30) as response:
                        content = response.read()
                    if hashlib.sha256(content).hexdigest()==expected:
                        temp.write_bytes(content)
                        temp.replace(path)
                        break
                except OSError:
                    continue
            else:
                raise RuntimeError('模型下载或校验失败')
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

def rollover():
    global gallery_day
    day = today()
    if gallery_day != day:
        with db:
            reid.prune(db,day)
        seen_today.clear()
        auto_sampled_today.clear()
        gallery_day = day
        backup_db(day)


@app.get('/state')
def status():
    with lock:
        rollover()
        count = db.execute("SELECT COUNT(DISTINCT person) FROM outfits WHERE typeof(person)='text' AND stamp>=?",(gallery_day,)).fetchone()[0]
        sample_counts = dict(db.execute('SELECT name, COUNT(*) FROM face_samples GROUP BY name').fetchall())
        return dict(state, reviews=review.listing(db), outfits=count,
                    schedules=attendance.list_schedules(db),
                    person_schedules=attendance.person_schedules(db),
                    calendar_days=attendance.list_calendar(db),
                    sample_counts=sample_counts,
                    pending=db.execute('SELECT id,first_seen,samples FROM pending WHERE samples>=3 ORDER BY id DESC').fetchall(),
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
            return dict(rows=attendance.report(db,day,minutes,now,include_absent=True))
    except (ValueError, OverflowError):
        abort(400)


@app.get('/attendance/month')
def monthly():
    now = datetime.now(timezone(timedelta(hours=8))).replace(tzinfo=None)
    month = request.args.get('month', now.strftime('%Y-%m'))
    minutes = request.args.get('minutes', 30, type=int)
    if not 1 <= minutes <= 1440:
        abort(400)
    try:
        with lock:
            return dict(month=month, rows=attendance.monthly_report(db, month, minutes, now))
    except (ValueError, OverflowError):
        abort(400)


class Preview:
    # Published images are immutable. Encode at most once, only on demand.
    def __init__(self, image, boxes=(), quality=80):
        self.image = image
        self.boxes = boxes
        self.quality = quality
        self.mutex = threading.Lock()
        self.data = None

    def jpeg(self):
        with self.mutex:
            if self.data is None:
                image = self.image
                if image.ndim == 2:
                    image = cv.cvtColor(image, cv.COLOR_YUV2BGR_I420)
                image = shrink(image)
                for index, ((x,y,r,b),known) in enumerate(self.boxes,1):
                    color = (155,230,60) if known else (40,180,255)
                    cv.rectangle(image,(x,y),(r,b),color,2)
                    cv.putText(image,str(index),(x,max(18,y-5)),0,.65,color,2)
                self.data = cv.imencode('.jpg',image,[cv.IMWRITE_JPEG_QUALITY,self.quality])[1].tobytes()
                self.image = None
            return self.data


@app.get('/frame')
def frame():
    with lock:
        snapshot, token = picture, generation
    data = snapshot.jpeg() if snapshot else None
    with lock:
        if token != generation or picture is None:
            data = None
    return Response(data or b'',status=200 if data else 204,mimetype='image/jpeg')

@app.post('/enroll')
def enroll():
    name = request.form.get('name','').strip()
    append = request.form.get('append','').strip() in ('1','true','yes')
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
    vec_bytes = faces[0][1].tobytes()
    stamp = datetime.now(timezone(timedelta(hours=8))).strftime('%Y-%m-%d %H:%M:%S')
    with writer, lock, db:
        exists = db.execute('SELECT 1 FROM faces WHERE name=?',(name,)).fetchone()
        if append:
            if not exists:
                return '人员不存在',404
            if not candidates.add_sample(db, name, vec_bytes, source='manual', stamp=stamp, limit=5):
                return '该人员已达 5 张样本上限',400
            invalidate_faces()
            return '已补充人脸样本'
        if exists:
            return '姓名已存在，请先删除旧档案或使用补充样本',400
        db.execute('INSERT INTO faces VALUES(?,?)',(name,vec_bytes))
        candidates.add_sample(db, name, vec_bytes, source='manual', stamp=stamp, limit=5)
        invalidate_faces()
        sid = request.form.get('schedule_id','').strip()
        if sid:
            try:
                attendance.assign_schedule(db, name, int(sid))
            except ValueError:
                pass
    return '已录入'

@app.post('/remove')
def remove():
    with writer, lock, db:
        name = request.json['name']
        db.execute('DELETE FROM faces WHERE name=?',(name,))
        db.execute('DELETE FROM face_samples WHERE name=?',(name,))
        db.execute('DELETE FROM person_schedule WHERE name=?',(name,))
        db.execute('DELETE FROM outfits WHERE person=?',(name,))
        db.execute('UPDATE reviews SET suggestion=NULL,similarity=NULL,sample=NULL WHERE suggestion=?',(name,))
        passage.reset()
        invalidate_faces()
    return '已删除人脸档案，历史记录保留'

@app.post('/clear')
def clear():
    payload = request.get_json(silent=True) or {}
    if payload.get('confirm') != '清空':
        return '请输入“清空”确认操作',400
    with writer, lock, db:
        db.execute('DELETE FROM events')
        db.execute('DELETE FROM arrivals')
        db.execute('DELETE FROM sightings')
        db.execute('DELETE FROM day_marks')
        passage.reset()
        db.execute('DELETE FROM reviews')
        db.execute('DELETE FROM outfits')
        seen_today.clear()
    return '记录已清空'


@app.post('/schedule')
def save_schedule():
    try:
        with writer, lock:
            attendance.save_schedule(db, request.json or {})
    except (ValueError, KeyError, sqlite3.IntegrityError) as error:
        return str(error) if isinstance(error, ValueError) else '班次名称已存在或参数有误', 400
    return '班次已保存'


@app.post('/schedule/delete')
def remove_schedule():
    try:
        with writer, lock:
            attendance.delete_schedule(db, int((request.json or {})['id']))
    except (ValueError, KeyError) as error:
        return str(error), 400
    return '班次已删除'


@app.post('/person/schedule')
def set_person_schedule():
    p = request.json or {}
    name = str(p.get('name', '')).strip()
    if not name:
        return '缺少人员姓名', 400
    try:
        with writer, lock:
            attendance.assign_schedule(db, name, p.get('schedule_id'))
    except ValueError as error:
        return str(error), 400
    return '班次分配已更新'


@app.post('/event')
def create_event():
    p = request.json or {}
    name = str(p.get('name', '')).strip()
    stamp = str(p.get('stamp', '')).strip()
    kind = str(p.get('kind', '')).strip()
    if not name or not stamp:
        return '请填写姓名和时间', 400
    try:
        with writer, lock:
            attendance.add_event(db, name, stamp, kind)
    except ValueError as error:
        return str(error), 400
    return '已补录打卡记录'


@app.post('/event/edit')
def update_event():
    p = request.json or {}
    try:
        with writer, lock:
            attendance.edit_event(db, int(p['id']), str(p['name']).strip(), str(p['stamp']).strip(), str(p['kind']).strip())
    except (ValueError, KeyError) as error:
        return str(error), 400
    return '记录已修正'


@app.post('/event/delete')
def remove_event():
    p = request.json or {}
    try:
        with writer, lock:
            attendance.delete_event(db, int(p['id']))
    except (ValueError, KeyError) as error:
        return str(error), 400
    return '记录已删除'


@app.post('/mark')
def update_mark():
    p = request.json or {}
    name = str(p.get('name', '')).strip()
    day = str(p.get('day', '')).strip()
    if not name or not day:
        return '缺少姓名或日期', 400
    try:
        with writer, lock:
            attendance.set_mark(db, name, day, p.get('status', ''), p.get('note', ''))
    except ValueError as error:
        return str(error), 400
    return '考勤标记已更新'


@app.post('/calendar')
def save_calendar():
    p = request.json or {}
    try:
        with writer, lock:
            attendance.set_calendar_day(db, str(p.get('day', '')).strip(), str(p.get('kind', '')).strip(), p.get('note', ''))
    except ValueError as error:
        return str(error), 400
    return '节假日/调休设置已保存'


@app.post('/calendar/delete')
def remove_calendar():
    p = request.json or {}
    day = str(p.get('day', '')).strip()
    if not day:
        return '缺少日期', 400
    with writer, lock:
        attendance.delete_calendar_day(db, day)
    return '已删除特殊日期'


@app.post('/reviews/accept_all')
def accept_all_reviews():
    count = 0
    with writer, lock:
        items = review.listing(db)
        for item in items:
            rid, _, _, suggestion, similarity, _, _ = item
            if suggestion and similarity is not None and similarity >= 0.72:
                try:
                    review.resolve(db, rid, suggestion)
                    count += 1
                except ValueError:
                    continue
    return f'已批量采纳 {count} 条高置信候选' if count else '没有可自动采纳的高置信候选'


@app.post('/backup')
def manual_backup():
    with lock:
        name = backup_db(force=True)
    if not name:
        return '当前环境不支持备份', 400
    return f'已备份至 local/backups/{name}'

@app.post('/settings')
def settings():
    p = request.json or {}
    direction = p.get('direction', state['direction'])
    line_pos = p.get('line', state['line'])
    threshold = p.get('threshold', state['threshold'])
    if direction not in ('down','up','left','right') or not 10<=line_pos<=90 or not .35<=threshold<=.85:
        abort(400)
    pts = p.get('line_points')
    if pts is not None:
        if (not isinstance(pts, list) or len(pts) != 4
                or not all(isinstance(v, (int, float)) and 0 <= v <= 100 for v in pts)
                or ((pts[2]-pts[0])**2 + (pts[3]-pts[1])**2) ** 0.5 < 10):
            return '门线端点无效（两点距离需至少 10%）', 400
        pts = [round(float(v), 1) for v in pts]
    with writer, lock, db:
        changes = {'direction': direction, 'line': line_pos, 'threshold': threshold}
        db.executemany('INSERT OR REPLACE INTO preferences VALUES(?,?)', changes.items())
        if pts is not None:
            db.execute('INSERT OR REPLACE INTO preferences VALUES(?,?)', ('line_points', json.dumps(pts)))
            changes['line_points'] = pts
        state.update(changes)
        passage.reset()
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
    with writer, lock:
        try:
            candidates.label(db,pid,name)
        except ValueError as error:
            return str(error),409
        passage.rename(pid,name)
        invalidate_faces()
    return '已建档，历史进入记录已关联'


@app.post('/discard')
def discard():
    with writer, lock, db:
        candidates.discard(db,int(request.json['id']))
        passage.rename(int(request.json['id']),None)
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
    with lock, db:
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
    with lock, db:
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


def analyse(frame, faces, bodies, now, stamp, gallery):
    global picture
    h,w = frame.shape[:2]
    with lock:
        rollover()
        grouped = {n: list(vecs) for n, vecs in get_face_cache().items()}
    matches, blocked = associate(bodies,[box for box,_ in faces])
    observations = {}
    labels = []
    used = set()
    for index,(box,vec) in enumerate(faces):
        scores = [(max(float(vec@ref) for ref in refs),name) for name,refs in grouped.items()]
        score = max(scores)[0] if scores else 0
        identity = candidates.match(scores,state['threshold']) if min(box[2:])>=55 else None
        if score < state['threshold']:
            identity = capture(frame,box,vec,stamp,used)
        elif isinstance(identity,str) and score >= max(.66, state['threshold']+.12) and min(box[2:]) >= 80:
            day_key = (identity, stamp[:10])
            refs = grouped.get(identity, [])
            if len(refs) < 5 and day_key not in auto_sampled_today and max(float(vec@r) for r in refs) < .85:
                x,y,bw,bh = box
                crop = frame[max(0,y):y+bh,max(0,x):x+bw]
                if crop.size:
                    gray = cv.cvtColor(cv.resize(crop,(112,112)),cv.COLOR_BGR2GRAY)
                    if cv.Laplacian(gray,cv.CV_64F).var() >= 35 and 35 < gray.mean() < 225:
                        with lock, db:
                            if candidates.add_sample(db, identity, vec.tobytes(), source='auto', stamp=stamp, limit=5):
                                auto_sampled_today.add(day_key)
                                invalidate_faces()
                                refs.append(vec)
        labels.append((identity,score))
        if identity is None:
            continue
        used.add(identity)
        key = (identity,stamp[:10])
        with lock:
            if key not in seen_today:
                with db:
                    db.execute('INSERT OR IGNORE INTO sightings VALUES(?,?,?)',(*key,stamp))
                seen_today.add(key)
    for tid,index in matches.items():
        if labels[index][0] is None:
            blocked.add(tid)
        else:
            observations[tid] = labels[index]
    tracked = passage.step(bodies,observations,blocked,now,w,h,state['direction'],state['line'],state.get('line_points'))
    prepared = None
    if gallery.encoder is not None:
        try:
            prepared = gallery.prepare(frame,bodies,tracked,observations,blocked,
                                       stamp,now,state['threshold'])
        except Exception as error:
            gallery.encoder = None
            with lock:
                state['reid'] = '人体比对已暂停 · '+type(error).__name__
    photos = {}
    for tid,identity,score,kind in tracked:
        if not kind or isinstance(identity,str):
            continue
        x,y,r,b = bodies[tid]
        crop = frame[y:b,x:r]
        if crop.size:
            scale = min(1,360/max(crop.shape[:2]))
            crop = cv.resize(crop,None,fx=scale,fy=scale)
            photos[tid] = cv.imencode('.jpg',crop)[1].tobytes()
    with lock, db:
        suggestions = {}
        if prepared and stamp[:10] == gallery_day:
            suggestions = gallery.apply(db,stamp,*prepared)
        for tid,identity,score,kind in tracked:
            if not kind:
                continue
            if isinstance(identity,str):
                db.execute('INSERT INTO events(name,stamp,score,kind) VALUES(?,?,?,?)',
                           (identity,stamp,round(score,3),kind))
            elif identity is not None and db.execute(
                    'SELECT 1 FROM pending WHERE id=? AND samples>=3',(identity,)).fetchone():
                db.execute('INSERT INTO arrivals(id,stamp,kind) VALUES(?,?,?)',(identity,stamp,kind))
            elif tid in photos:
                review.queue(db,stamp,kind,photos[tid],suggestions.get(tid))
    seen = []
    boxes = []
    for tid,owner,score,_ in tracked:
        boxes.append((tuple(bodies[tid]),isinstance(owner,str)))
        if isinstance(owner,str):
            seen.append(f'{owner} · {score:.2f}' + (' · 轨迹延续' if tid not in observations else ''))
        else:
            seen.append(f'待标注 #{owner}' if owner else '身份未确认')
    preview = Preview(frame,boxes)
    with lock:
        picture = preview
        state.update(status='人体追踪中',live=True,seen=seen)


@app.get('/outfit/<int:sid>')
def outfit(sid):
    with lock:
        row = db.execute('SELECT image FROM outfits WHERE id=? AND stamp>=?',(sid,today())).fetchone()
        if not row:
            abort(404)
        return Response(row[0],mimetype='image/jpeg')


@app.get('/review/<int:rid>')
def review_image(rid):
    with lock:
        row = db.execute('SELECT photo FROM reviews WHERE id=?',(rid,)).fetchone()
        if not row:
            abort(404)
        return Response(row[0],mimetype='image/jpeg')


@app.post('/review')
def resolve_review():
    payload = request.json
    if 'name' not in payload or not isinstance(payload.get('id'),int):
        abort(400)
    with writer, lock:
        try:
            review.resolve(db,payload['id'],payload['name'])
        except ValueError as error:
            return str(error),409
    return '已处理'


def body_model():
    filename = 'object_detection_yolox_2022nov.onnx'
    path = data/filename
    expected = 'c5c2d13e59ae883e6af3b45daea64af4833a4951c92d116ec270d9ddbe998063'
    if not path.exists() or hashlib.sha256(path.read_bytes()).hexdigest()!=expected:
        for base in ('https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/object_detection_yolox/',
                     'https://huggingface.co/opencv/object_detection_yolox/resolve/main/'):
            try:
                with urllib.request.urlopen(base+filename,timeout=45) as response:
                    content = response.read()
                if hashlib.sha256(content).hexdigest()==expected:
                    temp = path.with_suffix('.part')
                    temp.write_bytes(content)
                    temp.replace(path)
                    break
            except OSError:
                continue
        else:
            raise RuntimeError('人体模型下载或校验失败')
    return BodyDetector(path)


class MotionGate:
    """Keep a short tracking tail and check slow movement against the idle frame."""
    def __init__(self, cv_module):
        self.cv = cv_module
        self.previous = None
        self.reference = None
        self.active_until = 0
        self.preview_due = 0
        self.idle = False

    def changed(self, current, prior):
        delta = self.cv.absdiff(current, prior)
        mask = self.cv.threshold(delta, 18, 255, self.cv.THRESH_BINARY)[1]
        return self.cv.countNonZero(mask) >= 18

    def action(self, frame, now):
        # I420 stores the full-resolution luma plane before the two chroma planes.
        luma = frame.ndim == 2
        source = frame[:frame.shape[0]*2//3] if luma else frame
        small = self.cv.resize(source, (160, 90), interpolation=self.cv.INTER_LINEAR)
        gray = self.cv.convertScaleAbs(small, alpha=255/219, beta=-16*255/219) if luma else self.cv.cvtColor(small, self.cv.COLOR_BGR2GRAY)
        gray = self.cv.GaussianBlur(gray, (5, 5), 0)
        motion = self.previous is None or self.changed(gray, self.previous)
        if self.reference is not None and not motion:
            motion = self.changed(gray, self.reference)
        self.previous = gray
        if motion:
            self.active_until = now + 3
            self.reference = None
        if now < self.active_until:
            self.idle = False
            return 'track'
        if not self.idle:
            self.reference = gray
            self.preview_due = now
            self.idle = True
        if now >= self.preview_due:
            self.preview_due = now + .5
            return 'preview'
        return 'skip'


def read_frames(camera, frames, ready, stop, token):
    # Only the reader owns the capture, including when a timed join expires.
    due = 0
    try:
        while token == generation and not stop.is_set():
            if not camera.grab():
                break
            now = time.monotonic()
            if now < due or stop.is_set() or token != generation:
                continue
            due = due + .1 if now - due < .05 else now + .1
            ok, image = camera.retrieve()
            if not ok:
                break
            stamp = datetime.now(timezone(timedelta(hours=8))).strftime('%Y-%m-%d %H:%M:%S')
            frames.append((now, image, stamp))
            ready.set()
    finally:
        camera.release()
        ready.set()


def process_frames(frames, ready, reader, token, detector, gallery, decoder):
    global picture
    first = True
    gate = MotionGate(cv)
    last_frame = time.monotonic()
    while token == generation and (reader.is_alive() or frames):
        ready.wait(.25)
        ready.clear()
        if token != generation:
            return
        if not frames:
            if time.monotonic() - last_frame > (12 if first else 6):
                raise TimeoutError('No frames received')
            continue
        last_frame = time.monotonic()
        now, img, stamp = frames.pop()
        if first:
            with lock:
                if token != generation:
                    return
                state["decoder"] = decoder() if callable(decoder) else decoder
            first = False
        was_idle = gate.idle
        action = gate.action(img, now)
        if action == 'skip':
            continue
        if action == 'preview':
            preview = Preview(img,quality=75)
            with lock:
                if token != generation:
                    return
                if not was_idle:
                    passage.reset()
                    detector.reset()
                picture = preview
                state.update(status='静止待机', live=True, seen=[])
            continue
        if img.ndim == 2:
            img = cv.cvtColor(img, cv.COLOR_YUV2BGR_I420)
        img = shrink(img)
        with engine:
            if token != generation:
                return
            faces = detect(img)
            bodies = detector.update(img)
        with writer:
            if token != generation:
                return
            analyse(img, faces, bodies, now, stamp, gallery)


def stream(url,token):
    global picture
    try:
        with engine:
            load()
            detector = body_model()
    except Exception:
        with lock:
            if token==generation:
                state.update(status='模型加载失败，请检查网络后重试',active=False)
        return
    try:
        with engine:
            gallery = reid.Gallery(reid.Encoder(data))
        message = '人体比对已启用'
    except Exception as error:
        gallery = reid.Gallery(None)
        message = '人体比对未加载 · '+type(error).__name__
    with lock:
        if token!=generation:
            return
        state['reid'] = message
    hardware = decoding.available(decode_mode)
    previous = ''
    while token==generation:
        detector.reset()
        proc = None
        cap = None
        reader = None
        stop = threading.Event()
        stage = '硬解' if hardware else '软解'
        problem = stage+'视频流中断'
        try:
            with lock:
                if token!=generation: return
                state.update(status='正在连接 · '+stage)
            frames = deque(maxlen=1)
            ready = threading.Event()
            if hardware:
                proc = decoding.start(url)
                if token != generation:
                    return
                reader = threading.Thread(target=decoding.read,
                                          args=(proc, frames, ready, stop), daemon=True)
            else:
                cap = cv.VideoCapture(url,cv.CAP_FFMPEG,[cv.CAP_PROP_OPEN_TIMEOUT_MSEC,6000,cv.CAP_PROP_READ_TIMEOUT_MSEC,4000])
                if not cap.isOpened():
                    raise IOError()
                reader = threading.Thread(target=read_frames,
                                          args=(cap, frames, ready, stop, token), daemon=True)
            reader.start()
            cap = None  # Ownership transferred to read_frames.
            problem = stage+'未收到首帧'
            decoder = (lambda: 'ffsoft' if proc.software else 'hw') if hardware else 'soft'
            process_frames(frames, ready, reader, token, detector, gallery, decoder)
        except Exception as error:
            if reader is None:
                problem = decoding.probe_failure(error) if hardware else 'OpenCV 无法打开视频流'
            elif isinstance(error,TimeoutError):
                problem = stage+('连续 6 秒无画面' if state['decoder'] else '等待首帧超时')
            else:
                problem = '画面处理异常 · '+type(error).__name__
            print(problem)
        else:
            with lock:
                if token == generation and state['decoder']:
                    problem = stage+'视频流中断'
        finally:
            stop.set()
            if proc is not None:
                proc.cleanup()
                atexit.unregister(proc.cleanup)
            if cap is not None:
                cap.release()
            elif reader is not None and reader.is_alive():
                reader.join(timeout=5)
                if reader.is_alive():
                    with lock:
                        if token == generation:
                            picture = None
                            passage.reset()
                            state.update(decoder=None,status='取流超时，请重新连接', active=False, live=False, seen=[])
                    return
        with lock:
            if token!=generation: return
            picture=None
            passage.reset()
            if hardware:
                previous = (proc.reason if proc is not None else None) or problem
                hardware = False
                state.update(decoder=None,status='正在切换软解',live=False,seen=[])
                continue
            if previous and not state['decoder']:
                problem = previous+' · '+problem
            elif not state['decoder'] and decode_mode != 'soft' and not decoding.available(decode_mode):
                problem = '硬解工具不可用 · '+problem
            state.update(decoder=None,status=problem+'，5 秒后重试',live=False,seen=[])
        time.sleep(5)
        # A healthy software stream stays untouched. Only restart after it ends.
        previous = ''
        hardware = decoding.available(decode_mode)

@app.post('/camera')
def camera():
    global generation,picture
    payload = request.json or {}
    url=str(payload.get('url','')).strip()
    if url and (urlsplit(url).scheme!='rtsp' or urlsplit(url).hostname!=camera_host):
        return f'请使用 {camera_host} 的 RTSP 地址',400
    if url and payload.get('remember'):
        if keychain.save(url):
            state['saved_camera'] = True
    elif not url and payload.get('forget'):
        keychain.clear()
        state['saved_camera'] = False
    with writer, lock:
        generation+=1
        picture=None
        passage.reset()
        state['reid'] = '加载中' if url else '未启动'
        state.update(decoder=None,status='正在加载模型' if url else '待连接',live=False,active=bool(url),seen=[])
        if url:
            threading.Thread(target=stream,args=(url,generation),daemon=True).start()
    return '正在启动' if url else '已断开'

if __name__=='__main__':
    import logging
    logging.getLogger('werkzeug').disabled=True
    backup_db()
    saved_url = keychain.load()
    if saved_url and urlsplit(saved_url).scheme=='rtsp' and urlsplit(saved_url).hostname==camera_host:
        state['saved_camera'] = True
        if os.getenv('DOORLOG_AUTO_CONNECT','1').strip().lower() not in ('0','off','false','no'):
            generation += 1
            state['reid'] = '加载中'
            state.update(decoder=None,status='正在自动重连摄像头',live=False,active=True,seen=[])
            threading.Thread(target=stream,args=(saved_url,generation),daemon=True).start()
    if os.getenv('DOORLOG_OPEN_BROWSER','1').strip().lower() not in ('0','off','false','no'):
        threading.Timer(1,lambda:webbrowser.open(origin)).start()
    app.run('127.0.0.1',8765,threaded=True,use_reloader=False)
