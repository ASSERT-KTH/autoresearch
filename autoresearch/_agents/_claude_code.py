"""`claude-code`: headless Claude Code (`claude -p --output-format json`) in the worktree.

Under bubblewrap (agent.sandbox, default true) the whole filesystem is read-only but the
worktree and the agent's own state directories; the held-out data is hidden (an empty file in
its place, in the worktree and in the study) and so is the study's `.git` (whose objects hold
that data too): the agent can neither edit the study outside its worktree nor look at the data
of the confirmation. The network stays up: the agent needs its API.

The user's session is out of reach too: /run (the session bus, and through it systemd, which
starts processes outside any sandbox; docker; the ssh and gpg agents), ~/.ssh, ~/.gnupg and
every socket an environment variable names. A socket on a read-only mount still accepts
connections, so a read-only view of / alone would leave all of them open. An agent CLI that
reads its API keys from the keyring gets the keys `agent.secrets` names, and only those.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import sys
from functools import cache
from pathlib import Path
from typing import Any

from .. import _git
from .._config import Config
from . import AgentRun, _payload, last_json_object, register

STATE = (".claude", ".claude.json", ".cache", ".config", ".local/state", ".local/share", ".npm")
PRIVATE = (".ssh", ".gnupg")  # keys, and the sockets of their agents
KEYS = "/tmp/.ar-keys"        # in the sandbox: the keys of agent.secrets and a keyring serving them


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


class MissingKey(LookupError):
    """A key agent.secrets names is not in the keyring."""


def handover(secrets: list[tuple[str, str]]) -> int:
    """The keys `secrets` names, read from the keyring here, outside the sandbox, in a memfd
    that bubblewrap copies into it: never in argv, the environment or a file on disk."""
    import keyring  # the Secret Service, over the session bus the sandbox does not get

    if "DBUS_SESSION_BUS_ADDRESS" not in os.environ:  # cron gives no bus address
        os.environ["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path=/run/user/{os.getuid()}/bus"
    keys = []
    for service, name in secrets:
        if (value := keyring.get_password(service, name)) is None:
            raise MissingKey(f"agent.secrets: no key {service}/{name} in the keyring")
        keys.append([service, name, value])
    fd = os.memfd_create("ar-keys")
    with open(fd, "wb", closefd=False) as f:
        f.write(json.dumps(keys).encode())
    os.lseek(fd, 0, os.SEEK_SET)
    return fd


def private(home: Path) -> list[str]:
    """bubblewrap arguments hiding the user's session: /run, ~/.ssh, ~/.gnupg, and every
    socket an environment variable names (/dev/null in its place)."""
    argv = ["--tmpfs", "/run"]
    resolv = Path("/etc/resolv.conf").resolve()  # systemd-resolved keeps it in /run
    if resolv.is_relative_to("/run") and resolv.exists():
        argv += ["--ro-bind", str(resolv.parent), str(resolv.parent)]
    gone = [Path("/run"), Path("/tmp")]
    for d in PRIVATE:
        if (home / d).is_dir():
            argv += ["--tmpfs", str(home / d)]
            gone.append((home / d).resolve())
    for value in sorted(set(os.environ.values())):
        p = Path(value.removeprefix("unix:path=").removeprefix("unix://").split(",")[0])
        if not p.is_absolute():
            continue
        try:
            p = p.resolve(strict=True)
            sock = stat.S_ISSOCK(p.stat().st_mode)
        except (OSError, ValueError, RuntimeError):
            continue
        if sock and not any(p.is_relative_to(g) for g in gone):
            argv += ["--ro-bind", "/dev/null", str(p)]
    return argv


def sandbox(worktree: Path, hidden: list[Path], masked: list[Path], home: Path,
            writable: list[Path] | None = None, keys: int | None = None) -> list[str]:
    """bubblewrap arguments; `keys`: a file descriptor holding the keys of agent.secrets."""
    argv = ["bwrap", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc",
            "--tmpfs", "/tmp", "--bind", str(worktree), str(worktree)]
    for p in [*(home / d for d in STATE), *(writable or [])]:
        if p.exists():
            argv += ["--bind", str(p), str(p)]
    argv += private(home)
    if keys is not None:
        module = Path(__file__).with_name("_sandbox_keyring.py")
        path = os.pathsep.join(p for p in (KEYS, os.environ.get("PYTHONPATH")) if p)
        argv += ["--dir", KEYS, "--ro-bind", str(module), f"{KEYS}/ar_sandbox_keyring.py",
                 "--perms", "0400", "--file", str(keys), f"{KEYS}/keys.json",
                 "--setenv", "PYTHON_KEYRING_BACKEND", "ar_sandbox_keyring.Keyring",
                 "--setenv", "PYTHONPATH", path]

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

    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self.binary = str(cfg.agent.get("binary", "claude"))
        self.args = [str(a) for a in cfg.agent.get("args", [])]
        self.sandboxed = bool(cfg.agent.get("sandbox", True))
        self.writable = [Path(os.path.expanduser(str(p))) for p in cfg.agent.get("writable", [])]
        self.secrets = [(str(s), str(n)) for s, n in cfg.agent.get("secrets", [])]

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

    def argv(self, worktree: Path, prompt: str, keys: int | None = None) -> list[str]:
        cmd = self.command(prompt)
        if not self.sandboxed:
            return cmd
        if (why := bwrap_problem()) is not None:
            raise RuntimeError(f"agent.sandbox needs bubblewrap: {why}; or set sandbox = false")
        hidden = [*worktree.glob(self.cfg.holdout_glob), *self.cfg.root.glob(self.cfg.holdout_glob)]
        masked = _git.walls(self.cfg.root)
        return [*sandbox(worktree, hidden, masked, Path.home(), self.writable, keys), *cmd]

    def _exec(self, cwd: Path, prompt: str, timeout: int) -> subprocess.CompletedProcess[str]:
        data = self.stdin(prompt)
        io: dict[str, Any] = {"stdin": subprocess.DEVNULL} if data is None else {"input": data}
        keys = handover(self.secrets) if self.sandboxed and self.secrets else None
        try:
            return subprocess.run(self.argv(cwd, prompt, keys), cwd=cwd, capture_output=True,
                                  text=True, timeout=timeout, check=False, env=agent_env(),
                                  pass_fds=() if keys is None else (keys,), **io)
        finally:
            if keys is not None:
                os.close(keys)

    def probe(self, workspace: Path, timeout: int = 180) -> str | None:
        """One tiny turn, run exactly as an attempt is: why it fails, or None."""
        prompt = 'Reply with the JSON object {"summary": "probe"} only.'
        try:
            r = self._exec(workspace, prompt, timeout)
        except (OSError, subprocess.TimeoutExpired, MissingKey) as e:
            return str(e)
        if r.returncode != 0:
            return f"exited {r.returncode}: {last_line(r.stderr, r.stdout)[:300]}"
        return None

    def run(self, worktree: Path, payload: dict[str, Any], timeout: int) -> AgentRun:
        prompt = _payload.prompt(payload)
        out_dir = transcripts_dir(self.cfg.root)
        out_dir.mkdir(parents=True, exist_ok=True)
        label = payload.get("label") or f"attempt-{payload['attempt']}"
        transcript = out_dir / f"{label}{self.suffix}"
        try:
            r = self._exec(worktree, prompt, timeout)
        except subprocess.TimeoutExpired:
            return AgentRun(False, f"agent over {timeout} s", transcript=None)
        except MissingKey as e:
            return AgentRun(False, str(e))
        except OSError as e:
            exe = "bwrap" if self.sandboxed else self.command(prompt)[0]
            return AgentRun(False, f"{exe}: {e.strerror}")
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
