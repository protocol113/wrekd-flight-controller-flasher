#!/usr/bin/env python3
"""
Minimal STM32 DFU (DfuSe) experiment script.

Goal: as simple as possible, closely mirroring Betaflight Configurator/WebUSB logic.
- Parse Intel HEX (using utils.hex_parser.read_hex_file) into contiguous blocks
- Find DFU interface (prefer alt setting with '@Internal Flash' descriptor)
- Parse ST memory descriptor to derive page layout
- Selective per-page erase for pages overlapped by HEX blocks (or full erase via --erase-chip)
- Chunked writes using ST_SET_ADDRESS_POINTER (0x21) then DNLOAD wBlockNum>=2
- Optional read-back verify via UPLOAD
- Leave DFU via zero-length DNLOAD

Usage:
  python experiments/dfu_stm32_experiment.py Firmware/your.hex [--verify] [--erase-chip]
  python experiments/dfu_stm32_experiment.py Firmware/your.hex --vid 0x0483 --pid 0xdf11

Notes:
- Default transfer size is 2048 unless DFU functional descriptor is parsed (kept simple here)
- Prints layout, pages to erase, and write/verify progress for debugging address/page mapping
"""
import argparse
import sys
import time
import re
import os
from dataclasses import dataclass
from typing import List, Optional, Tuple

import usb.core
import usb.util

"""Ensure project root (parent of experiments/) is on sys.path for imports like 'utils.hex_parser'."""
_THIS_DIR = os.path.dirname(__file__)
_PROJECT_ROOT = os.path.dirname(_THIS_DIR)
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from utils.hex_parser import read_hex_file
from utils.auto_detect import detect_state

# USB DFU constants
DFU_CLASS = 0xFE
DFU_SUBCLASS = 0x01

DFU_DETACH    = 0x00
DFU_DNLOAD    = 0x01
DFU_UPLOAD    = 0x02
DFU_GETSTATUS = 0x03
DFU_CLRSTATUS = 0x04
DFU_GETSTATE  = 0x05
DFU_ABORT     = 0x06

# ST DfuSe vendor commands (encapsulated inside DNLOAD payload)
ST_SET_ADDRESS_POINTER = 0x21
ST_ERASE                = 0x41

DEFAULT_XFER = 2048


@dataclass
class SectorGroup:
    num_pages: int
    start_address: int
    page_size: int
    total_size: int

@dataclass
class FlashLayout:
    mem_type: str
    start_address: int
    total_size: int
    groups: List[SectorGroup]


def parse_memory_descriptor(desc: str) -> Optional[FlashLayout]:
    """
    Parse ST's memory descriptor string e.g.:
      '@Internal Flash  /0x08000000/04*016Kg,01*064Kg,07*128Kg'
    Returns FlashLayout or None if parsing fails.
    """
    try:
        s = re.sub(r"[^\x20-\x7E]+", "", desc)
        parts = [p.strip() for p in s.split('/') if p.strip()]
        if len(parts) < 3 or not parts[0].startswith('@'):
            return None
        mem_type = parts[0].lstrip('@').strip()
        start_addr = int(parts[1], 16)
        seg_specs = parts[2].split(',')
        groups: List[SectorGroup] = []
        total = 0
        for spec in seg_specs:
            if '*' not in spec:
                return None
            n_str, size_str = spec.split('*', 1)
            n = int(n_str, 10)
            # examples: 016Kg, 064Kg, 128Kg, 1M, 64K
            m = re.match(r"(\d+)([KkMm])", size_str)
            if not m:
                return None
            size = int(m.group(1))
            unit = m.group(2).upper()
            if unit == 'K':
                size *= 1024
            elif unit == 'M':
                size *= 1024 * 1024
            groups.append(SectorGroup(
                num_pages=n,
                start_address=start_addr + total,
                page_size=size,
                total_size=n * size,
            ))
            total += n * size
        return FlashLayout(mem_type=mem_type, start_address=start_addr, total_size=total, groups=groups)
    except Exception:
        return None


class DfuError(Exception):
    pass


