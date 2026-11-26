"""Animated explainer videos for the L4 load balancer policies.

Each video shows several policies side by side on the same traffic: 8 clients
send requests through the LB to 5 backends; each backend has one worker and
caches its 2 most recent clients (a cached client is served 5x faster). At 6 s
backend B3 crashes, at 12 s it comes back with an empty cache.

    python policyanim.py out_dir
"""
import bisect
import hashlib
import math
import random
import subprocess
import sys

from PIL import Image, ImageDraw, ImageFont

FPS = 30
DUR = 19.0
CRASH, BACK = 6.0, 12.0
DETECT = 0.25           # health check notices a crash / a recovery this late
TO_LB, TO_BE = 0.28, 0.32
HIT_S, MISS_S = 0.12, 0.60
N_CLIENTS, N_BE, CACHE = 8, 5, 2
S = 2                   # supersampling

NAVY, INK, GREY, LIGHT = (31, 42, 68), (31, 41, 55), (107, 114, 128), (243, 245, 248)
GREEN, RED, ORANGE, BLUE = (27, 175, 122), (227, 73, 72), (235, 104, 52), (42, 120, 214)
CLIENT_COLORS = [(42, 120, 214), (27, 175, 122), (98, 80, 214), (201, 133, 0),
                 (235, 104, 52), (232, 123, 164), (28, 92, 171), (12, 163, 12)]

FONT = "/System/Library/Fonts/Supplemental/Times New Roman.ttf"
FONT_B = "/System/Library/Fonts/Supplemental/Times New Roman Bold.ttf"
_fonts = {}


def font(size, bold=False):
    k = (size, bold)
    if k not in _fonts:
        _fonts[k] = ImageFont.truetype(FONT_B if bold else FONT, int(size * S))
    return _fonts[k]


SALT = "s209"


def h32(s):
    return int(hashlib.md5((s + SALT).encode()).hexdigest()[:8], 16)


# ---- policies ---------------------------------------------------------------

class Policy:
    affinity = False

    def __init__(self, rng):
        self.rng = rng

    def pick(self, c, up, load, now):
        raise NotImplementedError


class RoundRobin(Policy):
    def __init__(self, rng):
        super().__init__(rng)
        self.i = 0

    def pick(self, c, up, load, now):
        self.i += 1
        return up[self.i % len(up)]


class LeastLoaded(Policy):
    def pick(self, c, up, load, now):
        m = min(load.active[b] for b in up)
        return self.rng.choice([b for b in up if load.active[b] == m])


class P2C(Policy):
    def pick(self, c, up, load, now):
        if len(up) == 1:
            return up[0]
        a, b = self.rng.sample(up, 2)
        return a if load.active[a] <= load.active[b] else b


class LatencyP2C(Policy):
    def pick(self, c, up, load, now):
        if len(up) == 1:
            return up[0]
        a, b = self.rng.sample(up, 2)
        score = lambda x: load.lat[x] * (load.active[x] + 1)
        return a if score(a) <= score(b) else b


class ModN(Policy):
    affinity = True

    def pick(self, c, up, load, now):
        return up[h32(f"client-{c}") % len(up)]


class Ring:
    def __init__(self, vnodes=40):
        self.points = sorted((h32(f"B{b}#{v}"), b) for b in range(N_BE) for v in range(vnodes))
        self.keys = [p[0] for p in self.points]

    def walk(self, c):
        i = bisect.bisect(self.keys, h32(f"client-{c}"))
        seen = []
        for k in range(len(self.points)):
            b = self.points[(i + k) % len(self.points)][1]
            if b not in seen:
                seen.append(b)
        return seen          # backends in ring order from the client's point


class Consistent(Policy):
    affinity = True

    def __init__(self, rng):
        super().__init__(rng)
        self.ring = Ring()

    def pick(self, c, up, load, now):
        return next(b for b in self.ring.walk(c) if b in up)


