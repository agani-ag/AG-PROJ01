"""Talk on the web (talk_web.py; user, 12 Dec 2026): a browser links only by its one-time code (QR or typed) and the
phone's Approve; then it is that person's Talk through the same API (X-Talk-Web), signed in or not; phone-only things
are refused; logged out from either side; stays linked for the person's chosen days without use. No push or relay
leaves the machine. Run: python manage.py test mobileapi.tests_talk_web"""
import json
from datetime import timedelta
from unittest import mock

from django.test import override_settings
from django.utils import timezone

from .models import AppConfig, PesuMessage, TalkWebLink
from .talk_web import clean_code
from .tests_pesu import PesuCase

CHROME = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"


class WebCase(PesuCase):
    def setUp(self):
        super().setUp()
        cfg = AppConfig.load()
        cfg.pesu_enabled = True
        cfg.save()
        pub = mock.patch("mobileapi.talk_web.live.publish", return_value=True)
        self.published = pub.start()
        self.addCleanup(pub.stop)
        self.ha, self.a, self.acc_a = self.signed_in("Asha")
        self.hb, self.b, self.acc_b = self.signed_in("Bala")

    def browser(self, token=None):
        h = {"HTTP_USER_AGENT": CHROME}
        if token:
            h["HTTP_X_TALK_WEB"] = token
        r = self.client.post("/talk/api/pair", "{}", content_type="application/json", **h)
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()

    def state(self, token):
        return self.client.get("/talk/api/state", HTTP_X_TALK_WEB=token).json()

    def link(self, phone_h, how="code"):
        """A browser linked to [phone_h]'s Talk: (token, link id)."""
        p = self.browser()
        code = p["qr"] if how == "qr" else p["shown"].lower()
        r = self.call("post", "pesu/web/find", {"code": code}, phone_h)
        self.assertEqual(r.status_code, 200, r.content)
        link_id = r.json()["link"]["id"]
        self.assertEqual(self.state(p["token"])["state"], "asked")
        r = self.call("post", f"pesu/web/{link_id}/answer", {"approve": True}, phone_h)
        self.assertEqual(r.status_code, 200, r.content)
        return p["token"], link_id

    def web(self, token):
        return {"HTTP_X_TALK_WEB": token}


class LinkingTests(WebCase):
    def test_the_page_opens(self):
        r = self.client.get("/talk")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "talk.js")

    def test_codes_are_read_every_way_they_come(self):
        for raw in ("syncup-web:7KQ4M2XD", "SYNC-7KQ4-M2XD", "sync 7kq4 m2xd", "7kq4-m2xd"):
            self.assertEqual(clean_code(raw), "7KQ4M2XD", raw)
        self.assertEqual(clean_code("7KQ4"), "")

    def test_link_by_qr_needs_approve_then_the_browser_is_that_persons_talk(self):
        p = self.browser()
        self.assertTrue(p["qr"].startswith("syncup-web:"))
        self.assertEqual(self.state(p["token"])["state"], "waiting")
        token, link_id = self.link(self.ha, how="qr")
        s = self.state(token)
        self.assertEqual((s["state"], s["browser"], s["me"]["code"]), ("linked", "Chrome on Windows", self.a.code))
        # The same Talk API as the app: chats, sending — as Asha.
        r = self.call("post", "pesu/chats/start", {"to": self.b.shown_code, "text": "from the computer"}, self.web(token))
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(PesuMessage.objects.get(text="from the computer").sender, self.a)
        self.assertEqual(len(self.call("get", "pesu/chats", None, self.web(token)).json()["chats"]), 1)

    def test_deny_and_codes_that_ran_out_or_were_used_dont_link(self):
        p = self.browser()
        link_id = self.call("post", "pesu/web/find", {"code": p["code"]}, self.ha).json()["link"]["id"]
        self.call("post", f"pesu/web/{link_id}/answer", {"approve": False}, self.ha)
        self.assertEqual(self.state(p["token"])["state"], "denied")
        self.assertEqual(self.call("get", "pesu/chats", None, self.web(p["token"])).status_code, 401)
        # Used once: a second phone can't take it.
        self.assertEqual(self.call("post", "pesu/web/find", {"code": p["code"]}, self.hb).status_code, 404)
        # Ran out.
        q = self.browser()
        TalkWebLink.objects.filter(code=q["code"]).update(code_expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.call("post", "pesu/web/find", {"code": q["code"]}, self.ha).status_code, 404)
        self.assertEqual(self.state(q["token"])["state"], "expired")

    def test_only_the_phone_that_scanned_can_approve_and_not_too_late(self):
        p = self.browser()
        link_id = self.call("post", "pesu/web/find", {"code": p["code"]}, self.ha).json()["link"]["id"]
        self.assertEqual(self.call("post", f"pesu/web/{link_id}/answer", {"approve": True}, self.hb).status_code, 404)
        TalkWebLink.objects.filter(pk=link_id).update(asked_at=timezone.now() - timedelta(minutes=4))
        self.assertEqual(self.call("post", f"pesu/web/{link_id}/answer", {"approve": True}, self.ha).status_code, 404)

    def test_a_waiting_browser_gets_a_fresh_code_with_its_own_secret(self):
        p = self.browser()
        q = self.browser(p["token"])
        self.assertNotIn("token", q)
        self.assertNotEqual(p["code"], q["code"])
        self.assertEqual(self.call("post", "pesu/web/find", {"code": p["code"]}, self.ha).status_code, 404)

    def test_signed_out_talk_ids_can_link_too(self):
        h, user, _ = self.anon("Kavi")
        token, _ = self.link(h)
        self.assertEqual(self.state(token)["me"]["code"], user.code)
        self.assertFalse(self.state(token)["can_find"])


