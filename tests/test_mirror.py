"""Playlist mirroring: songs of the picked playlists are kept on the
server ahead of time; anything else still uploads on demand.

Run: python -m unittest discover -s tests -v
"""

import os
import threading
import time
import unittest

from harness import Sim, fb

MAIN = "2024 - Main"
FALCON = "Falcon"
OTHER = "Halloween"
MAIN_SONGS = ["A.mp3", "B.mp3", "C.mp3"]
FALCON_SONGS = ["R1.mp3", "B.mp3"]          # B is in both
OTHER_SONGS = ["H.mp3"]

PICKED = {"mirrorPlaylists": MAIN + "\\n" + FALCON}


def setup(sim):
    sim.playlist(MAIN, MAIN_SONGS)
    sim.playlist(FALCON, FALCON_SONGS)
    sim.playlist(OTHER, OTHER_SONGS)
    for n in MAIN_SONGS + FALCON_SONGS + OTHER_SONGS:
        sim.write_media(n, size=1000)


def puts(sim, name=None):
    return [e for e in sim.log.of("PUT") if name is None or e["name"] == name]


class MirrorTests(unittest.TestCase):

    def test_picked_playlists_uploaded_once_each(self):
        with Sim(settings=PICKED) as sim:
            setup(sim)
            st = sim.mirror_now()
            self.assertEqual(sim.ingest.files,
                             {"A.mp3", "B.mp3", "C.mp3", "R1.mp3"})
            self.assertEqual(len(puts(sim)), 4)          # B only once
            self.assertNotIn("H.mp3", sim.ingest.files)  # not picked
            self.assertEqual((st["songs"], st["ready"], st["uploaded"]),
                             (4, 4, 4))
            # nothing changed -> second check uploads nothing
            sim.mirror_now()
            self.assertEqual(len(puts(sim)), 4)
            self.assertEqual(sim.daemon._mirror_status["ready"], 4)

    def test_mirrored_song_plays_without_upload_and_stays(self):
        with Sim(settings=PICKED) as sim:
            setup(sim)
            sim.mirror_now()
            n_put = len(puts(sim))
            sim.playlist_start(MAIN)
            time.sleep(0.3)
            for name in MAIN_SONGS:
                sim.media(name)
                time.sleep(0.3)
            self.assertEqual(len(puts(sim)), n_put, "re-uploaded a "
                             "mirrored song: %s" % sim.log.kinds())
            regs = [e["name"] for e in sim.log.of("REGISTER")]
            self.assertIn("A.mp3", regs)
            # A was played and left the room, but its file stays
            self.assertIn("A.mp3", [e["name"] for e in
                                    sim.log.of("ROOM_DELETE")])
            self.assertNotIn("DELETE A.mp3", sim.log.kinds("A.mp3"))
            self.assertIn("A.mp3", sim.ingest.files)
            sim.stop()
            time.sleep(0.2)
            self.assertTrue({"A.mp3", "B.mp3", "C.mp3"} <= sim.ingest.files)

    def test_unmirrored_request_still_uploads_on_demand(self):
        with Sim(settings=PICKED) as sim:
            setup(sim)
            sim.write_media("NewRequest.mp3", size=500)
            sim.mirror_now()
            sim.playlist_start(MAIN)
            time.sleep(0.3)
            sim.media("A.mp3")
            time.sleep(0.2)
            sim.media("NewRequest.mp3")
            self.assertEqual(sim.log.kinds("NewRequest.mp3")[:3],
                             ["PUT NewRequest.mp3", "REGISTER NewRequest.mp3",
                              "PLAY NewRequest.mp3"])
            sim.media("B.mp3")
            time.sleep(0.2)
            # not mirrored -> deleted after it played, as before
            self.assertNotIn("NewRequest.mp3", sim.ingest.files)

    def test_changed_song_is_reuploaded(self):
        with Sim(settings=PICKED) as sim:
            setup(sim)
            sim.mirror_now()
            sim.write_media("C.mp3", size=2000)   # re-exported locally
            st = sim.mirror_now()
            self.assertEqual(len(puts(sim, "C.mp3")), 2)
            self.assertEqual(sim.ingest.sizes["C.mp3"], 2000)
            self.assertEqual(st["uploaded"], 1)
            self.assertEqual(len(puts(sim, "A.mp3")), 1)

    def test_changed_song_found_at_song_start(self):
        """A song edited after the last check: the song start notices
        (local file differs) and uploads the new version itself."""
        with Sim(settings=PICKED) as sim:
            setup(sim)
            sim.mirror_now()
            sim.write_media("A.mp3", size=3000)
            sim.media("A.mp3")
            self.assertEqual(len(puts(sim, "A.mp3")), 2)
            self.assertEqual(sim.ingest.sizes["A.mp3"], 3000)
            # ... and the manifest now knows the new version
            sim.mirror_now()
            self.assertEqual(len(puts(sim, "A.mp3")), 2)

    def test_server_lost_files(self):
        """Server volume wiped / container rebuilt: the check re-uploads,
        and a song start before the check doesn't register a 404."""
        with Sim(settings=PICKED) as sim:
            setup(sim)
            sim.mirror_now()
            sim.ingest.files.clear()
            sim.media("B.mp3")
            regs = [e for e in sim.log.of("REGISTER") if e["name"] == "B.mp3"]
            self.assertTrue(regs[-1]["file_present"])
            st = sim.mirror_now()
            self.assertEqual(st["ready"], 4)
            self.assertEqual(sim.ingest.files,
                             {"A.mp3", "B.mp3", "C.mp3", "R1.mp3"})

    def test_unpicking_a_playlist_removes_its_songs(self):
        with Sim(settings=PICKED) as sim:
            setup(sim)
            sim.mirror_now()
        with Sim(settings={"mirrorPlaylists": MAIN}, keep_data=True) as sim:
            setup(sim)
            sim.ingest.files.update({"A.mp3", "B.mp3", "C.mp3", "R1.mp3"})
            sim.mirror_now()
            self.assertNotIn("R1.mp3", sim.ingest.files)
            self.assertIn("B.mp3", sim.ingest.files)  # still in Main

    def test_unreadable_playlist_deletes_nothing(self):
        with Sim(settings=PICKED) as sim:
            setup(sim)
            sim.mirror_now()
            del sim.fpp.playlists[FALCON]         # FPP API hiccup
            st = sim.mirror_now()
            self.assertIn("R1.mp3", sim.ingest.files)
            self.assertEqual(st["unreadable"], [FALCON])

    def test_missing_local_file_reported(self):
        with Sim(settings=PICKED) as sim:
            setup(sim)
            sim.fpp.playlists[MAIN]["mainPlaylist"].append(
                {"type": "both", "mediaName": "../secrets"})
            st = sim.mirror_now()
            self.assertEqual(st["missing"], 1)
            self.assertEqual(st["ready"], 4)

    def test_no_upload_in_first_seconds_of_a_track(self):
        with Sim(settings=PICKED) as sim:
            setup(sim)
            sim.daemon.PUSH_AHEAD_DELAY_S = 1.0
            sim.playlist_start(MAIN)
            time.sleep(0.1)
            t_cb, _ = sim.media("H.mp3")   # unpicked song playing
            sim.mirror_now()
            # (the playlist's own start-window uploads happen before t_cb)
            first = min(e["started"] for e in puts(sim)
                        if e["name"] != "H.mp3" and e["started"] > t_cb)
            self.assertGreaterEqual(first, t_cb + 0.95)

    def test_upload_throttled_during_show(self):
        with Sim(settings=dict(PICKED, mirrorMaxKBps="100")) as sim:
            setup(sim)
            sim.write_media("A.mp3", size=60 * 1024)
            sim.daemon._playlist_active = True
            sim.daemon._last_track_start = 0
            t0 = time.time()
            sim.daemon._mirror_one(fb.load_settings(), "A.mp3")
            # 60 KB at 100 KB/s -> about 0.6 s
            self.assertGreater(time.time() - t0, 0.45)
            sim.daemon._playlist_active = False
            sim.write_media("A.mp3", size=200 * 1024)
            t0 = time.time()
            sim.daemon._mirror_one(fb.load_settings(), "A.mp3")
            self.assertLess(time.time() - t0, 0.3)   # idle: full speed

    def test_song_start_unthrottles_background_upload(self):
        """A slow background upload of the very song that now starts must
        finish at full speed, not hold the song for the throttled time."""
        with Sim(settings=dict(PICKED, mirrorMaxKBps="20")) as sim:
            setup(sim)
            sim.write_media("C.mp3", size=200 * 1024)  # 10 s at 20 KB/s
            sim.daemon._mirror_want = {"C.mp3"}
            sim.daemon._playlist_active = True
            th = threading.Thread(target=sim.daemon._mirror_one,
                                  args=(fb.load_settings(), "C.mp3"))
            th.start()
            time.sleep(0.3)
            t0 = time.time()
            sim.media("C.mp3")
            self.assertLess(time.time() - t0, 2.0)
            th.join(5)
            self.assertEqual(len(puts(sim, "C.mp3")), 1)
            assert_present = [e for e in sim.log.of("PLAY")
                              if e["name"] == "C.mp3"]
            self.assertTrue(assert_present[0]["file_present"])

    def test_manifest_survives_restart(self):
        with Sim(settings=PICKED) as sim:
            setup(sim)
            sim.mirror_now()
        with Sim(settings=PICKED, keep_data=True) as sim:
            sim.ingest.files.update({"A.mp3", "B.mp3", "C.mp3", "R1.mp3"})
            for n in sim.ingest.files:
                sim.ingest.sizes[n] = 1000
            setup_playlists_only(sim)
            sim.media("A.mp3")
            self.assertEqual(puts(sim), [])


def setup_playlists_only(sim):
    sim.playlist(MAIN, MAIN_SONGS)
    sim.playlist(FALCON, FALCON_SONGS)


if __name__ == "__main__":
    unittest.main()
