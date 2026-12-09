"""Black-box test of the background copy worker with a fake rsync executable."""

from diskmap_lib import operations
import os
import sys
import time


def test_start_copy_updates_progress_from_rsync_output(dm, tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_rsync = bin_dir / "rsync"
    fake_rsync.write_text(
        "#!" + sys.executable + "\n"
        "import sys, time\n"
        "samples = [(100, 10), (500, 50), (900, 90)]\n"
        "for byte_count, percent in samples:\n"
        "    sys.stdout.write(f' {byte_count:,}B {percent}% 1.0MB/s 0:00:01' + chr(13))\n"
        "    sys.stdout.flush()\n"
        "    time.sleep(0.15)\n"
    )
    fake_rsync.chmod(0o755)
    monkeypatch.setenv(
        "PATH", str(bin_dir) + os.pathsep + os.environ.get("PATH", "")
    )
    operations.SSH_HOST = ""

    destination = tmp_path / "destination"
    plan = [
        (("large.bin",), "disk1", str(tmp_path / "source.bin"), False)
    ]

    assert dm.start_copy(plan, str(destination), 1000) == ""
    job = dm.JOBS[-1]
    seen = []
    deadline = time.monotonic() + 5

    while time.monotonic() < deadline and job["state"] == "run":
        if job["done"]:
            seen.append(job["done"])
        time.sleep(0.02)

    assert job["state"] == "done"
    assert seen
    assert max(seen) >= 500
    assert job["done"] == 900
    assert any("скопировано" in note for note in dm.NOTES)
    assert destination.is_dir()
