"""
FC Auto-Detection Utility

This module provides a simple and fast way to detect the state and port of a
connected flight controller. It is designed to be robust and avoid the hangs
that can occur when probing multiple serial ports.

The detection logic is based on the successful approach from 'experiments/detect_states.py'.

States:
- 'runtime': An STMicroelectronics VCP (Virtual COM Port) is present.
- 'dfu': An STMicroelectronics DFU (Device Firmware Upgrade) device is present.
- 'disconnected': Neither a runtime nor a DFU device is found.

This utility does NOT perform any MSP communication for detection, relying solely on
USB VID/PID fingerprints for speed and reliability.
"""
import logging
from dataclasses import dataclass
from typing import List, Optional, Tuple

try:
    import serial.tools.list_ports
except ImportError:
    print("pyserial is required. Please run: pip install pyserial")
    raise

try:
    import usb.core
    PYUSB_AVAILABLE = True
except ImportError:
    PYUSB_AVAILABLE = False

# Logger for this module
logger = logging.getLogger(__name__)

# --- Constants ---
# STMicroelectronics Vendor ID
ST_VID = 0x0483
# STMicroelectronics Virtual COM Port (Runtime) Product ID
ST_VCP_PID = 0x5740
# STMicroelectronics DFU (Bootloader) Product ID
ST_DFU_PID = 0xDF11

@dataclass
class FCState:
    """Represents the detected state of the flight controller."""
    state: str  # 'runtime', 'dfu', or 'disconnected'
    port: Optional[str] = None

def is_dfu_present() -> bool:
    """
    Checks for the presence of an STMicroelectronics DFU device using pyusb.
    Returns True if a DFU device is found, False otherwise.
    """
    if not PYUSB_AVAILABLE:
        logger.warning("pyusb is not installed. DFU detection is disabled. Run: pip install pyusb")
        return False
    try:
        return usb.core.find(idVendor=ST_VID, idProduct=ST_DFU_PID) is not None
    except Exception as e:
        # This can happen due to permissions issues or other USB problems.
        logger.error(f"An error occurred during DFU detection: {e}")
        return False

def find_vcp_port() -> Optional[str]:
    """
    Scans serial ports and returns the device path of the first STMicroelectronics
    VCP (runtime) port found.
    Returns the port name (e.g., '/dev/ttyACM0') or None if not found.
    """
    try:
        ports = serial.tools.list_ports.comports()
        for p in ports:
            if p.vid == ST_VID and p.pid == ST_VCP_PID:
                logger.debug(f"Found ST VCP at port: {p.device}")
                return p.device
    except Exception as e:
        logger.error(f"An error occurred while scanning for serial ports: {e}")
    return None

def detect_fc_port_and_state() -> FCState:
    """
    Detects the flight controller's current state and port.

    This is the primary function of the module. It checks for DFU mode first,
    then for a runtime VCP port.

    The check order is important:
    1. DFU Mode: A device in DFU mode is definitively in that state.
    2. Runtime Mode: If not in DFU, check for a VCP.
    3. Disconnected: If neither is found.

    Returns:
        FCState: A dataclass containing the detected 'state' and 'port'.
                 The 'port' is only populated for the 'runtime' state.
    """
    logger.debug("Starting FC state detection...")

    # 1. Check for DFU mode first, as it's the most specific state.
    if is_dfu_present():
        logger.info("DFU device detected.")
        return FCState(state='dfu')

    # 2. If not in DFU, check for a runtime VCP port.
    vcp_port = find_vcp_port()
    if vcp_port:
        logger.info(f"Runtime device detected on port {vcp_port}.")
        return FCState(state='runtime', port=vcp_port)

    # 3. If neither DFU nor VCP is found, it's disconnected.
    logger.info("No FC detected in DFU or runtime mode.")
    return FCState(state='disconnected')

# --- Command-Line Interface for direct testing ---
if __name__ == '__main__':
    import time
    import argparse

    # Configure basic logging for the test script
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s - %(levelname)s - %(message)s'
    )

    parser = argparse.ArgumentParser(
        description="Detect FC port and state (runtime, dfu, disconnected)."
    )
    parser.add_argument(
        '--watch',
        action='store_true',
        help="Continuously watch for state changes. Press Ctrl+C to exit."
    )
    parser.add_argument(
        '--interval',
        type=float,
        default=1.0,
        help="Polling interval in seconds when using --watch."
    )
    args = parser.parse_args()

    if not args.watch:
        print("Performing a single detection...")
        result = detect_fc_port_and_state()
        print(f"Result: state='{result.state}', port={result.port}")
    else:
        print(f"Watching for FC state changes every {args.interval}s. Press Ctrl+C to stop.")
        last_state = None
        last_port = None
        try:
            while True:
                current_result = detect_fc_port_and_state()
                if current_result.state != last_state or current_result.port != last_port:
                    print(f"State changed: state='{current_result.state}', port={current_result.port}")
                    last_state = current_result.state
                    last_port = current_result.port
                time.sleep(args.interval)
        except KeyboardInterrupt:
            print("\nStopping watcher.")