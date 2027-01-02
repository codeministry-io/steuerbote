"""What a Voranmeldung owes besides its Kennzahlen: a period that has ended, and the Zusammenfassende Meldung of its
turnover in other member states.

**The end of the period.** Under the Soll-Versteuerung the tax arises „mit Ablauf des Voranmeldungszeitraums, in dem
die Leistungen ausgeführt worden sind“ (§ 13 Abs. 1 Nr. 1 Buchst. a Satz 1 UStG), and the Voranmeldung is filed „bis
zum 10. Tag nach Ablauf jedes Voranmeldungszeitraums“ (§ 18 Abs. 1 Satz 1 UStG). Before the last day of the period has
passed, its turnover is not complete, and a return filed then would make every later booking of the period a booking
after the filing. Such a return is not ready and is filed only with remarks; ERiC itself notes a period that has not
ended. A draft may still be prepared and calculated early.

**The Zusammenfassende Meldung.** A company that reports innergemeinschaftliche Lieferungen (Kz 41), Lieferungen of
a Dreiecksgeschäft (Kz 42, § 25b Abs. 2 UStG) or sonstige Leistungen whose tax the recipient owes in another member
state (Kz 21) files a Zusammenfassende Meldung for them (§ 18a Abs. 1 and 2 UStG). Steuerbote knows its deadlines from
the rhythm the VAT Return Settings record; a return with such turnover in a month without that rhythm says so.

**The tax regime of the period.** Whether the company is taxed by agreed or received consideration (§ 16 Abs. 1,
§ 20 UStG) and whether the Dauerfristverlängerung moves its deadline (§ 46 UStDV) is the tax regime of the company on
the first day of the period, which ERP-Germany holds by period. Steuerbote computes by agreed consideration only, so a
period taxed by received consideration holds the return; a period whose regime nobody has entered holds it as well,
since Steuerbote does not assume a regime. The Sondervorauszahlung of a year is deducted in the last Voranmeldung of
the year (§ 48 Abs. 4 UStDV) only with the Dauerfristverlängerung; a Sondervorauszahlung in a year without it holds the
return.

**A corrected return that changes nothing.** A corrected return (Kz 10) replaces the return filed for the period
(§ 153 Abs. 1 AO); one that files the same amounts changes nothing, and a hint says so before it goes out.

This module is pure Python and never imports Frappe.
"""

from collections.abc import Iterable, Sequence
from collections.abc import Mapping as ReadOnlyMapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from steuerbote.ustva.period import Period, day_label
from steuerbote.ustva.plausibility import Code, Figures, Hint
from steuerbote.ustva.rounding import ZERO

# The Kennzahlen whose turnover the Zusammenfassende Meldung reports, in the order of the form USt 1 A 2026.
ZM_KENNZAHLEN = ("41", "42", "21")


def has_ended(period: Period, today: date) -> bool:
	"""Whether the last day of the period has passed."""
	return today > period.end


MAINTAIN_REGIME = (
	"Pflegen Sie sie am Unternehmen auf dem Reiter „Recht und Steuern“ in der Tabelle „Besteuerung“ und berechnen Sie die "
	"Meldung erneut."
)


@dataclass(frozen=True, slots=True)
class PeriodRegime:
	"""What the tax regime of the company says on the first day of a period."""

	received_consideration: bool = False
	permanent_extension: bool = False


def mixed_taxation_hint(year: int) -> Hint:
	"""The error of a year whose regime names agreed and received consideration: the permission of § 20 UStG covers the
	whole calendar year (UStAE 20.1 Abs. 1 Satz 4), so no Voranmeldung of the year is computed."""
	return Hint(
		Code.TAXATION_MIXED,
		f"Die Besteuerung des Unternehmens wechselt innerhalb von {year} zwischen vereinbarten und vereinnahmten "
		"Entgelten. Die Gestattung nach § 20 UStG gilt immer für das ganze Kalenderjahr (UStAE 20.1 Abs. 1 Satz 4), "
		f"deshalb berechnet Steuerbote für {year} keine Voranmeldung. {MAINTAIN_REGIME}",
	)


# The hints of a return that Berechnen left without Kennzahlen, since the regime does not say how its year is taxed.
UNSETTLED_TAXATION = (Code.REGIME_UNKNOWN, Code.TAXATION_MIXED)


