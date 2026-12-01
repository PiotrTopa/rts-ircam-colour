#!/usr/bin/env python3
"""Read and write registers of a running Realtek ("REALSIL") USB camera through its UVC extension
unit, without detaching the video driver (works while the camera streams).

    ./rtsreg.py /dev/video2 id
    ./rtsreg.py /dev/video2 read  0x8428 8
    ./rtsreg.py /dev/video2 write 0x842a 0x80

Reads of anything but 0xFE21 return 0xBB on stock firmware (see README: debug unlock). Writes are
not locked. Only the commands used here are sent: on at least one camera of this family an
unsupported command leaves the command handler refusing everything until the camera loses power.
"""
import ctypes
import fcntl
import os
import sys

GUID_LE = bytes.fromhex("8ca72912b4479440b0cedb07386fb938")
UVCIOC_CTRL_QUERY = 0xC0107521
SET_CUR, GET_CUR = 0x01, 0x81


class Query(ctypes.Structure):
    _fields_ = [("unit", ctypes.c_uint8), ("selector", ctypes.c_uint8), ("query", ctypes.c_uint8),
                ("size", ctypes.c_uint16), ("data", ctypes.c_void_p)]


class Camera:
    def __init__(self, node):
        base = os.path.realpath("/sys/class/video4linux/%s/device/.." % os.path.basename(os.path.realpath(node)))
        raw, at, self.unit = open(base + "/descriptors", "rb").read(), 0, None
        while at + 3 <= len(raw) and raw[at]:
            if raw[at + 1] == 0x24 and raw[at + 2] == 0x06 and raw[at + 4:at + 20] == GUID_LE:
                self.unit = raw[at + 3]
            at += raw[at]
        if self.unit is None:
            sys.exit("no Realtek command extension unit on " + node)
        self.fd = os.open(node, os.O_RDWR)
        self._xu(10, SET_CUR, bytes([0xFF, 0, 0, 0, 0, 0, 0, 0]))

    def _xu(self, selector, query, data):
        buf = (ctypes.c_uint8 * 8)(*data)
        fcntl.ioctl(self.fd, UVCIOC_CTRL_QUERY, Query(self.unit, selector, query, 8, ctypes.addressof(buf)))
        return bytes(buf)

    def _command(self, op, addr, count):
        self._xu(10, SET_CUR, bytes([0x00, op, addr & 0xFF, addr >> 8, count, 0, 0, 0]))

    def vendor(self):
        self._command(0xD0, 0, 8)
        return self._xu(11, GET_CUR, bytes(8))

    def read(self, addr, count):
        out = bytearray()
        while len(out) < count:
            n = min(8, count - len(out))
            self._command(0xC2, addr + len(out), n)
            out += self._xu(11, GET_CUR, bytes(8))[:n]
        return bytes(out)

    def write(self, addr, data):
        for i in range(0, len(data), 8):
            chunk = bytes(data[i:i + 8])
            self._command(0x82, addr + i, len(chunk))
            self._xu(11, SET_CUR, chunk + bytes(8 - len(chunk)))


def main():
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    cam, what = Camera(sys.argv[1]), sys.argv[2]
    if what == "id":
        print("vendor %r  chip id %s" % (cam.vendor(), cam.read(0xFE21, 2).hex()))
    elif what == "read":
        addr, count = int(sys.argv[3], 0), int(sys.argv[4], 0) if len(sys.argv) > 4 else 1
        data = cam.read(addr, count)
        for i in range(0, count, 16):
            print("%04x  %s" % (addr + i, data[i:i + 16].hex(" ")))
    elif what == "write":
        cam.write(int(sys.argv[3], 0), [int(v, 0) for v in sys.argv[4:]])
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
