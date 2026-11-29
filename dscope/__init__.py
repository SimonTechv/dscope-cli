"""Python interface to DreamSourceLab's DSCope USB oscilloscopes.

Use Scope as a context manager, open a device, then capture a Waveform. Read
raw ADC codes from samples_by_channel or call millivolts for voltage data.
Vertical scales and voltages refer to the probe tip.
Calibration.from_frames fits a user profile from two captured waveforms.
"""

from .api import Scope
from .calibration import Calibration, ChannelCalibration
from .native import Device, ScopeError
from .trigger import Trigger
from .waveform import Waveform

__all__ = ["Calibration", "ChannelCalibration", "Device", "Scope", "ScopeError", "Trigger", "Waveform"]
