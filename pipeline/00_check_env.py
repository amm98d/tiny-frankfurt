"""Check that the local machine has everything the pipeline needs.

Read-only: writes nothing, so --force / --tiles / --district do not apply.
Exit code 0 if all required checks pass, else 1.
"""
from __future__ import annotations

import importlib
import shutil
import subprocess
import sys
from pathlib import Path

MIN_PYTHON = (3, 11)
# import name -> pip name (from requirements.txt)
PACKAGES = {
    "yaml": "pyyaml",
    "pyvips": "pyvips[binary]",
    "requests": "requests",
    "numpy": "numpy",
    "PIL": "pillow",
    "pyproj": "pyproj",
}
BLENDER_GLOB = "Blender Foundation/Blender */blender.exe"


def run(cmd: list[str]) -> str | None:
    """Return the first output line of cmd, or None if it fails."""
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=True)
    except (OSError, subprocess.SubprocessError):
        return None
    text = (out.stdout or out.stderr).strip()
    return text.splitlines()[0] if text else ""


def find_blender() -> str | None:
    """Blender on PATH, else the newest default Windows install."""
    if exe := shutil.which("blender"):
        return exe
    for root in (Path("C:/Program Files"), Path.home() / "AppData/Local/Programs"):
        hits = sorted(root.glob(BLENDER_GLOB))
        if hits:
            return str(hits[-1])
    return None


def check_python() -> tuple[bool, str]:
    v = sys.version_info
    return v >= MIN_PYTHON, f"{v.major}.{v.minor}.{v.micro} ({sys.executable})"


def check_venv() -> tuple[bool, str]:
    active = sys.prefix != sys.base_prefix
    return active, sys.prefix if active else "running on main Python, not .venv"


def check_packages() -> tuple[bool, str]:
    missing = []
    for mod, pip_name in PACKAGES.items():
        try:
            importlib.import_module(mod)
        except Exception:  # pyvips raises OSError if libvips is missing
            missing.append(pip_name)
    if missing:
        return False, "missing: " + ", ".join(missing)
    return True, "all of requirements.txt"


def check_pyvips() -> tuple[bool, str]:
    try:
        import pyvips
    except Exception as e:
        return False, str(e).splitlines()[0]
    return True, f"libvips {pyvips.version(0)}.{pyvips.version(1)}.{pyvips.version(2)}"


def check_blender() -> tuple[bool, str]:
    exe = find_blender()
    if not exe:
        return False, "not found on PATH or in Program Files"
    ver = run([exe, "--version"])
    return ver is not None, f"{ver} ({exe})"


def check_cmd(cmd: list[str]) -> tuple[bool, str]:
    out = run(cmd)
    return out is not None, out or "not found"


CHECKS = [
    ("Python >= 3.11", check_python, "winget install Python.Python.3.12"),
    ("venv active", check_venv, "use .venv/Scripts/python (see INIT.md Setup)"),
    ("Python packages", check_packages, "python -m pip install -r requirements.txt"),
    ("pyvips / libvips", check_pyvips, 'python -m pip install "pyvips[binary]"'),
    ("Blender", check_blender, "winget install BlenderFoundation.Blender"),
    ("git", lambda: check_cmd(["git", "--version"]), "winget install Git.Git"),
    ("nvidia-smi (GPU)", lambda: check_cmd(["nvidia-smi", "-L"]), "install the NVIDIA driver: https://www.nvidia.com/drivers"),
]


def main() -> int:
    ok_all = True
    for name, fn, hint in CHECKS:
        ok, info = fn()
        ok_all &= ok
        print(f"[{'OK ' if ok else 'FAIL'}] {name:<18} {info}")
        if not ok:
            print(f"       fix: {hint}")
    print("\nAll green." if ok_all else "\nSome checks failed, see 'fix' lines above.")
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main())
