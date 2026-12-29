"""Hardware encoder device discovery and FFmpeg multi-GPU selection helpers.

Pure Python module (zero Qt imports) providing fast, cached enumeration of
NVIDIA / AMD / Intel / VAAPI render devices plus the locked system CPU name
across Windows, Linux, and Steam Deck.
"""
from __future__ import annotations

from dataclasses import dataclass
import glob
import os
import platform
import re
import shutil
import subprocess
import sys
import threading

_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
_VIRTUAL_ADAPTER_TOKENS = (
    "microsoft basic",
    "parsec",
    "virtual",
    "iddsample",
    "meta virtual",
    "spacedesk",
    "citrix",
    "vmware",
    "vbox",
    "remote display",
    "mirror driver",
)

_LOCK = threading.Lock()
_CACHED_DEVICES: dict[str, list["HardwareEncoderDevice"]] | None = None
_CACHED_CPU_NAME: str | None = None
_LSPCI_CACHE: dict[str, str] = {}


@dataclass(frozen=True)
class HardwareEncoderDevice:
    """Single GPU render device (or locked system CPU entry) for an encoder family."""

    vendor: str
    device_id: str
    name: str
    locked: bool = False


def clear_hw_devices_cache() -> None:
    """Drop cached GPU/CPU discovery results (used by tests and manual re-probe)."""
    global _CACHED_DEVICES, _CACHED_CPU_NAME
    with _LOCK:
        _CACHED_DEVICES = None
        _CACHED_CPU_NAME = None
        _LSPCI_CACHE.clear()


def encoder_family_for_codec(codec: str | None, display_name: str = "") -> str:
    """Map an FFmpeg encoder codec/label to ``nvenc`` / ``amf`` / ``qsv`` / ``vaapi`` / ``cpu``."""
    raw = str(codec or "").strip().lower()
    disp = str(display_name or "").strip().lower()
    if raw == "__steempeg_direct_copy__":
        return ""
    if "nvenc" in raw or "nvenc" in disp or "nvidia" in disp:
        return "nvenc"
    if "amf" in raw or "amf" in disp or "amd" in disp:
        return "amf"
    if "qsv" in raw or "quicksync" in disp or "intel" in disp:
        return "qsv"
    if "vaapi" in raw or "vaapi" in disp:
        return "vaapi"
    if raw.startswith("lib") or "cpu" in disp or "software" in disp:
        return "cpu"
    return ""


def _is_virtual_adapter(name: str) -> bool:
    low = str(name or "").strip().lower()
    if not low:
        return True
    return any(tok in low for tok in _VIRTUAL_ADAPTER_TOKENS)


def short_gpu_display_name(name: str) -> str:
    """Trim redundant vendor prefixes for compact labels (e.g. Final Render Details)."""
    clean = " ".join(str(name or "").split())
    for prefix in (
        "NVIDIA GeForce ",
        "NVIDIA ",
        "AMD Radeon(TM) ",
        "AMD Radeon ",
        "AMD ",
        "Intel(R) ",
        "Intel ",
    ):
        if clean.startswith(prefix) and len(clean) > len(prefix) + 2:
            return clean[len(prefix):].strip()
    return clean


def _clean_cpu_name(name: str) -> str:
    return " ".join(str(name or "").replace("(R)", "").replace("(TM)", "").split())


def detect_cpu_name() -> str:
    """Return a clean human-readable CPU model string (cached)."""
    global _CACHED_CPU_NAME
    with _LOCK:
        if _CACHED_CPU_NAME is not None:
            return _CACHED_CPU_NAME

    cpu = ""
    if sys.platform == "win32":
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
            ) as key:
                cpu = str(winreg.QueryValueEx(key, "ProcessorNameString")[0] or "").strip()
        except Exception:
            cpu = ""
    elif sys.platform.startswith("linux"):
        try:
            with open("/proc/cpuinfo", encoding="utf-8", errors="ignore") as handle:
                for line in handle:
                    if line.lower().startswith("model name"):
                        _, _, val = line.partition(":")
                        cpu = val.strip()
                        if cpu:
                            break
        except OSError:
            cpu = ""

    if not cpu:
        cpu = str(platform.processor() or "").strip() or "CPU"
    cpu = _clean_cpu_name(cpu) or "CPU"

    with _LOCK:
        _CACHED_CPU_NAME = cpu
    return cpu


def _parse_nvidia_smi_output(text: str) -> list[HardwareEncoderDevice]:
    devices: list[HardwareEncoderDevice] = []
    for line in str(text or "").splitlines():
        raw = line.strip()
        if not raw:
            continue
        idx_s, sep, name = raw.partition(",")
        if not sep:
            continue
        idx_s = idx_s.strip()
        gpu_name = " ".join(name.strip().split())
        if idx_s.isdigit() and gpu_name and not _is_virtual_adapter(gpu_name):
            devices.append(
                HardwareEncoderDevice(vendor="nvenc", device_id=idx_s, name=gpu_name)
            )
    return devices


