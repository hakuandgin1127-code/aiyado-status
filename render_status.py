#!/usr/bin/env python3
"""愛宿「無名」 dynamic status card renderer (pure Pillow).

Usage:
  python3 render_status.py "day=土曜&gold=8000&guest=イリス&drug=2&restraint=1&tool=2&outfits=卑猥な下着,メイド,バニー&mind=..." -o out.png
  python3 render_status.py --day 土曜 --gold 8000 ... -o out.png
  # or import: from render_status import render, render_query

Parameters (URL-query style, percent-encoding OK; short keys in parentheses):
  day (d)    曜日 (月曜 … 日曜; 月 … 日 also accepted)
  gold       所持金 (integer; shown with thousands separators)
  guest      在室 (heroine name, or なし)
  drug / restraint / tool   0-3
  outfits    comma-separated (半角/全角 , 、) or なし
  mind       内心 text (1-2 lines)
"""
import argparse
import io
import os
import re
import sys
import threading
import time
import unicodedata
from functools import lru_cache
from urllib.parse import parse_qsl

from PIL import Image, ImageDraw, ImageFilter, ImageFont

HERE = os.path.dirname(os.path.abspath(__file__))
PORTRAIT_DIR = os.path.join(HERE, "portraits")

W, H = 960, 356
SS = 3  # supersampling for vector shapes

def _find_font(bundled, system):
    p = os.path.join(HERE, "fonts", bundled)
    return (p if os.path.exists(p) else system, 0)


SANS_B = _find_font("NotoSansCJK-Bold.otf", "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc")
SERIF_B = _find_font("NotoSerifCJK-Bold.otf", "/usr/share/fonts/opentype/noto/NotoSerifCJK-Bold.ttc")

# palette
BG_TOP = (29, 21, 38)       # #1d1526
BG_BOT = (20, 16, 26)       # #14101a
PANEL = (36, 26, 46)
PANEL_EDGE = (78, 60, 70)
GOLD = (207, 168, 102)      # #cfa866
GOLD_HI = (240, 214, 156)
GOLD_DIM = (128, 104, 66)
CRIMSON = (158, 48, 76)     # #9e304c
CRIMSON_HI = (214, 78, 110)
TEXT = (243, 234, 220)
TEXT_DIM = (176, 162, 156)
MUTED = (120, 108, 118)

_font_cache = {}


def font(spec, size):
    key = (spec, size)
    if key not in _font_cache:
        _font_cache[key] = ImageFont.truetype(spec[0], size, index=spec[1])
    return _font_cache[key]


def tw(draw, text, f):
    return draw.textlength(text, font=f)


