class Crossing:
    def __init__(self):
        self.tracks = {}
        self.last = {}

    def update(self, name, distance, now):
        # Coordinate increases toward the room. Require two samples on each side.
        if now - self.tracks.get(name, (0,))[0] > 1.5 or name not in self.tracks:
            self.tracks[name] = (now, 0, 0)
        _, outside, inside = self.tracks[name]
        if distance < -0.025:
            outside = min(2, outside + 1)
            inside = 0
        elif distance > 0.025:
            if outside < 2:
                outside = 0
            else:
                inside += 1
        self.tracks[name] = (now, outside, inside)
        if inside < 2:
            return False
        del self.tracks[name]
        if now - self.last.get(name, -100) < 8:
            return False
        self.last[name] = now
        return True
