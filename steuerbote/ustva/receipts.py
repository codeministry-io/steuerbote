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
  amount * rate / (100 + rate), rounded to cents half up;
- the payment that settles it moves the rest of the tax not yet due of the invoice, its tax on the account not yet due
  after its credit notes less its earlier moves, so that the moves of an invoice add up to its tax on the cent.

They are compared on the cent, without tolerance, whatever the tolerance per voucher of the settings. The share is
rounded to cents half up: no primary source names a rounding of the share (keine Primärquelle; Annahme des Betreibers,
vorläufig; ERP-Germany computes it, erp_germany.vat_share), and the rest on the settling payment keeps the moves of an invoice at
its tax. The share takes the whole amount allocated as Entgelt and tax at the one rate, so it holds only for an
invoice whose every part carries that rate: every account the invoice credits in the ledger
(``Receipt.invoice_accounts``) is its account not yet due or a base account of the Verprobung of that account. A part
payment that pays an invoice of two rates in part and one that pays in part an invoice with a part beside its rate
that has no tax not yet due, such as a tax-free item, have no expected move; they are not compared here
(``Transfer.expected`` is None) and are held as cases of their own. The result is one ordinary CheckResult per
rate, „Umbuchung 19 %“ and „Umbuchung 7 %“, with tolerance 0 and a Deviation per payment whose move differs, and per
payment and invoice the base derived from the move next to the consideration received, the amount allocated less the
moves.

At the end of the period the balance of each account not yet due is compared with the tax not yet due of the Sales
Invoices open on that day, per rate: the tax stays on „Umsatzsteuer nicht fällig“ until the payment (DATEV Dok.-Nr.
1080673), so the balance is the tax of the open invoices after their credit notes less their moves up to that day.
Again without tolerance: the rests are what the invoices and the moves booked, rounded shares included. A settled
invoice with a rest on the account not yet due, and an open one moved beyond its tax, is a Deviation naming the
invoice; a difference no invoice explains is a Deviation without a voucher. The result is one CheckResult per rate,
„Nicht fällige Umsatzsteuer 19 % gegen offene Posten“ and the same for 7 %.

Some cases need a treatment that no source read for this module settles. Until a Steuerberatung names it with its
source, each of them is named with its number, its voucher and its facts (find_cases), and holds the return, so that
none is computed silently. The list is closed:

1. a payment before the invoice: a Payment Entry of a customer that names no invoice or leaves an amount allocated to
   no invoice, also one allocated to a Sales Order, which ERPNext counts as allocated, and a Journal Entry that credits
   a customer with money received or as an advance without naming an invoice; the tax of an amount received before the
   supply falls due in the period it is received (§ 13 Absatz 1 Nummer 1 Buchstabe a Satz 4 UStG);
2. a payment or an invoice in a currency other than the company's;
3. a turnover at a rate other than 19 and 7 %, Kz 35 and 36 (USt 1 A 2026 line 16);
4. a posting on an account of output tax that no move pairs with a due account: SKR03 1760, 1762 and 1764, SKR04 3810,
   3812 and 3814 (given by the caller with their case, ``Receipts.case_accounts``);
5. a turnover in Kz 87, 76, 77, 43, 48, 60 or 45 (USt 1 A 2026 lines 15, 17, 18, 22, 23, 34 and 36), which no account
   of output tax not yet due carries;
6. a payment of an invoice of a year under Soll;
7. a payment of an invoice dated before „Bücher in ERPNext ab“ or of an opening invoice;
8. a posting on the clearing account of the change to the Ist-Versteuerung, SKR03 1390, SKR04 1490;
9. a cash discount or another reduction of the revenue: a deduction in the Payment Entry or a posting on such an
   account;
10. a bad debt: a posting on an account of bad debts;
11. an overpayment: an amount allocated above the rest of the invoice, which is less the open amounts of its credit
    notes that the payment leaves open;
12. a credit note on an invoice already paid, or a refund to a customer.

Trial bookings of the move in ERPNext 16 showed more cases outside the first scope, numbered on:

13. a part payment of an invoice with more than one rate, or with a part beside its rate that has no tax not yet due
    (tax-free, not taxable or of another Kennzahl such as Kz 41 or 21, on any account the invoice credits beside its
    account not yet due and the base accounts of its Verprobung): the amount received does not say its rate;
14. retired: a part payment whose tax share has no whole cents, now moved with its share rounded; the number stays
    free, so that the numbers after it keep their meaning;
