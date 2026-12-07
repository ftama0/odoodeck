from pathlib import Path

import keyring
import pytest
from keyring.backend import KeyringBackend


class MemoryKeyring(KeyringBackend):
    """Tests never touch the real Windows Credential Manager."""

    priority = 1  # type: ignore[assignment]

    def __init__(self) -> None:
        super().__init__()
        self.store: dict[tuple[str, str], str] = {}

    def get_password(self, service, username):
        return self.store.get((service, username))

    def set_password(self, service, username, password):
        self.store[(service, username)] = password

    def delete_password(self, service, username):
        self.store.pop((service, username), None)


@pytest.fixture(autouse=True)
def memory_keyring():
    ring = MemoryKeyring()
    keyring.set_keyring(ring)
    return ring


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("ODOODECK_HOME", str(tmp_path / "home"))
    # Odoo's default data_dir lives here; keep filestores the tests make out of the real one.
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localappdata"))
    return tmp_path / "home"


def touch(path: Path, text: str = "") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def source(folder: Path, major: int, extra: str = "") -> None:
    touch(folder / "odoo" / "release.py", f"version_info = ({major}, 0, 0, FINAL, 0, '')\n{extra}")
    touch(folder / "odoo" / "addons" / "base" / "__manifest__.py", "{'name': 'Base'}")
    touch(folder / "addons" / "sale" / "__manifest__.py", "{'name': 'Sales'}")
    touch(folder / "debian" / "odoo.conf", "[options]\naddons_path = /usr/lib/odoo\n")


def repo(folder: Path, *modules: str, version: str = "1.0") -> None:
    touch(folder / ".git" / "HEAD", "ref: refs/heads/main\n")
    touch(folder / ".git" / "refs" / "heads" / "main", "abc123\n")
    for m in modules:
        touch(folder / m / "__manifest__.py", f"{{'name': '{m}', 'version': '{version}'}}")


def venv(folder: Path, python: str) -> None:
    touch(folder / "pyvenv.cfg", f"home = C:\\Python\ninclude-system-site-packages = false\nversion = {python}\n")


def conf(path: Path, **options: str) -> None:
    touch(path, "[options]\n" + "".join(f"{k} = {v}\n" for k, v in options.items()))


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    """A workspace shaped like D:\\Applications\\odoo, plus the edge cases."""
    root = tmp_path / "odoo"
    # 16: one conf wired to one of two repos; secrets in the conf
    source(root / "16" / "odoo" / "community", 16)
    venv(root / "16" / "venv", "3.10.0")
    repo(root / "16" / "projects" / "ebkm", "ebkm_base", "ebkm_hr")
    repo(root / "16" / "projects" / "attendance", "hr_face")
    conf(
        root / "16" / "odoo.conf",
        addons_path=f"{root / '16' / 'odoo' / 'community' / 'addons'},{root / '16' / 'projects' / 'ebkm'}",
        http_port="8069",
        db_name="ebkm-dev",
        db_user="odoo",
        db_password="s3cret-pw",
        admin_passwd="admin-pw",
        list_db="True",
        proxy_mode="True",
        logfile="",
        workers="None",
    )
    # 18: an outer source tree with community/ and enterprise/ nested inside, a .bak venv
    source(root / "18" / "odoo", 18)
    touch(root / "18" / "odoo" / "odoo-bin")
    source(root / "18" / "odoo" / "community", 18)
    touch(root / "18" / "odoo" / "enterprise" / "addons" / "web_enterprise" / "__manifest__.py", "{'version': '1.0'}")
    touch(root / "18" / "odoo" / "enterprise" / "addons" / "base" / "__manifest__.py", "{}")
    venv(root / "18" / "venv", "3.12.0")
    venv(root / "18" / "venv.bak", "3.12.0")
    repo(root / "18" / "projects" / "itr", "itr_sale", "itr_stock")
    repo(root / "18" / "projects" / "mmj", "mmj_base")
    touch(root / "18" / "projects" / "plain" / "plain_mod" / "__manifest__.py", "{}")  # not a git repo
    conf(
        root / "18" / "odoo.conf",
        addons_path=f"{root / '18' / 'odoo' / 'enterprise' / 'addons'},{root / '18' / 'projects' / 'itr'}",
        http_port="8069",
    )
    # 17: conf names an enterprise folder that does not exist; its own port
    source(root / "17" / "odoo" / "community", 17)
    venv(root / "17" / "venv", "3.11.4")
    repo(root / "17" / "projects" / "solo", "solo_mod")
    conf(
        root / "17" / "odoo.conf",
        addons_path=f"{root / '17' / 'odoo' / 'enterprise'},{root / '17' / 'projects'}",
        http_port="8070",
        longpolling_port="8073",
    )
    # 19: venv too old, no conf, a repo with two addons folders
    source(root / "19" / "odoo" / "community", 19, "MIN_PY_VERSION = (3, 10)\n")
    venv(root / "19" / "venv", "3.9.7")
    repo(root / "19" / "projects" / "multi")
    touch(root / "19" / "projects" / "multi" / "addons" / "m_one" / "__manifest__.py", "{}")
    touch(root / "19" / "projects" / "multi" / "extra" / "m_two" / "__manifest__.py", "{}")
    # 15: unsupported
    source(root / "15" / "odoo" / "community", 15)
    repo(root / "15" / "projects" / "old", "old_mod")
    # 20: modules only, no source
    repo(root / "20" / "projects" / "future", "fut_mod", version="20.0.1.0.0")
    return root
