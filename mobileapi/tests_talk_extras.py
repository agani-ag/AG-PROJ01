"""Talk extras (talk_extras.py, talk_more.py, pesu.py, talk_groups.py; user, 11 Dec 2026): replies, reactions,
forward (no mark, shared uploads), search, jumping to a message, GIFs, and the sign-up page agreeing to the Talk
rules so Talk opens straight away. Made-up Cloudinary settings; no push, relay or upload leaves the machine.
Run: python manage.py test mobileapi.tests_talk_extras"""
import json
from datetime import date
from unittest import mock

from django.core.cache import cache

from .models import (AppAccount, AppConfig, PesuBlock, PesuChat, PesuGroupMessage, PesuMessage, PesuReaction,
                     PesuUser)
from .tests_cloud_api import cloudinary_result
from .tests_people import PeopleCase
from .tests_pesu import PesuCase, years_ago


class ChatExtras(PesuCase):
    def setUp(self):
        super().setUp()
        cfg = AppConfig.load()
        cfg.pesu_enabled = True
        cfg.save()
        self.ha, self.a, self.acc_a = self.signed_in("Asha")
        self.hb, self.b, self.acc_b = self.signed_in("Bala")
        r = self.start_chat(self.ha, self.b, "Are we going to the beach?")
        self.chat_id = r.json()["chat"]["id"]
        self.first = PesuMessage.objects.get(chat_id=self.chat_id)

    def send(self, h, body, chat_id=None):
        r = self.call("post", f"pesu/chats/{chat_id or self.chat_id}/send", body, h)
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()["message"]

    def thread(self, h, **params):
        r = self.call("get", f"pesu/chats/{self.chat_id}", params, h)
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()["messages"]

    def media(self, user, name="m1", resource_type="image"):
        return cloudinary_result(f"syncup/pesu/{user.id}/{name}", resource_type=resource_type, duration="3.5")

    # ---- replies
    def test_reply_quotes_the_original_follows_edits_and_says_when_it_was_deleted(self):
        m = self.send(self.hb, {"text": "Yes! Leaving at 7", "reply_to": self.first.id})
        self.assertEqual(m["reply"]["text"], "Are we going to the beach?")
        self.assertFalse(m["reply"]["mine"])
        self.assertEqual(m["reply"]["code"], self.a.code)
        mine = {x["id"]: x for x in self.thread(self.ha)}[m["id"]]
        self.assertTrue(mine["reply"]["mine"])  # Asha sees her own message quoted
        self.call("post", f"pesu/chats/{self.chat_id}/messages/{self.first.id}/edit", {"text": "Beach on Sunday?"}, self.ha)
        self.assertEqual({x["id"]: x for x in self.thread(self.hb)}[m["id"]]["reply"]["text"], "Beach on Sunday?")
        self.call("post", f"pesu/chats/{self.chat_id}/messages/{self.first.id}/delete", {}, self.ha)
        self.assertEqual({x["id"]: x for x in self.thread(self.hb)}[m["id"]]["reply"],
                         {"id": self.first.id, "gone": "deleted"})

    def test_a_message_from_another_chat_cant_be_quoted_and_cleaned_up_originals_say_unavailable(self):
        hc, c, _ = self.signed_in("Chitra")
        other = self.start_chat(hc, self.a, "secret").json()
        other_msg = PesuMessage.objects.get(chat_id=other["chat"]["id"])
        m = self.send(self.hb, {"text": "hm", "reply_to": other_msg.id})
        self.assertIsNone(m["reply"])
        m = self.send(self.hb, {"text": "ok", "reply_to": self.first.id})
        PesuMessage.objects.filter(pk=self.first.pk).delete()  # what the clean-up does
        self.assertEqual({x["id"]: x for x in self.thread(self.hb)}[m["id"]]["reply"]["gone"], "unavailable")

    def test_a_quoted_photo_carries_its_picture(self):
        p = self.send(self.ha, {"media": {"kind": "image", "result": self.media(self.a)}})
        m = self.send(self.hb, {"text": "Where is this?", "reply_to": p["id"]})
        self.assertEqual(m["reply"]["kind"], "image")
        self.assertTrue(m["reply"]["url"].startswith("https://res.cloudinary.com/"))

    # ---- reactions
    def test_one_reaction_per_person_replaced_or_taken_away_and_the_writer_is_told(self):
        url = f"pesu/chats/{self.chat_id}/messages/{self.first.id}/react"
        self.push.reset_mock()
        r = self.call("post", url, {"emoji": "❤️"}, self.hb).json()
        self.assertEqual(r["reactions"], [{"emoji": "❤️", "who": [self.b.code]}])
        data = self.push.call_args[0][1]
        self.assertEqual((data["what"], data["id"], data["emoji"]), ("reacted", str(self.first.id), "❤️"))
        self.call("post", url, {"emoji": "👍🏽"}, self.ha)
        r = self.call("post", url, {"emoji": "😂"}, self.hb).json()
        self.assertEqual(r["reactions"], [{"emoji": "👍🏽", "who": [self.a.code]}, {"emoji": "😂", "who": [self.b.code]}])
        r = self.call("post", url, {"emoji": "😂"}, self.hb).json()  # the same again takes it away
        self.assertEqual(r["reactions"], [{"emoji": "👍🏽", "who": [self.a.code]}])
        self.assertEqual(self.thread(self.hb)[0]["reactions"], [{"emoji": "👍🏽", "who": [self.a.code]}])
        self.assertEqual(PesuReaction.objects.count(), 1)

    def test_reacting_to_my_own_message_tells_nobody_and_words_arent_emojis(self):
        url = f"pesu/chats/{self.chat_id}/messages/{self.first.id}/react"
        self.push.reset_mock()
        self.assertEqual(self.call("post", url, {"emoji": "🔥"}, self.ha).status_code, 200)
        self.push.assert_not_called()
        for bad in ("hello", "<b>", "x" * 40, "🔥" * 20):
            self.assertEqual(self.call("post", url, {"emoji": bad}, self.hb).status_code, 400, bad)

    def test_blocked_people_cant_react(self):
        PesuBlock.objects.create(by=self.a, who=self.b)
        r = self.call("post", f"pesu/chats/{self.chat_id}/messages/{self.first.id}/react", {"emoji": "👍"}, self.hb)
        self.assertEqual(r.status_code, 403)

    def test_the_chats_list_says_who_reacted_to_my_message_until_a_newer_message(self):
        self.call("post", f"pesu/chats/{self.chat_id}/messages/{self.first.id}/react", {"emoji": "❤️"}, self.hb)
        row = self.call("get", "pesu/chats", None, self.ha).json()["chats"][0]
        self.assertEqual((row["reacted"]["code"], row["reacted"]["emoji"]), (self.b.code, "❤️"))
        self.assertEqual(row["unread"], 0)
        self.assertIsNone(self.call("get", "pesu/chats", None, self.hb).json()["chats"][0]["reacted"])
        self.send(self.hb, {"text": "see you"})
        self.assertIsNone(self.call("get", "pesu/chats", None, self.ha).json()["chats"][0]["reacted"])

    # ---- GIFs
    def test_a_gif_is_marked_and_only_pictures_and_videos_can_be_gifs(self):
        g = self.send(self.ha, {"media": {"kind": "image", "gif": True, "result": self.media(self.a, "g1")}})
        self.assertTrue(g["media"]["gif"])
        v = self.send(self.ha, {"media": {"kind": "video", "gif": True,
                                          "result": self.media(self.a, "g2", resource_type="video")}})
        self.assertTrue(v["media"]["gif"])
        f = self.send(self.ha, {"media": {"kind": "audio", "gif": True,
                                          "result": self.media(self.a, "a1", resource_type="video")}})
        self.assertFalse(f["media"]["gif"])

    # ---- forward
    def test_forward_sends_ordinary_copies_with_the_same_upload_and_no_mark(self):
        hc, c, _ = self.signed_in("Chitra")
        to_c = self.start_chat(self.ha, c, "hi").json()["chat"]["id"]
        self.call("post", f"pesu/chats/{to_c}/accept", {}, hc)
        p = self.send(self.hb, {"text": "Sunset", "media": {"kind": "image", "result": self.media(self.b, "sun")}})
        r = self.call("post", "pesu/forward", {"from": {"chat": self.chat_id}, "message": p["id"],
                                              "to": [{"chat": to_c}, {"chat": to_c}]}, self.ha).json()
        self.assertEqual(r["failed"], [])
        self.assertEqual(len(r["sent"]), 1)  # the same chat twice counts once
        copy = PesuMessage.objects.get(pk=r["sent"][0]["message"]["id"])
        self.assertEqual((copy.sender_id, copy.text, copy.media_public_id), (self.a.id, "Sunset", f"syncup/pesu/{self.b.id}/sun"))
        self.assertNotIn("forwarded", r["sent"][0]["message"])
        # Bala deletes the original: the upload stays for Chitra's copy; it goes with the last copy.
        self.cloud_delete.reset_mock()
        self.call("post", f"pesu/chats/{self.chat_id}/messages/{p['id']}/delete", {}, self.hb)
        self.cloud_delete.assert_not_called()
        self.call("post", f"pesu/chats/{to_c}/messages/{copy.id}/delete", {}, self.ha)
        self.cloud_delete.assert_called_once()

    def test_forward_refuses_unaccepted_requests_more_than_5_and_messages_i_cant_see(self):
        hc, c, _ = self.signed_in("Chitra")
        c.requests_first = True
        c.save()
        req = self.start_chat(self.ha, c, "hi").json()["chat"]["id"]
        r = self.call("post", "pesu/forward", {"from": {"chat": self.chat_id}, "message": self.first.id,
                                              "to": [{"chat": req}]}, self.ha).json()
        self.assertEqual((r["sent"], r["failed"][0]["chat"]), ([], req))
        many = [{"chat": i} for i in range(1, 7)]
        self.assertEqual(self.call("post", "pesu/forward", {"from": {"chat": self.chat_id}, "message": self.first.id,
                                                           "to": many}, self.ha).status_code, 400)
        self.assertEqual(self.call("post", "pesu/forward", {"from": {"chat": self.chat_id}, "message": self.first.id,
                                                           "to": [{"chat": self.chat_id}]}, hc).status_code, 404)

    # ---- search and jumping
    def test_search_finds_words_and_file_names_in_my_chats_but_not_blocked_people(self):
        self.send(self.hb, {"text": "Bring the BEACH umbrella"})
        hc, c, _ = self.signed_in("Chitra")
        self.start_chat(hc, self.a, "beach party tonight")
        r = self.call("get", "pesu/search", {"q": "beach"}, self.ha).json()
        self.assertEqual([m["text"] for m in r["messages"]],
                         ["beach party tonight", "Bring the BEACH umbrella", "Are we going to the beach?"])
        PesuBlock.objects.create(by=self.a, who=c)
        r = self.call("get", "pesu/search", {"q": "beach"}, self.ha).json()
        self.assertEqual(len(r["messages"]), 2)
        self.assertEqual(self.call("get", "pesu/search", {"q": "b"}, self.ha).json()["messages"], [])
        r = self.call("get", "pesu/search", {"q": "bala"}, self.ha).json()
        self.assertEqual([x["id"] for x in r["chats"]], [self.chat_id])
        ids = self.call("get", f"pesu/chats/{self.chat_id}/search", {"q": "beach"}, self.ha).json()["ids"]
        self.assertEqual(len(ids), 2)
        self.assertGreater(ids[0], ids[1])

    def test_from_id_loads_from_a_little_before_that_message_to_the_newest(self):
        for i in range(60):
            PesuMessage.objects.create(chat_id=self.chat_id, sender=self.b, text=f"m{i}")
        target = PesuMessage.objects.get(chat_id=self.chat_id, text="m10")
        rows = self.thread(self.ha, from_id=target.id)
        self.assertEqual(rows[0]["text"], "Are we going to the beach?")  # only 11 before it: all of them
        self.assertEqual(rows[-1]["text"], "m59")
        target = PesuMessage.objects.get(chat_id=self.chat_id, text="m40")
        r = self.call("get", f"pesu/chats/{self.chat_id}", {"from_id": target.id}, self.ha).json()
        self.assertEqual((r["messages"][0]["text"], r["has_more"]), ("m20", True))


