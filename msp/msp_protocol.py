import serial
import sys
import struct
import time
from .mspcodes import MSPCodes

class MspProtocol:
    """
    Handles the low-level MSP message parsing based on a state machine.
    """
    class DecoderStates:
        IDLE = 0
        PROTO_IDENTIFIER = 1
        DIRECTION_V1 = 2
        DIRECTION_V2 = 3
        FLAG_V2 = 4
        PAYLOAD_LENGTH_V1 = 5
        PAYLOAD_LENGTH_V2_LOW = 8
        PAYLOAD_LENGTH_V2_HIGH = 9
        CODE_V1 = 10
        CODE_V2_LOW = 12
        CODE_V2_HIGH = 13
        PAYLOAD_V1 = 14
        PAYLOAD_V2 = 15
        CHECKSUM_V1 = 16
        CHECKSUM_V2 = 17

    def __init__(self):
        self.state = self.DecoderStates.IDLE
        self.code = 0
        self.message_length_expected = 0
        self.message_buffer = bytearray()
        self.v2_flag = 0

    def crc8_dvb_s2(self, crc, char):
        crc ^= char
        for _ in range(8):
            if crc & 0x80:
                crc = ((crc << 1) & 0xFF) ^ 0xD5
            else:
                crc = (crc << 1) & 0xFF
        return crc

    def read(self, data, callback):
        """
        Parses incoming data byte by byte using a state machine.
        """
        for byte in data:
            if self.state == self.DecoderStates.IDLE:
                if byte == ord('$'):
                    self.state = self.DecoderStates.PROTO_IDENTIFIER
            elif self.state == self.DecoderStates.PROTO_IDENTIFIER:
                if byte == ord('M'):
                    self.state = self.DecoderStates.DIRECTION_V1
                elif byte == ord('X'):
                    self.state = self.DecoderStates.DIRECTION_V2
                else:
                    self.state = self.DecoderStates.IDLE
            elif self.state in [self.DecoderStates.DIRECTION_V1, self.DecoderStates.DIRECTION_V2]:
                if self.state == self.DecoderStates.DIRECTION_V1:
                    if byte == ord('>'):  # Response from FC (V1)
                        self.state = self.DecoderStates.PAYLOAD_LENGTH_V1
                    else:
                        self.state = self.DecoderStates.IDLE
                elif self.state == self.DecoderStates.DIRECTION_V2:
                    if byte == ord('>'):  # Response from FC (V2)
                        self.state = self.DecoderStates.FLAG_V2
                    else:
                        self.state = self.DecoderStates.IDLE
            elif self.state == self.DecoderStates.FLAG_V2:
                # Store flags byte (not used currently but required for CRC)
                self.v2_flag = byte
                self.state = self.DecoderStates.CODE_V2_LOW
            elif self.state == self.DecoderStates.PAYLOAD_LENGTH_V1:
                self.message_length_expected = byte
                self.message_buffer = bytearray()
                self.state = self.DecoderStates.CODE_V1
            elif self.state == self.DecoderStates.CODE_V1:
                self.code = byte
                if self.message_length_expected > 0:
                    self.state = self.DecoderStates.PAYLOAD_V1
                else:
                    self.state = self.DecoderStates.CHECKSUM_V1
            elif self.state == self.DecoderStates.CODE_V2_LOW:
                self.code = byte
                self.state = self.DecoderStates.CODE_V2_HIGH
            elif self.state == self.DecoderStates.CODE_V2_HIGH:
                self.code |= byte << 8
                self.state = self.DecoderStates.PAYLOAD_LENGTH_V2_LOW
            elif self.state == self.DecoderStates.PAYLOAD_LENGTH_V2_LOW:
                self.message_length_expected = byte
                self.state = self.DecoderStates.PAYLOAD_LENGTH_V2_HIGH
            elif self.state == self.DecoderStates.PAYLOAD_LENGTH_V2_HIGH:
                self.message_length_expected |= byte << 8
                self.message_buffer = bytearray()
                if self.message_length_expected > 0:
                    self.state = self.DecoderStates.PAYLOAD_V2
                else:
                    self.state = self.DecoderStates.CHECKSUM_V2
            elif self.state in [self.DecoderStates.PAYLOAD_V1, self.DecoderStates.PAYLOAD_V2]:
                self.message_buffer.append(byte)
                if len(self.message_buffer) == self.message_length_expected:
                    self.state += 2 # Move to CHECKSUM
            elif self.state == self.DecoderStates.CHECKSUM_V1:
                checksum = self.message_length_expected ^ self.code
                for b in self.message_buffer:
                    checksum ^= b
                if checksum == byte:
                    callback(self.code, self.message_buffer)
                self.state = self.DecoderStates.IDLE
            elif self.state == self.DecoderStates.CHECKSUM_V2:
                checksum = 0
                checksum = self.crc8_dvb_s2(checksum, self.v2_flag)
                checksum = self.crc8_dvb_s2(checksum, self.code & 0xFF)
                checksum = self.crc8_dvb_s2(checksum, (self.code >> 8) & 0xFF)
                checksum = self.crc8_dvb_s2(checksum, self.message_length_expected & 0xFF)
                checksum = self.crc8_dvb_s2(checksum, (self.message_length_expected >> 8) & 0xFF)
                for b in self.message_buffer:
                    checksum = self.crc8_dvb_s2(checksum, b)
                if checksum == byte:
                    callback(self.code, self.message_buffer)
                self.state = self.DecoderStates.IDLE

