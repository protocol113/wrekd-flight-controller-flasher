#!/usr/bin/env python3
"""
Betaflight Slider Helper Module

This module provides Python implementations of Betaflight's slider (simplified tuning) functionality.
It interfaces with the MSP protocol to read, write, and calculate slider-based tuning parameters.

Author: AI Assistant
Version: 1.0
"""

import struct
import time
from dataclasses import dataclass, asdict
from typing import Optional, Dict, Any, Callable
from msp.msp_protocol import MspUtil
from msp.mspcodes import MSPCodes


@dataclass
class SliderPidSettings:
    """Data class for PID slider settings"""
    simplified_pids_mode: int = 0           # 0 = off, 1 = RP, 2 = RPY
    simplified_master_multiplier: int = 100  # Master multiplier (typically 50-200)
    simplified_roll_pitch_ratio: int = 100   # Roll/Pitch ratio (typically 50-200)
    simplified_i_gain: int = 100             # I gain multiplier (typically 25-200)
    simplified_d_gain: int = 100             # D gain multiplier (typically 25-200)
    simplified_pi_gain: int = 100            # PI gain multiplier (typically 50-200)
    simplified_d_max_gain: int = 100         # D max gain multiplier (typically 25-200)
    simplified_feedforward_gain: int = 100   # Feedforward gain multiplier (typically 50-200)
    simplified_pitch_pi_gain: int = 100      # Pitch PI gain multiplier (typically 50-200)


@dataclass
class SliderGyroFilterSettings:
    """Data class for gyro filter slider settings"""
    simplified_gyro_filter_multiplier: int = 100  # Gyro filter multiplier (typically 25-200)


@dataclass
class SliderDtermFilterSettings:
    """Data class for D-term filter slider settings"""
    simplified_dterm_filter_multiplier: int = 100  # D-term filter multiplier (typically 25-200)


@dataclass
class CompleteSliderSettings:
    """Complete slider settings combining all slider types"""
    pid_settings: SliderPidSettings
    gyro_filter_settings: SliderGyroFilterSettings
    dterm_filter_settings: SliderDtermFilterSettings


