# DSCope U2P20 and U3P100 Python API and CLI

Version 0.1.

Python 3.9+ calls DreamSourceLab's `libsigrok4DSL` through `ctypes`.
Use the Python API or CLI to list and open supported DSCope devices, set their modes and
record a buffered DSO waveform from one or both inputs.

## Python API

Run scripts from the project root to import the local `dscope` package.
`Scope()` finds the shared library in `native/` and FPGA resources in `res/`.
If the package is installed in another project, pass those paths explicitly.

```python
from dscope import Scope, Trigger

with Scope() as scope:
    for number, device in enumerate(scope.list_devices(), start=1):
        print(number, device.name)
    scope.open(1)
    frame = scope.capture(
        channels=(0,), trigger=Trigger(channel=0, edge="rising", level_adc=93),
        sample_rate_hz=1_000_000, samples=16_384, mv_div=100, timeout=10,
    )

codes = frame.samples_by_channel[0]  # bytes, one integer ADC code per sample
print(len(codes), frame.sample_rate_hz)
```

Use `Scope(model="u2p20")` or `Scope(model="u3p100")` to filter discovery.
With no model filter, `open()` accepts a one-based number or a `Device`
returned by `list_devices()` in the same session. `quiet=True` silences the
native driver log. `scope.voltage_ranges()` reads supported mV/div settings at
the probe tip. Set `Scope(probe_factor=10)` to use a 10× probe for the session.
Omit the selection to open the sole connected device. Use `Trigger()` or omit
the trigger settings for an automatic frame. Call `capture()` again for another
frame. `configure()` applies modes to the open device. Each capture selects DSO
mode and applies its own `operation_mode` and channel settings.

Use `Trigger(channel=0, level_mv=500)` to set a threshold of 500 mV at the
probe tip. `Scope(calibration=...)` uses the same profile for the threshold
and for `frame.millivolts(0)`. For nominal conversion, pass the probe factor
to `capture()` if the probe attenuates the signal. `frame.level_adc` records
the code sent to the device, or a pair of codes for a combined trigger.

Use `Trigger(combine="or", level_mv=(500, 750))` or `combine="and"` with
`channels=(0, 1)` for a combined hardware trigger. A single threshold
applies the same value to both channels. A pair is ordered CH0, CH1. The
edge applies to both, and voltage thresholds use each channel's own scale.

The frame stays available after the session closes. Use
`frame.millivolts(0, zero_adc=129, probe_factor=10)` for the nominal scale with
a 10× probe, replacing `129` with your measured zero code. Omit `zero_adc` to
use the hardware zero reported by the driver. Pass `mv_per_code` instead of
`probe_factor` to use a measured scale at the probe tip.

To save the raw frame and its settings as YAML, call `save_yaml` explicitly.

```python
from dscope.capture import save_yaml

save_yaml(frame, "capture.yaml")
```

## DC calibration

To calibrate both channels with an existing hardware calibration, run from
the project root and follow the three prompts.

```powershell
py -m dscope calibrate --channels "0,1" --mv-div 2000 --probe 10 --reference 5V --out calibration-dual.json
py -m dscope capture --calibration calibration-dual.json
```

With 10× probes on both channels, short both probe tips to ground, then move
the measured 5 V DC reference to CH0 and CH1 in turn. The Python wrapper fits
a separate zero and scale for each channel.
The CLI writes both entries to one JSON file after both fits succeed.
Add `--hardware` to run and save DSView hardware calibration before the
three measurements. The first prompt asks you to disconnect both probes.
For hardware calibration alone, run `py -m dscope calibrate --hardware`.

Python callers can use `scope.calibrate_hardware()` with both probes disconnected
and `scope.fit_calibration(zero, reference, reference_mv=5000, channel=0)` to fit
captured frames in Python. Combine the fitted entries in a `Calibration`
object to save both channels in one file.

For a profile that applies with only CH0 enabled, use the following commands.

```powershell
py -m dscope calibrate --mv-div 2000 --probe 10 --reference 5V --out calibration-ch0.json
py -m dscope capture --calibration calibration-ch0.json
```

