"""People (people.py, talk_groups.py): connections, groups, sharing lists through spaces, assigning to-dos, Split
ledgers, deleting an account, and Talk group chats. No push or relay call leaves the machine.
Run: python manage.py test mobileapi.tests_people"""
import json
from datetime import date
from unittest import mock

from django.test import TestCase, override_settings

from . import people
from .models import (AppAccount, AppAuthToken, AppConfig, AppDevice, LedgerEntry, PeopleAssignment, PeopleConnection,
                     PeopleGroup, PeopleInvite, PeopleMember, PesuGroupMessage, PesuReport, PesuUser, SharedSpace,
                     SpaceItem, SyncItem)
from .tests_cloud_api import CLOUD

NOW = 1_760_000_000_000


class PeopleCase(TestCase):
    def setUp(self):
        AppConfig.load()
        for target in ("mobileapi.people.fcm.is_configured", "mobileapi.pesu.fcm.send_silent",
                       "mobileapi.talk_groups.fcm.is_configured"):
            p = mock.patch(target, return_value=False)
            p.start()
            self.addCleanup(p.stop)
        d = mock.patch("mobileapi.pesu.requests.delete")
        self.cloud_delete = d.start()
        self.addCleanup(d.stop)
        self.n = 0

    def person(self, name, born=date(1990, 5, 1)):
        self.n += 1
        a = AppAccount.objects.create(name=name, email=f"{name.lower()}@example.org", date_of_birth=born)
        AppDevice.objects.create(account=a, device_id=f"{name.lower()}-phone", fcm_token=f"tok-{self.n}")
        a.h = {"HTTP_AUTHORIZATION": f"Bearer {AppAuthToken.issue(a).key}"}
        return a

    def call(self, who, method, url, body=None):
        if method == "get":
            return self.client.get("/app/v1/" + url, body or {}, **who.h)
        return self.client.post("/app/v1/" + url, json.dumps(body or {}), content_type="application/json", **who.h)

    def ok(self, who, method, url, body=None):
        r = self.call(who, method, url, body)
        self.assertEqual(r.status_code, 200, r.content[:400])
        return r.json()

    def state(self, who):
        return self.ok(who, "get", "people/state")

    def connect(self, x, y):
        code = self.state(y)["me"]["code"]
        self.ok(x, "post", "people/connect", {"code": f"SYNC-{code[:4]}-{code[4:]}"})
        conn = PeopleConnection.objects.get(a=x, b=y)
        self.ok(y, "post", f"people/connections/{conn.id}/answer", {"accept": True})
        return PeopleConnection.objects.get(pk=conn.pk)

    def group(self, owner, name="Family", *members):
        gid = self.ok(owner, "post", "people/groups/new", {"name": name, "icon": "home", "colour": "orange"})["group"]
        g = PeopleGroup.objects.get(pk=gid)
        for m in members:
            self.ok(m, "post", "people/groups/join", {"code": g.code})
        return g

    def sync(self, who, changes, kinds, spaces=None, device=None, since=""):
        body = {"device_id": device or f"{who.name.lower()}-phone", "since": since, "changes": changes, "kinds": kinds,
                "spaces": spaces if spaces is not None else {}}
        return self.ok(who, "post", "browser/sync", body)


