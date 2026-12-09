from __future__ import annotations

import hashlib
import json
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml


@dataclass(frozen=True)
class RunFingerprint:
    git_sha: str
    config_hash: str


def get_git_sha(repo_dir: str | Path | None = None) -> str:
    """Aktif git commit'inin kısa SHA değerini döner; commit edilmemiş değişiklik varsa '-dirty' ekler."""
    cwd = str(repo_dir) if repo_dir is not None else None
    try:
        sha = (
            subprocess.check_output(
                ["git", "rev-parse", "--short=12", "HEAD"],
                cwd=cwd,
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=3,
            )
            .strip()
        )
        dirty = (
            subprocess.check_output(
                ["git", "status", "--porcelain"],
                cwd=cwd,
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=3,
            )
            .strip()
        )
        return f"{sha}-dirty" if dirty else sha
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def compute_config_hash(config_data: dict[str, Any] | str | Path) -> str:
    """Sözlük veya YAML dosyasından anahtar sırasından bağımsız deterministik SHA-256 (16 karakter) üretir."""
    if isinstance(config_data, (str, Path)):
        path = Path(config_data)
        if not path.exists():
            return "missing-config"
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    else:
        raw = config_data

    canonical = json.dumps(raw, sort_keys=True, separators=(",", ":"), default=str, ensure_ascii=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def build_fingerprint(
    config_data: dict[str, Any] | str | Path,
    repo_dir: str | Path | None = None,
) -> RunFingerprint:
    return RunFingerprint(
        git_sha=get_git_sha(repo_dir=repo_dir),
        config_hash=compute_config_hash(config_data),
    )