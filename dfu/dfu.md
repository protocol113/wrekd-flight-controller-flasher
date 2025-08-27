# DFU Flashing Utilities Documentation

This document provides an overview of the `dfu.py` script, which is used for flashing firmware to STM32 microcontrollers using the DFU (Device Firmware Upgrade) protocol.

## `dfu.py`

This script provides a set of utilities for flashing Betaflight firmware from an Intel HEX file to a flight controller using DFU. It is designed to be used within a larger orchestration script but can also be run as a standalone tool for testing.

### Key Features:

-   **State Detection:** Detects whether the flight controller is in runtime (USB VCP) mode or DFU mode using VID/PID fingerprints (no MSP probing).
-   **Automatic DFU Reboot:** Can reboot the flight controller from runtime mode into DFU mode by sending a `bl` (bootloader) command.
-   **Smart DFU Interface Selection:** Prefers the DFU interface that corresponds to the internal flash memory of the microcontroller.
-   **Selective Erase:** By default, it only erases the flash memory pages that will be written to, making the flashing process faster. A full chip erase can also be performed.
-   **Programming and Verification:** Programs the firmware and can optionally verify that the data was written correctly.
-   **Robust Error Handling:** Includes error handling and timeouts to manage the DFU process.

### Main Functions

The primary functions intended for use by other scripts are:

-   `detect_fc_state()`: Detects the current state of the flight controller (wraps VID/PID-only detection from `utils.auto_detect.detect_fc_port_and_state()`).
-   `wait_for_runtime()`: Waits for the flight controller to enter runtime (MSP) mode.
-   `flash_firmware()`: The main function that orchestrates the entire flashing process.

### `Stm32Dfu` Class

The `Stm32Dfu` class handles the low-level communication with the STM32 device in DFU mode. It implements the DfuSe protocol, including commands for setting the address, erasing pages, and downloading/uploading data.

### Command-Line Usage

When run as a script, `dfu.py` can be used to flash a firmware file from the command line.

**Example:**

```bash
python dfu.py path/to/your/firmware.hex --port /dev/ttyUSB0 --verify
```

-   `hex`: The path to the Intel HEX firmware file.
-   `--port`: (Optional) The preferred serial port for runtime detection.
-   `--verify`: (Optional) Verify the flash write by reading the data back.
-   `--full-erase`: (Optional) Perform a full-chip erase before flashing.
-   `--assume-dfu`: (Optional) Skip the initial device detection and assume it is already in DFU mode.

### Notes on Detection

-   Detection is based on USB VID/PID only: DFU (0483:DF11 via `pyusb`), Runtime VCP (0483:5740 via `pyserial`).
-   MSP is not used for detection; firmware version probing is not performed.
-   Orchestrator will skip flashing when a runtime port is present unless `--force` is provided.