class Stm32Dfu:
    def __init__(self, vid: Optional[int] = None, pid: Optional[int] = None):
        self.dev = None
        self.cfg = None
        self.intf = None
        self.ifnum = None
        self.alt = None
        self.transfer_size = DEFAULT_XFER
        self.layout: Optional[FlashLayout] = None
        self.vid = vid
        self.pid = pid

    # ---- USB control helpers ----
    @staticmethod
    def _bm(direction, rtype, recip):
        return usb.util.build_request_type(direction, rtype, recip)

    def _ctrl_in(self, request, wValue, wIndex, length, timeout=5000):
        bm = self._bm(usb.util.CTRL_IN, usb.util.CTRL_TYPE_CLASS, usb.util.CTRL_RECIPIENT_INTERFACE)
        return self.dev.ctrl_transfer(bm, request, wValue, wIndex, length, timeout=timeout)

    def _ctrl_out(self, request, wValue, wIndex, data=b'', timeout=10000):
        bm = self._bm(usb.util.CTRL_OUT, usb.util.CTRL_TYPE_CLASS, usb.util.CTRL_RECIPIENT_INTERFACE)
        return self.dev.ctrl_transfer(bm, request, wValue, wIndex, data, timeout=timeout)

    # ---- DFU state/status ----
    def get_status(self) -> Tuple[int, int, int]:
        data = self._ctrl_in(DFU_GETSTATUS, 0, self.ifnum, 6)
        status = int(data[0])
        poll = int(data[1]) | (int(data[2]) << 8) | (int(data[3]) << 16)
        state = int(data[4])
        return status, poll, state

    def clr_status_to_idle(self, max_tries=5):
        for _ in range(max_tries):
            status, poll, state = self.get_status()
            if state in (2, 5, 9):  # dfuIDLE or dfuDNLOAD_IDLE or dfuUPLOAD_IDLE
                return
            self._ctrl_out(DFU_CLRSTATUS, 0, self.ifnum, b'')
            time.sleep(0.01)

    def abort(self):
        try:
            self._ctrl_out(DFU_ABORT, 0, self.ifnum, b'')
        except Exception:
            pass
        time.sleep(0.005)

    def _wait_busy_to(self, expected_state=5):
        # expected_state default dfuDNLOAD_IDLE (5)
        status, poll, state = self.get_status()
        if state != 4:  # dfuDNBUSY
            raise DfuError(f"Unexpected DFU state (not DNBUSY) after DNLOAD, got {state}")
        time.sleep((poll or 1) / 1000.0)
        status, poll, state = self.get_status()
        if state != expected_state:
            raise DfuError(f"DFU state not {expected_state} after busy, got {state}")

    def _wait_dnload_to_idle(self, timeout_s: float = 10.0):
        """Robustly advance DFU state machine after a DNLOAD until dfuDNLOAD_IDLE (5).

        Accepts transient SYNC (3) and DNBUSY (4) states, looping until IDLE (5),
        and clears errors if encountered.
        """
        start = time.time()
        while time.time() - start < timeout_s:
            try:
                status, poll, state = self.get_status()
            except Exception:
                time.sleep(0.05)
                continue
            if state == 5:  # dfuDNLOAD_IDLE
                return
            if state == 4:  # dfuDNBUSY
                time.sleep(max(0.01, min(1.0, (poll or 1) / 1000.0)))
                continue
            if state == 10:  # dfuERROR
                # Try to recover
                try:
                    self._ctrl_out(DFU_CLRSTATUS, 0, self.ifnum, b'')
                except Exception:
                    pass
                raise DfuError("DFU entered ERROR during DNLOAD")
            # Accept SYNC or other transient states and keep polling
            time.sleep(0.02)
        raise DfuError("Timeout waiting for DFU to reach DNLOAD_IDLE")

    # ---- ST vendor ops ----
    def load_address(self, addr: int):
        payload = bytes([
            ST_SET_ADDRESS_POINTER,
            addr & 0xFF,
            (addr >> 8) & 0xFF,
            (addr >> 16) & 0xFF,
            (addr >> 24) & 0xFF,
        ])
        self._ctrl_out(DFU_DNLOAD, 0, self.ifnum, payload)
        self._wait_dnload_to_idle(5)

    def erase_page(self, page_addr: int):
        # Ensure we're in a sane state before issuing vendor ERASE
        self.abort()
        self.clr_status_to_idle()
        payload = bytes([
            ST_ERASE,
            page_addr & 0xFF,
            (page_addr >> 8) & 0xFF,
            (page_addr >> 16) & 0xFF,
            (page_addr >> 24) & 0xFF,
        ])
        attempts = 0
        while attempts < 3:
            try:
                self._ctrl_out(DFU_DNLOAD, 0, self.ifnum, payload)
                self._wait_dnload_to_idle(10)
                return
            except usb.core.USBError:
                # Pipe errors/stalls are common; recover and retry
                self.abort()
                self.clr_status_to_idle()
                time.sleep(0.01)
                attempts += 1
            except DfuError:
                # Try to recover and retry once
                self.abort()
                self.clr_status_to_idle()
                time.sleep(0.01)
                attempts += 1
        # If we reach here, all attempts failed
        raise DfuError(f"Page erase failed at 0x{page_addr:08X}")

    # ---- Write/Read streaming ----
    def write(self, addr: int, data: bytes):
        self.load_address(addr)
        wBlockNum = 2
        offset = 0
        total = len(data)
        while offset < total:
            chunk = data[offset: offset + self.transfer_size]
            self._ctrl_out(DFU_DNLOAD, wBlockNum, self.ifnum, chunk)
            self._wait_dnload_to_idle(5)
            offset += len(chunk)
            wBlockNum += 1

    def read(self, addr: int, length: int) -> bytes:
        def _try_read_sequence(start_block: int, post_load_abort: bool) -> Optional[bytes]:
            # Prepare state
            self.abort()
            self.clr_status_to_idle()
            self.load_address(addr)
            if post_load_abort:
                self.abort()
                self.clr_status_to_idle()
            out = bytearray()
            wBlockNum = start_block
            remaining = length
            while remaining > 0:
                ask = min(self.transfer_size, remaining)
                bm = self._bm(usb.util.CTRL_IN, usb.util.CTRL_TYPE_CLASS, usb.util.CTRL_RECIPIENT_INTERFACE)
                try:
                    data = self.dev.ctrl_transfer(bm, DFU_UPLOAD, wBlockNum, self.ifnum, ask, timeout=10000)
                except usb.core.USBError:
                    # Retry once after ABORT and with smaller chunk
                    self.abort()
                    self.clr_status_to_idle()
                    time.sleep(0.005)
                    small = min(64, remaining)
                    try:
                        data = self.dev.ctrl_transfer(bm, DFU_UPLOAD, wBlockNum, self.ifnum, small, timeout=10000)
                    except usb.core.USBError:
                        return None
                out.extend(data)
                got = len(data)
                if got == 0:
                    break
                remaining -= got
                wBlockNum += 1
            return bytes(out)

        # Try sequences commonly accepted by DfuSe and used by tools
        for start_block, post_load_abort in ((2, True), (2, False), (0, False)):
            data = _try_read_sequence(start_block, post_load_abort)
            if data is not None and len(data) > 0:
                return data
        raise DfuError(
            "DFU UPLOAD failed in all strategies (start_block=2/0, with/without ABORT). "
            "If Betaflight verifies on this FC, a slightly different state sequence may be required.")

    def leave(self):
        # Zero-length DNLOAD signals end of transfer; device will manifest and reset
        try:
            self._ctrl_out(DFU_DNLOAD, 0, self.ifnum, b'')
            # Poll status through MANIFEST until device detaches or signals WAIT_RESET
            # DFU states of interest: dfuMANIFEST_SYNC(6), dfuMANIFEST(7), dfuMANIFEST_WAIT_RESET(8)
            for _ in range(50):  # bounded loop; typical detach happens quickly
                try:
                    status, poll, state = self.get_status()
                except Exception:
                    # Device likely disconnected during manifest/reset
                    break
                if state == 8:  # dfuMANIFEST_WAIT_RESET
                    break
                # Sleep per device-provided poll timeout (ms)
                time.sleep(max(0.001, (poll or 1) / 1000.0))
        except Exception:
            pass

    # ---- Discovery/open ----
    def open(self) -> bool:
        candidates = []
        if self.vid is not None and self.pid is not None:
            d = usb.core.find(idVendor=self.vid, idProduct=self.pid)
            if d:
                candidates = [d]
        else:
            candidates = list(usb.core.find(find_all=True))
        for d in candidates:
            if d is None:
                continue
            for cfg in d:
                for intf in cfg:
                    # pyusb exposes each alternate setting as a separate Interface object
                    if intf.bInterfaceClass == DFU_CLASS and intf.bInterfaceSubClass == DFU_SUBCLASS:
                        try:
                            if d.is_kernel_driver_active(intf.bInterfaceNumber):
                                d.detach_kernel_driver(intf.bInterfaceNumber)
                        except Exception:
                            pass
                        d.set_configuration(cfg.bConfigurationValue)
                        usb.util.claim_interface(d, intf.bInterfaceNumber)
                        # Select this alt setting explicitly
                        try:
                            d.set_interface_altsetting(interface=intf.bInterfaceNumber, alternate_setting=intf.bAlternateSetting)
                        except Exception:
                            pass
                        # Parse iInterface string for layout
                        desc = None
                        try:
                            if intf.iInterface:
                                desc = usb.util.get_string(d, intf.iInterface)
                        except Exception:
                            desc = None
                        layout = parse_memory_descriptor(desc or "") if desc else None
                        # Prefer Internal Flash
                        if layout and 'Internal' not in layout.mem_type:
                            # not internal flash; continue searching for a better match
                            # but keep as fallback
                            pass
                        # Choose this interface if it has a layout (or if we haven't found any yet)
                        self.dev = d
                        self.cfg = cfg
                        self.intf = intf
                        self.ifnum = intf.bInterfaceNumber
                        self.alt = intf.bAlternateSetting
                        self.layout = layout
                        # Try to read DFU functional descriptor to get transfer size
                        try:
                            data = d.ctrl_transfer(
                                bmRequestType=usb.util.build_request_type(
                                    usb.util.CTRL_IN, usb.util.CTRL_TYPE_STANDARD, usb.util.CTRL_RECIPIENT_INTERFACE
                                ),
                                bRequest=0x06,  # GET_DESCRIPTOR
                                wValue=0x2100,  # DFU Functional Descriptor
                                wIndex=intf.bInterfaceNumber,
                                data_or_wLength=9,
                                timeout=2000,
                            )
                            if data and len(data) >= 7:
                                wTransferSize = int(data[5]) | (int(data[6]) << 8)
                                if wTransferSize:
                                    self.transfer_size = wTransferSize
                        except Exception:
                            pass
                        print(f"Selected DFU interface if={self.ifnum} alt={self.alt} desc='{desc or ''}'")
                        if self.layout:
                            print(f"Parsed layout: type='{self.layout.mem_type}' start=0x{self.layout.start_address:08X} total={self.layout.total_size} bytes")
                            for g in self.layout.groups:
                                print(f"  Group: {g.num_pages} x {g.page_size} bytes from 0x{g.start_address:08X} total={g.total_size}")
                        print(f"Using transfer size: {self.transfer_size}")
                        return True
        return False

    def close(self):
        if self.dev and self.ifnum is not None:
            try:
                usb.util.release_interface(self.dev, self.ifnum)
            except Exception:
                pass
            try:
                usb.util.dispose_resources(self.dev)
            except Exception:
                pass
        self.dev = None
        self.ifnum = None

    # ---- High-level operations ----
    def erase_selective(self, blocks: List[Tuple[int, bytes]], erase_chip: bool = False):
        if not self.layout:
            print("No parsed flash layout; skipping erase (device may require mass erase).")
            return
        pages = []
        for g in self.layout.groups:
            for p in range(g.num_pages):
                pages.append(g.start_address + p * g.page_size)
        if erase_chip:
            targets = pages
        else:
            targets = []
            for page_start in pages:
                page_end = page_start + next((g.page_size for g in self.layout.groups if g.start_address <= page_start < g.start_address + g.total_size), 0) - 1
                touched = False
                for addr, data in blocks:
                    b_start = addr
                    b_end = addr + len(data) - 1
                    if not (b_end < page_start or b_start > page_end):
                        touched = True
                        break
                if touched:
                    targets.append(page_start)
        unique_targets = sorted(set(targets))
        print(f"Erasing {len(unique_targets)} page(s)...")
        # Preflight: ensure DFU idle
        self.abort()
        self.clr_status_to_idle()
        for a in unique_targets:
            print(f"  erase page @ 0x{a:08X}")
            self.erase_page(a)

    def program_and_optionally_verify(self, blocks: List[Tuple[int, bytes]], verify: bool = False):
        total = sum(len(b) for _, b in blocks)
        written = 0
        for addr, data in blocks:
            print(f"Write {len(data)} bytes @ 0x{addr:08X}")
            self.write(addr, data)
            written += len(data)
            print(f"  progress: {written}/{total} ({int(written*100/total)}%)")
        if verify:
            print("Verifying...")
            checked = 0
            for addr, data in blocks:
                rd = self.read(addr, len(data))
                if rd[:len(data)] != data:
                    for i, (x, y) in enumerate(zip(rd, data)):
                        if x != y:
                            raise DfuError(f"Verify mismatch @0x{addr+i:08X}: got 0x{x:02X} exp 0x{y:02X}")
                    raise DfuError("Verify failed (length?)")
                checked += len(data)
                print(f"  verified: {checked}/{total} ({int(checked*100/total)}%)")