class ConnectionTests(PeopleCase):
    def test_a_code_sends_a_request_and_accepting_connects(self):
        priya, karthik = self.person("Priya"), self.person("Karthik")
        code = self.state(karthik)["me"]["code"]
        self.assertEqual(self.ok(priya, "get", f"people/code/{code}")["kind"], "person")
        self.ok(priya, "post", "people/connect", {"code": code.lower()})
        req = self.state(karthik)["requests"]["connect"]
        self.assertEqual([r["name"] for r in req], ["Priya"])
        self.assertEqual(self.state(priya)["connections"], [])
        self.ok(karthik, "post", f"people/connections/{req[0]['id']}/answer", {"accept": True})
        self.assertEqual([c["name"] for c in self.state(priya)["connections"]], ["Karthik"])
        # Labels are private to each side.
        cid = req[0]["id"]
        self.ok(priya, "post", f"people/connections/{cid}/label", {"label": "Husband"})
        self.assertEqual(self.state(priya)["connections"][0]["label"], "Husband")
        self.assertEqual(self.state(karthik)["connections"][0]["label"], "")

    def test_own_code_and_unknown_code(self):
        priya = self.person("Priya")
        self.assertEqual(self.call(priya, "post", "people/connect", {"code": self.state(priya)["me"]["code"]}).status_code, 400)
        self.assertEqual(self.call(priya, "post", "people/connect", {"code": "AAAABBBB"}).status_code, 404)

    def test_people_codes_never_match_a_talk_id(self):
        priya = self.person("Priya")
        talk = PesuUser.objects.create(account=priya)
        self.assertNotEqual(self.state(priya)["me"]["code"], talk.code)

    def test_removing_a_connection_deletes_their_ledger(self):
        priya, karthik = self.person("Priya"), self.person("Karthik")
        c = self.connect(priya, karthik)
        self.ok(priya, "post", "people/ledger/add", {"connection": c.id, "title": "Movie", "paise": 120000,
                                                    "paid_by": karthik.id, "split": [priya.id, karthik.id]})
        self.ok(priya, "post", f"people/connections/{c.id}/remove")
        self.assertFalse(PeopleConnection.objects.exists())
        self.assertFalse(LedgerEntry.objects.exists())


class GroupTests(PeopleCase):
    def test_owner_invites_connections_and_members_join_by_code(self):
        priya, karthik, arun = self.person("Priya"), self.person("Karthik"), self.person("Arun")
        self.connect(priya, karthik)
        g = self.group(priya, "Family")
        # Only connections can be invited; the invite waits in their Requests.
        self.ok(priya, "post", f"people/groups/{g.id}/invite", {"accounts": [karthik.id, arun.id]})
        self.assertEqual(PeopleInvite.objects.filter(group=g).count(), 1)
        inv = self.state(karthik)["requests"]["invites"][0]
        self.assertEqual(inv["group"]["name"], "Family")
        self.ok(karthik, "post", f"people/invites/{inv['id']}/answer", {"accept": True})
        self.ok(arun, "post", "people/groups/join", {"code": g.code})
        fam = self.state(priya)["groups"][0]
        self.assertEqual([m["name"] for m in fam["members"]], ["Priya", "Karthik", "Arun"])
        self.assertTrue(fam["mine"])
        self.assertIn("code", fam)
        self.assertNotIn("code", self.state(arun)["groups"][0])  # only the Owner sees the code

    def test_only_the_owner_manages_and_the_owner_hands_over_before_leaving(self):
        priya, arun = self.person("Priya"), self.person("Arun")
        g = self.group(priya, "Family", arun)
        self.assertEqual(self.call(arun, "post", f"people/groups/{g.id}/remove", {"account": priya.id}).status_code, 403)
        self.assertEqual(self.call(priya, "post", f"people/groups/{g.id}/leave").status_code, 400)
        self.ok(priya, "post", f"people/groups/{g.id}/owner", {"account": arun.id})
        self.ok(priya, "post", f"people/groups/{g.id}/leave")
        g.refresh_from_db()
        self.assertEqual(g.owner_id, arun.id)
        self.assertEqual(list(PeopleMember.objects.filter(group=g).values_list("account_id", flat=True)), [arun.id])

    def test_limits_20_members_and_30_groups(self):
        priya = self.person("Priya")
        g = self.group(priya, "Big")
        for i in range(19):
            self.ok(self.person(f"P{i}"), "post", "people/groups/join", {"code": g.code})
        late = self.person("Late")
        self.assertEqual(self.call(late, "post", "people/groups/join", {"code": g.code}).status_code, 403)
        for i in range(29):
            self.ok(priya, "post", "people/groups/new", {"name": f"G{i}"})
        self.assertEqual(self.call(priya, "post", "people/groups/new", {"name": "One more"}).status_code, 403)

    def test_deleting_a_group_is_for_everyone(self):
        priya, arun = self.person("Priya"), self.person("Arun")
        g = self.group(priya, "Family", arun)
        self.ok(priya, "post", "people/ledger/add", {"group": g.id, "title": "Dinner", "paise": 300000,
                                                    "paid_by": priya.id, "split": [priya.id, arun.id]})
        self.assertEqual(self.call(arun, "post", f"people/groups/{g.id}/delete").status_code, 403)
        self.ok(priya, "post", f"people/groups/{g.id}/delete")
        self.assertFalse(PeopleGroup.objects.exists())
        self.assertFalse(PeopleMember.objects.exists())
        self.assertFalse(LedgerEntry.objects.exists())
        self.assertEqual(self.state(arun)["groups"], [])


