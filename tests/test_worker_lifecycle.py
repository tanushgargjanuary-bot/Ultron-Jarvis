"""Issue #155: representative workers stop boundedly and idempotently.

The checked-in inventory is docs/WORKER_INVENTORY.md. These tests prove
the shutdown contract for the non-Qt primitives that can run anywhere:
the heartbeat emitter's async loop, background_tasks.hold ownership,
and the sidecar feed's subprocess stop. Qt/timer and Windows shutdown
paths are inventoried there and covered (where covered at all) by the
hosted Qt suites, not here.
"""

from __future__ import annotations

import asyncio
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

from core import background_tasks
from core.heartbeat import HeartbeatEmitter
from core.sidecar import SidecarFeed


class _FakeClient:
    """Minimal UltronIPCClient stand-in: offline, or online and accepting."""

    def __init__(self, connected: bool):
        self.is_connected = connected
        self.sent = 0

    async def connect(self, retries=1):
        return self.is_connected

    async def send_heartbeat(self, seq):
        self.sent += 1
        return True


class HeartbeatLifecycleTests(unittest.TestCase):
    def test_unreachable_supervisor_starts_nothing_and_stop_is_safe(self):
        async def go():
            emitter = HeartbeatEmitter(client=_FakeClient(False))
            self.assertFalse(await emitter.start())
            self.assertIsNone(emitter._task)
            # Stop before/without start, twice: prompt and harmless.
            await asyncio.wait_for(emitter.stop(), 2)
            await asyncio.wait_for(emitter.stop(), 2)

        asyncio.run(go())

    def test_running_emitter_stops_boundedly_and_idempotently(self):
        async def go():
            client = _FakeClient(True)
            emitter = HeartbeatEmitter(client=client, interval=0.05)
            self.assertTrue(await emitter.start())
            await asyncio.sleep(0.16)
            await asyncio.wait_for(emitter.stop(), 2)
            self.assertGreaterEqual(client.sent, 1)
            self.assertTrue(emitter._task.done())
            await asyncio.wait_for(emitter.stop(), 2)  # second stop: no-op

        asyncio.run(go())


class HoldOwnershipTests(unittest.TestCase):
    def test_hold_releases_failed_task_and_notes_it(self):
        async def go():
            held = set()

            async def boom():
                raise RuntimeError("task exploded")

            with mock.patch("core.failures.note") as note:
                background_tasks.hold(held, asyncio.create_task(boom()), "boom")
                self.assertEqual(len(held), 1)  # referenced while running
                await asyncio.sleep(0.1)
                self.assertEqual(held, set())   # released when done
                note.assert_called_once()

        asyncio.run(go())

    def test_hold_releases_cancelled_task_quietly(self):
        async def go():
            held = set()

            async def nap():
                await asyncio.sleep(30)

            with mock.patch("core.failures.note") as note:
                task = background_tasks.hold(
                    held, asyncio.create_task(nap()), "nap")
                task.cancel()
                await asyncio.sleep(0.1)
                self.assertEqual(held, set())
                note.assert_not_called()

        asyncio.run(go())


class SidecarStopTests(unittest.TestCase):
    def test_stop_terminates_boundedly_and_is_idempotent(self):
        proc = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"])
        feed = SidecarFeed(process=proc, events_path=Path("unused.jsonl"))
        started = time.monotonic()
        feed.stop()
        self.assertLess(time.monotonic() - started, 6.0)
        self.assertIsNotNone(proc.poll())
        feed.stop()  # already dead: no-op, no raise


if __name__ == "__main__":
    unittest.main()
