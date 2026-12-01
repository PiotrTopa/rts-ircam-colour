#!/usr/bin/env python3
"""Dump and write the SPI flash of a Realtek ("REALSIL") USB camera controller over USB.

    sudo ./rtsflash.py list
    sudo ./rtsflash.py dump  PORT OUT.bin
    sudo ./rtsflash.py flash PORT IMAGE.bin --yes
    sudo ./rtsflash.py boot  PORT            # leave the boot loader, start the firmware in flash

PORT is the USB port as sysfs names it (the PORT column of `list`, e.g. 1-6).

The camera is asked to restart into its ROM boot loader (it re-enumerates as 0bda:5842 "USB Boot");
the flash is then read or written with the boot loader's vendor requests and the firmware restarted.
`flash` always saves the current contents first and verifies what it wrote.

Needs pyusb (python3-usb) and root. See README.md for what has been tested.
"""
import argparse
import hashlib
import os
import sys
import time

import usb.core
import usb.util

XU_GUID_LE = bytes.fromhex("8ca72912b4479440b0cedb07386fb938")  # {1229a78c-47b4-4094-b0ce-db07386fb938}
BOOT_ID = (0x0BDA, 0x5842)
PAGE = 4096
BOOT_TAG_AT = 0x0FFE          # 55 AA here marks a bootable image; written last
REG_CHIP_ID = 0xFE21
REG_BOOT_FLAG = 0xFF92
SPI_REGS = (0xFEA0, 0xFEA6, 0xFEA1, 0xFEA7)
SPI_FOR_ACCESS = (0x81, 0x11, 0x0C, 0x0C)
SPI_WHEN_DONE = (0x81, 0x10, 0x0C, 0x08)
STATUS_PROTECTED = 0x8C


def fail(msg):
    sys.exit("error: " + msg)


def port_name(dev):
    return "%d-%s" % (dev.bus, ".".join(str(p) for p in dev.port_numbers or ()))


def device_on(port):
    for dev in usb.core.find(find_all=True):
        if port_name(dev) == port:
            return dev
    return None


def wait_on(port, wanted, seconds=20):
    end = time.time() + seconds
    while time.time() < end:
        dev = device_on(port)
        if dev is not None and wanted(dev):
            time.sleep(0.5)
            return device_on(port)
        time.sleep(0.3)
    return None


def ids(dev):
    return (dev.idVendor, dev.idProduct)


def find_command_unit(dev):
    """(unit id, interface number) of the Realtek command extension unit, or None."""
    for intf in dev.get_active_configuration():
        if (intf.bInterfaceClass, intf.bInterfaceSubClass) != (0x0E, 0x01):
            continue
        raw = bytes(intf.extra_descriptors)
        at = 0
        while at + 3 <= len(raw) and raw[at]:
            if raw[at + 1] == 0x24 and raw[at + 2] == 0x06 and raw[at + 4:at + 20] == XU_GUID_LE:
                return raw[at + 3], intf.bInterfaceNumber
            at += raw[at]
    return None


# ---- running firmware: commands through the UVC extension unit -------------------------------

class Firmware:
    def __init__(self, dev):
        found = find_command_unit(dev)
        if not found:
            fail("no Realtek command extension unit on this device")
        self.dev = dev
        self.unit, self.intf = found
        self.reattach = dev.is_kernel_driver_active(self.intf)
        if self.reattach:
            dev.detach_kernel_driver(self.intf)

    def _set(self, selector, payload):
        self.dev.ctrl_transfer(0x21, 0x01, selector << 8, self.unit << 8 | self.intf, payload, timeout=5000)

    def _get(self, selector, count):
        return bytes(self.dev.ctrl_transfer(0xA1, 0x81, selector << 8, self.unit << 8 | self.intf, count, timeout=5000))

    def command(self, op, addr, count):
        self._set(10, bytes([0x00, op, addr & 0xFF, addr >> 8, count & 0xFF, count >> 8, 0, 0]))

    def identify(self):
        self._set(10, bytes([0xFF, 0, 0, 0, 0, 0, 0, 0]))        # reset the command state
        self.command(0xD0, 0, 8)
        vendor = self._get(11, 8)
        self.command(0xC2, REG_CHIP_ID, 2)
        return vendor, self._get(11, 2)

    def restart_into_boot_loader(self):
        self.command(0x82, REG_BOOT_FLAG, 1)
        self._set(11, b"\x01")
        try:
            self.dev.ctrl_transfer(0x40, 0x01, 0, 7, None, timeout=2000)
        except usb.core.USBError:
            pass                                                  # it drops off the bus mid-request

    def release(self):
        try:
            usb.util.dispose_resources(self.dev)
            if self.reattach:
                self.dev.attach_kernel_driver(self.intf)
        except usb.core.USBError:
            pass


