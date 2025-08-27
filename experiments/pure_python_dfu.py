#!/usr/bin/env python3
"""
Pure Python DFU Implementation
Direct Intel HEX to DFU streaming without external dependencies
Based on USB DFU specification and Betaflight's hex parsing approach
"""

import usb.core
import usb.util
import struct
import time
import sys
from typing import Optional, Iterator, Tuple, List
from dataclasses import dataclass
from enum import IntEnum

# DFU Class-Specific Request Codes (USB DFU 1.1 Specification)
class DFURequest(IntEnum):
    DFU_DETACH = 0
    DFU_DNLOAD = 1
    DFU_UPLOAD = 2
    DFU_GETSTATUS = 3
    DFU_CLRSTATUS = 4
    DFU_GETSTATE = 5
    DFU_ABORT = 6

# DFU States (USB DFU 1.1 Specification)
class DFUState(IntEnum):
    appIDLE = 0
    appDETACH = 1
    dfuIDLE = 2
    dfuDNLOAD_SYNC = 3
    dfuDNBUSY = 4
    dfuDNLOAD_IDLE = 5
    dfuMANIFEST_SYNC = 6
    dfuMANIFEST = 7
    dfuMANIFEST_WAIT_RESET = 8
    dfuUPLOAD_IDLE = 9
    dfuERROR = 10

# DFU Status Codes
class DFUStatus(IntEnum):
    OK = 0x00
    errTARGET = 0x01
    errFILE = 0x02
    errWRITE = 0x03
    errERASE = 0x04
    errCHECK_ERASED = 0x05
    errPROG = 0x06
    errVERIFY = 0x07
    errADDRESS = 0x08
    errNOTDONE = 0x09
    errFIRMWARE = 0x0A
    errVENDOR = 0x0B
    errUSBR = 0x0C
    errPOR = 0x0D
    errUNKNOWN = 0x0E
    errSTALLEDPKT = 0x0F

@dataclass
class DFUStatusResponse:
    """DFU_GETSTATUS response structure"""
    status: int
    poll_timeout: int  # 24-bit value in milliseconds
    state: int
    string_index: int

@dataclass
class HexRecord:
    """Intel HEX record structure"""
    address: int
    record_type: int
    data: bytes
    
class HexRecordType(IntEnum):
    """Intel HEX record types"""
    DATA = 0x00
    END_OF_FILE = 0x01
    EXTENDED_SEGMENT_ADDRESS = 0x02
    START_SEGMENT_ADDRESS = 0x03
    EXTENDED_LINEAR_ADDRESS = 0x04
    START_LINEAR_ADDRESS = 0x05

