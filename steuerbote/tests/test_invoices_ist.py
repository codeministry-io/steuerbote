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

from steuerbote.invoices import RECEIPT_FIELDS, load_receipts, not_due_balances, open_sales_invoices
from steuerbote.tests.helpers import (
	make_customer,
	make_ist_company,
	post_ist_payment_entry,
	post_ist_sales_invoice,
)
from steuerbote.ustva.mapping import Taxation
from steuerbote.ustva.receipts import CreditNote, OpenInvoice, Receipt, TransferLine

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


def receipts_of(period: tuple[date, date]):
	return load_receipts(COMPANY, *period, NOT_DUE, ist_from_2027)


def paid_by(found, payment: str) -> list[Receipt]:
	return [receipt for receipt in found.receipts if receipt.payment == f"Payment Entry:{payment}"]


def moved_by(found, payment: str) -> list[TransferLine]:
	return [line for line in found.transfers if line.payment == f"Payment Entry:{payment}"]


class LoadReceiptsTest(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		accounts = make_ist_company(COMPANY, ABBR)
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
