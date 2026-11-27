"""Install the libraries the tests need, at the versions Home Assistant wants.

Run this once after `pip install pytest-homeassistant-custom-component`:

    python tests/install_requirements.py

Home Assistant only installs a built-in component's libraries when that
component is first used. The tests use a few of them (the conversation
engine, the web frontend, the history database, the app controller), so this
reads the exact versions from the installed Home Assistant and installs them.
"""

import json
import pathlib
import subprocess
import sys

import homeassistant

COMPONENTS = ("conversation", "frontend", "http", "recorder", "hassio")


def main() -> int:
    base = pathlib.Path(homeassistant.__file__).parent / "components"
    wanted: set[str] = set()
    for component in COMPONENTS:
        manifest = json.loads((base / component / "manifest.json").read_text(encoding="utf-8"))
        wanted.update(manifest.get("requirements", []))
    print("Installing:", ", ".join(sorted(wanted)))
    # The list comes from Home Assistant's own files and is passed as
    # separate arguments, never through a shell.
    return subprocess.call([sys.executable, "-m", "pip", "install", *sorted(wanted)])


if __name__ == "__main__":
    sys.exit(main())
