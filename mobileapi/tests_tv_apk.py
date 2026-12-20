"""SyncUp for TVs without the Play Store (tv_apk.py; user, 20 Dec 2026): admin → TV app uploads, the checks on each
APK, the /tv page and its download. The APKs here are small made-up ones (a real binary manifest + signing block).
Files go to a temporary folder. Run: python manage.py test mobileapi.tests_tv_apk"""
import io
import shutil
import struct
import tempfile
import zipfile

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings

from . import tv_apk
from .models import TvApk


# --------------------------------------------------------------------------- making APKs
def _chunk(kind, header, body):
    return struct.pack("<HHI", kind, header, header + len(body)) + body


def axml(package="com.agani.syncup", code=21, name="16", debuggable=False, split=None):
    """A binary AndroidManifest.xml, as aapt2 writes it: string pool (UTF-16), resource map, <manifest>, <application>."""
    strings = ["versionCode", "versionName", "debuggable", "android", "http://schemas.android.com/apk/res/android",
               "package", "manifest", "application", package, name] + (["split", split] if split else [])
    ix = {s: i for i, s in enumerate(strings)}
    data, offsets = b"", []
    for s in strings:
        offsets.append(len(data))
        data += struct.pack("<H", len(s)) + s.encode("utf-16-le") + b"\0\0"
    data += b"\0" * (-len(data) % 4)
    start = 28 + 4 * len(strings)
    pool = _chunk(0x0001, 28, struct.pack("<IIIII", len(strings), 0, 0, start, 0) + b"".join(struct.pack("<I", o) for o in offsets) + data)
    resmap = _chunk(0x0180, 8, struct.pack("<III", 0x0101021B, 0x0101021C, 0x0101000F))
    none = 0xFFFFFFFF
    android = ix["http://schemas.android.com/apk/res/android"]

    def attr(ns, key, raw, dtype, value):
        return struct.pack("<IIIHBBI", ns, key, raw, 8, 0, dtype, value)

    def element(tag, attrs):
        body = struct.pack("<IIIIHHHHHH", 1, none, none, ix[tag], 20, 20, len(attrs), 0, 0, 0) + b"".join(attrs)
        return struct.pack("<HHI", 0x0102, 16, 8 + len(body)) + body

    man = [attr(android, ix["versionCode"], none, 0x10, code), attr(android, ix["versionName"], ix[name], 0x03, ix[name]),
           attr(none, ix["package"], ix[package], 0x03, ix[package])]
    if split:
        man.append(attr(none, ix["split"], ix[split], 0x03, ix[split]))
    app = [attr(android, ix["debuggable"], none, 0x12, 0xFFFFFFFF if debuggable else 0)]
    body = pool + resmap + element("manifest", man) + element("application", app)
    return struct.pack("<HHI", 0x0003, 8, 8 + len(body)) + body


def _lp(b):
    return struct.pack("<I", len(b)) + b