class BetaflightSliders:
    """
    Betaflight Slider Interface
    
    Provides methods to read, write, and calculate slider-based tuning parameters
    using the MSP protocol.
    """
    
    def __init__(self, msp_util: MspUtil):
        """
        Initialize slider interface with MSP utility
        
        Args:
            msp_util: MspUtil instance for MSP communication
        """
        self.msp = msp_util
        self.response_data = None
        self.response_received = False
    
    def _response_callback(self, data: bytes):
        """Internal callback for MSP responses"""
        self.response_data = data
        self.response_received = True
    
    def _wait_for_response(self, timeout: float = 2.0) -> Optional[bytes]:
        """Wait for MSP response with timeout"""
        start_time = time.time()
        self.response_received = False
        self.response_data = None
        
        while not self.response_received and (time.time() - start_time) < timeout:
            time.sleep(0.01)
        
        return self.response_data if self.response_received else None
    
    def get_slider_settings(self) -> Optional[CompleteSliderSettings]:
        """
        Get current slider settings from flight controller
        
        Returns:
            CompleteSliderSettings object or None if failed
        """
        print("📊 Reading slider settings...")
        
        # Request simplified tuning data
        self.msp.get_data(MSPCodes.MSP_SIMPLIFIED_TUNING, self._response_callback)
        response = self._wait_for_response()
        
        if not response:
            print("❌ Failed to get slider settings")
            return None
        
        try:
            # Parse the response data
            data = struct.unpack('<' + 'B' * len(response), response)
            
            # Parse PID settings (first 9 bytes + 8 reserved bytes)
            pid_settings = SliderPidSettings(
                simplified_pids_mode=data[0],
                simplified_master_multiplier=data[1],
                simplified_roll_pitch_ratio=data[2],
                simplified_i_gain=data[3],
                simplified_d_gain=data[4],
                simplified_pi_gain=data[5],
                simplified_d_max_gain=data[6],
                simplified_feedforward_gain=data[7],
                simplified_pitch_pi_gain=data[8]
                # Skip 8 reserved bytes (data[9:17])
            )
            
            # Parse D-term filter settings (next section)
            dterm_start_idx = 17
            dterm_settings = SliderDtermFilterSettings(
                simplified_dterm_filter_multiplier=data[dterm_start_idx] if len(data) > dterm_start_idx else 100
            )
            
            # Parse gyro filter settings (next section) 
            gyro_start_idx = dterm_start_idx + 4  # D-term section + reserved
            gyro_settings = SliderGyroFilterSettings(
                simplified_gyro_filter_multiplier=data[gyro_start_idx] if len(data) > gyro_start_idx else 100
            )
            
            slider_settings = CompleteSliderSettings(
                pid_settings=pid_settings,
                gyro_filter_settings=gyro_settings,
                dterm_filter_settings=dterm_settings
            )
            
            print("✅ Successfully read slider settings")
            return slider_settings
            
        except Exception as e:
            print(f"❌ Error parsing slider settings: {e}")
            return None
    
    def set_slider_settings(self, settings: CompleteSliderSettings) -> bool:
        """
        Set slider settings on flight controller
        
        Args:
            settings: CompleteSliderSettings to apply
            
        Returns:
            True if successful, False otherwise
        """
        print("📤 Setting slider settings...")
        
        try:
            # Pack PID settings
            pid_data = struct.pack('<BBBBBBBBB',
                settings.pid_settings.simplified_pids_mode,
                settings.pid_settings.simplified_master_multiplier,
                settings.pid_settings.simplified_roll_pitch_ratio,
                settings.pid_settings.simplified_i_gain,
                settings.pid_settings.simplified_d_gain,
                settings.pid_settings.simplified_pi_gain,
                settings.pid_settings.simplified_d_max_gain,
                settings.pid_settings.simplified_feedforward_gain,
                settings.pid_settings.simplified_pitch_pi_gain
            )
            
            # Add 8 reserved bytes
            reserved_bytes = struct.pack('<II', 0, 0)
            
            # Pack D-term filter settings (simplified format)
            dterm_data = struct.pack('<B',
                settings.dterm_filter_settings.simplified_dterm_filter_multiplier
            )
            
            # Pack gyro filter settings (simplified format)
            gyro_data = struct.pack('<B',
                settings.gyro_filter_settings.simplified_gyro_filter_multiplier
            )
            
            # Combine all data
            message_data = pid_data + reserved_bytes + dterm_data + gyro_data
            
            # Send MSP_SET_SIMPLIFIED_TUNING command
            self.msp.send_message(MSPCodes.MSP_SET_SIMPLIFIED_TUNING, message_data, self._response_callback)
            response = self._wait_for_response()
            
            if response is not None:
                print("✅ Successfully set slider settings")
                return True
            else:
                print("❌ Failed to set slider settings")
                return False
                
        except Exception as e:
            print(f"❌ Error setting slider settings: {e}")
            return False
    
    def calculate_pid_from_sliders(self, pid_settings: SliderPidSettings) -> Optional[Dict[str, Any]]:
        """
        Calculate actual PID values from slider settings
        
        Args:
            pid_settings: SliderPidSettings to calculate from
            
        Returns:
            Dictionary with calculated PID values or None if failed
        """
        print("🧮 Calculating PID values from sliders...")
        
        try:
            # Pack slider PID settings
            data = struct.pack('<BBBBBBBBB',
                pid_settings.simplified_pids_mode,
                pid_settings.simplified_master_multiplier,
                pid_settings.simplified_roll_pitch_ratio,
                pid_settings.simplified_i_gain,
                pid_settings.simplified_d_gain,
                pid_settings.simplified_pi_gain,
                pid_settings.simplified_d_max_gain,
                pid_settings.simplified_feedforward_gain,
                pid_settings.simplified_pitch_pi_gain
            )
            
            # Add reserved bytes
            data += struct.pack('<II', 0, 0)
            
            # Send calculation request
            self.msp.send_message(MSPCodes.MSP_CALCULATE_SIMPLIFIED_PID, data, self._response_callback)
            response = self._wait_for_response()
            
            if not response:
                print("❌ Failed to calculate PID values")
                return None
            
            # Parse calculated PID values (Roll, Pitch, Yaw P/I/D/F values)
            if len(response) >= 36:  # 3 axes * 4 values * 3 bytes each
                pid_values = {}
                axes = ['roll', 'pitch', 'yaw']
                
                for i, axis in enumerate(axes):
                    offset = i * 12  # 4 values * 3 bytes each
                    p = struct.unpack('<I', response[offset:offset+3] + b'\x00')[0]
                    i_val = struct.unpack('<I', response[offset+3:offset+6] + b'\x00')[0]
                    d = struct.unpack('<I', response[offset+6:offset+9] + b'\x00')[0]
                    f = struct.unpack('<I', response[offset+9:offset+12] + b'\x00')[0]
                    
                    pid_values[axis] = {'P': p, 'I': i_val, 'D': d, 'F': f}
                
                print("✅ Successfully calculated PID values")
                return pid_values
            else:
                print("❌ Invalid PID calculation response")
                return None
                
        except Exception as e:
            print(f"❌ Error calculating PID values: {e}")
            return None
    
    def validate_slider_settings(self) -> Optional[Dict[str, bool]]:
        """
        Validate that current flight controller settings match slider calculations
        
        Returns:
            Dictionary with validation results for each component or None if failed
        """
        print("🔍 Validating slider settings...")
        
        self.msp.get_data(MSPCodes.MSP_VALIDATE_SIMPLIFIED_TUNING, self._response_callback)
        response = self._wait_for_response()
        
        if not response or len(response) < 3:
            print("❌ Failed to validate slider settings")
            return None
        
        try:
            # Parse validation results
            pid_match = bool(response[0])
            gyro_filter_match = bool(response[1])
            dterm_filter_match = bool(response[2])
            
            results = {
                'pid_match': pid_match,
                'gyro_filter_match': gyro_filter_match,
                'dterm_filter_match': dterm_filter_match,
                'all_match': pid_match and gyro_filter_match and dterm_filter_match
            }
            
            if results['all_match']:
                print("✅ All slider settings validated successfully")
            else:
                print("⚠️  Some slider settings don't match current configuration:")
                if not pid_match:
                    print("   - PID settings mismatch")
                if not gyro_filter_match:
                    print("   - Gyro filter settings mismatch") 
                if not dterm_filter_match:
                    print("   - D-term filter settings mismatch")
            
            return results
            
        except Exception as e:
            print(f"❌ Error validating slider settings: {e}")
            return None
    
    def print_slider_settings(self, settings: CompleteSliderSettings):
        """Print slider settings in a readable format"""
        print("\n" + "="*50)
        print("🎛️  BETAFLIGHT SLIDER SETTINGS")
        print("="*50)
        
        print(f"\n📊 PID Sliders:")
        print(f"   Mode: {settings.pid_settings.simplified_pids_mode} ({'OFF' if settings.pid_settings.simplified_pids_mode == 0 else 'RP' if settings.pid_settings.simplified_pids_mode == 1 else 'RPY'})")
        print(f"   Master Multiplier: {settings.pid_settings.simplified_master_multiplier}")
        print(f"   Roll/Pitch Ratio: {settings.pid_settings.simplified_roll_pitch_ratio}")
        print(f"   I Gain: {settings.pid_settings.simplified_i_gain}")
        print(f"   D Gain: {settings.pid_settings.simplified_d_gain}")
        print(f"   PI Gain: {settings.pid_settings.simplified_pi_gain}")
        print(f"   D Max Gain: {settings.pid_settings.simplified_d_max_gain}")
        print(f"   Feedforward Gain: {settings.pid_settings.simplified_feedforward_gain}")
        print(f"   Pitch PI Gain: {settings.pid_settings.simplified_pitch_pi_gain}")
        
        print(f"\n🔄 Gyro Filter Slider:")
        print(f"   Filter Multiplier: {settings.gyro_filter_settings.simplified_gyro_filter_multiplier}")
        
        print(f"\n⚡ D-term Filter Slider:")
        print(f"   Filter Multiplier: {settings.dterm_filter_settings.simplified_dterm_filter_multiplier}")
        
        print("="*50 + "\n")


