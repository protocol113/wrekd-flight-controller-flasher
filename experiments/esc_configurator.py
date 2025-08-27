#!/usr/bin/env python3
"""
ESC Configuration Utility using MSP 4-way Interface
Batch configure ESC settings across a fleet of flight controllers
Supports motor direction reversal and other ESC parameters
"""

import serial
import serial.tools.list_ports
import struct
import time
import json
import logging
from datetime import datetime
from pathlib import Path
import sys
import threading
import termios
import tty
import select

# MSP Command Codes
MSP_API_VERSION = 1
MSP_FC_VARIANT = 2
MSP_FC_VERSION = 3
MSP_BOARD_INFO = 4
MSP_SET_4WAY_IF = 245
MSP_SET_1WIRE = 243
MSP_SET_MOTOR = 214
MSP_MOTOR_TEST_START = 247
MSP_MOTOR_TEST_STOP = 248
MSP_MOTOR_CONFIG = 131
MSP_SET_MOTOR_CONFIG = 132
MSP_MIXER_CONFIG = 42
MSP_SET_MIXER_CONFIG = 43
MSP_MOTOR_PINS = 56
MSP_SET_MOTOR_PINS = 57

# BLHeli 4-way Interface Commands (proper protocol)
S4W_ACK = 0x00
S4W_NAK = 0xFF
S4W_CMD_ARM = 0x20
S4W_CMD_READ_EEPROM = 0x3D    # Proper BLHeli read EEPROM command
S4W_CMD_WRITE_EEPROM = 0x3E   # Proper BLHeli write EEPROM command
S4W_CMD_VERIFY_FLASH = 0x03
S4W_CMD_RESET = 0x24
S4W_CMD_BOOTINIT = 0x25
S4W_CMD_GET_INFO = 0x30

# ESC Interface Types
ESC_INTERFACE_1WIRE = 1
ESC_INTERFACE_I2C = 2
ESC_INTERFACE_UART = 3

# BLHeli Parameters (common offsets in EEPROM)
BLHELI_PARAM_OFFSETS = {
    'motor_direction': {'S': 0x17, '32': 0x1C},  # BLHeli_S vs BLHeli_32
    'startup_power': {'S': 0x0C, '32': 0x18},    # Rampup/startup power
    'pwm_frequency': {'S': 0x13, '32': 0x1A},    # PWM frequency
    'motor_timing': {'S': 0x15, '32': 0x1B},     # Motor timing (degrees)
    'pwm_low': {'S': 0x14, '32': 0x19},          # PWM low value
    'pwm_high_rpm': {'S': 0x16, '32': 0x1D},     # PWM high by RPM setting
}

class ESCConfigurationError(Exception):
    """ESC configuration specific errors"""
    pass

