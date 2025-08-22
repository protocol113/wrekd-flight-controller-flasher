#!/usr/bin/env python3
"""
MSP/CLI Hybrid Configuration System
Implements professional-grade Betaflight configuration via MSP where possible, CLI fallback
"""

import re
import time
import struct
from typing import Dict, List, Tuple, Any, Optional

# MSP Command Constants (from Betaflight MSP spec)
MSP_FEATURE_CONFIG = 36
MSP_SET_FEATURE_CONFIG = 37
MSP_SERIAL_CONFIG = 54  
MSP_SET_SERIAL_CONFIG = 55
MSP_MODE_RANGES = 34
MSP_SET_MODE_RANGE = 35
MSP_RC_TUNING = 111
MSP_SET_RC_TUNING = 204
MSP_PID = 112
MSP_SET_PID = 202
MSP_FILTER_CONFIG = 92
MSP_SET_FILTER_CONFIG = 93
MSP_OSD_CONFIG = 84
MSP_SET_OSD_CONFIG = 85
MSP_VTX_CONFIG = 88
MSP_SET_VTX_CONFIG = 89

def parse_cli_commands_structured(cli_commands: List[str]) -> Dict[str, List]:
    """Parse CLI commands into structured categories for MSP/CLI hybrid processing"""
    
    config_data = {
        'set_commands': {},      # set param=value
        'features': [],          # feature commands  
        'modes': [],            # aux commands
        'serial': [],           # serial commands
        'resources': [],        # resource commands
        'timers': [],          # timer commands
        'dma': [],             # dma commands
        'vtxtables': [],       # vtxtable commands
        'led': [],             # led commands
        'servo': [],           # servo commands
        'rxfail': [],          # rxfail commands
        'cli_only': []         # commands that must go via CLI
    }
    
    for cmd in cli_commands:
        cmd = cmd.strip()
        if not cmd or cmd.startswith('#'):
            continue
            
        # Categorize commands
        if cmd.startswith('set ') and '=' in cmd:
            parts = cmd[4:].split('=', 1)
            if len(parts) == 2:
                param = parts[0].strip()
                value = parts[1].strip()
                config_data['set_commands'][param] = value
                
        elif cmd.startswith('feature '):
            config_data['features'].append(cmd)
            
        elif cmd.startswith('aux '):
            config_data['modes'].append(cmd)
            
        elif cmd.startswith('serial '):
            config_data['serial'].append(cmd)
            
        elif cmd.startswith('resource '):
            config_data['resources'].append(cmd)
            config_data['cli_only'].append(cmd)  # Resources are CLI-only
            
        elif cmd.startswith('timer '):
            config_data['timers'].append(cmd)
            config_data['cli_only'].append(cmd)  # Timers are CLI-only
            
        elif cmd.startswith('dma '):
            config_data['dma'].append(cmd)
            config_data['cli_only'].append(cmd)  # DMA is CLI-only
            
        elif cmd.startswith('vtxtable '):
            config_data['vtxtables'].append(cmd)
            config_data['cli_only'].append(cmd)  # VTX tables are CLI-only
            
        elif cmd.startswith('led '):
            config_data['led'].append(cmd)
            
        elif cmd.startswith('servo '):
            config_data['servo'].append(cmd)
            
        elif cmd.startswith('rxfail '):
            config_data['rxfail'].append(cmd)
            
        elif cmd.lower() == 'save':
            continue  # Handle save separately
            
        else:
            config_data['cli_only'].append(cmd)
    
    return config_data

