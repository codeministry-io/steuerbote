"""Test data for the Frappe tests: companies, accounts, journal entries, VAT Return Settings and Mapping.

Every test module builds a company of its own with exactly the accounts it needs, so no test depends on
ERPNext's test records or on another module's data.
"""

from collections.abc import Iterable
from contextlib import contextmanager
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING
from unittest.mock import patch

import frappe
from erpnext.accounts.utils import get_fiscal_year
from frappe.model.document import Document
from frappe.utils import getdate

from steuerbote.ledger import EXCLUDE_FIELD

if TYPE_CHECKING:
	from collections.abc import Iterator

ROOT_ACCOUNTS = {
	"Asset": "Assets",
	"Liability": "Liabilities",
	"Equity": "Equity",
	"Income": "Income",
	"Expense": "Expenses",
}

type Amount = Decimal | float | int | str


def without_the_catalogue_of(test, year: int = 2025):
	"""Until the end of ``test``, ``year`` is a year without Kennzahlen for the comparisons of a VAT Return and the
	report UStVA Kennzahlen: ustva.Mapping.for_year refuses it as for every year Steuerbote has no catalogue for (2024,
	since 2025 came). Fixtures written while 2025 had no catalogue keep their meaning; a test of the real 2025 stops
	the patcher this returns."""
	from steuerbote import ustva

	for_year = ustva.Mapping.for_year

	def refusing(mapping, wanted: int):
		if wanted == year:
			raise ustva.UnknownYearError(f"no Kennzahlen catalogue for {year}")
		return for_year(mapping, wanted)

	patcher = patch.object(ustva.Mapping, "for_year", refusing)
	patcher.start()
	test.addCleanup(patcher.stop)
	return patcher


def make_company(name: str, abbr: str, currency: str = "EUR", country: str = "Germany") -> str:
	"""A company without ERPNext's chart of accounts; make_account adds the accounts a test needs."""
	if frappe.db.exists("Company", name):
		return name
	company = frappe.new_doc("Company")
	company.update({"company_name": name, "abbr": abbr, "default_currency": currency, "country": country})
	frappe.local.flags.ignore_chart_of_accounts = True
	try:
		company.insert(ignore_permissions=True)
	finally:
		frappe.local.flags.ignore_chart_of_accounts = False
	return company.name


def make_account(
	company: str, number: str | None, name: str, root_type: str, parent: str | None = None, **fields
) -> str:
	"""A ledger account; without a parent it goes under the company's root group of its root type."""
	account = frappe.get_doc(
		{
			"doctype": "Account",
			"company": company,
			"account_number": number,
			"account_name": name,
			"parent_account": parent or _root_account(company, root_type),
			"is_group": 0,
			**fields,
		}
	)
	account.insert(ignore_permissions=True)
	return account.name


def _root_account(company: str, root_type: str) -> str:
	account_name = ROOT_ACCOUNTS[root_type]
	existing = frappe.db.get_value(
		"Account",
		{
			"company": company,
			"account_name": account_name,
			"is_group": 1,
			"parent_account": ["is", "not set"],
		},
	)
	if existing:
		return existing
	root = frappe.get_doc(
		{
			"doctype": "Account",
			"company": company,
			"account_name": account_name,
			"is_group": 1,
			"root_type": root_type,
		}
	)
	# parent_account is mandatory on the form, and a root account has none.
	root.flags.ignore_mandatory = True
	root.insert(ignore_permissions=True)
	return root.name


def post_journal_entry(
	company: str,
	posting_date: date | str,
	rows: Iterable[tuple[str, Amount, Amount]],
	exclude: bool = False,
	**fields,
) -> Document:
	"""A submitted journal entry with one row per (account, debit, credit).

	``exclude`` sets the flag that leaves the entry out of the Umsatzsteuer-Voranmeldung; ``fields`` go to
	the entry itself, such as ``voucher_type="Opening Entry"``.
	"""
	ensure_fiscal_year(company, posting_date)
	cost_center = frappe.db.get_value("Company", company, "cost_center")
	entry = frappe.get_doc(
		{
			"doctype": "Journal Entry",
			"company": company,
			"posting_date": posting_date,
			EXCLUDE_FIELD: int(exclude),
			"accounts": [
				{
					"account": account,
					"debit_in_account_currency": debit,
					"credit_in_account_currency": credit,
					"cost_center": cost_center,
				}
				for account, debit, credit in rows
			],
			**fields,
		}
	)
	entry.insert(ignore_permissions=True)
	entry.submit()
	return entry


