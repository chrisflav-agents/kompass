"""End-to-end tests for the member-inline REST endpoints.

Exercises the real OAuth2 bearer auth path and the object-level permission
model for the ``EmergencyContact`` / ``MemberDocument`` / ``PermissionMember``
inlines nested under a member (authorized 200/201, unauthorized 403, and a
validation 422).
"""

import uuid

from contrib.testing import ApiTestMixin
from contrib.testing import html_upload
from contrib.testing import image_bytes
from contrib.testing import isolated_subtest
from contrib.testing import make_member_user
from contrib.testing import PDF_BYTES
from contrib.testing import pdf_upload
from contrib.testing import png_upload
from contrib.testing import svg_upload
from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from members.models import DIVERSE
from members.models import EmergencyContact
from members.models import Member
from members.models import MemberDocument
from members.models import MemberTraining
from members.models import PermissionMember
from members.models import TrainingCategory

from .api import grant


class MemberInlineApiTestCase(ApiTestMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        # A member may view/change themselves (is_oneself), so the owner is
        # authorized on their own nested rows but not on another member's.
        cls.owner_user, cls.owner = make_member_user("owner")
        cls.other_user, cls.other = make_member_user("other")

    def upload(self, url, user, f):
        # A multipart upload, unlike call(): the body must not be forced to JSON.
        return self.client.post(url, data={"f": f}, **self.auth(user))

    # --- emergency contacts ----------------------------------------------

    def test_create_and_list_emergency_contact_self(self):
        url = "/api/members/{}/emergency-contacts".format(self.owner.pk)
        r = self.call(
            "post",
            url,
            user=self.owner_user,
            data={"prename": "Mom", "lastname": "Owner", "phone_number": "+49 1"},
        )
        self.assertEqual(r.status_code, 201, r.content)
        self.assertTrue(EmergencyContact.objects.filter(member=self.owner, prename="Mom").exists())

        r = self.call("get", url, user=self.owner_user)
        self.assertEqual(r.status_code, 200)
        self.assertEqual({c["prename"] for c in r.json()}, {"Mom"})

    def test_create_emergency_contact_other_forbidden(self):
        r = self.call(
            "post",
            "/api/members/{}/emergency-contacts".format(self.other.pk),
            user=self.owner_user,
            data={"prename": "Dad", "lastname": "Other", "phone_number": "+49 2"},
        )
        self.assertEqual(r.status_code, 403)
        self.assertFalse(EmergencyContact.objects.filter(member=self.other).exists())

    def test_create_emergency_contact_validation(self):
        # ``prename`` max_length is 20 → full_clean raises → 422.
        r = self.call(
            "post",
            "/api/members/{}/emergency-contacts".format(self.owner.pk),
            user=self.owner_user,
            data={"prename": "x" * 21, "lastname": "Owner", "phone_number": "+49 1"},
        )
        self.assertEqual(r.status_code, 422, r.content)
        self.assertFalse(EmergencyContact.objects.filter(member=self.owner).exists())

    def test_update_and_delete_emergency_contact(self):
        contact = EmergencyContact.objects.create(
            member=self.owner, prename="Mom", lastname="Owner", phone_number="+49 1"
        )
        url = "/api/members/emergency-contacts/{}".format(contact.pk)
        r = self.call("patch", url, user=self.owner_user, data={"phone_number": "+49 999"})
        self.assertEqual(r.status_code, 200, r.content)
        contact.refresh_from_db()
        self.assertEqual(contact.phone_number, "+49 999")

        # Another member cannot touch it.
        r = self.call("patch", url, user=self.other_user, data={"phone_number": "+49 000"})
        self.assertEqual(r.status_code, 403)

        self.assertEqual(self.call("delete", url, user=self.owner_user).status_code, 204)
        self.assertFalse(EmergencyContact.objects.filter(pk=contact.pk).exists())

    # --- member documents ------------------------------------------------

    def test_create_member_document_self(self):
        r = self.upload(
            "/api/members/{}/documents".format(self.owner.pk),
            self.owner_user,
            pdf_upload("form.pdf"),
        )
        self.assertEqual(r.status_code, 201, r.content)
        self.assertTrue(MemberDocument.objects.filter(member=self.owner).exists())

    def test_create_member_document_other_forbidden(self):
        r = self.upload(
            "/api/members/{}/documents".format(self.other.pk),
            self.owner_user,
            pdf_upload("form.pdf"),
        )
        self.assertEqual(r.status_code, 403)
        self.assertFalse(MemberDocument.objects.filter(member=self.other).exists())

    def test_create_member_document_wrong_type(self):
        upload = SimpleUploadedFile("evil.exe", b"MZ", content_type="application/octet-stream")
        r = self.upload("/api/members/{}/documents".format(self.owner.pk), self.owner_user, upload)
        self.assertEqual(r.status_code, 422, r.content)

    # --- permission (ACL) rows -------------------------------------------

    # The owner may change their own record, so the ACL additionally needs the
    # global ``PermissionMember`` model permissions the admin inline required.
    ACL_PERMS = (
        "view_permissionmember",
        "add_permissionmember",
        "change_permissionmember",
        "delete_permissionmember",
    )

    def acl_admin(self):
        return grant(self.owner_user, *self.ACL_PERMS)

    def test_create_and_list_permission_member_self(self):
        user = self.acl_admin()
        url = "/api/members/{}/permission-members".format(self.owner.pk)
        r = self.call("post", url, user=user, data={"view_member_ids": [self.other.pk]})
        self.assertEqual(r.status_code, 201, r.content)
        permission = PermissionMember.objects.get(member=self.owner)
        self.assertEqual(set(permission.view_members.values_list("pk", flat=True)), {self.other.pk})

        r = self.call("get", url, user=user)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()[0]["view_member_ids"], [self.other.pk])

    def test_list_permission_member_with_change_only(self):
        # Like the admin, ``change`` admits viewing without ``view``.
        PermissionMember.objects.create(member=self.owner)
        user = grant(self.owner_user, "change_permissionmember")
        r = self.call("get", "/api/members/{}/permission-members".format(self.owner.pk), user=user)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(r.json()), 1)

    def assert_acl_route_forbidden(self, user, target):
        """GET/POST on the member's ACL, then PATCH/DELETE an existing row: all 403,
        nothing written -- shared by both "needs model permissions" tests below.
        """
        list_url = "/api/members/{}/permission-members".format(target.pk)
        self.assertEqual(self.call("get", list_url, user=user).status_code, 403)

        r = self.call("post", list_url, user=user, data={"change_member_ids": [self.other.pk]})
        self.assertEqual(r.status_code, 403)
        self.assertFalse(PermissionMember.objects.filter(member=target).exists())

        permission = PermissionMember.objects.create(member=target)
        detail_url = "/api/members/permission-members/{}".format(permission.pk)
        r = self.call("patch", detail_url, user=user, data={"change_member_ids": [self.other.pk]})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(list(permission.change_members.all()), [])

        self.assertEqual(self.call("delete", detail_url, user=user).status_code, 403)
        self.assertTrue(PermissionMember.objects.filter(pk=permission.pk).exists())

    def test_own_acl_needs_model_permissions(self):
        # Changing oneself must not extend to granting oneself rights.
        self.assert_acl_route_forbidden(self.owner_user, self.owner)

    def test_changeable_members_acl_needs_model_permissions(self):
        # A youth leader granted change rights over a member may edit that
        # member, but not that member's ACL.
        leader_acl = PermissionMember.objects.create(member=self.owner)
        leader_acl.change_members.add(self.other)
        self.assertTrue(self.owner_user.has_perm("members.change_obj_member", self.other))
        self.assert_acl_route_forbidden(self.owner_user, self.other)

    def test_permission_member_other_forbidden(self):
        # The model permissions do not lift the parent ``change`` gate: another
        # member's ACL stays out of reach.
        user = self.acl_admin()
        r = self.call("get", "/api/members/{}/permission-members".format(self.other.pk), user=user)
        self.assertEqual(r.status_code, 403)

        r = self.call(
            "post",
            "/api/members/{}/permission-members".format(self.other.pk),
            user=user,
            data={"change_member_ids": [self.owner.pk]},
        )
        self.assertEqual(r.status_code, 403)
        self.assertFalse(PermissionMember.objects.filter(member=self.other).exists())

    def test_create_permission_member_duplicate_rejected(self):
        PermissionMember.objects.create(member=self.owner)
        r = self.call(
            "post",
            "/api/members/{}/permission-members".format(self.owner.pk),
            user=self.acl_admin(),
            data={},
        )
        self.assertEqual(r.status_code, 422, r.content)

    def test_update_and_delete_permission_member(self):
        permission = PermissionMember.objects.create(member=self.owner)
        user = self.acl_admin()
        url = "/api/members/permission-members/{}".format(permission.pk)
        r = self.call("patch", url, user=user, data={"view_member_ids": [self.other.pk]})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(list(permission.view_members.all()), [self.other])

        self.assertEqual(self.call("delete", url, user=user).status_code, 204)
        self.assertFalse(PermissionMember.objects.filter(pk=permission.pk).exists())

    def test_edit_another_members_acl_forbidden(self):
        # These rows grant object permissions, so the escalation guard matters
        # more here than anywhere else in the inline surface.
        permission = PermissionMember.objects.create(member=self.other)
        user = self.acl_admin()
        url = "/api/members/permission-members/{}".format(permission.pk)
        r = self.call("patch", url, user=user, data={"view_member_ids": [self.owner.pk]})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(list(permission.view_members.all()), [])

        self.assertEqual(self.call("delete", url, user=user).status_code, 403)
        self.assertTrue(PermissionMember.objects.filter(pk=permission.pk).exists())

    # --- file inlines: upload, replace and clear --------------------------
    #
    # Each of these three fields has its own content-type and size limit copied
    # from the model, so each is checked to accept what it declares and refuse
    # what it does not — the limits are easy to drift apart from the model.

    def _training(self, member=None):
        category = TrainingCategory.objects.create(
            name="Kat {}".format(uuid.uuid4().hex[:6]), permission_needed=False
        )
        return MemberTraining.objects.create(
            member=member or self.owner, title="Kletterkurs", category=category
        )

    def test_upload_and_clear_training_certificate(self):
        training = self._training()
        url = "/api/members/trainings/{}/certificate".format(training.pk)
        r = self.upload(url, self.owner_user, pdf_upload("urkunde.pdf"))
        self.assertEqual(r.status_code, 200, r.content)
        training.refresh_from_db()
        self.assertTrue(training.certificate)

        r = self.call("delete", url, user=self.owner_user)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertIsNone(r.json()["certificate"])
        training.refresh_from_db()
        self.assertFalse(training.certificate)

    def test_upload_training_certificate_for_another_member_forbidden(self):
        training = self._training(member=self.other)
        url = "/api/members/trainings/{}/certificate".format(training.pk)
        r = self.upload(url, self.owner_user, pdf_upload("urkunde.pdf"))
        self.assertEqual(r.status_code, 403)

    def test_upload_and_clear_registration_form(self):
        url = "/api/members/{}/registration-form".format(self.owner.pk)
        r = self.upload(url, self.owner_user, pdf_upload("anmeldung.pdf"))
        self.assertEqual(r.status_code, 200, r.content)
        self.owner.refresh_from_db()
        self.assertTrue(self.owner.registration_form)

        r = self.call("delete", url, user=self.owner_user)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertIsNone(r.json()["registration_form"])
        self.owner.refresh_from_db()
        self.assertFalse(self.owner.registration_form)

    def test_rejects_wrong_content_type(self):
        # Each field only accepts the one content type its model field implies.
        training = self._training()
        rows = [
            (
                "training_certificate",
                "/api/members/trainings/{}/certificate".format(training.pk),
                lambda: (training.refresh_from_db(), self.assertFalse(training.certificate)),
            ),
            (
                "registration_form",
                "/api/members/{}/registration-form".format(self.owner.pk),
                lambda: (
                    self.owner.refresh_from_db(),
                    self.assertFalse(self.owner.registration_form),
                ),
            ),
        ]
        bad = SimpleUploadedFile("evil.txt", b"text", content_type="text/plain")
        for name, url, check in rows:
            with isolated_subtest(self, name=name):
                r = self.upload(url, self.owner_user, bad)
                self.assertEqual(r.status_code, 422, r.content)
                check()

    def test_upload_and_clear_member_image(self):
        url = "/api/members/{}/image".format(self.owner.pk)
        r = self.upload(url, self.owner_user, png_upload("portrait.png"))
        self.assertEqual(r.status_code, 200, r.content)
        self.owner.refresh_from_db()
        self.assertTrue(self.owner.image)

        r = self.call("delete", url, user=self.owner_user)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertIsNone(r.json()["image"])
        self.owner.refresh_from_db()
        self.assertFalse(self.owner.image)

    def test_own_photo_cannot_be_an_html_or_svg_page(self):
        # Photos are served to anyone (`media_access`): a page uploaded as one
        # would run script on this origin with every visitor's session.
        url = "/api/members/{}/image".format(self.owner.pk)
        for name, bad in [("html", html_upload("x.html")), ("svg", svg_upload("x.svg"))]:
            with isolated_subtest(self, name=name):
                r = self.upload(url, self.owner_user, bad)
                self.assertEqual(r.status_code, 422, r.content)
        self.owner.refresh_from_db()
        self.assertFalse(self.owner.image)

    def test_own_photo_is_stored_under_a_random_name_of_its_type(self):
        # A real image named like a page is accepted, but never stored as one.
        r = self.upload(
            "/api/members/{}/image".format(self.owner.pk),
            self.owner_user,
            png_upload("x.html", "text/html"),
        )
        self.assertEqual(r.status_code, 200, r.content)
        self.assertRegex(r.json()["image"], r"^/media/people/[0-9a-f]{32}\.png$")

    def test_upload_member_image_rejects_a_pdf(self):
        # A portrait is an image; the registration form is the field that takes
        # a PDF. Mixing the two up is the mistake worth catching here.
        r = self.upload(
            "/api/members/{}/image".format(self.owner.pk),
            self.owner_user,
            pdf_upload("portrait.pdf"),
        )
        self.assertEqual(r.status_code, 422, r.content)
        self.owner.refresh_from_db()
        self.assertFalse(self.owner.image)

    # --- documents --------------------------------------------------------

    def test_list_and_delete_member_document(self):
        document = MemberDocument.objects.create(member=self.owner, f=pdf_upload("attest.pdf"))
        listed = self.call(
            "get", "/api/members/{}/documents".format(self.owner.pk), user=self.owner_user
        )
        self.assertEqual(listed.status_code, 200, listed.content)
        self.assertIn(document.pk, {row["id"] for row in listed.json()})

        url = "/api/members/member-documents/{}".format(document.pk)
        self.assertEqual(self.call("delete", url, user=self.owner_user).status_code, 204)
        self.assertFalse(MemberDocument.objects.filter(pk=document.pk).exists())

    def test_delete_another_members_document_forbidden(self):
        document = MemberDocument.objects.create(member=self.other, f=pdf_upload("attest.pdf"))
        url = "/api/members/member-documents/{}".format(document.pk)
        r = self.call("delete", url, user=self.owner_user)
        self.assertEqual(r.status_code, 403)
        self.assertTrue(MemberDocument.objects.filter(pk=document.pk).exists())

    def test_list_a_registration_s_emergency_contacts(self):
        # A registration is excluded from `Member.objects`, so its contacts are
        # reached through the unconfirmed proxy rather than the member route.
        registration = Member.all_objects.create(
            prename="Neu",
            lastname="Angemeldet",
            gender=DIVERSE,
            email=settings.TEST_MAIL,
            confirmed=False,
        )
        EmergencyContact.objects.create(
            member=registration, prename="Mama", lastname="Angemeldet", phone_number="+49 1"
        )
        manager = grant(self.owner_user, "may_manage_all_registrations")
        r = self.call(
            "get",
            "/api/members/registrations/{}/emergency-contacts".format(registration.pk),
            user=manager,
        )
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual({row["prename"] for row in r.json()}, {"Mama"})

    def test_uploads_reject_oversized_files(self):
        # Each of these three fields copies its size limit from the model field;
        # a 1-byte-over upload is what would drift silently if they diverged.
        training = self._training()
        rows = [
            (
                "registration_form",
                "/api/members/{}/registration-form".format(self.owner.pk),
                SimpleUploadedFile(
                    "anmeldung.pdf",
                    PDF_BYTES + b"x" * (5 * 1024 * 1024),
                    content_type="application/pdf",
                ),
                lambda: None,
            ),
            (
                "member_document",
                "/api/members/{}/documents".format(self.owner.pk),
                SimpleUploadedFile(
                    "attest.pdf",
                    PDF_BYTES + b"x" * (10 * 1024 * 1024),
                    content_type="application/pdf",
                ),
                lambda: None,
            ),
            (
                "member_image",
                "/api/members/{}/image".format(self.owner.pk),
                SimpleUploadedFile(
                    "portrait.png",
                    image_bytes("PNG") + b"x" * (5 * 1024 * 1024),
                    content_type="image/png",
                ),
                lambda: (self.owner.refresh_from_db(), self.assertFalse(self.owner.image)),
            ),
            (
                "training_certificate",
                "/api/members/trainings/{}/certificate".format(training.pk),
                SimpleUploadedFile(
                    "urkunde.pdf",
                    PDF_BYTES + b"x" * (5 * 1024 * 1024),
                    content_type="application/pdf",
                ),
                lambda: (training.refresh_from_db(), self.assertFalse(training.certificate)),
            ),
        ]
        for name, url, oversized, check in rows:
            with isolated_subtest(self, name=name):
                r = self.upload(url, self.owner_user, oversized)
                self.assertEqual(r.status_code, 422, r.content)
                self.assertIn("MiB", str(r.json()["detail"]))
                check()
