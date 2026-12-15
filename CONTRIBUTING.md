# Contributing to GISMap

Thanks for taking the time to improve GISMap. This guide covers the local
workflow and the checks that CI runs.

## Development setup

GISMap requires Python 3.10 or newer. Real map generation additionally needs a
local QGIS installation; the unit suite runs without QGIS.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -e ".[dev,visual]"
```

On Linux or macOS, activate the virtual environment and run the equivalent
`pip install -e ".[dev,visual]"` command.

## Checks before a pull request

```powershell
ruff check src scripts tests qgis_desktop_plugin
python scripts/check_hygiene.py
python -m pytest -m "not integration"
```

With QGIS installed, run the integration suite as well:

```powershell
python -m pytest -m integration
```

CI runs the unit suite on Linux, macOS, and Windows with Python 3.10 and 3.12,
and runs the PyQGIS integration suite on Ubuntu.

## Pull requests

1. Branch from `main` and keep each pull request focused.
2. Follow the pull request template and list the checks you ran.
3. Make sure CI is green before merging.
4. Update `README.md`, `README_zh.md`, and `docs/` when user-facing behavior
   changes.

## Reporting issues

Use the issue templates for bug reports and feature requests. Report security
issues privately as described in [SECURITY.md](SECURITY.md).

## License

By contributing, you agree that your contributions are licensed under the
MIT License in [LICENSE](LICENSE).
