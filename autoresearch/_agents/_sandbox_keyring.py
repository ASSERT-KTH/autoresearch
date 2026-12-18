"""A read-only keyring inside `ar`'s sandbox: the keys `agent.secrets` names, and only those.

Never imported by `ar` itself. The sandbox mounts this file as `ar_sandbox_keyring.py` in
`/tmp/.ar-keys`, puts that directory on PYTHONPATH and sets PYTHON_KEYRING_BACKEND, so that
`keyring.get_password` (and the `keyring` command) of the agent CLI read `keys.json` next to it,
which `ar` filled from the user's keyring outside the sandbox. Standard library and `keyring`
only: it runs in the agent CLI's interpreter.
"""

from __future__ import annotations

import json
from pathlib import Path

from keyring.backend import KeyringBackend
from keyring.errors import PasswordDeleteError, PasswordSetError

KEYS = Path(__file__).with_name("keys.json")


class Keyring(KeyringBackend):
    priority = 1

    def get_password(self, service: str, username: str) -> str | None:
        for s, u, value in json.loads(KEYS.read_text()):
            if (s, u) == (service, username):
                return str(value)
        return None

    def set_password(self, service: str, username: str, password: str) -> None:
        raise PasswordSetError("the keyring in ar's sandbox is read-only")

    def delete_password(self, service: str, username: str) -> None:
        raise PasswordDeleteError("the keyring in ar's sandbox is read-only")
