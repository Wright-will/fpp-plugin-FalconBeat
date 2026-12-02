"""Upstream issue #1: a freshly uploaded track must not be evicted between
its upload and its registration, and must still exist when PLAY goes out.

Run: python -m unittest discover -s tests -v
"""

import threading
import time
import unittest

from harness import Sim

MAIN = "2024 - Main"
TRACKS = ["A.mp3", "B.mp3", "C.mp3", "D.mp3"]


def assert_playable(tc, sim, name):
    """Registered while the file existed, never deleted before PLAY, PLAY
    sent with the file present."""
    regs = [e for e in sim.log.of("REGISTER") if e["name"] == name]
    tc.assertTrue(regs, "%s never registered: %s" % (name, sim.log.kinds()))
    tc.assertTrue(all(r["file_present"] for r in regs),
                  "%s registered after its file was deleted: %s"
                  % (name, sim.log.kinds(name)))
    plays = [e for e in sim.log.of("PLAY") if e["name"] == name]
    tc.assertTrue(plays, "no PLAY for %s" % name)
    tc.assertTrue(plays[0]["file_present"],
                  "PLAY for %s sent while its file is missing: %s"
                  % (name, sim.log.kinds(name)))
    tc.assertIn(name, sim.ingest.files,
                "%s deleted while playing: %s" % (name, sim.log.kinds(name)))


class FreshUploadTests(unittest.TestCase):

    def test_sequence_started_on_its_own(self):
        """No playlist queue at all (FPP 'start sequence' directly)."""
        with Sim() as sim:
            sim.media("Song.mp3", lag=0.0)
            self.assertEqual(sim.log.kinds("Song.mp3")[:3],
                             ["PUT Song.mp3", "REGISTER Song.mp3",
                              "PLAY Song.mp3"])
            assert_playable(self, sim, "Song.mp3")

    def test_remote_falcon_request_not_next(self):
        """A viewer request from the 'Falcon' playlist plays in the middle
        of the main playlist; it is never the main queue's next entry."""
        with Sim() as sim:
            sim.playlist(MAIN, TRACKS)
            sim.playlist_start(MAIN)
            time.sleep(0.3)                 # start window uploads A + B
            sim.media("A.mp3")
            time.sleep(0.3)
            sim.media("Request.mp3")        # from the Falcon playlist
            assert_playable(self, sim, "Request.mp3")
            # the main playlist's next entry is still in the room
            self.assertIn("B.mp3", sim.ingest.files)
            sim.media("B.mp3")
            assert_playable(self, sim, "B.mp3")
            # the request is evicted once it has been played
            time.sleep(0.2)
            self.assertNotIn("Request.mp3", sim.ingest.files)

    def test_concurrent_lookahead_does_not_evict_request(self):
        """A lookahead upload's _connect() sweep runs while the request is
        between its PUT and its registration (slow ingest)."""
        with Sim(put_delay=0.3) as sim:
            sim.playlist(MAIN, TRACKS)
            sim.playlist_start(MAIN)
            time.sleep(1.0)
            sim.media("A.mp3")
            # Fire a lookahead for C while the request uploads.
            t = threading.Thread(
                target=lambda: (time.sleep(0.15),
                                sim.daemon.ensure_source("C.mp3")))
            t.start()
            sim.media("Request.mp3")
            t.join()
            assert_playable(self, sim, "Request.mp3")

    def test_start_window_not_reuploaded(self):
        """Playlist start uploads entries 0 and 1; the first PLAY must not
        evict entry 1 (it used to be re-uploaded by the lookahead)."""
        with Sim() as sim:
            sim.playlist(MAIN, TRACKS)
            sim.playlist_start(MAIN)
            time.sleep(0.3)
            sim.media("A.mp3")
            time.sleep(0.3)
            self.assertEqual(
                [e for e in sim.log.kinds("B.mp3") if e.startswith("PUT")],
                ["PUT B.mp3"], sim.log.kinds("B.mp3"))
            self.assertNotIn("DELETE B.mp3", sim.log.kinds("B.mp3"))
            sim.media("B.mp3")
            assert_playable(self, sim, "B.mp3")

    def test_window_stays_current_plus_next(self):
        """Eviction still works: after a few songs only {current, next}
        remain on ingest."""
        with Sim() as sim:
            sim.playlist(MAIN, TRACKS)
            sim.playlist_start(MAIN)
            time.sleep(0.3)
            for name in TRACKS[:3]:
                sim.media(name)
                time.sleep(0.3)
            self.assertEqual(sim.ingest.files, {"C.mp3", "D.mp3"})


if __name__ == "__main__":
    unittest.main()
