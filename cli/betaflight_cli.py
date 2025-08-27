#!/usr/bin/env python3
"""
Modular Betaflight CLI Interface
Reusable component for communicating with Betaflight flight controllers via CLI

Usage:
    from betaflight_cli import BetaflightCLI, detect_flight_controllers, wait_for_flight_controller
    
    # Auto-detect and connect
    port = wait_for_flight_controller()
    cli = BetaflightCLI(port)
    
    if cli.connect() and cli.enter_cli_mode():
        # Send individual command
        response = cli.send_command("status")
        
        # Send multiple commands
        commands = ["set motor_pwm_protocol = DSHOT600", "set dshot_idle_value = 450"]
        cli.send_commands_batch(commands)
        
        # Save and exit
        cli.save_configuration()
        cli.exit_cli_mode()
    
    cli.disconnect()
"""

import serial
import serial.tools.list_ports
import time
import re
from pathlib import Path


class BetaflightCLI:
    """
    Modular Betaflight CLI interface for sending commands to flight controllers
    """
    
    def __init__(self, port, baudrate=115200, timeout=2):
        """
        Initialize Betaflight CLI interface
        
        Args:
            port (str): Serial port (e.g., '/dev/ttyUSB0', 'COM3')
            baudrate (int): Baud rate (default: 115200)
            timeout (float): Serial timeout in seconds
        """
        self.port = port
        self.baudrate = baudrate
        self.timeout = timeout
        self.serial_conn = None
        self.in_cli_mode = False
        
    def connect(self):
        """
        Establish serial connection to flight controller
        
        Returns:
            bool: True if connection successful, False otherwise
        """
        try:
            self.serial_conn = serial.Serial(
                port=self.port,
                baudrate=self.baudrate,
                timeout=self.timeout,
                parity=serial.PARITY_NONE,
                stopbits=serial.STOPBITS_ONE,
                bytesize=serial.EIGHTBITS
            )
            print(f"✓ Connected to {self.port} at {self.baudrate} baud")
            time.sleep(2)  # Give FC time to initialize
            return True
        except serial.SerialException as e:
            print(f"✗ Failed to connect to {self.port}: {e}")
            return False
    
    def disconnect(self):
        """Close serial connection"""
        if self.serial_conn and self.serial_conn.is_open:
            if self.in_cli_mode:
                self.exit_cli_mode()
            self.serial_conn.close()
            print("✓ Serial connection closed")
    
    def send_command(self, command, wait_time=0.1):
        """
        Send single command to flight controller and read response
        
        Args:
            command (str): Command to send
            wait_time (float): Time to wait after sending command
        
        Returns:
            str: Response from FC, None if error
        """
        if not self.serial_conn or not self.serial_conn.is_open:
            print("✗ Serial connection not established")
            return None
        
        try:
            # Clear input buffer
            self.serial_conn.reset_input_buffer()
            
            # Send command
            cmd_bytes = (command + '\r\n').encode('ascii')
            self.serial_conn.write(cmd_bytes)
            self.serial_conn.flush()
            
            # Wait for processing
            time.sleep(wait_time)
            
            # Read response
            response = ""
            while self.serial_conn.in_waiting > 0:
                response += self.serial_conn.read(self.serial_conn.in_waiting).decode('ascii', errors='ignore')
                time.sleep(0.05)  # Small delay to catch all data
            
            return response.strip()
            
        except Exception as e:
            print(f"✗ Error sending command '{command}': {e}")
            return None
    
    def enter_cli_mode(self):
        """
        Enter Betaflight CLI mode
        
        Returns:
            bool: True if successful, False otherwise
        """
        if self.in_cli_mode:
            return True
            
        print("→ Entering CLI mode...")
        
        # Send # to enter CLI mode
        response = self.send_command("#", wait_time=1.0)
        
        if response:
            print(f"CLI Response: {response}")
            if "Entering CLI Mode" in response or "#" in response:
                print("✓ Successfully entered CLI mode")
                self.in_cli_mode = True
                return True
        
        print("✗ Failed to enter CLI mode")
        return False
    
    def exit_cli_mode(self):
        """
        Exit CLI mode and return to normal operation
        
        Returns:
            bool: True if successful, False otherwise
        """
        if not self.in_cli_mode:
            return True
            
        print("→ Exiting CLI mode...")
        response = self.send_command("exit", wait_time=0.5)
        
        if response:
            print("✓ Exited CLI mode")
        else:
            print("? CLI exit response not received (FC may have rebooted)")
        
        self.in_cli_mode = False
        return True
    
    def get_version_info(self):
        """
        Get firmware version information
        
        Returns:
            dict: Version info with 'raw' response and parsed 'version' tuple, None if error
        """
        if not self.in_cli_mode:
            print("✗ Must be in CLI mode to get version info")
            return None
        
        response = self.send_command("version", wait_time=1.0)
        if not response:
            return None
        
        # Parse version number
        version_tuple = self.parse_version_string(response)
        
        return {
            'raw': response,
            'version': version_tuple,
            'compatible': version_tuple >= (4, 5, 2) if version_tuple else False
        }
    
    def parse_version_string(self, version_info):
        """
        Parse version number from Betaflight version string
        
        Args:
            version_info (str): Raw version response
        
        Returns:
            tuple: (major, minor, patch) version numbers, None if parse fails
        """
        try:
            # Look for pattern like "4.3.0" or "4.5.2"
            match = re.search(r'(\d+)\.(\d+)\.(\d+)', version_info)
            if match:
                major = int(match.group(1))
                minor = int(match.group(2))
                patch = int(match.group(3))
                return (major, minor, patch)
            return None
        except Exception:
            return None
    
    def send_commands_batch(self, commands, chunk_size=25):
        """
        Send multiple commands in optimized chunks
        
        Args:
            commands (list): List of CLI commands to send
            chunk_size (int): Number of commands per chunk
        
        Returns:
            bool: True if successful, False otherwise
        """
        if not self.in_cli_mode:
            print("✗ Must be in CLI mode to send commands")
            return False
        
        try:
            # Filter out save command - handle separately
            filtered_commands = [cmd for cmd in commands if cmd.strip().lower() != 'save']
            
            total_chunks = (len(filtered_commands) + chunk_size - 1) // chunk_size
            print(f"→ Sending {len(filtered_commands)} commands in {total_chunks} chunks of {chunk_size}...")
            
            successful_chunks = 0
            
            for i in range(0, len(filtered_commands), chunk_size):
                chunk = filtered_commands[i:i + chunk_size]
                chunk_num = i // chunk_size + 1
                
                print(f"[{chunk_num:2d}/{total_chunks}] Sending chunk: {len(chunk)} commands")
                
                # Send chunk as block with proper line endings
                chunk_block = '\r\n'.join(chunk) + '\r\n'
                
                # Clear input buffer before sending
                self.serial_conn.reset_input_buffer()
                
                # Send chunk
                self.serial_conn.write(chunk_block.encode('ascii'))
                self.serial_conn.flush()
                
                # Wait for processing based on chunk size
                processing_time = min(len(chunk) * 0.02, 1.0)  # Max 1 second per chunk
                time.sleep(processing_time)
                
                # Check for response/errors (but don't fail on warnings)
                if self.serial_conn.in_waiting > 0:
                    response = self.serial_conn.read(self.serial_conn.in_waiting).decode('ascii', errors='ignore')
                    if "###ERROR" in response and "CANNOT BE CHANGED" not in response:
                        print(f"⚠️  Chunk {chunk_num} had warnings (continuing...)")
                
                successful_chunks += 1
            
            print(f"✓ Batch command sending completed ({successful_chunks}/{total_chunks} chunks)")
            return True
            
        except Exception as e:
            print(f"✗ Batch command sending failed: {e}")
            return False
    
    def send_commands_individual(self, commands):
        """
        Send commands one by one (most reliable method)
        
        Args:
            commands (list): Commands to send
        
        Returns:
            bool: True if successful, False otherwise
        """
        if not self.in_cli_mode:
            print("✗ Must be in CLI mode to send commands")
            return False
        
        try:
            print(f"→ Sending {len(commands)} commands individually...")
            successful_lines = 0
            error_count = 0
            
            for i, command in enumerate(commands, 1):
                # Skip save command - we'll handle that separately
                if command.strip().lower() == 'save':
                    continue
                    
                print(f"[{i:3d}/{len(commands)}] Sending: {command[:50]}{'...' if len(command) > 50 else ''}")
                
                # Send command with short delay
                response = self.send_command(command, wait_time=0.05)
                
                if response:
                    # Check for errors but don't fail on configuration conflicts
                    if "Invalid" in response or "ERROR" in response.upper():
                        print(f"⚠️  Warning on line {i}: {response}")
                        error_count += 1
                    else:
                        successful_lines += 1
                else:
                    successful_lines += 1  # Assume success if no response
                
                # Slightly longer wait for profile/batch commands
                if any(cmd in command.lower() for cmd in ['profile', 'rateprofile', 'batch']):
                    time.sleep(0.1)
            
            print(f"✓ Individual command sending completed:")
            print(f"  • Successful: {successful_lines}")
            print(f"  • Warnings: {error_count}")
            return True
            
        except Exception as e:
            print(f"✗ Individual command sending failed: {e}")
            return False
    
    def save_configuration(self):
        """
        Save configuration to flight controller
        
        Returns:
            bool: True if successful, False otherwise
        """
        if not self.in_cli_mode:
            print("✗ Must be in CLI mode to save configuration")
            return False
        
        print("→ Saving configuration...")
        
        response = self.send_command("save", wait_time=3.0)
        
        if response:
            print(f"Save Response: {response}")
        
        print("✓ Configuration saved - Flight controller will reboot")
        time.sleep(2)  # Give time for reboot
        
        # CLI mode will be lost after save/reboot
        self.in_cli_mode = False
        
        return True
    
    def get_status(self):
        """
        Get flight controller status information
        
        Returns:
            str: Status response, None if error
        """
        if not self.in_cli_mode:
            print("✗ Must be in CLI mode to get status")
            return None
        
        return self.send_command("status", wait_time=0.5)
    
    def get_diff(self, diff_type="all"):
        """
        Get configuration diff
        
        Args:
            diff_type (str): Type of diff to get ("all", "master", "profile", "rates")
        
        Returns:
            str: Diff response, None if error
        """
        if not self.in_cli_mode:
            print("✗ Must be in CLI mode to get diff")
            return None
        
        return self.send_command(f"diff {diff_type}", wait_time=2.0)
    
    def wait_for_unplug(self):
        """
        Wait for the flight controller to be unplugged
        
        Returns:
            bool: True when unplugged, False if cancelled
        """
        original_port = self.port
        print("→ Waiting for flight controller to be unplugged...")
        
        while True:
            try:
                # Check if the original port is still available
                available_ports = [p.device for p in serial.tools.list_ports.comports()]
                
                if original_port not in available_ports:
                    print("✓ Flight controller unplugged")
                    return True
                    
                time.sleep(0.5)
                
            except KeyboardInterrupt:
                print("\n✗ Cancelled by user")
                return False
            except Exception:
                # Assume unplugged if we can't check
                print("✓ Flight controller unplugged")
                return True


