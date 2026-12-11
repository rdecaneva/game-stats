"""Bump the patch number in app/VERSION (MAJOR.MINOR.PATCH). Edit the file by hand for minor/major releases."""
from pathlib import Path
import re

path = Path(__file__).resolve().parent.parent / "app" / "VERSION"
match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", path.read_text().strip())
if not match:
    raise SystemExit(f"Expected MAJOR.MINOR.PATCH in {path}")
major, minor, patch = map(int, match.groups())
version = f"{major}.{minor}.{patch + 1}"
path.write_text(version + "\n")
print(version)
