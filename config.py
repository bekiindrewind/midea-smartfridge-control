"""Where this tool keeps your personal settings and keys: the private/ folder.

Everything in private/ is specific to you and your fridge (Wi-Fi password, Midea
account login, the fridge's local key). It is listed in .gitignore. Never commit it.
"""
import json
from pathlib import Path

PRIVATE = Path(__file__).resolve().parent / "private"


def path(name):
    return PRIVATE / name


def load(name):
    p = path(name)
    if not p.exists():
        raise SystemExit(f"Missing {p}. See README.md for the setup steps.")
    return json.loads(p.read_text(encoding="utf-8"))


def save(name, data):
    PRIVATE.mkdir(exist_ok=True)
    path(name).write_text(json.dumps(data, indent=2), encoding="utf-8")