15. the cancellation of a Payment Entry on a day outside the period of the payment, or after that period is filed,
    whether it is filed or not; a cancellation in the period of the payment before it is filed leaves nothing, as every
    cancelled voucher;
16. a payment to a customer that names no credit note, such as a returned direct debit;
17. a payment in the invoice itself (is_pos);
18. a write-off in the invoice (write_off_amount);
19. an allocation undone (Unreconcile Payment), also while the Payment Entry and its move stand and only the reference
    is gone;
20. a payment booked as a Journal Entry on a Sales Invoice; one that only sets the whole of a credit note off against
    its own invoice, as the Payment Reconciliation of ERPNext books it, receives nothing and is none (``Receipt.offsets``),
    while the offset of a part or of the credit note of another invoice stays one;
21. a row of a move that names not exactly one of the invoices the payment references as a word of its own;
22. a row of the table of taxes outside the form of a move (another charge type, included in the paid amount, an
    account outside the pairs, Deduct on a due account or Add on one not yet due), and a Deduct and Add of one invoice
    and rate that differ;
23. a Sales Invoice with a rounding adjustment;
24. a Sales Invoice without tax rows on a revenue account of Kz 81 or 86 whose tax stands on an account not yet due
    until the payment; one whose revenue goes to Kz 41, 44, 49, 42 or 21 only is none, their time does not follow the
    payment (§ 18b Satz 1 to 3 UStG).

The defaults bei Ist add one more (defaults.IST_CASE_ACCOUNTS):

25. a posting on an account of the unentgeltliche Wertabgaben or the benefits in kind (§ 3 Absatz 1b and 9a UStG): their
    tax falls due with the supply (§ 13 Absatz 1 Nummer 2 UStG), and no source read for these defaults says how it is
    booked bei Ist, on the account not yet due or on the due one.

The tax falls due with the consideration received (§ 13 Absatz 1 Nummer 1 Buchstabe b UStG); what is received in
these cases, and in which period, is the open question.

