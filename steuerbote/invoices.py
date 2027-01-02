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
not_due_balances and opening_balances the open items at the end of the period; like everything here they only read. Unlike the invoice
lines, the vouchers of a period bei Ist are those its ledger lines hold (vat_periods.Reported), so that every move the
Kennzahlen take is checked in the period that reports it, a payment booked after the filing of its period included.
"""

from collections import Counter
from collections.abc import Callable, Collection, Iterable
from collections.abc import Mapping as ReadOnlyMapping
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from types import MappingProxyType

import frappe
from frappe.query_builder.functions import Coalesce, Min, Sum
from frappe.utils import getdate

from steuerbote.ledger import REVERSAL_REMARKS, closing_balances
from steuerbote.ustva.mapping import Taxation
from steuerbote.ustva.period import Period
from steuerbote.ustva.plausibility import AssetSale, AssetSaleCorrection, InvoiceLine
from steuerbote.ustva.receipts import (
	ADVANCE_WORD,
	CreditNote,
	OpenInvoice,
	Receipt,
	Receipts,
	SalesInvoice,
	TransferLine,
)
from steuerbote.ustva.rounding import CENT, ZERO, to_cents
from steuerbote.vat_periods import Reported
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
		"Payment Entry": (
			"company",
			"posting_date",
			"payment_type",
			"party_type",
			"party",
			"party_name",
			"unallocated_amount",
			"paid_from_account_currency",
			"paid_to_account_currency",
			"reference_date",
		),
		"Payment Entry Reference": ("reference_doctype", "reference_name", "allocated_amount"),
		"Payment Entry Deduction": ("account", "amount", "description"),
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
			"currency",
			"is_return",
			"return_against",
			"is_opening",
			"is_pos",
			"base_write_off_amount",
			"base_rounding_adjustment",
		),
		"Sales Invoice Item": ("income_account",),
		"Payment Ledger Entry": (
			"voucher_type",
			"voucher_no",
			"against_voucher_type",
			"against_voucher_no",
			"posting_date",
			"amount",
			"delinked",
		),
		"Unreconcile Payment": ("company", "voucher_type", "voucher_no"),
		"Unreconcile Payment Entries": ("reference_doctype", "reference_name"),
		"Journal Entry": ("company", "posting_date", "is_opening"),
		"Journal Entry Account": (
			"reference_type",
			"reference_name",
			"party_type",
			"party",
			"credit",
			"debit",
			"is_advance",
			"account",
			"user_remark",
		),
		"Account": ("account_type", "account_number", "root_type"),
		"GL Entry": (
			"company",
			"voucher_type",
			"voucher_no",
			"remarks",
			"account",
			"credit",
			"debit",
			"is_cancelled",
			"is_opening",
		),
	}
)
_PAYMENT = "Payment Entry"
_JOURNAL = "Journal Entry"
_SALES_INVOICE = "Sales Invoice"
_RECEIVED_BY = (_PAYMENT, _JOURNAL)

type _Order = tuple[date, datetime, str]


def load_receipts(
	company: str,
	from_date: date | str,
	to_date: date | str,
	not_due_accounts: Collection[str],
	taxation_for: Callable[[int], Taxation],
	period_of: Callable[[date], tuple[Period, date | None]],
	books_start: date | None = None,
	reported: Reported | None = None,
	charges: Collection[str] = (),
) -> Receipts:
	"""Bei Ist-Versteuerung: the payments of the company's customers from ``from_date`` to ``to_date``, both included,
	as steuerbote.ustva.receipts reads them; it only reads.

	Per Payment Entry and Sales Invoice it pays, and per Journal Entry that takes an amount off a Sales Invoice: the
	amount allocated, of a Payment Entry the sum of its rows on the invoice, which ERPNext 16 gives one per payment term
	when the Payment Terms Template of the invoice allocates by payment terms, the tax of the invoice per account not yet due (the numbers ``not_due_accounts``) after its credit
	notes up to the payment, the tax earlier Payment Entries moved from these accounts and their number, the open amount of the invoice
	before the payment (Payment Ledger Entry) and whether the payment settles it, the taxation of the year of the
	invoice by ``taxation_for``, and the numbers of the accounts the invoice credits in the ledger, credit greater than
	debit, so that a part payment of an invoice with a part beside its rate that has no tax not yet due is told. The tax stays on „Umsatzsteuer nicht fällig“ until the payment (DATEV Dok.-Nr.
	1080673), so the ledger of the invoice and its credit notes on these accounts is its tax not yet due. A Payment
	Entry that names no invoice is one receipt without an invoice, and so is each Journal Entry that credits a customer
	without naming a Sales Invoice and takes in consideration (_journals) or marks the row as an advance („Is Advance“,
	which ERPNext 16 asks for on such a row and requires on one that names a Sales Order). A Journal Entry that debits
	its customers in all, on a Sales Invoice or for consideration given back, is a payment to the customer, such as a
	returned direct debit; an opening entry is none.

	What other vouchers took off the accounts not yet due for an invoice before the payment (_reductions) lowers its tax
	as its credit notes do, and what the payment itself deducts there is ``Receipt.reduced``.

	With them the facts of the cases that hold the return: the amount allocated to no invoice, which is the amount not
	allocated together with the amounts allocated to other vouchers, such as a Sales Order, that ERPNext counts as
	allocated (Payment Entry set_unallocated_amount), with these vouchers, and for such a Journal Entry its credit to
	the customer with the vouchers its rows name; the deductions without those on the accounts ``charges``, which a bank
	or payment service keeps and which lower no Entgelt; the day the money was received by the reference date of the
	payment, where it lies in another period than the posting date; a currency other
	than the company's, a payment to the customer and whether the invoice it names is a credit note, an invoice that is
	an opening entry or dated before ``books_start``, the invoices whose allocation an Unreconcile Payment undid, and
	for a cancelled Payment Entry, posted or cancelled in the time, the day of its cancellation (when its reversal was
	entered) with the period of its posting date and the day that period was first filed, by ``period_of``. Beside
	them every row of the tables of taxes of the Payment Entries that stand, the credit notes of the period with the
	amount received on their invoice before them that they give back, and the Sales Invoices of the period with the facts of their cases.
	One voucher is earlier than another on an invoice by the posting date of its Payment Ledger Entry against the
	invoice, then by the time that entry was made; what a cancelled voucher took off an invoice counts for nothing.

	A credit note with an open amount of its own, which ERPNext 16 gives every new one (update_outstanding_for_self),
	stands beside its invoice: a payment that settles both names both, each with its own tax, so that the tax of the note
	counts once. Once a Journal Entry set the whole of it off against its invoice (_PaymentLedger.offsets), it lowers the
	tax of the invoice, as a credit note without an open amount of its own does from its day on; that Journal Entry names
	the credit note (``Receipt.offsets``) when it has no other row. The rest of an invoice, above which a payment is an
	overpayment, is less the open amounts of its credit notes the payment does not take.

	With ``reported``, the vouchers of the period of the Voranmeldung (VatLedger.reported_between): a voucher is in the
	time when the ledger places one of its bookings there, so a payment booked after the filing of its period counts
	where its move counts, in the period open then with „Belege für abgegebene Zeiträume“ = Current Period
	(steuerbote.ustva.assignment), and is checked there; without it, by its posting date."""
	currency = frappe.db.get_value("Company", company, "default_currency")
	reported = reported or _by_posting_date(from_date, to_date)
	payments = _payments(company, reported)
	journals = _journals(company, reported)
	allocated = _references(payments)
	references = [row for row in allocated if row.reference_doctype == _SALES_INVOICE]
	elsewhere: dict[str, list] = {}
	paid_by: dict[str, dict[str, Decimal]] = {}
	for row in allocated:
		if row.reference_doctype != _SALES_INVOICE:
			elsewhere.setdefault(row.parent, []).append(row)
			continue
		paid = paid_by.setdefault(row.parent, {})
		paid[row.reference_name] = paid.get(row.reference_name, ZERO) + _cents(row.allocated_amount)
	invoices = sorted(
		{row.reference_name for row in references} | {name for journal in journals for name in journal.paid}
	)
	paying = _payments_of(invoices)
	payments_on: dict[str, list] = {}
	for paid_with in paying.values():
		for name in paid_with.invoices:
			payments_on.setdefault(name, []).append(paid_with)
	notes_of = _credit_notes_of(invoices)
	taxes = _not_due_taxes(
		[*invoices, *(note.name for rows in notes_of.values() for note in rows)], not_due_accounts
	)
	ledger = _PaymentLedger(invoices, notes_of)
	moves = _moved(paying)
	facts = {row.name: row for row in _sales_invoices(invoices)}
	booked = _booked_accounts(invoices, {name for name, row in facts.items() if row.is_return})
	deductions = _deductions(payments, charges)
	reductions = _reductions(company, paying, not_due_accounts)
	undone = _unreconciled(company, payments)

	def receipt(voucher, invoice: str, allocated: Decimal, **known) -> Receipt:
		when = ledger.at(invoice, voucher)
		tax = dict(taxes.get(invoice, {}))
		for note in notes_of.get(invoice, ()):
			if getdate(note.posting_date) <= when[0] and ledger.lowers(invoice, note.name, when):
				for account, amount in taxes.get(note.name, {}).items():
					if account in tax:
						tax[account] += amount
		moved: dict[str, Decimal] = {}
		for earlier, account, amount in moves.get(invoice, ()):
			if ledger.at(invoice, paying[earlier]) < when:
				moved[account] = moved.get(account, ZERO) + amount
		reduced: dict[str, Decimal] = {}
		for earlier, account, amount in reductions.get(invoice, ()):
			if earlier.name == voucher.name:
				reduced[account] = reduced.get(account, ZERO) + amount
			elif account in tax and ledger.at(invoice, earlier) < when:
				tax[account] -= amount
		before = ledger.open_before(invoice, when)
		# A cancelled payment may name an invoice that was cancelled and deleted since.
		invoice_facts = facts.get(invoice) or frappe._dict(posting_date=voucher.posting_date)
		invoice_currency = (
			invoice_facts.currency if invoice_facts.currency not in ("", None, currency) else ""
		)
		return Receipt(
			posting_date=getdate(voucher.posting_date),
			invoice=invoice,
			allocated=allocated,
			invoice_tax=tax,
			transferred_before=moved,
			reduced=reduced,
			settles=allocated <= before if before < ZERO else allocated >= before,
			outstanding=ledger.rest_before(invoice, voucher),
			earlier=sum(ledger.at(invoice, other) < when for other in payments_on.get(invoice, ())),
			invoice_taxation=taxation_for(getdate(invoice_facts.posting_date).year),
			invoice_before_start=invoice_facts.is_opening == "Yes"
			or (books_start is not None and getdate(invoice_facts.posting_date) < books_start),
			invoice_is_return=bool(invoice_facts.is_return),
			invoice_accounts=booked.get(invoice, ()),
			**{"currency": invoice_currency, **known},
		)

	receipts = []
	for payment in payments:
		others = elsewhere.get(payment.name, ())
		known = {
			"payment": f"{_PAYMENT}:{payment.name}",
			"party": party_label(payment.party, payment.party_name),
			"unallocated": _cents(payment.unallocated_amount)
			+ sum((_cents(row.allocated_amount) for row in others), ZERO),
			"other_references": tuple(f"{row.reference_doctype}:{row.reference_name}" for row in others),
			"deductions": deductions.get(payment.name, ZERO),
			"to_customer": payment.payment_type == "Pay",
			"unreconciled": undone.get(payment.name, ()),
			"received_on": _received_on(payment, period_of),
		}
		other = next(
			(
				found
				for found in (payment.paid_from_account_currency, payment.paid_to_account_currency)
				if found and found != currency
			),
			"",
		)
		if other:
			known["currency"] = other
		if payment.cancelled_on is not None:
			period, filed_on = period_of(getdate(payment.posting_date))
			known |= {"cancelled_on": payment.cancelled_on, "period": period, "period_filed_on": filed_on}
		paid = paid_by.get(payment.name, {})
		for invoice, amount in paid.items():
			receipts.append(receipt(payment, invoice, amount, **known))
		if not paid:
			receipts.append(
				Receipt(
					posting_date=getdate(payment.posting_date),
					invoice="",
					allocated=ZERO,
					invoice_tax={},
					transferred_before={},
					settles=False,
					**known,
				)
			)
	for journal in journals:
		known = {
			"payment": f"{_JOURNAL}:{journal.name}",
			"party": party_label(journal.party, journal.party_name),
		}
		opening = journal.is_opening == "Yes"
		for invoice, amount in journal.paid.items():
			if amount > ZERO:
				offset = ledger.offsets(invoice).get(journal.name, "") if journal.rows == 2 else ""
				receipts.append(receipt(journal, invoice, amount, offsets=offset, **known))
			elif amount < ZERO and journal.taken < ZERO and not opening:
				receipts.append(receipt(journal, invoice, amount, to_customer=True, **known))
		if journal.credit > ZERO:
			named = journal.money or journal.advance or (journal.received and not opening)
		else:
			named = journal.credit < ZERO and journal.taken < ZERO and journal.returned and not opening
		if named:
			receipts.append(
				Receipt(
					posting_date=getdate(journal.posting_date),
					invoice="",
					allocated=ZERO,
					invoice_tax={},
					transferred_before={},
					settles=False,
					unallocated=abs(journal.credit),
					other_references=journal.references,
					to_customer=journal.credit < ZERO,
					**known,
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
			for row in _tax_rows([payment.name for payment in payments if payment.cancelled_on is None])
		],
		credit_notes=_notes_of_period(company, reported),
		invoices=_invoices_of_period(company, reported),
	)


def _received_on(payment, period_of: Callable[[date], tuple[Period, date | None]]) -> date | None:
	"""The reference date of a payment received, where it lies in another period than its posting date."""
	posted = getdate(payment.posting_date)
	day = getdate(payment.reference_date) if payment.reference_date else posted
	if payment.payment_type != "Receive" or (day.year, day.month) == (posted.year, posted.month):
		return None
	return None if period_of(day)[0] == period_of(posted)[0] else day


def open_sales_invoices(
	company: str, day: date | str, not_due_accounts: Collection[str]
) -> list[OpenInvoice]:
	"""Bei Ist-Versteuerung: the company's submitted Sales Invoices posted up to ``day`` with tax on the accounts not
	yet due (the numbers ``not_due_accounts``) that are open on that day or still have tax on these accounts, by name;
	it only reads.

	Per invoice its tax per account not yet due after its credit notes up to the day, the tax the payments of it and of
	these credit notes moved from these accounts up to the day and what other vouchers took off them (_reductions), and
	whether it is settled on the day with the credit notes that have an open amount of their own (Payment Ledger Entry):
	the tax stays on „Umsatzsteuer nicht fällig“ until the payment (DATEV Dok.-Nr. 1080673), so a settled invoice keeps
	none. Where the customer has an amount to come from the invoice and its credit notes, it is refundable. Each move is
	rounded to cents, and so is the tax of a credit note set off beside the invoice, so their sum may differ from its
	tax by half a cent for each of them."""
	day = getdate(day)
	taxes = _not_due_taxes_until(company, day, not_due_accounts)
	notes_of = {
		invoice: [row for row in rows if getdate(row.posting_date) <= day]
		for invoice, rows in _credit_notes_of(sorted(taxes)).items()
	}
	notes = {row.name: invoice for invoice, rows in notes_of.items() for row in rows}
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
	paid = _payments_of([*invoices, *sorted(notes)])
	paying = {name: row for name, row in paid.items() if getdate(row.posting_date) <= day}
	moved: dict[str, dict[str, Decimal]] = {}
	count: Counter[str] = Counter()
	for name, moves in _moved(paying).items():
		invoice = notes.get(name, name)
		for _payment, account, amount in moves:
			moved.setdefault(invoice, {})[account] = moved.get(invoice, {}).get(account, ZERO) + amount
			count[invoice] += 1
	reduced: dict[str, dict[str, Decimal]] = {}
	for name, rows in _reductions(company, paying, not_due_accounts).items():
		invoice = notes.get(name, name)
		for voucher, account, amount in rows:
			if getdate(voucher.posting_date) <= day:
				reduced.setdefault(invoice, {})[account] = (
					reduced.get(invoice, {}).get(account, ZERO) + amount
				)
	ledger = _PaymentLedger(invoices, notes_of)
	found = []
	for invoice in invoices:
		beside = [note.name for note in notes_of.get(invoice, ()) if ledger.stands_beside(note.name)]
		rest = ledger.open_on(invoice, day) + sum((ledger.open_on(note, day) for note in beside), ZERO)
		item = OpenInvoice(
			invoice=invoice,
			invoice_tax=tax_of[invoice],
			transferred=moved.get(invoice, {}),
			settled=rest <= ZERO,
			reduced=reduced.get(invoice, {}),
			rounding=to_cents((count[invoice] + len(beside)) * CENT / 2) if beside else ZERO,
			refundable=rest < ZERO,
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


def opening_balances(company: str, day: date | str, not_due_accounts: Collection[str]) -> dict[str, Decimal]:
	"""Bei Ist-Versteuerung: per account not yet due the tax an opening entry other than a Sales Invoice brought into the
	books up to ``day``, credit less debit, less what payments and Journal Entries took off the account up to then for
	opening invoices that book no tax of their own there: their tax is part of the opening balance."""
	day = getdate(day)
	gl_entry = frappe.qb.DocType("GL Entry")
	account = frappe.qb.DocType("Account")
	rows = (
		frappe.qb.from_(gl_entry)
		.inner_join(account)
		.on(account.name == gl_entry.account)
		.select(account.account_number, Sum(gl_entry.credit).as_("credit"), Sum(gl_entry.debit).as_("debit"))
		.where(gl_entry.company == company)
		.where(gl_entry.is_opening == "Yes")
		.where(gl_entry.voucher_type != _SALES_INVOICE)
		.where(gl_entry.posting_date <= day)
		.where(gl_entry.is_cancelled == 0)
		.where(account.account_number.isin(list(not_due_accounts) or [""]))
		.groupby(account.account_number)
		.run(as_dict=True)
	)
	found = {
		row.account_number.strip(): balance
		for row in rows
		if (balance := _cents(row.credit) - _cents(row.debit))
	}
	if not found:
		return {}
	opening = frappe.get_all(
		_SALES_INVOICE, filters={"company": company, "docstatus": 1, "is_opening": "Yes"}, pluck="name"
	)
	untaxed = sorted(set(opening) - _not_due_taxes(opening, not_due_accounts).keys())
	paying = {name: row for name, row in _payments_of(untaxed).items() if getdate(row.posting_date) <= day}
	reductions = _reductions(company, paying, not_due_accounts)
	for invoice, rows in _moved(paying).items():
		if invoice in untaxed:
			reductions.setdefault(invoice, []).extend(
				(paying[payment], number, amount) for payment, number, amount in rows
			)
	for invoice in untaxed:
		for voucher, number, amount in reductions.get(invoice, ()):
			if number in found and getdate(voucher.posting_date) <= day:
				found[number] -= amount
	return found


def _by_posting_date(from_date: date | str, to_date: date | str) -> Reported:
	"""The vouchers of a time by their posting dates alone, for a reader without the ledger of the period."""
	return Reported(getdate(from_date), getdate(to_date), frozenset(), frozenset())


def _in_time(reported: Reported, doctype: str, rows: list) -> list:
	"""The rows of vouchers of ``doctype`` that the time reports (Reported.reads)."""
	return [row for row in rows if reported.reads(f"{doctype}:{row.name}", getdate(row.posting_date))]


def _payments(company: str, reported: Reported) -> list:
	"""The Payment Entries of customers, received or paid to them: those that stand, in the time (Reported.reads), and
	those cancelled, in the time or cancelled in it, each with the day of its cancellation or None; a cancelled one
	without reversing entries is taken as cancelled on the day it was last changed."""
	cancelled = _cancelled_on(company)
	in_time = {name for name, day in cancelled.items() if reported.start <= day <= reported.end}
	payment = frappe.qb.DocType(_PAYMENT)
	placed = payment.posting_date.between(reported.start, reported.end) | payment.name.isin(
		reported.names(_PAYMENT) or [""]
	)
	rows = (
		frappe.qb.from_(payment)
		.select(
			payment.name,
			payment.docstatus,
			payment.posting_date,
			payment.creation,
			payment.modified,
			payment.payment_type,
			payment.party,
			payment.party_name,
			payment.unallocated_amount,
			payment.paid_from_account_currency,
			payment.paid_to_account_currency,
			payment.reference_date,
		)
		.where(payment.company == company)
		.where(payment.party_type == "Customer")
		.where(payment.payment_type.isin(["Receive", "Pay"]))
		.where(
			((payment.docstatus == 1) & placed)
			| ((payment.docstatus == 2) & (placed | payment.name.isin(sorted(in_time) or [""])))
		)
		.orderby(payment.posting_date)
		.orderby(payment.creation)
		.orderby(payment.name)
		.run(as_dict=True)
	)
	rows = [
		row
		for row in rows
		if (row.docstatus == 2 and row.name in in_time)
		or reported.reads(f"{_PAYMENT}:{row.name}", getdate(row.posting_date))
	]
	for row in rows:
		row.cancelled_on = (cancelled.get(row.name) or getdate(row.modified)) if row.docstatus == 2 else None
	return rows


def _cancelled_on(company: str) -> dict[str, date]:
	"""The day each Payment Entry of the company was cancelled: when the first of its reversing GL Entries was
	entered, the day „Unveränderliches Hauptbuch aktivieren“ also posts them on."""
	gl_entry = frappe.qb.DocType("GL Entry")
	rows = (
		frappe.qb.from_(gl_entry)
		.select(gl_entry.voucher_no, Min(gl_entry.creation).as_("entered"))
		.where(gl_entry.company == company)
		.where(gl_entry.voucher_type == _PAYMENT)
		.where(Coalesce(gl_entry.remarks, "").like(f"{REVERSAL_REMARKS}%"))
		.groupby(gl_entry.voucher_no)
		.run(as_dict=True)
	)
	return {row.voucher_no: getdate(row.entered) for row in rows}


def _journals(company: str, reported: Reported) -> list[frappe._dict]:
	"""The submitted Journal Entries in the time (Reported.reads) with a row on a customer, in their order, each with its
	first customer, the number of its ``rows``, what it takes off each Sales Invoice it names (``paid``, credit less
	debit), what it takes off customers without naming one (``credit``) and in all (``taken``), the other vouchers these
	rows name, whether one is an advance („Is Advance“), and by its rows on no customer whether it posts on a bank or
	cash account (``money``) and what consideration these rows take in (``received``) or give (``returned``): an amount
	on an account of the balance sheet that is no tax, such as money in transit at a payment service, the account of a
	supplier it is set off against or a private one. One on the revenue, an expense or a tax is none."""
	journal = frappe.qb.DocType(_JOURNAL)
	row = frappe.qb.DocType("Journal Entry Account")
	customer = frappe.qb.DocType("Customer")
	rows = (
		frappe.qb.from_(row)
		.inner_join(journal)
		.on(journal.name == row.parent)
		.left_join(customer)
		.on(customer.name == row.party)
		.select(
			journal.name,
			journal.posting_date,
			journal.creation,
			journal.is_opening,
			row.party,
			customer.customer_name.as_("party_name"),
			row.credit,
			row.debit,
			row.is_advance,
			row.reference_type,
			row.reference_name,
		)
		.where(row.parenttype == _JOURNAL)
		.where(journal.company == company)
		.where(journal.docstatus == 1)
		.where(
			journal.posting_date.between(reported.start, reported.end)
			| journal.name.isin(reported.names(_JOURNAL) or [""])
		)
		.where(row.party_type == "Customer")
		.orderby(journal.posting_date)
		.orderby(journal.name)
		.orderby(row.idx)
		.run(as_dict=True)
	)
	found: dict[str, frappe._dict] = {}
	for entry in _in_time(reported, _JOURNAL, rows):
		known = found.setdefault(
			entry.name,
			frappe._dict(
				entry,
				paid={},
				credit=ZERO,
				taken=ZERO,
				references=(),
				advance=False,
				rows=0,
				money=False,
				received=False,
				returned=False,
			),
		)
		amount = _cents(entry.credit) - _cents(entry.debit)
		known.rows += 1
		known.taken += amount
		if entry.reference_type == _SALES_INVOICE:
			known.paid[entry.reference_name] = known.paid.get(entry.reference_name, ZERO) + amount
			continue
		known.credit += amount
		known.advance = known.advance or entry.is_advance == "Yes"
		if entry.reference_type and entry.reference_name:
			reference = f"{entry.reference_type}:{entry.reference_name}"
			if reference not in known.references:
				known.references += (reference,)
	if not found:
		return []
	account = frappe.qb.DocType("Account")
	for other in (
		frappe.qb.from_(row)
		.inner_join(account)
		.on(account.name == row.account)
		.select(row.parent, row.debit, row.credit, account.account_type, account.root_type)
		.where(row.parenttype == _JOURNAL)
		.where(row.parent.isin(sorted(found)))
		.where(Coalesce(row.party_type, "") != "Customer")
		.run(as_dict=True)
	):
		known = found[other.parent]
		known.rows += 1
		if other.account_type in ("Bank", "Cash"):
			known.money = True
		if other.root_type in ("Asset", "Liability", "Equity") and other.account_type != "Tax":
			amount = _cents(other.debit) - _cents(other.credit)
			known.received = known.received or amount > ZERO
			known.returned = known.returned or amount < ZERO
	return list(found.values())


def _reductions(
	company: str, paying: ReadOnlyMapping[str, frappe._dict], accounts: Collection[str]
) -> dict[str, list[tuple[frappe._dict, str, Decimal]]]:
	"""Per Sales Invoice what vouchers take off the accounts not yet due for it beside the moves of its payments
	(voucher, account number, debit less credit): the rows of the table of deductions of its Payment Entries, such as
	the tax of a cash discount (book_tax_discount_loss of ERPNext 16), and the rows of Journal Entries that are no opening
	entry, such as the tax of a bad debt written off. ERPNext lets no row on a tax account name an invoice, so a row is
	that of the one invoice its remark or description names as a word, or else of the one its voucher refers to; a row
	of neither kind belongs to no invoice, and the balance of its account tells it."""
	found: dict[str, list[tuple[frappe._dict, str, Decimal]]] = {}
	if not accounts:
		return found
	account = frappe.qb.DocType("Account")

	def add(voucher: frappe._dict, text: str | None, invoices: Collection[str], number: str, amount: Decimal):
		named = set(invoices) & set((text or "").split()) or set(invoices)
		if len(named) == 1:
			found.setdefault(named.pop(), []).append((voucher, number.strip(), amount))

	if paying:
		deduction = frappe.qb.DocType("Payment Entry Deduction")
		for row in (
			frappe.qb.from_(deduction)
			.inner_join(account)
			.on(account.name == deduction.account)
			.select(deduction.parent, deduction.amount, deduction.description, account.account_number)
			.where(deduction.parenttype == _PAYMENT)
			.where(deduction.parent.isin(sorted(paying)))
			.where(account.account_number.isin(list(accounts)))
			.run(as_dict=True)
		):
			payment = paying[row.parent]
			add(payment, row.description, payment.invoices, row.account_number, _cents(row.amount))
	journal = frappe.qb.DocType(_JOURNAL)
	entry = frappe.qb.DocType("Journal Entry Account")
	rows = (
		frappe.qb.from_(entry)
		.inner_join(journal)
		.on(journal.name == entry.parent)
		.inner_join(account)
		.on(account.name == entry.account)
		.select(
			journal.name,
			journal.posting_date,
			journal.creation,
			entry.debit,
			entry.credit,
			entry.user_remark,
			account.account_number,
		)
		.where(entry.parenttype == _JOURNAL)
		.where(journal.company == company)
		.where(journal.docstatus == 1)
		.where(Coalesce(journal.is_opening, "No") != "Yes")
		.where(account.account_number.isin(list(accounts)))
		.run(as_dict=True)
	)
	if not rows:
		return found
	referenced: dict[str, set[str]] = {}
	for row in frappe.get_all(
		"Journal Entry Account",
		filters={
			"parenttype": _JOURNAL,
			"parent": ["in", sorted({row.name for row in rows})],
			"reference_type": _SALES_INVOICE,
		},
		fields=["parent", "reference_name"],
	):
		referenced.setdefault(row.parent, set()).add(row.reference_name)
	words = {word for row in rows for word in (row.user_remark or "").split()}
	named = set(
		frappe.get_all(
			_SALES_INVOICE, filters={"company": company, "name": ["in", sorted(words)]}, pluck="name"
		)
		if words
		else ()
	)
	for row in rows:
		of_the_row = named & set((row.user_remark or "").split())
		add(
			row,
			None,
			of_the_row or referenced.get(row.name, ()),
			row.account_number,
			_cents(row.debit) - _cents(row.credit),
		)
	return found


def _deductions(payments: list, charges: Collection[str]) -> dict[str, Decimal]:
	"""The sum of the table of deductions of each payment, without the rows on the accounts of ``charges``."""
	if not payments:
		return {}
	deduction = frappe.qb.DocType("Payment Entry Deduction")
	account = frappe.qb.DocType("Account")
	rows = (
		frappe.qb.from_(deduction)
		.left_join(account)
		.on(account.name == deduction.account)
		.select(deduction.parent, Sum(deduction.amount).as_("amount"))
		.where(deduction.parenttype == _PAYMENT)
		.where(deduction.parent.isin([payment.name for payment in payments]))
		.where(Coalesce(account.account_number, "").notin(list(charges) or ["-"]))
		.groupby(deduction.parent)
		.run(as_dict=True)
	)
	return {row.parent: _cents(row.amount) for row in rows if _cents(row.amount)}


def _unreconciled(company: str, payments: list) -> dict[str, tuple[str, ...]]:
	"""The Sales Invoices whose allocation to each payment a submitted Unreconcile Payment undid."""
	if not payments:
		return {}
	undo = frappe.qb.DocType("Unreconcile Payment")
	entry = frappe.qb.DocType("Unreconcile Payment Entries")
	rows = (
		frappe.qb.from_(entry)
		.inner_join(undo)
		.on(undo.name == entry.parent)
		.select(undo.voucher_no, entry.reference_name)
		.where(entry.parenttype == "Unreconcile Payment")
		.where(undo.company == company)
		.where(undo.docstatus == 1)
		.where(undo.voucher_type == _PAYMENT)
		.where(undo.voucher_no.isin([payment.name for payment in payments]))
		.where(entry.reference_doctype == "Sales Invoice")
		.orderby(undo.voucher_no)
		.orderby(entry.reference_name)
		.run(as_dict=True)
	)
	found: dict[str, list[str]] = {}
	for row in rows:
		if row.reference_name not in found.setdefault(row.voucher_no, []):
			found[row.voucher_no].append(row.reference_name)
	return {payment: tuple(names) for payment, names in found.items()}


def _invoices_of_period(company: str, reported: Reported) -> list[SalesInvoice]:
	"""The company's submitted Sales Invoices in the time (Reported.reads) with the facts of their cases: a payment in
	the invoice, the write-off and rounding adjustment in company currency, whether it has tax rows, and the numbers of
	the revenue accounts of its items."""
	invoice = frappe.qb.DocType("Sales Invoice")
	rows = (
		frappe.qb.from_(invoice)
		.select(
			invoice.name,
			invoice.customer,
			invoice.customer_name,
			invoice.is_pos,
			invoice.base_write_off_amount,
			invoice.base_rounding_adjustment,
			invoice.posting_date,
		)
		.where(invoice.company == company)
		.where(invoice.docstatus == 1)
		.where(
			invoice.posting_date.between(reported.start, reported.end)
			| invoice.name.isin(reported.names(_SALES_INVOICE) or [""])
		)
		.orderby(invoice.posting_date)
		.orderby(invoice.name)
		.run(as_dict=True)
	)
	rows = _in_time(reported, _SALES_INVOICE, rows)
	names = [row.name for row in rows]
	if not names:
		return []
	taxed = set(
		frappe.get_all(
			"Sales Taxes and Charges",
			filters={"parenttype": "Sales Invoice", "parent": ["in", names]},
			pluck="parent",
		)
	)
	item = frappe.qb.DocType("Sales Invoice Item")
	account = frappe.qb.DocType("Account")
	accounts: dict[str, set[str]] = {}
	for row in (
		frappe.qb.from_(item)
		.inner_join(account)
		.on(account.name == item.income_account)
		.select(item.parent, account.account_number, account.name)
		.where(item.parenttype == "Sales Invoice")
		.where(item.parent.isin(names))
		.run(as_dict=True)
	):
		accounts.setdefault(row.parent, set()).add((row.account_number or row.name).strip())
	return [
		SalesInvoice(
			invoice=f"Sales Invoice:{row.name}",
			party=party_label(row.customer, row.customer_name),
			is_pos=bool(row.is_pos),
			write_off=_cents(row.base_write_off_amount),
			rounding_adjustment=_cents(row.base_rounding_adjustment),
			has_taxes=row.name in taxed,
			accounts=tuple(sorted(accounts.get(row.name, ()))),
		)
		for row in rows
	]


def _references(payments: list) -> list:
	"""The vouchers the payments are allocated to, Sales Invoices and others such as a Sales Order, in the order of the
	payments' rows."""
	if not payments:
		return []
	reference = frappe.qb.DocType("Payment Entry Reference")
	return (
		frappe.qb.from_(reference)
		.select(
			reference.parent,
			reference.reference_doctype,
			reference.reference_name,
			reference.allocated_amount,
		)
		.where(reference.parenttype == _PAYMENT)
		.where(reference.parent.isin([payment.name for payment in payments]))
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
	and not included in the paid amount whose description names this one of the payment's invoices as a word, or the
	word of an advance (receipts.ADVANCE_WORD) where the payment has one invoice."""
	found: dict[str, list[tuple[str, str, Decimal]]] = {}
	for row in _tax_rows(sorted(paying)):
		words = set((row.description or "").split())
		invoices = paying[row.parent].invoices
		named = invoices & words or (set(invoices) if ADVANCE_WORD in words and len(invoices) == 1 else set())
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
		.select(
			invoice.name,
			invoice.posting_date,
			invoice.currency,
			invoice.is_return,
			invoice.is_opening,
		)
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


def _credit_notes_between(company: str, reported: Reported) -> list:
	"""The credit notes in the time (Reported.reads)."""
	query, invoice = _credit_notes_query()
	rows = (
		query.where(invoice.company == company)
		.where(
			invoice.posting_date.between(reported.start, reported.end)
			| invoice.name.isin(reported.names(_SALES_INVOICE) or [""])
		)
		.run(as_dict=True)
	)
	return _in_time(reported, _SALES_INVOICE, rows)


def _notes_of_period(company: str, reported: Reported) -> list[CreditNote]:
	"""The credit notes of the period, each with the amount received on its invoice before it that it gives back: what
	Payment Entries and Journal Entries took off the invoice in the Payment Ledger Entry, without those that set off a
	credit note, as far as the note is more than what was still open of the invoice."""
	notes = _credit_notes_between(company, reported)
	invoices = sorted({note.return_against for note in notes})
	ledger = _PaymentLedger(invoices, _credit_notes_of(invoices))
	return [
		CreditNote(
			credit_note=f"Sales Invoice:{note.name}",
			invoice=note.return_against,
			party=party_label(note.customer, note.customer_name),
			given_back=ledger.given_back(note.return_against, note),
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


def _booked_accounts(invoices: list[str], returns: Collection[str]) -> dict[str, tuple[str, ...]]:
	"""Per Sales Invoice the numbers of the accounts it credits, credit greater than debit, and per credit note
	(``returns``) those it debits, without cancelled entries: its revenue, its charges and its tax, by number."""
	if not invoices:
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
			account.name,
			Sum(gl_entry.credit).as_("credit"),
			Sum(gl_entry.debit).as_("debit"),
		)
		.where(gl_entry.voucher_type == _SALES_INVOICE)
		.where(gl_entry.voucher_no.isin(invoices))
		.where(gl_entry.is_cancelled == 0)
		.groupby(gl_entry.voucher_no, account.name, account.account_number)
		.run(as_dict=True)
	)
	found: dict[str, set[str]] = {}
	for row in rows:
		credited = _cents(row.credit) - _cents(row.debit)
		if (credited < ZERO) if row.voucher_no in returns else (credited > ZERO):
			found.setdefault(row.voucher_no, set()).add((row.account_number or row.name).strip())
	return {invoice: tuple(sorted(accounts)) for invoice, accounts in found.items()}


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
	"""The Payment Ledger Entries that stand against Sales Invoices and their credit notes (``notes_of``, per invoice):
	per invoice its own amount, and what its credit notes, payments and Journal Entries take off it.

	With „Unveränderliches Hauptbuch aktivieren“ ERPNext 16 leaves the entries of a cancelled voucher as they are and
	posts their reversals on the day of the cancellation (create_payment_ledger_entry in erpnext/accounts/utils.py), so
	between the two days a payment entered again would find the invoice paid. What a cancelled voucher took off another
	one is left out, as its entries are without that setting, where ERPNext delinks them."""

	__slots__ = ("_entries", "_notes")

	def __init__(self, invoices: list[str], notes_of: ReadOnlyMapping[str, Iterable]) -> None:
		self._entries: dict[str, list] = {}
		self._notes = {invoice: [note.name for note in notes] for invoice, notes in notes_of.items()}
		if not invoices:
			return
		names = sorted({*invoices, *(note for notes in self._notes.values() for note in notes)})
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
			.where(entry.against_voucher_no.isin(names))
			.where(entry.delinked == 0)
			.where(entry.docstatus == 1)
			.run(as_dict=True)
		)
		taking = [row for row in rows if row.voucher_no != row.against_voucher_no]
		cancelled = {
			(doctype, name)
			for doctype in (*_RECEIVED_BY, _SALES_INVOICE)
			if (vouchers := sorted({row.voucher_no for row in taking if row.voucher_type == doctype}))
			for name in frappe.get_all(
				doctype, filters={"name": ["in", vouchers], "docstatus": 2}, pluck="name"
			)
		}
		for row in rows:
			if row.voucher_no != row.against_voucher_no and (row.voucher_type, row.voucher_no) in cancelled:
				continue
			self._entries.setdefault(row.against_voucher_no, []).append(row)

	def at(self, invoice: str, voucher) -> _Order:
		"""Where ``voucher`` (a row with name, posting_date and creation) stands on the invoice: by its first entry
		against it, so that none of its entries, one per payment term, counts as before it, or by the voucher itself
		where it has none."""
		return min(
			(
				_order(row, row.voucher_no)
				for row in self._entries.get(invoice, ())
				if row.voucher_no == voucher.name
			),
			default=_order(voucher, voucher.name),
		)

	def open_before(self, invoice: str, when: _Order) -> Decimal:
		"""The amount of the invoice open before the voucher at ``when``, its own amount included where the voucher is
		older than the invoice, as a payment received before it that was allocated to it since."""
		return sum(
			(
				_cents(row.amount)
				for row in self._entries.get(invoice, ())
				if row.voucher_no == invoice or _order(row, row.voucher_no) < when
			),
			ZERO,
		)

	def rest_before(self, invoice: str, voucher) -> Decimal:
		"""The amount of the invoice open before ``voucher``, less the open amounts of its credit notes that the voucher
		leaves open: what the customer still owes on it."""
		rest = self.open_before(invoice, self.at(invoice, voucher))
		for note in self._notes.get(invoice, ()):
			rest += self._open_note_before(note, self.at(note, voucher)) + self._taken(note, voucher.name)
		return rest

	def _open_note_before(self, note: str, when: _Order) -> Decimal:
		"""The open amount of its own a credit note has before the voucher at ``when``; none before the note itself."""
		return sum(
			(_cents(row.amount) for row in self._entries.get(note, ()) if _order(row, row.voucher_no) < when),
			ZERO,
		)

	def stands_beside(self, note: str) -> bool:
		"""Whether the credit note has an open amount of its own beside its invoice."""
		return bool(self._taken(note, note))

	def given_back(self, invoice: str, note) -> Decimal:
		"""What the credit note takes off the invoice beyond the amount open before it, at most what was received."""
		when = self.at(invoice, note)
		still_open = self.open_before(invoice, when) + sum(
			(self._open_note_before(other, when) for other in self._notes[invoice] if other != note.name),
			ZERO,
		)
		taken = -(self._taken(note.name, note.name) + self._taken(invoice, note.name))
		return max(ZERO, min(self.received_before(invoice, when), taken - still_open))

	def lowers(self, invoice: str, note: str, when: _Order) -> bool:
		"""Whether the credit note lowers the tax of the invoice for a voucher at ``when``: one without an open amount of
		its own does, one with it once it was set off against the invoice before."""
		if not self.stands_beside(note):
			return True
		return any(
			offset == note and _order(row, row.voucher_no) < when
			for journal, offset in self.offsets(invoice).items()
			for row in self._entries[invoice]
			if row.voucher_no == journal
		)

	def offsets(self, invoice: str) -> dict[str, str]:
		"""The Journal Entries that set off the whole open amount of a credit note of the invoice against it, each with the
		credit note, as the Payment Reconciliation of ERPNext 16 books it (reconcile_dr_cr_note in
		payment_reconciliation.py): what they take off the invoice is no consideration received. One that sets off a part,
		or the credit note of another invoice, is none of them."""
		return {
			row.voucher_no: note
			for note in self._notes.get(invoice, ())
			if (amount := self._taken(note, note))
			for row in self._entries.get(note, ())
			if row.voucher_type == _JOURNAL
			and self._taken(note, row.voucher_no) == -amount
			and self._taken(invoice, row.voucher_no) == amount
		}

	def _taken(self, invoice: str, voucher: str) -> Decimal:
		"""The sum of the entries of a voucher against the invoice; of the invoice against itself, its own amount."""
		return sum(
			(_cents(row.amount) for row in self._entries.get(invoice, ()) if row.voucher_no == voucher), ZERO
		)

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
		"""What Payment Entries and Journal Entries took off the invoice before the voucher at ``when``, without the
		offsets of its credit notes."""
		offsets = self.offsets(invoice)
		return -sum(
			(
				_cents(row.amount)
				for row in self._entries.get(invoice, ())
				if row.voucher_type in _RECEIVED_BY
				and row.voucher_no not in offsets
				and _order(row, row.voucher_no) < when
			),
			ZERO,
		)


def _order(row, name: str) -> _Order:
	return (getdate(row.posting_date), row.creation, name)