def make_user(email: str, role: str) -> str:
	"""A user with one role, without a welcome mail."""
	if not frappe.db.exists("User", email):
		frappe.get_doc(
			{
				"doctype": "User",
				"email": email,
				"first_name": "Steuerbote",
				"send_welcome_email": 0,
				"roles": [{"role": role}],
			}
		).insert(ignore_permissions=True)
	return email


TAX_NUMBER = "123/456/78901"
ELSTER_TAX_NUMBER = "9123045678901"
FIRST_REGIME_YEAR = 2020
LAST_REGIME_YEAR = 2030


def tax_number_row(
	number: str = TAX_NUMBER,
	state: str | None = "Bayern",
	scope: str = "All Taxes",
	tax_office: str = "",
	valid_from: str = "2000-01-01",
	valid_to: str | None = None,
) -> dict:
	"""A row of ERP-Germany's tax registrations of a company: an invented Steuernummer of Bayern for all taxes."""
	return {
		"kind": "Tax Number",
		"scope": scope,
		"state": state,
		"number": number,
		"tax_office": tax_office,
		"valid_from": valid_from,
		"valid_to": valid_to,
	}


def regime_rows(
	extended: Iterable[int] = (),
	small_business: Iterable[int] = (),
	received: Iterable[int] = (),
	first: int = FIRST_REGIME_YEAR,
	last: int = LAST_REGIME_YEAR,
) -> list[dict]:
	"""The rows of ERP-Germany's tax regime of a company, one per calendar year from ``first`` through ``last``:
	Soll-Versteuerung, no small business and no Dauerfristverlängerung, but in the years named."""
	extended, small_business, received = set(extended), set(small_business), set(received)
	return [
		{
			"from_date": f"{year}-01-01",
			"to_date": f"{year}-12-31",
			"small_business": int(year in small_business),
			"vat_taxation": "Received Consideration" if year in received else "Agreed Consideration",
			"permanent_extension": int(year in extended),
		}
		for year in range(first, last + 1)
	]


def set_identity(company: str, **values) -> Document:
	"""Give the company its legal and tax identity in the fields of ERP-Germany: plain fields such as legal_form,
	business_purpose, registered_office, the filing_* address and tax_id, and the child tables tax_registrations,
	tax_regimes, officers, shareholders and establishments as lists of dictionaries. A table given replaces its rows,
	what is not given stays. A company of the tests has only the accounts it needs, so the save keeps ERPNext from making
	its chart of accounts and warehouses, as make_company does."""
	doc = frappe.get_doc("Company", company)
	if "tax_regimes" in values:
		values["tax_regimes"] = _with_the_ist_years(company, values["tax_regimes"])
	for fieldname, value in values.items():
		if isinstance(value, list | tuple):
			doc.set(fieldname, [dict(row) for row in value])
		else:
			doc.set(fieldname, value)
	ignore_chart_of_accounts = frappe.local.flags.ignore_chart_of_accounts
	frappe.local.flags.ignore_chart_of_accounts = True
	try:
		doc.save(ignore_permissions=True)
	finally:
		frappe.local.flags.ignore_chart_of_accounts = ignore_chart_of_accounts
	return doc


def change_identity(test, company: str, **values) -> None:
	"""Change the identity of the company in ERP-Germany for one test, as set_identity takes it; the cleanup of the test
	sets the fields and tables back."""
	doc = frappe.get_doc("Company", company)
	kept = {
		fieldname: [row.as_dict(no_default_fields=True) for row in value]
		if isinstance(value, list)
		else value
		for fieldname, value in ((fieldname, doc.get(fieldname)) for fieldname in values)
	}
	test.addCleanup(set_identity, company, **kept)
	set_identity(company, **values)


def make_settings(
	company: str,
	period_rules: Iterable[tuple[int, str, int]],
	prepayments: Iterable[tuple[int, bool, Amount]] = (),
	vat_id: str | None = None,
	**fields,
) -> Document:
	"""VAT Return Settings with rules (year, rhythm, valid from month) and Sondervorauszahlungen per year, and the
	company's identity in ERP-Germany: an invented Steuernummer of Bayern for all taxes, the tax regime of every year
	from 2020 through 2030, with the Dauerfristverlängerung in the years of ``prepayments`` (year,
	Dauerfristverlängerung, Sondervorauszahlung) that have it, and ``vat_id``, the own USt-IdNr., as ERPNext's Tax ID
	of the company. ``fields`` go to the settings themselves, such as the Datenlieferant."""
	prepayments = tuple(prepayments)
	set_identity(
		company,
		tax_registrations=[tax_number_row()],
		tax_regimes=regime_rows(extended=[year for year, dauerfrist, _ in prepayments if dauerfrist]),
		tax_id=vat_id,
	)
	return frappe.get_doc(
		{
			"doctype": "VAT Return Settings",
			"company": company,
			"period_rules": [
				{"year": year, "rhythm": rhythm, "valid_from_month": month}
				for year, rhythm, month in period_rules
			],
			"prepayments": [
				{"year": year, "sondervorauszahlung": amount}
				for year, _dauerfrist, amount in prepayments
				if amount
			],
			**fields,
		}
	).insert(ignore_permissions=True)


