"""End-to-end tests for the group/klettertreff/waiter inline CRUD API.

These exercise the real OAuth2 bearer auth path and the parent-object change
permission gating of ``members/api/inlines_group.py``. Each surface is covered
with an authorized success, an unauthorized 403 and (where writable) a
validation 422.
"""

from functools import partial

from contrib.testing import ApiTestMixin
from contrib.testing import grant_permissions
from contrib.testing import isolated_subtest
from contrib.testing import make_member_user
from django.conf import settings
from django.test import TestCase
from django.utils import timezone
from members.models import DIVERSE
from members.models import Group
from members.models import InvitationToGroup
from members.models import Klettertreff
from members.models import KlettertreffAttendee
from members.models import MemberWaitingList
from members.models import PermissionGroup
from members.models import RegistrationPassword

grant = partial(grant_permissions, app_label="members")


class GroupInlineApiTestCase(ApiTestMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.plain_user, cls.plain = make_member_user("plain")
        editor_user, cls.editor = make_member_user("editor")
        cls.editor_user = grant(
            editor_user,
            "view_group",
            "change_group",
            "view_permissiongroup",
            "add_permissiongroup",
            "change_permissiongroup",
            "delete_permissiongroup",
            "view_klettertreff",
            "change_klettertreff",
            "view_global_memberwaitinglist",
        )
        cls.group = Group.objects.create(name="Alpenfuechse", year_from=2010, year_to=2015)
        cls.klettertreff = Klettertreff.objects.create(
            date=timezone.now().date(), location="Halle", topic="Toprope", group=cls.group
        )
        cls.waiter = MemberWaitingList.objects.create(
            prename="Wanda", lastname="Waiter", gender=DIVERSE, email=settings.TEST_MAIL
        )
        cls.group_url = "/api/members/groups/{}/registration-passwords".format(cls.group.pk)
        cls.acl_url = "/api/members/groups/{}/permission-groups".format(cls.group.pk)
        cls.attendees_url = "/api/members/klettertreff/{}/attendees".format(cls.klettertreff.pk)
        cls.invitations_url = "/api/members/waiters/{}/invitations".format(cls.waiter.pk)

    # --- registration passwords -------------------------------------------

    def test_registration_password_create_authorized_forbidden_and_duplicate(self):
        for user, status in [(self.editor_user, 201), (self.plain_user, 403)]:
            with isolated_subtest(self, user=user.username, status=status):
                r = self.call("post", self.group_url, user=user, data={"password": "spring2026"})
                self.assertStatus(r, status)
                self.assertEqual(
                    RegistrationPassword.objects.filter(
                        group=self.group, password="spring2026"
                    ).exists(),
                    status == 201,
                )

        RegistrationPassword.objects.create(group=self.group, password="dup")
        r = self.call("post", self.group_url, user=self.editor_user, data={"password": "dup"})
        self.assertStatus(r, 422)

    def test_list_registration_passwords_authorized(self):
        RegistrationPassword.objects.create(group=self.group, password="one")
        r = self.assertStatus(self.call("get", self.group_url, user=self.editor_user), 200)
        self.assertEqual([p["password"] for p in r.json()], ["one"])

    def test_delete_registration_password_authorized(self):
        password = RegistrationPassword.objects.create(group=self.group, password="gone")
        url = "/api/members/registration-passwords/{}".format(password.pk)
        self.assertStatus(self.call("delete", url, user=self.editor_user), 204)
        self.assertFalse(RegistrationPassword.objects.filter(pk=password.pk).exists())

    def test_update_registration_password(self):
        password = RegistrationPassword.objects.create(group=self.group, password="alt")
        other_group = Group.objects.create(name="Gemsen", year_from=2012, year_to=2016)
        url = "/api/members/registration-passwords/{}".format(password.pk)
        r = self.call(
            "patch",
            url,
            user=self.editor_user,
            data={"password": "neu2026", "group_id": other_group.pk},
        )
        self.assertStatus(r, 200)
        password.refresh_from_db()
        self.assertEqual(password.password, "neu2026")
        self.assertEqual(password.group, other_group)

    def test_update_registration_password_forbidden(self):
        password = RegistrationPassword.objects.create(group=self.group, password="alt")
        url = "/api/members/registration-passwords/{}".format(password.pk)
        r = self.call("patch", url, user=self.plain_user, data={"password": "fremd"})
        self.assertStatus(r, 403)
        password.refresh_from_db()
        self.assertEqual(password.password, "alt")

    # --- group permission ACL (SENSITIVE) ---------------------------------

    def test_create_permission_group_authorized_forbidden_and_duplicate(self):
        r = self.call(
            "post", self.acl_url, user=self.plain_user, data={"view_member_ids": [self.plain.pk]}
        )
        self.assertStatus(r, 403)
        self.assertFalse(PermissionGroup.objects.filter(group=self.group).exists())

        r = self.call(
            "post",
            self.acl_url,
            user=self.editor_user,
            data={"view_member_ids": [self.plain.pk]},
        )
        self.assertStatus(r, 201)
        permission_group = PermissionGroup.objects.get(group=self.group)
        self.assertEqual(
            list(permission_group.view_members.values_list("id", flat=True)), [self.plain.pk]
        )

        r = self.call("post", self.acl_url, user=self.editor_user, data={})
        self.assertStatus(r, 422)

    def test_update_permission_group_authorized(self):
        permission_group = PermissionGroup.objects.create(group=self.group)
        url = "/api/members/permission-groups/{}".format(permission_group.pk)
        r = self.call(
            "patch", url, user=self.editor_user, data={"change_member_ids": [self.editor.pk]}
        )
        self.assertStatus(r, 200)
        self.assertEqual(
            list(permission_group.change_members.values_list("id", flat=True)), [self.editor.pk]
        )

    def test_list_permission_groups_forbidden_for_viewer(self):
        # SENSITIVE: even holders of the weaker view_group must not read the ACL.
        viewer_user, _viewer = make_member_user("viewer")
        viewer_user = grant(viewer_user, "view_group")
        PermissionGroup.objects.create(group=self.group)
        self.assertStatus(self.call("get", self.acl_url, user=viewer_user), 403)

    def test_permission_group_needs_model_permissions(self):
        # Changing the group is not enough: like the admin inline, the ACL also
        # needs the PermissionGroup model permission for the operation.
        group_editor, _group_editor = make_member_user("groupeditor")
        group_editor = grant(group_editor, "view_group", "change_group")
        self.assertStatus(self.call("get", self.acl_url, user=group_editor), 403)

        r = self.call(
            "post", self.acl_url, user=group_editor, data={"change_member_ids": [self.plain.pk]}
        )
        self.assertStatus(r, 403)
        self.assertFalse(PermissionGroup.objects.filter(group=self.group).exists())

        permission_group = PermissionGroup.objects.create(group=self.group)
        pg_url = "/api/members/permission-groups/{}".format(permission_group.pk)
        r = self.call(
            "patch", pg_url, user=group_editor, data={"change_member_ids": [self.plain.pk]}
        )
        self.assertStatus(r, 403)
        self.assertEqual(list(permission_group.change_members.all()), [])

        self.assertStatus(self.call("delete", pg_url, user=group_editor), 403)
        self.assertTrue(PermissionGroup.objects.filter(pk=permission_group.pk).exists())

    def test_list_and_delete_permission_group(self):
        permission_group = PermissionGroup.objects.create(group=self.group)
        pg_url = "/api/members/permission-groups/{}".format(permission_group.pk)
        listed = self.assertStatus(self.call("get", self.acl_url, user=self.editor_user), 200)
        self.assertIn(permission_group.pk, {row["id"] for row in listed.json()})

        self.assertStatus(self.call("delete", pg_url, user=self.editor_user), 204)
        self.assertFalse(PermissionGroup.objects.filter(pk=permission_group.pk).exists())

    def test_delete_permission_group_forbidden(self):
        # These rows grant object permissions, so the gate matters here.
        permission_group = PermissionGroup.objects.create(group=self.group)
        pg_url = "/api/members/permission-groups/{}".format(permission_group.pk)
        self.assertStatus(self.call("delete", pg_url, user=self.plain_user), 403)
        self.assertTrue(PermissionGroup.objects.filter(pk=permission_group.pk).exists())

    # --- klettertreff attendees -------------------------------------------

    def test_klettertreff_attendee_add_authorized_and_forbidden(self):
        for user, status in [(self.plain_user, 403), (self.editor_user, 201)]:
            with isolated_subtest(self, user=user.username, status=status):
                r = self.call(
                    "post", self.attendees_url, user=user, data={"member_id": self.plain.pk}
                )
                self.assertStatus(r, status)
                self.assertEqual(
                    KlettertreffAttendee.objects.filter(
                        klettertreff=self.klettertreff, member=self.plain
                    ).exists(),
                    status == 201,
                )

    def test_list_klettertreff_attendees_authorized(self):
        KlettertreffAttendee.objects.create(klettertreff=self.klettertreff, member=self.plain)
        r = self.assertStatus(self.call("get", self.attendees_url, user=self.editor_user), 200)
        self.assertEqual([a["member"]["id"] for a in r.json()], [self.plain.pk])

    def test_remove_klettertreff_attendee_authorized(self):
        attendee = KlettertreffAttendee.objects.create(
            klettertreff=self.klettertreff, member=self.plain
        )
        url = "/api/members/attendees/{}".format(attendee.pk)
        self.assertStatus(self.call("delete", url, user=self.editor_user), 204)
        self.assertFalse(KlettertreffAttendee.objects.filter(pk=attendee.pk).exists())

    # --- waiter invitations (read-only) -----------------------------------

    def test_list_waiter_invitations_authorized_and_forbidden(self):
        invitation = InvitationToGroup.objects.create(waiter=self.waiter, group=self.group)

        self.assertStatus(self.call("get", self.invitations_url, user=self.plain_user), 403)

        r = self.assertStatus(self.call("get", self.invitations_url, user=self.editor_user), 200)
        body = r.json()
        self.assertEqual([i["id"] for i in body], [invitation.pk])
        self.assertEqual(body[0]["group"]["id"], self.group.pk)
        self.assertEqual(body[0]["status_code"], "undecided")
        self.assertIsNone(body[0]["confirmed_at"])
