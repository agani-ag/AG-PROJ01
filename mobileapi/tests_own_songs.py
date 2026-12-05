"""Own Songs (Music → Online): the phones' list, play link and play reports (the listening counts), and the Cloud
gallery's sign / add / delete / move. Made-up Cloudinary settings — nothing here talks to Cloudinary.
Run: python manage.py test mobileapi.tests_own_songs"""
import json
from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone

from . import own_songs
from .models import OwnSong, OwnSongDay
from .tests_cloud_api import CLOUD, SECRET, cloudinary_result, expected_signature


def song(title="Song", **extra):
    defaults = dict(public_id=f"syncup/songs/{title.lower()}_abc123", url=f"https://res.cloudinary.com/demo-cloud/video/upload/v1/syncup/songs/{title.lower()}.mp3",
                    title=title, artist="Agani AG", duration_ms=175000, lyrics="timed")
    defaults.update(extra)
    return OwnSong.objects.create(**defaults)


@override_settings(**CLOUD)
class PhonesTests(TestCase):
    def test_list_is_for_everyone_newest_first_with_full_play_links(self):
        a = song("First")
        b = song("Second", cover_url="https://res.cloudinary.com/demo-cloud/image/upload/c.jpg", lyrics="")
        r = self.client.get("/app/v1/songs")  # no sign-in
        self.assertEqual(r.status_code, 200)
        got = r.json()["songs"]
        self.assertEqual([s["id"] for s in got], [b.id, a.id])
        self.assertEqual(got[0]["play_url"], f"http://testserver/app/v1/songs/{b.id}/play")
        self.assertEqual(got[0]["cover_url"], "https://res.cloudinary.com/demo-cloud/image/upload/c.jpg")
        self.assertEqual(got[1]["lyrics"], "timed")
        self.assertEqual(got[1]["duration_ms"], 175000)
        self.assertEqual(got[1]["set"], "released")
        # Phones don't get the counts or where the file sits.
        self.assertNotIn("plays", got[0])
        self.assertNotIn("public_id", got[0])

    def test_play_goes_on_to_cloudinary_and_counts_nothing(self):
        s = song("Count")
        r = self.client.get(f"/app/v1/songs/{s.id}/play")
        self.assertEqual(r.status_code, 302)
        self.assertEqual(r["Location"], s.url)
        self.assertEqual(r["Cache-Control"], "no-store")
        self.client.head(f"/app/v1/songs/{s.id}/play")
        s.refresh_from_db()
        self.assertEqual(s.plays, 0)  # plays come from the phones' reports


@override_settings(**CLOUD)
class PlayedTests(TestCase):
    def setUp(self):
        cache.clear()  # the per-address limit

    def report(self, plays, **extra):
        return self.client.post("/app/v1/songs/played", json.dumps({"plays": plays}), content_type="application/json", **extra)

    def test_reports_count_plays_listeners_and_finishes(self):
        a, b = song("A"), song("B")
        now = int(timezone.now().timestamp() * 1000)
        r = self.report([
            {"song": a.id, "kind": "play", "first": True, "at": now},
            {"song": a.id, "kind": "finish", "at": now},
            {"song": a.id, "kind": "play", "first": False, "at": now},  # a replay from the kept copy
            {"song": b.id, "kind": "play", "first": True, "at": now},
        ])  # no sign-in, no phone ID
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["counted"], 4)
        a.refresh_from_db()
        b.refresh_from_db()
        self.assertEqual((a.plays, a.listeners, a.finished), (2, 1, 1))
        self.assertEqual((b.plays, b.listeners, b.finished), (1, 1, 0))
        day = OwnSongDay.objects.get(song=a)
        self.assertEqual((day.day, day.plays, day.listeners, day.finished), (timezone.localdate(), 2, 1, 1))

    def test_offline_plays_land_on_the_day_they_were_heard(self):
        a = song("A")
        three_days_ago = timezone.now() - timedelta(days=3)
        self.report([{"song": a.id, "kind": "play", "first": True, "at": int(three_days_ago.timestamp() * 1000)}])
        self.report([{"song": a.id, "kind": "play", "at": int(timezone.now().timestamp() * 1000)}])
        days = dict(OwnSongDay.objects.filter(song=a).values_list("day", "plays"))
        self.assertEqual(days, {timezone.localtime(three_days_ago).date(): 1, timezone.localdate(): 1})

    def test_a_phone_clock_thats_off_counts_today(self):
        a = song("A")
        in_a_year = timezone.now() + timedelta(days=365)
        self.report([
            {"song": a.id, "kind": "play", "at": int(in_a_year.timestamp() * 1000)},
            {"song": a.id, "kind": "play", "at": 5},  # 1970
            {"song": a.id, "kind": "play", "at": "soon"},
            {"song": a.id, "kind": "play"},
        ])
        self.assertEqual(list(OwnSongDay.objects.filter(song=a).values_list("day", "plays")), [(timezone.localdate(), 4)])

    def test_gone_songs_and_odd_reports_are_skipped_but_answered(self):
        a = song("A")
        r = self.report([
            {"song": 999, "kind": "play", "first": True},  # deleted since
            {"song": a.id, "kind": "skip"},
            {"song": a.id, "kind": "play", "first": "yes"},  # only true is a first play
            "play",
            {"kind": "play"},
        ])
        self.assertEqual(r.status_code, 200)  # the phone forgets them
        a.refresh_from_db()
        self.assertEqual((a.plays, a.listeners, a.finished), (1, 0, 0))

    def test_bad_requests(self):
        self.assertEqual(self.report("lots").status_code, 400)
        self.assertEqual(self.report([{"song": 1, "kind": "play"}] * (own_songs.PLAYED_MAX + 1)).status_code, 400)
        self.assertEqual(self.client.get("/app/v1/songs/played").status_code, 405)

    def test_one_address_is_limited(self):
        a = song("A")
        with mock.patch.object(own_songs, "PLAYED_PER_HOUR", 2):
            self.assertEqual(self.report([{"song": a.id, "kind": "play"}]).status_code, 200)
            self.assertEqual(self.report([{"song": a.id, "kind": "play"}]).status_code, 200)
            self.assertEqual(self.report([{"song": a.id, "kind": "play"}]).status_code, 429)
            # Another address isn't.
            self.assertEqual(self.report([{"song": a.id, "kind": "play"}], REMOTE_ADDR="10.0.0.9").status_code, 200)
        a.refresh_from_db()
        self.assertEqual(a.plays, 3)

    def test_a_gone_song_is_a_404(self):
        r = self.client.get("/app/v1/songs/999/play")
        self.assertEqual(r.status_code, 404)
        self.assertEqual(r.json()["error"], "not_found")


