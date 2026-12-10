"""The document routes' list authorisation, decided for a whole list in one query.

``members.api.documents`` used to authorise ``members.view_obj_member`` once
per member on a list, through ``Member.may_view``: some twenty queries a
member. It now asks the database once which of them the user may view. These
pin that the answer did not move — for every user and member of a matrix that
covers each way ``may_view`` grants, unconfirmed members included — and that
the documents cost the same however long their list is.
"""

import datetime
import itertools
import uuid
from io import BytesIO
from types import SimpleNamespace

import openpyxl
from contrib.testing import ApiTestMixin
from contrib.testing import body
from contrib.testing import fake_renderer
from contrib.testing import make_member_user
from django.contrib.auth.models import Permission
from django.contrib.auth.models import User
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from finance.models import Bill
from finance.models import Statement
from members.api.documents import _authorize_view_members
from members.models import ActivityCategory
from members.models import DIVERSE
from members.models import EmergencyContact
from members.models import Freizeit
from members.models import GEMEINSCHAFTS_TOUR
from members.models import Group
from members.models import LJPProposal
from members.models import Member
from members.models import MemberNoteList
from members.models import MemberUnconfirmedProxy
from members.models import NewMemberOnList
from members.models import PermissionGroup
from members.models import PermissionMember
from members.models.excursion import skills_of
from oauth2_provider.models import get_access_token_model

from .api import grant
from .api_queries import QueryCountMixin

AccessToken = get_access_token_model()


def a_member(name, confirmed=True, groups=()):
    member = Member.objects.create(
        prename=name,
        lastname="Liste",
        birth_date=datetime.date(2010, 1, 1),
        email="{}@localhost".format(name.lower()),
        gender=DIVERSE,
        confirmed=confirmed,
    )
    member.group.set(groups)
    return member


def old_check(user, members):
    """The check the routes made before: ``view_obj_member`` member by member."""
    return all(user.has_perm("members.view_obj_member", member) for member in members)


def new_check(user, members):
    try:
        _authorize_view_members(SimpleNamespace(user=user), (m.pk for m in members))
    except PermissionDenied:
        return False
    return True


class ListAuthorisationParityTestCase(TestCase):
    """``_authorize_view_members`` against the per-member loop, user by user."""

    @classmethod
    def setUpTestData(cls):
        mine, theirs, staff, other_staff = (
            Group.objects.create(name=name) for name in ("Mine", "Theirs", "Staff", "Staff 2")
        )
        cls.members = [
            a_member("Confirmed", groups=[mine]),
            a_member("Unconfirmed", confirmed=False, groups=[mine]),
            a_member("Elsewhere", groups=[theirs]),
            a_member("Pending", confirmed=False, groups=[theirs]),
            a_member("Named"),
            a_member("Unnamed", confirmed=False),
            a_member("Nobody"),
        ]
        confirmed, unconfirmed, elsewhere, pending, named, unnamed, _ = cls.members

        def member_user(name, groups=()):
            user, member = make_member_user(name)
            member.group.set(groups)
            return User.objects.get(pk=user.pk), member

        cls.users = {}
        cls.users["global"] = grant(make_member_user("global")[0], "view_global_member")
        cls.users["superuser"] = User.objects.create_superuser("root", password="secret")
        cls.users["no member"] = User.objects.create_user("bare", password="secret")
        cls.users["plain"], _ = member_user("plain")

        user, member = member_user("names")
        permissions = PermissionMember.objects.create(member=member)
        permissions.view_members.set([named, unnamed])
        cls.users["names members"] = user

        user, member = member_user("groups")
        permissions = PermissionMember.objects.create(member=member)
        permissions.view_groups.set([mine])
        cls.users["names a group"] = user

        user, member = member_user("lists", groups=[mine])
        permissions = PermissionMember.objects.create(member=member)
        permissions.list_members.set(cls.members)
        permissions.list_groups.set([mine, theirs])
        permissions.change_groups.set([theirs])
        cls.users["may list and change, not view"] = user

        PermissionGroup.objects.create(group=staff).view_members.set([named, unnamed, elsewhere])
        cls.users["group names members"], _ = member_user("staff", groups=[staff])

        PermissionGroup.objects.create(group=other_staff).view_groups.set([theirs])
        cls.users["group names a group"], _ = member_user("staff2", groups=[other_staff])

        user, member = member_user("both", groups=[staff])
        PermissionMember.objects.create(member=member).view_groups.set([mine])
        cls.users["both"] = user

        inactive, _ = member_user("inactive", groups=[other_staff])
        inactive.is_active = False
        inactive.save()
        cls.users["inactive"] = inactive

        # A member on the list themselves, which is always viewable.
        user, member = member_user("self")
        cls.users["on the list"] = user
        cls.members.append(member)

    def test_the_answer_is_the_loops_for_every_user_and_selection(self):
        selections = [
            subset for size in (0, 1, 2) for subset in itertools.combinations(self.members, size)
        ] + [tuple(self.members)]
        granted = 0
        for name, user in self.users.items():
            for selection in selections:
                expected = old_check(user, selection)
                with self.subTest(user=name, members=[m.prename for m in selection]):
                    self.assertEqual(new_check(user, selection), expected)
                granted += expected and len(selection) == 1
        # Not a matrix that says no to everyone: each single-member grant path
        # is exercised (about half of the user × member cells are granted).
        self.assertGreater(granted, 2 * len(self.members) + 10)

    def test_refused_as_the_permission_it_stands_for(self):
        with self.assertRaisesMessage(PermissionDenied, "members.view_obj_member"):
            _authorize_view_members(SimpleNamespace(user=self.users["plain"]), [self.members[0].pk])


