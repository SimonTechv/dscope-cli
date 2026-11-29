import argparse
import math
import sys
from pathlib import Path
from statistics import mean

from . import Calibration, Scope, ScopeError, Trigger
from .capture import (
    _Driver,
    _MAX_DSO_SAMPLERATE,
    _REF_MAX,
    _REF_MIN,
    _SAMPLERATE,
    _UNIT_BITS,
    save_yaml,
)
from .models import MODEL_NAMES, _format_voltage_ranges, _same_range, _select_voltage_range


_MAX_DSO_SAMPLELIMITS = 30074  # SR_CONF_MAX_DSO_SAMPLELIMITS, shared by all enabled inputs.
_CHANNELS = ("0", "1", "0,1", "1,0")
_CLI_RATE_HZ = 1_000_000
_CLI_SAMPLES = 16_384


def _print_dso_limits(scope):
    driver = _Driver(scope._active_session())
    channels = sorted(driver.channels())
    ranges = scope.voltage_ranges()
    min_rate = min(driver.get_values(_SAMPLERATE, b"samplerates"))
    max_rate = driver.get(_MAX_DSO_SAMPLERATE, driver.get_uint64)
    depth = driver.get(_MAX_DSO_SAMPLELIMITS, driver.get_uint64)
    bits = driver.get(_UNIT_BITS, driver.get_byte)
    ref_min = driver.get(_REF_MIN, driver.get_uint32)
    ref_max = driver.get(_REF_MAX, driver.get_uint32)

    print(f"   DSO inputs: {', '.join(f'CH{channel}' for channel in channels)}")
    print(f"   Voltage ranges (mV/div at the probe tip): {_format_voltage_ranges(ranges)}")
    print(f"   ADC: {bits} bits, reference codes {ref_min}-{ref_max}")
    print(f"   Minimum sample rate: {min_rate:,} Hz per channel")
    for count in range(1, len(channels) + 1):
        suffix = "" if count == 1 else "s"
        print(f"   {count} enabled input{suffix}: up to {max_rate // count:,} Hz and "
              f"{depth // count:,} buffered samples per channel")


def _positive_int(text):
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("expected a positive integer")
    return value


def _positive_float(text):
    value = float(text)
    if not math.isfinite(value) or value <= 0:
        raise argparse.ArgumentTypeError("expected a positive finite number")
    return value


def _parse_voltage(text):
    text = text.strip().lower()
    if text.endswith("mv"):
        value = float(text[:-2])
    elif text.endswith("v"):
        value = float(text[:-1]) * 1000
    else:
        value = float(text)
    if not math.isfinite(value):
        raise ValueError("Voltage must be finite")
    return value


def _parse_level(text):
    if text is None:
        return {}
    parts = [part.strip().lower() for part in text.split(",")]
    if len(parts) > 2:
        raise ValueError("Use one trigger level or two in CH0,CH1 order")
    adc = [part.endswith("adc") for part in parts]
    if any(adc) and not all(adc):
        raise ValueError("Use the same units for both trigger levels")
    if all(adc):
        values = [int(part[:-3]) for part in parts]
        name = "level_adc"
    else:
        values = [_parse_voltage(part) for part in parts]
        name = "level_mv"
    return {name: values[0] if len(values) == 1 else tuple(values)}


def _selected_channels(args, profile):
    if args.channels is not None:
        return tuple(map(int, args.channels.split(",")))
    if args.trigger in ("and", "or"):
        return (0, 1)
    source = int(args.trigger) if args.trigger in ("0", "1") else None
    if profile is not None:
        candidates = set()
        for entry in profile.entries:
            if args.mv_div is not None and not _same_range(entry.mv_div, args.mv_div):
                continue
            channels = entry.capture_channels or (entry.channel,)
            if source is None or source in channels:
                candidates.add(channels)
        if len(candidates) == 1:
            return next(iter(candidates))
        if len(candidates) > 1:
            raise ValueError("The calibration has several channel setups. Choose --channels.")
    return (0,) if source is None else (source,)


def _capture_settings(args, profile):
    channels = _selected_channels(args, profile)
    source = args.trigger
    if source is None:
        source = str(channels[0]) if args.level is not None or args.edge is not None else "auto"
    elif source == "auto" and (args.level is not None or args.edge is not None):
        raise ValueError("Choose a trigger input with --level or --edge")
    trigger = Trigger(
        channel=int(source) if source in ("0", "1") else None,
        combine=source if source in ("and", "or") else None,
        edge=args.edge or "rising",
        **_parse_level(args.level),
    )
    return channels, trigger


def _list_devices(scope, args):
    devices = scope.list_devices()
    if not devices:
        name = MODEL_NAMES.get(args.model, "supported DSCope")
        raise ScopeError(f"No {name} detected. Check the USB connection and access permissions.")
    if args.device is None:
        numbered = enumerate(devices, start=1)
    else:
        if args.device > len(devices):
            raise ScopeError(f"Device {args.device} unavailable. Found {len(devices)} matching device(s).")
        numbered = [(args.device, devices[args.device - 1])]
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


