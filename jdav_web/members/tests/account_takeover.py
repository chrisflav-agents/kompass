"""A member record is no way into a stronger account.

Whoever controls a member's linked account or its primary email decides who
can sign in as that account: the invite and password-reset mails carry a link
that sets its password. So linking or unlinking an account, changing the
primary email of a linked member and requesting a password reset are refused
where the account (or, for a link, the member record) holds rights the caller
lacks -- in the API and in the classic admin alike -- and the login link is
never mailed to ``alternative_email``. A record with rights but no account is
the account an invitation would create: a non-superuser may neither change its
primary email nor invite it. Login keys expire, and die with a change of the
email or the account they were issued for.
"""

import datetime

from contrib.testing import ApiTestMixin
from contrib.testing import isolated_subtest
from contrib.testing import make_member_user
from django.contrib import admin
from django.contrib.auth.models import User
from django.contrib.messages import get_messages
from django.contrib.messages.storage.fallback import FallbackStorage
from django.contrib.sessions.middleware import SessionMiddleware
from django.core import mail
from django.core.exceptions import ValidationError
from django.test import override_settings
from django.test import RequestFactory
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from logindata.rights import login_key_member
from logindata.rights import member_has_rights
from logindata.rights import MEMBER_RIGHTS
from logindata.rights import SUPERUSER_ACCOUNT
from members.models import DIVERSE
from members.models import Freizeit
from members.models import GEMEINSCHAFTS_TOUR
from members.models import Group
from members.models import Member
from members.models import MemberUnconfirmedProxy
from members.models import MemberWaitingList
from members.models import MUSKELKRAFT_ANREISE
from members.models import PermissionGroup
from members.models import PermissionMember

from .api import grant
from .basic import EMERGENCY_CONTACT_DATA
from .utils import ECHO_DATA

DOMAIN = "test-organization.org"


def linked_member(username, **account):
    """A member with an internal address, linked to a new account."""
    user = User.objects.create_user(username, password="secret", **account)
    member = Member.objects.create(
        prename=username.title(),
        lastname="Konto",
        birth_date=timezone.now().date(),
        gender=DIVERSE,
        email="{}@{}".format(username, DOMAIN),
        alternative_email="{}@elsewhere.example".format(username),
    )
    member.user = user
    member.save()
    return user, member


