"""Rules of the VAT Return Settings: Voranmeldungszeitraum per month, Sondervorauszahlung per year.

§ 18 Absatz 2 UStG makes the Kalendervierteljahr or the Kalendermonat the Voranmeldungszeitraum, and lets
the Finanzamt exempt a company from the Voranmeldungen altogether. A company records each change as a
rule: from a year and month on, it files monthly, quarterly or not at all. A rule holds until the next
one starts, across years. A change takes effect with a Kalendervierteljahr, in month 1, 4, 7 or 10, so a
quarter never starts in its middle. The Finanzamt sets the Voranmeldungszeitraum, so a month before the
first rule has none, and asking for it is an error rather than a silent default.

The Dauerfristverlängerung moves the deadlines by one month (§ 46 UStDV). Whether a company has it on a day is
part of its tax regime, which ERP-Germany holds by period (steuerbote/steuerbote/company_identity.py). A company that
files monthly gets it only with a Sondervorauszahlung: „Die Fristverlängerung ist bei einem Unternehmer, der die
Voranmeldungen monatlich zu übermitteln hat, unter der Auflage zu gewähren, dass dieser eine
Sondervorauszahlung auf die Steuer eines jeden Kalenderjahres entrichtet“ (§ 47 Absatz 1 UStDV). The amount is
the filing's, so it stays here, one row per year.

The Zusammenfassende Meldung has a rhythm of its own (§ 18a UStG), which the company records as rules of
steuerbote.zm.rhythm: from a year and month on monthly, quarterly or yearly, until the next rule. zm_rule() and
check_zm_rules() read them and report a broken rule with the template of the core.

Messages are English templates with positional placeholders. SettingsError keeps the template and its
values apart, so the Frappe layer can translate the template before formatting it. This module is pure
Python and never imports Frappe.
"""

from collections.abc import Iterable
from contextlib import suppress
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import Enum

from steuerbote.ustva.period import Period, Rhythm
from steuerbote.ustva.rounding import CENT, ZERO, require_decimal
from steuerbote.zm import rhythm as zm_rhythm
from steuerbote.zm.errors import ZmError

QUARTER_START_MONTHS = (1, 4, 7, 10)

NOT_A_YEAR = "{0} is not a four-digit year."
NOT_A_FILING_PERIOD = "{0} is not a filing period: choose monthly, quarterly or none."
NOT_A_QUARTER_START = (
	"The filing period of {0} can only change in month 1, 4, 7 or 10, not in month {1}. Only the first rule of a "
	"company that begins in {0}, as its Date of Establishment says, or that has filed nothing in Steuerbote before, "
	"starts in the month its activity begins."
)
NOT_A_MONTH = "{1} is not a month of {0}: the first filing period of a company starts in month 1 to 12."
DUPLICATE_RULE = "The filing period of {0} from month {1} is entered twice."
NO_VORANMELDUNG_DUE = "No Voranmeldung is due for month {1} of {0}."
NO_RULE_YET = (
	"No filing period is set for month {1} of {0}: enter the Voranmeldungszeitraum the Finanzamt set."
)
DUPLICATE_PREPAYMENT = "The Sondervorauszahlung of {0} is entered twice."
NOT_IN_CENTS = "The Sondervorauszahlung of {0} must be an amount in cents, not {1}."
MESSAGES = (
	NOT_A_YEAR,
	NOT_A_FILING_PERIOD,
	NOT_A_QUARTER_START,
	NOT_A_MONTH,
	DUPLICATE_RULE,
	NO_VORANMELDUNG_DUE,
	NO_RULE_YET,
	DUPLICATE_PREPAYMENT,
	NOT_IN_CENTS,
)


class SettingsError(ValueError):
	"""A rule of the settings is broken; ``template`` and ``values`` make the message."""

	def __init__(self, template: str, *values: object) -> None:
		super().__init__(template.format(*values))
		self.template = template
		self.values = values


class NoVoranmeldungError(SettingsError):
	"""The month falls under a rule that exempts the company from the Voranmeldungen."""


class FilingRhythm(Enum):
	"""The options of a rule: one of the two Voranmeldungszeiträume, or no Voranmeldung."""

	MONTHLY = "monthly"
	QUARTERLY = "quarterly"
	NONE = "none"


