"""Pure Python between the VAT Return document and the core in steuerbote.ustva.

Nothing here imports Frappe. The module turns the core's result into the rows of the return's tables,
computes the sums of the form over the amounts as filed and hands the return as filed to the ELSTER XML in
steuerbote.elster, so that the controller only moves data and every rule is tested without a bench. Amounts
are computed by the core alone, and so are the Vorperiodenvergleich and the hints of
steuerbote.ustva.plausibility, whose results become the rows of the tables "comparison" and "hints", and the
reconciliation with the registers of steuerbote.ustva.registers, whose rows carry the explanations the user writes.
"""

import re
from collections.abc import Collection, Iterable, Sequence
from collections.abc import Mapping as ReadOnlyMapping
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from types import MappingProxyType
from typing import Any, Protocol

from steuerbote.elster import ustva_xml
from steuerbote.ustva import (
	Kennzahl,
	LedgerLine,
	Mapping,
	Period,
	StatutoryTax,
	UstvaResult,
	calculate,
	catalogue_for,
	plausibility,
	registers,
)
from steuerbote.ustva.kennzahlen import BALANCE_KENNZAHL, SONDERVORAUSZAHLUNG_KENNZAHL
from steuerbote.ustva.receipts import ReceiptCheck
from steuerbote.ustva.rounding import ZERO, base_from_tax, to_cents
from steuerbote.ustva.years import YEARS
from steuerbote.vatid.result import Outcome


class Row(Protocol):
	"""A row of the Kennzahlen table: a dict, or a child document of Frappe, which reads the same way."""

	def get(self, key: str, default: Any = None) -> Any: ...


def sondervorauszahlung_values(period: Period, has_dauerfrist: bool, amount: Decimal) -> dict[str, Decimal]:
	"""Kz 39 for the extra values of the core: the Sondervorauszahlung, in the last period of the year.

	§ 48 Absatz 4 Satz 1 UStDV: „Die festgesetzte Sondervorauszahlung ist bei der Festsetzung der
	Vorauszahlung für den letzten Voranmeldungszeitraum des Besteuerungszeitraums zu berücksichtigen, für den
	die Fristverlängerung gilt.“ The form says the same of Kz 39: „in der Regel nur in der letzten
	Voranmeldung des Besteuerungszeitraums auszufüllen“.
	"""
	if has_dauerfrist and amount and period.next().year != period.year:
		return {SONDERVORAUSZAHLUNG_KENNZAHL: amount}
	return {}


def provisional_forms(year: int) -> dict[str, Any] | None:
	"""The documentation of ERiC and the year of the form that a provisional year takes, which its documents and prints
	name, None for a final year and for a year without data (steuerbote/ustva/years.py)."""
	data = YEARS.get(year)
	if data is None or not data.provisional:
		return None
	return {"documentation": data.documentation, "form_year": data.form_year}


@dataclass(frozen=True, slots=True)
class Override:
	"""An amount the user files instead of the computed one, with the reason why, and the exact ledger amount of the
	Kennzahl it was made against; None for an override Berechnen meets for the first time. ``basis_unknown`` marks an
	override from before Steuerbote kept the basis, whose basis is the ledger amount of the day of the update and not
	the one it was made against; it holds the return until it is confirmed (stale_override_hints)."""

	amount: Decimal
	reason: str
	basis: Decimal | None = None
	basis_unknown: bool = False


class RowProblem(Enum):
	UNKNOWN = "unknown"
	DUPLICATE = "duplicate"
	NO_AMOUNT = "no_amount"
	COMPUTED = "computed"
	MISSING_REASON = "missing_reason"
	REMOVED = "removed"


class RowError(ValueError):
	"""A row of the Kennzahlen table that cannot be filed as it is."""

	def __init__(self, problem: RowProblem, kennzahl: str) -> None:
		super().__init__(f"Kennzahl {kennzahl!r}: {problem.value}")
		self.problem = problem
		self.kennzahl = kennzahl


@dataclass(frozen=True, slots=True)
class _Entry:
	kennzahl: Kennzahl
	reported: Decimal
	override: Override | None
	tax: Decimal = ZERO


def to_amount(value: object) -> Decimal:
	"""The value of a currency field in cents; Frappe hands out floats, strings or nothing."""
	return to_cents(Decimal(str(value or ZERO)))


