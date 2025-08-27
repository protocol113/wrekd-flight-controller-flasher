# CLI Scripts Documentation

This document provides an overview of the scripts located in the `cli` directory. These scripts are used to interact with Betaflight flight controllers via the command-line interface (CLI) and MSP (MultiWii Serial Protocol).

## `betaflight_cli.py`

This module provides a reusable `BetaflightCLI` class for communicating with a Betaflight flight controller's command-line interface.

### Key Features:

- **Connection Management:** Connect to and disconnect from the flight controller's serial port.
- **CLI Mode:** Enter and exit the Betaflight CLI mode.
- **Command Execution:** Send individual commands or a batch of commands for efficient configuration.
- **Information Retrieval:** Get the firmware version, status, and configuration `diff`.
- **Configuration:** Save the configuration to the flight controller's EEPROM.
- **Device Detection:** Utility functions to detect available flight controller ports and wait for a device to be connected.

### `BetaflightCLI` Class

The core of this module is the `BetaflightCLI` class, which encapsulates the logic for CLI communication.

**Example Usage:**

```python
from betaflight_cli import BetaflightCLI, wait_for_flight_controller

# Wait for a flight controller to be connected
port = wait_for_flight_controller()
if not port:
    exit()

cli = BetaflightCLI(port)

if cli.connect():
    if cli.enter_cli_mode():
        # Get firmware version
        version_info = cli.get_version_info()
        if version_info:
            print(f"Firmware version: {version_info['version']}")

        # Send a command
        status = cli.get_status()
        if status:
            print(f"Status: {status}")

        # Save and exit
        cli.save_configuration()
    cli.disconnect()
```

## `cli_operations.py`

This script provides a set of higher-level functions that use the `BetaflightCLI` class to perform common CLI operations. It also includes a simple menu-driven interface for interactive use.

### Key Functions:

- `check_version()`: Connects to the flight controller and prints its firmware version.
- `send_custom_commands()`: Sends a predefined list of custom commands to the flight controller.
- `send_commands_from_file()`: Loads commands from a `diff.txt` file and sends them to the flight controller.
- `get_fc_info()`: Retrieves and displays the version, status, and a summary of the configuration.
- `save_diff_to_presets()`: Saves the current flight controller configuration to a file in the `presets` directory, named with the current date, pilot name, and craft name.

### Interactive Menu

When run as the main script, `cli_operations.py` provides a menu to execute the functions listed above.

## `set_craft_name.py`

This script is a command-line tool for setting the "craft name" on a Betaflight flight controller using the MSP protocol.

### How It Works:

1.  **Wait for Device:** It waits for a flight controller to be connected in runtime (MSP) mode.
2.  **Set Name:** It sends an MSP command (`MSP2_SET_TEXT`) to set the craft name.
3.  **Save:** It saves the change to the flight controller's EEPROM.
4.  **Verify:** It can optionally read the name back to verify that it was set correctly.

### Command-Line Usage:

```bash
python set_craft_name.py --name "MyAwesomeQuad" --port /dev/ttyUSB0
```

-   `--name`: The craft name to set.
-   `--port`: (Optional) The serial port to use.
-   `--baud`: (Optional) The baud rate for the serial connection.
-   `--no-verify`: (Optional) Skip the verification step.
