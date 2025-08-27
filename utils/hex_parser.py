import time

def read_hex_file(data: str):
    """
    Parses a string containing data in the Intel HEX format.

    Args:
        data: A string containing the content of a .hex file.

    Returns:
        A dictionary containing the parsed data if the hex file is valid and
        has an end-of-file record. The dictionary has the following structure:
        {
            'data': [
                {
                    'address': int,
                    'bytes': int,
                    'data': [int]
                }
            ],
            'end_of_file': bool,
            'bytes_total': int,
            'start_linear_address': int
        }
        Returns None if the hex file is invalid (e.g., checksum error) or
        missing the end-of-file record.
    """
    print("HEX_PARSER - Starting file parsing...")
    start_time = time.perf_counter()

    lines = data.splitlines()

    # Remove the last line if it's empty
    if lines and not lines[-1]:
        lines.pop()

    hex_file_valid = True

    result = {
        "data": [],
        "end_of_file": False,
        "bytes_total": 0,
        "start_linear_address": 0,
    }

    extended_linear_address = 0
    next_address = 0

    for i, line in enumerate(lines):
        if not hex_file_valid:
            break
            
        # Each line must start with a ':'
        if not line.startswith(':'):
            print(f"Error: Line {i+1} does not start with ':'")
            hex_file_valid = False
            continue

        # Extract components from the hex line
        # Format: :LLAAAATTDD...CC
        byte_count = int(line[1:3], 16)
        address = int(line[3:7], 16)
        record_type = int(line[7:9], 16)
        
        content_end_pos = 9 + byte_count * 2
        content = line[9:content_end_pos]
        checksum = int(line[content_end_pos:content_end_pos + 2], 16)

        # Start calculating the checksum
        crc_check = byte_count
        crc_check += (address >> 8) & 0xFF  # Address High
        crc_check += address & 0xFF        # Address Low
        crc_check += record_type

        if record_type == 0x00:  # Data Record
            # If the address is not contiguous, start a new data block
            if address != next_address or next_address == 0:
                result["data"].append({
                    "address": extended_linear_address + address,
                    "bytes": 0,
                    "data": []
                })
            
            # Store the expected address for the next data record
            next_address = address + byte_count
            
            # Process data bytes
            data_block = result["data"][-1]
            for j in range(0, len(content), 2):
                byte = int(content[j:j+2], 16)
                data_block["data"].append(byte)
                data_block["bytes"] += 1
                crc_check += byte
                result["bytes_total"] += 1
        
        elif record_type == 0x01:  # End of File Record
            result["end_of_file"] = True

        elif record_type == 0x02:  # Extended Segment Address Record
            # Not typically used in modern 32-bit MCUs, but we check its data for CRC
            if len(content) > 0:
                crc_check += int(content[0:2], 16)
                crc_check += int(content[2:4], 16)
            print("Warning: Extended Segment Address Record (0x02) found - Not fully implemented.")

        elif record_type == 0x03:  # Start Segment Address Record
            # Obsolete, not typically used
            print("Warning: Start Segment Address Record (0x03) found - Not implemented.")

        elif record_type == 0x04:  # Extended Linear Address Record
            # Sets the upper 16 bits of the address for subsequent data records
            extended_linear_address = int(content, 16) << 16
            crc_check += int(content[0:2], 16)
            crc_check += int(content[2:4], 16)
            next_address = 0 # Reset next_address expectation after ELA change

        elif record_type == 0x05:  # Start Linear Address Record
            # Specifies the initial execution address (e.g., program entry point)
            result["start_linear_address"] = int(content, 16)
            for j in range(0, len(content), 2):
                 crc_check += int(content[j:j+2], 16)
        
        # Finalize and verify checksum.
        # The checksum is the two's complement of the sum of all preceding bytes.
        # (sum + checksum) & 0xFF should equal 0.
        if (crc_check + checksum) & 0xFF != 0:
            print(f"Error: Checksum failed on line {i+1}")
            hex_file_valid = False
    
    end_time = time.perf_counter()
    print(f"HEX_PARSER - File parsed in { (end_time - start_time) * 1000:.2f} ms")

    if result["end_of_file"] and hex_file_valid:
        return result
    
    # Return None if parsing failed or EOF record was not found
    return None

# --- Example Usage ---
if __name__ == '__main__':
    # Sample Intel HEX data string
    sample_hex = """
:020000040800F2
:1000000000500020A90000080000000000000000C8
:100010000000000000000000E5000008E50000089C
:04000005080004757A
:00000001FF
"""
    
    print("--- Parsing Valid HEX File ---")
    parsed_data = read_hex_file(sample_hex.strip())

    if parsed_data:
        import json
        # Using json.dumps for pretty printing the result dictionary
        print("Parsing Successful!")
        print(json.dumps(parsed_data, indent=2))
        print(f"Total bytes: {parsed_data['bytes_total']}")
    else:
        print("Parsing Failed.")

    print("\n" + "="*40 + "\n")

    # Sample with a checksum error (last byte changed from C8 to C9)
    invalid_hex = """
:020000040800F2
:1000000000500020A90000080000000000000000C9
:00000001FF
"""
    print("--- Parsing Invalid HEX File ---")
    parsed_data_invalid = read_hex_file(invalid_hex.strip())
    if parsed_data_invalid:
        print("Parsing Succeeded (Error in logic!).")
    else:
        print("Parsing Failed as expected.")
