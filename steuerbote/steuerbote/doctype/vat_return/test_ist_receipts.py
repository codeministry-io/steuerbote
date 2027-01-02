"""A VAT Return of a month bei Ist-Versteuerung (a year made Ist by helpers.ist_year): Berechnen files in Kz 81 the
Entgelt received, derived from the tax a Payment Entry moved from the account not yet due to the due one (§ 13 Abs. 1
Nr. 1 Buchst. b UStG, DATEV Dok.-Nr. 1080673), lists each payment with its move in the table Zahlungen, holds the
return back from „Bereit“ for a move one cent off, and files a return that is not ready with remarks only, as under
Soll. The company, its customer and every amount are invented."""

from decimal import Decimal

import frappe
from frappe.tests import IntegrationTestCase

from steuerbote.tests import helpers
from steuerbote.ustva import LATEST_YEAR

IGNORE_TEST_RECORD_DEPENDENCIES = ["Account", "Company", "DocType"]

COMPANY = "Steuerbote Test Ist-Voranmeldung GmbH"
ABBR = "STIV"
CUSTOMER = "Steuerbote Ist-Voranmeldung Kunde"
YEAR = 2026
MEIN_ELSTER = "mein_elster"


def money(value) -> Decimal:
	return Decimal(str(value or 0)).quantize(Decimal("0.01"))


