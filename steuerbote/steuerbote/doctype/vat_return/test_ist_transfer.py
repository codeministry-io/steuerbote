"""The Payment Entry that moves the tax of the Sales Invoices it pays, bei Ist and under Soll.

Bei Ist-Versteuerung the tax of an invoice stays on the account not yet due until its payment, and the Payment Entry
moves it per invoice and rate to the due account of its pair, two rows of its table of taxes, charge type Actual and
not included in the paid amount, Deduct on the account not yet due and Add on the due one (SKR03 1766 and 1776, 1761
and 1771; DATEV Dok.-Nr. 1080673 and 1034841). Berechnen reads it as the receipt of the invoice it pays (§ 13 Abs. 1
Nr. 1 Buchst. b UStG): no advance, no hint UMSATZ-OHNE-ERLOESKONTO, no deviation of the Verprobung per invoice and no
watched account that holds the return. Under Soll the same Payment Entry is read as before: tax on a due account
without revenue, which is an advance whose base its lines tell (§ 13 Abs. 1 Nr. 1 Buchst. a Satz 4 UStG) and else a
deviation of the Verprobung that names it; the receivable of 1,190 euros tells no base of 1,000 euros, so it is the
deviation. The companies, their customer and every amount are invented."""

from decimal import Decimal

import frappe
from frappe.tests import IntegrationTestCase

from steuerbote.tests import helpers
from steuerbote.ustva import LATEST_YEAR

IGNORE_TEST_RECORD_DEPENDENCIES = ["Account", "Company", "DocType"]

IST = "Steuerbote Test Ist-Umbuchung GmbH"
SOLL = "Steuerbote Test Soll-Umbuchung GmbH"
CUSTOMER = "Steuerbote Umbuchung Kunde"
YEAR = 2026
WITHOUT_REVENUE = "UMSATZ-OHNE-ERLOESKONTO"


def money(value) -> Decimal:
	return Decimal(str(value or 0)).quantize(Decimal("0.01"))