def apk(cert=b"cert-one", dex=True, signed=True, **manifest):
    """An APK: the manifest, maybe classes.dex, and an APK Signature Scheme v2 block holding [cert]."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("AndroidManifest.xml", axml(**manifest))
        if dex:
            z.writestr("classes.dex", b"dex\n035\0" + bytes(64))
        z.writestr("res/a.txt", b"x" * 300)
    raw = buf.getvalue()
    if not signed:
        return raw
    signed_data = _lp(b"") + _lp(_lp(cert)) + _lp(b"")  # digests, certificates, attributes
    signer = _lp(signed_data) + _lp(b"") + _lp(b"")
    value = _lp(_lp(signer))
    pairs = struct.pack("<QI", 4 + len(value), 0x7109871A) + value
    size = len(pairs) + 8 + 16
    block = struct.pack("<Q", size) + pairs + struct.pack("<Q", size) + b"APK Sig Block 42"
    eocd = raw.rfind(b"PK\x05\x06")
    cd = struct.unpack_from("<I", raw, eocd + 16)[0]
    out = bytearray(raw[:cd] + block + raw[cd:])
    struct.pack_into("<I", out, eocd + len(block) + 16, cd + len(block))
    return bytes(out)


class TvApkTests(TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        s = override_settings(TV_APK_DIR=self.dir, APP_LINK_FINGERPRINTS=[])
        s.enable()
        self.addCleanup(s.disable)
        self.client.force_login(get_user_model().objects.create_superuser("boss", "boss@example.org", "pw-123456"))

    def up(self, data, **extra):
        f = SimpleUploadedFile("app.apk", data, content_type="application/vnd.android.package-archive")
        return self.client.post("/mobile/tv-app/upload", {"apk": f, **extra}, follow=True)

    def said(self, r):
        return " ".join(str(m) for m in r.context["messages"])

    # ---- reading
    def test_reads_the_manifest_and_signing_key(self):
        path = f"{self.dir}/a.apk"
        open(path, "wb").write(apk(code=21, name="16"))
        info = tv_apk.inspect(path)
        self.assertEqual((info["version_code"], info["version_name"]), (21, "16"))
        self.assertEqual(len(info["cert"].split(":")), 32)

    # ---- uploads
    def test_upload_puts_it_on_the_tv_page_and_counts_downloads(self):
        data = apk(code=21, name="16")
        r = self.up(data, note="Release 16")
        self.assertIn("SyncUp 16 is now on the TV page", self.said(r))
        a = TvApk.objects.get()
        self.assertTrue(a.is_current)
        self.assertEqual((a.version_code, a.size, a.note), (21, len(data), "Release 16"))
        page = self.client.get("/tv")
        self.assertContains(page, "Download SyncUp")
        self.assertContains(page, "Version 16")
        self.assertEqual(self.client.head("/tv/SyncUp.apk").status_code, 200)
        d = self.client.get("/tv/SyncUp.apk")
        self.assertEqual(d["Content-Type"], "application/vnd.android.package-archive")
        self.assertIn('filename="SyncUp-16.apk"', d["Content-Disposition"])
        self.assertEqual(b"".join(d.streaming_content), data)
        self.assertEqual(TvApk.objects.get().downloads, 1)  # the HEAD didn't count
        j = self.client.get("/tv/latest.json").json()
        self.assertEqual((j["available"], j["version_code"], j["size"]), (True, 21, len(data)))
        self.assertTrue(j["url"].endswith("/tv/SyncUp.apk"))

    def test_refuses_what_isnt_a_syncup_release(self):
        cases = [
            (apk(debuggable=True), "debug (test) build"),
            (apk(package="com.example.other"), "different app (com.example.other)"),
            (apk(split="config.xhdpi"), "one piece of a split app"),
            (apk(dex=False), "no app code"),
            (apk(signed=False), "isn't signed"),
            (b"not a zip at all", "isn't an APK file"),
        ]
        for data, words in cases:
            with self.subTest(words):
                self.assertIn(words, self.said(self.up(data)))
        self.assertFalse(TvApk.objects.exists())
        self.assertEqual(self.client.get("/tv/SyncUp.apk").status_code, 404)
        self.assertContains(self.client.get("/tv"), "coming soon")
        self.assertEqual(self.client.get("/tv/latest.json").json(), {"available": False})

    def test_another_key_or_an_older_version_needs_a_tick(self):
        self.up(apk(code=21, cert=b"play"))
        r = self.up(apk(code=22, cert=b"other"))
        self.assertIn("different key", self.said(r))
        self.assertEqual(TvApk.objects.count(), 1)
        self.up(apk(code=22, cert=b"other"), other_key="yes")
        self.assertEqual(TvApk.objects.get(is_current=True).version_code, 22)
        r = self.up(apk(code=20, name="15", cert=b"other"))
        self.assertIn("older than the current", self.said(r))
        self.up(apk(code=20, name="15", cert=b"other"), older="yes")
        self.assertEqual(TvApk.objects.get(is_current=True).version_code, 20)

    def test_the_same_file_twice_is_refused(self):
        data = apk()
        self.up(data)
        self.assertIn("already uploaded", self.said(self.up(data)))

    def test_a_new_upload_replaces_the_old_one_file_and_all(self):
        import os
        for code in (21, 22, 23):
            self.up(apk(code=code, name=str(code)))
            self.assertEqual(list(TvApk.objects.values_list("version_code", flat=True)), [code])
            self.assertEqual(len(os.listdir(self.dir)), 1)
        d = self.client.get("/tv/SyncUp.apk")
        self.assertIn('filename="SyncUp-23.apk"', d["Content-Disposition"])
        d.close()
        # A refused upload leaves the one there alone.
        self.up(apk(code=24, debuggable=True))
        self.assertEqual(list(TvApk.objects.values_list("version_code", flat=True)), [23])
        self.assertEqual(len(os.listdir(self.dir)), 1)

    def test_remove(self):
        import os
        self.up(apk())
        a = TvApk.objects.get()
        self.assertContains(self.client.get("/mobile/tv-app"), "Upload and replace")
        self.client.post(f"/mobile/tv-app/{a.id}/delete")
        self.assertFalse(TvApk.objects.exists())
        self.assertEqual(os.listdir(self.dir), [])
        self.assertEqual(self.client.get("/tv/SyncUp.apk").status_code, 404)
        self.assertContains(self.client.get("/tv"), "coming soon")

    def test_a_missing_file_says_so(self):
        import os
        self.up(apk())
        for f in os.listdir(self.dir):
            os.remove(os.path.join(self.dir, f))
        self.assertContains(self.client.get("/mobile/tv-app"), "The file is missing on the server")
        self.assertContains(self.client.get("/tv"), "coming soon")

    def test_says_whether_it_has_the_play_key(self):
        path = f"{self.dir}/k.apk"
        open(path, "wb").write(apk(cert=b"play"))
        cert = tv_apk.signing_cert(path)
        with override_settings(APP_LINK_FINGERPRINTS=[cert.lower()]):
            self.assertIn("Signed with the Play key", self.said(self.up(apk(cert=b"play"))))
            self.assertContains(self.client.get("/mobile/tv-app"), "Google Play key")
        with override_settings(APP_LINK_FINGERPRINTS=["AA:BB"]):
            self.assertIn("isn't signed with the Play key", self.said(self.up(apk(code=22, cert=b"play"))))

    def test_admin_pages_are_for_the_superuser_only(self):
        self.client.logout()
        self.assertNotEqual(self.client.get("/mobile/tv-app").status_code, 200)
        r = self.client.post("/mobile/tv-app/upload", {"apk": SimpleUploadedFile("a.apk", apk())})
        self.assertNotEqual(r.status_code, 200)
        self.assertFalse(TvApk.objects.exists())
        self.assertEqual(self.client.get("/tv").status_code, 200)  # the TV page is for everyone
