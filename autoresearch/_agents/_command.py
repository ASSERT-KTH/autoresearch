"""`command`: any coding-agent CLI, given as its argv in `agent.args` (`~` expanded), e.g.
`["~/bin/agent.py", "--tier", "hard"]`.

The prompt goes on its standard input; its reply is its standard output, whose last JSON object
is parsed (a CLI that wraps its reply in a JSON envelope must not: print the reply itself).
Timeout, transcript (`<label>.txt`, its stdout) and sandbox are those of claude-code. Under
the sandbox the network stays up but the session bus does not (through it, systemd starts
processes outside the sandbox): a CLI that reads its API keys from the keyring with Python's
`keyring` gets those `agent.secrets` names; `agent.writable` adds the paths the CLI writes
besides its workspace and the usual state directories. The held-out data and the study's
`.git` stay hidden.
"""

from __future__ import annotations

import os
from pathlib import Path

from .._config import Config
from . import register
from ._claude_code import ClaudeCode


class Command(ClaudeCode):
    name = "command"
    suffix = ".txt"

    def __init__(self, cfg: Config) -> None:
        super().__init__(cfg)
        argv = [os.path.expanduser(str(a)) for a in cfg.agent.get("args", [])]
        if not argv:
            raise ValueError('agent backend command needs agent.args = ["EXECUTABLE", ARGS...]')
        self.argv0, self.rest = argv[0], argv[1:]
        self.who = Path(self.argv0).name

    def command(self, prompt: str) -> list[str]:
        return [self.argv0, *self.rest]

    def stdin(self, prompt: str) -> str | None:
        return prompt

    def text(self, stdout: str) -> str:
        return stdout


@register("command")
def _make(cfg: Config) -> Command:
    return Command(cfg)
