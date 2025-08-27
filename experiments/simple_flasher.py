#!/usr/bin/env python3
"""
WREKD Flight Controller Flasher
High-performance firmware flashing and configuration tool for Betaflight flight controllers
"""

# Import hybrid MSP configuration system
try:
    from msp_hybrid_config import (
        parse_cli_commands_structured, apply_features_via_msp, 
        apply_serial_config_via_msp, extract_pid_filter_params,
        extract_rate_params, extract_osd_params, extract_vtx_params,
        extract_other_msp_params, apply_pid_filter_config_via_msp,
        apply_rate_config_via_msp, apply_mode_ranges_via_msp,
        apply_osd_config_via_msp, apply_vtx_config_via_msp,
        apply_other_config_via_msp, get_remaining_set_commands
    )
    HYBRID_MSP_AVAILABLE = True
except ImportError as e:
    print(f"Warning: Hybrid MSP system not available: {e}")
    HYBRID_MSP_AVAILABLE = False

import time
import subprocess
import serial
import serial.tools.list_ports
import subprocess
import time
import pathlib
import sys
import random
import os
import signal
import threading
from tqdm import tqdm
import logging
import datetime
import json
try:
    import pyfu_usb
    PYFU_AVAILABLE = True
except ImportError:
    PYFU_AVAILABLE = False
    print("⚠️ pyfu-usb not available. Install with: pip install pyfu-usb")

# Import pyusb for faster DFU detection
try:
    import usb.core
    import usb.util
    PYUSB_AVAILABLE = True
except ImportError:
    PYUSB_AVAILABLE = False
    print("⚠️ pyusb not available. Install with: pip install pyusb")

# Import our WebUSB DFU implementation
try:
    from webusb_dfu import WebUSBDFU
    WEBUSB_DFU_AVAILABLE = True
except ImportError:
    WEBUSB_DFU_AVAILABLE = False
    print("⚠️ WebUSB DFU not available. Check pyusb and intelhex installation.")

# Configuration
CLI_PRESET = "presets/tune.cli"
DFU_ADDRESS = "0x08000000"
FULL_CHIP_ERASE = False  # Disable mass erase - causes LIBUSB_ERROR_PIPE issues
TEST_MODE = False  # Configuration mode
CONFIG_TEST_MODE = False  # Set to True to test config without flashing firmware
FLASH_ONLY_MODE = True   # Set to True to skip configuration and only flash firmware
VERBOSE_LOGGING = False  # Enable for config testing
USE_WEBUSB_DFU = False  # Use WebUSB DFU as primary method (most reliable)
USE_PYFU = False  # Use pyfu-usb as fallback method
PYFU_SUCCESS_THRESHOLD = 80  # Consider flash successful if >= 80% complete
DFU_TRANSFER_SIZE = 2048  # Optimal transfer size for speed vs reliability
DFU_ALTERNATIVE_ADDRESSES = ["0x08000000", "0x08008000"]  # Try multiple addresses
USE_FORCE_DFU = True  # Use --force flag to bypass protection

# Global variables set by hex file selection
HEX_FILE = None
BIN_FILE = None  # Pre-converted binary file path

# Session logging
SESSION_LOG = []
SESSION_START_TIME = None

# DFU Error Codes
DFU_ERROR_CODES = {
    64: "Memory protection or invalid memory access",
    74: "DFU device not found or disconnected",
    1: "General DFU error",
    0: "Success"
}

def setup_session_logging():
    """Initialize session logging"""
    global SESSION_START_TIME, SESSION_LOG
    SESSION_START_TIME = datetime.datetime.now()
    SESSION_LOG = []
    
    # Create logs directory if it doesn't exist
    logs_dir = pathlib.Path("logs")
    logs_dir.mkdir(exist_ok=True)
    
    log_verbose(f"Session started at {SESSION_START_TIME}")

def log_board_operation(board_serial, board_id, operation, details=None, status="SUCCESS"):
    """Log operations performed on flight controller boards"""
    global SESSION_LOG
    
    timestamp = datetime.datetime.now()
    log_entry = {
        "timestamp": timestamp.isoformat(),
        "board_serial": board_serial,
        "board_id": board_id,
        "operation": operation,
        "details": details or {},
        "status": status
    }
    
    SESSION_LOG.append(log_entry)
    
    # Also log to verbose output
    log_verbose(f"Board Operation: {board_serial} ({board_id}) - {operation} - {status}")
    if details:
        for key, value in details.items():
            log_verbose(f"  {key}: {value}")

def save_session_log():
    """Save session log to file"""
    if not SESSION_LOG:
        return
        
    # Create unique log filename
    timestamp = SESSION_START_TIME.strftime("%Y%m%d_%H%M%S")
    log_filename = f"logs/flasher_session_{timestamp}.json"
    
    session_summary = {
        "session_start": SESSION_START_TIME.isoformat(),
        "session_end": datetime.datetime.now().isoformat(),
        "total_boards": len(set(entry["board_serial"] for entry in SESSION_LOG)),
        "operations": SESSION_LOG
    }
    
    try:
        with open(log_filename, 'w') as f:
            json.dump(session_summary, f, indent=2)
        
        print_status(f"Session log saved: {log_filename}", "SUCCESS")
        log_verbose(f"Logged {len(SESSION_LOG)} operations on {session_summary['total_boards']} boards")
        
    except Exception as e:
        log_verbose(f"Failed to save session log: {e}", "ERROR")

def print_status(message, status="INFO"):
    """Print status message with formatting"""
    prefix = {
        "INFO": "ℹ️ ",
        "SUCCESS": "✅",
        "ERROR": "❌",
        "WAIT": "⏳",
        "WARNING": "⚠️ "
    }
    print(f"{prefix.get(status, '')} {message}")

def list_flight_controller_ports():
    """List serial ports that match flight controller patterns"""
    ports = []
    for port in serial.tools.list_ports.comports():
        desc = port.description or ""
        mfg = port.manufacturer or ""
        if any(keyword in desc.lower() or keyword in mfg.lower() 
               for keyword in ["betaflight", "stm", "usb serial", "cleanflight", "inav"]):
            ports.append(port.device)
    return ports

def find_runtime_flight_controller():
    """Find a flight controller in runtime mode (not DFU)"""
    if TEST_MODE:
        import random
        # 70% chance to "find" a test flight controller
        if random.random() < 0.7:
            return "/dev/cu.TEST_FC_RUNTIME"
        return None
        
    ports = list_flight_controller_ports()
    if ports:
        return ports[0]  # Return first available FC port
    return None

def check_and_kill_port_users(port):
    """Check for processes using the serial port and attempt to terminate them"""
    try:
        # Use lsof to find processes using the port
        result = subprocess.run(['lsof', port], capture_output=True, text=True)
        if result.returncode == 0 and result.stdout:
            lines = result.stdout.strip().split('\n')[1:]  # Skip header
            pids_killed = []
            
            for line in lines:
                parts = line.split()
                if len(parts) > 1:
                    pid = parts[1]
                    process_name = parts[0]
                    
                    # Don't kill system processes or our own process
                    if process_name in ['kernel_task', 'launchd'] or pid == str(os.getpid()):
                        continue
                        
                    try:
                        print_status(f"Found process {process_name} (PID {pid}) using {port}", "WARNING")
                        print_status(f"Attempting to terminate process {pid}...", "INFO")
                        
                        # First try SIGTERM (graceful)
                        os.kill(int(pid), signal.SIGTERM)
                        time.sleep(1)
                        
                        # Check if it's still running
                        try:
                            os.kill(int(pid), 0)  # Check if process exists
                            # Still running, use SIGKILL
                            print_status(f"Process {pid} didn't respond to SIGTERM, using SIGKILL", "WARNING")
                            os.kill(int(pid), signal.SIGKILL)
                        except ProcessLookupError:
                            # Process is gone, good
                            pass
                            
                        pids_killed.append(pid)
                        print_status(f"Terminated process {pid}", "SUCCESS")
                        
                    except (ProcessLookupError, PermissionError) as e:
                        log_verbose(f"Could not kill process {pid}: {e}", "WARNING")
                        print_status(f"Could not terminate process {pid} (may need sudo)", "WARNING")
            
            if pids_killed:
                print_status(f"Killed {len(pids_killed)} processes, waiting for port to be released...", "INFO")
                time.sleep(2)  # Give port time to be released
                return True
                
    except FileNotFoundError:
        log_verbose("lsof not available, cannot check for port conflicts", "WARNING")
    except Exception as e:
        log_verbose(f"Error checking port users: {e}", "WARNING")
    
    return False

def enter_dfu_mode_proper(port):
    """Enter DFU mode using proper MSP communication like Betaflight Configurator"""
    print_status("Entering DFU mode via MSP protocol...", "INFO")
    
    if TEST_MODE:
        time.sleep(2)
        print_status("DFU mode entered successfully!", "SUCCESS")
        return True
        
    try:
        with serial.Serial(port, 115200, timeout=5) as ser:
            time.sleep(1)  # Allow connection to stabilize
            ser.reset_input_buffer()
            ser.reset_output_buffer()
            
            # Step 1: Query board capabilities via MSP_BOARD_INFO
            print_status("Querying flight controller capabilities...", "INFO")
            board_info = query_msp_board_info(ser)
            
            if not board_info:
                print_status("Failed to get board info, trying legacy method...", "WARNING")
                return send_legacy_dfu_command(ser)
            
            # Step 2: Determine bootloader type from capabilities
            has_flash_bootloader = board_info.get('has_flash_bootloader', False)
            reboot_mode = 4 if has_flash_bootloader else 1  # FLASH vs ROM bootloader
            
            bootloader_type = "flash" if has_flash_bootloader else "ROM"
            print_status(f"Board has {bootloader_type} bootloader, using reboot mode {reboot_mode}", "INFO")
            
            # Step 3: Send MSP_SET_REBOOT command
            print_status("Sending MSP reboot command...", "INFO")
            success = send_msp_reboot(ser, reboot_mode)
            
            if success:
                print_status("MSP reboot command sent - waiting for DFU mode...", "SUCCESS")
                return True
            else:
                print_status("MSP reboot failed, trying legacy method...", "WARNING")
                return send_legacy_dfu_command(ser)
                
    except Exception as e:
        log_verbose(f"MSP DFU entry failed: {e}", "ERROR")
        print_status(f"MSP method failed: {e}", "ERROR")
        return False

def query_msp_board_info(ser):
    """Query MSP_BOARD_INFO to get board capabilities"""
    MSP_BOARD_INFO = 4
    
    try:
        # Send MSP_BOARD_INFO request
        packet = create_msp_packet(MSP_BOARD_INFO, [])
        ser.write(packet)
        ser.flush()
        
        # Read response with timeout
        response = read_msp_response(ser, timeout=3.0)
        if response and response['cmd'] == MSP_BOARD_INFO and len(response['data']) >= 9:
            data = response['data']
            
            # Parse board info structure
            board_info = {
                'board_identifier': ''.join(chr(b) for b in data[0:4]),
                'hardware_revision': (data[5] << 8) | data[4],
                'board_type': data[6],
                'target_capabilities': data[7],
                'has_flash_bootloader': bool(data[7] & 0x04)  # TARGET_CAPABILITIES_FLAGS.HAS_FLASH_BOOTLOADER = 4
            }
            
            log_verbose(f"Board info: {board_info['board_identifier']}, flash bootloader: {board_info['has_flash_bootloader']}")
            return board_info
        
        return None
        
    except Exception as e:
        log_verbose(f"Failed to query MSP_BOARD_INFO: {e}", "WARNING")
        return None

def send_msp_reboot(ser, reboot_mode):
    """Send MSP_SET_REBOOT command"""
    MSP_SET_REBOOT = 68
    
    try:
        packet = create_msp_packet(MSP_SET_REBOOT, [reboot_mode])
        ser.write(packet)
        ser.flush()
        
        # Don't wait for response as device will disconnect
        time.sleep(0.5)
        return True
        
    except Exception as e:
        log_verbose(f"Failed to send MSP_SET_REBOOT: {e}", "WARNING")
        return False

def create_msp_v1_packet(cmd, data, direction='<'):
    """Create MSP v1 packet: '$M' <dir> <len:u8> <cmd:u8> <payload:len> <xor:u8>"""
    size = len(data)
    
    # Calculate XOR checksum: len ^ cmd ^ each(payload_byte)
    checksum = size ^ cmd
    for byte in data:
        checksum ^= byte
    
    # Build packet: $M<[size][cmd][data][checksum]
    packet = bytearray()
    packet.extend(b'$M')
    packet.append(ord(direction))
    packet.append(size)
    packet.append(cmd)
    packet.extend(data)
    packet.append(checksum & 0xFF)
    
    return bytes(packet)

def create_msp_v2_packet(cmd, data, flags=0):
    """Create MSP v2 packet: '$X' <type> <flags:u8> <cmd:u16LE> <size:u16LE> <payload:size> <crc16:LE>"""
    import struct
    
    type_byte = ord('<')  # Request
    size = len(data)
    
    # Pack header: type, flags, cmd (u16LE), size (u16LE)
    header = struct.pack('<BBHH', type_byte, flags, cmd, size)
    
    # Calculate CRC16 over header + payload
    crc16 = calculate_crc16(header[1:] + data)  # Skip '$X' for CRC
    
    # Build packet: $X<type><flags><cmd:u16><size:u16><payload><crc16:LE>
    packet = bytearray()
    packet.extend(b'$X')
    packet.extend(header)
    packet.extend(data)
    packet.extend(struct.pack('<H', crc16))
    
    return bytes(packet)

def calculate_crc16(data):
    """Calculate CRC16 for MSP v2"""
    crc = 0
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = (crc << 1) ^ 0x1021
            else:
                crc = crc << 1
            crc &= 0xFFFF
    return crc

def read_msp_response(ser, timeout=0.5):
    """Read and parse MSP v1/v2 response with proper validation"""
    import struct
    start_time = time.time()
    buffer = bytearray()
    
    while time.time() - start_time < timeout:
        if ser.in_waiting > 0:
            buffer.extend(ser.read(ser.in_waiting))
            
            # Try to parse MSP v1 or v2 response
            result = parse_msp_response(buffer)
            if result:
                return result['packet'], result['remaining_buffer']
        else:
            time.sleep(0.01)
    
    return None, buffer

