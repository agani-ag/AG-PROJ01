"""Replace (user, 5 Dec 2026): a new file over an existing one, keeping its name and link — in the app's Cloud
(own folder), in the admin's Cloud gallery (every scope), and for Own Songs (new MP3 / new cover; the song's
listening numbers stay). Made-up Cloudinary settings — nothing here talks to Cloudinary.
Run: python manage.py test mobileapi.tests_cloud_replace"""
import json
from unittest import mock

import requests
from django.contrib.auth import get_user_model
from django.test import override_settings

from .models import CloudFile, OwnSong
from .tests_cloud_api import CLOUD, CloudTestCase, cloudinary_result, expected_signature
from .tests_own_songs import song


def signed_fields(p):
    """The params Cloudinary checks the signature over (everything but the signature and the API key)."""
    return {k: v for k, v in p.items() if k not in ("signature", "api_key")}


@override_settings(**CLOUD)
class AppReplaceTests(CloudTestCase):
    def setUp(self):
        super().setUp()
        self.asha, self.bala = self.person("Asha"), self.person("Bala")
        self.f = self.listed(self.asha, f"syncup/accounts/{self.asha.id}/Trips/beach_1a2b3c", name="Beach.jpg")

    def sign(self, who, **body):
        return self.post(who, "cloud/sign", {"action": "replace", "public_id": self.f.public_id, "resource_type": "image", **body})

    def test_over_the_same_file_with_its_folder_and_tags(self):
        r = self.sign(self.asha, name="sunset.png", mime="image/png")
        self.assertEqual(r.status_code, 200)
        d = r.json()
        p = d["params"]
        self.assertEqual(d["url"], "https://api.cloudinary.com/v1_1/demo-cloud/image/upload")
        self.assertEqual(d["name"], "Beach.jpg")  # the name it keeps
        self.assertEqual((p["public_id"], p["overwrite"], p["invalidate"]), (self.f.public_id, "true", "true"))
        self.assertEqual(p["asset_folder"], f"syncup/accounts/{self.asha.id}/Trips")
        self.assertEqual(p["tags"], f"syncup_cloud,acct_{self.asha.id}")
        self.assertEqual(p["signature"], expected_signature(signed_fields(p)))

    def test_only_the_same_kind(self):
        r = self.sign(self.asha, name="clip.mp4", mime="video/mp4")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json()["message"], "Replace it with a picture.")
        doc = self.listed(self.asha, f"syncup/accounts/{self.asha.id}/notes_1a2b3c.pdf", rtype="raw")
        r = self.post(self.asha, "cloud/sign", {"action": "replace", "public_id": doc.public_id, "resource_type": "raw",
                                                "name": "notes.docx", "mime": "application/msword"})
        self.assertEqual(r.status_code, 400)  # a document's id ends with its extension
        r = self.post(self.asha, "cloud/sign", {"action": "replace", "public_id": doc.public_id, "resource_type": "raw",
                                                "name": "Notes v2.PDF", "mime": "application/pdf"})
        self.assertEqual(r.status_code, 200)

    def test_never_someone_elses(self):
        self.assertEqual(self.sign(self.bala, name="x.jpg", mime="image/jpeg").status_code, 404)

    def test_the_replaced_file_keeps_its_name_on_the_list(self):
        result = cloudinary_result(self.f.public_id, version="1800000000", format="png", bytes=5555,
                                   secure_url=f"https://res.cloudinary.com/demo-cloud/image/upload/v1800000000/{self.f.public_id}.png")
        r = self.post(self.asha, "cloud/uploaded", {"result": result, "name": "Beach.jpg"})
        self.assertEqual(r.status_code, 200)
        f = CloudFile.objects.get()
        self.assertEqual((f.name, f.bytes, f.format, f.version), ("Beach.jpg", 5555, "png", "1800000000"))
        self.assertEqual(f.url, result["secure_url"])


@override_settings(**CLOUD)
class GalleryReplaceTests(CloudTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(get_user_model().objects.create_superuser("root", password="x"))
        self.lookup = mock.patch("mobileapi.cloud_sync.cloudinary_get")
        self.cloudinary_get = self.lookup.start()
        self.addCleanup(self.lookup.stop)

    def sign(self, **body):
        return self.client.post("/mobile/cloud/replace", json.dumps(body), content_type="application/json")

    def test_keeps_the_files_folder_and_tags_from_cloudinary(self):
        self.cloudinary_get.return_value = {"public_id": "devices/abc/IMG_1", "asset_folder": "devices/abc",
                                            "tags": ["devices", "image", "device_abc"]}
        r = self.sign(public_id="devices/abc/IMG_1", resource_type="image", name="new.jpg", mime="image/jpeg")
        self.assertEqual(r.status_code, 200)
        self.cloudinary_get.assert_called_once_with("resources/image/upload/devices/abc/IMG_1")
        p = r.json()["params"]
        self.assertEqual((p["public_id"], p["overwrite"], p["invalidate"]), ("devices/abc/IMG_1", "true", "true"))
        self.assertEqual((p["asset_folder"], p["tags"]), ("devices/abc", "devices,image,device_abc"))
        self.assertEqual(p["signature"], expected_signature(signed_fields(p)))

    def test_admins_only(self):
        self.client.logout()
        self.assertEqual(self.sign(public_id="a/b", resource_type="image", name="x.jpg", mime="image/jpeg").status_code, 403)

    def test_same_kind_only_and_not_songs(self):
        self.assertEqual(self.sign(public_id="a/b", resource_type="image", name="x.mp4", mime="video/mp4").status_code, 400)
        s = song("Mine")
        r = self.sign(public_id=s.public_id, resource_type="video", name="x.mp3", mime="audio/mpeg")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json()["error"], "own_song")
        self.cloudinary_get.assert_not_called()

    def test_gone_or_unreachable(self):
        gone = requests.Response()
        gone.status_code = 404
        self.cloudinary_get.side_effect = requests.HTTPError(response=gone)
        self.assertEqual(self.sign(public_id="a/b", resource_type="image", name="x.jpg", mime="image/jpeg").status_code, 404)
        self.cloudinary_get.side_effect = OSError("no network")
        self.assertEqual(self.sign(public_id="a/b", resource_type="image", name="x.jpg", mime="image/jpeg").status_code, 502)


