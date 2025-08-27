# WREKD Flasher

This is a command-line utility for flashing and configuring Betaflight flight controllers.

## Root Directory Scripts

This section provides an overview of the scripts located in the root directory of the project.

### `orchestrate.py`

This is the main script of the WREKD Flasher application. It provides a menu-driven command-line interface that allows you to perform various operations on your flight controller.

**Key Features:**

-   **Flash Firmware:** Flash new firmware to your flight controller using the DFU protocol.
-   **Send CLI Commands:** Send a batch of CLI commands from a file to configure your flight controller.
-   **Save Configuration:** Save the current configuration of your flight controller to a `diff` file.
-   **Set Craft Name:** Set the craft name on your flight controller.
-   **Check Version:** Check the firmware version of your flight controller.

The script uses the `rich` library to create a user-friendly interface in the terminal.

### `betaflight_cli_sender.py`

This script is a command-line tool for sending CLI commands to a Betaflight flight controller. It can be used to send a single command or a batch of commands from a file.

**Command-Line Usage:**

```bash
python betaflight_cli_sender.py --port /dev/ttyUSB0 --file path/to/commands.txt
```

-   `--port`: The serial port of the flight controller.
-   `--baud`: The baud rate for the serial connection.
-   `--file`: The path to a file containing the CLI commands to be sent.
-   `--command`: A single command to be sent.

### `animation_test.py`

This script is a simple test for displaying animations in the terminal using the `rich` library. It is used for providing visual feedback during long-running operations.

## Major Refactor: Simplified Detection (2025-08-27)

This revision delivers a ground-up refactor of detection and flashing orchestration to improve reliability and responsiveness during hot-plug and post-flash transitions.

**Highlights**

- **Unified, MSP-free detection.** New `utils/auto_detect.py` exposes `detect_fc_port_and_state()` which returns an `FCState` with fields `state` (`'runtime'|'dfu'|'disconnected'`) and optional `port`.
- **VID/PID-only detection.** Runtime is detected by ST VCP VID/PID (0483:5740) via `pyserial`; DFU is detected by ST DFU VID/PID (0483:DF11) via `pyusb`. No MSP probing is performed for detection.
- **`dfu/dfu.py` streamlined.** `detect_fc_state()`, `wait_for_runtime()`, and `flash_firmware()` now rely on `detect_fc_port_and_state()` and a direct DFU presence check. MSP-based helpers were removed.
- **`orchestrate.py` simplified.** All references to legacy helpers (`DetectionResult`, `fast_detect_state`, `list_candidate_ports`, `get_runtime_info`) were removed. Detection flow is now based solely on `FCState`.
- **CLI compatibility preserved.** Existing flags remain available; however, `--confirm-msp/--no-confirm-msp`, `--strict-filter`, and `--include-bluetooth` are effectively no-ops under the new detection model (kept for compatibility and may be removed later).
- **Version gating adjusted.** Since MSP probing is removed, the orchestrator no longer reads the FC firmware version from the device. If a runtime port is present and `--force` is not used, flashing is skipped by default. Use `--force` to flash regardless.

**Rationale**

- Avoid MSP probe latency and serial-port flapping during device transitions.
- Favor a deterministic, robust hot-plug experience using USB fingerprints only.

## Detection Model

Module: `utils/auto_detect.py`

```python
@dataclass
class FCState:
    state: str  # 'runtime', 'dfu', 'disconnected'
    port: Optional[str] = None

def detect_fc_port_and_state() -> FCState:
    ...  # DFU via pyusb first, else VCP via pyserial, else 'disconnected'
```

Priority:

- DFU present → `FCState(state='dfu')`
- Else if ST VCP present → `FCState(state='runtime', port='...')`
- Else → `FCState(state='disconnected')`

## DFU Flashing Pipeline

Module: `dfu/dfu.py`

- Prefers DFU alt setting describing `@Internal Flash` when available.
- Parses ST memory descriptor to derive page layout; erases only necessary pages unless `--full-erase`.
- Uses ST vendor ops (`SET_ADDRESS_POINTER 0x21`, `ERASE 0x41`).
- Streams DNLOAD blocks starting at block 2; ends with zero-length DNLOAD (manifest).
- Does not hard-fail if runtime does not immediately reappear after flashing.

## Orchestrator Flow

Module: `orchestrate.py`

1. Parse target firmware version from HEX filename (used only for logging under the new model).
2. Detect current state via `detect_fc_state()` (wraps `detect_fc_port_and_state()`).
3. If runtime is present and `--force` is not set, skip flashing and apply preset diff.
4. If DFU is present (or `--assume-dfu`), flash via DFU, then wait for runtime to reappear and apply diff.

## Quick Start

Install dependencies:

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

Single-shot flash + configure:

```bash
python3 orchestrate.py --single \
  --hex Firmware/betaflight_4.5.2_STM32F745_FOXEERF745V3_AIO_ed05785c.hex \
  --diff presets/BTFL_cli_TT_20250826_193920_FOXEERF745V3_AIO.txt
```

Batch mode (loop until stopped):

```bash
python3 orchestrate.py \
  --hex Firmware/betaflight_4.5.2_STM32F745_FOXEERF745V3_AIO_ed05785c.hex \
  --diff presets/BTFL_cli_TT_20250826_193920_FOXEERF745V3_AIO.txt
```

Helpful flags:

- `--force` — flash even if runtime is present.
- `--assume-dfu` — skip runtime detection and flash immediately in DFU.
- `--full-erase` — full-chip erase (otherwise selective page erase).
- `--verify` — verify after programming.
- `--baud` — baudrate for the runtime CLI reboot (`bl`).
- `--runtime-timeout` — max seconds to wait for runtime to reappear.
- `--no-confirm-msp` — accepted for compatibility; MSP probing is not used.

Run `python3 orchestrate.py -h` for the full list.

## Breaking Changes

- Removed MSP-based detection/probing. The following helpers were removed or deprecated:
  - `DetectionResult`, `fast_detect_state`, `list_candidate_ports`, `get_runtime_info`.
  - `detect_state()` has been replaced by `detect_fc_port_and_state()`.
- CLI flags `--confirm-msp/--no-confirm-msp`, `--strict-filter`, `--include-bluetooth` are retained for compatibility but have no effect under the new detection model and may be removed in a future release.

## Contributing

Issues and PRs are welcome. Please lint and format code, and include a concise description of user-facing changes.