class Maglev(Policy):
    affinity = True
    M = 251

    def __init__(self, rng):
        super().__init__(rng)
        self.cache = {}

    def table(self, up):
        key = tuple(up)
        if key not in self.cache:
            perm = {}
            for b in up:
                off = h32(f"off{b}") % self.M
                skip = h32(f"skip{b}") % (self.M - 1) + 1
                perm[b] = [(off + j * skip) % self.M for j in range(self.M)]
            t, nxt, filled = [None] * self.M, {b: 0 for b in up}, 0
            while filled < self.M:
                for b in up:
                    while True:
                        s = perm[b][nxt[b]]
                        nxt[b] += 1
                        if t[s] is None:
                            break
                    t[s] = b
                    filled += 1
                    if filled == self.M:
                        break
            self.cache[key] = t
        return self.cache[key]

    def pick(self, c, up, load, now):
        return self.table(up)[h32(f"client-{c}") % self.M]


def cap(values, up, eps=0.25):
    return (1 + eps) * sum(values[b] for b in up) / len(up) + 1


class Bounded(Consistent):
    def pick(self, c, up, load, now):
        lim = cap(load.active, up)
        order = [b for b in self.ring.walk(c) if b in up]
        return next((b for b in order if load.active[b] + 1 <= lim), order[0])


class Sticky(Consistent):
    two_choice = False
    lat_aware = False

    def __init__(self, rng):
        super().__init__(rng)
        self.mem = {}

    def weighted(self, load, up):
        if not self.lat_aware:
            return load.smooth
        mean = sum(load.lat[b] for b in up) / len(up)
        return {b: load.smooth[b] * load.lat[b] / mean for b in up}

    def pick(self, c, up, load, now):
        w = self.weighted(load, up)
        lim = cap(w, up)
        cur = self.mem.get(c)
        if cur in up and w[cur] < lim:
            return cur                                   # stay: cache warm
        order = [b for b in self.ring.walk(c) if b in up]
        if w[order[0]] < lim:
            b = order[0]
        elif self.two_choice and len(up) > 1:
            x, y = self.rng.sample(up, 2)
            b = x if w[x] <= w[y] else y
        else:
            b = next((x for x in order if w[x] < lim), order[0])
        self.mem[c] = b
        return b


class Sticky2C(Sticky):
    two_choice = True


class StickyLat(Sticky):
    two_choice = True
    lat_aware = True


# ---- simulation -------------------------------------------------------------

class Load:
    def __init__(self):
        self.active = {b: 0 for b in range(N_BE)}
        self.smooth = {b: 0.0 for b in range(N_BE)}
        self.lat = {b: 0.2 for b in range(N_BE)}


def arrivals(seed=7, rate=6.0):
    """Shared traffic: Poisson arrivals, skewed over the 8 clients."""
    r = random.Random(seed)
    w = [1 / (i + 1) ** 0.9 for i in range(N_CLIENTS)]
    t, out = 0.0, []
    while True:
        t += r.expovariate(rate)
        if t > DUR - 1.2:
            return out
        out.append((t, r.choices(range(N_CLIENTS), weights=w)[0]))