def regime_hints(
	period: Period, regime: PeriodRegime | None, sondervorauszahlung: Decimal = ZERO
) -> list[Hint]:
	"""Errors for a period whose regime is unknown or taxed by received consideration, and for a Sondervorauszahlung of
	the year in its last Voranmeldung without the Dauerfristverlängerung."""
	start = day_label(period.start)
	if regime is None:
		text = (
			f"Die Besteuerung des Unternehmens am {start} ist nicht erfasst: Steuerbote nimmt weder die Soll-Versteuerung "
			f"noch die Dauerfristverlängerung an. {MAINTAIN_REGIME}"
		)
		return [Hint(Code.REGIME_UNKNOWN, text)]
	hints = []
	if regime.received_consideration:
		text = (
			f"Das Unternehmen versteuert am {start} nach vereinnahmten Entgelten (§ 20 UStG); Steuerbote berechnet die "
			"Voranmeldung nur nach vereinbarten Entgelten (§ 16 Abs. 1 UStG). Geben Sie diese Voranmeldung außerhalb von "
			"Steuerbote ab, oder pflegen Sie die Besteuerung, wenn sie nicht stimmt."
		)
		hints.append(Hint(Code.RECEIVED_CONSIDERATION, text))
	if sondervorauszahlung and not regime.permanent_extension and period.next().year != period.year:
		text = (
			f"Für {period.year} ist eine Sondervorauszahlung erfasst, aber die Besteuerung am {start} nennt keine "
			"Dauerfristverlängerung, ohne die keine Sondervorauszahlung angerechnet wird (§ 48 Abs. 4 UStDV). "
			f"{MAINTAIN_REGIME}"
		)
		hints.append(Hint(Code.SONDERVORAUSZAHLUNG_WITHOUT_DAUERFRIST, text))
	return hints


def period_hints(period: Period, today: date) -> list[Hint]:
	"""A warning on a period whose last day has not passed."""
	if has_ended(period, today):
		return []
	end = day_label(period.end)
	text = (
		f"{period.label} endet erst am {end}. Die Steuer entsteht mit Ablauf des Voranmeldungszeitraums "
		"(§ 13 Abs. 1 Nr. 1 Buchst. a UStG), und die Voranmeldung wird nach seinem Ablauf abgegeben (§ 18 Abs. 1 "
		f"Satz 1 UStG): Bis dahin ist die Meldung nicht bereit. Berechnen Sie sie nach dem {end} erneut."
	)
	return [Hint(Code.PERIOD_NOT_ENDED, text)]


def zm_rhythm_hints(
	amounts: ReadOnlyMapping[str, Decimal], months_without_rhythm: Sequence[str], figures: Figures
) -> list[Hint]:
	"""A warning when a Kennzahl of the Zusammenfassende Meldung has an amount and months of the period, named in
	``months_without_rhythm``, have no rhythm of the Meldung."""
	reported = [(number, amounts[number]) for number in ZM_KENNZAHLEN if amounts.get(number, ZERO) != ZERO]
	if not reported or not months_without_rhythm:
		return []
	(first, first_amount), *others = reported
	named = [f"Kz {first} meldet {figures.money(first_amount)}"]
	named += [f"Kz {number} {figures.money(amount)}" for number, amount in others]
	text = (
		f"{_listed(named)}, aber die Einstellungen nennen für {_listed(months_without_rhythm)} keinen Rhythmus der "
		"Zusammenfassenden Meldung. Für innergemeinschaftliche Lieferungen, Dreiecksgeschäfte und sonstige Leistungen, "
		"deren Steuer der Empfänger in einem anderen Mitgliedstaat schuldet, ist eine Zusammenfassende Meldung "
		"abzugeben (§ 18a Abs. 1 und 2 UStG): Tragen Sie den Rhythmus in den Einstellungen Umsatzsteuer-Voranmeldung "
		"ein, dann kennt Steuerbote die Meldung und ihre Frist."
	)
	return [Hint(Code.ZM_WITHOUT_RHYTHM, text)]


def _listed(items: Iterable[str]) -> str:
	items = list(items)
	return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} und {items[-1]}"


def correction_hints(
	final: ReadOnlyMapping[str, Decimal], filed: ReadOnlyMapping[str, Decimal] | None, filed_name: str
) -> list[Hint]:
	"""A hint when a corrected return files the amounts the return ``filed_name`` filed, Kennzahlen of zero left out."""
	if filed is None:
		return []
	if _without_zero(final) != _without_zero(filed):
		return []
	text = (
		f"Die berichtigte Anmeldung meldet dieselben Beträge wie die abgegebene Meldung {filed_name}: Sie ändert "
		"nichts. Abgegeben wird sie nur, wenn sich eine Angabe außerhalb der Beträge ändert."
	)
	return [Hint(Code.CORRECTION_UNCHANGED, text)]


def _without_zero(amounts: ReadOnlyMapping[str, Decimal]) -> dict[str, Decimal]:
	return {number: amount for number, amount in amounts.items() if amount != ZERO}