def submitted_without_record(vat_return: Document) -> None:
	"""Submit a VAT Return the way returns were submitted before Steuerbote recorded every filing: without
	an ELSTER Transmission."""
	vat_return.flags.filed_outside = True
	vat_return.submit()


def make_mapping(company: str, chart: str = "SKR03") -> Document:
	"""A VAT Return Mapping with the defaults of the chart for the accounts the company has."""
	mapping = frappe.new_doc("VAT Return Mapping")
	mapping.update({"company": company, "chart": chart})
	mapping.load_defaults()
	return mapping.insert(ignore_permissions=True)


def ensure_fiscal_year(company: str, posting_date: date | str) -> None:
	"""A Fiscal Year for the year of the date, unless one of the company covers it."""
	if get_fiscal_year(posting_date, company=company, raise_on_missing=False):
		return
	year = getdate(posting_date).year
	frappe.get_doc(
		{
			"doctype": "Fiscal Year",
			"year": str(year),
			"year_start_date": date(year, 1, 1),
			"year_end_date": date(year, 12, 31),
		}
	).insert(ignore_permissions=True)


# A customer and a supplier named by a number of a naming series, as ERPNext names partners with „Naming Series“, and
# their names, which a person reads.
NUMBERED_CUSTOMER = ("10042", "Muster GmbH")
NUMBERED_SUPPLIER = ("70042", "Beispiel Lieferant KG")


def insert_record(doctype: str, **fields) -> str:
	"""A record written as ERPNext keeps it once submitted, without the validations of its form.

	Submitting real invoices and payments needs items, price lists and a chart of accounts with receivables that
	neither the ledger nor the Zusammenfassende Meldung reads, so their rows are written as ERPNext stores them.
	"""
	doc = frappe.get_doc({"doctype": doctype, **fields})
	doc.db_insert()
	return doc.name


def make_customer(
	name: str,
	country: str,
	tax_id: str | None = None,
	city: str = "Teststadt",
	primary: bool = True,
	customer_name: str | None = None,
) -> str:
	"""A customer with an address in the country, which is its primary address or, without ``primary``, only
	linked to it; returns the address. ``customer_name`` is its name where ``name`` is a number of a naming series,
	as NUMBERED_CUSTOMER."""
	address = insert_record(
		"Address",
		name=f"{name}-Billing",
		address_title=name,
		address_type="Billing",
		address_line1="Teststraße 1",
		pincode="12345",
		city=city,
		country=country,
		is_primary_address=1,
	)
	insert_record(
		"Dynamic Link",
		name=f"{address}-Link",
		parent=address,
		parenttype="Address",
		parentfield="links",
		idx=1,
		link_doctype="Customer",
		link_name=name,
	)
	insert_record(
		"Customer",
		name=name,
		customer_name=customer_name or name,
		tax_id=tax_id,
		customer_primary_address=address if primary else None,
	)
	return address


def post_ledger(
	company: str,
	voucher_type: str,
	voucher_no: str,
	posting_date: str,
	rows: Iterable[tuple[str, Amount, Amount]],
) -> None:
	"""The GL Entries of a voucher, one per (account, debit, credit)."""
	for account, debit, credit in rows:
		insert_record(
			"GL Entry",
			company=company,
			posting_date=posting_date,
			account=account,
			debit=debit,
			credit=credit,
			voucher_type=voucher_type,
			voucher_no=voucher_no,
			is_cancelled=0,
			is_opening="No",
			docstatus=1,
		)


def cancel_voucher(
	voucher_type: str, voucher_no: str, immutable_on: str | None = None, at: str | None = None
) -> None:
	"""Cancel a submitted voucher as make_reverse_gl_entries of ERPNext 16 does (erpnext/accounts/general_ledger.py):
	a reversing GL Entry for each of its entries, debit and credit swapped, with the remark „On cancellation of“ and
	the voucher, entered ``at`` a time or now. With „Unveränderliches Hauptbuch aktivieren“ in the Accounts Settings
	the reversal is posted on the day of the cancellation, ``immutable_on``, and nothing is flagged; without it the
	reversal keeps the voucher's date, and both are flagged as cancelled."""
	filters = {"voucher_type": voucher_type, "voucher_no": voucher_no}
	entries = frappe.get_all(
		"GL Entry",
		filters={**filters, "is_cancelled": 0},
		fields=["company", "posting_date", "account", "debit", "credit"],
	)
	for entry in entries:
		insert_record(
			"GL Entry",
			company=entry.company,
			posting_date=immutable_on or entry.posting_date,
			account=entry.account,
			debit=entry.credit,
			credit=entry.debit,
			is_cancelled=0 if immutable_on else 1,
			is_opening="No",
			docstatus=1,
			remarks=f"On cancellation of {voucher_no}",
			**({"creation": at} if at else {}),
			**filters,
		)
	if not immutable_on:
		frappe.db.set_value("GL Entry", filters, "is_cancelled", 1)
	frappe.db.set_value(voucher_type, voucher_no, "docstatus", 2)


