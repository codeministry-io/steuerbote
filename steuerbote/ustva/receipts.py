"""Bei Ist-Versteuerung: the move of the tax with each payment received, checked per payment, invoice and rate.

Under the Ist-Versteuerung (§ 20 UStG) the tax of a supply falls due in the period in which the consideration is
received (§ 13 Absatz 1 Nummer 1 Buchstabe b UStG). An invoice books its tax on the account of the output tax not yet
due (SKR03 1766 and 1761, SKR04 3816 and 3811), and with each payment the books move the tax of the amount received to
the due account (1776 and 1771, 3806 and 3801), as DATEV does it automatically at the payment (DATEV Dok.-Nr. 1080673).
In ERPNext the move stands in the Payment Entry itself: per invoice paid and rate two rows of its table of taxes, with
the charge type Actual and not included in the paid amount, Deduct on the account not yet due and Add on the due one,
each naming the invoice in its description. Steuerbote reads these rows and books nothing.

A row belongs to an invoice only when exactly one of the invoices the Payment Entry references stands in its
description as a word of its own, separated by blanks: RE-1 is not RE-1-1, and a row that names an invoice the payment
does not reference belongs to none.

The move expected per payment, invoice and rate:

- a payment that does not settle the invoice moves the tax share of the amount allocated to it,
  amount * rate / (100 + rate) (rounding.tax_share_of_payment);
- the payment that settles it moves the rest of the tax not yet due of the invoice, its tax on the account not yet due
  after its credit notes less its earlier moves, so that the moves of an invoice add up to its tax on the cent.

They are compared on the cent, without tolerance and without rounding, whatever the tolerance per voucher of the
settings: no source read for this module names a rounding of the share, and any tolerance would assume one. A part
payment whose share has no whole cents and one that pays an invoice of two rates in part have no expected move; they
are not compared here (``Transfer.expected`` is None) and are held as cases of their own. The result is one ordinary
CheckResult per rate, „Umbuchung 19 %“ and „Umbuchung 7 %“, with tolerance 0 and a Deviation per payment whose move
differs, and per payment and invoice the base derived from the move next to the consideration received, the amount
allocated less the moves.

At the end of the period the balance of each account not yet due is compared with the tax not yet due of the Sales
Invoices open on that day, per rate: the tax stays on „Umsatzsteuer nicht fällig“ until the payment (DATEV Dok.-Nr.
1080673), so the balance is the tax of the open invoices after their credit notes less their moves up to that day.
Again without tolerance, until a Steuerberatung names a rounding with its source. A settled invoice with a rest on the
account not yet due, and an open one moved beyond its tax, is a Deviation naming the invoice; a difference no invoice
explains is a Deviation without a voucher. The result is one CheckResult per rate, „Nicht fällige Umsatzsteuer 19 %
gegen offene Posten“ and the same for 7 %.

This module is pure Python and never imports Frappe.
"""

from collections.abc import Iterable
from collections.abc import Mapping as ReadOnlyMapping
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from types import MappingProxyType

from steuerbote.ustva.calculation import CheckResult, Deviation, require_cents
from steuerbote.ustva.mapping import Mapping
from steuerbote.ustva.rounding import (
	CENT,
	ZERO,
	base_from_tax,
	require_decimal,
	tax_share_of_payment,
	to_cents,
)

ACTUAL = "Actual"
ADD = "Add"
DEDUCT = "Deduct"


@dataclass(frozen=True, slots=True)
class TransferLine:
	"""A row of the table of taxes of a Payment Entry (``payment``, keyed as in the ledger, "Payment Entry:<name>")."""

	payment: str
	account: str
	charge_type: str
	included_in_paid_amount: bool
	add_deduct: str
	amount: Decimal
	description: str

	def __post_init__(self) -> None:
		require_cents(self.amount)
		if self.add_deduct not in (ADD, DEDUCT):
			raise ValueError(f"a row of taxes is Add or Deduct, not {self.add_deduct!r}")

	@property
	def moves(self) -> bool:
		"""Whether the row has the form of a move: charge type Actual, not included in the paid amount."""
		return self.charge_type == ACTUAL and not self.included_in_paid_amount


@dataclass(frozen=True, slots=True)
class Receipt:
	"""A payment received on one invoice: the amount allocated to it in company currency, the tax of the invoice per
	account not yet due after its credit notes, the tax moved by earlier payments per such account, and whether this
	payment settles the invoice."""

	payment: str
	posting_date: date
	invoice: str
	allocated: Decimal
	invoice_tax: ReadOnlyMapping[str, Decimal]
	transferred_before: ReadOnlyMapping[str, Decimal]
	settles: bool

	def __post_init__(self) -> None:
		require_cents(self.allocated)
		for name in ("invoice_tax", "transferred_before"):
			object.__setattr__(self, name, _amounts(getattr(self, name)))


