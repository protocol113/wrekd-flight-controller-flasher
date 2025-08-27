#!/usr/bin/env python3
"""
WREKD Orchestrator

- Determines connected FC firmware version via MSP.
- Parses target version from firmware HEX filename in firmware/.
- If FC version >= HEX version, skips flashing and applies presets.
- If FC version < HEX version (or FC in DFU), flashes via DFU then applies presets.

CLI:
  python orchestrate.py [--port /dev/ttyXYZ] [--hex path/to.hex] [--diff presets/diff.txt]
                        [--force] [--verbose|--quiet]
"""

from __future__ import annotations

import argparse
import logging
import os
import re
import sys
import time
import shutil
import math
from threading import Event, Thread
from pathlib import Path
from typing import Optional, Tuple

# Optional fancy terminal UI
try:
    from rich.console import Console
    from rich.panel import Panel
    from rich.align import Align
    from rich.box import HEAVY
    from rich.live import Live
    RICH_AVAILABLE = True
except Exception:
    RICH_AVAILABLE = False

# Local imports
try:
    from dfu.dfu import flash_firmware, detect_fc_state, wait_for_runtime
except ModuleNotFoundError:
    ROOT = Path(__file__).resolve().parent
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from dfu.dfu import flash_firmware, detect_fc_state, wait_for_runtime

# Fast VID/PID-only detection (preferred for hotplug)
try:
    from utils.auto_detect import detect_fc_port_and_state, FCState
except ModuleNotFoundError:
    ROOT = Path(__file__).resolve().parent
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from utils.auto_detect import detect_fc_port_and_state, FCState

try:
    from betaflight_cli_sender import BetaflightCLISender
except ModuleNotFoundError:
    ROOT = Path(__file__).resolve().parent
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from betaflight_cli_sender import BetaflightCLISender

# Legacy MSP-based helpers (list_candidate_ports, get_runtime_info) were removed.
# Detection now relies solely on detect_fc_port_and_state().

logger = logging.getLogger("orchestrate")

# Defaults
DEFAULT_FIRMWARE_DIRS = [
    Path("firmware"),  # preferred per user request
    Path("Firmware"),  # fallback if present
]
DEFAULT_DIFF_PATH = Path("presets") / "diff.txt"

HEX_VERSION_RE = re.compile(r"betaflight_(\d+\.\d+\.\d+)_", re.IGNORECASE)


def parse_hex_version(hex_path: Path) -> Optional[str]:
    m = HEX_VERSION_RE.search(hex_path.name)
    return m.group(1) if m else None


def find_hex_in_dirs(dirs: list[Path]) -> Optional[Path]:
    for d in dirs:
        if d.is_dir():
            hexes = sorted(d.glob("*.hex"))
            if hexes:
                return hexes[0]
    return None


# ---------- Header rendering and wizard helpers ----------
def _clear_screen() -> None:
    try:
        os.system("cls" if os.name == "nt" else "clear")
    except Exception:
        pass


def _load_ascii_header() -> str:
    try:
        here = Path(__file__).resolve().parent
        header_path = here / "ascii_head.txt"
        if not header_path.exists():
            # also try project root if launched from elsewhere
            header_path = Path("ascii_head.txt")
        if header_path.exists():
            return header_path.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        pass
    return "WREKD Flight Controller Flasher"


def print_header(selected_hex: Optional[Path] = None,
                 selected_diff: Optional[Path] = None,
                 cycle: int = 0) -> None:
    art = _load_ascii_header()
    subtitle_lines = []
    if selected_hex:
        subtitle_lines.append(f"HEX: {selected_hex}")
    if selected_diff:
        subtitle_lines.append(f"Preset: {selected_diff}")
    if cycle:
        subtitle_lines.append(f"Batch cycles completed: {cycle}")
    subtitle = "\n".join(subtitle_lines)

    _clear_screen()
    if RICH_AVAILABLE:
        console = Console()
        panel_text = art if not subtitle else f"{art}\n{subtitle}"
        renderable = Align.center(panel_text)
        console.print(
            Panel(
                renderable,
                border_style="#f7f762",
                title="[bold #f7f762]WREKD[/]",
                subtitle="[bold #f7f762]Flasher[/]",
                expand=True,
                box=HEAVY,
                style="#f7f762 on black",
            )
        )
    else:
        # Fallback: center with terminal width
        width = shutil.get_terminal_size(fallback=(100, 24)).columns
        centered_art = "\n".join(line.center(width) for line in art.splitlines())
        print(centered_art)
        if subtitle:
            print(subtitle.center(width))