def create_default_slider_settings() -> CompleteSliderSettings:
    """Create default slider settings (all at 100)"""
    return CompleteSliderSettings(
        pid_settings=SliderPidSettings(),
        gyro_filter_settings=SliderGyroFilterSettings(),
        dterm_filter_settings=SliderDtermFilterSettings()
    )


def create_conservative_slider_settings() -> CompleteSliderSettings:
    """Create conservative slider settings for stable flight"""
    return CompleteSliderSettings(
        pid_settings=SliderPidSettings(
            simplified_pids_mode=1,  # RP mode
            simplified_master_multiplier=80,
            simplified_roll_pitch_ratio=100,
            simplified_i_gain=80,
            simplified_d_gain=80,
            simplified_pi_gain=80,
            simplified_d_max_gain=80,
            simplified_feedforward_gain=80,
            simplified_pitch_pi_gain=100
        ),
        gyro_filter_settings=SliderGyroFilterSettings(
            simplified_gyro_filter_multiplier=80
        ),
        dterm_filter_settings=SliderDtermFilterSettings(
            simplified_dterm_filter_multiplier=80
        )
    )


def create_aggressive_slider_settings() -> CompleteSliderSettings:
    """Create aggressive slider settings for performance"""
    return CompleteSliderSettings(
        pid_settings=SliderPidSettings(
            simplified_pids_mode=2,  # RPY mode
            simplified_master_multiplier=120,
            simplified_roll_pitch_ratio=110,
            simplified_i_gain=120,
            simplified_d_gain=120,
            simplified_pi_gain=110,
            simplified_d_max_gain=120,
            simplified_feedforward_gain=110,
            simplified_pitch_pi_gain=110
        ),
        gyro_filter_settings=SliderGyroFilterSettings(
            simplified_gyro_filter_multiplier=120
        ),
        dterm_filter_settings=SliderDtermFilterSettings(
            simplified_dterm_filter_multiplier=120
        )
    )


if __name__ == "__main__":
    print("Betaflight Slider Helper Module")
    print("This module provides slider functionality for Betaflight flight controllers.")
    print("Import this module to use with your MSP connection.")
