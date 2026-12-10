"""End-to-end tests for the members document-generation API.

Each generator endpoint is checked for the permission gate the admin enforces
(``403`` for an unauthorized user, success for an authorized one) and, where the
artifact can be produced with pure-Python tooling, for the correct
``Content-Type``. Generators that shell out to ``pdflatex`` / ``pandoc`` guard
the heavy generation path with :func:`unittest.skipUnless` so the suite still
runs (and still verifies the gate) on hosts without those binaries installed.

Mirrors the OAuth2 bearer / ``grant`` fixtures of ``members/tests/api.py``.
"""

import datetime
import shutil
import zipfile
from functools import partial
from io import BytesIO
from unittest import skipUnless

from contrib.testing import ApiTestMixin
from contrib.testing import assert_discarded
from contrib.testing import fake_renderer
from contrib.testing import grant_permissions
from contrib.testing import isolated_subtest
from contrib.testing import make_member_user
from contrib.testing import spy_render_dirs
from django.contrib.contenttypes.models import ContentType
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.utils import timezone
from finance.models import Bill
from finance.models import Statement
from members.models import Freizeit
from members.models import GEMEINSCHAFTS_TOUR
from members.models import Group
from members.models import LJPProposal
from members.models import MemberNoteList
from members.models import NewMemberOnList
from pypdf import PdfReader

HAS_PDFLATEX = shutil.which("pdflatex") is not None
HAS_PANDOC = shutil.which("pandoc") is not None
# Smallest thing pypdf will open; the SJR application merges the proof in.
PDF_BYTES = (
    b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
    b"2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
    b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 595 842]>>endobj\n"
    b"trailer<</Root 1 0 R>>\n"
)


grant = partial(grant_permissions, app_label="members")