def post_sales_invoice(
	company: str,
	name: str,
	customer: str,
	posting_date: str,
	rows: Iterable[tuple[str, Amount, Amount]],
	*,
	items: Iterable[tuple[str, Amount]] = (),
	taxes: Iterable[tuple[str, Amount]] = (),
	**fields,
) -> str:
	"""A submitted Sales Invoice with the customer's tax_id, as ERPNext fetches it, and its GL Entries; ``fields``
	go to the invoice, such as its addresses or the tax_id the customer had when the invoice was made.

	``items`` gives the invoice an item per (income account, net amount) and ``taxes`` a tax row per (account,
	amount), as the reports Sales Register and Purchase Register read them; without them the invoice has neither.
	"""
	insert_record(
		"Sales Invoice",
		name=name,
		company=company,
		posting_date=posting_date,
		customer=customer,
		customer_name=customer,
		docstatus=1,
		is_opening=fields.pop("is_opening", "No"),
		**{"tax_id": frappe.db.get_value("Customer", customer, "tax_id"), **fields},
	)
	_insert_invoice_rows("Sales Invoice", name, items, taxes)
	post_ledger(company, "Sales Invoice", name, posting_date, rows)
	return name


def post_purchase_invoice(
	company: str,
	name: str,
	supplier: str,
	posting_date: str,
	rows: Iterable[tuple[str, Amount, Amount]],
	*,
	items: Iterable[tuple[str, Amount]] = (),
	taxes: Iterable[tuple[str, Amount]] = (),
	**fields,
) -> str:
	"""A submitted Purchase Invoice with its items per (expense account, net amount), its tax rows per (account,
	amount) and its GL Entries. A tax row with a negative amount is one the invoice deducts, such as the
	Umsatzsteuer of a service under § 13b UStG, which ERPNext keeps as a positive amount marked Deduct."""
	insert_record(
		"Purchase Invoice",
		name=name,
		company=company,
		posting_date=posting_date,
		supplier=supplier,
		supplier_name=supplier,
		docstatus=1,
		is_opening=fields.pop("is_opening", "No"),
		**fields,
	)
	_insert_invoice_rows("Purchase Invoice", name, items, taxes)
	post_ledger(company, "Purchase Invoice", name, posting_date, rows)
	return name


def _insert_invoice_rows(
	doctype: str, name: str, items: Iterable[tuple[str, Amount]], taxes: Iterable[tuple[str, Amount]]
) -> None:
	"""The items and tax rows of a submitted invoice as ERPNext stores them, each with the docstatus of its invoice."""
	sales = doctype == "Sales Invoice"
	for index, (account, net) in enumerate(items, start=1):
		insert_record(
			f"{doctype} Item",
			name=f"{name}-item-{index}",
			parent=name,
			parenttype=doctype,
			parentfield="items",
			idx=index,
			docstatus=1,
			item_name="Leistung",
			qty=1,
			rate=net,
			amount=net,
			base_amount=net,
			net_amount=net,
			base_net_amount=net,
			**{"income_account" if sales else "expense_account": account},
		)
	for index, (account, amount) in enumerate(taxes, start=1):
		deducted = not sales and Decimal(str(amount)) < 0
		tax = abs(Decimal(str(amount))) if not sales else Decimal(str(amount))
		insert_record(
			"Sales Taxes and Charges" if sales else "Purchase Taxes and Charges",
			name=f"{name}-tax-{index}",
			parent=name,
			parenttype=doctype,
			parentfield="taxes",
			idx=index,
			docstatus=1,
			charge_type="On Net Total",
			account_head=account,
			description=account,
			tax_amount=tax,
			base_tax_amount=tax,
			tax_amount_after_discount_amount=tax,
			base_tax_amount_after_discount_amount=tax,
			**({} if sales else {"category": "Total", "add_deduct_tax": "Deduct" if deducted else "Add"}),
		)


