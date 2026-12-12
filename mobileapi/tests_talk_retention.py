"""Message retention set to 2 days (Settings → Data retention → Chat messages): the daily /cron/cleanup run hard-deletes
older messages — Talk 1:1, Talk group chats and the chat with admin — with their uploads; nothing is kept on the phone
or the web. Run: python manage.py test mobileapi.tests_talk_retention"""
from datetime import timedelta

from django.utils import timezone

from .cleanup import run_cleanup
from .models import AppAccount, AppChatMessage, AppConfig, PeopleGroup, PesuChat, PesuGroupMessage, PesuMessage
from .tests_pesu import PesuCase


class TwoDayRetentionTests(PesuCase):
    def setUp(self):
        super().setUp()
        cfg = AppConfig.load()
        cfg.cleanup_chat_days = 2
        cfg.save()
        self.ha, self.a, self.acc_a = self.signed_in("Asha")
        self.hb, self.b, _ = self.signed_in("Bala")
        self.chat_id = self.start_chat(self.ha, self.b, "today").json()["chat"]["id"]

    def aged(self, model, obj, days):
        model.objects.filter(pk=obj.pk).update(created_at=timezone.now() - timedelta(days=days))

    def test_talk_messages_older_than_2_days_are_hard_deleted_with_uploads(self):
        old = PesuMessage.objects.create(chat_id=self.chat_id, sender=self.a, text="three days ago", media_kind="image",
                                         media_url="u", media_public_id="syncup/pesu/x/old")
        fresh = PesuMessage.objects.create(chat_id=self.chat_id, sender=self.a, text="one day ago")
        self.aged(PesuMessage, old, 3)
        self.aged(PesuMessage, fresh, 1)
        PesuChat.objects.filter(pk=self.chat_id).update(b_read=fresh.pk)  # Bala read everything
        stats = run_cleanup()
        self.assertFalse(PesuMessage.objects.filter(pk=old.pk).exists())  # gone from the database itself
        self.assertTrue(PesuMessage.objects.filter(pk=fresh.pk).exists())
        self.assertGreaterEqual(stats["pesu_messages"], 1)
        self.assertTrue(self.cloud_delete.called)  # its picture deleted from Cloudinary too
        texts = [m["text"] for m in self.call("get", f"pesu/chats/{self.chat_id}", headers=self.hb).json()["messages"]]
        self.assertNotIn("three days ago", texts)

    def test_unread_ones_are_kept_however_old(self):
        unread = PesuMessage.objects.create(chat_id=self.chat_id, sender=self.a, text="never opened")
        self.aged(PesuMessage, unread, 5)
        PesuChat.objects.filter(pk=self.chat_id).update(b_read=0)
        run_cleanup()
        self.assertTrue(PesuMessage.objects.filter(pk=unread.pk).exists())

    def test_group_chat_messages_older_than_2_days_go(self):
        group = PeopleGroup.objects.create(name="Family", owner=self.acc_a)
        old = PesuGroupMessage.objects.create(group=group, sender=self.a, text="old")
        fresh = PesuGroupMessage.objects.create(group=group, sender=self.a, text="new")
        self.aged(PesuGroupMessage, old, 3)
        run_cleanup()
        self.assertFalse(PesuGroupMessage.objects.filter(pk=old.pk).exists())
        self.assertTrue(PesuGroupMessage.objects.filter(pk=fresh.pk).exists())

    def test_chat_with_admin_older_than_2_days_goes(self):
        person = AppAccount.objects.create(name="Kavi", email="kavi@example.org")
        old = AppChatMessage.objects.create(account=person, sender="admin", body="old", read_by_user=True, read_by_admin=True)
        fresh = AppChatMessage.objects.create(account=person, sender="admin", body="new", read_by_user=True, read_by_admin=True)
        self.aged(AppChatMessage, old, 3)
        run_cleanup()
        self.assertFalse(AppChatMessage.objects.filter(pk=old.pk).exists())
        self.assertTrue(AppChatMessage.objects.filter(pk=fresh.pk).exists())

    def test_zero_keeps_everything(self):
        cfg = AppConfig.load()
        cfg.cleanup_chat_days = 0
        cfg.save()
        old = PesuMessage.objects.create(chat_id=self.chat_id, sender=self.a, text="old")
        self.aged(PesuMessage, old, 400)
        PesuChat.objects.filter(pk=self.chat_id).update(b_read=old.pk)
        run_cleanup()
        self.assertTrue(PesuMessage.objects.filter(pk=old.pk).exists())
