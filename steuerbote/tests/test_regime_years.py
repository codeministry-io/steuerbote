"""The step Fristen und Erinnerung of Steuerbote einrichten names every year of filings whose tax regime is unknown,
as a company moved from Steuerbote 0.16.3 has them where the old settings held no Kleinunternehmer status."""

from unittest.mock import patch

from frappe.tests import IntegrationTestCase

from steuerbote.steuerbote.deadlines import years_without_regime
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
