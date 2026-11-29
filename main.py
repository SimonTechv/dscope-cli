"""Convert a DSCope U2P20 capture from raw ADC codes to millivolts."""

import argparse
import math
import tempfile
from pathlib import Path
from statistics import mean

from dscope.waveform import adc_to_millivolts, nominal_mv_per_code


def read_capture(path, yaml):
    with path.open(encoding="utf-8") as stream:
        capture = yaml.load(stream, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))

    if not isinstance(capture, dict) or not isinstance(capture.get("samples_adc"), dict):
        raise ValueError(f"{path}: expected a dscope YAML capture with samples_adc")
    if type(capture.get("mv_div")) is not int or capture["mv_div"] <= 0:
        raise ValueError(f"{path}: expected a positive integer mv_div")

    channels = capture["samples_adc"]
    if not channels:
        raise ValueError(f"{path}: no recorded channels")
    for channel, codes in channels.items():
        if not isinstance(codes, list) or not codes or any(
            type(code) is not int or not 0 <= code <= 255 for code in codes
        ):
            raise ValueError(f"{path}: {channel} must contain integer ADC codes from 0 to 255")
    return capture


def zero_codes_from_capture(capture, shorted):
    for setting in ("mv_div", "coupling"):
        if capture.get(setting) != shorted.get(setting):
            raise ValueError(f"The shorted-input capture must use the same {setting}")

    zero_samples = shorted["samples_adc"]
    missing = capture["samples_adc"].keys() - zero_samples.keys()
    if missing:
        raise ValueError(f"Missing shorted-input samples for {', '.join(map(str, missing))}")
    return {channel: mean(zero_samples[channel]) for channel in capture["samples_adc"]}


def convert_capture(capture, zero_adc, mv_per_code):
    result = {key: value for key, value in capture.items() if key != "samples_adc"}
    result["voltage_calibration"] = {"zero_adc": zero_adc, "mv_per_code": mv_per_code}
    result["samples_mv"] = {
        channel: adc_to_millivolts(codes, zero_adc=zero_adc[channel], mv_per_code=mv_per_code)
        for channel, codes in capture["samples_adc"].items()
    }
    return result


def write_yaml(path, result, yaml):
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, delete=False
        ) as stream:
            temporary = Path(stream.name)
            yaml.dump(result, stream, Dumper=getattr(yaml, "CSafeDumper", yaml.SafeDumper),
                      sort_keys=False, default_flow_style=None, width=100)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture", type=Path, help="YAML file from dscope capture")
    parser.add_argument("--out", type=Path, help="Output YAML file (default: <capture>_mv.yaml)")
    zero = parser.add_mutually_exclusive_group(required=True)
    zero.add_argument("--zero", type=Path, help="YAML capture with the inputs shorted to ground")
    zero.add_argument("--zero-adc", type=float, help="Known ADC code for 0 V, shared by all channels")
    scale = parser.add_mutually_exclusive_group(required=True)
    scale.add_argument("--probe-factor", type=float, help="Probe attenuation, e.g. 1 or 10")
    scale.add_argument("--mv-per-code", type=float, help="Measured mV per ADC code at the probe tip")
    args = parser.parse_args()

    if args.zero_adc is not None and not 0 <= args.zero_adc <= 255:
        parser.error("--zero-adc must be between 0 and 255")
    for name, value in (("--probe-factor", args.probe_factor), ("--mv-per-code", args.mv_per_code)):
        if value is not None and (not math.isfinite(value) or value <= 0):
            parser.error(f"{name} must be positive and finite")

    try:
        import yaml
    except ImportError:
        parser.exit(1, "main.py: Install PyYAML with python -m pip install PyYAML\n")

    output = args.out or args.capture.with_name(f"{args.capture.stem}_mv.yaml")
    try:
        inputs = [args.capture] if args.zero is None else [args.capture, args.zero]
        if any(output.resolve() == path.resolve() for path in inputs):
            raise ValueError("Choose an output file different from the input files")

        capture = read_capture(args.capture, yaml)
        if args.zero is None:
            zero_adc = dict.fromkeys(capture["samples_adc"], args.zero_adc)
        else:
            zero_adc = zero_codes_from_capture(capture, read_capture(args.zero, yaml))

        mv_per_code = args.mv_per_code
        if mv_per_code is None:
            mv_per_code = nominal_mv_per_code(capture["mv_div"], args.probe_factor)

        result = convert_capture(capture, zero_adc, mv_per_code)
        write_yaml(output, result, yaml)
    except (OSError, OverflowError, ValueError, yaml.YAMLError) as error:
        parser.exit(1, f"main.py: {error}\n")

    for channel, samples in result["samples_mv"].items():
        print(f"{channel}: {min(samples):.2f} to {max(samples):.2f} mV, zero ADC {zero_adc[channel]:.2f}")
    print(output.resolve())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
