# DSCope CLI and Python API guide

Wrapper version **V0.1** supports the **DreamSourceLab DSCope U2P20** and **U3P100**. The native build is based on DSView v1.3.2 (`03131dd`). [DSView source](https://github.com/DreamSourceLab/DSView/tree/v1.3.2)

## Quick start on Windows

1. Extract the Windows bundle. Its root should contain `dscope/`, `native/`, `res/`, and `smoke_test.py`.
2. Install **64-bit Python 3.9 or later**. Connect the oscilloscope, check that DSView detects it, then close DSView to release the USB interface.
3. Open PowerShell in the extracted folder. The wrapper uses the Python standard library.

```powershell
py -m dscope list
py -m dscope list --verbose
py -m dscope capture
```

`list` shows each device's model and number. Add `--verbose` to open the device and read its acquisition limits. `capture` acquires an automatic CH0 frame and prints the sample count, sample rate, and voltage statistics. See [Examples](#examples) for triggered captures and calibration.

## Project layout

| Path | Purpose |
| --- | --- |
| `dscope/` | Python API, CLI, and sample conversion. Import it as `dscope`. |
| `dscope/models.py` | Models the wrapper recognizes by the names returned by the native library. |
| `native/` | `sigrok4dsl.dll` and its dependencies on Windows x64. Linux builds use `libsigrok4dsl.so`. |
| `res/` | The `DSCopeU2P20.bin` and `DSCopeU3P100.bin` FPGA bitstreams. |
| `smoke_test.py` | A quick check of capture and conversion to millivolts. |
| `tools/build_native.py` | Builds the native library for Windows x64 or Linux ARM64 and prepares a runnable directory. |
| `DSView-native-source.tar.gz` | DSView native source and FPGA bitstreams for both models. |
| `tools/dscope-capture-v1.3.2.patch` | Patch for the DSView v1.3.2 source used to build the native library. |
| `pyproject.toml` | Package metadata and wheel build configuration. |

Python calls DSView through `ctypes`. When the library opens a device, it reads the saved hardware calibration and configures the oscilloscope, loading the `.bin` FPGA bitstream when needed. If the device appears in USB bootloader mode, the library looks in `res/` for the model's USB firmware, for example `DSCopeU3P100.fw`. The v1.3.2 source includes `DSCopeU3P100.bin`, and its device profile references the `.fw` filename. [Device profiles](https://github.com/DreamSourceLab/DSView/blob/v1.3.2/libsigrok4DSL/hardware/DSL/dsl.h#L1030) · [USB firmware loading](https://github.com/DreamSourceLab/DSView/blob/v1.3.2/libsigrok4DSL/hardware/DSL/dscope.c#L365)

Buffered capture and two-point voltage conversion were tested on a physical U2P20. U3P100 selection, capture, and calibration were tested with a test driver. Physical U3P100 testing is pending.

## Device selection and acquisition limits

| Model | `--model` / `Scope(model=...)` | One input | Two inputs |
| --- | --- | --- | --- |
| DSCope U2P20 | `u2p20` | Up to 200 MS/s | Up to 100 MS/s per channel |
| DSCope U3P100 | `u3p100` | Up to 1 GS/s | Up to 500 MS/s per channel |

The table shows the driver profile limits for buffered DSO acquisition. The wrapper reads the available input ranges, sample rate limits, buffer capacity, and ADC reference codes from the open device. Choose a sample rate that is an exact divisor of the **per-channel maximum** for the number of enabled inputs and meets the minimum reported by the driver. A requested frame length must be even, from **1,024 samples per channel** up to the available capacity. Check the length of the returned frame when processing it. [DSView modes and profiles](https://github.com/DreamSourceLab/DSView/blob/v1.3.2/libsigrok4DSL/hardware/DSL/dsl.h#L430)

Device numbers in `list` start at `1`. Channel indexes start at `0`. With multiple devices connected, use `--device N` from a list generated with the same `--model` filter. Omit the filter to discover both models. In Python, pass a device number or the `Device` returned by `list_devices()` in the same session to `open()`.

### Inspect the connected device

```powershell
py -m dscope list --verbose
py -m dscope list --verbose --device 1
py -m dscope --model u3p100 list --verbose
```

`--verbose` (`-v`) opens each matching device to query its DSO channels, supported mV/div settings, ADC resolution and reference codes, minimum sample rate, and maximum sample rate and buffer capacity per channel for each enabled input count. Use `--device N` to inspect a single device and `--driver-log` before `list` to see the native driver log.

Add supported models in `dscope/models.py`. The native library needs a profile for each model, and the bundle needs its `.bin` and any required `.fw`. The current decoder expects two available 8-bit channels. Other sample widths or channel layouts require decoder changes.

## CLI reference

Run `py -m dscope [global options] <command> [command options]`. Use `python3` in place of `py` on Linux. Put global options before the subcommand. `smoke_test.py` has its own options.

| Global option | Purpose |
| --- | --- |
| `--model u2p20` / `--model u3p100` | Filter by model. The default discovers both supported models. |
| `--driver-log` | Show native driver logs, which are hidden by default. |
| `--library PATH` | Path to the DLL or `.so`. The default is the library in the project's `native/` directory. |
| `--resources PATH` | Directory containing FPGA bitstreams and USB firmware. The default is the project's `res/` directory. |

| Command | Action |
| --- | --- |
| `list [--verbose] [--device N] [--probe FACTOR]` | List detected devices and their numbers. Add `--verbose` to read DSO limits, `--device N` to select a single device, and `--probe` to show ranges for a particular probe. |
| `capture [--device N]` | Acquire a buffered DSO frame and print voltage statistics. |
| `calibrate [--device N]` | Run built-in hardware calibration or fit a two-point JSON profile from a known DC voltage. |

The CLI captures in normal mode with DC coupling, a 50% trigger position, and a five-second frame timeout. Use `Scope.configure()`, `Scope.capture()`, and `Trigger` in Python scripts for other modes, AC coupling, custom timeouts, or trigger position.

### `capture` options

| CLI option | `Scope.capture()` argument | Default and behavior |
| --- | --- | --- |
| `--channels 0,1` | `channels=(0, 1)` | Override the input selection. The default is CH0, the explicit trigger input, both inputs for a combined trigger, or the channel setup inferred from the calibration. |
| `--trigger auto` / `0` / `1` | `Trigger(channel=None)` / `Trigger(channel=0)` / `Trigger(channel=1)` | Automatic capture by default. Adding only `--level` or `--edge` selects the first requested input. |
| `--trigger and` / `or` | `Trigger(combine="and")` / `Trigger(combine="or")` | Select the device's combined CH0/CH1 trigger source and default to recording both inputs. |
| `--edge rising` / `falling` | `Trigger(edge="rising")` / `Trigger(edge="falling")` | Defaults to `rising`. |
| `--level 500mV` / `122adc` | `Trigger(channel=0, level_mv=500)` / `Trigger(channel=0, level_adc=122)` | Threshold at the probe tip or raw code from 0 to 255. Accepts `mV`, `V`, or `adc`. A bare number means mV. An edge trigger with no level uses `128adc`. |
| `--sample-rate 1000000` | `sample_rate_hz=1_000_000` | Defaults to 1 MS/s per channel in the CLI. |
| `--samples 16384` | `samples=16_384` | Defaults to 16,384 samples per channel in the CLI. |
| `--mv-div 1000 --probe 10` | `mv_div=1000, probe_factor=10` | Scale at the probe tip, in mV/div. The API selects the corresponding hardware range. |
| `--calibration FILE` | `Scope(calibration=FILE)` | Use the profile for voltage thresholds and output. Select `--channels` or `--mv-div` when the profile provides several matching choices. |
| `--probe 10` | `Scope(probe_factor=10)` or `scope.capture(probe_factor=10, ...)` | Set the attenuation for range selection, voltage thresholds, and output. Defaults to the profile's stored probe factor or 1×. Supply the original factor explicitly to load an older profile. |
| `--raw` | `frame.samples_by_channel` | Display and export raw ADC codes. The default output is in mV. |
| `--out capture.yaml` | `save_yaml(frame, "capture.yaml", units="mv")` | Save all samples and metadata to YAML. Use `--raw` to export `samples_adc`. The default key is `samples_mv`. |

`list --verbose --probe 10` reports the available scales at the tip of a 10× probe. If `--mv-div` is omitted, the CLI uses a range inferred from the profile or the default hardware setting, which gives 10 V/div at the tip of a 10× probe. Python, YAML exports, and new calibration JSON all use probe-tip mV/div.

Combined triggers use one edge direction and accept either a common threshold or a pair ordered CH0, CH1. For example, `--trigger or --level=-250mV,500mV` sets separate voltage thresholds. Use `--level=93adc,103adc` to set raw codes. Both levels must use the same kind of unit. A calibration profile for a combined capture must match the input range and include both channels with both inputs enabled.

A voltage threshold uses the same calibration coefficients as sample conversion for that channel. Without a saved profile, the driver uses the configured vertical offset for the threshold and can report a measured offset with the frame. Thresholds outside the ADC range raise an error. The driver receives the nearest ADC code for each trigger input. With a voltage threshold, the YAML trigger metadata includes the requested `level_mv` and the applied `level_adc`.

In Python, pass `coupling="ac"` to `scope.capture()` to block the DC component. With steady DC applied, samples settle near the zero code after the coupling transient. Two-point JSON profiles require DC coupling.

### `calibrate` options

| Option | Purpose |
| --- | --- |
| `--channels 0,1` | Save separate coefficients for CH0 and CH1 in one file. Use `0` or `1` for a single channel. |
| `--mv-div 2000` | Vertical scale at the probe tip, in mV/div. If omitted, the default hardware setting gives 10 V/div with a 10× probe. |
| `--probe 10` | Attenuation of the probes used for the measurements. Defaults to 1× and determines which input range corresponds to `--mv-div`. |
| `--reference 5V` | Fit a profile using this nonzero measured DC voltage **at the probe tip**. Accepts `V` or `mV`, with mV as the default. |
| `--out calibration-dual.json` | Output path. Defaults to `calibration.json`. |
| `--hardware` | Run and save DSView hardware calibration. Add `--reference` to fit a two-point profile afterwards. |

With no channel selection, the two-point procedure uses CH0. Adding `--hardware` defaults the channel selection to both inputs. The CLI requests 16,384 samples per frame at 1 MS/s per channel in normal mode with DC coupling. It saves the profile after fitting all selected channels successfully. A successful save replaces any file at the output path. Use a distinct `--out` to keep a separate profile.

### `smoke_test.py` options

The script requests an automatic frame of 16,384 samples in normal mode with DC coupling at 1 MS/s per channel. `--channels` accepts `0`, `1`, or `0,1`. `--mv-div` sets the scale at the probe tip. Device and driver options include `--model`, `--device`, `--library`, `--resources`, and `--quiet`.

- A basic run prints the sample count and the minimum and maximum ADC codes.
- `--probe-factor 10` enables nominal conversion to millivolts using the hardware zero. Use `--zero-adc 128.14` to supply a measured zero instead.
- `--calibration FILE` applies the measured zero and scale from a JSON profile. For older profiles without `probe_factor`, also pass the original attenuation with `--probe-factor`.
- With voltage conversion enabled, the script prints the minimum, maximum, and mean of the full frame, followed by the first 16 samples for each channel.

## Python API reference

### `Scope` lifecycle

```text
Scope(library=None, resources=None, *, model=None, quiet=False, calibration=None, probe_factor=None)
```

`library` and `resources` accept strings or `Path` objects. From the project folder, `Scope()` finds the native library and resources alongside `dscope/`. Pass explicit paths when installing the wheel in another project. `calibration` accepts a JSON path or a `Calibration` object. `probe_factor` sets the session attenuation and defaults to the value in the calibration or 1×. A process can hold one active driver session. Use `with Scope(...) as scope` to release the device even if an exception occurs.

| Call | Result |
| --- | --- |
| `scope.list_devices(wait=3.0)` | A list of `Device` objects with `name`, `model`, and `handle`. The handle refers to the current connection. |
| `scope.open(device=None, wait=3.0)` | The activated `Device`. Omit `device` if there is one match, or pass an object or one-based number from the device list. |
| `scope.voltage_ranges(probe_factor=None)` | The supported mV/div values at the probe tip. Omit the factor to use the session setting. |
| `scope.configure(device_mode="dso", operation_mode="normal")` | Apply and verify modes on the open device. |
| `scope.capture(mv_div=1000, probe_factor=10, ...)` | One in-memory `Waveform` at 1 V/div on a 10× probe. Omit `probe_factor` to use the session setting. |
| `scope.calibrate_hardware(timeout=120.0)` | Run hardware auto-calibration with both probes disconnected and save its result to the device. |
| `scope.fit_calibration(zero, reference, reference_mv=5000, channel=0)` | Fit a profile from two frames in Python. Omit `channel` to fit every channel present in both frames. |

Driver failures, timeouts, and unavailable hardware raise `ScopeError`. Invalid parameters and incompatible JSON profiles usually raise `ValueError`. Filesystem access failures raise `OSError`. Keep the device open between captures when cycling through channel settings.

### `Waveform`

| Field or method | Meaning |
| --- | --- |
| `samples_by_channel` | `dict[int, bytes]`. Each byte is one unsigned ADC code. `frame.samples_by_channel[0][i]` returns an `int` from 0 to 255. The data remains available after closing `Scope`. |
| `sample_rate_hz` | Sample rate per channel. Sample index `i` is at time `i / frame.sample_rate_hz` relative to the start of the frame. |
| `trigger`, `trigger_channel`, `edge`, `level_adc`, `pretrigger_percent` | The requested `Trigger` and its settings. `trigger_channel` identifies a single input. For combined triggers, read `trigger.combine` for the mode and `level_adc` for the pair of applied codes in CH0, CH1 order. |
| `model`, `operation_mode`, `coupling`, `mv_div`, `probe_factor` | Device model and acquisition settings. `mv_div` is the scale at the probe tip. |
| `hardware_zero_adc`, `adc_span` | Per-channel hardware zero codes and the difference between the driver-reported ADC reference codes. |
| `calibration` | The profile supplied to `Scope`, if any. |
| `millivolts(channel, ...)` | A list of voltage samples in mV as `float` values. |

`frame.millivolts(0)` uses the matching profile entry if you supplied one to `Scope`. Nominal conversion uses `frame.mv_div`, which already accounts for attenuation. For post-processing, `frame.millivolts(0, probe_factor=10)` reinterprets the capture with the stated attenuation. You can also supply `zero_adc` and a measured `mv_per_code` at the probe tip. Explicit overrides take precedence over the loaded profile. Choose either `probe_factor` or `mv_per_code` when specifying the conversion.

Raw ADC codes use an inverted scale. Positive voltages usually produce codes below the zero code. Nominal conversion uses the following equations.

```text
adc_span = ref_max - ref_min
mv_per_code = mv_div × 10 / adc_span
millivolts = (zero_adc - adc_code) × mv_per_code
```

The U2P20 profile sets the voltage scale references to 10 and 245, giving a span of 235 ADC code steps. Raw 8-bit samples can still range from 0 to 255. At 2000 mV/div at the probe tip, the reference span gives a nominal step of approximately 85.11 mV. The frame mean can vary by less than one ADC step as the proportion of samples in adjacent codes changes. [U2P20 driver profile](https://github.com/DreamSourceLab/DSView/blob/v1.3.2/libsigrok4DSL/hardware/DSL/dsl.h#L1030) · [DSView voltage conversion](https://github.com/DreamSourceLab/DSView/blob/v1.3.2/DSView/pv/view/dsosignal.cpp#L1494)

### `Calibration` and data export

- `Calibration.from_frames(zero, reference, reference_mv=...)` fits a profile from two `Waveform` objects in Python. Acquire both frames in normal mode with DC coupling, using the same model, channels, and range. You can fit the profile after the capture session closes.
- `Calibration.entries` contains `ChannelCalibration` records. `Calibration.for_channel(channel, mv_div)` looks up the scale at the tip. Use `save(path)` to write the profile and `Calibration.load(path)` to read it. For an older file, use `Calibration.load(path, probe_factor=10)` with its original attenuation.
- Import `save_yaml` from `dscope.capture` to export raw samples. Pass `units="mv"` for tip-referenced voltage samples. YAML includes `mv_div` at the tip, `probe_factor`, and `adc_span`. In old YAML exports without `probe_factor`, `mv_div` is the hardware setting. The optional `main.py` post-processing script accepts `--probe-factor` for those files.

## Calibration and profile compatibility

**Hardware calibration** corrects hardware offsets and gain. The driver reads the coefficients saved in device memory when the device opens. `scope.calibrate_hardware()` runs the procedure and saves the result to the device. Add `--hardware` to `calibrate` to run this procedure before the two-point fit. Disconnect both probes from the scope for the hardware procedure. [DSView hardware calibration](https://github.com/DreamSourceLab/DSView/blob/v1.3.2/libsigrok4DSL/hardware/DSL/dscope.c#L704)

**Two-point calibration** uses the average ADC code with the input shorted to ground as zero. It computes the scale from the difference between that average and the average at a measured DC reference voltage. The wrapper applies the saved JSON profile during voltage conversion on the host. The fitted scale includes the attenuation of the probe used to take both measurements.

1. Pick a range with enough headroom. For 5 V with a 10× probe, the examples use 2000 mV/div at the probe tip. Use a smaller reference voltage for more sensitive ranges.
2. For a two-channel profile, record one frame with both probe tips shorted to ground. Disconnect the DC reference from both tips for this step.
3. Apply the measured DC voltage to CH0 while leaving CH1 grounded, then move it to CH1 and ground CH0. Keep both channels enabled in each frame.
4. Load the JSON profile with the same enabled channels and input range. To check it independently, apply a different measured voltage, for example 3 V for a profile fitted at 0 V and 5 V, and compare the frame mean with the multimeter reading.

The following version 1 profile uses sample values.

```json
{
  "version": 1,
  "model": "DSCope U2P20",
  "probe_factor": 10,
  "entries": [
    {
      "channel": 0,
      "mv_div_at_tip": 2000,
      "zero_adc": 128.14,
      "mv_per_code": 82.31,
      "capture_channels": [0, 1]
    },
    {
      "channel": 1,
      "mv_div_at_tip": 2000,
      "zero_adc": 129.02,
      "mv_per_code": 83.10,
      "capture_channels": [0, 1]
    }
  ]
}
```

Loading a profile validates `"version": 1`, the model name, the JSON structure, and the numeric fields. New entries store the probe-tip scale as `mv_div_at_tip`. For a legacy file with `mv_div` and no probe factor, pass `--probe` in the CLI or `probe_factor` to `Scope` or `Calibration.load`. Loading converts the saved hardware range to the probe-tip equivalent and retains both measured coefficients. Save the loaded profile to record its probe factor. Opening a device checks that its model and supported ranges match the profile. Before capture, the wrapper requires a matching entry for every enabled channel at the chosen `mv_div`, checks the channel set when recorded in the profile, and requires normal mode with DC coupling.

Use the profile with the same physical scope and probes used to create it. Fit a new profile after changing probes or running hardware calibration again. Hardware calibration runs across the device's ranges. Each CLI two-point calibration run fits one `--mv-div` setting. You can store several ranges in one JSON file with unique channel and mV/div pairs. Use separate files for single-channel and dual-channel profiles at the same range.

## Build and installation

### Wheel

Run `py -m pip wheel --no-deps --wheel-dir dist .` from the project root to build `dist/dscope_u2p20-0.1-py3-none-any.whl`. On Linux, use `python3` in place of `py`. The wheel contains the Python API and CLI for both models. Use the native library and `res/` from a bundle or your own native build. Pass explicit paths to both when using the wheel in another project.

### Native library

The README has the build prerequisites, commands, and device checks for [Windows x64 in MSYS2 MINGW64](README.md#windows-x64-msys2-mingw64) and [Raspberry Pi 5](README.md#raspberry-pi-5).

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| `No supported DSCope detected` | Confirm that DSView detects the device, then close DSView. Check that `--model` matches the connected device and run `list` with native logs enabled. |
| `Multiple devices found` | Add a `--model` filter or select a device with `--device N` using the numbers from `list` with the same filter. |
| `Cannot load the DSView API`, `WinError 126`, or `WinError 193` | On Windows, use the bundled DLL and its accompanying DLLs with 64-bit Python. On Linux, use a `.so` that matches the host architecture. |
| `Use the Windows DLL from the capture-enabled bundle` | Use the project bundle's DLL or rebuild the pinned source with the included patch. |
| `Missing DSView resource` | Check that `--resources` points to the directory containing the model's `.bin` file. |
| `Install firmware bin file` appears in the log and loading fails | The USB controller is in bootloader mode. The driver looks for the model's `.fw` file in `res/`. |
| `No triggered frame within ...` | Check the trigger input, edge, and threshold. Try an automatic capture with `--raw` and inspect the ADC minimum and maximum. |
| `Unsupported vertical scale ...` or a sample rate error | Use `list --verbose --probe FACTOR` to check the supported ranges at the probe tip and rate limits. |
| `requires channels (0,1) enabled` | The profile was measured with both inputs enabled. Use `--channels 0,1` or load a profile fitted for one input. |
| `No saved calibration for CH... at ... mV/div` | Select the channel and range recorded in the profile, or fit another entry for your range. |
| `Saved calibration applies to normal-mode DC captures` | Use normal mode and DC coupling, as during calibration. |
| `Driver zero unavailable` | Supply a measured `zero_adc` for nominal conversion or load a matching JSON profile. |
| `Stop collect` and `Collection task aborted` after a frame | The driver logs the stop request when the session ends. Check the CLI output for the sample count or a separate error. |

## Examples

Run the Windows commands from the root of the extracted bundle unless a different directory is specified. Save the Python examples alongside `smoke_test.py` and run them with `py script_name.py`.

### 1. First frame in millivolts on U2P20

```powershell
py -m dscope --model u2p20 list --verbose
py -m dscope --model u2p20 capture --mv-div 2000 --probe 10
```

Capture uses the hardware zero and nominal scale to report the voltage at a 10× probe tip. For a 1× probe, omit `--probe`.

### 2. Check a U3P100

```powershell
py -m dscope --driver-log --model u3p100 list --verbose
py -m dscope --model u3p100 capture --channels "0,1" --mv-div 200
```

The first command shows native logs for detection, activation, and FPGA setup. With several U3P100 units connected, check their numbers in `list` and add `--device N` to `capture`.

### 3. Capture both channels on a CH0 rising edge and export to YAML

Apply a periodic signal to CH0 that crosses the trigger threshold. The example uses ADC code 93. Choose the threshold for your signal.

```powershell
py -m dscope --model u2p20 capture --channels "0,1" --trigger 0 --level 93adc --mv-div 100 --raw --out capture.yaml
```

To trigger on a CH1 falling edge, use `--trigger 1 --edge falling` and choose a threshold for CH1.

### 4. Calibrate CH0 and verify the result

```powershell
py -m dscope --model u2p20 calibrate --mv-div 2000 --probe 10 --reference 5V --out calibration-ch0.json
py -m dscope --model u2p20 capture --calibration calibration-ch0.json
```

At the first prompt, short the probe tip to ground with the 5 V source disconnected. Then apply the measured 5 V reference to that probe. To compare the calibrated and nominal scales, capture another frame on the same input and range.

```powershell
py -m dscope --model u2p20 capture --mv-div 2000 --probe 10
```

### 5. Save calibration for both channels in one JSON file

```powershell
py -m dscope --model u2p20 calibrate --channels "0,1" --mv-div 2000 --probe 10 --reference 5V --out calibration-dual.json
py -m dscope --model u2p20 capture --calibration calibration-dual.json
```

Follow the prompts to ground both probe tips, then apply 5 V to CH0 with CH1 grounded, then move 5 V to CH1 and ground CH0. To run hardware calibration first, add `--hardware` after `calibrate`. The first prompt will ask you to disconnect both probes from the scope.

### 6. Capture with a JSON profile using the CLI

```powershell
py -m dscope capture --calibration calibration-dual.json --out capture.yaml
```

The CLI reads both channels and the range from the profile in example 5. It prints calibrated voltage statistics and saves every sample under `samples_mv`. For a nominal 10× capture with the same channels and range, use `capture --channels "0,1" --mv-div 2000 --probe 10 --out capture.yaml`.

### 7. Run hardware calibration from Python

Disconnect both probes from the scope before running this example. The driver writes the result to the scope's memory.

The corresponding CLI command is `py -m dscope calibrate --hardware`.

```python
from dscope import Scope

with Scope(model="u2p20") as scope:
    scope.open()
    scope.calibrate_hardware(timeout=120.0)

print("Hardware calibration saved to the scope")
```

### 8. Read both channels and calculate signal statistics

```python
from statistics import mean

from dscope import Scope

with Scope(model="u2p20", quiet=True, calibration="calibration-dual.json") as scope:
    device = scope.open()
    print(device.name, scope.voltage_ranges())
    frame = scope.capture(channels=(0, 1), mv_div=2000, sample_rate_hz=1_000_000, samples=16_384)

for ch, codes in frame.samples_by_channel.items():
    mv = frame.millivolts(ch)
    print(f"CH{ch}  N={len(codes)}  mean={mean(mv):.2f} mV  Vpp={max(mv) - min(mv):.2f} mV")

dt = 1 / frame.sample_rate_hz
print(f"Sample interval {dt:g} s")
```

With NumPy installed, `numpy.frombuffer(frame.samples_by_channel[0], dtype=numpy.uint8)` creates a view of the CH0 bytes. Use `numpy.asarray(frame.millivolts(0))` to analyze the converted voltages as an array.

### 9. Process triggered frames and write a CSV file

```python
import csv

from dscope import Scope

with Scope(model="u2p20", quiet=True) as scope:
    scope.open()
    with open("frames.csv", "w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file)
        writer.writerow(("frame", "peak_to_peak_mv"))
        for index in range(5):
            frame = scope.capture(channels=(0,), trigger_channel=0, edge="rising", level_adc=93,
                                  sample_rate_hz=1_000_000, samples=16_384, mv_div=1000,
                                  probe_factor=10, timeout=10)
            mv = frame.millivolts(0)
            writer.writerow((index, max(mv) - min(mv)))
```

Each call waits for a trigger and returns a separate frame. Events can arrive between readout and rearming. The sample rate describes the spacing of samples within each frame. This version supports buffered acquisition through the CLI and Python API.

### 10. Set a calibrated trigger threshold in mV

This example uses the single-channel profile from example 4 to set a threshold of 1.5 V at the probe tip.

```python
from dscope import Scope, Trigger

trigger = Trigger(channel=0, edge="rising", level_mv=1500, pretrigger_percent=50)
with Scope(model="u2p20", quiet=True, calibration="calibration-ch0.json") as scope:
    scope.open()
    frame = scope.capture(channels=(0,), trigger=trigger,
                          mv_div=2000, sample_rate_hz=1_000_000, samples=16_384, timeout=10)

print(f"ADC threshold {frame.level_adc}, received {len(frame.samples_by_channel[0])} samples")
```

The equivalent CLI command uses the same profile for the trigger threshold and the exported millivolts.

```powershell
py -m dscope capture --trigger 0 --level 1.5V --calibration calibration-ch0.json --out capture.yaml
```

For a combined trigger, use the two-channel profile from example 5. Use `and` to select the device's AND source or `or` to select its OR source.

```python
from dscope import Scope, Trigger

trigger = Trigger(combine="or", edge="rising", level_mv=(500, 750))
with Scope(model="u2p20", calibration="calibration-dual.json") as scope:
    scope.open()
    frame = scope.capture(channels=(0, 1), trigger=trigger, mv_div=2000, samples=16_384)

print(frame.trigger.combine, frame.level_adc)
```

```powershell
py -m dscope capture --trigger or --level "500mV,750mV" --calibration calibration-dual.json --out capture.yaml
```

### 11. Build a wheel and use it in another project

Run both commands from the project root.

```powershell
py -m pip wheel --no-deps --wheel-dir dist .
py -m pip install .\dist\dscope_u2p20-0.1-py3-none-any.whl
```

In the other project's script, set `bundle` to the path of your extracted Windows bundle.

```python
from pathlib import Path

from dscope import Scope

bundle = Path(r"C:\tools\dscope-repo-windows-x64")
with Scope(library=bundle / "native" / "sigrok4dsl.dll", resources=bundle / "res",
           model="u2p20", quiet=True) as scope:
    print(scope.list_devices())
```

### 12. Rebuild the Windows x64 DLL

Follow the Bash commands in [Windows x64 (MSYS2 MINGW64)](README.md#windows-x64-msys2-mingw64).

### 13. Build and run on Raspberry Pi 5

Follow the build and launch commands in [Raspberry Pi 5](README.md#raspberry-pi-5).