class TestIstReceipts(IntegrationTestCase):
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
		frappe.db.savepoint("ist_receipts_test")
		self.addCleanup(frappe.db.rollback, save_point="ist_receipts_test")
		self.enterContext(helpers.ist_year(COMPANY, YEAR))

	def invoice(self, name: str, day: str, net: str, tax: str) -> str:
		return helpers.post_ist_sales_invoice(
			COMPANY, self.accounts, name, CUSTOMER, day, [("8400", net, "1766", tax)]
		)

	def payment(self, name: str, day: str, invoice: str, amount: str, moved: str) -> str:
		return helpers.post_ist_payment_entry(
			COMPANY,
			self.accounts,
			name,
			CUSTOMER,
			day,
			[(invoice, amount)],
			[(invoice, "1766", "1776", moved)],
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

	def kennzahl(self, doc, number: str):
		return next(row for row in doc.kennzahlen if row.kennzahl == number)

	def test_a_month_bei_ist_files_the_entgelt_received_and_lists_the_payments(self):
		"""An invoice of 1,000 euros and 190 euros of tax in January, paid with 595 euros in February: February files
		Kz 81 of 500 euros, the tax 95 euros moved; January, without a payment, files none."""
		self.invoice("RE-IV-1", f"{YEAR}-01-12", "1000", "190")
		self.payment("ZE-IV-1", f"{YEAR}-02-05", "RE-IV-1", "595", "95")
		january = self.calculated(1)
		self.assertEqual(january.taxation, "Ist")
		self.assertNotIn("81", [row.kennzahl for row in january.kennzahlen])
		self.assertEqual(january.receipts, [])
		february = self.calculated(2)
		self.assertEqual(february.taxation, "Ist")
		row = self.kennzahl(february, "81")
		self.assertEqual((money(row.reported), money(row.tax)), (money(500), money(95)))
		self.assertEqual(
			[
				(
					receipt.payment,
					receipt.invoice,
					money(receipt.rate),
					money(receipt.expected_transfer),
					money(receipt.booked_transfer),
					money(receipt.derived_base),
					money(receipt.received_base),
					money(receipt.difference),
				)
				for receipt in february.receipts
			],
			[("ZE-IV-1", "RE-IV-1", money(19), money(95), money(95), money(500), money(500), money(0))],
		)
		self.assertTrue(all(check.passed for check in february.checks), february.checks)
		self.assertEqual((february.ready, february.status), (1, "Bereit"))

	def test_a_move_one_cent_off_holds_the_return_back_from_bereit(self):
		"""The move is compared without tolerance, whatever the tolerance per voucher of the settings is. The payment
		settles the invoice, so the cent not moved also stays on the account not yet due of an invoice no longer open,
		and the comparison with the open items names the invoice."""
		self.invoice("RE-IV-2", f"{YEAR}-03-10", "1000", "190")
		self.payment("ZE-IV-2", f"{YEAR}-03-20", "RE-IV-2", "1190", "189.99")
		doc = self.calculated(3)
		(receipt,) = doc.receipts
		self.assertEqual(
			(money(receipt.expected_transfer), money(receipt.booked_transfer)), (money(190), money("189.99"))
		)
		failed = [check for check in doc.checks if not check.passed]
		self.assertEqual(
			[check.label for check in failed],
			["Umbuchung 19 %", "Nicht fällige Umsatzsteuer 19 % gegen offene Posten"],
		)
		self.assertEqual(
			[(row.check_label, row.voucher_type, row.voucher_no) for row in doc.deviations],
			[
				("Umbuchung 19 %", "Payment Entry", "ZE-IV-2"),
				("Nicht fällige Umsatzsteuer 19 % gegen offene Posten", "Sales Invoice", "RE-IV-2"),
			],
		)
		self.assertEqual((doc.ready, doc.status), (0, "Berechnet"))

	def test_a_return_bei_ist_that_is_not_ready_is_filed_with_remarks_only(self):
		self.invoice("RE-IV-3", f"{YEAR}-04-10", "1000", "190")
		self.payment("ZE-IV-3", f"{YEAR}-04-20", "RE-IV-3", "1190", "189.99")
		doc = self.calculated(4)
		with self.assertRaisesRegex(frappe.ValidationError, "The return is not ready"):
			doc.mark_filed_outside(filed_via=MEIN_ELSTER)
		doc = frappe.get_doc("VAT Return", doc.name)
		doc.remarks = "Umbuchung um einen Cent zu niedrig, berichtigt im Mai"
		doc.save()
		doc.mark_filed_outside(filed_via=MEIN_ELSTER)
		self.assertEqual(
			frappe.db.get_value("VAT Return", doc.name, ["docstatus", "status"]), (1, "Abgegeben")
		)

	def test_a_save_keeps_the_taxation_and_the_payments_berechnen_found(self):
		"""Frappe keeps no read-only field from a save through its API: a return sent back as Soll and without its
		payments stays as Berechnen found it."""
		self.invoice("RE-IV-4", f"{YEAR}-05-10", "1000", "190")
		self.payment("ZE-IV-4", f"{YEAR}-05-20", "RE-IV-4", "1190", "190")
		doc = self.calculated(5)
		doc.taxation = "Soll"
		doc.set("receipts", [])
		doc.save()
		doc.reload()
		self.assertEqual(doc.taxation, "Ist")
		self.assertEqual([(row.payment, row.invoice) for row in doc.receipts], [("ZE-IV-4", "RE-IV-4")])

	def test_the_fields_of_ist_are_hidden_under_soll(self):
		meta = frappe.get_meta("VAT Return")
		self.assertEqual(meta.get_field("taxation").depends_on, 'eval:doc.taxation == "Ist"')
		self.assertEqual(meta.get_field("receipts").depends_on, 'eval:doc.taxation == "Ist"')

	def test_the_table_of_payments_names_each_payment_with_its_voucher_type(self):
		"""A payment is a Payment Entry or a Journal Entry on the invoice, so the table links it by its type, as the
		table of deviations links its vouchers; the invoice too, so the test records of a VAT Return do not follow a
		link to the Sales Invoice into DocTypes of other apps."""
		meta = frappe.get_meta("VAT Return Receipt")
		self.assertEqual(
			(meta.get_field("payment_type").fieldtype, meta.get_field("payment_type").options),
			("Link", "DocType"),
		)
		self.assertEqual(
			(meta.get_field("payment").fieldtype, meta.get_field("payment").options),
			("Dynamic Link", "payment_type"),
		)
		self.assertEqual(
			(meta.get_field("invoice").fieldtype, meta.get_field("invoice").options),
			("Dynamic Link", "invoice_type"),
		)
