"""Steuerbote computes and checks bei Ist-Versteuerung and books nothing: the setup, the posting of an invoice and of the
Payment Entry that moves its tax, and Berechnen leave every GL Entry, Payment Entry and Journal Entry of the company as
it was, apart from the two vouchers the test posts itself. The move from the account not yet due to the due one is the
bookkeeping's, in the Payment Entry (DATEV Dok.-Nr. 1080673). The company, its customer and every amount are
invented."""

import frappe
from frappe.tests import IntegrationTestCase

from steuerbote.steuerbote import setup
from steuerbote.tests import helpers
from steuerbote.ustva import LATEST_YEAR

IGNORE_TEST_RECORD_DEPENDENCIES = ["Account", "Company", "DocType"]

COMPANY = "Steuerbote Test Ist-Bucht-Nichts GmbH"
ABBR = "STIN"
CUSTOMER = "Steuerbote Ist-Bucht-Nichts Kunde"
YEAR = 2026
VOUCHERS = ("GL Entry", "Payment Entry", "Journal Entry")


class TestIstBooksNothing(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.accounts = helpers.make_ist_company(COMPANY, ABBR)
		if not frappe.db.exists("Customer", CUSTOMER):
			helpers.make_customer(CUSTOMER, "Germany")
		helpers.ensure_fiscal_year(COMPANY, f"{YEAR}-01-01")
		frappe.cache.delete_value("fiscal_years")

	def setUp(self):
		frappe.db.savepoint("ist_books_nothing_test")
		self.addCleanup(frappe.db.rollback, save_point="ist_books_nothing_test")
		self.enterContext(helpers.ist_year(COMPANY, YEAR))
		self.enterContext(helpers.ist_year(COMPANY, LATEST_YEAR))

	def books(self) -> dict[str, list[tuple]]:
		"""Each GL Entry, Payment Entry and Journal Entry of the company with the time of its last change."""
		return {
			doctype: [
				tuple(row.values())
				for row in frappe.get_all(
					doctype, filters={"company": COMPANY}, fields=["name", "modified"], order_by="name"
				)
			]
			for doctype in VOUCHERS
		}

	def test_setup_payment_and_berechnen_book_nothing(self):
		before = self.books()
		setup.set_up(COMPANY)
		self.assertEqual(self.books(), before)
		settings = frappe.get_doc("VAT Return Settings", COMPANY)
		settings.append("period_rules", {"year": YEAR, "rhythm": "monthly", "valid_from_month": 1})
		settings.update(
			{
				"state": "Bayern",
				"tax_number": "123/456/78901",
				"street": "Hauptstraße 1",
				"postal_code": "80331",
				"city": "München",
			}
		)
		settings.save()
		if not frappe.db.exists("VAT Return Mapping", COMPANY):
			helpers.make_mapping(COMPANY)
		self.assertEqual(frappe.db.get_value("VAT Return Mapping", COMPANY, "taxation"), "Ist")
		helpers.post_ist_sales_invoice(
			COMPANY, self.accounts, "RE-IN-1", CUSTOMER, f"{YEAR}-03-02", [("8400", "1000", "1766", "190")]
		)
		helpers.post_ist_payment_entry(
			COMPANY,
			self.accounts,
			"ZE-IN-1",
			CUSTOMER,
			f"{YEAR}-03-20",
			[("RE-IN-1", "1190")],
			[("RE-IN-1", "1766", "1776", "190")],
		)
		posted = self.books()
		self.assertEqual(len(posted["GL Entry"]), 3 + 6)
		self.assertEqual([row[0] for row in posted["Payment Entry"]], ["ZE-IN-1"])
		doc = frappe.get_doc(
			{
				"doctype": "VAT Return",
				"company": COMPANY,
				"year": YEAR,
				"rhythm": "monthly",
				"period_index": 3,
			}
		).insert()
		doc.calculate()
		doc.reload()
		self.assertEqual((doc.taxation, [row.payment for row in doc.receipts]), ("Ist", ["ZE-IN-1"]))
		self.assertEqual(self.books(), posted)
