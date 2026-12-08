"""Chart picture for Telegram (Jack, Dec 8 9:19 AM CT: "Can you not put that line bar graph on Telegram?").

Pure Python PNG (no plotting library in the image): top = money since the scoreboard reset, trade by trade, against the
$0 line (green above, red below); bottom = today's hour-by-hour $ bars. Numbers go in the caption."""
import struct, zlib

BG = (255, 255, 255)
GRID = (225, 228, 232)
ZERO = (120, 120, 120)
GREEN = (22, 163, 74)
RED = (220, 38, 38)
GREEN_FILL = (220, 245, 228)
RED_FILL = (252, 226, 226)


# 5x7 bitmap font for the few labels we draw (money and hours)
FONT = {
    "0": ["01110", "10001", "10011", "10101", "11001", "10001", "01110"],
    "1": ["00100", "01100", "00100", "00100", "00100", "00100", "01110"],
    "2": ["01110", "10001", "00001", "00010", "00100", "01000", "11111"],
    "3": ["11110", "00001", "00001", "01110", "00001", "00001", "11110"],
    "4": ["00010", "00110", "01010", "10010", "11111", "00010", "00010"],
    "5": ["11111", "10000", "11110", "00001", "00001", "10001", "01110"],
    "6": ["00110", "01000", "10000", "11110", "10001", "10001", "01110"],
    "7": ["11111", "00001", "00010", "00100", "01000", "01000", "01000"],
    "8": ["01110", "10001", "10001", "01110", "10001", "10001", "01110"],
    "9": ["01110", "10001", "10001", "01111", "00001", "00010", "01100"],
    "$": ["00100", "01111", "10100", "01110", "00101", "11110", "00100"],
    "+": ["00000", "00100", "00100", "11111", "00100", "00100", "00000"],
    "-": ["00000", "00000", "00000", "11111", "00000", "00000", "00000"],
    ".": ["00000", "00000", "00000", "00000", "00000", "01100", "01100"],
    "A": ["01110", "10001", "10001", "11111", "10001", "10001", "10001"],
    "P": ["11110", "10001", "10001", "11110", "10000", "10000", "10000"],
    "M": ["10001", "11011", "10101", "10101", "10001", "10001", "10001"],
    " ": ["00000"] * 7,
}