def _entries(rows: Iterable[Row], catalogue: ReadOnlyMapping[str, Kennzahl]) -> list[_Entry]:
	"""Read the rows, refusing what cannot be filed.

	An override takes effect once it has a reason, so an amount of zero can be filed too. An override
	without a reason is refused rather than ignored, since its author expects it to count.
	"""
	entries: list[_Entry] = []
	seen: set[str] = set()
	for row in rows:
		number = str(row.get("kennzahl") or "").strip()
		kennzahl = catalogue.get(number)
		if kennzahl is None:
			raise RowError(RowProblem.UNKNOWN, number)
		if number in seen:
			raise RowError(RowProblem.DUPLICATE, number)
		seen.add(number)
		reason = str(row.get("override_reason") or "").strip()
		amount = to_amount(row.get("override"))
		if number == BALANCE_KENNZAHL and (reason or amount):
			raise RowError(RowProblem.COMPUTED, number)
		if not kennzahl.holds_amount:
			raise RowError(RowProblem.NO_AMOUNT, number)
		if amount and not reason:
			raise RowError(RowProblem.MISSING_REASON, number)
		basis = row.get("override_basis")
		unknown = bool(int(row.get("override_basis_unknown") or 0))
		override = (
			Override(amount, reason, None if basis is None else to_amount(basis), unknown) if reason else None
		)
		entries.append(_Entry(kennzahl, to_amount(row.get("reported")), override, to_amount(row.get("tax"))))
	return entries


def statutory_tax_of(value: object) -> StatutoryTax:
	"""The setting a return was calculated with (StatutoryTax of steuerbote/ustva/calculation.py); a return calculated
	before the setting existed holds the tax of the form."""
	return StatutoryTax(value) if value else StatutoryTax.FROM_BASE


def filed_taxes(
	rows: Iterable[Row], catalogue: ReadOnlyMapping[str, Kennzahl], statutory_tax: StatutoryTax
) -> dict[str, Decimal]:
	"""The tax as booked that a return files with Kz 83, by base at a statutory rate: the tax Berechnen stored in each
	row of such a base without an override. An overridden base takes the tax of the form, since no booking stands
	behind the amount filed instead; a return with the tax of the form files none."""
	if statutory_tax is not StatutoryTax.AS_BOOKED:
		return {}
	return {
		entry.kennzahl.number: entry.tax
		for entry in _entries(rows, catalogue)
		if entry.kennzahl.derives_tax and entry.override is None
	}


def overrides_of(rows: Iterable[Row], catalogue: ReadOnlyMapping[str, Kennzahl]) -> dict[str, Override]:
	"""The overrides in the rows, by Kennzahl, to carry them over a new calculation."""
	return {entry.kennzahl.number: entry.override for entry in _entries(rows, catalogue) if entry.override}


def kennzahl_rows(
	result: UstvaResult,
	catalogue: ReadOnlyMapping[str, Kennzahl],
	overrides: ReadOnlyMapping[str, Override],
) -> list[dict[str, Any]]:
	"""A row per Kennzahl of the result and per override, in the order of the form."""
	position = {number: index for index, number in enumerate(catalogue)}
	rows = []
	for number in sorted(set(result.values) | set(overrides), key=position.__getitem__):
		kennzahl = catalogue[number]
		value = result.values.get(number)
		override = overrides.get(number)
		amount = value.amount if value else ZERO
		rows.append(
			{
				**_description(kennzahl),
				"amount": amount,
				"reported": value.reported if value else ZERO,
				"tax": value.tax if value and value.tax is not None else ZERO,
				"override": override.amount if override else ZERO,
				"override_reason": override.reason if override else "",
				"override_basis": _basis(override, amount),
				"override_basis_unknown": int(bool(override and override.basis_unknown)),
			}
		)
	return rows


def override_rows(
	catalogue: ReadOnlyMapping[str, Kennzahl], overrides: ReadOnlyMapping[str, Override]
) -> list[dict[str, Any]]:
	"""A row per override alone, for a return without a result: the user's amounts and reasons stay, and the basis each
	was made against, while no Kennzahl gets an amount."""
	rows = []
	for number, kennzahl in catalogue.items():
		if number in overrides:
			override = overrides[number]
			rows.append(
				{
					**_description(kennzahl),
					"amount": ZERO,
					"reported": ZERO,
					"tax": ZERO,
					"override": override.amount,
					"override_reason": override.reason,
					"override_basis": _basis(override, ZERO),
					"override_basis_unknown": int(override.basis_unknown),
				}
			)
	return rows


