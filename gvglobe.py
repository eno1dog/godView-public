"""The gv globe: a lit, turning planet in braille dots, your machines orbiting it like satellites, each carrying its agents.
Standard library only; pure (no curses), so it can be tested and drawn anywhere.

frame(w, h, t, machines, focus=None, zoom=0.0, intro=1.0) -> rows; each row is a list of (text, colour) runs.
  machines: [{"name": "studio", "agents": ["blocked", "working", "idle", ...], "labels": ["Ledger", ...]}]
    optional per machine: "hub": True (the one the others report to), "link_age": seconds since it last reported,
    "pulse": seconds since its newest report landed (a dot runs along its link for 0.9 s)
  focus: the machine the camera flies to; zoom: 0 (whole system) .. 1 (right next to it); intro: 0..1 opening fly-in.
Colours: land, ocean, night, rim, star, orbit, link, bad, warn, idle, machine, focus, label.

Geometry: everything lives in world space with the planet at the origin, radius 1. The view is orthographic:
world -> spin about the polar axis (yaw) -> tilt toward the viewer (TILT) -> (x right, y up, z toward the viewer).
A point is hidden by the planet when it is behind it (z < 0) and inside its disc (x^2 + y^2 < 1).
"""
import math
import random

import gvland

BRAILLE = ((0x01, 0x08), (0x02, 0x10), (0x04, 0x20), (0x40, 0x80))      # [dy][dx] dot bits of one cell (2 x 4 dots)
RANK = {"sun": 13, "moon": 12, "city": 9, "aurora": 6, "aurora2": 6, "label": 12, "focus": 11, "bad": 10, "warn": 9, "machine": 8, "idle": 7, "link": 7, "rim": 6, "land": 5, "ocean": 4,
        "orbit": 3, "night": 2, "star": 1}
TILT = math.radians(20)
LIGHT = (-0.40, 0.35, 0.85)                                         # from the upper left, toward the viewer
_L = math.sqrt(sum(c * c for c in LIGHT))
LIGHT = tuple(c / _L for c in LIGHT)
STATUS_COL = {"blocked": "bad", "working": "warn"}
BAYER = ((0, 8, 2, 10), (12, 4, 14, 6), (3, 11, 1, 9), (15, 7, 13, 5))