def load_hex_blocks(path: str) -> List[Tuple[int, bytes]]:
    with open(path, 'r', encoding='utf-8', errors='ignore') as f:
        txt = f.read()
    parsed = read_hex_file(txt)
    if not parsed:
        raise RuntimeError("HEX parse failed")
    blocks: List[Tuple[int, bytes]] = []
    for blk in parsed['data']:
        addr = int(blk['address'])
        data = bytes(int(b) & 0xFF for b in blk['data'])
        blocks.append((addr, data))
    # Coalesce adjacent blocks if contiguous
    blocks.sort(key=lambda x: x[0])
    coalesced: List[Tuple[int, bytes]] = []
    for addr, data in blocks:
        if not coalesced:
            coalesced.append((addr, data))
        else:
            last_addr, last_data = coalesced[-1]
            if last_addr + len(last_data) == addr:
                coalesced[-1] = (last_addr, last_data + data)
            else:
                coalesced.append((addr, data))
    print(f"HEX: {len(coalesced)} contiguous block(s), total {parsed['bytes_total']} bytes")
    for a, d in coalesced:
        print(f"  0x{a:08X} .. 0x{a+len(d)-1:08X} ({len(d)} bytes)")
    return coalesced


def wait_for_runtime(preferred_port: Optional[str] = None, timeout: float = 30.0, poll_interval: float = 0.5) -> Tuple[bool, Optional[str]]:
    """Wait for the FC to re-enumerate in runtime (MSP) mode. Returns (ok, port)."""
    start = time.time()
    while time.time() - start < timeout:
        res = detect_state(preferred_port=preferred_port)
        if res.state == 'runtime' and res.port:
            return True, res.port
        time.sleep(poll_interval)
    return False, None