def _basis(override: Override | None, amount: Decimal) -> Decimal:
	if override is None:
		return ZERO
	return amount if override.basis is None else override.basis


def override_bases(stored: Iterable[Row], rows: Iterable[Row]) -> list[Decimal | None]:
	"""The ledger amount each override of ``rows`` was made against, from the Kennzahlen as ``stored`` holds them.

	An override the stored row holds as it is keeps its basis; a new or changed one takes the ledger amount the stored
	row showed when the user entered it. A Kennzahl the return did not hold gets None, and so does a row without an
	override. Frappe keeps no read-only field from a save through its API, so the basis never comes from ``rows``.
	"""
	by_number = {_number(row): row for row in stored}
	bases: list[Decimal | None] = []
	for row in rows:
		before = by_number.get(_number(row))
		if not str(row.get("override_reason") or "").strip() or before is None:
			bases.append(None)
		elif _override(before) == _override(row):
			bases.append(to_amount(before.get("override_basis")))
		else:
			bases.append(to_amount(before.get("amount")))
	return bases


def unknown_bases(stored: Iterable[Row], rows: Iterable[Row]) -> list[int]:
	"""Whether the basis of each override of ``rows`` is unknown: an override the stored row holds as it is keeps the
	mark of the stored row (Override.basis_unknown); a new or changed one is confirmed against the ledger amount the
	row showed and has a known basis (override_bases). Never from the rows a save sends, like the basis."""
	by_number = {_number(row): row for row in stored}
	unknown: list[int] = []
	for row in rows:
		before = by_number.get(_number(row))
		kept = (
			before is not None
			and str(row.get("override_reason") or "").strip()
			and _override(before) == _override(row)
		)
		unknown.append(int(bool(kept) and bool(int(before.get("override_basis_unknown") or 0))))
	return unknown


def _override(row: Row) -> tuple[Decimal, str]:
	return to_amount(row.get("override")), str(row.get("override_reason") or "").strip()


def stale_override_hints(rows: Iterable[Row], figures: plausibility.Figures) -> list[plausibility.Hint]:
	"""An error per override whose Kennzahl the ledger books at another amount than the one it was made against, and per
	override whose basis is unknown, in the order of the rows: the override would hide the change from the return."""
	found = []
	for row in rows:
		if not str(row.get("override_reason") or "").strip():
			continue
		basis, amount = to_amount(row.get("override_basis")), to_amount(row.get("amount"))
		if int(row.get("override_basis_unknown") or 0):
			text = (
				f"Kz {_number(row)}: Die Korrektur auf {figures.money(to_amount(row.get('override')))} stammt aus einer "
				"Version von Steuerbote, die nicht festhielt, bei welchem Betrag im Hauptbuch sie eingetragen wurde; das "
				f"Hauptbuch bucht jetzt {figures.money(amount)}. Die Voranmeldung ist nicht bereit, bis die Korrektur "
				"bestätigt ist: Prüfen Sie sie gegen das Hauptbuch und ändern Sie Betrag oder Begründung, oder löschen "
				"Sie die Korrektur."
			)
			found.append(plausibility.Hint(plausibility.Code.OVERRIDE_STALE, text))
			continue
		if basis == amount:
			continue
		text = (
			f"Kz {_number(row)}: Die Korrektur auf {figures.money(to_amount(row.get('override')))} wurde bei "
			f"{figures.money(basis)} im Hauptbuch eingetragen; das Hauptbuch bucht jetzt {figures.money(amount)}. Die "
			"Voranmeldung ist nicht bereit, bis die Korrektur bestätigt ist: Passen Sie Betrag oder Begründung an, "
			"oder löschen Sie die Korrektur."
		)
		found.append(plausibility.Hint(plausibility.Code.OVERRIDE_STALE, text))
	return found


def ready_of(checks: Iterable[Row], unmapped: Iterable[Row], hints: Iterable[Row], provisional: bool) -> bool:
	"""Whether a return is ready by what it stores: every Verprobung passes, no account watched at the blocking level
	has a balance, no error among its hints holds it (plausibility.holds) and its forms are final."""
	return (
		not provisional
		and all(int(row.get("passed") or 0) for row in checks)
		and not list(unmapped)
		and not any(row.get("severity") == plausibility.Severity.ERROR.value for row in hints)
	)