class Canvas:
    def __init__(self, w, h):
        self.w, self.h = w, h
        self.bits = [[0] * w for _ in range(h)]
        self.col = [[None] * w for _ in range(h)]
        self.text = {}
        self.fill = {}                                           # (row, col) -> (char, colour): the solid planet, under the dots

    def dot(self, x, y, colour):
        xi, yi = int(round(x)), int(round(y))
        if not (0 <= xi < self.w * 2 and 0 <= yi < self.h * 4):
            return
        cx, cy = xi // 2, yi // 4
        self.bits[cy][cx] |= BRAILLE[yi % 4][xi % 2]
        c = self.col[cy][cx]
        if c is None or RANK[colour] >= RANK[c]:
            self.col[cy][cx] = colour

    def blob(self, x, y, colour, r=1):
        if r <= 0:
            self.dot(x, y, colour)
            return
        for dx in range(-r, r + 1):
            for dy in range(-r, r + 1):
                if dx * dx + dy * dy <= r * r:
                    self.dot(x + dx, y + dy, colour)

    def label(self, x, y, s, colour="label"):
        """Text at pixel (x, y), in whole cells; never over another label."""
        cx, cy = int(x // 2), int(y // 4)
        if not 0 <= cy < self.h or not s:
            return
        cx = max(0, min(cx, self.w - len(s)))
        if any((cy, cx + i) in self.text for i in range(-1, len(s) + 1)):
            return
        for i, ch in enumerate(s[: self.w]):
            self.text[(cy, cx + i)] = (ch, colour)

    def rows(self):
        out = []
        for y in range(self.h):
            runs, cur, buf = [], None, ""
            for x in range(self.w):
                if (y, x) in self.text:
                    ch, c = self.text[(y, x)]
                elif not self.bits[y][x] and (y, x) in self.fill:
                    ch, c = self.fill[(y, x)]
                else:
                    b = self.bits[y][x]
                    ch, c = (chr(0x2800 + b), self.col[y][x]) if b else (" ", None)
                if c != cur and buf:
                    runs.append((buf, cur))
                    buf = ""
                cur, buf = c, buf + ch
            if buf:
                runs.append((buf, cur))
            out.append(runs)
        return out


# ---------------------------------------------------------------------------------------------- geometry

def view(p, yaw=0.0):
    """World point -> view space (x right, y up, z toward the viewer)."""
    x, y, z = p
    c, s = math.cos(yaw), math.sin(yaw)
    x, z = x * c + z * s, -x * s + z * c
    c, s = math.cos(TILT), math.sin(TILT)
    return x, y * c - z * s, y * s + z * c


def hidden(v):
    """Is a view-space point behind the planet?"""
    return v[2] < 0 and v[0] * v[0] + v[1] * v[1] < 1


def orbit_params(i):
    """Machine i's orbit: radius, inclination, node angle, angular speed. Real circles, each tilted its own way."""
    r = 1.45 + 0.13 * (i % 4)
    inc = math.radians((14, -22, 30, -9)[i % 4])
    node = 1.1 * i
    speed = 0.06 + 0.012 * (i % 3)
    return r, inc, node, speed


def orbit_point(i, n, t, a=None):
    """World position of machine i of n at time t (or at orbit angle a): a circle of radius r inclined by inc."""
    r, inc, node, speed = orbit_params(i)
    if a is None:
        a = t * speed + 2 * math.pi * i / max(n, 1)
    x, z = r * math.cos(a), r * math.sin(a)                    # in the equatorial plane
    y, z = z * math.sin(inc), z * math.cos(inc)                 # tip it about the x axis
    c, s = math.cos(node), math.sin(node)                       # swing the tilt round the pole
    return x * c + z * s, y, -x * s + z * c


def _land_value(lat, lon):
    """Smooth, wrapping 'continents' (integer longitude frequencies, so they join up at the date line)."""
    return (math.sin(2 * lon + 0.8) * math.cos(1.6 * lat) + 0.7 * math.sin(3 * lon - 2.1 * lat + 2.0)
            + 0.45 * math.cos(5 * lon + 3.3 * lat - 0.6) + 0.25 * math.sin(9 * lon - 5 * lat)
            - 0.35 * abs(math.sin(lat)) ** 3)


LAT_N, LON_N = gvland.N_LAT, gvland.N_LON
# Real continents (Natural Earth). Seen from outside with north up, east is to the right, which is *decreasing* longitude
# index here (a point right of centre has a smaller view angle), so column j holds longitude -j degrees.
LAND = [[gvland.LAND[i][(LON_N // 2 - j) % LON_N] for j in range(LON_N)] for i in range(LAT_N)]
_SPHERE = {}


def _sphere(pw, ph, cx, cy, rs, ox, oy, aspect=1.0):
    """For every canvas pixel on the planet: (px, py, lat index, view longitude, light, rim). Cached per camera position."""
    key = (pw, ph, round(cx, 1), round(cy, 1), round(rs, 1), round(ox, 3), round(oy, 3), round(aspect, 3))
    hit = _SPHERE.get(key)
    if hit is not None:
        return hit
    if len(_SPHERE) > 48:
        _SPHERE.clear()
    out = []
    ct, st = math.cos(TILT), math.sin(TILT)
    ry = rs / aspect                                            # a dot is `aspect` times taller than it is wide
    y0, y1 = max(0, int(cy - (1 + oy) * ry) - 1), min(ph, int(cy + (1 - oy) * ry) + 2)
    x0, x1 = max(0, int(cx - (1 + ox) * rs) - 1), min(pw, int(cx + (1 - ox) * rs) + 2)
    for py in range(y0, y1):
        vy = -(py - cy) / ry + oy
        for px in range(x0, x1):
            vx = (px - cx) / rs + ox
            d = vx * vx + vy * vy
            if d >= 1:
                continue
            vz = math.sqrt(1 - d)
            wy, wz = vy * ct + vz * st, -vy * st + vz * ct           # undo the tilt
            lat = math.asin(max(-1.0, min(1.0, wy)))
            vlon = math.atan2(wz, vx)
            light = vx * LIGHT[0] + vy * LIGHT[1] + vz * LIGHT[2]
            li = min(LAT_N - 1, int((lat + math.pi / 2) / math.pi * LAT_N))
            out.append((px, py, li, vlon, light, d > 0.90))
    _SPHERE[key] = out
    return out


STARS = [((i * 0.6180339887) % 1, (i * 0.7548776662 + 0.31) % 1, i) for i in range(1, 28)]


# Big cities (lat, lon east): lights on the night side
CITIES = [(40.7, -74.0), (34.1, -118.2), (41.9, -87.6), (29.8, -95.4), (33.7, -84.4), (25.8, -80.2), (47.6, -122.3), (37.8, -122.4),
          (39.7, -105.0), (43.7, -79.4), (45.5, -73.6), (19.4, -99.1), (20.7, -103.3), (4.7, -74.1), (-12.0, -77.0), (-33.4, -70.6),
          (-34.6, -58.4), (-23.5, -46.6), (-22.9, -43.2), (10.5, -66.9), (51.5, -0.1), (48.9, 2.4), (52.5, 13.4), (40.4, -3.7),
          (41.9, 12.5), (55.8, 37.6), (59.3, 18.1), (52.4, 4.9), (50.1, 8.7), (41.0, 29.0), (30.0, 31.2), (6.5, 3.4), (-26.2, 28.0),
          (-1.3, 36.8), (33.6, -7.6), (24.7, 46.7), (25.2, 55.3), (35.7, 51.4), (24.9, 67.0), (28.6, 77.2), (19.1, 72.9), (13.1, 80.3),
          (12.97, 77.6), (23.8, 90.4), (13.8, 100.5), (1.35, 103.8), (-6.2, 106.8), (14.6, 121.0), (22.3, 114.2), (31.2, 121.5),
          (39.9, 116.4), (23.1, 113.3), (30.6, 104.1), (37.6, 127.0), (35.7, 139.7), (34.7, 135.5), (-33.9, 151.2), (-37.8, 145.0),
          (-27.5, 153.0), (-31.95, 115.9), (-36.85, 174.8), (21.3, -157.9), (61.2, -149.9), (49.3, -123.1), (32.8, -96.8),
          (39.95, -75.2), (42.4, -71.1), (38.9, -77.0), (36.2, -115.1), (33.4, -112.1), (35.0, -80.8), (34.7, -82.8)]
RAMP_LAND = " .:-=+*#%@"
RAMP_SEA = "   ..··"


def moon_phase(now):
    """0 = new, 0.5 = full; from the mean synodic month."""
    return ((now - 947182440) / 86400.0 / 29.530588853) % 1.0


def sun_position(now):
    """(latitude, longitude east) in radians of the point where the sun is overhead at unix time now."""
    import time as _t
    g = _t.gmtime(now)
    hours = g.tm_hour + g.tm_min / 60 + g.tm_sec / 3600
    dec = -23.44 * math.cos(2 * math.pi * (g.tm_yday + 10) / 365)
    return math.radians(dec), math.radians(-15 * (hours - 12))


def frame(w, h, t, machines, focus=None, zoom=0.0, intro=1.0, aspect=1.0, cam_state=None, mark=None, sun=None,
          style="solid", aurora=False, now=None, sky=True):
    """aspect: a braille dot's height / width on this screen (from the terminal's pixel size); 1.0 = square.
    cam_state: a dict kept between frames; when given, the camera glides to a new focus instead of snapping.
    mark: a machine to light up without moving the camera (the list's highlighted session).
    sun: (lat, lon) of the subsolar point; the side of the Earth where it's night right now is drawn dark. None = no real night.
    style: "solid" (a shaded sphere of characters, city lights at night) or "dots" (braille stipple). aurora: curtains at the poles.
    now: wall-clock time for the moon's phase; sky: draw the sun and moon."""
    if w <= 0 or h <= 0:
        return Canvas(max(0, w), max(0, h)).rows()
    aspect = max(0.5, min(2.0, aspect or 1.0))
    cv = Canvas(w, h)
    pw, ph = w * 2, h * 4
    R = min(pw * 0.30, ph * 0.33 * aspect)
    yaw = t * 0.06
    n = len(machines)
    z = max(0.0, min(1.0, zoom))
    ease = z * z * (3 - 2 * z)                                  # smoothstep: the camera eases in and settles
    k = max(0.0, min(1.0, intro))
    grow = 0.06 + 0.94 * (1 - (1 - k) ** 3)                     # opening: the planet rushes in from far away
    scale = (1 + 2.4 * ease) * grow
    rs = R * scale
    world = {m["name"]: orbit_point(i, n, t) for i, m in enumerate(machines)}
    cam = 0.0
    if focus in world:                                          # swing round the planet so the chosen machine faces us, off to one side
        wx, _, wz = world[focus]
        want = 0.6 - math.atan2(wx, wz)
        want = (want + math.pi) % (2 * math.pi) - math.pi
        cam = want * ease
    fx, fy = (view(world[focus], cam)[:2]) if focus in world else (0.0, 0.0)
    ox, oy = fx * ease, fy * ease
    if cam_state is not None:                                   # glide: ease the angle (the short way round) and the offset
        last = cam_state.get("t")
        if last is not None and 0 <= t - last < 1.0:
            f = min(1.0, (t - last) * 5.0)
            d = (cam - cam_state["cam"] + math.pi) % (2 * math.pi) - math.pi
            cam = cam_state["cam"] + d * f
            ox = cam_state["ox"] + (ox - cam_state["ox"]) * f
            oy = cam_state["oy"] + (oy - cam_state["oy"]) * f
        cam_state.update(t=t, cam=cam, ox=ox, oy=oy)
    pos = {name: view(p, cam) for name, p in world.items()}
    cx, cy = pw / 2, ph / 2

    def scr(v):
        return cx + (v[0] - ox) * rs, cy - (v[1] - oy) * rs / aspect

    # a few still stars, drifting a little as the camera moves, never in front of the planet
    for u, v, i in STARS:
        sx = (u * pw - ox * rs * 0.08 + cam * pw * 0.15) % pw
        sy = (v * ph + oy * rs * 0.08) % ph
        if ((sx - cx) / rs + ox) ** 2 + (-(sy - cy) * aspect / rs + oy) ** 2 < 1.02:
            continue
        cv.dot(sx, sy, "star")

    if sky and sun is not None and k >= 0.9:
        draw_sky(cv, sun, now, yaw, cam, cx, cy, rs, aspect, ox, oy, pw, ph, t)

    # the planet: dithered by light, continents dense, oceans sparse, a dark side, a bright rim
    if sun is not None:
        sd, sl = math.sin(sun[0]), math.cos(sun[0])
    if style == "solid":
        solid_planet(cv, w, h, cx, cy, rs, ox, oy, aspect, yaw, cam, sun, ease, aurora=aurora, t=t)
        lv = _view_of(sun[0], sun[1], yaw, cam) if sun is not None else LIGHT
        steps = int(2 * math.pi * rs * 1.2)                     # a crisp outline: the planet's edge, one dot wide
        for q in range(steps):
            a_ = 2 * math.pi * q / steps
            ex, ey = math.cos(a_), math.sin(a_)
            lit = ex * lv[0] + ey * lv[1] > -0.05
            if lit or q % 2 == 0:                               # solid on the day side, dotted (but there) on the night side
                cv.dot(cx + (ex - ox) * rs, cy - (ey - oy) * rs / aspect, "rim")
    for px, py, li, vlon, light, rim in (() if style == "solid" else _sphere(pw, ph, cx, cy, rs, ox, oy, aspect)):
        lon = (vlon + yaw + cam) % (2 * math.pi)
        col_i = int(lon / (2 * math.pi) * LON_N) % LON_N
        land = LAND[li][col_i]
        lit = max(0.0, light)
        if sun is not None:                                     # column j is longitude -j degrees
            lat = (li + 0.5) / LAT_N * math.pi - math.pi / 2
            day = math.sin(lat) * sd + math.cos(lat) * sl * math.cos(math.radians(-col_i) - sun[1])
            lit = 0.0 if day < 0 else max(0.3, lit)              # real night is dark; the day side always shows
        thr = (px * 0.7548776662 + py * 0.5698402910) % 1.0       # R2 low-discrepancy stipple: no stripes
        if rim:                                                 # the whole outline, bright where lit
            if thr < 0.35:
                cv.dot(px, py, "rim" if light > 0.05 else "night")
            continue
        if lit < 0.12:                                          # night side: dim, but the disc stays whole
            if thr < (0.18 if land else 0.03):
                cv.dot(px, py, "night")
            continue
        dens = ((0.12 + 0.88 * lit ** 0.8) if land else (0.01 + 0.13 * lit)) * (1 - 0.6 * ease)
        if thr < dens:
            cv.dot(px, py, "land" if land else "ocean")

    if aurora:
        draw_aurora(cv, w, h, cx, cy, rs, ox, oy, aspect, t)
    if k < 0.55:                                                # machines arrive once the planet is in
        return sweep(cv.rows(), k, w)

    # orbits: only the picked machine's path, a true inclined circle, dotted, hidden where the planet is in front of it
    for i, m in enumerate(machines):
        if k < 0.55 + 0.1 * i or m["name"] not in (focus, mark):
            continue
        steps = max(60, int(2 * math.pi * orbit_params(i)[0] * rs / 3))
        for q in range(0, steps, 5):
            v = view(orbit_point(i, n, t, a=2 * math.pi * q / steps), cam)
            if not hidden(v):
                cv.dot(*scr(v), "orbit")

    # links: each reporting machine to the hub, a dotted arc lifted off the planet; a dot runs along it when a report lands
    hub = next((i for i, m in enumerate(machines) if m.get("hub")), None)
    if hub is not None and k >= 0.75:
        for i, m in enumerate(machines):
            age = m.get("link_age")
            if i == hub or age is None:
                continue
            a, b = world[m["name"]], world[machines[hub]["name"]]
            if age > 90:                                        # silent: a few red dashes stay up until it's back
                for q in range(0, 64, 8):
                    v = view(link_point(a, b, q / 64), cam)
                    if not hidden(v):
                        cv.dot(*scr(v), "bad")
                continue
            pulse = m.get("pulse")
            if pulse is None or not 0 <= pulse < 1.0:            # quiet otherwise: a link only shows while a report travels
                continue
            head = pulse / 0.8
            for q in range(0, 64, 3):                             # a short comet: the dot and a fading tail behind it
                s_ = q / 64
                if head - 0.35 <= s_ <= min(head, 1.0):
                    v = view(link_point(a, b, s_), cam)
                    if not hidden(v):
                        cv.dot(*scr(v), "link")
            if head <= 1.0:
                v = view(link_point(a, b, head), cam)
                if not hidden(v):
                    cv.blob(*scr(v), "label", 1)

    # machines, and their agents circling them; the picked one first, so its labels win any overlap
    for i, m in sorted(enumerate(machines), key=lambda im: im[1]["name"] not in (focus, mark)):
        if k < 0.55 + 0.1 * i:
            continue
        v = pos[m["name"]]
        behind = hidden(v)
        x, y = scr(v)
        me = m["name"] == focus
        need = sum(1 for s in m["agents"] if s == "blocked")
        work = sum(1 for s in m["agents"] if s == "working")
        col = "focus" if (me and ease > 0.2) or m["name"] == mark else "bad" if need else "machine"
        sat = me and ease > 0.15
        if need and not behind:                                 # something here needs you: a ring that keeps opening out
            rr = 3 + (t * 6) % 7
            for q in range(0, 24):
                a_ = 2 * math.pi * q / 24
                cv.dot(x + rr * math.cos(a_), y + rr * math.sin(a_) / max(0.5, aspect) * 0.9, "bad")
        if sat:
            satellite(cv, x, y, col, 0.8 + 1.2 * ease)
        elif not behind:
            cv.blob(x, y, col, 1)
            cv.dot(x - 2, y, col)
            cv.dot(x + 2, y, col)
        tag = m["name"].upper() + (f" !{need}" if need else "") + (f" ●{work}" if work and not need else "")
        if sat:
            cv.label(x - len(tag), y - 4 * (1 + ease) - 7, tag, col)
        elif behind:
            cv.label(x + 4, y - 4, m["name"].upper(), "star")
        else:
            cv.label(x + 4, y - 4, tag, col if col != "machine" else "label")
        if behind:
            continue
        cnt = min(len(m["agents"]), 24)
        close = me and ease > 0.5
        if close:                                               # up close: a wide, slow, readable ring around the satellite
            rx, ry = pw * 0.36 * ease, ph * 0.34 * ease
            for q in range(0, 240, 3):
                a = 2 * math.pi * q / 240
                cv.dot(x + rx * math.cos(a), y + ry * math.sin(a), "orbit")
        else:
            rx, ry = 4 + 0.8 * min(cnt, 8), 2.2 + 0.4 * min(cnt, 8)
        for j, st in enumerate(m["agents"][:cnt]):
            spin = 0.08 if close else (0.5 if st == "working" else 0.18)
            a = t * spin + 2 * math.pi * j / max(cnt, 1)
            ax, ay = x + rx * math.cos(a), y + ry * math.sin(a)
            ca = STATUS_COL.get(st, "idle")
            pulse = st == "blocked" and int(t * 2) % 2 == 0
            cv.blob(ax, ay, ca, 1 if (close and st != "idle") or pulse else 0)
            if close and j < len(m.get("labels") or []):
                name = m["labels"][j][:18]
                lx = ax + 5 if math.cos(a) >= 0 else ax - 5 - 2 * len(name)
                cv.label(lx, ay - 1, name, ca if ca != "idle" else "label")
    return sweep(cv.rows(), k, w)


def _view_of(lat, lon_east, yaw, cam):
    """A point on the planet (radians, longitude east) -> view space. Column j of LAND is longitude -j, and its frame
    longitude is vlon + yaw + cam, so vlon = -lon - yaw - cam."""
    vlon = -lon_east - yaw - cam
    wx, wy, wz = math.cos(lat) * math.cos(vlon), math.sin(lat), math.cos(lat) * math.sin(vlon)
    ct, st = math.cos(TILT), math.sin(TILT)
    return wx, wy * ct - wz * st, wy * st + wz * ct


def solid_planet(cv, w, h, cx, cy, rs, ox, oy, aspect, yaw, cam, sun, ease, aurora=False, t=0.0):
    """The planet as one shaded sphere of characters: land in a dense ramp, sea in a light one, the night side nearly dark
    with the big cities lit."""
    ct, st = math.cos(TILT), math.sin(TILT)
    ry = rs / aspect
    lv = _view_of(sun[0], sun[1], yaw, cam) if sun is not None else LIGHT   # light from where the sun really is
    if sun is not None:
        sd, sl = math.sin(sun[0]), math.cos(sun[0])
    for row in range(h):
        py = row * 4 + 2
        vy = -(py - cy) / ry + oy
        if abs(vy) > 1.02:
            continue
        for col in range(w):
            px = col * 2 + 1
            vx = (px - cx) / rs + ox
            d = vx * vx + vy * vy
            if d >= 1:
                continue
            vz = math.sqrt(1 - d)
            wy, wz = vy * ct + vz * st, -vy * st + vz * ct
            lat = math.asin(max(-1.0, min(1.0, wy)))
            lon = (math.atan2(wz, vx) + yaw + cam) % (2 * math.pi)
            ci = int(lon / (2 * math.pi) * LON_N) % LON_N
            li = min(LAT_N - 1, int((lat + math.pi / 2) / math.pi * LAT_N))
            land = LAND[li][ci]
            day = vx * lv[0] + vy * lv[1] + vz * lv[2]
            if aurora:                                          # a rippling oval of light around each pole, on the ground
                band = 62 + 6 * math.sin(3 * lon + t * 0.6)
                glow = math.exp(-((abs(math.degrees(lat)) - band) / 8.0) ** 2) * (0.7 + 0.3 * math.sin(7 * lon - t * 1.8))
                if glow > 0.25:
                    strong = glow > 0.55
                    ch = ("%" if glow > 0.8 else ";" if strong else ":") if day < 0 else "·"
                    if day >= 0 and land:
                        ch = RAMP_LAND[max(2, min(len(RAMP_LAND) - 1, int((0.3 + 0.7 * min(1.0, day * 1.6)) * (len(RAMP_LAND) - 1) + 0.5)))]
                    cv.fill[(row, col)] = (ch, "aurora2" if strong and (int(lon * 9 + t) % 3 == 0) else "aurora")
                    continue
            if day < 0:                                         # night: only the land, faintly
                edge = d > 0.86                                     # a faint rim keeps the dark side round
                cv.fill[(row, col)] = (":" if land and day > -0.12 else "." if land or edge else " ", "night")
                continue
            b = (0.3 + 0.7 * min(1.0, day * 1.6)) * (1 - 0.4 * ease)
            if land:
                ch = RAMP_LAND[max(2, min(len(RAMP_LAND) - 1, int(b * (len(RAMP_LAND) - 1) + 0.5)))]
                cv.fill[(row, col)] = (ch, "land")
            else:
                ch = RAMP_SEA[max(0, min(len(RAMP_SEA) - 1, int(b * (len(RAMP_SEA) - 1))))]
                if ch != " ":
                    cv.fill[(row, col)] = (ch, "ocean")
    if sun is None:
        return
    for lat_d, lon_d in CITIES:                                 # city lights where it's dark now
        lat, lon = math.radians(lat_d), math.radians(lon_d)
        if math.sin(lat) * sd + math.cos(lat) * sl * math.cos(lon - sun[1]) >= -0.02:
            continue
        v = _view_of(lat, lon, yaw, cam)
        if v[2] <= 0.05:
            continue
        col, row = int((cx + (v[0] - ox) * rs) // 2), int((cy - (v[1] - oy) * ry) // 4)
        if 0 <= row < h and 0 <= col < w:
            cv.fill[(row, col)] = ("·", "city")


def draw_sky(cv, sun, now, yaw, cam, cx, cy, rs, aspect, ox, oy, pw, ph, t):
    """The sun off to the side the light really comes from, and the moon in its real phase, roughly where it is."""
    import time as _t
    now = now if now is not None else _t.time()
    ry = rs / aspect
    sv = _view_of(sun[0], sun[1], yaw, cam)
    dx, dy = sv[0], sv[1]
    n = math.hypot(dx, dy) or 1.0
    dx, dy = (dx / n, dy / n) if n > 0.2 else (-0.7, 0.7)
    sx = cx + dx * rs * 1.55
    sy = cy - dy * ry * 1.55
    col, row = int(sx // 2), int(sy // 4)
    art = [" \\ | / ", "-- O --", " / | \\ "] if int(t * 0.8) % 2 else [" .\\|/. ", "-- O --", " '/|\\' "]
    if sv[2] < -0.2:                                            # behind us: just a glow at the edge
        art = ["  .  ", ". O .", "  '  "]
    cw = cv.w
    col = max(0, min(cw - len(art[0]), col - len(art[0]) // 2))
    row = max(0, min(cv.h - 3, row - 1))
    for i, line in enumerate(art):
        for j, ch in enumerate(line):
            if ch != " " and (row + i, col + j) not in cv.text:
                cv.text[(row + i, col + j)] = (ch, "sun")
    # the moon: east of the sun by its phase angle, a little disc of dots lit on the sun's side
    ph_ = moon_phase(now)
    mv = _view_of(0.0, sun[1] + ph_ * 2 * math.pi, yaw, cam)
    mx, my = cx + (mv[0] - ox) * rs * 1.9, cy - (mv[1] - oy) * ry * 1.9
    if mv[2] < 0 and (mv[0] * 1.9) ** 2 + (mv[1] * 1.9) ** 2 < 1:
        return                                                  # behind the planet
    mx, my = max(6, min(pw - 6, mx)), max(6, min(ph - 6, my))
    lit = math.cos(2 * math.pi * ph_)                           # 1 new .. -1 full
    side = 1 if dx >= 0 else -1
    r = 4
    for ddx in range(-r, r + 1):
        for ddy in range(-r, r + 1):
            if ddx * ddx + ddy * ddy > r * r:
                continue
            u = ddx / r * side                                  # +1 toward the sun
            edge = math.sqrt(max(0.0, 1 - (ddy / r) ** 2))
            if u >= lit * edge:
                cv.dot(mx + ddx, my + ddy * 0.9, "moon")
            elif ddx * ddx + ddy * ddy >= (r - 1) ** 2:
                cv.dot(mx + ddx, my + ddy * 0.9, "night")


def draw_aurora(cv, w, h, cx, cy, rs, ox, oy, aspect, t):
    """Curtains of light over the north pole (and a fainter southern one), rippling."""
    ry = rs / aspect
    top = cy - (1 - oy) * ry                                    # pixel y of the planet's top edge
    bot = cy + (1 + oy) * ry
    x0, x1 = int((cx - (0.75 + ox) * rs) // 2), int((cx + (0.75 - ox) * rs) // 2)
    for col in range(max(0, x0), min(w, x1 + 1)):
        u = (col * 2 - cx) / rs + ox                            # -0.75 .. 0.75 across
        wave = math.sin(col * 0.35 + t * 1.3) + 0.6 * math.sin(col * 0.13 - t * 0.7) + 0.4 * math.sin(col * 0.9 + t * 2.1)
        if (col * 7 + int(t * 1.5)) % 3 == 0:                   # gaps between the strands
            continue
        height = (1 - (u / 0.75) ** 2) * (1.3 + 0.8 * wave)      # rows tall
        base = int((top + (1 - math.sqrt(max(0, 1 - u * u))) * ry * 0.9) // 4)   # follow the curve of the planet's top
        for i in range(int(max(0, height))):
            row = base - i
            if 0 <= row < h and (row, col) not in cv.text:
                fade = i / max(1, height)
                ch = "│" if fade < 0.5 else "╎" if fade < 0.8 else "'"
                cv.text[(row, col)] = (ch, "aurora" if (col + int(t * 2)) % 5 else "aurora2")
        sh = (1 - (u / 0.75) ** 2) * (1.2 + 0.8 * math.sin(col * 0.4 - t * 1.1))
        for i in range(int(max(0, sh))):                       # the southern one, fainter, below
            row = int(bot // 4) + 1 + i
            if 0 <= row < h and (row, col) not in cv.text and (col + i) % 2 == 0:
                cv.text[(row, col)] = ("╎" if i == 0 else "'", "aurora2")


def link_point(a, b, s):
    """World point s (0..1) along the arc from a to b: the straight line pushed out to a rising-and-falling height, clear of the planet."""
    p = [a[j] + (b[j] - a[j]) * s for j in range(3)]
    n = math.sqrt(sum(c * c for c in p)) or 1.0
    ra, rb = math.sqrt(sum(c * c for c in a)), math.sqrt(sum(c * c for c in b))
    r = ra + (rb - ra) * s + 0.35 * math.sin(math.pi * s)
    r = max(r, 1.08)
    return tuple(c / n * r for c in p)


def sweep(rows, k, w):
    """The opening scan: a bright band crossing the picture as the planet arrives (k 0..1). Recolours dots, adds nothing."""
    if not 0 < k < 1:
        return rows
    col = int(k * w)
    out = []
    for runs in rows:
        cells = [(ch, c) for text, c in runs for ch in text]
        for x in range(max(0, col - 2), min(len(cells), col + 1)):
            ch, c = cells[x]
            if ch != " " and c not in ("label",):
                cells[x] = (ch, "focus" if x == col else "rim")
        merged, cur, buf = [], None, ""
        for ch, c in cells:
            if c != cur and buf:
                merged.append((buf, cur))
                buf = ""
            cur, buf = c, buf + ch
        if buf:
            merged.append((buf, cur))
        out.append(merged)
    return out


def satellite(cv, x, y, col, s=1.0):
    """A small satellite: a solid body with two striped solar panels."""
    b = 2.5 * s
    for dx in range(-int(b), int(b) + 1):
        for dy in range(-int(b), int(b) + 1):
            cv.dot(x + dx, y + dy, col)
    for side in (-1, 1):
        x0, x1 = x + side * (b + 2), x + side * (b + 2 + 8 * s)
        lo, hi = sorted((x0, x1))
        for px in range(int(lo), int(hi) + 1):
            cv.dot(px, y - 2 * s, "orbit")
            cv.dot(px, y + 2 * s, "orbit")
            if int(px - lo) % 3 == 0:
                for py in range(int(-2 * s), int(2 * s) + 1):
                    cv.dot(px, y + py, "orbit")
        cv.dot(x + side * (b + 1), y, col)


# ---------------------------------------------------------------------------------------------- the opening
NAME, NOISE = "GOD VIEW", "#%@*+=-:/\\<>|"
OPENS_S, SETTLED, LEAVES, GONE = 1.5, 0.86, 1.0, 1.36        # the app's own opening (Opening.swift), a little slower
_FLIES, BLANK = {}, (" ", None)


def opening_name(s):
    """The name after s seconds: letters settle from the left, the rest is noise."""
    at = [0.16 + 0.05 * i for i in range(len(NAME))]
    return "".join(c if c == " " or s >= at[i] else " " if s < at[i] - 0.3 else NOISE[(i * 7 + int(s * 28)) % len(NOISE)] for i, c in enumerate(NAME))


def _turned(sun, s):
    """The moment to draw the planet at, so that its day side faces you whatever the hour."""
    return ((-sun[1] - math.pi / 2 - 0.9) % (2 * math.pi) + s * 0.6) / 0.06 if sun else s


def _cells(rows):
    return {(y, x0 + i): (ch, col) for y, runs in enumerate(rows) for x0, (text, col) in zip(_starts(runs), runs) for i, ch in enumerate(text) if ch != " "}


def _starts(runs):
    x = 0
    for text, _ in runs:
        yield x
        x += len(text)


def _flies(w, h, aspect, sun, style):
    """The planet at rest, drawn once: [(cell, character, colour, start, bend, delay, flight)], and when each place on the screen is uncovered."""
    key = (w, h, round(aspect, 2), sun and round(sun[1], 2), style)
    if key not in _FLIES:
        rnd, out, r = random.Random(7), [], min(w * 0.60, h * 1.32 * aspect)         # the planet's radius in dots
        for (y, x), (ch, col) in _cells(frame(w, h, _turned(sun, 0.7), [], aspect=aspect, sun=sun, style=style, sky=False)).items():
            a, far = rnd.uniform(0, 2 * math.pi), r * rnd.uniform(2.0, 4.6)
            spot = lambda ang, d: (w / 2 + math.cos(ang) * d / 2, h / 2 + math.sin(ang) * d / 4 / aspect)      # noqa: E731  dots to cells
            start, bend = ((x, y), (x, y)) if col == "star" else (spot(a, far), spot(a + 1.5, far * 0.45))
            out.append(((y, x), ch, col, start, bend, rnd.uniform(0, 0.16), rnd.uniform(0.40, 0.56)))
        rim = [[math.hypot((x - w / 2) / (w / 2), (y - h / 2) / (h / 2)) / 1.42 + ((x * 73 + y * 151) % 17) / 17 * 0.2 for x in range(w)] for y in range(h)]
        _FLIES.clear()
        _FLIES[key] = out, rim
    return _FLIES[key]


def opening(w, h, age, aspect=1.0, sun=None, style="solid"):
    """The opening `age` seconds after the start, for the whole screen: [(row, column, text, colour)], or None when it is over or has no room.
    The planet comes together from flying characters while the name works itself out of noise; then it grows past you, and what is under it shows."""
    s = age / OPENS_S
    if w < 40 or h < 14 or not 0 <= s < GONE:
        return None
    q = max(0.0, (s - LEAVES) / (GONE - LEAVES)) ** 2
    flies, rim = _flies(w, h, aspect, sun, style)
    cells, dots = {}, {}
    if q:                                                            # every character moves outward: near the middle slowly, outside fast
        big, mx, my = 1 + 2.2 * q, w / 2, h / 2
        for (y, x), ch, col, *_ in flies:
            at = (int(my + (y - my) * big + 0.5), int(mx + (x - mx) * big + 0.5))
            if 0 <= at[0] < h and 0 <= at[1] < w:
                cells[at] = (ch, col)
    for (y, x), ch, col, (x0, y0), (x1, y1), wait, flight in () if q else flies:
        t = (s - wait) / flight
        if t >= 1:
            cells[(y, x)] = (ch, col)
        elif t > 0.06:
            e = t * t * (3 - 2 * t)
            a, b, c = (1 - e) ** 2, 2 * e * (1 - e), e * e
            dx, dy = int((a * x0 + b * x1 + c * x) * 2 + 1), int((a * y0 + b * y1 + c * y) * 4 + 2)      # as a dot: eight steps to a cell, so it glides
            for dy in (dy, dy + 1) if t > 0.35 else (dy,):
                at = (dy // 4, dx // 2)
                if 0 <= at[0] < h and 0 <= at[1] < w:
                    dots[at] = dots.get(at, (0,))[0] | BRAILLE[dy % 4][dx % 2], col if t > 0.3 else "star"
    for at, (bits, col) in dots.items():
        cells.setdefault(at, (chr(0x2800 + bits), col))
    if q < 0.25:
        wide = 2 if w >= 60 else 1                                   # as in the app, the letters stand apart
        text = (" " * wide).join(opening_name(s))
        y, x0 = min(h - 2, int(h / 2 + min(w * 0.15 / aspect, h * 0.33)) + 2), (w - len(text)) // 2
        for i in range(-2, len(text) + 2):
            cells[(y, x0 + i)] = (text[i] if 0 <= i < len(text) else " ", "name")
    out, edge = [], 1.25 * q                         # a hole that opens from the middle, with a ragged rim
    for y in range(h):
        row, run, x0, cur, far = rim[y], [], 0, None, not q or min(rim[y]) >= edge
        for x in range(w):
            if far or row[x] >= edge:
                ch, col = cells.get((y, x), BLANK)
                if run and col != cur:
                    out.append((y, x0, "".join(run), cur))
                    run = []
                if not run:
                    x0, cur = x, col
                run.append(ch)
            elif run:
                out.append((y, x0, "".join(run), cur))
                run = []
        if run:
            out.append((y, x0, "".join(run), cur))
    return out
