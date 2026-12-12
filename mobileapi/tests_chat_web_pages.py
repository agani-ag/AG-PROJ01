"""Lazy loading on the web chat pages (console Messages, the agents' inbox, the user's web chat): a chat opens on its
newest 50, ?before=<id> gives the 50 before, ?since=<id> (polling) only the newer ones; the inbox lists fetch the last
messages in one go. Run: python manage.py test mobileapi.tests_chat_web_pages"""
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import Client, TestCase
from django.test.utils import CaptureQueriesContext

from .chat_views import make_open_token
from .models import AppAccount, AppChatMessage


class WebPagesTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_superuser("root", password="x"))
        self.asha = AppAccount.objects.create(name="Asha", email="a@example.org")
        self.ids = [AppChatMessage.objects.create(account=self.asha, sender="user" if i % 2 else "admin",
                                                  body=f"m{i}").id for i in range(120)]

    def console(self, **q):
        return self.client.get(f"/mobile/chats/{self.asha.id}/messages.json", q).json()

    def bodies(self, d):
        return [m["body"] for m in d["messages"]]

    def test_console_opens_on_the_newest_50_then_older_on_request(self):
        d = self.console(since=0)
        self.assertEqual(self.bodies(d), [f"m{i}" for i in range(70, 120)])
        self.assertTrue(d["has_more"])
        d = self.console(before=self.ids[70])
        self.assertEqual(self.bodies(d), [f"m{i}" for i in range(20, 70)])
        self.assertTrue(d["has_more"])
        d = self.console(before=self.ids[20])
        self.assertEqual(self.bodies(d), [f"m{i}" for i in range(20)])
        self.assertFalse(d["has_more"])

    def test_polling_gets_only_the_newer_ones(self):
        new = AppChatMessage.objects.create(account=self.asha, sender="user", body="new")
        d = self.console(since=self.ids[-1])
        self.assertEqual(self.bodies(d), ["new"])
        self.assertEqual(d["latest_id"], new.id)

    def test_the_users_web_chat_pages_too(self):
        user = Client()
        user.get("/chat/open", {"t": make_open_token(self.asha)})
        d = user.get("/chat/messages", {"since": 0}).json()
        self.assertEqual(len(d["messages"]), 50)
        self.assertTrue(d["has_more"])
        older = user.get("/chat/messages", {"before": d["messages"][0]["id"]}).json()
        self.assertEqual(self.bodies(older)[-1], "m69")

    def test_the_inbox_list_does_not_ask_once_per_person(self):
        for n in range(8):
            b = AppAccount.objects.create(name=f"P{n}", email=f"p{n}@example.org")
            AppChatMessage.objects.create(account=b, sender="user", body=f"hello {n}")
        with CaptureQueriesContext(connection) as few:
            rows = self.client.get("/mobile/chats/list.json").json()["conversations"]
        self.assertEqual(len(rows), 9)
        self.assertEqual(rows[0]["last_body"], "hello 7")
        self.assertEqual(next(r for r in rows if r["name"] == "Asha")["last_body"], "m119")
        self.assertLess(len(few), 9)
