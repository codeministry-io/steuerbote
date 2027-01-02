"""The cases bei Ist-Versteuerung that wait for their treatment with a source, one voucher each in a year bei Ist: Berechnen
names the case by its number with the voucher that shows it, as an error among the hints that holds the return back from
„Bereit“, and calculates nothing of it silently (steuerbote/ustva/receipts.py, cases 1 to 12). The company, its
customer, its accounts and every amount are invented."""

import re

import frappe
from frappe.tests import IntegrationTestCase

from steuerbote.tests import helpers
from steuerbote.ustva import LATEST_YEAR

IGNORE_TEST_RECORD_DEPENDENCIES = ["Account", "Company", "DocType"]

COMPANY = "Steuerbote Test Ist-Fälle GmbH"
ABBR = "STIK"
CUSTOMER = "Steuerbote Ist-Fälle Kunde"
YEAR = 2026
IST_CASE = "IST-FALL-OFFEN"
# The accounts of the cases beside those of helpers.IST_ACCOUNTS, by number: name and root type. 8350 has no default
# and gets a rule of its own for Kz 35 in the test of case 3.
CASE_ACCOUNTS = {
	"1390": ("Verrechnungskonto Ist-Versteuerung", "Asset"),
	"1760": ("Umsatzsteuer nicht fällig", "Liability"),
	"2400": ("Forderungsverluste (übliche Höhe)", "Expense"),
	"8120": ("Steuerfreie Umsätze § 4 Nr. 1a UStG", "Income"),
	"8350": ("Erlöse zu einem anderen Steuersatz", "Income"),
	"8730": ("Gewährte Skonti", "Expense"),
}


