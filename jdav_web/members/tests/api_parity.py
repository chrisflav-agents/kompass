"""End-to-end tests for the admin-parity expansion of the members REST API.

These cover the endpoints and fields added to reach full Django-admin parity:
the dedicated registrations list, the new PATCH surfaces (waiters, excursions,
note-lists, klettertreff and the expanded member/training/group updates), the
per-field permission gates, the ActivityCategory / TrainingCategory selector
CRUD and the member choice-enum endpoint. Each new surface is exercised for an
authorized 200, an unauthorized 403 and (where applicable) a 422 validation
failure, mirroring ``members/tests/api.py``.
"""

from functools import partial

from contrib.testing import ApiTestMixin
from contrib.testing import grant_permissions
from contrib.testing import isolated_subtest
from contrib.testing import make_member_user
from django.conf import settings
from django.test import TestCase
from django.utils import timezone
from members.models import ActivityCategory
from members.models import DIVERSE
from members.models import Freizeit
from members.models import GEMEINSCHAFTS_TOUR
from members.models import Group
from members.models import Klettertreff
from members.models import Member
from members.models import MemberNoteList
from members.models import MemberTraining
from members.models import MemberWaitingList
from members.models import TrainingCategory

grant = partial(grant_permissions, app_label="members")


class MembersApiParityTestCase(ApiTestMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.owner_user, cls.owner = make_member_user("owner")
        cls.other_user, cls.other = make_member_user("other")
        cls.admin_user, cls.admin = make_member_user("admin")
        cls.admin_user = grant(
            cls.admin_user,
            "list_global_member",
            "view_global_member",
            "change_global_member",
            "view_group",
        )
        cls.group = Group.objects.create(name="Alpenfuechse", year_from=2010, year_to=2015)

    def patch(self, path, user, **data):
        return self.client.patch(
            path, data=data, content_type="application/json", **self.auth(user)
        )

    # --- registrations list ----------------------------------------------

    def make_unconfirmed(self, prename, group=None):
        member = Member.objects.create(
            prename=prename,
            lastname="Reg",
            birth_date=timezone.now().date(),
            email=settings.TEST_MAIL,
            gender=DIVERSE,
            confirmed=False,
            confirmed_mail=True,
        )
        if group is not None:
            member.group.add(group)
        return member

    def test_registrations_all_with_manage_permission(self):
        manager = grant(self.admin_user, "may_manage_all_registrations")
        reg = self.make_unconfirmed("Regone")
        r = self.client.get("/api/members/registrations", **self.auth(manager))
        self.assertStatus(r, 200)
        self.assertIn(reg.pk, {m["id"] for m in r.json()})

    def test_registrations_scoped_to_led_groups(self):
        self.group.leiters.add(self.owner)
        in_group = self.make_unconfirmed("InGroup", group=self.group)
        elsewhere = self.make_unconfirmed("Elsewhere")
        r = self.client.get("/api/members/registrations", **self.auth(self.owner_user))
        self.assertStatus(r, 200)
        ids = {m["id"] for m in r.json()}
        self.assertIn(in_group.pk, ids)
        self.assertNotIn(elsewhere.pk, ids)

    # --- waiter / excursion / note-list / klettertreff PATCH --------------

    def make_waiter(self, prename="Wait"):
        return MemberWaitingList.objects.create(
            prename=prename,
            lastname="Applicant",
            birth_date=timezone.now().date(),
            email=settings.TEST_MAIL,
            gender=DIVERSE,
        )

    def make_excursion(self, leader=None):
        excursion = Freizeit.objects.create(
            name="Zugspitze",
            tour_type=GEMEINSCHAFTS_TOUR,
            kilometers_traveled=10,
            difficulty=1,
        )
        if leader is not None:
            excursion.jugendleiter.add(leader)
        return excursion

    def make_klettertreff(self):
        return Klettertreff.objects.create(
            group=self.group, date=timezone.now().date(), location="Hall", topic="Bouldern"
        )

    def test_resource_update_authorized_and_forbidden(self):
        # Each PATCH route added for admin parity is gated on its own
        # permission, except the excursion: that one gates on leading it.
        waiter = self.make_waiter()
        excursion = self.make_excursion(leader=self.owner)
        notelist = MemberNoteList.objects.create(title="Old", date=timezone.now().date())
        kt = self.make_klettertreff()
        # (label, path, forbidden user, authorized-user factory, payload, object, field)
        cases = [
            (
                "waiter",
                "/api/members/waiters/{}".format(waiter.pk),
                self.owner_user,
                lambda: grant(self.admin_user, "change_global_memberwaitinglist"),
                {"prename": "Renamed"},
                waiter,
            ),
            (
                "excursion",
                "/api/members/excursions/{}".format(excursion.pk),
                self.other_user,
                lambda: self.owner_user,
                {"name": "Watzmann"},
                excursion,
            ),
            (
                "note_list",
                "/api/members/note-lists/{}".format(notelist.pk),
                self.owner_user,
                lambda: grant(self.admin_user, "change_membernotelist"),
                {"title": "New"},
                notelist,
            ),
            (
                "klettertreff",
                "/api/members/klettertreff/{}".format(kt.pk),
                self.owner_user,
                lambda: grant(self.admin_user, "change_klettertreff"),
                {"topic": "Toprope"},
                kt,
            ),
        ]
        for label, path, forbidden_user, authorized_user, payload, obj in cases:
            with isolated_subtest(self, label=label):
                r = self.patch(path, forbidden_user, **payload)
                self.assertStatus(r, 403)
                r = self.patch(path, authorized_user(), **payload)
                self.assertStatus(r, 200)
                obj.refresh_from_db()
                (field, expected), = payload.items()
                self.assertEqual(getattr(obj, field), expected)

    def test_waiter_update_invalid_gender_422(self):
        editor = grant(self.admin_user, "change_global_memberwaitinglist")
        waiter = self.make_waiter()
        r = self.patch("/api/members/waiters/{}".format(waiter.pk), editor, gender=99)
        self.assertStatus(r, 422)

    # --- excursion approval gating -----------------------------------------

    def test_excursion_approval_needs_both_view_and_manage_permission(self):
        # The admin hid approved/approval_comments without view_approval_excursion,
        # so neither permission alone is enough, however else the caller is
        # permissioned -- even the leader who may change the excursion's base fields.
        excursion = self.make_excursion(leader=self.owner)
        url = "/api/members/excursions/{}".format(excursion.pk)
        insufficient = [(), ("manage_approval_excursion",), ("view_approval_excursion",)]
        for codenames in insufficient:
            with isolated_subtest(self, codenames=codenames):
                actor = grant(self.owner_user, *codenames) if codenames else self.owner_user
                for field, value in (("approved", True), ("approval_comments", "ok")):
                    r = self.patch(url, actor, **{field: value})
                    self.assertStatus(r, 403)
                excursion.refresh_from_db()
                self.assertIsNone(excursion.approved)
                self.assertEqual(excursion.approval_comments, "")
        approver = grant(self.owner_user, "manage_approval_excursion", "view_approval_excursion")
        r = self.patch(url, approver, approved=True)
        self.assertStatus(r, 200)
        excursion.refresh_from_db()
        self.assertTrue(excursion.approved)

    def test_excursion_extra_youth_leaders_need_only_the_change_permission(self):
        # FreizeitAdmin's field permissions leave approved_extra_youth_leader_count
        # out: whoever may change the excursion may change it.
        excursion = self.make_excursion(leader=self.owner)
        url = "/api/members/excursions/{}".format(excursion.pk)
        r = self.patch(url, self.owner_user, approved_extra_youth_leader_count=2)
        self.assertStatus(r, 200)
        excursion.refresh_from_db()
        self.assertEqual(excursion.approved_extra_youth_leader_count, 2)
        r = self.patch(url, self.other_user, approved_extra_youth_leader_count=3)
        self.assertStatus(r, 403)
        excursion.refresh_from_db()
        self.assertEqual(excursion.approved_extra_youth_leader_count, 2)

    # --- member per-field permission gates --------------------------------

    def test_member_per_field_permission_gates(self):
        path = "/api/members/{}".format(self.owner.pk)
        # (label, payload, permission, check after the authorized PATCH)
        cases = [
            (
                "group",
                {"group_ids": [self.group.pk]},
                "may_change_member_group",
                lambda: {g.pk for g in self.owner.group.all()} == {self.group.pk},
            ),
            (
                "organizational",
                {"has_key": True},
                "may_change_organizationals",
                lambda: self.owner.has_key is True,
            ),
        ]
        for label, payload, codename, check in cases:
            with isolated_subtest(self, label=label):
                # The owner may change themselves (change_obj), but not this field.
                r = self.patch(path, self.owner_user, **payload)
                self.assertStatus(r, 403)
                allowed = grant(self.owner_user, codename)
                r = self.patch(path, allowed, **payload)
                self.assertStatus(r, 200)
                self.owner.refresh_from_db()
                self.assertTrue(check())

    def test_member_expanded_scalar_update(self):
        r = self.patch(
            "/api/members/{}".format(self.owner.pk),
            self.owner_user,
            dav_badge_no="12345",
            climbing_badge="Toprope",
        )
        self.assertStatus(r, 200)
        self.owner.refresh_from_db()
        self.assertEqual(self.owner.dav_badge_no, "12345")
        self.assertEqual(self.owner.climbing_badge, "Toprope")

    # --- training PATCH: category / activity ------------------------------

    def test_training_update_category_and_activity(self):
        cat_a = TrainingCategory.objects.create(name="Grundkurs", permission_needed=False)
        cat_b = TrainingCategory.objects.create(name="Aufbaukurs", permission_needed=False)
        activity = ActivityCategory.objects.create(
            name="Klettern", ljp_category="Klettern", description="x"
        )
        training = MemberTraining.objects.create(member=self.owner, title="Kurs", category=cat_a)
        r = self.patch(
            "/api/members/trainings/{}".format(training.pk),
            self.owner_user,
            category_id=cat_b.pk,
            activity_ids=[activity.pk],
        )
        self.assertStatus(r, 200)
        training.refresh_from_db()
        self.assertEqual(training.category_id, cat_b.pk)
        self.assertEqual({a.pk for a in training.activity.all()}, {activity.pk})

    # --- selector category CRUD -------------------------------------------

    def test_selector_category_list_requires_permission(self):
        ActivityCategory.objects.create(name="Klettern", ljp_category="Klettern", description="x")
        TrainingCategory.objects.create(name="Grundkurs", permission_needed=False)
        cases = [
            ("/api/members/activity-categories", "view_activitycategory", "Klettern"),
            ("/api/members/training-categories", "view_trainingcategory", "Grundkurs"),
        ]
        for path, codename, name in cases:
            with self.subTest(path):
                r = self.client.get(path, **self.auth(self.owner_user))
                self.assertStatus(r, 403)
                viewer = grant(self.owner_user, codename)
                r = self.client.get(path, **self.auth(viewer))
                self.assertStatus(r, 200)
                self.assertTrue(any(c["name"] == name for c in r.json()))

    def test_activity_category_create_validates_the_choice_field(self):
        creator = grant(self.owner_user, "add_activitycategory")
        cases = [
            ({"name": "Ski", "ljp_category": "Winter", "description": "d"}, 201),
            ({"name": "Bad", "ljp_category": "NotAChoice", "description": "d"}, 422),
        ]
        for payload, status in cases:
            with isolated_subtest(self, name=payload["name"]):
                r = self.client.post(
                    "/api/members/activity-categories",
                    data=payload,
                    content_type="application/json",
                    **self.auth(creator),
                )
                self.assertStatus(r, status)
                self.assertEqual(
                    ActivityCategory.objects.filter(name=payload["name"]).exists(), status == 201
                )

    # --- enums ------------------------------------------------------------

    def test_member_enums_lists_gender_choices(self):
        r = self.client.get("/api/members/enums", **self.auth(self.owner_user))
        self.assertStatus(r, 200)
        body = r.json()
        self.assertIn("gender", body)
        self.assertEqual(
            {opt["value"] for opt in body["gender"]},
            {0, 1, 2},
        )
        # ``gender`` has no model default, so nothing in its list is marked.
        self.assertTrue(all(opt["default"] is False for opt in body["gender"]))

    def test_activity_enums_lists_all_fields(self):
        # Any authenticated user may read this static metadata, like ``/enums``.
        r = self.client.get("/api/members/activities/enums", **self.auth(self.owner_user))
        self.assertStatus(r, 200)
        body = r.json()
        self.assertEqual(
            set(body.keys()),
            {
                "weekday",
                "difficulty",
                "tour_type",
                "tour_approach",
                "ljp_category",
                "category",
                "goal",
                "not_bw_reason",
            },
        )
        self.assertIn({"value": 0, "label": "Montag", "default": False}, body["weekday"])
        self.assertIn(
            {"value": "Klettern", "label": "Klettern", "default": False}, body["ljp_category"]
        )

    def test_activity_enums_flag_the_model_defaults(self):
        r = self.client.get("/api/members/activities/enums", **self.auth(self.owner_user))
        body = r.json()
        # ``tour_approach`` defaults to Muskelkraft (0) on the model; ``weekday``
        # has no default at all, so nothing in its list is marked.
        self.assertEqual([c["value"] for c in body["tour_approach"] if c["default"]], [0])
        self.assertEqual([c["value"] for c in body["weekday"] if c["default"]], [])
        self.assertEqual([c["value"] for c in body["category"] if c["default"]], [2])
        self.assertEqual([c["value"] for c in body["goal"] if c["default"]], [1])

    # --- expanded brief / detail payloads ---------------------------------

    def test_member_brief_exposes_admin_columns(self):
        r = self.client.get("/api/members/", **self.auth(self.owner_user))
        self.assertStatus(r, 200)
        row = next(m for m in r.json() if m["id"] == self.owner.pk)
        for key in ("birth_date", "email", "phone_number", "echoed", "age", "activity_score"):
            self.assertIn(key, row)

    def test_member_detail_exposes_expanded_fields(self):
        r = self.client.get("/api/members/{}".format(self.owner.pk), **self.auth(self.owner_user))
        self.assertStatus(r, 200)
        body = r.json()
        for key in (
            "gender_display",
            "good_conduct_certificate_valid",
            "skills",
            "activities",
            "allergies",
        ):
            self.assertIn(key, body)