class IntelHexStreamer:
    """Streaming Intel HEX parser - processes hex file line by line like Betaflight"""
    
    def __init__(self, hex_file_path: str):
        self.hex_file_path = hex_file_path
        self.base_address = 0
        self.total_bytes = 0
        self.min_address = 0xFFFFFFFF
        self.max_address = 0
        
    def _parse_hex_line(self, line: str) -> Optional[HexRecord]:
        """Parse a single Intel HEX line"""
        line = line.strip()
        if not line.startswith(':'):
            return None
            
        try:
            # Remove ':' and convert hex string to bytes
            hex_data = bytes.fromhex(line[1:])
            
            # Parse record structure
            byte_count = hex_data[0]
            address = struct.unpack('>H', hex_data[1:3])[0]  # Big-endian 16-bit
            record_type = hex_data[3]
            data = hex_data[4:4+byte_count]
            checksum = hex_data[4+byte_count]
            
            # Verify checksum
            calculated_checksum = (~sum(hex_data[:-1]) + 1) & 0xFF
            if checksum != calculated_checksum:
                raise ValueError(f"Checksum mismatch: {checksum:02X} != {calculated_checksum:02X}")
            
            return HexRecord(
                address=address,
                record_type=record_type,
                data=data
            )
            
        except (ValueError, IndexError) as e:
            raise ValueError(f"Invalid hex line: {line} - {e}")
    
    def _get_file_info(self) -> Tuple[int, int]:
        """Scan hex file to get address range and total size"""
        min_addr = 0xFFFFFFFF
        max_addr = 0
        total_bytes = 0
        base_addr = 0
        
        with open(self.hex_file_path, 'r') as f:
            for line in f:
                record = self._parse_hex_line(line)
                if not record:
                    continue
                    
                if record.record_type == HexRecordType.DATA:
                    full_address = base_addr + record.address
                    min_addr = min(min_addr, full_address)
                    max_addr = max(max_addr, full_address + len(record.data))
                    total_bytes += len(record.data)
                    
                elif record.record_type == HexRecordType.EXTENDED_LINEAR_ADDRESS:
                    # Upper 16 bits of 32-bit address
                    base_addr = struct.unpack('>H', record.data)[0] << 16
                    
                elif record.record_type == HexRecordType.END_OF_FILE:
                    break
        
        return min_addr, max_addr, total_bytes
    
    def stream_data_blocks(self, block_size: int = 2048) -> Iterator[Tuple[int, bytes]]:
        """Stream hex file as address/data blocks suitable for DFU transfer"""
        
        # Get file info first
        min_addr, max_addr, total_bytes = self._get_file_info()
        self.min_address = min_addr
        self.max_address = max_addr
        self.total_bytes = total_bytes
        
        print(f"Hex file info: {total_bytes} bytes, 0x{min_addr:08X} - 0x{max_addr:08X}")
        
        base_address = 0
        current_block_addr = None
        current_block_data = bytearray()
        
        with open(self.hex_file_path, 'r') as f:
            for line in f:
                record = self._parse_hex_line(line)
                if not record:
                    continue
                
                if record.record_type == HexRecordType.DATA:
                    full_address = base_address + record.address
                    
                    # Check if this data continues the current block
                    if (current_block_addr is not None and 
                        full_address == current_block_addr + len(current_block_data) and
                        len(current_block_data) + len(record.data) <= block_size):
                        # Append to current block
                        current_block_data.extend(record.data)
                    else:
                        # Yield current block if it exists
                        if current_block_addr is not None:
                            yield current_block_addr, bytes(current_block_data)
                        
                        # Start new block
                        current_block_addr = full_address
                        current_block_data = bytearray(record.data)
                
                elif record.record_type == HexRecordType.EXTENDED_LINEAR_ADDRESS:
                    # Update base address for 32-bit addressing
                    base_address = struct.unpack('>H', record.data)[0] << 16
                
                elif record.record_type == HexRecordType.END_OF_FILE:
                    # Yield final block
                    if current_block_addr is not None:
                        yield current_block_addr, bytes(current_block_data)
                    break
        
        # Ensure final block is yielded
        if current_block_addr is not None and current_block_data:
            yield current_block_addr, bytes(current_block_data)

