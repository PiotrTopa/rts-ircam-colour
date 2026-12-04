# Colour from the "IR B/W" half of a dual-lens USB camera module

Cheap dual-lens USB camera modules ("2MP 1080P dual lens USB camera module, RGB + IR", sold on
AliExpress and similar under many names, often advertised as AR0230) have one colour camera and one
black-and-white infrared camera on the same board. On the module examined here the black-and-white
camera has an ordinary **colour sensor**: it is monochrome only because its firmware sets the
chroma gain to zero and its lens passes infrared only.

This repository documents how to turn that camera into a second colour camera:

1. replace its lens with one that has an IR-cut filter (hardware, a standard M12 lens swap);
2. dump its firmware over USB, patch a few bytes, and write it back (the tools here).

No firmware is distributed. The patcher works on the dumps you take from your own module.

> **This can brick a camera.** It worked on the one module described below. Other modules that look
> the same may carry different chips, sensors or firmware builds. The tools refuse what they do not
> recognise, but nothing here is guaranteed. Read "Risk and recovery" first.

## The module this was done on

| | Colour camera | IR / B&W camera |
|---|---|---|
| USB ID | `2ab8:a101` "RGB Camera" | `2ab8:c101` "IR Camera" |
| Controller | Realtek, identifies as `REALSIL`, chip id `10 60` | same |
| Flash | 128 KiB SPI | same |
| Firmware build date | 09/13/22 | 08/11/22 |
| Sensor (from the firmware's init table) | not identified, I2C address `0x90` | OV2735, I2C address `0x78` |
| Out of the box | colour | greyscale (U and V constant 128), 850 nm lens |

The two cameras are separate USB devices on one board with one cable each. Both expose the Realtek
extension unit `{1229a78c-47b4-4094-b0ce-db07386fb938}` (unit 4, selectors 10 and 11) and drop into
the Realtek boot loader `0bda:5842` "USB Boot" on request.

**Does this apply to your module?** Likely, if `lsusb -v` shows that extension-unit GUID on the
B&W camera, and `rtsflash.py` reports vendor `REALSIL`. Whether the patch applies depends on the
firmware build: `make_colour_image.py` checks every byte it replaces and stops if they differ.
If your B&W camera has a true monochrome sensor, no firmware change will give colour.

## Procedure

Linux, Python 3, `python3-usb` (pyusb), `ffmpeg` and `v4l-utils` for the checks.

### 1. Find the cameras

```
sudo ./rtsflash.py list
PORT     ID         PRODUCT
1-6      2ab8:c101  IR Camera
1-2      2ab8:a101  RGB Camera
```

### 2. Dump both, and keep the dumps

```
sudo ./rtsflash.py dump 1-6 ir-factory.bin
sudo ./rtsflash.py dump 1-2 rgb-factory.bin
```

Each dump is read twice and compared. The cameras restart on their own firmware afterwards.
Keep `ir-factory.bin` somewhere safe: it is the way back.

### 3. Build the colour image

```
./make_colour_image.py ir-factory.bin rgb-factory.bin ir-colour.bin
```

The colour camera's dump is used only for its image-tuning values (colour matrix, white balance,
denoise). Options: `--saturation N` (power-on saturation, default 72), `--base-gain N` (chroma gain
at the default saturation, default 0x48), `--no-debug-unlock`.

### 4. Write it to the B&W camera

```
sudo ./rtsflash.py flash 1-6 ir-colour.bin --yes
```

The current flash is saved to `backups/` first, the write is verified, and the camera restarts.
To go back: `sudo ./rtsflash.py flash 1-6 ir-factory.bin --yes`.

### 5. Swap the lens and focus

The stock lens of the B&W camera carries an infrared band-pass filter (it looks like a mirror) and
blocks visible light. Replace it with an M12 lens that has an IR-cut filter, then focus it:

```
./focus_preview.py /dev/video2 /dev/video4      # open http://<host>:8713/
# /dev/videoN numbers can swap on replug; /dev/v4l/by-id/usb-*-video-index0 names stay fixed
```

The page shows both cameras live with a sharpness number each (the JPEG frame size). Point the
camera at a detailed, well-lit scene at the distance you care about, keep it still, and turn the
lens until the number peaks. Lock the lens with its ring or a drop of varnish.