def simulate(policy_cls, seed=1):
    """Runs one policy and returns per-request records for the renderer."""
    rng = random.Random(seed)
    pol = policy_cls(rng)
    load = Load()
    cache = {b: [] for b in range(N_BE)}
    busy_until = {b: 0.0 for b in range(N_BE)}
    queue = {b: [] for b in range(N_BE)}
    reqs = []
    arr = arrivals()
    pending = sorted(((t + TO_LB, c, i) for i, (t, c) in enumerate(arr)))
    # events processed in time order with a small fixed step
    step = 0.01
    t = 0.0
    pi = 0
    inflight = []           # (arrive_at_backend, req)
    last_choice = {}
    moved_events = []       # (time, client, phase) when a client changed backend
    crashed = False
    while t < DUR:
        alive = {b: not (b == 2 and CRASH <= t < BACK) for b in range(N_BE)}
        known_up = [b for b in range(N_BE)
                    if not (b == 2 and CRASH + DETECT <= t < BACK + DETECT)]
        # crash: everything at B3 fails, cache lost
        if t >= CRASH and not crashed:
            crashed = True
            for rq in queue[2]:
                rq["fail"] = t
            for rq in reqs:
                if rq["b"] == 2 and "ts" in rq and rq["te"] > t and "fail" not in rq:
                    rq["fail"], rq["te"], rq["done"] = t, t, True
            queue[2] = []
            cache[2] = []
            busy_until[2] = t
            load.active[2] = 0
            for at, rq in inflight:
                if rq["b"] == 2:
                    rq["fail"] = at
        # decisions at the LB
        while pi < len(pending) and pending[pi][0] <= t:
            tl, c, i = pending[pi]
            pi += 1
            b = pol.pick(c, known_up, load, tl)
            rq = dict(c=c, t0=tl - TO_LB, tl=tl, b=b, tb=tl + TO_BE)
            if c in last_choice and last_choice[c] != b:
                moved_events.append((tl, c))
            last_choice[c] = b
            reqs.append(rq)
            load.active[b] += 1
            if not alive[b]:
                rq["fail"] = rq["tb"]
                load.active[b] -= 1
            else:
                inflight.append((rq["tb"], rq))
        # arrivals at backends
        still = []
        for at, rq in inflight:
            if at <= t:
                if "fail" in rq:
                    load.active[rq["b"]] = max(0, load.active[rq["b"]] - 1)
                else:
                    queue[rq["b"]].append(rq)
            else:
                still.append((at, rq))
        inflight = still
        # workers
        for b in range(N_BE):
            if not alive[b]:
                continue
            if busy_until[b] <= t and queue[b]:
                rq = queue[b].pop(0)
                hit = rq["c"] in cache[b]
                if hit:
                    cache[b].remove(rq["c"])
                cache[b].insert(0, rq["c"])
                del cache[b][CACHE:]
                svc = rng.expovariate(1 / (HIT_S if hit else MISS_S))
                rq.update(ts=t, hit=hit, te=t + svc, cache=list(cache[b]))
                busy_until[b] = t + svc
            # finished
        for rq in reqs:
            if "te" in rq and not rq.get("done") and rq["te"] <= t:
                rq["done"] = True
                b = rq["b"]
                load.active[b] = max(0, load.active[b] - 1)
                load.lat[b] = 0.98 * load.lat[b] + 0.02 * (rq["te"] - rq["tb"])
        for b in range(N_BE):
            # moving average of load; the real LB uses 100 ms, about 20-100
            # service times. Here a miss takes 0.6 s, so the window scales up.
            load.smooth[b] += (step / 3.0) * (load.active[b] - load.smooth[b])
        t += step
    return reqs, moved_events, pol.affinity


# ---- rendering --------------------------------------------------------------

def lerp(a, b, f):
    return a + (b - a) * f


def ease(f):
    return f * f * (3 - 2 * f)