class PurePythonDFU:
    """Pure Python DFU implementation using pyusb"""
    
    # STM32 DFU Vendor/Product IDs
    STM32_DFU_VID = 0x0483
    STM32_DFU_PID = 0xDF11
    
    def __init__(self, transfer_size: int = 2048):
        self.device: Optional[usb.core.Device] = None
        self.transfer_size = transfer_size
        self.interface = 0
        self.alt_setting = 0
        
    def find_dfu_device(self) -> bool:
        """Find and open DFU device"""
        try:
            # Find STM32 DFU device
            self.device = usb.core.find(
                idVendor=self.STM32_DFU_VID,
                idProduct=self.STM32_DFU_PID
            )
            
            if self.device is None:
                print("No STM32 DFU device found (VID:0483, PID:DF11)")
                return False
            
            print(f"Found STM32 DFU device")
            
            # Use default DFU interface settings (interface 0, alt setting 0 = internal flash)
            self.interface = 0
            self.alt_setting = 0
            
            print(f"Using DFU interface {self.interface}, alt setting {self.alt_setting} (Internal Flash)")
            
            return True
            
        except Exception as e:
            print(f"Error finding DFU device: {e}")
            return False
    
    def get_status(self) -> Optional[DFUStatusResponse]:
        """Get DFU status via DFU_GETSTATUS request"""
        try:
            # DFU_GETSTATUS request
            response = self.device.ctrl_transfer(
                bmRequestType=usb.util.build_request_type(
                    usb.util.CTRL_IN,
                    usb.util.CTRL_TYPE_CLASS,
                    usb.util.CTRL_RECIPIENT_INTERFACE
                ),
                bRequest=DFURequest.DFU_GETSTATUS,
                wValue=0,
                wIndex=self.interface,
                data_or_wLength=6,
                timeout=5000  # 5 second timeout
            )
            
            if len(response) != 6:
                print(f"Invalid DFU status response length: {len(response)}")
                return None
            
            # Parse response: [status, poll_timeout_low, poll_timeout_mid, poll_timeout_high, state, string_index]
            poll_timeout = response[1] | (response[2] << 8) | (response[3] << 16)
            
            status_resp = DFUStatusResponse(
                status=response[0],
                poll_timeout=poll_timeout,
                state=response[4],
                string_index=response[5]
            )
            
            print(f"DFU Status: state={DFUState(status_resp.state).name}, status={status_resp.status}, timeout={status_resp.poll_timeout}ms")
            return status_resp
            
        except usb.core.USBTimeoutError:
            print("Timeout getting DFU status")
            return None
        except usb.core.USBError as e:
            print(f"Error getting DFU status: {e}")
            return None
    
    def clear_status(self) -> bool:
        """Clear DFU status via DFU_CLRSTATUS request"""
        try:
            self.device.ctrl_transfer(
                bmRequestType=usb.util.build_request_type(
                    usb.util.CTRL_OUT,
                    usb.util.CTRL_TYPE_CLASS,
                    usb.util.CTRL_RECIPIENT_INTERFACE
                ),
                bRequest=DFURequest.DFU_CLRSTATUS,
                wValue=0,
                wIndex=self.interface
            )
            return True
            
        except usb.core.USBError as e:
            print(f"Error clearing DFU status: {e}")
            return False
    
    def abort(self) -> bool:
        """Abort DFU operation via DFU_ABORT request"""
        try:
            self.device.ctrl_transfer(
                bmRequestType=usb.util.build_request_type(
                    usb.util.CTRL_OUT,
                    usb.util.CTRL_TYPE_CLASS,
                    usb.util.CTRL_RECIPIENT_INTERFACE
                ),
                bRequest=DFURequest.DFU_ABORT,
                wValue=0,
                wIndex=self.interface
            )
            return True
            
        except usb.core.USBError as e:
            print(f"Error aborting DFU: {e}")
            return False
    
    def download_block(self, block_num: int, data: bytes) -> bool:
        """Download a data block via DFU_DNLOAD request"""
        try:
            print(f"Sending DFU_DNLOAD: block={block_num}, size={len(data)}, interface={self.interface}")
            
            bytes_sent = self.device.ctrl_transfer(
                bmRequestType=usb.util.build_request_type(
                    usb.util.CTRL_OUT,
                    usb.util.CTRL_TYPE_CLASS,
                    usb.util.CTRL_RECIPIENT_INTERFACE
                ),
                bRequest=DFURequest.DFU_DNLOAD,
                wValue=block_num,
                wIndex=self.interface,
                data_or_wLength=data,
                timeout=5000
            )
            
            print(f"DFU_DNLOAD sent: {bytes_sent} bytes")
            return True
            
        except usb.core.USBError as e:
            print(f"Error downloading block {block_num}: {e}")
            return False
    
    def reset_to_idle(self) -> bool:
        """Reset DFU device to idle state"""
        print("Resetting DFU device to idle state...")
        
        # Try to abort any ongoing operation
        self.abort()
        time.sleep(0.1)
        
        # Clear any error status
        self.clear_status()
        time.sleep(0.1)
        
        # Check if we're now in idle state
        status = self.get_status()
        if status and status.state == DFUState.dfuIDLE:
            print("Device successfully reset to idle state")
            return True
        
        # If still in error state, try clearing again
        if status and status.state == DFUState.dfuERROR:
            print("Device in error state, clearing...")
            self.clear_status()
            time.sleep(0.5)
            
            status = self.get_status()
            if status and status.state == DFUState.dfuIDLE:
                print("Device successfully cleared to idle state")
                return True
        
        print(f"Could not reset device to idle state, current state: {status.state if status else 'unknown'}")
        return False
    
    def wait_for_state(self, target_state: DFUState, timeout_seconds: float = 30.0) -> bool:
        """Wait for DFU device to reach target state"""
        start_time = time.time()
        consecutive_same_state = 0
        last_state = None
        
        while time.time() - start_time < timeout_seconds:
            status = self.get_status()
            if not status:
                print("Failed to get status while waiting")
                return False
            
            if status.state == target_state:
                print(f"Reached target state: {target_state.name}")
                return True
            
            if status.state == DFUState.dfuERROR:
                print(f"DFU error state, status code: {status.status}")
                # Try to recover from error
                if not self.reset_to_idle():
                    return False
                # Continue waiting if we successfully reset
            
            # Detect if we're stuck in the same state
            if status.state == last_state:
                consecutive_same_state += 1
                if consecutive_same_state > 50:  # Stuck for too long
                    print(f"Stuck in state {DFUState(status.state).name} for too long")
                    return False
            else:
                consecutive_same_state = 0
                last_state = status.state
            
            # Wait for poll timeout if device is busy
            if status.poll_timeout > 0:
                sleep_time = min(status.poll_timeout / 1000.0, 1.0)  # Cap at 1 second
                time.sleep(sleep_time)
            else:
                time.sleep(0.05)  # Longer delay to avoid spam
        
        print(f"Timeout waiting for state {target_state.name} (current: {DFUState(status.state).name if status else 'unknown'})")
        return False
    
    def flash_hex_file(self, hex_file_path: str, base_address: int = 0x08000000) -> bool:
        """Flash Intel HEX file via streaming DFU"""
        
        print(f"Attempting to flash {hex_file_path}")
        
        if not self.find_dfu_device():
            print("No DFU device found")
            return False
        
        # Get initial device status
        initial_status = self.get_status()
        if not initial_status:
            print("Could not get initial device status")
            return False
        
        # Reset to idle state if needed
        if initial_status.state != DFUState.dfuIDLE:
            print(f"Device not in idle state (current: {DFUState(initial_status.state).name})")
            if not self.reset_to_idle():
                print("Failed to reset device to idle state")
                return False
        else:
            print("Device already in dfuIDLE state")
        
        try:
            # Stream hex file
            hex_streamer = IntelHexStreamer(hex_file_path)
            block_num = 0
            total_bytes = 0
            start_time = time.time()
            
            print(f"Starting DFU flash of {hex_file_path}")
            
            for address, data in hex_streamer.stream_data_blocks(self.transfer_size):
                print(f"\nBlock {block_num}: 0x{address:08X} ({len(data)} bytes)")
                
                # Download block
                if not self.download_block(block_num, data):
                    print(f"Failed to download block {block_num}")
                    return False
                
                # For first block, expect dfuDNLOAD_SYNC -> dfuDNBUSY -> dfuDNLOAD_IDLE
                # For subsequent blocks, should go directly to dfuDNLOAD_IDLE
                if block_num == 0:
                    print("Waiting for first block sync...")
                    # First try dfuDNLOAD_SYNC
                    if self.wait_for_state(DFUState.dfuDNLOAD_SYNC, timeout_seconds=2.0):
                        print("Got dfuDNLOAD_SYNC, waiting for completion...")
                    
                # Wait for download completion
                if not self.wait_for_state(DFUState.dfuDNLOAD_IDLE, timeout_seconds=5.0):
                    print(f"Timeout waiting for block {block_num} completion")
                    return False
                
                total_bytes += len(data)
                block_num += 1
                
                # Progress indicator every 5 blocks
                if block_num % 5 == 0:
                    elapsed = time.time() - start_time
                    rate = total_bytes / elapsed if elapsed > 0 else 0
                    print(f"Progress: {total_bytes} bytes in {elapsed:.1f}s ({rate:.0f} bytes/s)")
            
            # Send empty block to signal end of download
            print("Sending end-of-download signal...")
            if not self.download_block(block_num, b''):
                print("Failed to send end-of-download signal")
                return False
            
            # Wait for manifest phase
            print("Waiting for manifest phase...")
            if not self.wait_for_state(DFUState.dfuMANIFEST_WAIT_RESET, timeout_seconds=15.0):
                # Some devices go directly to IDLE after manifest
                if self.wait_for_state(DFUState.dfuIDLE, timeout_seconds=5.0):
                    print("Device returned to idle state after manifest")
                else:
                    print("Warning: Manifest phase timeout, but flash may have succeeded")
            
            elapsed_total = time.time() - start_time
            avg_rate = total_bytes / elapsed_total if elapsed_total > 0 else 0
            print(f"DFU flash completed! {total_bytes} bytes in {elapsed_total:.1f}s ({avg_rate:.0f} bytes/s)")
            return True
            
        except Exception as e:
            print(f"Error during DFU flash: {e}")
            import traceback
            traceback.print_exc()
            return False
        
        finally:
            # Clean up - don't release interface as it may cause issues
            pass

def main():
    """Test the pure Python DFU implementation"""
    if len(sys.argv) != 2:
        print("Usage: python pure_python_dfu.py <hex_file>")
        sys.exit(1)
    
    hex_file = sys.argv[1]
    
    # Create DFU flasher
    dfu = PurePythonDFU(transfer_size=2048)
    
    # Flash hex file
    success = dfu.flash_hex_file(hex_file)
    
    if success:
        print("Flash completed successfully!")
        sys.exit(0)
    else:
        print("Flash failed!")
        sys.exit(1)

if __name__ == "__main__":
    main()