@dataclass(frozen=True, slots=True)
class OpenInvoice:
	"""A Sales Invoice with tax on an account not yet due at the end of the period: its tax per such account after its
	credit notes, its moves per such account up to that day, and whether it is settled on that day."""

	invoice: str
	invoice_tax: ReadOnlyMapping[str, Decimal]
	transferred: ReadOnlyMapping[str, Decimal]
	settled: bool

	def __post_init__(self) -> None:
		object.__setattr__(self, "invoice_tax", _amounts(self.invoice_tax))
		object.__setattr__(self, "transferred", _amounts(self.transferred))

	def rest(self, account: str) -> Decimal:
		"""The tax of the invoice still on ``account``."""
		return to_cents(self.invoice_tax[account] - self.transferred.get(account, ZERO))


@dataclass(frozen=True, slots=True)
class Receipts:
	"""What the caller read of the payments received in the period, and at its end the invoices with tax not yet due
	and the balance of each account not yet due (credit less debit)."""

	receipts: tuple[Receipt, ...] = ()
	transfers: tuple[TransferLine, ...] = ()
	open_invoices: tuple[OpenInvoice, ...] = ()
	not_due_balances: ReadOnlyMapping[str, Decimal] = field(default_factory=dict)

	def __post_init__(self) -> None:
		object.__setattr__(self, "receipts", tuple(self.receipts))
		object.__setattr__(self, "transfers", tuple(self.transfers))
		object.__setattr__(self, "open_invoices", tuple(self.open_invoices))
		object.__setattr__(self, "not_due_balances", _amounts(self.not_due_balances))


@dataclass(frozen=True, slots=True)
class TransferPair:
	"""An account of the output tax not yet due, the due accounts its tax moves to, and their rate and Kennzahl."""

	not_due: str
	due: tuple[str, ...]
	rate: Decimal
	kennzahl: str


@dataclass(frozen=True, slots=True)
class Transfer:
	"""The move of one payment, invoice and rate: expected, None where there is none to compare, and booked on the due
	account."""

	rate: Decimal
	account: str
	expected: Decimal | None
	booked: Decimal

	@property
	def difference(self) -> Decimal | None:
		return None if self.expected is None else self.booked - self.expected


@dataclass(frozen=True, slots=True)
class ReceiptCheck:
	"""Per payment and invoice its moves, the base derived from them (move / rate, rounding.base_from_tax) and the
	consideration received (amount allocated less the moves)."""

	payment: str
	invoice: str
	transfers: tuple[Transfer, ...]
	derived_base: Decimal
	received_base: Decimal

	@property
	def difference(self) -> Decimal:
		return self.derived_base - self.received_base


def transfer_pairs(mapping: Mapping) -> tuple[TransferPair, ...]:
	"""The accounts not yet due of a mapping bei Ist: the tax accounts of each Verprobung whose base accounts feed one
	Kennzahl that takes its base from due accounts (mapping.from_tax); none under Soll."""
	pairs = (
		(check, kennzahlen.pop(), account)
		for check in mapping.checks
		if len(kennzahlen := {mapping.rule_for(base).kennzahl for base in check.base_accounts}) == 1
		for account in check.tax_accounts
	)
	return tuple(
		TransferPair(
			account, tuple(rule.account_number for rule in due), mapping.catalogue[kennzahl].rate, kennzahl
		)
		for _check, kennzahl, account in pairs
		if (due := mapping.from_tax(kennzahl))
	)


def check_receipts(
	receipts: Receipts, mapping: Mapping
) -> tuple[tuple[CheckResult, ...], tuple[ReceiptCheck, ...]]:
	"""The checks of the moves per rate and the moves per payment and invoice, see the module."""
	pairs = transfer_pairs(mapping)
	lines = _lines_by_invoice(receipts)
	rows: list[ReceiptCheck] = []
	found: dict[Decimal, list[tuple[TransferPair, Receipt, Transfer, Decimal]]] = {
		pair.rate: [] for pair in pairs
	}
	for receipt in receipts.receipts:
		own = lines.get((receipt.payment, receipt.invoice), [])
		transfers: list[Transfer] = []
		for pair in pairs:
			if pair.not_due not in receipt.invoice_tax:
				continue
			deducted = _sum(
				line for line in own if line.account == pair.not_due and line.add_deduct == DEDUCT
			)
			added = _sum(line for line in own if line.account in pair.due and line.add_deduct == ADD)
			transfer = Transfer(pair.rate, pair.not_due, _expected(receipt, pair), added)
			transfers.append(transfer)
			found[pair.rate].append((pair, receipt, transfer, deducted))
		moved = _sum_amounts(transfer.booked for transfer in transfers)
		derived = _sum_amounts(base_from_tax(transfer.booked, transfer.rate) for transfer in transfers)
		rows.append(
			ReceiptCheck(
				receipt.payment,
				receipt.invoice,
				tuple(transfers),
				derived,
				to_cents(receipt.allocated - moved),
			)
		)
	moves = tuple(_check(rate, entries, pairs) for rate, entries in found.items())
	return moves + tuple(_open_items(rate, receipts, pairs) for rate in found), tuple(rows)