@dataclass(frozen=True, slots=True)
class Filing:
	"""The return as filed: per row, in the order given, the Kennzahl described and its final amount, and
	the sums of the form over the final amounts."""

	rows: tuple[dict[str, Any], ...]
	totals: dict[str, Decimal]


def filing(rows: Sequence[Row], year: int, statutory_tax: StatutoryTax = StatutoryTax.FROM_BASE) -> Filing:
	"""Final amounts and the form's sums: an override with a reason replaces the reported amount.

	The sums come from the core, which takes the final amounts as extra values on an empty ledger, with the tax as
	booked of the rows (filed_taxes) when the return was calculated with it; Kz 83 follows from them and is never taken
	from a row.
	"""
	catalogue = catalogue_for(year)
	entries = _entries(rows, catalogue)
	amounts = {
		entry.kennzahl.number: entry.override.amount if entry.override else entry.reported
		for entry in entries
		if entry.kennzahl.number != BALANCE_KENNZAHL
	}
	form = calculate(
		(),
		Mapping(chart="", rules=(), year=year),
		extra_values=amounts,
		statutory_tax=statutory_tax,
		taxes=filed_taxes(rows, catalogue, statutory_tax),
	)
	return Filing(
		rows=tuple(
			{
				**_description(entry.kennzahl),
				"final": form.kz83
				if entry.kennzahl.number == BALANCE_KENNZAHL
				else form.reported(entry.kennzahl.number),
			}
			for entry in entries
		),
		totals={
			"output_tax": form.output_tax,
			"input_tax": form.input_tax,
			"other_tax": form.other_tax,
			"sondervorauszahlung": form.sondervorauszahlung,
			"kz83": form.kz83,
		},
	)


def final_amounts(
	rows: Sequence[Row], year: int, statutory_tax: StatutoryTax = StatutoryTax.FROM_BASE
) -> dict[str, Decimal]:
	"""The amount each Kennzahl of the rows is filed with, Kz 83 as filing() computes it."""
	return {row["kennzahl"]: row["final"] for row in filing(rows, year, statutory_tax).rows}


def restored(stored: Iterable[Row], rows: Iterable[Row]) -> list[dict[str, Any]]:
	"""The Kennzahl and the amounts Berechnen computed for each of the rows a save sends, in their order: those of
	the stored row of the same name, and none for a row the save adds, which only overrides.

	Frappe keeps no read-only field from a save through its API, so a save takes no more from its rows than the
	overrides with their reasons. A row Berechnen computed stays on the return, since its amount would drop out of
	the filing unnoticed: a save without it is refused. A row whose name is not stored is new, whatever name it was
	sent with, and gets none.
	"""
	by_name = {row.get("name"): row for row in stored if row.get("name")}
	kept: list[dict[str, Any]] = []
	for row in rows:
		before = by_name.pop(row.get("name"), None)
		if before is None:
			kept.append(
				{"name": None, "kennzahl": _number(row), "amount": ZERO, "reported": ZERO, "tax": ZERO}
			)
		else:
			kept.append(
				{
					"name": before.get("name"),
					"kennzahl": _number(before),
					"amount": to_amount(before.get("amount")),
					"reported": to_amount(before.get("reported")),
					"tax": to_amount(before.get("tax")),
				}
			)
	removed = next((_number(row) for row in by_name.values() if _computed(row)), None)
	if removed is not None:
		raise RowError(RowProblem.REMOVED, removed)
	return kept


def _computed(row: Row) -> bool:
	"""Whether Berechnen made the row: kennzahl_rows gives one to each Kennzahl the core computed, each with an amount or
	a tax as booked, and to Kz 83, which the core always computes."""
	return (
		_number(row) == BALANCE_KENNZAHL
		or bool(to_amount(row.get("amount")))
		or bool(to_amount(row.get("tax")))
	)


def amounts_kept(
	rows: Sequence[Row], stored: Row, year: int, statutory_tax: StatutoryTax = StatutoryTax.FROM_BASE
) -> bool:
	"""Whether ``stored`` holds the final amount of each Kennzahl and the sums of the form that ``rows`` give.

	A filing writes the amounts the return holds, which every save sets from its rows (filing). Computed again
	before a filing, they differ when they were changed past the save, or when the rows changed while the return
	was filed.
	"""
	computed = filing(rows, year, statutory_tax)
	held = {_number(row): to_amount(row.get("final")) for row in stored.get("kennzahlen") or ()}
	return held == {row["kennzahl"]: row["final"] for row in computed.rows} and all(
		to_amount(stored.get(field)) == amount for field, amount in computed.totals.items()
	)