class MembersDocumentsApiTestCase(ApiTestMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        # A plain member with no permissions and no relation to the fixtures.
        cls.owner_user, cls.owner = make_member_user("owner")
        # The member placed on every list; the owner may not view them.
        cls.other_user, cls.other = make_member_user("other")
        # Global-view user: may view every member and every group.
        cls.viewer_user, cls.viewer = make_member_user("viewer")
        cls.viewer_user = grant(cls.viewer_user, "view_global_member", "view_group")
        cls.group = Group.objects.create(name="Alpenfuechse", year_from=2010, year_to=2015)

    # --- helpers ----------------------------------------------------------

    def make_excursion(self, name="Seminar"):
        excursion = Freizeit.objects.create(
            name=name,
            place="Alpen",
            tour_type=GEMEINSCHAFTS_TOUR,
            kilometers_traveled=10,
            difficulty=1,
        )
        content_type = ContentType.objects.get_for_model(Freizeit)
        NewMemberOnList.objects.create(
            member=self.other, content_type=content_type, object_id=excursion.pk
        )
        return excursion

    def make_notelist(self, title="Liste"):
        notelist = MemberNoteList.objects.create(title=title)
        content_type = ContentType.objects.get_for_model(MemberNoteList)
        NewMemberOnList.objects.create(
            member=self.other, content_type=content_type, object_id=notelist.pk
        )
        return notelist

    def _seminar_excursion(self, name="Seminar"):
        """An excursion with the LJP proposal the seminar documents require."""
        excursion = self.make_excursion(name)
        excursion.date = timezone.now()
        excursion.end = timezone.now() + datetime.timedelta(days=1)
        excursion.save()
        excursion.jugendleiter.add(self.viewer)
        LJPProposal.objects.create(
            excursion=excursion,
            title="Kletterkurs",
            category=LJPProposal.LJP_EDUCATIONAL,
            goal=LJPProposal.LJP_PARTICIPATION,
        )
        return excursion

    def _adhoc_payload(self, member):
        return {
            "activity": "Klettern",
            "place": "Halle",
            "start_date": "2026-07-12",
            "end_date": "2026-07-12",
            "description": "Ad-hoc",
            "member_ids": [member.pk],
        }

    # --- every generator's permission gate ---------------------------------
    #
    # One table for all twelve routes: an unauthorized user (no permission at
    # all) is refused with 403 before any generation is attempted.

    def test_every_generator_requires_its_permission(self):
        # (method, path under /api/members/documents/, fixture it needs, data)
        cases = [
            ("post", "groups/overview", None, None),
            ("post", "groups/checklist", None, None),
            ("post", "excursions/{}/crisis-intervention-list", "excursion", None),
            ("post", "excursions/{}/notes-list", "excursion", None),
            ("post", "note-lists/{}/summary", "notelist", None),
            ("post", "crisis-intervention-list", None, self._adhoc_payload(self.other)),
            ("post", "excursions/{}/seminar-vbk", "excursion", None),
            ("post", "excursions/{}/seminar-report-docx", "excursion", None),
            ("post", "excursions/{}/seminar-report-costs", "excursion", None),
            ("post", "excursions/{}/ljp-proofs", "excursion", None),
            ("post", "excursions/{}/sjr-application", "excursion", {"bill_id": None}),
            ("get", "excursions/{}/sjr-application/invoices", "excursion", None),
        ]
        for method, path, fixture, data in cases:
            with isolated_subtest(self, case=path):
                if fixture == "excursion":
                    path = path.format(self.make_excursion().pk)
                elif fixture == "notelist":
                    path = path.format(self.make_notelist().pk)
                r = self.call(
                    method, "/api/members/documents/" + path, user=self.owner_user, data=data
                )
                self.assertStatus(r, 403)

    # --- ad-hoc crisis intervention list: finer-grained gate ---------------

    def post_adhoc_crisis_list(self, user, payload):
        return self.call(
            "post", "/api/members/documents/crisis-intervention-list", user=user, data=payload
        )

    def test_adhoc_crisis_list_needs_the_right_to_create_excursions(self):
        # The admin offered it with add_global_freizeit, the guard of the
        # create_excursion capability; viewing every member is not enough.
        r = self.post_adhoc_crisis_list(self.viewer_user, self._adhoc_payload(self.other))
        self.assertStatus(r, 403)

    def test_adhoc_crisis_list_needs_the_members_too(self):
        # Creating excursions does not open the members' emergency data.
        user = grant(self.owner_user, "add_global_freizeit")
        r = self.post_adhoc_crisis_list(user, self._adhoc_payload(self.other))
        self.assertStatus(r, 403)

    def test_adhoc_crisis_list_empty_selection_rejected(self):
        payload = self._adhoc_payload(self.other)
        payload["member_ids"] = []
        user = grant(self.viewer_user, "add_global_freizeit")
        self.assertStatus(self.post_adhoc_crisis_list(user, payload), 422)

    # Compiled for real in members.tests.basic.PDFTestCase.
    @fake_renderer()
    def test_adhoc_crisis_list_allowed(self):
        user = grant(self.viewer_user, "add_global_freizeit")
        r = self.post_adhoc_crisis_list(user, self._adhoc_payload(self.other))
        self.assertStatus(r, 200)
        self.assertEqual(r["Content-Type"], "application/pdf")

    # --- pure-python / pdflatex generators that only need the gate ---------

    def test_group_checklist_refused_without_public_groups(self):
        """No group flagged ``show_website`` means nothing to typeset.

        pdflatex answers such a document with "No pages of output", exits 0 and
        leaves a zero-byte PDF behind, which the route used to serve as a 200 —
        the browser then saved a file it could not open.
        """
        r = self.call("post", "/api/members/documents/groups/checklist", user=self.viewer_user)
        self.assertStatus(r, 422)
        self.assertTrue(r.json()["detail"])

    def test_group_overview_allowed_with_permission(self):
        spy, created = spy_render_dirs("members.excel.new_render_dir")
        with spy:
            r = self.call("post", "/api/members/documents/groups/overview", user=self.viewer_user)
        self.assertStatus(r, 200)
        self.assertEqual(r["Content-Type"], "application/xlsx")
        self.assertTrue(r.getvalue())
        # Written apart from any other request's, and deleted once served.
        assert_discarded(self, created)

    @skipUnless(HAS_PDFLATEX, "pdflatex not available")
    def test_group_checklist_allowed_with_permission(self):
        self.group.show_website = True
        self.group.save()
        self.other.group.add(self.group)
        r = self.call("post", "/api/members/documents/groups/checklist", user=self.viewer_user)
        self.assertStatus(r, 200)
        self.assertEqual(r["Content-Type"], "application/pdf")
        # A status code says nothing about the file: check it really is a PDF
        # and that it carries the page the group should have produced.
        content = r.getvalue()
        self.assertTrue(content.startswith(b"%PDF"), content[:64])
        self.assertGreaterEqual(len(PdfReader(BytesIO(content)).pages), 1)

    # Compiled for real in members.tests.basic.PDFTestCase.
    @fake_renderer()
    def test_excursion_crisis_list_allowed(self):
        excursion = self.make_excursion()
        r = self.call(
            "post",
            "/api/members/documents/excursions/{}/crisis-intervention-list".format(excursion.pk),
            user=self.viewer_user,
        )
        self.assertStatus(r, 200)
        self.assertEqual(r["Content-Type"], "application/pdf")

    # Compiled for real in members.tests.basic.PDFTestCase.
    @fake_renderer()
    def test_excursion_notes_list_allowed(self):
        excursion = self.make_excursion()
        r = self.call(
            "post",
            "/api/members/documents/excursions/{}/notes-list".format(excursion.pk),
            user=self.viewer_user,
        )
        self.assertStatus(r, 200)
        self.assertEqual(r["Content-Type"], "application/pdf")

    @skipUnless(HAS_PDFLATEX, "pdflatex not available")
    def test_note_list_summary_allowed(self):
        notelist = self.make_notelist()
        r = self.call(
            "post",
            "/api/members/documents/note-lists/{}/summary".format(notelist.pk),
            user=self.viewer_user,
        )
        self.assertStatus(r, 200)
        self.assertEqual(r["Content-Type"], "application/pdf")

    # --- LJP / seminar documents (require an LJP proposal) ----------------
    #
    # The member gate runs before the LJP-proposal guard (checked above), so
    # an authorized user hitting an excursion without a proposal gets 422
    # without invoking pdflatex/pandoc. One table for all four routes.

    def test_requires_an_ljp_proposal(self):
        for name, slug in [
            ("seminar vbk", "seminar-vbk"),
            ("seminar report docx", "seminar-report-docx"),
            ("seminar report costs", "seminar-report-costs"),
            ("ljp proofs", "ljp-proofs"),
        ]:
            with isolated_subtest(self, case=name):
                excursion = self.make_excursion()
                url = "/api/members/documents/excursions/{}/{}".format(excursion.pk, slug)
                self.assertStatus(self.call("post", url, user=self.viewer_user), 422)

    # --- the generators themselves ----------------------------------------
    #
    # The cases above stop at the permission and the "no LJP proposal" guards.
    # These run the generators, which is where the template context is actually
    # exercised — a missing field there is a 500 no guard would catch.

    def test_seminar_vbk_allowed(self):
        excursion = self._seminar_excursion()
        spy, created = spy_render_dirs("members.excel.new_render_dir")
        with spy:
            r = self.call(
                "post",
                "/api/members/documents/excursions/{}/seminar-vbk".format(excursion.pk),
                user=self.viewer_user,
            )
        self.assertStatus(r, 200)
        self.assertEqual(r["Content-Type"], "application/xlsx")
        self.assertTrue(r.getvalue())
        assert_discarded(self, created)

    @skipUnless(HAS_PANDOC, "pandoc not available")
    def test_seminar_report_docx_allowed(self):
        excursion = self._seminar_excursion()
        r = self.call(
            "post",
            "/api/members/documents/excursions/{}/seminar-report-docx".format(excursion.pk),
            user=self.viewer_user,
        )
        self.assertStatus(r, 200)

    @skipUnless(HAS_PANDOC, "pandoc not available")
    def test_seminar_report_docx_methods_and_goals(self):
        """Filled sections reach the Word document, empty ones are left out."""
        excursion = self._seminar_excursion()
        proposal = excursion.ljpproposal
        proposal.methods = "Vormachen und Ueben"
        proposal.alpine_goals = "Sicher sichern"
        proposal.save()
        r = self.call(
            "post",
            "/api/members/documents/excursions/{}/seminar-report-docx".format(excursion.pk),
            user=self.viewer_user,
        )
        self.assertStatus(r, 200)
        with zipfile.ZipFile(BytesIO(r.getvalue())) as docx:
            document = docx.read("word/document.xml").decode()
        self.assertIn("Methoden", document)
        self.assertIn("Vormachen und Ueben", document)
        self.assertIn("Alpinsportliche Ziele", document)
        self.assertIn("Sicher sichern", document)
        self.assertNotIn("Pädagogische Ziele", document)

    # Compiled for real in members.tests.basic.PDFTestCase.
    @fake_renderer()
    def test_seminar_report_costs_allowed(self):
        excursion = self._seminar_excursion()
        r = self.call(
            "post",
            "/api/members/documents/excursions/{}/seminar-report-costs".format(excursion.pk),
            user=self.viewer_user,
        )
        self.assertStatus(r, 200)
        self.assertEqual(r["Content-Type"], "application/pdf")

    def test_ljp_proofs_without_a_statement_rejected(self):
        # Past the LJP-proposal guard there is a second precondition: the proofs
        # are the statement's bills, so without one there is nothing to collect.
        excursion = self._seminar_excursion()
        r = self.call(
            "post",
            "/api/members/documents/excursions/{}/ljp-proofs".format(excursion.pk),
            user=self.viewer_user,
        )
        self.assertStatus(r, 422)

    @skipUnless(HAS_PDFLATEX, "pdflatex not available")
    def test_ljp_proofs_allowed(self):
        excursion = self._seminar_excursion()
        statement = Statement.objects.create(
            short_description="Abrechnung", explanation="", excursion=excursion
        )
        Bill.objects.create(
            statement=statement,
            short_description="Hütte",
            amount=10,
            proof=SimpleUploadedFile("beleg.pdf", PDF_BYTES, content_type="application/pdf"),
        )
        r = self.call(
            "post",
            "/api/members/documents/excursions/{}/ljp-proofs".format(excursion.pk),
            user=self.viewer_user,
        )
        self.assertStatus(r, 200)
        self.assertEqual(r["Content-Type"], "application/pdf")

    def test_sjr_application_allowed(self):
        excursion = self._seminar_excursion()
        r = self.call(
            "post",
            "/api/members/documents/excursions/{}/sjr-application".format(excursion.pk),
            user=self.viewer_user,
            data={"bill_id": None},
        )
        self.assertStatus(r, 200)
        self.assertEqual(r["Content-Type"], "application/pdf")

    def test_sjr_application_with_a_selected_invoice(self):
        excursion = self._seminar_excursion()
        statement = Statement.objects.create(
            short_description="Abrechnung", explanation="", excursion=excursion
        )
        bill = Bill.objects.create(
            statement=statement,
            short_description="Hütte",
            amount=10,
            proof=SimpleUploadedFile("beleg.pdf", PDF_BYTES, content_type="application/pdf"),
        )
        r = self.call(
            "post",
            "/api/members/documents/excursions/{}/sjr-application".format(excursion.pk),
            user=self.viewer_user,
            data={"bill_id": bill.pk},
        )
        self.assertStatus(r, 200)

    def test_sjr_application_rejects_a_bill_from_another_excursion(self):
        excursion = self._seminar_excursion()
        other = Statement.objects.create(short_description="Fremd", explanation="")
        bill = Bill.objects.create(
            statement=other,
            short_description="Fremd",
            amount=10,
            proof=SimpleUploadedFile("beleg.pdf", PDF_BYTES, content_type="application/pdf"),
        )
        r = self.call(
            "post",
            "/api/members/documents/excursions/{}/sjr-application".format(excursion.pk),
            user=self.viewer_user,
            data={"bill_id": bill.pk},
        )
        self.assertStatus(r, 422)

    def test_sjr_application_rejects_a_bill_without_a_proof(self):
        excursion = self._seminar_excursion()
        statement = Statement.objects.create(
            short_description="Abrechnung", explanation="", excursion=excursion
        )
        bill = Bill.objects.create(statement=statement, short_description="Ohne Beleg", amount=10)
        r = self.call(
            "post",
            "/api/members/documents/excursions/{}/sjr-application".format(excursion.pk),
            user=self.viewer_user,
            data={"bill_id": bill.pk},
        )
        self.assertStatus(r, 422)

    def test_sjr_invoices_are_the_bills_with_a_proof(self):
        excursion = self.make_excursion()
        url = "/api/members/documents/excursions/{}/sjr-application/invoices".format(excursion.pk)
        r = self.call("get", url, user=self.viewer_user)
        self.assertStatus(r, 200)
        self.assertEqual(r.json(), [])
        statement = Statement.objects.create(
            short_description="Abrechnung", explanation="", excursion=excursion
        )
        bill = Bill.objects.create(
            statement=statement,
            short_description="Hütte",
            explanation="Zwei Nächte",
            amount=10,
            proof=SimpleUploadedFile("beleg.pdf", PDF_BYTES, content_type="application/pdf"),
        )
        Bill.objects.create(statement=statement, short_description="Ohne Beleg", amount=5)
        r = self.call("get", url, user=self.viewer_user)
        self.assertStatus(r, 200)
        self.assertEqual(r.json(), [{"id": bill.pk, "label": "Hütte: Zwei Nächte (10.00€)"}])
