import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "collab" / "marketplace" / "plugins" / "collab"
os.environ["XDG_STATE_HOME"] = tempfile.mkdtemp(prefix="collab-test-state-")
os.environ.pop("COLLAB_PROFILE", None)
sys.path[:0] = [str(PLUGIN), str(ROOT)]

import keyring
import keyring.backend
import keyring.errors


class MemoryKeyring(keyring.backend.KeyringBackend):
    priority = 1

    def __init__(self):
        super().__init__()
        self.items: dict[tuple[str, str], str] = {}

    def get_password(self, service, username):
        return self.items.get((service, username))

    def set_password(self, service, username, password):
        self.items[(service, username)] = password

    def delete_password(self, service, username):
        if self.items.pop((service, username), None) is None:
            raise keyring.errors.PasswordDeleteError(username)


keyring.set_keyring(MemoryKeyring())


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def no_public_ip(monkeypatch):
    """Tests never ask the internet for this machine's address; a first start then suggests the network address."""
    from collab import https
    monkeypatch.setattr(https, "public_ip", lambda: None)
