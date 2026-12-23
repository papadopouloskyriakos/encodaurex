# MIC ULTRA+ overlay candidate

For the fitted 24 MHz ULTRA V3, see the [machine driver and ADC measurements](ultra-v3/README.md).
The rest of this page describes the earlier 12.288 MHz candidate.

**UNVALIDATED on physical hardware. NOT installed.** This original candidate
targets the Cubie A7Z with Radxa kernel `6.6.98-8-aw2511`. The physical MIC
ULTRA+ was unavailable during development. Offline compilation, tree merging
and driver review do not establish electrical compatibility or working audio.

Only the original [overlay source](cubie-a7z-mic-ultra.dts) and a
[file-only structural validator](../../tools/check_overlay.py) are distributed.
Stock device trees, vendor source snapshots, driver binaries, compiled overlays
and private inspection records are excluded. The source remains byte-identical
to the final candidate tested during the earlier build-only work.

## Wiring assumptions

| Header pin | A733 pin | Intended function |
| --- | --- | --- |
| 3 | PJ23 | TWI7 SDA |
| 5 | PJ22 | TWI7 SCL |
| 12 | PB5 | I2S0 BCLK output |
| 35 | PB6 | I2S0 LRCLK output |
| 38 | PB8 | I2S0 DIN0 from codec |
| 40 | PB7 | I2S0 DOUT0 to codec |

The codec is `wlf,wm8960` at `0x1a`. A fixed-clock node describes a physical
12.288 MHz oscillator assumed to be on the HAT. It does not create that clock
or drive an MCLK GPIO. PB4 and header pin 36 are not muxed for MCLK.

The CPU supplies BCLK and LRCLK. At 48 kHz, two 32-bit bus slots require
3.072 MHz BCLK. Explicit FIFO maps use DIN0 and DOUT0 channels 0 and 1.
The intended analog paths are stereo line input through LINPUT3 and RINPUT3
and headphone output through HP_L and HP_R. No mixer gains, analog bypass,
microphone bias or speaker routes are applied.

The candidate disables the conflicting stock pinctrl self-test node. It was
unbound in the inspected release. No other enabled device-tree claim on the
six pins was found. Debugfs pin ownership was unavailable, so actual runtime
pin locks were not verified. Any changed overlay stack needs a fresh review.

## Driver and clock review

The existing vendor machine driver is `allwinner,sunxi-snd-mach`. The inspected
kernel provides its machine and I2S drivers but disables the WM8960 codec option.
A matching external `snd-soc-wm8960.ko` was built and statically checked earlier.
It was not installed or loaded. A module build alone does not prove binding,
DMA, regulator behavior or audio operation.

CPU `pll-fs` 1 and `mclk-fs` 256 request 24.576 MHz and 12.288 MHz at 48 kHz.
Both codec frequency points are 12.288 MHz. Input mode 1 and factor 1 preserve
the physical input frequency. Output mode 0 and explicit factor 0 disable PLL
output. The matched parser accepts that zero instead of substituting a default.
Playback uses PLL id 0 and capture id 1. Both reach SYSCLK_AUTO with nonzero
input, and the divider argument is the valid divide-by-one bitfield zero.
No stock WM8960 patch or extra machine driver was needed for this reviewed
callback sequence. This is limited to 48 kHz stereo.

Regulator properties are omitted because the HAT supply topology is unknown.
Dummy regulator acceptance would not prove correct power. Oscillator presence,
logic levels, power rails and the actual ADCLRC/DACLRC wiring require physical
confirmation before activation.

## Recorded offline checks

The earlier build used DTC 1.7.2 with `-@` and emitted no compile diagnostics.
Two builds produced identical bytes. Real `fdtoverlay` merged the candidate
into a sanitized copy of the exact installed base. Baseline and merged
decompilation each emitted the same 364 diagnostic lines, with no new warnings
and no suppressed warnings. Full dt-schema validation was not run.

The structural validator checked existing properties against an allowlist,
phandles, codec and DAI links, clocks, status, routes, stereo maps and pin claims.
Ten invalid variants were rejected. A separate userspace harness checked six
clock callback cases and seven negative controls with mocked register access.
Those callback checks did not execute kernel or device code.

A second file-only merge on the A7Z used its untouched 195337-byte installed
DTB. Incoming overlay and merged output stayed in anonymous memory. Structural
checks passed, the base hash was unchanged and selected live nodes remained
unchanged. No boot or live device-tree configuration was modified.

| Artifact from that check | SHA-256 |
| --- | --- |
| Original DTS included here | `6416be8c47a3f447a90a74b964876e04cba274ba97c356e1fde9449e776dcb51` |
| DTBO built with DTC 1.7.2 | `26d89423f4b5a375933fba36df1b00b5ad76c3f00a94263169e497f92754a935` |
| Untouched installed release DTB | `cc8c23843a4985af18d60ae477f7d2bff4b42010363a812803d3b0e9171235ed` |