# ---------- Animated header (Rich only) ----------
def _ascii_to_grid(art: str) -> list[list[str]]:
    lines = art.splitlines()
    if not lines:
        return []
    width = max(len(l) for l in lines)
    return [list(l.ljust(width)) for l in lines]


def _grid_sine_sway(base_grid: list[list[str]], t: float, amp: float = 1.0, wavelength: int = 16, freq_hz: float = 0.8) -> str:
    """Return a string frame of the base_grid with per-column vertical sine offset.
    amp is in lines. wavelength is in columns. freq_hz controls time speed.
    """
    h = len(base_grid)
    if h == 0:
        return ""
    w = len(base_grid[0])
    phase_per_col = 2 * math.pi / max(1, wavelength)
    omega = 2 * math.pi * max(0.01, freq_hz)
    # Prepare empty grid
    out = [[" "] * w for _ in range(h)]
    for x in range(w):
        dy = int(round(amp * math.sin(omega * t + x * phase_per_col)))
        for y in range(h):
            ny = y + dy
            if 0 <= ny < h:
                out[ny][x] = base_grid[y][x]
    return "\n".join("".join(row).rstrip() for row in out)


def _grid_to_str(grid: list[list[str]]) -> str:
    return "\n".join("".join(row).rstrip() for row in grid)


def _detect_border_rows(lines: list[str]) -> tuple[bool, bool, bool, bool]:
    # Pin top two and bottom two rows as borders, regardless of glyphs.
    if not lines:
        return False, False, False, False
    h = len(lines)
    return (h >= 1, h >= 2, h >= 2, h >= 1)


def _is_border_char(grid: list[list[str]], y: int, x: int, border_rows: tuple[bool, bool, bool, bool]) -> bool:
    h = len(grid)
    w = len(grid[0]) if h else 0
    if h == 0 or w == 0:
        return False
    if y == 0 and border_rows[0]:
        return True
    if y == 1 and border_rows[1]:
        return True
    if y == h - 2 and border_rows[2]:
        return True
    if y == h - 1 and border_rows[3]:
        return True
    # Pin first two and last two columns as borders
    if x < 2 or x >= w - 2:
        return True
    return False


def _detect_letter_blocks(grid: list[list[str]]) -> list[tuple[int, int]]:
    h = len(grid)
    w = len(grid[0]) if h else 0
    if h == 0 or w == 0:
        return []
    lines = ["".join(row) for row in grid]
    border_rows = _detect_border_rows(lines)
    mask = [False] * w
    for x in range(w):
        for y in range(h):
            ch = grid[y][x]
            if ch != ' ' and not _is_border_char(grid, y, x, border_rows):
                mask[x] = True
                break
    blocks: list[tuple[int, int]] = []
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
    blocks = [b for b in blocks if (b[1] - b[0]) >= 2]
    return blocks


def _transform_block_bob_letters_only(base: list[list[str]], t: float, *, amp: float = 1.0, freq: float = 0.8) -> list[list[str]]:
    h = len(base)
    w = len(base[0]) if h else 0
    if h == 0:
        return base
    lines = ["".join(row) for row in base]
    border_rows = _detect_border_rows(lines)
    out = [[" "] * w for _ in range(h)]
    dy = int(round(amp * math.sin(2 * math.pi * max(0.01, freq) * t)))
    for y in range(h):
        for x in range(w):
            ch = base[y][x]
            if ch == ' ':
                continue
            if _is_border_char(base, y, x, border_rows):
                out[y][x] = ch
                continue
            ny = y + dy
            if 0 <= ny < h:
                out[ny][x] = ch
    return out


def _transform_block_bob_stagger(base: list[list[str]], t: float, *, amp: float = 1.0, freq: float = 0.8, phase: float = math.pi, mode: str = "alt") -> list[list[str]]:
    h = len(base)
    w = len(base[0]) if h else 0
    if h == 0:
        return base
    lines = ["".join(row) for row in base]
    border_rows = _detect_border_rows(lines)
    out = [[" "] * w for _ in range(h)]
    for y in range(h):
        for x in range(w):
            if _is_border_char(base, y, x, border_rows):
                out[y][x] = base[y][x]
    blocks = _detect_letter_blocks(base)
    omega = 2 * math.pi * max(0.01, freq)
    for i, (x0, x1) in enumerate(blocks):
        phi = (phase if (i % 2 == 1) else 0.0) if mode == "alt" else (i * phase)
        dy = int(round(amp * math.sin(omega * t + phi)))
        for x in range(x0, x1):
            for y in range(h):
                ch = base[y][x]
                if ch == ' ' or _is_border_char(base, y, x, border_rows):
                    continue
                ny = y + dy
                if 0 <= ny < h:
                    out[ny][x] = ch
    return out


