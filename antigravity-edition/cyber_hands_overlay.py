"""Cyber Hands Overlay for Antigravity (v4).

Features:
- Per-pixel alpha click-through Win32 overlay attached to Antigravity.exe.
- Works automatically across ALL Antigravity chats (polls active conversations
  via ConversationService + newest transcript.jsonl) and resets timer & char
  counter on every new assistant response.
- Smart Z-order visibility for multi-monitor setups.
- Interactive cursor tracking + fast-swipe flinch ('HEY!').
- 8 unique idle animations with strict 5-step anti-repeat cooldown.
- 6 distinct roaming UI animations aligned precisely to Antigravity UI controls.
- Frame-accurate finger-drumming sync & upgraded 3D-spin Coin Flip with palm catch.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import math
import os
import random
import re
import sys
import threading
import time
import urllib.request
from collections import deque
from pathlib import Path

import psutil
import win32con
import win32gui
import win32process
from PIL import Image, ImageChops, ImageDraw, ImageFont

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"
BRAIN_ROOT = Path.home() / ".gemini" / "antigravity" / "brain"

DEFAULT_CONFIG = {
    "width": 290,
    "height": 156,
    "margin_right": 152,
    "margin_bottom": 26,
    "fps": 45,
    "opacity": 0.96,
    "hide_when_unfocused": False,
    "always_visible_in_idle": True,
    "idle_opacity": 0.68,
}


def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    try:
        if CONFIG_PATH.exists():
            cfg.update(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
    except Exception:
        pass
    return cfg


# ---------------------------------------------------------------------------
# Activity Tracker (All Chats via ConversationService + transcript fallback)
# ---------------------------------------------------------------------------


class ActivityState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.running = False
        self.run_epoch = 0
        self.active_conv_id: str | None = None
        self.chars_typed = 0
        self.typing_elapsed = 0.0
        self.recent_words: list[str] = []
        self.burst_until = 0.0
        self._run_start: float | None = None

    def set_running(self, is_running: bool, conv_id: str | None = None) -> None:
        now = time.monotonic()
        with self.lock:
            # New message started OR switched to a different running conversation -> reset counters!
            if is_running and (not self.running or (conv_id and conv_id != self.active_conv_id)):
                self.run_epoch += 1
                self._run_start = now
                self.typing_elapsed = 0.0
                self.chars_typed = 0
                self.recent_words.clear()
                self.active_conv_id = conv_id
            elif not is_running and self.running:
                if self._run_start is not None:
                    self.typing_elapsed = now - self._run_start
                self._run_start = None
            self.running = is_running
            if is_running and self._run_start is not None:
                self.typing_elapsed = now - self._run_start

    def add_words(self, words: list[str], char_delta: int) -> None:
        now = time.monotonic()
        with self.lock:
            if char_delta > 0:
                if not self.running and now >= self.burst_until:
                    # Fallback burst start when LS API is unavailable
                    self.run_epoch += 1
                    self.chars_typed = 0
                    self.typing_elapsed = 0.0
                    self.recent_words.clear()
                self.chars_typed += char_delta
                self.burst_until = max(self.burst_until, now + 1.5)
            if words:
                self.recent_words = (self.recent_words + words)[-10:]

    def snapshot(self) -> tuple[bool, float, int, list[str], int]:
        now = time.monotonic()
        with self.lock:
            active = self.running or (now < self.burst_until)
            elapsed = (
                (now - self._run_start)
                if (self.running and self._run_start is not None)
                else self.typing_elapsed
            )
            return active, elapsed, self.chars_typed, list(self.recent_words), self.run_epoch


class ActivityWatcher(threading.Thread):
    def __init__(self, state: ActivityState, stop_event: threading.Event) -> None:
        super().__init__(daemon=True)
        self.state = state
        self.stop_event = stop_event
        self.ls_addr = os.environ.get("ANTIGRAVITY_LS_ADDRESS", "").strip()
        self.csrf = os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "").strip()
        self._last_size_map: dict[Path, int] = {}

    def _poll_ls_api(self) -> tuple[bool, bool, str | None]:
        if not self.ls_addr:
            return False, False, None
        url = f"http://{self.ls_addr}/product.v1.ConversationService/ListConversations"
        req = urllib.request.Request(
            url,
            data=b'{"pageSize": 15}',
            headers={
                "Content-Type": "application/json",
                "Connect-Protocol-Version": "1",
                "x-antigravity-csrf-token": self.csrf,
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=1.2) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="ignore"))
            for c in data.get("conversations", []):
                if c.get("state", {}).get("runState", "") == "RUN_STATE_RUNNING":
                    return True, True, c.get("id")
            return True, False, None
        except Exception:
            return False, False, None

    def _poll_transcripts(self) -> None:
        try:
            if not BRAIN_ROOT.exists():
                return
            newest_path: Path | None = None
            newest_mtime = 0.0
            for d in BRAIN_ROOT.iterdir():
                if not d.is_dir():
                    continue
                tpath = d / ".system_generated" / "logs" / "transcript.jsonl"
                try:
                    st = tpath.stat()
                except OSError:
                    continue
                if st.st_mtime > newest_mtime:
                    newest_mtime = st.st_mtime
                    newest_path = tpath
            if newest_path is None:
                return
            size = newest_path.stat().st_size
            prev = self._last_size_map.get(newest_path)
            self._last_size_map[newest_path] = size
            if prev is None:
                return
            if size > prev:
                delta = size - prev
                read_len = min(delta, 4096)
                with newest_path.open("rb") as f:
                    f.seek(max(0, size - read_len))
                    chunk = f.read(read_len).decode("utf-8", errors="ignore")
                words = re.findall(r"[A-Za-zА-Яа-яЁё0-9_]{3,14}", chunk)
                clean_words = [
                    w.upper()
                    for w in words
                    if w.lower()
                    not in {
                        "text",
                        "role",
                        "model",
                        "user",
                        "type",
                        "content",
                        "timestamp",
                        "true",
                        "false",
                    }
                ]
                self.state.add_words(clean_words[-6:], min(delta, 1800))
        except Exception:
            pass

    def run(self) -> None:
        tick = 0
        while not self.stop_event.is_set():
            api_ok, is_running, conv_id = self._poll_ls_api()
            if api_ok:
                self.state.set_running(is_running, conv_id)
            if tick % 2 == 0:
                self._poll_transcripts()
            tick += 1
            self.stop_event.wait(0.25)


# ---------------------------------------------------------------------------
# Constants & Visual Helpers
# ---------------------------------------------------------------------------

KEY_PALETTE = [
    (255, 77, 109),   # neon pink-red
    (56, 189, 248),   # cyan
    (167, 139, 250),  # violet
    (52, 211, 153),   # mint
    (251, 191, 36),   # amber
    (244, 114, 182),  # rose
    (94, 234, 212),   # teal
]

KEY_LABELS = [
    ["~", "1", "2", "3", "4", "5", "6", "7", "8", "9", "0", "-", "=", "<"],
    [">", "Q", "W", "E", "R", "T", "Y", "U", "I", "O", "P", "[", "]", "\\"],
    ["#", "A", "S", "D", "F", "G", "H", "J", "K", "L", ";", "'", "*", "@"],
    ["^", "Z", "X", "C", "V", "B", "N", "M", ",", ".", "/", "?", "+", "!"],
    ["C", "F", "A", "_", "_", "_", "_", "_", "_", "_", "A", "M", "C", "E"],
]

FAKE_TOKENS = [
    "SYNAPSE", "STREAM", "TOKEN", "MATRIX", "BUFFER", "NEURAL",
    "VECTOR", "KERNEL", "ENCODE", "DECODE", "SIGNAL", "LINKED",
    "DIRECT", "PACKET", "RENDER", "CIPHER", "OUTPUT", "SYSTEM",
]

# 9 organic top-down idle animations — strict 5-step anti-repeat cooldown
IDLE_ACTIONS = [
    ("ROAM_UI", 6.2),
    ("PEN_SPIN", 4.6),
    ("PIANO_SCALE", 4.4),
    ("DRUMMING", 4.8),
    ("ROCK_ON", 3.8),
    ("PEACE", 3.6),
    ("FINGER_GUNS", 3.8),
    ("STRETCH", 3.5),
    ("SHAKE_OUT", 3.2),
]

# 6 distinct roaming UI spots with completely different gestures
ROAM_SPOTS = [
    ("SETTINGS", 0, "SPIN_GEAR"),
    ("INPUT_SNOW", 0, "BRUSH_SNOW"),
    ("PLUS_BTN", 0, "DOUBLE_TAP"),
    ("SIDEBAR_EDGE", 0, "KNOCK_KNOCK"),
    ("TOP_RIGHT", 1, "WAVE_HELLO"),
    ("CHAT_SCAN", 1, "SCAN_GRID"),
]


def _load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for name in ("consola.ttf", "Consolas.ttf", "lucon.ttf", "cour.ttf"):
        path = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / name
        if path.exists():
            try:
                return ImageFont.truetype(str(path), size)
            except Exception:
                pass
    return ImageFont.load_default()


def _smoothstep(edge0: float, edge1: float, x: float) -> float:
    t = max(0.0, min(1.0, (x - edge0) / max(1e-6, edge1 - edge0)))
    return t * t * (3.0 - 2.0 * t)


def _draw_joint(
    draw: ImageDraw.ImageDraw,
    pt: tuple[float, float],
    r: float,
    color: tuple[int, int, int, int],
    glow: bool = False,
) -> None:
    x, y = pt
    if glow:
        gr = r * 2.2
        draw.ellipse([x - gr, y - gr, x + gr, y + gr], fill=(color[0], color[1], color[2], 70))
    draw.ellipse([x - r, y - r, x + r, y + r], fill=color)


def _project_3d_hand_mesh(
    cx: float,
    cy: float,
    scale_x: float,
    scale_y: float,
    sign: float,
    pitch: float,
    yaw: float,
    roll: float,
) -> tuple[list[tuple[float, list[tuple[float, float]], tuple[int, int, int]]], tuple[float, float], tuple[float, float], tuple[float, float], list[tuple[tuple[float, float], tuple[float, float]]]]:
    """Build a 2-segment 3D cybernetic palm + wrist cuff, rotate in 3D, and project to 2D.

    Returns:
      - sorted_faces: list of (depth, poly_2d, base_rgb) sorted back-to-front
      - kn_in_2d: 2D anchor for index knuckle
      - kn_out_2d: 2D anchor for pinky knuckle
      - thumb_base_2d: 2D anchor for thumb joint on inner palm wall
      - facet_lines_2d: decorative mechanical plate lines on top of palm
    """
    cp, sp = math.cos(pitch), math.sin(pitch)
    cyw, syw = math.cos(yaw), math.sin(yaw)
    cr, sr = math.cos(roll), math.sin(roll)

    def xform(vx: float, vy: float, vz: float) -> tuple[float, float, float]:
        # Local space: x=right, y=forward(towards fingers), z=up
        # 1) Roll around Y (wrist twist)
        x1 = vx * cr - vz * sr
        z1 = vx * sr + vz * cr
        y1 = vy
        # 2) Pitch around X (tilt forward/back)
        y2 = y1 * cp - z1 * sp
        z2 = y1 * sp + z1 * cp
        x2 = x1
        # 3) Yaw around Z (turn left/right)
        x3 = x2 * cyw - y2 * syw
        y3 = x2 * syw + y2 * cyw
        z3 = z2
        return x3, y3, z3

    def proj(pt: tuple[float, float, float]) -> tuple[float, float, float]:
        x, y, z = pt
        # Perspective camera looking slightly down from behind/above
        cam_dist = 4.6
        # Depth into screen (smaller = closer to viewer)
        depth = cam_dist - z * 0.85 + y * 0.55
        persp = cam_dist / max(1.8, depth)
        sx = cx + x * scale_x * persp
        # Screen Y grows downward; forward (+y) goes UP on screen, up (+z) also slightly UP
        sy = cy - (y * 0.86 + z * 0.44) * scale_y * persp
        return sx, sy, depth

    # Main 3D palm block (8 vertices: 0..3 top plate, 4..7 bottom plate)
    palm_v = [
        (-0.62 * sign,  0.78,  0.26),  # 0: top index knuckle
        ( 0.84 * sign,  0.50,  0.22),  # 1: top pinky knuckle
        ( 0.72 * sign, -0.58,  0.24),  # 2: top outer wrist
        (-0.56 * sign, -0.50,  0.26),  # 3: top inner wrist
        (-0.54 * sign,  0.72, -0.24),  # 4: bot index
        ( 0.76 * sign,  0.46, -0.24),  # 5: bot pinky
        ( 0.64 * sign, -0.54, -0.24),  # 6: bot outer wrist
        (-0.48 * sign, -0.46, -0.24),  # 7: bot inner wrist
    ]

    # Wrist cuff block behind palm (8 vertices: 8..11 top, 12..15 bottom)
    cuff_v = [
        (-0.48 * sign, -0.56,  0.21),  # 8: top inner front
        ( 0.62 * sign, -0.64,  0.20),  # 9: top outer front
        ( 0.52 * sign, -1.04,  0.18),  # 10: top outer back
        (-0.42 * sign, -0.96,  0.19),  # 11: top inner back
        (-0.42 * sign, -0.54, -0.21),  # 12: bot inner front
        ( 0.56 * sign, -0.62, -0.21),  # 13: bot outer front
        ( 0.46 * sign, -1.00, -0.21),  # 14: bot outer back
        (-0.36 * sign, -0.92, -0.21),  # 15: bot inner back
    ]

    all_v = palm_v + cuff_v
    pts_3d = [xform(*v) for v in all_v]
    pts_2d = [proj(p) for p in pts_3d]

    # Faces with subtle cybernetic directional shading
    face_defs = [
        # Wrist cuff faces
        ([12, 13, 14, 15], (10, 12, 17)),  # bottom
        ([11, 10, 14, 15], (12, 15, 21)),  # back
        ([8, 11, 15, 12],  (16, 20, 28)),  # inner side
        ([9, 10, 14, 13],  (14, 18, 25)),  # outer side
        ([8, 9, 10, 11],   (22, 27, 36)),  # top cuff
        # Main palm faces
        ([4, 5, 6, 7],     (10, 12, 17)),  # bottom
        ([3, 2, 6, 7],     (13, 16, 23)),  # back
        ([0, 3, 7, 4],     (17, 22, 31)),  # inner wall (thumb side)
        ([1, 2, 6, 5],     (15, 19, 27)),  # outer wall
        ([0, 1, 5, 4],     (20, 26, 36)),  # front knuckle bevel
        ([0, 1, 2, 3],     (26, 32, 43)),  # top main plate
    ]

    sorted_faces = []
    for idxs, rgb in face_defs:
        avg_d = sum(pts_2d[i][2] for i in idxs) / len(idxs)
        poly = [(pts_2d[i][0], pts_2d[i][1]) for i in idxs]
        sorted_faces.append((avg_d, poly, rgb))
    # Painter's algorithm: farthest depth drawn first
    sorted_faces.sort(key=lambda item: item[0], reverse=True)

    # Knuckle anchors along top-front bevel
    kn_in_2d = (pts_2d[0][0], pts_2d[0][1])
    kn_out_2d = (pts_2d[1][0], pts_2d[1][1])
    # Thumb base on inner palm wall
    tb_3d = xform(-0.62 * sign, 0.16, 0.04)
    tb_p = proj(tb_3d)
    thumb_base_2d = (tb_p[0], tb_p[1])

    # Mechanical armor plate facet lines on top of palm
    facet_lines_2d: list[tuple[tuple[float, float], tuple[float, float]]] = []
    for frac in (0.30, 0.62):
        t0 = (pts_2d[0][0] + (pts_2d[1][0] - pts_2d[0][0]) * frac, pts_2d[0][1] + (pts_2d[1][1] - pts_2d[0][1]) * frac)
        b0 = (pts_2d[3][0] + (pts_2d[2][0] - pts_2d[3][0]) * frac, pts_2d[3][1] + (pts_2d[2][1] - pts_2d[3][1]) * frac)
        facet_lines_2d.append((t0, b0))
    m_in = ((pts_2d[0][0] + pts_2d[3][0]) * 0.5, (pts_2d[0][1] + pts_2d[3][1]) * 0.5)
    m_out = ((pts_2d[1][0] + pts_2d[2][0]) * 0.5, (pts_2d[1][1] + pts_2d[2][1]) * 0.5)
    facet_lines_2d.append((m_in, m_out))

    return sorted_faces, kn_in_2d, kn_out_2d, thumb_base_2d, facet_lines_2d


def _draw_glitch_bars(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    radius: float,
    strength: float,
    ss: int,
    seed_t: float,
) -> None:
    if strength <= 0.02:
        return
    rng = random.Random(int(seed_t * 30))
    count = int(4 + 7 * strength)
    for _ in range(count):
        gy = cy + rng.uniform(-radius, radius)
        gw = rng.uniform(radius * 0.4, radius * 1.35)
        gx = cx + rng.uniform(-radius * 0.35, radius * 0.35)
        gh = max(1, int(rng.uniform(1.0, 2.5) * ss))
        col = (45, 212, 191, int(210 * strength)) if rng.random() > 0.35 else (255, 77, 109, int(210 * strength))
        draw.rectangle([gx - gw * 0.5, gy, gx + gw * 0.5, gy + gh], fill=col)


# ---------------------------------------------------------------------------
# Roaming UI Hand Renderer (6 Distinct Gestures)
# ---------------------------------------------------------------------------


class RoamHandRenderer:
    def __init__(self, size: int = 152) -> None:
        self.size = size
        self.ss = 2
        self.s = size * self.ss

    def render(self, hand_idx: int, mode: str, p: float, t: float) -> Image.Image:
        img = Image.new("RGBA", (self.s, self.s), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img, "RGBA")

        if p < 0.08 or p > 0.92:
            return img.resize((self.size, self.size), Image.Resampling.LANCZOS)

        appear = _smoothstep(0.08, 0.20, p)
        disappear = 1.0 - _smoothstep(0.80, 0.92, p)
        vis = min(appear, disappear)
        glitch = 0.0
        if 0.08 <= p < 0.22:
            glitch = 1.0 - (p - 0.08) / 0.14
        elif 0.78 < p <= 0.92:
            glitch = (p - 0.78) / 0.14

        s = self.s
        ss = self.ss
        sign = -1.0 if hand_idx == 0 else 1.0

        cx = s * 0.52
        cy = s * 0.64
        v_dir = -1.0
        fist_curl = 0.0
        wave_rot = 0.0

        knock_hit = 0.0
        tap_hit = 0.0
        gear_ang = t * 5.2

        if mode == "SPIN_GEAR":
            # Positioned toward bottom-left of roam box so pinch lands EXACTLY on the Settings gear
            cx = s * 0.36 + math.cos(gear_ang) * (4.0 * ss)
            cy = s * 0.42 + math.sin(gear_ang) * (3.0 * ss)
            v_dir = 1.0
        elif mode == "BRUSH_SNOW":
            cx = s * 0.50 + math.sin(t * 4.4) * (26.0 * ss)
            cy = s * 0.62 + math.cos(t * 8.8) * (4.0 * ss)
        elif mode == "DOUBLE_TAP":
            cyc = (t * 0.85) % 1.0
            if 0.10 <= cyc < 0.22:
                tap_hit = math.sin(((cyc - 0.10) / 0.12) * math.pi)
            elif 0.26 <= cyc < 0.38:
                tap_hit = math.sin(((cyc - 0.26) / 0.12) * math.pi)
            recoil = math.sin(((cyc - 0.40) / 0.35) * math.pi) if 0.40 <= cyc < 0.75 else 0.0
            cx = s * 0.62 - tap_hit * (14.0 * ss) + recoil * (14.0 * ss)
            cy = s * 0.62 - recoil * (8.0 * ss)
        elif mode == "KNOCK_KNOCK":
            fist_curl = 0.92
            cyc = (t * 0.75) % 1.0
            for k_start in (0.08, 0.22, 0.36, 0.60, 0.74):
                if k_start <= cyc < k_start + 0.11:
                    knock_hit = math.sin(((cyc - k_start) / 0.11) * math.pi)
            cx = s * 0.58 - knock_hit * (18.0 * ss)
            cy = s * 0.58 + math.sin(t * 2.0) * (3.0 * ss)
        elif mode == "WAVE_HELLO":
            cx = s * 0.50 + math.sin(t * 6.5) * (10.0 * ss)
            cy = s * 0.66
            wave_rot = math.sin(t * 6.5) * 0.34
        elif mode == "SCAN_GRID":
            cx = s * 0.56
            cy = s * 0.54 + math.sin(t * 2.4) * (24.0 * ss)

        pw = s * 0.21
        ph = s * 0.20

        def rot_pt(px: float, py: float) -> tuple[float, float]:
            if abs(wave_rot) < 1e-4:
                return px, py
            rx, ry = px - cx, py - cy
            ca, sa = math.cos(wave_rot), math.sin(wave_rot)
            return cx + rx * ca - ry * sa, cy + rx * sa + ry * ca

        kn_in = rot_pt(cx - sign * pw * 0.62, cy + v_dir * ph * 0.68)
        kn_out = rot_pt(cx + sign * pw * 0.82, cy + v_dir * ph * 0.42)
        mid_in = rot_pt(cx - sign * pw * 0.80, cy - v_dir * ph * 0.05)
        mid_out = rot_pt(cx + sign * pw * 0.88, cy - v_dir * ph * 0.20)
        wr_in = rot_pt(cx - sign * pw * 0.42, cy - v_dir * ph * 0.65)
        wr_out = rot_pt(cx + sign * pw * 0.58, cy - v_dir * ph * 0.78)

        a_wire = int(230 * vis)
        a_dim = int(160 * vis)
        a_fill = int(195 * vis)
        wire_col = (210, 224, 238, a_wire)
        wire_dim = (135, 152, 170, a_dim)

        palm_poly = [kn_in, kn_out, mid_out, wr_out, wr_in, mid_in]
        draw.polygon(palm_poly, fill=(12, 15, 20, a_fill))
        draw.line(palm_poly + [palm_poly[0]], fill=wire_col, width=ss)
        for frac in (0.30, 0.60):
            tp = (kn_in[0] + (kn_out[0] - kn_in[0]) * frac, kn_in[1] + (kn_out[1] - kn_in[1]) * frac)
            bp = (wr_in[0] + (wr_out[0] - wr_in[0]) * frac, wr_in[1] + (wr_out[1] - wr_in[1]) * frac)
            draw.line([tp, bp], fill=wire_dim, width=1)

        fx_pt: tuple[float, float] | None = None

        for fi in range(5):
            if fi == 0:
                base = (
                    mid_in[0] + (kn_in[0] - mid_in[0]) * 0.35,
                    mid_in[1] + (kn_in[1] - mid_in[1]) * 0.35,
                )
                tip_x, tip_y = rot_pt(cx - sign * pw * 1.28, cy + v_dir * ph * 0.92)
            else:
                frac = (fi - 1) / 3.0
                base = (
                    kn_in[0] + (kn_out[0] - kn_in[0]) * frac,
                    kn_in[1] + (kn_out[1] - kn_in[1]) * frac,
                )
                lengths = [0.0, 1.02, 1.12, 1.00, 0.84]
                flen = s * 0.27 * lengths[fi]
                ang = (-0.18 + frac * 0.36) * sign
                raw_x = base[0] + math.sin(ang) * flen * 0.60
                raw_y = base[1] + v_dir * flen * 0.88
                tip_x, tip_y = rot_pt(raw_x, raw_y)

            if fist_curl > 0.01:
                if fi == 0:
                    tip_x = cx - sign * pw * 0.15
                    tip_y = cy + v_dir * ph * 0.35
                else:
                    tip_x = base[0] + (cx - base[0]) * 0.35
                    tip_y = base[1] - v_dir * (ph * 0.28 * fist_curl)
                if fi == 2:
                    fx_pt = (kn_in[0] - 8 * ss, kn_in[1])
            elif mode == "SPIN_GEAR":
                # Gear center at (0.28*s, 0.82*s) -> aligns precisely with bottom-left Settings icon!
                gx, gy = s * 0.28, s * 0.82
                fx_pt = (gx, gy)
                if fi == 0:
                    tip_x = gx + math.cos(gear_ang) * (9.0 * ss)
                    tip_y = gy + math.sin(gear_ang) * (9.0 * ss)
                elif fi == 1:
                    tip_x = gx + math.cos(gear_ang + math.pi) * (9.0 * ss)
                    tip_y = gy + math.sin(gear_ang + math.pi) * (9.0 * ss)
                else:
                    tip_x = base[0] + (tip_x - base[0]) * 0.35
                    tip_y = base[1] + (tip_y - base[1]) * 0.35
            elif mode == "DOUBLE_TAP":
                if fi in (1, 2):
                    tip_x = s * 0.14 - tap_hit * (10.0 * ss)
                    tip_y = cy - (16.0 * ss) + (fi - 1) * (11.0 * ss)
                    if fi == 1:
                        fx_pt = (tip_x, tip_y)
                elif fi > 2:
                    tip_x = base[0] + (tip_x - base[0]) * 0.35
                    tip_y = base[1] + (tip_y - base[1]) * 0.35
            elif mode == "BRUSH_SNOW":
                wave = math.sin(t * 9.5 + fi * 0.9) * (6.0 * ss)
                tip_x += wave
                tip_y += math.cos(t * 6.5 + fi) * (4.0 * ss)
                if fi == 2:
                    fx_pt = (tip_x, tip_y)
            elif mode == "WAVE_HELLO":
                if fi > 0:
                    tip_x += (fi - 2.5) * (5.0 * ss)
            elif mode == "SCAN_GRID":
                if fi > 0:
                    tip_x = base[0] - (36.0 * ss)
                    tip_y = base[1] + (fi - 2.5) * (8.0 * ss)
                    if fi == 2:
                        fx_pt = (tip_x, tip_y)

            if fist_curl > 0.5 and fi > 0:
                pip_x = base[0] + (tip_x - base[0]) * 0.55
                pip_y = base[1] + v_dir * (3.0 * ss)
                dip_x = (pip_x + tip_x) * 0.5
                dip_y = (pip_y + tip_y) * 0.5
            else:
                pip_x = base[0] + (tip_x - base[0]) * 0.48
                pip_y = base[1] + (tip_y - base[1]) * 0.48 - v_dir * (4.0 * ss)
                dip_x = pip_x + (tip_x - pip_x) * 0.54
                dip_y = pip_y + (tip_y - pip_y) * 0.54

            draw.line([base, (pip_x, pip_y), (dip_x, dip_y), (tip_x, tip_y)], fill=wire_col, width=max(2, ss))
            _draw_joint(draw, base, 2.0 * ss, (220, 232, 245, a_wire))
            _draw_joint(draw, (pip_x, pip_y), 2.3 * ss, (255, 80, 120, a_wire))
            _draw_joint(draw, (dip_x, dip_y), 1.9 * ss, (255, 80, 120, a_wire))
            _draw_joint(draw, (tip_x, tip_y), 2.4 * ss, (255, 65, 110, a_wire))

        if fx_pt and 0.20 <= p <= 0.80:
            fx, fy = fx_pt
            if mode == "SPIN_GEAR":
                rad = 12.0 * ss
                draw.ellipse([fx - rad, fy - rad, fx + rad, fy + rad], outline=(45, 212, 191, int(185 * vis)), width=ss)
                for k in range(6):
                    a = gear_ang + k * (math.pi / 3.0)
                    x1, y1 = fx + math.cos(a) * (rad - 2.5 * ss), fy + math.sin(a) * (rad - 2.5 * ss)
                    x2, y2 = fx + math.cos(a) * (rad + 3.5 * ss), fy + math.sin(a) * (rad + 3.5 * ss)
                    draw.line([(x1, y1), (x2, y2)], fill=(45, 212, 191, int(215 * vis)), width=ss)
            elif mode == "BRUSH_SNOW":
                rng = random.Random(int(t * 16))
                for _ in range(6):
                    sx = fx + rng.uniform(-20 * ss, 20 * ss)
                    sy = fy + rng.uniform(-6 * ss, 18 * ss)
                    sr = rng.uniform(1.2, 2.5) * ss
                    draw.ellipse([sx - sr, sy - sr, sx + sr, sy + sr], fill=(220, 242, 255, int(195 * vis)))
            elif mode == "DOUBLE_TAP" and tap_hit > 0.2:
                rad = (5.0 + 14.0 * tap_hit) * ss
                draw.ellipse([fx - rad, fy - rad, fx + rad, fy + rad], outline=(251, 191, 36, int(210 * vis)), width=ss)
            elif mode == "KNOCK_KNOCK" and knock_hit > 0.25:
                for k in (1, 2):
                    rad = (6.0 + 11.0 * k * knock_hit) * ss
                    a = int((220 // k) * (1.0 - knock_hit * 0.5) * vis)
                    draw.arc([fx - rad, fy - rad, fx + rad, fy + rad], start=110, end=250, fill=(255, 77, 109, a), width=ss)
            elif mode == "SCAN_GRID":
                beam_a = int(170 * vis)
                draw.line([(0, fy), (fx, fy)], fill=(45, 212, 191, beam_a), width=ss * 2)
                draw.line([(0, fy - 5 * ss), (fx, fy - 2 * ss)], fill=(45, 212, 191, beam_a // 3), width=ss)
                draw.line([(0, fy + 5 * ss), (fx, fy + 2 * ss)], fill=(45, 212, 191, beam_a // 3), width=ss)

        if glitch > 0.02:
            _draw_glitch_bars(draw, cx, cy, s * 0.36, glitch, ss, t)

        return img.resize((self.size, self.size), Image.Resampling.LANCZOS)


# ---------------------------------------------------------------------------
# Main Cyber Hands Renderer
# ---------------------------------------------------------------------------


class CyberHandsRenderer:
    def __init__(self, width: int, height: int) -> None:
        self.w = width
        self.h = height
        self.ss = 2
        self.sw = width * self.ss
        self.sh = height * self.ss

        self.font_hdr = _load_font(12 * self.ss)
        self.font_sub = _load_font(10 * self.ss)
        self.font_key = _load_font(9 * self.ss)

        self.rows = 5
        self.cols = 14
        self.keys: list[list[list]] = [
            [[0.0, random.choice(KEY_PALETTE)] for _ in range(self.cols)]
            for _ in range(self.rows)
        ]

        self.intensity = 0.0
        self.split_amount = 0.0
        self.t = 0.0
        self.sim_chars = 0
        self.last_run_epoch = 0
        self.key_cooldown = 0.0

        self.finger_targets: list[list[tuple[float, float, float]]] = [
            [(0.0, 0.0, 0.0) for _ in range(5)],
            [(0.0, 0.0, 0.0) for _ in range(5)],
        ]
        self.finger_press: list[list[float]] = [[0.0] * 5, [0.0] * 5]
        self.sub_press: list[list[list[float]]] = [
            [[0.0, 0.0, 0.0] for _ in range(5)],
            [[0.0, 0.0, 0.0] for _ in range(5)],
        ]

        # Strict 5-step anti-repeat cooldown on idle animations & 4-step on roam spots
        self.idle_seconds = 0.0
        self.next_idle_trigger = 8.0
        self.idle_action: str | None = None
        self.idle_action_t = 0.0
        self.idle_action_dur = 0.0
        self.recent_actions: deque[str] = deque(maxlen=5)
        self.recent_roam_spots: deque[str] = deque(maxlen=4)

        self.roam_spot: tuple[str, int, str] | None = None
        self._pen_pivot: tuple[float, float] = (self.sw * 0.72, self.sh * 0.56)

        # Mouse interactivity
        self.cursor_local: tuple[float, float] | None = None
        self.cursor_near = 0.0
        self.flinch_timer = 0.0
        self.flinch_hand = 0

    def update_cursor(self, rel_x: float, rel_y: float, speed_px_s: float, active: bool) -> None:
        margin = 48.0
        inside = (-margin <= rel_x <= self.w + margin) and (-margin <= rel_y <= self.h + margin)
        if inside and not active:
            self.cursor_local = (rel_x * self.ss, rel_y * self.ss)
            in_core = (0 <= rel_x <= self.w) and (self.h * 0.25 <= rel_y <= self.h)
            if in_core and speed_px_s > 950.0 and self.flinch_timer <= 0.0:
                self.flinch_timer = 0.95
                self.flinch_hand = 0 if rel_x < self.w * 0.5 else 1
                self.idle_action = None
                self.roam_spot = None
            if 0 <= rel_x <= self.w and self.h * 0.26 <= rel_y <= self.h * 0.74:
                self._hover_key_glow(rel_x * self.ss, rel_y * self.ss)
        else:
            self.cursor_local = None

    def _hover_key_glow(self, sx: float, sy: float) -> None:
        best_r, best_c, best_d = -1, -1, 1e9
        for r in range(self.rows):
            for c in range(self.cols):
                kx, ky = self._key_pos(r, c)
                d = (kx - sx) ** 2 + (ky - sy) ** 2
                if d < best_d:
                    best_d = d
                    best_r, best_c = r, c
        if best_r >= 0 and best_d < (26 * self.ss) ** 2:
            if self.keys[best_r][best_c][0] < 0.72:
                self.keys[best_r][best_c][0] = 0.78
                self.keys[best_r][best_c][1] = (45, 212, 191)

    def _key_pos(self, row: int, col: int) -> tuple[float, float]:
        w, h = self.sw, self.sh
        v = (row + 0.5) / self.rows
        u = (col + 0.5) / self.cols

        top_y = h * 0.275
        bot_y = h * 0.725
        y = top_y + (bot_y - top_y) * (v ** 1.07)

        top_half = w * 0.34
        bot_half = w * 0.45
        half = top_half + (bot_half - top_half) * v
        cx = w * 0.5
        x = cx + (u - 0.5) * 2.0 * half
        return x, y

    def _key_quad(self, row: int, col: int) -> list[tuple[float, float]]:
        w, h = self.sw, self.sh
        top_y = h * 0.275
        bot_y = h * 0.725
        top_half = w * 0.34
        bot_half = w * 0.45
        cx = w * 0.5

        pad_v = 0.10
        pad_u = 0.09
        v0 = (row + pad_v) / self.rows
        v1 = (row + 1.0 - pad_v) / self.rows
        u0 = (col + pad_u) / self.cols
        u1 = (col + 1.0 - pad_u) / self.cols

        y0 = top_y + (bot_y - top_y) * (v0 ** 1.07)
        y1 = top_y + (bot_y - top_y) * (v1 ** 1.07)
        h0 = top_half + (bot_half - top_half) * v0
        h1 = top_half + (bot_half - top_half) * v1

        return [
            (cx + (u0 - 0.5) * 2.0 * h0, y0),
            (cx + (u1 - 0.5) * 2.0 * h0, y0),
            (cx + (u1 - 0.5) * 2.0 * h1, y1),
            (cx + (u0 - 0.5) * 2.0 * h1, y1),
        ]

    def _pick_next_idle_action(self) -> None:
        candidates = [(name, dur) for name, dur in IDLE_ACTIONS if name not in self.recent_actions]
        if not candidates:
            candidates = list(IDLE_ACTIONS)
        name, dur = random.choice(candidates)
        self.recent_actions.append(name)
        self.idle_action = name
        self.idle_action_dur = dur
        self.idle_action_t = 0.0
        if name == "ROAM_UI":
            self._pick_roam_spot()

    def _pick_roam_spot(self) -> None:
        candidates = [spot for spot in ROAM_SPOTS if spot[0] not in self.recent_roam_spots]
        if not candidates:
            candidates = list(ROAM_SPOTS)
        spot = random.choice(candidates)
        self.recent_roam_spots.append(spot[0])
        self.roam_spot = spot

    def _drum_finger_tap(self, fi: int) -> float:
        """Exact synchronized tap curve (0..1) for right-hand finger fi (4=pinky .. 1=index)."""
        # Wave travels pinky -> ring -> middle -> index at 1.45 cycles/sec
        u = (self.idle_action_t * 1.45 - (4 - fi) * 0.16) % 1.0
        if 0.0 <= u < 0.24:
            return math.sin((u / 0.24) * math.pi)
        return 0.0

    def _piano_state(self) -> tuple[int, int, int, float]:
        """Exact single source of truth for PIANO_SCALE: (hand_idx, finger_idx, col, tap 0..1)."""
        p = self.idle_action_t / max(0.01, self.idle_action_dur)
        pos = (0.5 - 0.5 * math.cos(p * math.pi * 2.0)) * (self.cols - 1)
        col = max(0, min(self.cols - 1, int(round(pos))))
        frac = abs(pos - col)
        tap = max(0.0, 1.0 - frac * 2.1)
        if col <= 6:
            hand_idx = 0
            fi = [4, 4, 3, 2, 1, 1, 0][col]
        else:
            hand_idx = 1
            fi = [0, 1, 1, 2, 3, 4, 4][col - 7]
        return hand_idx, fi, col, tap

    def step(self, dt: float, active: bool, run_epoch: int) -> None:
        self.t += dt
        # Reset local simulated char counter on every new assistant response!
        if run_epoch != self.last_run_epoch:
            self.last_run_epoch = run_epoch
            self.sim_chars = 0

        target_i = 1.0 if active else 0.0
        rate = 2.4 if active else 2.8
        self.intensity += (target_i - self.intensity) * min(1.0, dt * rate)

        target_near = 1.0 if (self.cursor_local is not None and not active) else 0.0
        self.cursor_near += (target_near - self.cursor_near) * min(1.0, dt * 8.0)
        if self.flinch_timer > 0.0:
            self.flinch_timer = max(0.0, self.flinch_timer - dt)

        if active:
            self.idle_seconds = 0.0
            self.idle_action = None
            self.idle_action_t = 0.0
            self.roam_spot = None
        else:
            if self.cursor_near < 0.25 and self.flinch_timer <= 0.0:
                self.idle_seconds += dt
            if self.idle_action is not None:
                self.idle_action_t += dt
                # Frame-exact DRUMMING key illumination synchronized with finger impact!
                if self.idle_action == "DRUMMING":
                    col_map = {4: 12, 3: 11, 2: 10, 1: 9}
                    for fi, col in col_map.items():
                        tap = self._drum_finger_tap(fi)
                        if tap > 0.72:
                            self.keys[2][col][0] = max(self.keys[2][col][0], tap)
                            self.keys[2][col][1] = (56, 189, 248)
                elif self.idle_action == "PIANO_SCALE":
                    # Light ONLY the exact keycap currently pressed by the active piano finger!
                    _, _, p_col, p_tap = self._piano_state()
                    if p_tap > 0.45:
                        col_rgb = KEY_PALETTE[p_col % len(KEY_PALETTE)]
                        self.keys[2][p_col][0] = max(self.keys[2][p_col][0], p_tap)
                        self.keys[2][p_col][1] = col_rgb
                if self.idle_action_t >= self.idle_action_dur:
                    self.idle_action = None
                    self.idle_action_t = 0.0
                    self.roam_spot = None
                    self.next_idle_trigger = self.idle_seconds + random.uniform(6.5, 11.5)
            elif self.idle_seconds >= self.next_idle_trigger and self.cursor_near < 0.25:
                self._pick_next_idle_action()

        if active:
            target_split = max(0.0, (self.intensity - 0.28) / 0.72)
        elif self.idle_action == "STRETCH":
            p = self.idle_action_t / max(0.1, self.idle_action_dur)
            target_split = math.sin(p * math.pi) * 0.85
        else:
            target_split = 0.0
        split_rate = 1.4 if (active or self.idle_action == "STRETCH") else 3.4
        self.split_amount += (target_split - self.split_amount) * min(1.0, dt * split_rate)

        decay = dt * (3.0 + 1.8 * self.intensity)
        for r in range(self.rows):
            for c in range(self.cols):
                if self.keys[r][c][0] > 0.0:
                    self.keys[r][c][0] = max(0.0, self.keys[r][c][0] - decay)

        for hi in range(2):
            for fi in range(5):
                self.finger_press[hi][fi] = max(0.0, self.finger_press[hi][fi] - dt * 7.5)
                for si in range(3):
                    self.sub_press[hi][fi][si] = max(0.0, self.sub_press[hi][fi][si] - dt * 9.5)

        if self.intensity > 0.08:
            sps = 6.0 + 36.0 * (self.intensity ** 1.3)
            self.key_cooldown -= dt
            strokes = 0
            while self.key_cooldown <= 0.0 and strokes < 5:
                self.key_cooldown += random.uniform(0.55, 1.35) / sps
                strokes += 1
                self.sim_chars += 1

                hi = random.randint(0, 1)
                fi = random.randint(0, 4)
                if hi == 0:
                    col_centers = [5, 4, 3, 2, 1]
                    row = 4 if fi == 0 else random.randint(0, 3)
                else:
                    col_centers = [8, 9, 10, 11, 12]
                    row = 4 if fi == 0 else random.randint(0, 3)
                col = max(0, min(self.cols - 1, col_centers[fi] + random.randint(-1, 1)))
                self.keys[row][col][0] = 1.0
                self.keys[row][col][1] = random.choice(KEY_PALETTE)
                kx, ky = self._key_pos(row, col)
                self.finger_targets[hi][fi] = (kx, ky, 1.0)
                self.finger_press[hi][fi] = 1.0

                if self.split_amount > 0.25 and fi > 0:
                    si = random.randint(0, 2)
                    self.sub_press[hi][fi][si] = 1.0
                    r2 = max(0, min(self.rows - 1, row + random.randint(-1, 1)))
                    c2 = max(0, min(self.cols - 1, col + random.randint(-1, 1)))
                    self.keys[r2][c2][0] = max(self.keys[r2][c2][0], 0.85)
                    self.keys[r2][c2][1] = random.choice(KEY_PALETTE)

    def _draw_header(
        self,
        draw: ImageDraw.ImageDraw,
        active: bool,
        elapsed: float,
        chars: int,
        words: list[str],
    ) -> None:
        w, h = self.sw, self.sh
        x0 = int(w * 0.14)
        y0 = int(h * 0.025)
        bar_w = int(w * 0.72)
        bar_h = int(h * 0.095)

        if self.flinch_timer > 0.0 and not active:
            strip_col = (251, 191, 36, 225)
            status_text = "HEY!"
        elif self.split_amount > 0.65 and active:
            strip_col = (244, 63, 94, 225)
            status_text = "OVERDRIVE"
        elif active:
            strip_col = (45, 212, 191, 220)
            status_text = "WRITING"
        elif self.cursor_near > 0.45:
            strip_col = (56, 189, 248, 200)
            status_text = "CURIOUS"
        else:
            strip_col = (45, 212, 191, 125)
            status_text = "STANDBY"

        draw.rectangle([x0, y0, x0 + bar_w, y0 + bar_h], fill=strip_col)
        draw.text((x0 + 8, y0 + 2), status_text, fill=(8, 12, 16, 255), font=self.font_hdr)

        total_chars = max(chars, self.sim_chars)
        stat_str = f"TYPED {elapsed:05.2f}s | {total_chars:,} CHARS"
        y1 = y0 + bar_h + 2
        draw.rectangle([x0, y1, x0 + bar_w, y1 + bar_h], fill=(10, 14, 18, 175))
        draw.text((x0 + 8, y1 + 2), stat_str, fill=(148, 226, 213, 225), font=self.font_sub)

        y2 = y1 + bar_h + 2
        if active:
            if words:
                stream = " ".join(words[-4:])[:32]
            else:
                idx = int(self.t * 8) % len(FAKE_TOKENS)
                stream = " ".join(FAKE_TOKENS[(idx + k) % len(FAKE_TOKENS)] for k in range(4))[:32]
            draw.text((x0 + 8, y2), stream, fill=(180, 195, 210, 155), font=self.font_sub)

    def _draw_keyboard(self, draw: ImageDraw.ImageDraw) -> None:
        w, h = self.sw, self.sh
        plate = [
            (w * 0.145, h * 0.262),
            (w * 0.855, h * 0.262),
            (w * 0.965, h * 0.742),
            (w * 0.035, h * 0.742),
        ]
        draw.polygon(plate, fill=(10, 12, 16, 130), outline=(90, 105, 120, 65))

        for r in range(self.rows):
            for c in range(self.cols):
                quad = self._key_quad(r, c)
                energy, rgb = self.keys[r][c]
                if energy > 0.02:
                    a = int(min(235, 38 + 197 * energy))
                    fill = (rgb[0], rgb[1], rgb[2], a)
                    outline = (
                        min(255, rgb[0] + 60),
                        min(255, rgb[1] + 60),
                        min(255, rgb[2] + 60),
                        min(255, a + 30),
                    )
                    draw.polygon(quad, fill=fill, outline=outline)

                    ch = KEY_LABELS[r][c]
                    if ch != "_" and energy > 0.12:
                        kx, ky = self._key_pos(r, c)
                        tb = draw.textbbox((0, 0), ch, font=self.font_key)
                        tw = tb[2] - tb[0]
                        th = tb[3] - tb[1]
                        txt_a = int(min(255, energy * 275))
                        draw.text(
                            (kx - tw * 0.5, ky - th * 0.55),
                            ch,
                            fill=(10, 12, 16, txt_a),
                            font=self.font_key,
                        )
                else:
                    draw.polygon(quad, fill=(22, 26, 34, 95), outline=(120, 132, 148, 55))

    def _draw_idle_fx(self, draw: ImageDraw.ImageDraw) -> None:
        """Render special VFX for PEN_SPIN and FINGER_GUNS."""
        if self.idle_action is None or self.intensity > 0.15:
            return
        w, h = self.sw, self.sh
        p = self.idle_action_t / max(0.01, self.idle_action_dur)

        if self.idle_action == "PEN_SPIN":
            # Glowing neon cyber-stylus spinning smoothly over right hand fingers!
            vis = min(_smoothstep(0.05, 0.16, p), 1.0 - _smoothstep(0.84, 0.96, p))
            if vis > 0.02:
                px, py = self._pen_pivot
                ang = self.t * 14.5
                half_len = 28.0 * self.ss
                # Motion blur trails behind the spinning pen
                for k in (3, 2, 1):
                    ta = ang - k * 0.24
                    dx, dy = math.cos(ta) * half_len, math.sin(ta) * half_len
                    a_tr = int((95 // k) * vis)
                    draw.line([(px - dx, py - dy), (px + dx, py + dy)], fill=(56, 189, 248, a_tr), width=max(2, self.ss))
                dx, dy = math.cos(ang) * half_len, math.sin(ang) * half_len
                # Main stylus shaft
                draw.line([(px - dx, py - dy), (px + dx, py + dy)], fill=(225, 240, 255, int(245 * vis)), width=max(2, self.ss + 1))
                # Glowing neon tips (cyan tip + pink cap)
                _draw_joint(draw, (px + dx, py + dy), 3.0 * self.ss, (45, 212, 191, int(250 * vis)), glow=True)
                _draw_joint(draw, (px - dx, py - dy), 2.8 * self.ss, (255, 77, 109, int(245 * vis)), glow=True)

        elif self.idle_action == "FINGER_GUNS":
            for shot_p in (0.30, 0.58):
                if shot_p <= p <= shot_p + 0.16:
                    u = (p - shot_p) / 0.16
                    a = int(235 * (1.0 - u))
                    for sx in (w * 0.27, w * 0.73):
                        sy = h * 0.34 - u * (24.0 * self.ss)
                        r = (4.0 + 8.0 * u) * self.ss
                        draw.ellipse([sx - r, sy - r, sx + r, sy + r], outline=(255, 77, 109, a), width=self.ss)

    def _draw_hand(self, draw: ImageDraw.ImageDraw, hand_idx: int) -> None:
        w, h = self.sw, self.sh
        sign = -1.0 if hand_idx == 0 else 1.0
        idle_p = self.idle_action_t / max(0.01, self.idle_action_dur) if self.idle_action else 0.0

        # Detached roaming hand fade/glitch
        hand_vis = 1.0
        glitch = 0.0
        if self.intensity < 0.15 and self.idle_action == "ROAM_UI" and self.roam_spot is not None:
            _, detach_idx, _ = self.roam_spot
            if hand_idx == detach_idx:
                if idle_p < 0.12:
                    hand_vis = 1.0 - _smoothstep(0.0, 0.10, idle_p)
                    glitch = math.sin((idle_p / 0.12) * math.pi)
                elif idle_p > 0.88:
                    hand_vis = _smoothstep(0.90, 1.0, idle_p)
                    glitch = math.sin(((idle_p - 0.88) / 0.12) * math.pi)
                else:
                    return

        breath_y = math.sin(self.t * 2.2 + hand_idx * 1.4) * (2.2 * self.ss)
        jitter_x = math.sin(self.t * 17.0 + hand_idx * 3.1) * (4.0 * self.ss) * self.intensity
        jitter_y = math.cos(self.t * 13.0 + hand_idx * 2.3) * (3.0 * self.ss) * self.intensity

        idle_dx = 0.0
        idle_dy = 0.0
        fist_curl = 0.0
        hand_rot = 0.0  # Real 2D rotation angle of the whole hand!

        if self.flinch_timer > 0.0 and hand_idx == self.flinch_hand and self.intensity < 0.15:
            f_env = math.sin(min(1.0, self.flinch_timer / 0.95) * math.pi)
            idle_dx += sign * (20.0 * self.ss) * f_env
            idle_dy += (14.0 * self.ss) * f_env
            hand_rot += sign * 0.25 * f_env
            fist_curl = max(fist_curl, 0.85 * f_env)

        if self.intensity < 0.15 and self.idle_action:
            env = math.sin(min(1.0, idle_p) * math.pi)
            if self.idle_action == "PEN_SPIN" and hand_idx == 1:
                idle_dy = -h * 0.07 * env
                hand_rot = (-0.18 + math.sin(self.t * 7.2) * 0.08) * env
            elif self.idle_action == "PIANO_SCALE":
                # Active hand glides smoothly toward the current key column
                p_hand, _, p_col, _ = self._piano_state()
                if hand_idx == p_hand:
                    kx, _ = self._key_pos(2, p_col)
                    base_cx = w * 0.5 + sign * (w * 0.24)
                    idle_dx = (kx - base_cx) * 0.45 * env
                    idle_dy = -h * 0.03 * env
                    hand_rot = ((kx - base_cx) / (w * 0.35)) * 0.14 * env
            elif self.idle_action == "SHAKE_OUT":
                # Energetic wrist shake-out (real rotation left-right!)
                idle_dy = -h * 0.08 * env
                hand_rot = math.sin(self.t * 24.0 + hand_idx * 1.2) * 0.34 * env
            elif self.idle_action in ("ROCK_ON", "PEACE") and hand_idx == 1:
                idle_dy = -h * 0.08 * env
                hand_rot = math.sin(self.t * 5.0) * 0.16 * env
            elif self.idle_action == "FINGER_GUNS":
                recoil = 0.0
                for sp in (0.30, 0.58):
                    if sp <= idle_p <= sp + 0.16:
                        recoil = math.sin(((idle_p - sp) / 0.16) * math.pi)
                idle_dy = -h * 0.07 * env - h * 0.06 * recoil
                hand_rot = -sign * 0.15 * recoil

        cx = w * 0.5 + sign * (w * 0.24) + jitter_x + idle_dx
        cy = h * 0.80 + breath_y + jitter_y + idle_dy

        pw = w * 0.132
        ph = h * 0.165

        # True 3D palm orientation (pitch/yaw/roll) driven by typing & idle motions!
        pitch_3d = -0.22 + math.sin(self.t * 2.0 + hand_idx) * 0.05 + self.intensity * 0.12
        yaw_3d = -sign * 0.12 + hand_rot
        roll_3d = sign * 0.14 + hand_rot * 0.75 + math.sin(self.t * 1.6 + hand_idx * 2.0) * 0.06
        if self.idle_action == "SHAKE_OUT" and self.intensity < 0.15:
            env_s = math.sin(min(1.0, idle_p) * math.pi)
            roll_3d += math.sin(self.t * 24.0 + hand_idx * 1.2) * 0.55 * env_s
        elif self.idle_action == "PEN_SPIN" and hand_idx == 1 and self.intensity < 0.15:
            env_p = math.sin(min(1.0, idle_p) * math.pi)
            pitch_3d += 0.22 * env_p
            roll_3d -= 0.28 * env_p

        def rot_pt(px: float, py: float) -> tuple[float, float]:
            if abs(hand_rot) < 1e-4:
                return px, py
            rx, ry = px - cx, py - cy
            ca, sa = math.cos(hand_rot), math.sin(hand_rot)
            return cx + rx * ca - ry * sa, cy + rx * sa + ry * ca

        if hand_idx == 1:
            self._pen_pivot = rot_pt(cx - pw * 0.15, cy - ph * 1.75)

        sorted_faces, kn_in, kn_out, thumb_base, facet_lines = _project_3d_hand_mesh(
            cx, cy, pw * 1.05, ph * 0.96, sign, pitch_3d, yaw_3d, roll_3d
        )

        wire_col = (210, 224, 238, int(225 * hand_vis))
        wire_dim = (135, 152, 172, int(155 * hand_vis))

        track_cursor = False
        cur_pt: tuple[float, float] | None = None
        if self.cursor_local is not None and self.cursor_near > 0.05 and self.intensity < 0.15 and self.flinch_timer <= 0.0:
            cur_x, cur_y = self.cursor_local
            is_left_side = cur_x < w * 0.5
            if (hand_idx == 0 and is_left_side) or (hand_idx == 1 and not is_left_side):
                track_cursor = True
                cur_pt = (cur_x, cur_y)

        if hand_vis > 0.02:
            # Draw true 3D volumetric palm + wrist cuff back-to-front
            for _, poly, rgb in sorted_faces:
                draw.polygon(poly, fill=(rgb[0], rgb[1], rgb[2], int(220 * hand_vis)))
                draw.line(poly + [poly[0]], fill=wire_col, width=max(1, self.ss))
            for f_a, f_b in facet_lines:
                draw.line([f_a, f_b], fill=wire_dim, width=1)

            for fi in range(5):
                press = self.finger_press[hand_idx][fi]
                if fi == 0:
                    base = thumb_base
                    idle_tip = rot_pt(
                        cx - sign * pw * 1.40,
                        cy - ph * 1.00 + math.sin(self.t * 3.0 + hand_idx) * 2.5,
                    )
                else:
                    frac = (fi - 1) / 3.0
                    base = (
                        kn_in[0] + (kn_out[0] - kn_in[0]) * frac,
                        kn_in[1] + (kn_out[1] - kn_in[1]) * frac,
                    )
                    lengths = [0.0, 1.00, 1.12, 1.02, 0.84]
                    flen = h * 0.305 * lengths[fi]
                    ang = (-0.18 + frac * 0.36) * sign
                    unrot_base_x = (cx - sign * pw * 0.65) + ((cx + sign * pw * 0.88) - (cx - sign * pw * 0.65)) * frac
                    unrot_base_y = (cy - ph * 0.72) + ((cy - ph * 0.42) - (cy - ph * 0.72)) * frac
                    idle_tip = rot_pt(
                        unrot_base_x + math.sin(ang) * flen * 0.65 - sign * w * 0.02,
                        unrot_base_y - flen * (0.90 - 0.08 * frac),
                    )

                tip_x, tip_y = idle_tip

                if fist_curl > 0.01:
                    if fi == 0:
                        fold_x, fold_y = rot_pt(cx + sign * pw * 0.12, cy - ph * 0.22)
                    else:
                        fold_x = base[0] + (cx - base[0]) * 0.25
                        fold_y = base[1] + ph * 0.38
                    tip_x = tip_x + (fold_x - tip_x) * fist_curl
                    tip_y = tip_y + (fold_y - tip_y) * fist_curl

                if self.intensity < 0.15 and self.idle_action:
                    env = math.sin(min(1.0, idle_p) * math.pi)
                    if self.idle_action == "PEN_SPIN" and hand_idx == 1 and fi in (1, 2):
                        # Index & middle rhythmically alternate flicking the spinning stylus
                        tip_y += math.sin(self.t * 14.5 + fi * math.pi) * (5.0 * self.ss) * env
                    elif self.idle_action == "PIANO_SCALE":
                        # Active finger aims directly at the exact illuminated keycap (row=2, p_col)!
                        p_hand, p_fi, p_col, p_tap = self._piano_state()
                        if hand_idx == p_hand and fi == p_fi:
                            kx, ky = self._key_pos(2, p_col)
                            tip_x = idle_tip[0] + (kx - idle_tip[0]) * env
                            tip_y = idle_tip[1] + (ky - idle_tip[1]) * env - (1.0 - p_tap) * (10.0 * self.ss) * env
                            press = max(press, p_tap)
                    elif self.idle_action == "ROCK_ON" and hand_idx == 1:
                        if fi in (2, 3):
                            tip_x = base[0] + (cx - base[0]) * 0.25 * env + (idle_tip[0] - base[0]) * (1.0 - env)
                            tip_y = base[1] + (ph * 0.35) * env + (idle_tip[1] - base[1]) * (1.0 - env)
                        elif fi in (1, 4):
                            tip_y -= h * 0.07 * env
                            tip_x += (-1 if fi == 1 else 1) * (6.0 * self.ss) * env
                    elif self.idle_action == "PEACE" and hand_idx == 1:
                        if fi in (3, 4):
                            tip_x = base[0] + (cx - base[0]) * 0.25 * env + (idle_tip[0] - base[0]) * (1.0 - env)
                            tip_y = base[1] + (ph * 0.35) * env + (idle_tip[1] - base[1]) * (1.0 - env)
                        elif fi == 1:
                            tip_x -= 9.0 * self.ss * env
                            tip_y -= h * 0.06 * env
                        elif fi == 2:
                            tip_x += 9.0 * self.ss * env
                            tip_y -= h * 0.06 * env
                    elif self.idle_action == "FINGER_GUNS":
                        # Index (1) straight up/forward, thumb (0) cocked, 2-4 curled!
                        if fi in (2, 3, 4):
                            tip_x = base[0] + (cx - base[0]) * 0.30 * env + (idle_tip[0] - base[0]) * (1.0 - env)
                            tip_y = base[1] + (ph * 0.36) * env + (idle_tip[1] - base[1]) * (1.0 - env)
                        elif fi == 1:
                            tip_y -= h * 0.08 * env
                        elif fi == 0:
                            tip_x -= sign * (8.0 * self.ss) * env
                            tip_y -= (8.0 * self.ss) * env
                    elif self.idle_action == "DRUMMING" and hand_idx == 1 and fi > 0:
                        # Synchronized directly to the exact keycap (row=2, col=12..9)!
                        col_map = {4: 12, 3: 11, 2: 10, 1: 9}
                        kx, ky = self._key_pos(2, col_map[fi])
                        tap = self._drum_finger_tap(fi)
                        tip_x = idle_tip[0] + (kx - idle_tip[0]) * env
                        # Lift finger up between taps, drop cleanly onto keycap at peak tap!
                        tip_y = idle_tip[1] + (ky - idle_tip[1]) * env - (1.0 - tap) * (12.0 * self.ss) * env
                        press = max(press, tap)

                if track_cursor and cur_pt is not None and fist_curl < 0.2:
                    tx_c, ty_c = cur_pt
                    dx_c = tx_c - base[0]
                    dy_c = ty_c - base[1]
                    dist = math.hypot(dx_c, dy_c)
                    max_reach = h * 0.42 if fi == 1 else h * 0.34
                    if dist > max_reach and dist > 1e-4:
                        dx_c = dx_c / dist * max_reach
                        dy_c = dy_c / dist * max_reach
                    weight = (0.78 if fi == 1 else 0.32) * self.cursor_near
                    tip_x = tip_x + ((base[0] + dx_c) - tip_x) * weight
                    tip_y = tip_y + ((base[1] + dy_c) - tip_y) * weight

                tx, ty, has_t = self.finger_targets[hand_idx][fi]
                if has_t > 0.0 and self.intensity > 0.05:
                    blend = min(0.88, 0.35 + 0.55 * press) * self.intensity
                    tip_x = tip_x + (tx - tip_x) * blend
                    tip_y = tip_y + (ty - tip_y) * blend

                tip_y += press * (5.5 * self.ss)

                curl_amt = fist_curl
                if curl_amt > 0.35 and fi > 0:
                    pip_x = base[0] + (tip_x - base[0]) * 0.45
                    pip_y = base[1] - (2.0 * self.ss) * (1.0 - curl_amt)
                else:
                    pip_x = base[0] + (tip_x - base[0]) * 0.46
                    pip_y = base[1] + (tip_y - base[1]) * 0.46 - (6.5 * self.ss) * (1.0 - 0.5 * press)

                draw.line([base, (pip_x, pip_y)], fill=wire_col, width=max(2, self.ss))
                _draw_joint(draw, base, 2.2 * self.ss, (220, 230, 240, int(210 * hand_vis)))
                _draw_joint(
                    draw,
                    (pip_x, pip_y),
                    2.5 * self.ss,
                    (255, 72, 110, int((235 if self.intensity > 0.15 else 175) * hand_vis)),
                )

                if fi > 0 and self.split_amount > 0.12:
                    spread = self.split_amount * (16.0 * self.ss)
                    for si, off in enumerate((-1.0, 0.0, 1.0)):
                        sp = self.sub_press[hand_idx][fi][si]
                        wave = math.sin(self.t * (26.0 + fi * 4.0 + si * 7.0) + hand_idx * 2.0)
                        sx = tip_x + off * spread + wave * (2.5 * self.ss) * self.split_amount
                        sy = tip_y - abs(off) * (3.5 * self.ss) * self.split_amount + sp * (6.0 * self.ss)
                        mid_x = pip_x + (sx - pip_x) * 0.52
                        mid_y = pip_y + (sy - pip_y) * 0.52 - (3.0 * self.ss)

                        alpha = int((130 + 125 * self.split_amount if off != 0.0 else 235) * hand_vis)
                        f_col = (225, 235, 248, alpha)
                        draw.line([(pip_x, pip_y), (mid_x, mid_y), (sx, sy)], fill=f_col, width=max(1, self.ss))
                        _draw_joint(draw, (mid_x, mid_y), 1.8 * self.ss, (255, 72, 110, alpha))
                        tip_r = (2.6 + 1.4 * sp) * self.ss
                        tip_col = (255, 55, 100, int(255 * hand_vis)) if sp > 0.2 else (255, 110, 145, alpha)
                        _draw_joint(draw, (sx, sy), tip_r, tip_col, glow=sp > 0.25)
                else:
                    dip_x = pip_x + (tip_x - pip_x) * 0.54
                    dip_y = pip_y + (tip_y - pip_y) * 0.54 - (2.5 * self.ss) * (1.0 - curl_amt)
                    draw.line([(pip_x, pip_y), (dip_x, dip_y), (tip_x, tip_y)], fill=wire_col, width=max(2, self.ss))
                    _draw_joint(draw, (dip_x, dip_y), 2.0 * self.ss, (255, 82, 120, int(200 * hand_vis)))
                    is_cur_tip = track_cursor and fi == 1
                    tip_r = (3.0 if is_cur_tip else (2.5 + 1.5 * press)) * self.ss
                    tip_col = (
                        (56, 189, 248, int(250 * hand_vis))
                        if is_cur_tip
                        else ((255, 55, 100, int(255 * hand_vis)) if press > 0.2 else (255, 95, 130, int(210 * hand_vis)))
                    )
                    _draw_joint(draw, (tip_x, tip_y), tip_r, tip_col, glow=(press > 0.25 or is_cur_tip))

        if glitch > 0.02:
            _draw_glitch_bars(draw, cx, cy - ph * 0.4, pw * 1.4, glitch, self.ss, self.t)

    def render(self, active: bool, elapsed: float, chars: int, words: list[str]) -> Image.Image:
        img = Image.new("RGBA", (self.sw, self.sh), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img, "RGBA")

        self._draw_header(draw, active, elapsed, chars, words)
        self._draw_keyboard(draw)
        self._draw_hand(draw, 0)
        self._draw_hand(draw, 1)
        self._draw_idle_fx(draw)

        return img.resize((self.w, self.h), Image.Resampling.LANCZOS)


# ---------------------------------------------------------------------------
# Win32 Per-Pixel Alpha Click-Through Layered Window + Smart Z-Order Check
# ---------------------------------------------------------------------------

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

ULW_ALPHA = 0x00000002
AC_SRC_OVER = 0x00
AC_SRC_ALPHA = 0x01
DIB_RGB_COLORS = 0


class POINT(ctypes.Structure):
    _fields_ = [("x", wt.LONG), ("y", wt.LONG)]


class SIZE(ctypes.Structure):
    _fields_ = [("cx", wt.LONG), ("cy", wt.LONG)]


class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [
        ("BlendOp", ctypes.c_byte),
        ("BlendFlags", ctypes.c_byte),
        ("SourceConstantAlpha", ctypes.c_byte),
        ("AlphaFormat", ctypes.c_byte),
    ]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wt.DWORD),
        ("biWidth", wt.LONG),
        ("biHeight", wt.LONG),
        ("biPlanes", wt.WORD),
        ("biBitCount", wt.WORD),
        ("biCompression", wt.DWORD),
        ("biSizeImage", wt.DWORD),
        ("biXPelsPerMeter", wt.LONG),
        ("biYPelsPerMeter", wt.LONG),
        ("biClrUsed", wt.DWORD),
        ("biClrImportant", wt.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", wt.DWORD * 3)]


user32.UpdateLayeredWindow.argtypes = [
    wt.HWND,
    wt.HDC,
    ctypes.POINTER(POINT),
    ctypes.POINTER(SIZE),
    wt.HDC,
    ctypes.POINTER(POINT),
    wt.COLORREF,
    ctypes.POINTER(BLENDFUNCTION),
    wt.DWORD,
]
user32.UpdateLayeredWindow.restype = wt.BOOL
user32.GetDC.argtypes = [wt.HWND]
user32.GetDC.restype = wt.HDC
user32.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
user32.ReleaseDC.restype = ctypes.c_int

gdi32.CreateDIBSection.argtypes = [
    wt.HDC,
    ctypes.POINTER(BITMAPINFO),
    wt.UINT,
    ctypes.POINTER(ctypes.c_void_p),
    wt.HANDLE,
    wt.DWORD,
]
gdi32.CreateDIBSection.restype = wt.HBITMAP
gdi32.CreateCompatibleDC.argtypes = [wt.HDC]
gdi32.CreateCompatibleDC.restype = wt.HDC
gdi32.DeleteDC.argtypes = [wt.HDC]
gdi32.DeleteDC.restype = wt.BOOL
gdi32.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
gdi32.SelectObject.restype = wt.HGDIOBJ
gdi32.DeleteObject.argtypes = [wt.HGDIOBJ]
gdi32.DeleteObject.restype = wt.BOOL


def pil_to_premultiplied_bgra(img: Image.Image) -> bytes:
    rgba = img.convert("RGBA")
    r, g, b, a = rgba.split()
    r_p = ImageChops.multiply(r, a)
    g_p = ImageChops.multiply(g, a)
    b_p = ImageChops.multiply(b, a)
    bgra = Image.merge("RGBA", (b_p, g_p, r_p, a))
    return bgra.tobytes()


def find_antigravity_window() -> tuple[int | None, tuple[int, int, int, int] | None, bool]:
    fg = win32gui.GetForegroundWindow()
    found: list[tuple[int, tuple[int, int, int, int], bool]] = []

    def enum_cb(hwnd, _):
        if not win32gui.IsWindowVisible(hwnd) or win32gui.IsIconic(hwnd):
            return
        if win32gui.GetClassName(hwnd) != "Chrome_WidgetWin_1":
            return
        try:
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            if psutil.Process(pid).name().lower() != "antigravity.exe":
                return
        except Exception:
            return
        rect = win32gui.GetWindowRect(hwnd)
        if (rect[2] - rect[0]) < 400 or (rect[3] - rect[1]) < 300:
            return
        found.append((hwnd, rect, hwnd == fg))

    try:
        win32gui.EnumWindows(enum_cb, None)
    except Exception:
        return None, None, False

    if not found:
        return None, None, False
    for item in found:
        if item[2]:
            return item
    return found[0]


def is_rect_occluded_above(target_hwnd: int, box: tuple[int, int, int, int], ignore_hwnds: set[int]) -> bool:
    bx1, by1, bx2, by2 = box
    box_area = max(1, (bx2 - bx1) * (by2 - by1))
    hwnd = win32gui.GetWindow(target_hwnd, win32con.GW_HWNDPREV)
    while hwnd:
        if hwnd not in ignore_hwnds and win32gui.IsWindowVisible(hwnd) and not win32gui.IsIconic(hwnd):
            ex = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
            if not (ex & win32con.WS_EX_TOOLWINDOW) and not (ex & win32con.WS_EX_TRANSPARENT):
                cls = win32gui.GetClassName(hwnd)
                if cls not in ("Shell_TrayWnd", "Shell_SecondaryTrayWnd", "Progman", "WorkerW", "Windows.UI.Core.CoreWindow"):
                    try:
                        rx1, ry1, rx2, ry2 = win32gui.GetWindowRect(hwnd)
                        ix1, iy1 = max(bx1, rx1), max(by1, ry1)
                        ix2, iy2 = min(bx2, rx2), min(by2, ry2)
                        if ix2 > ix1 and iy2 > iy1:
                            if ((ix2 - ix1) * (iy2 - iy1)) / box_area > 0.35:
                                return True
                    except Exception:
                        pass
        hwnd = win32gui.GetWindow(hwnd, win32con.GW_HWNDPREV)
    return False


user32.GetDpiForWindow.argtypes = [wt.HWND]
user32.GetDpiForWindow.restype = wt.UINT


def get_client_bounds_and_dpi(hwnd: int) -> tuple[tuple[int, int, int, int], float]:
    """Return exact screen-space client rect (left, top, right, bottom) and DPI scale for hwnd."""
    try:
        cl, ct, cr, cb = win32gui.GetClientRect(hwnd)
        sx, sy = win32gui.ClientToScreen(hwnd, (0, 0))
        rect = (sx + cl, sy + ct, sx + cr, sy + cb)
    except Exception:
        l, t, r, b = win32gui.GetWindowRect(hwnd)
        rect = (l + 8 if l < 0 else l, t + 8 if t < 0 else t, r - 8 if l < 0 else r, b - 8 if t < 0 else b)
    try:
        dpi = user32.GetDpiForWindow(hwnd)
        dpi_scale = max(0.75, min(2.5, dpi / 96.0)) if dpi else 1.0
    except Exception:
        dpi_scale = 1.0
    return rect, dpi_scale


def compute_layout_metrics(left: int, top: int, right: int, bottom: int, dpi: float) -> dict[str, float]:
    """Estimate Antigravity UI landmarks adaptively for any monitor resolution & DPI."""
    win_w = max(1, right - left)
    win_h = max(1, bottom - top)
    # Left sidebar collapses on very narrow windows
    sidebar_w = (260.0 * dpi) if win_w > (980.0 * dpi) else 0.0
    chat_left = left + sidebar_w
    chat_w = max(200.0, right - chat_left)
    chat_cx = chat_left + chat_w * 0.5
    input_half = min(382.0 * dpi, chat_w * 0.43)
    return {
        "win_w": float(win_w),
        "win_h": float(win_h),
        "sidebar_w": sidebar_w,
        "chat_cx": chat_cx,
        "input_left": chat_cx - input_half,
        "input_right": chat_cx + input_half,
    }


def compute_widget_pos(
    left: int, top: int, right: int, bottom: int, w: int, h: int, cfg: dict, dpi: float
) -> tuple[int, int]:
    """Place main overlay next to the chat input on wide monitors, clamped cleanly on smaller ones."""
    m = compute_layout_metrics(left, top, right, bottom, dpi)
    free_right = right - m["input_right"]
    pad = int(12 * dpi)

    if cfg.get("auto_position", True):
        if free_right >= w + pad * 2:
            # Sit snugly right next to the chat input box
            x = int(m["input_right"] + pad)
        else:
            # Smaller monitor / narrow window: tuck cleanly into bottom-right corner
            x = int(right - w - pad)
        y = int(bottom - int(cfg.get("margin_bottom", 26) * dpi) - h)
    else:
        x = int(right - int(cfg.get("margin_right", 152) * dpi) - w)
        y = int(bottom - int(cfg.get("margin_bottom", 26) * dpi) - h)

    # Never clip outside the Antigravity window bounds
    x = max(left + 6, min(right - w - 6, x))
    y = max(top + 6, min(bottom - h - 6, y))
    return x, y


def compute_roam_coords(
    spot_name: str, left: int, top: int, right: int, bottom: int, size: int, dpi: float
) -> tuple[int, int]:
    m = compute_layout_metrics(left, top, right, bottom, dpi)
    win_h = m["win_h"]
    if spot_name == "SETTINGS":
        # Gear center in SPIN_GEAR is at (+0.28*size, +0.82*size)
        gear_x = left + 28 * dpi
        gear_y = bottom - 26 * dpi
        rx = int(gear_x - 0.28 * size)
        ry = int(gear_y - 0.82 * size)
    elif spot_name == "INPUT_SNOW":
        rx = int(m["chat_cx"] - size * 0.5)
        ry = int(bottom - size - 78 * dpi)
    elif spot_name == "PLUS_BTN":
        rx = int(m["input_left"] - size * 0.12)
        ry = int(bottom - size - 14 * dpi)
    elif spot_name == "SIDEBAR_EDGE":
        rx = int(left + max(20 * dpi, m["sidebar_w"] - 18 * dpi))
        ry = int(top + win_h * 0.42)
    elif spot_name == "TOP_RIGHT":
        rx = int(right - size - 70 * dpi)
        ry = int(top + 24 * dpi)
    elif spot_name == "CHAT_SCAN":
        rx = int(min(right - size - 10, m["input_right"] - size * 0.25))
        ry = int(top + win_h * 0.36)
    else:
        rx, ry = left + 20, bottom - size - 20

    # Clamp safely (allow slight left overhang only for SETTINGS so gear stays centered)
    min_x = left - int(24 * dpi) if spot_name == "SETTINGS" else left + 4
    rx = max(min_x, min(right - size - 4, rx))
    ry = max(top + 4, min(bottom - size - 4, ry))
    return rx, ry


class LayeredOverlay:
    def __init__(self, width: int, height: int, class_name: str) -> None:
        self.w = width
        self.h = height
        self.visible = False

        wc = win32gui.WNDCLASS()
        wc.hInstance = win32gui.GetModuleHandle(None)
        wc.lpszClassName = class_name
        wc.lpfnWndProc = self._wnd_proc
        try:
            win32gui.RegisterClass(wc)
        except Exception:
            pass

        ex_style = (
            win32con.WS_EX_LAYERED
            | win32con.WS_EX_TRANSPARENT
            | win32con.WS_EX_TOPMOST
            | win32con.WS_EX_TOOLWINDOW
            | win32con.WS_EX_NOACTIVATE
        )
        self.hwnd = win32gui.CreateWindowEx(
            ex_style,
            wc.lpszClassName,
            class_name,
            win32con.WS_POPUP,
            0,
            0,
            self.w,
            self.h,
            0,
            0,
            wc.hInstance,
            None,
        )

        self.screen_dc = user32.GetDC(0)
        self.mem_dc = gdi32.CreateCompatibleDC(self.screen_dc)

        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = self.w
        bmi.bmiHeader.biHeight = -self.h
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0

        self.bits_ptr = ctypes.c_void_p()
        self.hbitmap = gdi32.CreateDIBSection(
            self.mem_dc,
            ctypes.byref(bmi),
            DIB_RGB_COLORS,
            ctypes.byref(self.bits_ptr),
            None,
            0,
        )
        self.old_bmp = gdi32.SelectObject(self.mem_dc, self.hbitmap)

    def _wnd_proc(self, hwnd, msg, wparam, lparam):
        if msg == win32con.WM_DESTROY:
            win32gui.PostQuitMessage(0)
            return 0
        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)

    def show(self) -> None:
        if not self.visible:
            win32gui.ShowWindow(self.hwnd, win32con.SW_SHOWNA)
            self.visible = True

    def hide(self) -> None:
        if self.visible:
            win32gui.ShowWindow(self.hwnd, win32con.SW_HIDE)
            self.visible = False

    def update_frame(self, img: Image.Image, x: int, y: int, master_alpha: float) -> None:
        raw = pil_to_premultiplied_bgra(img)
        ctypes.memmove(self.bits_ptr, raw, len(raw))

        pt_dst = POINT(x, y)
        pt_src = POINT(0, 0)
        sz = SIZE(self.w, self.h)
        blend = BLENDFUNCTION(
            AC_SRC_OVER,
            0,
            max(0, min(255, int(255 * master_alpha))),
            AC_SRC_ALPHA,
        )
        user32.UpdateLayeredWindow(
            self.hwnd,
            self.screen_dc,
            ctypes.byref(pt_dst),
            ctypes.byref(sz),
            self.mem_dc,
            ctypes.byref(pt_src),
            0,
            ctypes.byref(blend),
            ULW_ALPHA,
        )

    def cleanup(self) -> None:
        try:
            gdi32.SelectObject(self.mem_dc, self.old_bmp)
            gdi32.DeleteObject(self.hbitmap)
            gdi32.DeleteDC(self.mem_dc)
            user32.ReleaseDC(0, self.screen_dc)
            win32gui.DestroyWindow(self.hwnd)
        except Exception:
            pass


def main() -> None:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            user32.SetProcessDPIAware()
        except Exception:
            pass

    cfg = load_config()
    demo_mode = "--demo" in sys.argv
    showcase_mode = "--showcase" in sys.argv
    showcase_queue: deque = deque()
    showcase_t = 0.0
    if showcase_mode:
        showcase_queue.append(("ACTIVE", None, 5.0))
        for name, _ in IDLE_ACTIONS:
            if name != "ROAM_UI":
                showcase_queue.append(("IDLE", name, 4.8))
        for spot in ROAM_SPOTS:
            showcase_queue.append(("ROAM", spot, 5.0))

    state = ActivityState()
    stop_event = threading.Event()
    watcher = ActivityWatcher(state, stop_event)
    watcher.start()

    w, h = int(cfg["width"]), int(cfg["height"])
    roam_size = 152
    renderer = CyberHandsRenderer(w, h)
    roam_renderer = RoamHandRenderer(roam_size)

    overlay = LayeredOverlay(w, h, "AntigravityCyberHandsOverlay")
    roam_overlay = LayeredOverlay(roam_size, roam_size, "AntigravityCyberRoamHand")
    own_hwnds = {overlay.hwnd, roam_overlay.hwnd}

    fps = max(15, min(60, int(cfg.get("fps", 45))))
    frame_dt = 1.0 / fps
    last_time = time.monotonic()
    last_win_check = 0.0
    last_cfg_check = 0.0
    cfg_mtime = CONFIG_PATH.stat().st_mtime if CONFIG_PATH.exists() else 0.0

    agy_hwnd: int | None = None
    agy_rect: tuple[int, int, int, int] | None = None
    agy_dpi = 1.0
    agy_fg = False
    occluded = False

    prev_cur: tuple[int, int] | None = None

    try:
        while True:
            win32gui.PumpWaitingMessages()

            now = time.monotonic()
            dt = min(0.1, now - last_time)
            last_time = now

            if now - last_cfg_check > 1.5:
                last_cfg_check = now
                try:
                    m = CONFIG_PATH.stat().st_mtime
                    if m != cfg_mtime:
                        cfg_mtime = m
                        cfg = load_config()
                except Exception:
                    pass

            if now - last_win_check > 0.10:
                last_win_check = now
                agy_hwnd, _, agy_fg = find_antigravity_window()
                if agy_hwnd:
                    agy_rect, agy_dpi = get_client_bounds_and_dpi(agy_hwnd)
                    l0, t0, r0, b0 = agy_rect
                    wx, wy = compute_widget_pos(l0, t0, r0, b0, w, h, cfg, agy_dpi)
                    occluded = is_rect_occluded_above(agy_hwnd, (wx, wy, wx + w, wy + h), own_hwnds)
                else:
                    agy_rect = None
                    occluded = True

            active, elapsed, chars, words, run_epoch = state.snapshot()
            if demo_mode:
                active = True
                elapsed = now % 60.0

            if showcase_queue:
                sc_type, sc_val, sc_dur = showcase_queue[0]
                if showcase_t == 0.0:
                    if sc_type == "IDLE":
                        renderer.intensity = 0.0
                        renderer.idle_action = sc_val
                        renderer.idle_action_dur = sc_dur
                        renderer.idle_action_t = 0.0
                        renderer.roam_spot = None
                    elif sc_type == "ROAM":
                        renderer.intensity = 0.0
                        renderer.idle_action = "ROAM_UI"
                        renderer.idle_action_dur = sc_dur
                        renderer.idle_action_t = 0.0
                        renderer.roam_spot = sc_val
                if sc_type == "ACTIVE":
                    active = True
                    elapsed = showcase_t
                else:
                    active = False
                showcase_t += dt
                if showcase_t >= sc_dur:
                    showcase_queue.popleft()
                    showcase_t = 0.0
                    renderer.idle_action = None
                    renderer.roam_spot = None

            should_show = (agy_rect is not None) and (not occluded)
            if should_show and cfg.get("hide_when_unfocused", False) and not agy_fg:
                should_show = False
            if should_show and not cfg.get("always_visible_in_idle", True) and not active and renderer.intensity < 0.02:
                should_show = False

            if not should_show:
                overlay.hide()
                roam_overlay.hide()
                # Sleep longer (0.6s) when Antigravity isn't even open -> ~0% CPU in background!
                time.sleep(0.6 if agy_rect is None else 0.10)
                continue

            left_edge, top_edge, right_edge, bottom_edge = agy_rect  # type: ignore[misc]
            x, y = compute_widget_pos(left_edge, top_edge, right_edge, bottom_edge, w, h, cfg, agy_dpi)

            try:
                cx_scr, cy_scr = win32gui.GetCursorPos()
                speed = 0.0
                if prev_cur is not None and dt > 1e-4:
                    speed = math.hypot(cx_scr - prev_cur[0], cy_scr - prev_cur[1]) / dt
                prev_cur = (cx_scr, cy_scr)
                renderer.update_cursor(cx_scr - x, cy_scr - y, speed, active)
            except Exception:
                pass

            renderer.step(dt, active, run_epoch)
            img = renderer.render(active, elapsed, chars, words)

            base_op = float(cfg.get("opacity", 0.96))
            idle_op = float(cfg.get("idle_opacity", 0.68))
            trick_boost = 0.24 if ((renderer.idle_action is not None or renderer.cursor_near > 0.2 or renderer.flinch_timer > 0) and not active) else 0.0
            alpha = min(base_op, idle_op + trick_boost + (base_op - idle_op) * renderer.intensity)

            overlay.show()
            overlay.update_frame(img, x, y, alpha)

            if (
                not active
                and renderer.intensity < 0.15
                and renderer.idle_action == "ROAM_UI"
                and renderer.roam_spot is not None
            ):
                spot_name, detach_idx, mode = renderer.roam_spot
                roam_p = renderer.idle_action_t / max(0.01, renderer.idle_action_dur)
                if 0.08 <= roam_p <= 0.92:
                    rx, ry = compute_roam_coords(spot_name, left_edge, top_edge, right_edge, bottom_edge, roam_size, agy_dpi)
                    roam_img = roam_renderer.render(detach_idx, mode, roam_p, renderer.t)
                    roam_overlay.show()
                    roam_overlay.update_frame(roam_img, rx, ry, min(base_op, 0.92))
                else:
                    roam_overlay.hide()
            else:
                roam_overlay.hide()

            sleep_for = frame_dt - (time.monotonic() - now)
            if sleep_for > 0.001:
                time.sleep(sleep_for)
    except KeyboardInterrupt:
        pass
    finally:
        stop_event.set()
        overlay.cleanup()
        roam_overlay.cleanup()


if __name__ == "__main__":
    main()