class SharingTests(PeopleCase):
    def setUp(self):
        super().setUp()
        self.priya, self.karthik, self.arun = self.person("Priya"), self.person("Karthik"), self.person("Arun")
        self.g = self.group(self.priya, "Family", self.karthik, self.arun)
        self.task = {"kind": "task", "key": "t1", "data": {"title": "Pay school fees", "notes": "Online", "list": "personal",
                                                           "day": 20261208, "time": 600}, "updated_ms": NOW}
        self.sync(self.priya, [self.task], ["task", "tasklist"])
        self.assertTrue(SyncItem.objects.filter(account=self.priya, key="t1").exists())

    def share(self, shares, kind="tasklist", key="personal"):
        return self.ok(self.priya, "post", "people/share", {"kind": kind, "list": key, "name": "Personal", "shares": shares})

    def space_of(self, who, kinds=("task", "tasklist")):
        return self.sync(who, [], list(kinds))["spaces"]

    def test_sharing_moves_the_list_into_a_space_that_members_get(self):
        sid = self.share([{"group": self.g.id, "role": "view"}, {"account": self.karthik.id, "via": self.g.id, "role": "edit"}])["space"]
        # The owner's phone uploads the list again: it goes into the space, and the private copy goes.
        self.sync(self.priya, [dict(self.task, updated_ms=NOW + 1)], ["task", "tasklist"])
        self.assertFalse(SyncItem.objects.filter(account=self.priya, key="t1").exists())
        self.assertTrue(SpaceItem.objects.filter(space_id=sid, key="t1").exists())
        arun = self.space_of(self.arun)
        self.assertEqual([(s["id"], s["role"], s["owner_name"]) for s in arun], [(sid, "view", "Priya")])
        self.assertEqual(arun[0]["changes"][0]["data"]["title"], "Pay school fees")
        self.assertEqual(self.space_of(self.karthik)[0]["role"], "edit")
        # Shopping's sync doesn't get calendar spaces.
        self.assertEqual(self.space_of(self.arun, ("shoplist", "shopitem")), [])

    def test_viewers_cannot_write_and_editors_can(self):
        sid = self.share([{"group": self.g.id, "role": "view"}, {"account": self.karthik.id, "via": self.g.id, "role": "edit"}])["space"]
        new = {"kind": "task", "key": "t2", "data": {"title": "Buy cake", "list": "personal"}, "updated_ms": NOW + 5, "space": sid}
        r = self.sync(self.arun, [new], ["task", "tasklist"])
        self.assertEqual(r["rejected"][0]["reason"], "view only")
        self.sync(self.karthik, [new], ["task", "tasklist"])
        item = SpaceItem.objects.get(space_id=sid, key="t2")
        self.assertEqual(item.by_id, self.karthik.id)
        # A task that isn't in the shared list is refused.
        r = self.sync(self.karthik, [{"kind": "task", "key": "t3", "data": {"title": "x", "list": "work"},
                                      "updated_ms": NOW, "space": sid}], ["task"])
        self.assertEqual(r["rejected"][0]["reason"], "not in this list")
        back = [c for s in self.space_of(self.priya) for c in s["changes"]]
        self.assertEqual({c["key"]: c["by"] for c in back if c["key"] == "t2"}, {"t2": "Karthik"})

    def test_busy_only_sends_the_times_never_the_title(self):
        c = self.connect(self.priya, self.karthik)
        self.assertTrue(c)
        self.share([{"account": self.karthik.id, "role": "busy"}])
        self.sync(self.priya, [dict(self.task, updated_ms=NOW + 1)], ["task", "tasklist"])
        got = self.space_of(self.karthik)[0]
        self.assertEqual(got["role"], "busy")
        data = got["changes"][0]["data"]
        self.assertEqual((data["title"], data["busy"], data["day"], data["time"]), ("", True, 20261208, 600))
        self.assertNotIn("notes", data)
        # Busy only is for calendars.
        r = self.call(self.priya, "post", "people/share", {"kind": "shoplist", "list": "groceries",
                                                           "shares": [{"account": self.karthik.id, "role": "busy"}]})
        self.assertEqual(r.status_code, 400)

    def test_stopping_moves_the_items_back_and_members_lose_it(self):
        sid = self.share([{"group": self.g.id, "role": "edit"}])["space"]
        self.sync(self.priya, [dict(self.task, updated_ms=NOW + 1)], ["task", "tasklist"])
        self.share([])
        self.assertFalse(SharedSpace.objects.filter(pk=sid).exists())
        self.assertTrue(SyncItem.objects.filter(account=self.priya, key="t1", deleted=False).exists())
        self.assertEqual(self.space_of(self.arun), [])

    def test_moving_a_task_out_of_a_shared_list(self):
        sid = self.share([{"group": self.g.id, "role": "view"}])["space"]
        self.sync(self.priya, [dict(self.task, updated_ms=NOW + 1)], ["task", "tasklist"])
        moved = dict(self.task, updated_ms=NOW + 10, data=dict(self.task["data"], list="work"))
        self.sync(self.priya, [moved], ["task", "tasklist"])
        self.assertTrue(SpaceItem.objects.get(space_id=sid, key="t1").deleted)
        self.assertEqual(SyncItem.objects.get(account=self.priya, key="t1").data["list"], "work")

    def test_a_member_who_leaves_the_group_loses_its_lists_and_their_own_shares_end(self):
        sid = self.share([{"group": self.g.id, "role": "view"}])["space"]
        self.ok(self.arun, "post", f"people/groups/{self.g.id}/leave")
        self.assertEqual(self.space_of(self.arun), [])
        self.assertTrue(SharedSpace.objects.filter(pk=sid).exists())

    def test_leaving_a_share(self):
        sid = self.share([{"group": self.g.id, "role": "view"}])["space"]
        self.ok(self.arun, "post", f"people/spaces/{sid}/leave")
        self.assertEqual(self.space_of(self.arun), [])
        self.assertEqual(len(self.space_of(self.karthik)), 1)

    def test_share_targets_are_checked(self):
        stranger = self.person("Stranger")
        r = self.call(self.priya, "post", "people/share", {"kind": "tasklist", "list": "personal",
                                                           "shares": [{"account": stranger.id, "role": "view"}]})
        self.assertEqual(r.status_code, 403)

    def test_ask_to_see(self):
        self.connect(self.karthik, self.priya)
        self.ok(self.karthik, "post", "people/ask", {"account": self.priya.id})
        ask = self.state(self.priya)["requests"]["asks"][0]
        self.assertEqual(ask["name"], "Karthik")
        self.share([{"account": self.karthik.id, "role": "view"}])
        self.ok(self.priya, "post", f"people/asks/{ask['id']}/answer")
        self.assertEqual(self.state(self.priya)["requests"]["asks"], [])
        self.assertEqual(self.space_of(self.karthik)[0]["role"], "view")


