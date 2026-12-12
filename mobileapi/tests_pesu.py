"""Pesu, the anonymous chat (pesu.py, pesu_admin.py): IDs signed out and signed in, chats and requests, blocks,
reports and bans, uploads, merging an anonymous ID into an account, deleting, tidying, the public pages.
Made-up Cloudinary settings; no push or upload leaves the machine.
Run: python manage.py test mobileapi.tests_pesu"""
import json
from datetime import date, timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from . import pesu
from .models import (AppAccount, AppAuthToken, AppConfig, AppDevice, PesuBlock, PesuChat, PesuMessage, PesuReport,
                     PesuUser)
from .tests_cloud_api import CLOUD, cloudinary_result


def years_ago(n, days=0):
    t = timezone.localdate()
    return (date(t.year - n, t.month, 28 if (t.month, t.day) == (2, 29) else t.day) - timedelta(days=days)).isoformat()


ADULT = {"terms": True, "date_of_birth": "1990-05-01"}


@override_settings(**CLOUD)
class PesuCase(TestCase):
    def setUp(self):
        cache.clear()
        p = mock.patch("mobileapi.pesu.fcm.send_silent", return_value=(1, 0))
        self.push = p.start()
        self.addCleanup(p.stop)
        d = mock.patch("mobileapi.pesu.requests.delete")
        self.cloud_delete = d.start()
        self.addCleanup(d.stop)
        self.n = 0

    # ---- helpers
    def phone(self):
        self.n += 1
        return AppDevice.objects.create(device_id=f"dev-{self.n}", fcm_token=f"tok-{self.n}", device_secret=f"s-{self.n}")

    def anon(self, name="Anon"):
        """A signed-out phone that set up Pesu: (headers, user, device)."""
        dev = self.phone()
        r = self.call("post", "pesu/start", {**ADULT, "name": name, "device_id": dev.device_id,
                                            "device_secret": dev.device_secret})
        self.assertEqual(r.status_code, 200, r.content)
        key = r.json()["key"]
        return {"HTTP_X_PESU_KEY": key}, PesuUser.objects.get(code=r.json()["me"]["code"]), dev

    def account(self, name, phone=None, born=date(1990, 5, 1)):
        a = AppAccount.objects.create(name=name, email=f"{name.lower()}@example.org", phone=phone, date_of_birth=born)
        return a, {"HTTP_AUTHORIZATION": f"Bearer {AppAuthToken.issue(a).key}"}

    def signed_in(self, name, phone=None):
        a, h = self.account(name, phone)
        dev = self.phone()
        dev.account = a
        dev.save()
        r = self.call("post", "pesu/start", {"terms": True, "name": name}, h)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertIsNone(r.json()["key"])
        return h, PesuUser.objects.get(account=a), a

    def call(self, method, url, body=None, headers=None):
        headers = headers or {}
        if method == "get":
            return self.client.get("/app/v1/" + url, body or {}, **headers)
        return self.client.post("/app/v1/" + url, json.dumps(body or {}), content_type="application/json", **headers)

    def start_chat(self, h, to, text="hi"):
        return self.call("post", "pesu/chats/start", {"to": to.shown_code.lower(), "text": text}, h)