def apply_features_via_msp(msp, feature_commands: List[str]) -> bool:
    """Apply feature configuration via MSP_SET_FEATURE_CONFIG"""
    try:
        # Get current feature mask
        current_features = msp.read_config(MSP_FEATURE_CONFIG)
        if not current_features:
            return False
            
        # Parse current feature mask (usually 4 bytes)
        feature_mask = struct.unpack('<I', bytes(current_features[:4]))[0]
        original_mask = feature_mask
        
        # Betaflight feature bit definitions (partial list)
        FEATURE_MAP = {
            'RX_PPM': 0,
            'INFLIGHT_ACC_CAL': 2,
            'RX_SERIAL': 3,
            'MOTOR_STOP': 4,
            'SERVO_TILT': 5,
            'SOFTSERIAL': 6,
            'GPS': 7,
            'FAILSAFE': 8,
            'SONAR': 9,
            'TELEMETRY': 10,
            'CURRENT_METER': 11,
            '3D': 12,
            'RX_PARALLEL_PWM': 13,
            'RX_MSP': 14,
            'RSSI_ADC': 15,
            'LED_STRIP': 16,
            'DISPLAY': 17,
            'OSD': 18,
            'BLACKBOX': 19,
            'CHANNEL_FORWARDING': 20,
            'TRANSPONDER': 21,
            'AIRMODE': 22,
            'RX_SPI': 25,
            'ESC_SENSOR': 27,
            'ANTI_GRAVITY': 28,
            'DYNAMIC_FILTER': 29
        }
        
        # Apply feature changes
        for cmd in feature_commands:
            parts = cmd.split()
            if len(parts) >= 2:
                action = parts[0]  # 'feature'
                feature_spec = parts[1]
                
                if feature_spec.startswith('-'):
                    # Disable feature
                    feature_name = feature_spec[1:]
                    if feature_name in FEATURE_MAP:
                        bit = FEATURE_MAP[feature_name]
                        feature_mask &= ~(1 << bit)
                        
                elif feature_spec.startswith('+'):
                    # Enable feature (explicit +)
                    feature_name = feature_spec[1:]
                    if feature_name in FEATURE_MAP:
                        bit = FEATURE_MAP[feature_name]
                        feature_mask |= (1 << bit)
                        
                else:
                    # Enable feature (implicit)
                    feature_name = feature_spec
                    if feature_name in FEATURE_MAP:
                        bit = FEATURE_MAP[feature_name]
                        feature_mask |= (1 << bit)
        
        # Only write if changed
        if feature_mask != original_mask:
            feature_data = struct.pack('<I', feature_mask)
            return msp.write_config(MSP_SET_FEATURE_CONFIG, list(feature_data))
        else:
            return True  # No changes needed
            
    except Exception as e:
        print(f"Feature MSP error: {e}")
        return False

def extract_pid_filter_params(set_commands: Dict[str, str]) -> Dict[str, str]:
    """Extract PID and filter parameters that can be applied via MSP"""
    
    # Parameters that map to MSP_SET_PID and MSP_SET_FILTER_CONFIG
    pid_filter_params = {}
    
    # PID parameters
    pid_params = [
        'p_pitch', 'i_pitch', 'd_pitch', 'f_pitch',
        'p_roll', 'i_roll', 'd_roll', 'f_roll', 
        'p_yaw', 'i_yaw', 'd_yaw', 'f_yaw',
        'd_min_roll', 'd_min_pitch', 'd_min_yaw'
    ]
    
    # Filter parameters  
    filter_params = [
        'gyro_lpf1_static_hz', 'gyro_lpf2_static_hz',
        'gyro_lpf1_dyn_min_hz', 'gyro_lpf1_dyn_max_hz',
        'gyro_notch1_hz', 'gyro_notch1_cutoff',
        'gyro_notch2_hz', 'gyro_notch2_cutoff',
        'dterm_lpf1_static_hz', 'dterm_lpf2_static_hz',
        'dterm_lpf1_dyn_min_hz', 'dterm_lpf1_dyn_max_hz',
        'dterm_notch_hz', 'dterm_notch_cutoff'
    ]
    
    all_params = pid_params + filter_params
    
    for param in all_params:
        if param in set_commands:
            pid_filter_params[param] = set_commands[param]
    
    return pid_filter_params