class AssignTests(PeopleCase):
    def setUp(self):
        super().setUp()
        self.priya, self.arun, self.meena = self.person("Priya"), self.person("Arun"), self.person("Meena")
        self.g = self.group(self.priya, "Family", self.arun)

    def give(self, by, to, title="Bring the documents"):
        return self.call(by, "post", "people/assign", {"to": to.id, "group": self.g.id, "giver_key": "g1",
                                                       "task": {"title": title, "day": 20261214, "time": 600, "list": "family",
                                                                "contact": {"phone": "+91"}}})

    def test_auto_accept_puts_it_in_their_to_do(self):
        r = self.give(self.priya, self.arun)
        self.assertEqual(r.status_code, 200)
        a = PeopleAssignment.objects.get()
        self.assertEqual((a.state, a.auto), ("accepted", True))
        item = SyncItem.objects.get(account=self.arun, key=f"as-{a.id}")
        self.assertEqual(item.data["from"]["name"], "Priya")
        self.assertEqual(item.data["from"]["group"], "Family")
        self.assertEqual(item.data["list"], "personal")
        self.assertNotIn("contact", item.data)
        # Their phone marks progress, then done: the giver sees it.
        key = f"as-{a.id}"
        self.sync(self.arun, [{"kind": "task", "key": key, "data": dict(item.data, progress_ms=NOW, progress_via="call"),
                               "updated_ms": NOW + 1}], ["task"])
        given = self.state(self.priya)["assignments"]["given"][0]
        self.assertEqual((given["progress_via"], given["done_ms"]), ("call", 0))
        self.sync(self.arun, [{"kind": "task", "key": key, "data": dict(item.data, done=True, done_ms=NOW + 2),
                               "updated_ms": NOW + 2}], ["task"])
        self.assertEqual(self.state(self.priya)["assignments"]["given"][0]["done_ms"], NOW + 2)

    def test_ask_me_first_waits_and_can_be_declined(self):
        self.ok(self.arun, "post", "people/settings", {"ask_first": [self.priya.id]})
        self.give(self.priya, self.arun)
        waiting = self.state(self.arun)["assignments"]["waiting"]
        self.assertEqual([w["by_name"] for w in waiting], ["Priya"])
        self.assertFalse(SyncItem.objects.filter(account=self.arun, kind="task").exists())
        self.ok(self.arun, "post", f"people/assignments/{waiting[0]['id']}/answer", {"accept": False})
        self.assertEqual(PeopleAssignment.objects.get().state, "declined")
        # Auto-accept off: everyone waits.
        self.ok(self.arun, "post", "people/settings", {"auto_accept": False, "ask_first": []})
        self.give(self.priya, self.arun, "Second")
        a = PeopleAssignment.objects.get(task__title="Second")
        self.ok(self.arun, "post", f"people/assignments/{a.id}/answer", {"accept": True})
        self.assertTrue(SyncItem.objects.filter(account=self.arun, key=f"as-{a.id}").exists())

    def test_only_connections_and_group_mates(self):
        self.assertEqual(self.give(self.priya, self.meena).status_code, 403)

    def test_edit_keeps_their_progress_and_take_back_removes_it(self):
        self.give(self.priya, self.arun)
        a = PeopleAssignment.objects.get()
        item = SyncItem.objects.get(account=self.arun, key=a.key)
        self.sync(self.arun, [{"kind": "task", "key": a.key, "data": dict(item.data, progress_ms=NOW, progress_via="sms"),
                               "updated_ms": item.updated_ms + 1}], ["task"])
        self.ok(self.priya, "post", f"people/assignments/{a.id}/edit", {"task": {"title": "Bring ALL the documents", "list": "family"}})
        item.refresh_from_db()
        self.assertEqual((item.data["title"], item.data["progress_via"]), ("Bring ALL the documents", "sms"))
        self.ok(self.priya, "post", f"people/assignments/{a.id}/cancel")
        item.refresh_from_db()
        self.assertTrue(item.deleted)
        self.assertFalse(PeopleAssignment.objects.exists())


