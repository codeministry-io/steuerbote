"""The invoices of a company and period as the invoice lines of steuerbote.ustva.plausibility.

The Umsatzsteuer-Voranmeldung is computed from the ledger alone (steuerbote.ledger); the invoices only feed
its hints. A line is what one submitted invoice books on one account: the net amount of its items there and
the tax ERPNext computed for these items (Item Wise Tax Detail, one row per item and tax), both in company
currency, with the party, the country of the invoice's address and the party's VAT id from the Customer or
Supplier. Sales Invoices give their items' income accounts, Purchase Invoices their expense accounts. A
return carries negative amounts, as ERPNext stores it. Like the ledger query, the lines keep to the posting
dates of the period and leave out invoices marked as opening entries. Only the accounts asked for are read,
with two queries per kind of invoice, through Frappe's query builder with parameters.

Bei Ist-Versteuerung load_receipts reads the payments received on Sales Invoices and the rows of their tables of taxes
that move the tax to the due account, as the receipts of steuerbote.ustva.receipts, and open_sales_invoices with
not_due_balances the open items at the end of the period; like everything here they only read.
"""

from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from types import MappingProxyType

import frappe
from frappe.query_builder.functions import Sum
from frappe.utils import getdate

from steuerbote.ledger import closing_balances
from steuerbote.ustva.mapping import Taxation
from steuerbote.ustva.plausibility import AssetSale, AssetSaleCorrection, InvoiceLine
from steuerbote.ustva.receipts import CreditNote, OpenInvoice, Receipt, Receipts, TransferLine
from steuerbote.ustva.rounding import CENT, ZERO
from steuerbote.vatid.partners import party_label


@dataclass(frozen=True, slots=True)
class _Invoices:
	"""Where a kind of invoice keeps what a line needs."""

	doctype: str
	items: str
	account: str
	party: str
	party_name: str
	party_doctype: str
	address: str


SALES = _Invoices(
	"Sales Invoice",
	"Sales Invoice Item",
	"income_account",
	"customer",
	"customer_name",
	"Customer",
	"customer_address",
)
PURCHASES = _Invoices(
	"Purchase Invoice",
	"Purchase Invoice Item",
	"expense_account",
	"supplier",
	"supplier_name",
	"Supplier",
	"supplier_address",
)


def load_lines(
	company: str,
	from_date: date | str,
	to_date: date | str,
	sales_accounts: Collection[str],
	purchase_accounts: Collection[str],
	sales_invoices: Collection[str] | None = None,
) -> list[InvoiceLine]:
	"""The lines of the company's submitted invoices from ``from_date`` to ``to_date``, both included, on the
	given account numbers: sales invoices first, each kind by posting date, invoice and account. ``sales_invoices``
	names the Sales Invoices to read instead of those posted in the time: those the Voranmeldung reports in its
	period, which by service date need not be posted in it (steuerbote.vat_periods)."""
	return [
		*_lines(SALES, company, from_date, to_date, sales_accounts, sales_invoices),
		*_lines(PURCHASES, company, from_date, to_date, purchase_accounts),
	]


def _lines(
	kind: _Invoices,
	company: str,
	from_date: date | str,
	to_date: date | str,
	accounts: Collection[str],
	names: Collection[str] | None = None,
) -> list[InvoiceLine]:
	if not accounts:
		return []
	taxes = {
		(row.voucher_no, row.account_number): _cents(row.tax_amount)
		for row in _taxes(kind, company, from_date, to_date, accounts, names)
	}
	return [
		InvoiceLine(
			voucher_type=kind.doctype,
			voucher_no=row.voucher_no,
			posting_date=row.posting_date,
			party=party_label(row.party, row.party_name),
			party_country=row.country,
			party_tax_id=row.tax_id,
			account_number=row.account_number.strip(),
			net_amount=_cents(row.net_amount),
			tax_amount=taxes.get((row.voucher_no, row.account_number), ZERO),
			is_return=bool(row.is_return),
		)
		for row in _nets(kind, company, from_date, to_date, accounts, names)
	]


