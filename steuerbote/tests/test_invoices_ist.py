"""The reader of the payments received bei Ist-Versteuerung on a site (steuerbote/invoices.py, load_receipts).

Under the Ist-Versteuerung (§ 20 UStG) a Sales Invoice books its tax on the account of output tax not yet due, and
the Payment Entry that pays it moves the tax received to the due account in two rows of its table of taxes per invoice
and rate (DATEV Dok.-Nr. 1080673). The reader gives per payment and invoice the amount allocated, the tax of the
invoice per account not yet due after its credit notes, the tax moved by earlier payments, whether the payment settles
the invoice and the rows of the move, reading only fields the DocTypes of ERPNext 16 have. The company, its customer,
its invoices and every amount are invented."""

from datetime import date
from decimal import Decimal

import frappe
from frappe.tests import IntegrationTestCase

from steuerbote.invoices import (
	RECEIPT_FIELDS,
	load_receipts,
	not_due_balances,
	open_sales_invoices,
	opening_balances,
)
from steuerbote.tests.helpers import (
	cancel_ist_payment,
	insert_record,
	make_account,
	make_customer,
	make_ist_company,
	offset_credit_note,
	post_customer_journal_entry,
	post_ist_payment_entry,
	post_ist_sales_invoice,
	post_receivable,
	post_sales_invoice,
	unreconcile_payment,
)
from steuerbote.ustva.mapping import Taxation
from steuerbote.ustva.period import Period
from steuerbote.ustva.receipts import CreditNote, OpenInvoice, Receipt, SalesInvoice, TransferLine

COMPANY = "Steuerbote Test Ist-Zahlungen GmbH"
ABBR = "STIZ"
CUSTOMER = "Steuerbote Ist-Kunde"
NOT_DUE = ("1766", "1761")
FEBRUARY = (date(2027, 2, 1), date(2027, 2, 28))
MARCH = (date(2027, 3, 1), date(2027, 3, 31))


def d(value: str) -> Decimal:
	return Decimal(value)


def ist_from_2027(year: int) -> Taxation:
	return Taxation.IST if year >= 2027 else Taxation.SOLL


def monthly_unfiled(day: date) -> tuple[Period, date | None]:
	return Period.month(day.year, day.month), None


def receipts_of(period: tuple[date, date]):
	return load_receipts(COMPANY, *period, NOT_DUE, ist_from_2027, monthly_unfiled)


def paid_by(found, payment: str) -> list[Receipt]:
	return [receipt for receipt in found.receipts if receipt.payment == f"Payment Entry:{payment}"]


def moved_by(found, payment: str) -> list[TransferLine]:
	return [line for line in found.transfers if line.payment == f"Payment Entry:{payment}"]