# ---------------------------------------------------------------- shapes
class Shapes:
    """Draws anti-aliased vector shapes via supersampling."""

    def __init__(self, base):
        self.base = base

    def _layer(self, bbox, fn):
        x0, y0, x1, y1 = [int(v) for v in bbox]
        w, h = max(1, x1 - x0), max(1, y1 - y0)
        lay = Image.new("RGBA", (w * SS, h * SS), (0, 0, 0, 0))
        d = ImageDraw.Draw(lay)
        fn(d, lambda x, y: ((x - x0) * SS, (y - y0) * SS))
        lay = lay.resize((w, h), Image.LANCZOS)
        self.base.alpha_composite(lay, (x0, y0))

    def diamond(self, cx, cy, r, fill=None, outline=None, width=2):
        pad = r + width + 2
        def fn(d, t):
            pts = [t(cx, cy - r), t(cx + r, cy), t(cx, cy + r), t(cx - r, cy)]
            d.polygon(pts, fill=fill, outline=outline, width=int(width * SS) if outline else 0)
        self._layer((cx - pad, cy - pad, cx + pad, cy + pad), fn)

    def star(self, cx, cy, r, fill, points=5, inner=0.45):
        import math
        pad = r + 3
        def fn(d, t):
            pts = []
            for i in range(points * 2):
                rr = r if i % 2 == 0 else r * inner
                a = -math.pi / 2 + i * math.pi / points
                pts.append(t(cx + rr * math.cos(a), cy + rr * math.sin(a)))
            d.polygon(pts, fill=fill)
        self._layer((cx - pad, cy - pad, cx + pad, cy + pad), fn)

    def coin(self, cx, cy, r, fill=GOLD, edge=GOLD_HI):
        pad = r + 3
        def fn(d, t):
            x0, y0 = t(cx - r, cy - r); x1, y1 = t(cx + r, cy + r)
            d.ellipse([x0, y0, x1, y1], fill=fill, outline=edge, width=int(1.5 * SS))
            # square hole (coin motif)
            q = r * 0.34
            a0, b0 = t(cx - q, cy - q); a1, b1 = t(cx + q, cy + q)
            d.rectangle([a0, b0, a1, b1], fill=(40, 28, 30), outline=edge, width=int(1 * SS))
        self._layer((cx - pad, cy - pad, cx + pad, cy + pad), fn)

    def rrect(self, box, radius, fill=None, outline=None, width=1):
        x0, y0, x1, y1 = box
        pad = width + 2
        def fn(d, t):
            a = t(x0, y0); b = t(x1, y1)
            d.rounded_rectangle([a, b], radius=radius * SS, fill=fill, outline=outline,
                                width=max(1, int(round(width * SS))))
        self._layer((x0 - pad, y0 - pad, x1 + pad, y1 + pad), fn)

    def glow(self, cx, cy, r, color, alpha=110):
        pad = int(r * 2.2)
        box = (int(cx - pad), int(cy - pad), int(cx + pad), int(cy + pad))
        lay = Image.new("RGBA", (box[2] - box[0], box[3] - box[1]), (0, 0, 0, 0))
        d = ImageDraw.Draw(lay)
        d.ellipse([pad - r, pad - r, pad + r, pad + r], fill=color + (alpha,))
        lay = lay.filter(ImageFilter.GaussianBlur(r * 0.7))
        self.base.alpha_composite(lay, (box[0], box[1]))


def vtext(draw, xy, text, f, fill, anchor="lm"):
    draw.text(xy, text, font=f, fill=fill, anchor=anchor)


# ---------------------------------------------------------------- parsing
DEFAULTS = dict(day="月曜", gold="3000", guest="なし", drug="0", restraint="0",
                tool="0", outfits="なし", mind="なし")

# short keys (used by the chat prompt to save characters) + full keys
KEY_ALIASES = {
    "d": "day", "day": "day",
    "g": "gold", "gold": "gold",
    "c": "guest", "guest": "guest",
    "p": "drug", "drug": "drug",
    "r": "restraint", "restraint": "restraint",
    "t": "tool", "tool": "tool",
    "o": "outfits", "outfits": "outfits", "outfit": "outfits",
    "m": "mind", "mind": "mind",
}


def parse_query(q):
    """Parse a URL query (or a full URL). Short and full keys both work; if the
    same field appears twice, the last occurrence wins."""
    q = (q or "").strip()
    if "?" in q:
        q = q.split("?", 1)[1]
    if q.startswith("?"):
        q = q[1:]
    # tolerate the HTML-escaped ampersand some chat renderers produce
    q = q.replace("&amp;", "&").replace("&#38;", "&")
    out = dict(DEFAULTS)
    for k, v in parse_qsl(q, keep_blank_values=True):
        canon = KEY_ALIASES.get(k.strip().lower())
        if canon:
            out[canon] = v
    return out


def _clean(v):
    return unicodedata.normalize("NFKC", str(v if v is not None else "")).strip()


_DAY_RE = re.compile(r"([月火水木金土日])")