class IdentityTests(PesuCase):
    def test_signed_out_needs_a_date_of_birth_18_plus_the_rules_and_a_registered_phone(self):
        dev = self.phone()
        phone = {"device_id": dev.device_id, "device_secret": dev.device_secret}
        no_dob = self.call("post", "pesu/start", {"terms": True, **phone})
        self.assertEqual((no_dob.status_code, no_dob.json().get("dob")), (400, True))
        young = self.call("post", "pesu/start", {"terms": True, "date_of_birth": years_ago(17), **phone})
        self.assertEqual((young.status_code, young.json().get("under_age")), (403, True))
        self.assertEqual(self.call("post", "pesu/start", {"date_of_birth": years_ago(30), **phone}).status_code, 400)  # rules
        self.assertEqual(self.call("post", "pesu/start", {**ADULT}).status_code, 400)                                 # no phone
        self.assertEqual(self.call("post", "pesu/start", {**ADULT, "device_id": dev.device_id,
                                                          "device_secret": "wrong"}).status_code, 400)
        self.assertEqual(self.call("post", "pesu/start", {**ADULT, **phone}).status_code, 200)
        self.assertEqual(PesuUser.objects.count(), 1)

    def test_signed_in_uses_the_accounts_date_of_birth(self):
        _, young = self.account("Teen", born=date.fromisoformat(years_ago(16)))
        r = self.call("post", "pesu/start", {"terms": True, "date_of_birth": years_ago(30)}, young)  # can't override it
        self.assertEqual(r.status_code, 403)
        account, none_yet = self.account("Nila", born=None)
        self.assertEqual(self.call("post", "pesu/start", {"terms": True}, none_yet).json().get("dob"), True)
        self.assertEqual(self.call("post", "pesu/start", {"terms": True, "date_of_birth": "1995-03-04"}, none_yet).status_code, 200)
        account.refresh_from_db()
        self.assertEqual(account.date_of_birth, date(1995, 3, 4))  # saved to the account

    def test_the_key_proves_who_you_are_and_only_its_hash_is_kept(self):
        h, user, dev = self.anon("Kavi")
        code, secret = h["HTTP_X_PESU_KEY"].split(".")
        self.assertEqual(user.code, code)
        self.assertNotIn(secret, user.key_hash)
        self.assertEqual(user.device, dev)
        me = self.call("get", "pesu/me", headers=h).json()["me"]
        self.assertEqual((me["name"], me["shown"], me["account"]), ("Kavi", user.shown_code, False))
        self.assertIsNone(self.call("get", "pesu/me", headers={"HTTP_X_PESU_KEY": f"{code}.nope"}).json()["me"])
        self.assertEqual(self.call("get", "pesu/chats", headers={"HTTP_X_PESU_KEY": f"{code}.nope"}).status_code, 404)

    def test_settings_change(self):
        h, user, _ = self.anon()
        d = self.call("post", "pesu/me", {"name": "  Mani ", "requests_first": True, "findable": False}, h).json()["me"]
        self.assertEqual((d["name"], d["requests_first"], d["findable"]), ("Mani", True, False))

    def test_signed_in_is_one_id_on_every_phone(self):
        h, user, account = self.signed_in("Asha")
        again = self.call("post", "pesu/start", {"terms": True}, h).json()
        self.assertEqual(again["me"]["code"], user.code)
        self.assertTrue(again["me"]["account"])
        self.assertEqual(PesuUser.objects.count(), 1)

    def test_a_few_new_ids_per_phone_a_day(self):
        dev = self.phone()
        body = {**ADULT, "device_id": dev.device_id, "device_secret": dev.device_secret}
        for _ in range(pesu.NEW_IDS_PER_PHONE_PER_DAY):
            self.assertEqual(self.call("post", "pesu/start", body).status_code, 200)
        self.assertEqual(self.call("post", "pesu/start", body).status_code, 429)

    def test_switched_off(self):
        h, _, _ = self.anon()
        cfg = AppConfig.load()
        cfg.pesu_enabled = False
        cfg.save()
        r = self.call("get", "pesu/chats", headers=h)
        self.assertEqual(r.status_code, 403)
        self.assertTrue(r.json()["off"])


class ChatTests(PesuCase):
    def test_message_by_id_opens_a_chat_and_nudges_silently(self):
        ha, a, _ = self.anon("A")
        hb, b, devb = self.anon("B")
        r = self.start_chat(ha, b, "vanakkam")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["chat"]["state"], "open")
        tokens, data = self.push.call_args.args
        self.assertEqual(tokens, [devb.fcm_token])
        self.assertEqual(data["type"], "pesu")
        self.assertNotIn("vanakkam", json.dumps(data))  # no message text through Firebase
        d = self.call("get", "pesu/chats", headers=hb).json()
        self.assertEqual(len(d["chats"]), 1)
        self.assertEqual((d["chats"][0]["unread"], d["chats"][0]["last"]["text"]), (1, "vanakkam"))
        self.assertEqual(d["chats"][0]["peer"]["code"], a.code)

    def test_opening_a_chat_without_a_message_tells_them_nothing(self):
        """New chat has no message box (user, 12 Dec 2026): the chat opens for me; they see it, and get a nudge,
        only with my first message."""
        ha, a, _ = self.anon("A")
        hb, b, _ = self.anon("B")
        r = self.call("post", "pesu/chats/start", {"to": b.code}, ha)
        self.assertEqual(r.status_code, 200, r.content)
        chat_id = r.json()["chat"]["id"]
        self.push.assert_not_called()
        self.assertEqual([c["id"] for c in self.call("get", "pesu/chats", headers=ha).json()["chats"]], [chat_id])
        self.assertEqual(self.call("get", "pesu/chats", headers=hb).json()["chats"], [])
        self.assertEqual(self.call("post", f"pesu/chats/{chat_id}/send", {"text": "hello"}, ha).status_code, 200)
        self.assertEqual([c["id"] for c in self.call("get", "pesu/chats", headers=hb).json()["chats"]], [chat_id])
        self.assertTrue(self.push.called)

    def test_reading_marks_read_and_pages(self):
        ha, a, _ = self.anon("A")
        hb, b, _ = self.anon("B")
        chat_id = self.start_chat(ha, b, "m0").json()["chat"]["id"]
        for i in range(1, 60):
            PesuMessage.objects.create(chat_id=chat_id, sender=a, text=f"m{i}")
        page = self.call("get", f"pesu/chats/{chat_id}", headers=hb).json()
        self.assertEqual(len(page["messages"]), 50)
        self.assertTrue(page["has_more"])
        older = self.call("get", f"pesu/chats/{chat_id}", {"before": page["messages"][0]["id"]}, hb).json()
        self.assertEqual([m["text"] for m in older["messages"]], [f"m{i}" for i in range(10)])
        self.assertEqual(self.call("get", "pesu/chats", headers=hb).json()["chats"][0]["unread"], 0)
        self.assertEqual(self.call("get", "pesu/chats", headers=ha).json()["chats"][0]["peer_read"],
                         page["messages"][-1]["id"])

    def test_wrong_or_own_or_banned_id(self):
        ha, a, _ = self.anon("A")
        self.assertEqual(self.call("post", "pesu/chats/start", {"to": "ZZZZ-ZZZZ"}, ha).status_code, 404)
        self.assertEqual(self.start_chat(ha, a).status_code, 400)
        _, b, _ = self.anon("B")
        PesuUser.objects.filter(pk=b.pk).update(banned_at=timezone.now())
        self.assertEqual(self.start_chat(ha, b).status_code, 404)

    def test_someone_elses_chat_is_not_found(self):
        ha, _, _ = self.anon("A")
        _, b, _ = self.anon("B")
        hc, _, _ = self.anon("C")
        chat_id = self.start_chat(ha, b).json()["chat"]["id"]
        self.assertEqual(self.call("get", f"pesu/chats/{chat_id}", headers=hc).status_code, 404)
        self.assertEqual(self.call("post", f"pesu/chats/{chat_id}/send", {"text": "x"}, hc).status_code, 404)

    def test_hide_then_both_hide_deletes(self):
        ha, _, _ = self.anon("A")
        hb, b, _ = self.anon("B")
        chat_id = self.start_chat(ha, b).json()["chat"]["id"]
        self.call("post", f"pesu/chats/{chat_id}/hide", headers=ha)
        self.assertEqual(self.call("get", "pesu/chats", headers=ha).json()["chats"], [])
        self.assertTrue(PesuChat.objects.filter(pk=chat_id).exists())
        self.call("post", f"pesu/chats/{chat_id}/send", {"text": "still there?"}, hb)  # comes back for A
        self.assertEqual(len(self.call("get", "pesu/chats", headers=ha).json()["chats"]), 1)
        self.call("post", f"pesu/chats/{chat_id}/hide", headers=ha)
        self.call("post", f"pesu/chats/{chat_id}/hide", headers=hb)
        self.assertFalse(PesuChat.objects.filter(pk=chat_id).exists())

    def test_sending_too_fast(self):
        ha, _, _ = self.anon("A")
        _, b, _ = self.anon("B")
        chat_id = self.start_chat(ha, b).json()["chat"]["id"]
        codes = [self.call("post", f"pesu/chats/{chat_id}/send", {"text": "x"}, ha).status_code
                 for _ in range(pesu.SEND_PER_MINUTE)]
        self.assertEqual(codes[-1], 429)


