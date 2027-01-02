"""The Umsatzsteuererklärung of a year under Soll after a year bei Ist: its lines take the invoices of the year before
with their payment (§ 20 Satz 3 UStG, UStAE 13.6 Abs. 3), beside the revenue of the year, as its Voranmeldungen do. The
company, its customer and every amount are invented."""

from decimal import Decimal

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import flt

from steuerbote import ustjahr_sources
from steuerbote.tests import helpers

IGNORE_TEST_RECORD_DEPENDENCIES = ["Account", "Annual VAT Return", "Company", "DocType", "VAT Return"]

DOCTYPE = "Annual VAT Return"
COMPANY = "Steuerbote Test Jahr nach Ist GmbH"
CUSTOMER = "Steuerbote Jahr nach Ist Kunde"
IST_YEAR = 2025
YEAR = 2026
SALES_19, TAX_19 = "E3003303", "E3003304"


def money(value) -> Decimal:
	return Decimal(str(flt(value, 2))).quantize(Decimal("0.01"))


class TestAfterIstYear(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.accounts = helpers.make_ist_company(COMPANY, "STJN")
		if not frappe.db.exists("Customer", CUSTOMER):
			helpers.make_customer(CUSTOMER, "Germany")
		for year in (IST_YEAR, YEAR):
			helpers.ensure_fiscal_year(COMPANY, f"{year}-06-30")
		frappe.cache.delete_value("fiscal_years")
		if not frappe.db.exists("VAT Return Settings", COMPANY):
			helpers.make_settings(COMPANY, [(IST_YEAR, "quarterly", 1)])
		if not frappe.db.exists("VAT Return Mapping", COMPANY):
			helpers.make_mapping(COMPANY)

	def setUp(self):
		super().setUp()
		frappe.db.savepoint("after_ist_year_test")
		self.addCleanup(frappe.db.rollback, save_point="after_ist_year_test")

	def test_the_payment_of_an_invoice_of_the_year_bei_ist_feeds_the_lines_of_the_year(self):
		self.enterContext(helpers.ist_year(COMPANY, IST_YEAR))
		for name, day, net, account, tax in (
			("RE-JN-1", f"{IST_YEAR}-12-10", "1000", "1766", "190"),
			("RE-JN-2", f"{YEAR}-03-10", "500", "1776", "95"),
		):
			helpers.post_ist_sales_invoice(
				COMPANY, self.accounts, name, CUSTOMER, day, [("8400", net, account, tax)]
			)
		helpers.post_ist_payment_entry(
			COMPANY,
			self.accounts,
			"ZE-JN-1",
			CUSTOMER,
			f"{YEAR}-02-05",
			[("RE-JN-1", "1190")],
			[("RE-JN-1", "1766", "1776", "190")],
		)
		doc = frappe.get_doc({"doctype": DOCTYPE, "company": COMPANY, "year": YEAR}).insert()
		doc.calculate()
		doc.reload()
		self.assertEqual(doc.taxation, "Soll")
		self.assertEqual(
			{row.feldkennung: money(row.form_amount) for row in doc.lines},
			{SALES_19: money(1500), TAX_19: money(285)},
		)
		self.assertEqual([row.text for row in doc.findings if row.code == "SB-IST-FALL"], [])
		mapping = ustjahr_sources.annual_split(COMPANY, YEAR).mapping
		change = ustjahr_sources.not_due_change(COMPANY, YEAR, mapping)
		self.assertEqual((change.accounts, change.change), (("1766", "1761"), money(-190)))

	def test_a_company_under_soll_alone_names_no_change_of_accounts_not_yet_due(self):
		mapping = ustjahr_sources.annual_split(COMPANY, YEAR).mapping
		self.assertIsNone(mapping.ist_invoices)
		self.assertIsNone(ustjahr_sources.not_due_change(COMPANY, YEAR, mapping))
