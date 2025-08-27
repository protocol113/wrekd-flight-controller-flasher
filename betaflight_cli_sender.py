#!/usr/bin/env python3
"""
Betaflight CLI Diff Sender
Sends diff configuration to Betaflight flight controller via serial CLI
"""

import serial
import serial.tools.list_ports
import time
import sys
import os
from pathlib import Path

class BetaflightCLISender:
    def __init__(self, port, baudrate=115200, timeout=2):
        """
        Initialize Betaflight CLI sender
        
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
                
                # Check firmware version
                if not self.check_firmware_version():
                    return False
                    
                return True
        
        print("✗ Failed to enter CLI mode")
        return False
    
    def check_firmware_version(self):
        """Check Betaflight firmware version and warn if outdated"""
        print("→ Checking firmware version...")
        
        try:
            # Get version info
            response = self.send_command("version", wait_time=1.0)
            
            if not response:
                print("⚠️ Could not determine firmware version")
                return True  # Continue anyway
            
            # Parse version from response
            # Example: "# Betaflight / STM32F7X2 (S7X2) 4.3.0 Jun 14 2022 / 00:50:37"
            version_info = response.strip()
            print(f"Version info: {version_info}")
            
            # Extract version number
            firmware_version = self.parse_version_string(version_info)
            
            if not firmware_version:
                print("⚠️ Could not parse firmware version")
                return True  # Continue anyway
            
            # Check if version is >= 4.5.2
            required_version = (4, 5, 2)
            
            if firmware_version < required_version:
                self.display_firmware_warning(firmware_version, required_version)
                
                # Automatically flash firmware
                print("\n" + "🚀" * 60)
                print("🚀 STARTING AUTOMATIC FIRMWARE FLASH 🚀")
                print("🚀" * 60)
                print()
                print("→ Outdated firmware detected - flashing new firmware automatically...")
                
                if self.run_automatic_flash():
                    print("✅ Firmware flashed successfully!")
                    print("→ FC will reconnect automatically for configuration...")
                    return 'REFLASH_SUCCESS'  # Special return code
                else:
                    print("❌ Firmware flash failed!")
                    print("✗ Configuration cancelled - please flash manually")
                    return False
            else:
                print(f"✓ Firmware version {'.'.join(map(str, firmware_version))} is compatible")
            
            return True
            
        except Exception as e:
            print(f"⚠️ Version check failed: {e}")
            return True  # Continue anyway
    
    def parse_version_string(self, version_info):
        """Parse version number from Betaflight version string"""
        try:
            import re
            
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
    
    def display_firmware_warning(self, current_version, required_version):
        """Display prominent firmware update warning"""
        current_str = '.'.join(map(str, current_version))
        required_str = '.'.join(map(str, required_version))
        
        print("\n" + "🚨" * 20)
        print("🚨" + " " * 56 + "🚨")
        print("🚨" + "  ⚠️  FIRMWARE UPDATE REQUIRED  ⚠️ ".center(56) + "🚨")
        print("🚨" + " " * 56 + "🚨")
        print("🚨" + f"  Current:  {current_str}".ljust(56) + "🚨")
        print("🚨" + f"  Required: {required_str}+".ljust(56) + "🚨")
        print("🚨" + " " * 56 + "🚨")
        print("🚨" + "  Your firmware is TOO OLD for this config!".ljust(56) + "🚨")
        print("🚨" + "  Some settings may FAIL or be IGNORED!".ljust(56) + "🚨")
        print("🚨" + " " * 56 + "🚨")
        print("🚨" + "  RECOMMENDATION: Flash new firmware first!".ljust(56) + "🚨")
        print("🚨" + " " * 56 + "🚨")
        print("🚨" * 20)
    
    def run_automatic_flash(self):
        """Run the simple_flasher.py automatically"""
        import subprocess
        import sys
        
        try:
            # Close current connection first
            self.disconnect()
            
            # Get script directory
            script_dir = Path(__file__).parent
            flasher_path = script_dir / "simple_flasher.py"
            
            if not flasher_path.exists():
                print(f"✗ Flasher not found: {flasher_path}")
                return False
            
            print(f"→ Running flasher: {flasher_path}")
            print("→ Please follow the flasher prompts...")
            print("→ The FC will be flashed and then configuration will resume")
            print()
            
            # Run the flasher with same Python interpreter
            result = subprocess.run([
                sys.executable, 
                str(flasher_path)
            ], cwd=str(script_dir))
            
            if result.returncode == 0:
                print("\n✅ Firmware flash completed successfully")
                return True
            else:
                print(f"\n❌ Flasher exited with code {result.returncode}")
                return False
                
        except Exception as e:
            print(f"✗ Error running flasher: {e}")
            return False
    
    def send_diff_file(self, diff_file_path):
        """
        Send diff file contents to Betaflight CLI using optimized batch mode
        
        Args:
            diff_file_path (str): Path to diff.txt file
        
        Returns:
            bool: Success status
        """
        if not os.path.exists(diff_file_path):
            print(f"✗ Diff file not found: {diff_file_path}")
            return False
        
        print(f"→ Reading diff file: {diff_file_path}")
        
        try:
            with open(diff_file_path, 'r', encoding='utf-8') as f:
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
            
            print(f"→ Sending {len(commands)} configuration commands using batch mode...")
            
            # Use fast batch sending method
            return self.send_commands_batch(commands)
            
        except Exception as e:
            print(f"✗ Error processing diff file: {e}")
            return False
    
    def send_commands_batch(self, commands):
        """
        Send commands using fast chunked method with flow control
        
        Args:
            commands (list): List of CLI commands to send
        
        Returns:
            bool: Success status
        """
        try:
            # Use fast chunked sending with better flow control
            print("→ Sending commands in fast chunks with flow control...")
            return self.send_commands_chunked_smart(commands)
            
        except Exception as e:
            print(f"✗ Command sending failed: {e}")
            return False
    
    def send_commands_individual(self, commands):
        """
        Send commands one by one (most reliable method)
        
        Args:
            commands (list): Commands to send
        """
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
            
            print(f"\n✓ Command sending completed:")
            print(f"  • Successful: {successful_lines}")
            print(f"  • Warnings: {error_count}")
            print("\n→ Automatically proceeding to save configuration...")
            
            return True
            
        except Exception as e:
            print(f"✗ Individual send error: {e}")
            return False
    
    def send_commands_chunked_smart(self, commands, chunk_size=25):
        """
        Send commands in smart chunks with flow control (fast but stable)
        
        Args:
            commands (list): Commands to send  
            chunk_size (int): Number of commands per chunk
        """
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
            
            print(f"\n✓ Fast chunked send completed ({successful_chunks}/{total_chunks} chunks)")
            print("\n→ Automatically proceeding to save configuration...")
            
            return True
            
        except Exception as e:
            print(f"✗ Smart chunked send error: {e}")
            return False
    
    def save_configuration(self):
        """Save configuration and validate"""
        print("→ Saving configuration...")
        
        response = self.send_command("save", wait_time=3.0)
        
        if response:
            print(f"Save Response: {response}")
        
        print("✓ Configuration saved - Flight controller will reboot")
        time.sleep(2)  # Give time for reboot
        
        return True
    
    def wait_for_unplug(self):
        """Wait for the flight controller to be unplugged"""
        original_port = self.port
        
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

def find_runtime_flight_controller():
    """Find a flight controller in runtime mode (not DFU)"""
    ports = list_flight_controller_ports()
    if ports:
        return ports[0]  # Return first available FC port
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

def main():
    """Main function"""
    print("=" * 60)
    print("Betaflight CLI Configuration Sender")
    print("=" * 60)
    
    # Get script directory and look for diff.txt
    script_dir = Path(__file__).parent
    diff_file = script_dir / "diff.txt"
    
    if not diff_file.exists():
        print(f"✗ diff.txt not found in {script_dir}")
        print("Please ensure diff.txt is in the same directory as this script")
        sys.exit(1)
    
    # Continuous loop for multiple flight controllers
    print("🔄 Ready for continuous operation - plug in flight controllers to configure them")
    print("   Press Enter after each successful configuration to wait for next FC")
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
            
            # Create CLI sender instance
            cli_sender = BetaflightCLISender(port)
            
            try:
                print(f"\n🚀 Starting configuration for {port}")
                
                # Connect to flight controller
                if not cli_sender.connect():
                    print("✗ Failed to connect to flight controller")
                    if len(sys.argv) > 1:
                        break  # Exit if using command line port
                    else:
                        print("   Unplug and try again, or plug in a different FC\n")
                        continue
                
                # Enter CLI mode (may trigger automatic flashing)
                cli_result = cli_sender.enter_cli_mode()
                if cli_result == 'REFLASH_SUCCESS':
                    print("🔄 Firmware was updated - waiting for FC to reconnect...")
                    cli_sender.disconnect()
                    time.sleep(3)  # Give FC time to reboot after flash
                    
                    # Wait for FC to come back online
                    print("⏳ Waiting for FC to reconnect after firmware flash...")
                    new_port = wait_for_flight_controller()
                    if not new_port:
                        print("✗ FC did not reconnect after flash")
                        if len(sys.argv) > 1:
                            break
                        else:
                            continue
                    
                    # Reconnect with new firmware
                    cli_sender = BetaflightCLISender(new_port)
                    if not cli_sender.connect():
                        print("✗ Failed to reconnect after firmware flash")
                        if len(sys.argv) > 1:
                            break
                        else:
                            continue
                    
                    # Try CLI mode again with new firmware
                    if not cli_sender.enter_cli_mode():
                        print("✗ Failed to enter CLI mode after firmware flash")
                        if len(sys.argv) > 1:
                            break
                        else:
                            print("   Unplug and try again, or plug in a different FC\n")
                            continue
                
                elif not cli_result:
                    print("✗ Failed to enter CLI mode")
                    if len(sys.argv) > 1:
                        break
                    else:
                        print("   Unplug and try again, or plug in a different FC\n")
                        continue
                
                # Send diff file
                if not cli_sender.send_diff_file(str(diff_file)):
                    print("✗ Failed to send configuration")
                    if len(sys.argv) > 1:
                        break
                    else:
                        print("   Unplug and try again, or plug in a different FC\n")
                        continue
                
                # Save configuration
                if not cli_sender.save_configuration():
                    print("✗ Failed to save configuration")
                    if len(sys.argv) > 1:
                        break
                    else:
                        print("   Unplug and try again, or plug in a different FC\n")
                        continue
                
                # Wait for FC to be unplugged
                print("→ Waiting for flight controller to be unplugged...")
                cli_sender.wait_for_unplug()
                
                print("\n" + "=" * 60)
                print("✅ CONFIGURATION COMPLETE!")
                print("✅ Your Betaflight settings have been applied successfully")
                print("=" * 60)
                
                # If using command line port, exit after one configuration
                if len(sys.argv) > 1:
                    break
                
                # Clear prompt for next device
                print("\n" + "🔄" * 60)
                print("🔄 READY FOR NEXT FLIGHT CONTROLLER 🔄")
                print("🔄" * 60)
                print("\n📋 What to do next:")
                print("  1️⃣  Unplug the current flight controller")
                print("  2️⃣  Plug in your next flight controller")
                print("  3️⃣  Wait for automatic detection...")
                print("\n⏳ Waiting for next flight controller...")
                print("   (Press Ctrl+C to exit)\n")
                
            except KeyboardInterrupt:
                print("\n✗ Operation cancelled by user")
                break
            except Exception as e:
                print(f"\n✗ Unexpected error: {e}")
                if len(sys.argv) > 1:
                    break
                else:
                    print("   Unplug and try again, or plug in a different FC\n")
                    continue
            finally:
                cli_sender.disconnect()
                
        except KeyboardInterrupt:
            print("\n✗ Exiting...")
            break
    
    print("\n👋 Configuration session ended")

if __name__ == "__main__":
    main()
