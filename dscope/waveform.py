"""Captured samples and voltage conversion for DSCope oscilloscopes."""

import math
from dataclasses import dataclass, field
from typing import Iterable, Optional

from .calibration import Calibration


DEFAULT_SAMPLE_RATE_HZ = 10_000_000
# DSView's CSV export uses ten vertical divisions and U2P20 references 10–245.
_DSO_VERTICAL_DIVISIONS = 10
_U2P20_ADC_SPAN = 245 - 10


@dataclass(frozen=True)
class Waveform:
    """In-memory frame with raw unsigned 8-bit samples, keyed by channel number."""

    sample_rate_hz: int
    trigger_channel: Optional[int]
    edge: str
    level_adc: int
    pretrigger_percent: int
    operation_mode: str
    coupling: str
    mv_div: int
    samples_by_channel: dict[int, bytes]
    hardware_zero_adc: dict[int, int] = field(default_factory=dict, compare=False)
    calibration: Optional[Calibration] = field(default=None, compare=False, repr=False)
    model: str = "u2p20"
    adc_span: int = _U2P20_ADC_SPAN

    def millivolts(self, channel: int, *, zero_adc: Optional[float] = None, probe_factor: Optional[float] = None,
                   mv_per_code: Optional[float] = None) -> list[float]:
        """Convert one channel using saved calibration or the driver zero and nominal scale.

        Explicit conversion arguments bypass the saved calibration. The
        nominal scale assumes a 1x probe unless probe_factor is given. A
        measured mv_per_code is already at the probe tip.
        """
        samples = self.samples_by_channel[channel]
        use_saved = zero_adc is None and probe_factor is None and mv_per_code is None
        if use_saved and self.calibration is not None:
            entry = self.calibration.for_capture(channel, model=self.model, channels=self.samples_by_channel,
                                                 mv_div=self.mv_div, coupling=self.coupling,
                                                 operation_mode=self.operation_mode)
            zero_adc, mv_per_code = entry.zero_adc, entry.mv_per_code
        if zero_adc is None:
            zero_adc = self.hardware_zero_adc.get(channel)
            if zero_adc is None:
                raise ValueError(f"Driver zero unavailable for CH{channel}. Pass zero_adc or load a calibration.")
        if mv_per_code is None:
            factor = 1.0 if probe_factor is None else probe_factor
            mv_per_code = nominal_mv_per_code(self.mv_div, factor, adc_span=self.adc_span)
        elif probe_factor is not None:
            raise ValueError("Pass probe_factor or mv_per_code")
        return adc_to_millivolts(samples, zero_adc=zero_adc, mv_per_code=mv_per_code)


def nominal_mv_per_code(mv_div: int, probe_factor: float, *, adc_span: int = _U2P20_ADC_SPAN) -> float:
    """Return the nominal scale at the probe tip."""
    if not math.isfinite(probe_factor) or probe_factor <= 0:
        raise ValueError("probe_factor must be positive and finite")
    return mv_div * _DSO_VERTICAL_DIVISIONS / adc_span * probe_factor


def adc_to_millivolts(samples: Iterable[int], *, zero_adc: float, mv_per_code: float) -> list[float]:
    """Convert ADC codes to millivolts using a zero code and scale."""
    if not 0 <= zero_adc <= 255:
        raise ValueError("zero_adc must be between 0 and 255")
    if not 0 < mv_per_code or not math.isfinite(mv_per_code * 255):
        raise ValueError("Voltage scale is outside the supported range")
    return [(zero_adc - code) * mv_per_code for code in samples]