class Canvas:
    def __init__(self, w, h, bg=BG):
        self.w, self.h = w, h
        self.px = [bytearray(bytes(bg) * w) for _ in range(h)]

    def dot(self, x, y, c):
        x, y = int(round(x)), int(round(y))
        if 0 <= x < self.w and 0 <= y < self.h:
            self.px[y][3 * x:3 * x + 3] = bytes(c)

    def rect(self, x0, y0, x1, y1, c):
        x0, x1 = sorted((int(round(x0)), int(round(x1))))
        y0, y1 = sorted((int(round(y0)), int(round(y1))))
        x0, x1 = max(0, x0), min(self.w - 1, x1)
        for y in range(max(0, y0), min(self.h - 1, y1) + 1):
            self.px[y][3 * x0:3 * (x1 + 1)] = bytes(c) * (x1 - x0 + 1)

    def hline(self, x0, x1, y, c, dash=0):
        for x in range(int(x0), int(x1) + 1):
            if not dash or (x // dash) % 2 == 0:
                self.dot(x, y, c)

    def line(self, x0, y0, x1, y1, c, width=3):
        n = int(max(abs(x1 - x0), abs(y1 - y0), 1))
        r = width // 2
        for i in range(n + 1):
            x, y = x0 + (x1 - x0) * i / n, y0 + (y1 - y0) * i / n
            for dx in range(-r, r + 1):
                for dy in range(-r, r + 1):
                    self.dot(x + dx, y + dy, c)

    def text(self, x, y, s, c, scale=2):
        """Draw s with its top-left at (x, y). Returns the width drawn."""
        for i, ch in enumerate(s):
            g = FONT.get(ch, FONT[" "])
            for r, row in enumerate(g):
                for k, bit in enumerate(row):
                    if bit == "1":
                        self.rect(x + (i * 6 + k) * scale, y + r * scale, x + (i * 6 + k) * scale + scale - 1,
                                  y + r * scale + scale - 1, c)
        return len(s) * 6 * scale

    @staticmethod
    def text_w(s, scale=2):
        return len(s) * 6 * scale

    def png(self):
        raw = b"".join(b"\x00" + bytes(row) for row in self.px)

        def chunk(tag, data):
            return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", self.w, self.h, 8, 2, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


def money(v):
    return ("+" if v >= 0 else "-") + "$" + f"{abs(v):.2f}"


def render(cum, hours, w=800, h=500, hour_labels=None):
    """cum: running $ since reset after each closed trade (oldest first). hours: [$ per hour] for today.
    Returns PNG bytes, or None when there is nothing to draw."""
    if not cum and not hours:
        return None
    cv = Canvas(w, h)
    pad = 20
    # ---- top panel: money line vs $0
    top0, top1 = pad + 40, int(h * 0.64)   # strip on top holds the money label
    pts = [0.0] + list(cum or [])
    lo, hi = min(min(pts), 0.0), max(max(pts), 0.0)
    if hi - lo < 1e-9:
        hi, lo = 1.0, -1.0
    span = hi - lo
    lo, hi = lo - span * 0.08, hi + span * 0.08

    def ty(v):
        return top1 - (v - lo) / (hi - lo) * (top1 - top0)
    for k in range(1, 4):
        cv.hline(pad, w - pad, top0 + (top1 - top0) * k / 4, GRID)
    zy = ty(0.0)
    step = (w - 2 * pad) / max(1, len(pts) - 1)
    xs = [pad + i * step for i in range(len(pts))]
    for x in range(int(xs[0]), int(xs[-1]) + 1):   # shade between the line and $0
        f = (x - xs[0]) / step if step else 0
        i = min(int(f), len(pts) - 2) if len(pts) > 1 else 0
        v = pts[i] + (pts[min(i + 1, len(pts) - 1)] - pts[i]) * (f - i) if len(pts) > 1 else pts[0]
        cv.rect(x, zy, x, ty(v), GREEN_FILL if v >= 0 else RED_FILL)
    cv.hline(pad, w - pad, zy, ZERO, dash=8)
    for i in range(1, len(pts)):
        a, b = pts[i - 1], pts[i]
        cv.line(xs[i - 1], ty(a), xs[i], ty(b), GREEN if (a + b) / 2 >= 0 else RED)
    last = pts[-1]
    col = GREEN if last >= 0 else RED
    cv.rect(xs[-1] - 5, ty(last) - 5, xs[-1] + 5, ty(last) + 5, col)
    zl = zy - 18 if zy - 18 > top0 else zy + 6
    cv.rect(pad, zl - 3, pad + 30, zl + 16, BG)
    cv.text(pad + 4, zl, "$0", ZERO)
    lab = money(last)
    cv.text(w - pad - cv.text_w(lab, 3), pad - 4, lab, col, scale=3)
    # ---- bottom panel: $ per hour today
    b0, b1 = top1 + 30, h - pad
    if hours:
        m = max(abs(v) for v in hours) or 1.0
        mid = (b0 + b1) / 2
        cv.hline(pad, w - pad, mid, ZERO, dash=8)
        bw = (w - 2 * pad) / max(len(hours), 8)
        for i, v in enumerate(hours):
            x0 = pad + i * bw + bw * 0.15
            cv.rect(x0, mid, x0 + bw * 0.7, mid - v / m * (b1 - b0) / 2, GREEN if v >= 0 else RED)
            if hour_labels and i < len(hour_labels):
                t = hour_labels[i]
                cv.text(x0 + bw * 0.35 - cv.text_w(t) / 2, (mid + 6) if v >= 0 else (mid - 20), t, ZERO)
    return cv.png()


def from_desk(desk):
    """PNG for the desk's trades since the scoreboard reset (top) and today's hours (bottom)."""
    from . import simple
    s = simple.build(desk)
    hours = [h["pnl_usd"] for h in s["hours"]]
    cum = s.get("cum_usd") or []
    labels = [h["label"].replace(" ", "") for h in s["hours"]]
    return render(cum, hours, hour_labels=labels)