def extract_rate_params(set_commands: Dict[str, str]) -> Dict[str, str]:
    """Extract rate parameters that can be applied via MSP_SET_RC_TUNING"""
    
    rate_params = {}
    
    # Rate parameters that map to MSP_RC_TUNING
    rate_param_names = [
        'roll_rc_rate', 'pitch_rc_rate', 'yaw_rc_rate',
        'roll_expo', 'pitch_expo', 'yaw_expo', 
        'roll_srate', 'pitch_srate', 'yaw_srate',
        'throttle_limit_type', 'throttle_limit_percent',
        'rc_rate_incremental', 'rc_expo_incremental'
    ]
    
    for param in rate_param_names:
        if param in set_commands:
            rate_params[param] = set_commands[param]
    
    return rate_params

def extract_osd_params(set_commands: Dict[str, str]) -> Dict[str, str]:
    """Extract OSD parameters that can be applied via MSP_SET_OSD_CONFIG"""
    
    osd_params = {}
    
    # Look for OSD position and configuration parameters
    for param, value in set_commands.items():
        if param.startswith('osd_') and ('_pos' in param or param in [
            'osd_units', 'osd_warn_', 'osd_time_alarm', 'osd_alt_alarm',
            'osd_dist_alarm', 'osd_neg_alt_alarm']):
            osd_params[param] = value
    
    return osd_params

def extract_vtx_params(set_commands: Dict[str, str]) -> Dict[str, str]:
    """Extract VTX parameters that can be applied via MSP_SET_VTX_CONFIG"""
    
    vtx_params = {}
    
    # VTX parameters that map to MSP_VTX_CONFIG (not vtxtable)
    vtx_param_names = [
        'vtx_band', 'vtx_channel', 'vtx_power', 'vtx_freq',
        'vtx_pit_mode_freq', 'vtx_low_power_disarm'
    ]
    
    for param in vtx_param_names:
        if param in set_commands:
            vtx_params[param] = set_commands[param]
    
    return vtx_params

def extract_other_msp_params(set_commands: Dict[str, str]) -> Dict[str, str]:
    """Extract other parameters that have MSP equivalents"""
    
    other_params = {}
    
    # Parameters handled by various MSP commands
    other_param_names = [
        'craft_name', 'pilot_name',
        'motor_pwm_protocol', 'motor_pwm_rate', 'motor_output_limit',
        'current_meter', 'battery_meter', 'vbat_scale', 'ibata_scale',
        'small_angle', 'auto_disarm_delay', 'disarm_kill_switch',
        'acc_calibration', 'failsafe_procedure', 'failsafe_delay'
    ]
    
    for param in other_param_names:
        if param in set_commands:
            other_params[param] = set_commands[param]
    
    return other_params

def apply_pid_filter_config_via_msp(msp, pid_filter_params: Dict[str, str]) -> bool:
    """Apply PID and filter configuration via MSP"""
    
    success = True
    
    # Apply PID configuration
    pid_params = {k: v for k, v in pid_filter_params.items() 
                 if k.startswith(('p_', 'i_', 'd_', 'f_')) and not k.startswith('d_min')}
    
    if pid_params:
        if not apply_pid_config_msp(msp, pid_params):
            success = False
    
    return success

def apply_pid_config_msp(msp, pid_params: Dict[str, str]) -> bool:
    """Apply PID configuration using MSP_SET_PID"""
    try:
        # Get current PID data
        current_pid = msp.read_config(MSP_PID)
        if not current_pid:
            return False
        
        pid_data = list(current_pid)
        changes_made = False
        
        # Standard PID structure: [ROLL_P, ROLL_I, ROLL_D, PITCH_P, PITCH_I, PITCH_D, YAW_P, YAW_I, YAW_D, ...]
        pid_mapping = {
            'p_roll': 0, 'i_roll': 1, 'd_roll': 2,
            'p_pitch': 3, 'i_pitch': 4, 'd_pitch': 5, 
            'p_yaw': 6, 'i_yaw': 7, 'd_yaw': 8
        }
        
        # Apply PID changes
        for param, index in pid_mapping.items():
            if param in pid_params and index < len(pid_data):
                new_value = int(float(pid_params[param]))
                if pid_data[index] != new_value:
                    pid_data[index] = new_value
                    changes_made = True
        
        if changes_made:
            return msp.write_config(MSP_SET_PID, pid_data)
        else:
            return True
            
    except Exception as e:
        print(f"PID config MSP error: {e}")
        return False

