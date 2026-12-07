# Windows requirement overrides

Odoo's `requirements.txt` pins a few packages that have no Windows wheel for the Python a version uses.
OdooDeck applies these files when it syncs a project's venv (spec: Environments, Spike results).

- `<series>-overrides.txt`: passed to `uv pip install --overrides`; replaces the pinned version.
- `<series>-extra.txt`: installed as well; for packages Odoo needs but does not list.

Each line needs a reason in the pull request that adds it.

| Series | Line | Why |
| --- | --- | --- |
| 16.0 | `libsass==0.22.0` | `libsass==0.20.1` has no wheel for Python 3.10 on Windows and does not build from source. |
| 16.0 | `setuptools<81` | uv venvs have no setuptools; Odoo 16 imports `pkg_resources`. |