def _transform_block_bob_solo(base: list[list[str]], t: float, blocks: list[tuple[int, int]], *, amp: float = 1.0, freq: float = 0.8, active_index: int = 0) -> list[list[str]]:
    h = len(base)
    w = len(base[0]) if h else 0
    if h == 0:
        return base
    lines = ["".join(row) for row in base]
    border_rows = _detect_border_rows(lines)
    out = [[" "] * w for _ in range(h)]
    for y in range(h):
        for x in range(w):
            if _is_border_char(base, y, x, border_rows):
                out[y][x] = base[y][x]
    active_index = max(0, min(active_index, max(0, len(blocks) - 1)))
    active_cols: set[int] = set()
    if blocks:
        x0, x1 = blocks[active_index]
        active_cols = set(range(x0, x1))
    for y in range(h):
        for x in range(w):
            ch = base[y][x]
            if ch == ' ' or _is_border_char(base, y, x, border_rows) or x in active_cols:
                continue
            out[y][x] = ch
    omega = 2 * math.pi * max(0.01, freq)
    dy = int(round(amp * math.sin(omega * t)))
    if blocks:
        x0, x1 = blocks[active_index]
        for x in range(x0, x1):
            for y in range(h):
                ch = base[y][x]
                if ch == ' ' or _is_border_char(base, y, x, border_rows):
                    continue
                ny = y + dy
                if 0 <= ny < h:
                    out[ny][x] = ch
    return out


def _animate_header_live(
    subtitle: str,
    stop_event: Event,
    selected_hex: Optional[Path] = None,
    selected_diff: Optional[Path] = None,
    *,
    mode: str = "block-bob",
    amp: float = 1.0,
    wavelength: int = 16,
    freq_hz: float = 0.8,
    stagger_phase: float = math.pi,
    stagger_type: str = "alt",
    solo_period: float = 0.9,
) -> None:
    if not RICH_AVAILABLE:
        return
    console = Console()
    art = _load_ascii_header()
    grid = _ascii_to_grid(art)
    # Static subtitle block
    sub_lines = []
    if selected_hex:
        sub_lines.append(f"HEX: {selected_hex}")
    if selected_diff:
        sub_lines.append(f"Preset: {selected_diff}")
    if subtitle:
        sub_lines.append(subtitle)
    sub_text = "\n".join(sub_lines)

    refresh = 15  # FPS
    start = time.perf_counter()
    # Precompute for block modes
    blocks = _detect_letter_blocks(grid) if grid else []

    def build_frame(t: float) -> str:
        if not grid:
            return art
        if mode == "block-bob":
            g = _transform_block_bob_letters_only(grid, t, amp=amp, freq=freq_hz)
            return _grid_to_str(g)
        elif mode == "block-bob-stagger":
            g = _transform_block_bob_stagger(grid, t, amp=amp, freq=freq_hz, phase=stagger_phase, mode=stagger_type)
            return _grid_to_str(g)
        elif mode == "block-bob-solo":
            count = max(1, len(blocks))
            idx = int((t / max(0.05, solo_period)) % count)
            g = _transform_block_bob_solo(grid, t, blocks, amp=amp, freq=freq_hz, active_index=idx)
            return _grid_to_str(g)
        elif mode == "sine-gentle":
            return _grid_sine_sway(grid, t, amp=max(0.1, amp), wavelength=max(4, wavelength), freq_hz=freq_hz)
        else:
            return _grid_sine_sway(grid, t, amp=amp, wavelength=wavelength, freq_hz=freq_hz)

    # Initial content
    frame_text = build_frame(0.0)
    composed = frame_text if not sub_text else f"{frame_text}\n{sub_text}"
    panel = Panel(
        Align.center(composed),
        border_style="#f7f762",
        title="[bold #f7f762]WREKD[/]",
        subtitle="[bold #f7f762]Flasher[/]",
        expand=True,
        box=HEAVY,
        style="#f7f762 on black",
    )
    with Live(panel, refresh_per_second=refresh, console=console, transient=False, screen=False) as live:
        while not stop_event.is_set():
            t = time.perf_counter() - start
            frame_text = build_frame(t)
            composed = frame_text if not sub_text else f"{frame_text}\n{sub_text}"
            live.update(
                Panel(
                    Align.center(composed),
                    border_style="#f7f762",
                    title="[bold #f7f762]WREKD[/]",
                    subtitle="[bold #f7f762]Flasher[/]",
                    expand=True,
                    box=HEAVY,
                    style="#f7f762 on black",
                )
            )
            time.sleep(1.0 / refresh)


