"""Buffered waveform acquisition for DSCope oscilloscopes."""

import argparse
import ctypes as C
import math
import os
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional, Union

from .models import _positive_finite, _select_voltage_range, model_from_name
from .native import ScopeError, ScopeSession, _ActiveDeviceInfo, _bind
from .trigger import Trigger
from .waveform import DEFAULT_SAMPLE_RATE_HZ, Waveform, _voltage_scale


_DEFAULT_INPUT_MV_DIV = 1000

# ABI values from DSView's libsigrok4DSL/libsigrok.h.
_DSO = 1
_DF_TRIGGER = 10003
_DF_DSO = 10005
_DF_OVERFLOW = 10009
_DEVICE_DETACHED = 2
_COLLECT_END = 102
_COLLECT_DETACHED = 105
_COLLECT_ERROR = 106
_SAMPLERATE = 30000
_DEVICE_MODE = 30004
_INSTANT = 30005
_TRIGGER_SLOPE = 30010
_TRIGGER_SOURCE = 30011
_TRIGGER_VALUE = 30013
_TRIGGER_POSITION = 30014
_TIMEBASE = 30020
_UNIT_BITS = 30023
_REF_MIN = 30024
_REF_MAX = 30025
_HAVE_ZERO = 30029
_ZERO = 30030
_ZERO_SET = 30031
_ZERO_LOAD = 30032
_ZERO_COMB_FGAIN = 30034
_ZERO_COMB = 30035
_OPERATION_MODE = 30065
_MAX_DSO_SAMPLERATE = 30073
_PROBE_ENABLED = 30080
_PROBE_COUPLING = 30081
_PROBE_VDIV = 30082
_PROBE_OFFSET = 30088
_PROBE_HW_OFFSET = 30089
_PROBE_COMB_COMP_EN = 30096
_LIMIT_SAMPLES = 50001
_DEVICE_MODES = {"dso": _DSO, "analog": 2}
_OPERATION_MODES = {"normal": 0, "internal-test": 1}
_COUPLINGS = {"dc": 0, "ac": 1}
_COMBINED_TRIGGER_SOURCES = {"and": 3, "or": 4}


class _GSList(C.Structure):
    pass


_GSList._fields_ = [("data", C.c_void_p), ("next", C.POINTER(_GSList))]


class _DatafeedPacket(C.Structure):
    _fields_ = [
        ("type", C.c_uint16), ("status", C.c_uint16),
        ("payload", C.c_void_p), ("export_original_data", C.c_int),
    ]


class _DsoPacket(C.Structure):
    _fields_ = [
        ("probes", C.c_void_p), ("num_samples", C.c_int),
        ("mq", C.c_int), ("unit", C.c_int), ("mqflags", C.c_uint64),
        ("samplerate_tog", C.c_int), ("trig_flag", C.c_int),
        ("trig_ch", C.c_uint8), ("data", C.c_void_p),
    ]


_Datafeed = C.CFUNCTYPE(None, C.c_void_p, C.POINTER(_DatafeedPacket))
_EventCallback = C.CFUNCTYPE(None, C.c_int)
_CAPTURE_LOCK = threading.Lock()


@dataclass(frozen=True)
class Capture:
    channel: int
    edge: str
    level_adc: int
    sample_rate_hz: int
    samples: bytes


@dataclass
class _PendingFrame:
    device_pointer: int
    sample_limit: int
    channel_count: int
    require_trigger: bool
    read_hardware_zero: Callable[[], dict[int, int]]
    model: str
    adc_span: int
    level_adc: Union[int, tuple[int, int]]
    mv_div: float
    ready: threading.Event = field(default_factory=threading.Event)
    samples: bytes = b""
    error: str = ""
    hardware_zero_adc: dict[int, int] = field(default_factory=dict)


_pending = None


def _fail(frame, message):
    frame.error = message
    frame.ready.set()


