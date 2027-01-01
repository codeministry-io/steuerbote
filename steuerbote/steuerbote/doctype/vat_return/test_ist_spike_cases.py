"""The cases bei Ist-Versteuerung that trial bookings in ERPNext 16 showed beside the move in the Payment Entry, one
voucher each, as ERPNext leaves it: Berechnen names the case by its number with the voucher as an error that holds the
return back from „Bereit“ (steuerbote/ustva/receipts.py, cases 13 to 24). A Payment Entry cancelled in another period
than its posting date is named in every return not yet filed whose period holds the payment or the cancellation. An
invoice whose revenue feeds only Kz 41, 44, 49, 42 or 21 is no case: paid in the next month, it is reported in the
period it has under Soll (§ 18b Satz 1 bis 3 UStG). The companies, customers and every amount are invented."""

from decimal import Decimal

import frappe
from frappe.tests import IntegrationTestCase

from steuerbote.tests import helpers
from steuerbote.tests.late_documents import filed_return
from steuerbote.ustva import LATEST_YEAR, Period

IGNORE_TEST_RECORD_DEPENDENCIES = ["Account", "Company", "DocType"]

COMPANY = "Steuerbote Test Ist-Buchungsfälle GmbH"
ABBR = "STIS"
CUSTOMER = "Steuerbote Ist-Buchungsfälle Kunde"
EU_CUSTOMER = "Steuerbote Ist-Buchungsfälle EU-Kunde"
YEAR = 2026
IST_CASE = "IST-FALL-OFFEN"
# The revenue of the turnover that does not hang on the payment, by number: name, Kennzahl. 8355 has no default and
# gets a rule of its own for Kz 49.
NOT_ON_THE_PAYMENT = {
	"8125": ("Steuerfreie innergemeinschaftliche Lieferungen", "41"),
	"8135": ("Lieferungen neuer Fahrzeuge an Abnehmer mit USt-IdNr.", "44"),
	"8355": ("Lieferungen neuer Fahrzeuge an Abnehmer ohne USt-IdNr.", "49"),
	"8130": ("Lieferungen des ersten Abnehmers im Dreiecksgeschäft", "42"),
	"8336": ("Sonstige Leistungen EU", "21"),
}