def _list_hex_files(dirs: list[Path]) -> list[Path]:
    # Deduplicate across case-insensitive paths (e.g., "firmware" vs "Firmware")
    seen = {}
    for d in dirs:
        if d.is_dir():
            for p in sorted(d.glob("*.hex")):
                try:
                    key = str(p.resolve()).lower()
                except Exception:
                    key = str(p).lower()
                if key not in seen:
                    seen[key] = p
    return list(seen.values())


def _list_preset_files(presets_dir: Path = Path("presets")) -> list[Path]:
    if presets_dir.is_dir():
        return sorted(presets_dir.glob("*.txt"))
    return []


def _prompt_file_choice(title: str, files: list[Path], allow_custom: bool = True) -> Optional[Path]:
    while True:
        if RICH_AVAILABLE:
            console = Console()
            console.print(f"\n{title}", style="bold #f7f762")
            for idx, f in enumerate(files, start=1):
                console.print(f"  [#f7f762]{idx})[/#f7f762] {f}")
            extras = []
            if allow_custom:
                extras.append("[#f7f762]C)[/#f7f762] Custom path")
            extras.append("[#f7f762]R)[/#f7f762] Refresh")
            extras.append("[#f7f762]Q)[/#f7f762] Quit")
            console.print("  " + "  ".join(extras))
        else:
            print(f"\n{title}")
            for idx, f in enumerate(files, start=1):
                print(f"  {idx}) {f}")
            extra = []
            if allow_custom:
                extra.append("C) Custom path")
            extra.append("R) Refresh")
            extra.append("Q) Quit")
            print("  " + "  ".join(extra))

        choice = input("> ").strip().lower()
        if choice == "q":
            return None
        if choice == "r":
            return "__refresh__"  # sentinel handled by caller
        if allow_custom and choice == "c":
            p = input("Enter full path: ").strip()
            cp = Path(p).expanduser()
            if cp.exists() and cp.is_file():
                return cp
            print("Invalid path; try again.")
            continue
        if choice.isdigit():
            i = int(choice)
            if 1 <= i <= len(files):
                return files[i - 1]
        print("Invalid choice; try again.")


def run_wizard() -> tuple[Optional[Path], Optional[Path]]:
    """Interactive selection of HEX and preset diff. Returns (hex_path, diff_path).
    Returns (None, None) if user quits.
    """
    while True:
        print_header()
        hex_files = _list_hex_files(DEFAULT_FIRMWARE_DIRS)
        if not hex_files:
            print("No .hex files found in firmware/ or Firmware/. Place files and press R to refresh or Q to quit.")
        hex_sel = _prompt_file_choice("Select firmware HEX:", hex_files, allow_custom=True)
        if hex_sel is None:
            return (None, None)
        if isinstance(hex_sel, str) and hex_sel == "__refresh__":
            continue

        while True:
            preset_files = _list_preset_files(Path("presets"))
            if not preset_files:
                print("No preset .txt files found in presets/. Place files and press R to refresh, or use Custom path, or Q to quit.")
            diff_sel = _prompt_file_choice("Select preset diff:", preset_files, allow_custom=True)
            if diff_sel is None:
                return (None, None)
            if isinstance(diff_sel, str) and diff_sel == "__refresh__":
                continue
            # both selected
            return (Path(hex_sel), Path(diff_sel))


def ensure_runtime_port(
    preferred: Optional[str] = None,
    timeout: float = 30.0,
    msp_probe_timeout: float = 2.0,
) -> Optional[str]:
    """Wait for runtime/MSP port and return it."""
    return _wait_for_runtime_resilient(preferred, timeout, msp_probe_timeout)