def norm_day(v):
    s = _clean(v).replace(" ", "")
    if not s:
        return DEFAULTS["day"]
    m = _DAY_RE.search(s)
    # 月 / 月曜 / 月曜日 / (月) -> 月曜 ; unknown text is kept as-is
    if m and len(s) <= 6:
        return m.group(1) + "曜"
    return s


def norm_gold(v):
    """Display string for 所持金: '8,000' for any of 8000 / 8,000 / 8000G / 8,000 G."""
    s = _clean(v)
    digits = re.sub(r"[^0-9\-]", "", s.replace("−", "-"))
    if digits and re.search(r"\d", digits):
        try:
            return f"{int(digits):,}"
        except ValueError:
            pass
    s = re.sub(r"\s*[Gg]\s*$", "", s).strip()
    return s or "0"


def level(v):
    """0-3 meter value. Accepts '2', 'Lv2', 'LV 2', '2/3', '★2', full-width digits."""
    s = _clean(v)
    m = re.search(r"-?\d+", s)
    if not m:
        return 0
    try:
        return max(0, min(3, int(m.group())))
    except ValueError:
        return 0


_NONE = {"", "なし", "無し", "-", "ー", "none", "null", "無"}


def split_outfits(s):
    s = _clean(s).replace("\n", " ").replace("\r", " ")
    if s.lower() in _NONE:
        return []
    for sep in ("、", "，", "|", "・", "/", "･", ";", "；"):
        s = s.replace(sep, ",")
    out = []
    for x in s.split(","):
        x = x.strip()
        if x and x.lower() not in _NONE and x not in out:
            out.append(x)
    return out


def norm_guest(v):
    s = _clean(v).replace(" ", "")
    if s.lower() in _NONE:
        return "なし"
    s = s.strip("「」『』【】[]()（）")
    for name in PORTRAITS:
        if s.startswith(name):
            return name
    return s or "なし"


def norm_mind(v):
    s = str(v if v is not None else "")
    s = re.sub(r"[\r\n\t\u3000]+", " ", s)
    s = re.sub(r" {2,}", " ", s).strip()
    if s in ("", "なし", "無し"):
        return "なし"
    return s


def normalize(params):
    """Map any accepted params (short/full keys) to the canonical display values."""
    p = dict(DEFAULTS)
    for k, v in (params or {}).items():
        canon = KEY_ALIASES.get(str(k).strip().lower())
        if canon and v is not None:
            p[canon] = v
    return dict(
        day=norm_day(p["day"]),
        gold=norm_gold(p["gold"]),
        guest=norm_guest(p["guest"]),
        drug=str(level(p["drug"])),
        restraint=str(level(p["restraint"])),
        tool=str(level(p["tool"])),
        outfits=",".join(split_outfits(p["outfits"])) or "なし",
        mind=norm_mind(p["mind"]),
    )


# ---------------------------------------------------------------- portraits
PORTRAITS = {"リナ": "rina_face.png", "オリビア": "olivia_face.png", "ミオ": "mio_face.png",
             "シズ": "shizu_face.png", "ケイシー": "casey_face.png", "イリス": "iris_face.png"}

_portrait_cache = {}
_portrait_lock = threading.Lock()


def load_portrait(guest, size):
    """Return the resized portrait (cached in memory), or None for unknown guests."""
    fn = PORTRAITS.get(guest)
    if not fn:
        return None
    key = (guest, size)
    im = _portrait_cache.get(key)
    if im is None:
        p = os.path.join(PORTRAIT_DIR, fn)
        if not os.path.exists(p):
            return None
        with _portrait_lock:
            im = _portrait_cache.get(key)
            if im is None:
                with Image.open(p) as src_:
                    im = src_.convert("RGB").resize((size, size), Image.LANCZOS)
                _portrait_cache[key] = im
    return im


