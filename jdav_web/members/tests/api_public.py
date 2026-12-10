"""End-to-end tests for the members app's PUBLIC (unauthenticated) API.

These exercise the secret-key self-service flows (``members/api/public.py``)
without any OAuth token — the possession of a valid secret token is the whole
authorization, exactly as the underlying views in ``members/views.py`` operate.
Each flow is covered on its happy path and its invalid-key path.
"""

import datetime
import shutil
import uuid
from unittest import mock
from unittest import skipUnless

from contrib.testing import body
from contrib.testing import html_upload
from contrib.testing import isolated_subtest
from contrib.testing import PDF_BYTES
from contrib.testing import pdf_upload
from django.conf import settings
from django.contrib.auth.models import User
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.utils import timezone
from members.models import DIVERSE
from members.models import Group
from members.models import InvitationToGroup
from members.models import Member
from members.models import MemberWaitingList
from members.models import RegistrationPassword
from oauth2_provider.models import get_access_token_model
from oauth2_provider.models import get_application_model

Application = get_application_model()
AccessToken = get_access_token_model()

BASE = "/api/members/public"


def json_post(client, url, payload):
    return client.post(url, data=payload, content_type="application/json")


CONTACTS = [{"prename": "Anna", "lastname": "Contact", "phone_number": "+49 1", "email": ""}]


HAS_PDFLATEX = shutil.which("pdflatex") is not None


class PublicEchoApiTestCase(TestCase):
    URL = BASE + "/echo/echokey123"
    PREFILL_URL = URL + "/prefill"

    @classmethod
    def setUpTestData(cls):
        cls.member = Member.objects.create(
            prename="Echo",
            lastname="Test",
            email=settings.TEST_MAIL,
            gender=DIVERSE,
            birth_date=datetime.date(2005, 4, 3),
            echo_key="echokey123",
            echo_expire=timezone.now() + datetime.timedelta(days=5),
            confirmed=True,
        )
        cls.password = cls.member.echo_password

    def test_verify_valid_key(self):
        r = self.client.get(self.URL)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(r.json()["valid"])

    def test_no_auth_required(self):
        # No Authorization header at all still succeeds (auth=None).
        self.assertEqual(self.client.get(self.URL).status_code, 200)

    def test_prefill_correct_password(self):
        r = json_post(self.client, self.PREFILL_URL, {"password": self.password})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["member"]["prename"], "Echo")

    def test_prefill_rejected(self):
        cases = [
            ("wrong password", {"password": "wrong"}, lambda: None),
            ("expired key", {"password": self.password}, self._expire),
        ]
        for name, payload, setup in cases:
            with isolated_subtest(self, case=name):
                setup()
                r = json_post(self.client, self.PREFILL_URL, payload)
                self.assertEqual(r.status_code, 422, r.content)

    def _expire(self):
        self.member.echo_expire = timezone.now() - datetime.timedelta(days=1)
        self.member.save()

    def test_submit_updates_member_and_contacts(self):
        r = json_post(
            self.client,
            self.URL,
            {
                "password": self.password,
                "prename": "Echo",
                "lastname": "Test",
                "gender": DIVERSE,
                "street": "Mainstreet 1",
                "plz": "71634",
                "town": "Ludwigsburg",
                "phone_number": "+49 700",
                "photos_may_be_taken": True,
                "emergency_contacts": CONTACTS,
            },
        )
        self.assertEqual(r.status_code, 200, r.content)
        self.member.refresh_from_db()
        self.assertEqual(self.member.town, "Ludwigsburg")
        self.assertTrue(self.member.echoed)
        self.assertEqual(self.member.emergencycontact_set.count(), 1)
        # No registration form yet, so the caller is pointed at the upload flow.
        self.assertTrue(r.json()["needs_registration_form_upload"])
        self.assertTrue(r.json()["upload_registration_form_key"])

    def _submit_payload(self, **overrides):
        payload = {
            "password": self.password,
            "prename": "Echo",
            "lastname": "Test",
            "gender": DIVERSE,
            "street": "Mainstreet 1",
            "plz": "71634",
            "town": "Ludwigsburg",
            "phone_number": "+49 700",
            "photos_may_be_taken": True,
            "emergency_contacts": CONTACTS,
        }
        payload.update(overrides)
        return payload

    def test_submit_rejected_payloads(self):
        # `echoed` defaults to True, so the tell that nothing was written is
        # an unchanged `town`.
        cases = [
            ("wrong password", self._submit_payload(password="falsch"), lambda: None),
            ("expired key", self._submit_payload(), self._expire),
            ("no emergency contacts", self._submit_payload(emergency_contacts=[]), lambda: None),
        ]
        for name, payload, setup in cases:
            with isolated_subtest(self, case=name):
                setup()
                r = json_post(self.client, self.URL, payload)
                self.assertEqual(r.status_code, 422, r.content)
                self.member.refresh_from_db()
                self.assertEqual(self.member.town, "")

    def test_submit_with_a_registration_form_already_on_file(self):
        # The other arm of the success response: nothing left to upload, so the
        # caller is not pointed at the upload flow.
        self.member.registration_form = pdf_upload("anmeldung.pdf")
        self.member.save()
        r = json_post(self.client, self.URL, self._submit_payload())
        self.assertEqual(r.status_code, 200, r.content)
        self.assertFalse(r.json()["needs_registration_form_upload"])


class PublicRegisterApiTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.group = Group.objects.create(name="Alpenfuechse", year_from=2010, year_to=2015)
        cls.reg_password = RegistrationPassword.objects.create(group=cls.group, password="letmein")

    def register_payload(self, **overrides):
        payload = {
            "password": "letmein",
            "prename": "New",
            "lastname": "Member",
            "gender": DIVERSE,
            "email": settings.TEST_MAIL,
            "street": "Mainstreet 1",
            "plz": "71634",
            "town": "Ludwigsburg",
            "birth_date": "2010-01-01",
            "emergency_contacts": CONTACTS,
        }
        payload.update(overrides)
        return payload

    def test_verify_correct_password(self):
        r = json_post(self.client, "{}/register/verify".format(BASE), {"password": "letmein"})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["group"]["name"], "Alpenfuechse")

    def test_verify_wrong_password(self):
        r = json_post(self.client, "{}/register/verify".format(BASE), {"password": "nope"})
        self.assertEqual(r.status_code, 422)

    def test_submit_creates_member(self):
        r = json_post(self.client, "{}/register".format(BASE), self.register_payload())
        self.assertEqual(r.status_code, 200, r.content)
        member = Member.all_objects.get(prename="New", lastname="Member")
        self.assertFalse(member.confirmed)
        self.assertIn(self.group, member.group.all())
        self.assertEqual(member.emergencycontact_set.count(), 1)
        self.assertEqual(
            r.json()["upload_registration_form_key"], member.upload_registration_form_key
        )

    def test_submit_wrong_password(self):
        r = json_post(
            self.client, "{}/register".format(BASE), self.register_payload(password="nope")
        )
        self.assertEqual(r.status_code, 422)
        self.assertFalse(Member.all_objects.filter(prename="New").exists())


class PublicInvitedRegistrationApiTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.group = Group.objects.create(name="Alpenfuechse", year_from=2010, year_to=2015)
        cls.waiter = MemberWaitingList.objects.create(
            prename="Invited",
            lastname="Waiter",
            email=settings.TEST_MAIL,
            gender=DIVERSE,
            birth_date=datetime.date(2010, 5, 5),
        )
        cls.invitation = InvitationToGroup.objects.create(
            waiter=cls.waiter, group=cls.group, key="invkey123"
        )

    def test_prefill_valid_key(self):
        r = self.client.get("{}/invited-registration/{}".format(BASE, self.invitation.key))
        self.assertEqual(r.status_code, 200, r.content)
        body = r.json()
        self.assertEqual(body["group"]["name"], "Alpenfuechse")
        self.assertEqual(body["member"]["prename"], "Invited")

    def test_prefill_expired_invitation(self):
        self.invitation.date = (timezone.now() - datetime.timedelta(days=40)).date()
        self.invitation.save()
        r = self.client.get("{}/invited-registration/{}".format(BASE, self.invitation.key))
        self.assertEqual(r.status_code, 422)

    def _payload(self, **overrides):
        payload = {
            "prename": "Invited",
            "lastname": "Waiter",
            "gender": DIVERSE,
            "email": settings.TEST_MAIL,
            "street": "Mainstreet 1",
            "plz": "71634",
            "town": "Ludwigsburg",
            "birth_date": "2010-05-05",
            "emergency_contacts": CONTACTS,
        }
        payload.update(overrides)
        return payload

    def test_submit_registers_into_group(self):
        r = json_post(
            self.client,
            "{}/invited-registration/{}".format(BASE, self.invitation.key),
            self._payload(),
        )
        self.assertEqual(r.status_code, 200, r.content)
        member = Member.all_objects.get(prename="Invited", lastname="Waiter")
        self.assertIn(self.group, member.group.all())
        # The waiter is consumed by the registration.
        self.assertFalse(MemberWaitingList.objects.filter(pk=self.waiter.pk).exists())

    def test_submit_stores_an_alternative_email(self):
        # Parents often register with a second address; it is optional, so the
        # field is only written when it was actually supplied.
        r = json_post(
            self.client,
            "{}/invited-registration/{}".format(BASE, self.invitation.key),
            self._payload(alternative_email=settings.TEST_MAIL),
        )
        self.assertEqual(r.status_code, 200, r.content)
        member = Member.all_objects.get(prename="Invited", lastname="Waiter")
        self.assertEqual(member.alternative_email, settings.TEST_MAIL)


class PublicUploadRegistrationFormApiTestCase(TestCase):
    URL = BASE + "/upload-registration-form/uploadkey123"

    @classmethod
    def setUpTestData(cls):
        cls.member = Member.all_objects.create(
            prename="Upload",
            lastname="Test",
            email=settings.TEST_MAIL,
            gender=DIVERSE,
            confirmed=False,
            upload_registration_form_key="uploadkey123",
        )

    def test_verify_valid_key(self):
        r = self.client.get(self.URL)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["name"], "Upload")
        self.assertFalse(r.json()["has_registration_form"])

    @skipUnless(HAS_PDFLATEX, "pdflatex not available")
    def test_download_the_form_to_sign(self):
        # Without this there is nothing for the member to sign and upload, so
        # the download shares the upload's key rather than needing its own.
        r = self.client.get("{}/registration-form/{}".format(BASE, "uploadkey123"))
        self.assertEqual(r.status_code, 200, body(r))
        self.assertEqual(r["Content-Type"], "application/pdf")

    def test_submit_valid_file(self):
        r = self.client.post(self.URL, {"registration_form": pdf_upload("form.pdf")})
        self.assertEqual(r.status_code, 200, r.content)
        self.member.refresh_from_db()
        self.assertTrue(self.member.registration_form)
        # validate_registration_form clears the upload key.
        self.assertEqual(self.member.upload_registration_form_key, "")

    def test_submit_rejected_uploads(self):
        oversized = SimpleUploadedFile(
            "anmeldung.pdf", PDF_BYTES + b"x" * (5 * 1024 * 1024), content_type="application/pdf"
        )
        # Anyone holding the link can upload here; staff open the result, so a
        # wrong filetype or a page posing as a pdf must not be stored either.
        cases = [
            ("oversized", oversized, "MiB"),
            (
                "wrong filetype",
                SimpleUploadedFile("evil.exe", b"MZ", "application/octet-stream"),
                None,
            ),
            ("html posing as pdf", html_upload("form.html", "application/pdf"), None),
        ]
        for name, upload, detail in cases:
            with isolated_subtest(self, case=name):
                r = self.client.post(self.URL, {"registration_form": upload})
                self.assertEqual(r.status_code, 422, r.content)
                if detail:
                    self.assertIn(detail, str(r.json()["detail"]))
                self.member.refresh_from_db()
                self.assertFalse(self.member.registration_form)

    def test_submitted_file_is_stored_under_a_random_name_of_its_type(self):
        r = self.client.post(self.URL, {"registration_form": pdf_upload("x.html", "text/html")})
        self.assertEqual(r.status_code, 200, r.content)
        self.member.refresh_from_db()
        self.assertRegex(
            self.member.registration_form.name, r"^registration_forms/[0-9a-f]{32}\.pdf$"
        )