In Python you can make a calibration from two `Waveform` objects with
`Calibration.from_frames(zero, reference, reference_mv=5000).save("calibration.json")`.
Pass the JSON path or a `Calibration` object to `Scope`.

```python
from dscope import Scope

with Scope(calibration="calibration-ch0.json") as scope:
    scope.open()
    frame = scope.capture(channels=(0,), mv_div=2000, sample_rate_hz=1_000_000, samples=16_384)

millivolts = frame.millivolts(0)
```

Use the calibration with the same physical scope and probe. The profile is
checked against the selected model at open and against range, enabled
channels, and normal DC mode before acquisition. The Python conversion
preserves the original ADC samples.
New profiles store the probe factor and the scale at the tip. For an older
profile without `probe_factor`, pass the factor used to fit it, for example
`Scope(calibration="calibration-ch0.json", probe_factor=10)` or
`py -m dscope capture --calibration calibration-ch0.json --probe 10`.

## Build a wheel

Run from the project root with Python 3.9 or newer.

```powershell
py -m pip wheel --no-deps --wheel-dir dist .
```

On Linux use `python3` in place of `py`. This builds
`dist/dscope_u2p20-0.1-py3-none-any.whl` from the same `dscope/` sources.
The wheel contains the Python API and CLI. When installing it into another
project, point `Scope(library=..., resources=...)` or the CLI to the native
library and resources for the target platform.

## Windows x64

Use 64-bit Python. Connect the scope, verify that DSView sees it, then close
DSView to release its USB interface. The Windows x64 DLLs and FPGA bitstream
are already in the project. Open PowerShell in the project root.

```powershell
py -m dscope list
py -m dscope capture
```

`capture` defaults to an automatic CH0 frame in millivolts at 1 MS/s with
16,384 samples. Use `--probe 10` for a 10× probe, `--raw` for ADC codes, or
`--out capture.yaml` to save the waveform. If multiple devices are
connected, pass `--device N` with the number from `list`.

`--mv-div` and `Scope.capture(mv_div=...)` use mV per division at the probe tip.
For example, `--mv-div 1000 --probe 10` and
`scope.capture(mv_div=1000, probe_factor=10)` both set 1 V/div at the tip.
Use `list --verbose --probe 10` to see supported scales with that probe. If
you omit the scale, the API uses a range inferred from a saved calibration or
the default hardware setting, which gives 10 V/div with a 10× probe.

### Waveforms and trigger

Connect a signal that crosses the chosen threshold. The first command
triggers on CH0 at 500 mV at a 10× probe tip. The second uses a saved
two-channel calibration and one threshold per input.

```powershell
py -m dscope capture --trigger 0 --level 500mV --probe 10 --mv-div 2000
py -m dscope capture --trigger or --level "500mV,750mV" --calibration calibration-dual.json --out capture.yaml
```

Use `--edge falling` for a falling edge and `--level 93adc` for a raw
trigger code. `and` and `or` select both channels by default. Two thresholds
are ordered CH0, CH1. A saved calibration applies to the voltage threshold
and the voltage output. The CLI reads the probe factor from the profile and
can infer the channels and vertical scale when they are unambiguous.

The sample rate is per channel. Use an exact divisor of the device's
per-channel maximum. With one or two enabled channels respectively, the
U2P20 supports up to 200 or 100 MS/s and the U3P100 up to 1,000 or 500 MS/s.
The driver supplies the minimum rate, input ranges, ADC references, and
buffered depth. Use an even sample count of at least 1024. The command
prints the actual number of samples received.