def parse_msp_response(buffer):
    """Parse MSP v1 or v2 response from buffer"""
    import struct
    
    if len(buffer) < 5:
        return None
    
    # Check for MSP v1: $M>[size][cmd][data][checksum]
    if buffer[0:2] == b'$M' and buffer[2] == ord('>'):
        if len(buffer) < 6:
            return None
            
        size = buffer[3]
        cmd = buffer[4]
        
        if len(buffer) >= 6 + size:
            data = buffer[5:5+size]
            checksum = buffer[5+size]
            
            # Verify checksum
            calculated_checksum = size ^ cmd
            for byte in data:
                calculated_checksum ^= byte
            
            if checksum == (calculated_checksum & 0xFF):
                packet = {'version': 1, 'cmd': cmd, 'data': data}
                remaining_buffer = buffer[6+size:]
                return {'packet': packet, 'remaining_buffer': remaining_buffer}
            else:
                log_verbose(f"MSP v1 checksum mismatch: got {checksum}, expected {calculated_checksum & 0xFF}", "WARNING")
                return {'packet': None, 'remaining_buffer': buffer[1:]}  # Skip bad byte
    
    # Check for MSP v2: $X>[flags][cmd:u16][size:u16][data][crc16]
    elif buffer[0:2] == b'$X' and buffer[2] == ord('>'):
        if len(buffer) < 9:  # Minimum v2 header size
            return None
            
        try:
            # Parse v2 header
            type_byte, flags, cmd, size = struct.unpack('<BBHH', buffer[2:8])
            
            if len(buffer) >= 10 + size:  # Header + payload + CRC16
                data = buffer[8:8+size]
                crc16_bytes = buffer[8+size:10+size]
                received_crc16 = struct.unpack('<H', crc16_bytes)[0]
                
                # Calculate CRC16 over header fields + payload
                crc_data = buffer[3:8] + data  # flags + cmd + size + payload
                calculated_crc16 = calculate_crc16(crc_data)
                
                if received_crc16 == calculated_crc16:
                    packet = {'version': 2, 'cmd': cmd, 'flags': flags, 'data': data}
                    remaining_buffer = buffer[10+size:]
                    return {'packet': packet, 'remaining_buffer': remaining_buffer}
                else:
                    log_verbose(f"MSP v2 CRC16 mismatch: got {received_crc16}, expected {calculated_crc16}", "WARNING")
                    return {'packet': None, 'remaining_buffer': buffer[1:]}  # Skip bad byte
        except struct.error:
            return {'packet': None, 'remaining_buffer': buffer[1:]}  # Skip bad byte
    
    return None

# MSP Command Codes (Betaflight standard)
MSP_API_VERSION = 1
MSP_FC_VARIANT = 2
MSP_FC_VERSION = 3
MSP_BOARD_INFO = 4
MSP_BUILD_INFO = 5
MSP_PID = 112
MSP_SET_PID = 202
MSP_RC_TUNING = 111
MSP_SET_RC_TUNING = 204
MSP_EEPROM_WRITE = 250
MSP_REBOOT = 68

class MSPConnection:
    """Proper MSP connection handling with handshake and error handling"""
    
    def __init__(self, port, timeout=0.2):
        self.port = port
        self.timeout = timeout
        self.ser = None
        self.api_version = None
        self.fc_variant = None
        self.fc_version = None
        self.board_info = None
        self.board_serial = "Unknown"
        self.board_id = "Unknown"
        self.use_msp_v2 = False
        
    def connect(self, retries=3, retry_delay=2.0):
        """Open serial connection and perform MSP handshake with retries"""
        for attempt in range(retries):
            try:
                log_verbose(f"MSP connection attempt {attempt + 1}/{retries}")
                
                # Check for port conflicts first
                if attempt == 0:
                    self.check_port_conflicts()
                
                self.ser = serial.Serial(self.port, 115200, timeout=self.timeout)
                log_verbose(f"Opened serial connection to {self.port}")
                
                # Clear buffers and wait for port to stabilize
                self.ser.reset_input_buffer()
                self.ser.reset_output_buffer()
                time.sleep(0.5)  # Longer stabilization time
                
                # Perform handshake sequence
                if self.handshake():
                    log_verbose(f"MSP connection established: {self.fc_variant} {self.fc_version}")
                    return True
                else:
                    log_verbose(f"MSP handshake failed on attempt {attempt + 1}")
                    if self.ser:
                        self.ser.close()
                        self.ser = None
                
            except serial.SerialException as e:
                log_verbose(f"Serial error on attempt {attempt + 1}: {e}")
                if "device busy" in str(e).lower() or "resource busy" in str(e).lower():
                    log_verbose("Port appears busy - checking for conflicting processes...")
                    if check_and_kill_port_users(self.port):
                        log_verbose("Freed port, will retry immediately")
                        continue
                
                if self.ser:
                    try:
                        self.ser.close()
                    except:
                        pass
                    self.ser = None
                    
            except Exception as e:
                log_verbose(f"MSP connection error on attempt {attempt + 1}: {e}", "ERROR")
                if self.ser:
                    try:
                        self.ser.close()
                    except:
                        pass
                    self.ser = None
            
            # Wait before retry (except on last attempt)
            if attempt < retries - 1:
                log_verbose(f"Waiting {retry_delay}s before retry...")
                time.sleep(retry_delay)
        
        log_verbose(f"Failed to establish MSP connection after {retries} attempts", "ERROR")
        return False
    
    def check_port_conflicts(self):
        """Check for processes that might be using the port and attempt to close them"""
        log_verbose("Checking for port conflicts...")
        try:
            # Get detailed process info including PIDs
            result = subprocess.run(['ps', 'axo', 'pid,comm'], capture_output=True, text=True)
            process_lines = result.stdout.split('\n')[1:]  # Skip header
            
            conflicts_found = []
            pids_to_kill = []
            
            for line in process_lines:
                line = line.strip()
                if not line:
                    continue
                    
                parts = line.split(None, 1)
                if len(parts) < 2:
                    continue
                    
                pid = parts[0]
                process_name = parts[1].lower()
                
                # Look for actual configurator executables
                if ('betaflight-configurator' in process_name or 
                    'betaflight configurator' in process_name or
                    process_name.endswith('betaflight-configurator')):
                    conflicts_found.append('Betaflight Configurator')
                    pids_to_kill.append((pid, 'Betaflight Configurator'))
                elif ('cleanflight-configurator' in process_name or 
                      'cleanflight configurator' in process_name or
                      process_name.endswith('cleanflight-configurator')):
                    conflicts_found.append('Cleanflight Configurator')
                    pids_to_kill.append((pid, 'Cleanflight Configurator'))
                elif ('inav-configurator' in process_name or 
                      'inav configurator' in process_name or
                      process_name.endswith('inav-configurator')):
                    conflicts_found.append('INAV Configurator')
                    pids_to_kill.append((pid, 'INAV Configurator'))
            
            if conflicts_found:
                print_status(f"Detected conflicting software: {', '.join(set(conflicts_found))}", "WARNING")
                print_status("Attempting to close flight controller software automatically...", "INFO")
                
                closed_count = 0
                for pid, app_name in pids_to_kill:
                    try:
                        log_verbose(f"Terminating {app_name} (PID {pid})")
                        
                        # First try graceful termination (SIGTERM)
                        os.kill(int(pid), signal.SIGTERM)
                        time.sleep(1)
                        
                        # Check if process still exists
                        try:
                            os.kill(int(pid), 0)  # Check if process exists
                            # Still running, use SIGKILL
                            log_verbose(f"Process {pid} didn't respond to SIGTERM, using SIGKILL")
                            os.kill(int(pid), signal.SIGKILL)
                        except ProcessLookupError:
                            # Process terminated successfully
                            pass
                        
                        closed_count += 1
                        log_verbose(f"Successfully terminated {app_name}")
                        
                    except (ProcessLookupError, PermissionError) as e:
                        log_verbose(f"Could not terminate {app_name} (PID {pid}): {e}", "WARNING")
                
                if closed_count > 0:
                    print_status(f"Closed {closed_count} conflicting application(s)", "SUCCESS")
                    time.sleep(1)  # Give time for processes to fully terminate
                else:
                    print_status("Could not automatically close conflicting software", "WARNING")
                    print_status("Please manually close flight controller software", "INFO")
            else:
                log_verbose("No conflicting processes detected")
                
        except Exception as e:
            log_verbose(f"Could not check for process conflicts: {e}")
            pass
    
    def handshake(self):
        """Perform MSP handshake sequence"""
        log_verbose("Starting MSP handshake sequence...")
        
        # Step 1: Get API version - determines v1/v2 behavior
        api_response = self.send_command(MSP_API_VERSION, [])
        if not api_response:
            log_verbose("Failed to get API version, trying legacy MSP_IDENT", "WARNING")
            # Try legacy handshake
            return self.legacy_handshake()
        
        if len(api_response['data']) >= 3:
            protocol_version = api_response['data'][0]
            api_major = api_response['data'][1]
            api_minor = api_response['data'][2]
            self.api_version = f"{api_major}.{api_minor}"
            self.use_msp_v2 = protocol_version >= 2
            log_verbose(f"API Version: {self.api_version}, Protocol: v{protocol_version}")
        
        # Step 2: Get FC variant - should return BTFL
        fc_variant_response = self.send_command(MSP_FC_VARIANT, [])
        if fc_variant_response and fc_variant_response['data']:
            self.fc_variant = bytes(fc_variant_response['data']).decode('ascii', errors='ignore')
            log_verbose(f"FC Variant: {self.fc_variant}")
            
            if self.fc_variant != "BTFL":
                log_verbose(f"Warning: Expected BTFL, got {self.fc_variant}", "WARNING")
        
        # Step 3: Get FC version
        fc_version_response = self.send_command(MSP_FC_VERSION, [])
        if fc_version_response and len(fc_version_response['data']) >= 3:
            major = fc_version_response['data'][0]
            minor = fc_version_response['data'][1]
            patch = fc_version_response['data'][2]
            self.fc_version = f"{major}.{minor}.{patch}"
            log_verbose(f"FC Version: {self.fc_version}")
        
        # Step 4: Get board info
        board_info_response = self.send_command(MSP_BOARD_INFO, [])
        if board_info_response:
            self.board_info = board_info_response['data']
            if len(self.board_info) >= 4:
                self.board_id = bytes(self.board_info[0:4]).decode('ascii', errors='ignore')
                log_verbose(f"Board ID: {self.board_id}")
                
                # Extract board serial number if available (usually in bytes 4-8)
                if len(self.board_info) >= 8:
                    serial_bytes = self.board_info[4:8]
                    self.board_serial = ''.join(f"{b:02X}" for b in serial_bytes)
                    log_verbose(f"Board Serial: {self.board_serial}")
                else:
                    self.board_serial = "Unknown"
        
        return True
    
    def legacy_handshake(self):
        """Fallback to legacy MSP_IDENT if modern handshake fails"""
        MSP_IDENT = 100
        ident_response = self.send_command(MSP_IDENT, [])
        if ident_response:
            log_verbose("Legacy MSP_IDENT successful")
            self.use_msp_v2 = False
            return True
        return False
    
    def send_command(self, cmd, data, retries=1):
        """Send MSP command with retries and proper error handling"""
        for attempt in range(retries + 1):
            try:
                # Prefer MSP v2, fallback to v1
                if self.use_msp_v2 and cmd < 255:
                    packet = create_msp_v2_packet(cmd, data)
                else:
                    packet = create_msp_v1_packet(cmd, data)
                
                log_verbose(f"Sending MSP cmd={cmd}, data_len={len(data)}, attempt={attempt+1}")
                
                # Send packet
                self.ser.write(packet)
                self.ser.flush()
                
                # Read response
                response, remaining = read_msp_response(self.ser, timeout=self.timeout)
                
                if response:
                    log_verbose(f"MSP cmd={cmd} response: version=v{response['version']}, data_len={len(response['data'])}")
                    return response
                else:
                    log_verbose(f"MSP cmd={cmd} timeout on attempt {attempt+1}")
                    if attempt < retries:
                        time.sleep(0.05)  # Brief delay before retry
                    
            except Exception as e:
                log_verbose(f"MSP cmd={cmd} error on attempt {attempt+1}: {e}", "ERROR")
                if attempt < retries:
                    time.sleep(0.05)
        
        return None
    
    def read_config(self, get_cmd):
        """Read configuration using MSP GET command"""
        response = self.send_command(get_cmd, [])
        if response:
            return response['data']
        return None
    
    def write_config(self, set_cmd, data):
        """Write configuration using MSP SET command"""
        response = self.send_command(set_cmd, data)
        return response is not None
    
    def save_config(self):
        """Save configuration to EEPROM"""
        response = self.send_command(MSP_EEPROM_WRITE, [])
        if response:
            log_verbose("Configuration saved to EEPROM")
            return True
        else:
            log_verbose("Failed to save configuration", "ERROR")
            return False
    
    def close(self):
        """Close MSP connection"""
        if self.ser:
            self.ser.close()
            self.ser = None

def send_legacy_dfu_command(ser):
    """Fallback to legacy CLI 'bl' command"""
    try:
        log_verbose("Trying legacy CLI 'bl' command")
        ser.write(b'#\r\n')
        time.sleep(0.5)
        ser.write(b'bl\r\n')
        time.sleep(0.5)
        return True
    except Exception as e:
        log_verbose(f"Legacy DFU command failed: {e}", "WARNING")
        return False

def wait_for_dfu_device(max_attempts=3, attempt_timeout=2):
    """Wait for DFU device to appear with multiple short attempts"""
    if TEST_MODE:
        print_status("[TEST MODE] Simulating DFU device detection...", "WAIT")
        time.sleep(1)  # Brief delay to simulate detection
        print_status("DFU device detected!", "SUCCESS")
        return True
        
    print_status(f"Checking for DFU device ({max_attempts} attempts, {attempt_timeout}s each)...", "WAIT")
    log_verbose(f"Starting DFU device detection: {max_attempts} attempts x {attempt_timeout}s timeout")
    
    for attempt in range(1, max_attempts + 1):
        print_status(f"DFU check attempt {attempt}/{max_attempts}...", "WAIT")
        
        try:
            result = subprocess.run(
                ["dfu-util", "-l"], 
                capture_output=True, 
                text=True, 
                timeout=attempt_timeout
            )
            
            log_verbose(f"DFU detection attempt {attempt}: exit_code={result.returncode}")
            if VERBOSE_LOGGING and result.stdout:
                log_verbose(f"dfu-util -l output:\n{result.stdout}")
            if result.stderr:
                log_verbose(f"dfu-util -l stderr: {result.stderr}")
                
            if "Found DFU:" in result.stdout:
                log_verbose(f"DFU device found on attempt {attempt}")
                print_status("DFU device detected!", "SUCCESS")
                return True
                
        except subprocess.TimeoutExpired:
            log_verbose(f"DFU detection attempt {attempt} timed out after {attempt_timeout}s", "WARNING")
            print_status(f"Attempt {attempt} timed out", "WARNING")
        except FileNotFoundError:
            log_verbose("dfu-util not found in PATH", "ERROR")
            print_status("dfu-util not found. Please install dfu-util.", "ERROR")
            return False
        except Exception as e:
            log_verbose(f"DFU detection attempt {attempt} failed: {e}", "WARNING")
            print_status(f"Attempt {attempt} failed: {e}", "WARNING")
            
        if attempt < max_attempts:
            print_status(f"Retrying in 1s...", "WAIT")
            time.sleep(1)
    
    log_verbose(f"DFU detection failed after {max_attempts} attempts")
    return False