This module is pure Python and never imports Frappe.
"""

from collections.abc import Iterable
from collections.abc import Mapping as ReadOnlyMapping
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from enum import IntEnum
from types import MappingProxyType

from steuerbote.ustva.calculation import CheckResult, Deviation, TaxOfPayment, require_cents
from steuerbote.ustva.mapping import Mapping, Taxation
from steuerbote.ustva.period import Period
from steuerbote.ustva.rounding import (
	CENT,
	ZERO,
	base_from_tax,
	require_decimal,
	to_cents,
)

ACTUAL = "Actual"
ADD = "Add"
DEDUCT = "Deduct"


class Case(IntEnum):
	"""A case bei Ist that holds the return until its treatment is settled with a source, by its number (see the
	module)."""

	ADVANCE = 1
	FOREIGN_CURRENCY = 2
	OTHER_RATE = 3
	ACCOUNT_WITHOUT_PAIR = 4
	TURNOVER_WITHOUT_DUE_TAX = 5
	INVOICE_UNDER_SOLL = 6
	INVOICE_BEFORE_START = 7
	CLEARING_ACCOUNT = 8
	DISCOUNT = 9
	BAD_DEBT = 10
	OVERPAYMENT = 11
	CREDIT_AFTER_PAYMENT = 12
	PART_PAYMENT_OF_RATES = 13
	CANCELLATION = 15
	PAYMENT_TO_CUSTOMER = 16
	PAYMENT_IN_INVOICE = 17
	WRITE_OFF = 18
	UNRECONCILED = 19
	JOURNAL_PAYMENT = 20
	MOVE_WITHOUT_INVOICE = 21
	ROW_OUTSIDE_FORM = 22
	ROUNDING_ADJUSTMENT = 23
	INVOICE_WITHOUT_TAXES = 24
	WITHDRAWAL = 25


# The Kennzahlen whose accounts make a case of every posting: other rates (Kz 35, 36) and the turnover without output
# tax not yet due (USt 1 A 2026 lines 15 to 18, 22, 23, 34 and 36).
CASE_KENNZAHLEN: ReadOnlyMapping[str, Case] = MappingProxyType(
	{
		"35": Case.OTHER_RATE,
		"36": Case.OTHER_RATE,
		**dict.fromkeys(("87", "76", "77", "43", "48", "60", "45"), Case.TURNOVER_WITHOUT_DUE_TAX),
	}
)
# The Kennzahlen of the turnover at 19 and 7 % whose tax stands on an account not yet due until the payment.
NOT_DUE_KENNZAHLEN = ("81", "86")
JOURNAL_ENTRY = "Journal Entry:"
SALES_INVOICE = "Sales Invoice:"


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
	payment settles the invoice. A payment that names no invoice has an empty ``invoice``.

	The facts of the cases (see the module): the customer, the currency of the payment or the invoice when it is not
	the company's, the amount of the payment allocated to no invoice with the vouchers other than invoices it is
	allocated to (``other_references``, such as "Sales Order:<name>"), the deductions of the payment, the rest of the invoice
	before this payment where known, the taxation of the year of the invoice, whether the invoice is dated before the
	start of the books or is an opening invoice, whether the payment goes to the customer and whether the invoice it
	names is a credit note; the day the payment was cancelled with the period of its posting date and the day that
	period was filed, the invoices whose allocation to the payment was undone, and the numbers of the accounts the
	invoice credits in the ledger, or a credit note debits (``invoice_accounts``), its revenue and its tax among
	them; and the credit note a Journal Entry only sets off against its invoice (``offsets``). The amounts of a credit
	note are negative."""

	payment: str
	posting_date: date
	invoice: str
	allocated: Decimal
	invoice_tax: ReadOnlyMapping[str, Decimal]
	transferred_before: ReadOnlyMapping[str, Decimal]
	settles: bool
	party: str = ""
	currency: str = ""
	unallocated: Decimal = ZERO
	deductions: Decimal = ZERO
	outstanding: Decimal | None = None
	invoice_taxation: Taxation = Taxation.IST
	invoice_before_start: bool = False
	to_customer: bool = False
	invoice_is_return: bool = False
	cancelled_on: date | None = None
	period: Period | None = None
	period_filed_on: date | None = None
	unreconciled: tuple[str, ...] = ()
	other_references: tuple[str, ...] = ()
	invoice_accounts: tuple[str, ...] = ()
	offsets: str = ""

	def __post_init__(self) -> None:
		if self.cancelled_on is not None and self.period is None:
			raise ValueError("a cancelled payment needs the period of the payment")
		object.__setattr__(self, "unreconciled", tuple(self.unreconciled))
		object.__setattr__(self, "other_references", tuple(self.other_references))
		object.__setattr__(self, "invoice_accounts", tuple(self.invoice_accounts))
		require_cents(self.allocated)
		require_cents(self.unallocated)
		require_cents(self.deductions)
		if self.outstanding is not None:
			require_cents(self.outstanding)
		for name in ("invoice_tax", "transferred_before"):
			object.__setattr__(self, name, _amounts(getattr(self, name)))

	@property
	def received(self) -> bool:
		"""Whether the payment is received on an invoice by a Payment Entry that stands, rather than naming none, going
		to the customer, being cancelled or being a Journal Entry."""
		return (
			bool(self.invoice)
			and not self.to_customer
			and self.cancelled_on is None
			and not self.payment.startswith(JOURNAL_ENTRY)
		)

	@property
	def cancelled_outside(self) -> bool:
		"""Whether the payment was cancelled outside its period, or after that period was filed."""
		if self.cancelled_on is None or self.period is None:
			return False
		filed = self.period_filed_on is not None and self.cancelled_on >= self.period_filed_on
		return filed or not self.period.contains(self.cancelled_on)

	@property
	def cancelled_inside(self) -> bool:
		"""Whether the payment was cancelled in its period before that period was filed: then it leaves nothing, as
		every cancelled voucher, neither a move nor a case (case 15 of the module)."""
		return self.cancelled_on is not None and not self.cancelled_outside


@dataclass(frozen=True, slots=True)
class CreditNote:
	"""A credit note of the period on an invoice, and the amount received on that invoice before it."""

	credit_note: str
	invoice: str
	party: str
	received_before: Decimal

	def __post_init__(self) -> None:
		require_cents(self.received_before)


@dataclass(frozen=True, slots=True)
class SalesInvoice:
	"""A Sales Invoice of the period with the facts of the cases: a payment in the invoice (is_pos), its write-off and
	rounding adjustment in company currency, whether it has tax rows, and the revenue accounts of its items."""

	invoice: str
	party: str = ""
	is_pos: bool = False
	write_off: Decimal = ZERO
	rounding_adjustment: Decimal = ZERO
	has_taxes: bool = True
	accounts: tuple[str, ...] = ()

	def __post_init__(self) -> None:
		require_cents(self.write_off)
		require_cents(self.rounding_adjustment)
		object.__setattr__(self, "accounts", tuple(self.accounts))