class LedgerTests(PeopleCase):
    def test_group_balances_mark_paid_and_delete(self):
        priya, karthik, arun = self.person("Priya"), self.person("Karthik"), self.person("Arun")
        g = self.group(priya, "Family", karthik, arun)
        self.ok(priya, "post", "people/ledger/add", {"group": g.id, "title": "Dinner", "paise": 300000,
                                                    "paid_by": priya.id, "split": [priya.id, karthik.id, arun.id]})
        led = self.ok(karthik, "post", "people/ledger/add", {"group": g.id, "title": "Groceries", "paise": 124000,
                                                             "paid_by": karthik.id, "split": [priya.id, karthik.id]})["ledger"]
        mine = self.ok(priya, "get", "people/ledger", {"group": g.id})
        self.assertEqual({b["name"]: b["paise"] for b in mine["balances"]}, {"Karthik": 38000, "Arun": 100000})
        self.assertEqual(mine["net"], 138000)
        self.assertEqual({b["name"]: b["paise"] for b in led["balances"]}, {"Priya": -38000})
        # Mark paid clears it for everyone.
        self.ok(priya, "post", "people/ledger/add", {"group": g.id, "kind": "payment", "paid_by": arun.id, "to": priya.id,
                                                    "paise": 100000})
        mine = self.ok(priya, "get", "people/ledger", {"group": g.id})
        self.assertEqual({b["name"]: b["paise"] for b in mine["balances"]}, {"Karthik": 38000})
        # Only who added a line (or the Owner) deletes it.
        dinner = LedgerEntry.objects.get(title="Dinner")
        self.assertEqual(self.call(arun, "post", f"people/ledger/{dinner.id}/delete").status_code, 403)
        self.ok(priya, "post", f"people/ledger/{dinner.id}/delete")
        self.assertEqual(self.state(priya)["ledgers"][0]["group"], g.id)

    def test_equal_split_to_the_paisa(self):
        self.assertEqual(people.equal_split(100, [1, 2, 3]), [34, 33, 33])
        priya, arun = self.person("Priya"), self.person("Arun")
        g = self.group(priya, "Trip", arun)
        self.ok(priya, "post", "people/ledger/add", {"group": g.id, "title": "Taxi", "paise": 1001, "paid_by": priya.id,
                                                    "split": [priya.id, arun.id]})
        self.assertEqual([s["paise"] for s in LedgerEntry.objects.get().shares], [501, 500])

    def test_strangers_cannot_read_a_ledger(self):
        priya, stranger = self.person("Priya"), self.person("Stranger")
        g = self.group(priya, "Family")
        self.assertEqual(self.call(stranger, "get", "people/ledger", {"group": g.id}).status_code, 404)


