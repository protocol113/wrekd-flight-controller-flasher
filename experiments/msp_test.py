#!/usr/bin/env python3
import argparse
import struct
import sys
import time

import serial
from serial.tools import list_ports

from msp.msp_protocol import MspUtil
from msp.mspcodes import MSPCodes


def select_port(cli_port: str | None) -> str | None:
    if cli_port:
        return cli_port
    ports = list(list_ports.comports())
    if len(ports) == 0:
        print("No serial ports detected. Plug in the FC and specify --port if needed.")
        return None
    if len(ports) == 1:
        p = ports[0].device
        print(f"Auto-selected port: {p}")
        return p
    print("Multiple ports detected. Please specify one with --port:")
    for p in ports:
        print(f" - {p.device}: {p.description}")
    return None


def parse_api_version(data: bytes) -> str:
    if len(data) >= 3:
        msp_proto, major, minor = struct.unpack('<BBB', data[:3])
        return f"{major}.{minor}.0"
    return "unknown"


def parse_fc_variant(data: bytes) -> str:
    try:
        return data.decode('utf-8', errors='ignore').strip('\x00')
    except Exception:
        return data.hex()


def parse_fc_version(data: bytes) -> str:
    if len(data) >= 3:
        major, minor, patch = struct.unpack('<BBB', data[:3])
        return f"{major}.{minor}.{patch}"
    return "unknown"


def parse_board_info(data: bytes) -> dict:
    info = {}
    try:
        if len(data) >= 6:
            info['board_id'] = data[0:4].decode('utf-8', errors='ignore')
            info['hw_rev'] = struct.unpack('<H', data[4:6])[0]
        # Attempt to parse variable strings (target, board name) if present
        if len(data) > 9:
            tail = data[9:]
            parts = tail.split(b'\x00')
            if len(parts) > 0 and parts[0]:
                info['target_name'] = parts[0].decode('utf-8', errors='ignore')
            if len(parts) > 1 and parts[1]:
                info['board_name'] = parts[1].decode('utf-8', errors='ignore')
    except Exception:
        pass
    info['raw_hex'] = data.hex()
    return info


def parse_build_info(data: bytes) -> str:
    try:
        # Often a null-terminated ASCII string
        s = data.split(b'\x00')[0]
        return s.decode('utf-8', errors='ignore').strip()
    except Exception:
        return data.hex()


def parse_status_ex(data: bytes) -> dict:
    # Structure may vary by API; try a common one and fall back to raw
    result = { 'raw_len': len(data) }
    try:
        if len(data) >= 15:
            cycle_time, i2c_errors, sensors, flight_mode, profile, cpuload = struct.unpack('<HHIIBH', data[:15])
            result.update({
                'cycle_time_us': cycle_time,
                'cpu_load_pct': cpuload,
                'flight_mode_bits': flight_mode,
                'profile': profile,
                'i2c_errors': i2c_errors,
                'sensors_bits': sensors,
            })
    except Exception:
        pass
    return result


def main():
    parser = argparse.ArgumentParser(description='MSP connectivity test for Betaflight flight controllers')
    parser.add_argument('--port', help='Serial port of the FC (e.g., /dev/ttyACM0, COM3)')
    parser.add_argument('--baud', type=int, default=115200, help='Baud rate (default: 115200)')
    parser.add_argument('--samples', type=int, default=5, help='Number of STATUS_EX samples to read (default: 5)')
    args = parser.parse_args()

    port = select_port(args.port)
    if not port:
        sys.exit(1)

    print(f"Opening {port} @ {args.baud}...")
    try:
        msp = MspUtil(port, args.baud)
    except serial.SerialException as e:
        print(f"Error opening serial port {port}: {e}")
        sys.exit(1)

    try:
        print("\n== Basic Info ==")
        api_raw = msp.send_and_wait(MSPCodes.MSP_API_VERSION)
        if not api_raw:
            print("No response to MSP_API_VERSION. Is the FC connected and not in DFU/bootloader?")
            sys.exit(2)
        api_version = parse_api_version(api_raw)
        print(f"API Version: {api_version}")

        fc_variant_raw = msp.send_and_wait(MSPCodes.MSP_FC_VARIANT)
        fc_variant = parse_fc_variant(fc_variant_raw) if fc_variant_raw else 'n/a'
        print(f"FC Variant: {fc_variant}")

        fc_ver_raw = msp.send_and_wait(MSPCodes.MSP_FC_VERSION)
        fc_version = parse_fc_version(fc_ver_raw) if fc_ver_raw else 'n/a'
        print(f"FC Version: {fc_version}")

        board_info_raw = msp.send_and_wait(MSPCodes.MSP_BOARD_INFO)
        if board_info_raw:
            board = parse_board_info(board_info_raw)
            print(f"Board ID: {board.get('board_id', 'n/a')}, HW Rev: {board.get('hw_rev', 'n/a')}")
            if board.get('target_name'):
                print(f"Target Name: {board['target_name']}")
            if board.get('board_name'):
                print(f"Board Name: {board['board_name']}")
        else:
            print("MSP_BOARD_INFO: no response")

        build_info_raw = msp.send_and_wait(MSPCodes.MSP_BUILD_INFO)
        if build_info_raw:
            print(f"Build Info: {parse_build_info(build_info_raw)}")
        else:
            print("MSP_BUILD_INFO: no response")

        # Optional MSPv2 request to validate v2 path
        try:
            mcu_info = msp.send_and_wait(MSPCodes.MSP2_MCU_INFO)
            if mcu_info:
                print(f"MSP2_MCU_INFO (len={len(mcu_info)}): {mcu_info.hex()}")
            else:
                print("MSP2_MCU_INFO: no response (may not be supported)")
        except Exception as e:
            print(f"MSP2_MCU_INFO request error: {e}")

        print("\n== STATUS_EX samples ==")
        for i in range(args.samples):
            status_raw = msp.send_and_wait(MSPCodes.MSP_STATUS_EX, timeout=1.0)
            status = parse_status_ex(status_raw) if status_raw else {'error': 'no response'}
            print(f"Sample {i+1}: {status}")
            time.sleep(0.2)

    finally:
        try:
            msp.serial.close()
        except Exception:
            pass


if __name__ == '__main__':
    main()