@override_settings(**CLOUD)
class SongReplaceTests(CloudTestCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(get_user_model().objects.create_superuser("root", password="x"))
        self.s = song("Nee", public_id="syncup/songs/nee_a1b2c3", version="1700000000", cover_public_id="syncup/songs/covers/nee_d4e5f6",
                      cover_url="https://res.cloudinary.com/demo-cloud/image/upload/v1700000000/syncup/songs/covers/nee_d4e5f6.jpg",
                      plays=40, listeners=12, finished=30, song_set="demos", file_name="nee.mp3", album="Old album")

    def post(self, url, body):
        return self.client.post("/mobile/" + url, json.dumps(body), content_type="application/json")

    def test_sign_over_the_songs_own_mp3_and_cover(self):
        p = self.post("songs/sign", {"action": "replace", "id": self.s.id, "kind": "audio"}).json()["params"]
        self.assertEqual((p["public_id"], p["overwrite"], p["invalidate"]), (self.s.public_id, "true", "true"))
        self.assertEqual((p["asset_folder"], p["tags"]), ("syncup/songs/demos", "syncup_song,syncup_song_demos"))
        self.assertEqual(p["signature"], expected_signature(signed_fields(p)))
        p = self.post("songs/sign", {"action": "replace", "id": self.s.id, "kind": "cover"}).json()["params"]
        self.assertEqual((p["public_id"], p["overwrite"]), (self.s.cover_public_id, "true"))
        # A song without a cover gets its first.
        bare = song("Bare")
        d = self.post("songs/sign", {"action": "replace", "id": bare.id, "kind": "cover", "name": "bare.jpg"}).json()
        self.assertTrue(d["public_id"].startswith("syncup/songs/covers/bare_"))
        self.assertNotIn("overwrite", d["params"])

    def test_new_mp3_keeps_the_song_and_its_numbers(self):
        audio = cloudinary_result(self.s.public_id, version="1800000000", resource_type="video", format="mp3", bytes=7300000, duration=180.2,
                                  secure_url=f"https://res.cloudinary.com/demo-cloud/video/upload/v1800000000/{self.s.public_id}.mp3")
        r = self.post("songs/replace", {"id": self.s.id, "audio": audio, "file_name": "nee_v2.mp3",
                                        "tags": {"title": "Nee (new mix)", "artist": "Agani AG", "duration_ms": 180200, "lyrics": ""}})
        self.assertEqual(r.status_code, 200)
        s = OwnSong.objects.get(pk=self.s.pk)
        self.assertEqual((s.title, s.album, s.duration_ms, s.lyrics, s.bytes), ("Nee (new mix)", "Old album", 180200, "", 7300000))
        self.assertEqual((s.version, s.url, s.file_name), ("1800000000", audio["secure_url"], "nee_v2.mp3"))
        self.assertEqual((s.plays, s.listeners, s.finished, s.song_set), (40, 12, 30, "demos"))
        # Phones see the new version (they fetch it again).
        phone = self.client.get("/app/v1/songs").json()["songs"][0]
        self.assertEqual((phone["id"], phone["version"]), (s.id, "1800000000"))

    def test_new_cover(self):
        cover = cloudinary_result(self.s.cover_public_id, version="1800000001",
                                  secure_url=f"https://res.cloudinary.com/demo-cloud/image/upload/v1800000001/{self.s.cover_public_id}.jpg")
        r = self.post("songs/replace", {"id": self.s.id, "cover": cover})
        self.assertEqual(r.status_code, 200)
        s = OwnSong.objects.get(pk=self.s.pk)
        self.assertEqual(s.cover_url, cover["secure_url"])
        self.assertEqual((s.version, s.title), ("1700000000", "Nee"))  # the MP3 untouched

    def test_refuses_another_songs_file_or_nothing(self):
        other = cloudinary_result("syncup/songs/other_a1b2c3", resource_type="video")
        self.assertEqual(self.post("songs/replace", {"id": self.s.id, "audio": other}).status_code, 400)
        other_cover = cloudinary_result("syncup/songs/covers/other_d4e5f6")
        self.assertEqual(self.post("songs/replace", {"id": self.s.id, "cover": other_cover}).status_code, 400)
        unsigned = dict(cloudinary_result(self.s.public_id, resource_type="video"), signature="forged")
        self.assertEqual(self.post("songs/replace", {"id": self.s.id, "audio": unsigned}).status_code, 400)
        self.assertEqual(self.post("songs/replace", {"id": self.s.id}).status_code, 400)
        self.assertEqual(OwnSong.objects.get(pk=self.s.pk).version, "1700000000")
