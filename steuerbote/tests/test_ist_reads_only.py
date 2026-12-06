"""Bei Ist-Versteuerung Steuerbote reads the payments and the moves of the tax and books nothing: no hook runs on a
Payment Entry, a GL Entry or the writing of a Journal Entry, and the readers of steuerbote/invoices.py only select.
The move from the account not yet due to the due one is booked by the books themselves, in the Payment Entry (DATEV
Dok.-Nr. 1080673). The company, its customer, its invoices and every amount are invented."""

from datetime import date
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from steuerbote import hooks, invoices
from steuerbote.tests.helpers import (
	cancel_ist_payment,
	make_customer,
	make_ist_company,
	post_ist_payment_entry,
	post_ist_sales_invoice,
)
from steuerbote.ustva.mapping import Taxation
from steuerbote.ustva.period import Period

COMPANY = "Steuerbote Test Ist-Nur-Lesen GmbH"
CUSTOMER = "Steuerbote Ist-Kunde Lesen"
NOT_DUE = ("1766", "1761")
BOOKINGS = ("GL Entry", "Payment Ledger Entry", "Payment Entry", "Journal Entry")


class IstReadsOnlyTest(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		accounts = make_ist_company(COMPANY, "STNL")
		if not frappe.db.exists("Customer", CUSTOMER):
			make_customer(CUSTOMER, "Germany")
		full = [("8400", "1000.00", "1766", "190.00")]
		post_ist_sales_invoice(COMPANY, accounts, "RE-NL-1", CUSTOMER, "2027-01-10", full)
		post_ist_payment_entry(
			COMPANY,
			accounts,
			"ZE-NL-1",
			CUSTOMER,
			"2027-02-05",
			[("RE-NL-1", "595.00")],
			[("RE-NL-1", "1766", "1776", "95.00")],
		)
		post_ist_sales_invoice(COMPANY, accounts, "RE-NL-2", CUSTOMER, "2027-01-12", full)
		post_ist_payment_entry(
			COMPANY,
			accounts,
			"ZE-NL-2",
			CUSTOMER,
			"2027-02-06",
			[("RE-NL-2", "1190.00")],
			[("RE-NL-2", "1766", "1776", "190.00")],
		)
		cancel_ist_payment("ZE-NL-2", "2027-02-20")

	def test_no_hook_runs_on_a_payment_a_ledger_entry_or_the_writing_of_a_journal_entry(self):
		events = hooks.doc_events
		for doctype in (
			"*",
			"Payment Entry",
			"GL Entry",
			"Payment Ledger Entry",
			"Advance Taxes and Charges",
		):
			with self.subTest(doctype=doctype):
				self.assertNotIn(doctype, events)
		# The one hook on a Journal Entry runs when it is deleted and only unlinks it from the filings that proposed it.
		self.assertEqual(set(events["Journal Entry"]), {"on_trash"})
		self.assertFalse(hasattr(hooks, "regional_overrides"))
		overridden = getattr(hooks, "override_doctype_class", {})
		self.assertFalse(
			set(overridden) & {"Payment Entry", "Journal Entry", "GL Entry", "Payment Ledger Entry"}
		)

	def test_the_readers_bei_ist_only_select(self):
		counts = {doctype: frappe.db.count(doctype) for doctype in BOOKINGS}
		statements: list[str] = []
		sql = frappe.db.sql

		def recorded(query, *args, **kwargs):
			statements.append(str(query))
			return sql(query, *args, **kwargs)

		with patch.object(frappe.db, "sql", side_effect=recorded):
			found = invoices.load_receipts(
				COMPANY,
				date(2027, 2, 1),
				date(2027, 2, 28),
				NOT_DUE,
				lambda _year: Taxation.IST,
				lambda day: (Period.month(day.year, day.month), None),
			)
			open_items = invoices.open_sales_invoices(COMPANY, date(2027, 2, 28), NOT_DUE)
			balances = invoices.not_due_balances(COMPANY, date(2027, 2, 28), NOT_DUE)
		self.assertEqual(len(found.receipts), 2)
		self.assertEqual([item.invoice for item in open_items], ["RE-NL-1", "RE-NL-2"])
		self.assertEqual(set(balances), set(NOT_DUE))
		self.assertTrue(statements)
		for statement in statements:
			with self.subTest(statement=statement[:60]):
				self.assertRegex(statement.lstrip(), r"(?i)^select\b")
		self.assertEqual({doctype: frappe.db.count(doctype) for doctype in BOOKINGS}, counts)