class TestIstCases(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.accounts = helpers.make_ist_company(COMPANY, ABBR)
		for number, (name, root_type) in CASE_ACCOUNTS.items():
			cls.accounts[number] = frappe.db.get_value(
				"Account", {"company": COMPANY, "account_number": number}
			) or helpers.make_account(COMPANY, number, name, root_type)
		if not frappe.db.exists("Customer", CUSTOMER):
			helpers.make_customer(CUSTOMER, "Germany")
		if not frappe.db.exists("VAT Return Settings", COMPANY):
			helpers.make_settings(
				COMPANY, [(YEAR, "monthly", 1)], street="Hauptstraße 1", postal_code="80331", city="München"
			)
		if not frappe.db.exists("VAT Return Mapping", COMPANY):
			with helpers.ist_year(COMPANY, LATEST_YEAR):
				helpers.make_mapping(COMPANY)
		for year in (YEAR - 1, YEAR):
			helpers.ensure_fiscal_year(COMPANY, f"{year}-01-01")
		frappe.cache.delete_value("fiscal_years")

	def setUp(self):
		frappe.db.savepoint("ist_cases_test")
		self.addCleanup(frappe.db.rollback, save_point="ist_cases_test")
		self.enterContext(helpers.ist_year(COMPANY, YEAR))

	def invoice(self, name: str, day: str, net: str = "1000", tax: str = "190", **fields) -> str:
		return helpers.post_ist_sales_invoice(
			COMPANY, self.accounts, name, CUSTOMER, day, [("8400", net, "1766", tax)], **fields
		)

	def payment(self, name: str, day: str, allocations, moves=(), **fields) -> str:
		return helpers.post_ist_payment_entry(
			COMPANY, self.accounts, name, CUSTOMER, day, allocations, moves, **fields
		)

	def journal(self, name: str, day: str, rows: list[tuple[str, str, str]]) -> str:
		"""A Journal Entry with one GL Entry per (number, debit, credit)."""
		helpers.post_ledger(
			COMPANY,
			"Journal Entry",
			name,
			day,
			[(self.accounts[n], debit, credit) for n, debit, credit in rows],
		)
		return name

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

	def assert_case(self, number: int, voucher_type: str, voucher_no: str, month: int = 6) -> None:
		"""Berechnen of the month names the case with the voucher once, as an error, and the return is not ready."""
		doc = self.calculated(month)
		named = [
			(row.voucher_type, row.voucher_no)
			for row in doc.hints
			if row.code == IST_CASE and row.text.startswith(f"Fall {number},")
		]
		self.assertEqual(
			named.count((voucher_type, voucher_no)), 1, [(row.code, row.text) for row in doc.hints]
		)
		self.assertEqual({row.severity for row in doc.hints if row.code == IST_CASE}, {"Fehler"})
		self.assertEqual((doc.ready, doc.status), (0, "Berechnet"))

	def test_case_1_an_advance_before_the_invoice(self):
		self.payment("ZE-IK-1", f"{YEAR}-06-05", [], unallocated="500")
		self.assert_case(1, "Payment Entry", "ZE-IK-1")

	def test_case_1_a_payment_allocated_to_a_sales_order_alone(self):
		"""ERPNext 16 counts an amount allocated to a Sales Order as allocated: the Payment Entry has no amount not
		allocated, and still names no invoice."""
		self.payment("ZE-IK-1A", f"{YEAR}-06-05", [], orders=[("SO-IK-1", "1190")])
		self.assert_case(1, "Payment Entry", "ZE-IK-1A")

	def test_case_1_a_journal_entry_that_credits_a_customer_with_money_received(self):
		helpers.post_customer_journal_entry(
			COMPANY,
			"JV-IK-1",
			f"{YEAR}-06-05",
			[(self.accounts["1200"], "500", 0, None), (self.accounts["1400"], 0, "500", CUSTOMER)],
		)
		self.assert_case(1, "Journal Entry", "JV-IK-1")

	def test_case_2_a_payment_in_a_foreign_currency(self):
		self.invoice("RE-IK-2", f"{YEAR}-06-01")
		self.payment(
			"ZE-IK-2",
			f"{YEAR}-06-06",
			[("RE-IK-2", "1190")],
			[("RE-IK-2", "1766", "1776", "190")],
			paid_from_account_currency="USD",
		)
		self.assert_case(2, "Payment Entry", "ZE-IK-2")

	def test_case_3_a_rate_other_than_19_and_7_percent(self):
		mapping = frappe.get_doc("VAT Return Mapping", COMPANY)
		mapping.append(
			"rules",
			{
				"account": self.accounts["8350"],
				"account_number": "8350",
				"kennzahl": "35",
				"side": "credit",
				"tax_rate": 10.7,
			},
		)
		mapping.save()
		self.journal("JV-IK-3", f"{YEAR}-06-07", [("1200", "100", "0"), ("8350", "0", "100")])
		self.assert_case(3, "Journal Entry", "JV-IK-3")

	def test_case_4_a_posting_on_an_account_without_a_pair(self):
		self.journal("JV-IK-4", f"{YEAR}-06-08", [("1200", "19", "0"), ("1760", "0", "19")])
		self.assert_case(4, "Journal Entry", "JV-IK-4")

	def test_case_5_a_turnover_without_tax_not_yet_due(self):
		"""A notice: the turnover is reported with its invoice, and the return is not held for it."""
		self.journal("JV-IK-5", f"{YEAR}-06-09", [("1200", "100", "0"), ("8120", "0", "100")])
		doc = self.calculated(6)
		(row,) = [row for row in doc.hints if row.code == "IST-FALL-HINWEIS"]
		self.assertTrue(row.text.startswith("Fall 5,"))
		self.assertEqual((row.severity, row.voucher_no), ("Warnung", "JV-IK-5"))
		self.assertEqual((doc.ready, doc.status), (1, "Bereit"))

	def test_case_6_a_payment_of_an_invoice_of_a_year_bei_soll(self):
		self.invoice("RE-IK-6", f"{YEAR - 1}-12-15")
		self.payment("ZE-IK-6", f"{YEAR}-06-10", [("RE-IK-6", "1190")], [("RE-IK-6", "1766", "1776", "190")])
		self.assert_case(6, "Payment Entry", "ZE-IK-6")

	def test_case_7_a_payment_of_an_opening_invoice(self):
		self.invoice("RE-IK-7", f"{YEAR}-01-01", is_opening="Yes")
		self.payment("ZE-IK-7", f"{YEAR}-06-11", [("RE-IK-7", "1190")], [("RE-IK-7", "1766", "1776", "190")])
		self.assert_case(7, "Payment Entry", "ZE-IK-7")

	def test_case_8_a_posting_on_the_clearing_account(self):
		self.journal("JV-IK-8", f"{YEAR}-06-12", [("1390", "100", "0"), ("1200", "0", "100")])
		self.assert_case(8, "Journal Entry", "JV-IK-8")

	def test_case_9_a_discount_deducted_in_the_payment(self):
		self.invoice("RE-IK-9", f"{YEAR}-06-02")
		self.payment(
			"ZE-IK-9",
			f"{YEAR}-06-13",
			[("RE-IK-9", "1166.20")],
			[("RE-IK-9", "1766", "1776", "186.20")],
			deductions=[(self.accounts["8730"], "23.80")],
		)
		self.assert_case(9, "Payment Entry", "ZE-IK-9")

	def test_case_10_a_bad_debt(self):
		self.invoice("RE-IK-10", f"{YEAR}-05-04")
		self.journal("JV-IK-10", f"{YEAR}-06-14", [("2400", "1000", "0"), ("1400", "0", "1000")])
		self.assert_case(10, "Journal Entry", "JV-IK-10")

	def test_case_11_an_overpayment(self):
		self.invoice("RE-IK-11", f"{YEAR}-06-03")
		self.payment(
			"ZE-IK-11", f"{YEAR}-06-15", [("RE-IK-11", "1200")], [("RE-IK-11", "1766", "1776", "190")]
		)
		self.assert_case(11, "Payment Entry", "ZE-IK-11")

	def test_case_12_a_credit_note_on_an_invoice_paid_before(self):
		self.invoice("RE-IK-12", f"{YEAR}-05-05")
		self.payment(
			"ZE-IK-12", f"{YEAR}-05-20", [("RE-IK-12", "1190")], [("RE-IK-12", "1766", "1776", "190")]
		)
		self.invoice("GS-IK-12", f"{YEAR}-06-16", "-100", "-19", is_return=1, return_against="RE-IK-12")
		self.assert_case(12, "Sales Invoice", "GS-IK-12")

	def test_the_remarks_lift_only_the_cases_they_name(self):
		"""A remark explains a return that is not ready, but each case bei Ist only where it names it with its voucher."""
		self.payment("ZE-IK-30", f"{YEAR}-06-05", [], unallocated="500")
		self.payment("ZE-IK-301", f"{YEAR}-06-06", [], unallocated="600")
		doc = self.calculated(6)
		for remarks, missing in (
			("Geprüft.", ("ZE-IK-30", "ZE-IK-301")),
			("Fall 1, ZE-IK-301: geklärt", ("ZE-IK-30",)),
			("Fall 11 ZE-IK-30, Fall 1 ZE-IK-301", ("ZE-IK-30",)),
			("Fall 1: ZE-IK-30 und ZE-IK-301 mit der Steuerberatung geklärt.", ()),
		):
			with self.subTest(remarks=remarks):
				doc = frappe.get_doc("VAT Return", doc.name)
				doc.remarks = remarks
				doc.save()
				for step in ("check_can_be_sent", "make_import_file"):
					if not missing:
						getattr(doc, step)()
						continue
					with self.assertRaises(frappe.ValidationError) as caught:
						getattr(doc, step)()
					named = re.findall(r"ZE-IK-\d+", str(caught.exception))
					self.assertEqual(tuple(named), missing)