def _description(kennzahl: Kennzahl) -> dict[str, Any]:
	return {
		"kennzahl": kennzahl.number,
		"line": kennzahl.line,
		"label": kennzahl.label,
		"kind": kennzahl.kind.value,
	}


def check_rows(result: UstvaResult) -> list[dict[str, Any]]:
	return [
		{
			"label": check.label,
			"computed_tax": check.computed_tax,
			"booked_tax": check.booked_tax,
			"difference": check.difference,
			"deviations": len(check.deviations),
			"passed": int(check.passed),
			"derived_base": check.derived_base,
		}
		for check in result.checks
	]


SALES_INVOICE = "Sales Invoice"


def receipt_rows(receipts: Iterable[ReceiptCheck]) -> list[dict[str, Any]]:
	"""Bei Ist-Versteuerung the rows of the table Zahlungen: one per payment, invoice and rate with the move of the tax
	from the account not yet due to the due one, as expected (None where there is none to compare) and as booked, and
	the base from the booked move (rounding.base_from_tax, as calculation.py derives Kz 81 and 86 from it). The Entgelt
	received, the amount allocated less the moves, and its difference to the bases from the moves belong to the payment
	and invoice, since the amount allocated has no share per rate: they stand on its first row. A payment of an invoice
	without tax not yet due is one row without rate. A payment is a Payment Entry or a Journal Entry on the invoice and
	keeps its voucher type; the invoice is a Sales Invoice."""
	rows = []
	for check in receipts:
		payment_type, payment = split_voucher(check.payment)
		transfers = check.transfers or (None,)
		for index, transfer in enumerate(transfers):
			first = index == 0
			rows.append(
				{
					"payment_type": payment_type,
					"payment": payment,
					"invoice_type": SALES_INVOICE if check.invoice else None,
					"invoice": check.invoice,
					"rate": None if transfer is None else transfer.rate,
					"expected_transfer": None if transfer is None else transfer.expected,
					"booked_transfer": ZERO if transfer is None else transfer.booked,
					"derived_base": ZERO
					if transfer is None
					else base_from_tax(transfer.booked, transfer.rate),
					"received_base": check.received_base if first else None,
					"difference": check.difference if first else None,
				}
			)
	return rows


def split_voucher(voucher: str | None) -> tuple[str, str]:
	"""Voucher type and name from the voucher key ``"<voucher type>:<voucher name>"`` of steuerbote.ledger."""
	if voucher is None:
		return "", ""
	voucher_type, _, voucher_no = voucher.partition(":")
	return voucher_type, voucher_no


def deviation_rows(
	result: UstvaResult, notes: ReadOnlyMapping[str, str] | None = None
) -> list[dict[str, Any]]:
	"""One row per deviating voucher of each Verprobung, with the note on its cause where ``notes`` knows one, by
	voucher (asset_sale_notes of the controller)."""
	notes = notes or {}
	rows = []
	for check in result.checks:
		for deviation in check.deviations:
			voucher_type, voucher_no = split_voucher(deviation.voucher)
			rows.append(
				{
					"check_label": check.label,
					"voucher_type": voucher_type,
					"voucher_no": voucher_no,
					"computed_tax": deviation.computed_tax,
					"booked_tax": deviation.booked_tax,
					"difference": deviation.difference,
					"note": notes.get(deviation.voucher or "", ""),
				}
			)
	return rows


def unmapped_rows(
	result: UstvaResult, lines: Iterable[LedgerLine], account_names: ReadOnlyMapping[str, str]
) -> list[dict[str, Any]]:
	"""The watched accounts with a balance, with the account's name and its debits and credits in the period."""
	debits = dict.fromkeys(result.unmapped, ZERO)
	credits = dict.fromkeys(result.unmapped, ZERO)
	for ledger_line in lines:
		if ledger_line.account_number in debits:
			debits[ledger_line.account_number] += ledger_line.debit
			credits[ledger_line.account_number] += ledger_line.credit
	return [
		{
			"account_number": number,
			"account": account_names.get(number, ""),
			"debit": debits[number],
			"credit": credits[number],
		}
		for number in result.unmapped
	]