class MSPESCConfigurator:
    def __init__(self, port, baudrate=115200, timeout=2.0):
        """
        Initialize MSP ESC Configurator
        
        Args:
            port (str): Serial port
            baudrate (int): Baud rate
            timeout (float): Timeout in seconds
        """
        self.port = port
        self.baudrate = baudrate
        self.timeout = timeout
        self.serial_conn = None
        self.fc_info = {}
        self.esc_results = []
        self.selected_motors = [0, 1, 2, 3]  # Default: all motors
        
        # Setup logging
        self.setup_logging()
    
    def msp_v1(self, cmd, payload=b''):
        """Create MSP v1 packet as shown in user's example"""
        header = b'$M<'
        length = bytes([len(payload)])
        body = bytes([cmd]) + payload
        chk = 0
        for b in length + body:
            chk ^= b
        return header + length + body + bytes([chk])
    
    def crc16(self, data):
        """Standard CRC-16 used by 4-way interface"""
        crc = 0
        for byte in data:
            crc ^= byte << 8
            for _ in range(8):
                if crc & 0x8000:
                    crc = (crc << 1) ^ 0x1021
                else:
                    crc <<= 1
                crc &= 0xFFFF
        return crc
    
    def s4w(self, cmd, payload=b'', esc_index=0):
        """Create 4-way interface packet as shown in user's example"""
        body = bytes([esc_index, cmd, len(payload)]) + payload
        c = self.crc16(body)
        return body + bytes([(c >> 8) & 0xFF, c & 0xFF])
        
    def setup_logging(self):
        """Setup logging for ESC operations"""
        log_dir = Path("logs")
        log_dir.mkdir(exist_ok=True)
        
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        log_file = log_dir / f"esc_config_{timestamp}.log"
        
        logging.basicConfig(
            level=logging.INFO,
            format='%(asctime)s - %(levelname)s - %(message)s',
            handlers=[
                logging.FileHandler(log_file),
                logging.StreamHandler()
            ]
        )
        self.logger = logging.getLogger(__name__)
        self.logger.info(f"ESC Configuration session started - {self.port}")
    
    def connect(self):
        """Connect to flight controller"""
        try:
            self.serial_conn = serial.Serial(
                port=self.port,
                baudrate=self.baudrate,
                timeout=self.timeout,
                parity=serial.PARITY_NONE,
                stopbits=serial.STOPBITS_ONE,
                bytesize=serial.EIGHTBITS
            )
            print(f"✓ Connected to FC at {self.port}")
            time.sleep(1)  # Allow FC to stabilize
            return True
        except serial.SerialException as e:
            print(f"✗ Failed to connect to {self.port}: {e}")
            return False
    
    def disconnect(self):
        """Disconnect from flight controller"""
        if self.serial_conn and self.serial_conn.is_open:
            self.serial_conn.close()
            print("✓ Disconnected from FC")
    
    def send_msp_command(self, cmd, data=None, wait_response=True):
        """
        Send MSP v1 command and get response using corrected format
        """
        if data is None:
            data = b''
        
        # Use the corrected MSP v1 format from user's example
        packet = self.msp_v1(cmd, data)
        
        try:
            # Clear buffers
            self.serial_conn.reset_input_buffer()
            self.serial_conn.reset_output_buffer()
            
            # Send command
            self.serial_conn.write(packet)
            self.serial_conn.flush()
            
            if not wait_response:
                return True
            
            # Read response
            start_time = time.time()
            buffer = bytearray()
            
            while time.time() - start_time < self.timeout:
                if self.serial_conn.in_waiting > 0:
                    buffer.extend(self.serial_conn.read(self.serial_conn.in_waiting))
                    
                    # Try to parse response
                    response = self.parse_msp_response(buffer)
                    if response:
                        return response
                else:
                    time.sleep(0.01)
            
            self.logger.warning(f"MSP command {cmd} timed out")
            return None
            
        except Exception as e:
            self.logger.error(f"MSP command {cmd} error: {e}")
            return None
    
    def parse_msp_response(self, buffer):
        """Parse MSP v1 response from buffer"""
        if len(buffer) < 6:  # Minimum response size
            return None
        
        # Look for MSP response: $M>[size][cmd][data][checksum]
        for i in range(len(buffer) - 5):
            if buffer[i:i+3] == b'$M>':
                size = buffer[i+3]
                cmd = buffer[i+4]
                
                if len(buffer) >= i + 6 + size:
                    data = buffer[i+5:i+5+size]
                    checksum = buffer[i+5+size]
                    
                    # Verify checksum
                    calc_checksum = size ^ cmd
                    for byte in data:
                        calc_checksum ^= byte
                    
                    if checksum == (calc_checksum & 0xFF):
                        return {
                            'cmd': cmd,
                            'data': data,
                            'size': size
                        }
        
        return None
    
    def handshake(self):
        """Perform MSP handshake and get FC info"""
        print("→ Performing MSP handshake...")
        
        # Get API version
        response = self.send_msp_command(MSP_API_VERSION)
        if not response or len(response['data']) < 3:
            print("✗ Failed to get API version")
            return False
        
        api_data = response['data']
        self.fc_info['api_version'] = f"{api_data[1]}.{api_data[2]}"
        
        # Get FC variant
        response = self.send_msp_command(MSP_FC_VARIANT)
        if response and response['data']:
            self.fc_info['variant'] = bytes(response['data']).decode('ascii', errors='ignore')
        
        # Get FC version
        response = self.send_msp_command(MSP_FC_VERSION)
        if response and len(response['data']) >= 3:
            fc_data = response['data']
            self.fc_info['version'] = f"{fc_data[0]}.{fc_data[1]}.{fc_data[2]}"
        
        # Get board info
        response = self.send_msp_command(MSP_BOARD_INFO)
        if response and len(response['data']) >= 4:
            self.fc_info['board_id'] = bytes(response['data'][0:4]).decode('ascii', errors='ignore')
        
        print(f"✓ Connected to {self.fc_info.get('variant', 'Unknown')} {self.fc_info.get('version', 'Unknown')}")
        print(f"  Board: {self.fc_info.get('board_id', 'Unknown')}")
        self.logger.info(f"FC Info: {self.fc_info}")
        
        return True
    
    def enter_4way_mode(self):
        """Enter 4-way interface mode"""
        print("→ Entering 4-way interface mode...")
        
        # Try different interface types
        interface_types = [
            (ESC_INTERFACE_1WIRE, "1-wire"),
            (ESC_INTERFACE_I2C, "I2C"),
            (ESC_INTERFACE_UART, "UART")
        ]
        
        for interface_type, interface_name in interface_types:
            print(f"  → Trying {interface_name} interface...")
            payload = bytes([interface_type])
            
            response = self.send_msp_command(MSP_SET_4WAY_IF, payload)
            if not response:
                print(f"    ✗ No response for {interface_name}")
                continue
            
            # Check if we got ACK (0x00)
            if len(response['data']) > 0 and response['data'][0] == S4W_ACK:
                print(f"✓ Entered 4-way interface mode ({interface_name})")
                self.logger.info(f"4-way interface mode activated - {interface_name}")
                self.interface_type = interface_type
                # Small delay to allow passthrough bridge to stabilize
                time.sleep(0.05)
                return True
            else:
                print(f"    ✗ {interface_name} rejected: {response['data'].hex() if response['data'] else 'No data'}")
        
        print("✗ Failed to enter 4-way interface mode - ESCs may not support MSP passthrough")
        return False
    
    def exit_4way_mode(self):
        """Exit 4-way interface mode"""
        print("→ Exiting 4-way interface mode...")
        
        # Send exit command
        payload = bytes([0x07])  # MSP_4WAY_IF_EXIT
        response = self.send_msp_command(MSP_SET_4WAY_IF, payload, wait_response=False)
        
        time.sleep(0.5)  # Give FC time to exit
        print("✓ Exited 4-way interface mode")
        self.logger.info("4-way interface mode deactivated")
    
    def apply_esc_settings(self, esc_id, settings=None):
        """Apply motor direction settings to ESC EEPROM (BLHeli_32 only)"""
        if settings is None:
            # Default to normal direction if no settings provided
            settings = {
                'motor_direction': 'normal'
            }

        try:
            # Ensure correct ESC is selected prior to any 4-way access
            if not self.select_esc(esc_id):
                self.logger.error(f"ESC {esc_id}: Failed to select ESC before applying settings")
                return False
            time.sleep(0.02)
            start_addr = 0x00
            length = 0x40
            original = self.read_eeprom_block(start_addr, length, esc_id)
            if not original:
                self.logger.error(f"ESC {esc_id}: Failed to read EEPROM block")
                return False

            block = bytearray(original)
            modified = False
            changed_indices = []  # list of (idx, new_val)

            # Only handle motor direction parameter
            if 'motor_direction' in settings:
                param = 'motor_direction'
                value = settings[param]
                addr = BLHELI_PARAM_OFFSETS[param]['32']
                idx = addr - start_addr
                old_val = block[idx]
                encoded = self.encode_param(param, value)
                # Preserve other flags in the same byte for motor_direction (bit0 only)
                new_val = (old_val & 0xFE) | (encoded & 0x01)
                if old_val != new_val:
                    self.logger.info(f"ESC {esc_id}: {param} 0x{old_val:02X} -> 0x{new_val:02X}")
                    block[idx] = new_val
                    changed_indices.append((idx, new_val))
                    modified = True

            if not modified:
                self.logger.info(f"ESC {esc_id}: No changes needed (already configured)")
                return True

            # Try block write with verification
            for attempt in range(1, 4):
                if self.write_eeprom_block(start_addr, bytes(block), esc_id):
                    verify = self.read_eeprom_block(start_addr, length, esc_id)
                    if verify:
                        ok = True
                        for idx, new_val in changed_indices:
                            if verify[idx] != new_val:
                                ok = False
                                self.logger.warning(
                                    f"ESC {esc_id}: Verify mismatch at 0x{(start_addr+idx):02X} got 0x{verify[idx]:02X} expected 0x{new_val:02X} (attempt {attempt})"
                                )
                                break
                        if ok:
                            self.logger.info(f"✅ ESC {esc_id}: Settings applied and verified (block)")
                            return True
                else:
                    self.logger.warning(f"ESC {esc_id}: Block write attempt {attempt} failed")

            # Fallback: write only changed bytes individually with per-byte verify
            self.logger.info(f"ESC {esc_id}: Falling back to per-byte writes for {len(changed_indices)} bytes")
            all_ok = True
            for idx, new_val in changed_indices:
                addr = start_addr + idx
                byte_ok = False
                for attempt in range(1, 4):
                    if self.write_eeprom_byte(addr, new_val, esc_id):
                        read_back = self.read_eeprom_byte(addr, esc_id)
                        if read_back is not None and read_back == new_val:
                            byte_ok = True
                            break
                        else:
                            self.logger.warning(
                                f"ESC {esc_id}: Verify mismatch at 0x{addr:02X} got 0x{(read_back if read_back is not None else 0xFF):02X} expected 0x{new_val:02X} (byte attempt {attempt})"
                            )
                    time.sleep(0.02)
                if not byte_ok:
                    all_ok = False
                    self.logger.error(f"ESC {esc_id}: Failed to write/verify address 0x{addr:02X}")

            return all_ok

        except Exception as e:
            self.logger.error(f"ESC {esc_id}: apply settings error: {e}")
            return False

    def configure_motor_directions(self, motors_to_reverse):
        """Configure motor directions for specified motors"""
        try:
            success_count = 0
            total_count = 4  # Always configure all 4 motors
            
            # Enter 4-way mode
            if not self.enter_4way_mode():
                return False
            
            try:
                for motor_id in range(4):
                    esc_id = motor_id
                    
                    self.logger.info(f"Configuring ESC {esc_id} (Motor {motor_id + 1})")
                    
                    # Set motor direction based on whether it's in the reverse list
                    direction = "reversed" if motor_id in motors_to_reverse else "normal"
                    
                    # Apply only motor direction setting
                    settings = {'motor_direction': direction}
                    if self.apply_esc_settings(esc_id, settings):
                        success_count += 1
                    
            finally:
                # Always exit 4-way mode
                self.exit_4way_mode()
            
            self.logger.info(f"Motor direction configuration complete: {success_count}/{total_count} ESCs successful")
            return success_count == total_count
            
        except Exception as e:
            self.logger.error(f"Motor direction configuration error: {e}")
            try:
                self.exit_4way_mode()
            except:
                pass
            return False

    def configure_esc(self, esc_id, config_type):
        """
        Configure a single ESC
        
        Args:
            esc_id (int): ESC ID (0-3 for typical quad)
            config_type (str): Type of configuration
            
        Returns:
            bool: Configuration success
        """
        result = {
            'esc_id': esc_id,
            'success': False,
            'before': {},
            'after': {},
            'errors': []
        }
        
        print(f"\n🔧 Configuring ESC {esc_id + 1}")
        
        try:
            # Select ESC
            if not self.select_esc(esc_id):
                result['errors'].append(f"Failed to select ESC {esc_id}")
                return False
            
            # Test if ESC is alive
            if not self.test_esc_alive(esc_id):
                result['errors'].append(f"ESC {esc_id} not responding")
                return False
            
            # Read current EEPROM settings
            print(f"  → Reading current ESC {esc_id + 1} settings...")
            current_settings = self.read_esc_eeprom(esc_id)
            if not current_settings:
                result['errors'].append(f"Failed to read ESC {esc_id} EEPROM")
                return False
            
            result['before'] = current_settings
            
            # Determine settings based on config_type
            if config_type == "reverse_all":
                settings = {'motor_direction': 'reversed'}
            elif config_type == "normal_all":
                settings = {'motor_direction': 'normal'}
            else:
                settings = {}
            
            # Apply new settings
            modified = False
            for setting, value in settings.items():
                if setting in current_settings and current_settings[setting] != value:
                    print(f"  → Changing {setting}: {current_settings[setting]} → {value}")
                    if self.write_esc_parameter(esc_id, setting, value):
                        modified = True
                    else:
                        result['errors'].append(f"Failed to write {setting}")
            
            if not modified:
                print(f"  ✓ ESC {esc_id + 1} already configured correctly")
                result['success'] = True
                return True
            
            # Read back settings to verify
            print(f"  → Verifying ESC {esc_id + 1} settings...")
            new_settings = self.read_esc_eeprom(esc_id)
            if new_settings:
                result['after'] = new_settings
                
                # Check if all settings were applied correctly
                all_correct = True
                for setting, expected_value in settings.items():
                    if setting in new_settings:
                        if new_settings[setting] != expected_value:
                            result['errors'].append(f"{setting} verification failed: got {new_settings[setting]}, expected {expected_value}")
                            all_correct = False
                
                if all_correct:
                    print(f"  ✅ ESC {esc_id + 1} configured successfully")
                    result['success'] = True
                    return True
                else:
                    print(f"  ⚠️  ESC {esc_id + 1} partially configured")
            else:
                result['errors'].append("Failed to verify settings")
        
        except Exception as e:
            result['errors'].append(f"Configuration error: {e}")
            self.logger.error(f"ESC {esc_id} configuration error: {e}")
        
        return result
    
    def select_esc(self, esc_id):
        """Select ESC for communication using MSP_SET_1WIRE"""
        print(f"    → Selecting ESC {esc_id + 1}...")
        
        try:
            # Use MSP_SET_1WIRE via send_msp_command and check for ACK if provided
            print(f"    → Sending MSP_SET_1WIRE with ESC index: {esc_id}")
            response = self.send_msp_command(MSP_SET_1WIRE, bytes([esc_id]))
            
            if response is not None:
                data = response.get('data', b'')
                print(f"    → MSP_SET_1WIRE response: {data.hex() if data else 'no data'}")
                if len(data) > 0:
                    if data[0] == S4W_ACK:
                        print(f"    ✓ ESC {esc_id + 1} selected via MSP_SET_1WIRE (ACK)")
                        time.sleep(0.05)  # Increased delay
                        return True
                    else:
                        print(f"    ✗ ESC {esc_id + 1} select rejected: {bytes(data).hex()}")
                        return False
                else:
                    # No data returned - this might be normal for some FCs
                    print(f"    ✓ ESC {esc_id + 1} selected via MSP_SET_1WIRE (no response data)")
                    time.sleep(0.05)
                    return True
            else:
                print(f"    ✗ MSP_SET_1WIRE command failed (no response)")
                return False
            
        except Exception as e:
            print(f"    ✗ Failed to select ESC {esc_id + 1}: {e}")
            return False
    
    def test_esc_alive(self, esc_id):
        """Test if ESC is responding using 4-way protocol"""
        print(f"    → Testing ESC {esc_id + 1} connectivity...")
        
        try:
            # First try a simple device info request
            s4w_packet = self.s4w(S4W_CMD_GET_INFO, b'', esc_id)
            print(f"    → Sending 4-way packet: {s4w_packet.hex()}")
            
            # Send via serial
            self.serial_conn.reset_input_buffer()
            self.serial_conn.reset_output_buffer()
            self.serial_conn.write(s4w_packet)
            self.serial_conn.flush()
            
            # Wait for response with detailed logging
            start_time = time.time()
            buffer = bytearray()
            while time.time() - start_time < 2.0:  # Increased timeout
                if self.serial_conn.in_waiting > 0:
                    new_data = self.serial_conn.read(self.serial_conn.in_waiting)
                    buffer.extend(new_data)
                    print(f"    → Received: {new_data.hex()} (total: {buffer.hex()})")
                    
                    if len(buffer) > 0:
                        # Check if first byte is ACK or NAK
                        if buffer[0] == S4W_ACK:
                            print(f"    ✓ ESC {esc_id + 1} ACK received")
                            return True
                        elif buffer[0] == S4W_NAK:
                            print(f"    ✗ ESC {esc_id + 1} NAK received")
                            return False
                        else:
                            print(f"    ? ESC {esc_id + 1} unknown response: {buffer[0]:02x}")
                time.sleep(0.01)
            
            print(f"    ✗ ESC {esc_id + 1} no response (timeout)")
            return False
            
        except Exception as e:
            print(f"    ✗ ESC {esc_id + 1} test error: {e}")
            return False
    
    def read_esc_eeprom(self, esc_id):
        """Read ESC EEPROM parameters (BLHeli_32 only) via a single block read"""
        settings = {}

        try:
            # Read a block that covers the BLHeli_32 parameter addresses we use
            start_addr = 0x00
            length = 0x40  # covers up to 0x3F (we need up to 0x1D)
            # Ensure proper ESC is selected before read
            self.select_esc(esc_id)
            time.sleep(0.02)
            block = self.read_eeprom_block(start_addr, length, esc_id)
            if not block or len(block) < length:
                self.logger.error(f"EEPROM block read failed for ESC {esc_id}")
                return None

            # Parse parameters for BLHeli_32
            settings['variant'] = 'BLHeli_32'
            dir_addr = BLHELI_PARAM_OFFSETS['motor_direction']['32']
            direction_value = block[dir_addr - start_addr]
            settings['motor_direction'] = 'reversed' if direction_value & 0x01 else 'normal'

            for param, offsets in BLHELI_PARAM_OFFSETS.items():
                if param == 'motor_direction':
                    continue
                addr = offsets['32']
                val = block[addr - start_addr]
                settings[param] = val

            return settings

        except Exception as e:
            self.logger.error(f"EEPROM read error for ESC {esc_id}: {e}")
            return None
    
    def read_eeprom_byte(self, address, esc_id):
        """Read a single byte from ESC EEPROM using 4-way protocol"""
        try:
            # Create 4-way READ_EEPROM command: address (2 bytes, little endian), size (1 byte)
            payload = bytes([address & 0xFF, (address >> 8) & 0xFF, 0x01])  # 1 byte read
            s4w_packet = self.s4w(S4W_CMD_READ_EEPROM, payload, esc_id)
            
            # Send command
            self.serial_conn.reset_input_buffer()
            self.serial_conn.reset_output_buffer()
            self.serial_conn.write(s4w_packet)
            self.serial_conn.flush()
            
            # Wait for response
            start_time = time.time()
            while time.time() - start_time < 1.0:
                if self.serial_conn.in_waiting > 0:
                    response = self.serial_conn.read(self.serial_conn.in_waiting)
                    if len(response) >= 2:  # At least ACK + 1 data byte
                        if response[0] == S4W_ACK:
                            value = response[1]
                            print(f"      ✓ EEPROM[0x{address:02x}] = 0x{value:02x}")
                            return value
                        else:
                            print(f"      ✗ EEPROM read rejected at address 0x{address:02x}: {response[0]:02x}")
                            return None
                time.sleep(0.01)
            
            print(f"      ✗ EEPROM read timeout at address 0x{address:02x}")
            return None
            
        except Exception as e:
            print(f"      ✗ EEPROM read error at 0x{address:02x}: {e}")
            return None

    def read_eeprom_block(self, start_address, length, esc_id):
        """Read a block of bytes from ESC EEPROM using 4-way protocol"""
        try:
            if length <= 0 or length > 255:
                raise ValueError("length must be 1..255")

            payload = bytes([
                start_address & 0xFF,
                (start_address >> 8) & 0xFF,
                length & 0xFF
            ])
            s4w_packet = self.s4w(S4W_CMD_READ_EEPROM, payload, esc_id)

            # Send command
            self.serial_conn.reset_input_buffer()
            self.serial_conn.reset_output_buffer()
            self.serial_conn.write(s4w_packet)
            self.serial_conn.flush()

            # Wait for response: expect [ACK][length bytes]
            buffer = bytearray()
            start_time = time.time()
            expected = 1 + length
            while time.time() - start_time < 1.0:
                if self.serial_conn.in_waiting > 0:
                    buffer.extend(self.serial_conn.read(self.serial_conn.in_waiting))
                    if len(buffer) >= 1:
                        if buffer[0] == S4W_ACK and len(buffer) >= expected:
                            data = bytes(buffer[1:1+length])
                            # Debug prints for a few key addresses
                            self.logger.info(f"EEPROM block read: 0x{start_address:02X}-0x{start_address+length-1:02X}")
                            return data
                        elif buffer[0] == S4W_NAK:
                            self.logger.error(f"EEPROM block read NAK for ESC {esc_id}")
                            return None
                time.sleep(0.01)

            self.logger.error(f"EEPROM block read timeout for ESC {esc_id}")
            return None

        except Exception as e:
            self.logger.error(f"EEPROM block read error at 0x{start_address:02x}: {e}")
            return None
    
    def write_esc_parameter(self, esc_id, parameter, value):
        """Write a parameter to ESC EEPROM"""
        try:
            if parameter not in BLHELI_PARAM_OFFSETS:
                self.logger.error(f"Unknown parameter: {parameter}")
                return False
            
            # Always use BLHeli_32 offsets
            address = BLHELI_PARAM_OFFSETS[parameter]['32']
            
            # Convert parameter value based on type
            byte_value = self.encode_param(parameter, value)
            
            # Write to EEPROM
            return self.write_eeprom_byte(address, byte_value, esc_id)
            
        except Exception as e:
            self.logger.error(f"Parameter write error for ESC {esc_id}: {e}")
            return False

    def encode_param(self, parameter, value):
        """Encode high-level parameter value to EEPROM byte value (BLHeli_32)."""
        if parameter == 'motor_direction':
            return 0x01 if value == 'reversed' else 0x00
        if parameter == 'startup_power':
            # Convert percentage to BLHeli value (0-255 scale)
            return int((value / 100.0) * 255) & 0xFF
        if parameter == 'motor_timing':
            # Motor timing in degrees (assumes 1:1 mapping)
            return int(value) & 0xFF
        if parameter == 'pwm_low':
            return int(value) & 0xFF
        if parameter == 'pwm_high_rpm':
            return 0x01 if value else 0x00
        return int(value) & 0xFF
    
    def write_eeprom_byte(self, address, value, esc_id):
        """Write a single byte to ESC EEPROM using 4-way protocol"""
        try:
            # Create 4-way WRITE_EEPROM command: address (2 bytes, little endian), size (1 byte), data
            payload = bytes([address & 0xFF, (address >> 8) & 0xFF, 0x01, value])
            s4w_packet = self.s4w(S4W_CMD_WRITE_EEPROM, payload, esc_id)
            
            # Send command
            self.serial_conn.reset_input_buffer()
            self.serial_conn.reset_output_buffer()
            self.serial_conn.write(s4w_packet)
            self.serial_conn.flush()
            
            # Wait for response
            start_time = time.time()
            while time.time() - start_time < 1.0:
                if self.serial_conn.in_waiting > 0:
                    response = self.serial_conn.read(self.serial_conn.in_waiting)
                    if len(response) >= 1:
                        if response[0] == S4W_ACK:
                            print(f"      ✓ EEPROM[0x{address:02x}] = 0x{value:02x} written")
                            return True
                        else:
                            print(f"      ✗ EEPROM write rejected at address 0x{address:02x}: {response[0]:02x}")
                            return False
                time.sleep(0.01)
            
            print(f"      ✗ EEPROM write timeout at address 0x{address:02x}")
            return False
            
        except Exception as e:
            print(f"      ✗ EEPROM write error at 0x{address:02x}: {e}")
            return False

    def write_eeprom_block(self, start_address, data, esc_id):
        """Write a block of bytes to ESC EEPROM using 4-way protocol"""
        try:
            if not data or len(data) > 255:
                raise ValueError("data length must be 1..255")

            payload = bytes([
                start_address & 0xFF,
                (start_address >> 8) & 0xFF,
                len(data) & 0xFF,
            ]) + bytes(data)
            s4w_packet = self.s4w(S4W_CMD_WRITE_EEPROM, payload, esc_id)

            # Send command
            self.serial_conn.reset_input_buffer()
            self.serial_conn.reset_output_buffer()
            self.serial_conn.write(s4w_packet)
            self.serial_conn.flush()

            # Wait for response: expect [ACK]
            start_time = time.time()
            while time.time() - start_time < 1.0:
                if self.serial_conn.in_waiting > 0:
                    response = self.serial_conn.read(self.serial_conn.in_waiting)
                    if len(response) >= 1:
                        if response[0] == S4W_ACK:
                            self.logger.info(
                                f"EEPROM block write: 0x{start_address:02X}-0x{start_address+len(data)-1:02X} ({len(data)} bytes)"
                            )
                            return True
                        else:
                            self.logger.error(f"EEPROM block write rejected at 0x{start_address:02x}: {response[0]:02x}")
                            return False
                time.sleep(0.01)

            self.logger.error(f"EEPROM block write timeout at 0x{start_address:02x}")
            return False

        except Exception as e:
            self.logger.error(f"EEPROM block write error at 0x{start_address:02x}: {e}")
            return False
    
    def spin_motor_briefly(self, motor_id, duration=0.5, throttle=1100):
        """
        Spin a motor briefly for direction testing
        
        Args:
            motor_id: Motor number (0-3)
            duration: Spin duration in seconds
            throttle: Throttle value (1000-2000, 1000=stop)
        """
        try:
            print(f"  → Spinning Motor {motor_id + 1} briefly...")
            
            # Create motor values array (4 motors, all stopped except target)
            motor_values = [1000, 1000, 1000, 1000]  # All stopped
            motor_values[motor_id] = throttle  # Set target motor
            
            # Convert to bytes (16-bit little endian values)
            payload = b''
            for value in motor_values:
                payload += struct.pack('<H', value)
            
            # Send motor command
            packet = self.msp_v1(MSP_SET_MOTOR, payload)
            self.serial_conn.write(packet)
            self.serial_conn.flush()
            
            # Wait for specified duration
            time.sleep(duration)
            
            # Stop all motors
            payload = b''
            for _ in range(4):
                payload += struct.pack('<H', 1000)  # All motors stop
            
            packet = self.msp_v1(MSP_SET_MOTOR, payload)
            self.serial_conn.write(packet)
            self.serial_conn.flush()
            
            print(f"  ✓ Motor {motor_id + 1} spin test complete")
            return True
            
        except Exception as e:
            print(f"  ✗ Motor {motor_id + 1} spin test failed: {e}")
            # Ensure motors are stopped on error
            try:
                payload = b''
                for _ in range(4):
                    payload += struct.pack('<H', 1000)
                packet = self.msp_v1(MSP_SET_MOTOR, payload)
                self.serial_conn.write(packet)
                self.serial_conn.flush()
            except:
                pass
            return False
    
    def test_motor_spins(self, motor_list=None):
        """Test motor spins for direction verification"""
        if motor_list is None:
            motor_list = [0, 1, 2, 3]
        
        print(f"\n🔄 Motor Spin Test:")
        
        success_count = 0
        for motor_id in motor_list:
            if self.spin_motor_briefly(motor_id):
                success_count += 1
            time.sleep(0.5)  # Brief pause between motors
        
        print(f"\n✓ Motor spin test complete: {success_count}/{len(motor_list)} motors")
    
    def spin_all_motors(self, throttle=1100):
        """Spin all motors at specified throttle"""
        try:
            # Create motor values array (all motors at same throttle)
            motor_values = [throttle, throttle, throttle, throttle]
            
            # Convert to bytes (16-bit little endian values)
            payload = b''
            for value in motor_values:
                payload += struct.pack('<H', value)
            
            # Send motor command
            packet = self.msp_v1(MSP_SET_MOTOR, payload)
            self.serial_conn.write(packet)
            self.serial_conn.flush()
            time.sleep(0.01)  # Small delay for command processing
            return True
            
        except Exception as e:
            self.logger.error(f"Motor spin error: {e}")
            return False
    
    def stop_all_motors(self):
        """Stop all motors"""
        try:
            # All motors to 1000 (stopped)
            payload = b''
            for _ in range(4):
                payload += struct.pack('<H', 1000)
            
            packet = self.msp_v1(MSP_SET_MOTOR, payload)
            self.serial_conn.write(packet)
            self.serial_conn.flush()
            return True
            
        except Exception as e:
            return False
    
    def enable_motor_testing(self):
        """Enable motor testing mode in Betaflight"""
        try:
            # Send MSP_MOTOR_TEST_START to enable motor testing
            response = self.send_msp_command(MSP_MOTOR_TEST_START)
            if response:
                print("✓ Motor testing mode enabled")
                return True
            else:
                print("⚠️ Motor testing mode may not be supported")
                return True  # Try anyway
        except Exception as e:
            print("⚠️ Could not enable motor testing mode, trying anyway...")
            return True
    
    def disable_motor_testing(self):
        """Disable motor testing mode in Betaflight"""
        try:
            self.send_msp_command(MSP_MOTOR_TEST_STOP)
            print("✓ Motor testing mode disabled")
        except:
            pass

    def check_fc_motor_direction_support(self):
        """Check if FC supports any motor direction configuration methods"""
        print("🔍 Checking flight controller motor direction support...")
        
        support_found = False
        
        # Check MSP_MOTOR_CONFIG
        try:
            response = self.send_msp_command(MSP_MOTOR_CONFIG)
            if response and response['data']:
                print(f"✓ FC supports MSP_MOTOR_CONFIG")
                print(f"  Data: {response['data'].hex()}")
                support_found = True
            else:
                print(f"❌ FC doesn't support MSP_MOTOR_CONFIG")
        except Exception as e:
            print(f"❌ MSP_MOTOR_CONFIG error: {e}")
        
        # Check MSP_MIXER_CONFIG
        try:
            response = self.send_msp_command(MSP_MIXER_CONFIG)
            if response and response['data']:
                print(f"✓ FC supports MSP_MIXER_CONFIG")
                print(f"  Data: {response['data'].hex()}")
                support_found = True
            else:
                print(f"❌ FC doesn't support MSP_MIXER_CONFIG")
        except Exception as e:
            print(f"❌ MSP_MIXER_CONFIG error: {e}")
        
        return support_found
    
    def try_motor_direction_methods(self, motor_id, reversed=False):
        """Try various methods to set motor direction"""
        print(f"→ Trying multiple methods for Motor {motor_id + 1}...")
        
        methods = [
            ("MSP_SET_MOTOR_CONFIG", self._try_motor_config_method),
            ("Motor Mixing", self._try_motor_mixing_method),
            ("Motor Pin Mapping", self._try_motor_pin_method)
        ]
        
        for method_name, method_func in methods:
            print(f"  → Trying {method_name}...")
            try:
                if method_func(motor_id, reversed):
                    print(f"  ✓ {method_name} succeeded")
                    return True
                else:
                    print(f"  ❌ {method_name} failed")
            except Exception as e:
                print(f"  ❌ {method_name} error: {e}")
        
        print(f"  ❌ All motor direction methods failed")
        return False
    
    def _try_motor_config_method(self, motor_id, reversed):
        """Method 1: MSP_SET_MOTOR_CONFIG"""
        direction_bit = 1 if reversed else 0
        payload = bytes([motor_id, direction_bit])
        response = self.send_msp_command(MSP_SET_MOTOR_CONFIG, payload)
        return response is not None
    
    def _try_motor_mixing_method(self, motor_id, reversed):
        """Method 2: Try to modify motor mixing table"""
        # Get current mixer config
        response = self.send_msp_command(MSP_MIXER_CONFIG)
        if not response or not response['data']:
            return False
        
        # Try to modify and send back (this is highly experimental)
        mixer_data = bytearray(response['data'])
        print(f"    → Current mixer data: {mixer_data.hex()}")
        
        # This would need specific knowledge of Betaflight's mixer format
        # For now, just return False as we don't know the format
        return False
    
    def _try_motor_pin_method(self, motor_id, reversed):
        """Method 3: Try motor pin remapping (experimental)"""
        # This would involve swapping motor pin assignments
        # Very experimental and could be dangerous
        return False
    
    def interactive_motor_control(self):
        """Simple motor testing tool."""
        print(f"🎮 Motor Testing Tool:")
        print("   SPACEBAR = spin motors to test directions")
        print("   q = quit")
        
        print("\n💡 Motor Direction Info:")
        print("   Your ESCs don't support software direction changes")
        print("   To reverse a motor: Power off → Swap any 2 of 3 motor wires → Test")
        print("   Use this tool to test after wire changes")

        def show_motor_status():
            print("\n🔍 Motor Status: Use SPACEBAR to test each motor's current direction")

        # Enable motor testing mode
        if not self.enable_motor_testing():
            print("✗ Failed to enable motor testing")
            return

        show_motor_status()

        # Setup terminal for non-blocking input
        old_settings = termios.tcgetattr(sys.stdin)
        try:
            tty.setraw(sys.stdin.fileno())

            print("\n🎮 Hold SPACEBAR to spin motors, 'q' to quit")
            motors_spinning = False

            while True:
                # Check for input with timeout
                if select.select([sys.stdin], [], [], 0.1)[0]:
                    key = sys.stdin.read(1)

                    if key == 'q':
                        if motors_spinning:
                            self.stop_all_motors()
                        print("\n✓ Motor control ended")
                        break
                    elif key == ' ':  # Spacebar pressed
                        if not motors_spinning:
                            self.spin_all_motors(1100)
                            print("\r🔄 Motors spinning... (release spacebar to stop)", end='', flush=True)
                            motors_spinning = True
                    elif key.isdigit() and key in '1234':
                        motor_num = key
                        if motors_spinning:
                            self.stop_all_motors()
                            motors_spinning = False
                        print(f"\n💡 To reverse Motor {motor_num}:")
                        print(f"   1. ⚠️ Power off drone completely")
                        print(f"   2. 🔧 Swap any 2 of the 3 wires on Motor {motor_num}")
                        print(f"   3. ⚙️ Power on and test with SPACEBAR")
                        print(f"   4. 🔁 If wrong direction, swap 2 different wires")
                        print(f"\n   Press SPACEBAR to test current direction...")
                else:
                    # No key pressed - stop motors if they were spinning
                    if motors_spinning:
                        self.stop_all_motors()
                        print("\r🎮 Hold SPACEBAR to spin motors, 'q' to quit          ", end='', flush=True)
                        motors_spinning = False

                time.sleep(0.05)  # Small delay to prevent excessive CPU usage

        except KeyboardInterrupt:
            if motors_spinning:
                self.stop_all_motors()
            print("\n✓ Motor control ended (Ctrl+C)")
        finally:
            # Ensure motors are stopped and restore terminal
            self.stop_all_motors()
            self.disable_motor_testing()
            termios.tcsetattr(sys.stdin, termios.TCSADRAIN, old_settings)

        # Motor testing session complete
        print("\n✅ Motor testing session complete")
        print("   Remember: Direction changes require physical wire swapping")
    
    def print_results(self):
        """Print configuration results summary"""
        successful = sum(1 for result in self.esc_results if result['success'])
        total = len(self.esc_results)
        
        print(f"\n📊 Configuration Results:")
        print(f"   • Successful: {successful}/{total} ESCs")
        if successful < total:
            print(f"   • Failed: {total - successful}/{total} ESCs")
        
        for result in self.esc_results:
            esc_num = result['esc_id'] + 1
            status = "✅" if result['success'] else "❌"
            print(f"   {status} ESC {esc_num}: {'SUCCESS' if result['success'] else 'FAILED'}")
    
    def save_results(self):
        """Save configuration results to file"""
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        results_file = Path(f"logs/esc_config_results_{timestamp}.json")
        
        results = {
            'timestamp': timestamp,
            'port': self.port,
            'fc_info': self.fc_info,
            'selected_motors': self.selected_motors,
            'esc_results': self.esc_results
        }
        
        try:
            with open(results_file, 'w') as f:
                json.dump(results, f, indent=2)
            
            print(f"\n✓ Results saved to: {results_file}")
            return results_file
            
        except Exception as e:
            self.logger.error(f"Failed to save results: {e}")
            return None