def _wait_for_runtime_resilient(preferred: Optional[str], timeout: float, msp_probe_timeout: float) -> Optional[str]:
    """Robust wait for runtime after DFU reboot.
    Uses detect_fc_port_and_state() polling and a brief fallback wait via dfu.wait_for_runtime().
    """
    start = time.perf_counter()
    next_log = 0.0
    logger.info(f"Waiting for runtime (MSP) port to reappear (timeout {timeout:.0f}s)...")
    last_state: Optional[str] = None
    while time.perf_counter() - start < timeout:
        # Quick check via fast detection
        try:
            # Do not prefer a potentially stale port; enumerate by VID/PID only.
            res = detect_fc_port_and_state()
            if res.state == 'runtime' and res.port:
                logger.info(f"Runtime detected on {res.port}")
                return res.port
            last_state = res.state
        except Exception:
            pass
        # Short additional wait to catch port enumeration
        try:
            # Do not bias to a potentially stale preferred port; scan all candidates quickly.
            ok, port = wait_for_runtime(
                preferred_port=None,
                timeout=max(0.5, msp_probe_timeout),
                poll_interval=0.2,
                msp_probe_timeout=msp_probe_timeout,
            )
            if ok and port:
                logger.info(f"Runtime detected on {port}")
                return port
        except Exception:
            pass
        now = time.perf_counter() - start
        if now >= next_log:
            state_txt = last_state or "unknown"
            logger.info(f"Waiting for runtime... {now:.1f}s (last observed state: {state_txt})")
            next_log = now + 5.0
        time.sleep(0.2)
    return None


def wait_until_connected(
    preferred: Optional[str] = None,
    interval: float = 0.2,
    consecutive: int = 2,
    *,
    animate: bool = True,
    anim_mode: str = "block-bob-stagger",
    selected_hex: Optional[Path] = None,
    selected_diff: Optional[Path] = None,
) -> FCState:
    """Block until a device is connected in either runtime or DFU state.
    Requires the connected state to be observed `consecutive` times to avoid flapping.
    Returns the last FCState.
    """
    logger.info("Waiting for a board to connect (runtime or DFU)...")
    # Start animated header if available
    stop_event: Optional[Event] = None
    thread: Optional[Thread] = None
    if animate and RICH_AVAILABLE:
        stop_event = Event()
        # Clear screen to give Live a clean region
        _clear_screen()
        thread = Thread(
            target=_animate_header_live,
            args=("Waiting for connection...", stop_event, selected_hex, selected_diff),
            kwargs={
                "mode": anim_mode,
                "amp": 1.0,
                "freq_hz": 0.8,
                "stagger_phase": math.pi,
                "stagger_type": "alt",
            },
            daemon=True,
        )
        thread.start()

    try:
        stable = 0
        last: Optional[FCState] = None
        while True:
            # Prefer fast VID/PID-only detection for responsiveness
            res = detect_fc_port_and_state()
            if res.state in ("runtime", "dfu"):
                stable += 1
                last = res
                if stable >= consecutive:
                    if res.state == 'runtime' and res.port:
                        logger.info(f"Connected: runtime on {res.port}")
                    else:
                        logger.info("Connected: DFU device detected")
                    return res
            else:
                stable = 0
            time.sleep(interval)
    finally:
        if stop_event is not None:
            stop_event.set()
        if thread is not None:
            try:
                thread.join(timeout=0.5)
            except Exception:
                pass


def wait_until_disconnected(
    interval: float = 0.2,
    consecutive: int = 3,
    *,
    animate: bool = True,
    anim_mode: str = "block-bob-solo",
    selected_hex: Optional[Path] = None,
    selected_diff: Optional[Path] = None,
) -> None:
    """Block until no runtime or DFU device is detected.
    Requires the disconnected state to be observed `consecutive` times to avoid flapping.
    """
    logger.info("Waiting for current board to be unplugged...")
    stop_event: Optional[Event] = None
    thread: Optional[Thread] = None
    if animate and RICH_AVAILABLE:
        stop_event = Event()
        _clear_screen()
        thread = Thread(
            target=_animate_header_live,
            args=("Waiting for unplug...", stop_event, selected_hex, selected_diff),
            kwargs={
                "mode": anim_mode,
                "amp": 1.0,
                "freq_hz": 0.8,
                "solo_period": 0.9,
            },
            daemon=True,
        )
        thread.start()

    try:
        stable = 0
        while True:
            # Prefer fast VID/PID-only detection for responsiveness
            res = detect_fc_port_and_state()
            if res.state == 'disconnected':
                stable += 1
                if stable >= consecutive:
                    logger.info("Board unplug confirmed")
                    return
            else:
                stable = 0
            time.sleep(interval)
    finally:
        if stop_event is not None:
            stop_event.set()
        if thread is not None:
            try:
                thread.join(timeout=0.5)
            except Exception:
                pass


