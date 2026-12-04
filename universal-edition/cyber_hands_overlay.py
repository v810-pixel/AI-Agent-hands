"""Cyber Hands Overlay — Universal Edition (Windows).

Transparent, click-through, per-pixel alpha Win32 overlay with Ghost-in-the-Shell
style wireframe cyber hands, splitting fingers on fast typing, glowing keycap
legends, interactive mouse reactions, and 8 organic idle animations.

Works with any client (VS Code, Cursor, browsers, chat apps, or standalone on
the desktop) without Antigravity-specific UI roaming.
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
from collections import deque
from pathlib import Path

import psutil
import win32con
import win32gui
import win32process
from PIL import Image, ImageChops, ImageDraw, ImageFont

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"

DEFAULT_CONFIG = {
    "width": 290,
    "height": 156,
    "margin_right": 36,
    "margin_bottom": 48,
    "fps": 45,
    "opacity": 0.96,
    "target_process": "",
    "hide_when_unfocused": False,
    "always_visible_in_idle": True,
    "idle_opacity": 0.68,
    "activity_mode": "keyboard",  # "keyboard" | "watch_file" | "demo"
    "watch_file": "",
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
# Universal Activity Tracker (Keyboard Activity / Watch File / Demo)
# ---------------------------------------------------------------------------

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)


class ActivityState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.active_until = 0.0
        self.run_epoch = 0
        self.chars_typed = 0
        self.typing_elapsed = 0.0
        self.recent_words: list[str] = []
        self._burst_start: float | None = None

    def register_activity(self, char_delta: int = 1, words: list[str] | None = None, hold_sec: float = 1.4) -> None:
        now = time.monotonic()
        with self.lock:
            if now >= self.active_until:
                self.run_epoch += 1
                self._burst_start = now
                self.chars_typed = 0
                self.typing_elapsed = 0.0
                self.recent_words.clear()
            self.active_until = max(self.active_until, now + hold_sec)
            self.chars_typed += max(0, char_delta)
            if self._burst_start is not None:
                self.typing_elapsed = now - self._burst_start
            if words:
                self.recent_words = (self.recent_words + words)[-10:]

    def snapshot(self) -> tuple[bool, float, int, list[str], int]:
        now = time.monotonic()
        with self.lock:
            active = now < self.active_until
            elapsed = (
                (now - self._burst_start)
                if (active and self._burst_start is not None)
                else self.typing_elapsed
            )
            return active, elapsed, self.chars_typed, list(self.recent_words), self.run_epoch


class UniversalWatcher(threading.Thread):
    """Monitors either live keyboard typing or a user-specified log/transcript file."""

    # Standard printable/navigation virtual keys (A-Z, 0-9, Space, Enter, Backspace, punctuation)
    WATCH_VKS = (
        list(range(0x30, 0x3A))
        + list(range(0x41, 0x5B))
        + [0x08, 0x0D, 0x20, 0xBA, 0xBB, 0xBC, 0xBD, 0xBE, 0xBF, 0xDB, 0xDC, 0xDD, 0xDE]
    )

    def __init__(self, state: ActivityState, cfg_ref: list[dict], stop_event: threading.Event) -> None:
        super().__init__(daemon=True)
        self.state = state
        self.cfg_ref = cfg_ref
        self.stop_event = stop_event
        self._prev_file_size: int | None = None
        self._prev_down: dict[int, bool] = {}

    def _poll_keyboard(self) -> None:
        pressed_count = 0
        for vk in self.WATCH_VKS:
            down = bool(user32.GetAsyncKeyState(vk) & 0x8000)
            was_down = self._prev_down.get(vk, False)
            self._prev_down[vk] = down
            if down and not was_down:
                pressed_count += 1
        if pressed_count > 0:
            self.state.register_activity(char_delta=pressed_count, hold_sec=1.35)

    def _poll_watch_file(self, path_str: str) -> None:
        if not path_str:
            return
        p = Path(path_str).expanduser()
        if not p.exists() or not p.is_file():
            return
        try:
            size = p.stat().st_size
            if self._prev_file_size is None:
                self._prev_file_size = size
                return
            if size > self._prev_file_size:
                delta = size - self._prev_file_size
                self._prev_file_size = size
                read_len = min(delta, 4096)
                with p.open("rb") as f:
                    f.seek(max(0, size - read_len))
                    chunk = f.read(read_len).decode("utf-8", errors="ignore")
                words = [w.upper() for w in re.findall(r"[A-Za-z0-9_]{3,14}", chunk)]
                self.state.register_activity(char_delta=min(delta, 1800), words=words[-6:], hold_sec=2.0)
            elif size < self._prev_file_size:
                self._prev_file_size = size
        except Exception:
            pass

    def run(self) -> None:
        tick = 0
        while not self.stop_event.is_set():
            cfg = self.cfg_ref[0]
            mode = str(cfg.get("activity_mode", "keyboard")).lower()
            if mode == "keyboard":
                self._poll_keyboard()
                self.stop_event.wait(0.03)
            elif mode == "watch_file":
                self._poll_watch_file(str(cfg.get("watch_file", "")))
                self.stop_event.wait(0.25)
            else:
                self.stop_event.wait(0.25)
            tick += 1


# ---------------------------------------------------------------------------
# Constants & Renderer (8 Organic Idle Animations, No UI Roaming)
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

# 8 organic idle animations — strict 5-step anti-repeat cooldown
IDLE_ACTIONS = [
    ("PEN_SPIN", 4.6),
    ("PIANO_SCALE", 4.4),
    ("DRUMMING", 4.8),
    ("ROCK_ON", 3.8),
    ("PEACE", 3.6),
    ("FINGER_GUNS", 3.8),
    ("STRETCH", 3.5),
    ("SHAKE_OUT", 3.2),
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
    """Build a 2-segment 3D cybernetic palm + wrist cuff, rotate in 3D, and project to 2D."""
    cp, sp = math.cos(pitch), math.sin(pitch)
    cyw, syw = math.cos(yaw), math.sin(yaw)
    cr, sr = math.cos(roll), math.sin(roll)

    def xform(vx: float, vy: float, vz: float) -> tuple[float, float, float]:
        x1 = vx * cr - vz * sr
        z1 = vx * sr + vz * cr
        y1 = vy
        y2 = y1 * cp - z1 * sp
        z2 = y1 * sp + z1 * cp
        x2 = x1
        x3 = x2 * cyw - y2 * syw
        y3 = x2 * syw + y2 * cyw
        z3 = z2
        return x3, y3, z3

    def proj(pt: tuple[float, float, float]) -> tuple[float, float, float]:
        x, y, z = pt
        cam_dist = 4.6
        depth = cam_dist - z * 0.85 + y * 0.55
        persp = cam_dist / max(1.8, depth)
        sx = cx + x * scale_x * persp
        sy = cy - (y * 0.86 + z * 0.44) * scale_y * persp
        return sx, sy, depth

    palm_v = [
        (-0.62 * sign,  0.78,  0.26),
        ( 0.84 * sign,  0.50,  0.22),
        ( 0.72 * sign, -0.58,  0.24),
        (-0.56 * sign, -0.50,  0.26),
        (-0.54 * sign,  0.72, -0.24),
        ( 0.76 * sign,  0.46, -0.24),
        ( 0.64 * sign, -0.54, -0.24),
        (-0.48 * sign, -0.46, -0.24),
    ]
    cuff_v = [
        (-0.48 * sign, -0.56,  0.21),
        ( 0.62 * sign, -0.64,  0.20),
        ( 0.52 * sign, -1.04,  0.18),
        (-0.42 * sign, -0.96,  0.19),
        (-0.42 * sign, -0.54, -0.21),
        ( 0.56 * sign, -0.62, -0.21),
        ( 0.46 * sign, -1.00, -0.21),
        (-0.36 * sign, -0.92, -0.21),
    ]

    pts_2d = [proj(xform(*v)) for v in (palm_v + cuff_v)]
    face_defs = [
        ([12, 13, 14, 15], (10, 12, 17)),
        ([11, 10, 14, 15], (12, 15, 21)),
        ([8, 11, 15, 12],  (16, 20, 28)),
        ([9, 10, 14, 13],  (14, 18, 25)),
        ([8, 9, 10, 11],   (22, 27, 36)),
        ([4, 5, 6, 7],     (10, 12, 17)),
        ([3, 2, 6, 7],     (13, 16, 23)),
        ([0, 3, 7, 4],     (17, 22, 31)),
        ([1, 2, 6, 5],     (15, 19, 27)),
        ([0, 1, 5, 4],     (20, 26, 36)),
        ([0, 1, 2, 3],     (26, 32, 43)),
    ]

    sorted_faces = []
    for idxs, rgb in face_defs:
        avg_d = sum(pts_2d[i][2] for i in idxs) / len(idxs)
        poly = [(pts_2d[i][0], pts_2d[i][1]) for i in idxs]
        sorted_faces.append((avg_d, poly, rgb))
    sorted_faces.sort(key=lambda item: item[0], reverse=True)

    kn_in_2d = (pts_2d[0][0], pts_2d[0][1])
    kn_out_2d = (pts_2d[1][0], pts_2d[1][1])
    tb_p = proj(xform(-0.62 * sign, 0.16, 0.04))
    thumb_base_2d = (tb_p[0], tb_p[1])

    facet_lines_2d: list[tuple[tuple[float, float], tuple[float, float]]] = []
    for frac in (0.30, 0.62):
        t0 = (pts_2d[0][0] + (pts_2d[1][0] - pts_2d[0][0]) * frac, pts_2d[0][1] + (pts_2d[1][1] - pts_2d[0][1]) * frac)
        b0 = (pts_2d[3][0] + (pts_2d[2][0] - pts_2d[3][0]) * frac, pts_2d[3][1] + (pts_2d[2][1] - pts_2d[3][1]) * frac)
        facet_lines_2d.append((t0, b0))
    m_in = ((pts_2d[0][0] + pts_2d[3][0]) * 0.5, (pts_2d[0][1] + pts_2d[3][1]) * 0.5)
    m_out = ((pts_2d[1][0] + pts_2d[2][0]) * 0.5, (pts_2d[1][1] + pts_2d[2][1]) * 0.5)
    facet_lines_2d.append((m_in, m_out))

    return sorted_faces, kn_in_2d, kn_out_2d, thumb_base_2d, facet_lines_2d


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

        self.idle_seconds = 0.0
        self.next_idle_trigger = 8.0
        self.idle_action: str | None = None
        self.idle_action_t = 0.0
        self.idle_action_dur = 0.0
        self.recent_actions: deque[str] = deque(maxlen=5)
        self._pen_pivot: tuple[float, float] = (self.sw * 0.72, self.sh * 0.56)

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

    def _drum_finger_tap(self, fi: int) -> float:
        u = (self.idle_action_t * 1.45 - (4 - fi) * 0.16) % 1.0
        if 0.0 <= u < 0.24:
            return math.sin((u / 0.24) * math.pi)
        return 0.0

    def _piano_state(self) -> tuple[int, int, int, float]:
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
        else:
            if self.cursor_near < 0.25 and self.flinch_timer <= 0.0:
                self.idle_seconds += dt
            if self.idle_action is not None:
                self.idle_action_t += dt
                if self.idle_action == "DRUMMING":
                    col_map = {4: 12, 3: 11, 2: 10, 1: 9}
                    for fi, col in col_map.items():
                        tap = self._drum_finger_tap(fi)
                        if tap > 0.72:
                            self.keys[2][col][0] = max(self.keys[2][col][0], tap)
                            self.keys[2][col][1] = (56, 189, 248)
                elif self.idle_action == "PIANO_SCALE":
                    _, _, p_col, p_tap = self._piano_state()
                    if p_tap > 0.45:
                        self.keys[2][p_col][0] = max(self.keys[2][p_col][0], p_tap)
                        self.keys[2][p_col][1] = KEY_PALETTE[p_col % len(KEY_PALETTE)]
                if self.idle_action_t >= self.idle_action_dur:
                    self.idle_action = None
                    self.idle_action_t = 0.0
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
        # Clean left-aligned status label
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
        if self.idle_action is None or self.intensity > 0.15:
            return
        w, h = self.sw, self.sh
        p = self.idle_action_t / max(0.01, self.idle_action_dur)

        if self.idle_action == "PEN_SPIN":
            vis = min(_smoothstep(0.05, 0.16, p), 1.0 - _smoothstep(0.84, 0.96, p))
            if vis > 0.02:
                px, py = self._pen_pivot
                ang = self.t * 14.5
                half_len = 28.0 * self.ss
                for k in (3, 2, 1):
                    ta = ang - k * 0.24
                    dx, dy = math.cos(ta) * half_len, math.sin(ta) * half_len
                    draw.line([(px - dx, py - dy), (px + dx, py + dy)], fill=(56, 189, 248, int((95 // k) * vis)), width=max(2, self.ss))
                dx, dy = math.cos(ang) * half_len, math.sin(ang) * half_len
                draw.line([(px - dx, py - dy), (px + dx, py + dy)], fill=(225, 240, 255, int(245 * vis)), width=max(2, self.ss + 1))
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

        breath_y = math.sin(self.t * 2.2 + hand_idx * 1.4) * (2.2 * self.ss)
        jitter_x = math.sin(self.t * 17.0 + hand_idx * 3.1) * (4.0 * self.ss) * self.intensity
        jitter_y = math.cos(self.t * 13.0 + hand_idx * 2.3) * (3.0 * self.ss) * self.intensity

        idle_dx = 0.0
        idle_dy = 0.0
        fist_curl = 0.0
        hand_rot = 0.0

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
                p_hand, _, p_col, _ = self._piano_state()
                if hand_idx == p_hand:
                    kx, _ = self._key_pos(2, p_col)
                    base_cx = w * 0.5 + sign * (w * 0.24)
                    idle_dx = (kx - base_cx) * 0.45 * env
                    idle_dy = -h * 0.03 * env
                    hand_rot = ((kx - base_cx) / (w * 0.35)) * 0.14 * env
            elif self.idle_action == "SHAKE_OUT":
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

        wire_col = (210, 224, 238, 225)
        wire_dim = (135, 152, 172, 155)

        track_cursor = False
        cur_pt: tuple[float, float] | None = None
        if self.cursor_local is not None and self.cursor_near > 0.05 and self.intensity < 0.15 and self.flinch_timer <= 0.0:
            cur_x, cur_y = self.cursor_local
            is_left_side = cur_x < w * 0.5
            if (hand_idx == 0 and is_left_side) or (hand_idx == 1 and not is_left_side):
                track_cursor = True
                cur_pt = (cur_x, cur_y)

        for _, poly, rgb in sorted_faces:
            draw.polygon(poly, fill=(rgb[0], rgb[1], rgb[2], 220))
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
                    tip_y += math.sin(self.t * 14.5 + fi * math.pi) * (5.0 * self.ss) * env
                elif self.idle_action == "PIANO_SCALE":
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
                    if fi in (2, 3, 4):
                        tip_x = base[0] + (cx - base[0]) * 0.30 * env + (idle_tip[0] - base[0]) * (1.0 - env)
                        tip_y = base[1] + (ph * 0.36) * env + (idle_tip[1] - base[1]) * (1.0 - env)
                    elif fi == 1:
                        tip_y -= h * 0.08 * env
                    elif fi == 0:
                        tip_x -= sign * (8.0 * self.ss) * env
                        tip_y -= (8.0 * self.ss) * env
                elif self.idle_action == "DRUMMING" and hand_idx == 1 and fi > 0:
                    col_map = {4: 12, 3: 11, 2: 10, 1: 9}
                    kx, ky = self._key_pos(2, col_map[fi])
                    tap = self._drum_finger_tap(fi)
                    tip_x = idle_tip[0] + (kx - idle_tip[0]) * env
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

            if fist_curl > 0.35 and fi > 0:
                pip_x = base[0] + (tip_x - base[0]) * 0.45
                pip_y = base[1] - (2.0 * self.ss) * (1.0 - fist_curl)
            else:
                pip_x = base[0] + (tip_x - base[0]) * 0.46
                pip_y = base[1] + (tip_y - base[1]) * 0.46 - (6.5 * self.ss) * (1.0 - 0.5 * press)

            draw.line([base, (pip_x, pip_y)], fill=wire_col, width=max(2, self.ss))
            _draw_joint(draw, base, 2.2 * self.ss, (220, 230, 240, 210))
            _draw_joint(draw, (pip_x, pip_y), 2.5 * self.ss, (255, 72, 110, 235 if self.intensity > 0.15 else 175))

            if fi > 0 and self.split_amount > 0.12:
                spread = self.split_amount * (16.0 * self.ss)
                for si, off in enumerate((-1.0, 0.0, 1.0)):
                    sp = self.sub_press[hand_idx][fi][si]
                    wave = math.sin(self.t * (26.0 + fi * 4.0 + si * 7.0) + hand_idx * 2.0)
                    sx = tip_x + off * spread + wave * (2.5 * self.ss) * self.split_amount
                    sy = tip_y - abs(off) * (3.5 * self.ss) * self.split_amount + sp * (6.0 * self.ss)
                    mid_x = pip_x + (sx - pip_x) * 0.52
                    mid_y = pip_y + (sy - pip_y) * 0.52 - (3.0 * self.ss)

                    alpha = int(130 + 125 * self.split_amount) if off != 0.0 else 235
                    f_col = (225, 235, 248, alpha)
                    draw.line([(pip_x, pip_y), (mid_x, mid_y), (sx, sy)], fill=f_col, width=max(1, self.ss))
                    _draw_joint(draw, (mid_x, mid_y), 1.8 * self.ss, (255, 72, 110, alpha))
                    tip_r = (2.6 + 1.4 * sp) * self.ss
                    tip_col = (255, 55, 100, 255) if sp > 0.2 else (255, 110, 145, alpha)
                    _draw_joint(draw, (sx, sy), tip_r, tip_col, glow=sp > 0.25)
            else:
                dip_x = pip_x + (tip_x - pip_x) * 0.54
                dip_y = pip_y + (tip_y - pip_y) * 0.54 - (2.5 * self.ss) * (1.0 - fist_curl)
                draw.line([(pip_x, pip_y), (dip_x, dip_y), (tip_x, tip_y)], fill=wire_col, width=max(2, self.ss))
                _draw_joint(draw, (dip_x, dip_y), 2.0 * self.ss, (255, 82, 120, 200))
                is_cur_tip = track_cursor and fi == 1
                tip_r = (3.0 if is_cur_tip else (2.5 + 1.5 * press)) * self.ss
                tip_col = (
                    (56, 189, 248, 250)
                    if is_cur_tip
                    else ((255, 55, 100, 255) if press > 0.2 else (255, 95, 130, 210))
                )
                _draw_joint(draw, (tip_x, tip_y), tip_r, tip_col, glow=(press > 0.25 or is_cur_tip))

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
# Win32 Per-Pixel Alpha Click-Through Layered Window
# ---------------------------------------------------------------------------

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


user32.GetDpiForWindow.argtypes = [wt.HWND]
user32.GetDpiForWindow.restype = wt.UINT


def get_client_bounds_and_dpi(hwnd: int | None, fallback_rect: tuple[int, int, int, int]) -> tuple[tuple[int, int, int, int], float]:
    if not hwnd:
        return fallback_rect, 1.0
    try:
        cl, ct, cr, cb = win32gui.GetClientRect(hwnd)
        sx, sy = win32gui.ClientToScreen(hwnd, (0, 0))
        rect = (sx + cl, sy + ct, sx + cr, sy + cb)
    except Exception:
        l, t, r, b = fallback_rect
        rect = (l + 8 if l < 0 else l, t + 8 if t < 0 else t, r - 8 if l < 0 else r, b - 8 if t < 0 else b)
    try:
        dpi = user32.GetDpiForWindow(hwnd)
        dpi_scale = max(0.75, min(2.5, dpi / 96.0)) if dpi else 1.0
    except Exception:
        dpi_scale = 1.0
    return rect, dpi_scale


def pil_to_premultiplied_bgra(img: Image.Image) -> bytes:
    rgba = img.convert("RGBA")
    r, g, b, a = rgba.split()
    r_p = ImageChops.multiply(r, a)
    g_p = ImageChops.multiply(g, a)
    b_p = ImageChops.multiply(b, a)
    return Image.merge("RGBA", (b_p, g_p, r_p, a)).tobytes()


def find_target_window(process_name: str) -> tuple[int | None, tuple[int, int, int, int] | None, bool]:
    """Find a visible window for `process_name`, or return primary screen rect if empty."""
    if not process_name.strip():
        sw = user32.GetSystemMetrics(0)
        sh = user32.GetSystemMetrics(1)
        return None, (0, 0, sw, sh), True

    target_low = process_name.strip().lower()
    fg = win32gui.GetForegroundWindow()
    found: list[tuple[int, tuple[int, int, int, int], bool]] = []

    def enum_cb(hwnd, _):
        if not win32gui.IsWindowVisible(hwnd) or win32gui.IsIconic(hwnd):
            return
        try:
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            if psutil.Process(pid).name().lower() != target_low:
                return
        except Exception:
            return
        rect = win32gui.GetWindowRect(hwnd)
        if (rect[2] - rect[0]) < 350 or (rect[3] - rect[1]) < 250:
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
    cfg_ref = [cfg]
    demo_mode = ("--demo" in sys.argv) or (str(cfg.get("activity_mode", "")).lower() == "demo")

    state = ActivityState()
    stop_event = threading.Event()
    watcher = UniversalWatcher(state, cfg_ref, stop_event)
    watcher.start()

    w, h = int(cfg["width"]), int(cfg["height"])
    renderer = CyberHandsRenderer(w, h)
    overlay = LayeredOverlay(w, h, "CyberHandsUniversalOverlay")
    own_hwnds = {overlay.hwnd}

    fps = max(15, min(60, int(cfg.get("fps", 45))))
    frame_dt = 1.0 / fps
    last_time = time.monotonic()
    last_win_check = 0.0
    last_cfg_check = 0.0
    cfg_mtime = CONFIG_PATH.stat().st_mtime if CONFIG_PATH.exists() else 0.0

    target_hwnd: int | None = None
    target_rect: tuple[int, int, int, int] | None = None
    target_dpi = 1.0
    target_fg = True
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
                        cfg_ref[0] = cfg
                        demo_mode = ("--demo" in sys.argv) or (str(cfg.get("activity_mode", "")).lower() == "demo")
                except Exception:
                    pass

            if now - last_win_check > 0.12:
                last_win_check = now
                proc_name = str(cfg.get("target_process", ""))
                target_hwnd, raw_rect, target_fg = find_target_window(proc_name)
                if raw_rect:
                    target_rect, target_dpi = get_client_bounds_and_dpi(target_hwnd, raw_rect)
                    if target_hwnd:
                        l0, t0, r0, b0 = target_rect
                        wx = max(l0 + 6, min(r0 - w - 6, int(r0 - int(cfg["margin_right"] * target_dpi) - w)))
                        wy = max(t0 + 6, min(b0 - h - 6, int(b0 - int(cfg["margin_bottom"] * target_dpi) - h)))
                        occluded = is_rect_occluded_above(target_hwnd, (wx, wy, wx + w, wy + h), own_hwnds)
                    else:
                        occluded = False
                else:
                    target_rect = None
                    occluded = True

            active, elapsed, chars, words, run_epoch = state.snapshot()
            if demo_mode:
                active = True
                elapsed = now % 60.0

            should_show = (target_rect is not None) and (not occluded)
            if should_show and cfg.get("hide_when_unfocused", False) and not target_fg:
                should_show = False
            if should_show and not cfg.get("always_visible_in_idle", True) and not active and renderer.intensity < 0.02:
                should_show = False

            if not should_show:
                overlay.hide()
                time.sleep(0.5 if target_rect is None else 0.10)
                continue

            l, t, r, b = target_rect  # type: ignore[misc]
            x = max(l + 6, min(r - w - 6, int(r - int(cfg["margin_right"] * target_dpi) - w)))
            y = max(t + 6, min(b - h - 6, int(b - int(cfg["margin_bottom"] * target_dpi) - h)))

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

            sleep_for = frame_dt - (time.monotonic() - now)
            if sleep_for > 0.001:
                time.sleep(sleep_for)
    except KeyboardInterrupt:
        pass
    finally:
        stop_event.set()
        overlay.cleanup()


if __name__ == "__main__":
    main()