def comparison_rows(comparison: plausibility.Comparison) -> list[dict[str, Any]]:
	"""The rows of the Vorperiodenvergleich.

	A Currency or Percent field stores no blank, so a value the comparison does not know holds 0: the
	values of a period without catalogue, and the share of a Kennzahl without an earlier amount. The row
	says whether each earlier period is known, so that the form can leave the values of an unknown one
	blank.
	"""
	known = {
		"previous_period_known": int(comparison.previous_period.known),
		"previous_year_known": int(comparison.previous_year.known),
	}
	return [
		{
			"kennzahl": row.kennzahl,
			"label": row.label,
			"current": row.current,
			"previous_period": _or_zero(row.previous_period),
			"previous_year": _or_zero(row.previous_year),
			"difference": _or_zero(row.difference),
			"difference_percent": _or_zero(row.difference_percent),
			"flagged": int(row.flagged),
			**known,
		}
		for row in comparison.rows
	]


def _or_zero(value: Decimal | None) -> Decimal:
	return ZERO if value is None else value


def hint_rows(hints: Iterable[plausibility.Hint]) -> list[dict[str, Any]]:
	return [
		{
			"severity": hint.severity.value,
			"code": hint.code.value,
			"text": hint.text,
			"voucher_type": hint.voucher_type,
			"voucher_no": hint.voucher_no,
			"party": hint.party,
		}
		for hint in hints
	]


# Kz 500: the keys the select field keeps, each the text of line 55 of USt 1 A 2026 and line 12 of USt 1 H 2026 (BMF-
# Schreiben „Muster der Vordrucke im Umsatzsteuer-Voranmeldungs- und -Vorauszahlungsverfahren für das Kalenderjahr
# 2026“ of 29 December 2025) in English, which de.csv gives in the wording of the form, and the code the Nutzdaten carry
# (Enum_Anmeldungssteuern_Steuerfall_Umsatzsteuervoranmeldung_Kz500_SType of UStVA-2026.xsd).
SUPPLEMENTARY_INFORMATION: ReadOnlyMapping[str, str] = MappingProxyType(
	{
		"1 = Facts relevant to the tax could not be explained.": "1",
		"2 = A legal view deliberately deviating from the view of the administration is taken.": "2",
		"3 = Facts are to be examined in depth by a person.": "3",
		"4 = Several of the reasons above apply (multiple choice).": "4",
	}
)


def supplementary_code(
	value: object, keys: ReadOnlyMapping[str, str] = SUPPLEMENTARY_INFORMATION
) -> str | None:
	"""The code of Kz 500 for the key a document keeps, or nothing without one; any other value as it is, which
	ustva_xml.supplementary_details refuses unless it is a code."""
	if not value:
		return None
	return keys.get(str(value), str(value))


# The field of the VAT Return Settings that holds each part of the Datenlieferant (ustva_xml.DATENLIEFERANT).
DATENLIEFERANT_FIELDS: ReadOnlyMapping[str, str] = MappingProxyType(
	{
		"name": "filer_name",
		"street": "street",
		"postal_code": "postal_code",
		"city": "city",
		"phone": "phone",
		"email": "email",
	}
)


def datenlieferant_defaults(settings: Row, company: Row) -> dict[str, str]:
	"""The parts of the Datenlieferant that the settings leave empty, by field of the settings, from ``company``:
	its name, street, postal code, town, phone and email under the names of ustva_xml.DATENLIEFERANT.

	The DatenLieferant of UStVA-2026.xsd holds Name, Strasse, PLZ, Ort, Telefon and Email, and ERiC requires the
	first four (Jahresdokumentation UStVA 2026, sheet "Anmeldungssteuern - Felder" and rules 110085075 to
	110085078). A value ELSTER would not take, longer than the schema allows or with a character outside its set,
	is left out, so that the settings still save and the field stays for the user to fill.
	"""
	defaults = {}
	for attribute, fieldname in DATENLIEFERANT_FIELDS.items():
		value = str(company.get(attribute) or "").strip()
		if not value or str(settings.get(fieldname) or "").strip():
			continue
		field = ustva_xml.DATENLIEFERANT[attribute]
		try:
			ustva_xml.elster_text(value, field.label, field.length)
		except ustva_xml.XmlError:
			continue
		defaults[fieldname] = value
	return defaults


def filer(settings: Row, steuernummer: str, wid_nr: str | None = None) -> ustva_xml.Filer:
	"""The company as ELSTER names it: the 13-digit Steuernummer and the W-IdNr. of its tax registrations, and the
	Datenlieferant of its VAT Return Settings.

	Without a name of its own, the Datenlieferant carries the name of the company.
	"""
	datenlieferant = {attribute: settings.get(field) for attribute, field in DATENLIEFERANT_FIELDS.items()}
	return ustva_xml.Filer(
		steuernummer=steuernummer or "",
		**{**datenlieferant, "name": datenlieferant["name"] or settings.get("company")},
		wid_nr=wid_nr,
	)