def _items(
	kind: _Invoices,
	company: str,
	from_date: date | str,
	to_date: date | str,
	accounts: Collection[str],
	names: Collection[str] | None,
):
	"""The items of the period's submitted invoices, or of the invoices ``names``, on the accounts, with their invoice
	and account."""
	invoice = frappe.qb.DocType(kind.doctype)
	item = frappe.qb.DocType(kind.items)
	account = frappe.qb.DocType("Account")
	query = (
		frappe.qb.from_(item)
		.inner_join(invoice)
		.on(invoice.name == item.parent)
		.inner_join(account)
		.on(account.name == item[kind.account])
		.where(item.parenttype == kind.doctype)
		.where(invoice.company == company)
		.where(invoice.docstatus == 1)
		.where(invoice.is_opening == "No")
		.where(account.account_number.isin(list(accounts)))
	)
	if names is None:
		query = query.where(invoice.posting_date.between(from_date, to_date))
	else:
		query = query.where(invoice.name.isin(sorted(names) or [""]))
	return query, invoice, item, account


def _nets(
	kind: _Invoices,
	company: str,
	from_date: date | str,
	to_date: date | str,
	accounts: Collection[str],
	names: Collection[str] | None,
):
	query, invoice, item, account = _items(kind, company, from_date, to_date, accounts, names)
	party = frappe.qb.DocType(kind.party_doctype)
	address = frappe.qb.DocType("Address")
	columns = (
		invoice.name,
		invoice.posting_date,
		invoice.is_return,
		invoice[kind.party],
		party[kind.party_name],
		party.tax_id,
		address.country,
		account.account_number,
	)
	return (
		query.left_join(party)
		.on(party.name == invoice[kind.party])
		.left_join(address)
		.on(address.name == invoice[kind.address])
		.select(
			invoice.name.as_("voucher_no"),
			invoice.posting_date,
			invoice.is_return,
			invoice[kind.party].as_("party"),
			party[kind.party_name].as_("party_name"),
			party.tax_id,
			address.country,
			account.account_number,
			Sum(item.base_net_amount).as_("net_amount"),
		)
		.groupby(*columns)
		.orderby(invoice.posting_date)
		.orderby(invoice.name)
		.orderby(account.account_number)
		.run(as_dict=True)
	)


def _taxes(
	kind: _Invoices,
	company: str,
	from_date: date | str,
	to_date: date | str,
	accounts: Collection[str],
	names: Collection[str] | None,
):
	"""The tax of the items per invoice and account; ERPNext keeps a deducted tax, such as the § 13b tax a
	purchase invoice adds and deducts again, as a negative amount."""
	query, invoice, item, account = _items(kind, company, from_date, to_date, accounts, names)
	tax = frappe.qb.DocType("Item Wise Tax Detail")
	return (
		query.inner_join(tax)
		.on((tax.item_row == item.name) & (tax.parent == invoice.name) & (tax.parenttype == kind.doctype))
		.select(invoice.name.as_("voucher_no"), account.account_number, Sum(tax.amount).as_("tax_amount"))
		.groupby(invoice.name, account.account_number)
		.run(as_dict=True)
	)


def _cents(amount: float | Decimal | None) -> Decimal:
	"""Currency values arrive as floats; through their shortest repr they become the cents they were stored in."""
	return Decimal(str(amount or 0)).quantize(CENT)


def asset_sales_without_tax(
	company: str, from_date: date | str, to_date: date | str, names: Collection[str] | None = None
) -> list[AssetSale]:
	"""The company's submitted Sales Invoices without tax that sell a fixed asset through the row with the Asset
	(is_fixed_asset and asset of Sales Invoice Item, ERPNext 16), each with the price of its asset rows, by invoice;
	returns and opening entries are left out. ``names`` as for load_lines."""
	invoice = frappe.qb.DocType(SALES.doctype)
	item = frappe.qb.DocType(SALES.items)
	party = frappe.qb.DocType(SALES.party_doctype)
	address = frappe.qb.DocType("Address")
	query = (
		frappe.qb.from_(item)
		.inner_join(invoice)
		.on(invoice.name == item.parent)
		.left_join(party)
		.on(party.name == invoice[SALES.party])
		.left_join(address)
		.on(address.name == invoice[SALES.address])
		.where(item.parenttype == SALES.doctype)
		.where(invoice.company == company)
		.where(invoice.docstatus == 1)
		.where(invoice.is_opening == "No")
		.where(invoice.is_return == 0)
		.where(invoice.base_total_taxes_and_charges == 0)
		.where(item.is_fixed_asset == 1)
		.where(item.asset.isnotnull() & (item.asset != ""))
	)
	if names is None:
		query = query.where(invoice.posting_date.between(from_date, to_date))
	else:
		query = query.where(invoice.name.isin(sorted(names) or [""]))
	columns = (invoice.name, invoice[SALES.party], party[SALES.party_name], party.tax_id, address.country)
	rows = (
		query.select(*columns, Sum(item.base_net_amount).as_("net_amount"))
		.groupby(*columns)
		.orderby(invoice.name)
		.run(as_dict=True)
	)
	return [
		AssetSale(
			voucher_no=row.name,
			party=party_label(row[SALES.party], row[SALES.party_name]),
			party_country=row.country,
			party_tax_id=row.tax_id,
			net_amount=_cents(row.net_amount),
		)
		for row in rows
	]