# Keep the ctypes callbacks alive for the native collection and hotplug threads.
@_Datafeed
def _on_data(device, packet_pointer):
    frame = _pending
    if frame is None or frame.ready.is_set() or device != frame.device_pointer:
        return
    packet = packet_pointer.contents
    if packet.type == _DF_OVERFLOW:
        _fail(frame, "The device reported an acquisition buffer overflow")
    elif packet.type in (_DF_TRIGGER, _DF_DSO) and packet.status != 0:
        _fail(frame, f"Driver reported a packet error ({packet.status})")
    elif packet.type == _DF_DSO:
        if not packet.payload:
            _fail(frame, "Driver returned an empty DSO packet")
            return
        data = C.cast(packet.payload, C.POINTER(_DsoPacket)).contents
        if frame.require_trigger and not data.trig_flag:
            return
        if not data.data or not 0 < data.num_samples <= frame.sample_limit:
            _fail(frame, "Driver returned an invalid DSO sample count")
            return
        # The driver interleaves one byte per enabled channel per sample.
        frame.samples = C.string_at(data.data, data.num_samples * frame.channel_count)
        # DSView updates the hardware offset from this packet before forwarding it.
        frame.hardware_zero_adc = frame.read_hardware_zero()
        frame.ready.set()


@_EventCallback
def _on_event(event):
    frame = _pending
    if frame is None or frame.ready.is_set():
        return
    if event in (_DEVICE_DETACHED, _COLLECT_DETACHED):
        _fail(frame, "The scope was disconnected during capture")
    elif event in (_COLLECT_END, _COLLECT_ERROR):
        _fail(frame, "The driver ended acquisition before a waveform arrived")