class RequestTests(PesuCase):
    def test_their_setting_makes_it_a_request_with_a_few_messages(self):
        ha, a, _ = self.anon("A")
        hb, b, _ = self.anon("B")
        self.call("post", "pesu/me", {"requests_first": True}, hb)
        chat = self.start_chat(ha, b, "hello").json()["chat"]
        self.assertEqual((chat["state"], chat["i_asked"]), ("request", True))
        self.assertEqual(self.push.call_args.args[1]["what"], "request")
        for i in range(pesu.PENDING_MESSAGES - 1):
            self.assertEqual(self.call("post", f"pesu/chats/{chat['id']}/send", {"text": f"{i}"}, ha).status_code, 200)
        self.assertEqual(self.call("post", f"pesu/chats/{chat['id']}/send", {"text": "more"}, ha).status_code, 403)
        d = self.call("get", "pesu/chats", headers=hb).json()
        self.assertEqual((d["chats"], len(d["requests"])), ([], 1))
        # Looking at a request doesn't tell the sender it was seen.
        self.call("get", f"pesu/chats/{chat['id']}", headers=hb)
        self.assertEqual(PesuChat.objects.get().b_read, 0)
        self.assertEqual(self.call("post", f"pesu/chats/{chat['id']}/accept", headers=hb).json()["chat"]["state"], "open")
        self.assertEqual(self.push.call_args.args[1]["what"], "accepted")
        self.assertEqual(self.call("post", f"pesu/chats/{chat['id']}/send", {"text": "more"}, ha).status_code, 200)

    def test_a_request_read_before_accepting_is_read_once_accepted(self):
        ha, _, _ = self.anon("A")
        hb, b, _ = self.anon("B")
        self.call("post", "pesu/me", {"requests_first": True}, hb)
        chat_id = self.start_chat(ha, b, "hello").json()["chat"]["id"]
        last = self.call("get", f"pesu/chats/{chat_id}", headers=hb).json()["messages"][-1]["id"]
        self.call("post", f"pesu/chats/{chat_id}/accept", headers=hb)
        self.call("get", f"pesu/chats/{chat_id}", {"after": last}, hb)  # the screen's next poll: nothing new
        self.assertEqual(self.call("get", "pesu/chats", headers=hb).json()["chats"][0]["unread"], 0)

    def test_decline(self):
        ha, _, _ = self.anon("A")
        hb, b, _ = self.anon("B")
        self.call("post", "pesu/me", {"requests_first": True}, hb)
        chat_id = self.start_chat(ha, b).json()["chat"]["id"]
        self.assertEqual(self.call("post", f"pesu/chats/{chat_id}/accept", headers=ha).status_code, 400)  # not theirs
        self.call("post", f"pesu/chats/{chat_id}/decline", headers=hb)
        self.assertEqual(self.call("get", "pesu/chats", headers=hb).json()["requests"], [])
        self.assertEqual(self.call("get", "pesu/chats", headers=ha).json()["chats"][0]["state"], "declined")
        self.assertEqual(self.call("post", f"pesu/chats/{chat_id}/send", {"text": "?"}, ha).status_code, 403)

    def test_replying_or_reaching_back_says_yes(self):
        ha, a, _ = self.anon("A")
        hb, b, _ = self.anon("B")
        self.call("post", "pesu/me", {"requests_first": True}, hb)
        chat_id = self.start_chat(ha, b).json()["chat"]["id"]
        self.assertEqual(self.start_chat(hb, a, "hi back").json()["chat"]["state"], "open")
        self.assertEqual(PesuChat.objects.get(pk=chat_id).state, "open")

    def test_find_by_email_or_phone_is_always_a_request(self):
        ha, a, _ = self.signed_in("Asha")
        hb, b, bala = self.signed_in("Bala", phone="+919876543210")
        r = self.call("post", "pesu/find", {"q": "98765 43210", "text": "It's Asha"}, ha)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual((r.json()["chat"]["state"], r.json()["chat"]["via"]), ("request", "find"))
        self.assertEqual(self.call("get", "pesu/chats", headers=hb).json()["requests"][0]["last"]["text"], "It's Asha")
        self.assertEqual(self.call("post", "pesu/find", {"q": "ASHA@example.org"}, hb).status_code, 200)

    def test_find_needs_sign_in_and_findable(self):
        hx, _, _ = self.anon()
        self.assertEqual(self.call("post", "pesu/find", {"q": "bala@example.org"}, hx).status_code, 403)
        ha, _, _ = self.signed_in("Asha")
        hb, _, _ = self.signed_in("Bala")
        self.call("post", "pesu/me", {"findable": False}, hb)
        self.assertEqual(self.call("post", "pesu/find", {"q": "bala@example.org"}, ha).status_code, 404)
        self.assertEqual(self.call("post", "pesu/find", {"q": "nobody@example.org"}, ha).status_code, 404)

    def test_find_is_limited_each_day(self):
        ha, _, _ = self.signed_in("Asha")
        for _ in range(pesu.FINDS_PER_DAY):
            self.call("post", "pesu/find", {"q": "nobody@example.org"}, ha)
        self.assertEqual(self.call("post", "pesu/find", {"q": "nobody@example.org"}, ha).status_code, 429)