# ---- boot loader: vendor requests to the device ----------------------------------------------

class BootLoader:
    def __init__(self, dev):
        self.dev = dev

    def _in(self, request, value, index, count):
        data = bytes(self.dev.ctrl_transfer(0xC0, request, value, index, count, timeout=10000))
        if len(data) != count:
            raise IOError("request 0x%02x returned %d of %d bytes" % (request, len(data), count))
        return data

    def _out(self, request, value, index, data=None):
        self.dev.ctrl_transfer(0x40, request, value, index, data, timeout=30000)

    def identify(self):
        return self._in(0x07, 3, 0, 8), self.peek(REG_CHIP_ID, 2)

    def peek(self, addr, count=1):
        return self._in(0x25, 0, addr, count)

    def poke(self, addr, value):
        self._out(0x24, 0, addr, bytes([value]))

    def flash_status(self):
        return self._in(0x30, 0, 0, 1)[0]

    def set_flash_status(self, value):
        self._out(0x31, 0, 0, bytes([value]))

    @staticmethod
    def _address(addr):
        return (addr >> 8) & 0xFF00, addr & 0xFFFF                # bit 16 of the address goes in wValue's high byte

    def read(self, addr, count):
        out = bytearray()
        while len(out) < count:
            n = min(PAGE, count - len(out))
            out += self._in(0x2E, *self._address(addr + len(out)), n)
        return bytes(out)

    def write(self, addr, data):
        self._out(0x2F, *self._address(addr), bytes(data))

    def erase_all(self):
        self._out(0x32, 0, 0)
        end = time.time() + 30
        while self.flash_status() & 1:
            if time.time() > end:
                raise IOError("chip erase did not finish")
            time.sleep(0.05)

    def spi(self, values):
        for reg, value in zip(SPI_REGS, values):
            self.poke(reg, value)

    def start_firmware(self):
        try:
            self.poke(REG_BOOT_FLAG, 1)
            self._out(0x22, 0, 0)
        except usb.core.USBError:
            pass


def enter_boot_loader(port, force):
    dev = device_on(port) or fail("nothing on USB port " + port)
    if ids(dev) != BOOT_ID:
        before = ids(dev)
        fw = Firmware(dev)
        try:
            vendor, chip = fw.identify()
            print("firmware %04x:%04x  vendor %r  chip id %s" % (before + (vendor, chip.hex())))
            if vendor != b"REALSIL\0":
                fail("not a Realtek camera controller; nothing done")
            if chip != b"\x10\x60" and not force:
                fail("chip id %s is untested (tested: 1060); --force to go on anyway" % chip.hex())
            fw.restart_into_boot_loader()
        finally:
            fw.release()
        dev = wait_on(port, lambda d: ids(d) == BOOT_ID) or fail("the boot loader did not appear; replug the camera")
    boot = BootLoader(dev)
    vendor, chip = boot.identify()
    if vendor != b"REALSIL\0":
        fail("the boot loader did not identify as Realtek; nothing done")
    print("boot loader 0bda:5842  chip id %s  flash status 0x%02x" % (chip.hex(), boot.flash_status()))
    return boot


def leave_boot_loader(port, boot):
    boot.start_firmware()
    dev = wait_on(port, lambda d: ids(d) != BOOT_ID)
    if dev is None:
        print("the camera did not come back on its firmware: replug it (the boot loader stays reachable)")
    else:
        print("running firmware again: %04x:%04x" % ids(dev))


def read_twice(boot, size):
    first = boot.read(0, size)
    if boot.read(0, size) != first:
        raise IOError("two reads of the flash differ")
    return first