def list_flight_controller_ports():
    """List available flight controller ports"""
    ports = []
    for port in serial.tools.list_ports.comports():
        desc = port.description or ""
        mfg = port.manufacturer or ""
        if any(keyword in desc.lower() or keyword in mfg.lower() 
               for keyword in ["betaflight", "stm", "usb serial", "cleanflight", "inav"]):
            ports.append(port.device)
    return ports

def auto_detect_port():
    """Auto-detect flight controller port"""
    print("→ Auto-detecting flight controller...")
    
    fc_ports = list_flight_controller_ports()
    
    if not fc_ports:
        print("✗ No flight controller ports detected")
        return None
    
    if len(fc_ports) == 1:
        detected_port = fc_ports[0]
        port_info = next((p for p in serial.tools.list_ports.comports() if p.device == detected_port), None)
        desc = port_info.description if port_info else "Unknown device"
        
        print(f"✓ Detected flight controller: {detected_port}")
        print(f"  Description: {desc}")
        return detected_port
    else:
        print(f"✓ Found {len(fc_ports)} flight controller ports:")
        for i, port in enumerate(fc_ports, 1):
            port_info = next((p for p in serial.tools.list_ports.comports() if p.device == port), None)
            desc = port_info.description if port_info else "Unknown device"
            print(f"  {i}. {port} - {desc}")
        
        try:
            choice = input(f"Select port [1-{len(fc_ports)}]: ").strip()
            if choice.isdigit():
                idx = int(choice) - 1
                if 0 <= idx < len(fc_ports):
                    return fc_ports[idx]
        except (ValueError, IndexError):
            pass
        
        print("✗ Invalid selection")
        return None

