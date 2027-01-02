#!/usr/bin/env python3
"""tests/test_serve_hub.py — the board server's state hub (lib/serve.py Hub.refresh): a build that
raises is retried on the next refresh with the same signature, and two refreshes at once (the poll
thread and a handler's hub_kick) never leave the older build published.

The builder is a fake: no $BOARD_HOME is read and nothing is served. Ordering is forced with events
(a build that waits until the other refresh is running or blocked), never with sleeps.

  python3 tests/test_serve_hub.py [-v]
"""
import os
import sys
import tempfile
import threading
import unittest
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
sys.path.insert(0, os.path.join(REPO, "lib"))

TMP = tempfile.mkdtemp(prefix="switchboard-hub-test.")
os.environ["BOARD_HOME"] = os.path.join(TMP, "home")
os.environ["BOARD_CONFIG_DIR"] = os.path.join(TMP, "config")
os.environ["ALERT_DESKTOP"] = "0"

import serve  # noqa: E402

WAIT_S = 10  # an upper bound for a thread to reach a point; a pass never waits this long


class FakeBuilder:
    """Stands in for StateBuilder: `files` is the version on disk. A build reads it first, then may
    fail (`fail` times) or stop at `gate` until released, as a slow build would."""

    def __init__(self):
        self.files = 1
        self.fail = 0
        self.gate = None
        self.builds = 0

    def signature(self):
        return "v%d" % self.files

    def build(self, cfg):
        self.builds += 1
        seen = self.files
        if self.fail:
            self.fail -= 1
            raise RuntimeError("build failed")
        gate, self.gate = self.gate, None
        if gate:
            gate["entered"].set()
            gate["release"].wait(WAIT_S)
        return {"files": seen}


class SpyLock:
    """A lock that calls on_contended when an acquire has to wait for another holder."""

    def __init__(self):
        self.lock = threading.Lock()
        self.on_contended = None

    def __enter__(self):
        if not self.lock.acquire(blocking=False):
            if self.on_contended:
                self.on_contended()
            self.lock.acquire()
        return self

    def __exit__(self, *exc):
        self.lock.release()


def make_hub():
    fake = FakeBuilder()
    with mock.patch.object(serve, "StateBuilder", lambda home: fake):
        hub = serve.Hub(os.environ["BOARD_HOME"])
    return hub, fake


class HubRefresh(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(serve.fleet, "load_fleet", return_value={})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_failed_build_is_retried_with_same_signature(self):
        hub, fake = make_hub()
        self.assertEqual(hub.state, {"files": 1})
        v0 = hub.version
        fake.files = 2
        fake.fail = 1
        with self.assertRaises(RuntimeError):
            hub.refresh()
        self.assertEqual(hub.state, {"files": 1}, "a failed build publishes nothing")
        # Nothing changed on disk since: the signature is the same, but the build must run again.
        self.assertTrue(hub.refresh(), "the failed build was not retried")
        self.assertEqual(hub.state, {"files": 2})
        self.assertEqual(hub.version, v0 + 1)
        self.assertEqual(hub.sig, "v2")
        builds = fake.builds
        self.assertFalse(hub.refresh(), "an unchanged signature after a good build rebuilds nothing")
        self.assertEqual(fake.builds, builds)

    def test_concurrent_refresh_never_publishes_the_older_build(self):
        hub, fake = make_hub()
        spy = SpyLock()
        if hasattr(hub, "refresh_lock"):
            hub.refresh_lock = spy
        entered, release = threading.Event(), threading.Event()
        kick_done_or_blocked = threading.Event()
        spy.on_contended = kick_done_or_blocked.set
        errors = []

        def run(name, done=None):
            try:
                hub.refresh()
            except Exception as exc:  # noqa: BLE001
                errors.append((name, exc))
            finally:
                if done:
                    done.set()

        # The poll: reads the files at v2, then is slow to finish its build.
        fake.files = 2
        fake.gate = {"entered": entered, "release": release}
        poll = threading.Thread(target=run, args=("poll",))
        poll.start()
        self.assertTrue(entered.wait(WAIT_S), "the poll's build never started")
        # A handler writes (v3) and kicks while the poll's build is still running.
        fake.files = 3
        kick = threading.Thread(target=run, args=("kick", kick_done_or_blocked))
        kick.start()
        # Either the kick finished first (no serialization) or it waits on the poll's lock.
        self.assertTrue(kick_done_or_blocked.wait(WAIT_S), "the kick neither finished nor blocked")
        release.set()
        poll.join(WAIT_S)
        kick.join(WAIT_S)
        self.assertFalse(poll.is_alive() or kick.is_alive(), "a refresh hung")
        self.assertEqual(errors, [])
        self.assertEqual(hub.state, {"files": 3}, "the older build (v2) was published last")
        self.assertEqual(hub.sig, "v3")
        # And it is not stuck: a later poll with nothing changed keeps the newest state.
        hub.refresh()
        self.assertEqual(hub.state, {"files": 3})


if __name__ == "__main__":
    try:
        unittest.main(verbosity=2 if "-v" in sys.argv else 1,
                      argv=[a for a in sys.argv if a != "-v"])
    finally:
        import shutil
        shutil.rmtree(TMP, ignore_errors=True)
