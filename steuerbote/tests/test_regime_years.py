"""The step Fristen und Erinnerung of Steuerbote einrichten names every year of filings whose tax regime is unknown,
as a company moved from Steuerbote 0.16.3 has them where the old settings held no Kleinunternehmer status."""

from datetime import date
from unittest.mock import patch

from frappe.tests import IntegrationTestCase

from steuerbote.steuerbote import company_identity
from steuerbote.steuerbote.deadlines import (
	EMAIL_LANGUAGE,
	REGIME_UNKNOWN,
	regime_gap_note,
	regime_gap_texts,
	regime_gaps,
	years_without_regime,
)
from steuerbote.tests.helpers import make_company, make_settings, regime_rows, set_identity

COMPANY = "Steuerbote Test Besteuerung Jahre GmbH"
ERIC_CHECK = "steuerbote.steuerbote.doctype.vat_return.transmission_adapter.steuernummer_valid"


class IntegrationTestRegimeYears(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_company(COMPANY, "STRJ")
		with patch(ERIC_CHECK, return_value=None):
			make_settings(COMPANY, [(2025, "quarterly", 1)])

	def test_names_each_year_from_the_first_rule_whose_regime_is_unknown(self):
		self.assertEqual(years_without_regime(COMPANY, 2027), [])
		self.addCleanup(set_identity, COMPANY, tax_regimes=regime_rows())
		set_identity(COMPANY, tax_regimes=regime_rows(first=2027, last=2027))
		self.assertEqual(years_without_regime(COMPANY, 2028), [2025, 2026, 2028])

	def test_names_the_current_year_without_any_filing(self):
		self.addCleanup(set_identity, COMPANY, tax_regimes=regime_rows())
		set_identity(COMPANY, tax_regimes=[])
		self.assertEqual(years_without_regime(COMPANY, 2025), [2025])

	def test_names_the_next_year_from_1_november_with_the_day_from_which_nothing_is_recorded(self):
		"""Rows end with 2026, as the move writes them: the gap of 2027 shows from 1 November 2026 on, with 1 January
		2027 as the day to enter a row from, and the reminder says the same; no status is assumed."""
		self.addCleanup(set_identity, COMPANY, tax_regimes=regime_rows())
		set_identity(COMPANY, tax_regimes=regime_rows(last=2026))
		self.assertEqual(regime_gaps(COMPANY, date(2026, 10, 31)), [])
		self.assertEqual(regime_gaps(COMPANY, date(2026, 11, 1)), [(2027, date(2027, 1, 1))])
		self.assertEqual(regime_gaps(COMPANY, date(2027, 1, 2)), [(2027, date(2027, 1, 1))])
		(text,) = regime_gap_texts(COMPANY, date(2026, 12, 1), EMAIL_LANGUAGE)
		self.assertIn("2027", text)
		self.assertIn("01.01.2027", text)

	def test_a_regime_from_july_without_a_date_of_establishment_asks_for_that_date(self):
		"""A row from 1 January would state a regime for days before the company may have existed."""
		self.addCleanup(set_identity, COMPANY, tax_regimes=regime_rows())
		row = regime_rows(first=2027, last=2027)[0] | {"from_date": "2027-07-01"}
		set_identity(COMPANY, tax_regimes=[row])
		self.assertEqual(
			regime_gap_note(COMPANY, 2027, date(2027, 1, 1), str),
			(company_identity.REGIME_BEFORE_FIRST_ROW, (COMPANY, 2027, "2027-07-01")),
		)
		set_identity(COMPANY, tax_regimes=regime_rows(first=2027, last=2027))
		self.assertEqual(
			regime_gap_note(COMPANY, 2028, date(2028, 1, 1), str),
			(REGIME_UNKNOWN, (COMPANY, 2028, "2028-01-01")),
		)