def wait_for_flight_controller():
    """Wait for flight controller to be plugged in"""
    print("⏳ Waiting for flight controller to be connected...")
    print("   (Ctrl+C to exit)")
    
    last_ports = set()
    
    while True:
        try:
            fc_ports = list_flight_controller_ports()
            current_ports = set(fc_ports)
            
            # Check if new FC was plugged in
            if current_ports and current_ports != last_ports:
                if len(fc_ports) == 1:
                    detected_port = fc_ports[0]
                    port_info = next((p for p in serial.tools.list_ports.comports() if p.device == detected_port), None)
                    desc = port_info.description if port_info else "Unknown device"
                    
                    print(f"✓ Flight controller detected: {detected_port}")
                    print(f"  Description: {desc}")
                    return detected_port
                else:
                    print(f"✓ Found {len(fc_ports)} flight controllers:")
                    for i, port in enumerate(fc_ports, 1):
                        port_info = next((p for p in serial.tools.list_ports.comports() if p.device == port), None)
                        desc = port_info.description if port_info else "Unknown device"
                        print(f"  {i}. {port} - {desc}")
                    
                    try:
                        choice = input(f"Select port [1-{len(fc_ports)}]: ").strip()
                        if choice.isdigit():
                            idx = int(choice) - 1
                            if 0 <= idx < len(fc_ports):
                                return fc_ports[idx]
                    except (ValueError, IndexError):
                        print("✗ Invalid selection, waiting for next detection...")
            
            last_ports = current_ports
            time.sleep(0.5)  # Check every 500ms
            
        except KeyboardInterrupt:
            print("\n✗ Cancelled by user")
            return None

