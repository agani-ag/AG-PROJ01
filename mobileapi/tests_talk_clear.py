"""Talk → Clear chat (pesu.clear): every message so far goes from my side only; the chat stays in my list; the other
person keeps theirs; once both sides cleared, those messages are deleted for good.
Run: python manage.py test mobileapi.tests_talk_clear"""
from unittest import mock

from .models import PesuChat, PesuMessage
from .tests_pesu import PesuCase


class ClearTests(PesuCase):
    def setUp(self):
        super().setUp()
        lv = mock.patch("mobileapi.pesu.live.publish_many", return_value=True)
        lv.start()
        self.addCleanup(lv.stop)
        self.ha, self.a, _ = self.signed_in("Asha")
        self.hb, self.b, _ = self.signed_in("Bala")
        self.chat_id = self.start_chat(self.ha, self.b, "secret one").json()["chat"]["id"]
        self.send(self.hb, "secret two")

    def send(self, h, text):
        r = self.call("post", f"pesu/chats/{self.chat_id}/send", {"text": text}, h)
        self.assertEqual(r.status_code, 200, r.content)

    def clear(self, h):
        return self.call("post", f"pesu/chats/{self.chat_id}/clear", headers=h)

    def texts(self, h):
        return [m["text"] for m in self.call("get", f"pesu/chats/{self.chat_id}", headers=h).json()["messages"]]

    def mine_in_list(self, h):
        return [c for c in self.call("get", "pesu/chats", headers=h).json()["chats"] if c["id"] == self.chat_id]

    def test_gone_from_my_side_only(self):
        self.assertEqual(self.clear(self.ha).status_code, 200)
        self.assertEqual(self.texts(self.ha), [])
        self.assertEqual(self.texts(self.hb), ["secret one", "secret two"])
        self.assertEqual(PesuMessage.objects.filter(chat_id=self.chat_id).count(), 2)

    def test_the_chat_stays_in_my_list_empty_and_read(self):
        self.clear(self.ha)
        row = self.mine_in_list(self.ha)
        self.assertEqual(len(row), 1)
        self.assertIsNone(row[0].get("last"))
        self.assertEqual(row[0]["unread"], 0)

    def test_new_messages_after_clearing_show(self):
        self.clear(self.ha)
        self.send(self.hb, "after")
        self.assertEqual(self.mine_in_list(self.ha)[0]["unread"], 1)
        self.assertEqual(self.texts(self.ha), ["after"])

    def test_search_skips_what_i_cleared(self):
        self.clear(self.ha)
        self.assertEqual(self.call("get", f"pesu/chats/{self.chat_id}/search", {"q": "secret"}, self.ha).json()["ids"], [])
        self.assertEqual(len(self.call("get", f"pesu/chats/{self.chat_id}/search", {"q": "secret"}, self.hb).json()["ids"]), 2)

    def test_both_sides_cleared_deletes_them(self):
        self.clear(self.ha)
        self.send(self.ha, "kept")
        self.clear(self.hb)
        self.assertEqual(list(PesuMessage.objects.filter(chat_id=self.chat_id).values_list("text", flat=True)), ["kept"])
        self.assertEqual(self.texts(self.ha), ["kept"])
        self.assertEqual(self.texts(self.hb), [])
        self.assertTrue(PesuChat.objects.filter(pk=self.chat_id).exists())

    def test_someone_else_cannot_clear_it(self):
        hc, _, _ = self.signed_in("Chitra")
        self.assertEqual(self.clear(hc).status_code, 404)
