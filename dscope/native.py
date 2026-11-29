"""Direct bindings to the DSView libsigrok4DSL device lifecycle API."""

import ctypes as C
import os
import threading
import time
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .models import MODEL_NAMES, model_from_name


class ScopeError(RuntimeError):
    """The driver could not perform the requested operation."""


@dataclass(frozen=True)
class Device:
    name: str
    handle: int

    @property
    def model(self) -> Optional[str]:
        return model_from_name(self.name)


class _DeviceInfo(C.Structure):
    _fields_ = [("handle", C.c_ulonglong), ("name", C.c_char * 150)]


class _ActiveDeviceInfo(C.Structure):
    _fields_ = _DeviceInfo._fields_ + [
        ("path", C.c_char * 256),
        ("driver_name", C.c_char * 20),
        ("dev_type", C.c_int),
        ("actived_times", C.c_int),
        ("di", C.c_void_p),
    ]


_ACTIVE_STATUS = 10004  # SR_ST_ACTIVE
_SESSION_LOCK = threading.Lock()


def _bind(library, name, result, *arguments):
    function = getattr(library, name)
    function.restype = result
    function.argtypes = list(arguments)
    return function


class ScopeSession:
    """Own one libsigrok4DSL context and its active device."""

    def __init__(self, library: Path, resources: Path, *, model: Optional[str] = None, quiet: bool = False):
        if model is not None and (not isinstance(model, str) or model.lower() not in MODEL_NAMES):
            raise ValueError(f"Choose model from {', '.join(MODEL_NAMES)}")
        self.model = model.lower() if model is not None else None
        self._quiet = quiet
        self._library_path = library.resolve(strict=True)
        self._resources = resources.resolve(strict=True)
        self._lib = None

    def __enter__(self):
        if not _SESSION_LOCK.acquire(blocking=False):
            raise ScopeError("libsigrok4DSL already has an open session in this process")
        try:
            self._initialize()
        except BaseException:
            _SESSION_LOCK.release()
            raise
        return self

    def _initialize(self):
        if not self._resources.is_dir():
            raise ScopeError(f"Resource directory expected: {self._resources}")
        resource_path = str(self._resources).encode("utf-8")
        if len(resource_path) >= 500:
            raise ScopeError("Resource directory path exceeds the libsigrok4DSL limit")

        dll_directory = (
            os.add_dll_directory(str(self._library_path.parent))
            if os.name == "nt"
            else nullcontext()
        )
        try:
            with dll_directory:
                lib = C.CDLL(str(self._library_path))
                # ds_get_device_list uses g_try_malloc0. Free with its GLib.
                if os.name == "nt":
                    glib = C.CDLL(str(self._library_path.with_name("libglib-2.0-0.dll")))
                else:
                    glib = lib
                self._free = _bind(glib, "g_free", None, C.c_void_p)
            self._bind_driver(lib)
            if self._quiet or hasattr(lib, "ds_log_level"):
                # ds_log_level sets the level for the next initialization as well.
                _bind(lib, "ds_log_level", None, C.c_int)(0 if self._quiet else 3)
        except (OSError, AttributeError) as error:
            raise ScopeError(f"Cannot load the DSView API from {self._library_path}: {error}") from error

        lib.ds_set_firmware_resource_dir(resource_path)
        self._check(lib.ds_lib_init(), "ds_lib_init", lib)
        self._lib = lib

    @staticmethod
    def _bind_driver(lib):
        _bind(lib, "ds_set_firmware_resource_dir", None, C.c_char_p)
        _bind(lib, "ds_lib_init", C.c_int)
        _bind(lib, "ds_lib_exit", C.c_int)
        _bind(lib, "ds_get_last_error", C.c_int)
        _bind(lib, "sr_error_str", C.c_char_p, C.c_int)
        _bind(lib, "ds_get_device_list", C.c_int, C.POINTER(C.POINTER(_DeviceInfo)), C.POINTER(C.c_int))
        _bind(lib, "ds_active_device", C.c_int, C.c_ulonglong)
        _bind(lib, "ds_get_actived_device_info", C.c_int, C.POINTER(_ActiveDeviceInfo))
        _bind(lib, "ds_get_actived_device_init_status", C.c_int, C.POINTER(C.c_int))

    def __exit__(self, exc_type, exc, traceback):
        lib = self._lib
        self._lib = None
        try:
            result = lib.ds_lib_exit()
            if exc is None:
                self._check(result, "ds_lib_exit", lib)
        finally:
            _SESSION_LOCK.release()

    @staticmethod
    def _check(result, operation, lib):
        if result == 0:
            return
        message = lib.sr_error_str(result) or b"Unknown error"
        raise ScopeError(f"{operation}: {message.decode('utf-8', 'replace')} ({result})")

    def _driver(self):
        if self._lib is None:
            raise ScopeError("Use ScopeSession as a context manager")
        return self._lib

    def list_devices(self) -> list[Device]:
        lib = self._driver()
        entries = C.POINTER(_DeviceInfo)()
        count = C.c_int()
        try:
            self._check(lib.ds_get_device_list(C.byref(entries), C.byref(count)), "ds_get_device_list", lib)
            devices = []
            for index in range(count.value):
                entry = entries[index]
                name = entry.name.decode("utf-8", "replace")
                model = model_from_name(name)
                if model is not None and (self.model is None or self.model == model):
                    devices.append(Device(name, entry.handle))
            return devices
        finally:
            if entries:
                self._free(entries)

    def wait_for_devices(self, timeout: float, minimum: int = 1) -> list[Device]:
        deadline = time.monotonic() + timeout
        while True:
            devices = self.list_devices()
            remaining = deadline - time.monotonic()
            if len(devices) >= minimum or remaining <= 0:
                return devices
            time.sleep(min(0.1, remaining))

    def open_device(self, device: Device) -> None:
        lib = self._driver()
        model = device.model
        if model is None or (self.model is not None and self.model != model):
            raise ScopeError(f"Unsupported device for this session: {device.name}")
        bitstream = self._resources / (MODEL_NAMES[model].replace(" ", "") + ".bin")
        if not bitstream.is_file():
            raise ScopeError(f"Missing DSView resource: {bitstream}")
        result = lib.ds_active_device(device.handle)
        driver_error = lib.ds_get_last_error()
        self._check(driver_error or result, "ds_active_device", lib)
        info = _ActiveDeviceInfo()
        self._check(lib.ds_get_actived_device_info(C.byref(info)), "ds_get_actived_device_info", lib)
        if info.handle != device.handle:
            raise ScopeError(f"The driver did not activate the selected {device.name}")
        status = C.c_int()
        result = lib.ds_get_actived_device_init_status(C.byref(status))
        self._check(result, "ds_get_actived_device_init_status", lib)
        if status.value != _ACTIVE_STATUS:
            raise ScopeError(f"{device.name} is not active (driver status {status.value})")
