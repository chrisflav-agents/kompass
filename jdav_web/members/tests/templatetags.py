from datetime import date
from datetime import datetime

from django.test import TestCase
from members.templatetags.overview_extras import blToColor
from members.templatetags.overview_extras import render_bool
from members.templatetags.tex_extras import add
from members.templatetags.tex_extras import date_short
from members.templatetags.tex_extras import date_vs
from members.templatetags.tex_extras import esc_lines
from members.templatetags.tex_extras import index
from members.templatetags.tex_extras import plus
from members.templatetags.tex_extras import time_short


class TexExtrasTestCase(TestCase):
    """Input/output rows for the small pure functions behind the LaTeX templates."""

    def test_functions(self):
        test_date = date(2024, 3, 15)
        test_datetime = datetime(2024, 3, 15, 14, 30)
        test_list = ["a", "b", "c"]
        cases = [
            (index, (test_list, 1), "b"),
            (index, (test_list, 5), ""),
            (index, (123, 1), ""),
            (esc_lines, ("Seile & Gurte\nKnoten_kunde\r\n100%",),
             "Seile \\& Gurte\\par Knoten\\_kunde\\par 100\\%"),
            (date_short, (test_date,), "15.03.24"),
            (date_vs, (test_date,), "15.03."),
            (time_short, (test_datetime,), "14:30"),
            (add, (test_date, 5), date(2024, 3, 20)),
            (add, (test_date, None), test_date),
            (plus, (10, 5), 15),
            (plus, (10, None), 10),
        ]
        for function, args, expected in cases:
            with self.subTest(function=function.__name__, args=args):
                self.assertEqual(function(*args), expected)


class OverviewExtrasTestCase(TestCase):
    def test_blToColor(self):
        for value, color in [(True, "green"), (False, "red")]:
            with self.subTest(value=value):
                self.assertEqual(blToColor(value), color)

    def test_render_bool_non_boolean_value(self):
        with self.assertRaises(ValueError):
            render_bool("not_a_boolean")

    def test_render_bool(self):
        for value, hexcolor, icon in [(True, "#bcd386", "icon-tick"), (False, "#dba4a4", "icon-cross")]:
            with self.subTest(value=value):
                result = render_bool(value)
                self.assertIn(hexcolor, result)
                self.assertIn(icon, result)
