#!/usr/bin/env python3
"""
DFU flashing utilities for STM32 (DfuSe) targets.

Public API (used by orchestrator):
- detect_fc_state(preferred_port: str|None = None, timeout: float = 1.0, confirm_msp: bool = True)
- wait_for_runtime(preferred_port: str|None = None, timeout: float = 30.0, poll_interval: float = 0.2, msp_probe_timeout: float = 1.0) -> (ok: bool, port: str|None)
- flash_firmware(hex_path: str, preferred_port: str|None = None, min_version: str|None = None,
                 force: bool = False, baudrate: int = 115200, erase_chip: bool = False,
                 assume_dfu: bool = False, verify: bool = False) -> bool

Key behaviors:
- Prefer the DFU alt setting that describes '@Internal Flash' when available.
- Parse ST memory descriptor to derive page layout. Erase only pages touched by the HEX unless --erase-chip.
- Use ST_SET_ADDRESS_POINTER (0x21) then DFU_DNLOAD blocks starting at wBlockNum=2.
- Send zero-length DFU_DNLOAD to manifest/leave DFU. Do not hard-fail if runtime doesn't immediately reappear.

Notes:
- Relies on pyusb and utils.hex_parser for Intel HEX parsing.
- Reuses detection helpers from utils.auto_detect.
"""
from __future__ import annotations

import logging
import os
import re
import sys
import time
from dataclasses import dataclass
from typing import List, Optional, Tuple, Callable

import usb.core
import usb.util

# Progress bar (with safe fallback)
try:
    from tqdm import tqdm  # type: ignore
except Exception:  # pragma: no cover
    def tqdm(*args, **kwargs):  # type: ignore
        class _Dummy:
            def update(self, n):
                pass
            def close(self):
                pass
            def __enter__(self):
                return self
            def __exit__(self, exc_type, exc, tb):
                return False
        return _Dummy()

# Ensure project root is on sys.path so we can import utils.* when executed as a script
_THIS_DIR = os.path.dirname(__file__)
_PROJECT_ROOT = os.path.dirname(_THIS_DIR)
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

# Local helpers
from utils.hex_parser import read_hex_file
from utils.auto_detect import (
    detect_fc_port_and_state,
    FCState,
    is_dfu_present,
)

logger = logging.getLogger("dfu")

# USB DFU constants
DFU_CLASS = 0xFE
DFU_SUBCLASS = 0x01

DFU_DETACH = 0x00
DFU_DNLOAD = 0x01
DFU_UPLOAD = 0x02
DFU_GETSTATUS = 0x03
DFU_CLRSTATUS = 0x04
DFU_GETSTATE = 0x05
DFU_ABORT = 0x06

# ST vendor ops
ST_SET_ADDRESS_POINTER = 0x21
ST_ERASE = 0x41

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


class DfuError(Exception):
    pass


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


