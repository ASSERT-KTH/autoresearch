"""`autoresearch.toml` (schema autoresearch-v1), loaded, validated and given its defaults."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from fnmatch import fnmatch
from pathlib import Path, PurePosixPath
from typing import Any

from . import _git
from ._schema import url, validate

NAME = "autoresearch.toml"
# Paths `ar` owns in a study (relative to its root): an attempt never changes them, whatever
# the surface says.
OWNED = ("autoresearch.toml", "osaudit.toml", "REPORT.md", "experiments/ar_*.py", "ar/*",
         "explore/*", "prereg/*", "results/*", "ideas/*", "arms/*", "lit/*", "claims/*")


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Config:
    root: Path
    raw: dict[str, Any]
    prefix: str = ""  # the study's directory in its repository: "" at the top, else "a/b/"

    @property
    def attempts_ref(self) -> str:
        """Where attempt n's commit is kept: `<attempts_ref>/<n>`, one namespace per study."""
        return f"refs/ar/{self.prefix}attempts"

    @property
    def metric(self) -> str:
        return str(self.raw["objective"]["metric"])

    @property
    def direction(self) -> str:
        return str(self.raw["objective"]["direction"])

    @property
    def min_delta(self) -> float:
        return float(self.raw["objective"]["min_delta"])

    @property
    def mutable(self) -> list[str]:
        return list(self.raw["surface"]["mutable"])

    @property
    def frozen(self) -> list[str]:
        return list(self.raw["surface"]["frozen"])

    @property
    def command(self) -> list[str]:
        return list(self.raw["run"]["command"])

    def run(self, key: str) -> int:
        defaults = {"seeds_per_attempt": 1, "noise_seeds": 5, "confirm_seeds": 10}
        return int(self.raw["run"].get(key, defaults[key]))

    @property
    def run_sandbox(self) -> bool:
        """Every run under bubblewrap, out of sight of the study and its held-out data."""
        return bool(self.raw["run"].get("sandbox", True))

    @property
    def run_share(self) -> list[str]:
        """What a sandboxed run keeps (run.sandbox_share): "net", "dbus"; unset, the network
        only: the session bus reaches systemd, which starts a process outside the sandbox."""
        return [str(x) for x in self.raw["run"].get("sandbox_share", ["net"])]

    @property
    def remote(self) -> dict[str, str] | None:
        """[run.remote]: host, workdir, launch; None when runs are local."""
        r = self.raw["run"].get("remote")
        if r is None:
            return None
        return {"host": str(r["host"]), "workdir": str(r.get("workdir", "ar-runs")),
                "launch": str(r.get("launch", ""))}

    @property
    def run_seconds(self) -> int:
        return int(self.raw["budget"]["run_seconds"])

    @property
    def iterations(self) -> int:
        return int(self.raw["budget"]["iterations"])

    @property
    def plateau(self) -> int | None:
        p = self.raw["budget"].get("plateau")
        return int(p) if p is not None else None

    @property
    def explore(self) -> str:
        return str(self.raw["data"]["explore"])

    @property
    def confirm(self) -> str:
        """The held-out data of round 0 (`confirm_of(k)` for round k)."""
        return self.confirm_of(0)

    def confirm_of(self, k: int) -> str:
        return str(self.raw["data"]["confirm"]).replace("{round}", str(k))

    @property
    def rounds(self) -> bool:
        """True when every round gets fresh held-out data (`{round}` in data.confirm)."""
        return "{round}" in str(self.raw["data"]["confirm"])

    @property
    def holdout_glob(self) -> str:
        return str(self.raw["data"]["confirm"]).replace("{round}", "*")

    @property
    def holdout_command(self) -> list[str] | None:
        c = self.raw["data"].get("holdout_command")
        return list(c) if c else None

    @property
    def agent(self) -> dict[str, Any]:
        return dict(self.raw["agent"])

    @property
    def novelty(self) -> dict[str, Any] | None:
        """The `[novelty]` table: ideas are launched only once their claim survives a precheck
        that `ar` verified. None: ideas are launched as proposed."""
        n = self.raw.get("novelty")
        if n is None:
            return None
        return {"min_papers": 3, "fresh_days": 7, "tries": 2, "max_vets": 3, "per_round": 3,
                "search": [], **n}

    @property
    def discovery(self) -> dict[str, Any]:
        """The `[discovery]` table: how many child ideas a phenomenon opens, and the idea folder
        of another project the vetted ones are exported to (None: kept here only)."""
        return {"children": 3, "export": None, **self.raw.get("discovery", {})}

    def reader(self) -> Config:
        """This configuration with the novelty reader as its agent (unset keys from [agent])."""
        assert self.novelty is not None
        raw = {**self.raw, "agent": {**self.raw["agent"], **self.novelty.get("reader", {})}}
        return Config(self.root, raw, self.prefix)

    @property
    def branch(self) -> str | None:
        """The study's branch (git.branch); None: whichever is checked out."""
        b = self.raw.get("git", {}).get("branch")
        return str(b) if b else None

    @property
    def merge_into(self) -> str | None:
        """The branch of origin each round is merged into (git.merge_into); None: none."""
        m = self.raw.get("git", {}).get("merge_into")
        return str(m) if m else None

    @property
    def controls(self) -> list[dict[str, Any]]:
        """[[controls]]: metrics the run also prints, each to stay within expect ± tolerance."""
        return [dict(c) for c in self.raw.get("controls", [])]

    @property
    def guard(self) -> list[str] | None:
        g = self.raw.get("guard")
        return list(g["command"]) if g else None

    @property
    def alpha(self) -> float:
        """The false discovery rate of the study (with fdr = "none": each test's level)."""
        return float(self.raw.get("confirm", {}).get("alpha", 0.05))

    @property
    def fdr(self) -> str:
        return str(self.raw.get("confirm", {}).get("fdr", "lord++"))

    @property
    def w0(self) -> float:
        return float(self.raw.get("confirm", {}).get("w0", self.alpha / 2))

    def is_mutable(self, path: str) -> bool:
        return any(fnmatch(path, g) for g in self.mutable) and not self.is_protected(path)

    def is_protected(self, path: str) -> bool:
        return any(fnmatch(path, g) for g in (*self.frozen, *OWNED))


