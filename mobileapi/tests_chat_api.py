"""Native Chat with admin (chat_api.py): the person's thread, pictures through Cloudinary, the agents' inbox.
Made-up Cloudinary settings; nothing is sent anywhere.
Run: python manage.py test mobileapi.tests_chat_api"""
import json
from datetime import timedelta
from unittest import mock

from django.test import TestCase, override_settings
from django.utils import timezone

from . import chat_api
from .models import AppAccount, AppAuthToken, AppChatMessage, AppConfig
from .serializers import account_dict
from .tests_cloud_api import CLOUD, SECRET, cloudinary_result


@override_settings(**CLOUD)
class ChatApiCase(TestCase):
    def setUp(self):
        self.asha = self.person("Asha")
        self.agent = self.person("Support Sam", agent=True)
        p = mock.patch("mobileapi.chat_views.fcm.push")
        self.push = p.start()
        self.addCleanup(p.stop)
        d = mock.patch("mobileapi.chat_api.delete_images", return_value=0)
        self.delete_images = d.start()
        self.addCleanup(d.stop)

    def person(self, name, agent=False):
        a = AppAccount.objects.create(name=name, email=f"{name.split()[0].lower()}@example.org", admin_chat_mode=agent)
        a.token = AppAuthToken.issue(a).key
        return a

    def get(self, who, url, **params):
        return self.client.get("/app/v1/" + url, params, HTTP_AUTHORIZATION=f"Bearer {who.token}")

    def post(self, who, url, body=None):
        return self.client.post("/app/v1/" + url, json.dumps(body or {}), content_type="application/json",
                                HTTP_AUTHORIZATION=f"Bearer {who.token}")

    def say(self, who, sender, body="hi", **extra):
        return AppChatMessage.objects.create(account=who, sender=sender, body=body,
                                             read_by_user=sender == "user", read_by_admin=sender == "admin", **extra)

    def picture(self, account, name="p1"):
        return cloudinary_result(f"syncup/chat/{account.id}/{name}")


class ThreadTests(ChatApiCase):
    def test_newest_page_then_older_then_newer(self):
        msgs = [self.say(self.asha, "user", f"m{i}") for i in range(60)]
        d = self.get(self.asha, "chat/thread").json()
        self.assertEqual([m["body"] for m in d["messages"]], [f"m{i}" for i in range(10, 60)])
        self.assertTrue(d["has_more"])
        self.assertTrue(d["images"])
        older = self.get(self.asha, "chat/thread", before=msgs[10].id).json()
        self.assertEqual([m["body"] for m in older["messages"]], [f"m{i}" for i in range(10)])
        self.assertFalse(older["has_more"])
        reply = self.say(self.asha, "admin", "Hello from support")
        newer = self.get(self.asha, "chat/thread", after=msgs[-1].id).json()
        self.assertEqual([m["id"] for m in newer["messages"]], [reply.id])

    def test_reading_the_newest_marks_replies_read_and_shows_ticks(self):
        mine = self.say(self.asha, "user", "Is anyone there?")
        AppChatMessage.objects.filter(pk=mine.pk).update(read_by_admin=True)
        reply = self.say(self.asha, "admin", "Yes!")
        d = self.get(self.asha, "chat/thread").json()
        self.assertEqual(d["read_upto_id"], mine.id)
        reply.refresh_from_db()
        self.assertTrue(reply.read_by_user)

    def test_send_text_pushes_agents_with_the_conversation(self):
        r = self.post(self.asha, "chat/send", {"body": "  My app won't sync  "})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["message"]["body"], "My app won't sync")
        self.assertIsNone(r.json()["message"]["image"])
        tokens, title, body = self.push.call_args.args
        self.assertEqual(self.push.call_args.kwargs["data"], {"type": "chat", "account_id": str(self.asha.id)})
        self.assertEqual(body, "My app won't sync")

    def test_nothing_to_send(self):
        self.assertEqual(self.post(self.asha, "chat/send", {"body": "   "}).status_code, 400)

    def test_typing(self):
        self.post(self.asha, "chat/typing")
        self.asha.refresh_from_db()
        self.assertTrue(self.asha.is_typing())

    def test_switched_off_or_an_agent(self):
        cfg = AppConfig.load()
        cfg.chat_enabled = False
        cfg.save()
        self.assertEqual(self.get(self.asha, "chat/thread").status_code, 403)
        cfg.chat_enabled = True
        cfg.save()
        self.assertEqual(self.get(self.agent, "chat/thread").status_code, 403)  # agents use the inbox
        self.assertEqual(self.client.get("/app/v1/chat/thread").status_code, 401)