class SkillsTestCase(TestCase):
    """``skills_of`` is ``get_skills`` for many members at once."""

    def test_same_as_one_by_one(self):
        climbing, hiking, _ = (
            ActivityCategory.objects.create(name=name, ljp_category="Klettern", description="")
            for name in ("Klettern", "Wandern", "Ski")
        )
        members = [a_member(name) for name in ("Anna", "Ben", "Cleo", "Dora")]
        content_type = ContentType.objects.get_for_model(Freizeit)
        past = timezone.now() - datetime.timedelta(days=30)
        future = timezone.now() + datetime.timedelta(days=30)
        trips = [
            (past, 2, [climbing], members[:3]),
            (past, 3, [climbing, hiking], members[1:3]),
            # On the list twice, counted twice.
            (past, 1, [hiking], [members[2], members[2]]),
            (past, 4, [], members[:2]),
            (future, 5, [climbing], members),
        ]
        for date, difficulty, activities, on_list in trips:
            trip = Freizeit.objects.create(
                name="Tour",
                place="Alpen",
                date=date,
                difficulty=difficulty,
                tour_type=GEMEINSCHAFTS_TOUR,
            )
            trip.activity.set(activities)
            for member in on_list:
                NewMemberOnList.objects.create(
                    member=member, content_type=content_type, object_id=trip.pk
                )
        with self.assertNumQueries(2):
            bulk = skills_of(members)
        self.assertEqual(bulk, {member.pk: member.get_skills() for member in members})
        self.assertEqual(bulk[members[2].pk], {"Klettern": 15, "Wandern": 15, "Ski": 0})
        self.assertEqual(bulk[members[3].pk], {"Klettern": 0, "Wandern": 0, "Ski": 0})


