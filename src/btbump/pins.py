"""Which bittensor version a project is on."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Callable, Optional

LOCKS = ("uv.lock", "poetry.lock", "pdm.lock")
SPECS = ("requirements.txt", "requirements/base.txt", "pyproject.toml", "setup.cfg", "setup.py",
         "requirements.in")  # fmt: skip
_LOCK = re.compile(r'name = "bittensor"\s*\nversion = "([^"]+)"')
_SPEC = re.compile(
    r"""(?<![\w-])bittensor(?:\[[^\]]*\])?["']?\s*[=:]?\s*["']?\s*(===?|~=|>=|\^)\s*v?(\d[\w.]*)"""
)


def find_pin(read: Callable[[str], Optional[str]]) -> Optional[tuple[str, str]]:
    """(version, where it was found). A lock file beats a range in a spec file."""
    for name in LOCKS:
        match = _LOCK.search(read(name) or "")
        if match:
            return match.group(1), name
    for name in SPECS:
        text = "\n".join(
            line for line in (read(name) or "").splitlines() if not line.lstrip().startswith("#")
        )
        match = _SPEC.search(text)
        if match:
            return match.group(2), name
    return None


def pin_in_tree(root: Path) -> Optional[tuple[str, str]]:
    base = root if root.is_dir() else root.parent

    def read(name: str) -> Optional[str]:
        path = base / name
        return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else None

    return find_pin(read)


def pin_at_ref(root: Path, ref: str) -> Optional[tuple[str, str]]:
    base = root if root.is_dir() else root.parent
    if ref.startswith("-"):
        raise ValueError(f"not a git ref: {ref!r}")

    def read(name: str) -> Optional[str]:
        done = subprocess.run(["git", "show", f"{ref}:./{name}"], cwd=base, capture_output=True, text=True)
        return done.stdout if done.returncode == 0 else None

    return find_pin(read)