def batch_orchestrate(
    port: Optional[str],
    hex_path: Optional[Path],
    diff_path: Path,
    force: bool,
    assume_dfu: bool = False,
    *,
    erase_chip: bool = False,
    verify: bool = False,
    baudrate: int = 115200,
    runtime_timeout: float = 45.0,
    strict_filter: bool = False,
    exclude_bluetooth: bool = True,
    msp_probe_timeout: float = 2.0,
    confirm_msp: bool = True,
    animate: bool = True,
    anim_connect_mode: str = "block-bob-stagger",
    anim_unplug_mode: str = "block-bob-solo",
) -> int:
    """Run orchestrate() in a loop for batch flashing.
    Loop: wait for connect -> run a single orchestrate cycle -> wait for unplug -> repeat.
    Ctrl+C to stop.
    """
    cycles = 0
    try:
        while True:
            # Refresh header for each cycle with current selection and completed cycles count
            print_header(selected_hex=hex_path, selected_diff=diff_path, cycle=cycles)
            # Wait for a device to connect with animated header
            _ = wait_until_connected(
                preferred=port,
                interval=0.2,
                consecutive=2,
                animate=animate,
                anim_mode=anim_connect_mode,
                selected_hex=hex_path,
                selected_diff=diff_path,
            )

            # Run one full cycle
            code = orchestrate(
                port,
                hex_path,
                diff_path,
                force,
                assume_dfu=assume_dfu,
                erase_chip=erase_chip,
                verify=verify,
                baudrate=baudrate,
                runtime_timeout=runtime_timeout,
                strict_filter=strict_filter,
                exclude_bluetooth=exclude_bluetooth,
                msp_probe_timeout=msp_probe_timeout,
                confirm_msp=confirm_msp,
            )
            cycles += 1
            if code == 0:
                logger.info(f"Cycle {cycles}: success")
            else:
                logger.warning(f"Cycle {cycles}: finished with code {code}")

            # Require unplug before proceeding to next device (animate too)
            wait_until_disconnected(
                interval=0.2,
                consecutive=3,
                animate=animate,
                anim_mode=anim_unplug_mode,
                selected_hex=hex_path,
                selected_diff=diff_path,
            )
            # Loop continues and will wait for next connect
    except KeyboardInterrupt:
        logger.info("Batch mode stopped by user")
        return 0


def enter_cli_mode_raw(sender: BetaflightCLISender) -> bool:
    """Enter CLI without triggering sender.enter_cli_mode()'s auto-flash behavior."""
    try:
        resp = sender.send_command("#", wait_time=1.0)
        # Basic heuristic: if we see a prompt or any response, proceed
        return True
    except Exception:
        return False


def send_diff_on_port(port: str, diff_path: Path) -> bool:
    sender = BetaflightCLISender(port)
    try:
        if not sender.connect():
            logger.error(f"Failed to connect to {port}")
            return False
        if not enter_cli_mode_raw(sender):
            logger.warning("Could not confirm CLI prompt; proceeding to send commands anyway")
        if not sender.send_diff_file(str(diff_path)):
            logger.error("Failed to send diff commands")
            return False
        if not sender.save_configuration():
            logger.error("Failed to save configuration")
            return False
        logger.info("Preset diff applied and saved")
        return True
    finally:
        try:
            sender.disconnect()
        except Exception:
            pass


