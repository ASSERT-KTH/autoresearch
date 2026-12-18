"""`claude-code`: headless Claude Code (`claude -p --output-format json`) in the worktree.

Under bubblewrap (agent.sandbox, default true) the whole filesystem is read-only but the
worktree and the agent's own state directories; the held-out data is hidden (an empty file in
its place, in the worktree and in the study) and so is the study's `.git` (whose objects hold
that data too): the agent can neither edit the study outside its worktree nor look at the data
of the confirmation. The network stays up: the agent needs its API.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from functools import cache
from pathlib import Path
from typing import Any

from .. import _git
from .._config import Config
from . import AgentRun, _payload, last_json_object, register

STATE = (".claude", ".claude.json", ".cache", ".config", ".local/state", ".local/share", ".npm")


def agent_env() -> dict[str, str]:
    """`ar`'s environment without its own virtualenv: a `claude` that is a Python script (or
    runs one) must find its own interpreter first on PATH, not `ar`'s (uvx, uv tool, venvs)."""
    own = {str(Path(sys.executable).parent), str(Path(sys.prefix) / "bin")}
    env = {k: v for k, v in os.environ.items() if k not in ("VIRTUAL_ENV", "PYTHONHOME")}
    env["PATH"] = os.pathsep.join(p for p in env.get("PATH", "").split(os.pathsep)
                                  if p not in own)
    return env


@cache
def bwrap_problem() -> str | None:
    """Why bubblewrap cannot sandbox here, or None. Found is not enough: a kernel that forbids
    unprivileged user namespaces (AppArmor on Ubuntu 23.10 and later) makes it fail at start."""
    if not shutil.which("bwrap"):
        return "bwrap (bubblewrap) not found"
    try:
        r = subprocess.run(["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc",
                            "--unshare-pid", "true"], capture_output=True, text=True,
                           timeout=60, check=False)
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"bwrap cannot run: {e}"
    if r.returncode != 0:
        tail = (r.stderr.strip().splitlines() or [f"exit {r.returncode}"])[-1][:200]
        return f"bwrap cannot create its namespaces: {tail}"
    return None


USERNS_SYSCTL = Path("/proc/sys/kernel/apparmor_restrict_unprivileged_userns")
APPARMOR = Path("/etc/apparmor.d")


def bwrap_fix(sysctl: Path = USERNS_SYSCTL, apparmor: Path = APPARMOR) -> str:
    """The narrowest fix for `bwrap_problem`: where AppArmor forbids unprivileged user
    namespaces (Ubuntu 23.10 and later), a profile that lets bwrap alone create them."""
    exe = shutil.which("bwrap")
    if exe is None:
        return "install bubblewrap (it creates user namespaces: userns)"
    try:
        restricted = sysctl.read_text().strip() == "1"
    except OSError:
        restricted = False
    if not restricted:
        return "let bwrap create user namespaces (userns)"
    distro = apparmor / "bwrap-userns-restrict"  # Ubuntu 24.10 and later ship it
    if distro.is_file():
        return (f"AppArmor forbids unprivileged user namespaces (userns): load the distribution's "
                f"profile for bwrap: sudo apparmor_parser -r {distro}")
    profile = Path(__file__).parent.parent / "templates" / "apparmor-bwrap"
    where = "" if exe == "/usr/bin/bwrap" else f" (edit its path /usr/bin/bwrap to {exe})"
    return (f"AppArmor forbids unprivileged user namespaces (userns): let bwrap alone create them"
            f"{where}: sudo install -m644 {profile} {apparmor / 'bwrap'} && sudo apparmor_parser "
            f"-r {apparmor / 'bwrap'}; sysctl kernel.apparmor_restrict_unprivileged_userns=0 "
            "would lift the restriction for every program")


def transcripts_dir(study: Path) -> Path:
    base = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
    return base / "autoresearch" / study.resolve().name


