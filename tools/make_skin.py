#!/usr/bin/env python3
"""Generate Stream's Netflix-grade skin XMLs and crisp supersampled UI assets.

Run after changing anything below:

    python3 tools/make_skin.py

Generated windows (1080p coordinates + touch variants):
  - script-stream-home.xml / -touch.xml     : Home, Movies, Shows, YouTube, Live TV, Sports, My Stuff, Settings
  - script-stream-grid.xml / -touch.xml     : Full-screen poster/video browse grid & episode list
  - script-stream-title.xml / -touch.xml    : Movie & Show detail page with Netflix CTA bar, episodes, More Like This
  - script-stream-search.xml / -touch.xml   : Compact 6x6 keyboard, Voice Mode QR card, instant live results
  - script-stream-menu.xml / -touch.xml     : Dark-glass Netflix ActionSheet replacing stock Kodi context/select popups
  - script-stream-loading.xml               : Cinematic full-bleed pre-play loading screen (replaces DialogProgress)
  - script-stream-next.xml                  : Rich Netflix Up Next card with episode still & sweeping countdown CTA
"""
import math
import os
import re
import struct
import zlib

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'script.stream', 'resources', 'skins', 'Default')
XML = os.path.join(ROOT, '1080i')
MEDIA = os.path.join(ROOT, 'media')

ROWS = 18
FIRST = 200
BROWSE_FIRST = 400
TABS, CLOSE, SEARCH, GEAR, PROFILE, FILTER, BACK = 100, 110, 120, 130, 140, 160, 170
TOUCH = {'on': False}
SCALE = 1.25  # tile growth factor in touch layouts
BG = (0x10, 0x10, 0x10)  # uniform deep Netflix cinema black (matches hero fades with zero seam)
TOP_BAR = (
    'Control.HasFocus(100) | Control.HasFocus(110) | Control.HasFocus(120) | '
    'Control.HasFocus(130) | Control.HasFocus(140) | Control.HasFocus(160)'
)
SLIDE = '<animation effect="slide" end="0,44" time="0" condition="!String.IsEmpty(Window.Property(filters))">Conditional</animation>'


# ---------- pure-Python supersampled PNG generator (no PIL needed) ----------

def png(path, width, height, pixel):
    """Write an RGBA PNG; pixel(x, y) returns (r, g, b, a)."""
    raw = bytearray()
    for y in range(height):
        raw.append(0)
        for x in range(width):
            raw.extend(pixel(x, y))

    def chunk(kind, data):
        body = kind + data
        return struct.pack('>I', len(data)) + body + struct.pack('>I', zlib.crc32(body) & 0xFFFFFFFF)

    out = b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 6, 0, 0, 0))
    out += chunk(b'IDAT', zlib.compress(bytes(raw), 9)) + chunk(b'IEND', b'')
    with open(path, 'wb') as f:
        f.write(out)


def _rrect_sdf(px, py, width, height, radius):
    """Signed distance to a rounded rectangle [0..width] x [0..height] (negative inside, positive outside)."""
    hx, hy = width * 0.5, height * 0.5
    dx = abs(px - hx) - (hx - radius)
    dy = abs(py - hy) - (hy - radius)
    outside = math.hypot(max(dx, 0.0), max(dy, 0.0))
    inside = min(max(dx, dy), 0.0)
    return outside + inside - radius


def rounded(path, width, height, radius, color=(255, 255, 255)):
    """A filled rounded rectangle with fast 4x4 supersampled anti-aliased corners."""
    def pixel(x, y):
        d = _rrect_sdf(x + 0.5, y + 0.5, width, height, radius)
        if d <= -1.2:
            return color + (255,)
        if d >= 1.2:
            return (0, 0, 0, 0)
        hits = sum(
            1 for i in range(4) for j in range(4)
            if _rrect_sdf(x + (i + 0.5) / 4, y + (j + 0.5) / 4, width, height, radius) <= 0.0
        )
        return color + (hits * 255 // 16,)
    png(path, width, height, pixel)


def hollow_frame(path, width, height, radius, stroke=3.5, color=(255, 255, 255)):
    """Razor-sharp hollow rounded-rectangle focus ring drawn ON TOP of poster/video artwork."""
    def pixel(x, y):
        d = _rrect_sdf(x + 0.5, y + 0.5, width, height, radius)
        if d > 1.2 or d < -stroke - 1.2:
            return (0, 0, 0, 0)
        if -stroke + 1.0 <= d <= -1.0:
            return color + (255,)
        hits = 0
        for i in range(4):
            for j in range(4):
                sd = _rrect_sdf(x + (i + 0.5) / 4, y + (j + 0.5) / 4, width, height, radius)
                if -stroke <= sd <= 0.0:
                    hits += 1
        return color + (hits * 255 // 16,)
    png(path, width, height, pixel)


def gradient(path, width, height, color, alpha_at):
    """A gradient strip Kodi stretches over a control; alpha_at(t) for t from 0 (left or top) to 1."""
    def pixel(x, y):
        t = (x / (width - 1)) if width > height else (y / (height - 1))
        return color + (max(0, min(255, int(round(alpha_at(t) * 255)))),)
    png(path, width, height, pixel)


def smooth(t):
    t = max(0.0, min(1.0, t))
    return t * t * (3.0 - 2.0 * t)


def _dist_seg(px, py, x1, y1, x2, y2):
    dx, dy = x2 - x1, y2 - y1
    l2 = dx * dx + dy * dy
    if l2 == 0:
        return math.hypot(px - x1, py - y1)
    t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / l2))
    return math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))


def _dist_arc(px, py, cx, cy, r, a0_deg, a1_deg):
    """Distance from (px, py) to a circular arc centered at (cx, cy) of radius r from a0_deg to a1_deg (clockwise screen coords)."""
    ang = math.degrees(math.atan2(py - cy, px - cx)) % 360.0
    a0 = a0_deg % 360.0
    a1 = a1_deg % 360.0
    span = (a1 - a0) % 360.0
    rel = (ang - a0) % 360.0
    if rel <= span:
        return abs(math.hypot(px - cx, py - cy) - r)
    rad0, rad1 = math.radians(a0), math.radians(a1)
    d0 = math.hypot(px - (cx + r * math.cos(rad0)), py - (cy + r * math.sin(rad0)))
    d1 = math.hypot(px - (cx + r * math.cos(rad1)), py - (cy + r * math.sin(rad1)))
    return min(d0, d1)


