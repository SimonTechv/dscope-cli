import argparse
import math
import sys
from pathlib import Path
from statistics import mean

from . import Calibration, Scope, ScopeError
from .capture import (
    _Driver,
    _MAX_DSO_SAMPLERATE,
    _PROBE_VDIV,
    _REF_MAX,
    _REF_MIN,
    _SAMPLERATE,
    _UNIT_BITS,
    save_yaml,
)
from .models import MODEL_NAMES
from .waveform import DEFAULT_SAMPLE_RATE_HZ


_MAX_DSO_SAMPLELIMITS = 30074  # SR_CONF_MAX_DSO_SAMPLELIMITS, shared by all enabled inputs.


def _print_dso_limits(scope):
    driver = _Driver(scope._active_session())
    channels = sorted(driver.channels())
    ranges = driver.get_values(_PROBE_VDIV, b"vdivs")
    min_rate = min(driver.get_values(_SAMPLERATE, b"samplerates"))
    max_rate = driver.get(_MAX_DSO_SAMPLERATE, driver.get_uint64)
    depth = driver.get(_MAX_DSO_SAMPLELIMITS, driver.get_uint64)
    bits = driver.get(_UNIT_BITS, driver.get_byte)
    ref_min = driver.get(_REF_MIN, driver.get_uint32)
    ref_max = driver.get(_REF_MAX, driver.get_uint32)

    print(f"   DSO inputs: {', '.join(f'CH{channel}' for channel in channels)}")
    print(f"   Input ranges (mV/div): {', '.join(map(str, ranges))}")
    print(f"   ADC: {bits} bits, reference codes {ref_min}-{ref_max}")
    print(f"   Minimum sample rate: {min_rate:,} Hz per channel")
    for count in range(1, len(channels) + 1):
        suffix = "" if count == 1 else "s"
        print(f"   {count} enabled input{suffix}: up to {max_rate // count:,} Hz and "
              f"{depth // count:,} buffered samples per channel")


def _measure_calibration(scope, args):
    if args.channels is not None:
        channels = tuple(map(int, args.channels.split(",")))
    elif args.channel is not None:
        channels = (args.channel,)
    else:
        channels = (0, 1) if args.hardware else (0,)
    ranges = scope.voltage_ranges()
    if args.mv_div not in ranges:
        raise ValueError(f"Choose mV/div from {ranges}")
    if args.hardware:
        input("Disconnect both probes and press Enter to run and save hardware calibration. ")
        scope.calibrate_hardware(timeout=args.hardware_timeout)
        print("Hardware calibration saved to the scope.")

    settings = dict(channels=channels, sample_rate_hz=1_000_000, samples=16_384,
                    mv_div=args.mv_div, timeout=10)
    inputs = " and ".join(f"CH{channel}" for channel in channels)
    input(f"Connect the probes and short {inputs} to ground, then press Enter. ")
    zero = scope.capture(**settings)
    entries = []
    for channel in channels:
        other = f" Ground CH{1 - channel}." if len(channels) == 2 else ""
        input(f"Remove the short from CH{channel} and apply {args.reference_mv:g} mV DC with the same probe."
              f"{other} Press Enter. ")
        reference = scope.capture(**settings)
        fitted = Calibration.from_frames(zero, reference, reference_mv=args.reference_mv, channel=channel)
        entries.extend(fitted.entries)
    return Calibration(tuple(entries), model=zero.model)