class Stm32Dfu:
    def __init__(self, vid: Optional[int] = None, pid: Optional[int] = None):
        self.dev: Optional[usb.core.Device] = None
        self.cfg = None
        self.intf: Optional[usb.core.Interface] = None
        self.ifnum: Optional[int] = None
        self.alt: Optional[int] = None
        self.transfer_size: int = DEFAULT_XFER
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
            if state in (2, 5, 9):  # dfuIDLE, dfuDNLOAD_IDLE, dfuUPLOAD_IDLE
                return
            self._ctrl_out(DFU_CLRSTATUS, 0, self.ifnum, b'')
            time.sleep(0.01)

    def abort(self):
        try:
            self._ctrl_out(DFU_ABORT, 0, self.ifnum, b'')
        except Exception:
            pass
        time.sleep(0.005)

    def _wait_dnload_to_idle(self, timeout_s: float = 10.0):
        """Advance DFU state after a DNLOAD until dfuDNLOAD_IDLE (5).
        Accept transient SYNC/DNBUSY and clear errors if encountered.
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
                try:
                    self._ctrl_out(DFU_CLRSTATUS, 0, self.ifnum, b'')
                except Exception:
                    pass
                raise DfuError("DFU entered ERROR during DNLOAD")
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
        # Ensure sane state before ERASE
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
                self.abort(); self.clr_status_to_idle(); time.sleep(0.01); attempts += 1
            except DfuError:
                self.abort(); self.clr_status_to_idle(); time.sleep(0.01); attempts += 1
        raise DfuError(f"Page erase failed at 0x{page_addr:08X}")

    # ---- Write/Read streaming ----
    def write(self, addr: int, data: bytes, progress_cb: Optional[Callable[[int], None]] = None):
        self.load_address(addr)
        wBlockNum = 2
        offset = 0
        total = len(data)
        while offset < total:
            chunk = data[offset: offset + self.transfer_size]
            self._ctrl_out(DFU_DNLOAD, wBlockNum, self.ifnum, chunk)
            self._wait_dnload_to_idle(5)
            offset += len(chunk)
            if progress_cb:
                try:
                    progress_cb(len(chunk))
                except Exception:
                    pass
            wBlockNum += 1

    def read(self, addr: int, length: int, progress_cb: Optional[Callable[[int], None]] = None) -> bytes:
        def _try_read_sequence(start_block: int, post_load_abort: bool) -> Optional[bytes]:
            self.abort(); self.clr_status_to_idle(); self.load_address(addr)
            if post_load_abort:
                self.abort(); self.clr_status_to_idle()
            out = bytearray(); wBlockNum = start_block; remaining = length
            while remaining > 0:
                ask = min(self.transfer_size, remaining)
                bm = self._bm(usb.util.CTRL_IN, usb.util.CTRL_TYPE_CLASS, usb.util.CTRL_RECIPIENT_INTERFACE)
                try:
                    data = self.dev.ctrl_transfer(bm, DFU_UPLOAD, wBlockNum, self.ifnum, ask, timeout=10000)
                except usb.core.USBError:
                    self.abort(); self.clr_status_to_idle(); time.sleep(0.005)
                    small = min(64, remaining)
                    try:
                        data = self.dev.ctrl_transfer(bm, DFU_UPLOAD, wBlockNum, self.ifnum, small, timeout=10000)
                    except usb.core.USBError:
                        return None
                out.extend(data); got = len(data)
                if got and progress_cb:
                    try:
                        progress_cb(got)
                    except Exception:
                        pass
                if got == 0:
                    break
                remaining -= got; wBlockNum += 1
            return bytes(out)

        for start_block, post_load_abort in ((2, True), (2, False), (0, False)):
            data = _try_read_sequence(start_block, post_load_abort)
            if data is not None and len(data) > 0:
                return data
        raise DfuError("DFU UPLOAD failed in all strategies")

    def leave(self):
        # Zero-length DNLOAD = end of transfer/manifest
        try:
            self._ctrl_out(DFU_DNLOAD, 0, self.ifnum, b'')
            for _ in range(50):
                try:
                    status, poll, state = self.get_status()
                except Exception:
                    break  # device likely detached
                if state == 8:  # dfuMANIFEST_WAIT_RESET
                    break
                time.sleep(max(0.001, (poll or 1) / 1000.0))
        except Exception:
            pass

    # ---- Discovery/open ----
    def open(self) -> bool:
        # Collect candidates to prefer '@Internal Flash'
        best = None
        best_is_internal = False
        devices = []
        if self.vid is not None and self.pid is not None:
            d = usb.core.find(idVendor=self.vid, idProduct=self.pid)
            devices = [d] if d else []
        else:
            devices = list(usb.core.find(find_all=True))
        for d in devices:
            if d is None:
                continue
            for cfg in d:
                for intf in cfg:
                    if intf.bInterfaceClass == DFU_CLASS and intf.bInterfaceSubClass == DFU_SUBCLASS:
                        try:
                            if d.is_kernel_driver_active(intf.bInterfaceNumber):
                                d.detach_kernel_driver(intf.bInterfaceNumber)
                        except Exception:
                            pass
                        try:
                            d.set_configuration(cfg.bConfigurationValue)
                            usb.util.claim_interface(d, intf.bInterfaceNumber)
                            d.set_interface_altsetting(interface=intf.bInterfaceNumber, alternate_setting=intf.bAlternateSetting)
                        except Exception:
                            # continue to next interface
                            continue
                        desc = None
                        try:
                            if intf.iInterface:
                                desc = usb.util.get_string(d, intf.iInterface)
                        except Exception:
                            desc = None
                        layout = parse_memory_descriptor(desc or "") if desc else None
                        is_internal = bool(layout and ('Internal' in layout.mem_type))
                        candidate = (d, cfg, intf, intf.bInterfaceNumber, intf.bAlternateSetting, layout, desc)
                        # Choose first candidate, or prefer any with Internal over previous non-internal
                        if best is None or (is_internal and not best_is_internal):
                            best = candidate
                            best_is_internal = is_internal
                        # Release immediately; we will re-claim the chosen one
                        try:
                            usb.util.release_interface(d, intf.bInterfaceNumber)
                        except Exception:
                            pass
        if not best:
            return False
        # Reopen chosen interface
        d, cfg, intf, ifnum, alt, layout, desc = best
        try:
            d.set_configuration(cfg.bConfigurationValue)
            usb.util.claim_interface(d, ifnum)
            try:
                d.set_interface_altsetting(interface=ifnum, alternate_setting=alt)
            except Exception:
                pass
        except Exception:
            return False
        # Try DFU functional descriptor to get wTransferSize
        try:
            data = d.ctrl_transfer(
                bmRequestType=usb.util.build_request_type(
                    usb.util.CTRL_IN, usb.util.CTRL_TYPE_STANDARD, usb.util.CTRL_RECIPIENT_INTERFACE
                ),
                bRequest=0x06,  # GET_DESCRIPTOR
                wValue=0x2100,  # DFU Functional Descriptor
                wIndex=ifnum,
                data_or_wLength=9,
                timeout=2000,
            )
            if data and len(data) >= 7:
                wTransferSize = int(data[5]) | (int(data[6]) << 8)
                if wTransferSize:
                    self.transfer_size = wTransferSize
        except Exception:
            pass
        self.dev = d
        self.cfg = cfg
        self.intf = intf
        self.ifnum = ifnum
        self.alt = alt
        self.layout = layout
        logger.info(f"Selected DFU interface if={self.ifnum} alt={self.alt} desc='{desc or ''}'")
        if self.layout:
            logger.debug(
                "Parsed layout: type='%s' start=0x%08X total=%d bytes",
                self.layout.mem_type,
                self.layout.start_address,
                self.layout.total_size,
            )
            for g in self.layout.groups:
                logger.debug("  Group: %d x %d bytes from 0x%08X total=%d", g.num_pages, g.page_size, g.start_address, g.total_size)
        logger.info(f"Using transfer size: {self.transfer_size}")
        return True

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

    # ---- High-level ops ----
    def erase_selective(self, blocks: List[Tuple[int, bytes]], erase_chip: bool = False):
        if not self.layout:
            logger.warning("No parsed flash layout; skipping erase (device may require mass erase)")
            return
        pages = []
        for g in self.layout.groups:
            for p in range(g.num_pages):
                pages.append((g.start_address + p * g.page_size, g.page_size, g.start_address + g.total_size))
        if erase_chip:
            targets = [p[0] for p in pages]
        else:
            targets = []
            for page_start, page_size, group_end in pages:
                page_end = page_start + page_size - 1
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
        logger.info(f"Erasing {len(unique_targets)} page(s)...")
        self.abort(); self.clr_status_to_idle()
        with tqdm(
            total=len(unique_targets),
            desc="Erase",
            unit="page",
            leave=False,
            dynamic_ncols=True,
            disable=not sys.stderr.isatty(),
        ) as bar:
            for a in unique_targets:
                logger.debug(f"  erase page @ 0x{a:08X}")
                self.erase_page(a)
                bar.update(1)

    def program_and_optionally_verify(self, blocks: List[Tuple[int, bytes]], verify: bool = False):
        total = sum(len(b) for _, b in blocks)
        # Program with a byte progress bar
        logger.info("Programming firmware...")
        with tqdm(
            total=total,
            unit="B",
            unit_scale=True,
            desc="Program",
            leave=False,
            dynamic_ncols=True,
            disable=not sys.stderr.isatty(),
            mininterval=0.05,
        ) as pbar:
            for addr, data in blocks:
                logger.debug(f"Write {len(data)} bytes @ 0x{addr:08X}")
                self.write(addr, data, progress_cb=pbar.update)
        if verify:
            logger.info("Verifying...")
            with tqdm(
                total=total,
                unit="B",
                unit_scale=True,
                desc="Verify",
                leave=False,
                dynamic_ncols=True,
                disable=not sys.stderr.isatty(),
                mininterval=0.05,
            ) as vbar:
                for addr, data in blocks:
                    rd = self.read(addr, len(data), progress_cb=vbar.update)
                    if rd[:len(data)] != data:
                        for i, (x, y) in enumerate(zip(rd, data)):
                            if x != y:
                                raise DfuError(f"Verify mismatch @0x{addr+i:08X}: got 0x{x:02X} exp 0x{y:02X}")
                        raise DfuError("Verify failed (length?)")


# ---- Helpers exposed to orchestrator ----
def detect_fc_state(
    preferred_port: Optional[str] = None,
    timeout: float = 1.0,
    confirm_msp: bool = True,
) -> FCState:
    """Compatibility wrapper around utils.auto_detect.detect_fc_port_and_state().
    Parameters are accepted for API compatibility but are not used.
    """
    return detect_fc_port_and_state()


def wait_for_runtime(
    preferred_port: Optional[str] = None,
    timeout: float = 30.0,
    poll_interval: float = 0.2,
    msp_probe_timeout: float = 1.0,
) -> Tuple[bool, Optional[str]]:
    """Wait until a runtime VCP port is detected using detect_fc_port_and_state()."""
    start = time.time()
    while time.time() - start < timeout:
        try:
            res = detect_fc_port_and_state()
            if res.state == 'runtime' and res.port:
                logger.info(f"Runtime detected on {res.port}")
                return True, res.port
        except Exception:
            pass
        time.sleep(poll_interval)
    return False, None


def _wait_for_dfu(timeout: float = 20.0, poll_interval: float = 0.1) -> bool:
    """Wait for the DFU device to appear using direct pyusb scanning for DFU-class devices.
    This avoids attempting any serial/MSP probes during the window when the runtime port is gone,
    which can introduce unnecessary delays.
    """
    start = time.time()
    while time.time() - start < timeout:
        try:
            present = is_dfu_present()
        except Exception:
            present = False
        if present:
            return True
        time.sleep(poll_interval)
    return False


def _reboot_to_dfu(preferred_port: Optional[str], baudrate: int = 115200) -> bool:
    """Attempt to reboot the FC into DFU by sending 'bl' via CLI.
    Uses bl.send_bl() if available; otherwise, a minimal inline implementation.
    """
    try:
        from bl import send_bl  # type: ignore
        port = preferred_port
        if not port:
            # Best-effort: reuse auto-detect's candidate list by probing detect_state repeatedly
            res = detect_fc_port_and_state()
            if res.state == 'runtime' and res.port:
                port = res.port
        if not port:
            logger.warning("No runtime port found to send 'bl'.")
            return False
        ok = send_bl(port, baud=baudrate, wait=0.25)
        return ok
    except Exception:
        # Inline fallback using pyserial if available
        try:
            import serial  # type: ignore
        except Exception:
            logger.error("pyserial not available to send 'bl'")
            return False
        port = preferred_port
        if not port:
            res = detect_fc_port_and_state()
            if res.state == 'runtime' and res.port:
                port = res.port
        if not port:
            logger.warning("No runtime port found to send 'bl'.")
            return False
        try:
            ser = serial.Serial(port, baudrate=baudrate, timeout=0.2)
            try:
                ser.reset_input_buffer()
            except Exception:
                pass
            ser.write(b"#\r\n"); ser.flush(); time.sleep(0.25)
            try:
                while ser.in_waiting > 0:
                    _ = ser.read(ser.in_waiting)
                    time.sleep(0.01)
            except Exception:
                pass
            ser.write(b"bl\r\n"); ser.flush()
            logger.info(f"Sent 'bl' to {port}")
            try:
                ser.close()
            except Exception:
                pass
            return True
        except Exception as e:
            logger.error(f"Failed to send 'bl' to {port}: {e}")
            return False


def _load_hex_blocks(path: str) -> List[Tuple[int, bytes]]:
    with open(path, 'r', encoding='utf-8', errors='ignore') as f:
        txt = f.read()
    parsed = read_hex_file(txt)
    if not parsed:
        raise RuntimeError("HEX parse failed")
    blocks: List[Tuple[int, bytes]] = []
    for blk in parsed['data']:
        addr = int(blk['address'])
        data = bytes(int(b) & 0xFF for b in blk['data'])
        if len(data) == 0:
            continue
        blocks.append((addr, data))
    # Coalesce adjacent blocks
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
    logger.info(f"HEX parsed: {len(coalesced)} contiguous block(s)")
    for a, d in coalesced:
        logger.debug(f"  0x{a:08X} .. 0x{a+len(d)-1:08X} ({len(d)} bytes)")
    return coalesced


def flash_firmware(
    hex_path: str,
    preferred_port: Optional[str] = None,
    min_version: Optional[str] = None,
    force: bool = False,
    baudrate: int = 115200,
    erase_chip: bool = False,
    assume_dfu: bool = False,
    verify: bool = False,
) -> bool:
    """
    Flash Betaflight firmware from Intel HEX via DFU.
    - If assume_dfu is False, try to reboot runtime to DFU via 'bl'.
    - Select DFU interface (prefer '@Internal Flash') and parse layout.
    - Perform selective per-page erase aligned to layout (or full erase when erase_chip is True).
    - Program blocks and optionally verify via UPLOAD.
    - Signal manifest/leave and optionally wait for runtime to return (best-effort).
    """
    if not os.path.exists(hex_path):
        logger.error(f"HEX not found: {hex_path}")
        return False

    # Step 1: Ensure device in DFU
    if not assume_dfu:
        logger.info("Checking current state before flashing...")
        state = detect_fc_port_and_state()
        if state.state == 'runtime':
            logger.info("Runtime detected; attempting reboot to DFU via 'bl'")
            if not _reboot_to_dfu(preferred_port, baudrate=baudrate):
                logger.error("Failed to request DFU reboot via CLI 'bl'")
                return False
            time.sleep(0.8)
            if not _wait_for_dfu(timeout=20.0):
                logger.error("DFU did not appear after reboot request")
                return False
        elif state.state != 'dfu':
            logger.info("No runtime or DFU detected initially; waiting for DFU...")
            if not _wait_for_dfu(timeout=20.0):
                logger.error("No DFU device detected")
                return False
    else:
        logger.info("Assuming DFU is already active")

    # Step 2: Open DFU interface
    dfu = Stm32Dfu()
    try:
        logger.info("Opening DFU device...")
        if not dfu.open():
            logger.error("No DFU interface found. Is the board in DFU mode?")
            return False
        try:
            dfu.clr_status_to_idle()
        except Exception:
            pass

        # Step 3: Parse HEX into contiguous blocks
        blocks = _load_hex_blocks(hex_path)

        # Step 4: Erase
        dfu.erase_selective(blocks, erase_chip=erase_chip)

        # Step 5: Program (+ optional verify)
        dfu.program_and_optionally_verify(blocks, verify=verify)

        # Step 6: Leave DFU (manifest)
        logger.info("Triggering leave/manifest...")
        dfu.leave()
    except DfuError as e:
        logger.error(f"DFU error: {e}")
        return False
    except Exception as e:
        logger.error(f"Unexpected DFU failure: {e}")
        return False
    finally:
        try:
            dfu.close()
        except Exception:
            pass

    # Step 7: After leave, return immediately; orchestrator handles runtime wait.
    logger.info("Flash complete (skipping post-flash runtime wait).")
    return True


if __name__ == "__main__":
    # Basic CLI for quick testing
    import argparse
    parser = argparse.ArgumentParser(description="Flash Betaflight firmware from HEX via DFU")
    parser.add_argument("hex", help="Path to Intel HEX file")
    parser.add_argument("--port", help="Preferred serial port for runtime detection")
    parser.add_argument("--min-version", help="Skip flashing if current version >= this")
    parser.add_argument("--force", action="store_true", help="Force flashing even if version seems up-to-date")
    parser.add_argument("--baud", type=int, default=115200, help="Runtime baudrate")
    parser.add_argument("--verbose", action="store_true", help="Enable debug logging")
    parser.add_argument("--quiet", action="store_true", help="Only warnings and errors")
    parser.add_argument("--full-erase", action="store_true", help="Perform full-chip erase (otherwise per-page erase)")
    parser.add_argument("--assume-dfu", action="store_true", help="Skip runtime detection and flash immediately to the current DFU device")
    parser.add_argument("--verify", action="store_true", help="Read-back verify after programming")
    args = parser.parse_args()

    # Configure logging
    level = logging.INFO
    if args.verbose:
        level = logging.DEBUG
    elif args.quiet:
        level = logging.WARNING
    logging.basicConfig(level=level, format="%(levelname)s: %(message)s")

    ok = flash_firmware(
        args.hex,
        preferred_port=args.port,
        min_version=args.min_version,
        force=args.force,
        baudrate=args.baud,
        erase_chip=args.full_erase,
        assume_dfu=args.assume_dfu,
        verify=args.verify,
    )
    raise SystemExit(0 if ok else 1)