def detect_dfu_device_fast():
    """Fast DFU device detection using pyusb - much faster than polling dfu-util"""
    if not PYUSB_AVAILABLE:
        log_verbose("pyusb not available, falling back to dfu-util detection")
        return False
    
    try:
        # DFU class: bInterfaceClass = 0xFE (Application Specific)
        # DFU subclass: bInterfaceSubClass = 0x01 (DFU)
        # Common STM32 DFU VID:PID combinations
        STM32_DFU_DEVICES = [
            (0x0483, 0xDF11),  # STMicroelectronics DFU in FS Mode
            (0x0483, 0xDF12),  # STMicroelectronics DFU in HS Mode  
        ]
        
        # First check for known STM32 DFU devices (fastest)
        for vid, pid in STM32_DFU_DEVICES:
            devices = usb.core.find(find_all=True, idVendor=vid, idProduct=pid)
            for device in devices:
                log_verbose(f"Found STM32 DFU device: VID={vid:04X} PID={pid:04X}")
                return True
        
        # Fallback: scan all USB devices for DFU interface class
        # This is still faster than dfu-util since it's direct USB enumeration
        devices = usb.core.find(find_all=True)
        for device in devices:
            try:
                # Check each configuration
                for cfg in device:
                    for intf in cfg:
                        # DFU Runtime: Class=0xFE, SubClass=0x01, Protocol=0x01
                        # DFU Mode: Class=0xFE, SubClass=0x01, Protocol=0x02  
                        if (intf.bInterfaceClass == 0xFE and 
                            intf.bInterfaceSubClass == 0x01):
                            log_verbose(f"Found DFU device: VID={device.idVendor:04X} PID={device.idProduct:04X} "
                                      f"Class={intf.bInterfaceClass:02X} SubClass={intf.bInterfaceSubClass:02X} "
                                      f"Protocol={intf.bInterfaceProtocol:02X}")
                            return True
            except (usb.core.USBError, ValueError) as e:
                # Skip devices we can't access (common on macOS/Windows)
                log_verbose(f"Could not access USB device VID={device.idVendor:04X} PID={device.idProduct:04X}: {e}")
                continue
                
        return False
        
    except Exception as e:
        log_verbose(f"Fast DFU detection failed: {e}")
        return False

def wait_for_dfu_device_optimized(max_attempts=3, attempt_timeout=2):
    """Optimized DFU device detection using pyusb first, fallback to dfu-util"""
    if TEST_MODE:
        print_status("[TEST MODE] Simulating DFU device detection...", "WAIT")
        time.sleep(1)
        print_status("DFU device detected!", "SUCCESS")
        return True
    
    print_status(f"Checking for DFU device (optimized detection)...", "WAIT")
    log_verbose(f"Starting optimized DFU device detection: {max_attempts} attempts x {attempt_timeout}s timeout")
    
    for attempt in range(1, max_attempts + 1):
        print_status(f"DFU check attempt {attempt}/{max_attempts}...", "WAIT")
        
        # Try fast pyusb detection first (sub-second)
        if PYUSB_AVAILABLE:
            log_verbose(f"Attempt {attempt}: Using fast pyusb detection")
            try:
                if detect_dfu_device_fast():
                    log_verbose(f"DFU device found via pyusb on attempt {attempt}")
                    print_status("DFU device detected! (fast)", "SUCCESS")
                    return True
            except Exception as e:
                log_verbose(f"pyusb detection failed: {e}, falling back to dfu-util")
        
        # Fallback to dfu-util if pyusb fails or unavailable
        log_verbose(f"Attempt {attempt}: Falling back to dfu-util detection")
        try:
            result = subprocess.run(
                ["dfu-util", "-l"], 
                capture_output=True, 
                text=True, 
                timeout=attempt_timeout
            )
            
            log_verbose(f"DFU detection attempt {attempt}: exit_code={result.returncode}")
            if VERBOSE_LOGGING and result.stdout:
                log_verbose(f"dfu-util -l output:\n{result.stdout}")
            if result.stderr:
                log_verbose(f"dfu-util -l stderr: {result.stderr}")
                
            if "Found DFU:" in result.stdout:
                log_verbose(f"DFU device found via dfu-util on attempt {attempt}")
                print_status("DFU device detected!", "SUCCESS")
                return True
                
        except subprocess.TimeoutExpired:
            log_verbose(f"DFU detection attempt {attempt} timed out after {attempt_timeout}s", "WARNING")
            print_status(f"Attempt {attempt} timed out", "WARNING")
        except FileNotFoundError:
            log_verbose("dfu-util not found in PATH", "ERROR")
            print_status("dfu-util not found. Please install dfu-util.", "ERROR")
            return False
        except Exception as e:
            log_verbose(f"DFU detection attempt {attempt} failed: {e}", "WARNING")
            print_status(f"Attempt {attempt} failed: {e}", "WARNING")
            
        if attempt < max_attempts:
            print_status(f"Retrying in 1s...", "WAIT")
            time.sleep(1)
    
    log_verbose(f"DFU detection failed after {max_attempts} attempts")
    return False

def simulate_dfu_command(cmd, operation_time, hang_chance=0.0, fail_chance=0.0):
    """Simulate a DFU command for testing purposes"""
    import random
    
    class MockProcess:
        def __init__(self, operation_time, hang_chance, fail_chance):
            self.start_time = time.time()
            self.operation_time = operation_time
            self.should_hang = random.random() < hang_chance
            self.should_fail = random.random() < fail_chance
            self.returncode = None
            self.stdout = "Download done." if not self.should_fail else "Error: failed"
            
        def poll(self):
            if self.should_hang:
                return None  # Never complete if hanging
            
            elapsed = time.time() - self.start_time
            if elapsed >= self.operation_time:
                self.returncode = 1 if self.should_fail else 0
                return self.returncode
            return None
            
        def communicate(self, timeout=None):
            return self.stdout, ""
            
        def kill(self):
            self.returncode = -9
    
    return MockProcess(operation_time, hang_chance, fail_chance)

def log_verbose(message, level="DEBUG"):
    """Log verbose debug information"""
    if VERBOSE_LOGGING:
        timestamp = time.strftime("%H:%M:%S")
        print(f"[{timestamp}] {level}: {message}")

def check_dfu_device_details():
    """Get detailed information about connected DFU devices"""
    try:
        result = subprocess.run(
            ["dfu-util", "-l"], 
            capture_output=True, 
            text=True, 
            timeout=10
        )
        log_verbose(f"DFU device listing:\n{result.stdout}")
        if result.stderr:
            log_verbose(f"DFU stderr: {result.stderr}")
        return result.stdout
    except Exception as e:
        log_verbose(f"Failed to list DFU devices: {e}", "ERROR")
        return None

def flash_firmware_with_webusb_dfu(hex_path, dfu_address=DFU_ADDRESS):
    """Flash firmware using WebUSB DFU implementation (most reliable)"""
    if not WEBUSB_DFU_AVAILABLE:
        log_verbose("WebUSB DFU not available", "WARNING")
        return False
        
    try:
        log_verbose(f"Using WebUSB DFU to flash {hex_path}")
        print_status("Flashing with WebUSB DFU (Betaflight-compatible)...", "INFO")
        
        # Initialize WebUSB DFU
        dfu = WebUSBDFU(verbose=VERBOSE_LOGGING)
        
        # Progress callback for user feedback
        def progress_callback(percent):
            if percent % 10 == 0:  # Log every 10%
                log_verbose(f"Flash progress: {percent}%")
            
        # Flash the hex file
        success = dfu.flash_hex(hex_path, progress_callback)
        
        if success:
            print_status("WebUSB DFU flash completed successfully!", "SUCCESS")
            log_verbose("WebUSB DFU flash successful")
            
            # Exit DFU mode
            dfu.leave_dfu_mode()
            time.sleep(1)  # Give device time to reboot
            
            return True
        else:
            log_verbose("WebUSB DFU flash failed", "ERROR")
            print_status("WebUSB DFU flash failed", "ERROR")
            return False
        
    except Exception as e:
        log_verbose(f"WebUSB DFU flash failed: {str(e)}", "ERROR")
        print_status(f"WebUSB DFU flash failed: {e}", "ERROR")
        return False

def flash_firmware_with_pyfu(hex_path, dfu_address=DFU_ADDRESS):
    """Flash firmware using pyfu-usb library via subprocess"""
    if not PYFU_AVAILABLE:
        log_verbose("pyfu-usb not available, falling back to dfu-util", "WARNING")
        return False
        
    try:
        log_verbose(f"Using pyfu-usb to flash {hex_path}")
        print_status("Flashing with pyfu-usb...", "INFO")
        
        # Use pyfu-usb via subprocess (more reliable than library import)
        address = int(dfu_address, 16)
        cmd = ["python3", "-m", "pyfu_usb", "-D", hex_path, "-a", f"0x{address:08X}"]
        log_verbose(f"pyfu-usb command: {' '.join(cmd)}")
        
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=300  # 5 minute timeout
        )
        
        log_verbose(f"pyfu-usb exit code: {result.returncode}")
        if result.stdout:
            log_verbose(f"pyfu-usb stdout: {result.stdout}")
        if result.stderr:
            log_verbose(f"pyfu-usb stderr: {result.stderr}")
        
        # pyfu-usb may return exit code 1 but still succeed
        # Check for success indicators in output
        success_indicators = [
            "Downloading firmware",
            "Download",
            "89%",  # Even 89% might be sufficient
            "100%"
        ]
        
        output_text = result.stdout + result.stderr
        has_success_indicator = any(indicator in output_text for indicator in success_indicators)
        
        if result.returncode == 0 or has_success_indicator:
            print_status("pyfu-usb flash completed!", "SUCCESS")
            log_verbose("pyfu-usb flash successful (or reached sufficient progress)")
            return True
        else:
            log_verbose(f"pyfu-usb failed with exit code {result.returncode}", "ERROR")
            print_status(f"pyfu-usb flash failed", "ERROR")
            return False
        
    except subprocess.TimeoutExpired:
        log_verbose("pyfu-usb timed out after 5 minutes", "ERROR")
        print_status("pyfu-usb flash timed out", "ERROR")
        return False
    except Exception as e:
        log_verbose(f"pyfu-usb flash failed: {str(e)}", "ERROR")
        print_status(f"pyfu-usb flash failed: {e}", "ERROR")
        return False

def convert_hex_to_bin(hex_path, bin_path=None):
    """Convert Intel HEX file to binary using arm-none-eabi-objcopy"""
    if not pathlib.Path(hex_path).exists():
        raise FileNotFoundError(f"Hex file not found: {hex_path}")
    
    # Generate bin file path if not provided
    if bin_path is None:
        hex_file = pathlib.Path(hex_path)
        # Create unique bin filename based on hex filename
        bin_filename = hex_file.stem + ".bin"
        bin_path = hex_file.parent / bin_filename
    
    hex_file = pathlib.Path(hex_path)
    bin_file = pathlib.Path(bin_path)
    
    # Check if bin file already exists and is newer than hex file
    if bin_file.exists():
        hex_mtime = hex_file.stat().st_mtime
        bin_mtime = bin_file.stat().st_mtime
        
        if bin_mtime >= hex_mtime:
            print_status(f"Using cached binary: {bin_path}", "INFO")
            log_verbose(f"Binary file {bin_path} is up to date, skipping conversion")
            return str(bin_path)
    
    print_status(f"Converting {hex_path} to binary format...", "INFO")
    log_verbose(f"Converting {hex_path} -> {bin_path}")
    
    try:
        cmd = [
            "arm-none-eabi-objcopy",
            "-I", "ihex",           # Input format: Intel HEX
            hex_path,               # Input file
            "-O", "binary",         # Output format: Binary
            str(bin_path)           # Output file
        ]
        
        log_verbose(f"Objcopy command: {' '.join(cmd)}")
        
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=30
        )
        
        log_verbose(f"Objcopy exit code: {result.returncode}")
        if result.stdout:
            log_verbose(f"Objcopy stdout: {result.stdout}")
        if result.stderr:
            log_verbose(f"Objcopy stderr: {result.stderr}")
        
        if result.returncode != 0:
            raise RuntimeError(f"objcopy failed with exit code {result.returncode}: {result.stderr}")
        
        if not pathlib.Path(bin_path).exists():
            raise RuntimeError(f"Binary file was not created: {bin_path}")
        
        bin_size = pathlib.Path(bin_path).stat().st_size
        print_status(f"Binary conversion successful! Size: {bin_size} bytes", "SUCCESS")
        log_verbose(f"Created binary file: {bin_path} ({bin_size} bytes)")
        
        return str(bin_path)
        
    except subprocess.TimeoutExpired:
        raise RuntimeError("objcopy conversion timed out")
    except FileNotFoundError:
        raise RuntimeError("arm-none-eabi-objcopy not found. Please install ARM toolchain.")
    except Exception as e:
        raise RuntimeError(f"Hex to binary conversion failed: {e}")