def monogram(guest, size):
    """Gold-framed crest fallback: first character of the guest, or the 無 crest."""
    label = guest if guest and guest != "なし" and guest not in PORTRAITS else "なし"
    key = ("__mono__", label, size)
    if key in _portrait_cache:
        return _portrait_cache[key]
    lay = Image.new("RGBA", (size, size), (30, 20, 36, 255))
    sh = Shapes(lay)
    sh.glow(size / 2, size / 2, size * 0.36, CRIMSON, 70)
    d = ImageDraw.Draw(lay)
    ch = guest[0] if guest and guest != "なし" else "無"
    f = font(SERIF_B, int(size * 0.5))
    d.text((size / 2, size / 2 + 2), ch, font=f, fill=GOLD_HI, anchor="mm")
    out = lay.convert("RGB")
    _portrait_cache[key] = out
    return out


_bg_cache = None
_bg_lock = threading.Lock()


def _background():
    """Static background (gradient, glows, double gold frame, corner diamonds), cached."""
    global _bg_cache
    if _bg_cache is not None:
        return _bg_cache
    with _bg_lock:
        if _bg_cache is not None:
            return _bg_cache
        img = Image.new("RGBA", (W, H))
        gd = ImageDraw.Draw(img)
        for y in range(H):
            t = y / (H - 1)
            c = tuple(int(BG_TOP[i] * (1 - t) + BG_BOT[i] * t) for i in range(3))
            gd.line([(0, y), (W, y)], fill=c + (255,))
        sh = Shapes(img)
        sh.glow(110, 170, 120, CRIMSON, 45)
        sh.glow(860, 40, 140, GOLD, 22)
        sh.rrect((6, 6, W - 7, H - 7), 16, outline=GOLD + (255,), width=2)
        sh.rrect((12, 12, W - 13, H - 13), 12, outline=GOLD_DIM + (255,), width=1)
        for cx, cy in ((20, 20), (W - 21, 20), (20, H - 21), (W - 21, H - 21)):
            sh.diamond(cx, cy, 5, fill=GOLD + (255,))
        _bg_cache = img
        return img