class BlockReportTests(PesuCase):
    def test_block_stops_messages_both_ways_and_hides_requests(self):
        ha, a, _ = self.anon("A")
        hb, b, _ = self.anon("B")
        chat_id = self.start_chat(ha, b).json()["chat"]["id"]
        self.call("post", "pesu/block", {"code": a.shown_code}, hb)
        self.assertEqual(self.call("post", f"pesu/chats/{chat_id}/send", {"text": "x"}, ha).status_code, 403)
        self.assertEqual(self.call("post", f"pesu/chats/{chat_id}/send", {"text": "x"}, hb).status_code, 400)
        self.assertTrue(self.call("get", "pesu/chats", headers=hb).json()["chats"][0]["blocked"])
        self.assertEqual(self.call("get", "pesu/blocked", headers=hb).json()["blocked"][0]["code"], a.code)
        hc, c, _ = self.anon("C")
        self.call("post", "pesu/block", {"code": c.code}, hb)
        self.assertEqual(self.start_chat(hc, b).status_code, 404)  # looks like a wrong ID
        self.call("post", "pesu/unblock", {"code": a.code}, hb)
        self.assertEqual(self.call("post", f"pesu/chats/{chat_id}/send", {"text": "x"}, ha).status_code, 200)

    def test_report_keeps_a_snapshot_and_can_block(self):
        ha, a, _ = self.anon("A")
        hb, b, _ = self.anon("B")
        chat_id = self.start_chat(ha, b, "nasty").json()["chat"]["id"]
        r = self.call("post", f"pesu/chats/{chat_id}/report", {"reason": "abuse", "note": "rude", "block": True}, hb)
        self.assertEqual(r.status_code, 200)
        rep = PesuReport.objects.get()
        self.assertEqual((rep.who_code, rep.by_code, rep.reason, rep.note), (a.code, b.code, "abuse", "rude"))
        self.assertEqual(rep.snapshot[0]["text"], "nasty")
        self.assertTrue(PesuBlock.objects.filter(by=b, who=a).exists())
        self.call("post", f"pesu/chats/{chat_id}/report", {"reason": "abuse"}, hb)
        self.assertEqual(PesuReport.objects.count(), 1)  # once while it's open

    def test_admin_reads_only_reported_chats_and_bans_stick_to_the_phone(self):
        ha, a, deva = self.anon("A")
        hb, b, _ = self.anon("B")
        chat_id = self.start_chat(ha, b, "buy crypto now").json()["chat"]["id"]
        self.call("post", f"pesu/chats/{chat_id}/report", {"reason": "spam"}, hb)
        admin = get_user_model().objects.create_superuser("boss", "boss@example.org", "pw-123456")
        self.client.force_login(admin)
        page = self.client.get("/mobile/pesu")
        self.assertContains(page, "Spam or scam")
        self.assertNotContains(page, "buy crypto now")  # the list never shows chat text
        rep = PesuReport.objects.get()
        self.assertContains(self.client.get(f"/mobile/pesu/reports/{rep.pk}"), "buy crypto now")
        self.client.post(f"/mobile/pesu/reports/{rep.pk}/action", {"action": "ban"})
        rep.refresh_from_db()
        self.assertEqual(rep.status, "banned")
        self.client.logout()
        r = self.call("post", f"pesu/chats/{chat_id}/send", {"text": "again"}, ha)
        self.assertEqual(r.status_code, 403)
        self.assertTrue(r.json()["banned"])
        self.assertTrue(self.call("get", "pesu/me", headers=ha).json()["me"]["banned"])
        again = self.call("post", "pesu/start", {**ADULT, "device_id": deva.device_id,
                                                  "device_secret": deva.device_secret})
        self.assertEqual(again.status_code, 403)  # no fresh ID on the same phone
        self.client.force_login(admin)
        self.client.post(f"/mobile/pesu/reports/{rep.pk}/action", {"action": "unban"})
        self.client.logout()
        self.assertEqual(self.call("post", f"pesu/chats/{chat_id}/send", {"text": "sorry"}, ha).status_code, 200)

    def test_admin_switch_and_delete_chat(self):
        ha, _, _ = self.anon("A")
        hb, b, _ = self.anon("B")
        chat_id = self.start_chat(ha, b, "x").json()["chat"]["id"]
        self.call("post", f"pesu/chats/{chat_id}/report", {"reason": "other"}, hb)
        rep = PesuReport.objects.get()
        self.client.force_login(get_user_model().objects.create_superuser("boss", "boss@example.org", "pw-123456"))
        self.client.post(f"/mobile/pesu/reports/{rep.pk}/action", {"action": "delete_chat"})
        self.assertFalse(PesuChat.objects.exists())
        rep.refresh_from_db()
        self.assertEqual(rep.snapshot[0]["text"], "x")
        self.client.post("/mobile/pesu/save", {})
        self.assertFalse(AppConfig.load().pesu_enabled)


