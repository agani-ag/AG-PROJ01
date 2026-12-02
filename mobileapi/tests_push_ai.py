"""Push page → Write with AI (push_ai.py): the server asks OpenAI for three title + message options. OpenAI's answers
are made up here — nothing is sent.
Run: python manage.py test mobileapi.tests_push_ai"""
import json
from unittest import mock

import requests
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings

from . import push_ai


class Answer:
    def __init__(self, status, data):
        self.status_code, self._data, self.text = status, data, json.dumps(data)

    def json(self):
        return self._data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))


def ai_says(options=None, text=None):
    content = text if text is not None else json.dumps({"options": options})
    return Answer(200, {"choices": [{"message": {"content": content}}]})


THREE = [{"title": "Weekend service offer 🛵", "message": "20% off bike service this Sat & Sun."},
         {"title": "Your bike deserves a treat", "message": "Book a service this weekend and save 20%."},
         {"title": "20% off this weekend", "message": "Murali Bike Service Point — book now."}]


@override_settings(OPENAI_API_KEY="sk-test-key", OPENAI_MODEL="gpt-6-luna")
class WriteWithAITests(TestCase):
    def setUp(self):
        cache.clear()
        self.client.force_login(get_user_model().objects.create_superuser("root", password="x"))
        p = mock.patch("mobileapi.push_ai.requests.post", return_value=ai_says(THREE))
        self.post = p.start()
        self.addCleanup(p.stop)

    def ask(self, **body):
        return self.client.post("/mobile/push/ai", json.dumps({"about": "20% off bike service this weekend", **body}),
                                content_type="application/json")

    def sent(self, i=0):
        return self.post.call_args_list[i].kwargs["json"]

    def test_three_options_from_a_small_cheap_request(self):
        r = self.ask()
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["options"], THREE)
        self.assertEqual(r.json()["limits"], {"title": 50, "message": 140})
        body = self.sent()
        self.assertEqual((body["model"], body["reasoning_effort"], body["max_completion_tokens"], body["response_format"]),
                         ("gpt-6-luna", "none", 400, {"type": "json_object"}))
        self.assertEqual(self.post.call_args.kwargs["headers"]["Authorization"], "Bearer sk-test-key")
        system, user = body["messages"]
        self.assertIn("Title at most 50 characters, message at most 140 characters", system["content"])
        self.assertIn("Language: English", system["content"])
        self.assertEqual(user["content"], "About: 20% off bike service this weekend")

    def test_with_an_image_the_message_is_one_short_line(self):
        r = self.ask(image=True)
        self.assertEqual(r.json()["limits"], {"title": 40, "message": 60})
        system = self.sent()["messages"][0]["content"]
        self.assertIn("Title at most 40 characters, message at most 60 characters", system)
        self.assertIn("big picture", system)

    def test_tone_language_emojis_and_the_draft(self):
        self.ask(tone="festive", language="tanglish", emojis=False, draft_title="Offer", draft_body="This weekend")
        system, user = self.sent()["messages"]
        self.assertIn("festive", system["content"])
        self.assertIn("Tanglish", system["content"])
        self.assertIn("No emojis.", system["content"])
        self.assertIn("Current draft: Offer — This weekend", user["content"])

    def test_a_draft_alone_is_enough(self):
        r = self.client.post("/mobile/push/ai", json.dumps({"draft_title": "Offer", "draft_body": "This weekend"}),
                             content_type="application/json")
        self.assertEqual(r.status_code, 200)

    def test_nothing_to_go_on(self):
        r = self.client.post("/mobile/push/ai", "{}", content_type="application/json")
        self.assertEqual(r.status_code, 400)
        self.post.assert_not_called()

    def test_a_model_that_refuses_the_lean_options_is_asked_plainly(self):
        self.post.side_effect = [Answer(400, {"error": {"message": "Unsupported parameter: 'reasoning_effort'"}}),
                                 ai_says(THREE)]
        r = self.ask()
        self.assertEqual(r.status_code, 200)
        self.assertEqual(set(self.sent(1)), {"model", "messages"})

    def test_answer_in_a_code_fence_is_read_and_tidied(self):
        self.post.return_value = ai_says(text='```json\n{"options":[{"title":"  Hi  there ","message":"Book\\nnow"},'
                                              '{"title":"","message":"no title"},{"title":"A","message":"B"},'
                                              '{"title":"C","message":"D"},{"title":"E","message":"F"}]}\n```')
        options = self.ask().json()["options"]
        self.assertEqual(options, [{"title": "Hi there", "message": "Book now"}, {"title": "A", "message": "B"},
                                   {"title": "C", "message": "D"}])

    def test_unusable_answer_or_no_connection(self):
        self.post.return_value = ai_says(text="Sorry, I can't help.")
        self.assertEqual(self.ask().status_code, 502)
        self.post.side_effect = requests.ConnectionError("proxy")
        r = self.ask()
        self.assertEqual(r.status_code, 502)
        self.assertIn("Couldn't reach the AI", r.json()["error"])

    def test_admins_only(self):
        self.client.logout()
        self.assertEqual(self.ask().status_code, 302)
        self.post.assert_not_called()

    def test_too_many_in_ten_minutes(self):
        with mock.patch.object(push_ai, "PER_10_MIN", 2):
            self.assertEqual(self.ask().status_code, 200)
            self.assertEqual(self.ask().status_code, 200)
            self.assertEqual(self.ask().status_code, 429)

    def test_push_page_shows_the_button(self):
        page = self.client.get("/mobile/push")
        self.assertContains(page, 'id="ai-open"')
        self.assertContains(page, 'id="ai-image"')

    def test_random_needs_nothing_typed_and_says_its_idea(self):
        with mock.patch.object(push_ai, "random_theme", return_value=("Thank you", "a short thank-you to users")):
            r = self.client.post("/mobile/push/ai", json.dumps({"random": True, "tone": "festive", "draft_title": "Old",
                                                                 "draft_body": "draft"}), content_type="application/json")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["theme"], "Thank you")
        system, user = self.sent()["messages"]
        self.assertIn("festive", system["content"])
        self.assertTrue(user["content"].startswith("About: a short thank-you to users."))
        self.assertNotIn("Current draft", user["content"])  # a fresh idea, not the draft

    def test_random_ideas(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        friday_morning = datetime(2026, 12, 4, 9, 30, tzinfo=ZoneInfo("Asia/Kolkata"))
        with override_settings(TIME_ZONE="Asia/Kolkata"):
            with mock.patch("mobileapi.push_ai.random.choice", side_effect=lambda seq: seq[0]):
                self.assertEqual(push_ai.random_theme(friday_morning),
                                 ("Greeting", "a warm good morning greeting to SyncUp users (it is Friday morning)"))
            with mock.patch("mobileapi.push_ai.random.choice", side_effect=lambda seq: seq[3]):
                label, idea = push_ai.random_theme(friday_morning)
                self.assertEqual(label, "Tip: Group")  # the 4th feature, then the 4th idea (a tip)
                self.assertIn("link up to 8 phones nearby", idea)
            with mock.patch("mobileapi.push_ai.random.choice", side_effect=lambda seq: seq[-1] if len(seq) == 7 else seq[0]):
                self.assertEqual(push_ai.random_theme(friday_morning)[0], "December mood")
        self.assertFalse(any(name == "Cloud" for name, _ in push_ai.FEATURE_TIPS))  # not every account has Cloud

    def test_random_button_only_on_the_push_page(self):
        self.assertContains(self.client.get("/mobile/push"), 'id="ai-random"')
        self.assertNotContains(self.client.get("/mobile/reminders"), 'id="ai-random"')

    def test_reminders_page_has_it_too(self):
        page = self.client.get("/mobile/reminders")
        self.assertContains(page, 'id="ai-open"')
        self.assertContains(page, 'var KIND = "reminder"')
        self.assertContains(self.client.get("/mobile/push"), 'var KIND = "push"')

    def test_a_reminder_is_written_as_a_reminder(self):
        self.ask(kind="reminder")
        self.assertIn("reminder notifications", self.sent()["messages"][0]["content"])
        self.ask(kind="anything else")
        self.assertIn("3 different push notifications", self.sent(1)["messages"][0]["content"])


@override_settings(OPENAI_API_KEY="")
class NoKeyTests(TestCase):
    def test_no_key_no_button(self):
        self.client.force_login(get_user_model().objects.create_superuser("root", password="x"))
        self.assertNotContains(self.client.get("/mobile/push"), 'id="ai-open"')
        self.assertNotContains(self.client.get("/mobile/reminders"), 'id="ai-open"')
        r = self.client.post("/mobile/push/ai", json.dumps({"about": "x"}), content_type="application/json")
        self.assertEqual(r.status_code, 503)