def post_payment_entry(
	company: str,
	name: str,
	customer: str,
	posting_date: str,
	invoices: Iterable[str],
	rows: Iterable[tuple[str, Amount, Amount]],
) -> str:
	"""A submitted Payment Entry of a customer that pays the Sales Invoices, with its GL Entries."""
	insert_record(
		"Payment Entry",
		name=name,
		company=company,
		posting_date=posting_date,
		payment_type="Receive",
		party_type="Customer",
		party=customer,
		party_name=customer,
		docstatus=1,
	)
	for index, invoice in enumerate(invoices, start=1):
		insert_record(
			"Payment Entry Reference",
			name=f"{name}-{index}",
			parent=name,
			parenttype="Payment Entry",
			parentfield="references",
			idx=index,
			reference_doctype="Sales Invoice",
			reference_name=invoice,
		)
	post_ledger(company, "Payment Entry", name, posting_date, rows)
	return name


def post_customer_journal_entry(
	company: str,
	name: str,
	posting_date: str,
	rows: Iterable[tuple[str, Amount, Amount, str | None] | tuple[str, Amount, Amount, str | None, str]],
) -> str:
	"""A submitted Journal Entry with one row per (account, debit, credit, customer or None) and its GL Entries.

	A row may name a fifth value, the Sales Invoice it refers to, as a credit note entered as a Journal Entry
	does.
	"""
	rows = list(rows)
	insert_record(
		"Journal Entry",
		name=name,
		company=company,
		posting_date=posting_date,
		voucher_type="Journal Entry",
		docstatus=1,
	)
	for index, (account, debit, credit, customer, *invoice) in enumerate(rows, start=1):
		insert_record(
			"Journal Entry Account",
			name=f"{name}-{index}",
			parent=name,
			parenttype="Journal Entry",
			parentfield="accounts",
			idx=index,
			account=account,
			debit=debit,
			credit=credit,
			party_type="Customer" if customer else None,
			party=customer,
			reference_type="Sales Invoice" if invoice else None,
			reference_name=invoice[0] if invoice else None,
		)
	post_ledger(company, "Journal Entry", name, posting_date, [row[:3] for row in rows])
	return name


# Bei Ist-Versteuerung an invoice books its tax on an account of output tax not yet due, and each payment moves the tax
# it receives to the due account (DATEV Dok.-Nr. 1080673); the pairs of SKR03 after DATEV Dok.-Nr. 1034841.
IST_ACCOUNTS = {
	"1200": ("Bank", "Asset", {"account_type": "Bank"}),
	"1400": ("Forderungen aus Lieferungen und Leistungen", "Asset", {"account_type": "Receivable"}),
	"1761": ("Umsatzsteuer nicht fällig 7 %", "Liability", {"account_type": "Tax"}),
	"1766": ("Umsatzsteuer nicht fällig 19 %", "Liability", {"account_type": "Tax"}),
	"1771": ("Umsatzsteuer 7 %", "Liability", {"account_type": "Tax"}),
	"1776": ("Umsatzsteuer 19 %", "Liability", {"account_type": "Tax"}),
	"8300": ("Erlöse 7 % USt", "Income", {}),
	"8400": ("Erlöse 19 % USt", "Income", {}),
}


def make_ist_company(name: str, abbr: str) -> dict[str, str]:
	"""An invented company of SKR03 with the accounts of output tax not yet due and due, marked as Tax, a bank and a
	receivable account; returns the account of each number."""
	make_company(name, abbr)
	return {
		number: frappe.db.get_value("Account", {"company": name, "account_number": number})
		or make_account(name, number, label, root_type, **fields)
		for number, (label, root_type, fields) in IST_ACCOUNTS.items()
	}


def post_receivable(
	company: str,
	voucher_type: str,
	voucher_no: str,
	posting_date: str,
	account: str,
	customer: str,
	against: str,
	amount: Amount,
) -> None:
	"""A Payment Ledger Entry, as ERPNext keeps the open amount of a Sales Invoice: the invoice itself adds its total
	against itself, a credit note or payment takes its amount off the invoice it is against (a negative amount)."""
	insert_record(
		"Payment Ledger Entry",
		company=company,
		posting_date=posting_date,
		account_type="Receivable",
		account=account,
		party_type="Customer",
		party=customer,
		voucher_type=voucher_type,
		voucher_no=voucher_no,
		against_voucher_type=voucher_type if against == voucher_no else "Sales Invoice",
		against_voucher_no=against,
		amount=amount,
		amount_in_account_currency=amount,
		account_currency=frappe.db.get_value("Company", company, "default_currency"),
		delinked=0,
		docstatus=1,
	)


