"""Shared fixtures for the modular diskmap test suite."""
import importlib
import os
from pathlib import Path
from unittest.mock import patch

import pytest


ROOT = Path(__file__).resolve().parents[1]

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
    import diskmap_lib as diskmap
    from diskmap_lib import config, common, media, archives, tree, dialogs, operations
    app_module = importlib.import_module("diskmap_lib.app")


@pytest.fixture
def dm():
    """The public package facade."""
    return diskmap


@pytest.fixture(autouse=True)
def reset_runtime_state(tmp_path, monkeypatch):
    """Keep global task state and module-local configuration isolated per test."""
    diskmap.JOBS.clear()
    diskmap.NOTES.clear()
    diskmap.PLAYING.clear()
    diskmap.TIMES.clear()
    diskmap.AUTO_RESCAN.clear()
    diskmap.SORT.update(mode="name", rev=False)

    for module in (config, common, media, archives, tree, dialogs, operations, app_module):
        monkeypatch.setattr(module, "SSH_HOST", "")
    for module in (config, common, tree, dialogs, operations):
        monkeypatch.setattr(module, "MOUNT", "/mnt/diskmap-tests")
    monkeypatch.setattr(operations, "RSYNC_OPTS", ["-rlt"])
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))

    yield

    diskmap.JOBS.clear()
    diskmap.NOTES.clear()
    diskmap.PLAYING.clear()
    diskmap.TIMES.clear()
    diskmap.AUTO_RESCAN.clear()
