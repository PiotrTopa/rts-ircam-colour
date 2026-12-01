#!/usr/bin/env python3
"""Build a colour firmware image for the "IR B/W" half of the dual-lens module from your own dumps.

    ./make_colour_image.py IR_DUMP.bin RGB_DUMP.bin OUT.bin [--saturation 72] [--no-debug-unlock]

IR_DUMP.bin   flash dump of the IR / B&W camera (2ab8:c101), made with rtsflash.py
RGB_DUMP.bin  flash dump of the colour camera on the same module (2ab8:a101); only its image-tuning
              values (colour matrix, white balance, denoise) are copied

Every patch site is checked against the bytes it expects, so a different firmware build is refused
instead of being corrupted. No firmware is distributed with this tool.
"""
import argparse
import hashlib
import sys

TESTED_IR = "90980b4da471b02c1aef303d73ddfe34660bf6cacf48870df7c64dcf7829319c"
TESTED_RGB = "7f8ed062f74c55af5a853857cd66a17f87a7ca66b517936bdbf17e22bafad9a4"

TABLE = 0x7000            # image-tuning table: 0x15, 16-bit big-endian (length + 8), ...
COMMON = 0x746A           # both tables are laid out the same up to here
IR_EXTRA = 0x8BC          # the IR table then has a block the RGB table lacks; the rest lines up again


def fail(msg):
    sys.exit("error: " + msg)


def table_end(img, name):
    if img[TABLE] != 0x15:
        fail("%s: no tuning table at 0x7000" % name)
    return TABLE + (img[TABLE + 1] << 8 | img[TABLE + 2]) - 8


def replace(img, at, old, new, what):
    old, new = bytes.fromhex(old), bytes.fromhex(new)
    if img[at:at + len(old)] != old:
        fail("unexpected bytes at 0x%05x (%s): this is a different firmware build" % (at, what))
    img[at:at + len(new)] = new


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("ir"), ap.add_argument("rgb"), ap.add_argument("out")
    ap.add_argument("--saturation", type=int, default=72, help="power-on saturation, 0..128 (default 72)")
    ap.add_argument("--base-gain", type=lambda s: int(s, 0), default=0x48,
                    help="chroma gain at the default saturation (default 0x48, as the colour camera)")
    ap.add_argument("--no-debug-unlock", action="store_true", help="leave the register read commands locked")
    a = ap.parse_args()
    ir, rgb = bytearray(open(a.ir, "rb").read()), open(a.rgb, "rb").read()
    if len(ir) != 131072 or len(rgb) != 131072:
        fail("both dumps must be 131072 bytes")
    if not 0 <= a.saturation <= 128 or not 0 <= a.base_gain <= 255:
        fail("saturation is 0..128, base gain 0..255")
    for name, img, tested in (("IR", ir, TESTED_IR), ("RGB", rgb, TESTED_RGB)):
        if hashlib.sha256(img).hexdigest() != tested:
            print("note: %s dump is not the tested build; relying on the per-patch byte checks" % name)

    # 1. The saturation routine ends by writing 0 to the two chroma gain registers (0x842A, 0x842C).
    #    Write the gain it has just computed instead:  clr a  ->  mov a, r7
    replace(ir, 0x4067, "90c01feff090842ae4f090842cf022", "90c01feff090842aeff090842cf022", "saturation routine")

    # 2. The chroma gain used at the default saturation is initialised to 0. Same 18 bytes, reordered,
    #    now set it (the contrast base 0x26 that follows is kept).
    replace(ir, 0x38F6, "90c18e04f0a3e4f090c4c1f090c4c27426f0",
            "90c18e04f0a3e4f090c4c174%02xf0a37426f0" % a.base_gain, "chroma base gain")

    # 3. The saturation control's default is 0. An empty hook (a lone ret) is called right after the
    #    control defaults are set up: use it to set default and current value. Free flash follows it.
    hook = "90c96d74%02xf0a3a3f0a3a3f022" % a.saturation
    for at in (0x102F, 0x1F01F):                                  # the block exists twice
        replace(ir, at, "22" + "ff" * (len(hook) // 2 - 1), hook, "init hook")

    # 4. Colour matrix, white balance and denoise values: the IR table has none that are usable.
    #    Copy the colour camera's (tuned for its own sensor, so colours are approximate).
    ir_end, rgb_end = table_end(ir, "IR"), table_end(rgb, "RGB")
    tail = ir_end - (COMMON + IR_EXTRA)
    if ir_end - rgb_end != IR_EXTRA or ir[TABLE + 0xA8:COMMON] != rgb[TABLE + 0xA8:COMMON] or tail <= 0:
        fail("the two tuning tables do not line up as expected")
    ir[COMMON + IR_EXTRA:ir_end] = rgb[COMMON:COMMON + tail]

    # 5. Optional: commands C1/C2/C3 (read IDATA/XDATA/code) answer 0xBB unless a flag is set.
    #    jnz -> sjmp makes them always answer, which allows live tuning (rtsreg.py).
    if not a.no_debug_unlock:
        replace(ir, 0xB22A, "90c829e0700e", "90c829e0800e", "debug read lock")

    with open(a.out, "xb") as f:
        f.write(ir)
    print("wrote %s  sha256 %s" % (a.out, hashlib.sha256(ir).hexdigest()))


if __name__ == "__main__":
    main()