def select_motors():
    """Select which motors to configure"""
    print("\n🎯 Motor Selection:")
    print("   Select which motors to configure (standard quad layout)")
    print("   1 = Front Right, 2 = Back Right, 3 = Back Left, 4 = Front Left")
    print()
    
    while True:
        print("Current motor selection options:")
        print("  [A] - All motors (1,2,3,4)")
        print("  [F] - Front motors only (1,4)")  
        print("  [B] - Back motors only (2,3)")
        print("  [L] - Left side motors (3,4)")
        print("  [R] - Right side motors (1,2)")
        print("  [C] - Custom selection")
        print("  [S] - Show current selection")
        
        choice = input("Select motors [A/F/B/L/R/C/S]: ").strip().upper()
        
        if choice == 'A':
            return [0, 1, 2, 3]
        elif choice == 'F':
            return [0, 3]  # Front Right (1), Front Left (4)
        elif choice == 'B':
            return [1, 2]  # Back Right (2), Back Left (3)
        elif choice == 'L':
            return [2, 3]  # Back Left (3), Front Left (4)
        elif choice == 'R':
            return [0, 1]  # Front Right (1), Back Right (2)
        elif choice == 'C':
            print("\nCustom motor selection:")
            print("Enter motor numbers separated by commas (1-4)")
            try:
                motor_input = input("Motors: ").strip()
                motor_numbers = [int(x.strip()) for x in motor_input.split(',')]
                motor_ids = [x-1 for x in motor_numbers if 1 <= x <= 4]  # Convert to 0-based
                
                if motor_ids:
                    motor_names = [f"Motor {x+1}" for x in motor_ids]
                    print(f"Selected: {', '.join(motor_names)}")
                    confirm = input("Confirm selection? [Y/n]: ").strip().lower()
                    if confirm in ['', 'y', 'yes']:
                        return motor_ids
                else:
                    print("✗ Invalid motor selection")
            except ValueError:
                print("✗ Invalid input format")
        elif choice == 'S':
            # This will be handled in the main loop
            return 'SHOW_CURRENT'
        else:
            print("✗ Invalid choice")