class LinkedTests(WebCase):
    def test_phone_only_things_are_refused_in_the_browser(self):
        token, _ = self.link(self.ha)
        w = self.web(token)
        for url, body in (("pesu/me/delete", {}), ("pesu/battery", {"level": 50}), ("pesu/web/links", None),
                          ("pesu/web/logout", {}), ("pesu/web/settings", {"stay_days": 0}), ("pesu/web/find", {"code": "x"})):
            method = "get" if body is None else "post"
            r = self.call(method, url, body, w)
            self.assertEqual(r.status_code, 403, url)
            self.assertTrue(r.json().get("phone_only"), url)

    def test_the_phone_lists_and_logs_out_one_or_all(self):
        t1, l1 = self.link(self.ha)
        t2, l2 = self.link(self.ha)
        got = self.call("get", "pesu/web/links", None, self.ha).json()
        self.assertEqual({x["id"] for x in got["links"]}, {l1, l2})
        self.assertEqual(got["stay_days"], 30)
        self.call("post", f"pesu/web/{l1}/logout", {}, self.ha)
        self.assertEqual(self.state(t1)["state"], "gone")
        self.assertEqual(self.call("get", "pesu/chats", None, self.web(t1)).json().get("web_logged_out"), True)
        self.assertEqual(self.state(t2)["state"], "linked")
        self.published.reset_mock()
        self.call("post", "pesu/web/logout", {}, self.ha)
        self.assertEqual(self.state(t2)["state"], "gone")
        self.assertEqual(self.published.call_args[0][1]["what"], "web_out")  # its page closes at once

    def test_logging_out_in_the_browser(self):
        token, _ = self.link(self.ha)
        self.client.post("/talk/api/logout", "{}", content_type="application/json", HTTP_X_TALK_WEB=token)
        self.assertEqual(self.state(token)["state"], "gone")
        self.assertEqual(self.call("get", "pesu/web/links", None, self.ha).json()["links"], [])

    def test_stays_linked_for_the_chosen_days_without_use(self):
        token, link_id = self.link(self.ha)
        self.assertEqual(self.call("post", "pesu/web/settings", {"stay_days": 7}, self.ha).json()["stay_days"], 7)
        self.assertEqual(self.call("post", "pesu/web/settings", {"stay_days": 14}, self.ha).status_code, 400)
        TalkWebLink.objects.filter(pk=link_id).update(last_used_at=timezone.now() - timedelta(days=6))
        self.assertEqual(self.state(token)["state"], "linked")  # used now: the 7 days start again
        TalkWebLink.objects.filter(pk=link_id).update(last_used_at=timezone.now() - timedelta(days=8))
        self.assertEqual(self.state(token)["state"], "gone")
        token, link_id = self.link(self.ha)
        self.call("post", "pesu/web/settings", {"stay_days": 0}, self.ha)
        TalkWebLink.objects.filter(pk=link_id).update(last_used_at=timezone.now() - timedelta(days=400))
        self.assertEqual(self.state(token)["state"], "linked")  # until I log out

    def test_a_suspended_talk_id_takes_its_browsers_with_it(self):
        token, _ = self.link(self.ha)
        type(self.a).objects.filter(pk=self.a.pk).update(banned_at=timezone.now())
        self.assertEqual(self.state(token)["state"], "gone")

    @override_settings(LIVE_URL="wss://relay.example/live", LIVE_SECRET="s3cret")
    def test_the_browsers_live_ticket_hears_only_talk(self):
        token, _ = self.link(self.ha)
        r = self.client.get("/app/v1/live/ticket", HTTP_X_TALK_WEB=token)
        self.assertEqual(r.status_code, 200, r.content)
        listen = r.json()["listen"]
        self.assertIn(f"pesu:{self.a.code}", listen)
        self.assertFalse([x for x in listen if x.startswith("acct:") or x in ("agents", "all")])
        payload = r.json()["ticket"].split(".")[0]
        import base64
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        self.assertLessEqual(claims["exp"] - timezone.now().timestamp(), 10 * 60 + 5)
        self.assertNotIn("acct:*", claims["pub"])


