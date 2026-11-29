"""Two-point voltage calibration for DSCope DC captures."""

import json
import math
import sys
import tempfile
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from statistics import mean
from typing import Optional, TYPE_CHECKING, Union

from .models import MODEL_NAMES, _format_voltage_ranges, _positive_finite, _same_range

if TYPE_CHECKING:
    from .waveform import Waveform


_VERSION = 1


@dataclass(frozen=True)
class ChannelCalibration:
    """Zero code, mV/div, and mV per code for one channel at the probe tip."""

    channel: int
    mv_div: float
    zero_adc: float
    mv_per_code: float
    capture_channels: Optional[tuple[int, ...]] = None

    def __post_init__(self):
        if type(self.channel) is not int or self.channel not in (0, 1):
            raise ValueError("Calibration channel must be 0 or 1")
        _positive_finite(self.mv_div, "Calibration mV/div")
        if type(self.zero_adc) not in (int, float) or not 0 <= self.zero_adc <= 255:
            raise ValueError("Calibration zero_adc must be between 0 and 255")
        if (type(self.mv_per_code) not in (int, float) or
                not 0 < self.mv_per_code <= sys.float_info.max / 255):
            raise ValueError("Calibration mv_per_code must be positive and within the supported range")
        if self.capture_channels is not None:
            channels = tuple(self.capture_channels)
            if (channels not in ((0,), (1,), (0, 1)) or self.channel not in channels or
                    any(type(channel) is not int for channel in channels)):
                raise ValueError("Calibration capture_channels must contain its calibrated channel")
            object.__setattr__(self, "capture_channels", channels)