def asset_sale_corrections(names: Iterable[str]) -> list[AssetSaleCorrection]:
	"""Of the Sales Invoices ``names``, those that book back the tax of a taxed asset sale through the row with the
	Asset: a credit note against such a sale, or the sale itself once cancelled."""
	names = sorted(set(names))
	if not names:
		return []
	invoices = frappe.get_all(
		SALES.doctype,
		filters={"name": ["in", names]},
		fields=["name", "is_return", "return_against", "docstatus"],
	)
	candidates = {row.return_against if row.is_return else row.name for row in invoices} - {None, ""}
	sold = set(
		frappe.get_all(
			SALES.items,
			filters={
				"parenttype": SALES.doctype,
				"parent": ["in", sorted(candidates) or [""]],
				"is_fixed_asset": 1,
				"asset": ["is", "set"],
			},
			pluck="parent",
		)
	)
	taxed = set(
		frappe.get_all(
			SALES.doctype,
			filters={"name": ["in", sorted(sold) or [""]], "base_total_taxes_and_charges": ["!=", 0]},
			pluck="name",
		)
	)
	found = []
	for row in sorted(invoices, key=lambda row: row.name):
		if row.is_return and row.return_against in taxed:
			found.append(AssetSaleCorrection(row.name, row.return_against))
		elif not row.is_return and row.docstatus == 2 and row.name in taxed:
			found.append(AssetSaleCorrection(row.name, None))
	return found


# Bei Ist-Versteuerung: the fields load_receipts reads beyond the standard ones (name, parent, idx, docstatus,
# creation), each one the DocType has in ERPNext 16; the rows of the move are told by these fields of Advance Taxes and
# Charges alone.
RECEIPT_FIELDS = MappingProxyType(
	{
		"Payment Entry": ("company", "posting_date", "payment_type", "party_type", "party", "party_name"),
		"Payment Entry Reference": ("reference_doctype", "reference_name", "allocated_amount"),
		"Advance Taxes and Charges": (
			"account_head",
			"charge_type",
			"add_deduct_tax",
			"included_in_paid_amount",
			"tax_amount",
			"description",
		),
		"Sales Invoice": (
			"company",
			"posting_date",
			"customer",
			"customer_name",
			"is_return",
			"return_against",
		),
		"Payment Ledger Entry": (
			"voucher_type",
			"voucher_no",
			"against_voucher_type",
			"against_voucher_no",
			"posting_date",
			"amount",
			"delinked",
		),
	}
)
_PAYMENT = "Payment Entry"
_RECEIVED_BY = ("Payment Entry", "Journal Entry")

type _Order = tuple[date, datetime, str]