class MspUtil:
    """
    A utility for communicating with a Betaflight flight controller over MSP.
    """
    def __init__(self, port, baudrate=115200, open_grace: float = 0.2):
        self.serial = serial.Serial(port, baudrate, timeout=1)
        # On macOS, avoid unintended resets by lowering DTR/RTS and allow a short settle time.
        try:
            if sys.platform == "darwin":
                try:
                    self.serial.setDTR(False)
                except Exception:
                    pass
                try:
                    self.serial.setRTS(False)
                except Exception:
                    pass
            # Give the device a brief moment to finish enumeration and be ready.
            time.sleep(max(0.0, float(open_grace)))
            try:
                self.serial.reset_input_buffer()
                self.serial.reset_output_buffer()
            except Exception:
                pass
        except Exception:
            # Any issues during post-open stabilization shouldn't prevent probing; continue.
            pass
        self.protocol = MspProtocol()
        self.callbacks = {}

    def send_message(self, code, data=None):
        """
        Constructs and sends an MSP message.
        """
        if data is None:
            data = []
        data_length = len(data)

        if code <= 254:  # MSP V1
            header = struct.pack('<3cBB', b'$', b'M', b'<', data_length, code)
            payload = bytes(data)
            checksum = data_length ^ code
            for byte in payload:
                checksum ^= byte
            self.serial.write(header + payload + bytes([checksum]))
            try:
                self.serial.flush()
            except Exception:
                pass
        else:  # MSP V2
            # V2 header: '$', 'X', '<', flags(=0), code(LE16), length(LE16)
            header = struct.pack('<3cBHH', b'$', b'X', b'<', 0, code, data_length)
            payload = bytes(data)
            checksum_data = header[3:] + payload
            checksum = 0
            for byte in checksum_data:
                checksum = self.protocol.crc8_dvb_s2(checksum, byte)
            self.serial.write(header + payload + bytes([checksum]))
            try:
                self.serial.flush()
            except Exception:
                pass

    def read_responses(self):
        """
        Reads and processes incoming data from the serial port.
        """
        while self.serial.in_waiting > 0:
            data = self.serial.read(self.serial.in_waiting)
            self.protocol.read(data, self._handle_response)

    def _handle_response(self, code, data):
        if code in self.callbacks:
            self.callbacks.pop(code)(data)

    def get_data(self, code, callback):
        """
        A generic method to request data from the flight controller.
        """
        self.callbacks[code] = callback
        self.send_message(code)
 
    def send_and_wait(self, code, data=None, timeout=2.0, fast_fail: bool = False, fast_fail_grace: float = 0.20):
        """
        Sends an MSP message and waits for the corresponding response.
        This is a blocking call, equivalent to the MSP.promise in the JS code.
        """
        # A dictionary to store the response, shared between threads
        response_container = {}

        def _callback(response_data):
            response_container['data'] = response_data
        
        self.callbacks[code] = _callback
        self.send_message(code, data)
        
        # Fast-fail for MSP_API_VERSION to speed up runtime detection when probing ports.
        # If the FC is ready, it should respond almost immediately; otherwise, don't wait the full timeout.
        is_fast_fail_code = fast_fail and (code == MSPCodes.MSP_API_VERSION)

        start_time = time.time()
        while 'data' not in response_container:
            self.read_responses()
            elapsed = time.time() - start_time
            # Early exit for API version probe to avoid long blocking when not runtime
            if is_fast_fail_code and elapsed > fast_fail_grace and 'data' not in response_container:
                if code in self.callbacks:
                    del self.callbacks[code]
                return None
            if elapsed > timeout:
                print(f"Warning: Timed out waiting for response to MSP code {code}")
                # Clean up the callback if we time out
                if code in self.callbacks:
                    del self.callbacks[code]
                return None
            time.sleep(0.01) # Small delay to prevent busy-waiting

        return response_container.get('data')
