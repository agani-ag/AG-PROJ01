"""Own Songs (Music → Online): the phones' list and play link (with its play count), and the Cloud gallery's
sign / add / delete. Made-up Cloudinary settings — nothing here talks to Cloudinary.
Run: python manage.py test mobileapi.tests_own_songs"""
import json

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from .models import OwnSong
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
        # Phones don't get the counts or where the file sits.
        self.assertNotIn("plays", got[0])
        self.assertNotIn("public_id", got[0])

    def test_play_goes_on_to_cloudinary_and_counts_only_from_the_start(self):
        s = song("Count")
        r = self.client.get(f"/app/v1/songs/{s.id}/play")
        self.assertEqual(r.status_code, 302)
        self.assertEqual(r["Location"], s.url)
        self.assertEqual(r["Cache-Control"], "no-store")
        self.client.get(f"/app/v1/songs/{s.id}/play", HTTP_RANGE="bytes=0-")
        self.client.get(f"/app/v1/songs/{s.id}/play", HTTP_RANGE="bytes=0-1023")
        # A seek, the rest of a half-kept song, a HEAD: not plays.
        self.client.get(f"/app/v1/songs/{s.id}/play", HTTP_RANGE="bytes=524288-")
        self.client.head(f"/app/v1/songs/{s.id}/play")
        s.refresh_from_db()
        self.assertEqual(s.plays, 3)

    def test_a_gone_song_is_a_404(self):
        r = self.client.get("/app/v1/songs/999/play")
        self.assertEqual(r.status_code, 404)
        self.assertEqual(r.json()["error"], "not_found")


@override_settings(**CLOUD)
class ConsoleTests(TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_superuser("boss", "boss@example.org", "pw")
        self.client.force_login(self.admin)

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
        self.assertEqual(p["tags"], "syncup_song")
        self.assertEqual(p["asset_folder"], "syncup/songs")
        sig = p.pop("signature")
        self.assertEqual(sig, expected_signature(p))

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
        song("One", bytes=1000, plays=4)
        song("Two", bytes=500, plays=1)
        r = self.client.get("/mobile/songs.json").json()
        self.assertEqual((r["bytes"], r["plays"], r["folder"]), (1500, 5, "syncup/songs"))
        self.assertEqual(sorted(s["plays"] for s in r["songs"]), [1, 4])
