# MSP Protocol Documentation

This document provides an overview of the scripts in the `msp` directory, which are used for communicating with a Betaflight flight controller using the MultiWii Serial Protocol (MSP).

## `msp_protocol.py`

This module implements the logic for sending and receiving MSP messages. It contains two main classes:

### `MspProtocol` Class

This class handles the low-level parsing of MSP messages. It uses a state machine to process incoming data from the serial port and can decode both MSP V1 and V2 messages. It validates the message checksums to ensure data integrity.

### `MspUtil` Class

This class provides a user-friendly API for interacting with the flight controller over MSP. It handles the details of serial communication and uses the `MspProtocol` class to parse the responses.

**Key Methods:**

-   `send_message(code, data)`: Constructs and sends an MSP message with a given command code and optional data.
-   `read_responses()`: Reads and processes any available data from the serial port.
-   `get_data(code, callback)`: Sends a request for data and registers a callback function to handle the response asynchronously.
-   `send_and_wait(code, data, timeout)`: Sends a message and waits for a response, making it a synchronous (blocking) call.

## `mspcodes.py`

This module defines the `MSPCodes` class, which contains a comprehensive list of integer constants representing the various MSP commands. These codes are used to identify the type of data being requested or sent.

### Examples of MSP Codes:

-   `MSP_API_VERSION`: Get the version of the MSP API.
-   `MSP_FC_VARIANT`: Get the flight controller software variant (e.g., Betaflight).
-   `MSP_FC_VERSION`: Get the firmware version.
-   `MSP_STATUS_EX`: Get extended real-time status information.
-   `MSP_SET_NAME`: Set the craft name.
-   `MSP2_SET_TEXT`: A newer MSP V2 command for setting text-based values.

By using these codes, the `MspUtil` class can send specific requests to the flight controller and correctly interpret the responses.