def _open_items(rate: Decimal, receipts: Receipts, pairs: tuple[TransferPair, ...]) -> CheckResult:
	"""The balance of the accounts not yet due of ``rate`` against the tax not yet due of the open invoices."""
	accounts = tuple(pair.not_due for pair in pairs if pair.rate == rate)
	deviations: list[Deviation] = []
	open_tax = all_rests = ZERO
	postings = 0
	for item in receipts.open_invoices:
		for account in accounts:
			if account not in item.invoice_tax:
				continue
			rest = item.rest(account)
			all_rests += rest
			if item.settled or rest < ZERO:
				if rest:
					deviations.append(Deviation(item.invoice, ZERO.quantize(CENT), rest))
				continue
			open_tax += rest
			postings += 1
	balance = _sum_amounts(receipts.not_due_balances.get(account, ZERO) for account in accounts)
	if balance != all_rests:
		deviations.append(Deviation(None, to_cents(open_tax), balance))
	return CheckResult(
		label=f"Nicht fällige Umsatzsteuer {rate} % gegen offene Posten",
		base_accounts=accounts,
		tax_accounts=accounts,
		computed_tax=to_cents(open_tax),
		booked_tax=balance,
		postings=postings,
		tolerance=ZERO,
		deviations=tuple(deviations),
	)


def _amounts(amounts: ReadOnlyMapping[str, Decimal]) -> ReadOnlyMapping[str, Decimal]:
	"""A read-only copy of amounts in cents."""
	copied = dict(amounts)
	for amount in copied.values():
		require_cents(amount)
	return MappingProxyType(copied)


def _lines_by_invoice(receipts: Receipts) -> dict[tuple[str, str], list[TransferLine]]:
	"""The rows of the form of a move by payment and the one invoice of the payment their description names."""
	referenced: dict[str, set[str]] = {}
	for receipt in receipts.receipts:
		referenced.setdefault(receipt.payment, set()).add(receipt.invoice)
	found: dict[tuple[str, str], list[TransferLine]] = {}
	for line in receipts.transfers:
		named = referenced.get(line.payment, set()) & set(line.description.split())
		if line.moves and len(named) == 1:
			found.setdefault((line.payment, named.pop()), []).append(line)
	return found


def _expected(receipt: Receipt, pair: TransferPair) -> Decimal | None:
	"""The move of a payment for the rate of ``pair``, see the module."""
	if receipt.settles:
		return to_cents(
			receipt.invoice_tax[pair.not_due] - receipt.transferred_before.get(pair.not_due, ZERO)
		)
	if len(receipt.invoice_tax) != 1:
		return None
	return tax_share_of_payment(receipt.allocated, pair.rate)


def _check(
	rate: Decimal,
	entries: list[tuple[TransferPair, Receipt, Transfer, Decimal]],
	pairs: tuple[TransferPair, ...],
) -> CheckResult:
	deviations: list[Deviation] = []
	for _pair, receipt, transfer, deducted in entries:
		if transfer.expected is None:
			continue
		if transfer.booked != transfer.expected:
			deviations.append(Deviation(receipt.payment, transfer.expected, to_cents(transfer.booked)))
		elif deducted != transfer.expected:
			deviations.append(Deviation(receipt.payment, transfer.expected, to_cents(deducted)))
	of_rate = [pair for pair in pairs if pair.rate == rate]
	return CheckResult(
		label=f"Umbuchung {rate} %",
		base_accounts=tuple(pair.not_due for pair in of_rate),
		tax_accounts=tuple(dict.fromkeys(account for pair in of_rate for account in pair.due)),
		computed_tax=_sum_amounts(e[2].expected for e in entries if e[2].expected is not None),
		booked_tax=_sum_amounts(e[2].booked for e in entries),
		postings=len(entries),
		tolerance=ZERO,
		deviations=tuple(deviations),
	)


def _sum(lines: Iterable[TransferLine]) -> Decimal:
	return _sum_amounts(line.amount for line in lines)


def _sum_amounts(amounts: Iterable[Decimal]) -> Decimal:
	return to_cents(sum((require_decimal(amount) for amount in amounts), ZERO))