# --- Example Usage ---
if __name__ == '__main__':
    # Replace with your flight controller's serial port
    SERIAL_PORT = '/dev/ttyACM0' # For Linux, might be /dev/ttyUSB0
    # SERIAL_PORT = 'COM3'      # For Windows

    try:
        msp = MspUtil(SERIAL_PORT)
    except serial.SerialException as e:
        print(f"Error opening serial port {SERIAL_PORT}: {e}")
        exit()

    def print_data(name, data):
        print(f"{name}: {data}")

    def parse_fc_variant(data):
        print_data("FC Variant", data.decode('utf-8'))

    def parse_fc_version(data):
        major, minor, patch = struct.unpack('<BBB', data)
        print_data("FC Version", f"{major}.{minor}.{patch}")
        
    def parse_board_info(data):
        board_id = data[0:4].decode('utf-8')
        hw_rev = struct.unpack('<H', data[4:6])[0]
        print_data("Board Info", f"ID: {board_id}, HW Rev: {hw_rev}")
        
    def parse_build_info(data):
        print_data("Build Info", data.decode('utf-8').strip())

    def parse_status_ex(data):
        (cycle_time, i2c_errors, sensors, flight_mode, 
         profile, cpuload) = struct.unpack('<HHIIBH', data[:15])
        print_data("Status", f"Cycle Time: {cycle_time}us, CPU Load: {cpuload}%")

    print("Requesting Flight Controller Information...")
    msp.get_data(MSPCodes.MSP_FC_VARIANT, parse_fc_variant)
    time.sleep(0.1); msp.read_responses()
    
    msp.get_data(MSPCodes.MSP_FC_VERSION, parse_fc_version)
    time.sleep(0.1); msp.read_responses()
    
    msp.get_data(MSPCodes.MSP_BOARD_INFO, parse_board_info)
    time.sleep(0.1); msp.read_responses()
    
    msp.get_data(MSPCodes.MSP_BUILD_INFO, parse_build_info)
    time.sleep(0.1); msp.read_responses()
    
    print("\nRequesting Real-time Status (running for 2 seconds)...")
    end_time = time.time() + 2
    while time.time() < end_time:
        msp.get_data(MSPCodes.MSP_STATUS_EX, parse_status_ex)
        time.sleep(0.2)
        msp.read_responses()