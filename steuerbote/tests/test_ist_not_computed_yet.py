"""A mapping bei Ist before every reader computes with it: what does not read the payments yet refuses it with a message
that names the reason, instead of failing in the core or reporting amounts of Soll."""

import frappe
from frappe.tests import IntegrationTestCase

from steuerbote.steuerbote.report.ustva_kennzahlen.ustva_kennzahlen import execute
from steuerbote.tests import helpers
from steuerbote.ustva import LATEST_YEAR

COMPANY = "Steuerbote Test Ist Noch Nicht GmbH"
REFUSED = "vereinnahmten Entgelten|received consideration"


class IntegrationTestIstNotComputedYet(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		helpers.make_ist_company(COMPANY, "STBNN")
		if not frappe.db.exists("VAT Return Settings", COMPANY):
			helpers.ensure_fiscal_year(COMPANY, "2026-12-31")
			helpers.make_settings(COMPANY, [(LATEST_YEAR, "monthly", 1)])

	def setUp(self):
		super().setUp()
		frappe.delete_doc_if_exists("VAT Return Mapping", COMPANY, force=True)
		year = helpers.ist_year(COMPANY, LATEST_YEAR)
		year.__enter__()
		self.addCleanup(year.__exit__, None, None, None)
		mapping = frappe.get_doc({"doctype": "VAT Return Mapping", "company": COMPANY, "chart": "SKR03"})
		mapping.load_defaults()
		mapping.insert()
		self.assertEqual(mapping.taxation, "Ist")

	def test_the_report_refuses_the_mapping(self):
		with self.assertRaisesRegex(frappe.ValidationError, REFUSED):
			execute({"company": COMPANY, "year": LATEST_YEAR, "rhythm": "monthly", "period_index": 1})

	def test_the_umsatzsteuererklaerung_refuses_the_mapping(self):
		annual = frappe.get_doc({"doctype": "Annual VAT Return", "company": COMPANY, "year": 2026}).insert()
		with self.assertRaisesRegex(frappe.ValidationError, REFUSED):
			annual.calculate()