class GroupExtras(PeopleCase):
    def setUp(self):
        super().setUp()
        cfg = AppConfig.load()
        cfg.pesu_enabled = True
        cfg.save()
        self.priya, self.karthik, self.amma = self.person("Priya"), self.person("Karthik"), self.person("Amma")
        self.g = self.group(self.priya, "Family", self.karthik, self.amma)
        for who in (self.priya, self.karthik, self.amma):
            self.ok(who, "post", "pesu/start", {"terms": True})

    def send(self, who, body):
        return self.ok(who, "post", f"pesu/groups/{self.g.id}/send", body)["message"]

    def test_replies_reactions_search_and_jumps_in_a_group(self):
        q = self.send(self.karthik, {"text": "Who's bringing the cake?"})
        r = self.send(self.amma, {"text": "Not me", "reply_to": q["id"]})
        self.assertEqual((r["reply"]["name"], r["reply"]["text"]), ("Karthik", "Who's bringing the cake?"))
        url = f"pesu/groups/{self.g.id}/messages/{q['id']}/react"
        self.ok(self.priya, "post", url, {"emoji": "😂"})
        got = self.ok(self.amma, "post", url, {"emoji": "😂"})["reactions"]
        self.assertEqual(got[0]["emoji"], "😂")
        self.assertEqual(len(got[0]["who"]), 2)
        t = self.ok(self.karthik, "get", f"pesu/groups/{self.g.id}")
        by_id = {m["id"]: m for m in t["messages"]}
        self.assertTrue(by_id[r["id"]]["reply"]["mine"])  # Karthik sees his own message quoted
        self.assertEqual(len(by_id[q["id"]]["reactions"][0]["who"]), 2)
        self.assertEqual(self.ok(self.priya, "get", f"pesu/groups/{self.g.id}/search", {"q": "cake"})["ids"], [q["id"]])
        found = self.ok(self.priya, "get", "pesu/search", {"q": "cake"})["messages"]
        self.assertEqual([(m["group"], m["from_name"]) for m in found], [(self.g.id, "Karthik")])
        self.ok(self.karthik, "post", f"pesu/groups/{self.g.id}/messages/{q['id']}/delete")
        t = self.ok(self.amma, "get", f"pesu/groups/{self.g.id}", {"from_id": r["id"]})
        self.assertEqual(t["messages"][-1]["reply"], {"id": q["id"], "gone": "deleted"})

    def test_forward_from_a_group_to_a_chat_and_back(self):
        q = self.send(self.karthik, {"text": "Dinner at 8"})
        talk_p = PesuUser.objects.get(account=self.priya)
        talk_k = PesuUser.objects.get(account=self.karthik)
        chat = PesuChat.objects.create(a=talk_p, b=talk_k, state="open")
        r = self.ok(self.priya, "post", "pesu/forward", {"from": {"group": self.g.id}, "message": q["id"],
                                                         "to": [{"chat": chat.id}, {"group": self.g.id}]})
        self.assertEqual(r["failed"], [])
        self.assertEqual(PesuMessage.objects.get(chat=chat).text, "Dinner at 8")
        self.assertEqual(PesuGroupMessage.objects.filter(text="Dinner at 8").count(), 2)


