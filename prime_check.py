"""Check .mcdx files in a real Mathcad Prime (under Wine) via its automation API.

Prime opens a *temporary copy* of the file, recalculates it and saves it again.
The result tells whether Prime accepted the file, and the re-saved copy shows
how Prime normalizes what we wrote.

Configuration (environment variables, all optional):
  MCDX_WINE       Wine binary that runs Prime  (default /opt/wine-cachyos/bin/wine)
  WINEPREFIX      Prime's Wine prefix          (default ~/.local/share/wineprefixes/mathcad)
  MCDX_PRIME_DIR  Windows path of the Prime install dir
                  (default C:\\Program Files\\PTC\\Mathcad Prime 12.0.0.1)

The wrapper uses the Wine build that runs Prime, because two Wine builds
cannot share one wineserver.
"""

import copy
import json
import os
import shutil
import subprocess
import tempfile
import time
import zipfile
from dataclasses import dataclass
from typing import Dict, Optional

from lxml import etree

from mcdx_utils import WS_NS

HERE = os.path.dirname(os.path.abspath(__file__))
HARNESS_DIR = os.path.join(HERE, "prime_harness")
HARNESS_DLL = os.path.join(HARNESS_DIR, "bin", "Release", "net8.0-windows", "PrimeCheck.dll")


def _wine() -> str:
    return os.environ.get("MCDX_WINE", "/opt/wine-cachyos/bin/wine")


def _prefix() -> str:
    return os.environ.get("WINEPREFIX", os.path.expanduser("~/.local/share/wineprefixes/mathcad"))


def _dotnet_exe() -> str:
    return os.path.join(_prefix(), "drive_c", "Program Files", "dotnet", "dotnet.exe")


@dataclass
class PrimeResult:
    loaded: bool
    saved: bool
    error: Optional[str]
    stage: str
    resaved_path: Optional[str]
    seconds: float
    log: str


def prime_available() -> bool:
    """True if Wine, Prime's prefix and the .NET runtime in it are present."""
    return os.path.exists(_wine()) and os.path.isdir(_prefix()) and os.path.exists(_dotnet_exe())


def _prime_install_dir() -> str:
    """Linux path of Prime's install dir inside the prefix (from MCDX_PRIME_DIR)."""
    win = os.environ.get("MCDX_PRIME_DIR", r"C:\Program Files\PTC\Mathcad Prime 12.0.0.1")
    win = win.replace("/", "\\")
    if len(win) >= 2 and win[1] == ":":
        win = win[2:]
    parts = [p for p in win.split("\\") if p]
    return os.path.join(_prefix(), "drive_c", *parts)


def build_harness() -> str:
    """Build the C# harness if needed; returns the DLL path."""
    sources = [os.path.join(HARNESS_DIR, name) for name in ("Program.cs", "PrimeCheck.csproj")]
    dll_mtime = os.path.getmtime(HARNESS_DLL) if os.path.exists(HARNESS_DLL) else -1
    if any(os.path.getmtime(s) > dll_mtime for s in sources if os.path.exists(s)):
        subprocess.run(
            ["dotnet", "build", "-c", "Release", "-nologo", "-v", "q",
             f"-p:PrimeDir={_prime_install_dir()}"],
            cwd=HARNESS_DIR, check=True, capture_output=True, text=True,
        )
    return HARNESS_DLL


def _env() -> dict:
    env = dict(os.environ)
    env["WINEPREFIX"] = _prefix()
    env.setdefault("WINEDEBUG", "-all")
    return env


def _winepath(path: str) -> str:
    """Windows path for a Linux path inside Prime's prefix.

    Uses the prefix's Z: drive when it maps to "/" (Wine's default), and
    winepath otherwise; winepath itself occasionally segfaults, so it is
    retried once.
    """
    path = os.path.abspath(path)
    z_drive = os.path.join(_prefix(), "dosdevices", "z:")
    if os.path.islink(z_drive) and os.path.realpath(z_drive) == "/":
        return "Z:" + path.replace("/", "\\")
    winepath = os.path.join(os.path.dirname(_wine()), "winepath")
    for attempt in range(2):
        out = subprocess.run([winepath, "-w", path], env=_env(), stdin=subprocess.DEVNULL,
                             capture_output=True, text=True)
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.strip()
    raise RuntimeError(f"winepath failed for {path}: {out.stderr.strip()}")


def _parse_report(output: str) -> Optional[dict]:
    """The harness's JSON line, if it printed one."""
    for line in reversed(output.splitlines()):
        line = line.strip()
        start = line.find("{")
        if start != -1 and line.endswith("}"):
            try:
                return json.loads(line[start:])
            except json.JSONDecodeError:
                continue
    return None


