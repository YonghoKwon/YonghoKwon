"""A small LiDAR simulator: ray-casts a factory cell and returns the point cloud.

Standard library only and seeded, so the same scene always yields the same points.
World units are metres: x right, y away from the viewer, z up.
"""
import math
import random
from collections import namedtuple

Point = namedtuple("Point", "x y z azimuth part")

# --- primitives: each returns the hit distance along a unit ray, or None --------------


def _box(o, d, lo, hi):
    near, far = 1e-4, 1e9
    for a in range(3):
        if abs(d[a]) < 1e-9:
            if not lo[a] <= o[a] <= hi[a]:
                return None
            continue
        t0, t1 = (lo[a] - o[a]) / d[a], (hi[a] - o[a]) / d[a]
        if t0 > t1:
            t0, t1 = t1, t0
        near, far = max(near, t0), min(far, t1)
        if near > far:
            return None
    return near


def _sphere(o, d, c, r):
    oc = [o[i] - c[i] for i in range(3)]
    b = sum(oc[i] * d[i] for i in range(3))
    disc = b * b - sum(v * v for v in oc) + r * r
    if disc < 0:
        return None
    t = -b - math.sqrt(disc)
    return t if t > 1e-4 else None


def _capsule(o, d, a, b, r):
    ba = [b[i] - a[i] for i in range(3)]
    oa = [o[i] - a[i] for i in range(3)]
    baba = sum(v * v for v in ba)
    bard = sum(ba[i] * d[i] for i in range(3))
    baoa = sum(ba[i] * oa[i] for i in range(3))
    rdoa = sum(d[i] * oa[i] for i in range(3))
    oaoa = sum(v * v for v in oa)
    A = baba - bard * bard
    if A > 1e-9:
        B = baba * rdoa - baoa * bard
        C = baba * oaoa - baoa * baoa - r * r * baba
        h = B * B - A * C
        if h < 0:
            return None
        t = (-B - math.sqrt(h)) / A
        y = baoa + t * bard
        if 0 < y < baba and t > 1e-4:
            return t
    hits = [t for t in (_sphere(o, d, a, r), _sphere(o, d, b, r)) if t]
    return min(hits) if hits else None


def factory_cell():
    """(part, kind, args) for everything the sensor can see except the floor."""
    s = []
    box = lambda part, x, y, z, w, dp, h: s.append((part, "box", ((x, y, z), (x + w, y + dp, z + h))))
    rod = lambda part, a, b, r: s.append((part, "capsule", (a, b, r)))
    # production line: belt, legs and parts riding on it
    box("line", -2.9, 2.0, 0.72, 6.5, 0.95, 0.14)
    for x in (-2.8, -1.25, 0.3, 1.85, 3.4):
        box("line", x, 2.05, 0, 0.1, 0.1, 0.72)
        box("line", x, 2.8, 0, 0.1, 0.1, 0.72)
    for x in (-2.45, -1.2, 0.05, 2.75):
        box("line", x, 2.14, 0.86, 0.66, 0.62, 0.46)
    # six-axis arm reaching over the line
    rod("robot", (1.0, 4.3, 0.0), (1.0, 4.3, 0.55), 0.40)
    rod("robot", (1.0, 4.3, 0.75), (0.62, 4.15, 2.30), 0.20)
    rod("robot", (0.62, 4.15, 2.30), (1.62, 2.85, 2.72), 0.16)
    rod("robot", (1.62, 2.85, 2.72), (1.72, 2.5, 2.0), 0.10)
    box("robot", 1.44, 2.26, 1.62, 0.56, 0.42, 0.20)
    # control cabinets
    box("cabinet", 4.5, 2.9, 0, 0.82, 0.8, 2.15)
    box("cabinet", 5.4, 2.9, 0, 0.82, 0.8, 2.15)
    return s


CAST = {"box": _box, "capsule": _capsule}


def scan(sensor=(0.9, -1.3, 2.9), channels=150, steps=640, fov=(-60.0, 6.0), seed=7):
    """Spin a multi-channel sensor once and return what it hits.

    Channels are packed towards the horizon, as on real units, so equipment gets dense
    coverage while the floor keeps its rings. The floor is sampled more coarsely.
    """
    rng, scene, out = random.Random(seed), factory_cell(), []
    for i in range(steps):
        az = math.radians(-85 + 170 * i / steps)
        for c in range(channels):
            f = c / (channels - 1)
            el = math.radians(fov[1] - (fov[1] - fov[0]) * f ** 1.75)
            d = (math.sin(az) * math.cos(el), math.cos(az) * math.cos(el), math.sin(el))
            best, part = (-sensor[2] / d[2], "floor") if d[2] < -1e-6 else (1e9, None)
            for name, kind, args in scene:
                t = CAST[kind](sensor, d, *args)
                if t is not None and t < best:
                    best, part = t, name
            if part is None or best > 12 or (part == "floor" and c % 3):
                continue
            best += rng.gauss(0, 0.005)  # range noise
            out.append(Point(*(sensor[k] + d[k] * best for k in range(3)), i / steps, part))
    return out


class Camera:
    """Pinhole camera looking from eye to target; project() returns screen x, y and depth."""

    def __init__(self, eye, target, focal, cx, cy):
        f = [target[i] - eye[i] for i in range(3)]
        n = math.sqrt(sum(v * v for v in f))
        f = [v / n for v in f]
        r = [f[1], -f[0], 0.0]
        n = math.hypot(r[0], r[1])
        r = [v / n for v in r]
        u = [r[1] * f[2] - r[2] * f[1], r[2] * f[0] - r[0] * f[2], r[0] * f[1] - r[1] * f[0]]
        self.eye, self.f, self.r, self.u, self.focal, self.cx, self.cy = eye, f, r, u, focal, cx, cy

    def project(self, p):
        v = [p[i] - self.eye[i] for i in range(3)]
        z = sum(v[i] * self.f[i] for i in range(3))
        if z < 0.05:
            return None
        k = self.focal / z
        return (self.cx + k * sum(v[i] * self.r[i] for i in range(3)),
                self.cy - k * sum(v[i] * self.u[i] for i in range(3)), z)