def post_ist_sales_invoice(
	company: str,
	accounts: dict[str, str],
	name: str,
	customer: str,
	posting_date: str,
	items: Iterable[tuple[str, Amount, str, Amount]],
	**fields,
) -> str:
	"""A submitted Sales Invoice bei Ist with one item per (revenue number, net amount, number of the account not yet
	due, tax), its tax rows on the accounts not yet due, its GL Entries and its open amount; a credit note gives
	negative amounts and ``is_return`` with ``return_against``, and takes its total off that invoice, or keeps an open
	amount of its own with ``update_outstanding_for_self``, which ERPNext 16 sets on every new credit note."""
	items = [(revenue, Decimal(str(net)), not_due, Decimal(str(tax))) for revenue, net, not_due, tax in items]
	total = sum((net + tax for _revenue, net, _not_due, tax in items), Decimal("0"))
	taxes: dict[str, Decimal] = {}
	for _revenue, _net, not_due, tax in items:
		taxes[not_due] = taxes.get(not_due, Decimal("0")) + tax
	receivable = accounts["1400"]
	rows = [(receivable, max(total, 0), max(-total, 0))]
	rows += [(accounts[revenue], max(-net, 0), max(net, 0)) for revenue, net, _not_due, _tax in items]
	rows += [(accounts[not_due], max(-tax, 0), max(tax, 0)) for not_due, tax in taxes.items()]
	post_sales_invoice(
		company,
		name,
		customer,
		posting_date,
		rows,
		items=[(accounts[revenue], net) for revenue, net, _not_due, _tax in items],
		taxes=[(accounts[not_due], tax) for not_due, tax in taxes.items()],
		currency=frappe.db.get_value("Company", company, "default_currency"),
		grand_total=total,
		base_grand_total=total,
		outstanding_amount=total,
		debit_to=receivable,
		**fields,
	)
	against = name if fields.get("update_outstanding_for_self") else fields.get("return_against") or name
	post_receivable(company, "Sales Invoice", name, posting_date, receivable, customer, against, total)
	return name


def post_ist_payment_entry(
	company: str,
	accounts: dict[str, str],
	name: str,
	customer: str,
	posting_date: str,
	allocations: Iterable[tuple[str, Amount]],
	moves: Iterable[tuple[str, str, str, Amount]] = (),
	unallocated: Amount = 0,
	payment_type: str = "Receive",
	deductions: Iterable[tuple[str, Amount]] = (),
	orders: Iterable[tuple[str, Amount]] = (),
	**fields,
) -> str:
	"""A submitted Payment Entry of a customer bei Ist that pays the Sales Invoices per (invoice, amount allocated) and
	moves their tax per (invoice, number not yet due, due number, amount): two rows of its table of taxes, charge type
	Actual and not included in the paid amount, Deduct on the account not yet due and Add on the due one, each naming
	the invoice in its description. Its GL Entries are the receipt on the bank and the rows of the move, each with a
	counter row on the bank that cancel out, as ERPNext 16 posts them; its Payment Ledger Entries take the amounts off
	the invoices. ``payment_type`` Pay makes it a payment to the customer, ``deductions`` gives it a row per (account,
	amount) of its table of deductions, ``orders`` a row of its references per (Sales Order, amount allocated), which
	ERPNext 16 counts as allocated and posts against the payment itself, as an advance, and ``fields`` go to the Payment
	Entry, such as the currency of its accounts. An amount allocated to a credit note and the move of its tax are
	negative; the ledger then books the move on the other side, as ERPNext 16 turns negative entries around."""
	allocations = [(invoice, Decimal(str(amount))) for invoice, amount in allocations]
	orders = [(order, Decimal(str(amount))) for order, amount in orders]
	moves = [(invoice, not_due, due, Decimal(str(amount))) for invoice, not_due, due, amount in moves]
	unallocated = Decimal(str(unallocated))
	deductions = list(deductions)
	ordered = sum((amount for _order, amount in orders), Decimal(0))
	paid = sum((amount for _invoice, amount in allocations), unallocated + ordered)
	bank, receivable = accounts["1200"], accounts["1400"]
	currency = frappe.db.get_value("Company", company, "default_currency")
	insert_record(
		"Payment Entry",
		name=name,
		company=company,
		posting_date=posting_date,
		payment_type=payment_type,
		party_type="Customer",
		party=customer,
		party_name=customer,
		paid_from=receivable,
		paid_to=bank,
		paid_from_account_currency=fields.pop("paid_from_account_currency", currency),
		paid_to_account_currency=fields.pop("paid_to_account_currency", currency),
		paid_amount=paid,
		received_amount=paid,
		base_paid_amount=paid,
		base_received_amount=paid,
		total_allocated_amount=paid - unallocated,
		base_total_allocated_amount=paid - unallocated,
		unallocated_amount=unallocated,
		docstatus=1,
		**fields,
	)
	for index, (invoice, amount) in enumerate(allocations, start=1):
		insert_record(
			"Payment Entry Reference",
			name=f"{name}-{index}",
			parent=name,
			parenttype="Payment Entry",
			parentfield="references",
			idx=index,
			docstatus=1,
			reference_doctype="Sales Invoice",
			reference_name=invoice,
			allocated_amount=amount,
		)
		post_receivable(company, "Payment Entry", name, posting_date, receivable, customer, invoice, -amount)
	for index, (order, amount) in enumerate(orders, start=len(allocations) + 1):
		insert_record(
			"Payment Entry Reference",
			name=f"{name}-{index}",
			parent=name,
			parenttype="Payment Entry",
			parentfield="references",
			idx=index,
			docstatus=1,
			reference_doctype="Sales Order",
			reference_name=order,
			allocated_amount=amount,
		)
	if unallocated or ordered:
		post_receivable(
			company, "Payment Entry", name, posting_date, receivable, customer, name, -(unallocated + ordered)
		)
	for index, (account, amount) in enumerate(deductions, start=1):
		insert_record(
			"Payment Entry Deduction",
			name=f"{name}-deduction-{index}",
			parent=name,
			parenttype="Payment Entry",
			parentfield="deductions",
			idx=index,
			docstatus=1,
			account=account,
			amount=amount,
		)
	deducted = sum((Decimal(str(amount)) for _account, amount in deductions), Decimal(0))
	rows = [(bank, paid - deducted, 0), (receivable, 0, paid)]
	rows += [(account, amount, 0) for account, amount in deductions]
	index = 0
	for invoice, not_due, due, amount in moves:
		for account, add_deduct in ((not_due, "Deduct"), (due, "Add")):
			index += 1
			insert_record(
				"Advance Taxes and Charges",
				name=f"{name}-tax-{index}",
				parent=name,
				parenttype="Payment Entry",
				parentfield="taxes",
				idx=index,
				docstatus=1,
				charge_type="Actual",
				account_head=accounts[account],
				add_deduct_tax=add_deduct,
				included_in_paid_amount=0,
				tax_amount=amount,
				base_tax_amount=amount,
				description=f"Umbuchung {invoice}",
			)
		moved, returned = max(amount, Decimal(0)), max(-amount, Decimal(0))
		rows += [
			(accounts[not_due], moved, returned),
			(bank, returned, moved),
			(accounts[due], returned, moved),
			(bank, moved, returned),
		]
	post_ledger(company, "Payment Entry", name, posting_date, rows)
	return name


