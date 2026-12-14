"""Read settings from backend/.env (if it exists) into the environment.

The file holds secrets such as the Google and Microsoft sign-in keys. It is
ignored by git. Real environment variables win over the file.
"""

from __future__ import annotations

import os
from pathlib import Path


def load(path: Path | None = None) -> None:
    path = path or Path(__file__).resolve().parents[1] / ".env"
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except OSError:
        return
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key:
            os.environ.setdefault(key, value)