def check_wid_nr(wid_nr: str | None, year: int) -> None:
	"""Refuse before Prüfen, Testsenden or Senden the W-IdNr. of the company that the XML of the year would refuse:
	from 2027 one without its Unterscheidungsmerkmal (UStVA-2027.xsd)."""
	ustva_xml.schema_for(year).wid_nr(ustva_xml.normalized_wid_nr(wid_nr))


def voranmeldung(return_: Row, period: Period, reported_before: Iterable[str] = ()) -> ustva_xml.Voranmeldung:
	"""The return as filed: the final amount of each row, Kz 83 as the return keeps it, the tax as booked it files with
	(filed_taxes), and its further details.

	``reported_before`` are the Kennzahlen of the returns that a corrected return replaces, see ``reported``.
	"""
	amounts = {
		number: to_amount(row.get("final"))
		for row in return_.get("kennzahlen") or ()
		if (number := _number(row)) != BALANCE_KENNZAHL
	}
	corrected = _checked(return_.get("is_correction"))
	taxes = filed_taxes(
		return_.get("kennzahlen") or (),
		catalogue_for(period.year),
		statutory_tax_of(return_.get("statutory_tax")),
	)
	return ustva_xml.Voranmeldung(
		period,
		{**amounts, BALANCE_KENNZAHL: to_amount(return_.get("kz83"))},
		corrected=corrected,
		attachments=_checked(return_.get("attachments")),
		no_sepa_mandate=_checked(return_.get("no_sepa_mandate")),
		offset_requested=_checked(return_.get("offset_requested")),
		supplementary_code=supplementary_code(return_.get("supplementary_code")),
		begruendung=return_.get("kz500_begruendung") or None,
		regelbesteuerung_from=to_date(return_.get("regelbesteuerung_from")),
		reported_before=frozenset(reported_before) if corrected else frozenset(),
		taxes=taxes,
	)


def to_date(value: object) -> date | None:
	"""The value of a Date field: a date from the database, an ISO date from the form, or nothing."""
	if isinstance(value, date):
		return value
	return date.fromisoformat(str(value)) if value else None


def reported(rows: Iterable[Row]) -> frozenset[str]:
	"""The Kennzahlen with an amount in the rows of a filed return, Kz 83 aside, which is always written."""
	return frozenset(
		number for row in rows if (number := _number(row)) != BALANCE_KENNZAHL and to_amount(row.get("final"))
	)


def _number(row: Row) -> str:
	return str(row.get("kennzahl") or "").strip()


def _checked(value: object) -> bool:
	"""The value of a check field; Frappe hands out 0 and 1, or nothing."""
	return bool(int(value or 0))


HINT_FIELDS = ("severity", "code", "text", "voucher_type", "voucher_no", "party")


def latest_confirmations(records: ReadOnlyMapping[str, Row]) -> dict[str, plausibility.LatestConfirmation]:
	"""The latest VAT ID Confirmation of each USt-IdNr., by the number, as the hints on the USt-IdNrn. read it: the day
	of its query, the result of the confirmation up to it and the validity the BZSt named."""
	return {
		number: plausibility.LatestConfirmation(
			_day_of(record.get("requested_at")),
			Outcome(record.get("result")),
			to_date(record.get("valid_from")),
			to_date(record.get("valid_until")),
		)
		for number, record in records.items()
	}


def _day_of(moment: object) -> date:
	"""The day of a Datetime field: a datetime from the database, a date, or the text the form sends."""
	if isinstance(moment, datetime):
		return moment.date()
	if isinstance(moment, date):
		return moment
	return datetime.fromisoformat(str(moment)).date()


def max_confirmation_age(value: object) -> int:
	"""How many days before the end of the period the latest confirmation of a USt-IdNr. may lie, as the VAT Return
	Settings hold it; a value that is not set takes the default of the core."""
	if value is None or value == "":
		return plausibility.DEFAULT_CONFIRMATION_AGE
	return int(value)