If the new lens will not focus because it needs to sit further from the sensor than the stock holder allows,
a printed spacer under the holder fixes it. The spacer used here, the module's measured dimensions and a
windscreen mount for it are in the chris-roadsense repository:
[docs/DUALCAM.md](https://github.com/PiotrTopa/chris-roadsense/blob/main/docs/DUALCAM.md)
(CAD sources in `hardware/dualcam/`).

### 6. Check

```
v4l2-ctl -d /dev/video2 -L | grep saturation     # default=72 after the patch, was 0
```

A captured frame should now have chroma. Colours are approximate: the tuning values come from the
other camera's sensor. With the debug unlock in place, `rtsreg.py` reads and writes the image
processor's registers on the running camera for further tuning.

## What the patch changes

Offsets are for the IR firmware build above (SHA-256 of the dump
`90980b4d…7829319c`; the dump also contains the camera's serial number, so yours will differ in a
few bytes and the patcher falls back to its per-site checks).

| # | Offset | Change | Why |
|---|---|---|---|
| 1 | `0x406F` | `E4` → `EF` (`clr a` → `mov a, r7`) | The saturation routine computed a gain, then wrote 0 to the chroma gain registers `0x842A` and `0x842C`. Now it writes the gain. |
| 2 | `0x38F6` | 18 bytes reordered | The chroma gain used at the default saturation (`0xC4C1`) was initialised to 0. Now `0x48`, the value the colour firmware uses. |
| 3 | `0x102F`, `0x1F01F` | empty hook → 13 bytes | Sets the saturation control's default and current value to 72 (was 0). The hook is called right after the control defaults are initialised. |
| 4 | `0x7D26`–`0x8420` | copied from the colour firmware's table at `0x746A` | Colour matrix, white balance and denoise values. The IR table has no usable colour matrix. |
| 5 | `0xB22E` | `70` → `80` (`jnz` → `sjmp`) | Optional. Unlocks the read commands (see below). |

Changes 1 and 2 are what produce colour. With only change 1, colour appears only when saturation
is set above its default.

## How it was found

- The image processor outputs YUV with U = V = 128 on every pixel, and the UVC saturation control
  has no effect: the monochrome is forced in firmware, not in the sensor.
- Writing the colour camera's firmware to the B&W camera gives a camera that enumerates but sends
  no frames: the two halves use different sensors. So the B&W firmware has to be patched instead.
- Both firmwares are builds of the same Realtek code base with a per-sensor driver in a patch area
  (`0x2000`–`0x6FFF`) and an image-tuning table at `0x7000`. The sensor init table at `0x1844` in the
  IR image is the OV2735 sequence (`FD 00, 2F 10, 34 00, 30 15, …`), a colour Bayer sensor.
- Unlocking the read commands (change 5) allowed comparing the register state at saturation 0 and
  128 on the running camera. Only a RAM variable changed, no hardware register, which led to the
  saturation routine in the sensor driver (`0x4034`) and its two forced zeroes.
- Writing `0x80` to `0x842A` and `0x842C` on the streaming camera gave colour immediately, before
  any flash change.

## Protocol notes

Running firmware, extension unit 4: selector 10 takes an 8-byte command
`[group, op, addrLo, addrHi, lenLo, lenHi, 0, 0]`, selector 11 carries the data.

| Command | Use |
|---|---|
| `FF 00 …` | reset the command state (send first) |
| `00 D0`, 8 | vendor string, `REALSIL\0` |
| `00 CD page`, 8 | status pages (page 1: sensor format bytes and I2C address; page 2: build date) |
| `00 C2 addr`, n | read XDATA. Stock firmware answers `BB` for everything except `0xFE21` (chip id) unless the flag at `0xC829` is set |
| `00 C1`, `00 C3` | read IDATA, read code memory (same lock) |
| `00 82 addr`, n | write XDATA, then n data bytes to selector 11. Not locked |

Send only commands the firmware has: on another camera of this family an unsupported command left
the command handler refusing everything until the camera lost power.

Boot loader (`0bda:5842`), entered by writing 1 to `0xFF92` and sending vendor request `40 01`
(wIndex 7): vendor requests `C0 2E` / `40 2F` read and write 4 KiB of flash, `40 32` erases the chip,
`C0 30` / `40 31` read and write the flash status register, `C0 25` / `40 24` read and write a
register, `40 22` restarts the firmware. `rtsflash.py` is the reference.

Image-processor registers seen: `0x8427` contrast, `0x842A` / `0x842C` chroma gains,
`0x8429` / `0x842B` chroma offsets.

## Risk and recovery

- The boot loader is in the controller's ROM. A camera whose flash holds a bad image, or no boot
  tag (`55 AA` at `0x0FFE`), still appears as `0bda:5842` and can be reflashed:
  `sudo ./rtsflash.py flash PORT ir-factory.bin --yes`. `rtsflash.py` writes the boot tag last for
  that reason.
- An image that carries the boot tag but hangs before USB comes up is not recoverable over USB.
  That needs an SPI programmer on the flash chip. It did not happen here, but it can.
- Tested on one module, on Linux, chip id `10 60`, 128 KiB flash. `rtsflash.py` refuses other chip
  ids without `--force`.
- Dumping is read-only, but it does restart the camera through its boot loader.

## Files

| File | Purpose |
|---|---|
| `rtsflash.py` | list cameras, dump and write the flash through the boot loader |
| `make_colour_image.py` | build the patched image from your two dumps |
| `rtsreg.py` | read and write registers on the running camera |
| `focus_preview.py` | live web preview with a sharpness number, for focusing |

## Credits

The extension-unit and boot-loader protocol for this Realtek controller family was documented by
[Spectrum3847/SpectrumJetson](https://github.com/Spectrum3847/SpectrumJetson)
(`docs/SWYFT-CAMERA-FIRMWARE.md`, from a capture of Realtek's CameraDump tool), and the
register-access commands by [SeeleVolleri/research_0jcxg0](https://github.com/SeeleVolleri/research_0jcxg0).
The code here is an independent implementation of that protocol.

## Licence

MIT. Realtek, OmniVision and other names belong to their owners; this project is not affiliated
with any of them.