def cancel_ist_payment(name: str, cancelled_on: str, immutable: bool = True) -> None:
	"""Cancel a Payment Entry bei Ist on a day, as cancel_voucher does, with „Unveränderliches Hauptbuch aktivieren“ or
	without it, and reverse its Payment Ledger Entries as create_payment_ledger_entry of ERPNext 16 does
	(erpnext/accounts/utils.py): with the immutable ledger the entries stand and their reversals are posted on the day
	of the cancellation, none of them delinked; without it the reversals keep the date, and all are delinked."""
	cancel_voucher(
		"Payment Entry",
		name,
		immutable_on=cancelled_on if immutable else None,
		at=f"{cancelled_on} 10:00:00",
	)
	filters = {"voucher_type": "Payment Entry", "voucher_no": name}
	entries = frappe.get_all(
		"Payment Ledger Entry",
		filters=filters,
		fields=["company", "posting_date", "account", "party", "against_voucher_no", "amount"],
	)
	for entry in entries:
		post_receivable(
			entry.company,
			"Payment Entry",
			name,
			cancelled_on if immutable else entry.posting_date,
			entry.account,
			entry.party,
			entry.against_voucher_no,
			-Decimal(str(entry.amount)),
		)
	if not immutable:
		frappe.db.set_value("Payment Ledger Entry", filters, "delinked", 1)


def offset_credit_note(
	company: str,
	accounts: dict[str, str],
	name: str,
	customer: str,
	posting_date: str,
	invoice: str,
	credit_note: str,
	amount: Amount,
	money: Amount = 0,
) -> str:
	"""The Journal Entry of the type Credit Note with which the Payment Reconciliation of ERPNext 16 sets an amount of a
	credit note off against an invoice (reconcile_dr_cr_note in
	erpnext/accounts/doctype/payment_reconciliation/payment_reconciliation.py): one row takes it off the invoice, one
	off the credit note, and no money moves. ``money`` adds an amount received on the bank in the same voucher, which
	ERPNext never makes itself, on the invoice."""
	receivable = accounts["1400"]
	credit = Decimal(str(amount)) + Decimal(str(money))
	rows = [(receivable, 0, credit, customer, invoice), (receivable, amount, 0, customer, credit_note)]
	if money:
		rows.append((accounts["1200"], money, 0, None))
	post_customer_journal_entry(company, name, posting_date, rows)
	frappe.db.set_value("Journal Entry", name, {"voucher_type": "Credit Note", "is_system_generated": 1})
	for against, taken in ((invoice, -credit), (credit_note, amount)):
		post_receivable(company, "Journal Entry", name, posting_date, receivable, customer, against, taken)
	return name