# Utility functions for device detection and management

def detect_flight_controllers():
    """
    Detect all available flight controller ports
    
    Returns:
        list: List of port device paths
    """
    ports = []
    for port in serial.tools.list_ports.comports():
        desc = port.description or ""
        mfg = port.manufacturer or ""
        if any(keyword in desc.lower() or keyword in mfg.lower() 
               for keyword in ["betaflight", "stm", "usb serial", "cleanflight", "inav"]):
            ports.append(port.device)
    return ports


def wait_for_flight_controller(exclude_port=None):
    """
    Wait for flight controller to be plugged in
    
    Args:
        exclude_port (str): Port to exclude from detection (recently unplugged)
    
    Returns:
        str: Detected port device path, None if cancelled
    """
    print("⏳ Waiting for flight controller to be connected...")
    print("   (Ctrl+C to exit)")
    
    last_ports = set()
    
    while True:
        try:
            fc_ports = detect_flight_controllers()
            
            # Exclude the port we're waiting to be unplugged
            if exclude_port:
                fc_ports = [port for port in fc_ports if port != exclude_port]
            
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


def load_commands_from_file(file_path):
    """
    Load CLI commands from a diff file
    
    Args:
        file_path (str): Path to diff.txt or command file
    
    Returns:
        list: List of CLI commands, empty list if error
    """
    try:
        file_path = Path(file_path)
        if not file_path.exists():
            print(f"✗ File not found: {file_path}")
            return []
        
        with open(file_path, 'r', encoding='utf-8') as f:
            lines = f.readlines()
        
        # Process lines to extract actual commands
        commands = []
        for line in lines:
            line = line.strip()
            
            # Skip empty lines and comments that aren't commands
            if not line or (line.startswith('#') and not line.startswith('# diff')):
                continue
            
            # Remove leading # from actual commands (like # diff all)
            if line.startswith('# ') and any(cmd in line for cmd in ['diff', 'version']):
                line = line[2:]  # Remove '# '
            
            # Skip comment-only lines after processing
            if line and not line.startswith('#'):
                commands.append(line)
        
        print(f"✓ Loaded {len(commands)} commands from {file_path.name}")
        return commands
        
    except Exception as e:
        print(f"✗ Error loading commands from file: {e}")
        return []


# Example usage
if __name__ == "__main__":
    # Example: Simple version check
    print("Betaflight CLI Module - Example Usage")
    print("Waiting for flight controller...")
    
    port = wait_for_flight_controller()
    if not port:
        exit(1)
    
    cli = BetaflightCLI(port)
    
    try:
        if cli.connect():
            if cli.enter_cli_mode():
                # Get version info
                version_info = cli.get_version_info()
                if version_info:
                    print(f"Firmware version: {version_info['version']}")
                    print(f"Compatible: {version_info['compatible']}")
                
                # Get status
                status = cli.get_status()
                if status:
                    print("Status:", status[:100] + "..." if len(status) > 100 else status)
                
                cli.exit_cli_mode()
            
        cli.disconnect()
        
    except KeyboardInterrupt:
        print("\n✗ Cancelled by user")
        cli.disconnect()