class MediaTests(PesuCase):
    def media(self, user, name="m1", resource_type="image"):
        return cloudinary_result(f"syncup/pesu/{user.id}/{name}", resource_type=resource_type, duration="3.5")

    def test_signed_upload_per_kind(self):
        h, user, _ = self.anon()
        img = self.call("post", "pesu/media", {"kind": "image"}, h).json()
        self.assertTrue(img["url"].endswith("/image/upload"))
        self.assertTrue(img["params"]["public_id"].startswith(f"syncup/pesu/{user.id}/"))
        self.assertEqual(img["max_bytes"], pesu.IMAGE_MAX_BYTES)
        voice = self.call("post", "pesu/media", {"kind": "audio"}, h).json()
        self.assertTrue(voice["url"].endswith("/video/upload"))
        self.assertEqual(self.call("post", "pesu/media", {"kind": "exe"}, h).status_code, 400)

    def test_gif_is_kept_as_mp4(self):
        # A GIF goes up as a video and Cloudinary stores it as MP4 (signed, so the phone can't change it).
        h, user, _ = self.anon()
        gif = self.call("post", "pesu/media", {"kind": "video", "gif": True}, h).json()
        self.assertTrue(gif["url"].endswith("/video/upload"))
        self.assertEqual(gif["params"]["format"], "mp4")
        signed = {k: v for k, v in gif["params"].items() if k not in ("signature", "api_key")}
        self.assertEqual(gif["params"]["signature"], pesu.cloud_api.sign(signed, pesu.cloud_api.keys()[1]))
        plain = self.call("post", "pesu/media", {"kind": "video"}, h).json()
        self.assertNotIn("format", plain["params"])
        self.assertNotIn("format", self.call("post", "pesu/media", {"kind": "image", "gif": True}, h).json()["params"])

    def test_real_uploads_attach_and_others_are_refused(self):
        ha, a, _ = self.anon("A")
        hb, b, _ = self.anon("B")
        chat_id = self.start_chat(ha, b).json()["chat"]["id"]
        ok = self.call("post", f"pesu/chats/{chat_id}/send",
                       {"media": {"kind": "video", "result": self.media(a, resource_type="video")}}, ha)
        self.assertEqual(ok.status_code, 200, ok.content)
        m = ok.json()["message"]["media"]
        self.assertEqual((m["kind"], m["seconds"], m["width"]), ("video", 3.5, 10))
        for bad in ({"kind": "image", "result": self.media(b)},                         # someone else's folder
                    {"kind": "image", "result": self.media(a, resource_type="video")},  # not what it says
                    {"kind": "image", "result": {**self.media(a), "signature": "x"}},
                    {"kind": "image", "result": {**self.media(a), "secure_url": "https://evil.example/x.jpg"}}):
            self.assertEqual(self.call("post", f"pesu/chats/{chat_id}/send", {"media": bad}, ha).status_code, 400)


