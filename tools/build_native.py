"""Build libsigrok4DSL and stage a runnable dscope directory."""

import argparse
import hashlib
import os
import re
import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path
from urllib.request import urlopen


PROJECT = Path(__file__).resolve().parents[1]
LIBUSB_VERSION = "1.0.30"
LIBUSB_ARCHIVE = f"libusb-{LIBUSB_VERSION}.7z"
LIBUSB_URL = f"https://github.com/libusb/libusb/releases/download/v{LIBUSB_VERSION}/{LIBUSB_ARCHIVE}"
LIBUSB_SHA256 = "7fb1dfec805b97983763d7d0ae244320da12add1003d4249c96cc4d586398c79"
LIBUSB_SDK_FILES = (
    "include/libusb.h",
    "MinGW64/static/libusb-1.0.dll.a",
    "MinGW64/dll/libusb-1.0.dll",
)


def upstream_sources(source):
    cmake = (source / "CMakeLists.txt").read_text(encoding="utf-8")
    files = []
    for name in ("libsigrok4DSL_SOURCES", "common_SOURCES"):
        match = re.search(rf"^set\({name}\s+(.*?)^\)", cmake, re.MULTILINE | re.DOTALL)
        if match is None:
            raise ValueError(f"Cannot find {name} in the DSView CMakeLists.txt")
        files.extend(match.group(1).split())
    return files


def linux_flags(sysroot):
    env = os.environ.copy()
    flags = ["-fPIC"]
    if sysroot:
        env.update(
            PKG_CONFIG_SYSROOT_DIR=str(sysroot),
            PKG_CONFIG_LIBDIR=os.pathsep.join(
                str(sysroot / path) for path in ("usr/lib/aarch64-linux-gnu/pkgconfig", "usr/share/pkgconfig")
            ),
            PKG_CONFIG_PATH="",
        )
        flags.append(f"--sysroot={sysroot}")
    packages = ["glib-2.0", "libusb-1.0", "zlib"]
    includes = subprocess.check_output(["pkg-config", "--cflags", *packages], env=env, text=True)
    libs = subprocess.check_output(["pkg-config", "--libs", *packages], env=env, text=True)
    return flags + shlex.split(includes), shlex.split(libs) + ["-lm", "-Wl,-z,defs"]


def download_libusb(output):
    """Fetch and cache the pinned MinGW64 SDK next to the build output."""
    sdk = output / ".deps" / f"libusb-{LIBUSB_VERSION}"
    if all((sdk / name).is_file() for name in LIBUSB_SDK_FILES):
        return sdk
    extractor = shutil.which("7z") or shutil.which("7zz")
    if extractor is None:
        raise ValueError("Install mingw-w64-x86_64-7zip in MSYS2 or pass --libusb-sdk")

    sdk.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=sdk.parent) as temp:
        archive = Path(temp) / LIBUSB_ARCHIVE
        staged = Path(temp) / "sdk"
        print(f"Downloading libusb {LIBUSB_VERSION} Windows SDK", flush=True)
        with urlopen(LIBUSB_URL, timeout=30) as response:
            data = response.read()
        if hashlib.sha256(data).hexdigest() != LIBUSB_SHA256:
            raise ValueError(f"SHA-256 mismatch for {LIBUSB_ARCHIVE}")
        archive.write_bytes(data)
        subprocess.run([extractor, "x", "-y", f"-o{staged}", str(archive), *LIBUSB_SDK_FILES], check=True)
        if not all((staged / name).is_file() for name in LIBUSB_SDK_FILES):
            raise ValueError(f"{LIBUSB_ARCHIVE} is missing the MinGW64 SDK files")
        try:
            staged.rename(sdk)
        except OSError:
            # A concurrent build may have populated the cache first.
            if not all((sdk / name).is_file() for name in LIBUSB_SDK_FILES):
                raise
    return sdk


