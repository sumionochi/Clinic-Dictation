"""Where the external tools live on macOS, Windows and Linux.

The sidecar needs Java (FHIR validator, veraPDF), Ghostscript with its sRGB ICC
profile (PDF/A) and the folder holding validator_cli.jar and veraPDF. Each can be
set explicitly by environment variable, which is how hospital IT points the app at
its own installs; otherwise the usual install locations of each platform and PATH
are searched.
"""

import glob
import os
import re
import shutil
import subprocess
import sys
from functools import cache
from pathlib import Path

APP_NAME = "clinic-dictation"
MIN_JAVA = 17
IS_WINDOWS = sys.platform == "win32"
IS_MAC = sys.platform == "darwin"


def app_data_dir() -> Path:
    """Electron's userData folder for this app on each platform."""
    if IS_WINDOWS:
        return Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")) / APP_NAME
    if IS_MAC:
        return Path.home() / "Library" / "Application Support" / APP_NAME
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / APP_NAME


def tools_dir() -> Path:
    if os.environ.get("CLINIC_TOOLS_DIR"):
        return Path(os.environ["CLINIC_TOOLS_DIR"])
    return app_data_dir() / "tools"


def _existing(patterns: list[str]) -> list[str]:
    """Paths matching any of the glob patterns, newest version first."""
    found: list[str] = []
    for pattern in patterns:
        found += sorted(glob.glob(pattern), reverse=True)
    return [p for p in found if Path(p).is_file()]


def _java_major(java: str) -> int | None:
    try:
        out = subprocess.run([java, "-version"], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r'version "(\d+)(?:\.(\d+))?', out.stderr + out.stdout)
    if not m:
        return None
    major = int(m.group(1))
    return int(m.group(2)) if major == 1 and m.group(2) else major  # "1.8" means Java 8


@cache
def find_java() -> str | None:
    """A Java runtime of at least version 17."""
    exe = "java.exe" if IS_WINDOWS else "java"
    explicit = [os.environ.get(v) for v in ("CLINIC_JAVA", "FHIR_VALIDATOR_JAVA")]
    candidates = [c for c in explicit if c]
    if os.environ.get("JAVA_HOME"):
        candidates.append(str(Path(os.environ["JAVA_HOME"]) / "bin" / exe))
    if IS_WINDOWS:
        roots = [os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("ProgramW6432", r"C:\Program Files")]
        for root in dict.fromkeys(roots):
            for vendor in ("Eclipse Adoptium", "Microsoft", "Java", "Zulu", "Amazon Corretto"):
                candidates += _existing([str(Path(root) / vendor / "*" / "bin" / exe)])
    elif IS_MAC:
        candidates += _existing(["/opt/homebrew/opt/openjdk@*/bin/java", "/opt/homebrew/opt/openjdk/bin/java",
                                 "/usr/local/opt/openjdk@*/bin/java",
                                 "/Library/Java/JavaVirtualMachines/*/Contents/Home/bin/java"])
    else:
        candidates += _existing(["/usr/lib/jvm/*/bin/java"])
    if on_path := shutil.which("java"):
        candidates.append(on_path)
    for java in dict.fromkeys(candidates):
        if Path(java).is_file() and (_java_major(java) or 0) >= MIN_JAVA:
            return java
    return None


def java_home(java: str) -> str:
    return str(Path(java).resolve().parent.parent)


@cache
def find_ghostscript() -> tuple[str, str] | None:
    """Ghostscript and its sRGB ICC profile, or None."""
    gs = os.environ.get("CLINIC_GS")
    if not gs:
        names = ["gswin64c", "gswin32c", "gs"] if IS_WINDOWS else ["gs"]
        gs = next((p for n in names if (p := shutil.which(n))), None)
    if not gs and IS_WINDOWS:
        root = os.environ.get("ProgramFiles", r"C:\Program Files")
        gs = next(iter(_existing([str(Path(root) / "gs" / "gs*" / "bin" / "gswin64c.exe")])), None)
    if not gs:
        gs = next(iter(_existing(["/opt/homebrew/bin/gs", "/usr/local/bin/gs", "/usr/bin/gs"])), None)
    if not gs:
        return None
    icc = os.environ.get("CLINIC_GS_ICC") or _find_icc(gs)
    return (gs, icc) if icc else None


def _find_icc(gs: str) -> str | None:
    prefix = Path(gs).resolve().parent.parent  # .../bin/gs -> ...
    patterns = [
        str(prefix / "iccprofiles" / "srgb.icc"),  # Windows: C:\Program Files\gs\gs10.x\iccprofiles
        str(prefix / "share" / "ghostscript" / "iccprofiles" / "srgb.icc"),  # Homebrew
        str(prefix / "share" / "ghostscript" / "*" / "iccprofiles" / "srgb.icc"),
        "/usr/share/ghostscript/*/iccprofiles/srgb.icc",  # Debian/Ubuntu, Fedora
        "/usr/share/ghostscript/iccprofiles/srgb.icc",
        "/usr/share/color/icc/ghostscript/srgb.icc",
        "/opt/homebrew/share/ghostscript/iccprofiles/srgb.icc",
        "/usr/local/share/ghostscript/iccprofiles/srgb.icc",
    ]
    return next(iter(_existing(patterns)), None)


def verapdf_path() -> Path:
    if os.environ.get("CLINIC_VERAPDF"):
        return Path(os.environ["CLINIC_VERAPDF"])
    return tools_dir() / "verapdf" / ("verapdf.bat" if IS_WINDOWS else "verapdf")


def validator_jar() -> Path:
    return Path(os.environ.get("FHIR_VALIDATOR_JAR") or tools_dir() / "validator_cli.jar")