class LifecycleTests(PesuCase):
    def test_signing_in_brings_the_anonymous_id_into_an_account_without_one(self):
        h, anon, _ = self.anon("A")
        account, bearer = self.account("Asha")
        both = {**h, **bearer}
        me = self.call("get", "pesu/me", headers=both).json()["me"]
        self.assertEqual((me["code"], me["account"]), (anon.code, True))
        anon.refresh_from_db()
        self.assertEqual((anon.account, anon.key_hash), (account, ""))
        self.assertIsNone(self.call("get", "pesu/me", headers=h).json()["me"])  # the key alone no longer works

    def test_signing_in_merges_into_the_accounts_id(self):
        hb, b, _ = self.anon("B")
        hc, c, _ = self.anon("C")
        hx, x, _ = self.anon("X")
        bearer, mine, account = self.signed_in("Asha")
        self.start_chat(bearer, b, "from my account")           # the account already talks to B
        self.start_chat(hx, b, "from my old phone ID")          # the anonymous ID talks to B and C
        self.start_chat(hx, c, "hi C")
        self.call("post", "pesu/block", {"code": c.code}, hb)
        self.call("get", "pesu/me", headers={**hx, **bearer})
        self.assertFalse(PesuUser.objects.filter(pk=x.pk).exists())
        chats = self.call("get", "pesu/chats", headers=bearer).json()["chats"]
        self.assertEqual(sorted(ch["peer"]["code"] for ch in chats), sorted([b.code, c.code]))
        with_b = PesuChat.objects.get(Q_between(mine, b))
        self.assertEqual(PesuMessage.objects.filter(chat=with_b).count(), 2)
        self.assertTrue(all(m.sender_id == mine.id for m in PesuMessage.objects.filter(chat=with_b)))

    def test_delete_my_id_removes_chats_and_uploads(self):
        ha, a, _ = self.anon("A")
        hb, b, _ = self.anon("B")
        chat_id = self.start_chat(ha, b).json()["chat"]["id"]
        PesuMessage.objects.create(chat_id=chat_id, sender=b, media_kind="image", media_url="u",
                                   media_public_id=f"syncup/pesu/{b.id}/p")
        self.call("post", "pesu/me/delete", headers=ha)
        self.assertFalse(PesuUser.objects.filter(pk=a.pk).exists())
        self.assertFalse(PesuChat.objects.exists())
        self.assertIn(("public_ids[]", f"syncup/pesu/{b.id}/p"), self.cloud_delete.call_args.kwargs["params"])

    def test_uploads_in_an_open_report_are_kept(self):
        ha, a, _ = self.anon("A")
        hb, b, _ = self.anon("B")
        chat_id = self.start_chat(ha, b).json()["chat"]["id"]
        PesuMessage.objects.create(chat_id=chat_id, sender=a, media_kind="image", media_url="u",
                                   media_public_id=f"syncup/pesu/{a.id}/evidence")
        self.call("post", f"pesu/chats/{chat_id}/report", {"reason": "sexual"}, hb)
        self.call("post", "pesu/me/delete", headers=ha)
        self.cloud_delete.assert_not_called()
        self.assertEqual(PesuReport.objects.get().snapshot[-1]["public_id"], f"syncup/pesu/{a.id}/evidence")

    def test_deleting_the_account_deletes_its_pesu(self):
        bearer, mine, account = self.signed_in("Asha")
        hb, b, _ = self.anon("B")
        chat_id = self.start_chat(bearer, b).json()["chat"]["id"]
        PesuMessage.objects.create(chat_id=chat_id, sender=mine, media_kind="audio", media_url="u",
                                   media_public_id=f"syncup/pesu/{mine.id}/v")
        self.assertEqual(self.call("post", "account/delete", headers=bearer).status_code, 200)
        self.assertFalse(PesuUser.objects.filter(pk=mine.pk).exists())
        self.assertFalse(PesuChat.objects.exists())
        self.assertIn("/resources/video/upload", self.cloud_delete.call_args.args[0])  # voice notes are "video"

    def test_cleanup_follows_the_chat_retention_and_keeps_unread(self):
        ha, a, _ = self.anon("A")
        hb, b, _ = self.anon("B")
        chat_id = self.start_chat(ha, b, "new").json()["chat"]["id"]
        long_ago = timezone.now() - timedelta(days=31)
        read = PesuMessage.objects.create(chat_id=chat_id, sender=a, text="read")
        unread = PesuMessage.objects.create(chat_id=chat_id, sender=a, text="unread")
        PesuMessage.objects.filter(pk__in=[read.pk, unread.pk]).update(created_at=long_ago)
        PesuChat.objects.filter(pk=chat_id).update(b_read=read.pk)  # B read the first one only
        cfg = AppConfig.load()
        cfg.cleanup_chat_days = 0  # keep forever
        cfg.save()
        self.assertNotIn("pesu_messages", pesu.cleanup())
        cfg.cleanup_chat_days = 30
        cfg.save()
        PesuUser.objects.filter(pk=b.pk).update(last_seen=timezone.now() - timedelta(days=pesu.IDLE_DAYS + 1))
        stats = pesu.cleanup()
        self.assertEqual((stats["pesu_messages"], stats["pesu_idle_ids"]), (1, 1))
        self.assertFalse(PesuMessage.objects.filter(pk=read.pk).exists())
        self.assertTrue(PesuUser.objects.filter(pk=a.pk).exists())
        self.assertFalse(PesuUser.objects.filter(pk=b.pk).exists())

    def test_edit_and_delete_my_own_messages(self):
        ha, a, _ = self.anon("A")
        hb, b, _ = self.anon("B")
        chat_id = self.start_chat(ha, b, "hello").json()["chat"]["id"]
        mid = PesuMessage.objects.get(chat_id=chat_id).id
        r = self.call("post", f"pesu/chats/{chat_id}/messages/{mid}/edit", {"text": "hello there"}, headers=ha)
        self.assertEqual((r.status_code, r.json()["message"]["text"], r.json()["message"]["edited"]), (200, "hello there", True))
        # Not theirs to edit.
        self.assertEqual(self.call("post", f"pesu/chats/{chat_id}/messages/{mid}/edit", {"text": "x"}, headers=hb).status_code, 404)
        self.assertEqual(self.call("post", f"pesu/chats/{chat_id}/messages/{mid}/delete", headers=ha).json()["deleted"], mid)
        self.assertFalse(PesuMessage.objects.filter(pk=mid).exists())  # gone for both, for good
        self.assertEqual(self.call("post", f"pesu/chats/{chat_id}/messages/{mid}/edit", {"text": "x"}, headers=ha).status_code, 404)


    def test_they_delete_my_message_on_their_side(self):
        # User, 11 Dec 2026: B deletes A's message → gone from B's chat only; A keeps it with "Deleted by B".
        ha, a, _ = self.anon("A")
        hb, b, _ = self.anon("B")
        chat_id = self.start_chat(ha, b, "hello").json()["chat"]["id"]
        self.call("post", f"pesu/chats/{chat_id}/accept", headers=hb)
        mid = PesuMessage.objects.get(chat_id=chat_id).id
        r = self.call("post", f"pesu/chats/{chat_id}/messages/{mid}/delete", headers=hb)
        self.assertEqual((r.status_code, r.json()["deleted"], r.json()["mine"]), (200, mid, False))
        self.assertTrue(PesuMessage.objects.filter(pk=mid).exists())  # A still has it
        self.assertEqual([m["id"] for m in self.call("get", f"pesu/chats/{chat_id}", headers=hb).json()["messages"]], [])
        mine = self.call("get", f"pesu/chats/{chat_id}", headers=ha).json()["messages"]
        self.assertEqual([(m["id"], m["peer_deleted"]) for m in mine], [(mid, True)])
        # Their list no longer shows it as the last message; A deleting it too removes it for good.
        last = [c for c in self.call("get", "pesu/chats", headers=hb).json()["chats"] if c["id"] == chat_id]
        self.assertTrue(not last or not last[0].get("last"))
        self.assertEqual(self.call("post", f"pesu/chats/{chat_id}/messages/{mid}/delete", headers=hb).status_code, 404)
        self.assertEqual(self.call("post", f"pesu/chats/{chat_id}/messages/{mid}/delete", headers=ha).json()["deleted"], mid)
        self.assertFalse(PesuMessage.objects.filter(pk=mid).exists())