def windows_zlib(prefix, compiler):
    dlltool = subprocess.check_output(compiler + ["-print-prog-name=dlltool"], text=True).strip()
    for name in ("libz.dll.a", "libzlib1.dll.a"):
        import_library = prefix / "lib" / name
        if import_library.is_file():
            dll_name = subprocess.check_output([dlltool, "-I", str(import_library)], text=True).strip()
            dll = prefix / "bin" / dll_name
            if dll.is_file():
                return import_library, dll
    raise ValueError(f"No matching zlib import library and DLL in {prefix}. Install mingw-w64-x86_64-zlib.")


def windows_inputs(prefix, usb, winpthread, includes, compiler):
    header, import_library, dll = (usb / name for name in LIBUSB_SDK_FILES)
    zlib_import_library, zlib_dll = windows_zlib(prefix, compiler)
    usb_include = includes / "libusb-1.0"
    usb_include.mkdir(parents=True, exist_ok=True)
    shutil.copy2(header, usb_include)
    flags = [
        "-I", str(includes), "-I", str(prefix / "include"),
        "-I", str(prefix / "include/glib-2.0"), "-I", str(prefix / "lib/glib-2.0/include"),
    ]
    libs = [
        "-L", str(prefix / "lib"), "-lglib-2.0",
        str(zlib_import_library), str(import_library),
        "-static-libgcc", "-Wl,--export-all-symbols,--no-insert-timestamp",
    ]
    runtime = [prefix / "bin" / name for name in (
        "libglib-2.0-0.dll", "libintl-8.dll", "libiconv-2.dll", "libpcre2-8-0.dll",
    )]
    runtime.extend([winpthread or prefix / "bin/libwinpthread-1.dll", zlib_dll, dll])
    for path in runtime:
        if not path.is_file():
            raise FileNotFoundError(path)
    return flags, libs, runtime


def build(args):
    source = args.dsview.resolve(strict=True)
    output = args.output.resolve()
    native = output / "native"
    native.mkdir(parents=True, exist_ok=True)
    resources = output / "res"
    resources.mkdir(exist_ok=True)

    compiler = [args.cc]
    macros = subprocess.check_output(compiler + ["-dM", "-E", "-"], input="", text=True)
    windows = args.target == "windows-x64"
    required = ("_WIN64", "__x86_64__") if windows else ("__linux__", "__aarch64__")
    if any(f"#define {macro} 1\n" not in macros for macro in required):
        raise ValueError(f"{args.cc} does not target {args.target}")

    if windows:
        usb = args.libusb_sdk.resolve() if args.libusb_sdk is not None else download_libusb(output)
        flags, libs, runtime = windows_inputs(
            args.mingw_prefix.resolve(), usb,
            args.winpthread_dll, output / ".includes", compiler,
        )
        library = native / "sigrok4dsl.dll"
    else:
        flags, libs = linux_flags(args.sysroot.resolve() if args.sysroot else None)
        runtime = []
        library = native / "libsigrok4dsl.so"

    subprocess.run(
        compiler + ["-shared", "-O2", "-pthread", "-Ilibsigrok4DSL", "-Icommon"]
        + flags + upstream_sources(source) + libs + ["-o", str(library)],
        cwd=source,
        check=True,
    )
    for path in runtime:
        shutil.copy2(path, native)
    for model in ("U2P20", "U3P100"):
        for extension in ("bin", "fw"):
            filename = f"DSCope{model}.{extension}"
            path = source / "DSView/res" / filename
            if extension == "bin" or path.is_file():
                shutil.copy2(path, resources)
    shutil.copytree(
        PROJECT / "dscope", output / "dscope",
        dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    shutil.copy2(source / "COPYING", output / "DSView-COPYING.txt")
    print(library)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", choices=("linux-arm64", "windows-x64"))
    parser.add_argument("--dsview", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--cc", default="gcc")
    parser.add_argument("--sysroot", type=Path)
    parser.add_argument("--mingw-prefix", type=Path)
    parser.add_argument("--libusb-sdk", type=Path, help="Use an existing Windows libusb SDK directory")
    parser.add_argument("--winpthread-dll", type=Path)
    args = parser.parse_args()
    if args.target == "windows-x64" and args.mingw_prefix is None:
        parser.error("windows-x64 requires --mingw-prefix")
    try:
        build(args)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"build_native: {error}\n")


if __name__ == "__main__":
    main()
