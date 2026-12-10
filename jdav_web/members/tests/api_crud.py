"""Create/update/delete coverage for the members REST API.

The read paths and the interesting permission gates are covered by
:mod:`members.tests.api`, :mod:`members.tests.api_gaps` and
:mod:`members.tests.api_parity`. What was left untested is the plainer half of
each resource: the POST that creates it, the PATCH that edits it and the DELETE
that removes it, plus the handful of ``request-*`` actions that just send a
mail.

Each resource gets the same three questions — does the write happen, does it
come back as the right status, and is it refused without the permission — so
the file reads as one table rather than thirty unrelated cases.
"""

import datetime
import uuid
from types import SimpleNamespace

from contrib.testing import ApiTestMixin
from contrib.testing import isolated_subtest
from contrib.testing import make_member_user
from django.conf import settings
from django.contrib.auth.models import User
from django.core import mail
from django.test import TestCase
from django.utils import timezone
from mailer.models import EmailAddress
from members.api.schemas import MemberOut
from members.models import ActivityCategory
from members.models import DIVERSE
from members.models import Freizeit
from members.models import GEMEINSCHAFTS_TOUR
from members.models import Group
from members.models import Klettertreff
from members.models import MALE
from members.models import Member
from members.models import MemberNoteList
from members.models import MemberTraining
from members.models import MemberUnconfirmedProxy
from members.models import MemberWaitingList
from members.models import MUSKELKRAFT_ANREISE
from members.models import TrainingCategory
from members.tests.utils import INTERNAL_EMAIL
from oauth2_provider.models import get_access_token_model

from .api import grant

AccessToken = get_access_token_model()