class TestIstTransfer(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.accounts = {
			IST: helpers.make_ist_company(IST, "STIU"),
			SOLL: helpers.make_ist_company(SOLL, "STSU"),
		}
		if not frappe.db.exists("Customer", CUSTOMER):
			helpers.make_customer(CUSTOMER, "Germany")
		for company in (IST, SOLL):
			if not frappe.db.exists("VAT Return Settings", company):
				helpers.make_settings(
					company,
					[(YEAR, "monthly", 1)],
					street="Hauptstraße 1",
					postal_code="80331",
					city="München",
				)
			helpers.ensure_fiscal_year(company, f"{YEAR}-01-01")
		if not frappe.db.exists("VAT Return Mapping", IST):
			with helpers.ist_year(IST, LATEST_YEAR):
				helpers.make_mapping(IST)
		if not frappe.db.exists("VAT Return Mapping", SOLL):
			helpers.make_mapping(SOLL)
		frappe.cache.delete_value("fiscal_years")

	def setUp(self):
		frappe.db.savepoint("ist_transfer_test")
		self.addCleanup(frappe.db.rollback, save_point="ist_transfer_test")
		self.enterContext(helpers.ist_year(IST, YEAR))

	def invoice(self, company: str, name: str, day: str, items: list[tuple[str, str, str, str]]) -> str:
		return helpers.post_ist_sales_invoice(company, self.accounts[company], name, CUSTOMER, day, items)

	def payment(
		self,
		company: str,
		name: str,
		day: str,
		allocations: list[tuple[str, str]],
		moves: list[tuple[str, str, str, str]],
	) -> str:
		return helpers.post_ist_payment_entry(
			company, self.accounts[company], name, CUSTOMER, day, allocations, moves
		)

	def calculated(self, company: str, month: int):
		doc = frappe.get_doc(
			{
				"doctype": "VAT Return",
				"company": company,
				"year": YEAR,
				"rhythm": "monthly",
				"period_index": month,
			}
		).insert()
		doc.calculate()
		doc.reload()
		return doc

	def reported(self, doc) -> dict[str, tuple[Decimal, Decimal]]:
		return {row.kennzahl: (money(row.reported), money(row.tax)) for row in doc.kennzahlen}

	def moves(self, doc) -> list[tuple]:
		return [
			(
				receipt.payment_type,
				receipt.payment,
				receipt.invoice,
				money(receipt.rate),
				money(receipt.expected_transfer),
				money(receipt.booked_transfer),
				money(receipt.difference),
			)
			for receipt in doc.receipts
		]

	def assert_receipt(self, doc) -> None:
		"""The Payment Entry is the receipt: no advance and its hint, no deviation, no watched account, ready."""
		self.assertEqual(doc.taxation, "Ist")
		self.assertEqual([row.code for row in doc.hints if row.code == WITHOUT_REVENUE], [])
		self.assertEqual([(row.check_label, row.voucher_no) for row in doc.deviations], [])
		self.assertTrue(all(check.passed for check in doc.checks), doc.checks)
		self.assertEqual([row.account for row in doc.unmapped], [])
		self.assertEqual((doc.ready, doc.status), (1, "Bereit"))

	def test_a_full_payment_is_the_receipt_of_the_invoice(self):
		self.invoice(IST, "RE-IU-1", f"{YEAR}-06-03", [("8400", "1000", "1766", "190")])
		self.payment(
			IST, "ZE-IU-1", f"{YEAR}-06-24", [("RE-IU-1", "1190")], [("RE-IU-1", "1766", "1776", "190")]
		)
		doc = self.calculated(IST, 6)
		self.assertEqual(self.reported(doc), {"81": (money(1000), money(190)), "83": (money(190), money(0))})
		self.assertEqual(
			self.moves(doc),
			[("Payment Entry", "ZE-IU-1", "RE-IU-1", money(19), money(190), money(190), money(0))],
		)
		self.assert_receipt(doc)

	def test_a_part_payment_is_the_receipt_of_its_share(self):
		"""595 euros of an invoice of 1,190 euros move 95 euros of its tax (§ 13 Abs. 1 Nr. 1 Buchst. b UStG)."""
		self.invoice(IST, "RE-IU-2", f"{YEAR}-07-02", [("8400", "1000", "1766", "190")])
		self.payment(
			IST, "ZE-IU-2", f"{YEAR}-08-14", [("RE-IU-2", "595")], [("RE-IU-2", "1766", "1776", "95")]
		)
		doc = self.calculated(IST, 8)
		self.assertEqual(self.reported(doc), {"81": (money(500), money(95)), "83": (money(95), money(0))})
		self.assertEqual(
			self.moves(doc),
			[("Payment Entry", "ZE-IU-2", "RE-IU-2", money(19), money(95), money(95), money(0))],
		)
		self.assert_receipt(doc)

	def test_a_payment_of_two_invoices_moves_the_tax_of_each_on_the_pair_of_its_rate(self):
		self.invoice(IST, "RE-IU-3", f"{YEAR}-09-01", [("8400", "1000", "1766", "190")])
		self.invoice(IST, "RE-IU-4", f"{YEAR}-09-02", [("8300", "500", "1761", "35")])
		self.payment(
			IST,
			"ZE-IU-3",
			f"{YEAR}-09-21",
			[("RE-IU-3", "1190"), ("RE-IU-4", "535")],
			[("RE-IU-3", "1766", "1776", "190"), ("RE-IU-4", "1761", "1771", "35")],
		)
		doc = self.calculated(IST, 9)
		self.assertEqual(
			self.reported(doc),
			{
				"81": (money(1000), money(190)),
				"86": (money(500), money(35)),
				"83": (money(225), money(0)),
			},
		)
		self.assertEqual(
			self.moves(doc),
			[
				("Payment Entry", "ZE-IU-3", "RE-IU-3", money(19), money(190), money(190), money(0)),
				("Payment Entry", "ZE-IU-3", "RE-IU-4", money(7), money(35), money(35), money(0)),
			],
		)
		self.assert_receipt(doc)

	def test_under_soll_the_same_payment_is_read_as_before(self):
		"""The invoice books its tax on 1766, which a mapping for Soll does not check, so it is a deviation of its
		own; the payment books 190 euros on 1776 without revenue and without lines that tell its base."""
		self.invoice(SOLL, "RE-SU-1", f"{YEAR}-06-03", [("8400", "1000", "1766", "190")])
		self.payment(
			SOLL, "ZE-SU-1", f"{YEAR}-06-24", [("RE-SU-1", "1190")], [("RE-SU-1", "1766", "1776", "190")]
		)
		doc = self.calculated(SOLL, 6)
		self.assertEqual((doc.taxation, doc.receipts), ("Soll", []))
		self.assertEqual(self.reported(doc), {"81": (money(1000), money(190)), "83": (money(190), money(0))})
		self.assertEqual(
			[(row.check_label, row.voucher_type, row.voucher_no) for row in doc.deviations],
			[
				("Umsatzsteuer 19 %", "Sales Invoice", "RE-SU-1"),
				("Umsatzsteuer 19 %", "Payment Entry", "ZE-SU-1"),
			],
		)
		self.assertEqual([row.code for row in doc.hints if row.code == WITHOUT_REVENUE], [])
		self.assertEqual((doc.ready, doc.status), (0, "Berechnet"))