class PublicWaitingListApiTestCase(TestCase):
    def test_register_creates_waiter(self):
        r = json_post(
            self.client,
            "{}/waiting-list".format(BASE),
            {
                "prename": "Wait",
                "lastname": "Applicant",
                "gender": DIVERSE,
                "email": settings.TEST_MAIL,
                "birth_date": "2011-02-02",
                "application_text": "Please add me",
            },
        )
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(
            MemberWaitingList.objects.filter(prename="Wait", lastname="Applicant").exists()
        )


class PublicConfirmWaitingApiTestCase(TestCase):
    URL = BASE + "/confirm-waiting/waitkey123"

    @classmethod
    def setUpTestData(cls):
        cls.waiter = MemberWaitingList.objects.create(
            prename="Confirm",
            lastname="Waiter",
            email=settings.TEST_MAIL,
            gender=DIVERSE,
            wait_confirmation_key="waitkey123",
            wait_confirmation_key_expire=timezone.now() + datetime.timedelta(days=5),
            sent_reminders=1,
        )

    def test_confirm_success(self):
        r = self.client.post(self.URL)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertFalse(r.json()["already_confirmed"])
        self.waiter.refresh_from_db()
        self.assertEqual(self.waiter.sent_reminders, 0)

    def test_confirm_an_already_confirmed_waiter(self):
        # Both the applicant and a parent may click the same link; the second
        # click has to read as "already done", not as an error. Reaching that
        # arm needs the key spent *and* no reminder outstanding — which is
        # exactly the state the first click leaves behind.
        self.waiter.sent_reminders = 0
        self.waiter.wait_confirmation_key_expire = timezone.now() - datetime.timedelta(days=1)
        self.waiter.save()
        r = self.client.post(self.URL)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(r.json()["already_confirmed"])

    def test_confirm_an_expired_link(self):
        self.waiter.wait_confirmation_key_expire = timezone.now() - datetime.timedelta(days=1)
        self.waiter.save()
        self.assertEqual(self.client.post(self.URL).status_code, 422)


class PublicLeaveWaitinglistApiTestCase(TestCase):
    URL = BASE + "/leave-waitinglist/leavekey123"

    @classmethod
    def setUpTestData(cls):
        cls.waiter = MemberWaitingList.objects.create(
            prename="Leave",
            lastname="Waiter",
            email=settings.TEST_MAIL,
            gender=DIVERSE,
            leave_key="leavekey123",
        )

    def test_verify_valid_key(self):
        r = self.client.get(self.URL)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["name"], self.waiter.name)

    def test_submit_removes_waiter(self):
        self.assertEqual(self.client.post(self.URL).status_code, 200)
        self.assertFalse(MemberWaitingList.objects.filter(pk=self.waiter.pk).exists())


class PublicRejectInvitationApiTestCase(TestCase):
    URL = BASE + "/reject-invitation/rejkey123"

    @classmethod
    def setUpTestData(cls):
        cls.group = Group.objects.create(name="Alpenfuechse", year_from=2010, year_to=2015)
        cls.waiter = MemberWaitingList.objects.create(
            prename="Reject", lastname="Waiter", email=settings.TEST_MAIL, gender=DIVERSE
        )
        cls.invitation = InvitationToGroup.objects.create(
            waiter=cls.waiter, group=cls.group, key="rejkey123"
        )

    def test_verify_valid_key(self):
        r = self.client.get(self.URL)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["groupname"], "Alpenfuechse")

    def test_verify_rejected_is_invalid(self):
        self.invitation.rejected = True
        self.invitation.save()
        self.assertEqual(self.client.get(self.URL).status_code, 422)

    def test_a_confirmed_invitation_can_still_be_rejected(self):
        self.invitation.confirm()
        InvitationToGroup.objects.filter(pk=self.invitation.pk).update(
            date=timezone.now().date() - datetime.timedelta(days=60)
        )
        r = self.client.get(self.URL)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(r.json()["confirmed"])
        r = json_post(self.client, self.URL, {"action": "reject"})
        self.assertEqual(r.status_code, 200, r.content)
        self.invitation.refresh_from_db()
        self.assertEqual(self.invitation.status_code(), InvitationToGroup.REJECTED)
        self.assertIsNone(self.invitation.confirmed_at)

    def test_submit_reject(self):
        r = json_post(self.client, self.URL, {"action": "reject"})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertFalse(r.json()["left_waitinglist"])
        self.invitation.refresh_from_db()
        self.assertTrue(self.invitation.rejected)

    def test_submit_leave_waitinglist(self):
        r = json_post(self.client, self.URL, {"action": "leave"})
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(r.json()["left_waitinglist"])
        self.assertFalse(MemberWaitingList.objects.filter(pk=self.waiter.pk).exists())

    def test_submit_unknown_action(self):
        r = json_post(self.client, self.URL, {"action": "vielleicht"})
        self.assertEqual(r.status_code, 422, r.content)
        self.invitation.refresh_from_db()
        self.assertFalse(self.invitation.rejected)
        self.assertTrue(MemberWaitingList.objects.filter(pk=self.waiter.pk).exists())