class PictureTests(ChatApiCase):
    def test_signed_upload_into_this_chats_folder(self):
        d = self.post(self.asha, "chat/image").json()
        params = d["params"]
        self.assertTrue(params["public_id"].startswith(f"syncup/chat/{self.asha.id}/"))
        self.assertEqual(params["asset_folder"], f"syncup/chat/{self.asha.id}")
        self.assertEqual(params["tags"], "syncup_chat")
        self.assertTrue(d["url"].endswith("/image/upload"))
        from .tests_cloud_api import expected_signature
        signed = {k: v for k, v in params.items() if k not in ("signature", "api_key")}
        self.assertEqual(params["signature"], expected_signature(signed))

    def test_a_real_upload_is_attached(self):
        r = self.post(self.asha, "chat/send", {"body": "", "image": self.picture(self.asha)})
        self.assertEqual(r.status_code, 200)
        m = AppChatMessage.objects.get()
        self.assertEqual((m.body, m.image_public_id, m.image_width), ("", f"syncup/chat/{self.asha.id}/p1", 10))
        self.assertEqual(r.json()["message"]["image"]["url"], m.image_url)
        self.assertEqual(self.push.call_args.args[2], "📷 Photo")

    def test_anything_else_is_refused(self):
        bala = self.person("Bala")
        for bad in (self.picture(bala),                                              # someone else's chat folder
                    cloudinary_result(f"syncup/chat/{self.asha.id}/p2", secret="wrong"),  # not signed by Cloudinary
                    {**self.picture(self.asha), "secure_url": "https://evil.example.com/x.jpg"},
                    cloudinary_result(f"syncup/chat/{self.asha.id}/p3", resource_type="video")):
            self.assertEqual(self.post(self.asha, "chat/send", {"body": "look", "image": bad}).status_code, 400)
        self.assertFalse(AppChatMessage.objects.exists())

    @override_settings(CLOUDINARY_API_SECRET="")
    def test_no_cloudinary_no_pictures(self):
        self.assertEqual(self.post(self.asha, "chat/image").status_code, 503)
        self.assertFalse(self.get(self.asha, "chat/thread").json()["images"])


class InboxTests(ChatApiCase):
    def test_conversations_with_unread_and_last_message(self):
        self.say(self.asha, "user", "first")
        self.say(self.asha, "user", "", image_url="https://res.cloudinary.com/demo-cloud/image/upload/x.jpg",
                 image_public_id="syncup/chat/1/x")
        d = self.get(self.agent, "chat/inbox").json()
        row = d["conversations"][0]
        self.assertEqual((row["id"], row["unread"], row["last_body"], row["last_sender"]), (self.asha.id, 2, "📷 Photo", "user"))

    def test_thread_marks_read_and_reply_records_the_agent(self):
        mine = self.say(self.asha, "user", "help")
        d = self.get(self.agent, f"chat/inbox/{self.asha.id}").json()
        self.assertEqual(d["account"]["name"], "Asha")
        mine.refresh_from_db()
        self.assertTrue(mine.read_by_admin)
        r = self.post(self.agent, f"chat/inbox/{self.asha.id}/reply", {"body": "On it!", "image": self.picture(self.asha)})
        self.assertEqual(r.json()["message"]["by"], "Support Sam")
        reply = AppChatMessage.objects.get(sender="admin")
        self.assertEqual(reply.author, self.agent)
        self.assertEqual(self.get(self.asha, "chat/thread").json()["messages"][-1].get("by"), None)  # people see "Admin"

    def test_agents_only_and_never_their_own_chat(self):
        self.assertEqual(self.get(self.asha, "chat/inbox").status_code, 403)
        self.assertEqual(self.get(self.agent, f"chat/inbox/{self.agent.id}").status_code, 403)
        self.assertEqual(self.post(self.agent, f"chat/inbox/{self.agent.id}/reply", {"body": "x"}).status_code, 403)

    def test_people_and_typing(self):
        self.assertIn("people", self.get(self.agent, "chat/inbox/people", q="asha").json())
        self.post(self.agent, f"chat/inbox/{self.asha.id}/typing")
        self.asha.refresh_from_db()
        self.assertTrue(self.asha.is_admin_typing())

    def test_clear_takes_the_pictures_too(self):
        self.say(self.asha, "user", "", image_url="https://res.cloudinary.com/demo-cloud/image/upload/a.jpg",
                 image_public_id="syncup/chat/x/a")
        self.say(self.asha, "user", "text only")
        self.assertEqual(self.post(self.agent, f"chat/inbox/{self.asha.id}/clear").status_code, 200)
        self.assertFalse(AppChatMessage.objects.exists())
        self.delete_images.assert_called_once_with(["syncup/chat/x/a"])

    def test_the_app_knows_who_is_an_agent(self):
        self.assertTrue(account_dict(self.agent)["chat_agent"])
        self.assertFalse(account_dict(self.asha)["chat_agent"])


