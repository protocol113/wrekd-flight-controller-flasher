#!/usr/bin/env python3
"""
Betaflight CLI operations
Reusable functions to interact with Betaflight via CLI for orchestration.
"""

from betaflight_cli import BetaflightCLI, wait_for_flight_controller, load_commands_from_file
import sys
import time
import re
from pathlib import Path

__all__ = [
    "check_version",
    "send_custom_commands",
    "send_commands_from_file",
    "get_fc_info",
    "save_diff_to_presets",
    "main",
]


def check_version():
    """Check firmware version"""
    print("=== Version Check ===")
    
    port = wait_for_flight_controller()
    if not port:
        return False
    
    cli = BetaflightCLI(port)
    
    try:
        if cli.connect() and cli.enter_cli_mode():
            version_info = cli.get_version_info()
            if version_info:
                print(f"✓ Firmware: {version_info['version']}")
                print(f"✓ Compatible: {'Yes' if version_info['compatible'] else 'No'}")
            cli.exit_cli_mode()
        cli.disconnect()
        return True
    except Exception as e:
        print(f"✗ Error: {e}")
        cli.disconnect()
        return False

def send_custom_commands():
    """Send custom commands"""
    print("=== Send Custom Commands ===")
    
    # Example commands to send
    commands = [
        "set motor_pwm_protocol = DSHOT600",
        "set dshot_idle_value = 450",
        "set motor_poles = 14"
    ]
    
    port = wait_for_flight_controller()
    if not port:
        return False
    
    cli = BetaflightCLI(port)
    
    try:
        if cli.connect() and cli.enter_cli_mode():
            # Send commands in batch
            if cli.send_commands_batch(commands):
                print("✓ Commands sent successfully")
                
                # Optionally save
                save = input("Save configuration? [y/N]: ").strip().lower()
                if save == 'y':
                    cli.save_configuration()
                else:
                    cli.exit_cli_mode()
            else:
                print("✗ Failed to send commands")
        cli.disconnect()
        return True
    except Exception as e:
        print(f"✗ Error: {e}")
        cli.disconnect()
        return False

def send_commands_from_file():
    """Load and send commands from diff.txt"""
    print("=== Load Commands from File ===")
    
    # Load commands from diff.txt
    commands = load_commands_from_file("diff.txt")
    if not commands:
        print("✗ No commands loaded from file")
        return False
    
    port = wait_for_flight_controller()
    if not port:
        return False
    
    cli = BetaflightCLI(port)
    
    try:
        if cli.connect() and cli.enter_cli_mode():
            # Send commands from file
            if cli.send_commands_batch(commands):
                print("✓ File commands sent successfully")
                
                # Save configuration
                cli.save_configuration()
            else:
                print("✗ Failed to send file commands")
        cli.disconnect()
        return True
    except Exception as e:
        print(f"✗ Error: {e}")
        cli.disconnect()
        return False

def get_fc_info():
    """Get various FC information"""
    print("=== Get FC Information ===")
    
    port = wait_for_flight_controller()
    if not port:
        return False
    
    cli = BetaflightCLI(port)
    
    try:
        if cli.connect() and cli.enter_cli_mode():
            # Get version
            version_info = cli.get_version_info()
            if version_info:
                print(f"Version: {version_info['raw']}")
            
            # Get status
            status = cli.get_status()
            if status:
                print(f"Status: {status[:200]}...")
            
            # Get diff
            diff = cli.get_diff("all")
            if diff:
                lines = diff.split('\n')
                config_lines = [l for l in lines if '=' in l and not l.startswith('#')]
                print(f"Configuration has {len(config_lines)} settings")
            
            cli.exit_cli_mode()
        cli.disconnect()
        return True
    except Exception as e:
        print(f"✗ Error: {e}")
        cli.disconnect()
        return False

def save_diff_to_presets():
    """Save current configuration to presets/ as YYYYMMDD_Pilot_Craft.txt"""
    print("=== Save Diff ===")

    port = wait_for_flight_controller()
    if not port:
        return False
    
    cli = BetaflightCLI(port)
    # To get the pilot name and craft name, we need to parse the diff from the CLI
    try:
        if cli.connect() and cli.enter_cli_mode():
            diff = cli.get_diff("all")
            if diff:
                # Parse the diff for the pilot name and craft name (robust patterns)
                pilot_match = re.search(r"^\s*set\s+pilot_name\s*=\s*(.+)$", diff, re.MULTILINE)
                craft_match = re.search(r"^\s*set\s+craft_name\s*=\s*(.+)$", diff, re.MULTILINE)
                pilot = pilot_match.group(1).strip() if pilot_match else "UnknownPilot"
                craft = craft_match.group(1).strip() if craft_match else "UnknownCraft"
                # remove any surrounding quotes
                pilot = pilot.strip('"').strip("'")
                craft = craft.strip('"').strip("'")
                # sanitize filename parts
                date = time.strftime('%Y%m%d')
                filename = f"{date}_{pilot}_{craft}.txt"
                safe_filename = re.sub(r"[^A-Za-z0-9._-]+", "_", filename)
                # Save under project presets/ directory (repo root is parent of this cli/ folder)
                base_dir = Path(__file__).resolve().parents[1]
                presets_dir = base_dir / "presets"
                presets_dir.mkdir(parents=True, exist_ok=True)
                save_path = presets_dir / safe_filename
                with open(save_path, "w") as f:
                    f.write(diff)
                print(f"✓ Diff saved to {save_path}")
            else:
                print("✗ Failed to get diff")          
            cli.exit_cli_mode()
        cli.disconnect()
        return True
    except Exception as e:
        print(f"✗ Error: {e}")
        cli.disconnect()
        return False

def main():
    """Main function with example menu"""
    print("Betaflight CLI Module")
    print("=" * 50)
    
    while True:
        print("\nSelect an operation:")
        print("1. Version Check")
        print("2. Send Custom Commands")
        print("3. Load Commands from diff.txt")
        print("4. Get FC Information")
        print("5. Save Current Config to presets/")
        print("q. Quit")
        
        choice = input("\nChoice: ").strip()
        
        if choice == '1':
            check_version()
        elif choice == '2':
            send_custom_commands()
        elif choice == '3':
            send_commands_from_file()
        elif choice == '4':
            get_fc_info()
        elif choice == '5':
            save_diff_to_presets()
        elif choice.lower() == 'q':
            break
        else:
            print("Invalid choice")
    
    print("👋 Operations complete")

if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n✗ Cancelled by user")
