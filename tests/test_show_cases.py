"""Show situations that must not break playback or the daemon:
skips mid-song, sequences with no audio (animations), and an overnight
entry that plays something the plugin can't upload (internet radio out the
FM transmitter) — phones should just go off air, not error or loop.

Run: python -m unittest discover -s tests -v
"""

import time
import unittest

from harness import Devices, Sim

MAIN = "2024 - Main"


def np(sim):
    return sim.ingest.configs.get("nowplaying") or {}


class ShowCaseTests(unittest.TestCase):

    def test_skip_mid_song(self):
        """'Next' pressed 3 s into A: B starts on phones in step with
        fppd (clock already running for B), A is cut."""
        with Sim() as sim:
            sim.playlist(MAIN, ["A.mp3", "B.mp3", "C.mp3"])
            sim.playlist_start(MAIN)
            time.sleep(0.3)
            sim.media("A.mp3", lag=0.0)
            time.sleep(1.0)
            t_cb, ok = sim.media("C.mp3", lag=0.0)    # skipped B
            self.assertTrue(ok)
            time.sleep(1.2)
            dev = Devices(sim.log)
            self.assertLess(abs(dev.ahead_ms("C.mp3", t_cb)), 50)
            pauses = [e["name"] for e in sim.log.of("PAUSE")]
            self.assertIn("A.mp3", pauses)
            self.assertNotIn("B.mp3", sim.ingest.files)   # skipped: evicted

    def test_animation_between_songs(self):
        """A sequence-only entry: phones are paused (not left running the
        last song), nothing is pre-scheduled into the gap, and the next
        song starts normally."""
        with Sim(reconcile=True) as sim:
            sim.daemon.PRE_SCHEDULE_AHEAD_S = 2.5
            sim.fpp.playlists[MAIN] = {"name": MAIN, "mainPlaylist": [
                {"type": "both", "mediaName": "A.mp3",
                 "sequenceName": "A.fseq"},
                {"type": "sequence", "sequenceName": "Snowflakes.fseq"},
                {"type": "both", "mediaName": "B.mp3",
                 "sequenceName": "B.fseq"},
            ]}
            sim.fpp.durations.update({"A.mp3": 3.0, "B.mp3": 3.0})
            sim.playlist_start(MAIN)
            time.sleep(0.2)
            sim.media("A.mp3")
            time.sleep(3.0)
            self.assertTrue(sim.sequence_only("Snowflakes.fseq"))
            time.sleep(1.0)
            self.assertIn("A.mp3", [e["name"] for e in sim.log.of("PAUSE")])
            self.assertFalse(np(sim).get("playing"), np(sim))
            early_b = [e for e in sim.log.of("PLAY") if e["name"] == "B.mp3"]
            self.assertEqual(early_b, [], "B was armed into the gap")
            t_cb, ok = sim.media("B.mp3")
            self.assertTrue(ok)
            self.assertTrue(np(sim).get("playing"))

    def test_overnight_stream_entry_goes_off_air(self):
        """An entry whose audio isn't a local file (internet radio): no
        crash, no PLAY, phones paused and the page shows off air."""
        with Sim(reconcile=True) as sim:
            sim.media("Last Song.mp3")
            time.sleep(0.3)
            sim.absent.add("Overnight Radio.pls")
            t_cb, ok = sim.media("Overnight Radio.pls")
            self.assertFalse(ok)                    # reported, not raised
            self.assertEqual(
                [e for e in sim.log.of("PLAY")
                 if e["name"] == "Overnight Radio.pls"], [])
            self.assertIn("Last Song.mp3",
                          [e["name"] for e in sim.log.of("PAUSE")])
            self.assertFalse(np(sim).get("playing"), np(sim))
            # the reconciler sees it playing for a while: no retry storm,
            # no 'now playing' flip-flop
            time.sleep(1.5)
            self.assertFalse(np(sim).get("playing"))
            # morning: the show starts again normally
            sim.fpp.stop()
            time.sleep(0.3)
            t_cb, ok = sim.media("Morning.mp3")
            self.assertTrue(ok)
            self.assertTrue(np(sim).get("playing"))
            self.assertIn("Morning.mp3", [e["name"] for e in
                                          sim.log.of("PLAY")])

    def test_overnight_script_entry(self):
        """Radio started by a script/command entry: fppd 'playing' with
        no song and no sequence for hours. Listeners parked, quiet."""
        with Sim(reconcile=True) as sim:
            sim.media("Last Song.mp3")
            time.sleep(0.3)
            with sim.fpp.lock:
                sim.fpp.song = ""
                sim.fpp.sequence = ""
            time.sleep(1.0)
            self.assertIn("Last Song.mp3",
                          [e["name"] for e in sim.log.of("PAUSE")])
            n = len(sim.log.items)
            time.sleep(1.0)
            plays = [e for e in sim.log.items[n:] if e["kind"] == "PLAY"]
            self.assertEqual(plays, [])


if __name__ == "__main__":
    unittest.main()
