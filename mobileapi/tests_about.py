"""About the person (account/about): date of birth set once, gender changeable, both in the user the app reads, and
on the admin's account page. Run: python manage.py test mobileapi.tests_about"""
import json
from datetime import date, timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from .models import AppAccount, AppAuthToken, age_on


class AboutTests(TestCase):
    def setUp(self):
        self.account = AppAccount.objects.create(name="Asha", email="asha@example.org")
        self.auth = {"HTTP_AUTHORIZATION": f"Bearer {AppAuthToken.issue(self.account).key}"}

    def post(self, body):
        return self.client.post("/app/v1/account/about", json.dumps(body), content_type="application/json", **self.auth)

    def test_date_of_birth_and_gender_change_any_time(self):
        r = self.post({"date_of_birth": "1994-07-15", "gender": "female"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual((r.json()["user"]["date_of_birth"], r.json()["user"]["gender"]), ("1994-07-15", "female"))
        self.assertEqual(self.post({"date_of_birth": "1994-07-15"}).status_code, 200)         # the same again is fine
        r = self.post({"date_of_birth": "2001-01-01"})                                          # changed by the person
        self.assertEqual((r.status_code, r.json()["user"]["date_of_birth"]), (200, "2001-01-01"))
        self.assertEqual(self.post({"gender": "male"}).json()["user"]["gender"], "male")
        self.account.refresh_from_db()
        self.assertEqual((self.account.date_of_birth, self.account.gender), (date(2001, 1, 1), "male"))

    def test_bad_values(self):
        tomorrow = (timezone.localdate() + timedelta(days=1)).isoformat()
        for body in ({"date_of_birth": "15/07/1994"}, {"date_of_birth": tomorrow}, {"date_of_birth": "1880-01-01"},
                     {"gender": "unknown"}):
            self.assertEqual(self.post(body).status_code, 400, body)
        self.assertEqual(self.client.post("/app/v1/account/about", "{}", content_type="application/json").status_code, 401)

    def test_the_app_gets_them_with_the_user(self):
        d = self.client.get("/app/v1/sync", **self.auth).json()
        user = d.get("user") or {}
        self.assertIn("date_of_birth", user)
        self.assertEqual((user["date_of_birth"], user["gender"]), (None, ""))

    def test_age(self):
        self.assertEqual(age_on(date(2000, 3, 1), date(2018, 2, 28)), 17)
        self.assertEqual(age_on(date(2000, 3, 1), date(2018, 3, 1)), 18)
        self.assertEqual(age_on(date(2000, 2, 29), date(2018, 2, 28)), 17)

    def test_admin_can_correct_them(self):
        self.client.force_login(get_user_model().objects.create_superuser("boss", "boss@example.org", "pw-123456"))
        page = self.client.get(f"/mobile/accounts/{self.account.id}")
        self.assertContains(page, "Date of birth")
        self.assertContains(page, "Gender")


class TvTests(TestCase):
    """A TV's check-in says it's a TV; its account then has_tv (Tools → Remote on its phones)."""

    def test_a_signed_in_tv_gives_the_account_has_tv(self):
        account = AppAccount.objects.create(name="Asha", email="asha@example.org")
        auth = {"HTTP_AUTHORIZATION": f"Bearer {AppAuthToken.issue(account).key}"}
        self.assertFalse(self.client.get("/app/v1/sync", **auth).json()["user"]["has_tv"])
        r = self.client.post("/app/v1/device/hello", json.dumps({"device_id": "tv-1", "fcm_token": "t", "tv": True}),
                             content_type="application/json", **auth)
        self.assertEqual(r.status_code, 200, r.content)
        from .models import AppDevice
        d = AppDevice.objects.get(device_id="tv-1")
        self.assertTrue(d.is_tv)
        d.account = account
        d.save()
        self.assertTrue(self.client.get("/app/v1/sync", **auth).json()["user"]["has_tv"])


class NameChangeTests(TestCase):
    """Settings → Account → Name (user, 12 Dec 2026): the person changes their own name, no password needed."""

    def setUp(self):
        self.account = AppAccount.objects.create(name="Asha", email="asha@example.org")
        self.auth = {"HTTP_AUTHORIZATION": f"Bearer {AppAuthToken.issue(self.account).key}"}

    def post(self, body):
        return self.client.post("/app/v1/account/profile", json.dumps(body), content_type="application/json", **self.auth)

    def test_change_name(self):
        r = self.post({"name": "  Asha   Rani "})
        self.assertEqual((r.status_code, r.json()["user"]["name"]), (200, "Asha Rani"))
        self.account.refresh_from_db()
        self.assertEqual(self.account.name, "Asha Rani")

    def test_blank_or_too_long_is_refused(self):
        self.assertEqual(self.post({"name": "   "}).status_code, 400)
        self.assertEqual(self.post({"name": "x" * 101}).status_code, 400)
        self.account.refresh_from_db()
        self.assertEqual(self.account.name, "Asha")

    def test_other_fields_untouched(self):
        self.assertEqual(self.post({"name": "Asha R"}).status_code, 200)
        self.account.refresh_from_db()
        self.assertEqual((self.account.name, self.account.email), ("Asha R", "asha@example.org"))
