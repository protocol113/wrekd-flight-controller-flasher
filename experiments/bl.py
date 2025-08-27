#!/usr/bin/env python3
"""
Very simple helper to send the Betaflight CLI command 'bl' to reboot the FC into DFU mode.

Usage:
  python3 bl.py                # auto-pick a likely FC serial port
  python3 bl.py --port /dev/tty.usbmodemXXXX --baud 115200
"""
import sys
import time
import argparse

try:
    import serial
    import serial.tools.list_ports
except Exception as e:
    print(f"pyserial not available: {e}")
    sys.exit(1)

# Try to use our helper for better port selection, but keep a fallback.
try:
    from utils.auto_detect import list_candidate_ports
except Exception:
    def list_candidate_ports():
        return [p.device for p in serial.tools.list_ports.comports()]

def pick_port(preferred: str | None) -> str | None:
    if preferred:
        return preferred
    ports = list_candidate_ports()
    return ports[0] if ports else None

def send_bl(port: str, baud: int = 115200, wait: float = 0.25) -> bool:
    ser = None
    try:
        ser = serial.Serial(port, baudrate=baud, timeout=0.2)
        # Clear any pending input
        try:
            ser.reset_input_buffer()
        except Exception:
            pass
        # Enter CLI and then send 'bl'
        ser.write(b"#\r\n")
        ser.flush()
        time.sleep(wait)
        # Drain any prompt text (optional)
        try:
            while ser.in_waiting > 0:
                _ = ser.read(ser.in_waiting)
                time.sleep(0.02)
        except Exception:
            pass
        # Send the reboot-to-DFU command
        ser.write(b"bl\r\n")
        ser.flush()
        print(f"Sent 'bl' to {port} (@{baud} baud). The FC should reboot into DFU.")
        return True
    except serial.SerialException as e:
        print(f"Serial error on {port}: {e}")
        return False
    except Exception as e:
        print(f"Failed to send 'bl' on {port}: {e}")
        return False
    finally:
        try:
            if ser and ser.is_open:
                ser.close()
        except Exception:
            pass


def main():
    ap = argparse.ArgumentParser(description="Send Betaflight CLI 'bl' (reboot to DFU)")
    ap.add_argument('--port', help='Serial port for the FC (auto-detect if omitted)')
    ap.add_argument('--baud', type=int, default=115200, help='Baud rate (default: 115200)')
    ap.add_argument('--wait', type=float, default=0.25, help='Delay after entering CLI before sending bl (seconds)')
    args = ap.parse_args()

    port = pick_port(args.port)
    if not port:
        print("No serial ports found. Plug in the FC or specify --port.")
        sys.exit(2)

    ok = send_bl(port, baud=args.baud, wait=args.wait)
    sys.exit(0 if ok else 1)


if __name__ == '__main__':
    main()