def load_receipts(
	company: str,
	from_date: date | str,
	to_date: date | str,
	not_due_accounts: Collection[str],
	taxation_for: Callable[[int], Taxation],
) -> Receipts:
	"""Bei Ist-Versteuerung: the company's submitted Payment Entries received from customers from ``from_date`` to
	``to_date``, both included, on Sales Invoices, as steuerbote.ustva.receipts reads them; it only reads.

	Per payment and invoice paid: the amount allocated, the tax of the invoice per account not yet due (the numbers
	``not_due_accounts``) after its credit notes up to the payment, the tax earlier payments moved from these accounts,
	the open amount of the invoice before the payment (Payment Ledger Entry) and whether the payment settles it, and
	the taxation of the year of the invoice by ``taxation_for``. The tax stays on „Umsatzsteuer nicht fällig“ until
	the payment (DATEV Dok.-Nr. 1080673), so the ledger of the invoice and its credit notes on these accounts is its
	tax not yet due. Beside them every row of the payments' tables of taxes, and the credit notes of the period with
	the amount received on their invoice before them. One voucher is earlier than another on an invoice by the posting
	date of its Payment Ledger Entry against the invoice, then by the time that entry was made."""
	payments = _payments(company, from_date, to_date)
	references = _references(payments)
	invoices = sorted({row.reference_name for row in references})
	paying = _payments_of(invoices)
	notes_of = _credit_notes_of(invoices)
	taxes = _not_due_taxes(
		[*invoices, *(note.name for rows in notes_of.values() for note in rows)], not_due_accounts
	)
	ledger = _PaymentLedger(invoices)
	moves = _moved(paying)
	years = {row.name: getdate(row.posting_date).year for row in _sales_invoices(invoices)}
	receipts = []
	for payment in payments:
		for row in (row for row in references if row.parent == payment.name):
			invoice = row.reference_name
			when = ledger.at(invoice, payment)
			tax = dict(taxes.get(invoice, {}))
			for note in notes_of.get(invoice, ()):
				if getdate(note.posting_date) <= when[0]:
					for account, amount in taxes.get(note.name, {}).items():
						if account in tax:
							tax[account] += amount
			moved: dict[str, Decimal] = {}
			for earlier, account, amount in moves.get(invoice, ()):
				if ledger.at(invoice, paying[earlier]) < when:
					moved[account] = moved.get(account, ZERO) + amount
			before = ledger.open_before(invoice, when)
			allocated = _cents(row.allocated_amount)
			receipts.append(
				Receipt(
					payment=f"{_PAYMENT}:{payment.name}",
					posting_date=getdate(payment.posting_date),
					invoice=invoice,
					allocated=allocated,
					invoice_tax=tax,
					transferred_before=moved,
					settles=allocated >= before,
					party=party_label(payment.party, payment.party_name),
					outstanding=before,
					invoice_taxation=taxation_for(years[invoice]),
				)
			)
	return Receipts(
		receipts=receipts,
		transfers=[
			TransferLine(
				payment=f"{_PAYMENT}:{row.parent}",
				account=(row.account_number or row.account_head).strip(),
				charge_type=row.charge_type,
				included_in_paid_amount=bool(row.included_in_paid_amount),
				add_deduct=row.add_deduct_tax,
				amount=_cents(row.tax_amount),
				description=row.description or "",
			)
			for row in _tax_rows([payment.name for payment in payments])
		],
		credit_notes=_received_before_notes(company, from_date, to_date),
	)


def open_sales_invoices(
	company: str, day: date | str, not_due_accounts: Collection[str]
) -> list[OpenInvoice]:
	"""Bei Ist-Versteuerung: the company's submitted Sales Invoices posted up to ``day`` with tax on the accounts not
	yet due (the numbers ``not_due_accounts``) that are open on that day or still have tax on these accounts, by name;
	it only reads.

	Per invoice its tax per account not yet due after its credit notes up to the day, the tax its payments moved from
	these accounts up to the day, and whether it is settled on the day (Payment Ledger Entry): the tax stays on
	„Umsatzsteuer nicht fällig“ until the payment (DATEV Dok.-Nr. 1080673), so a settled invoice keeps none."""
	day = getdate(day)
	taxes = _not_due_taxes_until(company, day, not_due_accounts)
	notes = {
		row.name: row.return_against
		for rows in _credit_notes_of(sorted(taxes)).values()
		for row in rows
		if getdate(row.posting_date) <= day
	}
	tax_of: dict[str, dict[str, Decimal]] = {}
	for voucher in sorted(taxes):
		if voucher in notes:
			continue
		tax_of[voucher] = dict(taxes[voucher])
	for note, invoice in notes.items():
		if invoice in tax_of:
			for account, amount in taxes.get(note, {}).items():
				if account in tax_of[invoice]:
					tax_of[invoice][account] += amount
	invoices = sorted(tax_of)
	paying = {name: row for name, row in _payments_of(invoices).items() if getdate(row.posting_date) <= day}
	moved: dict[str, dict[str, Decimal]] = {}
	for invoice, moves in _moved(paying).items():
		for _payment, account, amount in moves:
			moved.setdefault(invoice, {})[account] = moved.get(invoice, {}).get(account, ZERO) + amount
	ledger = _PaymentLedger(invoices)
	found = []
	for invoice in invoices:
		item = OpenInvoice(
			invoice=invoice,
			invoice_tax=tax_of[invoice],
			transferred=moved.get(invoice, {}),
			settled=ledger.open_on(invoice, day) <= ZERO,
		)
		if not item.settled or any(item.rest(account) for account in item.invoice_tax):
			found.append(item)
	return found