@dataclass(frozen=True, slots=True)
class IstCase:
	"""A case bei Ist (see the module): its voucher as the ledger keys it, None for lines without one, the party, and
	the facts that show it, such as accounts, a currency or an invoice, with the amount where one tells it."""

	case: Case
	voucher: str | None
	party: str = ""
	facts: tuple[str, ...] = ()
	amount: Decimal | None = None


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
	credit_notes: tuple[CreditNote, ...] = ()
	case_accounts: ReadOnlyMapping[str, Case] = field(default_factory=dict)
	invoices: tuple[SalesInvoice, ...] = ()

	def __post_init__(self) -> None:
		object.__setattr__(self, "receipts", tuple(self.receipts))
		object.__setattr__(self, "transfers", tuple(self.transfers))
		object.__setattr__(self, "open_invoices", tuple(self.open_invoices))
		object.__setattr__(self, "not_due_balances", _amounts(self.not_due_balances))
		object.__setattr__(self, "credit_notes", tuple(self.credit_notes))
		object.__setattr__(self, "case_accounts", MappingProxyType(dict(self.case_accounts)))
		object.__setattr__(self, "invoices", tuple(self.invoices))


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
	receipts: Receipts, mapping: Mapping, tax_of_payment: TaxOfPayment
) -> tuple[tuple[CheckResult, ...], tuple[ReceiptCheck, ...]]:
	"""The checks of the moves per rate and the moves per payment and invoice, see the module; ``tax_of_payment``
	computes the move expected of a payment."""
	pairs = transfer_pairs(mapping)
	bases = _bases(mapping, pairs)
	lines = _lines_by_invoice(receipts)
	rows: list[ReceiptCheck] = []
	found: dict[Decimal, list[tuple[TransferPair, Receipt, Transfer, Decimal]]] = {
		pair.rate: [] for pair in pairs
	}
	for receipt in receipts.receipts:
		if not receipt.received:
			continue
		own = lines.get((receipt.payment, receipt.invoice), [])
		transfers: list[Transfer] = []
		for pair in pairs:
			if pair.not_due not in receipt.invoice_tax:
				continue
			deducted = _sum(
				line for line in own if line.account == pair.not_due and line.add_deduct == DEDUCT
			)
			added = _sum(line for line in own if line.account in pair.due and line.add_deduct == ADD)
			transfer = Transfer(
				pair.rate, pair.not_due, _expected(receipt, pair, bases, tax_of_payment), added
			)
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


def find_cases(
	receipts: Receipts, mapping: Mapping, postings: ReadOnlyMapping[str, Iterable[str | None]]
) -> tuple[IstCase, ...]:
	"""The cases of the period in the order of their numbers, each voucher once per case, see the module.

	``postings`` names per account the vouchers that post on it in the period, None for lines without a voucher.
	"""
	found = _Cases()
	pairs = transfer_pairs(mapping)
	bases = _bases(mapping, pairs)
	for receipt in receipts.receipts:
		_receipt_cases(receipt, found, bases)
	_transfer_cases(receipts, pairs, found)
	for invoice in receipts.invoices:
		_invoice_cases(invoice, mapping, pairs, found)
	for note in receipts.credit_notes:
		if note.received_before:
			found.name(Case.CREDIT_AFTER_PAYMENT, note.credit_note, note.party, (note.invoice,))
	for account, vouchers in postings.items():
		case = receipts.case_accounts.get(account) or _kennzahl_case(mapping, account)
		if case is not None:
			for voucher in vouchers:
				found.name(case, voucher, facts=(account,))
	return found.in_order()


class _Cases:
	"""The cases found so far, each voucher once per case with the facts of all its findings."""

	__slots__ = ("_found",)

	def __init__(self) -> None:
		self._found: dict[tuple[Case, str | None], IstCase] = {}

	def name(
		self,
		case: Case,
		voucher: str | None,
		party: str = "",
		facts: tuple[str, ...] = (),
		amount: Decimal | None = None,
		adds: bool = False,
	) -> None:
		"""Name a case; ``adds`` sums the amounts of one voucher, as of the invoices of one payment, where they are
		not the same amount of the voucher found again."""
		known = self._found.get((case, voucher))
		if known is not None:
			facts = tuple(sorted({*known.facts, *facts}))
			if adds and known.amount is not None and amount is not None:
				amount = to_cents(known.amount + amount)
		self._found[(case, voucher)] = IstCase(case, voucher, party, facts, amount)

	def in_order(self) -> tuple[IstCase, ...]:
		return tuple(sorted(self._found.values(), key=lambda found: found.case))


