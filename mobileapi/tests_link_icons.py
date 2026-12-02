"""Link icons + colours on the admin's General links pages and from the Partner API.
Run: python manage.py test mobileapi.tests_link_icons"""
from django.contrib.auth import get_user_model
from django.test import TestCase

from .models import AppLink


class LinkIconAdminTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_superuser("boss", "boss@example.com", "pw-123456"))

    def test_pages_render_with_the_picker(self):
        link = AppLink.objects.create(title="GST Portal", url="https://www.gst.gov.in/", icon="gov", color="amber")
        page = self.client.get("/mobile/general-links")
        self.assertContains(page, "GST Portal")
        self.assertNotContains(page, "SyncHub")  # retired 2 Dec 2026
        self.assertNotContains(page, "links key")
        self.assertContains(self.client.get(f"/mobile/general-links/{link.id}/edit"), 'name="ip_mode"')
        self.assertContains(self.client.get("/mobile/general-links/add"), 'value="flower"')

    def test_save_icon_and_colour(self):
        link = AppLink.objects.create(title="GST Portal", url="https://www.gst.gov.in/")
        r = self.client.post(f"/mobile/general-links/{link.id}/edit", {
            "title": "GST Portal", "url": "https://www.gst.gov.in/", "icon": "gov", "color": "amber", "is_active": "on",
        })
        self.assertEqual(r.status_code, 302)
        link.refresh_from_db()
        self.assertEqual((link.icon, link.color, link.is_active), ("gov", "amber", True))

    def test_switching_a_link_off(self):
        link = AppLink.objects.create(title="Old tool", url="https://tools.example.com/", external_id="anything:1")
        self.client.post(f"/mobile/general-links/{link.id}/edit", {"title": "Old tool", "url": "https://tools.example.com/"})
        link.refresh_from_db()
        self.assertFalse(link.is_active)

    def test_retired_routes_are_gone(self):
        self.assertEqual(self.client.post("/app/v1/hub/links", "{}", content_type="application/json").status_code, 404)
        self.assertEqual(self.client.post("/app/v1/hub/people", "{}", content_type="application/json").status_code, 404)
        self.assertEqual(self.client.post("/mobile/general-links/key").status_code, 404)


class PartnerLinkColourTests(TestCase):
    def test_partner_link_keeps_known_icon_and_colour_only(self):
        from .partner_api import _color, _icon

        self.assertEqual((_icon("Flower"), _color("ROSE")), ("flower", "rose"))
        self.assertEqual((_icon("dragon"), _color("pink")), (None, ""))


class RetireSyncHubTests(TestCase):
    """manage.py retire_synchub: SyncHub's General links and its website's page tokens go, nothing else."""

    def test_dry_run_then_apply(self):
        from io import StringIO

        from django.core.management import call_command

        from .models import AppAccount, AppSiteToken

        hub = "https://microman3000.pythonanywhere.com"
        AppLink.objects.create(title="Hibiscus", url=hub + "/hibiscus/", external_id="synchub:hibiscus", give_token=True)
        AppLink.objects.create(title="J6", url=hub + "/j6/", external_id="synchub:j6", give_token=True)
        keep = AppLink.objects.create(title="GST Portal", url="https://www.gst.gov.in/")
        person = AppAccount.objects.create(name="Asha", email="asha@example.org")
        AppSiteToken.objects.create(token="t-hub", host="microman3000.pythonanywhere.com", account=person)
        AppSiteToken.objects.create(token="t-other", host="partner.example.com", account=person)

        out = StringIO()
        call_command("retire_synchub", stdout=out)
        self.assertIn("2 SyncHub link(s); 1 page token(s)", out.getvalue())
        self.assertEqual(AppLink.objects.count(), 3)  # dry run: nothing changed

        call_command("retire_synchub", "--apply", stdout=StringIO())
        self.assertEqual(list(AppLink.objects.values_list("pk", flat=True)), [keep.pk])
        self.assertEqual(list(AppSiteToken.objects.values_list("token", flat=True)), ["t-other"])