# ---------------------------------------------------------------- renderer
def render(params, out_path=None):
    p = normalize(params)
    day = p["day"]
    guest = p["guest"]
    gold_s = p["gold"]
    lv = {k: int(p[k]) for k in ("drug", "restraint", "tool")}
    outfits = split_outfits(p["outfits"])
    mind = p["mind"]

    img = _background().copy()
    sh = Shapes(img)

    d = ImageDraw.Draw(img)

    # ---------------- header strip
    hy = 44
    # day pill
    f_day = font(SANS_B, 30)
    dw = tw(d, day, f_day)
    pill_w = dw + 44
    sh.rrect((30, 24, 30 + pill_w, 64), 20, fill=(52, 30, 44, 255), outline=GOLD + (255,), width=2)
    sh.diamond(30 + 17, hy, 5, fill=CRIMSON_HI + (255,))
    d = ImageDraw.Draw(img)
    vtext(d, (30 + 30, hy + 1), day, f_day, GOLD_HI)

    # guest
    gx = 30 + pill_w + 26
    f_lbl = font(SANS_B, 24)
    f_guest = font(SERIF_B, 32)
    vtext(d, (gx, hy + 2), "在室", f_lbl, TEXT_DIM)
    gx += tw(d, "在室", f_lbl) + 4
    vtext(d, (gx, hy + 2), "：", f_lbl, TEXT_DIM)
    gx += tw(d, "：", f_lbl) + 2
    vtext(d, (gx, hy + 1), guest, f_guest, TEXT if guest != "なし" else TEXT_DIM)

    # gold: separate boxed cell (player / inn money, not the guest's)
    f_gold = font(SANS_B, 32)
    f_g = font(SANS_B, 24)
    f_gl = font(SANS_B, 24)
    lbl = "所持金"
    lbl_w = tw(d, lbl, f_gl)
    num_w = tw(d, gold_s, f_gold)
    g_w = tw(d, "G", f_g)
    pad_l, pad_r = 18, 18
    box_w = pad_l + lbl_w + 14 + 26 + 10 + num_w + 6 + g_w + pad_r
    gb1 = W - 30
    gb0 = gb1 - box_w
    sh.rrect((gb0, 20, gb1, 68), 12, fill=(48, 36, 26, 255), outline=GOLD + (255,), width=2)
    sh.rrect((gb0 + 4, 24, gb1 - 4, 64), 9, outline=GOLD_DIM + (200,), width=1)
    d = ImageDraw.Draw(img)
    x = gb0 + pad_l
    vtext(d, (x, hy + 2), lbl, f_gl, GOLD)
    x += lbl_w + 14
    sh.coin(x + 13, hy, 13)
    x += 26 + 10
    d = ImageDraw.Draw(img)
    vtext(d, (x, hy + 1), gold_s, f_gold, GOLD_HI)
    x += num_w + 6
    vtext(d, (x, hy + 3), "G", f_g, GOLD)

    # divider under header
    d.line([(28, 78), (W - 28, 78)], fill=GOLD_DIM + (200,), width=1)
    sh.diamond(W / 2, 78, 4, fill=GOLD + (255,))

    # ---------------- left: portrait
    PS = 130
    px, py = 32, 106
    pic = load_portrait(guest, PS) or monogram(guest, PS)
    mask = Image.new("L", (PS * SS, PS * SS), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, PS * SS - 1, PS * SS - 1], radius=10 * SS, fill=255)
    mask = mask.resize((PS, PS), Image.LANCZOS)
    img.paste(pic, (px, py), mask)
    sh.rrect((px - 3, py - 3, px + PS + 2, py + PS + 2), 12, outline=GOLD + (255,), width=2)
    sh.rrect((px - 7, py - 7, px + PS + 6, py + PS + 6), 15, outline=GOLD_DIM + (255,), width=1)

    # ---------------- right: meters row
    rx0 = px + PS + 30
    rx1 = W - 32
    my0, my1 = 92, 150
    sh.rrect((rx0, my0, rx1, my1), 10, fill=PANEL + (230,), outline=PANEL_EDGE + (255,), width=1)
    d = ImageDraw.Draw(img)
    meters = [("薬", lv["drug"]), ("拘束", lv["restraint"]), ("道具", lv["tool"])]
    seg = (rx1 - rx0) / 3
    f_m = font(SANS_B, 26)
    f_n = font(SANS_B, 24)
    for i, (label, val) in enumerate(meters):
        sx = rx0 + seg * i
        cy = (my0 + my1) / 2
        if i:
            d.line([(sx, my0 + 12), (sx, my1 - 12)], fill=PANEL_EDGE + (255,), width=1)
        lx = sx + 18
        vtext(d, (lx, cy + 1), label, f_m, TEXT if val else TEXT_DIM)
        # pips start after the widest label (2 chars) so columns line up
        pstart = lx + 26 * 2 + 16
        for k in range(3):
            cx = pstart + k * 30
            if k < val:
                sh.glow(cx, cy, 11, CRIMSON_HI, 120)
                sh.diamond(cx, cy, 10, fill=CRIMSON_HI + (255,), outline=GOLD_HI + (255,), width=2)
            else:
                sh.diamond(cx, cy, 9, fill=(26, 20, 32, 255), outline=GOLD_DIM + (255,), width=2)
        d = ImageDraw.Draw(img)
        nx = sx + seg - 16
        vtext(d, (nx, cy + 1), f"{val}/3", f_n, GOLD_HI if val else MUTED, anchor="rm")

    # ---------------- right: owned outfits (所持衣装)
    oy0, oy1 = 160, 248
    sh.rrect((rx0, oy0, rx1, oy1), 10, fill=PANEL + (230,), outline=PANEL_EDGE + (255,), width=1)
    d = ImageDraw.Draw(img)
    cy = (oy0 + oy1) / 2
    lab_col = TEXT if outfits else TEXT_DIM

    def layout(items, size, pad_x, gap, maxw):
        f = font(SANS_B, size)
        ws = [(it, tw(d, it, f) + pad_x * 2) for it in items]
        total = sum(w for _, w in ws) + gap * (len(ws) - 1)
        if total <= maxw:
            return [ws]
        # balanced two-row split: minimise the wider row
        best = None
        for k in range(1, len(ws)):
            a_ = sum(w for _, w in ws[:k]) + gap * (k - 1)
            b_ = sum(w for _, w in ws[k:]) + gap * (len(ws) - k - 1)
            if best is None or max(a_, b_) < best[0]:
                best = (max(a_, b_), k)
        if best[0] <= maxw:
            return [ws[:best[1]], ws[best[1]:]]
        # fallback: greedy, capped at 2 rows
        rows, cur, cw = [], [], 0
        for it, w in ws:
            if cur and cw + gap + w > maxw:
                rows.append(cur); cur, cw = [], 0
            cur.append((it, w)); cw += (gap if len(cur) > 1 else 0) + w
        if cur:
            rows.append(cur)
        return rows

    items = outfits or ["なし"]
    bmax = rx1 - 16
    lab_size = 26
    f_lab = font(SANS_B, lab_size)
    # candidate A: label "所持衣装" on one horizontal line at the left
    bxA = rx0 + 18 + tw(d, "所持衣装", f_lab) + 18
    # candidate B: label stacked as two lines ("所持" / "衣装"), narrower
    bxB = rx0 + 18 + tw(d, "所持", f_lab) + 18
    chosen = None
    # prefer one row with the horizontal label, largest font first
    for size, pad_x, gap in ((24, 14, 10), (23, 12, 9), (22, 11, 8)):
        rows = layout(items, size, pad_x, gap, bmax - bxA)
        if len(rows) == 1:
            chosen = ("A", size, pad_x, gap, rows); break
    # otherwise two rows: try horizontal label first, then stacked label
    if chosen is None:
        for mode, bx in (("A", bxA), ("B", bxB)):
            for size, pad_x, gap in ((24, 13, 10), (23, 12, 9), (22, 11, 8), (21, 10, 7), (20, 9, 6)):
                rows = layout(items, size, pad_x, gap, bmax - bx)
                if len(rows) <= 2:
                    chosen = (mode, size, pad_x, gap, rows); break
            if chosen:
                break
    if chosen is None:
        chosen = ("B", 20, 9, 6, layout(items, 20, 9, 6, bmax - bxB)[:2])
    mode, size, pad_x, gap, rows = chosen
    bx = bxA if mode == "A" else bxB

    if mode == "A":
        vtext(d, (rx0 + 18, cy + 1), "所持衣装", f_lab, lab_col)
    else:
        vtext(d, (rx0 + 18, cy - 15), "所持", f_lab, lab_col)
        vtext(d, (rx0 + 18, cy + 16), "衣装", f_lab, lab_col)
    # thin divider between label and pills
    d.line([(bx - 9, oy0 + 14), (bx - 9, oy1 - 14)], fill=PANEL_EDGE + (255,), width=1)

    f_o = font(SANS_B, size)
    bh = size + 14 if len(rows) == 1 else size + 12
    rgap = 10
    total_h = len(rows) * bh + (len(rows) - 1) * rgap
    y = cy - total_h / 2
    for row in rows:
        x = bx
        for it, w in row:
            if outfits:
                sh.rrect((x, y, x + w, y + bh), bh / 2, fill=(74, 30, 46, 255), outline=GOLD + (255,), width=1.5)
            else:
                sh.rrect((x, y, x + w, y + bh), bh / 2, fill=(30, 24, 36, 255), outline=GOLD_DIM + (255,), width=1.5)
            x += w + gap
        y += bh + rgap
    d = ImageDraw.Draw(img)
    y = cy - total_h / 2
    for row in rows:
        x = bx
        for it, w in row:
            vtext(d, (x + w / 2, y + bh / 2 + 1), it, f_o, TEXT if outfits else TEXT_DIM, anchor="mm")
            x += w + gap
        y += bh + rgap

    # ---------------- bottom: mind strip
    ny0, ny1 = 260, 338
    sh.rrect((32, ny0, W - 32, ny1), 10, fill=(26, 18, 32, 235), outline=GOLD_DIM + (255,), width=1)
    # crimson accent bar on the left
    sh.rrect((32, ny0, 38, ny1), 3, fill=CRIMSON + (255,))
    ncy = (ny0 + ny1) / 2
    sh.star(62, ncy, 13, GOLD_HI + (255,))
    d = ImageDraw.Draw(img)
    f_nl = font(SANS_B, 24)
    vtext(d, (82, ncy + 1), "内心", f_nl, GOLD)
    tx0 = 82 + tw(d, "内心", f_nl) + 18
    d.line([(tx0 - 9, ny0 + 14), (tx0 - 9, ny1 - 14)], fill=GOLD_DIM + (220,), width=1)
    tx1 = W - 32 - 18
    avail = tx1 - tx0

    NO_START = set("、。，．！？!?…っー」』）)]・")

    def wrap(text, f, width):
        lines, cur = [], ""
        for ch in text:
            if ch == "\n":
                lines.append(cur); cur = ""; continue
            if tw(d, cur + ch, f) <= width or (ch in NO_START and cur):
                cur += ch
            else:
                lines.append(cur); cur = ch
        lines.append(cur)
        return lines

    for size in (26, 24, 22, 20):
        f_mind = font(SANS_B, size)
        lines = wrap(mind, f_mind, avail)
        if len(lines) <= 2:
            break
    lines = lines[:2]
    lh = size + 8
    y = ncy - lh * len(lines) / 2
    for ln in lines:
        vtext(d, (tx0, y + lh / 2 + 1), ln, f_mind, TEXT if mind != "なし" else TEXT_DIM)
        y += lh

    out = img.convert("RGB")
    if out_path:
        out.save(out_path, "PNG", compress_level=6)
    return out


