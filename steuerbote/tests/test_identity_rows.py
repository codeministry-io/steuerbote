"""The rows of officers, shareholders and Betriebsstätten that ERP-Germany's range functions return in the order of
their first day: a message names a row by what it is, never by a number the company's form may show in another
order."""

from datetime import date
from unittest import TestCase

from steuerbote.steuerbote import company_identity


class TestRowLabels(TestCase):
	def test_a_row_is_named_by_its_name_and_first_day(self):
		rows = company_identity._labelled(
			[
				{"shareholder_name": "Max Mustermann", "from_date": date(2020, 1, 1)},
				{"shareholder_name": "Erika Beispiel", "from_date": date(2024, 7, 1)},
			],
			"shareholder_name",
		)
		self.assertEqual(
			[row.row_label for row in rows],
			["„Max Mustermann“ from 2020-01-01", "„Erika Beispiel“ from 2024-07-01"],
		)
		self.assertEqual(rows[0].shareholder_name, "Max Mustermann")

	def test_a_row_without_a_first_day_still_has_its_name(self):
		(row,) = company_identity._labelled(
			[{"municipality": "Musterstadt", "from_date": None}], "municipality"
		)
		self.assertEqual(row.row_label, "„Musterstadt“")