Use the [Python API](DOCS.md#python-api-reference) for AC coupling,
pretrigger position, custom timeouts, or internal test mode.

## Raspberry Pi 5

Use 64-bit Raspberry Pi OS (`uname -m` should report `aarch64`). From the
repository root, install the build dependencies.

```sh
sudo apt update &&
sudo apt install python3 build-essential pkg-config libglib2.0-dev libusb-1.0-0-dev zlib1g-dev git
```

For the first build, extract the bundled sources into `DSView/` and apply
the capture patch once. To rebuild from the patched sources, run the last
command again.

```sh
tar -xzf DSView-native-source.tar.gz &&
git apply --directory=DSView tools/dscope-capture-v1.3.2.patch &&
python3 tools/build_native.py linux-arm64 --dsview DSView --output build/linux-arm64
```

After a successful build, `build/linux-arm64/` is ready to run. It contains
the Python package in `dscope/`, the shared library at
`native/libsigrok4dsl.so`, and the device resources in `res/`. Run the CLI
from that directory to use the packaged library and resources by default.

```sh
cd build/linux-arm64
python3 -m dscope list --verbose
python3 -m dscope capture
```

To run the CLI from the repository root, pass the path
to the built library. The repository's `res/` is used by default. Pass
`--resources` to use the resources copied into the build directory.

```sh
python3 -m dscope --library build/linux-arm64/native/libsigrok4dsl.so list --verbose
python3 -m dscope --library build/linux-arm64/native/libsigrok4dsl.so capture --mv-div 2000 --probe 10
```

You can copy the entire build directory to another Pi with a compatible
64-bit Raspberry Pi OS and the GLib, libusb, and zlib runtime libraries.
For cross-compilation, use `--cc` to select the ARM64 compiler and
`--sysroot` to point to the target system's files.

## Native library

The Windows binaries in `native/` use the public DSView tag
[v1.3.2](https://github.com/DreamSourceLab/DSView/tree/v1.3.2) at commit `03131dd`.
`DSView-native-source.tar.gz` contains the upstream library source and both
FPGA bitstreams. The build helper compiles the library and stages the Python
package and resources. If a device starts in USB bootloader mode, place its
matching `.fw` file in `res/` for DSView to load. The upstream tag supplies
`DSCopeU3P100.bin` and references `DSCopeU3P100.fw` by name.

For a capture-enabled build, apply `tools/dscope-capture-v1.3.2.patch` to
the v1.3.2 sources before running the helper. On Windows, the patch makes the
session pump libusb events without USB poll descriptors.

### Windows x64 (MSYS2 MINGW64)

Open the **MSYS2 MINGW64** Bash terminal in the repository root. The build
uses 64-bit Windows Python 3.9 or later, available as `py -3` in the
examples. Install GCC, GLib, and zlib in MSYS2. [MSYS2 setup](https://www.msys2.org/)

```bash
pacman -S --needed git tar mingw-w64-x86_64-gcc mingw-w64-x86_64-glib2 \
  mingw-w64-x86_64-zlib mingw-w64-x86_64-7zip
```

For the first build, extract the DSView sources and apply the patch once.

```bash
tar -xzf DSView-native-source.tar.gz &&
git apply --directory=DSView tools/dscope-capture-v1.3.2.patch
```

Run this block to build or rebuild from the patched source tree.

```bash
mingw_prefix="$(cygpath -m /mingw64)"
py -3 tools/build_native.py windows-x64 --dsview DSView --output build/windows-x64 \
  --cc "$mingw_prefix/bin/gcc.exe" --mingw-prefix "$mingw_prefix"
```

On the first build, the script downloads the libusb 1.0.30 Windows SDK,
checks its SHA-256 digest, and extracts the MinGW64 files into
`build/windows-x64/.deps/libusb-1.0.30/`. Later builds reuse that directory.
The path is relative to `--output`, so it works on any drive. [libusb Windows release](https://github.com/libusb/libusb/releases/tag/v1.0.30)

To build with an existing SDK, pass `--libusb-sdk ./path/to/libusb-1.0.30`.
The directory must contain `include/libusb.h`,
`MinGW64/static/libusb-1.0.dll.a`, and `MinGW64/dll/libusb-1.0.dll`.

The script stages `dscope/`, `native/`, and `res/` under `build/windows-x64/`.
Connect the scope and verify the build from that directory.

```bash
cd build/windows-x64
py -3 -m dscope list --verbose
py -3 -m dscope capture
```

Other runtime libraries come from [MSYS2 MinGW64](https://github.com/msys2/MINGW-packages)
and [Debian MinGW-w64 12.0.0-5](https://sources.debian.org/src/mingw-w64/12.0.0-5/mingw-w64-libraries/winpthreads/).