def orchestrate(
    port: Optional[str],
    hex_path: Optional[Path],
    diff_path: Path,
    force: bool,
    assume_dfu: bool = False,
    *,
    erase_chip: bool = False,
    verify: bool = False,
    baudrate: int = 115200,
    runtime_timeout: float = 45.0,
    strict_filter: bool = False,
    exclude_bluetooth: bool = True,
    msp_probe_timeout: float = 2.0,
    confirm_msp: bool = True,
) -> int:
    # Resolve HEX
    if not hex_path:
        hex_path = find_hex_in_dirs(DEFAULT_FIRMWARE_DIRS)
        if not hex_path:
            logger.error("No HEX file found in firmware/ or Firmware/")
            return 2
    hex_path = hex_path.resolve()
    if not hex_path.exists():
        logger.error(f"HEX not found: {hex_path}")
        return 2

    target_version = parse_hex_version(hex_path)
    if target_version:
        logger.info(f"Firmware target from HEX name: {target_version}")
    else:
        logger.warning("Could not parse version from HEX filename; will flash unconditionally if needed")

    need_flash = True
    runtime_port: Optional[str] = None

    if not assume_dfu:
        # Detect current state (VID/PID only; MSP/version probing removed)
        state = detect_fc_state(preferred_port=port, timeout=2.5, confirm_msp=confirm_msp)
        logger.debug(f"Detect state: {state.state}")
        if state.state == 'runtime' and state.port:
            runtime_port = state.port
            if not force:
                if target_version:
                    logger.info(f"Detected runtime on {runtime_port}; skipping flash (version check unavailable). Use --force to flash anyway.")
                else:
                    logger.info(f"Detected runtime on {runtime_port}; skipping flash. Use --force to flash anyway.")
                need_flash = False
            else:
                logger.info("Runtime detected; flashing forced by user.")
        elif state.state == 'dfu':
            logger.info("DFU device detected; will flash")
        else:
            logger.info("No runtime/DFU detected initially; will attempt flashing if needed")
    else:
        logger.info("Assuming DFU is active; skipping runtime detection.")

    # Flash if needed
    if need_flash:
        logger.info("Starting firmware flash...")
        # Show a static header (no Live) so tqdm can render progress cleanly
        try:
            _clear_screen()
        except Exception:
            pass
        if RICH_AVAILABLE:
            print_header(selected_hex=hex_path, selected_diff=diff_path)
        ok = flash_firmware(
            str(hex_path),
            preferred_port=port or runtime_port,
            min_version=target_version,
            force=force,
            baudrate=baudrate,
            erase_chip=erase_chip,
            assume_dfu=assume_dfu,
            verify=verify,
        )
        if not ok:
            logger.error("Firmware flash failed")
            return 3
        logger.info("Firmware flash complete")
        # After flash, wait for runtime to reappear to send config
        runtime_port = ensure_runtime_port(preferred=port, timeout=runtime_timeout, msp_probe_timeout=msp_probe_timeout)
        if not runtime_port:
            logger.error("Runtime did not reappear after flash; cannot send config")
            return 4
    else:
        # Ensure we have a runtime port available
        runtime_port = runtime_port or ensure_runtime_port(preferred=port, timeout=runtime_timeout, msp_probe_timeout=msp_probe_timeout)
        if not runtime_port:
            logger.error("Could not find a runtime port to send config")
            return 5

    # Validate diff path
    if not diff_path.exists():
        logger.error(f"Preset diff not found: {diff_path}")
        return 6

    # Send config
    logger.info(f"Sending preset diff on {runtime_port} from {diff_path}")
    if not send_diff_on_port(runtime_port, diff_path):
        logger.error("Failed to apply preset diff")
        return 7

    logger.info("Orchestration complete")
    return 0