def _query_nvidia_smi() -> list[HardwareEncoderDevice]:
    exe = shutil.which("nvidia-smi")
    if not exe:
        return []
    try:
        res = subprocess.run(
            [exe, "--query-gpu=index,name", "--format=csv,noheader"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=2.0,
            creationflags=_NO_WINDOW,
        )
        if res.returncode != 0:
            return []
        return _parse_nvidia_smi_output(res.stdout)
    except (OSError, subprocess.TimeoutExpired):
        return []


def _windows_registry_adapter_names() -> list[str]:
    """Read real physical display adapter descriptions from Windows registry."""
    if sys.platform != "win32":
        return []
    names: list[str] = []
    try:
        import winreg

        cls_path = (
            r"SYSTEM\CurrentControlSet\Control\Class"
            r"\{4d36e968-e325-11ce-bfc1-08002be10318}"
        )
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, cls_path) as cls_key:
            idx = 0
            keys: list[str] = []
            while True:
                try:
                    sub = winreg.EnumKey(cls_key, idx)
                except OSError:
                    break
                idx += 1
                if sub.isdigit():
                    keys.append(sub)
            for sub in sorted(keys):
                try:
                    with winreg.OpenKey(cls_key, sub) as drv_key:
                        desc = " ".join(
                            str(winreg.QueryValueEx(drv_key, "DriverDesc")[0] or "").split()
                        )
                        if desc and not _is_virtual_adapter(desc):
                            names.append(desc)
                except OSError:
                    continue
    except Exception:
        return []
    return names


def _build_windows_devices_from_names(
    adapter_names: list[str],
    *,
    nvidia_smi_devices: list[HardwareEncoderDevice] | None = None,
) -> dict[str, list[HardwareEncoderDevice]]:
    """Classify Windows display adapter strings into ``nvenc`` / ``amf`` / ``qsv`` lists."""
    out: dict[str, list[HardwareEncoderDevice]] = {
        "nvenc": list(nvidia_smi_devices or ()),
        "amf": [],
        "qsv": [],
        "vaapi": [],
    }
    nv_fallback_idx = 0
    amf_idx = 0
    qsv_idx = 0
    use_nv_fallback = not out["nvenc"]

    for raw in adapter_names:
        name = " ".join(str(raw or "").split())
        if _is_virtual_adapter(name):
            continue
        low = name.lower()
        if "nvidia" in low or "geforce" in low or "quadro" in low or "rtx" in low:
            if use_nv_fallback:
                out["nvenc"].append(
                    HardwareEncoderDevice("nvenc", str(nv_fallback_idx), name)
                )
                nv_fallback_idx += 1
        elif "amd" in low or "radeon" in low or "ati " in low:
            out["amf"].append(HardwareEncoderDevice("amf", str(amf_idx), name))
            amf_idx += 1
        elif (
            "intel" in low
            or "arc " in low
            or "uhd graphics" in low
            or "iris" in low
            or "hd graphics" in low
        ):
            out["qsv"].append(HardwareEncoderDevice("qsv", str(qsv_idx), name))
            qsv_idx += 1
    return out


def _linux_gpu_name_for_node(render_node: str, vendor_hex: str) -> str:
    base = os.path.basename(render_node)
    dev_link = os.path.join("/sys/class/drm", base, "device")
    slot = ""
    try:
        slot = os.path.basename(os.path.realpath(dev_link))
    except OSError:
        slot = ""
    if slot:
        cached = _LSPCI_CACHE.get(slot)
        if cached:
            return cached
        lspci = shutil.which("lspci")
        if lspci:
            try:
                res = subprocess.run(
                    [lspci, "-s", slot],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    encoding="utf-8",
                    errors="ignore",
                    timeout=1.5,
                )
                if res.returncode == 0 and res.stdout.strip():
                    line = res.stdout.strip().splitlines()[0]
                    # Strip PCI slot prefix and class label before the model name.
                    m = re.search(r":\s+[^:]+:\s+(.+)$", line)
                    name = m.group(1).strip() if m else line.strip()
                    name = re.sub(r"\s*\(rev\s+[0-9a-fA-F]+\)\s*$", "", name).strip()
                    if name:
                        _LSPCI_CACHE[slot] = name
                        return name
            except (OSError, subprocess.TimeoutExpired):
                pass
    vendor_label = {
        "0x10de": "NVIDIA GPU",
        "0x1002": "AMD GPU",
        "0x8086": "Intel GPU",
    }.get(vendor_hex, "GPU")
    return f"{vendor_label} ({base})"


