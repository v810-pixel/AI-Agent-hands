# Cyber Hands Overlay

Ghost-in-the-Shell inspired **wireframe cybernetic hands** that live as a transparent, click-through Windows overlay and type in real time with splitting multi-phalanx overdrive fingers, illuminated keycap legends, mouse interactivity, and autonomous idle animations.

Built on pure **Win32 `UpdateLayeredWindow`** + **Pillow (2x SSAA)** — no Electron, no browser engine, ~15–20 MB RAM, true per-pixel alpha transparency, and zero mouse focus stealing.

---

## Two Editions Included

| Feature | [`antigravity-edition/`](./antigravity-edition) | [`universal-edition/`](./universal-edition) |
| :--- | :---: | :---: |
| Transparent click-through Win32 overlay (`WS_EX_LAYERED \| WS_EX_TRANSPARENT`) | Yes | Yes |
| Wireframe hands + Ghost-in-the-Shell splitting fingers (`OVERDRIVE`) | Yes | Yes |
| Perspective 5×14 keyboard with illuminated ASCII keycap legends | Yes | Yes |
| Multi-monitor smart Z-order visibility (stays visible when using another monitor) | Yes | Yes |
| Cursor interactivity (tracks mouse, key hover glow, fast-swipe `HEY!` flinch) | Yes | Yes |
| 8 organic idle animations with 5-step anti-repeat cooldown | Yes | Yes |
| **UI Roaming (`ROAM_UI`)** — one hand teleports with glitch scanlines to poke Antigravity UI elements (Settings gear, input snow, `+` button, sidebar, top-right, chat scan) | **Yes** | No |
| Activity source | Antigravity `ConversationService` + `transcript.jsonl` (auto-switches across all chats) | Live keyboard input (`keyboard`), any log file (`watch_file`), or `demo` |
| Target window | Auto-attaches to `Antigravity.exe` | Any `.exe` (`Code.exe`, `Cursor.exe`, `chrome.exe`, etc.) or desktop corner |

---

## Idle Animations

When idle, the hands automatically cycle through animations with a **strict 5-step cooldown** (no animation repeats until at least 5 others have played):

- **`PEN_SPIN`** — Right hand tilts and spins a glowing neon cyber-stylus between index and middle fingers.
- **`PIANO_SCALE`** — Left and right hands glide across the keyboard playing a frame-synced rainbow scale (`0 → 13 → 0`).
- **`DRUMMING`** — Frame-accurate finger wave drumming across the home row.
- **`ROCK_ON`** — Raises the rock horns gesture.
- **`PEACE`** — Shows a V-sign.
- **`FINGER_GUNS`** — Dual finger guns with double recoil and neon sparks.
- **`STRETCH`** — Flexes and fans out the cybernetic sub-phalanges.
- **`SHAKE_OUT`** — Energetic wrist shake-out with real palm rotation.
- **`ROAM_UI`** *(Antigravity Edition only)* — One hand vanishes with holographic glitch bars and reappears on an Antigravity UI element (`SPIN_GEAR` on Settings, `BRUSH_SNOW` on input, `DOUBLE_TAP` on `+`, `KNOCK_KNOCK` on sidebar, `WAVE_HELLO` top-right, `SCAN_GRID` on chat).

---

## Requirements (Windows 10 / 11)

- Python 3.10+
- Install dependencies:

```bash
pip install -r requirements.txt
```

---

## Quick Start

### Option A: Antigravity Edition
```bash
cd antigravity-edition
start_overlay.bat
```
- Automatically attaches to `Antigravity.exe` right next to the chat input bar.
- Automatically switches to whichever chat is currently generating a response and resets the timer/character counter on every new message.
- Run `stop_overlay.bat` to stop it.

### Option B: Universal Edition (VS Code, Cursor, Browsers, Desktop)
```bash
cd universal-edition
start_overlay.bat
```
- By default (`"target_process": ""`, `"activity_mode": "keyboard"`), it sits in the bottom-right corner of your primary monitor and reacts to your typing in real time.
- Want it attached to a specific app? Edit `universal-edition/config.json`:
  - `"target_process": "Code.exe"` (or `"Cursor.exe"`, `"chrome.exe"`, `"firefox.exe"`, etc.)
  - `"activity_mode": "watch_file"` + `"watch_file": "C:/path/to/agent.log"` to drive it from any AI CLI/agent log file.
  - `"activity_mode": "demo"` (or pass `--demo`) for continuous overdrive mode.

---

## Configuration (`config.json`)

Both editions hot-reload `config.json` every ~1.5 seconds — edit values while running to tweak position or opacity live:

```json
{
  "width": 290,
  "height": 156,
  "margin_right": 152,
  "margin_bottom": 26,
  "fps": 45,
  "opacity": 0.96,
  "hide_when_unfocused": false,
  "always_visible_in_idle": true,
  "idle_opacity": 0.68
}
```

---

## Auto-Start with Windows

To launch silently on Windows login (uses ~0% CPU while the target app is closed):

1. Press `Win + R`, type `shell:startup`, and press Enter.
2. Create a file named `CyberHandsOverlay.vbs` inside that folder with:

```vbscript
Set WshShell = CreateObject("WScript.Shell")
WshShell.Run "pythonw.exe ""C:\path\to\cyber-hands-overlay\antigravity-edition\cyber_hands_overlay.py""", 0, False
```

Replace the path with your local folder (or point it to `universal-edition\cyber_hands_overlay.py`).

---

## License

MIT License — see [LICENSE](./LICENSE).

---

*made with gemini 4 neon on medium thinking*