@override_settings(**CLOUD)
class ConsoleTests(TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_superuser("boss", "boss@example.org", "pw")
        self.client.force_login(self.admin)
        cache.clear()  # the once-a-minute catch-up
        # Never the real Cloudinary: its Admin API (search, update) is answered here, or unreachable.
        self.cloudinary = mock.patch("mobileapi.cloud_sync.cloudinary_post", side_effect=OSError("no network in tests"))
        self.cloudinary_post = self.cloudinary.start()
        self.addCleanup(self.cloudinary.stop)

    def post(self, url, body):
        return self.client.post("/mobile/" + url, json.dumps(body), content_type="application/json")

    def test_admins_only(self):
        self.client.logout()
        self.assertEqual(self.client.get("/mobile/songs.json").status_code, 403)
        staff = get_user_model().objects.create_user("staff", "s@example.org", "pw")
        self.client.force_login(staff)
        self.assertEqual(self.post("songs/sign", {"action": "upload", "kind": "audio", "name": "a.mp3"}).status_code, 403)

    def test_sign_upload_puts_songs_and_covers_in_their_folders(self):
        r = self.post("songs/sign", {"action": "upload", "kind": "audio", "name": "notification_nee.mp3"}).json()
        self.assertEqual(r["resource_type"], "video")
        self.assertEqual(r["url"], "https://api.cloudinary.com/v1_1/demo-cloud/video/upload")
        self.assertTrue(r["public_id"].startswith("syncup/songs/notification_nee_"))
        p = dict(r["params"])
        self.assertEqual(p.pop("api_key"), "111")
        self.assertEqual(p["tags"], "syncup_song,syncup_song_released")
        self.assertEqual(p["asset_folder"], "syncup/songs/released")
        sig = p.pop("signature")
        self.assertEqual(sig, expected_signature(p))
        demo = self.post("songs/sign", {"action": "upload", "kind": "audio", "name": "x.mp3", "set": "demos"}).json()
        self.assertTrue(demo["public_id"].startswith("syncup/songs/x_"))  # the link doesn't name the set
        self.assertEqual(demo["params"]["asset_folder"], "syncup/songs/demos")
        self.assertEqual(demo["params"]["tags"], "syncup_song,syncup_song_demos")

        c = self.post("songs/sign", {"action": "upload", "kind": "cover", "name": "notification_nee.jpg"}).json()
        self.assertEqual(c["resource_type"], "image")
        self.assertTrue(c["public_id"].startswith("syncup/songs/covers/notification_nee_"))
        self.assertEqual(c["params"]["asset_folder"], "syncup/songs/covers")
        self.assertEqual(self.post("songs/sign", {"action": "upload", "kind": "video"}).status_code, 400)

    def test_add_lists_a_signed_upload_with_its_tags(self):
        audio = cloudinary_result("syncup/songs/nee_a1b2c3", resource_type="video", format="mp3", bytes=7090761, duration=175.4,
                                  secure_url="https://res.cloudinary.com/demo-cloud/video/upload/v1700000000/syncup/songs/nee_a1b2c3.mp3")
        cover = cloudinary_result("syncup/songs/covers/nee_d4e5f6")
        r = self.post("songs/add", {
            "audio": audio, "cover": cover, "file_name": "C:\\fakepath\\notification_nee.mp3",
            "tags": {"title": "Notification நீ", "artist": "Agani AG", "album": "Notification நீ", "genre": "Pop",
                     "year": "2026", "duration_ms": 175440, "lyrics": "timed"},
        })
        self.assertEqual(r.status_code, 200)
        s = OwnSong.objects.get()
        self.assertEqual((s.title, s.artist, s.lyrics, s.duration_ms, s.bytes), ("Notification நீ", "Agani AG", "timed", 175440, 7090761))
        self.assertEqual(s.file_name, "notification_nee.mp3")
        self.assertEqual(s.url, audio["secure_url"])
        self.assertEqual(s.cover_public_id, "syncup/songs/covers/nee_d4e5f6")
        self.assertEqual(r.json()["song"]["plays"], 0)
        # The same upload reported again: still one song.
        self.post("songs/add", {"audio": audio, "tags": {"title": "Renamed"}})
        self.assertEqual(OwnSong.objects.count(), 1)
        self.assertEqual(OwnSong.objects.get().title, "Renamed")

    def test_add_puts_it_in_its_set(self):
        self.post("songs/add", {"audio": cloudinary_result("syncup/songs/d_a1b2c3", resource_type="video"), "set": "demos"})
        self.post("songs/add", {"audio": cloudinary_result("syncup/songs/e_a1b2c3", resource_type="video"), "set": "other"})
        self.assertEqual(dict(OwnSong.objects.values_list("public_id", "song_set")),
                         {"syncup/songs/d_a1b2c3": "demos", "syncup/songs/e_a1b2c3": "released"})

    def test_add_without_tags_uses_the_file_name_and_cloudinarys_length(self):
        audio = cloudinary_result("syncup/songs/plain_a1b2c3", resource_type="video", duration=61.5)
        self.post("songs/add", {"audio": audio, "file_name": "my_song.mp3", "tags": {"lyrics": "karaoke"}})
        s = OwnSong.objects.get()
        self.assertEqual((s.title, s.duration_ms, s.lyrics, s.cover_url), ("my_song", 61500, "", ""))

    def test_add_refuses_unsigned_or_misplaced_uploads(self):
        forged = cloudinary_result("syncup/songs/x_a1b2c3", resource_type="video", secret="not-the-secret")
        self.assertEqual(self.post("songs/add", {"audio": forged}).status_code, 400)
        elsewhere = cloudinary_result("syncup/accounts/5/x_a1b2c3", resource_type="video")
        self.assertEqual(self.post("songs/add", {"audio": elsewhere}).status_code, 400)
        a_cover_as_song = cloudinary_result("syncup/songs/covers/x_a1b2c3", resource_type="video")
        self.assertEqual(self.post("songs/add", {"audio": a_cover_as_song}).status_code, 400)
        picture = cloudinary_result("syncup/songs/x_a1b2c3", resource_type="image")
        self.assertEqual(self.post("songs/add", {"audio": picture}).status_code, 400)
        ok = cloudinary_result("syncup/songs/x_a1b2c3", resource_type="video")
        bad_cover = cloudinary_result("syncup/devices/x_a1b2c3")
        self.assertEqual(self.post("songs/add", {"audio": ok, "cover": bad_cover}).status_code, 400)
        self.assertFalse(OwnSong.objects.exists())

    def test_delete_signs_the_song_and_its_cover_then_takes_it_off(self):
        s = song("Gone", cover_public_id="syncup/songs/covers/gone_abc123", cover_url="https://example.org/c.jpg")
        r = self.post("songs/sign", {"action": "destroy", "id": s.id}).json()["destroy"]
        self.assertEqual([d["url"] for d in r], [
            "https://api.cloudinary.com/v1_1/demo-cloud/video/destroy",
            "https://api.cloudinary.com/v1_1/demo-cloud/image/destroy",
        ])
        p = dict(r[0]["params"])
        self.assertEqual(p["public_id"], s.public_id)
        p.pop("api_key")
        self.assertEqual(p.pop("signature"), expected_signature(p, SECRET))
        self.assertEqual(self.post("songs/deleted", {"id": s.id}).json()["removed"], 1)
        self.assertFalse(OwnSong.objects.exists())
        self.assertEqual(self.post("songs/sign", {"action": "destroy", "id": s.id}).status_code, 404)

    def test_console_list_has_plays_and_totals(self):
        one = song("One", bytes=1000, plays=4, listeners=2, finished=3)
        song("Two", bytes=500, plays=1, song_set="demos")
        today = timezone.localdate()
        OwnSongDay.objects.create(song=one, day=today, plays=2)
        OwnSongDay.objects.create(song=one, day=today - timedelta(days=6), plays=1)
        OwnSongDay.objects.create(song=one, day=today - timedelta(days=7), plays=1)  # not in the last 7 days
        r = self.client.get("/mobile/songs.json").json()
        self.assertEqual((r["bytes"], r["plays"], r["folder"]), (1500, 5, "syncup/songs"))
        self.assertEqual(sorted(s["plays"] for s in r["songs"]), [1, 4])
        self.assertEqual(r["sets"]["released"], {"songs": 1, "bytes": 1000, "plays": 4})
        self.assertEqual(r["sets"]["demos"], {"songs": 1, "bytes": 500, "plays": 1})
        got = {x["title"]: x for x in r["songs"]}
        self.assertEqual((got["One"]["week"], got["One"]["listeners"], got["One"]["finished"]), (3, 2, 3))
        self.assertEqual(got["Two"]["week"], 0)
        self.assertEqual(r["week"], 3)
        self.assertEqual(r["folders"], {"released": "syncup/songs/released", "demos": "syncup/songs/demos"})
        self.assertEqual(r["checked"], "unreachable")  # Cloudinary can't be reached in tests: nothing changed
        self.assertEqual(OwnSong.objects.count(), 2)

    def test_move_goes_to_cloudinary_first(self):
        s = song("Mover")
        self.cloudinary_post.side_effect = None
        self.cloudinary_post.return_value = {"public_id": s.public_id}
        r = self.post("songs/move", {"id": s.id, "set": "demos"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["song"]["set"], "demos")
        self.cloudinary_post.assert_called_once_with(
            f"resources/video/upload/{s.public_id}",
            {"asset_folder": "syncup/songs/demos", "tags": "syncup_song,syncup_song_demos"})
        s.refresh_from_db()
        self.assertEqual((s.song_set, s.plays), ("demos", 0))
        self.assertEqual(self.post("songs/move", {"id": s.id, "set": "elsewhere"}).status_code, 400)

    def test_move_that_cloudinary_refuses_changes_nothing(self):
        s = song("Stuck")
        r = self.post("songs/move", {"id": s.id, "set": "demos"})
        self.assertEqual(r.status_code, 502)
        s.refresh_from_db()
        self.assertEqual(s.song_set, "released")

    def test_catch_up_follows_cloudinarys_folders(self):
        old = timezone.now() - timedelta(hours=1)
        moved = song("Moved")
        gone = song("Gone")
        fresh = song("Fresh")
        stays = song("Stays")
        OwnSong.objects.filter(pk__in=[moved.pk, gone.pk, stays.pk]).update(created_at=old)
        found = [
            {"public_id": moved.public_id, "resource_type": "video", "asset_folder": "syncup/songs/demos"},
            {"public_id": stays.public_id, "resource_type": "video", "asset_folder": "syncup/songs/released"},
            {"public_id": "syncup/songs/covers/c", "resource_type": "image", "asset_folder": "syncup/songs/covers"},
        ]
        self.cloudinary_post.side_effect = None
        with mock.patch("mobileapi.cloud_sync.search_folder", return_value=(found, True)) as search:
            self.assertEqual(own_songs.sync_sets(), "checked")
            search.assert_called_once_with("syncup/songs")
            self.assertEqual(own_songs.sync_sets(), "recent")  # once a minute
        sets = dict(OwnSong.objects.values_list("title", "song_set"))
        self.assertEqual(sets, {"Moved": "demos", "Fresh": "released", "Stays": "released"})  # "Gone" left; "Fresh" is too new to judge
        self.cloudinary_post.assert_called_once_with(  # the moved song's tag follows its folder
            f"resources/video/upload/{moved.public_id}", {"asset_folder": "syncup/songs/demos", "tags": "syncup_song,syncup_song_demos"})

    def test_catch_up_with_a_partial_answer_takes_nothing_off(self):
        s = song("Kept")
        OwnSong.objects.filter(pk=s.pk).update(created_at=timezone.now() - timedelta(hours=1))
        self.assertEqual(own_songs.apply_sets([], complete=False), 0)
        self.assertTrue(OwnSong.objects.filter(pk=s.pk).exists())