class SupportTests(WebCase):
    """"SyncUp Support" (the chat with admin) in the browser, like on the phone — and nothing else of the account."""

    def setUp(self):
        super().setUp()
        cfg = AppConfig.load()
        cfg.chat_enabled = True
        cfg.save()
        for target in ("mobileapi.chat_api._notify_agents_new_message", "mobileapi.live.publish", "mobileapi.live.publish_many"):
            p = mock.patch(target, return_value=True)
            p.start()
            self.addCleanup(p.stop)

    def test_a_signed_in_browser_writes_to_support_and_reads_the_reply(self):
        from .models import AppChatMessage
        token, _ = self.link(self.ha)
        w = self.web(token)
        self.assertTrue(self.state(token)["support"])
        r = self.call("post", "chat/send", {"body": "Help please"}, w)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(AppChatMessage.objects.get(id=r.json()["message"]["id"]).account, self.acc_a)
        AppChatMessage.objects.create(account=self.acc_a, sender="admin", body="Hi Asha", read_by_user=False)
        self.assertEqual(self.call("get", "chat/unread", None, w).json()["count"], 1)
        r = self.call("get", "chat/thread", None, w)
        self.assertEqual([m["body"] for m in r.json()["messages"]], ["Help please", "Hi Asha"])
        self.assertEqual(self.call("get", "chat/unread", None, w).json()["count"], 0)  # read in the browser
        mine = r.json()["messages"][0]["id"]
        r = self.call("post", f"chat/messages/{mine}/edit", {"body": "Help please!"}, w)
        self.assertEqual(r.json()["message"]["body"], "Help please!")

    def test_nothing_else_of_the_account_opens_for_the_browser(self):
        token, _ = self.link(self.ha)
        w = self.web(token)
        for url in ("account/urls", "chat/session", "chat/inbox"):
            self.assertEqual(self.call("get", url, None, w).status_code, 401, url)

    def test_no_support_signed_out_for_agents_or_switched_off(self):
        h, _, _ = self.anon("Kavi")
        token, _ = self.link(h)
        self.assertFalse(self.state(token)["support"])
        self.assertEqual(self.call("get", "chat/thread", None, self.web(token)).status_code, 403)
        token, _ = self.link(self.ha)
        self.acc_a.admin_chat_mode = True
        self.acc_a.save()
        self.assertFalse(self.state(token)["support"])
        self.acc_a.admin_chat_mode = False
        self.acc_a.save()
        cfg = AppConfig.load()
        cfg.chat_enabled = False
        cfg.save()
        self.assertFalse(self.state(token)["support"])

    def test_a_logged_out_browser_cant_reach_support(self):
        token, _ = self.link(self.ha)
        self.client.post("/talk/api/logout", "{}", content_type="application/json", HTTP_X_TALK_WEB=token)
        r = self.call("get", "chat/thread", None, self.web(token))
        self.assertEqual(r.status_code, 401)
        self.assertTrue(r.json()["web_logged_out"])
