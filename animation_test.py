#!/usr/bin/env python3
"""
ASCII Header Animation Playground

Experiment with multiple animation modes for ascii_head.txt using Rich Live:
- block-bob: Move only the inner 3D ASCII letters up/down as a block, keep border fixed
- sine-gentle: Gentle sine across all columns (lower intensity)
- sine-pinned: Sine across columns but do not move border characters
- sine-letters: Sine across columns applied only to letter glyphs (no borders)
- cycle: Cycle through the above modes every few seconds

Usage:
  python animation_test.py --mode cycle
  python animation_test.py --mode sine-gentle --amp 0.7 --wave 24 --freq 0.5
  python animation_test.py --mode block-bob --amp 1.0 --freq 0.8

Colors: WREKD yellow (#f7f762) on black
Press Ctrl+C to exit.
"""

from __future__ import annotations

import argparse
import math
import time
from pathlib import Path
from typing import List, Tuple

# Rich is required for this test script
try:
    from rich.console import Console
    from rich.panel import Panel
    from rich.align import Align
    from rich.box import HEAVY
    from rich.live import Live
except Exception as e:
    print("This script requires the 'rich' package. Install with: pip install rich")
    raise

YELLOW = "#f7f762"
STYLE = f"{YELLOW} on black"


def load_ascii_head() -> str:
    here = Path(__file__).resolve().parent
    p = here / "ascii_head.txt"
    if not p.exists():
        p = Path("ascii_head.txt")
    return p.read_text(encoding="utf-8", errors="ignore")


def ascii_to_grid(art: str) -> List[List[str]]:
    lines = art.splitlines()
    if not lines:
        return []
    width = max(len(l) for l in lines)
    return [list(l.ljust(width)) for l in lines]


def grid_to_str(grid: List[List[str]]) -> str:
    return "\n".join("".join(row).rstrip() for row in grid)


def detect_border_rows(lines: List[str]) -> Tuple[bool, bool, bool, bool]:
    """Return booleans for whether rows 0,1,h-2,h-1 are likely the '++----++' borders."""
    if not lines:
        return False, False, False, False
    h = len(lines)
    def is_border_row(s: str) -> bool:
        s = s.strip()
        # crude heuristic: starts/ends with '++' and mostly '-'
        return s.startswith('++') and s.endswith('++') and set(s) <= set('+-')
    top0 = is_border_row(lines[0]) if h >= 1 else False
    top1 = is_border_row(lines[1]) if h >= 2 else False
    bot1 = is_border_row(lines[-2]) if h >= 2 else False
    bot0 = is_border_row(lines[-1]) if h >= 1 else False
    return top0, top1, bot1, bot0


def is_border_char(grid: List[List[str]], y: int, x: int, border_rows: Tuple[bool, bool, bool, bool]) -> bool:
    h = len(grid)
    w = len(grid[0]) if h else 0
    if h == 0 or w == 0:
        return False
    # Top/bottom two rows if detected as borders
    if y == 0 and border_rows[0]:
        return True
    if y == 1 and border_rows[1]:
        return True
    if y == h - 2 and border_rows[2]:
        return True
    if y == h - 1 and border_rows[3]:
        return True
    ch = grid[y][x]
    # Vertical frame columns typically first two and last two, recognize '|' characters there
    if (x < 2 or x >= w - 2) and ch == '|':
        return True
    return False


# ---------- Transforms ----------

def transform_block_bob_letters_only(base: List[List[str]], t: float, *, amp: float = 1.0, freq: float = 0.8) -> List[List[str]]:
    h = len(base)
    w = len(base[0]) if h else 0
    if h == 0:
        return base
    lines = ["".join(row) for row in base]
    border_rows = detect_border_rows(lines)
    out = [[" "] * w for _ in range(h)]
    dy = int(round(amp * math.sin(2 * math.pi * max(0.01, freq) * t)))
    for y in range(h):
        for x in range(w):
            ch = base[y][x]
            if ch == ' ':
                continue
            if is_border_char(base, y, x, border_rows):
                # Keep border chars fixed
                out[y][x] = ch
                continue
            ny = y + dy
            if 0 <= ny < h:
                out[ny][x] = ch
    return out

