"""Tests for v2.main PID lockfile lifecycle — Story 7 Chunk 1.

Covers: normal acquire/release, second-instance refusal, dead-PID stale
recovery, and the release-side race (no unlink on release).
"""

import os

import pytest

import v2.main as m


@pytest.fixture(autouse=True)
def _tmp_lockfile(tmp_path):
    """Redirect the lock file to a temp path for every test."""
    original = m._LOCK_FILE
    m._LOCK_FILE = str(tmp_path / "test_v2.lock")
    yield
    # Cleanup: remove leftover lock file if any
    try:
        os.unlink(m._LOCK_FILE)
    except OSError:
        pass
    m._LOCK_FILE = original


class TestAcquireRelease:
    def test_fresh_acquire_writes_pid(self):
        fd = m._acquire_lock()
        content = os.pread(fd, 64, 0).decode().strip()
        assert content == str(os.getpid())
        m._release_lock(fd)

    def test_release_does_not_unlink(self):
        fd = m._acquire_lock()
        m._release_lock(fd)
        # File must still exist after release
        assert os.path.exists(m._LOCK_FILE)

    def test_reacquire_after_release(self):
        fd1 = m._acquire_lock()
        m._release_lock(fd1)
        fd2 = m._acquire_lock()
        content = os.pread(fd2, 64, 0).decode().strip()
        assert content == str(os.getpid())
        m._release_lock(fd2)


class TestSecondInstanceRefusal:
    def test_second_acquire_exits_code_1(self):
        fd = m._acquire_lock()
        try:
            # Second acquire should sys.exit(1)
            with pytest.raises(SystemExit) as exc_info:
                m._acquire_lock()
            assert exc_info.value.code == 1
        finally:
            m._release_lock(fd)

    def test_second_acquire_logs_incumbent_pid(self, caplog):
        fd = m._acquire_lock()
        try:
            with caplog.at_level("ERROR"), pytest.raises(SystemExit):
                m._acquire_lock()
            assert str(os.getpid()) in caplog.text
            assert "already running" in caplog.text
        finally:
            m._release_lock(fd)


class TestStaleLockRecovery:
    def test_dead_pid_recovery(self):
        # Write a lock file with a dead PID and hold no flock
        fd_stale = os.open(m._LOCK_FILE, os.O_CREAT | os.O_RDWR, 0o644)
        os.write(fd_stale, b"999999")  # almost certainly dead
        os.fsync(fd_stale)
        os.close(fd_stale)

        fd = m._acquire_lock()
        content = os.pread(fd, 64, 0).decode().strip()
        assert content == str(os.getpid())
        m._release_lock(fd)

    def test_empty_lockfile_recovery(self):
        # Empty lock file (no PID) — should treat as stale
        fd_empty = os.open(m._LOCK_FILE, os.O_CREAT | os.O_RDWR, 0o644)
        os.close(fd_empty)

        fd = m._acquire_lock()
        content = os.pread(fd, 64, 0).decode().strip()
        assert content == str(os.getpid())
        m._release_lock(fd)

    def test_corrupt_pid_recovery(self):
        # Non-numeric content — should treat as stale
        fd_bad = os.open(m._LOCK_FILE, os.O_CREAT | os.O_RDWR, 0o644)
        os.write(fd_bad, b"not-a-pid")
        os.fsync(fd_bad)
        os.close(fd_bad)

        fd = m._acquire_lock()
        content = os.pread(fd, 64, 0).decode().strip()
        assert content == str(os.getpid())
        m._release_lock(fd)


class TestReleaseRacePrevention:
    def test_release_preserves_inode(self):
        """After release, the inode is the same — no unlink/recreate."""
        fd = m._acquire_lock()
        stat_before = os.stat(m._LOCK_FILE)
        m._release_lock(fd)
        stat_after = os.stat(m._LOCK_FILE)
        assert stat_before.st_ino == stat_after.st_ino

    def test_new_owner_survives_old_release(self):
        """Process A releases, process B acquires — B's lock is not destroyed."""
        fd_a = m._acquire_lock()
        m._release_lock(fd_a)

        # B acquires on the same inode
        fd_b = m._acquire_lock()
        content = os.pread(fd_b, 64, 0).decode().strip()
        assert content == str(os.getpid())

        # The file still exists and is owned by B
        assert os.path.exists(m._LOCK_FILE)
        m._release_lock(fd_b)
