# Simple WREKD Flight Controller Flasher

A high-performance Python tool for batch flashing Betaflight firmware and applying MSP-based configurations to multiple flight controllers.

## Features

- **Batch Flashing**: Flash multiple flight controllers efficiently
- **Optimized DFU**: Fast firmware flashing with progress tracking
- **MSP Configuration**: Direct MSP protocol communication (faster than CLI)
- **Auto-Detection**: Smart detection of flight controllers in runtime/DFU modes
- **Config Testing**: Test MSP configuration without firmware flashing

## Requirements

- Python 3.7+
- `dfu-util` (for DFU flashing)
- `arm-none-eabi-objcopy` (for hex to binary conversion)
- Serial port access (for MSP communication)

## Installation

1. Install Python dependencies:
```bash
pip install -r requirements.txt
```

2. Install system tools:
```bash
# macOS (via Homebrew)
brew install dfu-util gcc-arm-embedded

# Ubuntu/Debian
sudo apt install dfu-util gcc-arm-none-eabi
```

## Usage

### Full Flashing Mode
1. Set `CONFIG_TEST_MODE = False` in `simple_flasher.py`
2. Place firmware hex files in `artifacts/` directory
3. Configure settings in `presets/tune.cli`
4. Run: `python3 simple_flasher.py`

### Config Testing Mode (Recommended)
1. Set `CONFIG_TEST_MODE = True` in `simple_flasher.py`
2. Connect flight controller in runtime mode (normal USB)
3. Run: `python3 simple_flasher.py`
4. Test MSP configuration without firmware changes

## Configuration

Edit `presets/tune.cli` with your desired settings:
```
feature GPS
set gps_provider = UBLOX
set gps_baudrate = 115200
set p_pitch = 65
set i_pitch = 60
set d_pitch = 40
set rc_rate = 130
```

The tool uses proper MSP read→edit→write patterns for fast, reliable configuration.

## How It Works

1. **DFU Detection**: Waits for flight controller in DFU mode
2. **Firmware Flashing**: Uses `dfu-util` to flash the hex file
3. **Boot Detection**: Waits for flight controller to boot and appear as serial port
4. **CLI Application**: Sends configuration commands via serial connection
5. **Completion**: Shows success status and prompts for next device

## Controls

- **Enter**: Process next flight controller
- **q**: Quit the application

## Troubleshooting

- **No DFU device found**: Ensure flight controller is in DFU mode (boot button + USB)
- **Flashing failed**: Check USB connection and try different USB port
- **CLI failed**: Verify flight controller booted properly and serial port is accessible
- **Permission errors**: Ensure user has access to USB devices

## File Structure

```
WREKD Flasher/
├── simple_flasher.py      # Main batch flasher script
├── artifacts/
│   └── testhex.hex        # Firmware hex file
├── presets/
│   └── tune.cli           # CLI configuration preset
├── venv/                  # Python virtual environment
└── README.md              # This documentation
```