class Panel:
    def __init__(self, name, rule, color, cls, w, h):
        self.name, self.rule, self.color, self.w, self.h = name, rule, color, w, h
        self.reqs, self.moves, self.affinity = simulate(cls)
        self.cy = [96 + i * 37 for i in range(N_CLIENTS)]
        self.by = [104 + j * 62 for j in range(N_BE)]
        self.cx, self.lbx, self.bx = 42, w * 0.42, w - 150

    def cache_at(self, b, t):
        last = None
        for rq in self.reqs:
            if rq["b"] == b and "ts" in rq and rq["ts"] <= t:
                last = rq
        if b == 2 and CRASH <= t and (last is None or last["ts"] < BACK):
            return []
        return last["cache"] if last else []

    def draw(self, d, ox, t):
        P = lambda x, y: ((ox + x) * S, y * S)
        w, h = self.w, self.h
        # card
        d.rounded_rectangle([P(8, 8), P(w - 8, h - 8)], radius=14 * S, fill=LIGHT)
        d.ellipse([P(24, 22), P(38, 36)], fill=self.color)
        d.text(P(46, 16), self.name, font=font(23, True), fill=NAVY)
        d.text(P(24, 46), self.rule, font=font(15), fill=GREY)
        # LB
        lbx, lby = self.lbx, 232
        d.rounded_rectangle([P(lbx - 26, lby - 26), P(lbx + 26, lby + 26)], radius=8 * S, fill=NAVY)
        d.text(P(lbx, lby), "LB", font=font(17, True), fill=(255, 255, 255), anchor="mm")
        # clients
        for i, y in enumerate(self.cy):
            d.ellipse([P(self.cx - 12, y - 12), P(self.cx + 12, y + 12)], fill=CLIENT_COLORS[i])
            d.text(P(self.cx, y), str(i + 1), font=font(14, True), fill=(255, 255, 255), anchor="mm")
        # backends
        for j, y in enumerate(self.by):
            down = j == 2 and CRASH <= t < BACK
            x0, x1 = self.bx, w - 22
            flash = None
            for rq in self.reqs:
                if rq["b"] == j and "ts" in rq and rq["ts"] <= t < rq["ts"] + 0.35:
                    flash = GREEN if rq["hit"] else ORANGE
                if rq["b"] == j and "fail" in rq and rq["fail"] <= t < rq["fail"] + 0.6:
                    flash = RED
            d.rounded_rectangle([P(x0, y - 25), P(x1, y + 25)], radius=8 * S,
                                fill=(229, 231, 235) if down else (255, 255, 255),
                                outline=flash or ((209, 213, 219)), width=(4 if flash else 2) * S)
            d.text(P(x0 + 10, y - 9), f"B{j + 1}", font=font(17, True), fill=GREY if down else NAVY, anchor="lm")
            if down:
                d.text(P(x0 + 50, y - 9), "down", font=font(15, True), fill=RED, anchor="lm")
                d.line([P(x0 + 8, y - 20), P(x1 - 8, y + 20)], fill=RED, width=3 * S)
                d.line([P(x0 + 8, y + 20), P(x1 - 8, y - 20)], fill=RED, width=3 * S)
                continue
            cached = self.cache_at(j, t)
            for k in range(CACHE):
                cx = x0 + 62 + k * 26
                if k < len(cached):
                    d.ellipse([P(cx - 9, y - 18), P(cx + 9, y)], fill=CLIENT_COLORS[cached[k]])
                    d.text(P(cx, y - 9), str(cached[k] + 1), font=font(11, True), fill=(255, 255, 255), anchor="mm")
                else:
                    d.ellipse([P(cx - 9, y - 18), P(cx + 9, y)], outline=(209, 213, 219), width=2 * S)
            # load: requests waiting or in service here
            n = sum(1 for rq in self.reqs if rq["b"] == j and "fail" not in rq
                    and rq["tb"] <= t and rq.get("te", 1e9) > t)
            for k in range(min(n, 8)):
                d.rectangle([P(x0 + 10 + k * 12, y + 9), P(x0 + 18 + k * 12, y + 17)],
                            fill=RED if k >= 4 else GREY)
        if CRASH <= t:
            pass
        # requests in flight
        for rq in self.reqs:
            col = CLIENT_COLORS[rq["c"]]
            sx, sy = self.cx + 12, self.cy[rq["c"]]
            ex, ey = self.bx - 2, self.by[rq["b"]]
            if rq["t0"] <= t < rq["tl"]:
                f = ease((t - rq["t0"]) / TO_LB)
                x, y = lerp(sx, lbx - 26, f), lerp(sy, lby, f)
            elif rq["tl"] <= t < rq["tb"]:
                f = ease((t - rq["tl"]) / TO_BE)
                x, y = lerp(lbx + 26, ex, f), lerp(lby, ey, f)
                d.line([P(lbx + 26, lby), P(x, y)], fill=col + (90,), width=2 * S)
            else:
                if "fail" in rq and rq["fail"] <= t < rq["fail"] + 0.6:
                    x, y = ex - 14, ey
                    d.line([P(x - 7, y - 7), P(x + 7, y + 7)], fill=RED, width=3 * S)
                    d.line([P(x - 7, y + 7), P(x + 7, y - 7)], fill=RED, width=3 * S)
                continue
            d.ellipse([P(x - 7, y - 7), P(x + 7, y + 7)], fill=col, outline=(255, 255, 255), width=S)
        # stats
        served = [rq for rq in self.reqs if "ts" in rq and t - 4 <= rq["ts"] <= t]
        hits = sum(rq["hit"] for rq in served)
        y0 = h - 64
        hit_txt = f"cache hits {round(100 * hits / len(served))}%" if served else "cache hits –"
        d.text(P(24, y0), hit_txt, font=font(17, True), fill=NAVY)
        failed = sum(1 for rq in self.reqs if "fail" in rq and rq["fail"] <= t)
        if failed:
            d.text(P(w - 24, y0), f"{failed} failed", font=font(17, True), fill=RED, anchor="ra")
        if self.affinity:
            if t >= BACK + DETECT:
                n = len({c for (tm, c) in self.moves if tm >= BACK + DETECT})
                txt, col = f"B3 back: {n} of {N_CLIENTS} clients moved again", BLUE
            elif t >= CRASH + DETECT:
                n = len({c for (tm, c) in self.moves if CRASH + DETECT <= tm < BACK + DETECT})
                txt, col = f"B3 crashed: {n} of {N_CLIENTS} clients moved", RED
            else:
                txt, col = "each client keeps its backend", GREEN
        else:
            txt = "no affinity: any request, any backend"
            col = GREY
            if CRASH <= t < BACK:
                txt, col = "B3 crashed: requests just avoid it", RED
            elif t >= BACK:
                txt, col = "B3 back: used again at once", BLUE
        d.text(P(24, y0 + 26), txt, font=font(16), fill=col)