def _receipt_cases(
	receipt: Receipt,
	found: _Cases,
	bases: ReadOnlyMapping[str, frozenset[str]],
) -> None:
	if receipt.cancelled_inside:
		return
	payment, party = receipt.payment, receipt.party
	named = (receipt.invoice,) if receipt.invoice else ()
	if receipt.to_customer and not receipt.invoice_is_return:
		found.name(Case.PAYMENT_TO_CUSTOMER, payment, party, named, None if named else receipt.unallocated)
	elif receipt.unallocated or not receipt.invoice:
		found.name(Case.ADVANCE, payment, party, receipt.other_references, receipt.unallocated)
	if receipt.unreconciled:
		found.name(Case.UNRECONCILED, payment, party, receipt.unreconciled)
	if receipt.cancelled_outside:
		found.name(Case.CANCELLATION, payment, party, (*named, str(receipt.cancelled_on)))
	if receipt.currency:
		found.name(Case.FOREIGN_CURRENCY, payment, party, (receipt.currency,))
	if receipt.deductions:
		found.name(Case.DISCOUNT, payment, party, amount=receipt.deductions)
	if not receipt.invoice:
		return
	invoice = (receipt.invoice,)
	if receipt.payment.startswith(JOURNAL_ENTRY) and not receipt.offsets:
		found.name(Case.JOURNAL_PAYMENT, payment, party, invoice)
	if receipt.received and not receipt.settles:
		_part_payment_cases(receipt, found, bases)
	if receipt.to_customer and receipt.invoice_is_return:
		found.name(Case.CREDIT_AFTER_PAYMENT, payment, party, invoice)
	if receipt.invoice_taxation is Taxation.SOLL:
		found.name(Case.INVOICE_UNDER_SOLL, payment, party, invoice)
	if receipt.invoice_before_start:
		found.name(Case.INVOICE_BEFORE_START, payment, party, invoice)
	if receipt.outstanding is not None and _beyond(receipt.allocated, receipt.outstanding):
		above = to_cents(receipt.allocated - receipt.outstanding)
		found.name(Case.OVERPAYMENT, payment, party, invoice, above, adds=True)


def _beyond(allocated: Decimal, rest: Decimal) -> bool:
	"""Whether an amount allocated is more than the rest: below it for the negative amounts of a credit note."""
	return allocated < rest if allocated < ZERO and rest < ZERO else allocated > rest


def _part_payment_cases(
	receipt: Receipt,
	found: _Cases,
	bases: ReadOnlyMapping[str, frozenset[str]],
) -> None:
	"""A part payment of an invoice of two rates or with a part beside its rate that has no tax not yet due."""
	if len(receipt.invoice_tax) > 1 or _other_part(receipt, bases):
		found.name(Case.PART_PAYMENT_OF_RATES, receipt.payment, receipt.party, (receipt.invoice,))


def _transfer_cases(receipts: Receipts, pairs: tuple[TransferPair, ...], found: _Cases) -> None:
	"""The rows of moves that belong to no invoice of their payment or are outside the form of a move, and the moves
	of one invoice and rate whose Deduct and Add differ."""
	referenced: dict[str, set[str]] = {}
	undone: dict[str, set[str]] = {}
	parties: dict[str, str] = {}
	for receipt in receipts.receipts:
		if receipt.invoice:
			referenced.setdefault(receipt.payment, set()).add(receipt.invoice)
		undone.setdefault(receipt.payment, set()).update(receipt.unreconciled)
		parties.setdefault(receipt.payment, receipt.party)
	not_due = {pair.not_due: pair for pair in pairs}
	due = {account: pair for pair in pairs for account in pair.due}
	sums: dict[tuple[str, str, str], list[Decimal]] = {}
	for line in receipts.transfers:
		party = parties.get(line.payment, "")
		words = set(line.description.split())
		named = referenced.get(line.payment, set()) & words
		if len(named) != 1:
			if not words & undone.get(line.payment, set()):
				found.name(Case.MOVE_WITHOUT_INVOICE, line.payment, party, (line.description,))
			continue
		pair = not_due.get(line.account) if line.add_deduct == DEDUCT else due.get(line.account)
		if not line.moves or pair is None:
			found.name(Case.ROW_OUTSIDE_FORM, line.payment, party, (line.account,))
			continue
		moved = sums.setdefault((line.payment, named.pop(), pair.not_due), [ZERO, ZERO])
		moved[line.add_deduct == ADD] += line.amount
	for (payment, _invoice, account), (deducted, added) in sums.items():
		if deducted != added:
			facts = (account, *not_due[account].due)
			found.name(Case.ROW_OUTSIDE_FORM, payment, parties.get(payment, ""), facts)