class SignupTalk(PeopleCase):
    def setUp(self):
        super().setUp()
        cfg = AppConfig.load()
        cfg.pesu_enabled = True
        cfg.signup_enabled = True
        cfg.save()
        cache.clear()

    def signup(self, email, **extra):
        r = self.client.post("/app/v1/auth/signup", json.dumps({"name": "New", "email": email, "password": "secret1",
                                                               "accept_privacy": True, **extra}),
                             content_type="application/json")
        return r

    def headers(self, r):
        self.assertEqual(r.status_code, 200, r.content)
        return {"HTTP_AUTHORIZATION": f"Bearer {r.json()['access_token']}"}

    def test_agreeing_on_the_sign_up_page_opens_talk_straight_away(self):
        h = self.headers(self.signup("new@example.org", date_of_birth="1995-03-14", talk_rules=True))
        acc = AppAccount.objects.get(email="new@example.org")
        self.assertEqual(acc.date_of_birth, date(1995, 3, 14))
        self.assertIsNotNone(acc.talk_rules_at)
        r = self.client.get("/app/v1/pesu/chats", **h)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(r.json()["me"]["agreed"])
        self.assertEqual(self.client.get("/app/v1/pesu/search", {"q": "hello"}, **h).status_code, 200)

    def test_under_18_at_sign_up_waits_for_the_birthday_with_no_step(self):
        h = self.headers(self.signup("teen@example.org", date_of_birth=years_ago(17), talk_rules=True))
        self.assertEqual(self.client.get("/app/v1/pesu/search", {"q": "hi"}, **h).status_code, 403)
        acc = AppAccount.objects.get(email="teen@example.org")
        acc.date_of_birth = date.fromisoformat(years_ago(18))  # the 18th birthday came
        acc.save()
        self.assertEqual(self.client.get("/app/v1/pesu/search", {"q": "hi"}, **h).status_code, 200)

    def test_older_apps_and_old_accounts_still_agree_once_and_bad_dates_are_refused(self):
        h = self.headers(self.signup("old@example.org"))
        r = self.client.get("/app/v1/pesu/search", {"q": "hi"}, **h)
        self.assertEqual(r.status_code, 403)  # no date of birth yet → asked once in Talk
        self.assertEqual(self.signup("x@example.org", date_of_birth="2999-01-01").status_code, 400)
        self.assertEqual(self.signup("y@example.org", date_of_birth="soon").status_code, 400)


class SupportInTalk(PeopleCase):
    """"SyncUp Support" in Talk's chat list: chat/unread also says the newest message, and reading it marks nothing."""

    def test_unread_carries_the_last_message_without_marking_it_read(self):
        from .models import AppAuthToken, AppChatMessage
        a = AppAccount(name="Asha", email="asha-support@example.org")
        a.set_password("secret123")
        a.save()
        auth = {"HTTP_AUTHORIZATION": f"Bearer {AppAuthToken.issue(a).key}"}
        r = self.client.get("/app/v1/chat/unread", **auth)
        self.assertEqual(r.json(), {"count": 0, "last": None})
        AppChatMessage.objects.create(account=a, sender="user", body="Hi", read_by_user=True)
        AppChatMessage.objects.create(account=a, sender="admin", body="Hello! How can we help?", read_by_user=False)
        d = self.client.get("/app/v1/chat/unread", **auth).json()
        self.assertEqual(d["count"], 1)
        self.assertEqual(d["last"]["body"], "Hello! How can we help?")
        self.assertEqual(d["last"]["sender"], "admin")
        self.assertFalse(d["last"]["image"])
        self.assertEqual(AppChatMessage.objects.filter(account=a, read_by_user=False).count(), 1)
