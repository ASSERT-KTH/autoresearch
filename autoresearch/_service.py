"""`ar service`: `ar forever` as a systemd user service, restarted when it fails.

    ar service install     write the unit, enable and start it
    ar service print       the unit, on stdout (on hosts without systemd, run its ExecStart)
    ar service status      active, inactive or failed
    ar service uninstall   stop, disable and remove it
"""

from __future__ import annotations

import hashlib
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path


def name(root: Path) -> str:
    root = root.resolve()
    return f"autoresearch-{root.name}-{hashlib.sha256(str(root).encode()).hexdigest()[:8]}"


def ar_executable() -> str:
    here = Path(sys.executable).parent / "ar"
    return str(here) if here.exists() else (shutil.which("ar") or "ar")


def unit(root: Path) -> str:
    root = root.resolve()
    start = shlex.join([ar_executable(), "--root", str(root), "forever"])
    return (
        "[Unit]\n"
        f"Description=autoresearch: ar forever in {root}\n"
        "After=network-online.target\n\n"
        "[Service]\n"
        "Type=simple\n"
        f"WorkingDirectory={root}\n"
        f"ExecStart={start}\n"
        f"Environment=PATH={os.environ.get('PATH', '/usr/bin:/bin')}\n"
        "Restart=on-failure\n"
        "RestartSec=900\n"
        "RestartPreventExitStatus=1 2 4\n\n"
        "[Install]\n"
        "WantedBy=default.target\n")


def path(root: Path) -> Path:
    base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / "systemd" / "user" / f"{name(root)}.service"


def _systemctl(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True,
                          check=False)


def install(root: Path) -> str:
    if not shutil.which("systemctl"):
        raise RuntimeError("no systemctl here: run the ExecStart of `ar service print` "
                           "under your own supervisor")
    p = path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(unit(root))
    for args in (("daemon-reload",), ("enable", "--now", p.name)):
        r = _systemctl(*args)
        if r.returncode != 0:
            raise RuntimeError(f"systemctl --user {' '.join(args)}: {r.stderr.strip()}")
    return p.name


def status(root: Path) -> str:
    return _systemctl("is-active", path(root).name).stdout.strip() or "unknown"


def uninstall(root: Path) -> None:
    p = path(root)
    if p.exists():
        _systemctl("disable", "--now", p.name)
        p.unlink()
        _systemctl("daemon-reload")