def _invoice_cases(
	invoice: SalesInvoice, mapping: Mapping, pairs: tuple[TransferPair, ...], found: _Cases
) -> None:
	name, party = invoice.invoice, invoice.party
	if invoice.is_pos:
		found.name(Case.PAYMENT_IN_INVOICE, name, party)
	if invoice.write_off:
		found.name(Case.WRITE_OFF, name, party, amount=invoice.write_off)
	if invoice.rounding_adjustment:
		found.name(Case.ROUNDING_ADJUSTMENT, name, party, amount=invoice.rounding_adjustment)
	if not invoice.has_taxes:
		not_due = {pair.not_due for pair in pairs}
		bases = {
			base
			for check in mapping.checks
			if not_due & set(check.tax_accounts)
			for base in check.base_accounts
		}
		untaxed = tuple(
			account
			for account in invoice.accounts
			if account in bases
			and (rule := mapping.rule_for(account))
			and rule.kennzahl in NOT_DUE_KENNZAHLEN
		)
		if untaxed:
			found.name(Case.INVOICE_WITHOUT_TAXES, name, party, untaxed)


def _kennzahl_case(mapping: Mapping, account: str) -> Case | None:
	rule = mapping.rule_for(account)
	if rule is None:
		return None
	return CASE_KENNZAHLEN.get(rule.kennzahl) or CASE_KENNZAHLEN.get(rule.also_kennzahl or "")


def _open_items(rate: Decimal, receipts: Receipts, pairs: tuple[TransferPair, ...]) -> CheckResult:
	"""The balance of the accounts not yet due of ``rate`` against the tax not yet due of the open invoices; a deviation
	names a Sales Invoice by its voucher key."""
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
					deviations.append(Deviation(f"{SALES_INVOICE}{item.invoice}", ZERO.quantize(CENT), rest))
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


def _expected(
	receipt: Receipt,
	pair: TransferPair,
	bases: ReadOnlyMapping[str, frozenset[str]],
	tax_of_payment: TaxOfPayment,
) -> Decimal | None:
	"""The move of a payment for the rate of ``pair``, see the module. A share beyond what the earlier moves left of the
	tax of the invoice, which the function refuses, is expected as what they left: whatever else the payment moves is a
	deviation. The function knows no negative share, so an amount paid back takes its share from the tax moved before,
	and a payment of a credit note is computed on the amounts without their sign."""
	if not receipt.settles and (len(receipt.invoice_tax) != 1 or _other_part(receipt, bases)):
		return None
	tax = receipt.invoice_tax[pair.not_due]
	transferred = receipt.transferred_before.get(pair.not_due, ZERO)
	if not receipt.settles and receipt.allocated < ZERO:
		tax, transferred = (-tax, -transferred) if tax < ZERO else (transferred, ZERO)
		try:
			share = tax_of_payment(
				-receipt.allocated, pair.rate, tax=tax, transferred=transferred, settles=False
			)
		except ValueError:
			share = tax - transferred
		return to_cents(-share)
	try:
		return tax_of_payment(
			receipt.allocated, pair.rate, tax=tax, transferred=transferred, settles=receipt.settles
		)
	except ValueError:
		return to_cents(tax - transferred)


def _bases(mapping: Mapping, pairs: Iterable[TransferPair]) -> ReadOnlyMapping[str, frozenset[str]]:
	"""Per account not yet due the base accounts of the Verprobungen that check it."""
	return MappingProxyType(
		{
			pair.not_due: frozenset(
				account
				for check in mapping.checks
				if pair.not_due in check.tax_accounts
				for account in check.base_accounts
			)
			for pair in pairs
		}
	)


def _other_part(receipt: Receipt, bases: ReadOnlyMapping[str, frozenset[str]]) -> tuple[str, ...]:
	"""The accounts an invoice with tax on one account not yet due of a pair credits beside that account and the base
	accounts of its Verprobung: a part of the invoice whose rate the amount received does not tell (case 13)."""
	if len(receipt.invoice_tax) != 1:
		return ()
	(not_due,) = receipt.invoice_tax
	if not_due not in bases:
		return ()
	return tuple(account for account in receipt.invoice_accounts if account not in {not_due, *bases[not_due]})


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