def not_due_balances(company: str, day: date | str, not_due_accounts: Collection[str]) -> dict[str, Decimal]:
	"""Bei Ist-Versteuerung: the balance of each account not yet due on ``day``, credit less debit, as the tax not yet
	due it holds (steuerbote.ledger.closing_balances)."""
	return {
		account: -balance for account, balance in closing_balances(company, day, not_due_accounts).items()
	}


def _payments(company: str, from_date: date | str, to_date: date | str) -> list:
	payment = frappe.qb.DocType(_PAYMENT)
	return (
		frappe.qb.from_(payment)
		.select(payment.name, payment.posting_date, payment.creation, payment.party, payment.party_name)
		.where(payment.company == company)
		.where(payment.docstatus == 1)
		.where(payment.payment_type == "Receive")
		.where(payment.party_type == "Customer")
		.where(payment.posting_date.between(from_date, to_date))
		.orderby(payment.posting_date)
		.orderby(payment.creation)
		.orderby(payment.name)
		.run(as_dict=True)
	)


def _references(payments: list) -> list:
	"""The Sales Invoices the payments are allocated to, in the order of the payments' rows."""
	if not payments:
		return []
	reference = frappe.qb.DocType("Payment Entry Reference")
	return (
		frappe.qb.from_(reference)
		.select(reference.parent, reference.reference_name, reference.allocated_amount)
		.where(reference.parenttype == _PAYMENT)
		.where(reference.parent.isin([payment.name for payment in payments]))
		.where(reference.reference_doctype == "Sales Invoice")
		.orderby(reference.parent)
		.orderby(reference.idx)
		.run(as_dict=True)
	)


def _payments_of(invoices: list[str]) -> dict[str, frappe._dict]:
	"""Every submitted Payment Entry allocated to one of the invoices, whenever posted, with the invoices it names."""
	if not invoices:
		return {}
	payment = frappe.qb.DocType(_PAYMENT)
	reference = frappe.qb.DocType("Payment Entry Reference")
	rows = (
		frappe.qb.from_(reference)
		.inner_join(payment)
		.on(payment.name == reference.parent)
		.select(payment.name, payment.posting_date, payment.creation, reference.reference_name)
		.where(reference.parenttype == _PAYMENT)
		.where(reference.reference_doctype == "Sales Invoice")
		.where(reference.reference_name.isin(invoices))
		.where(payment.docstatus == 1)
		.run(as_dict=True)
	)
	found: dict[str, frappe._dict] = {}
	for row in rows:
		found.setdefault(row.name, frappe._dict(row, invoices=set())).invoices.add(row.reference_name)
	return found


def _moved(paying: dict[str, frappe._dict]) -> dict[str, list[tuple[str, str, Decimal]]]:
	"""Per invoice the moves of its payments from an account (payment, account number, amount): the rows Deduct, Actual
	and not included in the paid amount whose description names this one of the payment's invoices as a word."""
	found: dict[str, list[tuple[str, str, Decimal]]] = {}
	for row in _tax_rows(sorted(paying)):
		named = paying[row.parent].invoices & set((row.description or "").split())
		if (
			len(named) == 1
			and row.charge_type == "Actual"
			and not row.included_in_paid_amount
			and row.add_deduct_tax == "Deduct"
		):
			account = (row.account_number or row.account_head).strip()
			found.setdefault(named.pop(), []).append((row.parent, account, _cents(row.tax_amount)))
	return found


