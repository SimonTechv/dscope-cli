"""Synchronous Python API for DSCope oscilloscopes."""

import math
import sys
from pathlib import Path
from threading import Lock
from typing import Iterable, Optional, Union

from .calibration import Calibration
from .models import MODEL_NAMES, _positive_finite
from .native import Device, ScopeError, ScopeSession
from .trigger import Trigger
from .waveform import DEFAULT_SAMPLE_RATE_HZ, Waveform


class Scope:
    """Discover and operate one active DSCope in a driver session.

    Use as a context manager. A session can open different devices and capture
    multiple waveforms. The native driver permits one session per process.

    Pass library and resources explicitly when using the wheel outside the
    project bundle. Pass a Calibration or JSON path to use measured voltage
    corrections for the matching device model and capture settings. Voltage
    settings and readings refer to the probe tip. Supply the attenuation
    with probe_factor or load it from the calibration.
    """

    def __init__(self, library: Optional[Union[str, Path]] = None,
                 resources: Optional[Union[str, Path]] = None, *,
                 calibration: Optional[Union[Calibration, str, Path]] = None,
                 model: Optional[str] = None, quiet: bool = False,
                 probe_factor: Optional[float] = None):
        if probe_factor is not None:
            _positive_finite(probe_factor, "Probe factor")
        if isinstance(calibration, (str, Path)):
            calibration = Calibration.load(calibration, probe_factor=probe_factor)
        if calibration is not None and not isinstance(calibration, Calibration):
            raise TypeError("calibration must be a Calibration or a JSON file path")
        if model is not None and (not isinstance(model, str) or model.lower() not in MODEL_NAMES):
            raise ValueError(f"Choose model from {', '.join(MODEL_NAMES)}")
        if model is not None and calibration is not None and model.lower() != calibration.model:
            raise ValueError(f"Calibration for {MODEL_NAMES[calibration.model]} does not match model {model}")
        if calibration is not None:
            if probe_factor is not None:
                calibration._check_probe_factor(probe_factor)
            probe_factor = calibration.probe_factor
        self._calibration = calibration
        self._probe_factor = 1 if probe_factor is None else probe_factor
        root = Path(__file__).resolve().parents[1]
        dll_name = "sigrok4dsl.dll" if sys.platform == "win32" else "libsigrok4dsl.so"
        library_path = Path(library) if library is not None else root / "native" / dll_name
        resource_path = Path(resources) if resources is not None else root / "res"
        self._session = ScopeSession(library_path, resource_path, model=model, quiet=quiet)
        self._device: Optional[Device] = None
        self._lock = Lock()

    def __enter__(self):
        with self._lock:
            self._session.__enter__()
        return self

    def __exit__(self, exc_type, exc, traceback):
        with self._lock:
            self._device = None
            self._session.__exit__(exc_type, exc, traceback)

    def list_devices(self, *, wait: float = 3.0) -> list[Device]:
        """Return matching DSCope devices, waiting for the first if needed."""
        _validate_wait(wait)
        with self._lock:
            return self._session.wait_for_devices(wait)

    def open(self, device: Optional[Union[Device, int]] = None, *, wait: float = 3.0) -> Device:
        """Activate a discovered Device, a one-based device number, or the sole device."""
        _validate_wait(wait)
        with self._lock:
            if isinstance(device, Device):
                if device not in self._session.list_devices():
                    raise ScopeError("The selected device is no longer available")
                selected = device
            else:
                if device is not None and (type(device) is not int or device < 1):
                    raise ValueError("Select a Device or a positive one-based device number")
                number = device if device is not None else 1
                devices = self._session.wait_for_devices(wait, minimum=number)
                if not devices:
                    name = MODEL_NAMES.get(self._session.model, "supported DSCope")
                    raise ScopeError(f"No {name} detected. Check the USB connection and access permissions.")
                if device is None and len(devices) > 1:
                    raise ScopeError("Multiple devices found. Select a device by number (CLI: --device NUMBER).")
                if number > len(devices):
                    raise ScopeError(f"Device {number} unavailable. Found {len(devices)} matching device(s).")
                selected = devices[number - 1]

            if self._calibration is not None and self._calibration.model != selected.model:
                name = MODEL_NAMES[self._calibration.model]
                raise ValueError(f"Calibration for {name} cannot be used with {selected.name}")
            # A native activation attempt may close the previous device before failing.
            self._device = None
            self._session.open_device(selected)
            if self._calibration is not None:
                from .capture import _input_voltage_ranges

                ranges = _input_voltage_ranges(self._session)
                self._calibration.validate_ranges(value * self._probe_factor for value in ranges)
            self._device = selected
            return selected

    def voltage_ranges(self, *, probe_factor: Optional[float] = None) -> tuple[float, ...]:
        """Return supported mV/div settings at the probe tip."""
        from .capture import _input_voltage_ranges

        factor = self._probe_factor if probe_factor is None else _positive_finite(probe_factor, "Probe factor")
        with self._lock:
            return tuple(value * factor for value in _input_voltage_ranges(self._active_session()))

    def configure(self, *, device_mode: str = "dso", operation_mode: str = "normal") -> None:
        """Apply and verify the active device's modes."""
        from .capture import configure_modes

        with self._lock:
            configure_modes(self._active_session(), device_mode=device_mode, operation_mode=operation_mode)

    def calibrate_hardware(self, *, timeout: float = 120.0) -> None:
        """Run DSView auto-calibration with both probes disconnected and save to the scope."""
        from .capture import calibrate_hardware

        with self._lock:
            session = self._active_session()
            self._calibration = None  # The loaded scale belongs to the previous hardware settings.
            calibrate_hardware(session, timeout=timeout)

    def fit_calibration(self, zero: Waveform, reference: Waveform, *, reference_mv: float,
                        channel: Optional[int] = None) -> Calibration:
        """Fit one or all channels from two DC frames using Python."""
        with self._lock:
            self._active_session()
            return Calibration.from_frames(zero, reference, reference_mv=reference_mv, channel=channel)

    def capture(self, *, channels: Iterable[int] = (0,), trigger: Optional[Trigger] = None,
                trigger_channel: Optional[int] = None,
                edge: str = "rising", level_adc: int = 128,
                sample_rate_hz: int = DEFAULT_SAMPLE_RATE_HZ, samples: Optional[int] = None,
                pretrigger_percent: int = 50, operation_mode: str = "normal", coupling: str = "dc",
                mv_div: Optional[float] = None, timeout: float = 5.0,
                probe_factor: Optional[float] = None) -> Waveform:
        """Read one buffered frame. Specify mV/div and voltage thresholds at the probe tip."""
        from .capture import capture_waveform

        with self._lock:
            return capture_waveform(
                self._active_session(), channels=channels, trigger=trigger, trigger_channel=trigger_channel,
                edge=edge, level_adc=level_adc, sample_rate_hz=sample_rate_hz, samples=samples,
                pretrigger_percent=pretrigger_percent, operation_mode=operation_mode,
                coupling=coupling, mv_div=mv_div, timeout=timeout, calibration=self._calibration,
                probe_factor=self._probe_factor if probe_factor is None else probe_factor,
            )

    def _active_session(self) -> ScopeSession:
        if self._device is None:
            raise ScopeError("Open a device with Scope.open() first")
        return self._session


def _validate_wait(wait: float) -> None:
    if not math.isfinite(wait) or wait < 0:
        raise ValueError("wait must be a finite, non-negative number")