def check_in_prime(mcdx_path: str, timeout: float = 900, keep_dir: Optional[str] = None) -> PrimeResult:
    """Open a copy of ``mcdx_path`` in Prime, recalculate, save it as a new file.

    The re-saved copy is written to ``keep_dir`` (or a fresh temp dir, which is
    kept) and returned as ``resaved_path``.
    """
    dll = build_harness()
    work = keep_dir or tempfile.mkdtemp(prefix="mcdx-prime-")
    os.makedirs(work, exist_ok=True)
    src = os.path.join(work, "input.mcdx")
    dst = os.path.join(work, "prime-resaved.mcdx")
    shutil.copyfile(mcdx_path, src)
    if os.path.exists(dst):
        os.remove(dst)

    cmd = [_wine(), _dotnet_exe(), _winepath(dll), _winepath(src), _winepath(dst)]
    start = time.monotonic()
    log = ""
    report = None
    # stdin is /dev/null: Wine segfaults at startup when it inherits a pipe as
    # stdin (e.g. inside an MCP server or a heredoc-fed script). One retry
    # covers any other transient start-up failure.
    for attempt in range(2):
        try:
            proc = subprocess.run(cmd, env=_env(), stdin=subprocess.DEVNULL, capture_output=True,
                                  text=True, timeout=timeout)
        except subprocess.TimeoutExpired as e:
            log += f"timeout after {timeout}s\n{e.stdout or ''}{e.stderr or ''}"
            return PrimeResult(False, False, "timeout", "timeout", None, time.monotonic() - start, log)
        log += f"[attempt {attempt + 1}, exit {proc.returncode}]\n{proc.stdout}{proc.stderr}"
        report = _parse_report(proc.stdout + proc.stderr)
        if report is not None:
            break
        time.sleep(2)
    seconds = time.monotonic() - start
    if report is None:
        return PrimeResult(False, False, "no result from harness", "harness", None, seconds, log)
    resaved = dst if os.path.exists(dst) else None
    return PrimeResult(
        bool(report.get("loaded")), bool(report.get("saved")), report.get("error"),
        report.get("stage", ""), resaved, seconds, log,
    )


@dataclass
class ReloadResult:
    reloaded: bool
    was_open: bool
    modified: bool
    error: Optional[str]
    stage: str
    seconds: float
    log: str


def reload_in_prime(mcdx_path: str, force: bool = False, timeout: float = 120) -> ReloadResult:
    """Reload an open worksheet from disk in the running Mathcad Prime.

    If the worksheet is open, its in-memory copy is closed first. Unsaved
    changes are refused unless ``force=True`` (then they are discarded).
    """
    dll = build_harness()
    input_path = os.path.abspath(mcdx_path)
    cmd = [_wine(), _dotnet_exe(), _winepath(dll), "reload", _winepath(input_path)]
    if force:
        cmd.append("force")
    start = time.monotonic()
    log = ""
    report = None
    for attempt in range(2):
        try:
            proc = subprocess.run(cmd, env=_env(), stdin=subprocess.DEVNULL, capture_output=True,
                                  text=True, timeout=timeout)
        except subprocess.TimeoutExpired as e:
            log += f"timeout after {timeout}s\n{e.stdout or ''}{e.stderr or ''}"
            return ReloadResult(False, False, False, "timeout", "timeout", time.monotonic() - start, log)
        log += f"[attempt {attempt + 1}, exit {proc.returncode}]\n{proc.stdout}{proc.stderr}"
        report = _parse_report(proc.stdout + proc.stderr)
        if report is not None:
            break
        time.sleep(2)
    seconds = time.monotonic() - start
    if report is None:
        return ReloadResult(False, False, False, "no result from harness", "harness", seconds, log)
    return ReloadResult(
        bool(report.get("reloaded")), bool(report.get("was_open")), bool(report.get("modified")),
        report.get("error"), report.get("stage", ""), seconds, log,
    )


def export_in_prime(mcdx_path: str, out_path: str, timeout: float = 900) -> PrimeResult:
    """Open a temporary copy of ``mcdx_path`` in Prime, recalculate and save it
    to ``out_path`` via SaveAs (format follows the extension: .mcdx or .xps)."""
    dll = build_harness()
    work = tempfile.mkdtemp(prefix="mcdx-export-")
    src = os.path.join(work, "input.mcdx")
    shutil.copyfile(mcdx_path, src)
    out_path = os.path.abspath(out_path)
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    if os.path.exists(out_path):
        os.remove(out_path)

    cmd = [_wine(), _dotnet_exe(), _winepath(dll), _winepath(src), _winepath(out_path)]
    start = time.monotonic()
    log = ""
    report = None
    for attempt in range(2):
        try:
            proc = subprocess.run(cmd, env=_env(), stdin=subprocess.DEVNULL, capture_output=True,
                                  text=True, timeout=timeout)
        except subprocess.TimeoutExpired as e:
            log += f"timeout after {timeout}s\n{e.stdout or ''}{e.stderr or ''}"
            shutil.rmtree(work, ignore_errors=True)
            return PrimeResult(False, False, "timeout", "timeout", None, time.monotonic() - start, log)
        log += f"[attempt {attempt + 1}, exit {proc.returncode}]\n{proc.stdout}{proc.stderr}"
        report = _parse_report(proc.stdout + proc.stderr)
        if report is not None:
            break
        time.sleep(2)
    seconds = time.monotonic() - start
    shutil.rmtree(work, ignore_errors=True)
    if report is None:
        return PrimeResult(False, False, "no result from harness", "harness", None, seconds, log)
    saved_path = out_path if os.path.exists(out_path) else None
    return PrimeResult(
        bool(report.get("loaded")), bool(report.get("saved")), report.get("error"),
        report.get("stage", ""), saved_path, seconds, log,
    )


def math_by_region(mcdx_path: str) -> Dict[str, bytes]:
    """Canonical XML of each region's math content, by region-id.

    Layout attributes and ids that Prime regenerates are left out, so two files
    with the same math compare equal even if Prime re-laid them out.
    """
    with zipfile.ZipFile(mcdx_path) as z:
        root = etree.fromstring(z.read("mathcad/worksheet.xml"))
    result = {}
    for region in root.iter(f"{{{WS_NS}}}region"):
        math = region.find(f"{{{WS_NS}}}math")
        if math is not None and len(math):
            result[region.get("region-id")] = etree.tostring(
                copy.deepcopy(math[0]), method="c14n", exclusive=True
            )
    return result