def Q_between(x, y):
    from django.db.models import Q
    return Q(a=x, b=y) | Q(a=y, b=x)


class PublicPageTests(TestCase):
    def test_terms_and_child_safety_pages(self):
        self.assertContains(self.client.get("/pesu/terms/"), "18 or over")
        self.assertContains(self.client.get("/child-safety/"), "Child Safety Standards")

    def test_app_config_carries_the_switch_and_pages(self):
        d = self.client.get("/app/v1/config").json()
        self.assertTrue(d["pesu_enabled"])
        self.assertTrue(d["pesu_terms_url"].endswith("/pesu/terms/"))
        self.assertTrue(d["child_safety_url"].endswith("/child-safety/"))


class TalkIdForEveryAccountTests(PesuCase):
    """Every account has a Talk ID (3 Dec 2026), disabled until its date of birth says 18+."""

    def test_made_with_the_account_and_taken_up_on_first_start(self):
        with self.captureOnCommitCallbacks(execute=True):
            a, h = self.account("Nila")
        user = PesuUser.objects.get(account=a)
        self.assertIsNone(user.adult_at)  # made, not taken up yet
        me = self.call("get", "pesu/me", headers=h).json()["me"]
        self.assertEqual((me["code"], me["agreed"], me["active"]), (user.code, False, True))
        self.assertEqual(self.call("get", "pesu/chats", headers=h).status_code, 200)  # requests reach them already
        r = self.call("post", "pesu/start", {"terms": True}, h)
        self.assertEqual(r.json()["me"]["code"], user.code)  # the same ID, now in use
        user.refresh_from_db()
        self.assertIsNotNone(user.adult_at)

    def test_found_by_email_only_when_18_plus(self):
        hs, me_, _ = self.signed_in("Seeker")
        kid, _ = self.account("Kid", born=years_ago(15))
        nodob, _ = self.account("Nodob", born=None)
        grown, gh = self.account("Grown")
        for who in (kid, nodob):
            r = self.call("post", "pesu/find", {"q": who.email}, hs)
            self.assertEqual(r.status_code, 404, who.name)
            self.assertFalse(PesuUser.objects.filter(account=who, adult_at__isnull=False).exists())
        r = self.call("post", "pesu/find", {"q": grown.email, "text": "hello"}, hs)
        self.assertEqual(r.status_code, 200, r.content)
        # They haven't opened Talk yet: the request is in their list all the same.
        self.assertEqual(len(self.call("get", "pesu/chats", headers=gh).json()["requests"]), 1)

    def test_disabled_until_18_plus(self):
        a, h = self.account("Later", born=None)
        r = self.call("get", "pesu/chats", headers=h)
        self.assertEqual((r.status_code, r.json().get("dob")), (403, True))
        hs, _, _ = self.signed_in("Other")
        code = PesuUser.objects.get(account=a).code
        self.assertEqual(self.call("post", "pesu/chats/start", {"to": code, "text": "hi"}, hs).status_code, 404)
        a.date_of_birth = years_ago(16)
        a.save()
        self.assertTrue(self.call("get", "pesu/chats", headers=h).json().get("under_age"))
        a.date_of_birth = years_ago(30)
        a.save()
        self.assertEqual(self.call("post", "pesu/chats/start", {"to": code, "text": "hi"}, hs).status_code, 200)

    def test_phone_id_wins_over_an_unused_account_id(self):
        h_anon, anon, dev = self.anon("Phone")
        with self.captureOnCommitCallbacks(execute=True):
            a, h = self.account("Joins")
        unused = PesuUser.objects.get(account=a)
        both = {**h, **h_anon}
        me = self.call("get", "pesu/me", headers=both).json()["me"]
        self.assertEqual(me["code"], anon.code)  # the phone's ID (with its chats) is the account's now
        self.assertFalse(PesuUser.objects.filter(pk=unused.pk).exists())