@dataclass(frozen=True)
class Calibration:
    """Saved voltage corrections for a scope and its probes.

    Each entry belongs to a channel, input range, and capture channel set.
    The coefficients scale samples on the host and can be reused from JSON.
    """

    entries: tuple[ChannelCalibration, ...]
    model: str = "u2p20"
    probe_factor: float = 1

    def __post_init__(self):
        entries = tuple(self.entries)
        keys = sorted((entry.channel, entry.mv_div) for entry in entries)
        if not entries or any(a[0] == b[0] and _same_range(a[1], b[1]) for a, b in zip(keys, keys[1:])):
            raise ValueError("Calibration needs at least one entry and unique channel/range pairs")
        if self.model not in MODEL_NAMES:
            raise ValueError("Unsupported calibration model")
        _positive_finite(self.probe_factor, "Probe factor")
        object.__setattr__(self, "entries", entries)

    @classmethod
    def from_frames(cls, zero: "Waveform", reference: "Waveform", *,
                    reference_mv: float, channel: Optional[int] = None) -> "Calibration":
        """Fit a zero code and mV per code from two matching DC frames.

        Reference voltage is measured at the probe tip. Pass a channel when
        the reference was applied to one input in a multichannel capture.
        With no channel argument, the reference voltage applies to all inputs.
        """
        if type(reference_mv) not in (int, float) or not math.isfinite(reference_mv) or reference_mv == 0:
            raise ValueError("The reference voltage must be finite and nonzero")
        if any(frame.coupling != "dc" or frame.operation_mode != "normal" for frame in (zero, reference)):
            raise ValueError("Calibration requires normal-mode DC captures")
        if zero.model != reference.model:
            raise ValueError("Capture zero and reference on the same scope model")
        if (not _same_range(zero.mv_div, reference.mv_div) or zero.probe_factor != reference.probe_factor or
                zero.samples_by_channel.keys() != reference.samples_by_channel.keys()):
            raise ValueError("Capture zero and reference on the same channels, probe factor, and mV/div setting")
        if channel is not None and (type(channel) is not int or channel not in zero.samples_by_channel):
            raise ValueError("Select a channel present in both calibration frames")

        entries = []
        capture_channels = tuple(sorted(zero.samples_by_channel))
        channels = zero.samples_by_channel if channel is None else (channel,)
        for index in channels:
            zero_codes = zero.samples_by_channel[index]
            reference_codes = reference.samples_by_channel[index]
            if not zero_codes or not reference_codes:
                raise ValueError(f"CH{index} needs samples in both calibration frames")
            if 0 in zero_codes or 255 in zero_codes or 0 in reference_codes or 255 in reference_codes:
                raise ValueError(f"CH{index}: Capture reached an ADC rail. Check the input or increase mV/div.")
            zero_adc = mean(zero_codes)
            delta = zero_adc - mean(reference_codes)
            if not delta or (delta > 0) != (reference_mv > 0):
                raise ValueError(f"CH{index}: The reference codes do not match the stated voltage")
            scale = reference_mv / delta
            entries.append(ChannelCalibration(index, zero.mv_div, zero_adc, scale, capture_channels))
        return cls(tuple(entries), model=zero.model, probe_factor=zero.probe_factor)

    def for_channel(self, channel: int, mv_div: float) -> ChannelCalibration:
        """Return the saved coefficients for a channel and scale at the probe tip."""
        for entry in self.entries:
            if entry.channel == channel and _same_range(entry.mv_div, mv_div):
                return entry
        raise ValueError(f"No saved calibration for CH{channel} at {mv_div:g} mV/div")

    def validate_ranges(self, ranges):
        """Check that each saved probe-tip range is supported by the active scope."""
        ranges = tuple(ranges)
        unsupported = sorted({entry.mv_div for entry in self.entries
                              if not any(_same_range(entry.mv_div, value) for value in ranges)})
        if unsupported:
            raise ValueError(f"Calibration contains unsupported mV/div values: {unsupported}")

    def _capture_range(self, channels):
        ranges = [
            {entry.mv_div for entry in self.entries
             if entry.channel == channel and entry.capture_channels in (None, channels)}
            for channel in channels
        ]
        common = sorted(value for value in ranges[0]
                        if all(any(_same_range(value, candidate) for candidate in channel_ranges)
                               for channel_ranges in ranges[1:]))
        if len(common) == 1:
            return common[0]
        if not common:
            raise ValueError("No matching calibration range for these channels. Check the channels and profile.")
        choices = _format_voltage_ranges(common)
        raise ValueError(f"The calibration has several ranges. Choose mV/div at the probe tip from {choices}.")

    def _check_probe_factor(self, probe_factor):
        if probe_factor != self.probe_factor:
            raise ValueError(f"The calibration requires a {self.probe_factor:g}x probe")

    def for_capture(self, channel, *, model, channels, mv_div, coupling, operation_mode):
        """Return an entry after checking the capture settings against the profile."""
        if model != self.model:
            raise ValueError(f"Calibration for {MODEL_NAMES[self.model]} does not match the selected scope")
        if coupling != "dc" or operation_mode != "normal":
            raise ValueError("Saved calibration applies to normal-mode DC captures")
        entry = self.for_channel(channel, mv_div)
        if entry.capture_channels is not None and entry.capture_channels != tuple(sorted(channels)):
            enabled = ",".join(map(str, entry.capture_channels))
            raise ValueError(f"The saved calibration for CH{channel} requires channels ({enabled}) enabled")
        return entry

    def save(self, path: Union[str, Path]) -> None:
        """Write the calibration as JSON, replacing the target atomically."""
        path = Path(path)
        entries = []
        for entry in self.entries:
            fields = asdict(entry)
            fields["mv_div_at_tip"] = fields.pop("mv_div")
            entries.append(fields)
        data = {"version": _VERSION, "model": MODEL_NAMES[self.model], "probe_factor": self.probe_factor,
                "entries": entries}
        temporary = None
        try:
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="\n",
                                             dir=path.parent, delete=False) as stream:
                temporary = Path(stream.name)
                json.dump(data, stream, indent=2, allow_nan=False)
                stream.write("\n")
            temporary.replace(path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    @classmethod
    def load(cls, path: Union[str, Path], *, probe_factor: Optional[float] = None) -> "Calibration":
        """Load a calibration. Older files need the probe factor used to fit them."""
        path = Path(path)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if (not isinstance(data, dict) or type(data.get("version")) is not int or
                    data["version"] != _VERSION):
                raise ValueError(f"Expected DSCope calibration version {_VERSION}")
            model = next((key for key, name in MODEL_NAMES.items() if data.get("model") == name), None)
            if model is None:
                raise ValueError("Unsupported calibration model")
            if not isinstance(data.get("entries"), list):
                raise ValueError("Expected an array of calibration entries")
            if probe_factor is not None:
                _positive_finite(probe_factor, "Probe factor")
            if "probe_factor" not in data:
                if probe_factor is None:
                    raise ValueError("Supply the original probe factor (CLI: --probe) to load this older calibration")
                entries = [ChannelCalibration(**entry) for entry in data["entries"]]
                if any(type(entry.mv_div) is not int for entry in entries):
                    raise ValueError("Older calibration files use integer input ranges")
                entries = [replace(entry, mv_div=entry.mv_div * probe_factor) for entry in entries]
            else:
                entries = []
                for entry in data["entries"]:
                    if not isinstance(entry, dict) or "mv_div_at_tip" not in entry or "mv_div" in entry:
                        raise ValueError("Expected mv_div_at_tip for each calibration entry")
                    fields = dict(entry)
                    fields["mv_div"] = fields.pop("mv_div_at_tip")
                    entries.append(ChannelCalibration(**fields))
            profile = cls(tuple(entries), model=model, probe_factor=data.get("probe_factor", probe_factor))
            if probe_factor is not None:
                profile._check_probe_factor(probe_factor)
            return profile
        except (TypeError, ValueError) as error:
            raise ValueError(f"Invalid calibration file {path}. {error}") from error