class PublicConfirmInvitationApiTestCase(TestCase):
    URL = BASE + "/confirm-invitation/confkey123"

    @classmethod
    def setUpTestData(cls):
        cls.group = Group.objects.create(name="Alpenfuechse", year_from=2010, year_to=2015)
        cls.waiter = MemberWaitingList.objects.create(
            prename="Confirm", lastname="Waiter", email=settings.TEST_MAIL, gender=DIVERSE
        )
        cls.invitation = InvitationToGroup.objects.create(
            waiter=cls.waiter, group=cls.group, key="confkey123"
        )

    def test_verify_valid_key(self):
        r = self.client.get(self.URL)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["groupname"], "Alpenfuechse")

    def _reject(self):
        self.invitation.rejected = True
        self.invitation.save()

    def _expire(self):
        self.invitation.date = timezone.now().date() - datetime.timedelta(days=31)
        self.invitation.save()

    def test_verify_is_no_longer_valid(self):
        for name, setup in [("rejected", self._reject), ("expired", self._expire)]:
            with isolated_subtest(self, case=name):
                self.invitation.refresh_from_db()
                setup()
                self.assertEqual(self.client.get(self.URL).status_code, 422)

    def test_verify_reports_a_confirmed_invitation(self):
        self.assertFalse(self.client.get(self.URL).json()["confirmed"])
        self.invitation.confirm()
        # Confirmed invitations do not expire, so the link keeps working.
        InvitationToGroup.objects.filter(pk=self.invitation.pk).update(
            date=timezone.now().date() - datetime.timedelta(days=60)
        )
        r = self.client.get(self.URL)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(r.json()["confirmed"])

    def test_submit_confirms(self):
        r = self.client.post(self.URL)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json(), {"groupname": "Alpenfuechse", "already_confirmed": False})
        self.invitation.refresh_from_db()
        self.assertIsNotNone(self.invitation.confirmed_at)
        self.assertEqual(self.invitation.status_code(), InvitationToGroup.CONFIRMED)
        # The confirmation mail to the applicant.
        self.assertEqual(len(mail.outbox), 1)

    def test_submit_twice_sends_the_mails_once(self):
        self.client.post(self.URL)
        sent = len(mail.outbox)
        r = self.client.post(self.URL)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(r.json()["already_confirmed"])
        self.assertEqual(len(mail.outbox), sent)

    def test_submit_is_refused(self):
        for name, setup in [("rejected", self._reject), ("expired", self._expire)]:
            with isolated_subtest(self, case=name):
                self.invitation.refresh_from_db()
                setup()
                self.assertEqual(self.client.post(self.URL).status_code, 422)
                self.invitation.refresh_from_db()
                if name == "rejected":
                    self.assertTrue(self.invitation.rejected)
                self.assertIsNone(self.invitation.confirmed_at)
                self.assertEqual(mail.outbox, [])

    def test_submit_rejected_meanwhile_is_refused(self):
        def reject_first(invitation):
            InvitationToGroup.objects.filter(pk=invitation.pk).update(rejected=True)
            invitation.refresh_from_db()
            return False

        with mock.patch.object(InvitationToGroup, "confirm", reject_first):
            r = self.client.post(self.URL)
        self.assertEqual(r.status_code, 422, r.content)


