"""Application configuration."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from . import __version__


@dataclass
class Config:
    port: int
    host_secret: str
    token: str
    data_dir: Path
    static_dir: Path
    log_path: Path | None = None
    enable_shutdown: bool = True
    presence_shutdown: bool = True
    restrict_local_only: bool = True
    monitor: bool = True
    testing: bool = False
    version: str = __version__