def detect_letter_blocks(base: List[List[str]]) -> List[Tuple[int, int]]:
    """Detect contiguous X-column ranges that contain non-border, non-space glyphs.
    Returns a list of (x_start, x_end) half-open intervals representing individual
    letter-like blocks.
    """
    h = len(base)
    w = len(base[0]) if h else 0
    if h == 0 or w == 0:
        return []
    lines = ["".join(row) for row in base]
    border_rows = detect_border_rows(lines)
    mask = [False] * w
    for x in range(w):
        for y in range(h):
            ch = base[y][x]
            if ch != ' ' and not is_border_char(base, y, x, border_rows):
                mask[x] = True
                break
    blocks: List[Tuple[int, int]] = []
    in_block = False
    start = 0
    for x in range(w):
        if mask[x]:
            if not in_block:
                in_block = True
                start = x
        else:
            if in_block:
                blocks.append((start, x))
                in_block = False
    if in_block:
        blocks.append((start, w))
    # Filter out tiny noise blocks (1-column wide)
    blocks = [b for b in blocks if (b[1] - b[0]) >= 2]
    return blocks

def transform_block_bob_stagger(
    base: List[List[str]],
    t: float,
    *,
    amp: float = 1.0,
    freq: float = 0.8,
    phase: float = math.pi,
    mode: str = "alt",  # 'alt' -> alternate even/odd; 'chain' -> accumulate index*phase
) -> List[List[str]]:
    """Block-bob but stagger each detected letter block with phase offsets.

    - Borders remain fixed
    - Each block gets dy = round(amp * sin(omega*t + phi_i))
      where phi_i depends on index and mode
    """
    h = len(base)
    w = len(base[0]) if h else 0
    if h == 0:
        return base
    lines = ["".join(row) for row in base]
    border_rows = detect_border_rows(lines)
    out = [[" "] * w for _ in range(h)]
    # keep borders fixed
    for y in range(h):
        for x in range(w):
            if is_border_char(base, y, x, border_rows):
                out[y][x] = base[y][x]
    blocks = detect_letter_blocks(base)
    omega = 2 * math.pi * max(0.01, freq)
    for i, (x0, x1) in enumerate(blocks):
        phi = (phase if (i % 2 == 1) else 0.0) if mode == "alt" else (i * phase)
        dy = int(round(amp * math.sin(omega * t + phi)))
        for x in range(x0, x1):
            for y in range(h):
                ch = base[y][x]
                if ch == ' ' or is_border_char(base, y, x, border_rows):
                    continue
                ny = y + dy
                if 0 <= ny < h:
                    out[ny][x] = ch
    return out

def transform_block_bob_solo(
    base: List[List[str]],
    t: float,
    blocks: List[Tuple[int, int]],
    *,
    amp: float = 1.0,
    freq: float = 0.8,
    active_index: int = 0,
) -> List[List[str]]:
    """Animate only one detected letter block at a time (others remain static).

    - Borders remain fixed
    - Active block moves by dy = round(amp * sin(omega*t))
    """
    h = len(base)
    w = len(base[0]) if h else 0
    if h == 0:
        return base
    lines = ["".join(row) for row in base]
    border_rows = detect_border_rows(lines)
    out = [[" "] * w for _ in range(h)]
    # keep borders fixed
    for y in range(h):
        for x in range(w):
            if is_border_char(base, y, x, border_rows):
                out[y][x] = base[y][x]
    # copy static (non-border) for non-active columns
    active_index = max(0, min(active_index, max(0, len(blocks) - 1)))
    active_cols: set[int] = set()
    if blocks:
        x0, x1 = blocks[active_index]
        active_cols = set(range(x0, x1))
    for y in range(h):
        for x in range(w):
            ch = base[y][x]
            if ch == ' ' or is_border_char(base, y, x, border_rows) or x in active_cols:
                continue
            out[y][x] = ch
    # animate active block
    omega = 2 * math.pi * max(0.01, freq)
    dy = int(round(amp * math.sin(omega * t)))
    if blocks:
        x0, x1 = blocks[active_index]
        for x in range(x0, x1):
            for y in range(h):
                ch = base[y][x]
                if ch == ' ' or is_border_char(base, y, x, border_rows):
                    continue
                ny = y + dy
                if 0 <= ny < h:
                    out[ny][x] = ch
    return out