@dataclass(frozen=True, slots=True)
class PeriodRule:
	"""From ``valid_from_month`` of ``year`` on, the company files in ``rhythm``. A change starts with a
	Kalendervierteljahr; the ``first`` rule of a company starts in the month its Voranmeldungen begin, which is the month
	it takes up its activity (§ 18 Abs. 2 Satz 4 UStG, Abschnitt 18.7 Abs. 1 UStAE), so any month."""

	year: int
	rhythm: FilingRhythm
	valid_from_month: int = 1
	first: bool = False

	def __post_init__(self) -> None:
		_require_year(self.year)
		object.__setattr__(self, "rhythm", _filing_rhythm(self.rhythm))
		if self.first:
			if not _is_int(self.valid_from_month) or not 1 <= self.valid_from_month <= 12:
				raise SettingsError(NOT_A_MONTH, self.year, self.valid_from_month)
		elif not _is_int(self.valid_from_month) or self.valid_from_month not in QUARTER_START_MONTHS:
			raise SettingsError(NOT_A_QUARTER_START, self.year, self.valid_from_month)

	@property
	def start(self) -> tuple[int, int]:
		return (self.year, self.valid_from_month)


@dataclass(frozen=True, slots=True)
class Prepayment:
	"""The Sondervorauszahlung of a year."""

	year: int
	sondervorauszahlung: Decimal = ZERO

	def __post_init__(self) -> None:
		_require_year(self.year)
		amount = require_decimal(self.sondervorauszahlung)
		if not amount.is_finite() or amount != amount.quantize(CENT):
			raise SettingsError(NOT_IN_CENTS, self.year, amount)


def begins_its_activity(rule_year: int, established: int | None, filed_before: bool) -> bool:
	"""Whether the first rule of a company may start in any month: it starts in the year of the company's Date of
	Establishment, or the company has filed no Voranmeldung in Steuerbote before that year. Without this, deleting the
	older rows would let a change start outside a Kalendervierteljahr."""
	return rule_year == established or not filed_before


def rhythm_for(rules: Iterable[PeriodRule], year: int, month: int) -> Rhythm:
	"""The Voranmeldungszeitraum of a month: that of the latest rule starting in or before it."""
	_require_year(year)
	if not _is_int(month) or not 1 <= month <= 12:
		raise ValueError(f"month must be between 1 and 12, not {month!r}")
	started = [rule for rule in rules if rule.start <= (year, month)]
	if not started:
		raise SettingsError(NO_RULE_YET, year, month)
	rule = max(started, key=lambda rule: rule.start)
	if rule.rhythm is FilingRhythm.NONE:
		raise NoVoranmeldungError(NO_VORANMELDUNG_DUE, year, month)
	return Rhythm(rule.rhythm.value)


def periods_of(rules: Iterable[PeriodRule], year: int) -> list[Period]:
	"""The Voranmeldungszeiträume of a year in order, without the months that have no rule or no Voranmeldung."""
	rules = list(rules)
	periods: list[Period] = []
	for month in range(1, 13):
		with suppress(SettingsError):
			period = Period.containing(date(year, month, 1), rhythm_for(rules, year, month))
			if period not in periods:
				periods.append(period)
	return periods


def sondervorauszahlung(prepayments: Iterable[Prepayment], year: int) -> Decimal:
	return next(
		(prepayment.sondervorauszahlung for prepayment in prepayments if prepayment.year == year), ZERO
	)


def check_period_rules(rules: Iterable[PeriodRule]) -> None:
	"""Two rules with the same start would leave the rhythm of their months to the order of the rows."""
	duplicate = _first_duplicate(rule.start for rule in rules)
	if duplicate is not None:
		raise SettingsError(DUPLICATE_RULE, *duplicate)


def check_prepayments(prepayments: Iterable[Prepayment]) -> None:
	duplicate = _first_duplicate(prepayment.year for prepayment in prepayments)
	if duplicate is not None:
		raise SettingsError(DUPLICATE_PREPAYMENT, duplicate)


def zm_rule(year: int, month: int, rhythm: str, services_monthly: bool) -> zm_rhythm.Rule:
	"""A row of the rhythm of the Zusammenfassende Meldung as a rule of steuerbote.zm.rhythm."""
	try:
		return zm_rhythm.Rule(year, month, rhythm, services_monthly)
	except ZmError as error:
		raise SettingsError(error.template, *error.values) from None


def check_zm_rules(rules: Iterable[zm_rhythm.Rule]) -> None:
	"""Two rules with the same start, or a rule within the year of a yearly one, would leave months open."""
	try:
		zm_rhythm.check_rules(rules)
	except ZmError as error:
		raise SettingsError(error.template, *error.values) from None


def _filing_rhythm(value: FilingRhythm | str) -> FilingRhythm:
	with suppress(ValueError):
		return FilingRhythm(value)
	raise SettingsError(NOT_A_FILING_PERIOD, value)


def _require_year(year: object) -> None:
	if not _is_int(year) or not 1000 <= year <= 9999:
		raise SettingsError(NOT_A_YEAR, year)


def _is_int(value: object) -> bool:
	"""True is an int to Python, but neither a year nor a month."""
	return isinstance(value, int) and not isinstance(value, bool)


def _first_duplicate[T](keys: Iterable[T]) -> T | None:
	seen: set[T] = set()
	for key in keys:
		if key in seen:
			return key
		seen.add(key)
	return None