def get_motors_to_reverse():
    """Get motor numbers to reverse from user input"""
    while True:
        print("\n🔄 Motor Direction Configuration:")
        print("   Standard quad layout: 1=Front Right, 2=Back Right, 3=Back Left, 4=Front Left")
        print("   Enter motor numbers to REVERSE (others will be normal)")
        print("   Examples: '1,3' or '2,4' or '1,2,3,4' or 'none'")
        
        try:
            motor_input = input("\nReverse motors [1-4, comma separated or 'none']: ").strip().lower()
            
            if motor_input in ['none', 'n', '']:
                return []
            
            if motor_input in ['all', 'a']:
                return [0, 1, 2, 3]
            
            # Parse motor numbers
            motor_numbers = [int(x.strip()) for x in motor_input.split(',')]
            motor_ids = [x-1 for x in motor_numbers if 1 <= x <= 4]  # Convert to 0-based
            
            if not motor_ids:
                print("✗ No valid motors specified")
                continue
            
            # Remove duplicates and sort
            motor_ids = sorted(list(set(motor_ids)))
            motor_names = [f"Motor {x+1}" for x in motor_ids]
            
            print(f"\n✓ Will reverse: {', '.join(motor_names)}")
            confirm = input("Confirm? [Y/n]: ").strip().lower()
            
            if confirm in ['', 'y', 'yes']:
                return motor_ids
                
        except ValueError:
            print("✗ Invalid input. Use numbers 1-4 separated by commas")

def main():
    """Main function - immediate motor control"""
    print("=" * 50)
    print("🎮 Simple Motor Direction Tool")
    print("=" * 50)
    print()
    
    # Connect to flight controller
    configurator = None
    port = None
    if len(sys.argv) > 1:
        port = sys.argv[1]
        print(f"→ Using port from command line: {port}")
    else:
        port = auto_detect_port()
    
    if not port:
        print("✗ No flight controller port available")
        return
    
    configurator = MSPESCConfigurator(port)
    
    if not configurator.connect():
        print("✗ Failed to connect")
        return
    
    if not configurator.handshake():
        print("✗ Failed handshake")
        configurator.disconnect()
        return
    
    print("✅ Connected! Starting motor control...")
    print("   SPACEBAR = spin motors | 1-4 = reverse motor | q = quit")
    print()
    
    # Go straight to motor control
    configurator.interactive_motor_control()
    
    configurator.disconnect()
    print("\n👋 Exited")

if __name__ == "__main__":
    main()