if __name__ == "__main__":
    p = argparse.ArgumentParser(description="WREKD flash+configure orchestrator")
    p.add_argument("--port", help="Preferred runtime serial port", default=None)
    p.add_argument("--hex", help="Path to HEX file (if omitted, wizard will prompt)", default=None)
    p.add_argument("--diff", help="Path to Betaflight diff preset (if omitted, wizard will prompt)", default=None)
    p.add_argument("--force", action="store_true", help="Force flashing regardless of current version")
    p.add_argument("--verbose", action="store_true", help="Enable debug logging")
    p.add_argument("--quiet", action="store_true", help="Only warnings and errors")
    p.add_argument("--assume-dfu", action="store_true", help="Assume device is already in DFU; skip runtime detection and DFU reboot")
    p.add_argument("--full-erase", action="store_true", help="Perform full-chip erase (otherwise per-page erase)")
    p.add_argument("--verify", action="store_true", help="Read-back verify after programming")
    p.add_argument("--baud", type=int, default=115200, help="Runtime baudrate used for DFU reboot ('bl')")
    p.add_argument("--single", action="store_true", help="Run a single flash+configure cycle and exit (default: batch mode loop)")
    # Runtime detection tuning
    p.add_argument("--runtime-timeout", type=float, default=45.0, help="Seconds to wait for runtime to reappear after flash")
    p.add_argument(
        "--msp-probe-timeout",
        type=float,
        default=2.0,
        help="Per-port MSP probe timeout for MSP probes (candidate scan and post-flash wait)",
    )
    p.add_argument("--strict-filter", action="store_true", help="Do not fallback to probing all ports; only keyword/VID/PID matches")
    p.add_argument("--include-bluetooth", action="store_true", help="Include Bluetooth/modem-like serial ports in candidate scan")
    # Fast runtime detection control
    g = p.add_mutually_exclusive_group()
    g.add_argument(
        "--confirm-msp",
        dest="confirm_msp",
        action="store_true",
        help="Confirm runtime by MSP probing when detecting (default)",
    )
    g.add_argument(
        "--no-confirm-msp",
        dest="confirm_msp",
        action="store_false",
        help="Accept ST VCP (0483:5740) as runtime without MSP probing for speed",
    )
    p.set_defaults(confirm_msp=True)
    # Animation controls
    p.add_argument("--no-anim", action="store_true", help="Disable animated ASCII header during connect/unplug waits")
    p.add_argument(
        "--anim-connect",
        choices=["block-bob", "block-bob-stagger", "block-bob-solo", "sine-gentle"],
        default="block-bob-stagger",
        help="Animation mode during connect wait (default: block-bob-stagger)",
    )
    p.add_argument(
        "--anim-unplug",
        choices=["block-bob", "block-bob-stagger", "block-bob-solo", "sine-gentle"],
        default="block-bob-solo",
        help="Animation mode during unplug wait (default: block-bob-solo)",
    )
    p.add_argument(
        "--anim-flash",
        choices=["block-bob", "block-bob-stagger", "block-bob-solo", "sine-gentle"],
        default="block-bob",
        help="Reserved for future use: flashing stage animation (currently disabled to keep tqdm clean)",
    )
    args = p.parse_args()

    level = logging.INFO
    if args.verbose:
        level = logging.DEBUG
    elif args.quiet:
        level = logging.WARNING
    logging.basicConfig(level=level, format="%(levelname)s: %(message)s")

    # Configure logging before printing header
    if args.single:
        # Single-shot mode
        # Run wizard if any of the paths are missing
        hex_path = Path(args.hex) if args.hex else None
        diff_path = Path(args.diff) if args.diff else None
        if not hex_path or not diff_path:
            hx, df = run_wizard()
            if not hx or not df:
                sys.exit(1)
            hex_path, diff_path = hx, df
        # Show header once with selections
        print_header(selected_hex=hex_path, selected_diff=diff_path)
        code = orchestrate(
            args.port,
            hex_path,
            diff_path,
            args.force,
            assume_dfu=args.assume_dfu,
            erase_chip=args.full_erase,
            verify=args.verify,
            baudrate=args.baud,
            runtime_timeout=args.runtime_timeout,
            strict_filter=args.strict_filter,
            exclude_bluetooth=(not args.include_bluetooth),
            msp_probe_timeout=args.msp_probe_timeout,
            confirm_msp=args.confirm_msp,
        )
        sys.exit(code)
    else:
        # Default: batch mode
        # Run wizard if any of the paths are missing
        hex_path = Path(args.hex) if args.hex else None
        diff_path = Path(args.diff) if args.diff else None
        if not hex_path or not diff_path:
            hx, df = run_wizard()
            if not hx or not df:
                sys.exit(1)
            hex_path, diff_path = hx, df
        print_header(selected_hex=hex_path, selected_diff=diff_path)
        logger.info("Batch mode: waiting for boards. Press Ctrl+C to stop.")
        code = batch_orchestrate(
            args.port,
            hex_path,
            diff_path,
            args.force,
            assume_dfu=args.assume_dfu,
            erase_chip=args.full_erase,
            verify=args.verify,
            baudrate=args.baud,
            runtime_timeout=args.runtime_timeout,
            strict_filter=args.strict_filter,
            exclude_bluetooth=(not args.include_bluetooth),
            msp_probe_timeout=args.msp_probe_timeout,
            confirm_msp=args.confirm_msp,
            animate=(not args.no_anim),
            anim_connect_mode=args.anim_connect,
            anim_unplug_mode=args.anim_unplug,
        )
        sys.exit(code)