def save_new(path, data):
    with open(path, "xb") as f:                                   # never overwrite an existing dump
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def cmd_list(args):
    print("%-8s %-10s %s" % ("PORT", "ID", "PRODUCT"))
    for dev in usb.core.find(find_all=True):
        try:
            is_cam = ids(dev) == BOOT_ID or find_command_unit(dev)
        except usb.core.USBError:
            continue
        if is_cam:
            try:
                name = usb.util.get_string(dev, dev.iProduct)
            except (usb.core.USBError, ValueError):
                name = "?"
            print("%-8s %04x:%04x  %s" % ((port_name(dev),) + ids(dev) + (name,)))


def cmd_dump(args):
    if os.path.exists(args.out):
        fail(args.out + " exists")
    boot = enter_boot_loader(args.port, args.force)
    saved = [boot.peek(r)[0] for r in SPI_REGS]
    try:
        boot.spi(SPI_FOR_ACCESS)
        data = read_twice(boot, args.size)
    finally:
        boot.spi(saved)
        leave_boot_loader(args.port, boot)
    save_new(args.out, data)
    print("wrote %s  (%d bytes, sha256 %s)" % (args.out, len(data), hashlib.sha256(data).hexdigest()))


def cmd_flash(args):
    image = open(args.image, "rb").read()
    if len(image) != args.size:
        fail("image is %d bytes, expected %d" % (len(image), args.size))
    if image[0] != 0x02 or image[BOOT_TAG_AT:BOOT_TAG_AT + 2] != b"\x55\xaa":
        fail("image has no 8051 reset jump or no 55 AA boot tag at 0x0FFE")
    if not args.yes:
        fail("this rewrites the camera's firmware; add --yes")
    boot = enter_boot_loader(args.port, args.force)
    boot.spi(SPI_FOR_ACCESS)
    current = read_twice(boot, args.size)
    os.makedirs(args.backup_dir, exist_ok=True)
    backup = os.path.join(args.backup_dir, "backup-%s-%s.bin" % (args.port, time.strftime("%Y%m%d-%H%M%S")))
    save_new(backup, current)
    print("backup of the current flash: " + backup)
    if current == image:
        print("flash already holds this image")
    else:
        # Everything except the boot tag first; the tag only once the rest reads back correctly,
        # so an interrupted write leaves an image the boot ROM will not start (it stays in the boot loader).
        body = bytearray(image)
        body[BOOT_TAG_AT:BOOT_TAG_AT + 2] = b"\xff\xff"
        boot.set_flash_status(0)
        if boot.flash_status() != 0:
            fail("flash stays write-protected; nothing written")
        print("erasing")
        boot.erase_all()
        if boot.read(0, args.size).strip(b"\xff"):
            fail("flash did not erase; camera left in the boot loader, backup: " + backup)
        print("writing")
        for at in range(0, args.size, PAGE):
            boot.write(at, body[at:at + PAGE])
        if boot.read(0, args.size) != bytes(body):
            fail("verify failed; camera left in the boot loader, re-run flash (backup: %s)" % backup)
        boot.write(BOOT_TAG_AT, image[BOOT_TAG_AT:BOOT_TAG_AT + 2])
        if boot.read(0, args.size) != image:
            fail("boot tag did not verify; camera left in the boot loader, re-run flash (backup: %s)" % backup)
        print("written and verified")
    boot.spi(SPI_WHEN_DONE)
    if boot.flash_status() != STATUS_PROTECTED:
        boot.set_flash_status(STATUS_PROTECTED)
    leave_boot_loader(args.port, boot)


def cmd_boot(args):
    dev = device_on(args.port) or fail("nothing on USB port " + args.port)
    if ids(dev) != BOOT_ID:
        fail("the device on %s is not in the boot loader" % args.port)
    leave_boot_loader(args.port, BootLoader(dev))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list").set_defaults(run=cmd_list)
    for name, run in (("dump", cmd_dump), ("flash", cmd_flash), ("boot", cmd_boot)):
        p = sub.add_parser(name)
        p.add_argument("port")
        p.set_defaults(run=run)
        if name != "boot":
            p.add_argument("out" if name == "dump" else "image")
            p.add_argument("--size", type=lambda s: int(s, 0), default=128 * 1024, help="flash size in bytes (default 131072)")
            p.add_argument("--force", action="store_true", help="accept an untested chip id")
        if name == "flash":
            p.add_argument("--yes", action="store_true")
            p.add_argument("--backup-dir", default="backups")
    args = ap.parse_args()
    if os.geteuid() != 0:
        fail("needs root for raw USB access (sudo)")
    args.run(args)


if __name__ == "__main__":
    main()
