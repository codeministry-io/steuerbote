"""The annual filings of a year bei Ist-Versteuerung (helpers.ist_year), on the Frappe test site with the invented company
of steuerbote/tests/annual_integration.py and the HGB-Taxonomie 6.9 installed: the Jahresabschluss with its
Offenlegung, the E-Bilanz, the Körperschaft- and the Gewerbesteuererklärung come from the ledger as they do under Soll
and read no taxation, since neither the HGB nor the tax laws of these returns ask for the kind of the Umsatzbesteuerung
(§ 16 Abs. 1 Satz 1 and § 20 UStG decide only when the Umsatzsteuer arises). At the closing date the company has an
invoice paid in November, whose tax a payment moved from the account not yet due to the due one, and an invoice of
December still open, whose tax stands on the account not yet due (DATEV Dok.-Nr. 1080673); the Balance Sheet Mapping
from the defaults gives that account the position steuerbote/ebilanz/defaults.py keeps for it. The Umsatzsteuererklärung
of a year bei Ist is the subject of annual_vat_return/test_ist_year.py. Every name, number and amount is invented.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from decimal import Decimal
from typing import Any
from unittest.mock import Mock, patch

import frappe
from frappe.model.document import Document
from frappe.tests import IntegrationTestCase

from steuerbote.deadlines.annual import KINDS
from steuerbote.steuerbote.doctype.vat_return_settings.vat_return_settings import VATReturnSettings
from steuerbote.steuerbote.report.offene_fristen.offene_fristen import execute
from steuerbote.tests import annual_integration as data
from steuerbote.tests.annual_integration import (
	AFTER_ADOPTION,
	COMPANY,
	CORPORATE,
	EBILANZ,
	REMARKS,
	TRADE,
	YEAR,
	calculated,
	money,
)
from steuerbote.tests.ebilanz import configured, taxonomy_root
from steuerbote.tests.helpers import (
	ist_year,
	make_account,
	make_customer,
	post_ist_payment_entry,
	post_ist_sales_invoice,
)
from steuerbote.ustva import Taxation

CUSTOMER = "Steuerbote Test Zusammenspiel Kunde"
# The accounts an invoice bei Ist needs beyond those of the company, by their number in SKR04 (DATEV-Kontenrahmen
# SKR04 2026): the receivables, the output tax at 19 % not yet due and due.
IST_ACCOUNTS = {
	"1200": ("Forderungen aus Lieferungen und Leistungen", "Asset", {"account_type": "Receivable"}),
	"3806": ("Umsatzsteuer 19 %", "Liability", {"account_type": "Tax"}),
	"3816": ("Umsatzsteuer nicht fällig 19 %", "Liability", {"account_type": "Tax"}),
}
PAID = "STZS-IST-RE-1"
OPEN = "STZS-IST-RE-2"
NOT_DUE_POSITION = "bs.eqLiab.accruals.tax.other"
"""The position ebilanz/defaults.py keeps for 3816 Umsatzsteuer nicht fällig 19 %."""
HORIZON = 365
"""Days from AFTER_ADOPTION to the end of 2027, which take in the Offenlegung of the Jahresabschluss 2026."""


def findings(doc: Document, names: dict[str, str]) -> list[tuple[Any, ...]]:
	return sorted(
		(row.code, row.severity, row.blocking, plain(row.reference, names), plain(row.text, names))
		for row in doc.findings
	)


def plain(value: object, names: dict[str, str]) -> str:
	"""A text with the names of the documents of one run replaced by their kind, so that two runs compare."""
	text = str(value or "")
	for name, kind in names.items():
		text = text.replace(name, kind)
	return text


def amounts(doc: Document, *fields: str) -> dict[str, Decimal]:
	return {field: money(doc.get(field)) for field in fields}


class TestAnnualIstYear(IntegrationTestCase):
	"""One class, so that the company and its books are made once; the test takes out its documents."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.enterClassContext(configured(taxonomy_root()))
		accounts = data.make_company_with_books()
		for number, (label, root_type, fields) in IST_ACCOUNTS.items():
			accounts[number] = make_account(COMPANY, number, label, root_type, **fields)
		mapping = frappe.get_doc("Balance Sheet Mapping", COMPANY)
		mapping.load_defaults()
		mapping.save(ignore_permissions=True)
		make_customer(CUSTOMER, "Germany")
		# post_ist_sales_invoice and post_ist_payment_entry name the bank 1200 and the receivables 1400, as in SKR03.
		ist = {**accounts, "1200": accounts["1800"], "1400": accounts["1200"]}
		post_ist_sales_invoice(COMPANY, ist, PAID, CUSTOMER, "2026-10-12", [("4400", "5000", "3816", "950")])
		post_ist_payment_entry(
			COMPANY,
			ist,
			"STZS-IST-ZE-1",
			CUSTOMER,
			"2026-11-05",
			[(PAID, "5950")],
			[(PAID, "3816", "3806", "950")],
		)
		post_ist_sales_invoice(
			COMPANY, ist, OPEN, CUSTOMER, "2026-12-15", [("4400", "10000", "3816", "1900")]
		)

	def setUp(self):
		super().setUp()
		self.addCleanup(data.discard)

	def the_year(self) -> dict[str, Any]:
		"""The annual filings of the year in the order of their work, as test_annual_year.py makes them, without the
		Umsatzsteuererklärung; each with its findings and amounts, the names of its documents replaced by their kind."""
		corporate = calculated(CORPORATE, remarks=REMARKS)
		first = amounts(corporate, "zve", "kst", "solz", "kst_balance", "solz_balance")
		data.submitted_provisions(corporate)
		with self.freeze_time(AFTER_ADOPTION):
			accounts = data.festgestellt()
		ebilanz = calculated(EBILANZ, remarks=REMARKS)
		corporate.reload()
		corporate.calculate()
		corporate.reload()
		trade = calculated(TRADE)
		with self.freeze_time(AFTER_ADOPTION):
			_columns, rows = execute({"company": COMPANY, "horizon": HORIZON})
		annual = {kind.value for kind in KINDS}
		names = {
			accounts.name: "<Jahresabschluss>",
			ebilanz.name: "<E-Bilanz>",
			corporate.name: "<Körperschaftsteuererklärung>",
			trade.name: "<Gewerbesteuererklärung>",
		}
		return {
			"Jahresabschluss": (
				findings(accounts, names),
				amounts(accounts, "bilanzsumme", "umsatzerloese", "net_income", "equity"),
				sorted(
					(row.statement, row.concept or row.label, money(row.amount), money(row.reported))
					for row in accounts.lines
				),
			),
			"E-Bilanz": (
				findings(ebilanz, names),
				plain(ebilanz.annual_accounts, names),
				amounts(
					ebilanz, "total_assets", "total_equity_and_liabilities", "net_income", "tax_net_income"
				),
				sorted((row.concept, money(row.computed), money(row.reported)) for row in ebilanz.positions),
				sorted((row.position, row.account_number, money(row.amount)) for row in ebilanz.accounts),
			),
			"Körperschaftsteuererklärung": (
				first,
				findings(corporate, names),
				plain(corporate.electronic_balance_sheet, names),
				amounts(corporate, "zve", "kst", "solz", "kst_balance", "solz_balance"),
				sorted(
					(row.feldkennung, money(row.form_amount), money(row.reported)) for row in corporate.lines
				),
			),
			"Gewerbesteuererklärung": (
				findings(trade, names),
				amounts(trade, "profit", "gewst", "balance"),
				sorted((row.feldkennung, money(row.form_amount), money(row.reported)) for row in trade.lines),
			),
			"Offene Fristen": sorted(
				(row["kind"], row["status"])
				for row in rows
				if row["kind"] in annual and row["period_label"] == str(YEAR)
			),
		}

	def test_the_annual_filings_of_a_year_bei_ist_are_those_under_soll_and_read_no_taxation(self):
		settings = frappe.get_doc("VAT Return Settings", COMPANY)
		self.assertIs(settings.taxation_for(YEAR), Taxation.SOLL)
		soll = self.the_year()
		data.discard()
		with watched_ist_year() as reader:
			self.assertIs(frappe.get_doc("VAT Return Settings", COMPANY).taxation_for(YEAR), Taxation.IST)
			reader.reset_mock()
			ist = self.the_year()
			self.assertEqual(reader.call_count, 0, "an annual filing read the taxation of its year")
		for kind, outcome in soll.items():
			with self.subTest(kind=kind):
				self.assertEqual(ist[kind], outcome)
		self.assertNotIn("Umsatzsteuererklärung", ist)

	def test_the_e_bilanz_of_a_year_bei_ist_puts_the_tax_not_yet_due_where_the_defaults_put_it(self):
		with watched_ist_year():
			ebilanz = calculated(EBILANZ, remarks=REMARKS)
		self.assertIn((NOT_DUE_POSITION, "3816", Decimal("1900.00")), self.accounts_of(ebilanz))
		(position,) = (row for row in ebilanz.positions if row.concept == NOT_DUE_POSITION)
		self.assertEqual(money(position.computed), Decimal("1900.00"))
		self.assertIn(
			("bs.eqLiab.liab.other.theroffTax", "3806", Decimal("950.00")), self.accounts_of(ebilanz)
		)
		mapped = {
			row.account_number: row.concept
			for row in frappe.get_doc("Balance Sheet Mapping", COMPANY).rules
			if row.account_number in IST_ACCOUNTS
		}
		self.assertEqual(mapped["3816"], NOT_DUE_POSITION)

	@staticmethod
	def accounts_of(ebilanz: Document) -> list[tuple[str, str, Decimal]]:
		return [(row.position, row.account_number, money(abs(row.amount))) for row in ebilanz.accounts]


@contextmanager
def watched_ist_year() -> Iterator[Mock]:
	"""The year of the company bei Ist, with the one reader of the taxation watched: within the block,
	VAT Return Settings.taxation_for gives Ist for the year (helpers.ist_year) and counts its calls."""
	with (
		ist_year(COMPANY, YEAR),
		patch.object(
			VATReturnSettings, "taxation_for", autospec=True, side_effect=VATReturnSettings.taxation_for
		) as reader,
	):
		yield reader