def _stroke_icon(path, size, dist_fn, half_w=2.2):
    """Render a crisp anti-aliased white thin-stroke icon using signed distance + 4x4 supersampling."""
    def pixel(x, y):
        d0 = dist_fn(x + 0.5, y + 0.5)
        if d0 > half_w + 1.2:
            return (0, 0, 0, 0)
        if d0 < half_w - 1.0:
            return (255, 255, 255, 255)
        hits = sum(
            1 for i in range(4) for j in range(4)
            if dist_fn(x + (i + 0.5) / 4, y + (j + 0.5) / 4) <= half_w
        )
        return (255, 255, 255, hits * 255 // 16)
    png(path, size, size, pixel)


def make_mic_icon(path):
    def d(x, y):
        cy = max(15.0, min(31.0, y))
        cap = abs(math.hypot(x - 32.0, y - cy) - 8.5)
        if y >= 31.0:
            arc = abs(math.hypot(x - 32.0, y - 31.0) - 15.0)
        else:
            arc = min(_dist_seg(x, y, 17.0, 27.0, 17.0, 31.0), _dist_seg(x, y, 47.0, 27.0, 47.0, 31.0))
        stem = _dist_seg(x, y, 32.0, 46.0, 32.0, 55.0)
        base = _dist_seg(x, y, 22.0, 55.0, 42.0, 55.0)
        return min(cap, arc, stem, base)
    _stroke_icon(path, 64, d, half_w=2.1)


def make_backspace_icon(path):
    def d(x, y):
        segs = [
            (22, 16, 54, 16), (54, 16, 54, 48), (54, 48, 22, 48),
            (22, 48, 10, 32), (10, 32, 22, 16),
            (31, 25, 45, 39), (45, 25, 31, 39),
        ]
        return min(_dist_seg(x, y, *s) for s in segs)
    _stroke_icon(path, 64, d, half_w=2.1)


def make_play_icon(path):
    """64x64 solid white Netflix play triangle with softly rounded vertices."""
    x1, y1 = 19.0, 13.0
    x2, y2 = 19.0, 51.0
    x3, y3 = 51.0, 32.0

    def tri_sdf(px, py):
        e0 = _dist_seg(px, py, x1, y1, x2, y2)
        e1 = _dist_seg(px, py, x2, y2, x3, y3)
        e2 = _dist_seg(px, py, x3, y3, x1, y1)
        d = min(e0, e1, e2)
        c1 = (px - x2) * (y1 - y2) - (x1 - x2) * (py - y2)
        c2 = (px - x3) * (y2 - y3) - (x2 - x3) * (py - y3)
        c3 = (px - x1) * (y3 - y1) - (x3 - x1) * (py - y1)
        inside = (c1 <= 0 and c2 <= 0 and c3 <= 0) or (c1 >= 0 and c2 >= 0 and c3 >= 0)
        return (-d if inside else d) - 1.8

    def pixel(x, y):
        d0 = tri_sdf(x + 0.5, y + 0.5)
        if d0 <= -1.2:
            return (255, 255, 255, 255)
        if d0 >= 1.2:
            return (0, 0, 0, 0)
        hits = sum(1 for i in range(4) for j in range(4) if tri_sdf(x + (i + 0.5) / 4, y + (j + 0.5) / 4) <= 0.0)
        return (255, 255, 255, hits * 255 // 16)
    png(path, 64, 64, pixel)


def make_trailer_icon(path):
    """64x64 sleek rounded film/video frame with center play triangle."""
    def d(x, y):
        box = abs(_rrect_sdf(x - 8.0, y - 13.0, 48.0, 38.0, 7.0))
        t1 = _dist_seg(x, y, 27.0, 23.0, 27.0, 41.0)
        t2 = _dist_seg(x, y, 27.0, 41.0, 42.0, 32.0)
        t3 = _dist_seg(x, y, 42.0, 32.0, 27.0, 23.0)
        return min(box, t1, t2, t3)
    _stroke_icon(path, 64, d, half_w=2.1)


def make_plus_icon(path):
    def d(x, y):
        return min(_dist_seg(x, y, 32.0, 14.0, 32.0, 50.0), _dist_seg(x, y, 14.0, 32.0, 50.0, 32.0))
    _stroke_icon(path, 64, d, half_w=2.5)


def make_check_icon(path):
    def d(x, y):
        return min(_dist_seg(x, y, 14.0, 33.0, 27.0, 46.0), _dist_seg(x, y, 27.0, 46.0, 51.0, 19.0))
    _stroke_icon(path, 64, d, half_w=2.7)


def make_thumb_icon(path, down=False):
    """64x64 crisp modern thumbs-up / thumbs-down outline icon."""
    def d(tx, ty):
        y = (64.0 - ty) if down else ty
        x = tx
        segs = [
            # Cuff on left
            (12, 29, 21, 29), (21, 29, 21, 51), (21, 51, 12, 51), (12, 51, 12, 29),
            # Thumb & palm silhouette
            (21, 31, 30, 14), (30, 14, 36, 14), (36, 14, 35, 26),
            (35, 26, 49, 26), (49, 26, 52, 31), (52, 31, 48, 49),
            (48, 49, 43, 51), (43, 51, 21, 51),
        ]
        return min(_dist_seg(x, y, *s) for s in segs)
    _stroke_icon(path, 64, d, half_w=2.1)


def make_yt_icon(path):
    """84x58 crisp YouTube-style red rounded play pill with white center triangle."""
    w, h, r = 84, 58, 14

    def in_tri(px, py):
        x1, y1 = 34.0, 17.0
        x2, y2 = 34.0, 41.0
        x3, y3 = 55.0, 29.0
        d1 = (px - x2) * (y1 - y2) - (x1 - x2) * (py - y2)
        d2 = (px - x3) * (y2 - y3) - (x2 - x3) * (py - y3)
        d3 = (px - x1) * (y3 - y1) - (x3 - x1) * (py - y1)
        return (d1 <= 0 and d2 <= 0 and d3 <= 0) or (d1 >= 0 and d2 >= 0 and d3 >= 0)

    def in_pill(px, py):
        return _rrect_sdf(px, py, w, h, r) <= 0.0

    def pixel(x, y):
        pr = pg = pb = pa = 0
        for i in range(4):
            for j in range(4):
                sx, sy = x + (i + 0.5) / 4, y + (j + 0.5) / 4
                if in_pill(sx, sy):
                    pa += 1
                    if in_tri(sx, sy):
                        pr += 255; pg += 255; pb += 255
                    else:
                        pr += 0xFF; pg += 0x00; pb += 0x00
        if not pa:
            return (0, 0, 0, 0)
        return (pr // pa, pg // pa, pb // pa, pa * 255 // 16)
    png(path, w, h, pixel)


# ---------- Authentic Netflix Top 10 hollow stroke numerals (rank_1.png .. rank_10.png) ----------

def _glyph_dist(ch, gx, gy):
    """Distance to centerline of bold geometric digit `ch` in a 90x160 coordinate space."""
    if ch == '1':
        return min(
            _dist_seg(gx, gy, 24, 34, 52, 16),
            _dist_seg(gx, gy, 52, 16, 52, 144),
        )
    if ch == '2':
        return min(
            _dist_arc(gx, gy, 45, 48, 30, 195, 35),
            _dist_seg(gx, gy, 70, 65, 16, 144),
            _dist_seg(gx, gy, 16, 144, 76, 144),
        )
    if ch == '3':
        return min(
            _dist_arc(gx, gy, 45, 48, 28, 200, 90),
            _dist_arc(gx, gy, 45, 108, 32, 270, 155),
            _dist_seg(gx, gy, 36, 76, 45, 76),
        )
    if ch == '4':
        return min(
            _dist_seg(gx, gy, 58, 16, 14, 108),
            _dist_seg(gx, gy, 14, 108, 78, 108),
            _dist_seg(gx, gy, 58, 16, 58, 144),
        )
    if ch == '5':
        return min(
            _dist_seg(gx, gy, 72, 18, 24, 18),
            _dist_seg(gx, gy, 24, 18, 22.25, 82.7),
            _dist_arc(gx, gy, 45, 108, 34, 228, 150),
        )
    if ch == '6':
        return min(
            _dist_seg(gx, gy, 58, 16, 20, 92),
            abs(math.hypot(gx - 46, gy - 110) - 31),
        )
    if ch == '7':
        return min(
            _dist_seg(gx, gy, 14, 18, 76, 18),
            _dist_seg(gx, gy, 76, 18, 32, 144),
        )
    if ch == '8':
        return min(
            abs(math.hypot(gx - 45, gy - 46) - 27),
            abs(math.hypot(gx - 45, gy - 110) - 32),
        )
    if ch == '9':
        return min(
            abs(math.hypot(gx - 44, gy - 50) - 31),
            _dist_seg(gx, gy, 70, 68, 32, 144),
        )
    # '0'
    cy = max(50.0, min(110.0, gy))
    return abs(math.hypot(gx - 45.0, gy - cy) - 30.0)


def make_rank_numeral(path, rank):
    """Render a 132x220 crisp Netflix-style hollow Top 10 numeral with dark obsidian interior and metallic silver stroke."""
    w, h = 132, 220
    text = str(rank)
    half_thick = 12.5 if len(text) == 1 else 9.8
    stroke_w = 3.8

    def sdf(px, py):
        if len(text) == 1:
            # Right-aligned toward the poster edge (x ~ 28..122, y ~ 30..190)
            gx = (px - 30.0)
            gy = (py - 30.0)
            return _glyph_dist(text, gx, gy) - half_thick
        # '10': compact pair so both digits sit cleanly beside poster #10
        s = 0.76
        gy = (py - 46.0) / s
        d1 = _glyph_dist('1', (px - 2.0) / s, gy) * s
        d0 = _glyph_dist('0', (px - 56.0) / s, gy) * s
        return min(d1, d0) - half_thick

    def pixel(x, y):
        d0 = sdf(x + 0.5, y + 0.5)
        if d0 > 1.5:
            return (0, 0, 0, 0)
        if d0 < -stroke_w - 1.5:
            return (0x18, 0x18, 0x20, 235)
        pr = pg = pb = pa = 0
        for i in range(4):
            for j in range(4):
                sd = sdf(x + (i + 0.5) / 4, y + (j + 0.5) / 4)
                if sd <= 0.0:
                    pa += 1
                    if sd >= -stroke_w:
                        pr += 0x98; pg += 0x98; pb += 0xA6
                    else:
                        pr += 0x18; pg += 0x18; pb += 0x20
        if not pa:
            return (0, 0, 0, 0)
        alpha = (pa * 255 // 16)
        return (pr // pa, pg // pa, pb // pa, alpha)

    png(path, w, h, pixel)


def make_images():
    os.makedirs(MEDIA, exist_ok=True)
    rounded(os.path.join(MEDIA, 'pill.png'), 48, 48, 24)                  # 9-slice border="23": chips & top search
    rounded(os.path.join(MEDIA, 'btn_rect.png'), 48, 48, 8)               # 9-slice border="10": Netflix 8px CTA buttons
    rounded(os.path.join(MEDIA, 'card_sheet.png'), 64, 64, 16)            # 9-slice border="20": dark-glass modal sheets
    rounded(os.path.join(MEDIA, 'round.png'), 32, 32, 10)                 # 9-slice border="12": poster backing & badges
    rounded(os.path.join(MEDIA, 'key_bg.png'), 48, 48, 10)                # 9-slice border="12": modern keyboard keys

    # Crisp hollow focus rings drawn OVER artwork edges
    hollow_frame(os.path.join(MEDIA, 'poster_frame.png'), 208, 308, 14, stroke=3.5)
    hollow_frame(os.path.join(MEDIA, 'wide_frame.png'), 364, 208, 14, stroke=3.5)
    hollow_frame(os.path.join(MEDIA, 'card_frame.png'), 208, 208, 14, stroke=3.5)

    # Modern supersampled icons
    make_mic_icon(os.path.join(MEDIA, 'mic-thin.png'))
    make_backspace_icon(os.path.join(MEDIA, 'backspace-thin.png'))
    make_play_icon(os.path.join(MEDIA, 'play-solid.png'))
    make_trailer_icon(os.path.join(MEDIA, 'trailer-thin.png'))
    make_plus_icon(os.path.join(MEDIA, 'plus-thin.png'))
    make_check_icon(os.path.join(MEDIA, 'check-thin.png'))
    make_thumb_icon(os.path.join(MEDIA, 'thumb-up.png'), down=False)
    make_thumb_icon(os.path.join(MEDIA, 'thumb-down.png'), down=True)
    make_yt_icon(os.path.join(MEDIA, 'yt-badge.png'))

    # Artwork corner masks
    rounded(os.path.join(MEDIA, 'mask_poster.png'), 200, 300, 11)
    rounded(os.path.join(MEDIA, 'mask_wide.png'), 356, 200, 11)
    rounded(os.path.join(MEDIA, 'mask_card.png'), 200, 200, 11)

    # Seamless cinema gradients matching BG = #101010 with zero visible seam
    gradient(os.path.join(MEDIA, 'fade_left.png'), 512, 8, BG, lambda t: 1.0 if t <= 0.10 else (1.0 - smooth((t - 0.10) / 0.90)))
    gradient(os.path.join(MEDIA, 'fade_bottom.png'), 8, 512, BG, lambda t: smooth((t - 0.18) / 0.78))
    gradient(os.path.join(MEDIA, 'top_fade.png'), 8, 256, (0, 0, 0), lambda t: 0.88 * (1.0 - smooth(t)))
    png(os.path.join(MEDIA, 'bg.png'), 8, 64, lambda x, y: BG + (255,))

    # Authentic Netflix Top 10 hollow stroke numerals
    for rank in range(1, 11):
        make_rank_numeral(os.path.join(MEDIA, 'rank_{0}.png'.format(rank)), rank)


# ---------- tiles ----------

def progress(left, top, width, height, extra=''):
    """A ten-step Netflix crimson progress bar."""
    step = width // 10
    out = [
        '<control type="image"><left>{l}</left><top>{t}</top><width>{w}</width><height>{h}</height>'
        '<texture colordiffuse="B0383842" border="2">round.png</texture>'
        '<visible>{x}!String.IsEmpty(ListItem.Property(progress))</visible></control>'.format(
            l=left, t=top, w=width, h=height, x=extra
        )
    ]
    for i in range(10):
        out.append(
            '<control type="image"><left>{l}</left><top>{t}</top><width>{w}</width><height>{h}</height>'
            '<texture colordiffuse="FFE50914">white.png</texture>'
            '<visible>{x}Integer.IsGreater(ListItem.Property(progress),{p})</visible></control>'.format(
                l=left + i * step, t=top, w=step, h=height, x=extra, p=max(0, i * 10 - 6)
            )
        )
    return '\n'.join(out)


def poster_tile(rid, focused, offset=0):
    """A 200x300 poster (or square card for channels & settings) at `offset` from the item's left."""
    card, nocard = '!String.IsEmpty(ListItem.Property(card))', 'String.IsEmpty(ListItem.Property(card))'
    o = offset
    parts = [
        '<!-- poster tiles: movies and shows -->',
        '<control type="image"><left>{l}</left><top>0</top><width>200</width><height>300</height><texture colordiffuse="FF1A1A22" border="12">round.png</texture><visible>{c}</visible></control>'.format(l=o, c=nocard),
        '<control type="textbox"><left>{l}</left><top>92</top><width>176</width><height>116</height><font>font25_title</font><align>center</align><textcolor>FFDADAE2</textcolor><label>$INFO[ListItem.Label]</label><visible>{c}</visible></control>'.format(l=o + 12, c=nocard),
        '<control type="image"><left>{l}</left><top>0</top><width>200</width><height>300</height><aspectratio align="center" aligny="top">scale</aspectratio><texture background="true" diffuse="mask_poster.png">$INFO[ListItem.Art(thumb)]</texture><visible>{c} + String.IsEmpty(ListItem.Property(wide))</visible></control>'.format(l=o, c=nocard),
        '<control type="image"><left>{l}</left><top>94</top><width>200</width><height>112</height><aspectratio>scale</aspectratio><texture background="true">$INFO[ListItem.Art(thumb)]</texture><visible>{c} + !String.IsEmpty(ListItem.Property(wide))</visible></control>'.format(l=o, c=nocard),
        '<control type="image"><left>{l}</left><top>9</top><width>96</width><height>28</height><texture colordiffuse="88000000" border="8">btn_rect.png</texture><visible>{c} + !String.IsEmpty(ListItem.Property(tag))</visible></control>'.format(l=o + 9, c=nocard),
        '<control type="image"><left>{l}</left><top>8</top><width>96</width><height>28</height><texture colordiffuse="FFE50914" border="8">btn_rect.png</texture><visible>{c} + !String.IsEmpty(ListItem.Property(tag))</visible></control>'.format(l=o + 8, c=nocard),
        '<control type="label"><left>{l}</left><top>8</top><width>96</width><height>28</height><font>font20_title</font><align>center</align><aligny>center</aligny><textcolor>FFFFFFFF</textcolor><label>$INFO[ListItem.Property(tag)]</label><visible>{c} + !String.IsEmpty(ListItem.Property(tag))</visible></control>'.format(l=o + 8, c=nocard),
        '<control type="image"><left>{l}</left><top>264</top><width>76</width><height>26</height><texture colordiffuse="D8101014" border="8">btn_rect.png</texture><visible>{c} + !String.IsEmpty(ListItem.Property(rating))</visible></control>'.format(l=o + 8, c=nocard),
        '<control type="label"><left>{l}</left><top>264</top><width>76</width><height>26</height><font>font20_title</font><align>center</align><aligny>center</aligny><textcolor>FFF5C518</textcolor><label>$INFO[ListItem.Property(rating)]</label><visible>{c} + !String.IsEmpty(ListItem.Property(rating))</visible></control>'.format(l=o + 8, c=nocard),
        progress(o + 10, 288, 180, 5, nocard + ' + '),
        '<control type="image"><left>{l}</left><top>8</top><width>42</width><height>26</height><texture colordiffuse="E6141418" border="8">btn_rect.png</texture><visible>{c} + !String.IsEmpty(ListItem.Property(number))</visible></control>'.format(l=o + 150, c=nocard),
        '<control type="label"><left>{l}</left><top>8</top><width>42</width><height>26</height><font>font20_title</font><align>center</align><aligny>center</aligny><textcolor>FFFFFFFF</textcolor><label>$INFO[ListItem.Property(number)]</label><visible>{c} + !String.IsEmpty(ListItem.Property(number))</visible></control>'.format(l=o + 150, c=nocard),
        '<!-- square cards: live channels & settings -->',
        '<control type="image"><left>{l}</left><top>50</top><width>200</width><height>200</height><texture colordiffuse="FF1A1A24" border="12">round.png</texture><visible>{c}</visible></control>'.format(l=o, c=card),
        '<control type="image"><left>{l}</left><top>72</top><width>156</width><height>156</height><aspectratio>keep</aspectratio><texture background="true">$INFO[ListItem.Art(thumb)]</texture><visible>{c}</visible></control>'.format(l=o + 22, c=card),
        '<control type="textbox"><left>{l}</left><top>110</top><width>176</width><height>84</height><font>font25_title</font><align>center</align><textcolor>FFFFFFFF</textcolor><label>$INFO[ListItem.Label]</label><visible>{c} + String.IsEmpty(ListItem.Art(thumb))</visible></control>'.format(l=o + 12, c=card),
        '<control type="label"><left>{l}</left><top>258</top><width>200</width><height>34</height><font>{f}</font><align>center</align><textcolor>{tc}</textcolor><label>$INFO[ListItem.Label]</label><visible>{c} + !String.IsEmpty(ListItem.Art(thumb))</visible></control>'.format(
            l=o, c=card, f='font25_title' if focused else 'font12', tc='FFFFFFFF' if focused else 'FFB4B4BE'
        ),
    ]
    if focused:
        parts.append('<control type="image"><left>{l}</left><top>-4</top><width>208</width><height>308</height><texture>poster_frame.png</texture><visible>Control.HasFocus({r}) + {c}</visible></control>'.format(l=o - 4, r=rid, c=nocard))
        parts.append('<control type="image"><left>{l}</left><top>46</top><width>208</width><height>208</height><texture>card_frame.png</texture><visible>Control.HasFocus({r}) + {c}</visible></control>'.format(l=o - 4, r=rid, c=card))
    return '\n'.join(parts)


def wide_tile(rid, focused):
    parts = [
        '<!-- wide tiles: authentic YouTube TV 16:9 cards -->',
        '<control type="image"><left>0</left><top>0</top><width>356</width><height>200</height><texture colordiffuse="FF1B1B22" border="12">round.png</texture></control>',
        '<control type="textbox"><left>14</left><top>58</top><width>328</width><height>88</height><font>font25_title</font><align>center</align><textcolor>FFD6D6DE</textcolor><label>$INFO[ListItem.Label]</label></control>',
        '<control type="image"><left>0</left><top>0</top><width>356</width><height>200</height><aspectratio>scale</aspectratio><texture background="true" diffuse="mask_wide.png">$INFO[ListItem.Art(thumb)]</texture></control>',
        progress(8, 190, 340, 5),
        '<control type="image"><left>276</left><top>162</top><width>72</width><height>26</height><texture colordiffuse="E60A0A0E" border="8">btn_rect.png</texture><visible>!String.IsEmpty(ListItem.Property(length))</visible></control>',
        '<control type="label"><left>276</left><top>162</top><width>72</width><height>26</height><font>font20_title</font><align>center</align><aligny>center</aligny><textcolor>FFFFFFFF</textcolor><label>$INFO[ListItem.Property(length)]</label><visible>!String.IsEmpty(ListItem.Property(length))</visible></control>',
        '<control type="textbox"><left>2</left><top>208</top><width>352</width><height>56</height><font>{f}</font><textcolor>{tc}</textcolor><label>$INFO[ListItem.Label]</label></control>'.format(
            f='font25_title' if focused else 'font12', tc='FFFFFFFF' if focused else 'FFE2E2EA'
        ),
        '<control type="label"><left>2</left><top>268</top><width>352</width><height>28</height><font>font10</font><textcolor>FF9A9AA6</textcolor><label>$INFO[ListItem.Property(meta)]</label><visible>!String.IsEmpty(ListItem.Property(meta))</visible></control>',
    ]
    if focused:
        parts.append('<control type="image"><left>-4</left><top>-4</top><width>364</width><height>208</height><texture>wide_frame.png</texture><visible>Control.HasFocus({r})</visible></control>'.format(r=rid))
    return '\n'.join(parts)


def zoom(rid, end=107):
    """Subtle Netflix focus zoom."""
    return '<animation effect="zoom" start="100" end="{e}" time="150" center="auto" reversible="true" condition="Control.HasFocus({r})">Conditional</animation>'.format(e=end, r=rid)


def layouts(n, rid):
    wide, top10 = 'Window.Property(row{0}.wide)'.format(n), 'Window.Property(row{0}.top10)'.format(n)
    poster_if = 'String.IsEmpty({0}) + String.IsEmpty({1})'.format(wide, top10)
    return '''
                    <itemlayout width="372" height="330" condition="!String.IsEmpty({wide})">
                        <control type="group"><left>10</left><top>14</top>
{wide_item}
                        </control>
                    </itemlayout>
                    <focusedlayout width="372" height="330" condition="!String.IsEmpty({wide})">
                        <control type="group"><left>10</left><top>14</top>
                            {zoom}
{wide_focus}
                        </control>
                    </focusedlayout>
                    <itemlayout width="216" height="330" condition="{poster_if}">
                        <control type="group"><left>10</left><top>14</top>
{poster_item}
                        </control>
                    </itemlayout>
                    <focusedlayout width="216" height="330" condition="{poster_if}">
                        <control type="group"><left>10</left><top>14</top>
                            {zoom}
{poster_focus}
                        </control>
                    </focusedlayout>
                    <!-- Top 10: authentic Netflix hollow stroke numeral tucked beside each poster -->
                    <itemlayout width="310" height="330" condition="!String.IsEmpty({top10})">
                        <control type="group"><left>10</left><top>14</top>
                            <control type="image"><left>-6</left><top>68</top><width>132</width><height>220</height><aspectratio>keep</aspectratio><texture colordiffuse="D8FFFFFF">rank_$INFO[ListItem.Property(rank)].png</texture></control>
{top10_item}
                        </control>
                    </itemlayout>
                    <focusedlayout width="310" height="330" condition="!String.IsEmpty({top10})">
                        <control type="group"><left>10</left><top>14</top>
                            {zoom}
                            <control type="image"><left>-6</left><top>68</top><width>132</width><height>220</height><aspectratio>keep</aspectratio><texture>rank_$INFO[ListItem.Property(rank)].png</texture></control>
{top10_focus}
                        </control>
                    </focusedlayout>'''.format(
        wide=wide, top10=top10, poster_if=poster_if, zoom=zoom(rid),
        wide_item=indent(wide_tile(rid, False), 28), wide_focus=indent(wide_tile(rid, True), 28),
        poster_item=indent(poster_tile(rid, False), 28), poster_focus=indent(poster_tile(rid, True), 28),
        top10_item=indent(poster_tile(rid, False, 94), 28), top10_focus=indent(poster_tile(rid, True, 94), 28),
    )


def scaled(text):
    """Grow tile markup by SCALE for touch layouts."""
    if not TOUCH['on']:
        return text
    grow = lambda m: str(int(round(int(m) * SCALE)))
    text = re.sub(r'<(left|top|width|height)>(-?\d+)</\1>', lambda m: '<{0}>{1}</{0}>'.format(m.group(1), grow(m.group(2))), text)
    text = re.sub(r'(layout width=")(\d+)(" height=")(\d+)"', lambda m: m.group(1) + grow(m.group(2)) + m.group(3) + grow(m.group(4)) + '"', text)
    return re.sub(r'center="(\d+),(\d+)"', lambda m: 'center="{0},{1}"'.format(grow(m.group(1)), grow(m.group(2))), text)


def indent(text, n):
    pad = ' ' * n
    return '\n'.join(pad + line for line in text.split('\n'))


def row(n):
    rid = FIRST + n
    bid = BROWSE_FIRST + n
    down = rid + 1 if n < ROWS - 1 else 'noop'
    tiles = int(round(330 * SCALE)) if TOUCH['on'] else 330
    if n == 0:
        ups = '<onup condition="Control.IsVisible({flt})">{flt}</onup>\n                    <onup>{tabs}</onup>'.format(flt=FILTER, tabs=TABS)
    else:
        ups = '<onup>{0}</onup>'.format(rid - 1)
    has_browse = '!String.IsEmpty(Window.Property(row{n}.browse))'.format(n=n)
    return '''            <control type="group" id="{gid}">
                <height>{group}</height>
                <visible>!String.IsEmpty(Window.Property(row{n}.title))</visible>
                <control type="label"><left>60</left><top>6</top><width>1560</width><height>40</height><font>font30_title</font><textcolor>FFF5F5F7</textcolor><label>$INFO[Window.Property(row{n}.title)]</label></control>
                <!-- Header Browse all button: press Left from tile 0 on remote, or tap directly on touch -->
                <control type="image"><left>1668</left><top>6</top><width>192</width><height>36</height><texture colordiffuse="24FFFFFF" border="10">btn_rect.png</texture><visible>{has_browse} + !Control.HasFocus({bid})</visible></control>
                <control type="image"><left>1668</left><top>6</top><width>192</width><height>36</height><texture colordiffuse="FFFFFFFF" border="10">btn_rect.png</texture><visible>{has_browse} + Control.HasFocus({bid})</visible></control>
                <control type="button" id="{bid}">
                    <left>1668</left><top>6</top><width>192</width><height>36</height>
                    <texturefocus>-</texturefocus>
                    <texturenofocus>-</texturenofocus>
                    <font>font20_title</font>
                    <align>center</align>
                    <aligny>center</aligny>
                    <textcolor>FFDADAE2</textcolor>
                    <focusedcolor>FF101010</focusedcolor>
                    <label>$INFO[Window.Property(row{n}.browse)]</label>
                    <visible>{has_browse}</visible>
                    {ups}
                    <onleft>noop</onleft>
                    <onright>{rid}</onright>
                    <ondown>{down}</ondown>
                </control>
                <control type="list" id="{rid}">
                    {ups}
                    <onleft condition="{has_browse}">{bid}</onleft>
                    <onleft>noop</onleft>
                    <ondown>{down}</ondown>
                    <left>50</left><top>46</top><width>1870</width><height>{tiles}</height>
                    <orientation>horizontal</orientation>
                    <scrolltime tween="quadratic">200</scrolltime>{layouts}
                </control>
            </control>
'''.format(
        gid=300 + n, n=n, rid=rid, bid=bid, has_browse=has_browse, ups=ups, down=down,
        layouts=scaled(layouts(n, rid)), tiles=tiles, group=80 + tiles,
    )


# ---------- Netflix Hero Billboard ----------

def billboard(n):
    rid = FIRST + n
    bid = BROWSE_FIRST + n
    c = 'Container({0}).ListItem'.format(rid)
    shown = 'Control.HasFocus({r}) | Control.HasFocus({b})'.format(r=rid, b=bid)
    if n == 0:
        shown += ' | [[{0}] + String.IsEmpty(Window.Property(status))]'.format(TOP_BAR)
    has_art, no_art = '!String.IsEmpty({0}.Art(fanart))'.format(c), 'String.IsEmpty({0}.Art(fanart))'.format(c)
    has_eye = '!String.IsEmpty({0}.Property(eyebrow))'.format(c)
    has_tag, no_tag = '!String.IsEmpty({0}.Property(tag))'.format(c), 'String.IsEmpty({0}.Property(tag))'.format(c)
    return '''        <control type="group">
            {slide}
            <visible>{shown}</visible>
            <animation effect="fade" start="0" end="100" time="280">Visible</animation>
            <!-- full-bleed Netflix hero backdrop fills the right 78% of the screen; melts seamlessly into #101010 -->
            <control type="image"><left>420</left><top>0</top><width>1500</width><height>760</height><aspectratio>scale</aspectratio><texture background="true">$INFO[{c}.Art(fanart)]</texture><fadetime>380</fadetime><visible>String.IsEmpty(Window.Property(kids)) + {has_art}</visible></control>
            <control type="image"><left>760</left><top>0</top><width>1160</width><height>640</height><aspectratio>scale</aspectratio><texture background="true" colordiffuse="55FFFFFF">$INFO[{c}.Art(thumb)]</texture><fadetime>380</fadetime><visible>String.IsEmpty(Window.Property(kids)) + {no_art}</visible></control>
            <control type="image"><left>420</left><top>0</top><width>880</width><height>760</height><texture>fade_left.png</texture><visible>String.IsEmpty(Window.Property(kids))</visible></control>
            <control type="image"><left>420</left><top>300</top><width>1500</width><height>460</height><texture>fade_bottom.png</texture><visible>String.IsEmpty(Window.Property(kids))</visible></control>
            <control type="image"><left>1540</left><top>92</top><width>200</width><height>290</height><aspectratio>keep</aspectratio><texture background="true" diffuse="mask_poster.png">$INFO[{c}.Art(thumb)]</texture><visible>String.IsEmpty(Window.Property(youtube_tab)) + [{no_art} | !String.IsEmpty(Window.Property(kids))]</visible></control>
            <control type="image"><left>61</left><top>105</top><width>96</width><height>28</height><texture colordiffuse="88000000" border="8">btn_rect.png</texture><visible>{has_tag}</visible></control>
            <control type="image"><left>60</left><top>104</top><width>96</width><height>28</height><texture colordiffuse="FFE50914" border="8">btn_rect.png</texture><visible>{has_tag}</visible></control>
            <control type="label"><left>60</left><top>104</top><width>96</width><height>28</height><font>font20_title</font><align>center</align><aligny>center</aligny><textcolor>FFFFFFFF</textcolor><label>$INFO[{c}.Property(tag)]</label><visible>{has_tag}</visible></control>
            <control type="label"><left>60</left><top>104</top><width>900</width><height>28</height><font>font20_title</font><aligny>center</aligny><textcolor>FFD4D4DC</textcolor><label>[COLOR FFE50914]S[/COLOR]   $INFO[{c}.Property(eyebrow)]</label><visible>{has_eye} + {no_tag}</visible></control>
            <control type="label"><left>170</left><top>104</top><width>800</width><height>28</height><font>font20_title</font><aligny>center</aligny><textcolor>FFD4D4DC</textcolor><label>[COLOR FFE50914]S[/COLOR]   $INFO[{c}.Property(eyebrow)]</label><visible>{has_eye} + {has_tag}</visible></control>
            <control type="label"><left>60</left><top>136</top><width>1080</width><height>64</height><font>font52_title</font><textcolor>FFFFFFFF</textcolor><scroll>true</scroll><label>$INFO[{c}.Label]</label></control>
            <control type="label"><left>60</left><top>206</top><width>1080</width><height>32</height><font>font20_title</font><textcolor>FFD8D8E0</textcolor><label>$INFO[{c}.Property(hero_meta)]</label></control>
            <control type="textbox"><left>60</left><top>244</top><width>860</width><height>92</height><font>font12</font><textcolor>FFD8D8E0</textcolor><label>$INFO[{c}.Property(plot)]</label></control>
            <control type="label"><left>60</left><top>344</top><width>960</width><height>28</height><font>font10</font><textcolor>FF9898A6</textcolor><label>$INFO[{c}.Property(cast)]</label><visible>!String.IsEmpty({c}.Property(cast))</visible></control>
        </control>
'''.format(slide=SLIDE, shown=shown, c=c, has_art=has_art, no_art=no_art, has_eye=has_eye, has_tag=has_tag, no_tag=no_tag)


def filter_strip():
    f = FILTER
    chosen, other = 'String.IsEqual(Window.Property(filter),ListItem.Property(genre))', '!String.IsEqual(Window.Property(filter),ListItem.Property(genre))'
    return '''        <!-- Filter strip under the top bar on Movies, Shows, Live TV, and Search -->
        <control type="list" id="{f}">
            <left>50</left><top>90</top><width>1870</width><height>40</height>
            <orientation>horizontal</orientation>
            <scrolltime tween="quadratic">150</scrolltime>
            <onup>{tabs}</onup>
            <ondown>{first}</ondown>
            <onleft>noop</onleft>
            <onright>noop</onright>
            <visible>!String.IsEmpty(Window.Property(filters))</visible>
            <itemlayout width="184" height="40">
                <control type="image"><left>10</left><top>3</top><width>170</width><height>34</height><texture colordiffuse="22FFFFFF" border="17">pill.png</texture><visible>{other}</visible></control>
                <control type="image"><left>10</left><top>3</top><width>170</width><height>34</height><texture colordiffuse="FFE50914" border="17">pill.png</texture><visible>{chosen}</visible></control>
                <control type="label"><left>10</left><top>3</top><width>170</width><height>34</height><font>font20_title</font><align>center</align><aligny>center</aligny><textcolor>FFD8D8E0</textcolor><label>$INFO[ListItem.Label]</label><visible>{other}</visible></control>
                <control type="label"><left>10</left><top>3</top><width>170</width><height>34</height><font>font20_title</font><align>center</align><aligny>center</aligny><textcolor>FFFFFFFF</textcolor><label>$INFO[ListItem.Label]</label><visible>{chosen}</visible></control>
            </itemlayout>
            <focusedlayout width="184" height="40">
                <control type="image"><left>10</left><top>3</top><width>170</width><height>34</height><texture colordiffuse="22FFFFFF" border="17">pill.png</texture><visible>!Control.HasFocus({f}) + {other}</visible></control>
                <control type="image"><left>10</left><top>3</top><width>170</width><height>34</height><texture colordiffuse="FFE50914" border="17">pill.png</texture><visible>!Control.HasFocus({f}) + {chosen}</visible></control>
                <control type="image"><left>10</left><top>3</top><width>170</width><height>34</height><texture colordiffuse="FFFFFFFF" border="17">pill.png</texture><visible>Control.HasFocus({f})</visible></control>
                <control type="label"><left>10</left><top>3</top><width>170</width><height>34</height><font>font20_title</font><align>center</align><aligny>center</aligny><textcolor>FFFFFFFF</textcolor><label>$INFO[ListItem.Label]</label><visible>!Control.HasFocus({f})</visible></control>
                <control type="label"><left>10</left><top>3</top><width>170</width><height>34</height><font>font20_title</font><align>center</align><aligny>center</aligny><textcolor>FF101010</textcolor><label>$INFO[ListItem.Label]</label><visible>Control.HasFocus({f})</visible></control>
            </focusedlayout>
        </control>
'''.format(f=f, tabs=TABS, first=FIRST, chosen=chosen, other=other)


def top_bar():
    # Sized cleanly for up to 8 compact Netflix tabs (Home, Movies, Shows, Prime, YouTube, Live TV, Sports, My Stuff)
    if TOUCH['on']:
        bar = dict(
            tabs_l=290, tabs_w=1320, tab_w=164, pill_w=154, ul_l=47, ul_w=60,
            search_l=1636, search_w=60, search_i=1650, search_label='', search_t=22, search_h=60, search_it=36,
            profile_l=1706, gear_l=1776, close_l=1846, icon=60, icon_t=22, search_mic='',
        )
    else:
        search_mic = (
            '        <control type="image"><left>1674</left><top>37</top><width>26</width><height>26</height><texture colordiffuse="99FFFFFF">mic-thin.png</texture><visible>!Control.HasFocus({s}) + String.IsEmpty(Window.Property(kids))</visible></control>\n'
            '        <control type="image"><left>1674</left><top>37</top><width>26</width><height>26</height><texture colordiffuse="FFE50914">mic-thin.png</texture><visible>Control.HasFocus({s}) + String.IsEmpty(Window.Property(kids))</visible></control>'
        ).format(s=SEARCH)
        bar = dict(
            tabs_l=284, tabs_w=1192, tab_w=148, pill_w=138, ul_l=39, ul_w=60,
            search_l=1494, search_w=218, search_i=1510, search_label='Search', search_t=28, search_h=44, search_it=35,
            profile_l=1730, gear_l=1784, close_l=1838, icon=42, icon_t=29, search_mic=search_mic,
        )
    downs = '<ondown condition="Control.IsVisible({flt})">{flt}</ondown>\n            <ondown>{first}</ondown>'.format(flt=FILTER, first=FIRST)
    return '''        <!-- Top navigation bar -->
        <control type="image"><left>0</left><top>0</top><width>1920</width><height>148</height><texture>top_fade.png</texture></control>
        <control type="image"><left>56</left><top>24</top><width>202</width><height>52</height><aspectratio>keep</aspectratio><texture>logo.png</texture><visible>String.IsEmpty(Window.Property(kids)) + String.IsEmpty(Window.Property(youtube_tab))</visible></control>
        <control type="image"><left>58</left><top>30</top><width>58</width><height>40</height><aspectratio>keep</aspectratio><texture>yt-badge.png</texture><visible>String.IsEmpty(Window.Property(kids)) + !String.IsEmpty(Window.Property(youtube_tab))</visible></control>
        <control type="label"><left>124</left><top>25</top><width>156</width><height>50</height><font>font36_title</font><textcolor>FFFFFFFF</textcolor><label>YouTube</label><visible>String.IsEmpty(Window.Property(kids)) + !String.IsEmpty(Window.Property(youtube_tab))</visible></control>
        <control type="label"><left>60</left><top>25</top><width>210</width><height>50</height><font>font36_title</font><textcolor>FFFFD640</textcolor><label>KIDS</label><visible>!String.IsEmpty(Window.Property(kids))</visible></control>
        <control type="list" id="{tabs}">
            <left>{tabs_l}</left><top>22</top><width>{tabs_w}</width><height>56</height>
            <orientation>horizontal</orientation>
            {downs}
            <onright>{search}</onright>
            <onleft>noop</onleft>
            <onup>noop</onup>
            <itemlayout width="{tab_w}" height="56" condition="String.IsEmpty(Window.Property(kids))">
                <control type="label"><left>0</left><top>0</top><width>{pill_w}</width><height>56</height><font>font12</font><align>center</align><aligny>center</aligny><textcolor>FFB3B3BC</textcolor><label>$INFO[ListItem.Label]</label></control>
            </itemlayout>
            <focusedlayout width="{tab_w}" height="56" condition="String.IsEmpty(Window.Property(kids))">
                <control type="image"><left>0</left><top>7</top><width>{pill_w}</width><height>42</height><texture colordiffuse="FFFFFFFF" border="10">btn_rect.png</texture><visible>Control.HasFocus({tabs})</visible><animation effect="zoom" start="92" end="100" time="110" center="auto">Visible</animation></control>
                <control type="image"><left>{ul_l}</left><top>48</top><width>{ul_w}</width><height>4</height><texture colordiffuse="FFE50914" border="2">round.png</texture><visible>!Control.HasFocus({tabs})</visible></control>
                <control type="label"><left>0</left><top>0</top><width>{pill_w}</width><height>56</height><font>font25_title</font><align>center</align><aligny>center</aligny><textcolor>FF101010</textcolor><label>$INFO[ListItem.Label]</label><visible>Control.HasFocus({tabs})</visible></control>
                <control type="label"><left>0</left><top>0</top><width>{pill_w}</width><height>56</height><font>font25_title</font><align>center</align><aligny>center</aligny><textcolor>FFFFFFFF</textcolor><label>$INFO[ListItem.Label]</label><visible>!Control.HasFocus({tabs})</visible></control>
            </focusedlayout>
            <itemlayout width="230" height="56" condition="!String.IsEmpty(Window.Property(kids))">
                <control type="label"><left>0</left><top>0</top><width>290</width><height>56</height><font>font12</font><aligny>center</aligny><textcolor>FFD6D6D6</textcolor><label>$INFO[ListItem.Label]</label></control>
            </itemlayout>
            <focusedlayout width="230" height="56" condition="!String.IsEmpty(Window.Property(kids))">
                <control type="image"><left>0</left><top>48</top><width>130</width><height>6</height><texture colordiffuse="FFFFD640" border="3">round.png</texture></control>
                <control type="label"><left>0</left><top>0</top><width>290</width><height>56</height><font>font25_title</font><aligny>center</aligny><textcolor>FFFFFFFF</textcolor><label>$INFO[ListItem.Label]</label></control>
            </focusedlayout>
        </control>
        <control type="image"><left>{search_l}</left><top>{search_t}</top><width>{search_w}</width><height>{search_h}</height><texture colordiffuse="28FFFFFF" border="22">pill.png</texture><visible>!Control.HasFocus({search})</visible></control>
        <control type="image"><left>{search_l}</left><top>{search_t}</top><width>{search_w}</width><height>{search_h}</height><texture colordiffuse="FFFFFFFF" border="22">pill.png</texture><visible>Control.HasFocus({search})</visible></control>
        <control type="image"><left>{search_i}</left><top>{search_it}</top><width>30</width><height>30</height><texture colordiffuse="FFD6D6DE">search-thin.png</texture><visible>!Control.HasFocus({search})</visible></control>
        <control type="image"><left>{search_i}</left><top>{search_it}</top><width>30</width><height>30</height><texture colordiffuse="FF101010">search-thin.png</texture><visible>Control.HasFocus({search})</visible></control>
{search_mic}
        <control type="button" id="{search}">
            <left>{search_l}</left><top>{search_t}</top><width>{search_w}</width><height>{search_h}</height>
            <texturefocus>-</texturefocus>
            <texturenofocus>-</texturenofocus>
            <label>{search_label}</label>
            <font>font20_title</font>
            <textoffsetx>52</textoffsetx>
            <aligny>center</aligny>
            <textcolor>FFB8B8C2</textcolor>
            <focusedcolor>FF101010</focusedcolor>
            <onleft>{tabs}</onleft>
            <onright>{profile}</onright>
            {downs}
            <onup>noop</onup>
        </control>
        <control type="image"><left>{profile_l}</left><top>{icon_t}</top><width>{icon}</width><height>{icon}</height><texture colordiffuse="FFFFFFFF" border="20">pill.png</texture><visible>Control.HasFocus({profile})</visible></control>
        <control type="button" id="{profile}">
            <left>{profile_l}</left><top>{icon_t}</top><width>{icon}</width><height>{icon}</height>
            <texturefocus colordiffuse="FF101010">person-thin.png</texturefocus>
            <texturenofocus colordiffuse="D0FFFFFF">person-thin.png</texturenofocus>
            <label></label>
            <onleft>{search}</onleft>
            <onright>{gear}</onright>
            <onup>noop</onup>
            {downs}
        </control>
        <control type="image"><left>{gear_l}</left><top>{icon_t}</top><width>{icon}</width><height>{icon}</height><texture colordiffuse="FFFFFFFF" border="20">pill.png</texture><visible>Control.HasFocus({gear})</visible></control>
        <control type="button" id="{gear}">
            <left>{gear_l}</left><top>{icon_t}</top><width>{icon}</width><height>{icon}</height>
            <texturefocus colordiffuse="FF101010">gear-thin.png</texturefocus>
            <texturenofocus colordiffuse="D0FFFFFF">gear-thin.png</texturenofocus>
            <label></label>
            <onleft>{profile}</onleft>
            <onright>{close}</onright>
            <onup>noop</onup>
            {downs}
        </control>
        <control type="image"><left>{close_l}</left><top>{icon_t}</top><width>{icon}</width><height>{icon}</height><texture colordiffuse="FFE50914" border="20">pill.png</texture><visible>Control.HasFocus({close})</visible></control>
        <control type="button" id="{close}">
            <left>{close_l}</left><top>{icon_t}</top><width>{icon}</width><height>{icon}</height>
            <texturefocus colordiffuse="FFFFFFFF">close-thin.png</texturefocus>
            <texturenofocus colordiffuse="D0FFFFFF">close-thin.png</texturenofocus>
            <label></label>
            <onleft>{gear}</onleft>
            <onright>noop</onright>
            <onup>noop</onup>
            {downs}
        </control>
'''.format(tabs=TABS, downs=downs, search=SEARCH, profile=PROFILE, gear=GEAR, close=CLOSE, **bar)


def home_xml():
    out = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<!-- Generated by tools/make_skin.py; edit that file, not this one. -->',
        '<window>',
        '    <defaultcontrol always="false">{0}</defaultcontrol>'.format(TABS),
        '    <controls>',
        '        <control type="image"><left>0</left><top>0</top><width>1920</width><height>1080</height><texture>bg.png</texture></control>',
        '        <control type="image"><left>0</left><top>0</top><width>1920</width><height>1080</height><texture colordiffuse="FF0F0F0F">white.png</texture><visible>!String.IsEmpty(Window.Property(youtube_tab)) + String.IsEmpty(Window.Property(kids))</visible></control>',
        '        <control type="image"><left>0</left><top>0</top><width>1920</width><height>1080</height><texture>bg_kids.png</texture><visible>!String.IsEmpty(Window.Property(kids))</visible></control>',
        '        <control type="label"><left>60</left><top>240</top><width>1380</width><height>60</height><font>font13</font><textcolor>FFA3A3AE</textcolor>{0}<label>$INFO[Window.Property(status)]</label><visible>{1}</visible></control>'.format(SLIDE, TOP_BAR),
    ]
    out += [billboard(n).rstrip('\n') for n in range(ROWS)]
    out.append(filter_strip().rstrip('\n'))
    top, height = (426, 654) if TOUCH['on'] else (396, 684)
    out.append('''        <control type="grouplist" id="9000">
            <left>0</left><top>{top}</top><width>1920</width><height>{height}</height>
            {slide}
            <orientation>vertical</orientation>
            <itemgap>0</itemgap>
            <scrolltime tween="quadratic">240</scrolltime>
            <onup>{tabs}</onup>
            <onleft>noop</onleft>'''.format(slide=SLIDE, tabs=TABS, top=top, height=height))
    out += [row(n).rstrip('\n') for n in range(ROWS)]
    out.append('        </control>')
    out.append(top_bar().rstrip('\n'))
    out += ['    </controls>', '</window>', '']
    return '\n'.join(out)


# ---------- grid window ----------

def grid_xml():
    def poster(focused):
        parts = [
            '<control type="image"><left>0</left><top>0</top><width>200</width><height>300</height><texture colordiffuse="FF1A1A22" border="12">round.png</texture></control>',
            '<control type="textbox"><left>12</left><top>92</top><width>176</width><height>116</height><font>font25_title</font><align>center</align><textcolor>FFDADAE2</textcolor><label>$INFO[ListItem.Label]</label></control>',
            '<control type="image"><left>0</left><top>0</top><width>200</width><height>300</height><aspectratio align="center" aligny="top">scale</aspectratio><texture background="true" diffuse="mask_poster.png">$INFO[ListItem.Art(thumb)]</texture><visible>String.IsEmpty(ListItem.Property(logo)) + String.IsEmpty(ListItem.Property(wide))</visible></control>',
            '<control type="image"><left>0</left><top>94</top><width>200</width><height>112</height><aspectratio>scale</aspectratio><texture background="true">$INFO[ListItem.Art(thumb)]</texture><visible>!String.IsEmpty(ListItem.Property(wide))</visible></control>',
            '<control type="image"><left>16</left><top>50</top><width>168</width><height>200</height><aspectratio>keep</aspectratio><texture background="true">$INFO[ListItem.Art(thumb)]</texture><visible>!String.IsEmpty(ListItem.Property(logo))</visible></control>',
            '<control type="image"><left>9</left><top>9</top><width>96</width><height>28</height><texture colordiffuse="88000000" border="8">btn_rect.png</texture><visible>!String.IsEmpty(ListItem.Property(tag))</visible></control>',
            '<control type="image"><left>8</left><top>8</top><width>96</width><height>28</height><texture colordiffuse="FFE50914" border="8">btn_rect.png</texture><visible>!String.IsEmpty(ListItem.Property(tag))</visible></control>',
            '<control type="label"><left>8</left><top>8</top><width>96</width><height>28</height><font>font20_title</font><align>center</align><aligny>center</aligny><textcolor>FFFFFFFF</textcolor><label>$INFO[ListItem.Property(tag)]</label><visible>!String.IsEmpty(ListItem.Property(tag))</visible></control>',
            '<control type="image"><left>8</left><top>264</top><width>76</width><height>26</height><texture colordiffuse="D8101014" border="8">btn_rect.png</texture><visible>!String.IsEmpty(ListItem.Property(rating))</visible></control>',
            '<control type="label"><left>8</left><top>264</top><width>76</width><height>26</height><font>font20_title</font><align>center</align><aligny>center</aligny><textcolor>FFF5C518</textcolor><label>$INFO[ListItem.Property(rating)]</label><visible>!String.IsEmpty(ListItem.Property(rating))</visible></control>',
            progress(10, 288, 180, 5),
            '<control type="label"><left>0</left><top>306</top><width>200</width><height>34</height><font>{f}</font><textcolor>{tc}</textcolor><label>$INFO[ListItem.Label]</label><visible>!String.IsEmpty(ListItem.Property(logo)) | !String.IsEmpty(ListItem.Property(series))</visible></control>'.format(
                f='font25_title' if focused else 'font12', tc='FFFFFFFF' if focused else 'FFB8B8C2'
            ),
        ]
        if focused:
            parts.append('<control type="image"><left>-4</left><top>-4</top><width>208</width><height>308</height><texture>poster_frame.png</texture><visible>Control.HasFocus(50)</visible></control>')
        return indent('\n'.join(parts), 24)

    def wide(focused):
        parts = [
            '<control type="image"><left>0</left><top>0</top><width>350</width><height>197</height><texture colordiffuse="FF1B1B22" border="12">round.png</texture></control>',
            '<control type="textbox"><left>12</left><top>60</top><width>326</width><height>86</height><font>font25_title</font><align>center</align><textcolor>FFD6D6DE</textcolor><label>$INFO[ListItem.Label]</label></control>',
            '<control type="image"><left>0</left><top>0</top><width>350</width><height>197</height><aspectratio>scale</aspectratio><texture background="true" diffuse="mask_wide.png">$INFO[ListItem.Art(thumb)]</texture></control>',
            progress(8, 187, 334, 5),
            '<control type="image"><left>270</left><top>157</top><width>72</width><height>26</height><texture colordiffuse="E60A0A0E" border="8">btn_rect.png</texture><visible>!String.IsEmpty(ListItem.Property(length))</visible></control>',
            '<control type="label"><left>270</left><top>157</top><width>72</width><height>26</height><font>font20_title</font><align>center</align><aligny>center</aligny><textcolor>FFFFFFFF</textcolor><label>$INFO[ListItem.Property(length)]</label><visible>!String.IsEmpty(ListItem.Property(length))</visible></control>',
            '<control type="textbox"><left>2</left><top>204</top><width>346</width><height>56</height><font>{f}</font><textcolor>{tc}</textcolor><label>$INFO[ListItem.Label]</label></control>'.format(
                f='font25_title' if focused else 'font12', tc='FFFFFFFF' if focused else 'FFE2E2EA'
            ),
            '<control type="label"><left>2</left><top>264</top><width>346</width><height>28</height><font>font10</font><textcolor>FF9A9AA6</textcolor><label>$INFO[ListItem.Property(meta)]</label><visible>!String.IsEmpty(ListItem.Property(meta))</visible></control>',
        ]
        if focused:
            parts.append('<control type="image"><left>-4</left><top>-4</top><width>358</width><height>205</height><texture>wide_frame.png</texture><visible>Control.HasFocus(50)</visible></control>')
        return indent('\n'.join(parts), 24)

    z = '<animation effect="zoom" start="100" end="106" time="150" center="auto" reversible="true" condition="Control.HasFocus(50)">Conditional</animation>'
    out = '''<?xml version="1.0" encoding="UTF-8"?>
<!-- Generated by tools/make_skin.py; edit that file, not this one. -->
<window>
    <defaultcontrol always="true">50</defaultcontrol>
    <controls>
        <control type="image"><left>0</left><top>0</top><width>1920</width><height>1080</height><texture>bg.png</texture></control>
        <control type="image"><left>0</left><top>0</top><width>1920</width><height>1080</height><texture colordiffuse="FF0F0F0F">white.png</texture><visible>!String.IsEmpty(Window.Property(wide)) + String.IsEmpty(Window.Property(kids))</visible></control>
        <control type="image"><left>0</left><top>0</top><width>1920</width><height>1080</height><texture>bg_kids.png</texture><visible>!String.IsEmpty(Window.Property(kids))</visible></control>
        <!-- Netflix Browse hero backdrop -->
        <control type="image"><left>700</left><top>0</top><width>1220</width><height>460</height><aspectratio>scale</aspectratio><texture background="true">$INFO[Container(50).ListItem.Art(fanart)]</texture><fadetime>300</fadetime><visible>String.IsEmpty(Window.Property(kids)) + String.IsEmpty(Window.Property(mode)) + !String.IsEmpty(Container(50).ListItem.Art(fanart))</visible></control>
        <control type="image"><left>700</left><top>0</top><width>720</width><height>460</height><texture>fade_left.png</texture><visible>String.IsEmpty(Window.Property(kids)) + String.IsEmpty(Window.Property(mode)) + !String.IsEmpty(Container(50).ListItem.Art(fanart))</visible></control>
        <control type="image"><left>700</left><top>180</top><width>1220</width><height>280</height><texture>fade_bottom.png</texture><visible>String.IsEmpty(Window.Property(kids)) + String.IsEmpty(Window.Property(mode)) + !String.IsEmpty(Container(50).ListItem.Art(fanart))</visible></control>
        <control type="image"><left>0</left><top>0</top><width>1920</width><height>180</height><texture>top_fade.png</texture></control>
        <control type="label"><left>60</left><top>28</top><width>1100</width><height>56</height><font>font36_title</font><textcolor>FFFFFFFF</textcolor><label>$INFO[Window.Property(title)]</label></control>
        <control type="label"><left>1180</left><top>28</top><width>680</width><height>56</height><font>font20_title</font><align>right</align><aligny>center</aligny><textcolor>FF9898A6</textcolor><label>$INFO[Window.Property(status)]</label></control>
        <!-- the highlighted title's name, facts and synopsis -->
        <control type="textbox"><left>60</left><top>92</top><width>1340</width><height>84</height><font>font12</font><textcolor>FFC2C2CC</textcolor><label>[B][COLOR FFFFFFFF]$INFO[Container(50).ListItem.Label][/COLOR][/B]   $INFO[Container(50).ListItem.Property(hero_meta)][CR]$INFO[Container(50).ListItem.Property(plot)]</label><visible>String.IsEmpty(Window.Property(mode))</visible></control>
        <control type="panel" id="50">
            <visible>String.IsEmpty(Window.Property(mode))</visible>
            <onleft>noop</onleft>
            <onright>noop</onright>
            <onup>noop</onup>
            <ondown>noop</ondown>
            <left>60</left><top>190</top><width>1810</width><height>890</height>
            <orientation>vertical</orientation>
            <scrolltime tween="quadratic">200</scrolltime>
            <!-- wide tiles: a listing of YouTube videos -->
            <itemlayout width="362" height="306" condition="!String.IsEmpty(Window.Property(wide))">
                <control type="group"><left>6</left><top>6</top>
{wide_item}
                </control>
            </itemlayout>
            <focusedlayout width="362" height="306" condition="!String.IsEmpty(Window.Property(wide))">
                <control type="group"><left>6</left><top>6</top>
                    {z}
{wide_focus}
                </control>
            </focusedlayout>
            <itemlayout width="224" height="330" condition="String.IsEmpty(Window.Property(wide))">
                <control type="group"><left>6</left><top>6</top>
{poster_item}
                </control>
            </itemlayout>
            <focusedlayout width="224" height="330" condition="String.IsEmpty(Window.Property(wide))">
                <control type="group"><left>6</left><top>6</top>
                    {z}
{poster_focus}
                </control>
            </focusedlayout>
        </control>
        <control type="list" id="51">
            <visible>!String.IsEmpty(Window.Property(mode))</visible>
            <left>60</left><top>116</top><width>1800</width><height>940</height>
            <orientation>vertical</orientation>
            <scrolltime tween="quadratic">160</scrolltime>
            <onleft>noop</onleft><onright>noop</onright><onup>noop</onup><ondown>noop</ondown>
            <itemlayout width="1800" height="72">
                <control type="image"><left>0</left><top>4</top><width>1800</width><height>64</height><texture colordiffuse="16FFFFFF" border="10">btn_rect.png</texture></control>
                <control type="label"><left>28</left><top>4</top><width>1160</width><height>64</height><font>font12</font><aligny>center</aligny><textcolor>FFE2E2EA</textcolor><label>$INFO[ListItem.Label]</label></control>
                <control type="label"><left>1200</left><top>4</top><width>572</width><height>64</height><font>font20_title</font><align>right</align><aligny>center</aligny><textcolor>FF46D369</textcolor><label>$INFO[ListItem.Property(meta)]</label></control>
            </itemlayout>
            <focusedlayout width="1800" height="72">
                <control type="image"><left>0</left><top>4</top><width>1800</width><height>64</height><texture colordiffuse="FFFFFFFF" border="10">btn_rect.png</texture></control>
                <control type="image"><left>0</left><top>4</top><width>8</width><height>64</height><texture colordiffuse="FFE50914" border="4">btn_rect.png</texture></control>
                <control type="label"><left>28</left><top>4</top><width>1160</width><height>64</height><font>font25_title</font><aligny>center</aligny><textcolor>FF101010</textcolor><label>$INFO[ListItem.Label]</label></control>
                <control type="label"><left>1200</left><top>4</top><width>572</width><height>64</height><font>font20_title</font><align>right</align><aligny>center</aligny><textcolor>FFE50914</textcolor><label>$INFO[ListItem.Property(meta)]</label></control>
            </focusedlayout>
        </control>
    </controls>
</window>
'''.format(z=z, wide_item=wide(False), wide_focus=wide(True), poster_item=poster(False), poster_focus=poster(True))
    if not TOUCH['on']:
        return out
    start = out.index('            <!-- wide tiles')
    end = out.index('        <control type="list" id="51">')
    out = out[:start] + scaled(out[start:end]) + out[end:].replace('height="72"', 'height="96"').replace('<height>64</height>', '<height>88</height>')
    back = '''        <control type="image"><left>40</left><top>30</top><width>150</width><height>48</height><texture colordiffuse="2EFFFFFF" border="10">btn_rect.png</texture></control>
        <control type="button" id="{b}">
            <left>40</left><top>30</top><width>150</width><height>48</height>
            <texturefocus>-</texturefocus>
            <texturenofocus>-</texturenofocus>
            <label>‹  Back</label>
            <font>font25_title</font>
            <align>center</align>
            <aligny>center</aligny>
            <textcolor>FFFFFFFF</textcolor>
            <focusedcolor>FFFFFFFF</focusedcolor>
            <onleft>noop</onleft><onright>noop</onright><onup>noop</onup><ondown>50</ondown>
        </control>
'''.format(b=BACK)
    title = '<control type="label"><left>60</left><top>28</top><width>1100</width>'
    return out.replace(title, title.replace('<left>60</left>', '<left>210</left>').replace('1100', '950'), 1).replace(
        '        <!-- the highlighted title', back + '        <!-- the highlighted title', 1
    )


# ---------- title page ----------

PLAY_B, TRAILER_B, LIST_B, LIKE_B, DISLIKE_B = 301, 302, 303, 304, 305
SEASONS, EPISODES, ALIKE, LANGS = 310, 320, 330, 340


def cta_button(cid, left, width, label, nav, icon, primary=False, alt_icon=None, alt_cond='', active_cond=''):
    """Netflix 8px rounded-rectangle CTA button with crisp leading icon and focus state."""
    idle_bg = 'FFE50914' if primary else '28FFFFFF'
    active_bg = '48E50914'
    icon_x = left + 20
    icon_y = 442  # centered inside top=428, height=54 -> (54-26)/2 = 14 -> 428+14 = 442
    parts = []
    if active_cond and not primary:
        parts.append(
            '        <control type="image"><left>{l}</left><top>428</top><width>{w}</width><height>54</height>'
            '<texture colordiffuse="{abg}" border="10">btn_rect.png</texture>'
            '<visible>!Control.HasFocus({c}) + {ac}</visible></control>'.format(l=left, w=width, c=cid, abg=active_bg, ac=active_cond)
        )
        parts.append(
            '        <control type="image"><left>{l}</left><top>428</top><width>{w}</width><height>54</height>'
            '<texture colordiffuse="{ibg}" border="10">btn_rect.png</texture>'
            '<visible>!Control.HasFocus({c}) + ![{ac}]</visible></control>'.format(l=left, w=width, c=cid, ibg=idle_bg, ac=active_cond)
        )
    else:
        parts.append(
            '        <control type="image"><left>{l}</left><top>428</top><width>{w}</width><height>54</height>'
            '<texture colordiffuse="{ibg}" border="10">btn_rect.png</texture>'
            '<visible>!Control.HasFocus({c})</visible></control>'.format(l=left, w=width, c=cid, ibg=idle_bg)
        )
    parts.append(
        '        <control type="image"><left>{l}</left><top>428</top><width>{w}</width><height>54</height>'
        '<texture colordiffuse="FFFFFFFF" border="10">btn_rect.png</texture>'
        '<visible>Control.HasFocus({c})</visible></control>'.format(l=left, w=width, c=cid)
    )
    if alt_icon and alt_cond:
        parts.append(
            '        <control type="image"><left>{ix}</left><top>{iy}</top><width>26</width><height>26</height>'
            '<texture colordiffuse="FFFFFFFF">{ic}</texture>'
            '<visible>!Control.HasFocus({c}) + ![{ac}]</visible></control>'.format(ix=icon_x, iy=icon_y, ic=icon, c=cid, ac=alt_cond)
        )
        parts.append(
            '        <control type="image"><left>{ix}</left><top>{iy}</top><width>26</width><height>26</height>'
            '<texture colordiffuse="FF46D369">{aic}</texture>'
            '<visible>!Control.HasFocus({c}) + {ac}</visible></control>'.format(ix=icon_x, iy=icon_y, aic=alt_icon, c=cid, ac=alt_cond)
        )
        parts.append(
            '        <control type="image"><left>{ix}</left><top>{iy}</top><width>26</width><height>26</height>'
            '<texture colordiffuse="FF101010">{ic}</texture>'
            '<visible>Control.HasFocus({c}) + ![{ac}]</visible></control>'.format(ix=icon_x, iy=icon_y, ic=icon, c=cid, ac=alt_cond)
        )
        parts.append(
            '        <control type="image"><left>{ix}</left><top>{iy}</top><width>26</width><height>26</height>'
            '<texture colordiffuse="FF101010">{aic}</texture>'
            '<visible>Control.HasFocus({c}) + {ac}</visible></control>'.format(ix=icon_x, iy=icon_y, aic=alt_icon, c=cid, ac=alt_cond)
        )
    else:
        parts.append(
            '        <control type="image"><left>{ix}</left><top>{iy}</top><width>26</width><height>26</height>'
            '<texture colordiffuse="FFFFFFFF">{ic}</texture>'
            '<visible>!Control.HasFocus({c})</visible></control>'.format(ix=icon_x, iy=icon_y, ic=icon, c=cid)
        )
        parts.append(
            '        <control type="image"><left>{ix}</left><top>{iy}</top><width>26</width><height>26</height>'
            '<texture colordiffuse="FF101010">{ic}</texture>'
            '<visible>Control.HasFocus({c})</visible></control>'.format(ix=icon_x, iy=icon_y, ic=icon, c=cid)
        )
    parts.append('''        <control type="button" id="{c}">
            <left>{l}</left><top>428</top><width>{w}</width><height>54</height>
            <texturefocus>-</texturefocus><texturenofocus>-</texturenofocus>
            <textoffsetx>56</textoffsetx>
            <label>{lb}</label>
            <font>{fn}</font><align>left</align><aligny>center</aligny>
            <textcolor>FFFFFFFF</textcolor><focusedcolor>FF101010</focusedcolor>
            {nav}
        </control>'''.format(
        l=left, w=width, c=cid, lb=label, nav=nav,
        fn='font25_title' if primary else 'font20_title',
    ))
    return '\n'.join(parts) + '\n'


def episode_tile(focused):
    """Wide episode still with number badge, duration pill, watched check, progress bar, and crisp title."""
    parts = [
        '<control type="image"><left>0</left><top>0</top><width>356</width><height>200</height><texture colordiffuse="FF1B1B24" border="12">round.png</texture></control>',
        '<control type="image"><left>0</left><top>0</top><width>356</width><height>200</height><aspectratio>scale</aspectratio><texture background="true" diffuse="mask_wide.png">$INFO[ListItem.Art(thumb)]</texture></control>',
        '<control type="image"><left>0</left><top>0</top><width>356</width><height>200</height><texture colordiffuse="66000000" border="12">round.png</texture><visible>!String.IsEmpty(ListItem.Property(done))</visible></control>',
        '<control type="image"><left>8</left><top>8</top><width>52</width><height>28</height><texture colordiffuse="DC101014" border="8">btn_rect.png</texture></control>',
        '<control type="label"><left>8</left><top>8</top><width>52</width><height>28</height><font>font20_title</font><align>center</align><aligny>center</aligny><textcolor>FFFFFFFF</textcolor><label>E$INFO[ListItem.Property(number)]</label></control>',
        '<control type="image"><left>154</left><top>76</top><width>48</width><height>48</height><texture colordiffuse="FF46D369">check-thin.png</texture><visible>!String.IsEmpty(ListItem.Property(done))</visible></control>',
        progress(10, 188, 336, 5),
        '<control type="image"><left>280</left><top>160</top><width>68</width><height>26</height><texture colordiffuse="DC101014" border="8">btn_rect.png</texture><visible>!String.IsEmpty(ListItem.Property(length))</visible></control>',
        '<control type="label"><left>280</left><top>160</top><width>68</width><height>26</height><font>font20_title</font><align>center</align><aligny>center</aligny><textcolor>FFFFFFFF</textcolor><label>$INFO[ListItem.Property(length)]</label><visible>!String.IsEmpty(ListItem.Property(length))</visible></control>',
        '<control type="label"><left>2</left><top>208</top><width>352</width><height>34</height><font>{f}</font><textcolor>{tc}</textcolor><label>$INFO[ListItem.Label]</label></control>'.format(
            f='font25_title' if focused else 'font12', tc='FFFFFFFF' if focused else 'FFC4C4CE'
        ),
    ]
    if focused:
        parts.append('<control type="image"><left>-4</left><top>-4</top><width>364</width><height>208</height><texture>wide_frame.png</texture><visible>Control.HasFocus({r})</visible></control>'.format(r=EPISODES))
    return '\n'.join(parts)


def title_xml():
    is_show, not_show = '!String.IsEmpty(Window.Property(show))', 'String.IsEmpty(Window.Property(show))'
    specs = [
        (PLAY_B, 60, 240, '$INFO[Window.Property(play_label)]', 'play-solid.png', True, None, '', ''),
        (TRAILER_B, 314, 178, 'Trailer', 'trailer-thin.png', False, None, '', ''),
        (LIST_B, 506, 190, '$INFO[Window.Property(list_label)]', 'plus-thin.png', False, 'check-thin.png', '!String.IsEmpty(Window.Property(listed))', '!String.IsEmpty(Window.Property(listed))'),
        (LIKE_B, 710, 158, '$INFO[Window.Property(like_label)]', 'thumb-up.png', False, None, '', '!String.IsEmpty(Window.Property(liked))'),
        (DISLIKE_B, 882, 184, '$INFO[Window.Property(dislike_label)]', 'thumb-down.png', False, None, '', '!String.IsEmpty(Window.Property(disliked))'),
    ]
    rows = []
    for n, (cid, left, width, label, icon, primary, alt_icon, alt_cond, active_cond) in enumerate(specs):
        prev = specs[n - 1][0] if n else cid
        nxt = specs[n + 1][0] if n < len(specs) - 1 else cid
        nav = (
            '<onleft>{p}</onleft><onright>{x}</onright><onup>{b}</onup>'
            '<ondown condition="!String.IsEmpty(Window.Property(langs))">{langs}</ondown>'
            '<ondown condition="{s}">{seasons}</ondown><ondown>{alike}</ondown>'
        ).format(p=prev, x=nxt, b=BACK if TOUCH['on'] else cid, s=is_show, seasons=SEASONS, alike=ALIKE, langs=LANGS)
        rows.append(cta_button(cid, left, width, label, nav, icon, primary=primary, alt_icon=alt_icon, alt_cond=alt_cond, active_cond=active_cond))
    back = ''
    if TOUCH['on']:
        back = '''        <control type="image"><left>40</left><top>28</top><width>150</width><height>46</height><texture colordiffuse="2EFFFFFF" border="10">btn_rect.png</texture></control>
        <control type="button" id="{b}">
            <left>40</left><top>28</top><width>150</width><height>46</height>
            <texturefocus>-</texturefocus><texturenofocus>-</texturenofocus>
            <label>‹  Back</label>
            <font>font25_title</font><align>center</align><aligny>center</aligny>
            <textcolor>FFFFFFFF</textcolor><focusedcolor>FFFFFFFF</focusedcolor>
            <onleft>noop</onleft><onright>noop</onright><onup>noop</onup><ondown>{p}</ondown>
        </control>
'''.format(b=BACK, p=PLAY_B)
    chosen, other = 'String.IsEqual(Window.Property(season),ListItem.Label)', '!String.IsEqual(Window.Property(season),ListItem.Label)'
    lang_on, lang_off = 'String.IsEqual(Window.Property(language),ListItem.Label)', '!String.IsEqual(Window.Property(language),ListItem.Label)'
    eyebrow_top = 80 if TOUCH['on'] else 60
    title_top = 112 if TOUCH['on'] else 94
    return '''<?xml version="1.0" encoding="UTF-8"?>
<!-- Generated by tools/make_skin.py; edit that file, not this one. -->
<window>
    <defaultcontrol always="true">{play}</defaultcontrol>
    <controls>
        <control type="image"><left>0</left><top>0</top><width>1920</width><height>1080</height><texture>bg.png</texture></control>
        <control type="image"><left>0</left><top>0</top><width>1920</width><height>1080</height><texture>bg_kids.png</texture><visible>!String.IsEmpty(Window.Property(kids))</visible></control>
        <!-- full-bleed Netflix hero backdrop melts seamlessly into #101010 -->
        <control type="image"><left>420</left><top>0</top><width>1500</width><height>780</height><aspectratio>scale</aspectratio><texture background="true">$INFO[Window.Property(fanart)]</texture><fadetime>380</fadetime><visible>!String.IsEmpty(Window.Property(fanart))</visible></control>
        <control type="image"><left>420</left><top>0</top><width>880</width><height>780</height><texture>fade_left.png</texture></control>
        <control type="image"><left>420</left><top>320</top><width>1500</width><height>460</height><texture>fade_bottom.png</texture></control>
        <control type="image"><left>1520</left><top>96</top><width>250</width><height>360</height><aspectratio>keep</aspectratio><texture background="true" diffuse="mask_poster.png">$INFO[Window.Property(poster)]</texture><visible>String.IsEmpty(Window.Property(fanart)) + !String.IsEmpty(Window.Property(poster))</visible></control>
        <control type="image"><left>1530</left><top>106</top><width>96</width><height>28</height><texture colordiffuse="FFE50914" border="8">btn_rect.png</texture><visible>String.IsEmpty(Window.Property(fanart)) + !String.IsEmpty(Window.Property(tag))</visible></control>
        <control type="label"><left>1530</left><top>106</top><width>96</width><height>28</height><font>font20_title</font><align>center</align><aligny>center</aligny><textcolor>FFFFFFFF</textcolor><label>$INFO[Window.Property(tag)]</label><visible>String.IsEmpty(Window.Property(fanart)) + !String.IsEmpty(Window.Property(tag))</visible></control>
{back}        <control type="image"><left>61</left><top>{eyet}</top><width>96</width><height>28</height><texture colordiffuse="88000000" border="8">btn_rect.png</texture><visible>!String.IsEmpty(Window.Property(tag))</visible></control>
        <control type="image"><left>60</left><top>{eyet}</top><width>96</width><height>28</height><texture colordiffuse="FFE50914" border="8">btn_rect.png</texture><visible>!String.IsEmpty(Window.Property(tag))</visible></control>
        <control type="label"><left>60</left><top>{eyet}</top><width>96</width><height>28</height><font>font20_title</font><align>center</align><aligny>center</aligny><textcolor>FFFFFFFF</textcolor><label>$INFO[Window.Property(tag)]</label><visible>!String.IsEmpty(Window.Property(tag))</visible></control>
        <control type="label"><left>60</left><top>{eyet}</top><width>980</width><height>28</height><font>font20_title</font><aligny>center</aligny><textcolor>FFD4D4DC</textcolor><label>[COLOR FFE50914]S[/COLOR]   $INFO[Window.Property(eyebrow)]</label><visible>!String.IsEmpty(Window.Property(eyebrow)) + String.IsEmpty(Window.Property(tag))</visible></control>
        <control type="label"><left>170</left><top>{eyet}</top><width>870</width><height>28</height><font>font20_title</font><aligny>center</aligny><textcolor>FFD4D4DC</textcolor><label>[COLOR FFE50914]S[/COLOR]   $INFO[Window.Property(eyebrow)]</label><visible>!String.IsEmpty(Window.Property(eyebrow)) + !String.IsEmpty(Window.Property(tag))</visible></control>
        <control type="label"><left>60</left><top>{titlt}</top><width>1180</width><height>74</height><font>font52_title</font><textcolor>FFFFFFFF</textcolor><scroll>true</scroll><label>$INFO[Window.Property(title)]</label></control>
        <control type="label"><left>60</left><top>184</top><width>1180</width><height>34</height><font>font20_title</font><textcolor>FFD8D8E0</textcolor><label>$INFO[Window.Property(hero_meta)]</label></control>
        <control type="textbox"><left>60</left><top>222</top><width>900</width><height>130</height><font>font12</font><textcolor>FFDADAE2</textcolor><autoscroll time="3000" delay="4000" repeat="8000">true</autoscroll><label>$INFO[Window.Property(plot)]</label></control>
        <control type="label"><left>60</left><top>360</top><width>1180</width><height>30</height><font>font10</font><textcolor>FF9E9EAC</textcolor><label>$INFO[Window.Property(cast)]</label></control>
        <control type="label"><left>60</left><top>392</top><width>1180</width><height>28</height><font>font20_title</font><textcolor>FF8A8A98</textcolor><label>$INFO[Window.Property(status)]</label></control>
{buttons}
        <!-- language chips when listed in multiple languages -->
        <control type="list" id="{langs}">
            <left>50</left><top>494</top><width>1820</width><height>50</height>
            <orientation>horizontal</orientation>
            <scrolltime tween="quadratic">150</scrolltime>
            <onleft>noop</onleft><onright>noop</onright><onup>{play}</onup>
            <ondown condition="{is_show}">{seasons}</ondown><ondown>{alike}</ondown>
            <visible>!String.IsEmpty(Window.Property(langs))</visible>
            <itemlayout width="210" height="50">
                <control type="image"><left>10</left><top>5</top><width>194</width><height>40</height><texture colordiffuse="24FFFFFF" border="20">pill.png</texture><visible>{lang_off}</visible></control>
                <control type="image"><left>10</left><top>5</top><width>194</width><height>40</height><texture colordiffuse="FFE50914" border="20">pill.png</texture><visible>{lang_on}</visible></control>
                <control type="label"><left>10</left><top>5</top><width>194</width><height>40</height><font>font20_title</font><align>center</align><aligny>center</aligny><textcolor>FFFFFFFF</textcolor><label>$INFO[ListItem.Label]</label><visible>{lang_on}</visible></control>
                <control type="label"><left>10</left><top>5</top><width>194</width><height>40</height><font>font20_title</font><align>center</align><aligny>center</aligny><textcolor>FFB8B8C2</textcolor><label>$INFO[ListItem.Label]</label><visible>{lang_off}</visible></control>
            </itemlayout>
            <focusedlayout width="210" height="50">
                <control type="image"><left>10</left><top>5</top><width>194</width><height>40</height><texture colordiffuse="FFFFFFFF" border="20">pill.png</texture><visible>Control.HasFocus({langs})</visible></control>
                <control type="image"><left>10</left><top>5</top><width>194</width><height>40</height><texture colordiffuse="FFE50914" border="20">pill.png</texture><visible>!Control.HasFocus({langs})</visible></control>
                <control type="label"><left>10</left><top>5</top><width>194</width><height>40</height><font>font20_title</font><align>center</align><aligny>center</aligny><textcolor>FF101010</textcolor><label>$INFO[ListItem.Label]</label><visible>Control.HasFocus({langs})</visible></control>
                <control type="label"><left>10</left><top>5</top><width>194</width><height>40</height><font>font20_title</font><align>center</align><aligny>center</aligny><textcolor>FFFFFFFF</textcolor><label>$INFO[ListItem.Label]</label><visible>!Control.HasFocus({langs})</visible></control>
            </focusedlayout>
        </control>
        <control type="group">
            <animation effect="slide" end="0,56" time="0" condition="!String.IsEmpty(Window.Property(langs))">Conditional</animation>
            <control type="label"><left>60</left><top>514</top><width>600</width><height>42</height><font>font30_title</font><textcolor>FFF5F5F7</textcolor><label>$INFO[Window.Property(section)]</label></control>
            <control type="list" id="{seasons}">
                <left>380</left><top>514</top><width>1480</width><height>46</height>
                <orientation>horizontal</orientation>
                <scrolltime tween="quadratic">150</scrolltime>
                <onleft>noop</onleft><onright>noop</onright>
                <onup condition="!String.IsEmpty(Window.Property(langs))">{langs}</onup><onup>{play}</onup>
                <ondown>{episodes}</ondown>
                <visible>{is_show}</visible>
                <itemlayout width="184" height="46">
                    <control type="image"><left>0</left><top>3</top><width>172</width><height>40</height><texture colordiffuse="24FFFFFF" border="10">btn_rect.png</texture><visible>{other}</visible></control>
                    <control type="image"><left>0</left><top>3</top><width>172</width><height>40</height><texture colordiffuse="FFE50914" border="10">btn_rect.png</texture><visible>{chosen}</visible></control>
                    <control type="label"><left>0</left><top>3</top><width>172</width><height>40</height><font>font20_title</font><align>center</align><aligny>center</aligny><textcolor>FFFFFFFF</textcolor><label>$INFO[ListItem.Label]</label><visible>{chosen}</visible></control>
                    <control type="label"><left>0</left><top>3</top><width>172</width><height>40</height><font>font20_title</font><align>center</align><aligny>center</aligny><textcolor>FFB8B8C2</textcolor><label>$INFO[ListItem.Label]</label><visible>{other}</visible></control>
                </itemlayout>
                <focusedlayout width="184" height="46">
                    <control type="image"><left>0</left><top>3</top><width>172</width><height>40</height><texture colordiffuse="FFFFFFFF" border="10">btn_rect.png</texture><visible>Control.HasFocus({seasons})</visible></control>
                    <control type="image"><left>0</left><top>3</top><width>172</width><height>40</height><texture colordiffuse="FFE50914" border="10">btn_rect.png</texture><visible>!Control.HasFocus({seasons})</visible></control>
                    <control type="label"><left>0</left><top>3</top><width>172</width><height>40</height><font>font20_title</font><align>center</align><aligny>center</aligny><textcolor>FF101010</textcolor><label>$INFO[ListItem.Label]</label><visible>Control.HasFocus({seasons})</visible></control>
                    <control type="label"><left>0</left><top>3</top><width>172</width><height>40</height><font>font20_title</font><align>center</align><aligny>center</aligny><textcolor>FFFFFFFF</textcolor><label>$INFO[ListItem.Label]</label><visible>!Control.HasFocus({seasons})</visible></control>
                </focusedlayout>
            </control>
            <control type="list" id="{episodes}">
                <left>50</left><top>576</top><width>1870</width><height>264</height>
                <orientation>horizontal</orientation>
                <scrolltime tween="quadratic">200</scrolltime>
                <onleft>noop</onleft><onright>noop</onright><onup>{seasons}</onup><ondown>noop</ondown>
                <visible>{is_show}</visible>
                <itemlayout width="372" height="264">
                    <control type="group"><left>10</left><top>14</top>
{episode_item}
                    </control>
                </itemlayout>
                <focusedlayout width="372" height="264">
                    <control type="group"><left>10</left><top>14</top>
                        {zoom}
{episode_focus}
                    </control>
                </focusedlayout>
            </control>
            <control type="textbox"><left>60</left><top>850</top><width>1800</width><height>150</height><font>font12</font><textcolor>FFC2C2CC</textcolor><label>[B][COLOR FFFFFFFF]$INFO[Container({episodes}).ListItem.Label][/COLOR][/B]   [COLOR FF46D369]$INFO[Container({episodes}).ListItem.Property(meta)][/COLOR][CR]$INFO[Container({episodes}).ListItem.Property(plot)]</label><visible>{is_show}</visible></control>
            <control type="list" id="{alike}">
                <left>50</left><top>572</top><width>1870</width><height>330</height>
                <orientation>horizontal</orientation>
                <scrolltime tween="quadratic">200</scrolltime>
                <onleft>noop</onleft><onright>noop</onright>
                <onup condition="!String.IsEmpty(Window.Property(langs))">{langs}</onup><onup>{play}</onup>
                <ondown>noop</ondown>
                <visible>{not_show}</visible>
                <itemlayout width="216" height="330">
                    <control type="group"><left>10</left><top>14</top>
{poster_item}
                    </control>
                </itemlayout>
                <focusedlayout width="216" height="330">
                    <control type="group"><left>10</left><top>14</top>
                        {zoom_alike}
{poster_focus}
                    </control>
                </focusedlayout>
            </control>
            <control type="textbox"><left>60</left><top>916</top><width>1800</width><height>104</height><font>font12</font><textcolor>FFC2C2CC</textcolor><label>[B][COLOR FFFFFFFF]$INFO[Container({alike}).ListItem.Label][/COLOR][/B]   $INFO[Container({alike}).ListItem.Property(hero_meta)][CR]$INFO[Container({alike}).ListItem.Property(plot)]</label><visible>{not_show} + Control.HasFocus({alike})</visible></control>
        </control>
    </controls>
</window>
'''.format(
        play=PLAY_B, seasons=SEASONS, episodes=EPISODES, alike=ALIKE, langs=LANGS,
        is_show=is_show, not_show=not_show, back=back, eyet=eyebrow_top, titlt=title_top,
        buttons=''.join(rows).rstrip('\n'), chosen=chosen, other=other, lang_on=lang_on, lang_off=lang_off,
        zoom=zoom(EPISODES), zoom_alike=zoom(ALIKE),
        episode_item=indent(scaled(episode_tile(False)), 24), episode_focus=indent(scaled(episode_tile(True)), 24),
        poster_item=indent(scaled(poster_tile(ALIKE, False)), 24), poster_focus=indent(scaled(poster_tile(ALIKE, True)), 24),
    )


# ---------- cinematic pre-play loading overlay (replaces DialogProgress) ----------

def loading_xml():
    return '''<?xml version="1.0" encoding="UTF-8"?>
<!-- Generated by tools/make_skin.py; edit that file, not this one. -->
<window>
    <!-- Dummy default control 700 absorbs held-OK remote repeats so playback is never cancelled by accident -->
    <defaultcontrol always="true">700</defaultcontrol>
    <animation effect="fade" start="0" end="100" time="180">WindowOpen</animation>
    <animation effect="fade" start="100" end="0" time="150">WindowClose</animation>
    <controls>
        <control type="image"><left>0</left><top>0</top><width>1920</width><height>1080</height><texture>bg.png</texture></control>
        <control type="image"><left>360</left><top>0</top><width>1560</width><height>1080</height><aspectratio>scale</aspectratio><texture background="true" colordiffuse="88FFFFFF">$INFO[Window.Property(fanart)]</texture><visible>!String.IsEmpty(Window.Property(fanart))</visible></control>
        <control type="image"><left>820</left><top>0</top><width>1100</width><height>1080</height><aspectratio>scale</aspectratio><texture background="true" colordiffuse="40FFFFFF">$INFO[Window.Property(poster)]</texture><visible>String.IsEmpty(Window.Property(fanart)) + !String.IsEmpty(Window.Property(poster))</visible></control>
        <control type="image"><left>360</left><top>0</top><width>980</width><height>1080</height><texture>fade_left.png</texture></control>
        <control type="image"><left>360</left><top>480</top><width>1560</width><height>600</height><texture>fade_bottom.png</texture></control>
        <control type="image"><left>0</left><top>0</top><width>1920</width><height>150</height><texture>top_fade.png</texture></control>

        <!-- Brand mark -->
        <control type="image"><left>60</left><top>34</top><width>186</width><height>48</height><aspectratio>keep</aspectratio><texture>logo.png</texture><visible>String.IsEmpty(Window.Property(youtube))</visible></control>
        <control type="image"><left>60</left><top>38</top><width>58</width><height>40</height><aspectratio>keep</aspectratio><texture>yt-badge.png</texture><visible>!String.IsEmpty(Window.Property(youtube))</visible></control>
        <control type="label"><left>128</left><top>33</top><width>200</width><height>50</height><font>font36_title</font><textcolor>FFFFFFFF</textcolor><label>YouTube</label><visible>!String.IsEmpty(Window.Property(youtube))</visible></control>

        <!-- Poster card on the right when no widescreen fanart is cached -->
        <control type="image"><left>1460</left><top>270</top><width>280</width><height>420</height><aspectratio>keep</aspectratio><texture background="true" diffuse="mask_poster.png">$INFO[Window.Property(poster)]</texture><visible>String.IsEmpty(Window.Property(fanart)) + !String.IsEmpty(Window.Property(poster))</visible></control>

        <!-- Title stack & Netflix crimson shimmer track -->
        <control type="label"><left>60</left><top>382</top><width>900</width><height>28</height><font>font20_title</font><textcolor>FFE50914</textcolor><label>S   $INFO[Window.Property(eyebrow)]</label></control>
        <control type="label"><left>60</left><top>416</top><width>1240</width><height>76</height><font>font52_title</font><textcolor>FFFFFFFF</textcolor><scroll>true</scroll><label>$INFO[Window.Property(title)]</label></control>
        <control type="label"><left>60</left><top>500</top><width>1160</width><height>36</height><font>font12</font><textcolor>FFD4D4DE</textcolor><label>$INFO[Window.Property(subtitle)]</label><visible>!String.IsEmpty(Window.Property(subtitle))</visible></control>

        <control type="image"><left>60</left><top>564</top><width>520</width><height>6</height><texture colordiffuse="FF282832" border="3">round.png</texture></control>
        <control type="image" id="702"><left>60</left><top>564</top><width>160</width><height>6</height><texture colordiffuse="FFE50914" border="3">round.png</texture></control>

        <control type="label"><left>60</left><top>586</top><width>920</width><height>32</height><font>font20_title</font><textcolor>FF9898A6</textcolor><label>$INFO[Window.Property(phase)]</label></control>

        <!-- Inert focus sink + Cancel pill -->
        <control type="button" id="700">
            <left>-20</left><top>-20</top><width>1</width><height>1</height>
            <texturefocus>-</texturefocus><texturenofocus>-</texturenofocus>
            <onup>700</onup><ondown>701</ondown><onleft>700</onleft><onright>701</onright>
        </control>
        <control type="image"><left>60</left><top>642</top><width>206</width><height>44</height><texture colordiffuse="22FFFFFF" border="10">btn_rect.png</texture><visible>!Control.HasFocus(701)</visible></control>
        <control type="image"><left>60</left><top>642</top><width>206</width><height>44</height><texture colordiffuse="FFFFFFFF" border="10">btn_rect.png</texture><visible>Control.HasFocus(701)</visible></control>
        <control type="button" id="701">
            <left>60</left><top>642</top><width>206</width><height>44</height>
            <texturefocus>-</texturefocus><texturenofocus>-</texturenofocus>
            <label>Back  ·  Cancel</label>
            <font>font20_title</font><align>center</align><aligny>center</aligny>
            <textcolor>FFD0D0DA</textcolor><focusedcolor>FF101010</focusedcolor>
            <onup>700</onup><ondown>701</ondown><onleft>701</onleft><onright>701</onright>
        </control>
    </controls>
</window>
'''


# ---------- unified Netflix Up Next card (credits skip & post-play countdown) ----------

def next_xml():
    return '''<?xml version="1.0" encoding="UTF-8"?>
<!-- Generated by tools/make_skin.py; edit that file, not this one. -->
<window>
    <defaultcontrol always="true">301</defaultcontrol>
    <animation effect="fade" start="0" end="100" time="220">WindowOpen</animation>
    <animation effect="fade" start="100" end="0" time="180">WindowClose</animation>
    <controls>
        <control type="image"><left>0</left><top>600</top><width>1920</width><height>480</height><texture colordiffuse="E6FFFFFF">fade_bottom.png</texture></control>

        <!-- Dark-glass Netflix Up Next card -->
        <control type="image"><left>1116</left><top>764</top><width>748</width><height>260</height><texture colordiffuse="F216161E" border="20">card_sheet.png</texture></control>
        <control type="image"><left>1116</left><top>764</top><width>748</width><height>3</height><texture colordiffuse="FFE50914">white.png</texture></control>

        <!-- 16:9 Episode still -->
        <control type="image"><left>1140</left><top>788</top><width>232</width><height>130</height><texture colordiffuse="FF24242E" border="12">round.png</texture></control>
        <control type="image"><left>1140</left><top>788</top><width>232</width><height>130</height><aspectratio>scale</aspectratio><texture background="true" diffuse="mask_wide.png">$INFO[Window.Property(thumb)]</texture><visible>!String.IsEmpty(Window.Property(thumb))</visible></control>
        <control type="image"><left>1238</left><top>835</top><width>36</width><height>36</height><texture colordiffuse="CCFFFFFF">play-solid.png</texture></control>
        <control type="image"><left>1304</left><top>886</top><width>60</width><height>24</height><texture colordiffuse="D8101014" border="8">btn_rect.png</texture><visible>!String.IsEmpty(Window.Property(length))</visible></control>
        <control type="label"><left>1304</left><top>886</top><width>60</width><height>24</height><font>font20_title</font><align>center</align><aligny>center</aligny><textcolor>FFFFFFFF</textcolor><label>$INFO[Window.Property(length)]</label><visible>!String.IsEmpty(Window.Property(length))</visible></control>

        <!-- Episode metadata -->
        <control type="label"><left>1392</left><top>786</top><width>448</width><height>26</height><font>font20_title</font><textcolor>FFE50914</textcolor><label>$INFO[Window.Property(eyebrow)]</label></control>
        <control type="label"><left>1392</left><top>814</top><width>448</width><height>38</height><font>font25_title</font><textcolor>FFFFFFFF</textcolor><scroll>true</scroll><label>$INFO[Window.Property(next)]</label></control>
        <control type="textbox"><left>1392</left><top>856</top><width>448</width><height>64</height><font>font10</font><textcolor>FFB4B4C0</textcolor><label>$INFO[Window.Property(plot)]</label></control>

        <!-- Secondary button: Watch credits / Stay here (300) -->
        <control type="image"><left>1140</left><top>944</top><width>232</width><height>54</height><texture colordiffuse="28FFFFFF" border="10">btn_rect.png</texture><visible>!Control.HasFocus(300)</visible></control>
        <control type="image"><left>1140</left><top>944</top><width>232</width><height>54</height><texture colordiffuse="FFFFFFFF" border="10">btn_rect.png</texture><visible>Control.HasFocus(300)</visible></control>
        <control type="button" id="300">
            <left>1140</left><top>944</top><width>232</width><height>54</height>
            <texturefocus>-</texturefocus><texturenofocus>-</texturenofocus>
            <label>$INFO[Window.Property(stay_label)]</label>
            <font>font20_title</font><align>center</align><aligny>center</aligny>
            <textcolor>FFFFFFFF</textcolor><focusedcolor>FF101010</focusedcolor>
            <onleft>300</onleft><onright>301</onright><onup>300</onup><ondown>300</ondown>
        </control>

        <!-- Primary button: Next episode with sweeping countdown fill (301 + fill 302) -->
        <control type="image"><left>1530</left><top>944</top><width>310</width><height>54</height><texture colordiffuse="FFE50914" border="10">btn_rect.png</texture><visible>!Control.HasFocus(301)</visible></control>
        <control type="image"><left>1530</left><top>944</top><width>310</width><height>54</height><texture colordiffuse="FFFFFFFF" border="10">btn_rect.png</texture><visible>Control.HasFocus(301)</visible></control>
        <control type="image" id="302"><left>1530</left><top>944</top><width>24</width><height>54</height><texture colordiffuse="33E50914" border="10">btn_rect.png</texture></control>
        <control type="image"><left>1550</left><top>958</top><width>26</width><height>26</height><texture colordiffuse="FFFFFFFF">play-solid.png</texture><visible>!Control.HasFocus(301)</visible></control>
        <control type="image"><left>1550</left><top>958</top><width>26</width><height>26</height><texture colordiffuse="FF101010">play-solid.png</texture><visible>Control.HasFocus(301)</visible></control>
        <control type="button" id="301">
            <left>1530</left><top>944</top><width>310</width><height>54</height>
            <texturefocus>-</texturefocus><texturenofocus>-</texturenofocus>
            <textoffsetx>54</textoffsetx>
            <label>$INFO[Window.Property(button)]</label>
            <font>font25_title</font><align>left</align><aligny>center</aligny>
            <textcolor>FFFFFFFF</textcolor><focusedcolor>FF101010</focusedcolor>
            <onleft>300</onleft><onright>301</onright><onup>301</onup><ondown>301</ondown>
        </control>
    </controls>
</window>
'''


# ---------- dark-glass Netflix ActionSheet modal (replaces Kodi contextmenu & select) ----------

def menu_xml():
    row_h = 68 if TOUCH['on'] else 56
    inner_h = row_h - 8
    close_sz = 52 if TOUCH['on'] else 42
    return '''<?xml version="1.0" encoding="UTF-8"?>
<!-- Generated by tools/make_skin.py; edit that file, not this one. -->
<window>
    <defaultcontrol always="true">610</defaultcontrol>
    <animation effect="fade" start="0" end="100" time="150">WindowOpen</animation>
    <animation effect="fade" start="100" end="0" time="120">WindowClose</animation>
    <controls>
        <control type="image"><left>0</left><top>0</top><width>1920</width><height>1080</height><texture colordiffuse="BE000000">white.png</texture></control>

        <!-- Centered dark-glass modal sheet -->
        <control type="image"><left>580</left><top>148</top><width>760</width><height>784</height><texture colordiffuse="F616161E" border="20">card_sheet.png</texture></control>
        <control type="image"><left>580</left><top>148</top><width>760</width><height>4</height><texture colordiffuse="FFE50914">white.png</texture></control>

        <control type="label"><left>620</left><top>178</top><width>616</width><height>42</height><font>font30_title</font><textcolor>FFFFFFFF</textcolor><scroll>true</scroll><label>$INFO[Window.Property(heading)]</label></control>
        <control type="label"><left>620</left><top>222</top><width>616</width><height>28</height><font>font10</font><textcolor>FF9898A6</textcolor><label>$INFO[Window.Property(subheading)]</label><visible>!String.IsEmpty(Window.Property(subheading))</visible></control>
        <control type="image"><left>620</left><top>262</top><width>680</width><height>1</height><texture colordiffuse="26FFFFFF">white.png</texture></control>

        <!-- Close button (601) -->
        <control type="image"><left>1262</left><top>176</top><width>{csz}</width><height>{csz}</height><texture colordiffuse="24FFFFFF" border="20">pill.png</texture><visible>!Control.HasFocus(601)</visible></control>
        <control type="image"><left>1262</left><top>176</top><width>{csz}</width><height>{csz}</height><texture colordiffuse="FFE50914" border="20">pill.png</texture><visible>Control.HasFocus(601)</visible></control>
        <control type="button" id="601">
            <left>1262</left><top>176</top><width>{csz}</width><height>{csz}</height>
            <texturefocus colordiffuse="FFFFFFFF">close-thin.png</texturefocus>
            <texturenofocus colordiffuse="CCFFFFFF">close-thin.png</texturenofocus>
            <onleft>610</onleft><onright>601</onright><onup>601</onup><ondown>610</ondown>
        </control>

        <!-- Options list (610) -->
        <control type="list" id="610">
            <left>616</left><top>278</top><width>688</width><height>624</height>
            <orientation>vertical</orientation>
            <scrolltime tween="quadratic">150</scrolltime>
            <onleft>610</onleft><onright>601</onright><onup>601</onup><ondown>610</ondown>
            <itemlayout width="688" height="{rh}">
                <control type="image"><left>0</left><top>4</top><width>688</width><height>{ih}</height><texture colordiffuse="14FFFFFF" border="10">btn_rect.png</texture></control>
                <control type="label"><left>24</left><top>4</top><width>510</width><height>{ih}</height><font>font12</font><aligny>center</aligny><textcolor>FFE6E6EE</textcolor><label>$INFO[ListItem.Label]</label></control>
                <control type="label"><left>540</left><top>4</top><width>126</width><height>{ih}</height><font>font20_title</font><align>right</align><aligny>center</aligny><textcolor>FF8E8E9C</textcolor><label>$INFO[ListItem.Property(badge)]</label><visible>!String.IsEmpty(ListItem.Property(badge))</visible></control>
            </itemlayout>
            <focusedlayout width="688" height="{rh}">
                <control type="image"><left>0</left><top>4</top><width>688</width><height>{ih}</height><texture colordiffuse="FFFFFFFF" border="10">btn_rect.png</texture><visible>Control.HasFocus(610)</visible></control>
                <control type="image"><left>0</left><top>4</top><width>7</width><height>{ih}</height><texture colordiffuse="FFE50914" border="3">btn_rect.png</texture><visible>Control.HasFocus(610)</visible></control>
                <control type="image"><left>0</left><top>4</top><width>688</width><height>{ih}</height><texture colordiffuse="24FFFFFF" border="10">btn_rect.png</texture><visible>!Control.HasFocus(610)</visible></control>
                <control type="label"><left>24</left><top>4</top><width>510</width><height>{ih}</height><font>font25_title</font><aligny>center</aligny><textcolor>FF101010</textcolor><label>$INFO[ListItem.Label]</label><visible>Control.HasFocus(610)</visible></control>
                <control type="label"><left>24</left><top>4</top><width>510</width><height>{ih}</height><font>font25_title</font><aligny>center</aligny><textcolor>FFFFFFFF</textcolor><label>$INFO[ListItem.Label]</label><visible>!Control.HasFocus(610)</visible></control>
                <control type="label"><left>540</left><top>4</top><width>126</width><height>{ih}</height><font>font20_title</font><align>right</align><aligny>center</aligny><textcolor>FFE50914</textcolor><label>$INFO[ListItem.Property(badge)]</label><visible>Control.HasFocus(610) + !String.IsEmpty(ListItem.Property(badge))</visible></control>
                <control type="label"><left>540</left><top>4</top><width>126</width><height>{ih}</height><font>font20_title</font><align>right</align><aligny>center</aligny><textcolor>FF8E8E9C</textcolor><label>$INFO[ListItem.Property(badge)]</label><visible>!Control.HasFocus(610) + !String.IsEmpty(ListItem.Property(badge))</visible></control>
            </focusedlayout>
        </control>
    </controls>
</window>
'''.format(rh=row_h, ih=inner_h, csz=close_sz)


# ---------- search overlay ----------

def search_xml():
    RES = 540
    KEYS = 520
    RECENT = 530
    return '''<?xml version="1.0" encoding="UTF-8"?>
<!-- Generated by tools/make_skin.py; edit that file, not this one. -->
<window>
    <defaultcontrol always="true">{keys}</defaultcontrol>
    <animation effect="fade" start="0" end="100" time="180">WindowOpen</animation>
    <animation effect="fade" start="100" end="0" time="150">WindowClose</animation>
    <controls>
        <control type="image"><left>0</left><top>0</top><width>1920</width><height>1080</height><texture>bg.png</texture></control>

        <!-- Top search bar -->
        <control type="image"><left>70</left><top>36</top><width>1130</width><height>68</height><texture colordiffuse="24FFFFFF" border="23">pill.png</texture></control>
        <control type="image"><left>94</left><top>54</top><width>32</width><height>32</height><texture colordiffuse="FFD6D6DE">search-thin.png</texture></control>
        <control type="label">
            <left>142</left><top>36</top><width>1034</width><height>68</height>
            <font>font30_title</font><aligny>center</aligny><textcolor>FFFFFFFF</textcolor>
            <label>$INFO[Window.Property(query)][COLOR FFE50914]|[/COLOR]</label>
            <visible>!String.IsEmpty(Window.Property(query))</visible>
        </control>
        <control type="label">
            <left>142</left><top>36</top><width>1034</width><height>68</height>
            <font>font13</font><aligny>center</aligny><textcolor>FF8E8E9A</textcolor>
            <label>$INFO[Window.Property(placeholder)]</label>
            <visible>String.IsEmpty(Window.Property(query))</visible>
        </control>

        <!-- Voice Mode pill (501): red glow when listening -->
        <control type="image"><left>1220</left><top>36</top><width>260</width><height>68</height><texture colordiffuse="28FFFFFF" border="23">pill.png</texture><visible>!Control.HasFocus(501) + String.IsEmpty(Window.Property(voice_active))</visible></control>
        <control type="image"><left>1220</left><top>36</top><width>260</width><height>68</height><texture colordiffuse="FFE50914" border="23">pill.png</texture><visible>!Control.HasFocus(501) + !String.IsEmpty(Window.Property(voice_active))</visible></control>
        <control type="image"><left>1220</left><top>36</top><width>260</width><height>68</height><texture colordiffuse="FFFFFFFF" border="23">pill.png</texture><visible>Control.HasFocus(501)</visible></control>
        <control type="image"><left>1244</left><top>54</top><width>32</width><height>32</height><texture colordiffuse="FFFFFFFF">mic-thin.png</texture><visible>!Control.HasFocus(501)</visible></control>
        <control type="image"><left>1244</left><top>54</top><width>32</width><height>32</height><texture colordiffuse="FF101010">mic-thin.png</texture><visible>Control.HasFocus(501) + String.IsEmpty(Window.Property(voice_active))</visible></control>
        <control type="image"><left>1244</left><top>54</top><width>32</width><height>32</height><texture colordiffuse="FFE50914">mic-thin.png</texture><visible>Control.HasFocus(501) + !String.IsEmpty(Window.Property(voice_active))</visible></control>
        <control type="button" id="501">
            <left>1220</left><top>36</top><width>260</width><height>68</height>
            <texturefocus>-</texturefocus><texturenofocus>-</texturenofocus>
            <textoffsetx>64</textoffsetx>
            <label>$INFO[Window.Property(voice_label)]</label>
            <font>font25_title</font><align>left</align><aligny>center</aligny>
            <textcolor>FFFFFFFF</textcolor><focusedcolor>FF101010</focusedcolor>
            <onleft>501</onleft><onright>502</onright><onup>501</onup><ondown>510</ondown>
        </control>

        <!-- Search / Go button (502) -->
        <control type="image"><left>1500</left><top>36</top><width>200</width><height>68</height><texture colordiffuse="FFE50914" border="23">pill.png</texture><visible>!Control.HasFocus(502)</visible></control>
        <control type="image"><left>1500</left><top>36</top><width>200</width><height>68</height><texture colordiffuse="FFFFFFFF" border="23">pill.png</texture><visible>Control.HasFocus(502)</visible></control>
        <control type="button" id="502">
            <left>1500</left><top>36</top><width>200</width><height>68</height>
            <texturefocus>-</texturefocus><texturenofocus>-</texturenofocus>
            <label>Search</label>
            <font>font25_title</font><align>center</align><aligny>center</aligny>
            <textcolor>FFFFFFFF</textcolor><focusedcolor>FF101010</focusedcolor>
            <onleft>501</onleft><onright>503</onright><onup>502</onup><ondown>{res}</ondown>
        </control>

        <!-- Close pill (503) -->
        <control type="image"><left>1720</left><top>36</top><width>68</width><height>68</height><texture colordiffuse="28FFFFFF" border="23">pill.png</texture><visible>!Control.HasFocus(503)</visible></control>
        <control type="image"><left>1720</left><top>36</top><width>68</width><height>68</height><texture colordiffuse="FFFFFFFF" border="23">pill.png</texture><visible>Control.HasFocus(503)</visible></control>
        <control type="image"><left>1738</left><top>54</top><width>32</width><height>32</height><texture colordiffuse="FFD6D6DE">close-thin.png</texture><visible>!Control.HasFocus(503)</visible></control>
        <control type="image"><left>1738</left><top>54</top><width>32</width><height>32</height><texture colordiffuse="FF101010">close-thin.png</texture><visible>Control.HasFocus(503)</visible></control>
        <control type="button" id="503">
            <left>1720</left><top>36</top><width>68</width><height>68</height>
            <texturefocus>-</texturefocus><texturenofocus>-</texturenofocus>
            <onleft>502</onleft><onright>503</onright><onup>503</onup><ondown>{res}</ondown>
        </control>

        <!-- Quick action row (Space 510, Backspace 511, Clear 512) -->
        <control type="image"><left>70</left><top>136</top><width>252</width><height>58</height><texture colordiffuse="22FFFFFF" border="12">key_bg.png</texture><visible>!Control.HasFocus(510)</visible></control>
        <control type="image"><left>70</left><top>136</top><width>252</width><height>58</height><texture colordiffuse="FFFFFFFF" border="12">key_bg.png</texture><visible>Control.HasFocus(510)</visible></control>
        <control type="button" id="510">
            <left>70</left><top>136</top><width>252</width><height>58</height>
            <texturefocus>-</texturefocus><texturenofocus>-</texturenofocus>
            <label>Space</label><font>font20_title</font><align>center</align><aligny>center</aligny>
            <textcolor>FFE8E8F0</textcolor><focusedcolor>FF101010</focusedcolor>
            <onleft>510</onleft><onright>511</onright><onup>501</onup><ondown>{keys}</ondown>
        </control>

        <control type="image"><left>332</left><top>136</top><width>142</width><height>58</height><texture colordiffuse="22FFFFFF" border="12">key_bg.png</texture><visible>!Control.HasFocus(511)</visible></control>
        <control type="image"><left>332</left><top>136</top><width>142</width><height>58</height><texture colordiffuse="FFFFFFFF" border="12">key_bg.png</texture><visible>Control.HasFocus(511)</visible></control>
        <control type="image"><left>387</left><top>149</top><width>32</width><height>32</height><texture colordiffuse="FFE8E8F0">backspace-thin.png</texture><visible>!Control.HasFocus(511)</visible></control>
        <control type="image"><left>387</left><top>149</top><width>32</width><height>32</height><texture colordiffuse="FF101010">backspace-thin.png</texture><visible>Control.HasFocus(511)</visible></control>
        <control type="button" id="511">
            <left>332</left><top>136</top><width>142</width><height>58</height>
            <texturefocus>-</texturefocus><texturenofocus>-</texturenofocus>
            <onleft>510</onleft><onright>512</onright><onup>501</onup><ondown>{keys}</ondown>
        </control>

        <control type="image"><left>484</left><top>136</top><width>142</width><height>58</height><texture colordiffuse="22FFFFFF" border="12">key_bg.png</texture><visible>!Control.HasFocus(512)</visible></control>
        <control type="image"><left>484</left><top>136</top><width>142</width><height>58</height><texture colordiffuse="FFFFFFFF" border="12">key_bg.png</texture><visible>Control.HasFocus(512)</visible></control>
        <control type="button" id="512">
            <left>484</left><top>136</top><width>142</width><height>58</height>
            <texturefocus>-</texturefocus><texturenofocus>-</texturenofocus>
            <label>Clear</label><font>font20_title</font><align>center</align><aligny>center</aligny>
            <textcolor>FFE8E8F0</textcolor><focusedcolor>FF101010</focusedcolor>
            <onleft>511</onleft><onright>{res}</onright><onup>501</onup><ondown>{keys}</ondown>
        </control>

        <!-- Modern 6x6 compact keyboard grid (520) -->
        <control type="panel" id="{keys}">
            <left>70</left><top>210</top><width>564</width><height>444</height>
            <orientation>vertical</orientation>
            <onleft>{keys}</onleft><onright>{res}</onright><onup>510</onup><ondown>{recent}</ondown>
            <visible>String.IsEmpty(Window.Property(voice_active))</visible>
            <itemlayout width="94" height="74">
                <control type="image"><left>4</left><top>4</top><width>86</width><height>66</height><texture colordiffuse="1EFFFFFF" border="12">key_bg.png</texture></control>
                <control type="label"><left>4</left><top>4</top><width>86</width><height>66</height><font>font25_title</font><align>center</align><aligny>center</aligny><textcolor>FFF0F0F6</textcolor><label>$INFO[ListItem.Label]</label></control>
            </itemlayout>
            <focusedlayout width="94" height="74">
                <control type="image"><left>2</left><top>2</top><width>90</width><height>70</height><texture colordiffuse="FFFFFFFF" border="12">key_bg.png</texture><visible>Control.HasFocus({keys})</visible></control>
                <control type="image"><left>4</left><top>4</top><width>86</width><height>66</height><texture colordiffuse="1EFFFFFF" border="12">key_bg.png</texture><visible>!Control.HasFocus({keys})</visible></control>
                <control type="label"><left>4</left><top>4</top><width>86</width><height>66</height><font>font25_title</font><align>center</align><aligny>center</aligny><textcolor>FF101010</textcolor><label>$INFO[ListItem.Label]</label><visible>Control.HasFocus({keys})</visible></control>
                <control type="label"><left>4</left><top>4</top><width>86</width><height>66</height><font>font25_title</font><align>center</align><aligny>center</aligny><textcolor>FFF0F0F6</textcolor><label>$INFO[ListItem.Label]</label><visible>!Control.HasFocus({keys})</visible></control>
            </focusedlayout>
        </control>

        <!-- Voice Mode QR card -->
        <control type="group">
            <left>70</left><top>210</top><width>556</width><height>520</height>
            <visible>!String.IsEmpty(Window.Property(voice_active))</visible>
            <control type="image"><left>0</left><top>0</top><width>556</width><height>520</height><texture colordiffuse="FF181822" border="20">card_sheet.png</texture></control>
            <control type="image"><left>148</left><top>36</top><width>260</width><height>260</height><texture colordiffuse="FFFFFFFF" border="12">round.png</texture></control>
            <control type="image"><left>162</left><top>50</top><width>232</width><height>232</height><aspectratio>keep</aspectratio><texture>$INFO[Window.Property(voice_qr)]</texture></control>
            <control type="label"><left>24</left><top>314</top><width>508</width><height>40</height><font>font25_title</font><align>center</align><textcolor>FFFFFFFF</textcolor><label>Scan with your phone to speak</label></control>
            <control type="label"><left>24</left><top>360</top><width>508</width><height>36</height><font>font20_title</font><align>center</align><textcolor>FFE50914</textcolor><label>$INFO[Window.Property(voice_short_url)]</label></control>
            <control type="textbox"><left>32</left><top>408</top><width>492</width><height>92</height><font>font12</font><align>center</align><textcolor>FFB3B3BC</textcolor><label>$INFO[Window.Property(voice_status)]</label></control>
        </control>

        <!-- Recent searches strip (530) -->
        <control type="label"><left>74</left><top>682</top><width>550</width><height>32</height><font>font20_title</font><textcolor>FF8E8E9C</textcolor><label>Recent searches</label><visible>String.IsEmpty(Window.Property(voice_active)) + !String.IsEmpty(Window.Property(has_recent))</visible></control>
        <control type="list" id="{recent}">
            <left>70</left><top>720</top><width>556</width><height>280</height>
            <orientation>vertical</orientation>
            <onleft>{recent}</onleft><onright>{res}</onright><onup>{keys}</onup><ondown>{recent}</ondown>
            <visible>String.IsEmpty(Window.Property(voice_active)) + !String.IsEmpty(Window.Property(has_recent))</visible>
            <itemlayout width="556" height="52">
                <control type="image"><left>0</left><top>4</top><width>556</width><height>44</height><texture colordiffuse="18FFFFFF" border="10">btn_rect.png</texture></control>
                <control type="label"><left>20</left><top>4</top><width>516</width><height>44</height><font>font12</font><aligny>center</aligny><textcolor>FFD6D6DE</textcolor><label>$INFO[ListItem.Label]</label></control>
            </itemlayout>
            <focusedlayout width="556" height="52">
                <control type="image"><left>0</left><top>4</top><width>556</width><height>44</height><texture colordiffuse="FFFFFFFF" border="10">btn_rect.png</texture><visible>Control.HasFocus({recent})</visible></control>
                <control type="image"><left>0</left><top>4</top><width>556</width><height>44</height><texture colordiffuse="18FFFFFF" border="10">btn_rect.png</texture><visible>!Control.HasFocus({recent})</visible></control>
                <control type="label"><left>20</left><top>4</top><width>516</width><height>44</height><font>font25_title</font><aligny>center</aligny><textcolor>FF101010</textcolor><label>$INFO[ListItem.Label]</label><visible>Control.HasFocus({recent})</visible></control>
                <control type="label"><left>20</left><top>4</top><width>516</width><height>44</height><font>font12</font><aligny>center</aligny><textcolor>FFD6D6DE</textcolor><label>$INFO[ListItem.Label]</label><visible>!Control.HasFocus({recent})</visible></control>
            </focusedlayout>
        </control>

        <!-- Right pane: Instant live poster results (540) -->
        <control type="label">
            <left>684</left><top>136</top><width>1160</width><height>42</height>
            <font>font30_title</font><textcolor>FFF5F5F7</textcolor>
            <label>$INFO[Window.Property(results_heading)]</label>
        </control>
        <control type="label">
            <left>684</left><top>240</top><width>1100</width><height>80</height>
            <font>font13</font><textcolor>FF8E8E9C</textcolor>
            <label>$INFO[Window.Property(results_empty)]</label>
            <visible>!String.IsEmpty(Window.Property(results_empty))</visible>
        </control>
        <control type="panel" id="{res}">
            <left>674</left><top>190</top><width>1180</width><height>680</height>
            <orientation>vertical</orientation>
            <onleft>{keys}</onleft><onright>{res}</onright><onup>502</onup><ondown>{res}</ondown>
            <itemlayout width="232" height="340">
                <control type="group"><left>16</left><top>16</top>
{poster_item}
                </control>
            </itemlayout>
            <focusedlayout width="232" height="340">
                <control type="group"><left>16</left><top>16</top>
                    {zoom}
{poster_focus}
                </control>
            </focusedlayout>
        </control>

        <!-- Focused result details strip at bottom right -->
        <control type="textbox">
            <left>684</left><top>892</top><width>1160</width><height>124</height>
            <font>font12</font><textcolor>FFC2C2CC</textcolor>
            <label>[B][COLOR FFFFFFFF]$INFO[Container({res}).ListItem.Label][/COLOR][/B]   $INFO[Container({res}).ListItem.Property(hero_meta)][CR]$INFO[Container({res}).ListItem.Property(plot)]</label>
            <visible>Control.HasFocus({res})</visible>
        </control>
    </controls>
</window>
'''.format(
        keys=KEYS, recent=RECENT, res=RES, zoom=zoom(RES),
        poster_item=indent(poster_tile(RES, False), 20),
        poster_focus=indent(poster_tile(RES, True), 20),
    )


def _write(filename, content):
    os.makedirs(XML, exist_ok=True)
    with open(os.path.join(XML, filename), 'w', encoding='utf-8') as f:
        f.write(content)


def main():
    make_images()
    _write('script-stream-home.xml', home_xml())
    _write('script-stream-grid.xml', grid_xml())
    _write('script-stream-next.xml', next_xml())
    _write('script-stream-loading.xml', loading_xml())
    _write('script-stream-menu.xml', menu_xml())
    _write('script-stream-title.xml', title_xml())
    _write('script-stream-search.xml', search_xml())
    TOUCH['on'] = True
    try:
        _write('script-stream-home-touch.xml', home_xml())
        _write('script-stream-grid-touch.xml', grid_xml())
        _write('script-stream-menu-touch.xml', menu_xml())
        _write('script-stream-title-touch.xml', title_xml())
        _write('script-stream-search-touch.xml', search_xml())
    finally:
        TOUCH['on'] = False
    print('skin written')


if __name__ == '__main__':
    main()