class _Driver:
    def __init__(self, session):
        self.lib = session._driver()
        if os.name == "nt":
            try:
                version = _bind(self.lib, "ds_dscope_capture_abi", C.c_int)
            except AttributeError as error:
                raise ScopeError("Use the Windows DLL from the capture-enabled bundle") from error
            if version() != 1:
                raise ScopeError("Incompatible Windows capture DLL")
            glib = C.CDLL(str(session._library_path.with_name("libglib-2.0-0.dll")))
        else:
            glib = self.lib
        _bind(self.lib, "ds_get_actived_device_mode", C.c_int)
        _bind(self.lib, "ds_get_actived_device_channels", C.POINTER(_GSList))
        _bind(self.lib, "ds_get_actived_device_config", C.c_int,
              C.c_void_p, C.c_void_p, C.c_int, C.POINTER(C.c_void_p))
        _bind(self.lib, "ds_set_actived_device_config", C.c_int,
              C.c_void_p, C.c_void_p, C.c_int, C.c_void_p)
        _bind(self.lib, "ds_set_event_callback", None, _EventCallback)
        _bind(self.lib, "ds_set_datafeed_callback", None, _Datafeed)
        for name in ("ds_start_collect", "ds_stop_collect", "ds_is_collecting"):
            _bind(self.lib, name, C.c_int)
        self.new_bool = _bind(glib, "g_variant_new_boolean", C.c_void_p, C.c_int)
        self.new_byte = _bind(glib, "g_variant_new_byte", C.c_void_p, C.c_uint8)
        self.new_int16 = _bind(glib, "g_variant_new_int16", C.c_void_p, C.c_int16)
        self.new_uint64 = _bind(glib, "g_variant_new_uint64", C.c_void_p, C.c_uint64)
        self.get_bool = _bind(glib, "g_variant_get_boolean", C.c_int, C.c_void_p)
        self.get_byte = _bind(glib, "g_variant_get_byte", C.c_uint8, C.c_void_p)
        self.get_int16 = _bind(glib, "g_variant_get_int16", C.c_int16, C.c_void_p)
        self.get_uint16 = _bind(glib, "g_variant_get_uint16", C.c_uint16, C.c_void_p)
        self.get_uint32 = _bind(glib, "g_variant_get_uint32", C.c_uint32, C.c_void_p)
        self.get_uint64 = _bind(glib, "g_variant_get_uint64", C.c_uint64, C.c_void_p)
        self.lookup_value = _bind(glib, "g_variant_lookup_value", C.c_void_p, C.c_void_p, C.c_char_p, C.c_void_p)
        self.get_fixed_array = _bind(glib, "g_variant_get_fixed_array", C.POINTER(C.c_uint64),
                                     C.c_void_p, C.POINTER(C.c_size_t), C.c_size_t)
        self.sink = _bind(glib, "g_variant_ref_sink", C.c_void_p, C.c_void_p)
        self.unref = _bind(glib, "g_variant_unref", None, C.c_void_p)

    def check(self, result, operation):
        ScopeSession._check(result, operation, self.lib)

    def get(self, key, read, probe=None):
        value = C.c_void_p()
        self.check(self.lib.ds_get_actived_device_config(probe, None, key, C.byref(value)),
                   f"Read configuration {key}")
        if not value:
            raise ScopeError(f"Driver returned no value for configuration {key}")
        try:
            return read(value)
        finally:
            self.unref(value)

    def set(self, key, value, operation, probe=None):
        self.sink(value)
        try:
            self.check(self.lib.ds_set_actived_device_config(probe, None, key, value), operation)
        finally:
            self.unref(value)

    def get_values(self, key, name):
        list_config = _bind(self.lib, "ds_get_actived_device_config_list", C.c_int,
                            C.c_void_p, C.c_int, C.POINTER(C.c_void_p))
        value = C.c_void_p()
        self.check(list_config(None, key, C.byref(value)), f"Read supported {name.decode('ascii')}")
        if not value:
            raise ScopeError(f"Driver returned no list for configuration {key}")
        try:
            array = self.lookup_value(value, name, None)
            if not array:
                raise ScopeError(f"Driver returned no values for configuration {key}")
            try:
                count = C.c_size_t()
                values = self.get_fixed_array(array, C.byref(count), C.sizeof(C.c_uint64))
                if not values or not count.value:
                    raise ScopeError(f"Driver returned an empty list for configuration {key}")
                return tuple(values[:count.value])
            finally:
                self.unref(array)
        finally:
            self.unref(value)

    def active_scope(self):
        info = _ActiveDeviceInfo()
        self.check(self.lib.ds_get_actived_device_info(C.byref(info)), "Get active device")
        model = model_from_name(info.name.decode("utf-8", "replace"))
        if not info.di or model is None:
            raise ScopeError("Open a supported DSCope first")
        if self.lib.ds_is_collecting():
            raise ScopeError("Stop acquisition before changing settings")
        return info, model

    def set_modes(self, device_mode, operation_mode):
        device_value = _mode_value(_DEVICE_MODES, device_mode, "device mode")
        operation_value = _mode_value(_OPERATION_MODES, operation_mode, "operation mode")
        if self.lib.ds_get_actived_device_mode() != device_value:
            self.set(_DEVICE_MODE, self.new_int16(device_value), "Set device mode")
        if self.lib.ds_get_actived_device_mode() != device_value:
            raise ScopeError("The driver did not switch device mode")
        self.set(_OPERATION_MODE, self.new_int16(operation_value), "Set operation mode")
        if self.get(_OPERATION_MODE, self.get_int16) != operation_value:
            raise ScopeError("The driver did not switch operation mode")

    def channels(self):
        channels = {}
        node = self.lib.ds_get_actived_device_channels()
        while node:
            entry = node.contents
            # The first field of struct sr_channel is its uint16_t index.
            index = C.cast(entry.data, C.POINTER(C.c_uint16)).contents.value
            channels[index] = entry.data
            node = entry.next
        if set(channels) != {0, 1}:
            raise ScopeError("Expected channels 0 and 1")
        return channels

    def configure_capture(self, channels, trigger, rate, samples, operation, coupling,
                          mv_div, calibration, probe_factor):
        info, model = self.active_scope()
        self.set_modes("dso", operation)
        if self.get(_ZERO, self.get_bool):
            raise ScopeError("The driver requires zero calibration. Run hardware calibration first.")
        input_ranges = self.get_values(_PROBE_VDIV, b"vdivs")
        ranges = tuple(value * probe_factor for value in input_ranges)
        if mv_div is None:
            mv_div = (_DEFAULT_INPUT_MV_DIV * probe_factor if calibration is None
                      else calibration._capture_range(channels))
        _positive_finite(mv_div, "mV/div at the probe tip")
        range_index = _select_voltage_range(mv_div, ranges)
        input_mv_div = input_ranges[range_index]
        mv_div = ranges[range_index]
        entries = {}
        if calibration is not None:
            calibration.validate_ranges(ranges)
            for channel in channels:
                entries[channel] = calibration.for_capture(
                    channel, model=model, channels=channels, mv_div=mv_div,
                    coupling=coupling, operation_mode=operation,
                )
        clock = self.get(_MAX_DSO_SAMPLERATE, self.get_uint64) // len(channels)
        minimum = min(self.get_values(_SAMPLERATE, b"samplerates"))
        if not minimum <= rate <= clock or clock % rate:
            raise ValueError(f"Sample rate must be an exact divisor of {clock:,} Hz and at least {minimum:,} Hz")
        adc_min = self.get(_REF_MIN, self.get_uint32)
        adc_max = self.get(_REF_MAX, self.get_uint32)
        if self.get(_UNIT_BITS, self.get_byte) != 8 or not 0 <= adc_min < adc_max <= 255:
            raise ScopeError("The driver reported an unsupported ADC format")
        adc_span = adc_max - adc_min
        probes = self.channels()
        for channel in channels:
            self.set(_PROBE_ENABLED, self.new_bool(True), f"Enable CH{channel}", probes[channel])
            self.set(_PROBE_COUPLING, self.new_byte(_COUPLINGS[coupling]), f"Set CH{channel} coupling", probes[channel])
            self.set(_PROBE_VDIV, self.new_uint64(input_mv_div), f"Set CH{channel} range", probes[channel])
        for channel in probes.keys() - channels:
            self.set(_PROBE_ENABLED, self.new_bool(False), f"Disable CH{channel}", probes[channel])
        self.set(_INSTANT, self.new_bool(False), "Set buffered DSO acquisition")
        self.set(_SAMPLERATE, self.new_uint64(rate), "Set sample rate")
        limit = self.get(_LIMIT_SAMPLES, self.get_uint64)
        if not limit:
            raise ScopeError("The driver reported an empty capture buffer")
        if samples is not None:
            if samples > limit:
                raise ValueError(f"Sample count exceeds driver capacity of {limit:,} per channel")
            self.set(_LIMIT_SAMPLES, self.new_uint64(samples), "Set samples per channel")
            limit = self.get(_LIMIT_SAMPLES, self.get_uint64)
        # DSView expresses its time base in ns per horizontal division (10 divisions).
        timebase = limit * 1_000_000_000 // (rate * 10)
        self.set(_TIMEBASE, self.new_uint64(timebase), "Set time base")
        self.set(_TRIGGER_POSITION, self.new_byte(trigger.pretrigger_percent), "Set trigger position")
        source = 0
        level_adc = trigger.level_adc
        trigger_channels = trigger.channels
        if trigger_channels:
            level_mv = trigger.level_mv
            requested_levels = trigger._levels(level_mv if level_mv is not None else level_adc)
            codes = []
            for channel, level in zip(trigger_channels, requested_levels):
                if level_mv is not None:
                    entry = entries.get(channel)
                    # Acquisition starts with the configured vertical offset as its hardware zero.
                    zero_adc = self.get(_PROBE_OFFSET, self.get_uint16, probes[channel]) if entry is None else None
                    scale = _voltage_scale(channel, mv_div=mv_div, adc_span=adc_span, zero_adc=zero_adc,
                                           calibration_entry=entry)
                    level = scale.adc_code(level)
                codes.append(level)
            for channel, code in zip(trigger_channels, codes):
                self.set(_TRIGGER_VALUE, self.new_byte(code), f"Set CH{channel} trigger level", probes[channel])
            self.set(_TRIGGER_SLOPE, self.new_byte(int(trigger.edge == "falling")), "Set trigger edge")
            if trigger.combine is None:
                source = trigger_channels[0] + 1
                level_adc = codes[0]
            else:
                source = _COMBINED_TRIGGER_SOURCES[trigger.combine]
                level_adc = (codes[0], codes[1])
        self.set(_TRIGGER_SOURCE, self.new_byte(source), "Set trigger source")
        return _PendingFrame(info.di, limit, len(channels), bool(trigger_channels),
                             lambda: self.read_hardware_zero(probes, channels), model, adc_span, level_adc, mv_div)

    def read_hardware_zero(self, probes, channels):
        offsets = {}
        for channel in channels:
            try:
                offset = self.get(_PROBE_HW_OFFSET, self.get_uint16, probes[channel])
            except ScopeError:
                continue
            if 0 <= offset <= 255:
                offsets[channel] = offset
        return offsets

    def collect(self, frame, timeout):
        global _pending
        _pending = frame
        try:
            self.lib.ds_set_event_callback(_on_event)
            self.lib.ds_set_datafeed_callback(_on_data)
            self.check(self.lib.ds_start_collect(), "Start acquisition")
            if not frame.ready.wait(timeout):
                kind = "triggered frame" if frame.require_trigger else "waveform"
                raise ScopeError(f"No {kind} within {timeout:g} seconds")
            if frame.error:
                raise ScopeError(frame.error)
            return frame.samples
        finally:
            try:
                self.stop_collection()
            finally:
                _pending = None

    def calibrate_hardware(self, timeout):
        self.active_scope()
        self.set_modes("dso", "normal")
        if not self.get(_HAVE_ZERO, self.get_bool):
            raise ScopeError("The scope does not support hardware calibration")

        probes = self.channels()
        for channel, probe in probes.items():
            self.set(_PROBE_ENABLED, self.new_bool(True), f"Enable CH{channel}", probe)
        has_comb = self.get(_PROBE_COMB_COMP_EN, self.get_bool)
        self.set(_INSTANT, self.new_bool(False), "Set buffered DSO acquisition")
        # DSView's zero adjustment uses 2 us/div with both channels enabled.
        timebase = 2_000
        limit = self.get(_LIMIT_SAMPLES, self.get_uint64)
        max_rate = self.get(_MAX_DSO_SAMPLERATE, self.get_uint64)
        rate = min(limit * 1_000_000_000 // (timebase * 10), max_rate // 2)
        if not rate:
            raise ScopeError("The driver reported an invalid calibration sample rate")
        self.set(_SAMPLERATE, self.new_uint64(rate), "Set calibration sample rate")
        self.set(_TIMEBASE, self.new_uint64(timebase), "Set calibration time base")
        self.set(_TRIGGER_SOURCE, self.new_byte(0), "Set automatic trigger")

        self.set(_ZERO, self.new_bool(True), "Enable hardware calibration")
        try:
            deadline = time.monotonic() + timeout
            if self._collect_calibration(timeout, wait_for_comb=has_comb):
                # DSView stops acquisition and restarts with CH0 for combined-ADC tuning.
                self.set(_PROBE_ENABLED, self.new_bool(False), "Disable CH1 for combined ADC calibration", probes[1])
                limit = self.get(_LIMIT_SAMPLES, self.get_uint64)
                rate = min(limit * 1_000_000_000 // (timebase * 10), max_rate)
                self.set(_SAMPLERATE, self.new_uint64(rate), "Set combined ADC calibration sample rate")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ScopeError(f"Hardware calibration did not finish within {timeout:g} seconds")
                self._collect_calibration(remaining, start_comb=True)
                self.set(_PROBE_ENABLED, self.new_bool(True), "Restore CH1", probes[1])
        except BaseException as error:
            try:
                self.set(_ZERO, self.new_bool(False), "Cancel hardware calibration")
                self.set(_ZERO_LOAD, self.new_bool(True), "Reload saved hardware calibration")
            except ScopeError as restore_error:
                raise ScopeError(f"{error}. Could not restore device calibration: {restore_error}") from error
            raise
        self.set(_ZERO_SET, self.new_bool(True), "Save hardware calibration to the scope")

    def _collect_calibration(self, timeout, *, wait_for_comb=False, start_comb=False):
        finished = threading.Event()
        failure = None

        @_EventCallback
        def on_event(event):
            nonlocal failure
            if event in (_DEVICE_DETACHED, _COLLECT_DETACHED):
                failure = "The scope disconnected during hardware calibration"
            elif event == _COLLECT_ERROR:
                failure = "The driver failed during hardware calibration"
            if failure or event == _COLLECT_END:
                finished.set()

        try:
            self.lib.ds_set_event_callback(on_event)
            self.lib.ds_set_datafeed_callback(_on_data)
            self.check(self.lib.ds_start_collect(), "Start hardware calibration capture")
            deadline = time.monotonic() + timeout
            while True:
                if failure:
                    raise ScopeError(failure)
                if not self.get(_ZERO, self.get_bool):
                    return False
                if finished.is_set():
                    raise ScopeError("Acquisition ended before hardware calibration completed")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ScopeError(f"Hardware calibration did not finish within {timeout:g} seconds")
                if wait_for_comb and self.get(_ZERO_COMB_FGAIN, self.get_bool):
                    return True
                if start_comb and timeout - remaining >= 0.1:
                    self.set(_ZERO_COMB, self.new_bool(True), "Start combined ADC calibration")
                finished.wait(min(0.1, remaining))
        finally:
            try:
                self.stop_collection()
            finally:
                self.lib.ds_set_event_callback(_on_event)

    def stop_collection(self):
        if self.lib.ds_is_collecting():
            result = self.lib.ds_stop_collect()
            if result and self.lib.ds_is_collecting():
                self.check(result, "Stop acquisition")


def _mode_value(modes, name, kind):
    if name not in modes:
        raise ValueError(f"Choose {kind} from {', '.join(modes)}")
    return modes[name]


def configure_modes(session: ScopeSession, *, device_mode: str = "dso",
                    operation_mode: str = "normal") -> None:
    """Apply modes to the active scope. Settings belong to this open session."""
    with _CAPTURE_LOCK:
        driver = _Driver(session)
        driver.active_scope()
        driver.set_modes(device_mode, operation_mode)


def _input_voltage_ranges(session: ScopeSession) -> tuple[int, ...]:
    with _CAPTURE_LOCK:
        driver = _Driver(session)
        driver.active_scope()
        return driver.get_values(_PROBE_VDIV, b"vdivs")


def calibrate_hardware(session: ScopeSession, *, timeout: float) -> None:
    if not math.isfinite(timeout) or not 0 < timeout <= threading.TIMEOUT_MAX:
        raise ValueError("timeout must be a positive, finite number of seconds")
    with _CAPTURE_LOCK:
        _Driver(session).calibrate_hardware(timeout)


def capture_waveform(session: ScopeSession, *, channels=(0,), trigger=None, trigger_channel=None,
                     edge="rising", level_adc=128, sample_rate_hz=DEFAULT_SAMPLE_RATE_HZ,
                     samples=None, pretrigger_percent=50, operation_mode="normal",
                     coupling="dc", mv_div=None, timeout=5.0, calibration=None, probe_factor=None) -> Waveform:
    """Read one buffered DSO waveform, optionally gated by the hardware trigger."""
    channels = tuple(channels)
    if channels not in ((0,), (1,), (0, 1), (1, 0)) or any(type(ch) is not int for ch in channels):
        raise ValueError("channels must select CH0, CH1, or both")
    channels = tuple(sorted(channels))
    if trigger is None:
        if level_adc is None:
            raise ValueError("level_adc must be an integer from 0 to 255")
        trigger = Trigger(channel=trigger_channel, edge=edge, level_adc=level_adc,
                          pretrigger_percent=pretrigger_percent)
    elif not isinstance(trigger, Trigger):
        raise TypeError("trigger must be a Trigger")
    elif (trigger_channel, edge, level_adc, pretrigger_percent) != (None, "rising", 128, 50):
        raise ValueError("Set channel, edge, threshold, and pretrigger on Trigger when passing trigger")
    if trigger.combine is not None and channels != (0, 1):
        raise ValueError("A combined trigger requires both CH0 and CH1 enabled")
    if trigger.channel is not None and trigger.channel not in channels:
        raise ValueError("The trigger channel must be enabled")
    if trigger.channels and operation_mode == "internal-test":
        raise ValueError("Use trigger auto with the internal test signal")
    if type(sample_rate_hz) is not int or sample_rate_hz <= 0:
        raise ValueError("Sample rate must be a positive integer")
    if samples is not None and (type(samples) is not int or samples < 1024 or samples % 2):
        raise ValueError("Sample count must be an even integer of at least 1024 per channel")
    _mode_value(_OPERATION_MODES, operation_mode, "operation mode")
    _mode_value(_COUPLINGS, coupling, "coupling")
    if mv_div is not None:
        _positive_finite(mv_div, "mV/div at the probe tip")
    if not math.isfinite(timeout) or not 0 < timeout <= threading.TIMEOUT_MAX:
        raise ValueError("timeout must be a positive, finite number of seconds")
    if probe_factor is None:
        probe_factor = 1 if calibration is None else calibration.probe_factor
    _positive_finite(probe_factor, "Probe factor")
    if calibration is not None:
        calibration._check_probe_factor(probe_factor)
    if not _CAPTURE_LOCK.acquire(blocking=False):
        raise ScopeError("A capture is already running")
    try:
        driver = _Driver(session)
        frame = driver.configure_capture(channels, trigger, sample_rate_hz, samples,
                                         operation_mode, coupling, mv_div, calibration, probe_factor)
        interleaved = driver.collect(frame, timeout)
        stride = len(channels)
        data = {channel: interleaved[index::stride] for index, channel in enumerate(channels)}
        return Waveform(sample_rate_hz, trigger.channel, trigger.edge, frame.level_adc, trigger.pretrigger_percent,
                        operation_mode, coupling, frame.mv_div, data, hardware_zero_adc=frame.hardware_zero_adc,
                        calibration=calibration, model=frame.model, adc_span=frame.adc_span,
                        trigger=trigger, probe_factor=probe_factor)
    finally:
        _CAPTURE_LOCK.release()


def capture_channel(session: ScopeSession, channel: int, *, edge: str = "rising",
                    level_adc: int = 128, timeout: float = 5.0) -> Capture:
    """Acquire one frame after a hardware trigger on channel 0 or 1."""
    waveform = capture_waveform(session, channels=(channel,), trigger_channel=channel,
                                edge=edge, level_adc=level_adc, timeout=timeout)
    return Capture(channel, edge, level_adc, waveform.sample_rate_hz,
                   waveform.samples_by_channel[channel])


def _yaml_float(value: float) -> str:
    text = str(value)
    # YAML 1.1 readers require a decimal point even in scientific notation.
    if "e" in text and "." not in text:
        return text.replace("e", ".0e")
    return text


def _yaml_trigger_level(level):
    if isinstance(level, tuple):
        return f"[{', '.join(map(_yaml_float, level))}]"
    return _yaml_float(level)


def save_yaml(waveform: Waveform, path: Union[str, Path], *, units: str = "adc",
              probe_factor: Optional[float] = None) -> None:
    """Write planar samples in ADC codes or millivolts as YAML."""
    if units not in ("adc", "mv"):
        raise ValueError("units must be 'adc' or 'mv'")
    if probe_factor is not None and units != "mv":
        raise ValueError("probe_factor requires units='mv'")
    format_sample = _yaml_float if units == "mv" else str
    mv_div = waveform._mv_div_for_probe(probe_factor)
    factor = waveform.probe_factor if probe_factor is None else probe_factor
    path = Path(path)
    trigger = waveform.trigger
    source = trigger.combine if trigger is not None else None
    if waveform.trigger_channel is not None:
        source = f"CH{waveform.trigger_channel}"
    temporary = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="\n",
                                         dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(f"sample_rate_hz: {waveform.sample_rate_hz}\n")
            stream.write(f"operation_mode: {waveform.operation_mode}\n")
            stream.write(f"coupling: {waveform.coupling}\nmv_div: {_yaml_float(mv_div)}\n")
            stream.write(f"probe_factor: {_yaml_float(factor)}\nadc_span: {waveform.adc_span}\n")
            count = len(next(iter(waveform.samples_by_channel.values())))
            stream.write(f"samples_per_channel: {count}\n")
            stream.write(f"trigger:\n  source: {source or 'auto'}\n")
            if source is not None:
                stream.write(f"  edge: {waveform.edge}\n")
                stream.write(f"  level_adc: {_yaml_trigger_level(waveform.level_adc)}\n")
                if trigger is not None and trigger.level_mv is not None:
                    stream.write(f"  level_mv: {_yaml_trigger_level(trigger.level_mv)}\n")
                stream.write(f"  pretrigger_percent: {waveform.pretrigger_percent}\n")
            stream.write(f"samples_{units}:\n")
            for channel, codes in waveform.samples_by_channel.items():
                samples = waveform.millivolts(channel, probe_factor=probe_factor) if units == "mv" else codes
                stream.write(f"  CH{channel}: [")
                for start in range(0, len(samples), 64):
                    if start:
                        stream.write(",\n    ")
                    stream.write(", ".join(map(format_sample, samples[start:start + 64])))
                stream.write("]\n")
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--library", required=True, type=Path)
    parser.add_argument("--resources", required=True, type=Path)
    parser.add_argument("--device", type=int, help="One-based device number from list")
    parser.add_argument("--channel", required=True, type=int, choices=(0, 1))
    parser.add_argument("--edge", choices=("rising", "falling"), default="rising")
    parser.add_argument("--level-adc", type=int, default=128)
    parser.add_argument("--timeout", type=float, default=5)
    args = parser.parse_args()
    try:
        with ScopeSession(args.library, args.resources) as session:
            devices = session.wait_for_devices(3.0)
            if not devices:
                raise ScopeError("No supported DSCope detected")
            if args.device is None and len(devices) > 1:
                raise ScopeError("Multiple devices found. Pass --device NUMBER.")
            number = args.device if args.device is not None else 1
            if not 1 <= number <= len(devices):
                raise ScopeError(f"Device {number} unavailable")
            session.open_device(devices[number - 1])
            result = capture_channel(session, args.channel, edge=args.edge,
                                     level_adc=args.level_adc, timeout=args.timeout)
        print(f"CH{result.channel} {result.edge}: {len(result.samples)} samples at {result.sample_rate_hz:,} Hz")
        print(f"ADC min={min(result.samples)} max={max(result.samples)} first16={list(result.samples[:16])}")
        return 0
    except (ScopeError, ValueError, OSError) as error:
        print(f"dscope capture: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