def _measure_calibration(scope, args):
    if args.mv_div is not None:
        _select_voltage_range(args.mv_div, scope.voltage_ranges())
    if args.hardware:
        input("Disconnect both probes and press Enter to run and save hardware calibration. ")
        scope.calibrate_hardware()
        print("Hardware calibration saved to the scope.")
    if args.reference is None:
        return None

    if args.channels is None:
        channels = (0, 1) if args.hardware else (0,)
    else:
        channels = tuple(map(int, args.channels.split(",")))
    settings = dict(channels=channels, sample_rate_hz=_CLI_RATE_HZ, samples=_CLI_SAMPLES,
                    mv_div=args.mv_div, timeout=10)
    inputs = " and ".join(f"CH{channel}" for channel in channels)
    input(f"Connect the probes and short {inputs} to ground, then press Enter. ")
    zero = scope.capture(**settings)
    entries = []
    for channel in channels:
        other = f" Ground CH{1 - channel}." if len(channels) == 2 else ""
        input(f"Remove the short from CH{channel} and apply {args.reference:g} mV DC with the same probe."
              f"{other} Press Enter. ")
        reference = scope.capture(**settings)
        fitted = Calibration.from_frames(zero, reference, reference_mv=args.reference, channel=channel)
        entries.extend(fitted.entries)
    return Calibration(tuple(entries), model=zero.model, probe_factor=zero.probe_factor)


def _report_capture(frame, args):
    print(f"Sample rate: {frame.sample_rate_hz:,} Hz per channel")
    for channel, codes in frame.samples_by_channel.items():
        if args.raw:
            print(f"CH{channel}: {len(codes):,} samples, ADC min={min(codes)} max={max(codes)}")
        else:
            mv = frame.millivolts(channel)
            print(f"CH{channel}: {len(mv):,} samples, min={min(mv):.2f} mV "
                  f"max={max(mv):.2f} mV mean={mean(mv):.2f} mV")
    if args.out is not None:
        save_yaml(frame, args.out, units="adc" if args.raw else "mv")
        print(args.out.resolve())


def _parse_args():
    parser = argparse.ArgumentParser(description="Discover, capture, and calibrate DSCope oscilloscopes.")
    parser.add_argument("--library", type=Path, help="DSView shared library")
    parser.add_argument("--resources", type=Path, help="DSView device resources")
    parser.add_argument("--model", type=str.lower, choices=MODEL_NAMES, help="Filter devices by model")
    parser.add_argument("--driver-log", action="store_true", help="Show logs from the native library")
    commands = parser.add_subparsers(dest="command", required=True)

    listing = commands.add_parser("list", help="Find devices")
    listing.add_argument("--verbose", "-v", action="store_true", help="Open devices and show their limits")

    capture = commands.add_parser("capture", help="Capture one frame in millivolts")
    capture.add_argument("--channels", choices=_CHANNELS, help="Inputs to record, normally CH0")
    capture.add_argument("--trigger", choices=("auto", "0", "1", "or", "and"), help="Trigger source (default: auto)")
    capture.add_argument("--level", help="Trigger threshold, e.g. 500mV, 122adc, or 500mV,750mV")
    capture.add_argument("--edge", choices=("rising", "falling"), help="Trigger edge (default: rising)")
    capture.add_argument("--calibration", type=Path, help="Use a saved calibration JSON")
    capture.add_argument("--sample-rate", type=_positive_int, default=_CLI_RATE_HZ,
                         help="Samples per second per channel (default: 1000000)")
    capture.add_argument("--samples", type=_positive_int, default=_CLI_SAMPLES,
                         help="Samples per channel (default: 16384)")
    capture.add_argument("--raw", action="store_true", help="Display and export raw ADC codes")
    capture.add_argument("--out", type=Path, help="Save all samples to YAML")

    calibrate = commands.add_parser("calibrate", help="Calibrate the device or save a voltage profile")
    calibrate.add_argument("--hardware", action="store_true", help="Run and save the device's built-in calibration")
    calibrate.add_argument("--reference", type=_parse_voltage, help="Known DC voltage at the tip, e.g. 5V or 5000mV")
    calibrate.add_argument("--channels", choices=_CHANNELS, help="Inputs for the two-point calibration")
    calibrate.add_argument("--out", type=Path, help="Save the two-point profile (default: calibration.json)")

    for command in (listing, capture, calibrate):
        command.add_argument("--device", type=_positive_int, help="Device number from list")
        command.add_argument("--probe", type=_positive_float, help="Probe attenuation (default: 1 or the calibration value)")
    for command in (capture, calibrate):
        command.add_argument("--mv-div", type=_positive_float, help="Vertical scale in mV/div at the probe tip")
    args = parser.parse_args()
    if args.command == "calibrate":
        if args.reference is None:
            if not args.hardware:
                calibrate.error("Specify --hardware or provide a voltage with --reference")
            if any(value is not None for value in (args.channels, args.mv_div, args.probe, args.out)):
                calibrate.error("Use --reference with --channels, --mv-div, --probe, or --out")
        else:
            if args.reference == 0:
                calibrate.error("--reference must be nonzero")
            args.out = args.out or Path("calibration.json")
    return args


def main() -> int:
    args = _parse_args()
    try:
        profile = None
        if args.command == "capture":
            if args.calibration is not None:
                profile = Calibration.load(args.calibration, probe_factor=args.probe)
            channels, trigger = _capture_settings(args, profile)

        with Scope(args.library, args.resources, model=args.model, quiet=not args.driver_log,
                   calibration=profile, probe_factor=args.probe) as scope:
            if args.command == "list":
                return _list_devices(scope, args)
            scope.open(args.device)
            if args.command == "capture":
                frame = scope.capture(channels=channels, trigger=trigger, sample_rate_hz=args.sample_rate,
                                      samples=args.samples, mv_div=args.mv_div)
            else:
                profile = _measure_calibration(scope, args)

        if args.command == "capture":
            _report_capture(frame, args)
        elif profile is not None:
            profile.save(args.out)
            for entry in profile.entries:
                print(f"CH{entry.channel}: zero ADC {entry.zero_adc:.4f}, {entry.mv_per_code:.4f} mV/code")
            print(args.out.resolve())
        return 0
    except KeyboardInterrupt:
        return 130
    except (OSError, ScopeError, ValueError, EOFError) as error:
        print(f"dscope: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