def _tax_rows(payments: list[str]) -> list:
	"""The rows of the tables of taxes of the payments with the number of their account, in the order of their rows."""
	if not payments:
		return []
	tax = frappe.qb.DocType("Advance Taxes and Charges")
	payment = frappe.qb.DocType(_PAYMENT)
	account = frappe.qb.DocType("Account")
	return (
		frappe.qb.from_(tax)
		.inner_join(payment)
		.on(payment.name == tax.parent)
		.left_join(account)
		.on(account.name == tax.account_head)
		.select(
			tax.parent,
			tax.account_head,
			account.account_number,
			tax.charge_type,
			tax.add_deduct_tax,
			tax.included_in_paid_amount,
			tax.tax_amount,
			tax.description,
		)
		.where(tax.parenttype == _PAYMENT)
		.where(tax.parent.isin(payments))
		.orderby(payment.posting_date)
		.orderby(payment.creation)
		.orderby(tax.parent)
		.orderby(tax.idx)
		.run(as_dict=True)
	)


def _sales_invoices(names: list[str]) -> list:
	if not names:
		return []
	invoice = frappe.qb.DocType("Sales Invoice")
	return (
		frappe.qb.from_(invoice)
		.select(invoice.name, invoice.posting_date, invoice.customer, invoice.customer_name)
		.where(invoice.name.isin(names))
		.run(as_dict=True)
	)


def _credit_notes_query():
	invoice = frappe.qb.DocType("Sales Invoice")
	query = (
		frappe.qb.from_(invoice)
		.select(
			invoice.name,
			invoice.posting_date,
			invoice.creation,
			invoice.customer,
			invoice.customer_name,
			invoice.return_against,
		)
		.where(invoice.docstatus == 1)
		.where(invoice.is_return == 1)
		.where(invoice.return_against.isnotnull() & (invoice.return_against != ""))
		.orderby(invoice.posting_date)
		.orderby(invoice.creation)
		.orderby(invoice.name)
	)
	return query, invoice


def _credit_notes_of(invoices: list[str]) -> dict[str, list]:
	"""The submitted credit notes against each of the invoices, whenever posted."""
	if not invoices:
		return {}
	query, invoice = _credit_notes_query()
	found: dict[str, list] = {}
	for row in query.where(invoice.return_against.isin(invoices)).run(as_dict=True):
		found.setdefault(row.return_against, []).append(row)
	return found


def _credit_notes_between(company: str, from_date: date | str, to_date: date | str) -> list:
	query, invoice = _credit_notes_query()
	return (
		query.where(invoice.company == company)
		.where(invoice.posting_date.between(from_date, to_date))
		.run(as_dict=True)
	)


def _received_before_notes(company: str, from_date: date | str, to_date: date | str) -> list[CreditNote]:
	"""The credit notes of the period, each with the amount received on its invoice before it: what Payment Entries and
	Journal Entries took off the invoice in the Payment Ledger Entry."""
	notes = _credit_notes_between(company, from_date, to_date)
	ledger = _PaymentLedger(sorted({note.return_against for note in notes}))
	return [
		CreditNote(
			credit_note=f"Sales Invoice:{note.name}",
			invoice=note.return_against,
			party=party_label(note.customer, note.customer_name),
			received_before=ledger.received_before(note.return_against, ledger.at(note.return_against, note)),
		)
		for note in notes
	]


def _not_due_taxes(vouchers: list[str], accounts: Collection[str]) -> dict[str, dict[str, Decimal]]:
	"""Per Sales Invoice the tax it books on the accounts not yet due, credit less debit, without cancelled entries."""
	if not vouchers or not accounts:
		return {}
	gl_entry = frappe.qb.DocType("GL Entry")
	account = frappe.qb.DocType("Account")
	rows = (
		frappe.qb.from_(gl_entry)
		.inner_join(account)
		.on(account.name == gl_entry.account)
		.select(
			gl_entry.voucher_no,
			account.account_number,
			Sum(gl_entry.credit).as_("credit"),
			Sum(gl_entry.debit).as_("debit"),
		)
		.where(gl_entry.voucher_type == "Sales Invoice")
		.where(gl_entry.voucher_no.isin(vouchers))
		.where(gl_entry.is_cancelled == 0)
		.where(account.account_number.isin(list(accounts)))
		.groupby(gl_entry.voucher_no, account.account_number)
		.run(as_dict=True)
	)
	found: dict[str, dict[str, Decimal]] = {}
	for row in rows:
		found.setdefault(row.voucher_no, {})[row.account_number.strip()] = _cents(row.credit) - _cents(
			row.debit
		)
	return found


