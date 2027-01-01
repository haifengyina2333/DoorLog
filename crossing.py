class Crossing:
    def __init__(self):
        self.tracks = {}
        self.last = {}

    def update(self, name, distance, now):
        previous, stable, side, count = self.tracks.get(name, (now, 0, 0, 0))
        if now - previous > 1.5:
            stable = side = count = 0
        current = 0 if abs(distance) <= .025 else (1 if distance > 0 else -1)
        count = count + 1 if current == side else 1
        before = stable
        if current and count >= 2:
            stable = current
        self.tracks[name] = (now, stable, current, count)
        if not before or before == stable:
            return None
        kind = 'in' if stable == 1 else 'out'
        last_kind, when = self.last.get(name, (None, now))
        if kind == last_kind and now - when < 8:
            return None
        self.last[name] = (kind, now)
        return kind
