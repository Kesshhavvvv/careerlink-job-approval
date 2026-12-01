"""Load settings from a local .env file (gitignored) into the environment.

Each line is KEY=value; blank lines and lines starting with # are ignored. Values already set in the
real environment win, so `export CAREERLINK_SHEET_TAB=...` still overrides the file for one run.
See .env.example for every setting.
"""
import os
from pathlib import Path

ENV_FILE = Path(__file__).with_name(".env")


def load_env(path=ENV_FILE):
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ.setdefault(key.strip(), os.path.expanduser(value))


def required(name):
    value = os.environ.get(name, "").strip()
    if not value:
        raise SystemExit(f"Missing setting {name}. Copy .env.example to .env and fill it in (see README).")
    return value


load_env()