def load(root: Path) -> Config:
    path = root / NAME
    try:
        raw = tomllib.loads(path.read_text())
    except OSError as e:
        raise ConfigError(f"{path}: {e.strerror}") from e
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path}: {e}") from e
    if raw.get("schema") != url("autoresearch-v1"):
        raise ConfigError(f'{path}:1: schema must be "{url("autoresearch-v1")}"')
    problems = validate(raw, "autoresearch-v1")
    if problems:
        raise ConfigError(f"{path}: " + "; ".join(problems))
    cfg = Config(root.resolve(), raw, _git.prefix(root))
    for where, paths in (("surface.mutable", cfg.mutable), ("surface.frozen", cfg.frozen),
                         ("data", [str(raw["data"]["explore"]), str(raw["data"]["confirm"])])):
        out = [x for x in paths
               if PurePosixPath(x).is_absolute() or ".." in PurePosixPath(x).parts]
        if out:
            raise ConfigError(f"{path}: {where}: {', '.join(out)} not in the study: paths are "
                              "relative to the directory of autoresearch.toml and stay in it")
    if cfg.merge_into and cfg.merge_into == cfg.branch:
        raise ConfigError(f"{path}: git.merge_into is git.branch: the study needs a branch of "
                          "its own, merged into the other")
    if cfg.prefix and not _git.ref_ok(f"{cfg.attempts_ref}/0"):
        raise ConfigError(f"{path}: the study's directory {cfg.prefix} cannot name a git ref "
                          f"({cfg.attempts_ref}): rename it")
    if cfg.rounds and not cfg.holdout_command:
        raise ConfigError(f"{path}: data.confirm has {{round}}: declare data.holdout_command, "
                          "which writes the held-out data of each round")
    if not (root / cfg.explore).is_file():
        raise ConfigError(f"{path}: data file {cfg.explore} does not exist")
    if not cfg.rounds and not (root / cfg.confirm).is_file():
        raise ConfigError(f"{path}: data file {cfg.confirm} does not exist")
    if cfg.explore == cfg.confirm:
        raise ConfigError(f"{path}: data.explore and data.confirm are the same file")
    if not cfg.is_protected(cfg.confirm) or not cfg.is_protected(cfg.explore):
        raise ConfigError(f"{path}: data.explore and data.confirm must be in surface.frozen")
    if "sandbox_share" in cfg.raw["run"] and not cfg.run_sandbox:
        raise ConfigError(f"{path}: run.sandbox_share names what a sandboxed run keeps: it "
                          "needs run.sandbox = true")
    names = [str(c["name"]) for c in cfg.controls]
    if len(set(names)) < len(names):
        raise ConfigError(f"{path}: two [[controls]] have the same name")
    if any(c["metric"] == cfg.metric for c in cfg.controls):
        raise ConfigError(f"{path}: a control's metric is objective.metric: a control is "
                          "another number the run prints")
    joined = " ".join(cfg.command)
    if "{seed}" not in joined or "{data}" not in joined:
        raise ConfigError(f"{path}: run.command must contain {{seed}} and {{data}}")
    return cfg