class PublicConfirmMailApiTestCase(TestCase):
    URL = BASE + "/confirm-mail/mailkey123"

    @classmethod
    def setUpTestData(cls):
        cls.member = Member.all_objects.create(
            prename="Mailer",
            lastname="Test",
            email=settings.TEST_MAIL,
            gender=DIVERSE,
            confirmed=False,
            confirmed_mail=False,
            confirm_mail_key="mailkey123",
        )

    def test_confirm_success(self):
        r = self.client.post(self.URL)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["email"], settings.TEST_MAIL)
        self.member.refresh_from_db()
        self.assertTrue(self.member.confirmed_mail)


class PublicEnumsApiTestCase(TestCase):
    ENUMS = BASE + "/enums"

    def test_enums_served_without_auth(self):
        # The waiting-list / registration / echo forms are public, so the
        # gender select's choices have to be reachable without a bearer token.
        r = self.client.get(self.ENUMS)
        self.assertEqual(r.status_code, 200, r.content)
        body = r.json()
        self.assertEqual(set(body.keys()), {"gender"})
        self.assertIn({"value": 0, "label": "Männlich", "default": False}, body["gender"])

    def test_enums_match_the_authenticated_endpoint(self):
        application = Application.objects.create(
            name="test-client-public-enums",
            client_type=Application.CLIENT_CONFIDENTIAL,
            authorization_grant_type=Application.GRANT_PASSWORD,
            client_secret="test-secret",
        )
        user = User.objects.create_user(
            username="member-enum-viewer", password="secret", is_staff=True
        )
        token = AccessToken.objects.create(
            user=user,
            application=application,
            token="tok-enums-{}".format(uuid.uuid4().hex[:8]),
            expires=timezone.now() + datetime.timedelta(days=1),
            scope="read write kompass-api",
        )
        authenticated = self.client.get(
            "/api/members/enums", HTTP_AUTHORIZATION="Bearer {}".format(token.token)
        )
        self.assertEqual(authenticated.status_code, 200, authenticated.content)
        self.assertEqual(
            self.client.get(self.ENUMS).json()["gender"], authenticated.json()["gender"]
        )


class PublicUnknownKeyApiTestCase(TestCase):
    """An unrecognized key answers 404 on every key-based route in this module.

    Two of the POST payloads are deliberately complete: the schema is
    validated before the handler runs, so an incomplete one would 422 and
    never reach the key check this test is about.
    """

    ECHO_PAYLOAD = {
        "password": "x",
        "prename": "Echo",
        "lastname": "Test",
        "gender": DIVERSE,
        "emergency_contacts": CONTACTS,
    }
    INVITED_PAYLOAD = {
        "prename": "Invited",
        "lastname": "Waiter",
        "gender": DIVERSE,
        "email": settings.TEST_MAIL,
        "street": "Mainstreet 1",
        "plz": "71634",
        "town": "Ludwigsburg",
        "birth_date": "2010-05-05",
        "emergency_contacts": CONTACTS,
    }

    def test_unknown_keys_are_not_found(self):
        cases = [
            ("get", "echo/nope", None),
            ("json", "echo/nope", self.ECHO_PAYLOAD),
            ("get", "invited-registration/nope", None),
            ("json", "invited-registration/nope", self.INVITED_PAYLOAD),
            ("get", "upload-registration-form/nope", None),
            ("multipart", "upload-registration-form/nope", {"registration_form": pdf_upload()}),
            ("get", "registration-form/nope", None),
            ("post", "confirm-waiting/nope", None),
            ("get", "leave-waitinglist/nope", None),
            ("post", "leave-waitinglist/nope", None),
            ("get", "reject-invitation/nope", None),
            ("json", "reject-invitation/nope", {"action": "reject"}),
            ("get", "confirm-invitation/nope", None),
            ("post", "confirm-invitation/nope", None),
            ("post", "confirm-mail/nope", None),
        ]
        for kind, path, payload in cases:
            with self.subTest(path=path):
                url = "{}/{}".format(BASE, path)
                if kind == "get":
                    r = self.client.get(url)
                elif kind == "json":
                    r = json_post(self.client, url, payload)
                elif kind == "multipart":
                    r = self.client.post(url, payload)
                else:
                    r = self.client.post(url)
                self.assertEqual(r.status_code, 404, r.content)