class DeleteAccountTests(PeopleCase):
    def test_owned_groups_listed_then_deleted_unless_handed_over(self):
        priya, arun, karthik = self.person("Priya"), self.person("Arun"), self.person("Karthik")
        fam = self.group(priya, "Family", arun)
        trip = self.group(priya, "Trip", karthik)
        friends = self.group(arun, "Friends", priya)
        before = self.ok(priya, "get", "people/before-delete")
        self.assertEqual([g["name"] for g in before["owned"]], ["Family", "Trip"])
        self.assertEqual(before["member_of"], ["Friends"])
        self.ok(priya, "post", f"people/groups/{trip.id}/owner", {"account": karthik.id})
        self.ok(priya, "post", "account/delete")
        self.assertFalse(PeopleGroup.objects.filter(pk=fam.id).exists())
        self.assertTrue(PeopleGroup.objects.filter(pk=trip.id).exists())
        self.assertEqual(list(PeopleMember.objects.filter(group=friends).values_list("account_id", flat=True)), [arun.id])


@override_settings(**CLOUD)
class TalkGroupTests(PeopleCase):
    def setUp(self):
        super().setUp()
        cfg = AppConfig.load()
        cfg.pesu_enabled = True
        cfg.save()
        self.priya, self.karthik, self.diya = self.person("Priya"), self.person("Karthik"), self.person("Diya", date(2011, 1, 1))
        self.g = self.group(self.priya, "Family", self.karthik, self.diya)

    def on_talk(self, who):
        r = self.call(who, "post", "pesu/start", {"terms": True, "name": who.name})
        self.assertEqual(r.status_code, 200, r.content)

    def test_hidden_until_two_are_on_talk_and_under_18_never_in_it(self):
        self.on_talk(self.priya)
        self.assertEqual(self.ok(self.priya, "get", "pesu/groups")["groups"], [])
        self.on_talk(self.karthik)
        rows = self.ok(self.priya, "get", "pesu/groups")["groups"]
        self.assertEqual([(g["name"], g["on_talk"], g["members"]) for g in rows], [("Family", 2, 3)])
        self.assertEqual(self.call(self.diya, "get", f"pesu/groups/{self.g.id}").status_code, 403)
        t = self.ok(self.priya, "get", f"pesu/groups/{self.g.id}")
        self.assertEqual({m["name"]: m["on_talk"] for m in t["members"]}, {"Priya": True, "Karthik": True, "Diya": False})
        self.assertTrue(self.state(self.priya)["me"]["talk"])
        self.assertEqual(self.state(self.priya)["groups"][0]["talk_on"], 2)

    def test_send_read_owner_deletes_and_a_leavers_messages_go(self):
        self.on_talk(self.priya)
        self.on_talk(self.karthik)
        m1 = self.ok(self.karthik, "post", f"pesu/groups/{self.g.id}/send", {"text": "Reached home"})["message"]
        self.assertEqual(m1["from"]["name"], "Karthik")
        self.assertEqual(self.ok(self.priya, "get", "pesu/groups")["groups"][0]["unread"], 1)
        t = self.ok(self.priya, "get", f"pesu/groups/{self.g.id}")
        self.assertEqual([m["text"] for m in t["messages"]], ["Reached home"])
        self.assertEqual(self.ok(self.priya, "get", "pesu/groups")["groups"][0]["unread"], 0)
        # The Owner deletes anyone's message; others only their own.
        m2 = self.ok(self.priya, "post", f"pesu/groups/{self.g.id}/send", {"text": "Dinner at 8"})["message"]
        self.assertEqual(self.call(self.karthik, "post", f"pesu/groups/{self.g.id}/messages/{m2['id']}/delete").status_code, 403)
        self.ok(self.priya, "post", f"pesu/groups/{self.g.id}/messages/{m1['id']}/delete")
        self.ok(self.karthik, "post", f"pesu/groups/{self.g.id}/send", {"text": "Again"})
        self.ok(self.priya, "post", f"people/groups/{self.g.id}/remove", {"account": self.karthik.id})
        self.assertEqual(list(PesuGroupMessage.objects.values_list("text", flat=True)), ["Dinner at 8"])

    def test_mute_and_report(self):
        self.on_talk(self.priya)
        self.on_talk(self.karthik)
        m = self.ok(self.karthik, "post", f"pesu/groups/{self.g.id}/send", {"text": "spam"})["message"]
        self.assertTrue(self.ok(self.priya, "post", f"pesu/groups/{self.g.id}/mute", {"on": True})["muted"])
        self.ok(self.priya, "post", f"pesu/groups/{self.g.id}/report", {"message": m["id"], "reason": "spam", "block": True})
        rep = PesuReport.objects.get()
        self.assertEqual((rep.group_id, rep.who.account_id, rep.snapshot[0]["text"]), (self.g.id, self.karthik.id, "spam"))
        t = self.ok(self.priya, "get", f"pesu/groups/{self.g.id}")
        self.assertTrue(t["messages"][0]["blocked"])