def render_query(q, out_path=None):
    return render(parse_query(q), out_path)


_render_lock = threading.Lock()


@lru_cache(maxsize=256)
def _render_png_cached(day, gold, guest, drug, restraint, tool, outfits, mind):
    buf = io.BytesIO()
    with _render_lock:  # one Pillow render at a time (shared cached fonts/portraits)
        img = render(dict(day=day, gold=gold, guest=guest, drug=drug, restraint=restraint,
                          tool=tool, outfits=outfits, mind=mind))
        img.save(buf, "PNG", compress_level=6)
    return buf.getvalue()


def render_png_bytes(query_or_params):
    """PNG bytes for a query string / URL / params dict. Repeated states come from the LRU cache."""
    params = parse_query(query_or_params) if isinstance(query_or_params, str) else (query_or_params or {})
    p = normalize(params)
    return _render_png_cached(p["day"], p["gold"], p["guest"], p["drug"], p["restraint"],
                              p["tool"], p["outfits"], p["mind"])


def preload():
    """Warm fonts, portraits and background (called at server start)."""
    _background()
    for name in PORTRAITS:
        load_portrait(name, 130)
    render_png_bytes("")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("query", nargs="?", help="URL query string, e.g. 'day=土曜&gold=8000&...'")
    for k in DEFAULTS:
        ap.add_argument(f"--{k}")
    ap.add_argument("-o", "--out", default="status.png")
    a = ap.parse_args()
    params = parse_query(a.query) if a.query else dict(DEFAULTS)
    for k in DEFAULTS:
        v = getattr(a, k)
        if v is not None:
            params[k] = v
    t = time.perf_counter()
    render(params, a.out)
    print(f"{a.out}  {(time.perf_counter() - t) * 1000:.1f} ms")


if __name__ == "__main__":
    main()