def main() -> int:
    parser = argparse.ArgumentParser(description="Configure and acquire waveforms from a DSCope oscilloscope.")
    parser.add_argument("--library", type=Path, help="DSView shared library")
    parser.add_argument("--resources", type=Path, help="DSView firmware directory")
    parser.add_argument("--wait", type=float, default=3.0, help="Seconds to wait for discovery")
    parser.add_argument("--model", type=str.lower, choices=MODEL_NAMES, help="Filter devices by model")
    parser.add_argument("--quiet", action="store_true", help="Silence the native driver log")
    commands = parser.add_subparsers(dest="command", required=True)
    list_parser = commands.add_parser("list", help="List detected DSCope devices")
    list_parser.add_argument("--verbose", "-v", action="store_true", help="Open devices and show DSO limits")
    open_parser = commands.add_parser("open", help="Activate a DSCope and check its status")
    mode_parser = commands.add_parser("configure", help="Set and read back device modes")
    mode_parser.add_argument("--device-mode", choices=("dso", "analog"), default="dso")
    mode_parser.add_argument("--operation-mode", choices=("normal", "internal-test"), default="normal")
    capture_parser = commands.add_parser("capture", help="Acquire one buffered DSO waveform")
    capture_parser.add_argument("--channels", choices=("0", "1", "0,1", "1,0"), default="0",
                                metavar="CHANNELS", help="CH0, CH1 or both, written as 0, 1 or 0,1")
    capture_parser.add_argument("--trigger", choices=("0", "1", "auto"),
                                help="Hardware trigger source. Defaults to the first selected channel.")
    capture_parser.add_argument("--edge", choices=("rising", "falling"), default="rising")
    capture_parser.add_argument("--level-adc", type=int, default=128)
    capture_parser.add_argument("--sample-rate", type=int, default=DEFAULT_SAMPLE_RATE_HZ,
                                help="Samples per second per channel")
    capture_parser.add_argument("--samples", type=int, help="Samples per channel. Defaults to the device buffer depth.")
    capture_parser.add_argument("--pretrigger", type=int, default=50, help="Pretrigger percentage")
    capture_parser.add_argument("--coupling", choices=("dc", "ac"), default="dc")
    capture_parser.add_argument("--mv-div", type=int, default=1000, help="Millivolts per division")
    capture_parser.add_argument("--operation-mode", choices=("normal", "internal-test"), default="normal")
    capture_parser.add_argument("--timeout", type=float, default=5)
    capture_parser.add_argument("--out", type=Path, help="Write all samples to a YAML file")
    capture_parser.add_argument("--units", choices=("adc", "mv"), default="adc",
                                help="Display and export ADC codes or millivolts (default: adc)")
    voltage_scale = capture_parser.add_mutually_exclusive_group()
    voltage_scale.add_argument("--calibration", type=Path, help="Validate and use a DC calibration JSON file")
    voltage_scale.add_argument("--probe-factor", type=float,
                               help="Probe attenuation for nominal millivolts, e.g. 10 (requires --units mv)")
    calibration_parser = commands.add_parser("calibrate", help="Calibrate the scope and save a DC calibration profile")
    calibration_parser.add_argument("--hardware", action="store_true",
                                    help="Run DSView auto-calibration first and save it to the scope")
    calibration_parser.add_argument("--hardware-timeout", type=float, default=120,
                                    help="Seconds to wait for hardware calibration")
    calibration_channels = calibration_parser.add_mutually_exclusive_group()
    calibration_channels.add_argument("--channel", type=int, choices=(0, 1), help="One channel for two-point fitting")
    calibration_channels.add_argument("--channels", choices=("0", "1", "0,1"),
                                      help="Inputs for two-point fitting (default: both with --hardware, otherwise CH0)")
    calibration_parser.add_argument("--mv-div", type=int, required=True,
                                    help="Millivolts per division at the scope input")
    calibration_parser.add_argument("--reference-mv", type=float, required=True, help="Known DC voltage in mV at the probe tip")
    calibration_parser.add_argument("--out", type=Path, default=Path("calibration.json"), help="Output JSON (default: calibration.json)")
    for command_parser in (list_parser, open_parser, mode_parser, capture_parser, calibration_parser):
        command_parser.add_argument("--device", type=int, help="One-based device number from list")
    args = parser.parse_args()
    if not math.isfinite(args.wait) or args.wait < 0:
        parser.error("--wait must be a finite, non-negative number")
    selection = getattr(args, "device", None)
    if selection is not None and selection < 1:
        parser.error("--device must be positive")
    if args.command == "calibrate" and (not math.isfinite(args.reference_mv) or args.reference_mv == 0):
        parser.error("--reference-mv must be finite and nonzero")
    if args.command == "capture" and args.probe_factor is not None:
        if args.units != "mv":
            capture_parser.error("--probe-factor requires --units mv")
        if not math.isfinite(args.probe_factor) or args.probe_factor <= 0:
            capture_parser.error("--probe-factor must be finite and positive")

    try:
        with Scope(args.library, args.resources, model=args.model, quiet=args.quiet,
                   calibration=getattr(args, "calibration", None)) as scope:
            if args.command == "list":
                devices = scope.list_devices(wait=args.wait)
                if not devices:
                    name = MODEL_NAMES.get(args.model, "supported DSCope")
                    raise ScopeError(f"No {name} detected. Check the USB connection and access permissions.")
                if selection is not None and selection > len(devices):
                    raise ScopeError(f"Device {selection} unavailable. Found {len(devices)} matching device(s).")
                numbered = (enumerate(devices, start=1) if selection is None
                            else [(selection, devices[selection - 1])])
                failed = False
                for number, device in numbered:
                    print(f"{number}. {device.name}")
                    if args.verbose:
                        try:
                            scope.open(device)
                            _print_dso_limits(scope)
                        except (OSError, ScopeError) as error:
                            print(f"dscope: could not read limits for device {number}: {error}", file=sys.stderr)
                            failed = True
                return int(failed)
            device = scope.open(selection, wait=args.wait)
            if args.command == "configure":
                scope.configure(device_mode=args.device_mode, operation_mode=args.operation_mode)
            elif args.command == "calibrate":
                calibration = _measure_calibration(scope, args)
            elif args.command == "capture":
                channels = tuple(map(int, args.channels.split(",")))
                source = args.trigger or ("auto" if args.operation_mode == "internal-test" else str(channels[0]))
                waveform = scope.capture(
                    channels=channels, trigger_channel=None if source == "auto" else int(source),
                    edge=args.edge, level_adc=args.level_adc, sample_rate_hz=args.sample_rate,
                    samples=args.samples, pretrigger_percent=args.pretrigger,
                    operation_mode=args.operation_mode, coupling=args.coupling, mv_div=args.mv_div,
                    timeout=args.timeout,
                )
        if args.command == "configure":
            print(f"Modes verified: {args.device_mode}, {args.operation_mode}. Device released.")
        elif args.command == "calibrate":
            calibration.save(args.out)
            for entry in calibration.entries:
                print(f"CH{entry.channel}: zero ADC {entry.zero_adc:.4f}, {entry.mv_per_code:.4f} mV/code")
            print(args.out.resolve())
        elif args.command == "capture":
            print(f"Sample rate: {waveform.sample_rate_hz:,} Hz per channel")
            for channel, data in waveform.samples_by_channel.items():
                if args.units == "mv":
                    voltages = waveform.millivolts(channel, probe_factor=args.probe_factor)
                    print(f"CH{channel}: {len(voltages):,} samples, min={min(voltages):.2f} mV "
                          f"max={max(voltages):.2f} mV mean={mean(voltages):.2f} mV")
                else:
                    print(f"CH{channel}: {len(data):,} samples, ADC min={min(data)} max={max(data)}")
                    if args.calibration is not None:
                        print(f"CH{channel}: calibrated mean={mean(waveform.millivolts(channel)):.2f} mV")
            if args.out:
                save_yaml(waveform, args.out, units=args.units, probe_factor=args.probe_factor)
                print(args.out.resolve())
        else:
            print(f"Opened and released {device.name}")
        return 0
    except KeyboardInterrupt:
        return 130
    except (OSError, ScopeError, ValueError, EOFError) as error:
        print(f"dscope: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