class CycleShareTests(PeopleCase):
    def setUp(self):
        super().setUp()
        self.priya, self.karthik, self.amma = self.person("Priya"), self.person("Karthik"), self.person("Amma")
        self.connect(self.priya, self.karthik)
        kinds = ["cycleday", "cyclestock"]
        self.kinds = kinds
        self.sync(self.priya, [
            {"kind": "cycleday", "key": "20261120", "data": {"flow": 3, "sym": ["cramps"], "note": "rest"}, "updated_ms": NOW},
            {"kind": "cycleday", "key": "settings", "data": {"hint": 28, "period": 5, "name": "", "discreet": True}, "updated_ms": NOW},
            {"kind": "cyclestock", "key": "s1", "data": {"name": "Pads", "count": 2, "low": 3}, "updated_ms": NOW},
        ], kinds)

    def share(self, role, **target):
        return self.call(self.priya, "post", "people/share", {"kind": "cycle", "list": "cycle", "name": "Cycle",
                                                              "shares": [dict(target, role=role)]})

    def test_dates_only_hides_flow_symptoms_notes_and_stock(self):
        self.assertEqual(self.share("dates", account=self.karthik.id).status_code, 200)
        self.sync(self.priya, [{"kind": "cycleday", "key": "20261121", "data": {"flow": 2, "sym": [], "note": ""},
                                "updated_ms": NOW + 1}], self.kinds)
        got = self.sync(self.karthik, [], self.kinds)["spaces"]
        self.assertEqual([(s["kind"], s["role"]) for s in got], [("cycle", "dates")])
        by_key = {c["key"]: c for c in got[0]["changes"]}
        self.assertEqual(by_key["20261120"]["data"], {"flow": 2})
        self.assertEqual(by_key["settings"]["data"], {"hint": 28, "period": 5})
        self.assertFalse(any(c["kind"] == "cyclestock" for c in got[0]["changes"]))
        self.assertFalse(SyncItem.objects.filter(account=self.priya, kind="cycleday", key="20261121").exists())

    def test_everything_is_read_only_and_connections_only(self):
        self.share("all", account=self.karthik.id)
        sid = SharedSpace.objects.get(kind="cycle").id
        got = self.sync(self.karthik, [], self.kinds)["spaces"][0]
        self.assertEqual({c["key"] for c in got["changes"]}, {"20261120", "settings", "s1"})
        r = self.sync(self.karthik, [{"kind": "cycleday", "key": "20261122", "data": {"flow": 1}, "updated_ms": NOW + 9,
                                      "space": sid}], self.kinds)
        self.assertEqual(r["rejected"][0]["reason"], "view only")
        g = self.group(self.priya, "Family", self.amma)
        self.assertEqual(self.share("all", group=g.id).status_code, 403)
        self.assertEqual(self.share("view", account=self.karthik.id).status_code, 400)
        self.assertEqual(self.share("dates", account=self.amma.id).status_code, 403)  # not a connection

    def test_stop_sharing_brings_the_diary_back(self):
        self.share("all", account=self.karthik.id)
        self.sync(self.priya, [{"kind": "cycleday", "key": "20261121", "data": {"flow": 2}, "updated_ms": NOW + 1}], self.kinds)
        self.ok(self.priya, "post", "people/share", {"kind": "cycle", "list": "cycle", "shares": []})
        self.assertTrue(SyncItem.objects.filter(account=self.priya, kind="cycleday", key="20261121").exists())
        self.assertEqual(self.sync(self.karthik, [], self.kinds)["spaces"], [])