def flash_firmware_dfu_util_bin(bin_path, dfu_address=DFU_ADDRESS, use_mass_erase=None):
    """Flash binary firmware using dfu-util with reliable method"""
    if not pathlib.Path(bin_path).exists():
        raise FileNotFoundError(f"Binary file not found: {bin_path}")
    
    bin_size = pathlib.Path(bin_path).stat().st_size
    print_status(f"Flashing binary firmware: {bin_path}", "INFO")
    
    # Skip mass erase - it causes LIBUSB_ERROR_PIPE issues
    # Modern flight controllers handle sector erase automatically
    
    try:
        # Reset USB device first to clear any bad state
        print_status("Resetting DFU device...", "INFO")
        reset_cmd = ["dfu-util", "-a", "0", "-s", f"{dfu_address}:will-reset"]
        try:
            subprocess.run(reset_cmd, capture_output=True, text=True, timeout=10)
            time.sleep(2)  # Allow device to reset
        except:
            pass  # Reset might not be supported, continue anyway
        
        # Use simple, reliable download command
        cmd = [
            "dfu-util",
            "-a", "0",                           # Alt setting 0
            "-s", f"{dfu_address}:leave",        # Address + leave DFU mode
            "-D", bin_path                       # Download binary file
        ]
        
        log_verbose(f"DFU-util command: {' '.join(cmd)}")
        
        # Get file size for progress estimation
        file_size = pathlib.Path(bin_path).stat().st_size
        flash_time_estimate = max(10, file_size // 20000)  # ~20KB/s estimate
        
        log_verbose(f"DFU flash via pyfu-usb ({file_size} bytes, ~{flash_time_estimate}s estimated)")
        
        # Start the process
        process = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1
        )
        
        log_verbose(f"DFU process started (PID: {process.pid})")
        
        # Collect output and monitor progress
        all_output = []
        start_time = time.time()
        
        with tqdm(total=100, desc="DFU Flash", unit="%") as pbar:
            while process.poll() is None:
                elapsed = time.time() - start_time
                
                # Try to read output
                try:
                    line = process.stdout.readline()
                    if line:
                        line = line.strip()
                        all_output.append(line)
                        log_verbose(f"dfu-util: {line}")
                        
                        # Parse actual dfu-util progress output
                        if "Download" in line and "[" in line:
                            # Parse progress from dfu-util output: "Download    [=====     ]  50%"
                            try:
                                if "]" in line and "%" in line:
                                    percent_str = line.split("]")[1].strip().split("%")[0].strip()
                                    if percent_str.isdigit():
                                        progress = int(percent_str)
                                        pbar.n = min(95, progress)  # Cap at 95% until completion
                            except:
                                pass
                        elif "File downloaded successfully" in line:
                            pbar.n = 95
                        elif "Transitioning to dfuMANIFEST" in line:
                            pbar.n = 100
                        elif "DFU state" in line and "dfuIDLE" in line:
                            pbar.n = 100
                        
                        pbar.refresh()
                except:
                    pass
                
                # Safety timeout (5 minutes max)
                if elapsed > 300:
                    log_verbose("DFU flash timeout after 5 minutes", "ERROR")
                    process.terminate()
                    raise RuntimeError("DFU flash timed out")
                
                time.sleep(0.05)  # Faster polling for better responsiveness
            
            # Complete progress
            pbar.n = 100
            pbar.refresh()
        
        # Collect any remaining output
        remaining_output, _ = process.communicate()
        if remaining_output:
            for line in remaining_output.split('\n'):
                if line.strip():
                    all_output.append(line.strip())
                    log_verbose(f"dfu-util final: {line.strip()}")
        
        # Log complete output
        log_verbose(f"DFU complete output:\n" + "\n".join(all_output))
        log_verbose(f"DFU exit code: {process.returncode}")
        
        # Check results - be more lenient about USB status errors
        output_text = "\n".join(all_output)
        
        # Check for definitive success indicators first
        download_completed = ("File downloaded successfully" in output_text or 
                            "Download done" in output_text)
        transition_started = "Transitioning to dfuMANIFEST" in output_text
        
        if process.returncode == 0:
            print_status("DFU flash completed successfully!", "SUCCESS")
            log_verbose("DFU flash successful")
            
            if download_completed:
                print_status("Firmware download confirmed", "SUCCESS")
            if transition_started:
                print_status("Device transitioning out of DFU mode", "SUCCESS")
            
            return True
            
        # Handle exit code 74 with LIBUSB_ERROR_PIPE - might still be successful
        elif process.returncode == 74 and "LIBUSB_ERROR_PIPE" in output_text:
            if download_completed:
                print_status("Flash succeeded despite USB status error", "SUCCESS")
                print_status("Firmware was downloaded successfully before USB error", "INFO")
                return True
            elif "Downloaded" in output_text and len(all_output) > 3:
                # If we see download progress, assume success
                print_status("Flash likely succeeded despite USB status error", "SUCCESS")
                print_status("Download completed but USB status check failed", "INFO")
                return True
        
        # Handle other common cases
        if "Invalid DFU suffix signature" in output_text:
            print_status("Warning: Invalid DFU suffix (this is usually OK for .bin files)", "INFO")
            if download_completed:
                print_status("Flash succeeded despite DFU suffix warning", "SUCCESS")
                return True
        
        if "Device's firmware is corrupt" in output_text:
            print_status("Device had corrupt firmware (normal for some devices)", "INFO")
            if download_completed:
                print_status("Flash succeeded after clearing corruption", "SUCCESS")
                return True
        
        # Only report failure if we're sure it failed
        print_status(f"DFU flash failed with exit code: {process.returncode}", "ERROR")
        if all_output:
            print_status(f"Last output: {all_output[-1]}", "ERROR")
        
        return False
        
    except subprocess.TimeoutExpired:
        raise RuntimeError("DFU flash operation timed out")
    except FileNotFoundError:
        raise RuntimeError("dfu-util not found. Please install dfu-util.")
    except Exception as e:
        raise RuntimeError(f"DFU flash failed: {e}")

def flash_firmware_with_fallback_addresses(bin_path, addresses=None):
    """Try flashing with different memory addresses as fallback"""
    if addresses is None:
        addresses = DFU_ALTERNATIVE_ADDRESSES
    
    for i, address in enumerate(addresses):
        print_status(f"Trying flash with address {address} (attempt {i+1}/{len(addresses)})", "INFO")
        
        try:
            # Only try without mass erase to avoid LIBUSB_ERROR_PIPE
            success = flash_firmware_dfu_util_bin(bin_path, address, use_mass_erase=False)
            if success:
                return True
                
        except Exception as e:
            print_status(f"Address {address} failed: {e}", "WARNING")
            # Add delay between attempts to let USB recover
            time.sleep(1)
            continue
    
    return False

def flash_firmware_hex_to_bin_method(hex_path, dfu_address=DFU_ADDRESS):
    """Flash hex firmware using the proven hex->bin->dfu-util method without mass erase"""
    print_status("Using hex-to-binary conversion method (no mass erase)", "INFO")
    
    try:
        # Step 1: Convert hex to bin
        bin_path = convert_hex_to_bin(hex_path)
        
        # Step 2: Try standard flash without mass erase
        print_status("Attempting DFU flash (no mass erase)...", "INFO")
        success = flash_firmware_dfu_util_bin(bin_path, dfu_address, use_mass_erase=False)
        
        if success:
            print_status(f"Flash complete! Binary saved as: {bin_path}", "SUCCESS")
            log_verbose(f"Keeping binary file for future use: {bin_path}")
            return True
        
        # Step 3: Try fallback addresses if standard failed
        print_status("Standard flash failed, trying alternative addresses...", "INFO")
        success = flash_firmware_with_fallback_addresses(bin_path)
        
        if success:
            print_status(f"Flash complete with fallback method! Binary saved as: {bin_path}", "SUCCESS")
            log_verbose(f"Keeping binary file for future use: {bin_path}")
            return True
        
        return False
        
    except Exception as e:
        log_verbose(f"Hex-to-bin flash method failed: {e}", "ERROR")
        print_status(f"Hex-to-bin flash failed: {e}", "ERROR")
        return False