class LoadReceiptsTest(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		accounts = make_ist_company(COMPANY, ABBR)
		accounts["8120"] = frappe.db.get_value(
			"Account", {"company": COMPANY, "account_number": "8120"}
		) or make_account(COMPANY, "8120", "Steuerfreie Umsätze § 4 Nr. 1a UStG", "Income")
		if not frappe.db.exists("Customer", CUSTOMER):
			make_customer(CUSTOMER, "Germany")

		def invoice(name: str, day: str, *items, **fields):
			post_ist_sales_invoice(COMPANY, accounts, name, CUSTOMER, day, items, **fields)

		def payment(name: str, day: str, allocations, moves):
			post_ist_payment_entry(COMPANY, accounts, name, CUSTOMER, day, allocations, moves)

		invoice("RE-IST-1", "2027-01-10", ("8400", "1000.00", "1766", "190.00"))
		payment("ZE-IST-1", "2027-02-05", [("RE-IST-1", "1190.00")], [("RE-IST-1", "1766", "1776", "190.00")])

		invoice("RE-IST-2", "2027-01-12", ("8400", "1000.00", "1766", "190.00"))
		payment("ZE-IST-2", "2027-02-10", [("RE-IST-2", "595.00")], [("RE-IST-2", "1766", "1776", "95.00")])
		payment("ZE-IST-3", "2027-03-03", [("RE-IST-2", "595.00")], [("RE-IST-2", "1766", "1776", "95.00")])

		invoice("RE-IST-3", "2027-01-14", ("8400", "500.00", "1766", "95.00"))
		invoice("RE-IST-4", "2027-01-14", ("8300", "200.00", "1761", "14.00"))
		payment(
			"ZE-IST-4",
			"2027-02-15",
			[("RE-IST-3", "595.00"), ("RE-IST-4", "214.00")],
			[("RE-IST-3", "1766", "1776", "95.00"), ("RE-IST-4", "1761", "1771", "14.00")],
		)

		invoice("RE-IST-5", "2027-01-20", ("8400", "1000.00", "1766", "190.00"))
		invoice(
			"GS-IST-1",
			"2027-02-01",
			("8400", "-100.00", "1766", "-19.00"),
			is_return=1,
			return_against="RE-IST-5",
		)
		payment("ZE-IST-5", "2027-02-20", [("RE-IST-5", "1071.00")], [("RE-IST-5", "1766", "1776", "171.00")])

		invoice("RE-IST-6", "2026-12-15", ("8400", "100.00", "1766", "19.00"))
		payment("ZE-IST-6", "2027-02-25", [("RE-IST-6", "119.00")], [("RE-IST-6", "1766", "1776", "19.00")])

		invoice("RE-IST-7", "2027-01-25", ("8400", "1000.00", "1766", "190.00"))
		payment(
			"ZE-IST-7",
			"2027-02-26",
			[("RE-IST-7", "595.00"), ("RE-IST-7", "595.00")],
			[("RE-IST-7", "1766", "1776", "190.00")],
		)

		invoice(
			"RE-IST-8",
			"2027-01-27",
			("8400", "1000.00", "1766", "190.00"),
			("8120", "500.00", "1766", "0.00"),
		)
		payment("ZE-IST-8", "2027-02-27", [("RE-IST-8", "1190.00")], [("RE-IST-8", "1766", "1776", "190.00")])

	def test_a_full_payment_is_received_on_its_invoice_with_its_move(self):
		found = receipts_of(FEBRUARY)
		self.assertEqual(
			paid_by(found, "ZE-IST-1"),
			[
				Receipt(
					payment="Payment Entry:ZE-IST-1",
					posting_date=date(2027, 2, 5),
					invoice="RE-IST-1",
					allocated=d("1190.00"),
					invoice_tax={"1766": d("190.00")},
					transferred_before={},
					settles=True,
					party=CUSTOMER,
					outstanding=d("1190.00"),
					invoice_accounts=("1766", "8400"),
				)
			],
		)
		self.assertEqual(
			moved_by(found, "ZE-IST-1"),
			[
				TransferLine(
					"Payment Entry:ZE-IST-1",
					"1766",
					"Actual",
					False,
					"Deduct",
					d("190.00"),
					"Umbuchung RE-IST-1",
				),
				TransferLine(
					"Payment Entry:ZE-IST-1",
					"1776",
					"Actual",
					False,
					"Add",
					d("190.00"),
					"Umbuchung RE-IST-1",
				),
			],
		)

	def test_a_part_payment_does_not_settle_and_the_rest_counts_the_earlier_move(self):
		(first,) = paid_by(receipts_of(FEBRUARY), "ZE-IST-2")
		self.assertFalse(first.settles)
		self.assertEqual(first.outstanding, d("1190.00"))
		self.assertEqual(dict(first.transferred_before), {})
		(rest,) = paid_by(receipts_of(MARCH), "ZE-IST-3")
		self.assertTrue(rest.settles)
		self.assertEqual(rest.outstanding, d("595.00"))
		self.assertEqual(dict(rest.transferred_before), {"1766": d("95.00")})
		self.assertEqual((first.earlier, rest.earlier), (0, 1))
		self.assertEqual(dict(rest.invoice_tax), {"1766": d("190.00")})

	def test_a_payment_on_two_invoices_is_a_receipt_per_invoice(self):
		found = receipts_of(FEBRUARY)
		paid = {receipt.invoice: receipt for receipt in paid_by(found, "ZE-IST-4")}
		self.assertEqual(sorted(paid), ["RE-IST-3", "RE-IST-4"])
		self.assertEqual(paid["RE-IST-3"].allocated, d("595.00"))
		self.assertEqual(dict(paid["RE-IST-3"].invoice_tax), {"1766": d("95.00")})
		self.assertEqual(paid["RE-IST-4"].allocated, d("214.00"))
		self.assertEqual(dict(paid["RE-IST-4"].invoice_tax), {"1761": d("14.00")})
		self.assertTrue(all(receipt.settles for receipt in paid.values()))
		self.assertEqual(
			[(line.account, line.add_deduct, line.amount) for line in moved_by(found, "ZE-IST-4")],
			[
				("1766", "Deduct", d("95.00")),
				("1776", "Add", d("95.00")),
				("1761", "Deduct", d("14.00")),
				("1771", "Add", d("14.00")),
			],
		)

	def test_a_payment_with_a_row_per_payment_term_of_one_invoice_is_one_receipt(self):
		"""ERPNext 16 gives a Payment Entry a row of its references per payment term of an invoice whose Payment Terms
		Template allocates by payment terms: the payment receives their sum on the invoice once and settles it."""
		self.assertEqual(
			paid_by(receipts_of(FEBRUARY), "ZE-IST-7"),
			[
				Receipt(
					payment="Payment Entry:ZE-IST-7",
					posting_date=date(2027, 2, 26),
					invoice="RE-IST-7",
					allocated=d("1190.00"),
					invoice_tax={"1766": d("190.00")},
					transferred_before={},
					settles=True,
					party=CUSTOMER,
					outstanding=d("1190.00"),
					invoice_accounts=("1766", "8400"),
				)
			],
		)

	def test_a_part_payment_of_an_invoice_with_a_part_without_tax_not_yet_due_names_its_accounts(self):
		"""RE-IST-8: 1,000.00 at 19 % on 8400 with 190.00 on 1766, and 500.00 tax-free on 8120. The reader gives the
		accounts the invoice credits in the ledger, so that the part payment of 1,190.00 is case 13: the amount received
		does not say how much of it is the Entgelt at 19 %."""
		from steuerbote.ustva.defaults import IST_SKR03
		from steuerbote.ustva.receipts import Case, Receipts, find_cases

		(receipt,) = paid_by(receipts_of(FEBRUARY), "ZE-IST-8")
		self.assertEqual(receipt.invoice_accounts, ("1766", "8120", "8400"))
		self.assertEqual(
			(receipt.allocated, receipt.outstanding, receipt.settles), (d("1190.00"), d("1690.00"), False)
		)
		self.assertEqual(
			[(case.case, case.voucher) for case in find_cases(Receipts((receipt,)), IST_SKR03, {})],
			[(Case.PART_PAYMENT_OF_RATES, "Payment Entry:ZE-IST-8")],
		)

	def test_a_credit_note_before_the_payment_lowers_the_tax_of_the_invoice(self):
		found = receipts_of(FEBRUARY)
		(receipt,) = paid_by(found, "ZE-IST-5")
		self.assertEqual(dict(receipt.invoice_tax), {"1766": d("171.00")})
		self.assertEqual(receipt.outstanding, d("1071.00"))
		self.assertTrue(receipt.settles)
		self.assertIn(
			CreditNote("Sales Invoice:GS-IST-1", "RE-IST-5", CUSTOMER, d("0.00")), found.credit_notes
		)

	def test_the_taxation_of_the_year_of_the_invoice(self):
		found = receipts_of(FEBRUARY)
		(earlier,) = paid_by(found, "ZE-IST-6")
		self.assertIs(earlier.invoice_taxation, Taxation.SOLL)
		(current,) = paid_by(found, "ZE-IST-1")
		self.assertIs(current.invoice_taxation, Taxation.IST)

	def test_payments_outside_the_period_are_not_read(self):
		payments = {receipt.payment for receipt in receipts_of(MARCH).receipts}
		self.assertEqual(payments, {"Payment Entry:ZE-IST-3"})

	def test_reads_only_fields_the_doctypes_have(self):
		for doctype, fields in RECEIPT_FIELDS.items():
			meta = frappe.get_meta(doctype)
			for fieldname in fields:
				with self.subTest(doctype=doctype, fieldname=fieldname):
					self.assertTrue(meta.has_field(fieldname))
		self.assertNotIn("category", RECEIPT_FIELDS["Advance Taxes and Charges"])


OPEN_ITEMS = "Steuerbote Test Ist-Offene-Posten GmbH"


class OpenSalesInvoicesTest(IntegrationTestCase):
	"""The Sales Invoices with tax not yet due open on a day, and the balance of the accounts not yet due on it: the tax
	stays on „Umsatzsteuer nicht fällig“ until the payment (DATEV Dok.-Nr. 1080673)."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		accounts = make_ist_company(OPEN_ITEMS, "STIO")
		if not frappe.db.exists("Customer", CUSTOMER):
			make_customer(CUSTOMER, "Germany")

		def invoice(name: str, day: str, *items, **fields):
			post_ist_sales_invoice(OPEN_ITEMS, accounts, name, CUSTOMER, day, items, **fields)

		def payment(name: str, day: str, invoice: str, amount: str, moved: str):
			post_ist_payment_entry(
				OPEN_ITEMS,
				accounts,
				name,
				CUSTOMER,
				day,
				[(invoice, amount)],
				[(invoice, "1766", "1776", moved)],
			)

		invoice("RE-OP-1", "2027-01-10", ("8400", "1000.00", "1766", "190.00"))
		payment("ZE-OP-1", "2027-01-20", "RE-OP-1", "595.00", "95.00")
		invoice("RE-OP-2", "2027-01-15", ("8400", "1000.00", "1766", "190.00"))
		invoice(
			"GS-OP-1",
			"2027-01-25",
			("8400", "-100.00", "1766", "-19.00"),
			is_return=1,
			return_against="RE-OP-2",
		)
		invoice("RE-OP-3", "2027-01-16", ("8400", "1000.00", "1766", "190.00"))
		payment("ZE-OP-3", "2027-01-28", "RE-OP-3", "1190.00", "190.00")
		invoice("RE-OP-4", "2027-01-17", ("8400", "1000.00", "1766", "190.00"))
		payment("ZE-OP-4", "2027-01-29", "RE-OP-4", "1190.00", "180.00")
		invoice("RE-OP-5", "2027-02-03", ("8400", "1000.00", "1766", "190.00"))

	def test_the_open_invoices_at_the_end_of_the_month(self):
		found = {item.invoice: item for item in open_sales_invoices(OPEN_ITEMS, date(2027, 1, 31), NOT_DUE)}
		self.assertEqual(sorted(found), ["RE-OP-1", "RE-OP-2", "RE-OP-4"])
		self.assertEqual(
			found["RE-OP-1"], OpenInvoice("RE-OP-1", {"1766": d("190.00")}, {"1766": d("95.00")}, False)
		)
		self.assertEqual(found["RE-OP-2"], OpenInvoice("RE-OP-2", {"1766": d("171.00")}, {}, False))
		self.assertEqual(
			found["RE-OP-4"], OpenInvoice("RE-OP-4", {"1766": d("190.00")}, {"1766": d("180.00")}, True)
		)

	def test_an_invoice_is_open_on_a_day_before_its_payment_and_its_credit_note(self):
		found = {item.invoice: item for item in open_sales_invoices(OPEN_ITEMS, date(2027, 1, 19), NOT_DUE)}
		self.assertEqual(sorted(found), ["RE-OP-1", "RE-OP-2", "RE-OP-3", "RE-OP-4"])
		self.assertEqual(found["RE-OP-1"], OpenInvoice("RE-OP-1", {"1766": d("190.00")}, {}, False))
		self.assertEqual(dict(found["RE-OP-2"].invoice_tax), {"1766": d("190.00")})

	def test_the_balance_of_the_accounts_not_yet_due_is_credit_less_debit(self):
		self.assertEqual(
			not_due_balances(OPEN_ITEMS, date(2027, 1, 31), NOT_DUE), {"1766": d("276.00"), "1761": d("0.00")}
		)


CASES = "Steuerbote Test Ist-Fälle GmbH"


def filed_january(day: date) -> tuple[Period, date | None]:
	return Period.month(day.year, day.month), date(2027, 2, 10) if day.month == 1 else None


def case_receipts(period: tuple[date, date] = FEBRUARY, books_start: date | None = None):
	return load_receipts(CASES, *period, NOT_DUE, ist_from_2027, filed_january, books_start=books_start)


class LoadReceiptCasesTest(IntegrationTestCase):
	"""What the reader gives of the cases bei Ist that hold the return (steuerbote/ustva/receipts.py), each built as
	the trial bookings in ERPNext 16 left it."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		accounts = make_ist_company(CASES, "STIF")
		if not frappe.db.exists("Customer", CUSTOMER):
			make_customer(CUSTOMER, "Germany")

		def invoice(name: str, day: str, *items, **fields):
			post_ist_sales_invoice(CASES, accounts, name, CUSTOMER, day, items, **fields)

		def payment(name: str, day: str, allocations, moves=(), **fields):
			post_ist_payment_entry(CASES, accounts, name, CUSTOMER, day, allocations, moves, **fields)

		full = ("8400", "1000.00", "1766", "190.00")
		invoice("RE-F-1", "2027-01-20", full)
		payment("ZE-F-1", "2027-01-25", [("RE-F-1", "1190.00")], [("RE-F-1", "1766", "1776", "190.00")])
		cancel_ist_payment("ZE-F-1", "2027-02-03")
		invoice(
			"RE-F-2",
			"2027-02-01",
			full,
			is_pos=1,
			base_write_off_amount="0.50",
			base_rounding_adjustment="0.01",
		)
		post_sales_invoice(CASES, "RE-F-3", CUSTOMER, "2027-02-02", [], items=[(accounts["8400"], "100.00")])
		invoice("RE-F-4", "2027-02-03", full)
		payment("ZE-F-4", "2027-02-05", [], [("RE-F-4", "1766", "1776", "190.00")], unallocated="1190.00")
		unreconcile_payment(CASES, "UNR-F-4", "ZE-F-4", ["RE-F-4"])
		payment("ZE-F-5", "2027-02-06", [], unallocated="1190.00", payment_type="Pay")
		invoice("RE-F-6", "2027-02-07", full)
		post_customer_journal_entry(
			CASES,
			"JV-F-6",
			"2027-02-08",
			[(accounts["1200"], "1190.00", 0, None), (accounts["1400"], 0, "1190.00", CUSTOMER, "RE-F-6")],
		)
		invoice("RE-F-7", "2027-02-09", full)
		payment(
			"ZE-F-7",
			"2027-02-10",
			[("RE-F-7", "1180.00")],
			[("RE-F-7", "1766", "1776", "188.40")],
			deductions=[(accounts["8400"], "10.00")],
			paid_from_account_currency="USD",
		)
		insert_record(
			"Advance Taxes and Charges",
			name="ZE-F-7-tax-9",
			parent="ZE-F-7",
			parenttype="Payment Entry",
			parentfield="taxes",
			idx=9,
			docstatus=1,
			charge_type="On Paid Amount",
			account_head=accounts["1776"],
			add_deduct_tax="Add",
			included_in_paid_amount=1,
			tax_amount="1.00",
			description="Umbuchung RE-F-7",
		)
		invoice("RE-F-8", "2027-01-05", full, is_opening="Yes")
		payment("ZE-F-8", "2027-02-11", [("RE-F-8", "1190.00")], [("RE-F-8", "1766", "1776", "190.00")])
		payment("ZE-F-9", "2027-02-12", [], orders=[("SO-F-9", "1190.00")])
		invoice("RE-F-10", "2027-02-12", full)
		payment(
			"ZE-F-10",
			"2027-02-13",
			[("RE-F-10", "1190.00")],
			[("RE-F-10", "1766", "1776", "190.00")],
			unallocated="100.00",
			orders=[("SO-F-10", "500.00")],
		)
		post_customer_journal_entry(
			CASES,
			"JV-F-11",
			"2027-02-14",
			[(accounts["1200"], "500.00", 0, None), (accounts["1400"], 0, "500.00", CUSTOMER)],
		)
		post_customer_journal_entry(
			CASES,
			"JV-F-12",
			"2027-02-15",
			[(accounts["8400"], "100.00", 0, None), (accounts["1400"], 0, "100.00", CUSTOMER)],
		)
		post_customer_journal_entry(
			CASES,
			"JV-F-13",
			"2027-02-16",
			[(accounts["8400"], "300.00", 0, None), (accounts["1400"], 0, "300.00", CUSTOMER)],
		)
		frappe.db.set_value(
			"Journal Entry Account",
			"JV-F-13-2",
			{"is_advance": "Yes", "reference_type": "Sales Order", "reference_name": "SO-F-13"},
		)

	def receipt(self, payment: str, found=None) -> Receipt:
		(receipt,) = [row for row in (found or case_receipts()).receipts if row.payment == payment]
		return receipt

	def test_a_payment_cancelled_in_the_next_month_after_its_period_was_filed(self):
		for period in (FEBRUARY, (date(2027, 1, 1), date(2027, 1, 31))):
			with self.subTest(period=period):
				receipt = self.receipt("Payment Entry:ZE-F-1", case_receipts(period))
				self.assertEqual(receipt.cancelled_on, date(2027, 2, 3))
				self.assertEqual(receipt.period, Period.month(2027, 1))
				self.assertEqual(receipt.period_filed_on, date(2027, 2, 10))
				self.assertEqual(receipt.invoice, "RE-F-1")
		self.assertNotIn("Payment Entry:ZE-F-1", {line.payment for line in case_receipts().transfers})

	def test_the_sales_invoices_of_the_period_with_the_facts_of_their_cases(self):
		found = {invoice.invoice: invoice for invoice in case_receipts().invoices}
		self.assertEqual(
			found["Sales Invoice:RE-F-2"],
			SalesInvoice(
				"Sales Invoice:RE-F-2",
				party=CUSTOMER,
				is_pos=True,
				write_off=d("0.50"),
				rounding_adjustment=d("0.01"),
				has_taxes=True,
				accounts=("8400",),
			),
		)
		self.assertEqual(
			found["Sales Invoice:RE-F-3"],
			SalesInvoice("Sales Invoice:RE-F-3", party=CUSTOMER, has_taxes=False, accounts=("8400",)),
		)
		self.assertNotIn("Sales Invoice:RE-F-1", found)

	def test_an_allocation_undone_while_the_payment_and_its_move_stand(self):
		found = case_receipts()
		receipt = self.receipt("Payment Entry:ZE-F-4", found)
		self.assertEqual((receipt.invoice, receipt.unallocated), ("", d("1190.00")))
		self.assertEqual(receipt.unreconciled, ("RE-F-4",))
		self.assertEqual(len([line for line in found.transfers if line.payment == receipt.payment]), 2)

	def test_a_payment_to_a_customer(self):
		receipt = self.receipt("Payment Entry:ZE-F-5")
		self.assertTrue(receipt.to_customer)
		self.assertEqual((receipt.invoice, receipt.unallocated), ("", d("1190.00")))

	def test_a_journal_entry_on_the_receivable_of_a_sales_invoice(self):
		receipt = self.receipt("Journal Entry:JV-F-6")
		self.assertEqual(
			(receipt.invoice, receipt.allocated, receipt.party), ("RE-F-6", d("1190.00"), CUSTOMER)
		)
		self.assertEqual(dict(receipt.invoice_tax), {"1766": d("190.00")})

	def test_an_amount_allocated_to_a_sales_order_is_not_allocated_to_an_invoice(self):
		"""ERPNext 16 counts an amount allocated to a Sales Order as allocated, so that the Payment Entry has no amount
		not allocated; the reader gives it as an amount not allocated to an invoice, with the order it names."""
		found = case_receipts()
		self.assertEqual(
			[
				(receipt.invoice, receipt.allocated, receipt.unallocated, receipt.other_references)
				for receipt in paid_by(found, "ZE-F-9")
			],
			[("", d("0.00"), d("1190.00"), ("Sales Order:SO-F-9",))],
		)
		self.assertEqual(
			[
				(receipt.invoice, receipt.allocated, receipt.unallocated, receipt.other_references)
				for receipt in paid_by(found, "ZE-F-10")
			],
			[("RE-F-10", d("1190.00"), d("600.00"), ("Sales Order:SO-F-10",))],
		)

	def test_a_journal_entry_that_credits_a_customer_with_money_received_or_as_an_advance(self):
		"""A Journal Entry that credits a customer without naming a Sales Invoice, and that posts on a bank or cash
		account or marks the row as an advance („Is Advance“, which ERPNext 16 asks for on such a row), is a receipt
		without an invoice; one that does neither, such as a reduction of the revenue, is no receipt."""
		found = case_receipts()
		received = {receipt.payment: receipt for receipt in found.receipts}
		self.assertEqual(
			[
				(
					receipt.invoice,
					receipt.allocated,
					receipt.unallocated,
					receipt.party,
					receipt.other_references,
				)
				for receipt in (received["Journal Entry:JV-F-11"], received["Journal Entry:JV-F-13"])
			],
			[
				("", d("0.00"), d("500.00"), CUSTOMER, ()),
				("", d("0.00"), d("300.00"), CUSTOMER, ("Sales Order:SO-F-13",)),
			],
		)
		self.assertNotIn("Journal Entry:JV-F-12", received)

	def test_a_row_outside_the_form_of_a_move_a_deduction_and_a_currency(self):
		found = case_receipts()
		self.assertIn(
			TransferLine(
				"Payment Entry:ZE-F-7", "1776", "On Paid Amount", True, "Add", d("1.00"), "Umbuchung RE-F-7"
			),
			found.transfers,
		)
		receipt = self.receipt("Payment Entry:ZE-F-7", found)
		self.assertEqual((receipt.deductions, receipt.currency), (d("10.00"), "USD"))

	def test_a_payment_of_an_opening_invoice_or_of_one_dated_before_the_books(self):
		self.assertTrue(self.receipt("Payment Entry:ZE-F-8").invoice_before_start)
		self.assertFalse(self.receipt("Payment Entry:ZE-F-7").invoice_before_start)
		self.assertFalse(
			self.receipt(
				"Payment Entry:ZE-F-7", case_receipts(books_start=date(2027, 2, 9))
			).invoice_before_start
		)
		self.assertTrue(
			self.receipt(
				"Payment Entry:ZE-F-7", case_receipts(books_start=date(2027, 2, 10))
			).invoice_before_start
		)


SETTLING = "Steuerbote Test Ist-Ausgleich GmbH"
JANUARY = (date(2027, 1, 1), date(2027, 1, 31))


class SettlingTest(IntegrationTestCase):
	"""What is open of an invoice before a payment, once a payment before it was cancelled or the invoice has a credit
	note with an open amount of its own, as ERPNext 16 makes one (update_outstanding_for_self)."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.accounts = make_ist_company(SETTLING, "STIG")
		if not frappe.db.exists("Customer", CUSTOMER):
			make_customer(CUSTOMER, "Germany")

	def setUp(self):
		frappe.db.savepoint("ist_settling_test")
		self.addCleanup(frappe.db.rollback, save_point="ist_settling_test")

	def invoice(self, name: str, day: str, net: str = "1000.00", tax: str = "190.00", **fields):
		items = [("8400", net, "1766", tax)]
		post_ist_sales_invoice(SETTLING, self.accounts, name, CUSTOMER, day, items, **fields)

	def credit_note(self, name: str, day: str, invoice: str):
		self.invoice(
			name, day, "-100.00", "-19.00", is_return=1, return_against=invoice, update_outstanding_for_self=1
		)

	def payment(self, name: str, day: str, *paid: tuple[str, str, str]):
		"""A Payment Entry per (invoice, amount allocated, tax moved)."""
		post_ist_payment_entry(
			SETTLING,
			self.accounts,
			name,
			CUSTOMER,
			day,
			[(invoice, amount) for invoice, amount, _tax in paid],
			[(invoice, "1766", "1776", tax) for invoice, _amount, tax in paid],
		)

	def offset(self, name: str, day: str, amount: str, money: str = "0"):
		offset_credit_note(
			SETTLING, self.accounts, name, CUSTOMER, day, "RE-G-1", "GS-G-1", Decimal(amount), Decimal(money)
		)

	def read(self, period: tuple[date, date] = JANUARY):
		return load_receipts(SETTLING, *period, NOT_DUE, ist_from_2027, monthly_unfiled)

	def facts(self, payment: str, period: tuple[date, date] = JANUARY) -> dict[str, tuple]:
		"""Per invoice of a payment its tax, what is open before it and whether it settles the invoice."""
		return {
			row.invoice: (dict(row.invoice_tax), row.outstanding, row.settles)
			for row in paid_by(self.read(period), payment)
		}

	def open_items(self, day: date = JANUARY[1]) -> dict[str, tuple]:
		return {
			item.invoice: (dict(item.invoice_tax), dict(item.transferred), item.settled)
			for item in open_sales_invoices(SETTLING, day, NOT_DUE)
		}

	def test_a_payment_entered_again_after_its_cancellation_finds_the_invoice_open(self):
		frappe.db.savepoint("entered_again")
		for immutable in (True, False):
			for cancelled_on in ("2027-01-20", "2027-01-25"):
				with self.subTest(immutable=immutable, cancelled_on=cancelled_on):
					frappe.db.rollback(save_point="entered_again")
					self.invoice("RE-G-1", "2027-01-10")
					self.payment("ZE-G-1", "2027-01-20", ("RE-G-1", "1190.00", "190.00"))
					cancel_ist_payment("ZE-G-1", cancelled_on, immutable)
					self.payment("ZE-G-2", "2027-01-20", ("RE-G-1", "1190.00", "190.00"))
					self.assertEqual(
						self.facts("ZE-G-2"), {"RE-G-1": ({"1766": d("190.00")}, d("1190.00"), True)}
					)
					self.assertEqual(self.open_items(), {})

	def test_a_part_payment_entered_again_after_its_cancellation_does_not_settle(self):
		frappe.db.savepoint("entered_again")
		for immutable in (True, False):
			for cancelled_on in ("2027-01-20", "2027-01-25"):
				with self.subTest(immutable=immutable, cancelled_on=cancelled_on):
					frappe.db.rollback(save_point="entered_again")
					self.invoice("RE-G-1", "2027-01-10")
					self.payment("ZE-G-1", "2027-01-20", ("RE-G-1", "595.00", "95.00"))
					cancel_ist_payment("ZE-G-1", cancelled_on, immutable)
					self.payment("ZE-G-2", "2027-01-20", ("RE-G-1", "595.00", "95.00"))
					self.assertEqual(
						self.facts("ZE-G-2"), {"RE-G-1": ({"1766": d("190.00")}, d("1190.00"), False)}
					)
					self.assertEqual(
						self.open_items(), {"RE-G-1": ({"1766": d("190.00")}, {"1766": d("95.00")}, False)}
					)

	def test_a_cancelled_payment_is_nothing_given_back_a_credit_note(self):
		self.invoice("RE-G-1", "2027-01-10")
		self.payment("ZE-G-1", "2027-01-20", ("RE-G-1", "1190.00", "190.00"))
		self.credit_note("GS-G-1", "2027-01-21", "RE-G-1")
		cancel_ist_payment("ZE-G-1", "2027-01-25")
		(note,) = self.read().credit_notes
		self.assertEqual(note.given_back, d("0.00"))

	def test_a_credit_note_settled_with_its_invoice_keeps_its_tax_to_itself(self):
		self.invoice("RE-G-1", "2027-01-10")
		self.credit_note("GS-G-1", "2027-01-15", "RE-G-1")
		self.payment("ZE-G-1", "2027-01-20", ("RE-G-1", "1190.00", "190.00"), ("GS-G-1", "-119.00", "-19.00"))
		self.assertEqual(
			self.facts("ZE-G-1"),
			{
				"RE-G-1": ({"1766": d("190.00")}, d("1190.00"), True),
				"GS-G-1": ({"1766": d("-19.00")}, d("-119.00"), True),
			},
		)
		self.assertEqual(self.open_items(), {})

	def test_a_credit_note_settled_in_part_with_its_invoice(self):
		self.invoice("RE-G-1", "2027-01-10")
		self.credit_note("GS-G-1", "2027-01-15", "RE-G-1")
		self.payment("ZE-G-1", "2027-01-20", ("RE-G-1", "595.00", "95.00"), ("GS-G-1", "-59.50", "-9.50"))
		found = self.facts("ZE-G-1")
		self.assertEqual(found["GS-G-1"], ({"1766": d("-19.00")}, d("-119.00"), False))
		self.assertEqual((found["RE-G-1"][0], found["RE-G-1"][2]), ({"1766": d("190.00")}, False))
		(note,) = [row for row in paid_by(self.read(), "ZE-G-1") if row.invoice == "GS-G-1"]
		self.assertEqual(note.invoice_accounts, ("1766", "8400"))
		self.assertEqual(self.open_items(), {"RE-G-1": ({"1766": d("171.00")}, {"1766": d("85.50")}, False)})

	def test_a_payment_of_the_whole_invoice_beside_its_open_credit_note_is_more_than_is_open(self):
		self.invoice("RE-G-1", "2027-01-10")
		self.credit_note("GS-G-1", "2027-01-15", "RE-G-1")
		self.payment("ZE-G-1", "2027-01-20", ("RE-G-1", "1190.00", "190.00"))
		self.assertEqual(self.facts("ZE-G-1"), {"RE-G-1": ({"1766": d("190.00")}, d("1071.00"), True)})

	def test_a_journal_entry_that_offsets_the_credit_note_of_the_invoice_names_it(self):
		self.invoice("RE-G-1", "2027-01-10")
		self.credit_note("GS-G-1", "2027-01-15", "RE-G-1")
		self.offset("JV-G-1", "2027-01-16", "119.00")
		self.payment("ZE-G-1", "2027-01-20", ("RE-G-1", "1071.00", "171.00"))
		(journal,) = [row for row in self.read().receipts if row.payment == "Journal Entry:JV-G-1"]
		self.assertEqual(journal.offsets, "GS-G-1")
		self.assertEqual(self.facts("ZE-G-1"), {"RE-G-1": ({"1766": d("171.00")}, d("1071.00"), True)})
		self.assertEqual(self.open_items(), {})

	def test_a_credit_note_offset_before_another_is_nothing_received(self):
		self.invoice("RE-G-1", "2027-01-10")
		self.credit_note("GS-G-1", "2027-01-15", "RE-G-1")
		self.offset("JV-G-1", "2027-01-16", "119.00")
		self.credit_note("GS-G-2", "2027-01-17", "RE-G-1")
		self.assertEqual(
			{note.credit_note: note.given_back for note in self.read().credit_notes},
			{"Sales Invoice:GS-G-1": d("0.00"), "Sales Invoice:GS-G-2": d("0.00")},
		)

	def test_a_journal_entry_that_offsets_a_part_or_moves_money_names_no_credit_note(self):
		frappe.db.savepoint("no_offset")
		for amount, money in (("59.50", "0"), ("119.00", "100.00")):
			with self.subTest(amount=amount, money=money):
				frappe.db.rollback(save_point="no_offset")
				self.invoice("RE-G-1", "2027-01-10")
				self.credit_note("GS-G-1", "2027-01-15", "RE-G-1")
				self.offset("JV-G-1", "2027-01-16", amount, money)
				(journal,) = [row for row in self.read().receipts if row.payment == "Journal Entry:JV-G-1"]
				self.assertEqual(journal.offsets, "")

	def test_a_journal_entry_that_offsets_the_credit_note_of_another_invoice_names_none(self):
		self.invoice("RE-G-1", "2027-01-10")
		self.invoice("RE-G-2", "2027-01-10")
		self.credit_note("GS-G-1", "2027-01-15", "RE-G-2")
		self.offset("JV-G-1", "2027-01-16", "119.00")
		(journal,) = [row for row in self.read().receipts if row.payment == "Journal Entry:JV-G-1"]
		self.assertEqual(journal.offsets, "")


REDUCED = "Steuerbote Test Ist-Minderung GmbH"


class ReductionsTest(IntegrationTestCase):
	"""What takes tax off the account not yet due beside the moves of the payments: a cash discount in the Payment Entry,
	a Journal Entry that writes a bad debt off, an opening entry, and what a credit note leaves to refund. Each case is
	built as ERPNext 16 leaves its vouchers."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.accounts = make_ist_company(REDUCED, "STIM")
		for number, label, root_type in (
			("2400", "Forderungsverluste", "Expense"),
			("4970", "Nebenkosten des Geldverkehrs", "Expense"),
			("8736", "Gewährte Skonti 19 % USt", "Income"),
			("1360", "Geldtransit", "Asset"),
			("9000", "Saldenvorträge", "Liability"),
		):
			cls.accounts[number] = frappe.db.get_value(
				"Account", {"company": REDUCED, "account_number": number}
			) or make_account(REDUCED, number, label, root_type)
		if not frappe.db.exists("Customer", CUSTOMER):
			make_customer(CUSTOMER, "Germany")

	def setUp(self):
		frappe.db.savepoint("ist_reductions_test")
		self.addCleanup(frappe.db.rollback, save_point="ist_reductions_test")

	def invoice(self, name: str, day: str, net: str = "1000.00", tax: str = "190.00", **fields):
		items = [("8400", net, "1766", tax)]
		post_ist_sales_invoice(REDUCED, self.accounts, name, CUSTOMER, day, items, **fields)

	def payment(self, name: str, day: str, paid, **fields):
		"""A Payment Entry of (invoice, amount allocated, tax moved) per invoice."""
		deductions = [(self.accounts[number], amount) for number, amount in fields.pop("deductions", ())]
		post_ist_payment_entry(
			REDUCED,
			self.accounts,
			name,
			CUSTOMER,
			day,
			[(invoice, amount) for invoice, amount, _tax in paid],
			[(invoice, "1766", "1776", tax) for invoice, _amount, tax in paid if tax],
			deductions=deductions,
			**fields,
		)

	def journal(self, name: str, day: str, *rows):
		"""A Journal Entry of (account number, debit, credit) and, on the customer, its invoice or "" after them; what it
		takes off an invoice or adds to it goes to the open items."""
		post_customer_journal_entry(
			REDUCED,
			name,
			day,
			[
				(
					self.accounts[number],
					debit,
					credit,
					CUSTOMER if invoice else None,
					*[i for i in invoice if i],
				)
				for number, debit, credit, *invoice in rows
			],
		)
		for _number, debit, credit, *invoice in rows:
			if invoice and invoice[0]:
				post_receivable(
					REDUCED,
					"Journal Entry",
					name,
					day,
					self.accounts["1400"],
					CUSTOMER,
					invoice[0],
					Decimal(debit) - Decimal(credit),
				)

	def read(self, period=FEBRUARY, charges=("4970",), taxation=ist_from_2027):
		return load_receipts(REDUCED, *period, NOT_DUE, taxation, monthly_unfiled, charges=charges)

	def receipts(self, *args, **kwargs) -> dict[str, Receipt]:
		return {receipt.payment: receipt for receipt in self.read(*args, **kwargs).receipts}

	def open_items(self, day: date = FEBRUARY[1]) -> dict[str, OpenInvoice]:
		return {item.invoice: item for item in open_sales_invoices(REDUCED, day, NOT_DUE)}

	def test_a_cash_discount_with_its_tax_leaves_no_rest(self):
		"""1,190.00 less 2 %: ERPNext allocates 1,190.00 and deducts 20.00 from the revenue and 3.80 from the tax
		(book_tax_discount_loss); 186.20 are moved, and the invoice has no tax left."""
		self.invoice("RE-M-1", "2027-01-10")
		self.payment(
			"ZE-M-1",
			"2027-02-05",
			[("RE-M-1", "1190.00", "186.20")],
			deductions=[("8736", "20.00"), ("1766", "3.80")],
		)
		receipt = self.receipts()["Payment Entry:ZE-M-1"]
		self.assertEqual(dict(receipt.reduced), {"1766": d("3.80")})
		self.assertEqual(dict(receipt.invoice_tax), {"1766": d("190.00")})
		self.assertEqual(receipt.deductions, d("23.80"))
		self.assertEqual(self.open_items(), {})
		self.assertEqual(not_due_balances(REDUCED, FEBRUARY[1], NOT_DUE)["1766"], d("0.00"))

	def test_the_deductions_of_a_payment_of_two_invoices_name_theirs(self):
		for name in ("RE-M-1", "RE-M-2"):
			self.invoice(name, "2027-01-10")
		self.payment(
			"ZE-M-1",
			"2027-02-05",
			[("RE-M-1", "1190.00", "186.20"), ("RE-M-2", "1190.00", "190.00")],
			deductions=[("1766", "3.80")],
		)
		self.assertEqual(sorted(self.open_items()), ["RE-M-1"])
		frappe.db.set_value("Payment Entry Deduction", "ZE-M-1-deduction-1", "description", "Skonto RE-M-1")
		self.assertEqual(self.open_items(), {})

	def test_a_charge_of_the_bank_is_no_discount(self):
		self.invoice("RE-M-1", "2027-01-10")
		self.payment(
			"ZE-M-1", "2027-02-05", [("RE-M-1", "1190.00", "190.00")], deductions=[("4970", "10.00")]
		)
		self.assertEqual(self.receipts()["Payment Entry:ZE-M-1"].deductions, d("0.00"))
		self.assertEqual(self.receipts(charges=())["Payment Entry:ZE-M-1"].deductions, d("10.00"))

	def test_a_bad_debt_written_off_with_its_tax_leaves_no_rest(self):
		self.invoice("RE-M-1", "2027-01-10")
		self.journal(
			"JV-M-1",
			"2027-02-06",
			("2400", "1000.00", "0"),
			("1766", "190.00", "0"),
			("1400", "0", "1190.00", "RE-M-1"),
		)
		self.assertEqual(list(self.open_items(date(2027, 2, 5))), ["RE-M-1"])
		self.assertEqual(self.open_items(), {})

	def test_a_write_off_of_a_part_lowers_the_tax_of_the_later_payment(self):
		"""Of 1,190.00 a half is written off with its 95.00; the payment of the other half settles the invoice and moves
		the 95.00 that are left. A Journal Entry that names the invoice only in the remark of its row counts as well."""
		self.invoice("RE-M-1", "2027-01-10")
		self.journal("JV-M-1", "2027-02-06", ("2400", "500.00", "0"), ("1400", "0", "500.00", "RE-M-1"))
		self.journal("JV-M-2", "2027-02-06", ("1766", "95.00", "0"), ("2400", "0", "95.00"))
		self.journal("JV-M-3", "2027-02-06", ("2400", "95.00", "0"), ("1400", "0", "95.00", "RE-M-1"))
		frappe.db.set_value("Journal Entry Account", "JV-M-2-1", "user_remark", "Ausfall zu RE-M-1")
		self.payment("ZE-M-1", "2027-02-10", [("RE-M-1", "595.00", "95.00")])
		receipt = self.receipts()["Payment Entry:ZE-M-1"]
		self.assertEqual(
			(dict(receipt.invoice_tax), receipt.settles, dict(receipt.reduced)),
			({"1766": d("95.00")}, True, {}),
		)
		self.assertEqual(self.open_items(), {})

	def test_a_returned_direct_debit_as_a_journal_entry_is_a_payment_to_the_customer(self):
		self.invoice("RE-M-1", "2027-01-10")
		self.payment("ZE-M-1", "2027-01-20", [("RE-M-1", "1190.00", "190.00")])
		self.journal("JV-M-1", "2027-02-06", ("1400", "1190.00", "0", "RE-M-1"), ("1200", "0", "1190.00"))
		self.journal("JV-M-2", "2027-02-07", ("1400", "50.00", "0", ""), ("1360", "0", "50.00"))
		found = self.receipts()
		self.assertEqual(
			(found["Journal Entry:JV-M-1"].to_customer, found["Journal Entry:JV-M-1"].invoice),
			(True, "RE-M-1"),
		)
		other = found["Journal Entry:JV-M-2"]
		self.assertEqual((other.to_customer, other.invoice, other.unallocated), (True, "", d("50.00")))

	def test_a_journal_entry_that_invoices_or_opens_the_books_pays_nobody(self):
		self.journal("JV-M-1", "2027-02-06", ("1400", "119.00", "0", ""), ("8400", "0", "119.00"))
		self.journal("JV-M-2", "2027-02-06", ("1400", "119.00", "0", ""), ("9000", "0", "119.00"))
		self.journal("JV-M-3", "2027-02-06", ("1400", "0", "119.00", ""), ("9000", "119.00", "0"))
		for name in ("JV-M-2", "JV-M-3"):
			frappe.db.set_value("Journal Entry", name, "is_opening", "Yes")
		self.assertEqual(self.receipts(), {})

	def test_a_receipt_over_a_clearing_account_without_an_invoice_is_an_advance(self):
		"""A payment service settles into an account in transit, which has no account type of a bank."""
		self.journal("JV-M-1", "2027-02-06", ("1360", "1190.00", "0"), ("1400", "0", "1190.00", ""))
		receipt = self.receipts()["Journal Entry:JV-M-1"]
		self.assertEqual(
			(receipt.invoice, receipt.unallocated, receipt.to_customer), ("", d("1190.00"), False)
		)

	def test_the_cents_between_a_credit_note_and_the_moves_are_named_as_rounding(self):
		"""100.03 + 19.01 less a credit note of 20.02 + 3.80 with an open amount of its own: the payment of 95.22 moves
		15.20, and the tax after the note is 15.21."""
		self.invoice("RE-M-1", "2027-01-10", "100.03", "19.01")
		self.invoice(
			"GS-M-1",
			"2027-01-15",
			"-20.02",
			"-3.80",
			is_return=1,
			return_against="RE-M-1",
			update_outstanding_for_self=1,
		)
		self.payment("ZE-M-1", "2027-02-05", [("RE-M-1", "95.22", "15.20")])
		item = self.open_items()["RE-M-1"]
		self.assertEqual((item.settled, item.rounding, item.refundable), (True, d("0.01"), False))
		self.assertTrue(item.explains(item.rest("1766")))

	def test_a_credit_note_after_the_payment_is_refundable_and_gives_back_what_was_paid(self):
		self.invoice("RE-M-1", "2027-01-10")
		self.payment("ZE-M-1", "2027-01-20", [("RE-M-1", "1190.00", "190.00")])
		for own in (0, 1):
			with self.subTest(own=own):
				name = f"GS-M-{own}"
				frappe.db.savepoint("credit_note")
				self.invoice(
					name,
					"2027-02-01",
					"-200.00",
					"-38.00",
					is_return=1,
					return_against="RE-M-1",
					update_outstanding_for_self=own,
				)
				(note,) = self.read().credit_notes
				self.assertEqual(note.given_back, d("238.00"))
				item = self.open_items()["RE-M-1"]
				self.assertEqual(
					(item.settled, item.refundable, item.rest("1766")), (True, True, d("-38.00"))
				)
				frappe.db.rollback(save_point="credit_note")

	def test_a_credit_note_over_the_open_rest_gives_nothing_back(self):
		self.invoice("RE-M-1", "2027-01-10")
		self.payment("ZE-M-1", "2027-01-20", [("RE-M-1", "500.00", "79.83")])
		self.invoice("GS-M-1", "2027-02-01", "-579.83", "-110.17", is_return=1, return_against="RE-M-1")
		(note,) = self.read().credit_notes
		self.assertEqual(note.given_back, d("0.00"))
		self.assertEqual(self.open_items(), {})

	def test_a_credit_note_without_an_invoice_is_refundable_until_it_is_paid(self):
		self.invoice("GS-M-1", "2027-02-01", "-100.00", "-19.00", is_return=1)
		item = self.open_items()["GS-M-1"]
		self.assertEqual((item.refundable, item.rest("1766")), (True, d("-19.00")))

	def test_an_opening_balance_goes_with_the_payments_of_the_opening_invoices(self):
		self.journal("JV-M-1", "2027-01-01", ("9000", "209.00", "0"), ("1766", "0", "209.00"))
		frappe.db.set_value("GL Entry", {"voucher_no": "JV-M-1"}, "is_opening", "Yes")
		frappe.db.set_value("Journal Entry", "JV-M-1", "is_opening", "Yes")
		post_sales_invoice(
			REDUCED,
			"RE-M-1",
			CUSTOMER,
			"2026-12-10",
			[(self.accounts["1400"], "1190.00", 0), (self.accounts["9000"], 0, "1190.00")],
			items=[(self.accounts["9000"], "1190.00")],
			is_opening="Yes",
		)
		self.assertEqual(opening_balances(REDUCED, FEBRUARY[1], NOT_DUE), {"1766": d("209.00")})
		self.payment("ZE-M-1", "2027-02-05", [("RE-M-1", "1190.00", "190.00")])
		self.assertEqual(opening_balances(REDUCED, FEBRUARY[1], NOT_DUE), {"1766": d("19.00")})
		self.assertEqual(opening_balances(COMPANY, FEBRUARY[1], NOT_DUE), {})

	def test_a_payment_before_its_invoice_finds_it_open(self):
		"""An advance allocated to the invoice later: the invoice is open with its whole amount, and the move with the
		word „Anzahlung“ is that of the one invoice."""
		self.payment("ZE-M-1", "2027-02-10", [("RE-M-1", "1190.00", "190.00")])
		self.invoice("RE-M-1", "2027-03-05")
		frappe.db.set_value(
			"Advance Taxes and Charges", {"parent": "ZE-M-1"}, "description", "Anzahlung 19 %"
		)
		receipt = self.receipts()["Payment Entry:ZE-M-1"]
		self.assertEqual((receipt.outstanding, receipt.settles), (d("1190.00"), True))
		self.assertEqual(self.open_items(MARCH[1]), {})

	def test_money_received_in_another_period_than_posted_is_named_with_its_day(self):
		self.invoice("RE-M-1", "2027-01-10")
		for name, reference, expected in (
			("ZE-M-1", "2027-01-31", date(2027, 1, 31)),
			("ZE-M-2", "2027-02-02", None),
			("ZE-M-3", None, None),
		):
			with self.subTest(reference=reference):
				self.payment(name, "2027-02-01", [("RE-M-1", "119.00", "19.00")], reference_date=reference)
				self.assertEqual(self.receipts()[f"Payment Entry:{name}"].received_on, expected)

	def test_a_cancelled_payment_of_a_deleted_invoice_is_read(self):
		"""ERPNext lets a cancelled invoice be deleted whose payments are cancelled; the payment keeps its name."""
		self.invoice("RE-M-1", "2027-01-10")
		self.payment("ZE-M-1", "2027-01-20", [("RE-M-1", "1190.00", "190.00")])
		cancel_ist_payment("ZE-M-1", "2027-02-03", immutable=False)
		for doctype, filters in (
			("Sales Invoice", {"name": "RE-M-1"}),
			("GL Entry", {"voucher_no": "RE-M-1"}),
			("Payment Ledger Entry", {"voucher_no": "RE-M-1"}),
		):
			frappe.db.delete(doctype, filters)
		receipt = self.receipts()["Payment Entry:ZE-M-1"]
		self.assertEqual((receipt.invoice, receipt.cancelled_on), ("RE-M-1", date(2027, 2, 3)))
