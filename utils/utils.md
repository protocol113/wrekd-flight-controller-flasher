# Utilities Documentation

This document provides an overview of the scripts in the `utils` directory. These scripts provide helper functions for device detection and file parsing.

## `auto_detect.py`

This module contains functions for automatically detecting the state of a flight controller. It can determine whether the device is in DFU (Device Firmware Upgrade) mode, runtime (MSP) mode, or if it is not detected.

### Key Functions:

-   `list_candidate_ports()`: Scans for and returns a list of serial ports that might be a flight controller.
-   `get_runtime_info()`: Checks a specific serial port to see if a flight controller is present and in runtime mode by sending an MSP query.
-   `detect_dfu_devices()`: Scans for connected USB devices that are in DFU mode.
-   `detect_state()`: The main function that combines the other functions to determine the overall state of the flight controller. It returns a `DetectionResult` object that contains the detected state (`'dfu'`, `'runtime'`, or `'none'`) and the port or device information.

## `hex_parser.py`

This module provides a simple parser for the Intel HEX file format, which is a common format for firmware images.

### `read_hex_file(file_content)`

This is the main function of the module. It takes the text content of a HEX file as input and returns a dictionary containing:

-   **`raw`**: The raw lines from the file.
-   **`data`**: A list of data blocks, where each block has a starting memory address and a list of data bytes.
-   **`metadata`**: Any metadata extracted from the file.

The parser correctly handles different record types in the HEX file to reconstruct the memory layout of the firmware image.