Before publication, a separate development-host test extracted authenticated
distro DTC 1.6.1 and libfdt packages into a private workspace without installing
them. Compilation produced the same DTBO hash above with no diagnostics.
`fdtoverlay` merged the saved sanitized base and the portable validator passed
all structural checks and ten negative controls. Baseline and merged
decompilation emitted the same 383 diagnostic lines with this compiler, after
normalizing filenames only. Five additional host tests cover malformed FDT
input, pin ownership and read-only CLI failure. This was a file-only check,
separate from the earlier on-board memory-only merge. No hardware was contacted.

## Repeat file-only checks

Use an ordinary private workspace and an independently obtained copy of the
same release DTB. Review its identity and active overlay stack first. With
`dtc` and `fdtoverlay` already available, run from the project root.

```sh
ea_overlay_dir=$(mktemp -d)
dtc -@ -I dts -O dtb -o "$ea_overlay_dir/mic-ultra.dtbo" \
  hardware/cubie-a7z/cubie-a7z-mic-ultra.dts
fdtoverlay -i "$ea_base_dtb" -o "$ea_overlay_dir/merged.dtb" \
  "$ea_overlay_dir/mic-ultra.dtbo"
python3 -B tools/check_overlay.py "$ea_base_dtb" "$ea_overlay_dir/merged.dtb" \
  --negative-checks
```

Set `ea_base_dtb` to that private local copy. The validator reads files only
and prints a structural summary and hashes. It never writes a device tree or
accesses hardware. Compiler versions can change binary layout. Verify the
resulting structure and diagnostics as well as hashes. Do not install the
merged test tree or treat these commands as an activation procedure.

## Next checkpoint and recovery

After the [2026-12-20 J3 incident](../../docs/HARDWARE-2026-12-20.md), the
owner reported the repair complete. J3 remains unused. The delivered ULTRA V3
has a part marked `24.00`, not evidence for this candidate's assumed 12.288 MHz
clock. The [digital playback checks](../../docs/PLAYBACK.md#alsa-evidence-and-limits)
used a different configuration. Do not install this candidate on that basis.

Identify the unpowered HAT revision first. Confirm its codec, oscillator,
address, power and pinout against the manufacturer reference. Stop if any
assumption above differs or another enabled device owns the pins.

Before a later authorized bring-up, retain a known working stock boot entry
and a way to restore the card offline if headless access fails. Keep any audio
overlay and module changes separately removable. A rollback must restore the
stock boot configuration, not overwrite a working base DTB with a test merge.
No installation or reboot is part of this candidate's validation.

After binding and clocks are separately verified, follow the
[bench sequence](../../docs/VALIDATION.md) with low levels and input monitoring
off. Confirm left-only, right-only and stereo line capture, headphone playback
and full-duplex cable loopback before using a cassette. Physical tape and
[Live Tape](../../docs/CHARTER.md#live-tape) remain open.

## Primary sources

- [Radxa A7Z header pinout](https://docs.radxa.com/en/cubie/a7z/hardware-use/pin-gpio)
- [RaspiAudio MIC ULTRA+ guide and line input assignment](https://forum.raspiaudio.com/t/ultra-installation-guide/21)
- [Radxa release packaging 6.6.98-8](https://github.com/radxa-pkg/linux-aw2511/tree/6.6.98-8)
- [Matched vendor machine driver](https://github.com/radxa/allwinner-bsp/blob/65cfe558f1b1fee58e1f128378b98e3ac206500f/drivers/sound/platform/snd_sunxi_mach.c)
- [Matched clock parser](https://github.com/radxa/allwinner-bsp/blob/65cfe558f1b1fee58e1f128378b98e3ac206500f/drivers/sound/platform/snd_sunxi_mach_utils.c)
- [Matched I2S driver](https://github.com/radxa/allwinner-bsp/blob/65cfe558f1b1fee58e1f128378b98e3ac206500f/drivers/sound/platform/snd_sunxi_i2s.c)
- [Matched A733 clock adapter](https://github.com/radxa/allwinner-bsp/blob/65cfe558f1b1fee58e1f128378b98e3ac206500f/drivers/sound/platform/platforms/snd_sun60iw2_i2s.c)
- [Matched WM8960 driver](https://github.com/radxa/kernel/blob/a61533cb60a9bf92c4a449ed4b99b8c889bd18f7/sound/soc/codecs/wm8960.c)
- [Matched WM8960 device-tree binding](https://github.com/radxa/kernel/blob/a61533cb60a9bf92c4a449ed4b99b8c889bd18f7/Documentation/devicetree/bindings/sound/wlf,wm8960.yaml)