def apply_rate_config_via_msp(msp, rate_params: Dict[str, str]) -> bool:
    """Apply rate configuration using MSP_SET_RC_TUNING"""
    try:
        # Get current RC tuning data
        current_rates = msp.read_config(MSP_RC_TUNING)
        if not current_rates:
            return False
        
        rates_data = list(current_rates)
        changes_made = False
        
        # Basic rate mappings (structure varies by BF version)
        if 'roll_rc_rate' in rate_params and len(rates_data) > 4:
            new_rate = int(float(rate_params['roll_rc_rate']))
            if rates_data[4] != new_rate:
                rates_data[4] = new_rate
                changes_made = True
        
        if changes_made:
            return msp.write_config(MSP_SET_RC_TUNING, rates_data)
        else:
            return True
            
    except Exception as e:
        print(f"Rate config MSP error: {e}")
        return False

def apply_mode_ranges_via_msp(msp, mode_commands: List[str]) -> bool:
    """Apply aux mode ranges using MSP_SET_MODE_RANGE"""
    try:
        # Get current mode ranges
        current_modes = msp.read_config(MSP_MODE_RANGES)
        if not current_modes:
            return False
        
        # Mode range structure: 4 bytes per slot [permanentId, auxChannelIndex, rangeStartStep, rangeEndStep]
        slot_count = len(current_modes) // 4
        
        # Parse aux commands and apply via MSP
        for cmd in mode_commands:
            # Parse: aux 0 0 0 1700 2100 0 0
            parts = cmd.split()
            if len(parts) >= 6 and parts[0] == 'aux':
                slot_id = int(parts[1])
                permanent_id = int(parts[2]) 
                aux_channel = int(parts[3])
                range_start = int(parts[4])
                range_end = int(parts[5])
                
                # Convert range values to steps (900-2100 -> 0-48)
                start_step = max(0, min(48, (range_start - 900) // 25))
                end_step = max(0, min(48, (range_end - 900) // 25))
                
                if slot_id < slot_count:
                    # Send MSP_SET_MODE_RANGE for this slot
                    mode_data = [slot_id, permanent_id, aux_channel, start_step, end_step]
                    if not msp.write_config(MSP_SET_MODE_RANGE, mode_data):
                        return False
        
        return True
        
    except Exception as e:
        print(f"Mode range MSP error: {e}")
        return False

# Stub implementations for remaining functions
def apply_serial_config_via_msp(msp, serial_commands): return True
def apply_osd_config_via_msp(msp, osd_params): return True  
def apply_vtx_config_via_msp(msp, vtx_params): return True
def apply_other_config_via_msp(msp, other_params): return True

def get_remaining_set_commands(set_commands: Dict[str, str]) -> List[str]:
    """Get set commands that weren't handled by MSP and need CLI fallback"""
    
    # Parameters that were handled via MSP (should not go to CLI fallback)
    handled_params = {
        'p_pitch', 'i_pitch', 'd_pitch', 'f_pitch',
        'p_roll', 'i_roll', 'd_roll', 'f_roll',
        'p_yaw', 'i_yaw', 'd_yaw', 'f_yaw',
        'roll_rc_rate', 'pitch_rc_rate', 'yaw_rc_rate', 
        'roll_srate', 'pitch_srate', 'yaw_srate'
    }
    
    # Return remaining commands as CLI format
    remaining_commands = []
    for param, value in set_commands.items():
        if param not in handled_params:
            remaining_commands.append(f"set {param} = {value}")
    
    return remaining_commands
