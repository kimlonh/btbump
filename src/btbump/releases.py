"""Get SDK releases from PyPI. Wheels are read as zip files and never imported."""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import urllib.request
import zipfile
from pathlib import Path

INDEX = "https://pypi.org/pypi/bittensor"


def cache_dir() -> Path:
    root = os.environ.get("BTBUMP_CACHE")
    return Path(root) if root else Path.home() / ".cache" / "btbump"


def _get(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "btbump"})
    with urllib.request.urlopen(request, timeout=60) as response:
        return response.read()


def version_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", version))


def is_final(version: str) -> bool:
    return re.fullmatch(r"\d+(\.\d+)*(\.post\d+)?", version) is not None


def list_releases() -> list[str]:
    """Final, non-yanked releases that ship a wheel, oldest first."""
    data = json.loads(_get(f"{INDEX}/json"))
    found = [
        version
        for version, files in data["releases"].items()
        if is_final(version) and any(f["packagetype"] == "bdist_wheel" and not f["yanked"] for f in files)
    ]
    return sorted(found, key=version_key)


def wheel_bytes(version: str) -> bytes:
    if not re.fullmatch(r"[0-9A-Za-z.]+", version):
        raise ValueError(f"not a version: {version!r}")
    cached = cache_dir() / f"bittensor-{version}.whl"
    if cached.exists():
        return cached.read_bytes()
    data = json.loads(_get(f"{INDEX}/{version}/json"))
    wheels = [f for f in data["urls"] if f["packagetype"] == "bdist_wheel"]
    if not wheels:
        raise ValueError(f"bittensor {version} has no wheel on PyPI")
    blob = _get(wheels[0]["url"])
    if hashlib.sha256(blob).hexdigest() != wheels[0]["digests"]["sha256"]:
        raise ValueError(f"bittensor {version}: the download does not match PyPI's sha256")
    cached.parent.mkdir(parents=True, exist_ok=True)
    partial = cached.with_suffix(f".{os.getpid()}.part")
    partial.write_bytes(blob)
    partial.replace(cached)
    return blob


def read_sources(blob: bytes) -> dict[str, str]:
    """Python sources of the ``bittensor`` package, keyed by path in the wheel."""
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        return {
            name: archive.read(name).decode("utf-8")
            for name in archive.namelist()
            if name.startswith("bittensor/") and name.endswith((".py", ".pyi"))
        }
