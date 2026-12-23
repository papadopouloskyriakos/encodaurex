# ULTRA V3 machine driver

This machine driver is for the lab's 24 MHz WM8960 configuration on the Radxa
Cubie A7Z with kernel `6.6.98-8-aw2511`. It is not a Raspberry Pi driver or a
replacement for the Cubie's HDMI driver. The [original file-only overlay](../README.md)
uses a different clock and is **not compatible** with this driver.

## Serial format

Both endpoints use I²S with normal polarity, two 32-bit slots, 48 kHz and
the Cubie providing bit and frame clocks. The most significant bit follows
the frame transition by one bit clock. On this BSP, selecting I²S with
`snd_soc_dai_set_fmt()` does not by itself set that delay. The vendor's
`snd_sunxi_extparam_set_state_sync()` notifies the controller of `data_late`
before the controller sets its format. Without that step, a quiet negative
ADC sample can be read as a large positive sample. A controller-internal
loop can still pass because it bypasses the codec serial link.

The format and clock setup runs on the first stream only. Opening the
opposite direction leaves the shared clocks intact. The BSP format
payload lives until the sound card is released. There is no software
rescaling or sign correction in the PCM path.

## Measured on the Cubie

On 2026-12-23 the unplugged line jack was tested with direct line gains
at −6 dB, output monitoring off, controller loop off and native stereo
`S32_LE` capture at 48 kHz. Each reading used 48,000 settled frames.
Before the correction both controller offsets read zero and the codec cache
showed 32-bit I²S. No sample was negative, even with ADC gain at unity.
In the first unity window 2,749 left and 6,460 right samples were within
0.1% of positive full scale. The cached codec setting is not a pin measurement.

After reboot with the corrected module, both offsets read one. Both sample
signs appeared and eight low bits remained zero instead of seven. No sample
in either channel was near full scale in any of five settled windows.

| ADC digital gain | Left AC RMS in dBFS | Right AC RMS in dBFS |
| --- | ---: | ---: |
| Unity | −92.51 | −92.28 |
| −12 dB | −104.64 | −104.25 |
| −36 dB | −128.75 | −128.53 |
| Digital mute | All samples zero | All samples zero |
| Unity repeated | −92.40 | −92.13 |

These are open-jack readings, **not** a calibrated noise floor or a test
of the MP3 player. The original mixer settings, including muted line routes,
were restored. The installed project sink also passed the controller-internal
loop with this module in both stream-opening orders. All 642,904 checked
stereo frames per run matched, with no reported XRUN. That loop does not
test the headphone output. For the next physical check, use the
[stereo bench steps](../../../docs/VALIDATION.md#physical-bench-checks).
Verify independent left and right signals before drawing conclusions about
the jack, channel separation or cassette performance.

## Build without installing

Copy `Kbuild`, `ea-ultra-v3.c` and `clock-policy.h` to a private build
directory. Use the matching kernel build tree and module symbol versions.
If the headers package omits `snd_sunxi_common.h`, copy the [pinned BSP
header](https://github.com/radxa/allwinner-bsp/blob/65cfe558f1b1fee58e1f128378b98e3ac206500f/drivers/sound/platform/snd_sunxi_common.h)
to that directory. Its SHA-256 is
`6906c5d57f0bc7071213b607faf8310e214a3ae2a12ee4f03edccfb29f880b97`.
Run the following from the build directory on the matching system.

```sh
make -C /lib/modules/6.6.98-8-aw2511/build M="$PWD" modules
```

This builds only the machine module. It does not build the codec, activate
an overlay, install a module or change boot settings. Building for another
kernel requires a new driver and clock review.