def main():
    ap = argparse.ArgumentParser(description="Minimal STM32 DFU experiment (DfuSe)")
    ap.add_argument('hex_path', help='Path to Intel HEX file')
    ap.add_argument('--verify', action='store_true', help='Read-back verify after programming')
    ap.add_argument('--erase-chip', action='store_true', help='Erase all pages (computed from layout) before programming')
    ap.add_argument('--vid', type=lambda x: int(x, 0), default=None, help='USB VID (e.g., 0x0483)')
    ap.add_argument('--pid', type=lambda x: int(x, 0), default=None, help='USB PID (e.g., 0xDF11)')
    args = ap.parse_args()

    blocks = load_hex_blocks(args.hex_path)

    dfu = Stm32Dfu(vid=args.vid, pid=args.pid)
    try:
        print("Opening DFU device...")
        if not dfu.open():
            print("No DFU interface found. Is the board in DFU mode?")
            sys.exit(2)
        # Clear any stale status
        try:
            dfu.clr_status_to_idle()
        except Exception:
            pass
        # Erase
        dfu.erase_selective(blocks, erase_chip=args.erase_chip)
        # Program (+ verify)
        dfu.program_and_optionally_verify(blocks, verify=args.verify)
        # Leave and wait for runtime to return
        print("Triggering leave/manifest...")
        dfu.leave()
        # Close DFU handle before waiting for runtime so the OS can re-enumerate cleanly
        try:
            dfu.close()
        except Exception:
            pass
        print("Waiting for runtime (MSP) to return...")
        ok, port = wait_for_runtime()
        if ok:
            print(f"Runtime detected on {port}")
        else:
            print("Timed out waiting for runtime. You may need to power-cycle or replug.")
    finally:
        try:
            dfu.close()
        except Exception:
            pass


if __name__ == '__main__':
    main()
