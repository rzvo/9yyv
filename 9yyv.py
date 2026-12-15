"""
9yyv Generate - مثبّت البورت
Single-file Python app: Python + pywebview window + HTML/CSS/JS interface
(the HTML is embedded in this same .py file below).

EDIT THE SETTINGS AT THE TOP OF THIS FILE:
- APP_TITLE
- ICON_PATH    -> your icon file (used by the build command --icon)
- LOGO_PATH    -> your logo image shown in the header, e.g. "LOGO_PATH.jpg"
                  (JPG/PNG/GIF all work in the HTML header; leave "" to hide)
- PAYLOAD_FOLDER -> folder containing your OptiScaler files
- THEME        -> white / black colors used by the HTML design

BUILD (after: pip install pyinstaller pywebview):
python -m PyInstaller --onefile --windowed --icon=icon.ico --collect-all webview --add-data "payload;payload" --add-data "LOGO_PATH.jpg;." --add-data "runtimes;runtimes" --name "9yyv Generate" 9yyv.py

PAYLOAD (put this folder next to this .py file, or next to the built .exe):
payload/dxgi.dll
payload/OptiScaler.ini
payload/9yyv-fg/...
payload/Licenses/...
payload/CHANGELOG-Opti-Venom.md
payload/setup_linux.sh
payload/setup_windows.bat
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import zipfile
from pathlib import Path

import webview


# ============================================================
# SETTINGS - EDIT HERE IN NOTEPAD
# ============================================================

APP_TITLE = "9yyv Generate"
APP_SUBTITLE = "مثبّت البورت"
APP_VERSION = "1.3.2"

ICON_PATH = "icon.ico"          # Used by the PyInstaller build command (--icon).
LOGO_PATH = "LOGO_PATH.jpg"     # Full-window background image. Leave "" for plain white/black.
PAYLOAD_FOLDER = "payload"      # Folder with the OptiScaler files listed above.

# White and black theme. These colors are injected into the HTML below.
THEME = {
    "bg": "#FFFFFF",
    "panel": "#FFFFFF",
    "soft": "#F7F7F7",
    "log_bg": "#FAFAFA",
    "border": "#DDDDDD",
    "text": "#111111",
    "muted": "#767676",
    "black": "#111111",
    "dark2": "#232323",
    "hover": "#2B2B2B",
    "white": "#FFFFFF",
    "grey": "#BBBBBB",
}

CONFLICT_FOLDERS = ("mfg", "dlss", "xess", "fsr")
PAYLOAD_ITEMS = (
    "dxgi.dll",
    "OptiScaler.ini",
    "9yyv-fg",
    "Licenses",
    "CHANGELOG-Opti-Venom.md",
    "setup_linux.sh",
    "setup_windows.bat",
)
REQUIRED_PAYLOAD_ITEMS = ("dxgi.dll", "OptiScaler.ini", "9yyv-fg")

# Engine (9yyv.exe / previous 9yyv.exe / legacy whiskey.exe) install
# layout. Proven by loader experiments: the payload folder ships as
# 9yyv-fg and is selected with OptiDllPath in the ini, while the ini
# filename must stay OptiScaler.ini (the loader ignores any other name)
# and OptiScaler.log stays its log. Standalone game-folder installs keep
# installing into an OptiScaler folder (no OptiDllPath), so their layout
# is unchanged.
FG_FOLDER = "9yyv-fg"
FG_PREV_FOLDER = "stella-fg"
FG_PREV2_FOLDER = "9yyv-fg"
FG_LEGACY_FOLDER = "OptiScaler"
FG_INI = "OptiScaler.ini"
ENGINE_EXES = {"9yyv.exe", "stella.exe", "whiskey.exe", "larp.exe", "absolut.exe"}
PORT_EXES = {"larp.exe": "Larp", "vodka.exe": "Vodka", "absolut.exe": "Absolut"}

# DLSS5 edition downloads these at install time and verifies their SHA-256.
DLSS5_F5_URL = "https://github.com/janblade/OptiScaler-F5-DLSSNR-Multipass/releases/download/v0.1.42/v0.1.42-Optiscaler-F5.zip"
DLSS5_F5_SHA256 = "21c5eb20974e8f3f91f0907fd0ea801d0a1e3288a3b83dca0b96d12bca81daf9"
DLSSNR_RUNTIME_URL = "https://github.com/LoreanXavier/sh3-dlss5-runtime/releases/download/dlssnr-310.9.16/nvngx_dlssnr.dll"
DLSSNR_RUNTIME_SHA256 = "2bc19bc09a7b89dd44f73e2ac0108fcc586e2154bdd0830f242f4f040e28789f"

# Loader/proxy DLL names that conflict with dxgi.dll when sitting beside the exe.
CONFLICT_DLLS = (
    "version.dll",
    "winmm.dll",
    "d3d12.dll",
    "dbghelp.dll",
    "winhttp.dll",
    "wininet.dll",
    "nvngx.dll",
    "nvapi64.dll",
)
# Loose upscaler SDK DLLs beside the exe (the bundled copies live in OptiScaler\).
LOOSE_SDK_PREFIXES = ("amd_fidelityfx", "libxess", "libxell")

# Files that mark an installed localization beside the executable.
ARABIZATION_MARKERS = ("gtavi_ar_dict.bin", "gtavi_ar_font.cfx")
# Font settings from an existing install are carried over after copying ours.
PRESERVED_FONT_KEYS = (("menu", "ttffontpath"), ("menu", "usehqfont"), ("menu", "fontsize"))


# ============================================================
# FILE PATHS
# ============================================================

def script_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def resource_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", script_dir()))
    return script_dir()


def resolve_payload_dir() -> Path:
    candidates: list[Path] = []
    env_payload = os.environ.get("OPTISCALER_PAYLOAD_DIR")
    if env_payload:
        candidates.append(Path(env_payload).expanduser())
    # When frozen, the payload embedded in the exe (_MEIPASS) comes first, so
    # an incomplete "payload" folder left beside the exe (or inside the port
    # folder the exe was launched from) can never shadow the bundled files.
    if getattr(sys, "frozen", False):
        candidates.append(resource_dir() / PAYLOAD_FOLDER)
    candidates.append(script_dir() / PAYLOAD_FOLDER)
    candidates.append(resource_dir() / PAYLOAD_FOLDER)
    candidates.append(Path.cwd() / PAYLOAD_FOLDER)

    # De-duplicate while keeping priority order.
    ordered = list(dict.fromkeys(candidates))

    def score(candidate: Path) -> int:
        total = 0
        for item in REQUIRED_PAYLOAD_ITEMS:
            if (candidate / item).exists():
                total += 1
            elif item == "dxgi.dll" and (candidate / "OptiScaler.dll").exists():
                total += 1
        return total

    for candidate in ordered:
        if score(candidate) == len(REQUIRED_PAYLOAD_ITEMS):
            return candidate
    # Nothing complete: report the closest candidate instead of blindly
    # blaming the first folder in the list.
    return max(ordered, key=score)


# ============================================================
# PORT DETECTION AND INSTALL LOGIC
# ============================================================

def resolve_runtime_dir() -> Path:
    candidates = [
        script_dir() / "runtimes",
        resource_dir() / "runtimes",
        Path.cwd() / "runtimes",
    ]
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    return candidates[0]


def find_child(parent: Path, wanted_lower: str) -> Path | None:
    if not parent.is_dir():
        return None
    for entry in parent.iterdir():
        if entry.name.lower() == wanted_lower:
            return entry
    return None


def port_result(exe_path: Path) -> dict:
    return {
        "port_label": PORT_EXES.get(exe_path.name.lower(), f"بورت جديد ({exe_path.name})"),
        "exe_name": exe_path.name,
        "exe_path": str(exe_path),
        "install_dir": str(exe_path.parent),
    }


GENERIC_PORT_BLOCKED = ("setup", "uninstall", "unins", "install", "update", "9yyv generate", "oden", "hub", "launcher", "silent")
GENERIC_PORT_KEYWORDS = ("larp", "vodka", "whiskey", "darner", "victory", "mandy", "vesper", "gimzzy", "scarlett", "stella", "absolut")


def _generic_port_candidate(folder: Path) -> Path | None:
    """Best-effort discovery for runners not in PORT_EXES: an exe beside
    runner evidence (shader-replace/streamline/dlss/D3D12/bindings.ini,
    or raw game .rpf data). Setup/uninstall/hub/launcher executables are
    never candidates; the known list always wins before this runs."""
    if not folder.is_dir():
        return None
    markers = {"shader-replace": 3, "streamline": 2, "dlss": 2, "d3d12": 2, "bindings.ini": 3, "options.ini": 1, "sdl3.dll": 2}
    score = sum(weight for name, weight in markers.items() if find_child(folder, name) is not None)
    try:
        entries = list(folder.iterdir())
    except OSError:
        return None
    if any(entry.is_file() and entry.suffix.lower() == ".rpf" for entry in entries):
        score += 3
    if score < 4:
        return None
    candidates: list[tuple[Path, int]] = []
    for entry in entries:
        if not entry.is_file() or entry.suffix.lower() != ".exe":
            continue
        if any(word in entry.name.lower() for word in GENERIC_PORT_BLOCKED):
            continue
        try:
            candidates.append((entry, entry.stat().st_size))
        except OSError:
            continue
    if not candidates:
        return None
    big = [item for item in candidates if item[1] >= 5 * 1024 * 1024]
    pool = big or candidates

    def rank(item: tuple[Path, int]) -> tuple[int, int]:
        hits = sum(1 for word in GENERIC_PORT_KEYWORDS if word in item[0].name.lower())
        return (hits, item[1])

    pool.sort(key=rank, reverse=True)
    return pool[0][0]


def is_supported_exe(exe_path: Path) -> bool:
    if exe_path.name.lower() in PORT_EXES:
        return True
    candidate = _generic_port_candidate(exe_path.parent)
    return candidate is not None and candidate.resolve() == exe_path.resolve()


def detect_port(selected: str | Path) -> dict:
    selected = Path(selected).expanduser()

    if selected.is_file() and selected.name.lower() in PORT_EXES:
        return port_result(selected)
    if not selected.is_dir():
        raise ValueError(f"ما لقينا المجلد:\n{selected}")

    bin_dir = find_child(selected, "bin")

    # Larp: bin\larp.exe
    if bin_dir is not None and bin_dir.is_dir():
        exe = find_child(bin_dir, "larp.exe")
        if exe is not None and exe.is_file():
            return port_result(exe)

    # Larp or Vodka directly inside the selected folder.
    for exe_name in PORT_EXES:
        exe = find_child(selected, exe_name)
        if exe is not None and exe.is_file():
            return port_result(exe)

    # Vodka fallback: bin\vodka.exe
    if bin_dir is not None and bin_dir.is_dir():
        exe = find_child(bin_dir, "vodka.exe")
        if exe is not None and exe.is_file():
            return port_result(exe)

    # Generic fallback for newer/unknown runners: root first, then bin\.
    generic = _generic_port_candidate(selected)
    if generic is not None:
        return port_result(generic)
    if bin_dir is not None and bin_dir.is_dir():
        generic_bin = _generic_port_candidate(bin_dir)
        if generic_bin is not None:
            return port_result(generic_bin)

    raise ValueError(
        "ما لقينا بورت مدعوم في هذا المسار.\n\n"
        "اختر مجلد البورت اللي فيه ملف التشغيل، أو مجلد bin داخله."
    )


def scan_conflicts(install_dir: str | Path) -> list[dict]:
    install_dir = Path(install_dir)
    results = []
    for name in CONFLICT_FOLDERS:
        entry = find_child(install_dir, name) if install_dir.is_dir() else None
        results.append({"name": name, "found": entry is not None, "path": str(entry) if entry else None})
    return results


def validate_payload(payload_dir: str | Path) -> dict:
    payload_dir = Path(payload_dir)
    missing = [
        item
        for item in REQUIRED_PAYLOAD_ITEMS
        if not (payload_dir / item).exists()
        and not (item == "dxgi.dll" and (payload_dir / "OptiScaler.dll").exists())
    ]
    return {"path": str(payload_dir), "ready": not missing, "missing": missing}


def file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _ini_values(ini_path: Path) -> dict:
    values: dict[tuple[str, str], str] = {}
    current = ""
    text = ini_path.read_text(encoding="utf-8", errors="surrogateescape")
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("[") and line.endswith("]"):
            current = line[1:-1].strip().lower()
        elif "=" in line and not line.startswith(";"):
            key, value = line.split("=", 1)
            values[(current, key.strip().lower())] = value.strip()
    return values


def restore_ini_values(ini_path: Path, values: dict) -> None:
    if not values or not ini_path.is_file():
        return
    lines = ini_path.read_text(encoding="utf-8", errors="surrogateescape").splitlines()
    current = ""
    for index, raw in enumerate(lines):
        line = raw.strip()
        if line.startswith("[") and line.endswith("]"):
            current = line[1:-1].strip().lower()
            continue
        if "=" not in line or line.startswith(";"):
            continue
        key = line.split("=", 1)[0].strip()
        wanted = (current, key.lower())
        if wanted in values:
            lines[index] = f"{key} = {values[wanted]}"
    ini_path.write_text("\n".join(lines) + "\n", encoding="utf-8", errors="surrogateescape")


def contains_arabic_text(path: Path) -> bool:
    try:
        data = path.read_bytes()
    except OSError:
        return False
    hits = 0
    for _match in re.finditer(rb"(?:[\xD8\xD9][\x80-\xBF]){2,}", data):
        hits += 1
        if hits >= 8:
            return True
    return False


def has_arabization(install_dir: Path) -> bool:
    if any((install_dir / name).is_file() for name in ARABIZATION_MARKERS):
        return True
    dxgi = install_dir / "dxgi.dll"
    return dxgi.is_file() and contains_arabic_text(dxgi)


def _bytes_contain(path: Path, needles: tuple[bytes, ...]) -> bool:
    try:
        data = path.read_bytes()
    except OSError:
        return False
    return any(needle in data for needle in needles)


ODIN_HID_MARKERS = (
    b"GTA6_ARABIC_HID_PROXY_ODEN_V1",
    b"gta6-arabic.dll",
    b"Arabic\\gta6-arabic.dll",
)


def has_odin_localization(install_dir: Path) -> bool:
    """Oden Hub layout: arabization loads through its hid.dll proxy
    (Arabic\\gta6-arabic.dll + gta6_ar.pak), and its DX12 mod menu loads
    through a small xinput1_4.dll proxy -> oden_modmenu.dll + menyooStuff.
    None of these are Meerab's gtavi_ar_* markers, so without this check
    the installer mistreats Odin as a foreign mod and deletes its files.
    """
    if (install_dir / "Arabic" / "gta6-arabic.dll").is_file():
        return True
    if any((install_dir / name).is_file() for name in ("gta6_ar.pak", "arabic_config.ini", "arabic_loader.txt")):
        return True
    if (install_dir / "oden_modmenu.dll").is_file():
        return True
    menyoo_dir = install_dir / "menyooStuff"
    if (menyoo_dir / ".oden_targets.txt").is_file() or (menyoo_dir / "active_proxy.txt").is_file():
        return True
    hid = install_dir / "hid.dll"
    if hid.is_file() and _bytes_contain(hid, ODIN_HID_MARKERS):
        return True
    return (install_dir / "xinput1_4.dll").is_file() and (install_dir / "oden_modmenu.dll").is_file()


def has_preserved_localization(install_dir: Path) -> bool:
    return has_arabization(install_dir) or has_odin_localization(install_dir)


def has_foreign_root_loader(install_dir: Path, payload_dxgi: Path | None = None) -> bool:
    """Any root dxgi.dll that is not our loader must be preserved, even if
    no known localization/mod-menu marker matches: it may belong to a
    newer or unknown mod menu / arabization / overlay. Our own loader
    (payload hash, or an OptiScaler banner) is the only exception so
    ordinary updates still replace it."""
    dxgi = install_dir / "dxgi.dll"
    if not dxgi.is_file():
        return False
    if payload_dxgi is not None and Path(payload_dxgi).is_file():
        try:
            if file_hash(dxgi) == file_hash(Path(payload_dxgi)):
                return False
        except OSError:
            pass
    return not _bytes_contain(dxgi, (b"OptiScaler",))


def has_generic_mod_signs(install_dir: Path) -> bool:
    """Heuristic signs of an unknown mod menu / trainer / arabization:
    a menyooStuff folder, a chain file, a mods folder with DLLs, an
    active-proxy marker, or a root proxy/mod DLL carrying a mod-menu
    banner. When in doubt we preserve files instead of deleting them."""
    if (install_dir / "menyooStuff").is_dir() or (install_dir / "dxgi_chain.dll").is_file():
        return True
    if (install_dir / "active_proxy.txt").is_file():
        return True
    mods = install_dir / "mods"
    if mods.is_dir():
        try:
            if any(p.is_file() and p.suffix.lower() == ".dll" for p in mods.iterdir()):
                return True
        except OSError:
            pass
    if not install_dir.is_dir():
        return False
    banners = (b"menyoo", b"Menyoo", b"oden", b"Oden", b"ODEN", b"reshade", b"ReShade", b"ultrawide", b"modmenu", b"ModMenu", b"trainer", b"Trainer")
    try:
        entries = list(install_dir.iterdir())
    except OSError:
        return False
    for entry in entries:
        if not entry.is_file():
            continue
        lower = entry.name.lower()
        if any(word in lower for word in ("menyoo", "modmenu", "trainer", "arabic", "oden", "reshade", "ultrawide")) and entry.suffix.lower() in (".dll", ".ini", ".txt", ".json"):
            return True
        if entry.suffix.lower() == ".pak" and re.search(r"(^|[._-])ar([._-]|$)", lower):
            return True
        if lower in ("version.dll", "winmm.dll", "xinput1_4.dll", "dinput8.dll", "dsound.dll", "dbghelp.dll") and _bytes_contain(entry, banners):
            return True
    return False


def has_any_preserved_localization(install_dir: Path, payload_dxgi: Path | None = None) -> bool:
    return (
        has_preserved_localization(install_dir)
        or has_generic_mod_signs(install_dir)
        or has_foreign_root_loader(install_dir, payload_dxgi)
    )


def _adapter_names() -> list[str]:
    names: list[str] = []
    try:
        import winreg

        class_guid = "{4d36e968-e325-11ce-bfc1-08002be10318}"
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, rf"SYSTEM\CurrentControlSet\Control\Class\{class_guid}") as base:
            index = 0
            while True:
                try:
                    subkey_name = winreg.EnumKey(base, index)
                except OSError:
                    break
                index += 1
                try:
                    with winreg.OpenKey(base, subkey_name) as subkey:
                        for value_name in ("DriverDesc", "AdapterString"):
                            try:
                                value, _ = winreg.QueryValueEx(subkey, value_name)
                                if value:
                                    names.append(str(value))
                            except OSError:
                                pass
                except OSError:
                    pass
    except Exception:
        pass
    return names


def detect_gpu_name() -> str:
    names = _adapter_names()
    for name in names:
        lower = name.lower()
        if any(k in lower for k in ("nvidia", "geforce", "radeon", "amd", "intel")):
            return name
    return names[0] if names else ""


def detect_gpu_vendor() -> str:
    """Detect the discrete GPU vendor from the Windows display adapter registry."""
    text = " ".join(_adapter_names()).lower()
    if "nvidia" in text or "geforce" in text:
        return "nvidia"
    if "amd" in text or "radeon" in text:
        return "amd"
    if "intel" in text:
        return "intel"
    return "unknown"


def apply_gpu_profile(ini_path: Path, exe_path: Path, log) -> str:
    vendor = detect_gpu_vendor()
    values: dict[tuple[str, str], str] = {}

    if vendor == "nvidia":
        values[("upscalers", "dx12upscaler")] = "dlss"
        values[("dlssg", "interpolationcount")] = "5"
    elif vendor == "amd":
        values[("upscalers", "dx12upscaler")] = "ffx"
        values[("dlssg", "interpolationcount")] = "1"
        values[("xefg", "interpolationcount")] = "1"
    elif vendor == "intel":
        values[("upscalers", "dx12upscaler")] = "xess"
        values[("dlssg", "interpolationcount")] = "1"
        values[("xefg", "interpolationcount")] = "1"

    # The Larp GPU layer is fragile at high multipliers on every vendor: cap it at 2X there.
    # The Whiskey host runs through the same GPU layer, so cap it there too.
    if exe_path.name.lower() in ENGINE_EXES:
        values[("dlssg", "interpolationcount")] = "1"
        values[("xefg", "interpolationcount")] = "1"

    if vendor in ("nvidia", "amd", "intel"):
        values[("framegen", "enabled")] = "true"

    # AMD through the Larp GPU layer crashes with XeFG (0x887A0005): use the
    # native FSR FG route at 2X there instead, enabled automatically.
    if exe_path.name.lower() in ENGINE_EXES and vendor == "amd":
        values[("framegen", "enabled")] = "true"
        values[("framegen", "fgoutput")] = "FSRFG"
        values[("framegen", "fgnvngxreplacement")] = "None"

    if values:
        restore_ini_values(ini_path, values)

    labels = {"nvidia": "NVIDIA", "amd": "AMD", "intel": "Intel", "unknown": "غير معروف"}
    log(f"تم تطبيق ملف إعدادات كرت الشاشة: {labels.get(vendor, 'غير معروف')}.")
    return vendor


def backup_once(path: Path, log) -> None:
    if not path.is_file():
        return
    backup = path.with_name(path.name + ".bak")
    if backup.exists():
        log(f"النسخة الاحتياطية موجودة من قبل: {backup.name}")
        return
    shutil.copy2(path, backup)
    log(f"تم إنشاء نسخة احتياطية: {backup.name}")


def diagnose_port(payload_dir: str | Path, exe_path: str | Path) -> dict:
    """Inspect the files beside the port exe and report likely causes of failure."""
    payload_dir = Path(payload_dir)
    exe_path = Path(exe_path)
    install_dir = exe_path.parent
    issues: list[dict] = []

    def add(severity: str, title: str, detail: str) -> None:
        issues.append({"severity": severity, "title": title, "detail": detail})

    arabic = has_any_preserved_localization(install_dir, payload_dir / "dxgi.dll")
    if has_odin_localization(install_dir):
        add("info", "تعريب Odin موجود", "راح نحافظ على ملفاته (hid.dll ومجلد Arabic وقائمة المود) أثناء التثبيت؛ الفريم جينرشن يُركّب بجانبها بدون حذف.")
    elif arabic:
        add("info", "مود/تعريب خارجي مكتشف", "لقينا لودر أو مود منيو/تعريب غير معروفين بالاسم؛ راح نحافظ على ملفاته ولا نستبدل لودره بالجذر تلقائيًا.")

    if (install_dir / "hid.dll").is_file():
        add("info", "ملف تحميل التعريب موجود: hid.dll", "راح نعمل له نسخة احتياطية ونحافظ عليه أثناء التثبيت.")

    vendor = detect_gpu_vendor()
    profile_details = {
        "nvidia": "راح يُستخدم محدّث الصورة DLSS مع الفريم جينرشن بأعلى مضاعف يدعمه هذا البورت.",
        "amd": "راح يُستخدم محدّث الصورة FSR مع حد فريم جينرشن آمن (2X) للاستقرار.",
        "intel": "راح يُستخدم محدّث الصورة XeSS مع حد فريم جينرشن آمن (2X) للاستقرار.",
        "unknown": "تعذر اكتشاف كرت الشاشة؛ راح تُستخدم الإعدادات الافتراضية المدمجة.",
    }
    profile_labels = {"nvidia": "NVIDIA", "amd": "AMD", "intel": "Intel", "unknown": "غير معروف"}
    add("info", f"ملف إعدادات كرت الشاشة: {profile_labels[vendor]}", profile_details[vendor])

    status = validate_payload(payload_dir)
    if not status["ready"]:
        add("error", "ملفات التطبيق ناقصة", "الناقص: " + ", ".join(status["missing"]))

    for item in scan_conflicts(install_dir):
        if item["found"]:
            entry = Path(item["path"])
            if entry.is_dir() and any(p.is_file() for p in entry.rglob("*.dll")):
                add("info", f"مجلد تشغيل موجود: {item['name']}", "يحتوي مكتبات تشغيل للبورت؛ راح نحافظ عليه ولا نحذفه.")
            else:
                add("error", f"مجلد متضارب: {item['name']}", "لازم ينجلي قبل ما يشتغل البورت بشكل صحيح — التثبيت بيشيله.")

    if (install_dir / "menyooStuff").is_dir() or (install_dir / "dxgi_chain.dll").is_file():
        if arabic:
            add("info", "المود منيو موجود جنب التعريب", "راح نحتفظ فيه؛ ملفات تطبيقنا تدخل في مجلد السلسلة عشان يشتغل التعريب والمود منيو والفريم جينرشن مع بعض.")
        else:
            add("warn", "مود منيو قديم موجود", "التثبيت راح يزيله؛ التعريب فقط هو اللي يبقى محفوظ.")

    chain_dir = install_dir / "OptiScalerChain"
    chain_dxgi = chain_dir / "dxgi.dll"
    root_dxgi = install_dir / "dxgi.dll"
    payload_dxgi = payload_dir / "dxgi.dll"
    if (
        chain_dxgi.is_file()
        and root_dxgi.is_file()
        and payload_dxgi.is_file()
        and file_hash(chain_dxgi) == file_hash(root_dxgi)
        and file_hash(chain_dxgi) != file_hash(payload_dxgi)
    ):
        add(
            "error",
            "لودر مكرر داخل مجلد السلسلة",
            "ملف السلسلة نسخة من لودر المود منيو في الجذر، فالمود منيو يتحمّل مرتين وقائمتنا ما تفتح أبدًا. التثبيت راح يستبدل نسخة السلسلة بلودرنا.",
        )
    if (chain_dir / "dxgi.dll").is_file() and not (chain_dir / "streamline").is_dir():
        add("warn", "مجلد streamline ناقص في السلسلة", "بدونه ما راح يشتغل إخراج الفريم جينرشن. التثبيت راح ينسخه من مجلد التطبيق الرئيسي.")
    if (chain_dir / "dxgi.dll").is_file() and not (chain_dir / "custom").is_dir():
        add("warn", "مجلد custom الخاص بالفريم جينرشن ناقص في السلسلة", "خيار تحويل الفريم جينرشن ما راح يظهر في القائمة. التثبيت راح ينسخه من مجلد التطبيق الرئيسي.")

    if install_dir.is_dir():
        for entry in sorted(install_dir.iterdir(), key=lambda p: p.name.lower()):
            if not entry.is_file():
                continue
            lower = entry.name.lower()
            if lower in CONFLICT_DLLS:
                if arabic:
                    add("warn", f"ملف لودر محفوظ: {entry.name}", "ممكن يكون تابع للتعريب أو لمود ثاني. ما راح ينحذف تلقائيًا.")
                else:
                    add("error", f"ملف لودر متضارب: {entry.name}", "لودر ثاني جالس جنب ملف التشغيل وممكن يمنع التحميل — التثبيت بيشيله.")
            elif lower.startswith(LOOSE_SDK_PREFIXES):
                add("warn", f"ملف منفصل جنب ملف التشغيل: {entry.name}", "النسخة الصحيحة داخل مجلد التطبيق الرئيسي؛ النسخة المنفصلة ممكن تسبب تعارض نسخ.")

    payload_dxgi = payload_dir / "dxgi.dll"
    local_dxgi = install_dir / "dxgi.dll"
    if not local_dxgi.is_file():
        add("error", "ملف ناقص: dxgi.dll", "التثبيت راح ينسخه جنب ملف التشغيل.")
    elif payload_dxgi.is_file() and file_hash(local_dxgi) != file_hash(payload_dxgi):
        if arabic:
            add("warn", "ملف dxgi.dll الحالي راح يبقى", "لقينا تعريب جنب ملف التشغيل. التثبيت ما راح يستبدل هالملف.")
        else:
            add("warn", "نسخة dxgi.dll مختلفة موجودة", "فيه نسخة مختلفة جنب ملف التشغيل. التثبيت راح يستبدلها بنسخة التطبيق.")

    payload_ini = payload_dir / "OptiScaler.ini"
    local_ini = install_dir / "OptiScaler.ini"

    if exe_path.name.lower() in ENGINE_EXES and local_ini.is_file():
        try:
            current_mult = int(float(_ini_values(local_ini).get(("dlssg", "interpolationcount"), "3") or 3))
        except ValueError:
            current_mult = 3
        if current_mult > 1:
            add("warn", "مضاعف فريم جينرشن عالٍ على هذا البورت", "أعلى من 2X ممكن يسبب كراش على بعض الكروت بهذا البورت. التثبيت راح يحدّه إلى 2X.")
        if vendor == "amd":
            add("warn", "راح يُستخدم FSR للفريم جينرشن مع كرت AMD على هذا البورت", "مسار XeFG يسبب كراش على AMD بهذا البورت (device removed). التثبيت بيفعّل FSR الأصلي عند 2X.")

    if not local_ini.is_file():
        add("error", "ملف إعدادات ناقص: OptiScaler.ini", "التثبيت راح ينسخه جنب ملف التشغيل.")
    elif payload_ini.is_file() and file_hash(local_ini) != file_hash(payload_ini):
        add("warn", "الإعدادات الحالية تختلف عن المدمجة", "التثبيت راح يستبدلها بالإعدادات المدمجة في التطبيق (مع الحفاظ على خط التعريب).")

    if not (install_dir / "OptiScaler").is_dir() and not (install_dir / FG_FOLDER).is_dir():
        add("error", "مجلد التطبيق الرئيسي ناقص: OptiScaler", "التثبيت راح ينسخه جنب ملف التشغيل.")

    local_core = install_dir / "D3D12" / "D3D12Core.dll"
    if not local_core.is_file():
        add("warn", "ملف تشغيل ناقص: D3D12\\D3D12Core.dll", "التثبيت راح ينسخه من ملفات التشغيل المدمجة إذا كان ناقصًا.")
    else:
        bundled_core = resolve_runtime_dir() / "D3D12" / "D3D12Core.dll"
        if bundled_core.is_file() and file_hash(local_core) != file_hash(bundled_core):
            add(
                "warn",
                "نسخة D3D12Core.dll مختلفة عن المدمجة",
                "اختلاف نسخة Agility SDK ممكن يسبب خطأ 0x887E0003 (SDK version configuration invalid) عند فتح البورت. "
                "حدّثها من قسم Runtimes في لانشر البورت، أو احذف مجلد D3D12 ثم أعد التثبيت من هنا حتى تُنسخ النسخة المدمجة. "
                "التطبيق ما راح يستبدلها تلقائيًا حتى ما يخرب نسخة مثبتة أصلًا.",
            )
    if exe_path.name.lower() == "vodka.exe" and not (install_dir / "SDL3.dll").is_file():
        add("warn", "ملف تشغيل ناقص: SDL3.dll", "التثبيت راح ينسخه من ملفات التشغيل المدمجة إذا كان ناقصًا.")

    log_file = install_dir / "OptiScaler.log"
    if log_file.is_file():
        try:
            lines = log_file.read_text(encoding="utf-8", errors="ignore").splitlines()
        except OSError:
            lines = []
        error_lines = [ln.strip() for ln in lines if any(k in ln.lower() for k in ("error", "failed", "exception"))]
        if error_lines:
            add("warn", "السجل يحتوي على أخطاء", error_lines[-1][:160])

    return {"install_dir": str(install_dir), "issues": issues}


def _sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def download_file(url: str, destination: Path, expected_sha256: str, log, label: str) -> Path:
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.is_file() and _sha256_of(destination) == expected_sha256:
        log(f"{label} already downloaded.")
        return destination

    log(f"Downloading {label}…")
    request = urllib.request.Request(url, headers={"User-Agent": "9yyvGenerate"})
    downloaded = 0
    last_percent = -1
    with urllib.request.urlopen(request, timeout=120) as response, destination.open("wb") as out:
        total = int(response.headers.get("Content-Length") or 0)
        while True:
            chunk = response.read(1024 * 1024)
            if not chunk:
                break
            out.write(chunk)
            downloaded += len(chunk)
            if total:
                percent = int(downloaded * 100 / total)
                if percent >= last_percent + 10:
                    last_percent = percent
                    log(f"Downloading {label}: {percent}%")
    actual = _sha256_of(destination)
    if actual != expected_sha256:
        destination.unlink(missing_ok=True)
        raise ValueError(f"{label} checksum mismatch (expected {expected_sha256[:12]}…, got {actual[:12]}…).")
    log(f"{label} downloaded and verified.")
    return destination


def dlss5_cache_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(script_dir())
    return Path(base) / "9yyvGenerate" / "dlss5"


def prepare_dlss5_payload(log, dlssnr_path: str | None = None):
    cache = dlss5_cache_dir()
    f5_zip = download_file(
        DLSS5_F5_URL, cache / "v0.1.42-Optiscaler-F5.zip", DLSS5_F5_SHA256, log, "DLSS5 package"
    )

    extract_dir = cache / "f5-v0.1.42"
    if not (extract_dir / "OptiScaler.dll").is_file():
        log("Extracting DLSS5 package…")
        extract_dir.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(f5_zip) as archive:
            for member in archive.infolist():
                target = (extract_dir / member.filename).resolve()
                if extract_dir.resolve() not in target.parents and target != extract_dir.resolve():
                    continue
                archive.extract(member, extract_dir)

    model_path: Path | None = None
    if dlssnr_path and Path(dlssnr_path).is_file():
        model_path = Path(dlssnr_path)
        log("Using your DLSS5 runtime file.")
    elif re.search(r"rtx\s*50\d\d", detect_gpu_name().lower()):
        model_path = download_file(
            DLSSNR_RUNTIME_URL, cache / "nvngx_dlssnr.dll", DLSSNR_RUNTIME_SHA256, log, "DLSS5 runtime"
        )
    else:
        log("DLSS5 runtime model was not downloaded for this GPU generation.")
        log("Place nvngx_dlssnr.dll beside the game executable to enable Neural Rendering.")

    return extract_dir, model_path


def patch_dxgi_branding(dll_path: Path, log) -> int:
    data = bytearray(dll_path.read_bytes())
    patches = [
        (b"OptiScaler - %s for menu", b"9yyv - %s for menu"),
        (b"https://github.com/optiscaler/OptiScaler/wiki", b"https://github.com/rzvo/9yyv"),
        (b"https://github.com/optiscaler/OptiScaler/releases", b"https://github.com/rzvo/9yyv"),
        (b"OptiScaler Update available", b"9yyv update available"),
        (b"OptiScaler is up to date", b"9yyv is up to date"),
        (b"New OptiScaler release available:", b"New 9yyv release available:"),
        (b"Unloading OptiScaler", b"Unloading 9yyv"),
        (b"OptiScaler is freely downloadable from", b"9yyv is freely downloadable from"),
    ]
    count = 0
    for old, new in patches:
        index = bytes(data).find(old)
        if index >= 0 and len(new) <= len(old):
            data[index:index + len(old)] = new.ljust(len(old), b"\x00")
            count += 1

    match = re.search(rb"OptiScaler v[0-9][^\x00]{0,60}", bytes(data))
    if match:
        replacement = b"Discord: 9yyv | Instagram: zlsm"
        if len(replacement) <= len(match.group(0)):
            data[match.start():match.end()] = replacement.ljust(len(match.group(0)), b"\x00")
            count += 1

    if count:
        dll_path.write_bytes(bytes(data))
        log(f"Branding applied ({count} places).")
    return count


def ensure_chain_streamline(install_dir: Path, log, payload_dxgi: str | Path | None = None) -> bool:
    chain_dir = install_dir / "OptiScalerChain"
    if not chain_dir.is_dir():
        if has_odin_localization(install_dir):
            log("تم اكتشاف Odin بدون مجلد سلسلة OptiScalerChain: ملفاته محفوظة كما هي، والفريم جينرشن يعتمد على dxgi.dll بالجذر في وضع xinput الخاص بـ Odin.")
        return False

    source_root = install_dir / "OptiScaler"
    copied = False

    # The chained dxgi.dll must always be OUR payload loader, never a copy of
    # the root dxgi.dll: in a chained layout the root loader belongs to the
    # mod menu (Meerab Menyoo), so copying root -> chain would load the mod
    # menu twice (double menu layers) and our menu (Insert) would never load.
    if payload_dxgi is not None:
        desired_dxgi = Path(payload_dxgi)
    else:
        desired_dxgi = resolve_payload_dir() / "dxgi.dll"
        if not desired_dxgi.is_file():
            alt = resolve_payload_dir() / "OptiScaler.dll"
            desired_dxgi = alt if alt.is_file() else desired_dxgi

    chain_dxgi = chain_dir / "dxgi.dll"
    if desired_dxgi.is_file() and desired_dxgi.resolve() != chain_dxgi.resolve():
        if not chain_dxgi.is_file() or file_hash(chain_dxgi) != file_hash(desired_dxgi):
            shutil.copy2(desired_dxgi, chain_dxgi)
            log("تم تحديث ملف السلسلة إلى نسخة التطبيق (ملف الجذر باقي مثل ما هو).")
            copied = True
    for folder_name in ("streamline", "custom", "plugins", "D3D12_OptiScaler"):
        source = source_root / folder_name
        destination = chain_dir / folder_name
        if source.is_dir() and not destination.is_dir():
            shutil.copytree(source, destination)
            log(f"تم نسخ مجلد {folder_name} إلى مجلد السلسلة.")
            copied = True

    if source_root.is_dir():
        for source in sorted(source_root.glob("*.dll")):
            destination = chain_dir / source.name
            if not destination.is_file():
                shutil.copy2(source, destination)
                log(f"تم نسخ {source.name} إلى مجلد السلسلة.")
                copied = True

    return copied


def install_whiskey_payload(payload_dir: str | Path, engine_exe: str | Path, log, runtimes_dir: str | Path | None = None, fg_choice: str | None = None, fg_generator: str | None = None, upscaler_choice: str | None = None, settings_only: bool = False) -> dict:
    """Inject the 9yyv payload beside the engine exe (9yyv.exe).

    Deliberately separate from install_optiscaler: the engine folder owns its
    dlss/fsr/xess/streamline runtime folders (installed by the engine's own
    get-runtimes.ps1), so this only adds dxgi.dll + OptiScaler.ini +
    9yyv-fg/ beside the engine, copies runtime files only when missing,
    and never deletes or replaces any engine runtime folder. The ini keeps
    its technical OptiScaler.ini name (the loader ignores others) and
    selects the folder through OptiDllPath.
    """
    payload_dir = Path(payload_dir)
    engine_exe = Path(engine_exe)
    engine_dir = engine_exe.parent

    status = validate_payload(payload_dir)
    if not status["ready"]:
        raise FileNotFoundError(
            f"ملفات التطبيق ناقصة:\n{payload_dir}\n\nالناقص: {', '.join(status['missing'])}"
        )
    if engine_exe.name.lower() not in ENGINE_EXES or not engine_exe.is_file():
        raise ValueError(f"ما لقينا محرك 9yyv:\n{engine_exe}")

    new_dir = engine_dir / FG_FOLDER
    prev_dir = engine_dir / FG_PREV_FOLDER
    prev2_dir = engine_dir / FG_PREV2_FOLDER
    legacy_dir = engine_dir / FG_LEGACY_FOLDER
    settings_only_effective = bool(
        settings_only
        and (engine_dir / "dxgi.dll").is_file()
        and (new_dir.is_dir() or prev_dir.is_dir() or prev2_dir.is_dir() or legacy_dir.is_dir())
    )
    if not settings_only_effective:
        backup_once(engine_dir / "dxgi.dll", log)
        backup_once(engine_dir / FG_INI, log)

    copied: list[str] = []

    if settings_only_effective:
        log("تحديث إعدادات الحقن فقط (بدون إعادة نسخ الملفات).")
        # One-time migration: a legacy OptiScaler folder, or a previous
        # payload folder (stella-fg / 9yyv-fg), becomes the 9yyv-fg
        # folder in place (ini backed up once first); the OptiDllPath
        # mapping below then points the loader at it.
        if not new_dir.is_dir() and (legacy_dir.is_dir() or prev_dir.is_dir() or prev2_dir.is_dir()):
            backup_once(engine_dir / FG_INI, log)
            source_dir = legacy_dir if legacy_dir.is_dir() else (prev_dir if prev_dir.is_dir() else prev2_dir)
            try:
                source_dir.rename(new_dir)
                log(f"تم ترحيل مجلد الحمولة السابق إلى {FG_FOLDER}.")
            except OSError as exc:
                # The running engine can hold the old folder open (this
                # path runs from Restart Game): keep pointing at it for
                # this session; a later Play migrates it when free.
                log(f"تنبيه: تعذر ترحيل مجلد الحمولة الآن ({exc})؛ سيستمر على المجلد السابق.")
    else:
        dxgi_src = payload_dir / "dxgi.dll"
        if not dxgi_src.exists() and (payload_dir / "OptiScaler.dll").is_file():
            dxgi_src = payload_dir / "OptiScaler.dll"
        shutil.copy2(dxgi_src, engine_dir / "dxgi.dll")
        copied.append("dxgi.dll")
        log("تم نسخ: dxgi.dll")
        patch_dxgi_branding(engine_dir / "dxgi.dll", log)

        for old_dir, backup_name in ((legacy_dir, FG_LEGACY_FOLDER), (prev_dir, FG_PREV_FOLDER), (prev2_dir, FG_PREV2_FOLDER), (new_dir, FG_FOLDER)):
            if old_dir.is_dir():
                backup_dir = engine_dir / f"{backup_name}.bak"
                if backup_dir.exists():
                    shutil.rmtree(old_dir)
                    log(f"تم حذف مجلد الحمولة السابق {old_dir.name} (النسخة الاحتياطية موجودة من قبل).")
                else:
                    old_dir.rename(backup_dir)
                    log(f"تم نقل مجلد الحمولة السابق إلى {backup_name}.bak.")
        shutil.copytree(payload_dir / FG_FOLDER, new_dir)
        copied.append(FG_FOLDER)
        log(f"تم نسخ: {FG_FOLDER}")

    try:
        shutil.copy2(payload_dir / FG_INI, engine_dir / FG_INI)
        copied.append(FG_INI)
        log(f"تم نسخ: {FG_INI}")

        vendor = apply_gpu_profile(engine_dir / FG_INI, engine_exe, log)

        # The launcher's frame-generation choices ARE the 9yyv choices: mirror
        # them onto the injected payload so there is a single FG path. The
        # in-game OptiScaler overlay stays closed (no shortcut key): FG is
        # adjusted from the launcher here, or from the port's own F10 menu.
        # FTInput=1 (present-interval frametimes) plus HUDFix keep generated
        # frames steadier across map opens and focus changes.
        # Which payload folder the loader should use: the new one when
        # present, otherwise whichever legacy folder is still there
        # (migration deferred while the running engine holds it).
        if new_dir.is_dir():
            effective_folder = FG_FOLDER
        elif prev_dir.is_dir():
            effective_folder = FG_PREV_FOLDER
        elif prev2_dir.is_dir():
            effective_folder = FG_PREV2_FOLDER
        elif legacy_dir.is_dir():
            effective_folder = FG_LEGACY_FOLDER
        else:
            effective_folder = FG_FOLDER
        mapping: dict[tuple[str, str], str] = {
            # The loader finds the payload folder through OptiDllPath
            # (proven experimentally); the ini filename stays technical.
            ("libraries", "optidllpath"): ".\\" + effective_folder,
            ("menu", "shortcutkey"): "-1",
            # No startup splash box (bottom-left, cannot be dismissed);
            # its default is auto=false and nothing else sets it.
            ("menu", "disablesplash"): "true",
            ("framegen", "ftinput"): "1",
            ("optifg", "hudfix"): "true",
            # OptiScaler FPS overlay starts hidden (F9 stays the in-game
            # counter); when toggled with Page Up it shows the output FPS
            # large with the base (real) FPS beside it.
            ("menu", "showfps"): "false",
            ("menu", "fpsoverlayshowbasefps"): "true",
        }
        if upscaler_choice in ("dlss", "fsr", "xess"):
            mapping[("upscalers", "dx12upscaler")] = {"dlss": "dlss", "fsr": "ffx", "xess": "xess"}[upscaler_choice]
        if fg_choice in ("off", "default"):
            mapping[("framegen", "enabled")] = "false"
        elif fg_choice in ("2x", "3x", "4x", "5x", "6x"):
            count = {"2x": "1", "3x": "2", "4x": "3", "5x": "4", "6x": "5"}[fg_choice]
            mapping[("framegen", "enabled")] = "true"
            mapping[("dlssg", "interpolationcount")] = count
            mapping[("xefg", "interpolationcount")] = count
            if fg_generator == "fsr" or vendor == "amd":
                mapping[("framegen", "fgoutput")] = "FSRFG"
                mapping[("framegen", "fgnvngxreplacement")] = "None"
            elif fg_generator == "xess":
                mapping[("framegen", "fgoutput")] = "XeFG"
                mapping[("framegen", "fgnvngxreplacement")] = "None"
            else:
                mapping[("framegen", "fgoutput")] = "DLSSG"
                mapping[("framegen", "fgnvngxreplacement")] = "dlssg-to-xefg-6"
        if mapping:
            restore_ini_values(engine_dir / FG_INI, mapping)
            log("تم تطبيق اختيارات توليد الإطارات من اللانشر على حقن 9yyv.")
    except OSError as exc:
        # A previous game session may still hold the ini locked; never fail
        # the whole injection (and launch) over a settings refresh.
        log(f"تنبيه: تعذر تحديث {FG_INI} (الملف مقفول من جلسة سابقة؟): {exc}")

    runtimes_path = Path(runtimes_dir) if runtimes_dir else resolve_runtime_dir()
    installed_runtimes: list[str] = []
    for relative in (
        Path("D3D12") / "D3D12Core.dll",
        Path("D3D12") / "LICENSE.txt",
        Path("SDL3.dll"),
        Path("sdl3-license.txt"),
    ):
        source = runtimes_path / relative
        destination = engine_dir / relative
        if source.is_file() and not destination.is_file():
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination)
            log(f"تم تثبيت ملف التشغيل الناقص: {relative.as_posix()}")
            installed_runtimes.append(relative.as_posix())

    (engine_dir / ".9yyv-injected").write_text("9yyv (OptiScaler 1.3.0)\n", encoding="utf-8")
    log("تم حقن فريم جين 9yyv داخل محرك 9yyv بنجاح.")
    return {
        "port_label": "9yyv",
        "install_dir": str(engine_dir),
        "copied": copied,
        "installed_runtimes": installed_runtimes,
    }


def install_optiscaler(payload_dir: str | Path, exe_path: str | Path, log, runtimes_dir: str | Path | None = None, edition: str = "standard", dlssnr_model_path: str | Path | None = None, fresh_arabic: bool = False) -> dict:
    payload_dir = Path(payload_dir)
    exe_path = Path(exe_path)
    install_dir = exe_path.parent

    status = validate_payload(payload_dir)
    if not status["ready"]:
        raise FileNotFoundError(
            f"ملفات التطبيق ناقصة:\n{payload_dir}\n\nالناقص: {', '.join(status['missing'])}\n\n"
            "الحل: أعد تحميل حزمة 9yyv كاملة وفك ضغطها في مجلد مستقل، وشغّل التطبيق من هناك — "
            "لا تنسخ ملف التطبيق وحده داخل مجلد البورت، ولا تشغّله من داخل مجلد اللعبة."
        )
    if not exe_path.is_file() or not is_supported_exe(exe_path):
        raise ValueError(f"ما لقينا ملف تشغيل البورت:\n{exe_path}")
    if payload_dir.resolve() == install_dir.resolve():
        raise ValueError("مجلد ملفات التطبيق ومجلد التثبيت نفس المجلد — هذا غير مسموح.")

    odin = has_odin_localization(install_dir)
    generic_preserve = has_generic_mod_signs(install_dir) or has_foreign_root_loader(install_dir, payload_dir / "dxgi.dll")
    arabic = odin or generic_preserve or (has_arabization(install_dir) and not fresh_arabic)

    # Safety copies (.bak) before anything is replaced or removed.
    backup_once(install_dir / "hid.dll", log)
    if not arabic:
        backup_once(install_dir / "dxgi.dll", log)
    backup_once(install_dir / "OptiScaler.ini", log)

    preserved_font: dict[tuple[str, str], str] = {}
    existing_ini = install_dir / "OptiScaler.ini"
    if existing_ini.is_file():
        old_values = _ini_values(existing_ini)
        for key in PRESERVED_FONT_KEYS:
            value = old_values.get(key)
            if value and value.lower() != "auto":
                preserved_font[key] = value

    removed = []

    # Mod menu files: keep them when an existing localization is preserved,
    # so arabization + mod menu + frame generation can run together through
    # the chain. Remove them only for a fresh localization reinstall (the
    # Meerab installer step recreates them) or when no localization is kept.
    if arabic:
        if (install_dir / "menyooStuff").is_dir() or (install_dir / "dxgi_chain.dll").is_file():
            log("تم الحفاظ على ملفات المود منيو (التعريب موجود).")
    else:
        menyoo_dir = install_dir / "menyooStuff"
        if menyoo_dir.is_dir():
            shutil.rmtree(menyoo_dir)
            log("تم حذف مجلد المود منيو القديم: menyooStuff")
            removed.append("menyooStuff/")
        chain_dll = install_dir / "dxgi_chain.dll"
        if chain_dll.is_file():
            chain_dll.unlink()
            log("تم حذف ملف سلسلة المود منيو القديم: dxgi_chain.dll")
            removed.append("dxgi_chain.dll")

    # Fresh localization reinstall: clear the old active arabization files
    # (backups were already made above) so the new install starts clean.
    if fresh_arabic:
        for name in ("hid.dll", "gtavi_ar_dict.bin", "gtavi_ar_font.cfx"):
            if name == "hid.dll" and odin:
                log("تم الحفاظ على hid.dll الخاص بـ Odin أثناء إعادة تثبيت التعريب.")
                continue
            old_file = install_dir / name
            if old_file.is_file():
                old_file.unlink()
                log(f"تم حذف ملف التعريب القديم: {name}")
                removed.append(name)

    for item in scan_conflicts(install_dir):
        if not item["found"]:
            log(f"{item['name']}: غير موجود")
            continue
        entry = Path(item["path"])
        if entry.is_dir() and any(p.is_file() for p in entry.rglob("*.dll")):
            log(f"تم الحفاظ على مجلد التشغيل: {entry.name}")
            continue
        if entry.is_dir():
            shutil.rmtree(entry)
            log(f"تم حذف المجلد: {entry.name}")
        else:
            entry.unlink()
            log(f"تم حذف الملف: {entry.name}")
        removed.append(item["name"])

    removed_files: list[str] = []
    if install_dir.is_dir():
        for entry in sorted(install_dir.iterdir(), key=lambda p: p.name.lower()):
            if not entry.is_file():
                continue
            lower = entry.name.lower()
            if lower in CONFLICT_DLLS or lower.startswith(LOOSE_SDK_PREFIXES):
                if arabic:
                    log(f"تم الحفاظ على الملف (التعريب موجود): {entry.name}")
                    continue
                entry.unlink()
                log(f"تم حذف الملف المتضارب: {entry.name}")
                removed_files.append(entry.name)

    old_log = install_dir / "OptiScaler.log"
    if old_log.is_file():
        old_log.unlink()
        log("تم حذف السجل القديم: OptiScaler.log")
        removed_files.append("OptiScaler.log")

    # Clean migration: move the previous OptiScaler folder aside so stale
    # files from older versions cannot conflict with the fresh copy.
    # Locked DLLs (game/overlay still holding a file, or a read-only
    # attribute) must never abort the whole install with a raw WinError:
    # retry after clearing read-only, and if a file stays locked park the
    # old folder under a timestamped name and continue with a warning.
    old_opti_dir = install_dir / "OptiScaler"
    if old_opti_dir.is_dir():
        backup_dir = install_dir / "OptiScaler.bak"

        def _retry_remove(func, path, _exc):
            try:
                os.chmod(path, 0o666)
            except OSError:
                pass
            func(path)

        try:
            if backup_dir.exists():
                shutil.rmtree(old_opti_dir, onexc=_retry_remove)
                log("تم حذف مجلد التطبيق السابق (النسخة الاحتياطية موجودة من قبل).")
            else:
                old_opti_dir.rename(backup_dir)
                log("تم نقل مجلد التطبيق السابق إلى OptiScaler.bak.")
        except PermissionError as exc:
            locked_name = getattr(exc, "filename", None) or str(old_opti_dir)
            parked = install_dir / f"OptiScaler.locked-{int(time.time())}"
            try:
                old_opti_dir.rename(parked)
                log(f"تنبيه: ملف مقفول ({Path(locked_name).name}) — نُقل المجلد القديم إلى {parked.name} وسيتم التثبيت بشكل نظيف. احذف المجلد المُركّن بعد إغلاق اللعبة نهائيًا.")
            except PermissionError:
                raise RuntimeError(
                    f"ملف مقفول أثناء تحديث مجلد التطبيق: {locked_name}\n"
                    "سكّر اللعبة واللانشر وبرامج التراكب تمامًا (تحقق من مدير المهام أن العملية انتهت)، ثم عاود التثبيت."
                ) from exc
        removed.append("OptiScaler (previous)/")

    copied = []
    for item_name in PAYLOAD_ITEMS:
        source = payload_dir / item_name
        if item_name == "dxgi.dll" and not source.exists() and (payload_dir / "OptiScaler.dll").is_file():
            source = payload_dir / "OptiScaler.dll"
        if not source.exists():
            continue
        # The payload folder ships as 9yyv-fg, but standalone game-folder
        # installs keep the loader's default OptiScaler folder name (no
        # OptiDllPath is written for them).
        dest_name = FG_LEGACY_FOLDER if item_name == FG_FOLDER else item_name
        destination = install_dir / dest_name
        if source.resolve() == destination.resolve():
            log(f"تخطي (موجود من قبل): {item_name}")
            continue
        if item_name == "dxgi.dll" and arabic and destination.is_file():
            log("تم الحفاظ على ملف dxgi.dll الحالي (التعريب موجود)")
            continue
        log(f"جارٍ نسخ: {item_name}")
        try:
            if source.is_dir():
                shutil.copytree(source, destination, dirs_exist_ok=True)
            else:
                shutil.copy2(source, destination)
        except PermissionError as exc:
            raise RuntimeError(
                f"ملف مقفول أثناء النسخ: {getattr(exc, 'filename', None) or destination}\n"
                "سكّر اللعبة واللانشر وبرامج التراكب تمامًا (تحقق من مدير المهام أن العملية انتهت)، ثم عاود التثبيت."
            ) from exc
        copied.append(item_name)

    if preserved_font:
        restore_ini_values(install_dir / "OptiScaler.ini", preserved_font)
        log("تم الحفاظ على إعدادات خط التعريب لديك.")

    apply_gpu_profile(install_dir / "OptiScaler.ini", exe_path, log)

    # Copy bundled runtime files only when missing (never overwrite existing ones).
    runtimes_path = Path(runtimes_dir) if runtimes_dir else resolve_runtime_dir()
    runtime_files = [Path("D3D12") / "D3D12Core.dll", Path("D3D12") / "LICENSE.txt"]
    if exe_path.name.lower() == "vodka.exe":
        runtime_files += [Path("SDL3.dll"), Path("sdl3-license.txt")]
    installed_runtimes: list[str] = []
    for relative in runtime_files:
        source = runtimes_path / relative
        destination = install_dir / relative
        if source.is_file() and not destination.is_file():
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination)
            log(f"تم تثبيت ملف التشغيل الناقص: {relative.as_posix()}")
            installed_runtimes.append(relative.as_posix())

    if edition == "dlss5":
        installed_dxgi = install_dir / "dxgi.dll"
        if installed_dxgi.is_file():
            patch_dxgi_branding(installed_dxgi, log)

        forwarder = payload_dir / "nvngx.dll_dlssnr.dll"
        if forwarder.is_file():
            shutil.copy2(forwarder, install_dir / "nvngx.dll_dlssnr.dll")
            log("Installed DLSS5 forwarder: nvngx.dll_dlssnr.dll")

        if dlssnr_model_path and Path(dlssnr_model_path).is_file():
            shutil.copy2(dlssnr_model_path, install_dir / "nvngx_dlssnr.dll")
            log("Installed DLSS5 runtime: nvngx_dlssnr.dll")
        else:
            log("DLSS5 runtime model not placed. Neural Rendering will stay off until nvngx_dlssnr.dll is beside the game executable.")

        restore_ini_values(
            install_dir / "OptiScaler.ini",
            {
                ("dlssnr", "enabled"): "true",
                ("dlssnr", "runbeforesr"): "true",
                ("dlssnr", "passes"): "1",
                ("dlssnr", "workingscale"): "1.0",
            },
        )

    chain_payload_dxgi = payload_dir / "dxgi.dll"
    if not chain_payload_dxgi.is_file() and (payload_dir / "OptiScaler.dll").is_file():
        chain_payload_dxgi = payload_dir / "OptiScaler.dll"
    ensure_chain_streamline(install_dir, log, payload_dxgi=chain_payload_dxgi)

    log("تمت العملية. الملفات مثبّتة جنب ملف تشغيل البورت.")
    return {
        "port_label": PORT_EXES.get(exe_path.name.lower(), f"بورت جديد ({exe_path.name})"),
        "install_dir": str(install_dir),
        "removed": removed,
        "removed_files": removed_files,
        "copied": copied,
        "installed_runtimes": installed_runtimes,
    }


def import_mod_package(exe_path: Path, package_path: Path, log) -> dict:
    """Import a user-chosen mod package (.exe installer, .zip, or single .dll)."""
    install_dir = Path(exe_path).parent
    if not Path(exe_path).is_file() or not is_supported_exe(Path(exe_path)):
        raise ValueError(f"ما لقينا ملف تشغيل البورت:\n{exe_path}")
    if not package_path.is_file():
        raise FileNotFoundError(f"ما لقينا حزمة المود:\n{package_path}")

    suffix = package_path.suffix.lower()
    installed: list[str] = []

    if suffix == ".exe":
        log(f"جارٍ فتح مثبت المود: {package_path.name}")
        run = subprocess.run(
            [str(package_path)],
            timeout=1800,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
        )
        for line in (run.stdout or "").strip().splitlines()[-3:]:
            log(line)
        if run.returncode != 0:
            log("مثبت المود رجّع خطأ. راجع مخرجات نافذته فوق.")
        installed.append(package_path.name)
    elif suffix == ".zip":
        with zipfile.ZipFile(package_path) as archive:
            for member in archive.infolist():
                if member.is_dir():
                    continue
                destination = (install_dir / member.filename).resolve()
                if install_dir.resolve() not in destination.parents:
                    continue
                if destination.is_file():
                    backup_once(destination, log)
                destination.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(member) as source, destination.open("wb") as out:
                    shutil.copyfileobj(source, out)
                installed.append(member.filename)
        log(f"تم استخراج {len(installed)} ملف من حزمة المود.")
    elif suffix == ".dll":
        destination = install_dir / package_path.name
        if destination.resolve() != package_path.resolve():
            backup_once(destination, log)
            shutil.copy2(package_path, destination)
        log(f"تم تثبيت ملف المود: {package_path.name}")
        installed.append(package_path.name)
    else:
        raise ValueError("نوع حزمة المود غير مدعوم. اختر ملف تثبيت أو ملف مضغوط أو ملف مكتبة.")

    return {
        "port_label": PORT_EXES.get(Path(exe_path).name.lower(), f"بورت جديد ({Path(exe_path).name})"),
        "install_dir": str(install_dir),
        "installed": installed,
    }


def uninstall_optiscaler(exe_path: str | Path, log, remove_arabic: bool = False) -> dict:
    """Remove every file this installer placed beside the port executable.

    With remove_arabic=True, localization and mod-menu files are removed too.
    """
    exe_path = Path(exe_path)
    install_dir = exe_path.parent
    if not exe_path.is_file() or not is_supported_exe(exe_path):
        raise ValueError(f"ما لقينا ملف تشغيل البورت:\n{exe_path}")

    removed: list[str] = []
    payload_dxgi = resolve_payload_dir() / "dxgi.dll"
    root_dxgi = install_dir / "dxgi.dll"
    foreign_dxgi = (
        root_dxgi.is_file()
        and payload_dxgi.is_file()
        and file_hash(root_dxgi) != file_hash(payload_dxgi)
    )
    keep_dxgi = not remove_arabic and foreign_dxgi

    for name in (
        "dxgi.dll",
        "OptiScaler.ini",
        "OptiScaler.ini.bak",
        "OptiScaler.log",
        "dxgi.dll.bak",
        "dxgi.dll.meerab.bak",
        "setup_windows.bat",
        "setup_linux.sh",
        "CHANGELOG-Opti-Venom.md",
    ):
        target = install_dir / name
        if not target.is_file():
            continue
        if name == "dxgi.dll" and keep_dxgi:
            log("تم الحفاظ على ملف dxgi.dll الحالي (التعريب موجود)")
            continue
        target.unlink()
        log(f"تم حذف الملف: {name}")
        removed.append(name)

    opti_dir = install_dir / "OptiScaler"
    if opti_dir.is_dir():
        shutil.rmtree(opti_dir)
        log("تم حذف المجلد: OptiScaler")
        removed.append("OptiScaler/")

    chain_dir = install_dir / "OptiScalerChain"
    if chain_dir.is_dir():
        if remove_arabic:
            shutil.rmtree(chain_dir)
            log("تم حذف مجلد السلسلة: OptiScalerChain")
            removed.append("OptiScalerChain/")
        else:
            # Keep the chain loader dxgi.dll for the mod menu; drop only our
            # copied assets (streamline/custom/plugins/D3D12_OptiScaler/*.dll).
            for sub_name in ("streamline", "custom", "plugins", "D3D12_OptiScaler"):
                sub_dir = chain_dir / sub_name
                if sub_dir.is_dir():
                    shutil.rmtree(sub_dir)
                    log(f"تم حذف المجلد: OptiScalerChain/{sub_name}")
                    removed.append(f"OptiScalerChain/{sub_name}/")
            for dll_file in sorted(chain_dir.glob("*.dll")):
                if dll_file.name.lower() == "dxgi.dll":
                    continue
                dll_file.unlink()
                log(f"تم حذف الملف: OptiScalerChain/{dll_file.name}")
                removed.append(f"OptiScalerChain/{dll_file.name}")

    # Runtime files this installer copies when missing (only in full clean mode,
    # so a plain OptiScaler removal keeps the port's own runtimes intact).
    if remove_arabic:
        for relative in (
            Path("D3D12") / "D3D12Core.dll",
            Path("D3D12") / "LICENSE.txt",
            Path("SDL3.dll"),
            Path("sdl3-license.txt"),
        ):
            target = install_dir / relative
            if target.is_file():
                target.unlink()
                log(f"تم حذف ملف التشغيل: {relative.as_posix()}")
                removed.append(relative.as_posix())

        for name in (
            "hid.dll",
            "hid.dll.bak",
            "winmm.dll",
            "gtavi_ar_dict.bin",
            "gtavi_ar_font.cfx",
            "gtavi_ar.log",
            "dxgi_chain.dll",
            "gta6_ar.pak",
            "arabic_config.ini",
            "arabic_loader.txt",
            "oden_modmenu.dll",
        ):
            target = install_dir / name
            if target.is_file():
                target.unlink()
                log(f"تم حذف ملف التعريب: {name}")
                removed.append(name)

        arabic_dir = install_dir / "Arabic"
        if arabic_dir.is_dir():
            shutil.rmtree(arabic_dir)
            log("تم حذف مجلد تعريب Odin: Arabic")
            removed.append("Arabic/")

        xinput_proxy = install_dir / "xinput1_4.dll"
        if xinput_proxy.is_file() and _bytes_contain(xinput_proxy, (b"oden_modmenu", b"Oden", b"ODEN")):
            xinput_proxy.unlink()
            log("تم حذف ملف وكيل Odin: xinput1_4.dll")
            removed.append("xinput1_4.dll")

        menyoo_dir = install_dir / "menyooStuff"
        if menyoo_dir.is_dir():
            shutil.rmtree(menyoo_dir)
            log("تم حذف مجلد المود منيو: menyooStuff")
            removed.append("menyooStuff/")

    log("تمت العملية. حُذفت ملفات التطبيق من مجلد البورت.")
    return {
        "port_label": PORT_EXES.get(exe_path.name.lower(), f"بورت جديد ({exe_path.name})"),
        "install_dir": str(install_dir),
        "removed": removed,
        "kept_dxgi_localized": keep_dxgi,
        "removed_arabic": remove_arabic,
    }


def find_meerab_installer() -> Path | None:
    """Locate the official Meerab installer.

    Search order: beside the app executable first (the copy shipped in the
    release zip next to "9yyv Generate.exe", e.g. Meerab-Installer.exe),
    then the current folder, then the user's Downloads recursively.
    """
    keywords = ("meerab", "معراب", "تعريب")

    def newest(candidates: list[Path]) -> Path | None:
        if not candidates:
            return None
        candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        return candidates[0]

    app_dir = Path(sys.executable).parent if getattr(sys, "frozen", False) else script_dir()
    for root in (app_dir, Path.cwd()):
        try:
            found = newest(
                [p for p in root.glob("*.exe") if p.is_file() and any(k in p.name.lower() for k in keywords)]
            )
        except OSError:
            found = None
        if found is not None:
            return found

    downloads = Path.home() / "Downloads"
    if not downloads.is_dir():
        return None
    return newest(
        [p for p in downloads.rglob("*.exe") if any(k in p.name.lower() for k in keywords)]
    )


# ============================================================
# PYTHON <-> HTML BRIDGE
# ============================================================

class Api:
    def __init__(self) -> None:
        self._window = None

    def _call_js(self, function_name: str, payload) -> None:
        if self._window is None:
            return
        try:
            self._window.evaluate_js(
                f"window.{function_name} && window.{function_name}({json.dumps(payload)})"
            )
        except Exception:
            pass

    def get_payload_status(self) -> dict:
        return validate_payload(resolve_payload_dir())

    def minimize_window(self) -> None:
        try:
            if self._window is not None:
                self._window.minimize()
        except Exception:
            pass

    def close_window(self) -> None:
        try:
            if self._window is not None:
                self._window.destroy()
        except Exception:
            pass

    def _detect_response(self, folder: Path) -> dict:
        try:
            detected = detect_port(folder)
        except Exception as exc:
            return {"ok": False, "error": str(exc), "selected_folder": str(folder)}
        detected["ok"] = True
        detected["selected_folder"] = str(folder)
        detected["cleanup"] = scan_conflicts(detected["install_dir"])
        return detected

    def select_folder(self) -> dict | None:
        if self._window is None:
            return {"ok": False, "error": "نافذة التطبيق ليست جاهزة بعد."}
        folder_dialog = getattr(webview, "FOLDER_DIALOG", None)
        if hasattr(webview, "FileDialog"):
            folder_dialog = webview.FileDialog.FOLDER
        selected = self._window.create_file_dialog(folder_dialog, allow_multiple=False)
        if not selected:
            return None
        return self._detect_response(Path(selected[0]))

    def detect_path(self, path: str) -> dict:
        path = (path or "").strip().strip('"').strip("'")
        if not path:
            return {"ok": False, "error": "الصق مسار مجلد البورت أولًا، أو اضغط زر تصفح."}
        return self._detect_response(Path(path).expanduser())

    def diagnose(self, exe_path: str) -> dict:
        try:
            result = diagnose_port(resolve_payload_dir(), exe_path)
            result["ok"] = True
            return result
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def uninstall(self, exe_path: str, remove_arabic: bool = False) -> dict:
        def log(message: str) -> None:
            self._call_js("__addLog", message)

        def worker() -> None:
            try:
                result = uninstall_optiscaler(exe_path, log=log, remove_arabic=bool(remove_arabic))
                result["ok"] = True
                result["cleanup"] = scan_conflicts(result["install_dir"])
                result["diagnosis"] = diagnose_port(resolve_payload_dir(), exe_path)
                self._call_js("__uninstallDone", result)
            except Exception as exc:
                log(f"خطأ: {exc}")
                self._call_js("__uninstallDone", {"ok": False, "error": str(exc)})

        threading.Thread(target=worker, daemon=True).start()
        return {"ok": True, "started": True}

    def pick_mod_package(self) -> dict:
        if self._window is None:
            return {"ok": False, "error": "نافذة التطبيق ليست جاهزة بعد."}
        file_dialog = getattr(webview, "OPEN_DIALOG", None)
        if hasattr(webview, "FileDialog"):
            file_dialog = webview.FileDialog.OPEN
        selected = self._window.create_file_dialog(
            file_dialog, directory=str(Path.home() / "Downloads"), allow_multiple=False
        )
        if not selected:
            return {"ok": True, "cancelled": True, "path": None}
        chosen = Path(selected[0])
        if chosen.suffix.lower() not in (".exe", ".zip", ".dll"):
            return {"ok": False, "error": "اختر ملف حزمة مود صالح (ملف تثبيت أو مضغوط أو مكتبة)."}
        return {"ok": True, "path": str(chosen)}

    def import_mod(self, exe_path: str, package_path: str) -> dict:
        def log(message: str) -> None:
            self._call_js("__addLog", message)

        def worker() -> None:
            try:
                result = import_mod_package(Path(exe_path), Path(package_path), log)
                result["ok"] = True
                result["cleanup"] = scan_conflicts(result["install_dir"])
                result["diagnosis"] = diagnose_port(resolve_payload_dir(), exe_path)
                self._call_js("__installDone", result)
            except Exception as exc:
                log(f"خطأ: {exc}")
                self._call_js("__installDone", {"ok": False, "error": str(exc)})

        threading.Thread(target=worker, daemon=True).start()
        return {"ok": True, "started": True}

    def pick_arabic_installer(self) -> dict:
        if self._window is None:
            return {"ok": False, "error": "نافذة التطبيق ليست جاهزة بعد."}
        file_dialog = getattr(webview, "OPEN_DIALOG", None)
        if hasattr(webview, "FileDialog"):
            file_dialog = webview.FileDialog.OPEN
        selected = self._window.create_file_dialog(
            file_dialog, directory=str(Path.home() / "Downloads"), allow_multiple=False
        )
        if not selected:
            return {"ok": True, "cancelled": True, "path": None}
        chosen = Path(selected[0])
        if chosen.suffix.lower() != ".exe":
            return {"ok": False, "error": "اختر ملف مثبت التعريب التنفيذي."}
        return {"ok": True, "path": str(chosen)}

    def pick_dlssnr_file(self) -> dict:
        if re.search(r"rtx\s*50\d\d", detect_gpu_name().lower()):
            return {"ok": True, "auto": True, "path": None}
        if self._window is None:
            return {"ok": False, "error": "نافذة التطبيق ليست جاهزة بعد."}
        file_dialog = getattr(webview, "OPEN_DIALOG", None)
        if hasattr(webview, "FileDialog"):
            file_dialog = webview.FileDialog.OPEN
        selected = self._window.create_file_dialog(
            file_dialog, directory=str(Path.home() / "Downloads"), allow_multiple=False
        )
        if not selected:
            return {"ok": True, "cancelled": True, "path": None}
        chosen = Path(selected[0])
        if chosen.name.lower() != "nvngx_dlssnr.dll":
            return {"ok": False, "error": "اختر ملف تشغيل nvngx_dlssnr.dll."}
        return {"ok": True, "path": str(chosen)}

    def check_update(self) -> dict:
        """Best-effort latest-release check against this repo's GitHub
        releases. Never blocks startup: any failure just reports no update.
        The running binary is never replaced from here; the UI only offers
        to open the official release page where the user downloads the zip.
        """
        try:
            request = urllib.request.Request(
                "https://api.github.com/repos/rzvo/9yyv/releases/latest",
                headers={"User-Agent": "9yyvGenerate", "Accept": "application/vnd.github+json"},
            )
            with urllib.request.urlopen(request, timeout=8) as response:
                data = json.loads(response.read().decode("utf-8", "ignore"))
            tag = str(data.get("tag_name") or "")
            url = str(data.get("html_url") or "https://github.com/rzvo/9yyv/releases/latest")

            def parts(value: str) -> tuple[int, ...]:
                nums = re.findall(r"\d+", value)
                return tuple(int(n) for n in (nums + ["0", "0", "0"])[:3])

            return {
                "ok": True,
                "update_available": parts(tag) > parts(APP_VERSION),
                "latest": tag,
                "current": APP_VERSION,
                "url": url,
            }
        except Exception as exc:
            return {"ok": False, "update_available": False, "error": str(exc)}

    def open_update_page(self, url: str) -> dict:
        if not url.startswith("https://github.com/rzvo/9yyv/releases"):
            return {"ok": False, "error": "رابط تحديث غير موثوق."}
        try:
            import webbrowser

            webbrowser.open(url)
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def install(self, exe_path: str, edition: str = "standard", dlssnr_path: str | None = None, arabic_installer_path: str | None = None) -> dict:
        def log(message: str) -> None:
            self._call_js("__addLog", message)

        def worker() -> None:
            try:
                payload_dir = resolve_payload_dir()
                model_path = dlssnr_path
                if edition == "dlss5":
                    payload_dir, downloaded_model = prepare_dlss5_payload(log, dlssnr_path)
                    if downloaded_model is not None:
                        model_path = str(downloaded_model)
                resolved_arabic_path = arabic_installer_path
                if resolved_arabic_path == "AUTO":
                    found_installer = find_meerab_installer()
                    if found_installer is None:
                        log("مثبت معراب ما لقيناه في مجلد التنزيلات. جارٍ فتح الموقع الرسمي…")
                        log("حمّله من هناك، ثم شغّل التثبيت مرة ثانية مع تعليم خيار التعريب.")
                        try:
                            import webbrowser

                            webbrowser.open("https://meerab.app")
                        except Exception:
                            pass
                        resolved_arabic_path = None
                    else:
                        resolved_arabic_path = str(found_installer)
                        log(f"لقينا مثبت معراب: {found_installer.name}")

                result = install_optiscaler(
                    payload_dir,
                    exe_path,
                    log=log,
                    edition=edition,
                    dlssnr_model_path=model_path,
                    fresh_arabic=bool(resolved_arabic_path),
                )

                if resolved_arabic_path:
                    log("جارٍ فتح مثبت معراب — اختر الخط والإعدادات من نافذته…")
                    arabic_run = subprocess.run(
                        [resolved_arabic_path],
                        timeout=1800,
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="ignore",
                    )
                    tail = (arabic_run.stdout or "").strip().splitlines()[-3:]
                    for line in tail:
                        log(line)
                    if arabic_run.returncode == 0:
                        log("انتهت خطوة تثبيت التعريب العربي.")
                    else:
                        log("مثبت التعريب رجّع خطأ. راجع مخرجات نافذته فوق.")

                ensure_chain_streamline(
                    Path(result["install_dir"]),
                    log,
                    payload_dxgi=payload_dir / "dxgi.dll",
                )
                result["ok"] = True
                result["cleanup"] = scan_conflicts(result["install_dir"])
                result["diagnosis"] = diagnose_port(resolve_payload_dir(), exe_path)
                self._call_js("__installDone", result)
            except Exception as exc:
                log(f"خطأ: {exc}")
                self._call_js("__installDone", {"ok": False, "error": str(exc)})

        threading.Thread(target=worker, daemon=True).start()
        return {"ok": True, "started": True}


def logo_data_uri() -> str:
    if not LOGO_PATH:
        return ""
    path = Path(LOGO_PATH).expanduser()
    candidates = [path] if path.is_file() else [
        resource_dir() / path,
        script_dir() / path,
        Path.cwd() / path,
    ]
    for candidate in candidates:
        if candidate.is_file():
            suffix = candidate.suffix.lower()
            mime = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".gif": "image/gif"}.get(suffix)
            if mime:
                encoded = base64.b64encode(candidate.read_bytes()).decode("ascii")
                return f"data:{mime};base64,{encoded}"
            return ""
    return ""


def build_html() -> str:
    data_uri = logo_data_uri()
    if data_uri:
        bg_layer_css = (
            'body::before{content:"";position:fixed;inset:-3%;'
            f"background:url({data_uri}) center/cover no-repeat;z-index:-2;"
            "animation:kb 26s ease-in-out infinite alternate;}"
            'body::after{content:"";position:fixed;inset:0;background:rgba(0,0,0,.42);z-index:-1;}'
            "@keyframes kb{from{transform:scale(1)}to{transform:scale(1.08)}}"
        )
    else:
        bg_layer_css = ""

    html = HTML_TEMPLATE.replace("__LOGO__", "")
    html = html.replace("__BG_LAYER_CSS__", bg_layer_css)
    html = html.replace("__APP_TITLE__", APP_TITLE)
    html = html.replace("__APP_SUBTITLE__", APP_SUBTITLE.upper())
    for key, value in THEME.items():
        html = html.replace(f"__{key.upper()}__", value)
    return html


# ============================================================
# HTML / CSS / JS INTERFACE (embedded in this .py file)
# ============================================================

HTML_TEMPLATE = r"""<!doctype html>
<html lang="ar" dir="rtl">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>__APP_TITLE__</title>
<style>
  :root {
    --bg: __BG__; --panel: __PANEL__; --soft: __SOFT__; --log: __LOG_BG__;
    --border: __BORDER__; --text: __TEXT__; --muted: __MUTED__;
    --black: __BLACK__; --dark2: __DARK2__; --hover: __HOVER__;
    --white: __WHITE__; --grey: __GREY__;
    --mono: "Cascadia Code", Consolas, monospace;
  }
  * { box-sizing: border-box; }
  html, body { margin: 0; min-height: 100%; }
  body {
    background: var(--bg); color: var(--text);
    font-family: "Segoe UI Variable Text", "Segoe UI", Inter, system-ui, sans-serif;
    -webkit-font-smoothing: antialiased;
  }
  __BG_LAYER_CSS__
  .app { max-width: 900px; margin: 0 auto; padding: 24px 26px 18px; display: flex; flex-direction: column; gap: 16px; }
  .header {
    background: rgba(0,0,0,.82); backdrop-filter: blur(6px); color: var(--white); border-radius: 16px;
    padding: 20px 22px; display: flex; align-items: center; justify-content: space-between; gap: 16px;
  }
  .brand { display: flex; align-items: center; gap: 14px; min-width: 0; }
  .logo { width: 48px; height: 48px; object-fit: contain; border-radius: 10px; background: var(--white); padding: 3px; flex: 0 0 auto; }
  h1 { font-size: 30px; line-height: 1; margin: 0; font-weight: 750; letter-spacing: -0.01em; }
  .subtitle { margin-top: 6px; font-size: 10px; font-weight: 700; letter-spacing: 0.16em; color: var(--grey); }
  .pill {
    display: inline-flex; align-items: center; gap: 8px; white-space: nowrap;
    background: var(--dark2); color: var(--white); border: 1px solid #333;
    border-radius: 999px; padding: 7px 13px; font-size: 12px; font-weight: 650;
  }
  .pill .dot { width: 8px; height: 8px; border-radius: 50%; background: var(--grey); }
  .pill.ready .dot { background: var(--white); animation: pulse 1.6s ease-in-out infinite; }
  @keyframes pulse { 0%,100% { opacity: 1; } 50% { opacity: .35; } }
  .card { background: rgba(18,18,18,.62); backdrop-filter: blur(12px) saturate(1.1); -webkit-backdrop-filter: blur(12px) saturate(1.1); border: 1px solid rgba(255,255,255,.14); color: #f2f2f2; border-radius: 16px; padding: 18px; transition: border-color .15s ease, transform .15s ease; }
  .card.show-anim { animation: fadeUp .35s ease both; }
  @keyframes fadeUp { from { opacity: 0; transform: translateY(10px); } to { opacity: 1; transform: translateY(0); } }
  .dropzone {
    border: 2px dashed #b8b8b8; border-radius: 14px; padding: 22px 14px; margin-bottom: 12px;
    text-align: center; color: var(--muted); cursor: pointer; transition: all .15s ease; user-select: none;
  }
  .dropzone strong { display: block; font-size: 15px; color: var(--text); margin-bottom: 4px; }
  .dropzone:hover { border-color: var(--black); color: var(--text); background: rgba(255,255,255,.85); }
  .dropzone.over { background: var(--black); color: var(--white); border-color: var(--black); border-style: solid; }
  .dropzone.over strong { color: var(--white); }
  .card:hover { border-color: rgba(255,255,255,.30); }
  .card[hidden] { display: none; }
  .step-head { display: flex; align-items: center; gap: 10px; margin-bottom: 14px; }
  .step-number {
    font-family: var(--mono); font-size: 11px; font-weight: 700; color: var(--black);
    background: var(--soft); border: 1px solid var(--border); border-radius: 7px; padding: 3px 8px;
  }
  h2 { font-size: 15px; margin: 0; font-weight: 650; color: #ffffff; }
  .picker { display: flex; gap: 10px; }
  .picker input {
    flex: 1; min-width: 0; height: 44px; border-radius: 10px; border: 1px solid rgba(255,255,255,.22);
    background: rgba(0,0,0,.38); color: #ffffff; padding: 0 14px; font: 13px var(--mono); outline: none;
    transition: border-color .15s ease, box-shadow .15s ease;
  }
  .picker input:focus { border-color: #ffffff; box-shadow: 0 0 0 3px rgba(255,255,255,.18); }
  .picker input::placeholder { color: #9a9a9a; }
  .btn {
    display: inline-flex; align-items: center; justify-content: center; gap: 8px;
    height: 44px; padding: 0 20px; border-radius: 10px; font-size: 14px; font-weight: 650;
    cursor: pointer; white-space: nowrap; transition: background .15s ease, color .15s ease, transform .05s ease;
  }
  .btn:active:not(:disabled) { transform: translateY(1px); }
  .btn:focus-visible { outline: 2px solid #ffffff; outline-offset: 2px; }
  .btn:disabled { opacity: .45; cursor: not-allowed; }
  .btn-dark { background: #ffffff; color: #111111; border: 1px solid #ffffff; }
  .btn-dark:hover:not(:disabled) { background: #d9d9d9; }
  .btn-light { background: rgba(255,255,255,.10); color: #ffffff; border: 1px solid rgba(255,255,255,.35); }
  .btn-light:hover:not(:disabled) { background: #ffffff; color: #111111; }
  .btn-full { width: 100%; height: 50px; font-size: 15px; margin-top: 16px; }
  .edition-select { width: 100%; height: 44px; border-radius: 10px; border: 1px solid rgba(255,255,255,.22); background: rgba(0,0,0,.38); color: #ffffff; padding: 0 12px; font: 13px var(--mono); outline: none; margin-bottom: 4px; }
  .edition-select:focus { border-color: #ffffff; }
  .arabic-check { display: flex; gap: 9px; align-items: center; margin: 10px 0 2px; font-size: 13px; color: #e8e8e8; cursor: pointer; }
  .arabic-check input { width: 17px; height: 17px; accent-color: #ffffff; flex: 0 0 auto; }
  .hint { margin: 11px 0 0; color: #c4c4c4; font-size: 12.5px; line-height: 1.55; }
  .hint.center { text-align: center; }
  code { font-family: var(--mono); font-size: .92em; background: rgba(255,255,255,.12); border: 1px solid rgba(255,255,255,.14); border-radius: 5px; padding: 1px 5px; color: #ffffff; }
  .port-pill { margin-left: auto; background: var(--black); color: var(--white); border-radius: 999px; padding: 5px 13px; font-size: 12px; font-weight: 750; letter-spacing: .06em; }
  .field-label { font-size: 11px; font-weight: 750; letter-spacing: .1em; text-transform: uppercase; color: #b5b5b5; margin: 0 0 6px; }
  .value-box { background: rgba(255,255,255,.08); border: 1px solid rgba(255,255,255,.08); color: #f5f5f5; border-radius: 10px; padding: 11px 13px; font: 12.5px var(--mono); line-height: 1.55; overflow-wrap: anywhere; margin-bottom: 12px; }
  .cleanup-head { display: flex; justify-content: space-between; align-items: baseline; gap: 12px; margin: 4px 0 10px; }
  .cleanup-head strong { font-size: 13px; }
  .cleanup-head span { color: #b5b5b5; font-size: 12px; text-align: right; }
  .cleanup-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
  .chip { display: flex; align-items: center; gap: 9px; background: rgba(255,255,255,.08); border: 1px solid rgba(255,255,255,.08); border-radius: 10px; padding: 11px 13px; font-family: var(--mono); }
  .chip .name { font-size: 13px; font-weight: 700; color: #ffffff; }
  .chip .status { margin-left: auto; font-family: inherit; font-size: 11px; color: #a8a8a8; }
  .chip.found .status { color: #ffffff; font-weight: 700; }
  .diagnosis { margin-top: 14px; display: flex; flex-direction: column; gap: 7px; }
  .diag-line { display: flex; gap: 9px; align-items: flex-start; background: rgba(255,255,255,.08); border: 1px solid rgba(255,255,255,.08); border-radius: 10px; padding: 9px 12px; font-size: 12.5px; line-height: 1.5; color: #e8e8e8; }
  .diag-line .dot { flex: 0 0 auto; margin-top: 5px; width: 8px; height: 8px; border-radius: 50%; background: #bdbdbd; }
  .diag-line.error .dot { background: #ffffff; }
  .diag-line.ok { color: #ffffff; font-weight: 650; }
  .diag-line .detail { color: #b5b5b5; }
  .progress { height: 6px; border-radius: 999px; background: rgba(255,255,255,.18); overflow: hidden; margin-top: 12px; display: none; }
  .progress.on { display: block; }
  .progress-bar { height: 100%; width: 40%; background: #ffffff; border-radius: 999px; animation: slide 1s ease-in-out infinite; }
  @keyframes slide { 0% { transform: translateX(-110%); } 100% { transform: translateX(280%); } }
  .log {
    background: rgba(0,0,0,.48); border: 1px solid rgba(255,255,255,.12); border-radius: 12px; height: 132px;
    overflow-y: auto; padding: 12px 14px; font: 12px/1.8 var(--mono); color: #e8e8e8;
  }
  .log::-webkit-scrollbar { width: 10px; }
  .log::-webkit-scrollbar-thumb { background: rgba(255,255,255,.35); border-radius: 999px; border: 3px solid rgba(0,0,0,.48); }
  .log-line.error { color: #ffffff; font-weight: 700; }
  .log-line.success { color: #ffffff; font-weight: 700; }
  .footer { color: #d0d0d0; font-size: 12px; line-height: 1.6; padding: 0 4px; }
  .modal-backdrop { position: fixed; inset: 0; background: rgba(0,0,0,.45); display: grid; place-items: center; padding: 20px; overflow-y: auto; }
  .modal-backdrop[hidden] { display: none; }
  .modal { width: min(500px, 100%); max-height: calc(100vh - 40px); display: flex; flex-direction: column; box-sizing: border-box; background: rgba(18,18,18,.94); backdrop-filter: blur(12px); border-radius: 16px; padding: 22px; border: 1px solid rgba(255,255,255,.16); }
  .modal h3 { margin: 0 0 8px; font-size: 18px; color: #ffffff; }
  .modal p { margin: 0; color: #c4c4c4; font-size: 13.5px; line-height: 1.65; overflow-wrap: anywhere; white-space: pre-line; overflow-y: auto; min-height: 0; }
  .modal-actions { flex-shrink: 0; }
  .modal-actions { display: flex; justify-content: flex-end; gap: 10px; margin-top: 20px; }
  .update-banner { display: flex; align-items: center; justify-content: space-between; gap: 12px; margin: 0 0 14px; padding: 10px 14px; border: 1px solid rgba(143,240,180,.45); border-radius: 12px; background: rgba(20,35,28,.92); color: #dff7e8; font-size: 13px; }
  .update-banner[hidden] { display: none; }
  .invalid { animation: shake .35s ease; border-color: #ffffff !important; box-shadow: 0 0 0 3px rgba(255,255,255,.25) !important; }
  @keyframes shake { 0%,100% { transform: translateX(0); } 25% { transform: translateX(-5px); } 75% { transform: translateX(5px); } }
  @media (max-width: 640px) {
    .app { padding: 16px; }
    .picker { flex-wrap: wrap; }
    .picker input { flex-basis: 100%; }
    .cleanup-grid { grid-template-columns: 1fr; }
    .cleanup-head { flex-direction: column; align-items: flex-start; gap: 3px; }
    .cleanup-head span { text-align: left; }
  }
  /* ===== Arabic RTL redesign: animations + clarity ===== */
  body { font-family: "Segoe UI Variable Text", "Segoe UI", Tahoma, Arial, sans-serif; }
  .app { gap: 14px; padding: 20px 24px 16px; }
  .card { animation: fadeUp .45s ease both; }
  .d1 { animation-delay: .04s; } .d2 { animation-delay: .10s; } .d3 { animation-delay: .16s; } .d4 { animation-delay: .22s; }
  .header { position: relative; overflow: hidden; animation: fadeUp .45s ease both; }
  .header::after { content: ""; position: fixed; inset: 0; background: linear-gradient(115deg, transparent 30%, rgba(255,255,255,.13) 48%, transparent 62%); transform: translateX(120%); animation: shine 6s ease-in-out infinite; pointer-events: none; }
  @keyframes shine { 0%, 70% { transform: translateX(120%); } 88%, 100% { transform: translateX(-120%); } }
  .steps { display: flex; gap: 8px; animation: fadeUp .45s .06s ease both; }
  .stepchip { flex: 1; text-align: center; font-size: 12px; font-weight: 650; color: #cfcfcf; background: rgba(0,0,0,.45); border: 1px solid rgba(255,255,255,.14); border-radius: 999px; padding: 7px 10px; transition: all .25s ease; }
  .stepchip.active { background: #ffffff; color: #111111; border-color: #ffffff; transform: translateY(-1px); }
  .stepchip.done { background: rgba(255,255,255,.16); color: #ffffff; }
  .warn-banner { background: rgba(0,0,0,.55); border: 1px solid rgba(255,255,255,.32); border-inline-start: 4px solid #ffffff; border-radius: 10px; padding: 10px 12px; font-size: 12.5px; line-height: 1.65; color: #f0f0f0; margin-bottom: 12px; }
  .opt-box { background: rgba(255,255,255,.07); border: 1px solid rgba(255,255,255,.12); border-radius: 12px; padding: 12px 14px; margin-top: 14px; }
  .opt-box .arabic-check { align-items: flex-start; margin: 0; line-height: 1.55; }
  .opt-box small { color: #bdbdbd; }
  .credit-ltr { direction: ltr; text-align: left; font-size: 10.5px; color: #9d9d9d; margin-top: 8px; line-height: 1.5; }
  .action-desc { margin: 6px 2px 0; color: #b5b5b5; font-size: 12px; line-height: 1.6; }
  .btn:hover:not(:disabled) { transform: translateY(-1px); }
  .btn-light:hover:not(:disabled), .btn-dark:hover:not(:disabled) { box-shadow: 0 6px 18px rgba(0,0,0,.35); }
  .help-item { border-top: 1px solid rgba(255,255,255,.12); }
  .help-item summary { cursor: pointer; font-weight: 700; font-size: 13.5px; color: #ffffff; padding: 11px 2px; list-style: none; display: flex; justify-content: space-between; align-items: center; }
  .help-item summary::-webkit-details-marker { display: none; }
  .help-item summary::after { content: "+"; font-size: 18px; line-height: 1; color: #bdbdbd; transition: transform .25s ease; }
  .help-item[open] summary::after { transform: rotate(45deg); }
  .help-body { color: #d6d6d6; font-size: 12.5px; line-height: 1.75; padding: 0 2px 12px; }
  .help-body ul { margin: 6px 0; padding-inline-start: 18px; }
  .help-body li { margin: 4px 0; }
  .help-body strong { color: #ffffff; }
  .ltr { direction: ltr; unicode-bidi: isolate; }
  #folderPath { text-align: start; }
  .log { direction: auto; font-family: "Segoe UI", Tahoma, Arial, sans-serif; font-size: 12px; }
  .log-line { animation: fadeUp .25s ease both; overflow-wrap: anywhere; }
  .log-line.success { background: rgba(255,255,255,.12); border-radius: 6px; padding: 1px 6px; }
  .log-line.error { background: rgba(255,255,255,.20); border-radius: 6px; padding: 1px 6px; }
  .pick-over { border-color: #ffffff !important; background: rgba(0,0,0,.78) !important; }
  .modal { animation: popIn .22s ease both; }
  @keyframes popIn { from { opacity: 0; transform: scale(.96) translateY(8px); } to { opacity: 1; transform: scale(1) translateY(0); } }
  .progress-bar { animation: slideRtl 1s ease-in-out infinite; }
  @keyframes slideRtl { 0% { transform: translateX(110%); } 100% { transform: translateX(-280%); } }
  .port-pill { margin-inline-start: auto; }
  .chip .status { margin-inline-start: auto; }
  .subtitle { letter-spacing: .02em; font-size: 12px; }
  .field-label { letter-spacing: 0; }
  /* Custom frameless title bar (minimize + close only) */
  .titlebar { position: fixed; top: 0; left: 0; right: 0; height: 44px; z-index: 1000; display: flex; align-items: stretch; background: rgba(0,0,0,.94); border-bottom: 1px solid rgba(255,255,255,.14); backdrop-filter: blur(10px); user-select: none; }
  .titlebar-brand { display: flex; align-items: center; padding: 0 16px; font-weight: 800; font-size: 15px; color: #ffffff; cursor: grab; }
  .titlebar-brand:active { cursor: grabbing; }
  .titlebar-drag { flex: 1; cursor: grab; }
  .titlebar-drag:active { cursor: grabbing; }
  .win-controls { display: flex; align-items: stretch; }
  .win-btn { width: 48px; border: 0; background: transparent; color: #e8e8e8; font-size: 16px; line-height: 1; cursor: pointer; display: flex; align-items: center; justify-content: center; transition: background .15s ease, color .15s ease, transform .05s ease; }
  .win-btn:hover { background: rgba(255,255,255,.14); color: #ffffff; }
  .win-btn:active { transform: scale(.92); }
  .win-btn.win-close:hover { background: #e81123; color: #ffffff; }
  .app { padding-top: 64px; }
  /* Mouse interaction feedback */
  button, summary, label.arabic-check { cursor: pointer; }
  input[type="text"] { cursor: text; }
  .btn { cursor: pointer; }
  .card { animation: fadeUp .45s ease backwards; transition: border-color .18s ease, transform .18s ease, box-shadow .18s ease, background .18s ease; }
  .card:hover { transform: translateY(-2px); box-shadow: 0 10px 28px rgba(0,0,0,.38); }
  .chip, .diag-line, .stepchip { transition: background .15s ease, transform .15s ease; }
  .chip:hover, .diag-line:hover { background: rgba(255,255,255,.15); }
  .stepchip:hover { background: rgba(255,255,255,.22); color: #ffffff; transform: translateY(-1px); }
  .help-item summary { transition: color .15s ease, transform .15s ease; }
  .help-item summary:hover { color: #ffffff; transform: translateX(-2px); }
</style>
</head>
<body>
  <div class="titlebar">
    <div class="titlebar-brand pywebview-drag-region" dir="ltr">9yyv</div>
    <div class="titlebar-drag pywebview-drag-region"></div>
    <div class="win-controls">
      <button type="button" class="win-btn" id="minBtn" title="تصغير" aria-label="تصغير">−</button>
      <button type="button" class="win-btn win-close" id="closeBtn" title="إغلاق" aria-label="إغلاق">✕</button>
    </div>
  </div>
  <main class="app">
    <header class="header">
      <div class="brand">
        <div>
          <h1>9yyv</h1>
        </div>
      </div>
      <div class="pill" id="payloadPill"><span class="dot"></span><span id="payloadText">جارٍ فحص ملفات التطبيق…</span></div>
    </header>

    <div id="updateBanner" class="update-banner" hidden>
      <span id="updateText">يتوفر تحديث جديد للتطبيق.</span>
      <button id="updateBtn" class="btn btn-dark" type="button">فتح صفحة التحميل</button>
    </div>

    <div class="steps">
      <div class="stepchip active" id="stepChip1">1 — اختر البورت</div>
      <div class="stepchip" id="stepChip2">2 — راجع ونفّذ</div>
      <div class="stepchip" id="stepChip3">3 — تابع السجل</div>
    </div>

    <section class="card d1" id="pickCard">
      <div class="step-head"><span class="step-number">الخطوة 1</span><h2>اختر مجلد البورت</h2></div>
      <p class="hint" style="margin-top:0">المجلد المطلوب هو مجلد اللعبة اللي فيه ملف التشغيل، أو مجلد <span class="ltr"><code>bin</code></span> داخله. بعد الاختيار نكشف ملف التشغيل تلقائيًا ونوريك وين راح تُثبّت الملفات بالضبط.</p>
      <div class="picker">
        <input id="folderPath" type="text" placeholder="الصق مسار مجلد البورت هنا…" spellcheck="false" />
        <button id="browseBtn" class="btn btn-dark" type="button">تصفح…</button>
        <button id="detectBtn" class="btn btn-light" type="button">كشف البورت</button>
      </div>
      <p class="hint">ثلاث طرق للاختيار: زر «تصفح» واختر المجلد، أو الصق المسار واضغط <strong>Enter</strong>، أو اسحب المجلد من المستكشف وأفلته في أي مكان داخل النافذة.</p>
    </section>

    <section class="card d2" id="detectCard" hidden>
      <div class="step-head"><span class="step-number">الخطوة 2</span><h2>راجع نتيجة الكشف ثم نفّذ</h2><span class="port-pill" id="portPill">بورت</span></div>
      <div class="warn-banner">قبل أي عملية: <strong>أغلق اللعبة واللانشر تمامًا</strong>. لو اللعبة شغالة راح تفشل العملية لأن الملفات بتكون مقفولة.</div>
      <p class="field-label">ملف تشغيل البورت</p>
      <div class="value-box" id="exePath" dir="ltr">—</div>
      <p class="field-label">مجلد تثبيت الملفات فيه</p>
      <div class="value-box" id="installDir" dir="ltr">—</div>
      <div class="cleanup-head"><strong>مجلدات متضاربة</strong><span>تُنظّف تلقائيًا قبل التثبيت</span></div>
      <div class="cleanup-grid" id="cleanupGrid"></div>
      <div class="diagnosis" id="diagnosis"></div>


      <button id="installBtn" class="btn btn-dark btn-full" type="button">تثبيت / تحديث التطبيق</button>
      <p class="action-desc">ينسخ الملفات جنب ملف التشغيل، يضبط الإعدادات حسب كرت الشاشة، ينقل أي نسخة قديمة إلى مجلد احتياطي، ويصلح ملفات السلسلة تلقائيًا عند وجود التعريب والمود منيو بحيث يشتغلون الثلاثة مع بعض.</p>

      <button id="uninstallBtn" class="btn btn-light btn-full" type="button">إزالة التطبيق من البورت</button>
      <p class="action-desc">يحذف ملفات التطبيق ومجلداتها من مجلد البورت فقط. التعريب والمود منيو يبقون كما هم دائمًا.</p>
      <div class="progress" id="progress"><div class="progress-bar"></div></div>
      <p class="hint center">بعد الانتهاء شغّل اللعبة: قائمة التطبيق تُفتح بزر الإدخال (<span class="ltr"><code>Insert</code></span>).</p>
    </section>

    <section class="card d3">
      <div class="step-head"><span class="step-number">الخطوة 3</span><h2>سجل العملية</h2></div>
      <div class="log" id="log" aria-live="polite"><div class="log-line">جاهز. اختر مجلد البورت للبدء.</div></div>
    </section>

    <section class="card d4">
      <div class="step-head"><h2>مساعدة سريعة — وش يسوي التطبيق ووش تحتاج</h2></div>

      <details class="help-item" open>
        <summary>ما الذي يفعله التطبيق بالضبط؟</summary>
        <div class="help-body">
          <ul>
            <li>ينسخ ملفات الفريم جينرشن جنب ملف تشغيل البورت — <strong>ما يعدّل ملفات اللعبة الأساسية ولا يحذف مجلدات اللعبة</strong>.</li>
            <li>يضبط ملف الإعدادات تلقائيًا حسب كرت الشاشة ونوع البورت (سلاسة أعلى حيث يدعم البورت ذلك، وحدود آمنة حيث يحتاج).</li>
            <li>يثبت ملفات التشغيل الناقصة فقط، <strong>ولا يستبدل أي ملف موجود أصلًا في جهازك</strong>.</li>
            <li>قبل أي تغيير يعمل نسخ احتياطي <span class="ltr"><code>.bak</code></span>، وعند التحديث ينقل النسخة القديمة كاملة إلى مجلد احتياطي بدل حذفها.</li>
            <li>عند وجود التعريب والمود منيو يصلح سلسلة التحميل بحيث يشتغل <strong>التعريب + المود منيو + الفريم جينرشن في نفس الوقت</strong>.</li>
            <li>التعريب ما يثبّته التطبيق من عنده — ثبّت تعريب معراب أو Odin بنفسك من مصدره الرسمي قبل التثبيت أو بعده، والتطبيق يحافظ على أي تعريب ومود منيو مكتشف ولا يحذفه.</li>
          </ul>
        </div>
      </details>

      <details class="help-item">
        <summary>المتطلبات قبل أن تبدأ</summary>
        <div class="help-body">
          <ul>
            <li><strong>أغلق اللعبة واللانشر تمامًا</strong> قبل التثبيت أو الحذف، وإلا راح تفشل العملية لأن الملفات مقفولة.</li>
            <li>اختر <strong>مجلد البورت الصحيح</strong>: مجلد اللعبة اللي فيه ملف التشغيل، أو مجلد <span class="ltr"><code>bin</code></span> داخله.</li>
            <li>التثبيت الأساسي <strong>ما يحتاج إنترنت</strong> — كل الملفات مدمجة داخل التطبيق، بس تحتاج مساحة لفك الضغط عن النسخة المحمّلة.</li>
            <li>التطبيق يعمل على <strong>ويندوز</strong> فقط، ويُشغّل من ملف واحد ولا يحتاج تثبيت أي برامج إضافية.</li>
          </ul>
        </div>
      </details>

      <details class="help-item">
        <summary>المشاكل الشائعة وحلولها</summary>
        <div class="help-body">
          <ul>
            <li><strong>زر الإدخال ما يفتح قائمة التطبيق:</strong> ادخل العالم أولًا (مو شاشة العنوان)، وسكّر أي قائمة مفتوحة قبلها لأنها قد تأخذ الكيبورد، ثم جرّب زر الإدخال. إذا استمرت المشكلة، أعد التثبيت من هذا التطبيق فوق تركيبك الحالي — بيصلح ملف السلسلة تلقائيًا بدون لمس التعريب.</li>
            <li><strong>قائمة المود منيو تظهر بطبقتين فوق بعض:</strong> سببها نسخة مكررة من لودر المود داخل مجلد السلسلة. الحل: أغلق اللعبة وأعد التثبيت من هنا (Install) فوق التركيب الحالي، وبيظهر لك تنبيه التشخيص إذا كانت المشكلة موجودة.</li>
            <li><strong>الفريم جينرشن ما يشتغل أو تطلع رسالة عن تهيئة الإخراج:</strong> غالبًا نقص في ملفات السلسلة. إعادة التثبيت تنسخ الناقص تلقائيًا من مجلد التطبيق الرئيسي.</li>
            <li><strong>اللعبة تكرش أو تطلع خطأ كرت شاشة بعد التثبيت:</strong> افتح قائمة التطبيق داخل اللعبة وخفّض مضاعف الفريم جينرشن أو طفّيه، وحدّث تعريف كرت الشاشة، وسكّر برامج التراكب (Overlays).</li>
            <li><strong>حركة متقطعة أو إحساس بطء رغم إن الـ FPS عالٍ:</strong> غالبًا تعارض بين محددات الإطارات. طفّي حد الإطارات من قائمة المود منيو، وطفّي مزامنة الإطارات (VSync) من إعدادات اللعبة، وخفّض مضاعف الفريم جينرشن وجرّب.</li>
            <li><strong>فشل التثبيت أو الحذف برسالة ملف مقفول:</strong> أغلق اللعبة واللانشر تمامًا ثم عاود المحاولة.</li>
            <li><strong>التعريب ما عاد يظهر:</strong> تأكد إن تثبيت التعريب (معراب أو Odin) اكتمل من مثبتّه الرسمي، ثم أعد تشغيل اللعبة؛ التطبيق يحفظ ملفات التعريب الموجودة ولا يفتح أي مثبت نيابة عنك.</li>
          </ul>
        </div>
      </details>
    </section>

    <footer class="footer">9yyv Generate يجهّز مجلد البورت المختار تلقائيًا، مع نسخ احتياطي قبل أي تغيير وبدون لمس ملفات اللعبة الأساسية.
      <div class="credit-ltr" dir="ltr">Discord: 9yyv • Instagram: zlsm</div>
    </footer>
  </main>

  <div class="modal-backdrop" id="confirmModal" hidden>
    <div class="modal" role="dialog" aria-modal="true">
      <h3 id="confirmTitle">تأكيد العملية</h3>
      <p id="confirmBody">—</p>
      <div class="modal-actions">
        <button id="cancelBtn" class="btn btn-light" type="button">إلغاء</button>
        <button id="confirmBtn" class="btn btn-dark" type="button">تأكيد</button>
      </div>
    </div>
  </div>

<script>
  const state = { detection: null, diagnosis: null, busy: false, confirmAction: "install", updateUrl: null };
  const $ = (id) => document.getElementById(id);
  const els = {
    pill: $("payloadPill"), payloadText: $("payloadText"), folderPath: $("folderPath"), pickCard: $("pickCard"), updateBanner: $("updateBanner"), updateText: $("updateText"), updateBtn: $("updateBtn"),
    detectBtn: $("detectBtn"), browseBtn: $("browseBtn"), detectCard: $("detectCard"),
    portPill: $("portPill"), exePath: $("exePath"), installDir: $("installDir"),
    cleanupGrid: $("cleanupGrid"), diagnosis: $("diagnosis"), installBtn: $("installBtn"), uninstallBtn: $("uninstallBtn"), progress: $("progress"),
    confirmTitle: $("confirmTitle"),
    log: $("log"), modal: $("confirmModal"), confirmBody: $("confirmBody"),
    cancelBtn: $("cancelBtn"), confirmBtn: $("confirmBtn"),
  };
  const api = () => (window.pywebview && window.pywebview.api) ? window.pywebview.api : null;

  function addLog(message) {
    const line = document.createElement("div");
    line.className = "log-line" + (/^Done|^Finished|تمت|^تم /.test(message) ? " success" : /^Error|خطأ/.test(message) ? " error" : "");
    line.textContent = message;
    els.log.appendChild(line);
    els.log.scrollTop = els.log.scrollHeight;
  }
  window.__addLog = addLog;

  function setBusy(busy) {
    state.busy = busy;
    els.browseBtn.disabled = busy || !api();
    els.detectBtn.disabled = busy || !api();
    els.installBtn.disabled = busy || !state.detection;
    els.uninstallBtn.disabled = busy || !state.detection;
    els.progress.classList.toggle("on", busy);
  }

  function renderCleanup(items) {
    els.cleanupGrid.innerHTML = "";
    for (const item of items || []) {
      const chip = document.createElement("div");
      chip.className = "chip" + (item.found ? " found" : "");
      const name = document.createElement("span"); name.className = "name"; name.textContent = item.name;
      const status = document.createElement("span"); status.className = "status";
      status.textContent = item.found ? "● ستُزال قبل التثبيت" : "○ غير موجود";
      chip.append(name, status);
      els.cleanupGrid.appendChild(chip);
    }
  }

  function renderDiagnosis(issues) {
    state.diagnosis = issues;
    els.diagnosis.innerHTML = "";
    const makeLine = (cls, text, detail) => {
      const div = document.createElement("div");
      div.className = "diag-line " + cls;
      const dot = document.createElement("span"); dot.className = "dot";
      const body = document.createElement("span"); body.textContent = text;
      if (detail) {
        const span = document.createElement("span"); span.className = "detail"; span.textContent = " — " + detail;
        body.appendChild(span);
      }
      div.append(dot, body);
      return div;
    };
    if (!issues) {
      els.diagnosis.appendChild(makeLine("", "جارٍ فحص الملفات بجانب ملف التشغيل…"));
    } else if (!issues.length) {
      els.diagnosis.appendChild(makeLine("ok", "✓ ما لقينا مشاكل — جاهز للتثبيت."));
    } else {
      for (const issue of issues) els.diagnosis.appendChild(makeLine(issue.severity, issue.title, issue.detail));
    }
  }

  async function refreshDiagnosis(exePath) {
    if (!api()) return;
    try {
      const result = await api().diagnose(exePath);
      if (result && result.ok) renderDiagnosis(result.issues);
    } catch (e) {}
  }

  function setStep(n) {
    for (let i = 1; i <= 3; i++) {
      const el = document.getElementById("stepChip" + i);
      if (!el) continue;
      el.classList.toggle("active", i === n);
      el.classList.toggle("done", i < n);
    }
  }

  function renderDetection(data) {
    state.detection = data;
    els.folderPath.value = data.selected_folder || data.install_dir;
    els.detectCard.hidden = false;
    els.detectCard.classList.remove("show-anim");
    void els.detectCard.offsetWidth;
    els.detectCard.classList.add("show-anim");
    els.portPill.textContent = "تم كشف البورت";
    setStep(2);
    els.exePath.textContent = data.exe_path;
    els.installDir.textContent = data.install_dir;
    renderCleanup(data.cleanup);
    state.diagnosis = null;
    renderDiagnosis(null);
    els.installBtn.disabled = false;
    els.uninstallBtn.disabled = false;
    els.installBtn.focus();
  }

  async function handleResult(result, cancelledMessage) {
    if (!result) { addLog(cancelledMessage || "أُلغي اختيار المجلد."); return; }
    if (!result.ok) {
      addLog("خطأ: " + result.error);
      els.folderPath.classList.add("invalid");
      setTimeout(() => els.folderPath.classList.remove("invalid"), 450);
      return;
    }
    renderDetection(result);
    await refreshDiagnosis(result.exe_path);
    addLog("تم كشف البورت بنجاح.");
    addLog("مجلد التثبيت: " + result.install_dir);
  }

  async function refreshPayload() {
    if (!api()) {
      els.payloadText.textContent = "يعمل كتطبيق سطح مكتب فقط";
      els.browseBtn.disabled = true;
      els.detectBtn.disabled = true;
      return false;
    }
    for (let attempt = 0; attempt < 20; attempt++) {
      try {
        const status = await api().get_payload_status();
        els.pill.classList.toggle("ready", !!status.ready);
        els.payloadText.textContent = status.ready ? "ملفات التطبيق جاهزة" : "ملفات التطبيق ناقصة";
        return true;
      } catch (e) {
        await new Promise((r) => setTimeout(r, 300));
      }
    }
    els.payloadText.textContent = "حالة الملفات غير معروفة";
    return false;
  }

  async function browse() {
    if (!api() || state.busy) return;
    setBusy(true); addLog("بانتظار اختيار المجلد…");
    try { await handleResult(await api().select_folder()); }
    catch (e) { addLog("خطأ: " + (e.message || e)); }
    finally { setBusy(false); }
  }
  els.browseBtn.addEventListener("click", browse);

  async function detectFromInput() {
    if (!api() || state.busy) return;
    const path = els.folderPath.value.trim();
    if (!path) { addLog("الصق مسار مجلد البورت أولًا، أو اضغط زر تصفح."); els.folderPath.focus(); return; }
    setBusy(true); addLog("جارٍ كشف البورت…");
    try { await handleResult(await api().detect_path(path)); }
    catch (e) { addLog("خطأ: " + (e.message || e)); }
    finally { setBusy(false); }
  }
  els.detectBtn.addEventListener("click", detectFromInput);
  els.folderPath.addEventListener("keydown", (e) => { if (e.key === "Enter") detectFromInput(); });

  // Drag & drop a folder from Explorer anywhere on the window.
  window.addEventListener("dragover", (e) => { e.preventDefault(); if (els.pickCard) els.pickCard.classList.add("pick-over"); });
  window.addEventListener("dragleave", () => { if (els.pickCard) els.pickCard.classList.remove("pick-over"); });
  window.addEventListener("drop", async (e) => {
    e.preventDefault();
    if (els.pickCard) els.pickCard.classList.remove("pick-over");
    let raw = e.dataTransfer.getData("text/uri-list") || e.dataTransfer.getData("text/plain") || "";
    let path = raw.split(/\r?\n/).map((s) => s.trim()).find(Boolean) || "";
    if (path.toLowerCase().startsWith("file://")) {
      try { path = decodeURIComponent(new URL(path).pathname); } catch (_) {}
      path = path.replace(/^\/([a-zA-Z]:)/, "$1").replace(/\//g, "\\");
    }
    if (!path || state.busy) return;
    els.folderPath.value = path;
    await detectFromInput();
  });

  function openConfirm() {
    if (!state.detection) return;
    state.confirmAction = "install";
    els.confirmTitle.textContent = "تأكيد التثبيت";
    els.confirmBtn.textContent = "تثبيت";
    let fixText = "ما لقينا مشاكل بجانب ملف التشغيل.";
    if (state.diagnosis && state.diagnosis.length) {
      const important = state.diagnosis.filter((i) => i.severity && i.severity !== "info");
      if (important.length) {
        const shown = important.slice(0, 8);
        fixText = "تنبيهات التشخيص (راح تُعالج تلقائيًا عند التثبيت):\n" + shown.map((i) => "- " + i.title).join("\n");
        if (important.length > shown.length) {
          fixText += "\n+ " + (important.length - shown.length) + " تنبيهات إضافية (التفاصيل في الخطوة 2)";
        }
      }
    }
    els.confirmBody.textContent =
      "راح تُثبّت ملفات التطبيق في:\n" + state.detection.install_dir + "\n\n" + fixText + "\n\nتأكد إن اللعبة مقفولة تمامًا، ثم أكمل؟";
    els.modal.hidden = false;
    els.confirmBtn.focus();
  }
  function openUninstall() {
    if (!state.detection || state.busy) return;
    state.confirmAction = "uninstall";
    els.confirmTitle.textContent = "إزالة التطبيق؟";
    els.confirmBtn.textContent = "إزالة";
    const scope = "ملفات التطبيق فقط بيتم حذفها. ملفات التعريب والمود منيو بتبقى مثل ما هي دائمًا.";
    els.confirmBody.textContent =
      "راح تُحذف الملفات من:\n" + state.detection.install_dir +
      "\n\nملفات التطبيق بجانب ملف التشغيل ومجلداتها ونسخ السلسلة التابعة لها بيتم حذفها.\n" +
      scope + "\nملفات اللعبة الأساسية نفسها ما راح تُلمس.\n\nتأكد إن اللعبة مقفولة تمامًا، ثم أكمل؟";
    els.modal.hidden = false;
    els.confirmBtn.focus();
  }
  function closeConfirm() { els.modal.hidden = true; }
  els.installBtn.addEventListener("click", openConfirm);
  els.uninstallBtn.addEventListener("click", openUninstall);
  els.cancelBtn.addEventListener("click", closeConfirm);
  els.confirmBtn.addEventListener("click", async () => {
    if (!api() || !state.detection || state.busy) return;
    const action = state.confirmAction || "install";
    closeConfirm();
    setBusy(true);
    setStep(3);
    addLog(action === "uninstall" ? "جارٍ إزالة التطبيق…" : "جارٍ التثبيت…");
    try {
      if (action === "uninstall") { await api().uninstall(state.detection.exe_path, false); }
      else {
        await api().install(state.detection.exe_path, "standard", null, null);
      }
    }
    catch (e) { addLog("خطأ: " + (e.message || e)); setBusy(false); }
  });
  els.modal.addEventListener("click", (e) => { if (e.target === els.modal) closeConfirm(); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeConfirm(); });

  window.__uninstallDone = (result) => {
    if (result && result.ok) {
      if (result.cleanup) renderCleanup(result.cleanup);
      if (result.diagnosis) renderDiagnosis(result.diagnosis.issues);
      addLog("تمت إزالة التطبيق من البورت.");
    } else {
      addLog("خطأ: " + ((result && result.error) || "فشلت الإزالة."));
    }
    setBusy(false);
  };

  window.__installDone = (result) => {
    if (result && result.ok) {
      if (result.cleanup) renderCleanup(result.cleanup);
      if (result.diagnosis) renderDiagnosis(result.diagnosis.issues);
      addLog("تمت العملية بنجاح.");
    } else {
      addLog("خطأ: " + ((result && result.error) || "فشل التثبيت."));
    }
    setBusy(false);
  };

  async function checkForUpdate() {
    try {
      const r = await api().check_update();
      if (r && r.update_available) {
        state.updateUrl = r.url;
        els.updateText.textContent = "يتوفر تحديث " + (r.latest || "") + " — افتح صفحة التحميل لتحديث التطبيق.";
        els.updateBanner.hidden = false;
        addLog("يتوفر تحديث جديد للتطبيق: " + (r.latest || ""));
      }
    } catch (_) {}
  }
  els.updateBtn.addEventListener("click", async () => {
    if (state.updateUrl && api()) await api().open_update_page(state.updateUrl);
  });

  const minBtn = $("minBtn"), closeBtn = $("closeBtn");
  if (minBtn) minBtn.addEventListener("click", () => { if (api()) api().minimize_window(); });
  if (closeBtn) closeBtn.addEventListener("click", () => { if (api()) api().close_window(); });

  let bridgeReady = false;
  async function initBridge() {
    if (bridgeReady || !api()) return false;
    setBusy(false);
    bridgeReady = await refreshPayload();
    if (bridgeReady) checkForUpdate();
    return bridgeReady;
  }
  window.addEventListener("pywebviewready", initBridge);
  let bridgeTries = 0;
  const bridgeTimer = setInterval(async () => {
    bridgeTries += 1;
    if ((await initBridge()) || bridgeTries > 50) clearInterval(bridgeTimer);
  }, 200);
</script>
</body>
</html>
"""


def main() -> None:
    if "--silent-install-whiskey" in sys.argv:
        args = sys.argv[1:]
        idx = args.index("--silent-install-whiskey")
        target = args[idx + 1] if idx + 1 < len(args) else ""
        engine_dir = Path(target).expanduser().resolve().parent if target else script_dir()
        log_path = engine_dir / "9yyv-inject.log"

        def silent_log(message: str) -> None:
            try:
                with log_path.open("a", encoding="utf-8") as handle:
                    handle.write(str(message) + "\n")
            except OSError:
                pass
            try:
                print(message, flush=True)
            except (UnicodeEncodeError, OSError):
                pass

        try:
            opts: dict[str, str] = {}
            j = idx + 2
            while j < len(args):
                if args[j] in ("--fg", "--generator", "--upscaler") and j + 1 < len(args):
                    opts[args[j]] = args[j + 1]
                    j += 2
                else:
                    j += 1
            install_whiskey_payload(
                resolve_payload_dir(),
                target,
                log=silent_log,
                fg_choice=opts.get("--fg"),
                fg_generator=opts.get("--generator"),
                upscaler_choice=opts.get("--upscaler"),
                settings_only="--settings-only" in args,
            )
            raise SystemExit(0)
        except SystemExit:
            raise
        except Exception as exc:
            silent_log(f"خطأ: {exc}")
            raise SystemExit(1)

    api = Api()
    window = webview.create_window(
        APP_TITLE,
        html=build_html(),
        width=960,
        height=640,
        resizable=False,
        frameless=True,
        easy_drag=True,
        background_color="#000000",
        text_select=False,
        js_api=api,
    )
    api._window = window

    def _black_title_bar() -> None:
        try:
            import ctypes

            hwnd = int(window.native.Handle.ToInt64())
            caption_color = ctypes.c_int(0x000000)
            text_color = ctypes.c_int(0xFFFFFF)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, 35, ctypes.byref(caption_color), ctypes.sizeof(caption_color)
            )
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, 36, ctypes.byref(text_color), ctypes.sizeof(text_color)
            )
        except Exception:
            pass

    try:
        window.events.loaded += _black_title_bar
    except Exception:
        pass

    webview.start(debug=bool(os.environ.get("NYYV_DEBUG")))


if __name__ == "__main__":
    main()