class MembersCrudApiTestCase(ApiTestMixin, TestCase):
    """One authenticated caller, granted exactly the permission under test."""

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.user, cls.member = make_member_user("crudadmin")
        cls.plain_user, cls.plain = make_member_user("crudplain")
        cls.group = Group.objects.create(name="Steinboecke", year_from=2010, year_to=2015)
        # Leaders must be youth leaders (see ``api_validation``).
        youth_leaders = Group.objects.get(name=settings.YOUTH_LEADER_GROUP)
        cls.member.group.add(youth_leaders)
        cls.plain.group.add(youth_leaders)

    def as_admin(self, *codenames):
        return self.auth(grant(self.user, *codenames))

    def post(self, path, payload, **headers):
        return self.client.post(path, data=payload, content_type="application/json", **headers)

    def patch(self, path, payload, **headers):
        return self.client.patch(path, data=payload, content_type="application/json", **headers)

    # --- groups -----------------------------------------------------------

    def test_create_group(self):
        # Scalars and the leiter relation take different paths through the
        # create route, so both get a row.
        cases = [
            (
                {"name": "Gemsen", "year_from": 2012, "year_to": 2016, "leiter_ids": []},
                lambda g: self.assertEqual(g.year_from, 2012),
            ),
            (
                {"name": "Murmeltiere", "leiter_ids": [self.member.pk]},
                lambda g: self.assertEqual(list(g.leiters.all()), [self.member]),
            ),
        ]
        for payload, check in cases:
            with isolated_subtest(self, name=payload["name"]):
                r = self.post("/api/members/groups", payload, **self.as_admin("add_group"))
                self.assertStatus(r, 201)
                check(Group.objects.get(name=payload["name"]))

    def test_update_group(self):
        address = EmailAddress.objects.create(name="jugend")
        r = self.patch(
            "/api/members/groups/{}".format(self.group.pk),
            {
                "description": "Klettern",
                "leiter_ids": [self.member.pk],
                "contact_email_id": address.pk,
            },
            **self.as_admin("change_group"),
        )
        self.assertEqual(r.status_code, 200, r.content)
        self.group.refresh_from_db()
        self.assertEqual(self.group.description, "Klettern")
        self.assertEqual(list(self.group.leiters.all()), [self.member])
        self.assertEqual(self.group.contact_email, address)

    def test_delete_group(self):
        r = self.client.delete(
            "/api/members/groups/{}".format(self.group.pk), **self.as_admin("delete_group")
        )
        self.assertEqual(r.status_code, 204, r.content)
        self.assertFalse(Group.objects.filter(pk=self.group.pk).exists())

    def test_youth_leader_group_is_protected(self):
        # Neither deleting nor renaming the group every youth-leader check
        # keys off is allowed, however the caller is otherwise permissioned.
        group = Group.objects.get(name=settings.YOUTH_LEADER_GROUP)
        with isolated_subtest(self, action="delete"):
            r = self.client.delete(
                "/api/members/groups/{}".format(group.pk), **self.as_admin("delete_group")
            )
            self.assertStatus(r, 409)
            self.assertEqual(
                r.json(),
                {
                    "detail": "Die Jugendleitergruppe {} kann nicht gelöscht werden.".format(
                        settings.YOUTH_LEADER_GROUP
                    )
                },
            )
            self.assertTrue(Group.objects.filter(pk=group.pk).exists())
        with isolated_subtest(self, action="rename"):
            r = self.patch(
                "/api/members/groups/{}".format(group.pk),
                {"name": "Leitende"},
                **self.as_admin("change_group"),
            )
            self.assertStatus(r, 422)
            self.assertIn("name", r.json()["errors"])
            group.refresh_from_db()
            self.assertEqual(group.name, settings.YOUTH_LEADER_GROUP)

    # --- members ----------------------------------------------------------

    def test_create_member(self):
        r = self.post(
            "/api/members/",
            {
                "prename": "Neue",
                "lastname": "Person",
                "gender": MALE,
                "email": settings.TEST_MAIL,
                "group_ids": [self.group.pk],
            },
            **self.as_admin("add_global_member", "may_change_member_group"),
        )
        self.assertEqual(r.status_code, 201, r.content)
        created = Member.objects.get(prename="Neue", lastname="Person")
        self.assertEqual(list(created.group.all()), [self.group])

    def test_create_member_with_groups_needs_may_change_member_group(self):
        # The admin's add form shows the groups read-only without it.
        payload = {"prename": "Neue", "lastname": "Person", "gender": MALE}
        headers = self.as_admin("add_global_member")
        r = self.post("/api/members/", {**payload, "group_ids": [self.group.pk]}, **headers)
        self.assertEqual(r.status_code, 403, r.content)
        self.assertFalse(Member.objects.filter(prename="Neue", lastname="Person").exists())
        # Without groups the add permission is enough.
        r = self.post("/api/members/", {**payload, "group_ids": []}, **headers)
        self.assertEqual(r.status_code, 201, r.content)
        self.assertFalse(Member.objects.get(prename="Neue", lastname="Person").group.exists())

    def test_delete_member(self):
        victim = Member.objects.create(
            prename="Weg", lastname="Damit", gender=DIVERSE, email=settings.TEST_MAIL
        )
        r = self.client.delete(
            "/api/members/{}".format(victim.pk), **self.as_admin("delete_global_member")
        )
        self.assertEqual(r.status_code, 204, r.content)
        self.assertFalse(Member.objects.filter(pk=victim.pk).exists())

    def test_retrieve_me(self):
        r = self.client.get("/api/members/me", **self.auth(self.user))
        self.assertEqual(r.status_code, 200, r.content)
        body = r.json()
        self.assertEqual(body["member_id"], self.member.pk)
        self.assertEqual(body["user_id"], self.user.pk)

    # --- excursions -------------------------------------------------------

    def _excursion(self):
        return Freizeit.objects.create(
            name="Hochtour",
            difficulty=1,
            tour_type=GEMEINSCHAFTS_TOUR,
            tour_approach=MUSKELKRAFT_ANREISE,
            date=timezone.localtime(),
        )

    def test_create_excursion(self):
        r = self.post(
            "/api/members/excursions",
            {
                "name": "Skitour",
                "difficulty": 2,
                "tour_type": GEMEINSCHAFTS_TOUR,
                "tour_approach": MUSKELKRAFT_ANREISE,
                "group_ids": [self.group.pk],
                "jugendleiter_ids": [self.member.pk],
            },
            **self.as_admin("add_global_freizeit"),
        )
        self.assertEqual(r.status_code, 201, r.content)
        excursion = Freizeit.objects.get(name="Skitour")
        self.assertEqual(list(excursion.groups.all()), [self.group])
        self.assertEqual(list(excursion.jugendleiter.all()), [self.member])

    def test_update_excursion(self):
        excursion = self._excursion()
        excursion.jugendleiter.add(self.member)
        r = self.patch(
            "/api/members/excursions/{}".format(excursion.pk),
            {"place": "Zillertal", "kilometers_traveled": 120},
            **self.auth(self.user),
        )
        self.assertEqual(r.status_code, 200, r.content)
        excursion.refresh_from_db()
        self.assertEqual(excursion.place, "Zillertal")
        self.assertEqual(excursion.kilometers_traveled, 120)

    def test_delete_excursion(self):
        excursion = self._excursion()
        r = self.client.delete(
            "/api/members/excursions/{}".format(excursion.pk),
            **self.as_admin("delete_global_freizeit"),
        )
        self.assertEqual(r.status_code, 204, r.content)
        self.assertFalse(Freizeit.objects.filter(pk=excursion.pk).exists())

    def test_write_actions_forbidden_without_permission(self):
        # One caller with no permissions at all, across the create/delete
        # routes that each have their own dedicated success test: the gate
        # refuses the request and leaves the database untouched.
        cases = [
            ("create group", "post", "/api/members/groups", {"name": "Nope"}),
            (
                "create member",
                "post",
                "/api/members/",
                {"prename": "Nicht", "lastname": "Erlaubt", "gender": DIVERSE},
            ),
            (
                "create excursion",
                "post",
                "/api/members/excursions",
                {"name": "Nope", "difficulty": 1, "tour_type": GEMEINSCHAFTS_TOUR},
            ),
            ("delete group", "delete", "/api/members/groups/{}".format(self.group.pk), None),
        ]
        for label, method, path, payload in cases:
            with self.subTest(label):
                r = self.call(method, path, user=self.plain_user, data=payload)
                self.assertStatus(r, 403)
        self.assertFalse(Group.objects.filter(name="Nope").exists())
        self.assertFalse(Member.objects.filter(prename="Nicht").exists())
        self.assertFalse(Freizeit.objects.filter(name="Nope").exists())
        self.assertTrue(Group.objects.filter(pk=self.group.pk).exists())

    # --- trainings --------------------------------------------------------

    def _category(self, permission_needed=False):
        return TrainingCategory.objects.create(
            name="Kategorie {}".format(uuid.uuid4().hex[:6]),
            permission_needed=permission_needed,
        )

    def test_create_training(self):
        category = self._category()
        r = self.post(
            "/api/members/trainings",
            {
                "title": "Kletterschein",
                "member_id": self.member.pk,
                "category_id": category.pk,
            },
            **self.as_admin("add_global_membertraining"),
        )
        self.assertEqual(r.status_code, 201, r.content)
        self.assertTrue(
            MemberTraining.objects.filter(member=self.member, title="Kletterschein").exists()
        )

    def test_create_training_for_someone_else_forbidden(self):
        category = self._category()
        r = self.post(
            "/api/members/trainings",
            {"title": "Fremd", "member_id": self.plain.pk, "category_id": category.pk},
            **self.auth(self.user),
        )
        self.assertEqual(r.status_code, 403)
        self.assertFalse(MemberTraining.objects.filter(title="Fremd").exists())

    def test_list_trainings(self):
        MemberTraining.objects.create(
            member=self.member, title="Eigenes", category=self._category()
        )
        r = self.client.get("/api/members/trainings", **self.auth(self.user))
        self.assertEqual(r.status_code, 200, r.content)
        self.assertIn("Eigenes", {t["title"] for t in r.json()})

    def test_list_trainings_filtered_by_member(self):
        category = self._category()
        MemberTraining.objects.create(member=self.member, title="Eigenes", category=category)
        MemberTraining.objects.create(member=self.plain, title="Fremdes", category=category)
        headers = self.as_admin("list_global_membertraining", "view_global_membertraining")
        unfiltered = self.client.get("/api/members/trainings", **headers)
        self.assertEqual({t["title"] for t in unfiltered.json()}, {"Eigenes", "Fremdes"})
        r = self.client.get("/api/members/trainings", {"member": self.plain.pk}, **headers)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual([t["title"] for t in r.json()], ["Fremdes"])
        self.assertEqual({t["member_id"] for t in r.json()}, {self.plain.pk})

    def test_list_trainings_member_filter_keeps_permission_scope(self):
        category = self._category()
        MemberTraining.objects.create(member=self.member, title="Eigenes", category=category)
        MemberTraining.objects.create(member=self.plain, title="Fremdes", category=category)
        # Without the global list permission the filter narrows, never widens.
        own = self.client.get(
            "/api/members/trainings", {"member": self.member.pk}, **self.auth(self.user)
        )
        self.assertEqual([t["title"] for t in own.json()], ["Eigenes"])
        other = self.client.get(
            "/api/members/trainings", {"member": self.plain.pk}, **self.auth(self.user)
        )
        self.assertEqual(other.status_code, 200, other.content)
        self.assertEqual(other.json(), [])

    def test_list_trainings_leaves_out_certificates_the_caller_may_not_open(self):
        category = self._category()
        MemberTraining.objects.create(
            member=self.member,
            title="Eigenes",
            category=category,
            certificate="training_forms/e.pdf",
        )
        MemberTraining.objects.create(
            member=self.plain,
            title="Fremdes",
            category=category,
            certificate="training_forms/f.pdf",
        )
        # Listing every training does not mean viewing every member's.
        r = self.client.get("/api/members/trainings", **self.as_admin("list_global_membertraining"))
        self.assertEqual(r.status_code, 200, r.content)
        certificates = {t["title"]: t["certificate"] for t in r.json()}
        self.assertTrue(certificates["Eigenes"].endswith("training_forms/e.pdf"))
        self.assertIsNone(certificates["Fremdes"])

    def test_delete_training(self):
        training = MemberTraining.objects.create(
            member=self.member, title="Weg", category=self._category()
        )
        r = self.client.delete(
            "/api/members/trainings/{}".format(training.pk), **self.auth(self.user)
        )
        self.assertEqual(r.status_code, 204, r.content)
        self.assertFalse(MemberTraining.objects.filter(pk=training.pk).exists())

    # --- categories -------------------------------------------------------

    def test_selector_and_klettertreff_crud(self):
        # The four "plain" resources: create, optionally fetch and update,
        # then delete, each gated on its own add/view/change/delete codename.
        cases = [
            dict(
                path="/api/members/activity-categories",
                perms=("add_activitycategory", "view_activitycategory", "change_activitycategory"),
                create={"name": "Kletterabend", "ljp_category": "Klettern", "description": "Halle"},
                model=ActivityCategory,
                create_check=None,
                fetch_check=lambda body: self.assertEqual(body["name"], "Kletterabend"),
                update={"description": "Fels"},
                update_check=lambda obj: self.assertEqual(obj.description, "Fels"),
            ),
            dict(
                path="/api/members/training-categories",
                perms=("add_trainingcategory", "view_trainingcategory", "change_trainingcategory"),
                create={"name": "Grundkurs", "permission_needed": False},
                model=TrainingCategory,
                create_check=None,
                fetch_check=lambda body: None,
                update={"permission_needed": True},
                update_check=lambda obj: self.assertTrue(obj.permission_needed),
            ),
            dict(
                path="/api/members/klettertreff",
                perms=("add_klettertreff", "change_klettertreff", "view_klettertreff"),
                create={"group_id": self.group.pk, "location": "Halle", "topic": "Vorstieg"},
                model=Klettertreff,
                create_check=None,
                fetch_check=None,
                update={"topic": "Toprope"},
                update_check=lambda obj: self.assertEqual(obj.topic, "Toprope"),
            ),
            dict(
                path="/api/members/note-lists",
                perms=("add_membernotelist", "view_membernotelist"),
                create={"title": "Ausfahrt"},
                model=MemberNoteList,
                create_check=lambda obj: self.assertEqual(obj.title, "Ausfahrt"),
                fetch_check=None,
                update=None,
                update_check=None,
            ),
        ]
        for case in cases:
            with isolated_subtest(self, path=case["path"]):
                delete_perm = "delete_{}".format(case["model"]._meta.model_name)
                headers = self.as_admin(*case["perms"], delete_perm)
                created = self.post(case["path"], case["create"], **headers)
                self.assertStatus(created, 201)
                object_id = created.json()["id"]
                if case["create_check"] is not None:
                    case["create_check"](case["model"].objects.get(pk=object_id))
                if case["fetch_check"] is not None:
                    fetched = self.client.get("{}/{}".format(case["path"], object_id), **headers)
                    self.assertStatus(fetched, 200)
                    case["fetch_check"](fetched.json())
                if case["update"] is not None:
                    updated = self.patch(
                        "{}/{}".format(case["path"], object_id), case["update"], **headers
                    )
                    self.assertStatus(updated, 200)
                    case["update_check"](case["model"].objects.get(pk=object_id))
                removed = self.client.delete("{}/{}".format(case["path"], object_id), **headers)
                self.assertStatus(removed, 204)
                self.assertFalse(case["model"].objects.filter(pk=object_id).exists())

    # --- registrations ----------------------------------------------------

    def _registration(self):
        member = Member.objects.create(
            prename="Neu",
            lastname="Angemeldet",
            gender=DIVERSE,
            email=settings.TEST_MAIL,
            confirmed=False,
        )
        member.group.add(self.group)
        return MemberUnconfirmedProxy.objects.get(pk=member.pk)

    def test_update_registration(self):
        registration = self._registration()
        r = self.patch(
            "/api/members/registrations/{}".format(registration.pk),
            {"town": "Ludwigsburg"},
            **self.as_admin("may_manage_all_registrations"),
        )
        self.assertEqual(r.status_code, 200, r.content)
        registration.refresh_from_db()
        self.assertEqual(registration.town, "Ludwigsburg")

    def test_delete_registration(self):
        registration = self._registration()
        r = self.client.delete(
            "/api/members/registrations/{}".format(registration.pk),
            **self.as_admin("delete_global_member", "may_manage_all_registrations"),
        )
        self.assertEqual(r.status_code, 204, r.content)
        self.assertFalse(Member.objects.filter(pk=registration.pk).exists())

    # --- waiters ----------------------------------------------------------

    def _waiter(self):
        return MemberWaitingList.objects.create(
            prename="Warte",
            lastname="Person",
            gender=DIVERSE,
            email=settings.TEST_MAIL,
            birth_date=timezone.now().date(),
        )

    def test_delete_waiter(self):
        waiter = self._waiter()
        r = self.client.delete(
            "/api/members/waiters/{}".format(waiter.pk),
            **self.as_admin("delete_global_memberwaitinglist"),
        )
        self.assertEqual(r.status_code, 204, r.content)
        self.assertFalse(MemberWaitingList.objects.filter(pk=waiter.pk).exists())

    def test_list_and_retrieve(self):
        # The listing shows the target and the detail route opens it, for
        # every "plain" list/retrieve pair that has no dedicated CRUD test.
        registration = self._registration()
        waiter = self._waiter()
        cases = [
            (
                "/api/members/registrations",
                registration,
                self.as_admin("may_manage_all_registrations"),
            ),
            (
                "/api/members/waiters",
                waiter,
                self.as_admin("list_global_memberwaitinglist", "view_global_memberwaitinglist"),
            ),
        ]
        for list_path, target, headers in cases:
            with self.subTest(list_path):
                listed = self.client.get(list_path, **headers)
                self.assertStatus(listed, 200)
                self.assertIn(target.pk, {row["id"] for row in listed.json()})
                fetched = self.client.get("{}/{}".format(list_path, target.pk), **headers)
                self.assertStatus(fetched, 200)

    # --- member- and waiter-scoped mail actions ----------------------------

    def test_mail_actions_send_one_mail(self):
        waiter = self._waiter()
        unconfirmed_waiter = self._waiter()
        unconfirmed_waiter.mail_confirmed = False
        unconfirmed_waiter.save()
        cases = [
            (
                "/api/members/waiters/{}/request-wait-confirmation".format(waiter.pk),
                self.as_admin("change_global_memberwaitinglist", "view_global_memberwaitinglist"),
            ),
            (
                "/api/members/waiters/{}/request-mail-confirmation".format(unconfirmed_waiter.pk),
                self.as_admin("change_global_memberwaitinglist", "view_global_memberwaitinglist"),
            ),
            (
                "/api/members/{}/request-echo".format(self.member.pk),
                self.as_admin("change_global_member", "view_global_member"),
            ),
            (
                "/api/members/{}/request-registration-form".format(self.member.pk),
                self.as_admin("change_global_member", "view_global_member"),
            ),
        ]
        for path, headers in cases:
            with isolated_subtest(self, path=path):
                mail.outbox = []
                r = self.post(path, {}, **headers)
                self.assertStatus(r, 200)
                self.assertEqual(len(mail.outbox), 1)

    # --- the relation half of each update ---------------------------------
    #
    # Scalars and relations take different paths through these endpoints, and
    # the relation half was the untested one.

    def test_update_excursion_replaces_its_relations(self):
        excursion = self._excursion()
        excursion.jugendleiter.add(self.member)
        category = ActivityCategory.objects.create(
            name="Klettern", ljp_category="Klettern", description="Halle"
        )
        r = self.patch(
            "/api/members/excursions/{}".format(excursion.pk),
            {
                "group_ids": [self.group.pk],
                "jugendleiter_ids": [self.member.pk, self.plain.pk],
                "activity_ids": [category.pk],
            },
            **self.auth(self.user),
        )
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(list(excursion.groups.all()), [self.group])
        self.assertEqual(set(excursion.jugendleiter.all()), {self.member, self.plain})
        self.assertEqual(list(excursion.activity.all()), [category])

    def test_update_klettertreff_moves_it_and_replaces_its_leaders(self):
        headers = self.as_admin("add_klettertreff", "change_klettertreff", "view_klettertreff")
        other_group = Group.objects.create(name="Gemsen", year_from=2012, year_to=2016)
        created = self.post(
            "/api/members/klettertreff",
            {"group_id": self.group.pk, "location": "Halle"},
            **headers,
        )
        self.assertEqual(created.status_code, 201, created.content)
        treff_id = created.json()["id"]

        r = self.patch(
            "/api/members/klettertreff/{}".format(treff_id),
            {"group_id": other_group.pk, "jugendleiter_ids": [self.member.pk]},
            **headers,
        )
        self.assertEqual(r.status_code, 200, r.content)
        treff = Klettertreff.objects.get(pk=treff_id)
        self.assertEqual(treff.group, other_group)
        self.assertEqual(list(treff.jugendleiter.all()), [self.member])
        # The response reflects the change, naming the new leader by id and name.
        body = r.json()
        self.assertEqual(body["group"]["id"], other_group.pk)
        self.assertEqual(body["jugendleiter"], [{"id": self.member.pk, "name": self.member.name}])
        self.assertEqual(body["attendees"], [])

    def test_update_training_moves_it_and_replaces_its_activities(self):
        category = self._category()
        other_category = self._category()
        activity = ActivityCategory.objects.create(
            name="Theorieabend", ljp_category="Theorie", description="Raum"
        )
        training = MemberTraining.objects.create(
            member=self.member, title="Kurs", category=category
        )
        r = self.patch(
            "/api/members/trainings/{}".format(training.pk),
            {
                "member_id": self.member.pk,
                "category_id": other_category.pk,
                "activity_ids": [activity.pk],
            },
            **self.auth(self.user),
        )
        self.assertEqual(r.status_code, 200, r.content)
        training.refresh_from_db()
        self.assertEqual(training.category, other_category)
        self.assertEqual(list(training.activity.all()), [activity])

    def test_setting_a_members_login_account_needs_its_own_permission(self):
        # Linking a Django account to a member is an escalation step, so it is
        # gated separately from ordinary member edits.
        # A free account: `Member.user` is one-to-one, so one already linked to
        # another member would fail on uniqueness before reaching the gate.
        account = User.objects.create_user("ohne-mitglied", password="secret")
        refused = self.patch(
            "/api/members/{}".format(self.member.pk),
            {"user_id": account.pk},
            **self.as_admin("change_global_member", "view_global_member"),
        )
        self.assertEqual(refused.status_code, 403, refused.content)

        allowed = self.patch(
            "/api/members/{}".format(self.member.pk),
            {"user_id": account.pk},
            **self.as_admin("may_set_auth_user"),
        )
        self.assertEqual(allowed.status_code, 200, allowed.content)
        self.member.refresh_from_db()
        self.assertEqual(self.member.user, account)

    def test_clearing_a_members_login_account(self):
        # The relation is nullable, so the picker's "no account" option sends an
        # explicit null — which must unlink rather than be silently ignored.
        r = self.patch(
            "/api/members/{}".format(self.member.pk),
            {"user_id": None},
            **self.as_admin("may_set_auth_user"),
        )
        self.assertEqual(r.status_code, 200, r.content)
        self.assertIsNone(r.json()["user_id"])
        self.member.refresh_from_db()
        self.assertIsNone(self.member.user)

    def test_login_account_options_need_the_field_permission(self):
        # The options behind the member's "Nutzer" field are gated on the very
        # permission that lets one change it, not on logindata.view_logindatum: the admin
        # renders the select for exactly those users.
        free = User.objects.create_user("ohne-mitglied-3", password="secret")
        registration = self._registration()
        taken_by_registration = User.objects.create_user("noch-unbestaetigt", password="secret")
        registration.user = taken_by_registration
        registration.save()
        refused = self.client.get("/api/members/auth-users", **self.as_admin("view_global_member"))
        self.assertEqual(refused.status_code, 403, refused.content)

        allowed = self.client.get("/api/members/auth-users", **self.as_admin("may_set_auth_user"))
        self.assertEqual(allowed.status_code, 200, allowed.content)
        options = {o["username"]: o for o in allowed.json()}
        self.assertEqual(
            options[free.username], {"id": free.pk, "username": free.username, "taken": False}
        )
        # An account already taken still shows up (as in the admin) but only
        # says so — an unconfirmed registration holds it just as firmly.
        self.assertTrue(options[self.user.username]["taken"])
        self.assertTrue(options[taken_by_registration.username]["taken"])

    def test_login_account_options_name_no_member(self):
        # may_set_auth_user says one may *write* the link; it says nothing about
        # who a member is. Member.may_view is this app's whole permission model,
        # so the picker must not route around it: a member the caller may
        # neither list nor retrieve must not surface here by name either.
        stranger_user, stranger = make_member_user("fremde-anmeldung")
        stranger.prename = "Geheime"
        stranger.lastname = "Person"
        stranger.save()
        headers = self.as_admin("may_set_auth_user")
        refused = self.client.get("/api/members/{}".format(stranger.pk), **headers)
        self.assertEqual(refused.status_code, 403, refused.content)

        r = self.client.get("/api/members/auth-users", **headers)
        self.assertEqual(r.status_code, 200, r.content)
        body = r.content.decode()
        self.assertNotIn("Geheime", body)
        self.assertNotIn("Person", body)
        # ...while the option still warns that the account is spoken for.
        options = {o["username"]: o for o in r.json()}
        self.assertTrue(options[stranger_user.username]["taken"])

    def test_registrations_are_empty_for_an_account_without_a_member(self):
        # The list is scoped by the caller's led groups; with no member behind
        # the account there is nothing to scope by, so it must show nothing
        # rather than everything.
        self._registration()
        account = User.objects.create_user("ohne-mitglied-2", password="secret", is_staff=True)
        token = AccessToken.objects.create(
            user=account,
            application=self.application,
            token="tok-none-{}".format(uuid.uuid4().hex[:8]),
            expires=timezone.now() + datetime.timedelta(days=1),
            scope="read write kompass-api",
        )
        r = self.client.get(
            "/api/members/registrations",
            HTTP_AUTHORIZATION="Bearer {}".format(token.token),
        )
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json(), [])

    def test_actions_rejected_on_an_unfit_member(self):
        # Each action needs a precondition the member below lacks: a birth
        # date for the echo mail, a linked account for the password reset.
        no_birthday = Member.objects.create(
            prename="Ohne", lastname="Geburtstag", gender=DIVERSE, email=settings.TEST_MAIL
        )
        no_account = Member.objects.create(
            prename="Ohne", lastname="Konto", gender=DIVERSE, email=settings.TEST_MAIL
        )
        cases = [
            (
                "/api/members/{}/request-echo".format(no_birthday.pk),
                self.as_admin("change_global_member", "view_global_member"),
            ),
            (
                "/api/members/{}/request-password-reset".format(no_account.pk),
                self.as_admin("may_invite_as_user", "view_global_member"),
            ),
        ]
        for path, headers in cases:
            with self.subTest(path):
                r = self.post(path, {}, **headers)
                self.assertStatus(r, 422)

    def test_activity_score_is_computed_when_not_annotated(self):
        # The list route annotates the score; the detail route has to compute it
        # for the single row instead.
        r = self.client.get(
            "/api/members/{}".format(self.member.pk),
            **self.as_admin("view_global_member"),
        )
        self.assertEqual(r.status_code, 200, r.content)
        self.assertIn("activity_score", r.json())

    def test_member_out_prefers_an_annotation_over_recomputing(self):
        # `MemberOut` is served by the detail routes, none of which annotate, so
        # it recomputes — but it takes an annotation when one is there. Pinned
        # directly: no route reaches the fast path today, and if one starts
        # annotating, this is the behaviour it will get.
        annotated = SimpleNamespace(_activity_score=7)
        self.assertEqual(MemberOut.resolve_activity_score(annotated), 7)

        # Without one it falls back to a query for this member alone.
        self.assertIsNotNone(MemberOut.resolve_activity_score(self.member))

    def test_activity_score_comes_from_the_annotation_on_the_list(self):
        # The list route annotates the score in one query; the resolver has to
        # use that rather than recomputing per row.
        excursion = self._excursion()
        excursion.jugendleiter.add(self.member)
        r = self.client.get("/api/members/", **self.as_admin("list_global_member"))
        self.assertEqual(r.status_code, 200, r.content)
        row = next(m for m in r.json() if m["id"] == self.member.pk)
        self.assertIsNotNone(row["activity_score"])

    def test_request_password_reset_for_a_member_with_an_account(self):
        account = User.objects.create_user("mit-konto", password="secret")
        member = Member.objects.create(
            prename="Mit",
            lastname="Konto",
            gender=DIVERSE,
            email=INTERNAL_EMAIL,
        )
        member.user = account
        member.save()
        mail.outbox = []
        r = self.post(
            "/api/members/{}/request-password-reset".format(member.pk),
            {},
            **self.as_admin("may_invite_as_user", "view_global_member"),
        )
        self.assertEqual(r.status_code, 204, r.content)
        self.assertEqual(len(mail.outbox), 1)

    def test_a_member_with_no_address_at_all_is_not_mailed(self):
        # `send_mail` addresses only the fields that hold an address; with none
        # set there is no recipient and the mailer must not be handed a None.
        member = Member.objects.create(prename="Ohne", lastname="Adresse", gender=DIVERSE, email="")
        mail.outbox = []
        member.send_mail("Betreff", "Inhalt")
        self.assertEqual(mail.outbox, [])