def _not_due_taxes_until(company: str, day: date, accounts: Collection[str]) -> dict[str, dict[str, Decimal]]:
	"""Per Sales Invoice of the company posted up to ``day``, credit notes included, the tax it books on the accounts
	not yet due, credit less debit, without cancelled entries."""
	if not accounts:
		return {}
	gl_entry = frappe.qb.DocType("GL Entry")
	account = frappe.qb.DocType("Account")
	rows = (
		frappe.qb.from_(gl_entry)
		.inner_join(account)
		.on(account.name == gl_entry.account)
		.select(
			gl_entry.voucher_no,
			account.account_number,
			Sum(gl_entry.credit).as_("credit"),
			Sum(gl_entry.debit).as_("debit"),
		)
		.where(gl_entry.company == company)
		.where(gl_entry.voucher_type == "Sales Invoice")
		.where(gl_entry.posting_date <= day)
		.where(gl_entry.is_cancelled == 0)
		.where(account.account_number.isin(list(accounts)))
		.groupby(gl_entry.voucher_no, account.account_number)
		.run(as_dict=True)
	)
	found: dict[str, dict[str, Decimal]] = {}
	for row in rows:
		found.setdefault(row.voucher_no, {})[row.account_number.strip()] = _cents(row.credit) - _cents(
			row.debit
		)
	return found


class _PaymentLedger:
	"""The Payment Ledger Entries that stand against Sales Invoices: per invoice its own amount, and what its credit
	notes, payments and Journal Entries take off it."""

	__slots__ = ("_entries",)

	def __init__(self, invoices: list[str]) -> None:
		self._entries: dict[str, list] = {}
		if not invoices:
			return
		entry = frappe.qb.DocType("Payment Ledger Entry")
		rows = (
			frappe.qb.from_(entry)
			.select(
				entry.voucher_type,
				entry.voucher_no,
				entry.against_voucher_no,
				entry.posting_date,
				entry.creation,
				entry.amount,
			)
			.where(entry.against_voucher_type == "Sales Invoice")
			.where(entry.against_voucher_no.isin(invoices))
			.where(entry.delinked == 0)
			.where(entry.docstatus == 1)
			.run(as_dict=True)
		)
		for row in rows:
			self._entries.setdefault(row.against_voucher_no, []).append(row)

	def at(self, invoice: str, voucher) -> _Order:
		"""Where ``voucher`` (a row with name, posting_date and creation) stands on the invoice: by its entry against
		it, or by the voucher itself where it has none."""
		for row in self._entries.get(invoice, ()):
			if row.voucher_no == voucher.name:
				return _order(row, row.voucher_no)
		return _order(voucher, voucher.name)

	def open_before(self, invoice: str, when: _Order) -> Decimal:
		"""The amount of the invoice open before the voucher at ``when``."""
		return self._sum(invoice, when, None)

	def open_on(self, invoice: str, day: date) -> Decimal:
		"""The amount of the invoice open at the end of ``day``."""
		return sum(
			(
				_cents(row.amount)
				for row in self._entries.get(invoice, ())
				if getdate(row.posting_date) <= day
			),
			ZERO,
		)

	def received_before(self, invoice: str, when: _Order) -> Decimal:
		"""What Payment Entries and Journal Entries took off the invoice before the voucher at ``when``."""
		return -self._sum(invoice, when, _RECEIVED_BY)

	def _sum(self, invoice: str, when: _Order, kinds: tuple[str, ...] | None) -> Decimal:
		return sum(
			(
				_cents(row.amount)
				for row in self._entries.get(invoice, ())
				if (kinds is None or row.voucher_type in kinds) and _order(row, row.voucher_no) < when
			),
			ZERO,
		)


def _order(row, name: str) -> _Order:
	return (getdate(row.posting_date), row.creation, name)
