"""Open a DSCope and capture one frame through the Python API."""

import argparse
from pathlib import Path
from statistics import mean

from dscope import Scope, ScopeError
from dscope.models import MODEL_NAMES


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--device", type=int, help="One-based device number from dscope list")
    parser.add_argument("--library", type=Path, help="Path to the DSView shared library")
    parser.add_argument("--resources", type=Path, help="Path to the DSView firmware directory")
    parser.add_argument("--model", type=str.lower, choices=MODEL_NAMES, help="Filter devices by model")
    parser.add_argument("--quiet", action="store_true", help="Silence the native driver log")
    parser.add_argument("--channels", choices=("0", "1", "0,1"), default="0", help="Inputs to capture")
    parser.add_argument("--mv-div", type=int, default=1000, help="Input sensitivity in mV/div (default: 1000)")
    parser.add_argument("--zero-adc", type=float, help="ADC code at 0 V. Enables voltage output in mV.")
    parser.add_argument("--probe-factor", type=float, help="Probe attenuation for nominal voltage output, e.g. 10")
    parser.add_argument("--calibration", type=Path, help="Calibration JSON. Enables calibrated voltage output in mV.")
    args = parser.parse_args()
    if args.calibration is not None and (args.zero_adc is not None or args.probe_factor is not None):
        parser.error("--calibration already includes the zero and the probe scale")

    channels = tuple(map(int, args.channels.split(",")))
    try:
        with Scope(library=args.library, resources=args.resources, calibration=args.calibration,
                   model=args.model, quiet=args.quiet) as scope:
            device = scope.open(args.device)
            scope.configure(device_mode="dso", operation_mode="normal")
            frame = scope.capture(channels=channels, trigger_channel=None, sample_rate_hz=1_000_000,
                                  samples=16_384, mv_div=args.mv_div, timeout=10)
        readings = {}
        if any(value is not None for value in (args.calibration, args.zero_adc, args.probe_factor)):
            readings = {channel: frame.millivolts(channel, zero_adc=args.zero_adc, probe_factor=args.probe_factor)
                        for channel in channels}
    except (OSError, ScopeError, ValueError) as error:
        parser.exit(1, f"smoke_test: {error}\n")

    for channel, codes in frame.samples_by_channel.items():
        print(f"{device.name} CH{channel}: {len(codes):,} samples at {frame.sample_rate_hz:,} Hz")
        if not readings:
            print(f"ADC min={min(codes)} max={max(codes)}")
            continue
        mv = readings[channel]
        preview = mv[:16]
        print(f"Voltage min={min(mv):.2f} mV max={max(mv):.2f} mV mean={mean(mv):.2f} mV")
        print(f"First {len(preview)} samples (mV): {', '.join(f'{value:.2f}' for value in preview)}")


if __name__ == "__main__":
    main()