class TestIstSpikeCases(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.accounts = helpers.make_ist_company(COMPANY, ABBR)
		for number, (name, _kennzahl) in NOT_ON_THE_PAYMENT.items():
			cls.accounts[number] = frappe.db.get_value(
				"Account", {"company": COMPANY, "account_number": number}
			) or helpers.make_account(COMPANY, number, name, "Income")
		for customer, country in ((CUSTOMER, "Germany"), (EU_CUSTOMER, "Austria")):
			if not frappe.db.exists("Customer", customer):
				helpers.make_customer(customer, country)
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
		frappe.db.savepoint("ist_spike_cases_test")
		self.addCleanup(frappe.db.rollback, save_point="ist_spike_cases_test")
		self.enterContext(helpers.ist_year(COMPANY, YEAR))

	def invoice(self, name: str, day: str, *items, **fields) -> str:
		return helpers.post_ist_sales_invoice(
			COMPANY, self.accounts, name, CUSTOMER, day, items or [("8400", "1000", "1766", "190")], **fields
		)

	def payment(self, name: str, day: str, allocations, moves=(), **fields) -> str:
		return helpers.post_ist_payment_entry(
			COMPANY, self.accounts, name, CUSTOMER, day, allocations, moves, **fields
		)

	def full_payment(self, name: str, day: str, invoice: str) -> str:
		return self.payment(name, day, [(invoice, "1190")], [(invoice, "1766", "1776", "190")])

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

	def cases(self, doc) -> list[tuple[str, str, str]]:
		"""The cases the return names: number, voucher type and voucher."""
		return [
			(row.text.split(",", 1)[0], row.voucher_type, row.voucher_no)
			for row in doc.hints
			if row.code == IST_CASE
		]

	def assert_case(self, number: int, voucher_type: str, voucher_no: str, month: int = 6) -> None:
		doc = self.calculated(month)
		self.assertEqual(self.cases(doc).count((f"Fall {number}", voucher_type, voucher_no)), 1, doc.hints)
		self.assertEqual({row.severity for row in doc.hints if row.code == IST_CASE}, {"Fehler"})
		self.assertEqual((doc.ready, doc.status), (0, "Berechnet"))

	def test_case_13_a_part_payment_of_an_invoice_of_two_rates(self):
		self.invoice(
			"RE-IS-13", f"{YEAR}-06-01", ("8400", "1000", "1766", "190"), ("8300", "500", "1761", "35")
		)
		self.payment(
			"ZE-IS-13", f"{YEAR}-06-20", [("RE-IS-13", "1000")], [("RE-IS-13", "1766", "1776", "95")]
		)
		self.assert_case(13, "Payment Entry", "ZE-IS-13")

	def test_case_14_is_retired_a_part_payment_moves_its_tax_share_rounded(self):
		"""100 euros of an invoice at 19 % hold a tax share of 15.966… euros (DATEV Dok.-Nr. 1080673), moved rounded to
		cents half up (keine Primärquelle; Annahme des Betreibers, vorläufig); 500 euros move 79.83, and the 590 euros
		that settle the invoice the rest, 94.20. No case holds the return, and both checks pass."""
		self.invoice("RE-IS-14", f"{YEAR}-06-01")
		for name, day, amount, moved in (
			("ZE-IS-14", "06-10", "100", "15.97"),
			("ZE-IS-14-2", "06-15", "500", "79.83"),
			("ZE-IS-14-3", "06-20", "590", "94.20"),
		):
			self.payment(name, f"{YEAR}-{day}", [("RE-IS-14", amount)], [("RE-IS-14", "1766", "1776", moved)])
		doc = self.calculated(6)
		self.assertEqual([case for case in self.cases(doc) if case[2].startswith("ZE-IS-14")], [])
		self.assertEqual(
			sorted(
				(row.payment, str(Decimal(row.expected_transfer).quantize(Decimal("0.01"))))
				for row in doc.receipts
			),
			[("ZE-IS-14", "15.97"), ("ZE-IS-14-2", "79.83"), ("ZE-IS-14-3", "94.20")],
		)
		passed = {check.label: check.passed for check in doc.checks}
		self.assertTrue(passed["Umbuchung 19 %"], doc.checks)
		self.assertTrue(passed["Nicht fällige Umsatzsteuer 19 % gegen offene Posten"], doc.checks)

	def test_case_15_a_payment_cancelled_in_the_next_month_is_named_in_both_returns(self):
		self.invoice("RE-IS-15", f"{YEAR}-06-01")
		self.full_payment("ZE-IS-15", f"{YEAR}-06-20", "RE-IS-15")
		helpers.cancel_ist_payment("ZE-IS-15", f"{YEAR}-07-03")
		self.assert_case(15, "Payment Entry", "ZE-IS-15", month=6)
		self.assert_case(15, "Payment Entry", "ZE-IS-15", month=7)

	def test_case_15_a_payment_cancelled_after_the_filing_of_its_month_is_named_in_the_open_return(self):
		self.invoice("RE-IS-16", f"{YEAR}-06-01")
		self.full_payment("ZE-IS-16", f"{YEAR}-06-20", "RE-IS-16")
		for doctype in ("Sales Invoice", "Payment Entry"):
			frappe.db.set_value(
				"GL Entry",
				{"voucher_type": doctype, "voucher_no": ("in", ("RE-IS-16", "ZE-IS-16"))},
				"creation",
				f"{YEAR}-06-20 09:00:00",
				update_modified=False,
			)
		filed_return(COMPANY, Period.month(YEAR, 6), f"{YEAR}-07-10 12:00:00")
		helpers.cancel_ist_payment("ZE-IS-16", f"{YEAR}-07-20")
		self.assert_case(15, "Payment Entry", "ZE-IS-16", month=7)

	def test_case_16_a_payment_to_a_customer(self):
		self.payment("ZE-IS-17", f"{YEAR}-06-20", [], unallocated="1190", payment_type="Pay")
		self.assert_case(16, "Payment Entry", "ZE-IS-17")

	def test_case_17_a_payment_in_the_invoice(self):
		self.invoice("RE-IS-18", f"{YEAR}-06-02", is_pos=1)
		self.assert_case(17, "Sales Invoice", "RE-IS-18")

	def test_case_18_a_write_off_in_the_invoice(self):
		self.invoice("RE-IS-19", f"{YEAR}-06-03", base_write_off_amount="0.50")
		self.assert_case(18, "Sales Invoice", "RE-IS-19")

	def test_case_19_an_allocation_undone_while_the_payment_and_its_move_stand(self):
		self.invoice("RE-IS-20", f"{YEAR}-06-04")
		self.payment(
			"ZE-IS-20", f"{YEAR}-06-20", [], [("RE-IS-20", "1766", "1776", "190")], unallocated="1190"
		)
		helpers.unreconcile_payment(COMPANY, "UNR-IS-20", "ZE-IS-20", ["RE-IS-20"])
		self.assert_case(19, "Payment Entry", "ZE-IS-20")

	def test_case_20_a_payment_entered_as_a_journal_entry_on_the_invoice(self):
		self.invoice("RE-IS-21", f"{YEAR}-06-05")
		helpers.post_customer_journal_entry(
			COMPANY,
			"JV-IS-21",
			f"{YEAR}-06-20",
			[
				(self.accounts["1200"], "1190", 0, None),
				(self.accounts["1400"], 0, "1190", CUSTOMER, "RE-IS-21"),
			],
		)
		self.assert_case(20, "Journal Entry", "JV-IS-21")

	def assert_ready(self, doc, kz_81: str) -> None:
		self.assertEqual(self.cases(doc), [])
		self.assertEqual([(row.check_label, row.voucher_no) for row in doc.deviations], [])
		self.assertEqual((doc.ready, doc.status), (1, "Bereit"))
		(row,) = [row for row in doc.kennzahlen if row.kennzahl == "81"]
		self.assertEqual(Decimal(str(row.reported)), Decimal(kz_81))

	def credit_note(self, name: str, day: str, invoice: str) -> str:
		"""A credit note of 119 euros with an open amount of its own, as ERPNext 16 makes one."""
		return self.invoice(
			name,
			day,
			("8400", "-100", "1766", "-19"),
			is_return=1,
			return_against=invoice,
			update_outstanding_for_self=1,
		)

	def test_a_payment_entered_again_after_its_cancellation_in_its_month_is_no_case(self):
		frappe.db.savepoint("entered_again")
		for amount, moved, base in (("1190", "190", "1000"), ("595", "95", "500")):
			with self.subTest(amount=amount):
				frappe.db.rollback(save_point="entered_again")
				self.invoice("RE-IS-40", f"{YEAR}-06-01")
				for name in ("ZE-IS-40", "ZE-IS-41"):
					self.payment(
						name, f"{YEAR}-06-20", [("RE-IS-40", amount)], [("RE-IS-40", "1766", "1776", moved)]
					)
					if name == "ZE-IS-40":
						helpers.cancel_ist_payment(name, f"{YEAR}-06-25")
				self.assert_ready(self.calculated(6), base)

	def test_a_payment_that_settles_an_invoice_with_its_credit_note_counts_the_tax_of_the_note_once(self):
		"""1,071 euros received on 1,190 less a credit note of 119 hold 171 euros of tax; half of both holds 85.50."""
		frappe.db.savepoint("netted")
		for paid, credited, moves, base in (
			("1190", "-119", ("190", "-19"), "900"),
			("595", "-59.50", ("95", "-9.50"), "450"),
		):
			with self.subTest(paid=paid):
				frappe.db.rollback(save_point="netted")
				self.invoice("RE-IS-42", f"{YEAR}-06-01")
				self.credit_note("GS-IS-42", f"{YEAR}-06-05", "RE-IS-42")
				self.payment(
					"ZE-IS-42",
					f"{YEAR}-06-20",
					[("RE-IS-42", paid), ("GS-IS-42", credited)],
					[("RE-IS-42", "1766", "1776", moves[0]), ("GS-IS-42", "1766", "1776", moves[1])],
				)
				self.assert_ready(self.calculated(6), base)

	def test_case_11_a_payment_of_the_whole_invoice_beside_its_open_credit_note(self):
		self.invoice("RE-IS-43", f"{YEAR}-06-01")
		self.credit_note("GS-IS-43", f"{YEAR}-06-05", "RE-IS-43")
		self.full_payment("ZE-IS-43", f"{YEAR}-06-20", "RE-IS-43")
		self.assert_case(11, "Payment Entry", "ZE-IS-43")

	def test_an_offset_of_the_credit_note_of_an_invoice_is_no_payment(self):
		self.invoice("RE-IS-44", f"{YEAR}-06-01")
		self.credit_note("GS-IS-44", f"{YEAR}-06-05", "RE-IS-44")
		helpers.offset_credit_note(
			COMPANY, self.accounts, "JV-IS-44", CUSTOMER, f"{YEAR}-06-06", "RE-IS-44", "GS-IS-44", "119"
		)
		self.payment(
			"ZE-IS-44", f"{YEAR}-06-20", [("RE-IS-44", "1071")], [("RE-IS-44", "1766", "1776", "171")]
		)
		self.assert_ready(self.calculated(6), "900")

	def test_case_20_an_offset_that_also_receives_money(self):
		self.invoice("RE-IS-45", f"{YEAR}-06-01")
		self.credit_note("GS-IS-45", f"{YEAR}-06-05", "RE-IS-45")
		helpers.offset_credit_note(
			COMPANY,
			self.accounts,
			"JV-IS-45",
			CUSTOMER,
			f"{YEAR}-06-06",
			"RE-IS-45",
			"GS-IS-45",
			"119",
			money="100",
		)
		self.assert_case(20, "Journal Entry", "JV-IS-45")

	def test_case_21_a_move_that_names_no_invoice_of_the_payment(self):
		"""The description names RE-IS-22-1, the payment references RE-IS-22: no whole word matches."""
		self.invoice("RE-IS-22", f"{YEAR}-06-06")
		self.payment(
			"ZE-IS-22", f"{YEAR}-06-20", [("RE-IS-22", "1190")], [("RE-IS-22-1", "1766", "1776", "190")]
		)
		self.assert_case(21, "Payment Entry", "ZE-IS-22")

	def test_case_22_a_row_outside_the_form_of_a_move(self):
		self.invoice("RE-IS-23", f"{YEAR}-06-07")
		self.full_payment("ZE-IS-23", f"{YEAR}-06-20", "RE-IS-23")
		helpers.insert_record(
			"Advance Taxes and Charges",
			name="ZE-IS-23-tax-9",
			parent="ZE-IS-23",
			parenttype="Payment Entry",
			parentfield="taxes",
			idx=9,
			docstatus=1,
			charge_type="On Paid Amount",
			account_head=self.accounts["1776"],
			add_deduct_tax="Add",
			included_in_paid_amount=1,
			tax_amount="1.00",
			description="Umbuchung RE-IS-23",
		)
		self.assert_case(22, "Payment Entry", "ZE-IS-23")

	def test_case_23_an_invoice_with_a_rounding_adjustment(self):
		self.invoice("RE-IS-24", f"{YEAR}-06-08", base_rounding_adjustment="0.01")
		self.assert_case(23, "Sales Invoice", "RE-IS-24")

	def test_case_24_an_invoice_without_tax_rows_on_revenue_at_19_percent(self):
		helpers.post_sales_invoice(
			COMPANY,
			"RE-IS-25",
			CUSTOMER,
			f"{YEAR}-06-09",
			[(self.accounts["1400"], "100", 0), (self.accounts["8400"], 0, "100")],
			items=[(self.accounts["8400"], "100")],
		)
		self.assert_case(24, "Sales Invoice", "RE-IS-25")

	def test_an_invoice_of_kz_41_44_49_42_or_21_paid_in_the_next_month_is_no_case(self):
		"""Each invoice without tax rows is reported in June, the month of its invoice as under Soll, and its payment in
		July names no case."""
		mapping = frappe.get_doc("VAT Return Mapping", COMPANY)
		mapping.append(
			"rules",
			{"account": self.accounts["8355"], "account_number": "8355", "kennzahl": "49", "side": "credit"},
		)
		mapping.save()
		for index, number in enumerate(NOT_ON_THE_PAYMENT, start=1):
			invoice = f"RE-IS-3{index}"
			helpers.post_sales_invoice(
				COMPANY,
				invoice,
				EU_CUSTOMER,
				f"{YEAR}-06-1{index}",
				[(self.accounts["1400"], "1000", 0), (self.accounts[number], 0, "1000")],
				items=[(self.accounts[number], "1000")],
			)
			helpers.post_receivable(
				COMPANY,
				"Sales Invoice",
				invoice,
				f"{YEAR}-06-1{index}",
				self.accounts["1400"],
				EU_CUSTOMER,
				invoice,
				"1000",
			)
			helpers.post_ist_payment_entry(
				COMPANY,
				self.accounts,
				f"ZE-IS-3{index}",
				EU_CUSTOMER,
				f"{YEAR}-07-0{index}",
				[(invoice, "1000")],
			)
		june, july = self.calculated(6), self.calculated(7)
		kennzahlen = [kennzahl for _name, kennzahl in NOT_ON_THE_PAYMENT.values()]
		self.assertEqual(
			{
				row.kennzahl: Decimal(str(row.reported)).quantize(Decimal("1"))
				for row in june.kennzahlen
				if row.kennzahl in kennzahlen
			},
			dict.fromkeys(kennzahlen, Decimal("1000")),
		)
		self.assertEqual([row.kennzahl for row in july.kennzahlen if row.kennzahl in kennzahlen], [])
		self.assertEqual((self.cases(june), self.cases(july)), ([], []))