class DocumentQueryCountTestCase(ApiTestMixin, TestCase):
    """The list documents cost the same however many members are on the list.

    For a user who may view the members through a group's permissions, which
    is what made each of them cost some twenty queries.
    """

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.group = Group.objects.create(name="Gruppe")
        cls.user, cls.leader = make_member_user("leader")
        PermissionMember.objects.create(member=cls.leader).view_groups.set([cls.group])
        cls.excursion = Freizeit.objects.create(
            name="Seminar",
            place="Alpen",
            tour_type=GEMEINSCHAFTS_TOUR,
            kilometers_traveled=10,
            difficulty=1,
            date=timezone.now(),
            end=timezone.now() + datetime.timedelta(days=2),
        )
        cls.excursion.activity.add(
            ActivityCategory.objects.create(name="Klettern", ljp_category="Klettern")
        )
        cls.excursion.jugendleiter.add(cls.leader)
        LJPProposal.objects.create(
            excursion=cls.excursion,
            title="Kletterkurs",
            category=LJPProposal.LJP_EDUCATIONAL,
            goal=LJPProposal.LJP_PARTICIPATION,
        )
        statement = Statement.objects.create(
            short_description="Abrechnung", excursion=cls.excursion, created_by=cls.leader
        )
        Bill.objects.create(statement=statement, short_description="Hütte", amount=10)
        cls.notelist = MemberNoteList.objects.create(title="Liste")
        cls.lists = [cls.excursion, cls.notelist]
        cls.count = 0

    def add_members(self, n):
        for memberlist in self.lists:
            content_type = ContentType.objects.get_for_model(memberlist)
            for _ in range(n):
                self.count += 1
                member = a_member("M{}".format(self.count), groups=[self.group])
                NewMemberOnList.objects.create(
                    member=member, content_type=content_type, object_id=memberlist.pk
                )

    def auth(self):
        token = AccessToken.objects.create(
            user=self.user,
            application=self.application,
            token="tok-{}".format(uuid.uuid4().hex[:8]),
            expires=timezone.now() + datetime.timedelta(days=1),
            scope="read write kompass-api",
        )
        return {"HTTP_AUTHORIZATION": "Bearer {}".format(token.token)}

    def queries(self, url):
        headers = self.auth()
        with CaptureQueriesContext(connection) as ctx:
            r = self.client.post(url, **headers)
        self.assertEqual(r.status_code, 200, body(r))
        return len(ctx.captured_queries)

    def assertConstant(self, url):
        """``url`` costs the same with 8 and with 24 members on the list.

        At least 8: the rules settle a statement differently below that many
        participants, which reads the excursion's youth leaders more often.
        """
        self.add_members(8)
        self.queries(url)
        few = self.queries(url)
        self.add_members(16)
        many = self.queries(url)
        self.assertEqual(few, many, "{} queries with 8 members, {} with 24".format(few, many))

    def excursion_url(self, document):
        return "/api/members/documents/excursions/{}/{}".format(self.excursion.pk, document)

    @fake_renderer()
    def test_crisis_intervention_list(self):
        self.assertConstant(self.excursion_url("crisis-intervention-list"))

    @fake_renderer()
    def test_notes_list(self):
        self.assertConstant(self.excursion_url("notes-list"))

    @fake_renderer()
    def test_seminar_report_costs(self):
        self.assertConstant(self.excursion_url("seminar-report-costs"))

    @fake_renderer()
    def test_ljp_proofs(self):
        self.assertConstant(self.excursion_url("ljp-proofs"))

    @fake_renderer()
    def test_note_list_summary(self):
        self.assertConstant("/api/members/documents/note-lists/{}/summary".format(self.notelist.pk))

    def test_refused_when_one_member_is_not_viewable(self):
        self.add_members(3)
        content_type = ContentType.objects.get_for_model(Freizeit)
        NewMemberOnList.objects.create(
            member=a_member("Fremd"), content_type=content_type, object_id=self.excursion.pk
        )
        r = self.client.post(self.excursion_url("notes-list"), **self.auth())
        self.assertEqual(r.status_code, 403)


URL = "/api/members/documents/groups/overview"


