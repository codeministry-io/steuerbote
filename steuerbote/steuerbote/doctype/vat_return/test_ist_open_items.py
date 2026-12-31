"""The open items of a VAT Return bei Ist-Versteuerung: at the end of the period Berechnen compares the balance of the
account not yet due with the tax not yet due of the Sales Invoices open on that day, without tolerance (the tax stays
on „Umsatzsteuer nicht fällig“ until the payment, DATEV Dok.-Nr. 1080673). A difference is a deviation that holds the
return back from „Bereit“ and names the invoice it hangs on, a settled invoice with a rest on the account not yet due
too, down to one cent; a month without an error has no finding. The company, its customer and every amount are
invented."""

from decimal import Decimal

import frappe
from frappe.tests import IntegrationTestCase

from steuerbote.tests import helpers
from steuerbote.ustva import LATEST_YEAR

IGNORE_TEST_RECORD_DEPENDENCIES = ["Account", "Company", "DocType"]

COMPANY = "Steuerbote Test Ist-Postenabgleich GmbH"
ABBR = "STIA"
CUSTOMER = "Steuerbote Ist-Postenabgleich Kunde"
YEAR = 2026
OPEN_ITEMS = "Nicht fällige Umsatzsteuer 19 % gegen offene Posten"
MOVE = "Umbuchung 19 %"


def money(value) -> Decimal:
	return Decimal(str(value or 0)).quantize(Decimal("0.01"))


class TestIstOpenItems(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.accounts = helpers.make_ist_company(COMPANY, ABBR)
		if not frappe.db.exists("Customer", CUSTOMER):
			helpers.make_customer(CUSTOMER, "Germany")
		if not frappe.db.exists("VAT Return Settings", COMPANY):
			helpers.make_settings(
				COMPANY, [(YEAR, "monthly", 1)], street="Hauptstraße 1", postal_code="80331", city="München"
			)
		if not frappe.db.exists("VAT Return Mapping", COMPANY):
			with helpers.ist_year(COMPANY, LATEST_YEAR):
				helpers.make_mapping(COMPANY)
		helpers.ensure_fiscal_year(COMPANY, f"{YEAR}-01-01")
		frappe.cache.delete_value("fiscal_years")

	def setUp(self):
		frappe.db.savepoint("ist_open_items_test")
		self.addCleanup(frappe.db.rollback, save_point="ist_open_items_test")
		self.enterContext(helpers.ist_year(COMPANY, YEAR))

	def invoice(self, name: str, day: str, net: str, tax: str) -> str:
		return helpers.post_ist_sales_invoice(
			COMPANY, self.accounts, name, CUSTOMER, day, [("8400", net, "1766", tax)]
		)

	def payment(self, name: str, day: str, invoice: str, amount: str, moved: str | None) -> str:
		"""A Payment Entry of ``amount`` on the invoice that moves ``moved`` of its tax, or nothing for None."""
		return helpers.post_ist_payment_entry(
			COMPANY,
			self.accounts,
			name,
			CUSTOMER,
			day,
			[(invoice, amount)],
			[] if moved is None else [(invoice, "1766", "1776", moved)],
		)

	def calculated(self, month: int):
		doc = frappe.get_doc(
			{
				"doctype": "VAT Return",
				"company": COMPANY,
				"year": YEAR,
				"rhythm": "monthly",
				"period_index": month,
			}
		).insert()
		doc.calculate()
		doc.reload()
		return doc

	def check(self, doc, label: str = OPEN_ITEMS) -> tuple:
		row = next(row for row in doc.checks if row.label == label)
		return (money(row.computed_tax), money(row.booked_tax), money(row.difference), row.passed)

	def deviations(self, doc) -> list[tuple]:
		return [
			(
				row.check_label,
				row.voucher_type,
				row.voucher_no,
				money(row.computed_tax),
				money(row.booked_tax),
			)
			for row in doc.deviations
		]

	def test_a_payment_without_its_move_leaves_the_tax_of_the_settled_invoice_not_yet_due(self):
		"""The invoice is settled, so none of its tax is open any more, but the 190 euros stay on 1766."""
		self.invoice("RE-IA-1", f"{YEAR}-10-01", "1000", "190")
		self.payment("ZE-IA-1", f"{YEAR}-10-20", "RE-IA-1", "1190", None)
		doc = self.calculated(10)
		self.assertEqual(self.check(doc), (money(0), money(190), money(190), 0))
		self.assertIn((OPEN_ITEMS, "Sales Invoice", "RE-IA-1", money(0), money(190)), self.deviations(doc))
		self.assertIn((MOVE, "Payment Entry", "ZE-IA-1", money(190), money(0)), self.deviations(doc))
		self.assertEqual((doc.ready, doc.status), (0, "Berechnet"))

	def test_a_settled_invoice_with_a_rest_on_the_account_not_yet_due_is_named(self):
		"""Half paid in October with its share of the tax moved, settled in November with 90 of the 95 euros left."""
		self.invoice("RE-IA-2", f"{YEAR}-10-02", "1000", "190")
		self.payment("ZE-IA-2", f"{YEAR}-10-21", "RE-IA-2", "595", "95")
		self.payment("ZE-IA-3", f"{YEAR}-11-04", "RE-IA-2", "595", "90")
		october = self.calculated(10)
		self.assertEqual(self.check(october), (money(95), money(95), money(0), 1))
		november = self.calculated(11)
		self.assertEqual(self.check(november), (money(0), money(5), money(5), 0))
		self.assertEqual(
			self.deviations(november),
			[
				(MOVE, "Payment Entry", "ZE-IA-3", money(95), money(90)),
				(OPEN_ITEMS, "Sales Invoice", "RE-IA-2", money(0), money(5)),
			],
		)
		self.assertEqual((november.ready, november.status), (0, "Berechnet"))

	def test_a_rest_of_one_cent_is_a_deviation(self):
		self.invoice("RE-IA-4", f"{YEAR}-10-03", "1000", "190")
		self.payment("ZE-IA-4", f"{YEAR}-10-22", "RE-IA-4", "1190", "189.99")
		doc = self.calculated(10)
		self.assertEqual(self.check(doc), (money(0), money("0.01"), money("0.01"), 0))
		self.assertIn((OPEN_ITEMS, "Sales Invoice", "RE-IA-4", money(0), money("0.01")), self.deviations(doc))

	def test_the_same_month_without_an_error_has_no_finding(self):
		"""One invoice stays open with its 190 euros not yet due, the other is paid with its tax moved."""
		self.invoice("RE-IA-5", f"{YEAR}-10-04", "1000", "190")
		self.invoice("RE-IA-6", f"{YEAR}-10-05", "500", "95")
		self.payment("ZE-IA-6", f"{YEAR}-10-23", "RE-IA-6", "595", "95")
		doc = self.calculated(10)
		self.assertEqual(self.check(doc), (money(190), money(190), money(0), 1))
		self.assertEqual(self.check(doc, MOVE), (money(95), money(95), money(0), 1))
		self.assertEqual(self.deviations(doc), [])
		self.assertEqual((doc.ready, doc.status), (1, "Bereit"))
