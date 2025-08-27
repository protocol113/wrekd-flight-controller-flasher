#!/usr/bin/env python3
"""
Orchestrate detection and configuration of a Betaflight flight controller.
- Waits until a controller is connected in runtime (MSP) mode
- Connects via MSP and sets Craft Name using MSP2_SET_TEXT (MSP2TEXT_CRAFT_NAME)
- Saves to EEPROM and verifies by reading back via MSP2_GET_TEXT
"""
import sys
import time
import argparse
from pathlib import Path

# Ensure project root is on sys.path so 'msp' (sibling dir) is importable when running from cli/
REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from msp.msp_protocol import MspUtil
from msp.mspcodes import MSPCodes
from utils import auto_detect


def wait_for_runtime(preferred_port=None, interval=0.5, max_wait=None, baud=115200, timeout=1.0):
    """Poll detect_state() until runtime is found. Returns port or None on timeout."""
    start = time.time()
    while True:
        res = auto_detect.detect_state(preferred_port=preferred_port, baudrate=baud, timeout=timeout)
        if res.state == 'runtime' and res.port:
            return res.port
        if max_wait is not None and (time.time() - start) > max_wait:
            return None
        time.sleep(interval)


def set_craft_name(port: str, baud: int, name: str, verify: bool = True) -> bool:
    """Set the Craft Name via MSP2_SET_TEXT and optionally verify via MSP2_GET_TEXT."""
    msp = MspUtil(port, baudrate=baud)

    # Build MSP2_SET_TEXT payload: [subtype=CRAFT_NAME][len][utf8 text]
    text_bytes = name.encode('utf-8')
    if len(text_bytes) > 64:
        # Conservative cap to avoid overflow into buffers; BF typically allows up to 32
        text_bytes = text_bytes[:64]
    payload = bytearray([MSPCodes.CRAFT_NAME, len(text_bytes)])
    payload.extend(text_bytes)

    # Send SET_TEXT (no response expected on some targets)
    msp.send_message(MSPCodes.MSP2_SET_TEXT, payload)

    # Persist to EEPROM
    msp.send_and_wait(MSPCodes.MSP_EEPROM_WRITE, timeout=2.0)

    if not verify:
        return True

    # Verify by reading back MSP2_GET_TEXT
    resp = msp.send_and_wait(MSPCodes.MSP2_GET_TEXT, data=[MSPCodes.CRAFT_NAME], timeout=2.0)
    if resp is None:
        print("Warning: No response to MSP2_GET_TEXT; unable to verify.")
        return False

    data = bytes(resp)
    value_bytes = data
    # Handle common layouts: [subtype,len,text], [subtype,text], [len,text], [text]
    if len(data) >= 2 and data[0] == MSPCodes.CRAFT_NAME and data[1] <= 64:
        L = data[1]
        value_bytes = data[2:2+L]
    elif len(data) >= 1 and data[0] == MSPCodes.CRAFT_NAME:
        value_bytes = data[1:]
    elif len(data) >= 1 and data[0] <= 64:
        L = data[0]
        value_bytes = data[1:1+L]
    else:
        value_bytes = data

    value = value_bytes.decode('utf-8', errors='ignore').rstrip('\x00').strip()

    print(f"Read-back craft_name: '{value}'")
    return value == name


def main():
    parser = argparse.ArgumentParser(description='Detect FC and set Craft Name via MSP2_SET_TEXT')
    parser.add_argument('--name', default='Hello World!', help='Craft name to set (default: "Hello World!")')
    parser.add_argument('--port', help='Preferred serial port to probe first')
    parser.add_argument('--baud', type=int, default=115200, help='Baudrate for MSP (default: 115200)')
    parser.add_argument('--interval', type=float, default=0.5, help='Polling interval when waiting (default: 0.5s)')
    parser.add_argument('--wait-timeout', type=float, default=None, help='Max seconds to wait for runtime (default: infinite)')
    parser.add_argument('--probe-timeout', type=float, default=1.0, help='Per-detect probe timeout (default: 1.0s)')
    parser.add_argument('--no-verify', action='store_true', help='Skip verifying via MSP2_GET_TEXT')
    args = parser.parse_args()

    print('Waiting for flight controller (runtime MSP)...')
    port = wait_for_runtime(preferred_port=args.port, interval=args.interval, max_wait=args.wait_timeout, baud=args.baud, timeout=args.probe_timeout)
    if not port:
        print('Timed out waiting for runtime device.')
        sys.exit(1)

    print(f'Found runtime device on {port}. Setting craft_name to: {args.name}')
    ok = set_craft_name(port, args.baud, args.name, verify=(not args.no_verify))
    if ok:
        print('Success: craft_name updated.')
        sys.exit(0)
    else:
        print('Completed, but verification failed. The value may not have been updated.')
        sys.exit(2)


if __name__ == '__main__':
    main()
