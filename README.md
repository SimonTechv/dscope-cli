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
from dscope import Scope

with Scope() as scope:
    for number, device in enumerate(scope.list_devices(), start=1):
        print(number, device.name)
    scope.open(1)
    frame = scope.capture(
        channels=(0,), trigger_channel=0, edge="rising", level_adc=93,
        sample_rate_hz=1_000_000, samples=16_384, mv_div=100, timeout=10,
    )

codes = frame.samples_by_channel[0]  # bytes, one integer ADC code per sample
print(len(codes), frame.sample_rate_hz)
```

Use `Scope(model="u2p20")` or `Scope(model="u3p100")` to filter discovery.
With no model filter, `open()` accepts a one-based number or a `Device`
returned by `list_devices()` in the same session. `quiet=True` silences the
native driver log. `scope.voltage_ranges()` reads supported mV/div settings
from the opened device.
Omit the selection to open the sole connected device. Use `trigger_channel=None`
for an automatic frame. Call `capture()` again in the same session for another
frame. `configure()` applies modes to the open device. Each capture selects DSO
mode and applies its own `operation_mode` and channel settings.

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
py -m dscope --quiet calibrate --channels 0,1 --mv-div 200 --reference-mv 5000 --out calibration-dual.json
py smoke_test.py --quiet --channels 0,1 --mv-div 200 --calibration calibration-dual.json
```

Short both inputs to ground, then move the measured 5 V DC reference to CH0
and CH1 in turn. The Python wrapper fits a separate zero and scale for each channel.
The CLI writes both entries to one JSON file after both fits succeed.
Add `--hardware` to run and save DSView hardware calibration before the
three measurements. The first prompt asks you to disconnect both probes.

Python callers can use `scope.calibrate_hardware()` with both probes disconnected
and `scope.fit_calibration(zero, reference, reference_mv=5000, channel=0)` to fit
captured frames in Python. Combine the fitted entries in a `Calibration`
object to save both channels in one file.

For a profile that applies with only CH0 enabled, use the following commands.

```powershell
py -m dscope calibrate --channel 0 --mv-div 200 --reference-mv 5000 --out calibration-ch0.json
py smoke_test.py --mv-div 200 --calibration calibration-ch0.json
```

In Python you can make a calibration from two `Waveform` objects with
`Calibration.from_frames(zero, reference, reference_mv=5000).save("calibration.json")`.
Pass the JSON path or a `Calibration` object to `Scope`.

```python
from dscope import Scope

with Scope(calibration="calibration-ch0.json") as scope:
    scope.open()
    frame = scope.capture(channels=(0,), mv_div=200, sample_rate_hz=1_000_000, samples=16_384)

millivolts = frame.millivolts(0)
```

Use the calibration with the same physical scope and probe. The profile is
checked against the selected model at open and against range, enabled
channels, and normal DC mode before acquisition. The Python conversion
preserves the original ADC samples.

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
py -m dscope open
py smoke_test.py
py -m dscope --quiet --model u3p100 list
```

The smoke test uses the Python API to open the device, set DSO mode and capture
one automatic frame on CH0 in memory. If multiple devices are connected, pass
`--device N` with the number from `list` to `open` or `smoke_test.py`.

To print voltages using the nominal scale and the driver's hardware zero,
pass your probe attenuation. Use `--zero-adc` to supply your own zero code.

```powershell
py smoke_test.py --mv-div 100 --probe-factor 10
```

### Waveforms and trigger

Connect a periodic signal that crosses the trigger level on the selected
input. This example records both inputs at 10 MS/s per channel and triggers
on a rising edge on CH0.

```powershell
py -m dscope capture --channels 0,1 --trigger 0 --edge rising --level-adc 128 --sample-rate 10000000 --samples 16384 --pretrigger 50 --timeout 10 --out capture.yaml
```

`--channels 0` records CH0 only. `--trigger 1` selects CH1 when it is
enabled. Use `--edge falling` for a falling edge or `--trigger auto` for
an automatic frame. `--level-adc` sets a raw 8-bit trigger code.
`--pretrigger` sets the position in percent, and `--coupling` and
`--mv-div` set the input coupling and sensitivity on the recorded channels.
Use `--out` to save the complete waveform and its settings to YAML.

The sample rate is per channel. Use an exact divisor of the device's
per-channel maximum. With one or two enabled channels respectively, the
U2P20 supports up to 200 or 100 MS/s and the U3P100 up to 1,000 or 500 MS/s.
The driver supplies the minimum rate, input ranges, ADC references, and
buffered depth. Use an even sample count of at least 1024. The command
prints the actual number of samples received.

### Modes

`configure` sets and verifies DSO or Analog device mode and Normal or
Internal Test operation mode in the open session. It closes the session
on exit. For acquisition, choose the operation mode in the same `capture`
command. The CLI records buffered DSO waveforms.

```powershell
py -m dscope configure --device-mode analog --operation-mode normal
py -m dscope capture --operation-mode internal-test --trigger auto --out test.yaml
```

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
python3 -m dscope capture --channels 0 --trigger auto --sample-rate 1000000 --samples 16384
```

To run the CLI or `smoke_test.py` from the repository root, pass the path
to the built library. The repository's `res/` is used by default. Pass
`--resources` to use the resources copied into the build directory.

```sh
python3 -m dscope --library build/linux-arm64/native/libsigrok4dsl.so list --verbose
python3 smoke_test.py --library build/linux-arm64/native/libsigrok4dsl.so \
  --resources build/linux-arm64/res --model u2p20 --mv-div 200 --probe-factor 10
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
py -3 -m dscope capture --channels 0 --trigger auto --sample-rate 1000000 --samples 16384
```

Other runtime libraries come from [MSYS2 MinGW64](https://github.com/msys2/MINGW-packages)
and [Debian MinGW-w64 12.0.0-5](https://sources.debian.org/src/mingw-w64/12.0.0-5/mingw-w64-libraries/winpthreads/).