def replaced_hints(
	rows: Iterable[Row], hints: Iterable[plausibility.Hint], codes: Collection[str]
) -> list[dict[str, Any]]:
	"""The stored hints without those of ``codes``, with ``hints`` in their place: the errors first, then the warnings,
	then the hints, each kind with the stored rows before the new ones, as plausibility.merged orders them."""
	kept = [{name: row.get(name) for name in HINT_FIELDS} for row in rows if row.get("code") not in codes]
	return sorted([*kept, *hint_rows(hints)], key=lambda row: _SEVERITY_RANK.get(row["severity"], 2))


_SEVERITY_RANK = {severity.value: rank for severity, rank in plausibility.SEVERITY_ORDER.items()}


def reconciliation_rows(
	rows: Iterable[registers.Row],
	catalogue: ReadOnlyMapping[str, Kennzahl],
	accounts: ReadOnlyMapping[str, str],
	names: ReadOnlyMapping[str, str],
	earlier: Iterable[Row] = (),
) -> list[dict[str, Any]]:
	"""The rows of the table Abgleich mit Registern, in the order of the reconciliation.

	``accounts`` holds the names of the accounts in ERPNext and ``names`` their Account Names, both by number. A
	Currency field stores no blank, so a row not compared holds 0 as its ledger amount and difference and says that it
	is not compared, for the form to leave them blank. A row keeps the explanation of an ``earlier`` row with the same
	report, subject and amounts, so that Berechnen keeps what someone explained as long as it is what they explained.
	"""
	explained = {_compared_as(row): text for row in earlier if (text := _text(row.get("explanation")))}
	found = []
	for row in rows:
		values = {
			"register": row.register.value,
			"subject": registers.subject(row, catalogue, names),
			"kennzahl": row.kennzahl,
			"account": accounts.get(row.account_number, "") if row.account_number else "",
			"register_amount": row.register_amount,
			"ledger_amount": _or_zero(row.ledger_amount),
			"difference": _or_zero(row.difference),
			"compared": int(row.compared),
		}
		found.append({**values, "explanation": explained.get(_compared_as(values), "")})
	return found


def _compared_as(row: Row) -> tuple[str, str, Decimal, Decimal]:
	return (
		str(row.get("register") or ""),
		str(row.get("subject") or ""),
		to_amount(row.get("register_amount")),
		to_amount(row.get("ledger_amount")),
	)


def explanations_kept(
	stored: Iterable[ReadOnlyMapping[str, Any]], sent: Iterable[Row]
) -> list[dict[str, Any]]:
	"""What a save keeps of the table Abgleich mit Registern: every row as Berechnen stored it, with the explanation
	the save sends for the row of the same name.

	Frappe keeps no read-only field from a save through its API, and the table lets the user write the explanations
	alone. A row the save leaves out keeps its explanation, and a row it adds is not taken.
	"""
	sent_by_name = {row.get("name"): row for row in sent if row.get("name")}
	kept = []
	for row in stored:
		explanation = row.get("explanation")
		if (saved := sent_by_name.get(row.get("name"))) is not None:
			explanation = saved.get("explanation")
		kept.append({**row, "explanation": _text(explanation)})
	return kept


def unexplained(rows: Iterable[Row]) -> list[str]:
	"""The subjects of the rows of Abgleich mit Registern that have a difference and no explanation, in their order."""
	return [
		str(row.get("subject") or "")
		for row in rows
		if to_amount(row.get("difference")) and not _text(row.get("explanation"))
	]


def unnamed_cases(hints: Iterable[Row], remarks: object) -> list[str]:
	"""The cases bei Ist among the hints that hold the return and that the remarks do not name, each as „Fall N“ and its
	voucher: the remarks name a case where its voucher follows its „Fall N“, before the next „Fall“."""
	named: dict[str, str] = {}
	parts = re.split(r"\bFall\s+(\d+)\b", _text(remarks))
	for number, text in zip(parts[1::2], parts[2::2], strict=True):
		named[number] = f"{named.get(number, '')} {text}"
	missing: dict[str, None] = {}
	for hint in hints:
		case = re.match(r"Fall (\d+)\b", _text(hint.get("text")))
		if hint.get("code") != plausibility.Code.IST_CASE or case is None:
			continue
		voucher = _text(hint.get("voucher_no"))
		explained = case[1] in named and re.search(
			rf"(?<![\w/-]){re.escape(voucher)}(?![\w/-]*\w)", named[case[1]]
		)
		if not explained:
			missing[f"{case[0]} {voucher}".strip()] = None
	return list(missing)


def _text(value: object) -> str:
	return str(value or "").strip()