class CleanupTests(ChatApiCase):
    def test_old_read_messages_take_their_pictures(self):
        from .cleanup import run_cleanup

        cfg = AppConfig.load()
        cfg.cleanup_chat_days = 30
        cfg.save()
        old = self.say(self.asha, "admin", "", image_url="https://res.cloudinary.com/demo-cloud/image/upload/o.jpg",
                       image_public_id="syncup/chat/x/old")
        AppChatMessage.objects.filter(pk=old.pk).update(read_by_user=True, created_at=timezone.now() - timedelta(days=40))
        self.say(self.asha, "user", "recent")
        run_cleanup()
        self.assertEqual(list(AppChatMessage.objects.values_list("body", flat=True)), ["recent"])
        self.delete_images.assert_called_once_with(["syncup/chat/x/old"])


class DeleteImagesTests(TestCase):
    @override_settings(**CLOUD)
    def test_admin_api_delete_in_hundreds_and_never_raises(self):
        with mock.patch("mobileapi.chat_api.requests.delete") as delete:
            delete.return_value.raise_for_status.return_value = None
            self.assertEqual(chat_api.delete_images([f"p{i}" for i in range(150)] + [""]), 150)
            self.assertEqual(delete.call_count, 2)
            self.assertEqual(delete.call_args_list[0].kwargs["auth"], ("111", SECRET))
            delete.side_effect = OSError("proxy")
            self.assertEqual(chat_api.delete_images(["p1"]), 0)


class ConsoleTests(ChatApiCase):
    """The admin console (/mobile/chats): 📎 pictures, previews, and which agent replied."""

    def setUp(self):
        super().setUp()
        from django.contrib.auth import get_user_model
        self.client.force_login(get_user_model().objects.create_superuser("root", password="x"))

    def test_console_sends_a_picture_reply(self):
        signed = self.client.post(f"/mobile/chats/{self.asha.id}/image").json()
        self.assertTrue(signed["params"]["public_id"].startswith(f"syncup/chat/{self.asha.id}/"))
        r = self.client.post(f"/mobile/chats/{self.asha.id}/reply", json.dumps({"body": "", "image": self.picture(self.asha)}),
                             content_type="application/json")
        self.assertEqual(r.status_code, 200)
        self.assertIsNotNone(r.json()["message"]["image"])
        bad = self.client.post(f"/mobile/chats/{self.asha.id}/reply", json.dumps({"image": self.picture(self.agent)}),
                               content_type="application/json")
        self.assertEqual(bad.status_code, 400)

    def test_list_preview_thread_author_and_attach_button(self):
        self.say(self.asha, "admin", "Hi", author=self.agent)
        self.say(self.asha, "user", "", image_url="https://res.cloudinary.com/demo-cloud/image/upload/x.jpg",
                 image_public_id="syncup/chat/1/x")
        self.assertEqual(self.client.get("/mobile/chats/list.json").json()["conversations"][0]["last_body"], "📷 Photo")
        d = self.client.get(f"/mobile/chats/{self.asha.id}/messages.json").json()
        self.assertEqual(d["messages"][0]["by"], "Support Sam")
        self.assertTrue(d["images"])
        self.assertContains(self.client.get("/mobile/chats"), 'id="attachBtn"')
        page = self.client.get(f"/mobile/chats/{self.asha.id}")
        self.assertContains(page, 'alt="Photo"')
        self.assertContains(page, "Admin (Support Sam)")


class EditDeleteTests(ChatApiCase):
    """Each message can be edited or deleted by its side (3 Dec 2026): a delete is for both, for good."""

    def test_person_edits_and_deletes_their_own(self):
        m = self.say(self.asha, "user", "helo")
        r = self.post(self.asha, f"chat/messages/{m.id}/edit", {"body": "hello"})
        self.assertEqual((r.status_code, r.json()["message"]["body"], r.json()["message"]["edited"]), (200, "hello", True))
        reply = self.say(self.asha, "admin", "Hi")
        self.assertEqual(self.post(self.asha, f"chat/messages/{reply.id}/delete").status_code, 404)  # not theirs
        self.assertEqual(self.post(self.asha, f"chat/messages/{m.id}/delete").json()["deleted"], m.id)
        self.assertFalse(AppChatMessage.objects.filter(pk=m.pk).exists())

    def test_agents_change_supports_messages_and_pictures_go(self):
        mine = self.say(self.asha, "user", "question")
        reply = self.say(self.asha, "admin", "answr", image_url="https://res.cloudinary.com/x/image/upload/a.jpg",
                         image_public_id="syncup/chat/1/a")
        url = f"chat/inbox/{self.asha.id}/messages"
        self.assertEqual(self.post(self.agent, f"{url}/{mine.id}/edit", {"body": "x"}).status_code, 404)
        self.assertEqual(self.post(self.agent, f"{url}/{reply.id}/edit", {"body": "answer"}).json()["message"]["body"], "answer")
        self.assertEqual(self.post(self.agent, f"{url}/{reply.id}/delete").json()["deleted"], reply.id)
        self.delete_images.assert_called_once_with(["syncup/chat/1/a"])
        self.assertEqual(self.post(self.agent, f"{url}/{reply.id}/rename").status_code, 404)
