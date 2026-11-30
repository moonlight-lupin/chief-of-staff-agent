#!/usr/bin/env python3
"""The suite's private temp root keeps multiprocessing sockets under the
AF_UNIX sun_path cap (issue #57: a long TMPDIR made multiprocessing.Manager
die with EOFError on CI because the listener socket path exceeded 108 bytes).
"""
import os



def test_private_tmpdir_respects_the_af_unix_path_cap():
    tmpdir = os.environ.get("TMPDIR", "")
    assert tmpdir, "conftest must provide a session TMPDIR"
    # multiprocessing binds <tmpdir>/pymp-????????/listener-??????: keep the
    # whole sun_path well under the kernel's 108-byte AF_UNIX cap (with NUL).
    longest = os.path.join(tmpdir, "pymp-00000000", "listener-00000000")
    assert len(longest) < 108, f"session TMPDIR too long for AF_UNIX: {longest!r}"


def test_private_tmpdir_is_a_real_writable_dir_we_own(tmp_path_factory):
    tmpdir = os.environ["TMPDIR"]
    assert tmpdir != "/tmp", "the private root must be a dedicated session dir"
    probe = os.path.join(tmpdir, "probe")
    with open(probe, "w", encoding="utf-8") as fh:
        fh.write("x")
    assert os.path.exists(probe)


def test_manager_spawns_in_this_session():
    # The regression that reached CI: multiprocessing.Manager died with
    # EOFError when the redirected TMPDIR pushed the listener path past the
    # AF_UNIX cap. Manager start is the cheapest real socket bind check.
    import multiprocessing

    manager = multiprocessing.Manager()
    try:
        manager.list()
    finally:
        manager.shutdown()