def last_line(*texts: str) -> str:
    """The last line that says something, of the first text that has one: colour codes and
    blank lines (a CLI's trace often ends with a bare reset code) say nothing."""
    for text in texts:
        lines = [x.strip() for x in re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", text).splitlines()]
        if said := [x for x in lines if x]:
            return said[-1]
    return ""


def session_bus() -> Path:
    """The user's D-Bus session socket: the keyring (Secret Service) is reached through it."""
    return Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")) / "bus"


def sandbox(worktree: Path, hidden: list[Path], masked: list[Path], home: Path,
            writable: list[Path] | None = None, bus: bool = False) -> list[str]:
    argv = ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc",
            "--tmpfs", "/tmp", "--bind", str(worktree), str(worktree)]
    for p in [*(home / d for d in STATE), *(writable or [])]:
        if p.exists():
            argv += ["--bind", str(p), str(p)]
    if bus and (sock := session_bus()).exists():
        address = os.environ.get("DBUS_SESSION_BUS_ADDRESS", f"unix:path={sock}")
        argv += ["--bind", str(sock), str(sock), "--setenv", "DBUS_SESSION_BUS_ADDRESS", address]
    def visible(p: Path) -> bool:  # what lies under /tmp is gone, but for the worktree
        tmp = Path("/tmp")
        return p.exists() and (not p.is_relative_to(tmp) or p.is_relative_to(worktree))

    empty = worktree.parent / ".ar-empty"  # a regular file: a device is unreadable (nodev)
    empty.write_bytes(b"")
    for h in hidden:
        if visible(h):
            argv += ["--ro-bind", str(empty), str(h)]
    for m in masked:
        if visible(m):
            argv += ["--tmpfs", str(m)]
    # A .pyc cached from a same-size edit in the same second is stale: a live agent measured
    # three different edits as one score. No bytecode is written in the sandbox.
    argv += ["--setenv", "PYTHONDONTWRITEBYTECODE", "1"]
    return [*argv, "--die-with-parent", "--chdir", str(worktree), "--"]


class ClaudeCode:
    name = "claude-code"
    who = "claude"      # in the reason of a failed turn
    suffix = ".json"    # of the transcript (the agent's stdout)
    bus = False         # bind the session bus in the sandbox

    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self.binary = str(cfg.agent.get("binary", "claude"))
        self.args = [str(a) for a in cfg.agent.get("args", [])]
        self.sandboxed = bool(cfg.agent.get("sandbox", True))
        self.writable = [Path(os.path.expanduser(str(p))) for p in cfg.agent.get("writable", [])]

    def command(self, prompt: str) -> list[str]:
        return [self.binary, "-p", prompt, "--output-format", "json",
                "--dangerously-skip-permissions", *self.args]

    def stdin(self, prompt: str) -> str | None:
        """What the agent reads on its standard input (None: nothing, /dev/null)."""
        return None

    def text(self, stdout: str) -> str:
        """The agent's reply in its stdout, where its last JSON object is looked for."""
        try:
            return str(json.loads(stdout).get("result", ""))
        except (ValueError, AttributeError):
            return stdout

    def argv(self, worktree: Path, prompt: str) -> list[str]:
        cmd = self.command(prompt)
        if not self.sandboxed:
            return cmd
        if (why := bwrap_problem()) is not None:
            raise RuntimeError(f"agent.sandbox needs bubblewrap: {why}; or set sandbox = false")
        hidden = [*worktree.glob(self.cfg.holdout_glob), *self.cfg.root.glob(self.cfg.holdout_glob)]
        masked = _git.walls(self.cfg.root)
        return [*sandbox(worktree, hidden, masked, Path.home(), self.writable, self.bus), *cmd]

    def _exec(self, argv: list[str], cwd: Path, prompt: str,
              timeout: int) -> subprocess.CompletedProcess[str]:
        data = self.stdin(prompt)
        io: dict[str, Any] = {"stdin": subprocess.DEVNULL} if data is None else {"input": data}
        return subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=timeout,
                              check=False, env=agent_env(), **io)

    def probe(self, workspace: Path, timeout: int = 180) -> str | None:
        """One tiny turn, run exactly as an attempt is: why it fails, or None."""
        prompt = 'Reply with the JSON object {"summary": "probe"} only.'
        try:
            r = self._exec(self.argv(workspace, prompt), workspace, prompt, timeout)
        except (OSError, subprocess.TimeoutExpired) as e:
            return str(e)
        if r.returncode != 0:
            return f"exited {r.returncode}: {last_line(r.stderr, r.stdout)[:300]}"
        return None

    def run(self, worktree: Path, payload: dict[str, Any], timeout: int) -> AgentRun:
        prompt = _payload.prompt(payload)
        argv = self.argv(worktree, prompt)
        out_dir = transcripts_dir(self.cfg.root)
        out_dir.mkdir(parents=True, exist_ok=True)
        label = payload.get("label") or f"attempt-{payload['attempt']}"
        transcript = out_dir / f"{label}{self.suffix}"
        try:
            r = self._exec(argv, worktree, prompt, timeout)
        except subprocess.TimeoutExpired:
            return AgentRun(False, f"agent over {timeout} s", transcript=None)
        except OSError as e:
            return AgentRun(False, f"{argv[0]}: {e.strerror}")
        transcript.write_text(r.stdout)
        if r.returncode != 0:
            tail = last_line(r.stderr, r.stdout)[:200]
            return AgentRun(False, f"{self.who} exited {r.returncode}: {tail}",
                            transcript=str(transcript))
        reply = last_json_object(self.text(r.stdout)) or {}
        return AgentRun(True, "", reply, str(transcript))


@register("claude-code")
def _make(cfg: Config) -> ClaudeCode:
    return ClaudeCode(cfg)