@override_settings(ALLOWED_EMAIL_DOMAINS_FOR_INVITE_AS_USER=[DOMAIN])
class AccountTakeoverApiTestCase(ApiTestMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.actor, cls.actor_member = make_member_user("verwalter")
        cls.actor = grant(
            cls.actor,
            "change_global_member",
            "view_global_member",
            "may_set_auth_user",
            "may_invite_as_user",
        )
        cls.superuser = User.objects.create_superuser("root", password="secret")
        cls.chef, cls.chef_member = linked_member("chef", is_superuser=True)
        cls.plain, cls.plain_member = linked_member("plain")
        cls.target = Member.objects.create(
            prename="Ohne", lastname="Konto", gender=DIVERSE, email="ohne@{}".format(DOMAIN)
        )
        # A free-standing account for rows that just need one to link to.
        cls.weak_account = User.objects.create_user("frei", password="secret")

    def patch(self, member, payload, user):
        return self.client.patch(
            "/api/members/{}".format(member.pk),
            data=payload,
            content_type="application/json",
            **self.auth(user),
        )

    def assertRefused(self, response, message):
        self.assertEqual(response.status_code, 403, response.content)
        self.assertEqual(response.json()["detail"], str(message))
        self.assertTrue(response.json()["displayable"])

    def lead(self, member):
        Group.objects.create(name="Gemsen-{}".format(member.pk)).leiters.add(member)

    def unlink(self, member):
        member.user = None
        member.save()

    def view_only(self, viewer, target):
        PermissionMember.objects.create(member=viewer).view_members.add(target)

    def invite(self, member, user):
        return self.client.post(
            "/api/members/{}/invite-as-user".format(member.pk), **self.auth(user)
        )

    # --- linking, unlinking and changing the guarded fields ----------------

    def test_guarded_fields(self):
        """Changing the account link, the email or the alternative email of
        a member is refused when either side is too strong for the caller:
        the target account must not outrank the actor's, and an unlinked
        record keeps the rights it would give an account. ``setup`` prepares
        the one row needs; the rest is the same check for every field."""
        rows = [
            # (setup, member, field+value, actor, expect-or-None-for-allowed)
            (lambda: self.unlink(self.chef_member), self.chef_member,
             {"user_id": self.chef.pk}, self.actor, SUPERUSER_ACCOUNT),
            (lambda: self.lead(self.target), self.target,
             {"user_id": self.weak_account.pk}, self.actor, MEMBER_RIGHTS),
            (lambda: (self.unlink(self.chef_member), self.lead(self.target)), self.target,
             {"user_id": self.chef.pk}, self.superuser, None),
            (None, self.chef_member, {"user_id": None}, self.actor, SUPERUSER_ACCOUNT),
            (lambda: self.lead(self.plain_member), self.plain_member,
             {"user_id": None}, self.actor, MEMBER_RIGHTS),
            (None, self.plain_member, {"user_id": None}, self.actor, None),
            (None, self.chef_member, {"email": "mine@{}".format(DOMAIN)}, self.actor,
             SUPERUSER_ACCOUNT),
            (lambda: self.view_only(self.plain_member, self.target), self.plain_member,
             {"email": "mine@{}".format(DOMAIN)}, self.actor, MEMBER_RIGHTS),
            (None, self.plain_member, {"email": "neu@{}".format(DOMAIN)}, self.actor, None),
            (None, self.chef_member, {"email": "neu@{}".format(DOMAIN)}, self.superuser, None),
            (lambda: self.lead(self.target), self.target,
             {"email": "mine@{}".format(DOMAIN)}, self.actor, MEMBER_RIGHTS),
            (None, self.target, {"email": "neu@{}".format(DOMAIN)}, self.actor, None),
            (None, self.chef_member, {"alternative_email": "mine@else.example"}, self.actor,
             SUPERUSER_ACCOUNT),
            (lambda: self.lead(self.plain_member), self.plain_member,
             {"alternative_email": "mine@else.example"}, self.actor, MEMBER_RIGHTS),
            (lambda: self.lead(self.target), self.target,
             {"alternative_email": "mine@else.example"}, self.actor, MEMBER_RIGHTS),
            (None, self.plain_member, {"alternative_email": "neu@else.example"}, self.actor, None),
        ]
        for setup, member, payload, user, expect in rows:
            with isolated_subtest(self, member=member.pk, **payload):
                if setup:
                    setup()
                field, value = next(iter(payload.items()))
                member.refresh_from_db()
                before = getattr(member, field)
                r = self.patch(member, payload, user)
                member.refresh_from_db()
                if expect is None:
                    self.assertEqual(r.status_code, 200, r.content)
                    self.assertEqual(getattr(member, field), value)
                else:
                    self.assertRefused(r, expect)
                    self.assertEqual(getattr(member, field), before)

    def test_relinking_the_same_account_is_no_change(self):
        r = self.patch(self.chef_member, {"user_id": self.chef.pk}, self.actor)
        self.assertNotEqual(r.status_code, 403, r.content)

    def test_an_unknown_account_is_left_to_validation(self):
        r = self.patch(self.target, {"user_id": 987654}, self.actor)
        self.assertEqual(r.status_code, 422, r.content)

    def test_an_unknown_account_is_no_unlink(self):
        Group.objects.create(name="Gemsen").leiters.add(self.plain_member)
        r = self.patch(self.plain_member, {"user_id": 987654}, self.actor)
        self.assertEqual(r.status_code, 422, r.content)

    def test_ones_own_email_may_be_changed(self):
        Group.objects.create(name="Gemsen").leiters.add(self.actor_member)
        r = self.patch(self.actor_member, {"email": "neu@{}".format(DOMAIN)}, self.actor)
        self.assertEqual(r.status_code, 200, r.content)

    def test_ones_own_record_with_rights_cannot_go_to_another_account(self):
        self.lead(self.actor_member)
        other = User.objects.create_user("zweitkonto", password="secret")
        r = self.patch(self.actor_member, {"user_id": other.pk}, self.actor)
        self.assertRefused(r, MEMBER_RIGHTS)
        self.actor_member.refresh_from_db()
        self.assertEqual(self.actor_member.user, self.actor)

    def test_other_fields_of_a_stronger_account_may_be_changed(self):
        r = self.patch(
            self.chef_member, {"email": self.chef_member.email, "prename": "Neu"}, self.actor
        )
        self.assertEqual(r.status_code, 200, r.content)

    def test_an_empty_alternative_email_is_no_change(self):
        Group.objects.create(name="Gemsen").leiters.add(self.target)
        r = self.patch(self.target, {"alternative_email": ""}, self.actor)
        self.assertNotEqual(r.status_code, 403, r.content)

    # --- password reset and invitation -------------------------------------

    def reset(self, member, user):
        return self.client.post(
            "/api/members/{}/request-password-reset".format(member.pk), **self.auth(user)
        )

    def test_guarded_mail_actions(self):
        """The reset and invite mails are refused by the same rule as the
        fields above (and clear no key when they are), and succeed to the
        primary address only."""
        rows = [
            # (action, setup, member, actor, expect, recipient-if-allowed)
            (self.reset, None, self.chef_member, self.actor, SUPERUSER_ACCOUNT, None),
            (self.reset, None, self.chef_member, self.superuser, None, "chef@{}".format(DOMAIN)),
            (self.reset, lambda: self.lead(self.plain_member), self.plain_member, self.actor,
             MEMBER_RIGHTS, None),
            (self.reset, None, self.plain_member, self.actor, None, "plain@{}".format(DOMAIN)),
            (self.invite, lambda: self.lead(self.target), self.target, self.actor,
             MEMBER_RIGHTS, None),
            (self.invite, lambda: self.lead(self.target), self.target, self.superuser, None, None),
        ]
        for action, setup, member, user, expect, recipient in rows:
            with isolated_subtest(self, action=action.__name__, member=member.pk, expect=expect):
                if setup:
                    setup()
                mail.outbox = []
                r = action(member, user)
                if expect is None:
                    self.assertEqual(r.status_code, 204, r.content)
                    self.assertEqual(len(mail.outbox), 1)
                    if recipient:
                        self.assertEqual(mail.outbox[0].to, [recipient])
                else:
                    self.assertRefused(r, expect)
                    self.assertEqual(mail.outbox, [])
                    member.refresh_from_db()
                    self.assertEqual(member.invite_as_user_key, "")

    def test_the_invitation_goes_to_the_primary_address_only(self):
        self.target.alternative_email = "ohne@elsewhere.example"
        self.target.save()
        mail.outbox = []
        r = self.client.post(
            "/api/members/{}/invite-as-user".format(self.target.pk), **self.auth(self.actor)
        )
        self.assertEqual(r.status_code, 204, r.content)
        self.assertEqual(mail.outbox[0].to, ["ohne@{}".format(DOMAIN)])
        self.target.refresh_from_db()
        self.assertEqual(self.target.invite_as_user_key_issuer, self.actor)

    def test_a_reset_records_who_asked(self):
        self.assertEqual(self.reset(self.plain_member, self.actor).status_code, 204)
        self.plain_member.refresh_from_db()
        self.assertEqual(self.plain_member.invite_as_user_key_issuer, self.actor)

    # --- creating and deleting records -------------------------------------

    def test_a_new_record_with_an_email_may_be_created(self):
        actor = grant(self.actor, "add_global_member")
        r = self.client.post(
            "/api/members/",
            data={
                "prename": "Neue",
                "lastname": "Person",
                "gender": DIVERSE,
                "email": "neue@{}".format(DOMAIN),
            },
            content_type="application/json",
            **self.auth(actor),
        )
        self.assertEqual(r.status_code, 201, r.content)

    def delete(self, member):
        actor = grant(self.actor, "delete_global_member")
        return self.client.delete("/api/members/{}".format(member.pk), **self.auth(actor))

    def test_delete_is_guarded_by_the_targets_strength(self):
        rows = [
            # (setup, member, expect) -- its account would lose the member
            # rights that protect it, so the member-rights row leads first.
            (lambda: self.lead(self.plain_member), self.plain_member, MEMBER_RIGHTS),
            (None, self.chef_member, SUPERUSER_ACCOUNT),
            (None, self.plain_member, None),
        ]
        for setup, member, expect in rows:
            with isolated_subtest(self, member=member.pk, expect=expect):
                if setup:
                    setup()
                r = self.delete(member)
                if expect is None:
                    self.assertEqual(r.status_code, 204, r.content)
                    self.assertFalse(Member.objects.filter(pk=member.pk).exists())
                else:
                    self.assertRefused(r, expect)
                    self.assertTrue(Member.objects.filter(pk=member.pk).exists())

    # --- deleting or demoting an unconfirmed registration ---------------------

    def unconfirmed(self, member):
        member.unconfirm()
        return grant(self.actor, "may_manage_all_registrations")

    def delete_registration(self, member, user):
        return self.client.delete(
            "/api/members/registrations/{}".format(member.pk), **self.auth(user)
        )

    def demote(self, member, user):
        return self.client.post(
            "/api/members/{}/demote-to-waiter".format(member.pk), **self.auth(user)
        )

    def test_an_unconfirmed_record_with_rights_cannot_be_deleted(self):
        # Unconfirming a member and deleting it as a registration is no way
        # around the check on deleting the member.
        self.lead(self.plain_member)
        r = self.client.post(
            "/api/members/{}/unconfirm".format(self.plain_member.pk), **self.auth(self.actor)
        )
        self.assertEqual(r.status_code, 200, r.content)
        actor = grant(self.actor, "may_manage_all_registrations")
        self.assertRefused(self.delete_registration(self.plain_member, actor), MEMBER_RIGHTS)
        self.assertTrue(Member.all_objects.filter(pk=self.plain_member.pk).exists())

    def test_unconfirmed_delete_is_guarded_by_the_targets_strength(self):
        def stronger():
            return self.chef_member, self.unconfirmed(self.chef_member)

        def without_rights():
            return self.plain_member, self.unconfirmed(self.plain_member)

        def superuser_with_rights():
            self.lead(self.plain_member)
            self.unconfirmed(self.plain_member)
            return self.plain_member, self.superuser

        rows = [(stronger, SUPERUSER_ACCOUNT), (without_rights, None), (superuser_with_rights, None)]
        for setup, expect in rows:
            with isolated_subtest(self, row=setup.__name__):
                member, actor = setup()
                r = self.delete_registration(member, actor)
                if expect is None:
                    self.assertEqual(r.status_code, 204, r.content)
                    self.assertFalse(Member.all_objects.filter(pk=member.pk).exists())
                else:
                    self.assertRefused(r, expect)
                    self.assertTrue(Member.all_objects.filter(pk=member.pk).exists())

    def test_demote_is_guarded_by_the_targets_strength(self):
        # Demoting replaces the record by a waiter, so it deletes it too.
        def member_rights():
            self.lead(self.target)
            return self.target, self.unconfirmed(self.target)

        def stronger():
            return self.chef_member, self.unconfirmed(self.chef_member)

        def without_rights():
            return self.target, self.unconfirmed(self.target)

        def superuser_with_rights():
            self.lead(self.target)
            self.unconfirmed(self.target)
            return self.target, self.superuser

        rows = [
            (member_rights, MEMBER_RIGHTS),
            (stronger, SUPERUSER_ACCOUNT),
            (without_rights, None),
            (superuser_with_rights, None),
        ]
        for setup, expect in rows:
            with isolated_subtest(self, row=setup.__name__):
                member, actor = setup()
                r = self.demote(member, actor)
                waiting = MemberWaitingList.objects.filter(email=member.email)
                if expect is None:
                    self.assertEqual(r.status_code, 204, r.content)
                    self.assertFalse(Member.all_objects.filter(pk=member.pk).exists())
                    self.assertTrue(waiting.exists())
                else:
                    self.assertRefused(r, expect)
                    self.assertTrue(Member.all_objects.filter(pk=member.pk).exists())
                    self.assertFalse(waiting.exists())


class MemberRightsTestCase(TestCase):
    """What counts as rights through a member record."""

    @classmethod
    def setUpTestData(cls):
        cls.member = Member.objects.create(
            prename="Jule", lastname="Leiter", gender=DIVERSE, email="jule@example.org"
        )
        cls.other = Member.objects.create(
            prename="Ole", lastname="Teil", gender=DIVERSE, email="ole@example.org"
        )
        cls.group = Group.objects.create(name="Gemsen")

    def test_a_plain_member_has_none(self):
        self.assertFalse(member_has_rights(self.member))

    def test_an_empty_access_list_grants_nothing(self):
        PermissionMember.objects.create(member=self.member)
        self.assertFalse(member_has_rights(self.member))

    def test_an_own_access_list(self):
        PermissionMember.objects.create(member=self.member).change_groups.add(self.group)
        self.assertTrue(member_has_rights(self.member))

    def test_the_access_list_of_a_group_the_member_is_in(self):
        self.member.group.add(self.group)
        PermissionGroup.objects.create(group=self.group).list_members.add(self.other)
        self.assertTrue(member_has_rights(self.member))

    def test_leading_a_group(self):
        self.group.leiters.add(self.member)
        self.assertTrue(member_has_rights(self.member))

    def test_leading_an_excursion(self):
        excursion = Freizeit.objects.create(
            name="Tour",
            date=timezone.localtime(),
            tour_type=GEMEINSCHAFTS_TOUR,
            tour_approach=MUSKELKRAFT_ANREISE,
            difficulty=1,
        )
        excursion.jugendleiter.add(self.member)
        self.assertTrue(member_has_rights(self.member))


@override_settings(ALLOWED_EMAIL_DOMAINS_FOR_INVITE_AS_USER=[DOMAIN])
class AccountTakeoverAdminTestCase(TestCase):
    """The same rules in the member admin's form and its password-reset button."""

    def setUp(self):
        self.factory = RequestFactory()
        self.actor = User.objects.create_user("verwalter", password="secret", is_staff=True)
        self.actor = grant(
            self.actor,
            "change_global_member",
            "view_global_member",
            "may_set_auth_user",
            "may_invite_as_user",
        )
        self.superuser = User.objects.create_superuser("root", password="secret")
        self.chef, self.chef_member = linked_member("chef", is_superuser=True)
        self.target = Member.objects.create(
            prename="Ohne", lastname="Konto", gender=DIVERSE, email="ohne@{}".format(DOMAIN)
        )

    def clean(self, model, member, actor, changes):
        """Run the admin form's ``clean`` for ``changes`` on ``member``."""
        request = self.factory.post("/")
        request.user = actor
        form = admin.site._registry[model].get_form(request, member)(instance=member)
        form.cleaned_data = changes
        return form.clean()

    def test_a_stronger_account_cannot_be_linked(self):
        self.chef_member.user = None
        self.chef_member.save()
        for model in (Member, MemberUnconfirmedProxy):
            with self.subTest(model=model.__name__):
                with self.assertRaisesMessage(ValidationError, str(SUPERUSER_ACCOUNT)):
                    self.clean(model, self.target, self.actor, {"user": self.chef})

    def test_the_email_of_a_stronger_account_cannot_be_changed(self):
        with self.assertRaisesMessage(ValidationError, str(SUPERUSER_ACCOUNT)):
            self.clean(Member, self.chef_member, self.actor, {"email": "mine@{}".format(DOMAIN)})

    def test_the_alternative_email_of_a_stronger_account_cannot_be_changed(self):
        with self.assertRaisesMessage(ValidationError, str(SUPERUSER_ACCOUNT)):
            self.clean(
                Member, self.chef_member, self.actor, {"alternative_email": "mine@else.example"}
            )

    def test_an_unset_alternative_email_is_no_change(self):
        Group.objects.create(name="Gemsen").leiters.add(self.target)
        changes = {"alternative_email": None}
        self.assertEqual(self.clean(Member, self.target, self.actor, changes), changes)

    def test_the_add_form_checks_only_the_account(self):
        # An unsaved record has no rights, and asking for them would fail.
        changes = {"user": None, "email": "neu@{}".format(DOMAIN), "alternative_email": None}
        self.assertEqual(self.clean(Member, Member(), self.actor, changes), changes)
        weak = User.objects.create_user("frei", password="secret")
        self.assertEqual(self.clean(Member, Member(), self.actor, {"user": weak}), {"user": weak})
        self.chef_member.user = None
        self.chef_member.save()
        with self.assertRaisesMessage(ValidationError, str(SUPERUSER_ACCOUNT)):
            self.clean(Member, Member(), self.actor, {"user": self.chef})

    def test_the_add_page_saves_a_member_with_an_email(self):
        actor = grant(self.actor, "add_global_member")
        self.client.force_login(actor, backend="django.contrib.auth.backends.ModelBackend")
        response = self.client.post(
            reverse("admin:members_member_add"),
            {
                "prename": "Neue",
                "lastname": "Person",
                "gender": DIVERSE,
                "email": "neue@{}".format(DOMAIN),
            },
        )
        self.assertNotEqual(response.status_code, 500)
        self.assertNotContains(response, str(SUPERUSER_ACCOUNT), status_code=response.status_code)

    def test_a_record_with_rights_cannot_be_deleted(self):
        actor = grant(self.actor, "delete_global_member", "list_global_member")
        Group.objects.create(name="Gemsen").leiters.add(self.target)
        plain = Member.objects.create(prename="Neu", lastname="Ling", gender=DIVERSE)
        self.client.force_login(actor, backend="django.contrib.auth.backends.ModelBackend")
        response = self.client.post(
            reverse("admin:members_member_delete", args=(self.target.pk,)), {"post": "yes"}
        )
        self.assertEqual(response.status_code, 403)
        self.client.post(
            reverse("admin:members_member_changelist"),
            {
                "action": "delete_selected",
                "_selected_action": [self.target.pk, self.chef_member.pk, plain.pk],
                "post": "yes",
            },
        )
        self.assertTrue(Member.objects.filter(pk=self.target.pk).exists())
        self.assertTrue(Member.objects.filter(pk=self.chef_member.pk).exists())
        site = admin.site._registry[Member]
        request = self.factory.post("/")
        request.user = actor
        self.assertTrue(site.has_delete_permission(request, plain))
        request.user = self.superuser
        self.assertTrue(site.has_delete_permission(request, self.target))

    def test_harmless_changes_pass(self):
        changes = {"user": None, "email": "neu@{}".format(DOMAIN)}
        self.assertEqual(self.clean(Member, self.target, self.actor, changes), changes)
        self.assertEqual(self.clean(Member, self.chef_member, self.superuser, changes), changes)

    def reset(self, user, member=None):
        """Press the change page's reset button; return the messages it leaves."""
        member = member or self.chef_member
        self.client.force_login(user, backend="django.contrib.auth.backends.ModelBackend")
        mail.outbox = []
        response = self.client.post(
            reverse("admin:members_member_inviteasuser", args=(member.pk,)),
            {"apply": ""},
        )
        self.assertEqual(response.status_code, 302)
        return [str(m) for m in get_messages(response.wsgi_request)]

    def test_the_reset_button_refuses_a_stronger_account(self):
        self.assertIn(str(SUPERUSER_ACCOUNT), self.reset(self.actor))
        self.assertEqual(mail.outbox, [])

    def test_the_reset_button_refuses_an_account_with_member_rights(self):
        _, leader = linked_member("leiterin")
        Group.objects.create(name="Gemsen").leiters.add(leader)
        self.assertIn(str(MEMBER_RIGHTS), self.reset(self.actor, leader))
        self.assertEqual(mail.outbox, [])

    def test_the_reset_button_works_for_a_superuser(self):
        self.assertIn(
            _("Password reset email sent to %(name)s.") % {"name": str(self.chef_member)},
            self.reset(self.superuser),
        )
        self.assertEqual(mail.outbox[0].to, ["chef@{}".format(DOMAIN)])

    def test_unlinking_a_stronger_account_is_refused(self):
        with self.assertRaisesMessage(ValidationError, str(SUPERUSER_ACCOUNT)):
            self.clean(Member, self.chef_member, self.actor, {"user": None})

    def test_the_email_of_an_unlinked_record_with_rights_cannot_be_changed(self):
        Group.objects.create(name="Gemsen").leiters.add(self.target)
        with self.assertRaisesMessage(ValidationError, str(MEMBER_RIGHTS)):
            self.clean(Member, self.target, self.actor, {"email": "mine@{}".format(DOMAIN)})

    def invite_action(self, user, *members):
        request = self.factory.post("/")
        request.user = user
        SessionMiddleware(lambda r: None).process_request(request)
        request._messages = FallbackStorage(request)
        mail.outbox = []
        admin.site._registry[Member].invite_as_user(
            request, Member.objects.filter(pk__in=[m.pk for m in members])
        )
        return [str(m) for m in get_messages(request)]

    def test_the_invite_action_skips_a_record_with_rights(self):
        Group.objects.create(name="Gemsen").leiters.add(self.target)
        plain = Member.objects.create(
            prename="Neu", lastname="Ling", gender=DIVERSE, email="neu@{}".format(DOMAIN)
        )
        messages = self.invite_action(self.actor, self.target, plain)
        self.assertIn("{}: {}".format(self.target.name, MEMBER_RIGHTS), messages)
        self.assertEqual([m.to for m in mail.outbox], [["neu@{}".format(DOMAIN)]])
        plain.refresh_from_db()
        self.assertEqual(plain.invite_as_user_key_issuer, self.actor)

    def test_the_invite_button_refuses_a_record_with_rights(self):
        Group.objects.create(name="Gemsen").leiters.add(self.target)
        self.client.force_login(self.actor, backend="django.contrib.auth.backends.ModelBackend")
        mail.outbox = []
        response = self.client.post(
            reverse("admin:members_member_inviteasuser", args=(self.target.pk,)),
            {"apply": ""},
        )
        self.assertEqual(response.status_code, 302)
        messages = [str(m) for m in get_messages(response.wsgi_request)]
        self.assertIn("{}: {}".format(self.target.name, MEMBER_RIGHTS), messages)
        self.assertEqual(mail.outbox, [])

    def test_the_invite_action_lets_a_superuser_invite_a_record_with_rights(self):
        Group.objects.create(name="Gemsen").leiters.add(self.target)
        self.invite_action(self.superuser, self.target)
        self.assertEqual([m.to for m in mail.outbox], [["ohne@{}".format(DOMAIN)]])


@override_settings(ALLOWED_EMAIL_DOMAINS_FOR_INVITE_AS_USER=[DOMAIN])
class LoginKeyTestCase(TestCase):
    """A login key is valid for a limited time, and only for its own account."""

    REGISTER = "/api/logindata/register"

    @classmethod
    def setUpTestData(cls):
        cls.member = Member.objects.create(
            prename="Neu", lastname="Ling", gender=DIVERSE, email="neu@{}".format(DOMAIN)
        )
        cls.account, cls.linked = linked_member("konto")
        cls.issuer = User.objects.create_user("verwalter", password="secret")

    def test_an_invitation_lasts_a_week_and_a_reset_a_day(self):
        now = timezone.now()
        self.assertTrue(self.member.invite_as_user(self.issuer))
        self.assertAlmostEqual(
            self.member.invite_as_user_key_expire,
            now + Member.INVITE_KEY_VALIDITY,
            delta=datetime.timedelta(minutes=1),
        )
        self.assertTrue(self.linked.request_password_reset(self.issuer))
        self.assertAlmostEqual(
            self.linked.invite_as_user_key_expire,
            now + Member.RESET_KEY_VALIDITY,
            delta=datetime.timedelta(minutes=1),
        )
        self.assertEqual(self.linked.invite_as_user_key_user, self.account)
        self.assertEqual(Member.for_login_key(self.member.invite_as_user_key), self.member)
        self.assertEqual(Member.for_login_key(self.linked.invite_as_user_key), self.linked)

    def test_an_expired_key_is_refused(self):
        self.member.invite_as_user(self.issuer)
        Member.objects.filter(pk=self.member.pk).update(
            invite_as_user_key_expire=timezone.now() - datetime.timedelta(seconds=1)
        )
        self.assertIsNone(Member.for_login_key(self.member.invite_as_user_key))
        r = self.client.get(self.REGISTER, {"key": self.member.invite_as_user_key})
        self.assertEqual(r.status_code, 404)

    def test_a_key_without_an_expiry_is_refused(self):
        # Keys issued before keys expired.
        Member.objects.filter(pk=self.member.pk).update(invite_as_user_key="alt")
        self.assertIsNone(Member.for_login_key("alt"))

    def test_unknown_and_empty_keys_are_refused(self):
        self.assertIsNone(Member.for_login_key(""))
        self.assertIsNone(Member.for_login_key("unbekannt"))

    def test_an_invitation_does_not_become_a_reset(self):
        # Linked behind `save`'s back: the key is still bound to no account.
        self.member.invite_as_user(self.issuer)
        other = User.objects.create_user("spaeter", password="secret")
        Member.objects.filter(pk=self.member.pk).update(user=other)
        self.assertIsNone(Member.for_login_key(self.member.invite_as_user_key))
        r = self.client.get(self.REGISTER, {"key": self.member.invite_as_user_key})
        self.assertEqual(r.status_code, 404)

    def test_changing_the_email_or_the_account_clears_the_key(self):
        for change in (
            {"email": "anders@{}".format(DOMAIN)},
            {"user": User.objects.create_user("anders", password="secret")},
        ):
            with self.subTest(change=sorted(change)):
                member = Member.objects.get(pk=self.member.pk)
                member.invite_as_user(self.issuer)
                for field, value in change.items():
                    setattr(member, field, value)
                member.save()
                member.refresh_from_db()
                self.assertEqual(member.invite_as_user_key, "")
                self.assertIsNone(member.invite_as_user_key_expire)
                member.user = None
                member.email = "neu@{}".format(DOMAIN)
                member.save()

    def test_unlinking_clears_a_reset_key(self):
        self.linked.request_password_reset(self.issuer)
        self.linked.user = None
        self.linked.save()
        self.linked.refresh_from_db()
        self.assertEqual(self.linked.invite_as_user_key, "")

    def test_a_reset_key_does_not_outlive_its_account(self):
        # Deleting the account unlinks it without `save`; the key must not
        # turn into an invitation for a new account.
        self.linked.request_password_reset(self.issuer)
        key = self.linked.invite_as_user_key
        self.account.delete()
        self.linked.refresh_from_db()
        self.assertIsNone(self.linked.user)
        self.assertIsNone(Member.for_login_key(key))

    def test_a_key_dies_when_the_member_gains_rights(self):
        # Rights come through M2M changes, which never run `Member.save`.
        group = Group.objects.create(name="Gemsen")
        gains = (
            lambda: group.leiters.add(self.member),
            lambda: PermissionMember.objects.create(member=self.member).view_members.add(
                self.linked
            ),
        )
        for gain in gains:
            with self.subTest(gain=gains.index(gain)):
                group.leiters.clear()
                PermissionMember.objects.filter(member=self.member).delete()
                self.member.invite_as_user(self.issuer)
                key = self.member.invite_as_user_key
                self.assertEqual(login_key_member(key), self.member)
                gain()
                self.assertIsNone(login_key_member(key))
                # The structural checks alone still pass; only the issuer fails.
                self.assertEqual(Member.for_login_key(key), self.member)

    def test_a_superusers_key_survives_new_rights(self):
        superuser = User.objects.create_superuser("root", password="secret")
        self.member.invite_as_user(superuser)
        Group.objects.create(name="Gemsen").leiters.add(self.member)
        self.assertEqual(login_key_member(self.member.invite_as_user_key), self.member)

    def test_a_reset_on_ones_own_behalf_survives_ones_rights(self):
        Group.objects.create(name="Gemsen").leiters.add(self.linked)
        self.linked.request_password_reset(self.account)
        self.assertEqual(login_key_member(self.linked.invite_as_user_key), self.linked)

    def test_a_key_needs_an_active_issuer(self):
        for issuer in (None, User.objects.create_user("weg", password="secret", is_active=False)):
            with self.subTest(issuer=issuer):
                self.member.invite_as_user(issuer)
                self.assertIsNone(login_key_member(self.member.invite_as_user_key))

    def test_a_key_dies_with_its_issuer(self):
        self.member.invite_as_user(self.issuer)
        self.issuer.delete()
        self.member.refresh_from_db()
        self.assertIsNone(login_key_member(self.member.invite_as_user_key))

    def test_the_register_endpoint_refuses_a_key_after_new_rights(self):
        self.member.invite_as_user(self.issuer)
        Group.objects.create(name="Gemsen").leiters.add(self.member)
        r = self.client.get(self.REGISTER, {"key": self.member.invite_as_user_key})
        self.assertEqual(r.status_code, 404)
        r = self.client.get(reverse("logindata:register"), {"key": self.member.invite_as_user_key})
        self.assertTemplateUsed(r, "logindata/register_failed.html")

    def test_a_partial_save_of_the_email_clears_the_key_too(self):
        self.member.invite_as_user(self.issuer)
        self.member.email = "anders@{}".format(DOMAIN)
        self.member.save(update_fields=["email"])
        self.member.refresh_from_db()
        self.assertEqual(self.member.invite_as_user_key, "")

    def test_other_changes_keep_the_key(self):
        self.member.invite_as_user(self.issuer)
        key = self.member.invite_as_user_key
        self.member.prename = "Anders"
        self.member.save()
        self.assertEqual(Member.for_login_key(key), self.member)


class EchoTestCase(TestCase):
    """The echo flows never touch the addresses that login and echo mails go to."""

    @classmethod
    def setUpTestData(cls):
        cls.account, cls.member = linked_member("leiterin")
        Group.objects.create(name="Gemsen").leiters.add(cls.member)
        cls.member.birth_date = datetime.date(2005, 4, 3)
        cls.member.save()
        cls.key = cls.member.generate_echo_key()

    def assertAddressesKept(self):
        self.member.refresh_from_db()
        self.assertEqual(self.member.email, "leiterin@{}".format(DOMAIN))
        self.assertEqual(self.member.alternative_email, "leiterin@elsewhere.example")

    def test_the_echo_form_keeps_the_addresses(self):
        data = dict(
            ECHO_DATA,
            email="mine@{}".format(DOMAIN),
            alternative_email="mine@else.example",
            key=self.key,
            password=self.member.echo_password,
            save="",
        )
        data.update(EMERGENCY_CONTACT_DATA)
        self.client.post(reverse("members:echo"), data=data)
        self.member.refresh_from_db()
        self.assertTrue(self.member.echoed)
        self.assertAddressesKept()

    def test_the_echo_api_keeps_the_addresses(self):
        r = self.client.post(
            "/api/members/public/echo/{}".format(self.key),
            data={
                "password": self.member.echo_password,
                "prename": "Leiterin",
                "lastname": "Konto",
                "gender": DIVERSE,
                "email": "mine@{}".format(DOMAIN),
                "alternative_email": "mine@else.example",
                "emergency_contacts": [
                    {"prename": "Anna", "lastname": "Contact", "phone_number": "+49 1", "email": ""}
                ],
            },
            content_type="application/json",
        )
        self.assertEqual(r.status_code, 200, r.content)
        self.assertAddressesKept()