def render(panels, path, pw=480, ph=470):
    W, H = pw * len(panels), ph
    proc = subprocess.Popen(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
         "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-", "-c:v", "libx264", "-pix_fmt", "yuv420p",
         "-crf", "18", "-preset", "medium", "-movflags", "+faststart", path],
        stdin=subprocess.PIPE)
    poster = None
    nframes = int(DUR * FPS)
    for f in range(nframes):
        t = f / FPS
        img = Image.new("RGB", (W * S, H * S), (255, 255, 255))
        d = ImageDraw.Draw(img, "RGBA")
        for k, p in enumerate(panels):
            p.draw(d, k * pw, t)
        # timeline along the bottom
        y = (H - 14) * S
        d.line([(16 * S, y), ((W - 16) * S, y)], fill=(229, 231, 235), width=4 * S)
        x = (16 + (W - 32) * t / DUR) * S
        d.line([(16 * S, y), (x, y)], fill=NAVY, width=4 * S)
        for tm, col in ((CRASH, RED), (BACK, BLUE)):
            xm = (16 + (W - 32) * tm / DUR) * S
            d.ellipse([(xm - 6 * S, y - 6 * S), (xm + 6 * S, y + 6 * S)], fill=col)
        frame = img.resize((W, H), Image.LANCZOS)
        proc.stdin.write(frame.tobytes())
        if abs(t - 9.0) < 1e-6:
            poster = frame
    proc.stdin.close()
    proc.wait()
    poster.save(path.replace(".mp4", "_poster.png"))


FAMILIES = {
    "client_blind": [
        ("Round robin", "next backend in turn", (42, 120, 214), RoundRobin),
        ("Least-loaded", "fewest open connections", (27, 175, 122), LeastLoaded),
        ("P2C", "less loaded of two random", (98, 80, 214), P2C),
        ("Latency P2C", "two random; latency × load", (201, 133, 0), LatencyP2C),
    ],
    "hashing": [
        ("Mod-N hash", "hash(client) mod N", (235, 104, 52), ModN),
        ("Consistent hash", "next point on a ring", (237, 161, 0), Consistent),
        ("Maglev", "lookup table", (28, 92, 171), Maglev),
        ("Bounded CH", "ring, capped at 1.25 × average", (232, 123, 164), Bounded),
    ],
    "ours": [
        ("Sticky bounded", "smoothed load + memory", (0, 131, 0), Sticky),
        ("Sticky 2-choice", "spill to less loaded of two", (12, 163, 12), Sticky2C),
        ("Sticky latency-aware", "load weighted by latency", (227, 73, 72), StickyLat),
    ],
}

if __name__ == "__main__":
    out = sys.argv[1] if len(sys.argv) > 1 else "."
    only = sys.argv[2:] or list(FAMILIES)
    for fam in only:
        n = len(FAMILIES[fam])
        pw = 480 if n == 4 else 640
        panels = [Panel(*spec, w=pw, h=470) for spec in FAMILIES[fam]]
        render(panels, f"{out}/policies_{fam}.mp4", pw=pw)
        print("wrote", fam)