def _detect_linux_devices() -> dict[str, list[HardwareEncoderDevice]]:
    out: dict[str, list[HardwareEncoderDevice]] = {
        "nvenc": _query_nvidia_smi(),
        "amf": [],
        "qsv": [],
        "vaapi": [],
    }
    all_vaapi: list[HardwareEncoderDevice] = []
    non_nv_vaapi: list[HardwareEncoderDevice] = []
    for node in sorted(glob.glob("/dev/dri/renderD*")):
        base = os.path.basename(node)
        vendor_path = os.path.join("/sys/class/drm", base, "device", "vendor")
        vendor_hex = ""
        try:
            with open(vendor_path, encoding="utf-8", errors="ignore") as handle:
                vendor_hex = handle.read().strip().lower()
        except OSError:
            vendor_hex = ""
        name = _linux_gpu_name_for_node(node, vendor_hex)
        dev = HardwareEncoderDevice(vendor="vaapi", device_id=node, name=name)
        all_vaapi.append(dev)
        if vendor_hex != "0x10de":
            non_nv_vaapi.append(dev)
        if vendor_hex == "0x8086":
            out["qsv"].append(HardwareEncoderDevice("qsv", node, name))
        elif vendor_hex == "0x1002":
            out["amf"].append(HardwareEncoderDevice("amf", node, name))
        elif vendor_hex == "0x10de" and not out["nvenc"]:
            out["nvenc"].append(
                HardwareEncoderDevice("nvenc", str(len(out["nvenc"])), name)
            )
    out["vaapi"] = non_nv_vaapi or all_vaapi
    return out


def detect_gpu_devices_by_family(
    *, force_refresh: bool = False
) -> dict[str, list[HardwareEncoderDevice]]:
    """Discover GPU devices per encoder family plus the locked system CPU entry."""
    global _CACHED_DEVICES
    with _LOCK:
        if _CACHED_DEVICES is not None and not force_refresh:
            return {k: list(v) for k, v in _CACHED_DEVICES.items()}

    if sys.platform == "win32":
        smi = _query_nvidia_smi()
        result = _build_windows_devices_from_names(
            _windows_registry_adapter_names(),
            nvidia_smi_devices=smi,
        )
    elif sys.platform.startswith("linux"):
        result = _detect_linux_devices()
    else:
        result = {"nvenc": [], "amf": [], "qsv": [], "vaapi": []}

    result["cpu"] = [
        HardwareEncoderDevice(
            vendor="cpu",
            device_id="cpu",
            name=detect_cpu_name(),
            locked=True,
        )
    ]

    with _LOCK:
        _CACHED_DEVICES = result
    return {k: list(v) for k, v in result.items()}


def devices_for_encoder(
    codec: str | None, display_name: str = ""
) -> list[HardwareEncoderDevice]:
    """Return discovered devices for one encoder combo entry."""
    family = encoder_family_for_codec(codec, display_name)
    if not family:
        return []
    return list(detect_gpu_devices_by_family().get(family) or ())


def resolve_device_for_encoder(
    devices: list[HardwareEncoderDevice], saved_id: str | None
) -> HardwareEncoderDevice | None:
    """Resolve the active device from ``saved_id``, defaulting to the first device."""
    if not devices:
        return None
    target = str(saved_id or "").strip()
    if target:
        for dev in devices:
            if dev.device_id == target:
                return dev
    return devices[0]


def ffmpeg_encoder_device_args(
    encoder: str,
    device_id: str | None,
    *,
    platform_name: str | None = None,
) -> tuple[str, str, str]:
    """Return ``(pre_input_args, encoder_extra_args, vaapi_node)`` for ``encoder``.

    Empty ``device_id`` leaves FFmpeg on its default adapter so single-GPU
    systems keep identical command lines.
    """
    enc = str(encoder or "").strip().lower()
    dev = str(device_id or "").strip()
    plat = str(platform_name or sys.platform).lower()
    if not enc or not dev:
        return ("", "", "")

    if enc.endswith("_nvenc"):
        if dev.isdigit():
            return ("", f"-gpu {int(dev)} ", "")
        return ("", "", "")

    if enc.endswith("_vaapi"):
        if dev.startswith("/dev/dri/"):
            return ("", "", dev)
        return ("", "", "")

    if enc.endswith("_qsv"):
        if plat.startswith("linux") and dev.startswith("/dev/dri/"):
            return (f'-init_hw_device qsv=hw:"{dev}" -filter_hw_device hw ', "", "")
        if plat == "win32" and dev.isdigit() and int(dev) > 0:
            idx = int(dev)
            return (
                f"-init_hw_device d3d11va=hw:{idx} "
                f"-init_hw_device qsv=qs@hw -filter_hw_device qs ",
                "",
                "",
            )
        return ("", "", "")

    if enc.endswith("_amf"):
        if plat == "win32" and dev.isdigit() and int(dev) > 0:
            idx = int(dev)
            return (
                f"-init_hw_device d3d11va=amf:{idx} -filter_hw_device amf ",
                "",
                "",
            )
        return ("", "", "")

    return ("", "", "")
