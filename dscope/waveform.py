"""Captured samples and voltage conversion for DSCope oscilloscopes."""

import math
from dataclasses import dataclass, field
from typing import Iterable, Optional, Union

from .calibration import Calibration
from .models import _positive_finite
from .trigger import Trigger


DEFAULT_SAMPLE_RATE_HZ = 10_000_000
# DSView's CSV export uses ten vertical divisions and U2P20 references 10–245.
_DSO_VERTICAL_DIVISIONS = 10
_U2P20_ADC_SPAN = 245 - 10


@dataclass(frozen=True)
class _VoltageScale:
    zero_adc: float
    mv_per_code: float

    def __post_init__(self):
        if not 0 <= self.zero_adc <= 255:
            raise ValueError("zero_adc must be between 0 and 255")
        if not 0 < self.mv_per_code or not math.isfinite(self.mv_per_code * 255):
            raise ValueError("Voltage scale is outside the supported range")

    def samples_mv(self, samples: Iterable[int]) -> list[float]:
        return [(self.zero_adc - code) * self.mv_per_code for code in samples]

    def adc_code(self, millivolts: float) -> int:
        code = self.zero_adc - millivolts / self.mv_per_code
        if not 0 <= code <= 255:
            raise ValueError(f"Trigger level {millivolts:g} mV is outside the ADC range for this scale")
        return round(code)


def _voltage_scale(channel, *, mv_div, adc_span, zero_adc, mv_per_code=None, calibration_entry=None):
    if calibration_entry is not None:
        return _VoltageScale(calibration_entry.zero_adc, calibration_entry.mv_per_code)
    if zero_adc is None:
        raise ValueError(f"Driver zero unavailable for CH{channel}. Pass zero_adc or load a calibration.")
    if mv_per_code is None:
        mv_per_code = nominal_mv_per_code(mv_div, adc_span=adc_span)
    return _VoltageScale(zero_adc, mv_per_code)


@dataclass(frozen=True)
class Waveform:
    """Raw unsigned 8-bit samples by channel and a vertical scale at the probe tip."""

    sample_rate_hz: int
    trigger_channel: Optional[int]
    edge: str
    level_adc: Union[int, tuple[int, int]]
    pretrigger_percent: int
    operation_mode: str
    coupling: str
    mv_div: float
    samples_by_channel: dict[int, bytes]
    hardware_zero_adc: dict[int, int] = field(default_factory=dict, compare=False)
    calibration: Optional[Calibration] = field(default=None, compare=False, repr=False)
    model: str = "u2p20"
    adc_span: int = _U2P20_ADC_SPAN
    trigger: Optional[Trigger] = field(default=None, compare=False)
    probe_factor: float = field(default=1, compare=False)

    def _mv_div_for_probe(self, probe_factor):
        if probe_factor is None:
            return self.mv_div
        _positive_finite(probe_factor, "Probe factor")
        return self.mv_div / self.probe_factor * probe_factor

    def millivolts(self, channel: int, *, zero_adc: Optional[float] = None, probe_factor: Optional[float] = None,
                   mv_per_code: Optional[float] = None) -> list[float]:
        """Convert one channel using saved calibration or the driver zero and nominal scale.

        Explicit conversion arguments bypass the saved calibration. The
        probe factor override reinterprets the frame at that attenuation. A
        measured mv_per_code is already at the probe tip.
        """
        samples = self.samples_by_channel[channel]
        if probe_factor is not None and mv_per_code is not None:
            raise ValueError("Pass probe_factor or mv_per_code")
        use_saved = zero_adc is None and probe_factor is None and mv_per_code is None
        entry = None
        if use_saved and self.calibration is not None:
            entry = self.calibration.for_capture(channel, model=self.model, channels=self.samples_by_channel,
                                                 mv_div=self.mv_div, coupling=self.coupling,
                                                 operation_mode=self.operation_mode)
        if zero_adc is None:
            zero_adc = self.hardware_zero_adc.get(channel)
        scale = _voltage_scale(channel, mv_div=self._mv_div_for_probe(probe_factor), adc_span=self.adc_span,
                               zero_adc=zero_adc, mv_per_code=mv_per_code, calibration_entry=entry)
        return scale.samples_mv(samples)


def nominal_mv_per_code(mv_div: float, *, adc_span: int = _U2P20_ADC_SPAN) -> float:
    """Convert the probe-tip mV/div setting to nominal mV per ADC code."""
    _positive_finite(mv_div, "mV/div at the probe tip")
    return mv_div / adc_span * _DSO_VERTICAL_DIVISIONS


def adc_to_millivolts(samples: Iterable[int], *, zero_adc: float, mv_per_code: float) -> list[float]:
    """Convert ADC codes to millivolts using a zero code and scale."""
    return _VoltageScale(zero_adc, mv_per_code).samples_mv(samples)
