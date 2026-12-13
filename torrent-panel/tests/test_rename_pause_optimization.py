"""Regression tests for faster rename/pause confirmation cadence.

Fakes only. The point is not wall-clock speed on a developer machine but
the *scheduled* confirmation behaviour: qBittorrent usually advertises a
pause/rename on the next read, so the first rechecks must happen sooner
than the generic adaptive cadence while every confirmation guarantee
(still paused-confirmed before mutating, still rename-confirmed before
chaining/setLocation, timeouts still fail closed) is preserved.
"""
from __future__ import annotations
import sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from torrent_panel.services import organizer
from torrent_panel.qbittorrent import QbitError
HASH="a"*40

class PauseFake:
    def __init__(self, polls_before_paused):
        self.polls=polls_before_paused; self.reads=0; self.state="uploading"
    async def torrents(self,*,force=False):
        self.reads+=1
        if self.reads>self.polls: self.state="stoppedUP"
        return [{"hash":HASH,"state":self.state,"name":"Movie"}]
    async def pause_many(self,hashes): self.state="stoppedUP" if self.polls==0 else self.state

class SlowFiles:
    def __init__(self,snaps): self.snaps=snaps; self.calls=0
    async def files(self,h):
        self.calls+=1; return [{"name":p,"size":1} for p in self.snaps[min(self.calls-1,len(self.snaps)-1)]]

class FastConfirmationTests(unittest.IsolatedAsyncioTestCase):
    async def test_pause_first_recheck_is_fast(self):
        records=[]
        orig=organizer.asyncio.sleep
        async def rec_sleep(d): records.append(d); await orig(d)
        q=PauseFake(1)
        old=organizer.asyncio.sleep; organizer.asyncio.sleep=rec_sleep
        try: await organizer._wait_until_paused(q,HASH)
        finally: organizer.asyncio.sleep=old
        self.assertEqual(records,[0.02]); self.assertEqual(q.reads,2)
    async def test_pause_timeout_still_fails_closed(self):
        q=PauseFake(10**9)
        with self.assertRaises(QbitError): await organizer._wait_until_paused(q,HASH,timeout_seconds=0.05)
        self.assertGreaterEqual(q.reads,2)
    async def test_rename_first_poll_is_fast(self):
        q=SlowFiles([["A.mkv"],["A.mkv"],["B.mkv"]])
        stats=await organizer._wait_for_rename(q,HASH,"file","A.mkv","B.mkv",timeout_seconds=2.0)
        self.assertEqual(stats["polls"],2); self.assertEqual(stats["sleepSeconds"],0.02+0.05)
    async def test_rename_timeout_still_fails_closed(self):
        q=SlowFiles([["A.mkv"]])
        with self.assertRaises(QbitError): await organizer._wait_for_rename(q,HASH,"file","A.mkv","B.mkv",timeout_seconds=0.03)
    async def test_fast_delay_helper_caps_at_ceiling(self):
        self.assertEqual(organizer._fast_confirmation_delay(0,0.5),0.02)
        self.assertEqual(organizer._fast_confirmation_delay(9,0.5),0.5)
        self.assertEqual(organizer._fast_confirmation_delay(0,0.01),0.01)
if __name__=="__main__": unittest.main()
