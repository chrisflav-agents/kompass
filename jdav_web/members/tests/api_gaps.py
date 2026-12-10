"""End-to-end tests for the parity-gap members REST API endpoints.

These cover the endpoints added to close admin/API parity gaps:

* the ``confirmed`` flag on the member listing,
* the training PATCH endpoint,
* the waiting-list group-invite action,
* the Klettertreff list/detail endpoints,
* the member note-list list/detail endpoints, and
* the group detail/edit endpoints.

They exercise the real OAuth2 bearer authentication path and the same
object/global permission gates the Django admin enforces, reusing the helpers
from :mod:`members.tests.api`.
"""

from contrib.testing import ApiTestMixin
from contrib.testing import isolated_subtest
from contrib.testing import make_member_user
from django.conf import settings
from django.core import mail
from django.test import TestCase
from django.utils import timezone
from mailer.models import EmailAddress
from members.models import DIVERSE
from members.models import Group
from members.models import InvitationToGroup
from members.models import Klettertreff
from members.models import KlettertreffAttendee
from members.models import Member
from members.models import MemberNoteList
from members.models import MemberTraining
from members.models import MemberWaitingList
from members.models import TrainingCategory

from .api import grant


class ApiGapsTestCase(ApiTestMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.owner_user, cls.owner = make_member_user("gapowner")
        cls.other_user, cls.other = make_member_user("gapother")
        cls.admin_user, cls.admin = make_member_user("gapadmin")
        cls.group = Group.objects.create(name="Gipfelstuermer", year_from=2010, year_to=2015)

    # --- confirmed flag on the member listing -----------------------------

    def test_member_list_exposes_confirmed_flag(self):
        admin = grant(self.admin_user, "list_global_member", "view_global_member")
        r = self.client.get("/api/members/", **self.auth(admin))
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(r.json())
        for entry in r.json():
            self.assertIn("confirmed", entry)
            self.assertTrue(entry["confirmed"])

    # --- training update --------------------------------------------------

    def _make_training(self, member):
        category = TrainingCategory.objects.create(name="Grundkurs", permission_needed=False)
        return MemberTraining.objects.create(member=member, title="Kletterkurs", category=category)

    def test_update_training_self_allowed(self):
        training = self._make_training(self.owner)
        r = self.client.patch(
            f"/api/members/trainings/{training.pk}",
            data={"title": "Aufbaukurs", "comments": "gut", "member_id": self.owner.pk},
            content_type="application/json",
            **self.auth(self.owner_user),
        )
        self.assertEqual(r.status_code, 200, r.content)
        training.refresh_from_db()
        self.assertEqual(training.title, "Aufbaukurs")
        self.assertEqual(training.comments, "gut")
        self.assertEqual(training.member, self.owner)

    def _training_officer(self):
        # The global training permissions of the stock training group
        # (migrations 0010/0043/0045), which never held manage_success_trainings.
        return grant(
            self.admin_user,
            "add_global_membertraining",
            "change_global_membertraining",
            "list_global_membertraining",
            "view_global_membertraining",
        )

    def test_update_training_success_status_permissions(self):
        # Admin parity: TrainingOnMemberInline makes participated/passed read-only
        # without members.manage_success_trainings. Without a global training
        # permission, only the owner can reach the training at all (change_obj
        # is is_oneself), so the owner is the one user for whom
        # manage_success_trainings alone decides the outcome; it does not reach
        # another member's training, but the standalone training admin's
        # change_global_membertraining has no field restriction at all.
        cases = [
            ("owner, no permission", lambda: self.owner_user, 403),
            (
                "owner, manage_success_trainings",
                lambda: grant(self.owner_user, "manage_success_trainings"),
                200,
            ),
            (
                "other, manage_success_trainings",
                lambda: grant(self.admin_user, "manage_success_trainings"),
                403,
            ),
            ("other, change_global_membertraining", self._training_officer, 200),
        ]
        for label, make_actor, status in cases:
            with isolated_subtest(self, label=label):
                training = self._make_training(self.owner)
                r = self.call(
                    "patch",
                    f"/api/members/trainings/{training.pk}",
                    user=make_actor(),
                    data={"title": "Aufbaukurs", "participated": True, "passed": True},
                )
                self.assertStatus(r, status)
                training.refresh_from_db()
                # A forbidden field refuses the whole request, not just itself.
                self.assertEqual(training.title, "Aufbaukurs" if status == 200 else "Kletterkurs")
                self.assertEqual(bool(training.participated), status == 200)
                self.assertEqual(bool(training.passed), status == 200)

    def test_create_training_success_status_with_add_global_membertraining(self):
        category = TrainingCategory.objects.create(name="Grundkurs", permission_needed=False)
        payload = {
            "title": "Kletterschein",
            "member_id": self.owner.pk,
            "category_id": category.pk,
            "participated": True,
            "passed": True,
        }
        r = self.client.post(
            "/api/members/trainings",
            data=payload,
            content_type="application/json",
            **self.auth(self._training_officer()),
        )
        self.assertEqual(r.status_code, 201, r.content)
        training = MemberTraining.objects.get(title="Kletterschein")
        self.assertTrue(training.participated)
        self.assertTrue(training.passed)

    def test_create_training_needs_add_global_membertraining(self):
        # manage_success_trainings covers the success status, not creating.
        category = TrainingCategory.objects.create(name="Grundkurs", permission_needed=False)
        manager = grant(self.owner_user, "manage_success_trainings")
        r = self.client.post(
            "/api/members/trainings",
            data={
                "title": "Kletterschein",
                "member_id": self.owner.pk,
                "category_id": category.pk,
                "passed": True,
            },
            content_type="application/json",
            **self.auth(manager),
        )
        self.assertEqual(r.status_code, 403, r.content)
        self.assertFalse(MemberTraining.objects.filter(title="Kletterschein").exists())

    def test_update_training_reassign_and_other_user_forbidden(self):
        # The owner may change their own training, but not hand it to someone
        # they may not change trainings of — confirmed or not — nor may an
        # unrelated member touch it at all. With change_global_membertraining,
        # reassigning works, but only to a member that exists.
        unconfirmed = Member.all_objects.create(
            prename="Neu",
            lastname="Ling",
            birth_date=timezone.now().date(),
            email=settings.TEST_MAIL,
            gender=DIVERSE,
            confirmed=False,
        )
        admin = grant(self.admin_user, "change_global_membertraining")
        # (label, actor, payload, expected status)
        cases = [
            ("to other, no permission", self.owner_user, {"member_id": self.other.pk}, 403),
            ("to unconfirmed, no permission", self.owner_user, {"member_id": unconfirmed.pk}, 403),
            ("by an unrelated member", self.other_user, {"title": "Hijack"}, 403),
            ("to other, with permission", admin, {"member_id": self.other.pk}, 200),
            ("to unknown member", admin, {"member_id": 999999}, 422),
        ]
        for label, actor, payload, status in cases:
            with isolated_subtest(self, label=label):
                training = self._make_training(self.owner)
                r = self.call(
                    "patch", f"/api/members/trainings/{training.pk}", user=actor, data=payload
                )
                self.assertStatus(r, status)
                training.refresh_from_db()
                self.assertEqual(training.member, self.other if status == 200 else self.owner)
                self.assertEqual(training.title, "Kletterkurs")

    def test_training_names_its_member(self):
        """``view_global_membertraining`` shows the training, not the member's
        record: the admin's training list named the member and nothing more."""
        self.other.phone_number = "+49 123"
        self.other.save()
        training = self._make_training(self.other)
        viewer_user = grant(self.admin_user, "view_global_membertraining")
        self.assertFalse(viewer_user.has_perm("members.view_obj_member", self.other))
        r = self.client.get(f"/api/members/trainings/{training.pk}", **self.auth(viewer_user))
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["member"], {"id": self.other.pk, "name": self.other.name})

    # --- waiting-list group invite ----------------------------------------

    def _make_waiter(self, prename="Applicant"):
        return MemberWaitingList.objects.create(
            prename=prename,
            lastname="Wait",
            birth_date=timezone.now().date(),
            email=settings.TEST_MAIL,
            gender=DIVERSE,
        )

    def test_invite_waiter(self):
        manager = grant(self.admin_user, "change_global_memberwaitinglist")

        def with_contact_email():
            self.group.contact_email = EmailAddress.objects.create(name="gipfel")
            self.group.save()

        # (label, actor, group setup, confirm flag, expected status)
        cases = [
            ("no permission", self.owner_user, None, False, 403),
            ("no contact email, not acknowledged", manager, None, False, 422),
            # Acknowledging invites without CC (#264).
            ("no contact email, acknowledged", manager, None, True, 200),
            # The acknowledge flag does not bypass the permission check.
            ("acknowledge flag needs permission", self.owner_user, None, True, 403),
            ("with contact email", manager, with_contact_email, False, 200),
            # With a contact email the flag changes nothing: the group is CC'd.
            ("with contact email, acknowledged anyway", manager, with_contact_email, True, 200),
        ]
        for label, actor, setup_group, confirm, status in cases:
            with isolated_subtest(self, label=label):
                self.group.refresh_from_db()
                if setup_group:
                    setup_group()
                waiter = self._make_waiter()
                mail.outbox = []
                payload = {"group_id": self.group.pk}
                if confirm:
                    payload["confirm_without_contact_email"] = True
                r = self.call(
                    "post", f"/api/members/waiters/{waiter.pk}/invite", user=actor, data=payload
                )
                self.assertStatus(r, status)
                invited = InvitationToGroup.objects.filter(waiter=waiter, group=self.group).exists()
                self.assertEqual(invited, status == 200)
                if label == "no contact email, not acknowledged":
                    # The refusal names the acknowledge flag, so the SPA can ask for it.
                    self.assertIn(
                        self.group.name, r.json()["errors"]["confirm_without_contact_email"][0]
                    )
                elif label == "no contact email, acknowledged":
                    self.assertEqual(len(mail.outbox), 1)
                    self.assertEqual(mail.outbox[0].cc, [])
                    self.assertNotIn("None", mail.outbox[0].body)
                elif status == 200:
                    self.assertEqual(mail.outbox[-1].cc, [self.group.contact_email.email])

    # --- klettertreff, member note lists: list + detail -------------------

    def _make_klettertreff(self):
        kt = Klettertreff.objects.create(location="Kletterhalle", topic="Toprope", group=self.group)
        kt.jugendleiter.add(self.owner)
        KlettertreffAttendee.objects.create(member=self.other, klettertreff=kt)
        return kt

    def _make_note_list(self):
        note_list = MemberNoteList.objects.create(title="Ausfahrt", date=timezone.now().date())
        note_list.add_members(Member.objects.filter(pk=self.owner.pk))
        return note_list

    def _klettertreff_body_check(self, body, kt):
        self.assertEqual(body["location"], "Kletterhalle")
        self.assertEqual(body["group"]["id"], self.group.pk)
        # Leaders and attendees are named by id and name only: none of their
        # personal data (email, phone, birth date, comments, groups) is sent.
        self.assertEqual(body["jugendleiter"], [{"id": self.owner.pk, "name": self.owner.name}])
        attendee = KlettertreffAttendee.objects.get(klettertreff=kt)
        self.assertEqual(
            body["attendees"],
            [
                {
                    "id": attendee.pk,
                    "klettertreff_id": kt.pk,
                    "member": {"id": self.other.pk, "name": self.other.name},
                }
            ],
        )

    def _note_list_body_check(self, body, note_list):
        self.assertEqual(body["title"], "Ausfahrt")
        self.assertEqual({m["id"] for m in body["members"]}, {self.owner.pk})

    def test_list_and_detail_require_their_own_permission(self):
        # Each of these routes was added with its own view permission, which
        # a member with no special grant (self.owner_user) must not have.
        cases = [
            (
                "/api/members/klettertreff",
                self._make_klettertreff,
                "view_klettertreff",
                self._klettertreff_body_check,
            ),
            (
                "/api/members/note-lists",
                self._make_note_list,
                "view_membernotelist",
                self._note_list_body_check,
            ),
        ]
        for list_path, make, perm, body_check in cases:
            with isolated_subtest(self, list_path=list_path):
                obj = make()
                detail_path = f"{list_path}/{obj.pk}"
                self.assertStatus(self.call("get", list_path, user=self.owner_user), 403)
                self.assertStatus(self.call("get", detail_path, user=self.owner_user), 403)

                viewer = grant(self.admin_user, perm)
                listed = self.call("get", list_path, user=viewer)
                self.assertStatus(listed, 200)
                self.assertEqual({row["id"] for row in listed.json()}, {obj.pk})
                fetched = self.assertStatus(self.call("get", detail_path, user=viewer), 200)
                body_check(fetched.json(), obj)

    # --- group detail + edit ----------------------------------------------

    def test_group_detail_and_update_require_their_own_permission(self):
        path = f"/api/members/groups/{self.group.pk}"

        self.assertStatus(self.call("get", path, user=self.owner_user), 403)
        viewer = grant(self.admin_user, "view_group")
        r = self.assertStatus(self.call("get", path, user=viewer), 200)
        self.assertEqual(r.json()["name"], "Gipfelstuermer")

        forbidden = self.call("patch", path, user=self.owner_user, data={"description": "hijacked"})
        self.assertStatus(forbidden, 403)
        self.group.refresh_from_db()
        self.assertNotEqual(self.group.description, "hijacked")

        # Without the Django admin the API is the only way to set the flag
        # that gates the registration link on the public group page.
        editor = grant(self.admin_user, "view_group", "change_group")
        payload = {
            "description": "Bergsteiger",
            "year_from": 2000,
            "show_website_registration": True,
        }
        updated = self.call("patch", path, user=editor, data=payload)
        self.assertStatus(updated, 200)
        self.group.refresh_from_db()
        self.assertEqual(self.group.description, "Bergsteiger")
        self.assertEqual(self.group.year_from, 2000)
        self.assertTrue(self.group.show_website_registration)

        fetched = self.assertStatus(self.call("get", path, user=editor), 200)
        self.assertTrue(fetched.json()["show_website_registration"])