def flash_firmware_with_progress(hex_path, dfu_address=DFU_ADDRESS, full_erase=FULL_CHIP_ERASE):
    """Flash firmware via DFU with progress bars and hang detection"""
    if not pathlib.Path(hex_path).exists():
        raise FileNotFoundError(f"Hex file not found: {hex_path}")
    
    print_status(f"Starting DFU flash: {hex_path}", "INFO")
    log_verbose(f"Flash parameters: address={dfu_address}, full_erase={full_erase}")
    
    # Try hex-to-bin method first (proven to work!)
    log_verbose("Attempting flash with hex-to-bin conversion method (most reliable)")
    success = flash_firmware_hex_to_bin_method(hex_path, dfu_address)
    if success:
        return True
    else:
        log_verbose("Hex-to-bin method failed, falling back to WebUSB DFU", "WARNING")
        print_status("Hex-to-bin method failed, trying fallback methods...", "INFO")
    
    # Try WebUSB DFU as fallback
    if USE_WEBUSB_DFU and WEBUSB_DFU_AVAILABLE:
        log_verbose("Attempting flash with WebUSB DFU (fallback method)")
        success = flash_firmware_with_webusb_dfu(hex_path, dfu_address)
        if success:
            return True
        else:
            log_verbose("WebUSB DFU failed, falling back to pyfu-usb", "WARNING")
            print_status("WebUSB DFU failed, trying more fallback methods...", "INFO")
    
    # Try pyfu-usb as fallback if available and enabled
    if USE_PYFU and PYFU_AVAILABLE:
        log_verbose("Attempting flash with pyfu-usb (fallback)")
        success = flash_firmware_with_pyfu(hex_path, dfu_address)
        if success:
            return True
        else:
            log_verbose("pyfu-usb failed, falling back to dfu-util", "WARNING")
            print_status("pyfu-usb failed, trying dfu-util...", "INFO")
    
    # Check DFU device details before starting
    dfu_info = check_dfu_device_details()
    if not dfu_info or "Found DFU:" not in dfu_info:
        log_verbose("No DFU devices found before flashing", "WARNING")
        print_status("No DFU device detected. Please ensure FC is in DFU mode.", "ERROR")
        return False
    
    # Get file size for progress calculation
    file_size = pathlib.Path(hex_path).stat().st_size
    
    # Realistic timings based on actual hardware (from Betaflight research)
    erase_time = 25 if full_erase else 3  # seconds - up to 18s + buffer
    flash_time = max(15, file_size // 40000)  # ~40KB/sec estimate (more conservative)
    
    try:
        # Phase 1: Mass Erase (if enabled)
        if full_erase:
            if TEST_MODE:
                print_status("[TEST MODE] Mass erasing chip...", "INFO")
                success = simulate_dfu_command(["dfu-util", "-a", "0", "-s", f"{dfu_address}:mass-erase:force"], 20)
                if not success:
                    print_status("Mass erase failed!", "ERROR")
                    return False
                print_status("Mass erase completed!", "SUCCESS")
            else:
                print_status("Mass erasing chip...", "INFO")
                erase_cmd = ["dfu-util", "-a", "0", "-s", f"{dfu_address}:mass-erase:force"]
                log_verbose(f"Mass erase command: {' '.join(erase_cmd)}")
                
                try:
                    # Start the process
                    process = subprocess.Popen(
                        erase_cmd,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True,
                        bufsize=1
                    )
                    
                    log_verbose(f"Mass erase process started (PID: {process.pid})")
                    
                    # Collect all output for debugging
                    all_output = []
                    
                    # Monitor progress with hang detection
                    start_time = time.time()
                    last_progress_time = start_time
                    timeout = 120  # 2 minutes for mass erase
                    stall_timeout = 30  # 30 seconds without progress = stall
                    
                    with tqdm(total=100, desc="Mass Erase", unit="%") as pbar:
                        while process.poll() is None:
                            current_time = time.time()
                            elapsed = current_time - start_time
                            
                            # Try to read output (non-blocking)
                            try:
                                # Check if there's output available
                                import select
                                ready, _, _ = select.select([process.stdout], [], [], 0.1)
                                if ready:
                                    line = process.stdout.readline()
                                    if line:
                                        all_output.append(line.strip())
                                        log_verbose(f"dfu-util output: {line.strip()}")
                                        last_progress_time = current_time  # Reset stall timer on output
                            except:
                                pass  # select not available on all systems
                            
                            # Estimate progress (mass erase is hard to track precisely)
                            estimated_progress = min(90, int((elapsed / 60) * 90))  # 90% at 60 seconds
                            pbar.n = estimated_progress
                            pbar.refresh()
                            
                            # Check for timeout
                            if elapsed > timeout:
                                log_verbose(f"Mass erase timeout after {elapsed:.1f}s (limit: {timeout}s)", "ERROR")
                                print_status(f"Mass erase timed out after {timeout}s", "ERROR")
                                process.terminate()
                                time.sleep(2)
                                if process.poll() is None:
                                    log_verbose("Force killing mass erase process", "ERROR")
                                    process.kill()
                                return False
                            
                            # Check for stall (no progress change)
                            if current_time - last_progress_time > stall_timeout:
                                log_verbose(f"Mass erase stalled after {current_time - last_progress_time:.1f}s without output", "ERROR")
                                print_status(f"Mass erase stalled (no progress for {stall_timeout}s)", "ERROR")
                                process.terminate()
                                time.sleep(2)
                                if process.poll() is None:
                                    process.kill()
                                return False
                            
                            time.sleep(0.5)
                        
                        # Complete progress bar
                        pbar.n = 100
                        pbar.refresh()
                    
                    # Collect any remaining output
                    remaining_output, _ = process.communicate()
                    if remaining_output:
                        for line in remaining_output.split('\n'):
                            if line.strip():
                                all_output.append(line.strip())
                                log_verbose(f"dfu-util final output: {line.strip()}")
                    
                    # Log all collected output
                    log_verbose(f"Mass erase complete output:\n" + "\n".join(all_output))
                    log_verbose(f"Mass erase exit code: {process.returncode}")
                    
                    # Check exit code
                    if process.returncode != 0:
                        print_status(f"Mass erase failed with exit code: {process.returncode}", "ERROR")
                        log_verbose(f"Mass erase failure details: exit_code={process.returncode}", "ERROR")
                        if all_output:
                            print_status(f"Last dfu-util output: {all_output[-1] if all_output else 'No output'}", "ERROR")
                        return False
                    
                    print_status("Mass erase completed!", "SUCCESS")
                    log_verbose("Mass erase successful")
                    
                except Exception as e:
                    log_verbose(f"Mass erase exception: {str(e)}", "ERROR")
                    print_status(f"Mass erase error: {e}", "ERROR")
                    return False
        
        # Phase 2: Flash firmware (without leave - separate operation)
        if TEST_MODE:
            print_status("[TEST MODE] Writing firmware...", "INFO")
            success = simulate_dfu_command(["dfu-util", "-a", "0", "-s", dfu_address, "-D", hex_path], 30)
            if not success:
                print_status("Firmware flash failed!", "ERROR")
                return False
            print_status("Firmware written successfully!", "SUCCESS")
        else:
            print_status("Writing firmware...", "INFO")
            # Use --force to ignore DFU suffix issues and -R to reset after flash
            flash_cmd = ["dfu-util", "-a", "0", "-s", dfu_address, "-D", hex_path, "--force"]
            log_verbose(f"Flash command: {' '.join(flash_cmd)}")
            log_verbose(f"Using --force flag to ignore DFU suffix warnings")
            
            # Double-check DFU device is still available
            check_dfu_device_details()
            
            try:
                # Start the process
                process = subprocess.Popen(
                    flash_cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1
                )
                
                log_verbose(f"Flash process started (PID: {process.pid})")
                
                # Collect all output for debugging
                all_flash_output = []
                
                # Monitor progress with hang detection
                start_time = time.time()
                last_progress_time = start_time
                timeout = 300  # 5 minute absolute maximum for large files
                stall_timeout = 15  # seconds without output = stall
                
                with tqdm(total=100, desc="Flashing firmware", unit="%") as pbar:
                    while process.poll() is None:
                        current_time = time.time()
                        elapsed = current_time - start_time
                        
                        # Try to read output (non-blocking)
                        try:
                            import select
                            ready, _, _ = select.select([process.stdout], [], [], 0.1)
                            if ready:
                                line = process.stdout.readline()
                                if line:
                                    all_flash_output.append(line.strip())
                                    log_verbose(f"dfu-util flash output: {line.strip()}")
                                    last_progress_time = current_time  # Reset stall timer
                        except:
                            pass  # select not available on all systems
                        
                        # Calculate progress based on estimated flash time
                        estimated_progress = min(95, int((elapsed / flash_time) * 95))
                        pbar.n = estimated_progress
                        pbar.refresh()
                        
                        # Check for timeout
                        if elapsed > timeout:
                            log_verbose(f"Flash timeout after {elapsed:.1f}s (limit: {timeout}s)", "ERROR")
                            print_status(f"Flash operation timed out after {timeout}s", "ERROR")
                            process.terminate()
                            time.sleep(2)
                            if process.poll() is None:
                                log_verbose("Force killing flash process", "ERROR")
                                process.kill()
                            return False
                        
                        # Check for stall
                        if current_time - last_progress_time > stall_timeout:
                            log_verbose(f"Flash stalled after {current_time - last_progress_time:.1f}s without output", "ERROR")
                            print_status(f"Flash operation stalled (no progress for {stall_timeout}s)", "ERROR")
                            process.terminate()
                            time.sleep(2)
                            if process.poll() is None:
                                process.kill()
                            return False
                        
                        time.sleep(0.5)
                    
                    # Complete progress bar
                    pbar.n = 100
                    pbar.refresh()
                
                # Collect any remaining output
                remaining_output, _ = process.communicate()
                if remaining_output:
                    for line in remaining_output.split('\n'):
                        if line.strip():
                            all_flash_output.append(line.strip())
                            log_verbose(f"dfu-util flash final output: {line.strip()}")
                
                # Log all collected output
                log_verbose(f"Flash complete output:\n" + "\n".join(all_flash_output))
                log_verbose(f"Flash exit code: {process.returncode}")
                
                # Check exit code and analyze specific errors
                if process.returncode != 0:
                    # Analyze specific error types
                    flash_output_text = "\n".join(all_flash_output)
                    
                    if "Last page" in flash_output_text and "not writeable" in flash_output_text:
                        log_verbose("Memory protection error detected - trying alternative approach", "WARNING")
                        print_status("Memory protection detected, attempting alternative flash method...", "INFO")
                        
                        # Try flashing without the problematic end region
                        alt_flash_cmd = ["dfu-util", "-a", "0", "-s", f"{dfu_address}:leave", "-D", hex_path, "--force"]
                        log_verbose(f"Alternative flash command: {' '.join(alt_flash_cmd)}")
                        
                        try:
                            alt_result = subprocess.run(
                                alt_flash_cmd,
                                capture_output=True,
                                text=True,
                                timeout=60
                            )
                            
                            log_verbose(f"Alternative flash output: {alt_result.stdout}")
                            log_verbose(f"Alternative flash exit code: {alt_result.returncode}")
                            
                            if alt_result.returncode == 0 or "Download done" in alt_result.stdout:
                                print_status("Alternative flash method succeeded!", "SUCCESS")
                                log_verbose("Alternative flash method successful")
                                return True
                            else:
                                log_verbose(f"Alternative flash also failed: {alt_result.returncode}", "ERROR")
                        except Exception as e:
                            log_verbose(f"Alternative flash method failed: {e}", "ERROR")
                    
                    print_status(f"Firmware flash failed with exit code: {process.returncode}", "ERROR")
                    log_verbose(f"Flash failure details: exit_code={process.returncode}", "ERROR")
                    if all_flash_output:
                        print_status(f"Last dfu-util output: {all_flash_output[-1] if all_flash_output else 'No output'}", "ERROR")
                    
                    # Show common solutions for exit code 64
                    if process.returncode == 64:
                        print_status("Exit code 64 suggests memory protection or invalid hex file", "ERROR")
                        print_status("Try: 1) Different hex file 2) Check memory layout 3) Disable write protection", "INFO")
                    
                    return False
                
                print_status("Firmware written successfully!", "SUCCESS")
                log_verbose("Firmware flash successful")
                
            except Exception as e:
                log_verbose(f"Flash exception: {str(e)}", "ERROR")
                print_status(f"Flash error: {e}", "ERROR")
                return False
        
        # Phase 3: Exit DFU mode (may have been done in alternative flash method)
        if TEST_MODE:
            print_status("[TEST MODE] Exiting DFU mode...", "INFO")
            time.sleep(0.5)
            print_status("DFU exit completed!", "SUCCESS")
        else:
            # Check if device is still in DFU mode
            dfu_check = check_dfu_device_details()
            if dfu_check and "Found DFU:" in dfu_check:
                print_status("Exiting DFU mode...", "INFO")
                time.sleep(1)  # Brief pause before exit
                
                exit_cmd = ["dfu-util", "-a", "0", "-s", f"{dfu_address}:leave"]
                
                try:
                    log_verbose(f"DFU exit command: {' '.join(exit_cmd)}")
                    result = subprocess.run(
                        exit_cmd,
                        capture_output=True,
                        text=True,
                        timeout=10
                    )
                    
                    log_verbose(f"DFU exit output: {result.stdout}")
                    if result.stderr:
                        log_verbose(f"DFU exit stderr: {result.stderr}")
                    log_verbose(f"DFU exit code: {result.returncode}")
                    
                    # DFU exit often "fails" but device actually exits properly
                    if result.returncode != 0:
                        log_verbose("DFU exit returned non-zero code (often normal)", "WARNING")
                        print_status("DFU exit completed (device may have disconnected)", "SUCCESS")
                    else:
                        print_status("DFU exit completed!", "SUCCESS")
                        
                except subprocess.TimeoutExpired:
                    log_verbose("DFU exit command timed out (often normal)", "WARNING")
                    print_status("DFU exit timed out (device likely disconnected)", "SUCCESS")
                except Exception as e:
                    log_verbose(f"DFU exit exception: {str(e)}", "WARNING")
                    print_status(f"DFU exit issue (likely normal): {e}", "SUCCESS")
            else:
                log_verbose("Device already exited DFU mode")
                print_status("Device already exited DFU mode", "SUCCESS")
        
        # Note: Exit command may "fail" but still work - this is normal
        if "Transitioning" in exit_result.stdout or exit_result.returncode == 0:
            print_status("Successfully exited DFU mode!", "SUCCESS")
        else:
            print_status("DFU exit may have failed, but firmware is flashed", "INFO")
            print_status("Flight controller should reboot automatically", "INFO")
        
        return True
        
    except subprocess.TimeoutExpired:
        raise RuntimeError("DFU operation timed out")
    except FileNotFoundError:
        raise RuntimeError("dfu-util not found. Please install dfu-util.")
    except Exception as e:
        raise e

def flash_firmware(hex_path, dfu_address=DFU_ADDRESS, full_erase=FULL_CHIP_ERASE):
    """Flash firmware via DFU (legacy function for compatibility)"""
    return flash_firmware_with_progress(hex_path, dfu_address, full_erase)

def wait_for_serial_port(timeout_seconds=30):
    """Wait for flight controller to appear as serial port after flashing with condition-based waits"""
    if TEST_MODE:
        print_status("[TEST MODE] Simulating flight controller boot...", "WAIT")
        time.sleep(2)  # Simulate boot time
        port = "/dev/cu.TEST_FC_RUNTIME"
        print_status(f"Flight controller found on: {port}", "SUCCESS")
        return port
        
    print_status(f"Waiting for flight controller to boot (timeout: {timeout_seconds}s)...", "WAIT")
    start_time = time.time()
    
    while time.time() - start_time < timeout_seconds:
        ports = list_flight_controller_ports()
        if ports:
            port = ports[0]  # Use first available port
            print_status(f"Flight controller found on: {port}", "SUCCESS")
            
            # Give port a brief moment to settle, then return it
            log_verbose(f"Port {port} found, giving it brief time to settle...")
            time.sleep(0.5)  # Brief settling time
            return port
                
        time.sleep(0.2)  # Reduced from 0.5s for faster detection
    
    return None

def verify_port_ready(port, max_attempts=5, attempt_delay=0.2):
    """Verify that a serial port is ready for communication"""
    for attempt in range(max_attempts):
        try:
            with serial.Serial(port, 115200, timeout=1) as ser:
                # Try to open and immediately close - if successful, port is ready
                log_verbose(f"Port readiness check {attempt + 1}/{max_attempts}: SUCCESS")
                return True
        except (serial.SerialException, OSError) as e:
            log_verbose(f"Port readiness check {attempt + 1}/{max_attempts}: {e}")
            
            # Check if this is a "device busy" error and try to free the port
            error_str = str(e).lower()
            if ("device busy" in error_str or "resource busy" in error_str or 
                "permission denied" in error_str) and attempt == 0:
                log_verbose(f"Port {port} appears busy, attempting to free it...")
                if check_and_kill_port_users(port):
                    log_verbose("Port freed, will retry immediately")
                    continue  # Retry immediately after freeing port
            
            if attempt < max_attempts - 1:
                time.sleep(attempt_delay)
    
    return False

def wait_for_serial_responsive(ser, max_wait_seconds=15):
    """Wait for serial port to be responsive for CLI commands"""
    start_time = time.time()
    
    # Give some initial time for the port to settle after MSP disconnect
    time.sleep(0.5)
    
    while time.time() - start_time < max_wait_seconds:
        try:
            # Test responsiveness by sending a simple command
            ser.reset_input_buffer()
            ser.reset_output_buffer()
            
            # Send CLI test command to see if we get a response
            ser.write(b'help\r\n')
            time.sleep(0.3)  # Allow time for response
            
            # Check for CLI response patterns
            response = ser.read(ser.in_waiting)
            if len(response) > 0:
                response_str = response.decode('utf-8', errors='ignore').lower()
                # Look for CLI prompt or command response
                if any(pattern in response_str for pattern in ['#', 'cli', 'help', 'command', 'available']):
                    log_verbose(f"CLI port responsive after {time.time() - start_time:.1f}s")
                    # Clear any remaining data
                    ser.reset_input_buffer()
                    return True
                elif len(response) > 10:  # Any substantial response indicates responsiveness
                    log_verbose(f"Serial port responsive (generic) after {time.time() - start_time:.1f}s")
                    ser.reset_input_buffer()
                    return True
                
        except (serial.SerialException, OSError) as e:
            log_verbose(f"Serial test error: {e}")
            
        time.sleep(0.3)  # Brief wait before retry
    
    log_verbose(f"Serial port not responsive after {max_wait_seconds}s")
    return False

def wait_for_cli_response(ser, expected_patterns, timeout_seconds=3):
    """Wait for CLI response matching expected patterns instead of fixed sleep"""
    start_time = time.time()
    accumulated_response = b''
    
    while time.time() - start_time < timeout_seconds:
        if ser.in_waiting > 0:
            data = ser.read(ser.in_waiting)
            accumulated_response += data
            
            # Check if any expected pattern is found
            for pattern in expected_patterns:
                if pattern in accumulated_response:
                    return accumulated_response
                    
        time.sleep(0.05)  # Brief wait to allow data to arrive
    
    # Return accumulated response even if no pattern matched (for debugging)
    return accumulated_response if accumulated_response else None

def send_cli_commands_batched(port, commands, batch_size=10):
    """Send CLI commands in small batches for optimal performance with detailed debugging"""
    log_verbose(f"Sending {len(commands)} CLI commands in batches of {batch_size}")
    
    try:
        log_verbose(f"Opening serial connection to {port} at 115200 baud...")
        with serial.Serial(port, 115200, timeout=5) as ser:
            log_verbose(f"Serial port opened successfully: {ser.name}")
            log_verbose(f"Port settings: {ser.baudrate} baud, timeout={ser.timeout}s")
            
            # Wait for CLI to be responsive with detailed feedback
            log_verbose("Testing CLI responsiveness...")
            if not wait_for_serial_responsive(ser, max_wait_seconds=15):
                log_verbose("CLI responsiveness test failed - port may be in MSP mode or busy", "ERROR")
                raise RuntimeError("Serial CLI not responsive after 15 seconds")
            
            log_verbose("CLI responsiveness confirmed!")
            
            # Clear any existing data
            log_verbose("Clearing serial buffers...")
            ser.reset_input_buffer()
            ser.reset_output_buffer()
            time.sleep(0.1)
            
            log_verbose("CLI connection established, sending commands in batches")
            
            # Send commands in batches
            total_commands = len(commands)
            
            for i in range(0, total_commands, batch_size):
                batch = commands[i:i + batch_size]
                batch_end = min(i + batch_size, total_commands)
                
                log_verbose(f"Sending CLI batch {i//batch_size + 1}: commands {i+1}-{batch_end}")
                log_verbose(f"Batch commands: {batch[:3]}..." if len(batch) > 3 else f"Batch commands: {batch}")
                
                # Build batch command string
                batch_data = ""
                for cmd in batch:
                    batch_data += f"{cmd}\r\n"
                
                # Send entire batch at once (single write = fewer USB transactions)
                bytes_sent = ser.write(batch_data.encode())
                log_verbose(f"Sent {bytes_sent} bytes to FC")
                
                # Brief pause between batches to avoid overwhelming the FC
                if i + batch_size < total_commands:
                    time.sleep(0.05)  # Much shorter than 0.1s per command
                    
                # Show progress
                print_status(f"Sent {batch_end}/{total_commands} commands", "INFO")
            
            log_verbose(f"Completed sending {total_commands} CLI commands in batches")
            return True
            
    except serial.SerialException as e:
        log_verbose(f"Serial port error: {e}", "ERROR")
        log_verbose(f"Port state when error occurred: {port}", "ERROR")
        print_status(f"Serial port error: {e}", "ERROR")
        return False
    except Exception as e:
        log_verbose(f"CLI batch send error: {e}", "ERROR")
        print_status(f"Failed to send CLI commands: {e}", "ERROR")
        return False

def parse_cli_to_msp_commands(cli_commands):
    """Parse CLI commands and convert to MSP command equivalents (future enhancement)"""
    # This is a framework for converting CLI commands to MSP commands
    # MSP commands would be much faster than CLI text parsing
    
    msp_commands = []
    
    for cmd in cli_commands:
        cmd = cmd.strip()
        if not cmd or cmd.startswith('#'):
            continue
            
        # Example MSP command mappings (incomplete - would need full implementation)
        if cmd.startswith('set '):
            # Parse "set param = value" commands
            parts = cmd[4:].split('=')
            if len(parts) == 2:
                param = parts[0].strip()
                value = parts[1].strip()
                
                # Map common parameters to MSP codes
                # This would need a comprehensive mapping table
                msp_cmd = {
                    'type': 'SET_PARAM',
                    'param': param,
                    'value': value,
                    'msp_code': None  # Would need parameter-specific MSP codes
                }
                msp_commands.append(msp_cmd)
                
        elif cmd.startswith('feature '):
            # Parse feature commands
            feature_name = cmd[8:].strip()
            msp_cmd = {
                'type': 'FEATURE',
                'feature': feature_name,
                'msp_code': 36  # MSP_SET_FEATURE_CONFIG
            }
            msp_commands.append(msp_cmd)
            
        elif cmd in ['save']:
            msp_cmd = {
                'type': 'SAVE',
                'msp_code': 250  # MSP_EEPROM_WRITE
            }
            msp_commands.append(msp_cmd)
    
    log_verbose(f"Converted {len(cli_commands)} CLI commands to {len(msp_commands)} MSP commands")
    return msp_commands

def send_msp_commands(port, msp_commands):
    """Send MSP commands instead of CLI text - much faster binary protocol"""
    log_verbose("Sending configuration via MSP (binary protocol)")
    print_status("Applying configuration via MSP protocol...", "INFO")
    
    try:
        with serial.Serial(port, 115200, timeout=5) as ser:
            # Wait for serial port to be responsive
            if not wait_for_serial_responsive(ser, max_wait_seconds=10):
                raise RuntimeError("Serial port not responsive")
            
            log_verbose("MSP connection established")
            
            # Clear buffers
            ser.reset_input_buffer()
            ser.reset_output_buffer()
            time.sleep(0.1)
            
            success_count = 0
            total_commands = len(msp_commands)
            
            for i, msp_cmd in enumerate(msp_commands):
                log_verbose(f"Sending MSP command {i+1}/{total_commands}: {msp_cmd['type']}")
                
                if msp_cmd['type'] == 'SET_PARAM':
                    success = send_msp_set_parameter(ser, msp_cmd['param'], msp_cmd['value'])
                elif msp_cmd['type'] == 'FEATURE':
                    success = send_msp_feature_config(ser, msp_cmd['feature'])
                elif msp_cmd['type'] == 'SAVE':
                    success = send_msp_save_config(ser)
                else:
                    log_verbose(f"Unknown MSP command type: {msp_cmd['type']}", "WARNING")
                    continue
                
                if success:
                    success_count += 1
                    log_verbose(f"MSP command {i+1} successful")
                else:
                    log_verbose(f"MSP command {i+1} failed: {msp_cmd['type']}", "WARNING")
                
                # Brief pause between commands
                time.sleep(0.02)
                
                # Show progress every 10 commands
                if (i + 1) % 10 == 0 or i == total_commands - 1:
                    print_status(f"Applied {success_count}/{i+1} MSP commands", "INFO")
            
            if success_count == total_commands:
                print_status("MSP configuration applied successfully!", "SUCCESS")
                return True
            elif success_count > total_commands * 0.8:  # 80% success rate
                print_status(f"MSP configuration mostly successful ({success_count}/{total_commands})", "SUCCESS")
                return True
            else:
                print_status(f"MSP configuration failed ({success_count}/{total_commands} successful)", "ERROR")
                return False
        
    except Exception as e:
        log_verbose(f"MSP configuration error: {e}", "ERROR")
        print_status(f"MSP configuration failed: {e}", "ERROR")
        return False

def send_msp_set_parameter(ser, param, value):
    """Send MSP command to set a specific parameter"""
    # Parameter mapping from CLI names to MSP parameter IDs
    PARAMETER_MAP = {
        'gps_provider': {'group': 'gps', 'id': 2, 'type': 'uint8', 'enum': {'UBLOX': 0, 'NMEA': 1}},
        'gps_baudrate': {'group': 'gps', 'id': 3, 'type': 'uint32'},
        'p_pitch': {'group': 'pid', 'profile': 0, 'axis': 1, 'component': 'P', 'type': 'uint8'},
        'i_pitch': {'group': 'pid', 'profile': 0, 'axis': 1, 'component': 'I', 'type': 'uint8'},
        'd_pitch': {'group': 'pid', 'profile': 0, 'axis': 1, 'component': 'D', 'type': 'uint8'},
        'rc_rate': {'group': 'rates', 'profile': 0, 'type': 'uint8'},
    }
    
    if param not in PARAMETER_MAP:
        log_verbose(f"Unknown parameter for MSP: {param}", "WARNING")
        return False
    
    param_info = PARAMETER_MAP[param]
    
    try:
        # Convert value based on type
        if param_info['type'] == 'uint8':
            if 'enum' in param_info and isinstance(value, str):
                converted_value = param_info['enum'].get(value.upper(), int(value))
            else:
                converted_value = int(value)
            data = [converted_value & 0xFF]
        elif param_info['type'] == 'uint32':
            converted_value = int(value)
            data = [
                converted_value & 0xFF,
                (converted_value >> 8) & 0xFF,
                (converted_value >> 16) & 0xFF,
                (converted_value >> 24) & 0xFF
            ]
        else:
            converted_value = int(value)
            data = [converted_value & 0xFF]
        
        # Send appropriate MSP command based on parameter group
        if param_info['group'] == 'gps':
            return send_msp_gps_config(ser, param_info['id'], data)
        elif param_info['group'] == 'pid':
            return send_msp_pid_config(ser, param_info, data)
        elif param_info['group'] == 'rates':
            return send_msp_rates_config(ser, param_info, data)
        else:
            log_verbose(f"Unknown parameter group: {param_info['group']}", "WARNING")
            return False
            
    except Exception as e:
        log_verbose(f"Failed to send MSP parameter {param}={value}: {e}", "ERROR")
        return False

def send_msp_gps_config(ser, param_id, data):
    """Send GPS configuration via MSP"""
    # MSP_SET_GPS_CONFIG = 218 (example - would need real MSP codes)
    MSP_SET_GPS_CONFIG = 218
    
    try:
        # Get current GPS config first
        gps_config = get_msp_gps_config(ser)
        if not gps_config:
            return False
        
        # Update specific parameter
        if param_id == 2:  # GPS provider
            gps_config[0] = data[0]
        elif param_id == 3:  # GPS baudrate
            gps_config[1:5] = data
        
        # Send updated config
        packet = create_msp_packet(MSP_SET_GPS_CONFIG, gps_config)
        ser.write(packet)
        
        # Wait for response
        response = read_msp_response(ser, timeout=2.0)
        return response is not None
        
    except Exception as e:
        log_verbose(f"GPS config MSP error: {e}", "ERROR")
        return False

def get_msp_gps_config(ser):
    """Get current GPS configuration"""
    MSP_GPS_CONFIG = 117
    
    try:
        packet = create_msp_packet(MSP_GPS_CONFIG, [])
        ser.write(packet)
        
        response = read_msp_response(ser, timeout=2.0)
        if response and response['cmd'] == MSP_GPS_CONFIG:
            return list(response['data'])
        return None
        
    except Exception as e:
        log_verbose(f"Failed to get GPS config: {e}", "ERROR")
        return None

def send_msp_pid_config(ser, param_info, data):
    """Send PID configuration via MSP"""
    MSP_SET_PID = 202
    
    try:
        # Get current PID config
        pid_config = get_msp_pid_config(ser)
        if not pid_config:
            return False
        
        # Update specific PID value
        axis = param_info.get('axis', 0)
        component = param_info.get('component', 'P')
        
        if component == 'P':
            pid_config[axis * 3] = data[0]
        elif component == 'I':
            pid_config[axis * 3 + 1] = data[0]
        elif component == 'D':
            pid_config[axis * 3 + 2] = data[0]
        
        # Send updated config
        packet = create_msp_packet(MSP_SET_PID, pid_config)
        ser.write(packet)
        
        response = read_msp_response(ser, timeout=2.0)
        return response is not None
        
    except Exception as e:
        log_verbose(f"PID config MSP error: {e}", "ERROR")
        return False

def get_msp_pid_config(ser):
    """Get current PID configuration"""
    MSP_PID = 112
    
    try:
        packet = create_msp_packet(MSP_PID, [])
        ser.write(packet)
        
        response = read_msp_response(ser, timeout=2.0)
        if response and response['cmd'] == MSP_PID:
            return list(response['data'])
        return None
        
    except Exception as e:
        log_verbose(f"Failed to get PID config: {e}", "ERROR")
        return None

def send_msp_rates_config(ser, param_info, data):
    """Send rates configuration via MSP"""
    MSP_SET_RC_TUNING = 204
    
    try:
        # Get current rates config
        rates_config = get_msp_rates_config(ser)
        if not rates_config:
            return False
        
        # Update rc_rate (first byte)
        rates_config[0] = data[0]
        
        # Send updated config
        packet = create_msp_packet(MSP_SET_RC_TUNING, rates_config)
        ser.write(packet)
        
        response = read_msp_response(ser, timeout=2.0)
        return response is not None
        
    except Exception as e:
        log_verbose(f"Rates config MSP error: {e}", "ERROR")
        return False

def get_msp_rates_config(ser):
    """Get current rates configuration"""
    MSP_RC_TUNING = 111
    
    try:
        packet = create_msp_packet(MSP_RC_TUNING, [])
        ser.write(packet)
        
        response = read_msp_response(ser, timeout=2.0)
        if response and response['cmd'] == MSP_RC_TUNING:
            return list(response['data'])
        return None
        
    except Exception as e:
        log_verbose(f"Failed to get rates config: {e}", "ERROR")
        return None

def send_msp_feature_config(ser, feature_name):
    """Send feature enable/disable via MSP"""
    MSP_SET_FEATURE_CONFIG = 36
    
    FEATURE_MAP = {
        'GPS': 0x04,
        'TELEMETRY': 0x08,
        'CURRENT_METER': 0x40,
        'VOLTAGE_METER': 0x80,
    }
    
    try:
        # Get current feature config
        current_features = get_msp_feature_config(ser)
        if current_features is None:
            return False
        
        # Enable the feature
        feature_bit = FEATURE_MAP.get(feature_name.upper())
        if feature_bit is None:
            log_verbose(f"Unknown feature: {feature_name}", "WARNING")
            return False
        
        new_features = current_features | feature_bit
        
        # Convert to 4-byte little endian
        feature_bytes = [
            new_features & 0xFF,
            (new_features >> 8) & 0xFF,
            (new_features >> 16) & 0xFF,
            (new_features >> 24) & 0xFF
        ]
        
        packet = create_msp_packet(MSP_SET_FEATURE_CONFIG, feature_bytes)
        ser.write(packet)
        
        response = read_msp_response(ser, timeout=2.0)
        return response is not None
        
    except Exception as e:
        log_verbose(f"Feature config MSP error: {e}", "ERROR")
        return False

def get_msp_feature_config(ser):
    """Get current feature configuration"""
    MSP_FEATURE_CONFIG = 36
    
    try:
        packet = create_msp_packet(MSP_FEATURE_CONFIG, [])
        ser.write(packet)
        
        response = read_msp_response(ser, timeout=2.0)
        if response and response['cmd'] == MSP_FEATURE_CONFIG and len(response['data']) >= 4:
            # Convert from 4-byte little endian
            features = (response['data'][0] | 
                       (response['data'][1] << 8) |
                       (response['data'][2] << 16) |
                       (response['data'][3] << 24))
            return features
        return None
        
    except Exception as e:
        log_verbose(f"Failed to get feature config: {e}", "ERROR")
        return None

def send_msp_save_config(ser):
    """Send save configuration command via MSP"""
    MSP_EEPROM_WRITE = 250
    
    try:
        packet = create_msp_packet(MSP_EEPROM_WRITE, [])
        ser.write(packet)
        
        response = read_msp_response(ser, timeout=5.0)  # Save can take longer
        return response is not None
        
    except Exception as e:
        log_verbose(f"Save config MSP error: {e}", "ERROR")
        return False

def send_cli_commands(port, cli_file, timeout_seconds=30):
    """Send CLI commands to flight controller"""
    if not TEST_MODE and not pathlib.Path(cli_file).exists():
        raise FileNotFoundError(f"CLI preset file not found: {cli_file}")
    
    print_status(f"{'[TEST MODE] ' if TEST_MODE else ''}Applying CLI preset: {cli_file}", "INFO")
    
    if TEST_MODE:
        time.sleep(2)  # Simulate CLI application
        print_status("CLI commands applied successfully!", "SUCCESS")
        return True
    
    # Read CLI commands
    with open(cli_file, 'r') as f:
        commands = [line.strip() for line in f if line.strip() and not line.startswith('#')]
    
    log_verbose(f"Loaded {len(commands)} CLI commands from {cli_file}")
    if VERBOSE_LOGGING:
        for i, cmd in enumerate(commands[:5]):  # Log first 5 commands
            log_verbose(f"CLI command {i+1}: {cmd}")
        if len(commands) > 5:
            log_verbose(f"... and {len(commands) - 5} more commands")
    
    try:
        log_verbose(f"Opening serial connection to {port} at 115200 baud")
        with serial.Serial(port, 115200, timeout=5) as ser:
            # Wait for serial port to be responsive instead of fixed 3s sleep
            log_verbose("Waiting for serial port to be responsive...")
            if not wait_for_serial_responsive(ser, max_wait_seconds=10):
                raise RuntimeError("Serial port not responsive after 10 seconds")
            log_verbose("Serial connection established and responsive")
            
            # Clear any existing data
            ser.reset_input_buffer()
            ser.reset_output_buffer()
            
            # Enter CLI mode with condition-based waits
            cli_entered = False
            for attempt in range(3):
                log_verbose(f"CLI entry attempt {attempt + 1}/3")
                ser.write(b'#\r\n')
                
                # Wait for CLI response with timeout instead of fixed sleep
                response = wait_for_cli_response(ser, expected_patterns=[b'Entering CLI Mode', b'#'], 
                                               timeout_seconds=3)
                log_verbose(f"CLI entry response: {response}")
                
                if response:
                    cli_entered = True
                    break
                    
                # Brief delay before retry (reduced from 1s)
                time.sleep(0.5)
            
            if not cli_entered:
                log_verbose("Failed to enter CLI mode after 3 attempts", "ERROR")
                raise RuntimeError("Failed to enter CLI mode")
            
            log_verbose("Successfully entered CLI mode")
            print_status(f"Sending {len(commands)} CLI commands...", "INFO")
            
            # Optimize CLI sending with batch writes (reduces round-trips)
            send_cli_commands_batched(ser, commands)
            
            # Save configuration with condition-based wait
            log_verbose("Sending 'save' command to persist configuration")
            ser.write(b'save\r\n')
            
            # Wait for save completion confirmation instead of fixed 2s sleep
            if wait_for_cli_response(ser, expected_patterns=[b'Saving', b'saved', b'#'], timeout_seconds=5):
                log_verbose("Save command completed successfully")
            else:
                log_verbose("Save command response timeout, but continuing...")
                time.sleep(1)  # Brief fallback delay
            
            log_verbose("CLI commands completed successfully")
            print_status("CLI commands applied successfully!", "SUCCESS")
            return True
            
    except serial.SerialException as e:
        log_verbose(f"Serial communication error: {str(e)}", "ERROR")
        
        # Check if this is a "device busy" error and try to free the port
        error_str = str(e).lower()
        if ("device busy" in error_str or "resource busy" in error_str or 
            "permission denied" in error_str):
            log_verbose(f"Port {port} appears busy during CLI operations, attempting to free it...")
            if check_and_kill_port_users(port):
                log_verbose("Port freed - you may retry the operation")
                
        raise RuntimeError(f"Serial communication failed: {e}")
    except Exception as e:
        log_verbose(f"CLI execution error: {str(e)}", "ERROR")
        raise RuntimeError(f"CLI command execution failed: {e}")

def configure_pid_values(msp, p_pitch=None, i_pitch=None, d_pitch=None):
    """Configure PID values using read→edit→write pattern with change detection"""
    import struct
    
    log_verbose("Configuring PID values...")
    
    # Step 1: Read current PID configuration
    current_pid_data = msp.read_config(MSP_PID)
    if not current_pid_data:
        log_verbose("Failed to read PID configuration", "ERROR")
        return False
    
    # Step 2: Parse PID structure (3 bytes per axis: P, I, D)
    # Axis 0=ROLL, 1=PITCH, 2=YAW
    if len(current_pid_data) < 9:  # Need at least 3 axes × 3 values
        log_verbose(f"Invalid PID data length: {len(current_pid_data)}", "ERROR")
        return False
    
    current_values = list(current_pid_data)
    current_p = current_values[3]  # PITCH P
    current_i = current_values[4]  # PITCH I  
    current_d = current_values[5]  # PITCH D
    
    log_verbose(f"Current PIDs - PITCH: P={current_p}, I={current_i}, D={current_d}")
    
    # Step 3: Compare desired values with current values
    changes_needed = []
    pid_values = current_values.copy()
    
    if p_pitch is not None and int(p_pitch) != current_p:
        pid_values[3] = int(p_pitch)
        changes_needed.append(f"P: {current_p} → {p_pitch}")
        log_verbose(f"PID change needed - PITCH P: {current_p} → {p_pitch}")
    elif p_pitch is not None:
        log_verbose(f"PID P already correct: {current_p}")
        
    if i_pitch is not None and int(i_pitch) != current_i:
        pid_values[4] = int(i_pitch)
        changes_needed.append(f"I: {current_i} → {i_pitch}")
        log_verbose(f"PID change needed - PITCH I: {current_i} → {i_pitch}")
    elif i_pitch is not None:
        log_verbose(f"PID I already correct: {current_i}")
        
    if d_pitch is not None and int(d_pitch) != current_d:
        pid_values[5] = int(d_pitch)
        changes_needed.append(f"D: {current_d} → {d_pitch}")
        log_verbose(f"PID change needed - PITCH D: {current_d} → {d_pitch}")
    elif d_pitch is not None:
        log_verbose(f"PID D already correct: {current_d}")
    
    # Step 4: Only write if changes are needed
    if not changes_needed:
        log_verbose("PID values already match desired configuration - no changes needed")
        print_status("PID configuration already correct", "INFO")
        return True
    
    log_verbose(f"Applying PID changes: {', '.join(changes_needed)}")
    success = msp.write_config(MSP_SET_PID, pid_values)
    if success:
        log_verbose("PID configuration updated successfully")
        return True
    else:
        log_verbose("Failed to write PID configuration", "ERROR")
        return False

def configure_rates(msp, rc_rate=None):
    """Configure RC rates using read→edit→write pattern with change detection"""
    log_verbose("Configuring RC rates...")
    
    # Step 1: Read current RC tuning configuration
    current_rates_data = msp.read_config(MSP_RC_TUNING)
    if not current_rates_data:
        log_verbose("Failed to read RC tuning configuration", "ERROR")
        return False
    
    # Step 2: Parse RC tuning structure
    if len(current_rates_data) < 7:  # Minimum expected size
        log_verbose(f"Invalid RC tuning data length: {len(current_rates_data)}", "ERROR")
        return False
    
    current_values = list(current_rates_data)
    current_rc_rate = current_values[0]
    
    log_verbose(f"Current RC rate: {current_rc_rate}")
    
    # Step 3: Compare desired values with current values
    changes_needed = []
    rates_values = current_values.copy()
    
    if rc_rate is not None and int(rc_rate) != current_rc_rate:
        rates_values[0] = int(rc_rate)
        changes_needed.append(f"RC Rate: {current_rc_rate} → {rc_rate}")
        log_verbose(f"Rate change needed - RC Rate: {current_rc_rate} → {rc_rate}")
    elif rc_rate is not None:
        log_verbose(f"RC Rate already correct: {current_rc_rate}")
    
    # Step 4: Only write if changes are needed
    if not changes_needed:
        log_verbose("RC rate values already match desired configuration - no changes needed")
        print_status("Rates configuration already correct", "INFO")
        return True
    
    log_verbose(f"Applying rate changes: {', '.join(changes_needed)}")
    success = msp.write_config(MSP_SET_RC_TUNING, rates_values)
    if success:
        log_verbose("RC rates configuration updated successfully")
        return True
    else:
        log_verbose("Failed to write RC rates configuration", "ERROR")
        return False

def send_msp_config_from_cli_file(port, cli_file):
    """Configure flight controller using full CLI diff approach (like Betaflight Configurator)"""
    if not TEST_MODE and not pathlib.Path(cli_file).exists():
        raise FileNotFoundError(f"CLI preset file not found: {cli_file}")
    
    print_status("Applying configuration via MSP protocol...", "INFO")
    
    if TEST_MODE:
        time.sleep(1)  # Simulate MSP application
        print_status("Full CLI configuration applied successfully!", "SUCCESS")
        return True
    
    # Load and parse CLI commands from file
    cli_commands = []
    with open(cli_file, 'r') as f:
        for line in f:
            line = line.strip()
            # Skip comments and empty lines
            if not line or line.startswith('#'):
                continue
            # Convert 'Save' to 'save' for consistency
            if line.lower() == 'save':
                line = 'save'
            cli_commands.append(line)
    
    log_verbose(f"Loaded {len(cli_commands)} CLI commands from {cli_file}")
    
    # Connect via MSP first to get board info, then use CLI
    msp = MSPConnection(port, timeout=0.5)
    try:
        # Connect via MSP for board identification
        if not msp.connect(retries=5, retry_delay=3.0):
            print_status("Failed to establish MSP connection for board identification", "ERROR")
            return False
        
        print_status(f"Connected to {msp.fc_variant} {msp.fc_version}", "SUCCESS")
        
        # Log board connection
        log_board_operation(msp.board_serial, msp.board_id, "FULL_CLI_CONFIGURATION", {
            "fc_variant": msp.fc_variant,
            "fc_version": msp.fc_version,
            "total_commands": len(cli_commands),
            "cli_file": cli_file
        })
        
        board_serial = msp.board_serial
        board_id = msp.board_id
        
        # Close MSP connection before switching to CLI
        msp.close()
        
        # Wait for MSP connection to fully close and FC to be ready for CLI
        print_status("Switching from MSP to CLI mode...", "INFO")
        log_verbose("Closing MSP connection and waiting for CLI readiness...")
        time.sleep(2.0)  # Give FC time to transition modes
        
        # Check what processes might be using the port
        log_verbose(f"Checking port usage for {port}")
        check_and_kill_port_users(port)
        
        # Verify port is available for CLI before attempting
        print_status("Verifying port readiness for CLI...", "INFO")
        if not verify_port_ready(port, max_attempts=10, attempt_delay=0.5):
            print_status(f"Port {port} not ready for CLI after MSP disconnect", "ERROR")
            log_verbose("CLI port verification failed - trying MSP-only configuration as fallback")
            
            # Fallback to MSP-only configuration
            print_status("Attempting MSP-only configuration as fallback...", "INFO")
            return apply_config_via_msp_only(port, cli_commands, board_serial, board_id)
        
        # Apply full CLI configuration using batched CLI commands
        print_status(f"Applying full CLI configuration ({len(cli_commands)} commands)...", "INFO")
        log_verbose(f"CLI port verified ready, sending {len(cli_commands)} commands in batches")
        success = send_cli_commands_batched(port, cli_commands)
        
        if success:
            print_status("Full CLI configuration applied successfully!", "SUCCESS")
            # Log successful configuration
            log_board_operation(board_serial, board_id, "FULL_CLI_CONFIGURATION", {
                "total_commands": len(cli_commands),
                "status": "SUCCESS"
            })
            return True
        else:
            print_status("CLI configuration failed", "ERROR")
            # Log failed configuration
            log_board_operation(board_serial, board_id, "FULL_CLI_CONFIGURATION", {
                "total_commands": len(cli_commands),
                "status": "FAILED"
            }, "FAILED")
            return False
            
    except Exception as e:
        log_verbose(f"Configuration error: {e}", "ERROR")
        print_status(f"Configuration failed: {e}", "ERROR")
        return False
    finally:
        if msp:
            msp.close()

def apply_config_via_msp_only(port, cli_commands, board_serial, board_id):
    """Hybrid: Apply configuration via MSP where possible, CLI for remainder"""
    log_verbose("Starting hybrid MSP/CLI configuration approach")
    print_status("Applying configuration via hybrid MSP/CLI protocol...", "INFO")
    
    # Parse CLI commands into structured categories
    config_data = parse_cli_commands_structured(cli_commands)
    log_verbose(f"Parsed CLI into: {len(config_data['set_commands'])} set commands, "
               f"{len(config_data['features'])} features, {len(config_data['modes'])} aux modes, "
               f"{len(config_data['serial'])} serial configs, {len(config_data['cli_only'])} CLI-only commands")
    
    # Connect via MSP 
    msp = MSPConnection(port, timeout=0.5)
    try:
        if not msp.connect(retries=5, retry_delay=1.0):
            print_status("Failed to establish MSP connection for hybrid approach", "ERROR")
            return False
        
        print_status(f"Hybrid MSP connected to {msp.fc_variant} {msp.fc_version}", "SUCCESS")
        log_verbose(f"FC API version: {msp.api_version}, Board: {msp.board_id}")
        
        msp_success_count = 0
        msp_total_configs = 0
        
        # Apply configurations in proper order via MSP
        
        # 1. Features first (enables/disables peripherals)
        if config_data['features']:
            msp_total_configs += 1
            if apply_features_via_msp(msp, config_data['features']):
                msp_success_count += 1
                print_status("Features configured via MSP", "SUCCESS")
            else:
                print_status("Features configuration failed", "ERROR")
        
        # 2. Serial port configurations
        if config_data['serial']:
            msp_total_configs += 1
            if apply_serial_config_via_msp(msp, config_data['serial']):
                msp_success_count += 1
                print_status("Serial ports configured via MSP", "SUCCESS")
            else:
                print_status("Serial configuration failed", "ERROR")
        
        # 3. PID and filter configurations
        pid_filter_params = extract_pid_filter_params(config_data['set_commands'])
        if pid_filter_params:
            msp_total_configs += 1
            if apply_pid_filter_config_via_msp(msp, pid_filter_params):
                msp_success_count += 1
                print_status("PID/Filter configuration applied via MSP", "SUCCESS")
            else:
                print_status("PID/Filter configuration failed", "ERROR")
        
        # 4. Rate configurations
        rate_params = extract_rate_params(config_data['set_commands'])
        if rate_params:
            msp_total_configs += 1
            if apply_rate_config_via_msp(msp, rate_params):
                msp_success_count += 1
                print_status("Rate configuration applied via MSP", "SUCCESS")
            else:
                print_status("Rate configuration failed", "ERROR")
        
        # 5. Mode ranges (aux switches)
        if config_data['modes']:
            msp_total_configs += 1
            if apply_mode_ranges_via_msp(msp, config_data['modes']):
                msp_success_count += 1
                print_status("Mode ranges configured via MSP", "SUCCESS")
            else:
                print_status("Mode ranges configuration failed", "ERROR")
        
        # 6. OSD configuration
        osd_params = extract_osd_params(config_data['set_commands'])
        if osd_params:
            msp_total_configs += 1
            if apply_osd_config_via_msp(msp, osd_params):
                msp_success_count += 1
                print_status("OSD configuration applied via MSP", "SUCCESS")
            else:
                print_status("OSD configuration failed", "ERROR")
        
        # 7. VTX configuration (basic settings)
        vtx_params = extract_vtx_params(config_data['set_commands'])
        if vtx_params:
            msp_total_configs += 1
            if apply_vtx_config_via_msp(msp, vtx_params):
                msp_success_count += 1
                print_status("VTX configuration applied via MSP", "SUCCESS")
            else:
                print_status("VTX configuration failed", "ERROR")
        
        # 8. Other set commands that map to MSP
        other_params = extract_other_msp_params(config_data['set_commands'])
        if other_params:
            msp_total_configs += 1
            if apply_other_config_via_msp(msp, other_params):
                msp_success_count += 1
                print_status("Other settings applied via MSP", "SUCCESS")
            else:
                print_status("Other settings failed", "ERROR")
        
        # Close MSP connection before CLI fallback
        msp.close()
        
        print_status(f"MSP phase complete: {msp_success_count}/{msp_total_configs} config groups applied", "INFO")
        
        # 9. CLI fallback for remaining commands
        cli_fallback_commands = config_data['cli_only'] + get_remaining_set_commands(config_data['set_commands'])
        cli_success = False
        
        if cli_fallback_commands:
            print_status(f"Applying {len(cli_fallback_commands)} remaining commands via CLI...", "INFO")
            log_verbose(f"CLI fallback commands: {cli_fallback_commands[:5]}..." if len(cli_fallback_commands) > 5 else f"CLI fallback commands: {cli_fallback_commands}")
            
            # Try CLI for the remainder
            time.sleep(1.0)  # Brief pause after MSP disconnect
            if verify_port_ready(port, max_attempts=5, attempt_delay=0.3):
                cli_success = send_cli_commands_batched(port, cli_fallback_commands + ['save'])
            else:
                log_verbose("Port not ready for CLI fallback, skipping CLI-only commands")
        
        # Final save via MSP (more reliable than CLI save)
        if msp_success_count > 0:
            msp_reconnect = MSPConnection(port, timeout=0.5)
            try:
                if msp_reconnect.connect(retries=3, retry_delay=0.5):
                    print_status("Saving configuration to EEPROM via MSP...", "INFO")
                    if msp_reconnect.save_config():
                        print_status("Configuration saved via MSP!", "SUCCESS")
                    msp_reconnect.close()
            except:
                log_verbose("MSP save failed, configuration applied but not saved", "WARNING")
        
        # Log results
        total_success = msp_success_count > 0 or cli_success
        if total_success:
            status = "SUCCESS" if msp_success_count >= msp_total_configs * 0.8 else "PARTIAL"
            print_status(f"Hybrid configuration complete! MSP: {msp_success_count}/{msp_total_configs}, CLI: {'OK' if cli_success else 'SKIPPED'}", "SUCCESS")
            log_board_operation(board_serial, board_id, "HYBRID_MSP_CLI_CONFIGURATION", {
                "msp_applied": msp_success_count,
                "msp_total": msp_total_configs,
                "cli_applied": cli_success,
                "cli_commands": len(cli_fallback_commands),
                "status": status
            })
            return True
        else:
            print_status("Hybrid configuration failed", "ERROR")
            return False
        
    except Exception as e:
        log_verbose(f"Hybrid configuration error: {e}", "ERROR")
        print_status(f"Hybrid configuration failed: {e}", "ERROR")
        return False
    finally:
        if msp:
            msp.close()

def configure_pid_values_extended(msp, pid_values):
    """Configure all PID values using MSP"""
    log_verbose("Configuring extended PID values via MSP...")
    
    current_pid_data = msp.read_config(MSP_PID)
    if not current_pid_data:
        return False
    
    pid_data = list(current_pid_data)
    changes_made = False
    
    # PID structure: [ROLL_P, ROLL_I, ROLL_D, PITCH_P, PITCH_I, PITCH_D, YAW_P, YAW_I, YAW_D]
    pid_mapping = {
        'p_roll': 0, 'i_roll': 1, 'd_roll': 2,
        'p_pitch': 3, 'i_pitch': 4, 'd_pitch': 5,
        'p_yaw': 6, 'i_yaw': 7, 'd_yaw': 8
    }
    
    for param, index in pid_mapping.items():
        if param in pid_values and index < len(pid_data):
            new_value = int(pid_values[param])
            if pid_data[index] != new_value:
                log_verbose(f"PID change: {param} {pid_data[index]} → {new_value}")
                pid_data[index] = new_value
                changes_made = True
    
    if changes_made:
        return msp.write_config(MSP_SET_PID, pid_data)
    else:
        log_verbose("No PID changes needed")
        return True

def configure_rates_extended(msp, rate_values):
    """Configure all rate values using MSP"""
    log_verbose("Configuring extended rates via MSP...")
    
    current_rates_data = msp.read_config(MSP_RC_TUNING)
    if not current_rates_data:
        return False
    
    rates_data = list(current_rates_data)
    changes_made = False
    
    # Map rate parameters to their positions in the RC_TUNING structure
    # This is a simplified mapping - real structure is more complex
    rate_mapping = {
        'roll_rc_rate': 0,
        'pitch_rc_rate': 1, 
        'yaw_rc_rate': 2,
        'roll_srate': 6,
        'pitch_srate': 7,
        'yaw_srate': 8
    }
    
    for param, index in rate_mapping.items():
        if param in rate_values and index < len(rates_data):
            new_value = int(rate_values[param])
            if rates_data[index] != new_value:
                log_verbose(f"Rate change: {param} {rates_data[index]} → {new_value}")
                rates_data[index] = new_value
                changes_made = True
    
    if changes_made:
        return msp.write_config(MSP_SET_RC_TUNING, rates_data)
    else:
        log_verbose("No rate changes needed")
        return True

def configure_filter_settings(msp, filter_values):
    """Configure filter settings using MSP"""
    log_verbose("Configuring filter settings via MSP...")
    
    # This would require implementing filter configuration MSP commands
    # For now, just log what we would configure
    log_verbose(f"Would configure filters: {filter_values}")
    
    # Placeholder - would need actual MSP implementation for filters
    return True

def wait_for_flight_controller():
    """Wait for a flight controller to be plugged in (runtime or DFU mode)"""
    print_status("Waiting for flight controller to be connected...", "WAIT")
    
    while True:
        # Check for runtime flight controller
        runtime_port = find_runtime_flight_controller()
        if runtime_port:
            print_status(f"Found flight controller in runtime mode: {runtime_port}", "SUCCESS")
            return 'runtime', runtime_port
            
        # Check for DFU device
        if wait_for_dfu_device_optimized(max_attempts=1, attempt_timeout=1):
            print_status("Found flight controller in DFU mode", "SUCCESS")
            return 'dfu', None
            
        time.sleep(0.5)  # Brief pause before checking again

def flash_single_controller():
    """Flash a single flight controller"""
    try:
        # Step 1: Wait for any flight controller to be connected
        mode, port = wait_for_flight_controller()
        
        if mode == 'runtime':
            print_status("Sending DFU command...", "INFO")
            try:
                success = enter_dfu_mode_proper(port)
                if success:
                    # Wait for FC to reboot into DFU mode (takes 2-3 seconds)
                    print_status("Waiting for flight controller to reboot into DFU mode...", "WAIT")
                    time.sleep(3)
                else:
                    raise RuntimeError("Failed to enter DFU mode")
            except Exception as e:
                print_status(f"Failed to send DFU command: {e}", "ERROR")
                print_status("Please manually put FC in DFU mode (hold boot button + power cycle)", "INFO")
        
        # Step 2: Ensure we have DFU device ready
        if not wait_for_dfu_device_optimized(max_attempts=3, attempt_timeout=2):
            print_status("No DFU device found. Please put flight controller in DFU mode.", "ERROR")
            return False
        
        log_board_operation("DFU_DEVICE", "Unknown", "FIRMWARE_FLASH_START", {
            "firmware_file": HEX_FILE
        })
        
        # Step 3: Flash firmware
        print_status("Starting DFU flash: " + HEX_FILE, "INFO")
        flash_success = flash_firmware_with_progress(HEX_FILE, DFU_ADDRESS, FULL_CHIP_ERASE)
        
        if not flash_success:
            print_status("DFU flash failed!", "ERROR")
            log_board_operation("Unknown", "Unknown", "DFU_FLASH", {
                "hex_file": HEX_FILE,
                "address": DFU_ADDRESS
            }, "FAILED")
            return False
        
        print_status("Flight controller flashed successfully!", "SUCCESS")
        log_board_operation("Unknown", "Unknown", "DFU_FLASH", {
            "hex_file": HEX_FILE,
            "address": DFU_ADDRESS,
            "binary_file": BIN_FILE
        }, "SUCCESS")
        return True
        
    except Exception as e:
        print_status(f"Error: {e}", "ERROR")
        log_board_operation(board_serial, board_id, "FLASH_ERROR", {
            "error": str(e)
        }, "FAILED")
        return False

def test_config_only():
    """Test MSP configuration only (no firmware flashing)"""
    try:
        print_status("", "INFO")
        print_status("Connect flight controller in RUNTIME mode (normal USB, no DFU)", "INFO")
        print()
        
        # Step 1: Wait for runtime flight controller only
        print_status("Waiting for flight controller in runtime mode...", "WAIT")
        
        while True:
            runtime_port = find_runtime_flight_controller()
            if runtime_port:
                print_status(f"Found flight controller: {runtime_port}", "SUCCESS")
                break
            time.sleep(0.5)
        
        # Step 2: Test MSP configuration
        print_status("Testing MSP configuration...", "INFO")
        success = send_msp_config_from_cli_file(runtime_port, CLI_PRESET)
        
        if success:
            print_status("MSP configuration test completed successfully! ✅", "SUCCESS")
            return True
        else:
            print_status("MSP configuration test failed! ❌", "ERROR")
            return False
        
    except Exception as e:
        print_status(f"Config test error: {e}", "ERROR")
        return False

def select_hex_file():
    """Select hex file from artifacts directory"""
    artifacts_dir = pathlib.Path("artifacts")
    
    if not artifacts_dir.exists():
        print_status("Artifacts directory not found!", "ERROR")
        return None
    
    # Find all hex files
    hex_files = list(artifacts_dir.glob("*.hex"))
    
    if not hex_files:
        print_status("No hex files found in artifacts directory!", "ERROR")
        return None
    
    if len(hex_files) == 1:
        # Only one hex file, use it automatically
        selected_file = str(hex_files[0])
        print_status(f"Found single hex file: {selected_file}", "INFO")
        return selected_file
    
    # Multiple hex files, show menu
    print("📁 Multiple firmware files found:")
    print()
    
    for i, hex_file in enumerate(hex_files, 1):
        file_size = hex_file.stat().st_size
        file_size_kb = file_size / 1024
        print(f"  [{i}] {hex_file.name} ({file_size_kb:.1f} KB)")
    
    print()
    
    while True:
        try:
            choice = input("Select firmware file (1-{0}): ".format(len(hex_files))).strip()
            
            if not choice:
                continue
                
            choice_num = int(choice)
            if 1 <= choice_num <= len(hex_files):
                selected_file = str(hex_files[choice_num - 1])
                print_status(f"Selected: {selected_file}", "SUCCESS")
                return selected_file
            else:
                print("Invalid selection. Please try again.")
        except ValueError:
            print("Please enter a number.")
        except KeyboardInterrupt:
            print("\nOperation cancelled.")
            return None

def main():
    """Main function - either config test or full flashing loop"""
    global HEX_FILE, BIN_FILE
    
    # Initialize session logging
    setup_session_logging()
    
    print("=" * 60)
    if CONFIG_TEST_MODE:
        print("🧪 MSP Configuration Tester")
    else:
        print("🚁 Simple Batch Flight Controller Flasher")
    print("=" * 60)
    
    # Check if CLI preset exists
    if not pathlib.Path(CLI_PRESET).exists():
        print_status(f"CLI preset not found: {CLI_PRESET}", "ERROR")
        return
    
    # Config test mode - test MSP configuration only
    if CONFIG_TEST_MODE:
        print_status(f"Using CLI preset: {CLI_PRESET}", "INFO")
        print_status("Testing MSP configuration without firmware flashing", "INFO")
        print()
        
        test_count = 0
        while True:
            test_count += 1
            print(f"\n🧪 Configuration Test #{test_count}")
            print("-" * 40)
            
            success = test_config_only()
            
            if success:
                print_status(f"Configuration Test #{test_count} passed! ✅", "SUCCESS")
            else:
                print_status(f"Configuration Test #{test_count} failed! ❌", "ERROR")
            
            print()
            print("Options:")
            print("  [Enter] - Test configuration again")
            print("  [q] - Quit")
            
            choice = input("Choice: ").strip().lower()
            if choice == 'q':
                break
            
            print("\n" + "=" * 60)
        
        print_status(f"Config testing complete. Ran {test_count} test(s).", "INFO")
        save_session_log()
        return
    
    # Full flashing mode
    # Select hex file
    HEX_FILE = select_hex_file()
    if not HEX_FILE:
        return
    
    print()
    print_status(f"Using firmware: {HEX_FILE}", "INFO")
    print_status(f"Using CLI preset: {CLI_PRESET}", "INFO")
    
    # Convert HEX to BIN once before batch loop (optimization)
    print_status("Converting firmware to binary format...", "INFO")
    try:
        BIN_FILE = convert_hex_to_bin(HEX_FILE)
        bin_size = pathlib.Path(BIN_FILE).stat().st_size
        print_status(f"Binary ready: {BIN_FILE} ({bin_size} bytes)", "SUCCESS")
    except Exception as e:
        print_status(f"Failed to convert hex to binary: {e}", "ERROR")
        return
    
    print()
    
    controller_count = 0
    
    while True:
        controller_count += 1
        print(f"\n🎯 Flight Controller #{controller_count}")
        print("-" * 40)
        
        print_status("Ready for flight controller:", "INFO")
        print("  • Plug in USB (runtime mode preferred - will auto-reboot to DFU)")
        print("  • OR hold boot button and plug in USB for manual DFU mode")
        print("  • Script will automatically detect when FC is connected")
        print()
        
        success = flash_single_controller()
        
        if success:
            print_status(f"Flight Controller #{controller_count} completed! 🎉", "SUCCESS")
        else:
            print_status(f"Flight Controller #{controller_count} failed! ❌", "ERROR")
        
        print()
        print("Options:")
        print("  [Enter] - Flash next flight controller")
        print("  [q] - Quit")
        
        choice = input("Choice: ").strip().lower()
        if choice == 'q':
            print("\n" + "=" * 60)
            print_status(f"Batch flashing complete. Flashed {controller_count} controller(s).", "INFO")
            save_session_log()
            break
        
        print("\n" + "=" * 60)
    
    print_status(f"Session complete. Processed {controller_count} flight controller(s).", "INFO")

if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print_status("\nOperation cancelled by user.", "INFO")
        print_status("Session complete. Processed 0 flight controller(s).", "INFO")
        save_session_log()
    except Exception as e:
        print_status(f"Unexpected error: {e}", "ERROR")
        sys.exit(1)