class GroupOverviewQueryCountTestCase(QueryCountMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        user, _ = make_member_user("viewer")
        cls.user = grant(user, "view_group")

    def make_groups(self, n):
        for _ in range(n):
            group = self.make_group()
            group.show_website = True
            group.save()
            leader = self.make_member("yl")
            members = [leader, self.make_member(), self.make_member()]
            for member in members:
                member.group.add(group)
            group.leiters.add(leader, self.make_member("ext"))

    def export(self):
        headers = self.auth(self.user)
        with CaptureQueriesContext(connection) as ctx:
            r = self.client.post(URL, **headers)
        self.assertEqual(r.status_code, 200, body(r))
        sheet = openpyxl.load_workbook(BytesIO(r.getvalue())).active
        rows = [
            [cell.value for cell in row]
            for row in sheet.iter_rows(min_row=3, max_col=7)
            if row[0].value
        ]
        return len(ctx.captured_queries), rows

    def test_query_count_does_not_grow_with_groups(self):
        self.make_groups(3)
        self.export()
        few, _ = self.export()
        self.make_groups(6)
        many, rows = self.export()
        self.assertEqual(few, many)
        rows = [row for row in rows if row[0].startswith("Gruppe ")]
        self.assertEqual(len(rows), 9)
        for name, _wd, _times, _years, tn, yl, leaders in rows:
            with self.subTest(group=name):
                # Two members and one leader in the group, a second leader outside it.
                self.assertEqual((tn, yl), (2, 1))
                self.assertEqual(len(leaders.split(", ")), 2)


GLOBAL_PERMS = [
    "members.view_global_member",
    "members.change_global_member",
    "members.delete_global_member",
    "members.may_manage_all_registrations",
    "members.view_global_freizeit",
    "members.change_global_freizeit",
    "members.delete_global_freizeit",
    "finance.view_global_statement",
    "finance.change_global_statement",
]


class GlobalPermissionFirstTestCase(QueryCountMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.office_user, _ = make_member_user("office")
        for perm in GLOBAL_PERMS:
            app_label, codename = perm.split(".")
            self.office_user.user_permissions.add(
                Permission.objects.get(content_type__app_label=app_label, codename=codename)
            )
        self.leader_user, self.leader = make_member_user("leader")
        self.member = self.make_member()
        self.member.group.set([self.make_group() for _ in range(3)])
        self.registration = self.make_member("reg")
        self.registration.confirmed = False
        self.registration.save()
        self.contact = EmergencyContact.objects.create(
            member=self.member, prename="Not", lastname="Fall", email="nf@example.org"
        )
        groups = [self.make_group() for _ in range(3)]
        for group in groups:
            group.leiters.add(self.make_member())
        self.excursion = self.make_excursion(
            participants=[self.member], leaders=[self.leader], groups=groups
        )
        self.entry = NewMemberOnList.objects.get(
            content_type=ContentType.objects.get_for_model(Freizeit), object_id=self.excursion.pk
        )
        self.statement = Statement.objects.create(
            short_description="Abrechnung", explanation="", excursion=self.excursion
        )
        self.checks = [
            ("members.view_obj_member", self.member),
            ("members.change_obj_member", self.member),
            ("members.delete_obj_member", self.member),
            ("members.view_obj_emergencycontact", self.contact),
            ("members.change_obj_emergencycontact", self.contact),
            ("members.view_obj_memberunconfirmedproxy", self.registration_proxy()),
            ("members.view_obj_freizeit", self.excursion),
            ("members.change_obj_freizeit", self.excursion),
            ("members.delete_obj_freizeit", self.excursion),
            ("members.view_obj_newmemberonlist", self.excursion),
            ("finance.view_obj_statement", self.statement),
            ("finance.change_obj_statement", self.statement),
        ]

    def registration_proxy(self):
        return MemberUnconfirmedProxy.objects.get(pk=self.registration.pk)

    def test_global_permission_needs_no_object_queries(self):
        user = User.objects.get(pk=self.office_user.pk)
        # Fill the permission cache, as the first check of a request does.
        self.assertTrue(user.has_perm("members.view_global_member"))
        for perm, obj in self.checks:
            with self.subTest(perm=perm):
                with CaptureQueriesContext(connection) as ctx:
                    self.assertTrue(user.has_perm(perm, obj))
                self.assertEqual(len(ctx.captured_queries), 0, ctx.captured_queries)

    def test_object_predicates_still_decide_without_global_permission(self):
        user = User.objects.get(pk=self.leader_user.pk)
        self.assertTrue(user.has_perm("members.view_obj_freizeit", self.excursion))
        self.assertTrue(user.has_perm("members.change_obj_freizeit", self.excursion))
        self.assertTrue(user.has_perm("members.view_obj_newmemberonlist", self.excursion))
        self.assertTrue(user.has_perm("finance.view_obj_statement", self.statement))
        self.assertTrue(user.has_perm("members.view_obj_member", self.leader))
        self.assertFalse(user.has_perm("members.view_obj_member", self.member))
        self.assertFalse(user.has_perm("members.view_obj_emergencycontact", self.contact))
        self.assertFalse(
            user.has_perm("members.view_obj_memberunconfirmedproxy", self.registration_proxy())
        )