def unreconcile_payment(company: str, name: str, payment: str, invoices: Iterable[str]) -> str:
	"""A submitted Unreconcile Payment that undoes the allocation of the Payment Entry to the invoices, as ERPNext 16
	leaves it: the references and the Payment Ledger Entries against the invoices are gone, the amount is not
	allocated, and the rows of the move stand."""
	insert_record(
		"Unreconcile Payment",
		name=name,
		company=company,
		voucher_type="Payment Entry",
		voucher_no=payment,
		docstatus=1,
	)
	for index, invoice in enumerate(invoices, start=1):
		insert_record(
			"Unreconcile Payment Entries",
			name=f"{name}-{index}",
			parent=name,
			parenttype="Unreconcile Payment",
			parentfield="allocations",
			idx=index,
			docstatus=1,
			reference_doctype="Sales Invoice",
			reference_name=invoice,
			unlinked=1,
		)
	return name


def acknowledge_errors(doc: Document, reason: str) -> Document:
	"""Acknowledge every error of the findings of an annual document that may be, for the reason, as a company files it
	nonetheless (steuerbote/jahresmeldung/acknowledgements.py); returns the document reloaded."""
	for name in [
		row.name for row in doc.findings if row.blocking and row.acknowledgeable and not row.acknowledged
	]:
		doc.acknowledge_finding(name, reason)
	doc.reload()
	return doc


REGIME_ROW = "Company Tax Regime"
AGREED = "Agreed Consideration"
RECEIVED = "Received Consideration"
# The years ist_year makes Ist, by company: set_identity gives a tax regime it writes within the block their taxation.
IST_YEARS: dict[str, set[int]] = {}


@contextmanager
def ist_year(company: str, year: int) -> Iterator[None]:
	"""Within the block, one calendar year of one company is bei Ist: the row of the year in its tax regime in
	ERP-Germany names received consideration, as that of a company bei Ist does, and company_identity.year_taxation
	reads it as it reads any row. Every other year and company keep their taxation.

	A company with a row for the year gets it changed, one without gets a row, and a tax regime written within the block
	(set_identity, make_settings) is written with it. After the block the year is by agreed consideration again, or
	without a row where it had none. Use it as ``with ist_year(company, 2027):`` or through ``self.enterContext``; code
	outside the tests never calls it.
	"""
	years = IST_YEARS.setdefault(company, set())
	if year in years:
		yield
		return
	years.add(year)
	row = _regime_row(company, year)
	added = None
	if row is None and frappe.db.exists("Company", company):
		(values,) = regime_rows(received=[year], first=year, last=year)
		added = insert_record(
			REGIME_ROW, parent=company, parenttype="Company", parentfield="tax_regimes", idx=year, **values
		)
	elif row is not None:
		_set_taxation(row, RECEIVED)
	frappe.clear_document_cache("Company", company)
	try:
		yield
	finally:
		years.discard(year)
		row = _regime_row(company, year)
		if row is not None and row.name == added:
			frappe.db.delete(REGIME_ROW, {"name": added})
		elif row is not None:
			_set_taxation(row, AGREED)
		frappe.clear_document_cache("Company", company)


def _regime_row(company: str, year: int) -> Document | None:
	"""The row of the tax regime that covers the calendar year; the tests write one row a year (regime_rows)."""
	rows = frappe.get_all(
		REGIME_ROW,
		filters={"parent": company, "parenttype": "Company", "from_date": f"{year}-01-01"},
		fields=["name", "to_date"],
	)
	if not rows:
		return None
	(row,) = rows
	assert getdate(row.to_date) == date(year, 12, 31), (
		f"{company}: the row of {year} covers more than its year"
	)
	return row


def _set_taxation(row: Document, taxation: str) -> None:
	frappe.db.set_value(REGIME_ROW, row.name, "vat_taxation", taxation, update_modified=False)


def _with_the_ist_years(company: str, rows: Iterable[dict]) -> list[dict]:
	"""The rows of a tax regime, with received consideration in the years ist_year makes Ist."""
	starts = {f"{year}-01-01" for year in IST_YEARS.get(company, ())}
	return [
		{**row, "vat_taxation": RECEIVED} if str(row.get("from_date")) in starts else dict(row)
		for row in rows
	]
