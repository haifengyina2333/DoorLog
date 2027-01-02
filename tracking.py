"""Person detection and short-lived identity association for one camera."""
from collections import Counter
from crossing import Crossing


class BodyDetector:
    def __init__(self, path):
        import cv2
        import numpy as np
        import supervision as sv
        self.cv, self.np, self.sv = cv2, np, sv
        self.net = cv2.dnn.readNetFromONNX(str(path))
        grid = [(x, y, stride) for stride in (8, 16, 32)
                for y in range(640 // stride) for x in range(640 // stride)]
        self.grid = np.asarray(grid, dtype=np.float32)
        self.reset()

    def reset(self):
        self.tracker = self.sv.ByteTrack(track_activation_threshold=.35,
                                         lost_track_buffer=12, frame_rate=10)

    def update(self, frame):
        cv, np = self.cv, self.np
        height, width = frame.shape[:2]
        ratio = 640 / max(height, width)
        image = np.full((640, 640, 3), 114, dtype=np.uint8)
        size = (int(width * ratio), int(height * ratio))
        image[:size[1], :size[0]] = cv.resize(frame, size)
        self.net.setInput(cv.dnn.blobFromImage(image, swapRB=True))
        raw = self.net.forward().reshape(-1, 85)
        # COCO class zero is person. Retain low-score boxes for ByteTrack.
        scores = raw[:, 4] * raw[:, 5]
        mask = (scores > .11) & (raw[:, 5:].argmax(axis=1) == 0)
        grid, raw, scores = self.grid[mask], raw[mask], scores[mask]
        stride = grid[:, 2:3] / ratio
        center = (raw[:, :2] + grid[:, :2]) * stride
        extent = np.exp(raw[:, 2:4]) * stride
        boxes = np.column_stack((center - extent / 2, extent))
        keep = np.asarray(cv.dnn.NMSBoxes(boxes.tolist(), scores.tolist(), .11, .5),
                          dtype=int).reshape(-1) if len(boxes) else []
        xyxy = boxes[keep].copy()
        xyxy[:, 2:] += xyxy[:, :2]
        xyxy[:, ::2] = xyxy[:, ::2].clip(0, width)
        xyxy[:, 1::2] = xyxy[:, 1::2].clip(0, height)
        detections = self.sv.Detections(xyxy=xyxy, confidence=scores[keep],
                                        class_id=np.zeros(len(keep), dtype=int))
        tracks = self.tracker.update_with_detections(detections)
        if not len(tracks):
            return {}
        return {int(tid): tuple(map(int, box)) for tid, box in zip(tracks.tracker_id, tracks.xyxy)}


def associate(bodies, faces):
    """Match only unambiguous face centers in the upper part of one body."""
    matches = {}
    blocked = set()
    for index, (x, y, w, h) in enumerate(faces):
        cx, cy = x + w / 2, y + h / 2
        possible = [tid for tid, (l, t, r, b) in bodies.items()
                    if l <= cx <= r and t <= cy <= t + .45 * (b - t)]
        if len(possible) != 1 or possible[0] in matches:
            blocked.update(possible)
        else:
            matches[possible[0]] = index
    for tid, (l, t, r, b) in bodies.items():
        for other, (x, y, u, v) in bodies.items():
            if other <= tid:
                continue
            overlap = max(0, min(r,u)-max(l,x)) * max(0, min(b,v)-max(t,y))
            if overlap > .45 * min((r-l)*(b-t), (u-x)*(v-y)):
                blocked.update((tid, other))
    return matches, blocked


class Passage:
    def __init__(self):
        self.reset()

    def reset(self):
        self.gate = Crossing()
        self.bindings = {}
        self.updated = {}

    def rename(self, old, new):
        for tid, (owner, hits, when, score) in list(self.bindings.items()):
            if owner == old:
                if new is None:
                    del self.bindings[tid]
                else:
                    self.bindings[tid] = (new, hits, when, score)

    def step(self, bodies, observations, blocked, now, width, height, direction, line, segment=None):
        for tid, last in list(self.updated.items()):
            if now - last > 1.5:
                self.updated.pop(tid)
                self.bindings.pop(tid, None)
                self.gate.tracks.pop(tid, None)
                self.gate.last.pop(tid, None)
        for tid in bodies:
            self.updated[tid] = now
            old = self.bindings.get(tid)
            if tid in blocked or (old and now - old[2] > 3):
                self.bindings.pop(tid, None)
                old = None
            if tid not in observations or tid in blocked:
                continue
            owner, score = observations[tid]
            hits = old[1]+1 if old and old[0] == owner else 1
            self.bindings[tid] = (owner, hits, now, score)
        counts = Counter(self.bindings[t][0] for t in bodies if t in self.bindings)
        seg = None
        if segment is not None and len(segment) == 4:
            x1, y1, x2, y2 = (v / 100 for v in segment)
            dx, dy = x2 - x1, y2 - y1
            length = (dx * dx + dy * dy) ** 0.5
            if length > 1e-6:
                seg = (x1, y1, dx, dy, length)
        result = []
        for tid, (l, t, r, b) in bodies.items():
            binding = self.bindings.get(tid)
            owner = score = None
            if binding and binding[1] >= 2 and counts[binding[0]] == 1:
                owner, _, _, score = binding
            if seg is not None:
                px, py = (l + r) / (2 * width), b / height
                x1, y1, dx, dy, length = seg
                proj = ((px - x1) * dx + (py - y1) * dy) / (length * length)
                if -0.08 <= proj <= 1.08:
                    distance = ((py - y1) * dx - (px - x1) * dy) / length
                    kind = self.gate.update(tid, distance, now)
                else:
                    kind = None
            else:
                pos = (l+r)/(2*width) if direction in ('left','right') else b/height
                distance = (pos-line/100) * (-1 if direction in ('left','up') else 1)
                kind = self.gate.update(tid, distance, now)
            result.append((tid, owner, score, kind))
        return result
