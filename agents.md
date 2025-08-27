# WREKD Flasher - Agent README

This document provides a detailed, context-rich overview of the WREKD Flasher project, designed to be easily understood by an AI agent. It outlines the project's architecture, core components, and their interactions.

## 1. Project Overview

The WREKD Flasher is a Python-based command-line utility for flashing and configuring Betaflight flight controllers. It provides a modular and extensible framework for interacting with flight controller hardware through various protocols, including DFU (Device Firmware Upgrade), MSP (MultiWii Serial Protocol), and the Betaflight CLI.

The project is orchestrated by a main script, `orchestrate.py`, which provides a user-friendly menu to access the different functionalities.

## 2. Directory Structure

The project is organized into the following directories:

-   **`/` (Root):** Contains the main entry point script (`orchestrate.py`) and other high-level scripts.
-   **`cli/`:** Contains modules for interacting with the Betaflight command-line interface.
-   **`dfu/`:** Contains modules for flashing the flight controller's firmware using the DFU protocol.
-   **`dshot/`:** Contains definitions for DSHOT commands used for ESC control.
-   **`msp/`:** Contains modules for communicating with the flight controller using the MSP protocol.
-   **`utils/`:** Contains helper utilities for tasks like device auto-detection and parsing HEX files.
-   **`Firmware/`:** Stores firmware files in the `.hex` format.
-   **`presets/`:** Stores configuration `diff` files.

## 3. Core Modules and Interactions

The project is built around a set of core modules that work together to provide the flashing and configuration functionalities.

### `utils` Module

This is a foundational module that provides low-level utilities used by other modules.

-   **`auto_detect.py`:** This is a critical component that detects the state of the flight controller. It can determine if the device is in **DFU mode** (for flashing) or **runtime mode** (for configuration via MSP or CLI). This allows the orchestrator to know which operations are possible.
-   **`hex_parser.py`:** This utility reads and parses Intel HEX files, which contain the firmware to be flashed to the flight controller. The `dfu` module uses this to get the firmware data.

### `msp` Module

This module handles communication with the flight controller when it is in runtime mode, using the MSP protocol.

-   **`mspcodes.py`:** Defines all the MSP command codes as constants.
-   **`msp_protocol.py`:** Implements the low-level MSP state machine for sending and receiving messages. The `MspUtil` class provides a high-level interface for this.

### `cli` Module

This module is used for interacting with the Betaflight CLI, which is a powerful way to configure the flight controller.

-   **`betaflight_cli.py`:** The `BetaflightCLI` class in this module provides a robust way to send commands to the CLI, enter and exit CLI mode, and save the configuration.
-   **`cli_operations.py`:** Provides higher-level functions that use `BetaflightCLI` to perform common tasks like checking the firmware version or sending a batch of commands from a file.
-   **`set_craft_name.py`:** A specialized script that uses MSP to set the craft name.

### `dfu` Module

This module is responsible for flashing the firmware onto the flight controller.

-   **`dfu.py`:** This script orchestrates the DFU flashing process. It uses `utils.auto_detect.py` to ensure the device is in DFU mode. If not, it can use the `cli` module to send a command to reboot the device into DFU mode. It then uses the `pyusb` library to communicate with the device and flash the firmware, which it reads from a HEX file using `utils.hex_parser.py`.

### `dshot` Module

-   **`dshot_command.py`:** This module simply defines the DSHOT commands as Python `Enum`s. It does not implement any logic but provides a clear and safe way to reference these commands in other parts of the application.

### Module Interaction Flow

1.  The main script, **`orchestrate.py`**, presents the user with a menu of options.
2.  If the user chooses to **flash firmware**, `orchestrate.py` calls the `flash_firmware` function in the **`dfu`** module.
    -   The `dfu` module uses **`utils.auto_detect.py`** to check the device's state.
    -   If the device is in runtime mode, the `dfu` module may use the **`cli`** module to send a reboot command.
    -   Once in DFU mode, the `dfu` module uses **`utils.hex_parser.py`** to read the firmware file and then proceeds with flashing.
3.  If the user chooses a **CLI-based operation** (e.g., sending commands, saving a diff), `orchestrate.py` calls the relevant functions in the **`cli`** module.
    -   The `cli` module uses the serial connection to communicate with the flight controller's CLI.
4.  If the user chooses to **set the craft name**, `orchestrate.py` calls the **`set_craft_name.py`** script, which uses the **`msp`** module to send the appropriate MSP command.

## 4. Key Scripts and Entry Points

-   **`orchestrate.py`:** This is the main entry point for the application. To run the WREKD Flasher, execute this script:

    ```bash
    python orchestrate.py
    ```

-   **`betaflight_cli_sender.py`:** A standalone tool for sending CLI commands.

    ```bash
    python betaflight_cli_sender.py --port <serial_port> --file <path_to_commands>
    ```

-   **`dfu/dfu.py`:** Can be used as a standalone script for testing the DFU flashing functionality.

    ```bash
    python dfu/dfu.py <path_to_firmware.hex>
    ```

## 5. Dependencies

The project relies on the following key Python libraries:

-   **`pyserial`:** For serial communication with the flight controller (for MSP and CLI).
-   **`pyusb`:** For communicating with the flight controller in DFU mode.
-   **`rich`:** For creating a rich and user-friendly command-line interface.
-   **`tqdm`:** For displaying progress bars during long-running operations like flashing.
