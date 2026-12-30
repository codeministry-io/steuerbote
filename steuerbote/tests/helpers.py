"""Test data for the Frappe tests: companies, accounts, journal entries, VAT Return Settings and Mapping.

Every test module builds a company of its own with exactly the accounts it needs, so no test depends on
ERPNext's test records or on another module's data.
"""

from collections.abc import Iterable
from datetime import date
from decimal import Decimal

import frappe
from erpnext.accounts.utils import get_fiscal_year
from frappe.model.document import Document
from frappe.utils import getdate

from steuerbote.ledger import EXCLUDE_FIELD

ROOT_ACCOUNTS = {
	"Asset": "Assets",
	"Liability": "Liabilities",
	"Equity": "Equity",
	"Income": "Income",
	"Expense": "Expenses",
}

type Amount = Decimal | float | int | str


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


def acknowledge_errors(doc: Document, reason: str) -> Document:
	"""Acknowledge every error of the findings of an annual document that may be, for the reason, as a company files it
	nonetheless (steuerbote/jahresmeldung/acknowledgements.py); returns the document reloaded."""
	for name in [
		row.name for row in doc.findings if row.blocking and row.acknowledgeable and not row.acknowledged
	]:
		doc.acknowledge_finding(name, reason)
	doc.reload()
	return doc
