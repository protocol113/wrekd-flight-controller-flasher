#!/usr/bin/env python3
"""
Betaflight Version Checker & Diff Viewer
Auto-detects flight controllers and displays version and diff info
"""

import serial
import serial.tools.list_ports
import time
import sys
import os
from pathlib import Path
import re

class BetaflightVersionChecker:
    def __init__(self, port, baudrate=115200, timeout=2):
        """
        Initialize Betaflight version checker
        
        Args:
            port (str): Serial port (e.g., '/dev/ttyUSB0', 'COM3')
            baudrate (int): Baud rate (default: 115200)
            timeout (float): Serial timeout in seconds
        """
        self.port = port
        self.baudrate = baudrate
        self.timeout = timeout
        self.serial_conn = None
        
    def connect(self):
        """Establish serial connection"""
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
            self.serial_conn.close()
            print("✓ Serial connection closed")
    
    def send_command(self, command, wait_time=0.1):
        """
        Send command to FC and read response
        
        Args:
            command (str): Command to send
            wait_time (float): Time to wait after sending command
        
        Returns:
            str: Response from FC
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
        """Enter Betaflight CLI mode"""
        print("→ Entering CLI mode...")
        
        # Send # to enter CLI mode
        response = self.send_command("#", wait_time=1.0)
        
        if response:
            print(f"CLI Response: {response}")
            if "Entering CLI Mode" in response or "#" in response:
                print("✓ Successfully entered CLI mode")
                return True
        
        print("✗ Failed to enter CLI mode")
        return False
    
    def get_firmware_info(self):
        """Get detailed firmware information"""
        print("→ Getting firmware information...")
        
        # Get version info
        version_response = self.send_command("version", wait_time=1.0)
        if not version_response:
            print("✗ Could not get version information")
            return None
        
        # Get status info
        status_response = self.send_command("status", wait_time=1.0)
        
        # Get diff info
        diff_response = self.send_command("diff all", wait_time=2.0)
        
        # Exit CLI mode
        self.send_command("exit", wait_time=0.2)
        
        return {
            'version': version_response,
            'status': status_response,
            'diff': diff_response
        }
    
    def parse_version_string(self, version_info):
        """Parse version number from Betaflight version string"""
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
    
    def display_firmware_info(self, info):
        """Display formatted firmware information"""
        
        # Show big success banner first
        print("\n" + "✅" * 25)
        print("✅" * 25)
        print("✅✅✅ VERSION CHECK COMPLETED SUCCESSFULLY! ✅✅✅")
        print("✅" * 25)
        print("✅" * 25)
        
        print("\n" + "=" * 80)
        print("📊 FLIGHT CONTROLLER INFORMATION")
        print("=" * 80)
        
        # Parse and display version
        if info['version']:
            print("\n🔧 FIRMWARE VERSION:")
            print("-" * 40)
            version_lines = info['version'].split('\n')
            for line in version_lines:
                if line.strip():
                    print(f"  {line}")
            
            # Check version compatibility
            firmware_version = self.parse_version_string(info['version'])
            if firmware_version:
                required_version = (4, 5, 2)
                current_str = '.'.join(map(str, firmware_version))
                
                if firmware_version < required_version:
                    print("\n" + "❌" * 15)
                    print(f"❌ VERSION STATUS: OUTDATED ({current_str}) ❌")
                    print("❌" * 15)
                    print(f"   Required: 4.5.2+ for full compatibility")
                    print(f"   ⚠️  Some settings may not work properly!")
                else:
                    print("\n" + "✅" * 15)
                    print(f"✅ VERSION STATUS: COMPATIBLE ({current_str}) ✅")
                    print("✅" * 15)
        
        # Display status
        if info['status']:
            print("\n📋 FLIGHT CONTROLLER STATUS:")
            print("-" * 40)
            status_lines = info['status'].split('\n')
            key_info = []
            for line in status_lines:
                line = line.strip()
                if any(keyword in line.lower() for keyword in 
                       ['cpu load', 'cycle time', 'i2c errors', 'system uptime', 'voltage', 'current']):
                    key_info.append(line)
            
            for line in key_info[:8]:  # Show first 8 relevant lines
                if line:
                    print(f"  {line}")
        
        # Display diff summary
        if info['diff']:
            print("\n📝 CONFIGURATION DIFF SUMMARY:")
            print("-" * 40)
            diff_lines = info['diff'].split('\n')
            config_lines = [line for line in diff_lines if line.strip() and 
                          not line.startswith('#') and '=' in line]
            
            print(f"  Total configuration lines: {len(config_lines)}")
            
            # Show first few config lines as preview
            print("\n  Configuration preview:")
            for i, line in enumerate(config_lines[:5]):
                print(f"    {line.strip()}")
            
            if len(config_lines) > 5:
                print(f"    ... and {len(config_lines) - 5} more lines")
        
        print("\n" + "=" * 80)
        
        # Show completion banner
        print("\n" + "✅" * 20)
        print("✅ FLIGHT CONTROLLER CHECK COMPLETE! ✅")
        print("✅" * 20)
    
    def wait_for_unplug(self):
        """Wait for the flight controller to be unplugged"""
        original_port = self.port
        print("→ Waiting for flight controller to be unplugged...")
        
        while True:
            try:
                # Check if the original port is still available
                available_ports = [p.device for p in serial.tools.list_ports.comports()]
                
                if original_port not in available_ports:
                    print("✓ Flight controller unplugged")
                    break
                    
                time.sleep(0.5)
                
            except KeyboardInterrupt:
                print("\n✗ Cancelled by user")
                break
            except Exception:
                # Assume unplugged if we can't check
                print("✓ Flight controller unplugged")
                break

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

def wait_for_flight_controller(exclude_port=None):
    """Wait for flight controller to be plugged in"""
    print("⏳ Waiting for flight controller to be connected...")
    print("   (Ctrl+C to exit)")
    
    last_ports = set()
    
    while True:
        try:
            fc_ports = list_flight_controller_ports()
            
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

def display_diff_file_info():
    """Display information about the current diff file"""
    script_dir = Path(__file__).parent
    diff_file = script_dir / "diff.txt"
    
    if diff_file.exists():
        print("\n📄 DIFF FILE INFORMATION:")
        print("-" * 40)
        try:
            with open(diff_file, 'r', encoding='utf-8') as f:
                lines = f.readlines()
            
            # Count actual config commands
            config_lines = []
            for line in lines:
                line = line.strip()
                if line and not line.startswith('#') and '=' in line:
                    config_lines.append(line)
            
            print(f"  File: {diff_file.name}")
            print(f"  Total lines: {len(lines)}")
            print(f"  Configuration commands: {len(config_lines)}")
            print(f"  File size: {diff_file.stat().st_size} bytes")
            
            # Show preview of config commands
            print("\n  Configuration preview:")
            for i, line in enumerate(config_lines[:3]):
                print(f"    {line}")
            
            if len(config_lines) > 3:
                print(f"    ... and {len(config_lines) - 3} more commands")
                
        except Exception as e:
            print(f"  ✗ Error reading diff file: {e}")
    else:
        print(f"\n⚠️  diff.txt not found in {script_dir}")

def main():
    """Main function"""
    print("=" * 80)
    print("🔍 Betaflight Version Checker & Diff Viewer")
    print("=" * 80)
    
    # Display diff file info
    display_diff_file_info()
    
    # Continuous loop for multiple flight controllers
    print("\n🔄 Ready for continuous operation - plug in flight controllers to check them")
    print("   Press Ctrl+C to exit\n")
    
    while True:
        try:
            # Get serial port - command line override or wait for detection
            if len(sys.argv) > 1:
                port = sys.argv[1]
                print(f"→ Using port from command line: {port}")
            else:
                # Wait for flight controller to be plugged in
                port = wait_for_flight_controller()
                if not port:
                    break
            
            # Create version checker instance
            checker = BetaflightVersionChecker(port)
            
            try:
                print(f"\n🚀 Checking flight controller on {port}")
                
                # Connect to flight controller
                if not checker.connect():
                    print("\n" + "❌" * 20)
                    print("❌ CONNECTION FAILED! ❌")
                    print("❌" * 20)
                    print("✗ Failed to connect to flight controller")
                    if len(sys.argv) > 1:
                        break  # Exit if using command line port
                    else:
                        print("   Unplug and try again, or plug in a different FC\n")
                        continue
                
                # Enter CLI mode
                if not checker.enter_cli_mode():
                    print("\n" + "❌" * 20)
                    print("❌ CLI MODE ENTRY FAILED! ❌")
                    print("❌" * 20)
                    print("✗ Failed to enter CLI mode")
                    if len(sys.argv) > 1:
                        break
                    else:
                        print("   Unplug and try again, or plug in a different FC\n")
                        continue
                
                # Get and display firmware info
                info = checker.get_firmware_info()
                if info:
                    checker.display_firmware_info(info)
                else:
                    print("\n" + "❌" * 20)
                    print("❌ FAILED TO GET FIRMWARE INFO! ❌")
                    print("❌" * 20)
                    print("✗ Failed to get firmware information")
                
                # If using command line port, exit after one check
                if len(sys.argv) > 1:
                    break
                
                # Wait for unplug
                checker.wait_for_unplug()
                
                print("\n" + "🔄" * 60)
                print("🔄 READY FOR NEXT FLIGHT CONTROLLER 🔄")
                print("🔄" * 60)
                print("\n📋 What to do next:")
                print("  1️⃣  Plug in your next flight controller")  
                print("  2️⃣  Wait for automatic detection...")
                print("\n⏳ Waiting for next flight controller...")
                print("   (Press Ctrl+C to exit)\n")
                
                # Wait for next FC (excluding the one we just unplugged)
                next_port = wait_for_flight_controller(exclude_port=port)
                if not next_port:
                    break
                
                # Update port for next iteration
                port = next_port
                continue
                
            except KeyboardInterrupt:
                print("\n✗ Operation cancelled by user")
                break
            except Exception as e:
                print("\n" + "❌" * 25)
                print("❌ UNEXPECTED ERROR OCCURRED! ❌")
                print("❌" * 25)
                print(f"\n✗ Unexpected error: {e}")
                if len(sys.argv) > 1:
                    break
                else:
                    print("   Unplug and try again, or plug in a different FC\n")
                    continue
            finally:
                checker.disconnect()
                
        except KeyboardInterrupt:
            print("\n✗ Exiting...")
            break
    
    print("\n👋 Version check session ended")

if __name__ == "__main__":
    main()
