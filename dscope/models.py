"""Names used by the supported DSView device profiles."""

import math
import sys

MODEL_NAMES = {"u2p20": "DSCope U2P20", "u3p100": "DSCope U3P100"}


def model_from_name(name):
    return next((model for model, full_name in MODEL_NAMES.items() if name.endswith(full_name)), None)


def _positive_finite(value, name):
    if type(value) not in (int, float) or not 0 < value <= sys.float_info.max:
        raise ValueError(f"{name} must be positive and finite")
    return value


def _same_range(first, second):
    return math.isclose(first, second, rel_tol=1e-12)


def _format_voltage_ranges(ranges):
    return ", ".join(f"{value:.13g}" for value in ranges)


def _select_voltage_range(requested, ranges):
    for index, value in enumerate(ranges):
        if _same_range(requested, value):
            return index
    raise ValueError(f"Unsupported vertical scale {requested:.13g} mV/div. "
                     f"Choose mV/div at the probe tip from {_format_voltage_ranges(ranges)}.")