class AdminAccountsTalkTests(PesuCase):
    """Admin Accounts shows each person's age and where they stand in Talk (user, 3 Dec 2026)."""

    def setUp(self):
        super().setUp()
        self.client.force_login(get_user_model().objects.create_superuser("boss", "boss@example.org", "pw"))

    def talk(self, name, born=date(1990, 5, 1), agreed=True, banned=False):
        a, _ = self.account(name, born=born)
        u = pesu.ensure_for_account(a)
        u.adult_at = timezone.now() if agreed else None
        u.banned_at = timezone.now() if banned else None
        u.save()
        return a, u

    def test_states(self):
        self.assertEqual(pesu.talk_state(self.talk("Asha")[1]), "on")
        self.assertEqual(pesu.talk_state(self.talk("Unused", agreed=False)[1]), "")
        self.assertEqual(pesu.talk_state(self.talk("Teen", born=date.fromisoformat(years_ago(17)))[1]), "under_18")
        self.assertEqual(pesu.talk_state(self.talk("Nodob", born=None)[1]), "no_dob")
        self.assertEqual(pesu.talk_state(self.talk("Gone", banned=True)[1]), "suspended")
        self.assertEqual(pesu.talk_state(None), "")
        _, anon, _ = self.anon()
        self.assertEqual(pesu.talk_state(anon), "on")

    def test_accounts_list_shows_age_talk_pill_and_filter(self):
        asha, asha_id = self.talk("Asha", born=date.fromisoformat(years_ago(30)))
        self.talk("Teen", born=date.fromisoformat(years_ago(17)))
        self.talk("Unused", agreed=False)
        page = self.client.get(reverse("mobile_accounts")).content.decode()
        self.assertIn(f"Talk ID SYNC-{asha_id.shown_code}", page)
        self.assertEqual(page.count("</svg>Talk</span>"), 1)  # only Asha is in Talk
        self.assertIn("30 yrs", page)
        self.assertIn("17 yrs", page)
        self.assertIn("Talk off · under 18", page)
        only = self.client.get(reverse("mobile_accounts"), {"talk": "on"}).content.decode()
        self.assertIn("Asha", only)
        self.assertNotIn("Teen", only)
        self.assertNotIn("Unused", only)
        rest = self.client.get(reverse("mobile_accounts"), {"talk": "off"}).content.decode()
        self.assertNotIn(">Asha<", rest)
        self.assertIn("Teen", rest)

    def test_account_page_shows_age_and_talk_pill(self):
        asha, asha_id = self.talk("Asha", born=date.fromisoformat(years_ago(30)))
        page = self.client.get(reverse("mobile_account_edit", args=[asha.id])).content.decode()
        self.assertIn("age 30", page)
        self.assertIn(f"Talk ID SYNC-{asha_id.shown_code}", page)
        unused, _ = self.talk("Unused", born=None, agreed=False)
        page = self.client.get(reverse("mobile_account_edit", args=[unused.id])).content.decode()
        self.assertNotIn("Talk ID SYNC-", page)
        self.assertIn(">optional</span></label>", page)
