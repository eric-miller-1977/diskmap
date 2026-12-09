"""Shared fixtures for the diskmap test suite."""
import importlib.machinery
import importlib.util
import os
import sys
from pathlib import Path
from unittest.mock import patch

import pytest


ROOT = Path(__file__).resolve().parents[1]
MODULE_NAME = "diskmap_under_test"

# Import with deterministic configuration, regardless of the user's shell env.
_DEFAULT_ENV = {
    "DISKMAP_HOST": "",
    "DISKMAP_MOUNT": "/mnt/diskmap-tests",
    "DISKMAP_MPV_OPTS": "",
    "DISKMAP_STREAM": "sftp",
    "DISKMAP_PLAYLIST": "m3u",
    "DISKMAP_CLIP": "",
    "DISKMAP_CLIP_TIMEOUT": "5",
    "DISKMAP_TIMEOUT": "0",
    "DISKMAP_FETCH_TIMEOUT": "10",
    "DISKMAP_CACHE_MB": "1",
    "DISKMAP_KEEP_LOG": "",
    "DISKMAP_EXTRACT": "~/Downloads",
    "DISKMAP_PREVIEW_MB": "1",
    "DISKMAP_PREVIEW_OUT": "",
    "DISKMAP_PREVIEW_SEEK": "50%",
    "DISKMAP_PREVIEW_VIDEO_TIMEOUT": "5",
    "DISKMAP_RSYNC_OPTS": "-rlt",
    "DISKMAP_BOLD": "",
    "NO_COLOR": "",
}

with patch.dict(os.environ, _DEFAULT_ENV):
    loader = importlib.machinery.SourceFileLoader(
        MODULE_NAME, str(ROOT / "diskmap")
    )
    spec = importlib.util.spec_from_loader(MODULE_NAME, loader)
    diskmap = importlib.util.module_from_spec(spec)
    sys.modules[MODULE_NAME] = diskmap
    loader.exec_module(diskmap)


@pytest.fixture
def dm():
    """The imported diskmap module."""
    return diskmap


@pytest.fixture(autouse=True)
def reset_runtime_state(tmp_path, monkeypatch):
    """Keep global task state and environment isolated between tests."""
    diskmap.JOBS.clear()
    diskmap.NOTES.clear()
    diskmap.TIMES.clear()
    diskmap.AUTO_RESCAN.clear()
    diskmap.SORT.update(mode="name", rev=False)

    monkeypatch.setattr(diskmap, "SSH_HOST", "")
    monkeypatch.setattr(diskmap, "MOUNT", "/mnt/diskmap-tests")
    monkeypatch.setattr(diskmap, "RSYNC_OPTS", ["-rlt"])
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))

    yield

    diskmap.JOBS.clear()
    diskmap.NOTES.clear()
    diskmap.TIMES.clear()
    diskmap.AUTO_RESCAN.clear()