def transform_sine_all(base: List[List[str]], t: float, *, amp: float = 0.7, wave: int = 24, freq: float = 0.5, pinned: bool = False) -> List[List[str]]:
    h = len(base)
    w = len(base[0]) if h else 0
    if h == 0:
        return base
    lines = ["".join(row) for row in base]
    border_rows = detect_border_rows(lines)
    out = [[" "] * w for _ in range(h)]
    phase_per_col = 2 * math.pi / max(1, wave)
    omega = 2 * math.pi * max(0.01, freq)
    for x in range(w):
        dy = int(round(amp * math.sin(omega * t + x * phase_per_col)))
        for y in range(h):
            ch = base[y][x]
            if ch == ' ':
                continue
            if pinned and is_border_char(base, y, x, border_rows):
                out[y][x] = ch
                continue
            ny = y + dy
            if 0 <= ny < h:
                out[ny][x] = ch
    return out


def transform_sine_letters_only(base: List[List[str]], t: float, *, amp: float = 0.7, wave: int = 24, freq: float = 0.5) -> List[List[str]]:
    h = len(base)
    w = len(base[0]) if h else 0
    if h == 0:
        return base
    lines = ["".join(row) for row in base]
    border_rows = detect_border_rows(lines)
    out = [[" "] * w for _ in range(h)]
    phase_per_col = 2 * math.pi / max(1, wave)
    omega = 2 * math.pi * max(0.01, freq)
    for x in range(w):
        dy = int(round(amp * math.sin(omega * t + x * phase_per_col)))
        for y in range(h):
            ch = base[y][x]
            if ch == ' ':
                continue
            if is_border_char(base, y, x, border_rows):
                # Borders stay fixed
                out[y][x] = ch
                continue
            ny = y + dy
            if 0 <= ny < h:
                out[ny][x] = ch
    return out


# ---------- Runner ----------

def render_panel(text: str, subtitle: str = "") -> Panel:
    content = text if not subtitle else f"{text}\n{subtitle}\n[dim]Ctrl+C to exit[/]"
    return Panel(
        Align.center(content),
        border_style=YELLOW,
        title=f"[bold {YELLOW}]WREKD[/]",
        subtitle=f"[bold {YELLOW}]Animation Test[/]",
        expand=True,
        box=HEAVY,
        style=STYLE,
    )


def run_mode(
    mode: str,
    amp: float,
    wave: int,
    freq: float,
    fps: int,
    subtitle: str,
    stagger_phase: float = math.pi,
    stagger_type: str = "alt",
    solo_period: float = 1.0,
) -> None:
    console = Console()
    art = load_ascii_head()
    base = ascii_to_grid(art)
    blocks = detect_letter_blocks(base)

    def frame(t: float) -> str:
        if mode == "block-bob":
            g = transform_block_bob_letters_only(base, t, amp=amp, freq=freq)
        elif mode == "block-bob-stagger":
            g = transform_block_bob_stagger(base, t, amp=amp, freq=freq, phase=stagger_phase, mode=stagger_type)
        elif mode == "block-bob-solo":
            count = max(1, len(blocks))
            index = int((t / max(0.05, solo_period)) % count)
            g = transform_block_bob_solo(base, t, blocks, amp=amp, freq=freq, active_index=index)
        elif mode == "sine-gentle":
            g = transform_sine_all(base, t, amp=amp, wave=wave, freq=freq, pinned=False)
        elif mode == "sine-pinned":
            g = transform_sine_all(base, t, amp=amp, wave=wave, freq=freq, pinned=True)
        elif mode == "sine-letters":
            g = transform_sine_letters_only(base, t, amp=amp, wave=wave, freq=freq)
        else:
            g = base
        return grid_to_str(g)

    start = time.perf_counter()
    with Live(render_panel(frame(0.0), subtitle), console=console, refresh_per_second=fps, transient=False, screen=False) as live:
        while True:
            t = time.perf_counter() - start
            live.update(render_panel(frame(t), subtitle))
            time.sleep(1.0 / fps)


