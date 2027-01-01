"""The account page shows the person's Talk ID with a QR and a link (user, 1 Jan 2027). SyncUp's own browser opens
/go/pesu/<ID>/ as the chat (app qr/Qr.kt). Run: python manage.py test mobileapi.tests_admin_talk_id"""
from django.contrib.auth import get_user_model
from django.urls import reverse

from .models import AppAccount
from .tests_pesu import PesuCase


class AccountTalkIdTests(PesuCase):
    def setUp(self):
        super().setUp()
        self.client.force_login(get_user_model().objects.create_superuser("root", password="x"))

    def page(self, account):
        return self.client.get(reverse("mobile_account_edit", args=[account.id])).content.decode()

    def test_their_id_its_qr_and_the_link_to_the_chat(self):
        _, user, account = self.signed_in("Asha")
        page, link = self.page(account), f"/go/pesu/{user.code}/"
        self.assertIn(f"SYNC-{user.shown_code}</button>", page)
        self.assertEqual(page.count(f'href="{link}"'), 2)  # by the ID, and under the QR
        self.assertIn(f'data-link="{link}"', page)
        self.assertEqual(self.client.get(link).status_code, 200)  # any other browser: the "Open in SyncUp" page

    def test_nothing_without_a_talk_id_or_while_its_off(self):
        nobody = AppAccount.objects.create(name="Kavi", email="kavi@example.org")
        _, _, account = self.signed_in("Bala")
        account.date_of_birth = None
        account.save()
        for who in (nobody, account):
            self.assertNotIn("/go/pesu/", self.page(who))
        self.assertEqual(self.client.get(reverse("mobile_account_add")).status_code, 200)