def run_cycle(fps: int) -> None:
    console = Console()
    art = load_ascii_head()
    base = ascii_to_grid(art)
    blocks = detect_letter_blocks(base)

    modes = [
        ("block-bob-stagger", {"amp": 1.0, "freq": 0.8, "stagger_phase": math.pi, "stagger_type": "alt"}, "Block bob stagger (alternating)"),
        ("block-bob", {"amp": 1.0, "freq": 0.8}, "Block bob (letters only)"),
        ("block-bob-solo", {"amp": 1.0, "freq": 0.8, "solo_period": 0.8}, "Block bob SOLO (one letter at a time)"),
        ("sine-gentle", {"amp": 0.7, "wave": 24, "freq": 0.5}, "Gentle sine (all)"),
        ("sine-pinned", {"amp": 0.8, "wave": 18, "freq": 0.7}, "Sine with pinned borders"),
        ("sine-letters", {"amp": 0.8, "wave": 18, "freq": 0.7}, "Sine (letters only)"),
    ]

    idx = 0
    start = time.perf_counter()
    # Build first frame
    def build_frame(mode: str, params: dict, t: float) -> str:
        if mode == "block-bob":
            g = transform_block_bob_letters_only(base, t, amp=params.get("amp", 1.0), freq=params.get("freq", 0.8))
        elif mode == "block-bob-stagger":
            g = transform_block_bob_stagger(
                base,
                t,
                amp=params.get("amp", 1.0),
                freq=params.get("freq", 0.8),
                phase=params.get("stagger_phase", math.pi),
                mode=params.get("stagger_type", "alt"),
            )
        elif mode == "block-bob-solo":
            count = max(1, len(blocks))
            index = int((t / max(0.05, params.get("solo_period", 0.8))) % count)
            g = transform_block_bob_solo(base, t, blocks, amp=params.get("amp", 1.0), freq=params.get("freq", 0.8), active_index=index)
        elif mode == "sine-gentle":
            g = transform_sine_all(base, t, amp=params.get("amp", 0.7), wave=params.get("wave", 24), freq=params.get("freq", 0.5), pinned=False)
        elif mode == "sine-pinned":
            g = transform_sine_all(base, t, amp=params.get("amp", 0.8), wave=params.get("wave", 18), freq=params.get("freq", 0.7), pinned=True)
        elif mode == "sine-letters":
            g = transform_sine_letters_only(base, t, amp=params.get("amp", 0.8), wave=params.get("wave", 18), freq=params.get("freq", 0.7))
        else:
            g = base
        return grid_to_str(g)

    switch_every = 6.0  # seconds per mode
    cur_mode, cur_params, label = modes[idx]

    with Live(render_panel(build_frame(cur_mode, cur_params, 0.0), label), console=console, refresh_per_second=fps, transient=False, screen=False) as live:
        while True:
            t = time.perf_counter() - start
            # switch mode
            if t >= switch_every:
                start = time.perf_counter()
                idx = (idx + 1) % len(modes)
                cur_mode, cur_params, label = modes[idx]
            live.update(render_panel(build_frame(cur_mode, cur_params, time.perf_counter() - start), label))
            time.sleep(1.0 / fps)


def main() -> None:
    ap = argparse.ArgumentParser(description="ASCII header animation playground (Rich)")
    ap.add_argument("--mode", choices=["block-bob", "block-bob-stagger", "block-bob-solo", "sine-gentle", "sine-pinned", "sine-letters", "cycle"], default="cycle")
    ap.add_argument("--amp", type=float, default=0.8, help="Amplitude in lines (may be fractional)")
    ap.add_argument("--wave", type=int, default=24, help="Wavelength in columns")
    ap.add_argument("--freq", type=float, default=0.6, help="Frequency in Hz")
    ap.add_argument("--fps", type=int, default=15, help="Frames per second")
    ap.add_argument("--stagger-phase", type=float, default=math.pi, help="Phase offset in radians for staggering (used by block-bob-stagger)")
    ap.add_argument("--stagger-type", choices=["alt", "chain"], default="alt", help="Stagger strategy: alternate even/odd or chain by index")
    ap.add_argument("--solo-period", type=float, default=0.8, help="Seconds to hold each letter in block-bob-solo before moving to next")
    args = ap.parse_args()

    try:
        if args.mode == "cycle":
            run_cycle(fps=args.fps)
        else:
            subtitle = {
                "block-bob": "Block bob (letters only)",
                "block-bob-stagger": "Block bob stagger (alternating)",
                "block-bob-solo": "Block bob SOLO (one letter at a time)",
                "sine-gentle": "Gentle sine (all)",
                "sine-pinned": "Sine with pinned borders",
                "sine-letters": "Sine (letters only)",
            }[args.mode]
            run_mode(
                args.mode,
                amp=args.amp,
                wave=args.wave,
                freq=args.freq,
                fps=args.fps,
                subtitle=subtitle,
                stagger_phase=args.stagger_phase,
                stagger_type=args.stagger_type,
                solo_period=args.solo_period,
            )
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
