"""The legal and tax identity of a company as the filings read it from ERP-Germany.

ERP-Germany (app erp_germany, a required app of Steuerbote) holds the identity on ERPNext's Company: legal form, seat,
register, the address for tax returns, managing directors, shareholders, establishments, the tax registrations with
their validity and the tax regime by period. Steuerbote keeps no field of its own for any of it. This module is the one
place that reads it: the functions of erp_germany.identity and erp_germany.tax_ids, looked up by their dotted name at
call time (docs/schnittstellen.md of ERP-Germany), and, where a filing needs every row of a table over a span of time,
the child tables of the Company document, which ERP-Germany names as the other interface.

Day. Every question takes the day it asks about: a registration the last day of the period a filing reports (the
first day of its year for the Dauerfristverlängerung, which is filed at its start), a regime the first day of a
Voranmeldungszeitraum, the first day of the year for a question of the year.

Three states. A day without a row of the tax regime is unknown: regime() answers None, and each filing reports that
day and where to maintain it instead of assuming a value.

Private data. The tax registrations, shareholders and establishments lie on permission level 1 of Company. The
functions that build or transmit a filing read them with ignore_permissions, because the user who may make the filing
needs its Steuernummer even without that level; such a value goes into the XML of the filing and into no message.
The printout of a filing is the filing as it is or was sent, so it shows the Steuernummer the filing carries to whoever
may read the filing (filing_tax_number). What shows company data outside a filing, such as Steuerbote einrichten, asks
without ignore_permissions and shows nothing to a user who may not read the level (tax_number_for_display).

The values come back as the values of the rules of the filings (annual_filing_settings/rules.py), which check them as
the forms take them; a fact the forms would not take is refused with the place where the user maintains it.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from enum import StrEnum

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, cstr, escape_html, flt, formatdate, getdate

from steuerbote.steuerbote.doctype.annual_filing_settings import rules
from steuerbote.ustva import Taxation

IDENTITY = "erp_germany.identity"
TAX_IDS = "erp_germany.tax_ids"

TAX_NUMBER = "Tax Number"
ECONOMIC_ID = "Economic ID"
VAT = "VAT"
INCOME_AND_TRADE_TAXES = "Income and Trade Taxes"
ALL_TAXES = "All Taxes"
AGREED = "Agreed Consideration"
RECEIVED = "Received Consideration"
MANAGING_DIRECTOR = "Managing Director"
GERMANY = "Germany"
# The legal forms of ERP-Germany that Steuerbote files for, as the forms name them.
LEGAL_FORMS = {"GmbH": rules.LegalForm.GMBH, "UG (haftungsbeschränkt)": rules.LegalForm.UG}
# The function a managing director signs the Jahresabschluss with, in the words of the German document, where the
# officer row of ERP-Germany has no title of its own.
DIRECTOR_FUNCTION = "Geschäftsführer"
# The optional title of an officer row of ERP-Germany, such as „Geschäftsführerin“; without one DIRECTOR_FUNCTION applies.
OFFICER_TITLE = "officer_title"
# ERP-Germany's write function for sister apps, with which filing the Antrag on form USt 1 H records the
# Dauerfristverlängerung in the tax regime; its refusals carry a code that starts with "tax_regime." (TaxRegimeRefused).
# Where the installed ERP-Germany lacks it, the Antrag shows a message instead.
RECORD_TAX_REGIME = "record_tax_regime"

MAINTAIN = "Maintain it on the tab Legal and Tax of the company {0}."
IDENTITY_WAITS = (
	"The identity of {0} from Steuerbote 0.16 waits to be moved: see the step Identity from Steuerbote 0.16 in "
	"Steuerbote einrichten and its action Move Again before entering anything by hand."
)
NO_TAX_NUMBER = "The company {0} has no Steuernummer for {1} on {2}."
REGIME_UNKNOWN = (
	"The tax regime of {0} on {1} is unknown, so Steuerbote does not assume whether the company is a small business, "
	"taxes by received consideration or has the Dauerfristverlängerung. Enter a row from {1} in the table Tax Regime on "
	"the tab Legal and Tax of the company {0}, with the small-business status, the taxation and the "
	"Dauerfristverlängerung; a row without an end date holds until it is changed."
)
RECEIVED_CONSIDERATION = (
	"{0} taxes by received consideration (§ 20 UStG) on {1}, as its tax regime says; Steuerbote computes the "
	"Umsatzsteuer by agreed consideration only."
)
TAXATION_MIXED = (
	"The tax regime of {0} changes between agreed and received consideration within {1}, on {2}. The permission of § 20 "
	"UStG covers whole calendar years (UStAE 20.1 Abs. 1 Satz 4), so Steuerbote computes no Umsatzsteuer for {1}. "
	"Correct the Taxation in the table Tax Regime on the tab Legal and Tax of the company {0}."
)
SHAREHOLDER_TAX_NUMBER = (
	"Row {0} of the shareholders: the Steuernummer fits neither the form of the notice of its Bundesland nor the "
	"13-digit form."
)
ADDRESS_WITHOUT_COUNTRY = (
	"The address for tax returns has a street or a town but no country, and Steuerbote does not assume Germany: the "
	"forms write a foreign address in other fields."
)
REGIME_BEFORE_FIRST_ROW = (
	"The tax regime of {0} begins in {1} on {2}, and the company has no Date of Establishment, so Steuerbote does not "
	"know whether it existed before. Enter its Date of Establishment on the company, or a row of the tax regime from "
	"1 January {1} on the tab Legal and Tax if the company existed then."
)
MESSAGES = (
	MAINTAIN,
	IDENTITY_WAITS,
	NO_TAX_NUMBER,
	REGIME_UNKNOWN,
	REGIME_BEFORE_FIRST_ROW,
	ADDRESS_WITHOUT_COUNTRY,
	RECEIVED_CONSIDERATION,
	TAXATION_MIXED,
	SHAREHOLDER_TAX_NUMBER,
)

# The texts of the identity that go into the forms, with the label of their field on the company and their length in
# the forms (annual_filing_settings/rules.py).
TEXTS = {
	"business_purpose": ("Business Purpose", 25),
	"place_of_management": ("Place of Management", 24),
	"registered_office": ("Registered Office", 24),
}
ADDRESS_TEXTS = {
	"filing_street": ("Street", rules.STREET_LINE_LENGTH),
	"filing_house_number_suffix": ("House Number Suffix", 6),
	"filing_address_supplement": ("Address Supplement", 25),
	"filing_postal_code": ("Postal Code", 12),
	"filing_town": ("Town", 29),
}


class Scope(StrEnum):
	"""The scope of a Steuernummer a filing goes under: the Umsatzsteuer, or Körperschaft- and Gewerbesteuer and the
	E-Bilanz. ERP-Germany answers with the row of exactly that scope, else the one for all taxes."""

	VAT = VAT
	INCOME = INCOME_AND_TRADE_TAXES


@dataclass(frozen=True, slots=True)
class TaxNumber:
	"""A Steuernummer as the Finanzamt issued it, in the 13 digits of ELSTER, and the name of its Finanzamt."""

	number: str
	elster: str
	tax_office: str = ""

	@property
	def tax_office_number(self) -> str:
		return self.elster[:4]


@dataclass(frozen=True, slots=True)
class Regime:
	"""The tax regime of a company on a day: small business (§ 19 UStG), taxation by received consideration (§ 20
	UStG), Dauerfristverlängerung (§§ 46 to 48 UStDV)."""

	small_business: bool
	received_consideration: bool
	permanent_extension: bool


@dataclass(frozen=True, slots=True)
class RegimePeriod:
	"""A row of the tax regime: its days, ``last`` None for open, and the regime of them."""

	first: date
	last: date | None
	regime: Regime

	def covers(self, day: date) -> bool:
		return self.first <= day and (self.last is None or day <= self.last)


def _function(module: str, name: str):
	return frappe.get_attr(f"{module}.{name}")


@contextmanager
def identity_errors(company: str) -> Iterator[None]:
	"""Show a fact of the identity the forms would not take, with the place where the user maintains it."""
	try:
		yield
	except rules.SettingsError as error:
		values = [
			_(str(value))
			if isinstance(value, StrEnum)
			else escape_html(value)
			if isinstance(value, str)
			else value
			for value in error.values
		]
		frappe.throw(
			_(error.template).format(*values) + " " + maintain(company),
			title=_("Legal and Tax"),
		)


# Tax registrations


def tax_number(company: str, day: date, scope: Scope) -> TaxNumber | None:
	"""The Steuernummer the filings of the scope go under on the day; None where the company has none. For the server
	code that builds or transmits a filing: it reads past permission level 1."""
	row = _function(IDENTITY, "tax_registration")(
		company, TAX_NUMBER, getdate(day), scope=scope.value, ignore_permissions=True
	)
	return _tax_number(row)


def maintain(company: str) -> str:
	"""Where to maintain the identity of the company, and, where the move from 0.16 skipped it, that its old values
	wait under Identity from Steuerbote 0.16 (steuerbote.identity_upgrade)."""
	from steuerbote import identity_upgrade

	text = _(MAINTAIN).format(escape_html(company))
	if identity_upgrade.waits(company):
		text += " " + _(IDENTITY_WAITS).format(escape_html(company))
	return text


def required_tax_number(company: str, day: date, scope: Scope) -> TaxNumber:
	"""tax_number, refused with the place to maintain it where the company has none."""
	found = tax_number(company, day, scope)
	if found is None:
		frappe.throw(
			_(NO_TAX_NUMBER).format(escape_html(company), _(scope.value), frappe.format(day, "Date"))
			+ " "
			+ maintain(company),
			title=_("Legal and Tax"),
		)
	return found


def sending_tax_number(company: str, period_day: date, scope: Scope) -> TaxNumber:
	"""The Steuernummer a filing of the period ending on ``period_day`` goes under: the one registered on the day it is
	built and sent, since the competence passes to the new Finanzamt from the change on, for earlier periods as well
	(§ 26 Satz 1 AO: „so tritt der Wechsel der Zuständigkeit in dem Zeitpunkt ein, in dem eine der beiden
	Finanzbehörden hiervon erfährt“). The company must have had a Steuernummer for the period (refused otherwise); where
	no registration holds today, as after the company ended, the one of the period applies."""
	of_period = required_tax_number(company, period_day, scope)
	return tax_number(company, getdate(), scope) or of_period


def filed_tax_number(company: str, period_day: date, filed_on: date, scope: Scope) -> TaxNumber | None:
	"""The Steuernummer a filing handed in another way on ``filed_on`` went under, as sending_tax_number reasons: the
	one registered that day, else the one of the period; None where the company had neither."""
	return tax_number(company, getdate(filed_on), scope) or tax_number(company, period_day, scope)


def sending_economic_id(company: str, period_day: date) -> str | None:
	"""The W-IdNr. a filing carries: the one registered on the day it is sent, else the one of the period."""
	return economic_id(company, getdate()) or economic_id(company, period_day)


def tax_number_for_display(company: str, day: date, scope: Scope) -> TaxNumber | None:
	"""tax_number for what shows it to the user, such as a print format: None for a user who may not read permission
	level 1 of Company."""
	try:
		row = _function(IDENTITY, "tax_registration")(company, TAX_NUMBER, getdate(day), scope=scope.value)
	except frappe.PermissionError:
		return None
	return _tax_number(row)


def filing_day(doc) -> date:
	"""The day of the period a filing reports, on which the company must have been registered: the last day of its
	period, the day a form of a year names (identity_day, the first Voranmeldungszeitraum for the Dauerfristverlängerung),
	else the first day of its year."""
	identity_day = getattr(doc, "identity_day", None)
	if callable(identity_day):
		return identity_day()
	if doc.get("to_date"):
		return getdate(doc.get("to_date"))
	return date(cint(doc.get("year")), 1, 1)


def filing_tax_number(doc, scope: Scope) -> TaxNumber | None:
	"""The Steuernummer a filing goes under, as its printout shows it: the printout is the filing as it is or was
	sent, so whoever may read the filing sees the number it carries, whether or not the user may read permission level
	1 of Company. A filing ELSTER accepted shows the number its Senden carried, as the ELSTER Transmission keeps it;
	any other the number it would be sent under today (sending_tax_number). None for a user who may not read the
	filing, or a company without such a registration."""
	if (
		not doc
		or not doc.get("doctype")
		or not doc.get("company")
		or not (doc.get("to_date") or doc.get("year"))
	):
		return None
	if not frappe.has_permission(doc.get("doctype"), "read", doc=doc if isinstance(doc, Document) else None):
		return None
	company = doc.get("company")
	if not frappe.db.exists("Company", company):
		return None
	sent_of = getattr(doc, "sent_tax_number", None)
	sent = sent_of() if callable(sent_of) else None
	if sent:
		return _sent_tax_number(company, sent)
	return tax_number(company, getdate(), scope) or tax_number(company, filing_day(doc), scope)


def _sent_tax_number(company: str, elster: str) -> TaxNumber:
	"""A Steuernummer a filing carried, with the form of the notice and the Finanzamt of the registration that holds it."""
	row = next(
		(
			row
			for row in _rows(company, "tax_registrations")
			if row.kind == TAX_NUMBER and cstr(row.elster_number).strip() == elster
		),
		None,
	)
	if row is not None:
		return TaxNumber(cstr(row.number).strip(), elster, cstr(row.tax_office).strip())
	notice = _function(TAX_IDS, "notice_tax_number")(elster) or ""
	return TaxNumber(notice, elster)


def steuerbote_tax_number(doc, scope: str) -> dict:
	"""For the print formats of the filings (jinja.methods): filing_tax_number of the scope, VAT or Income and Trade
	Taxes, with its 13 digits and its Finanzamt; empty where filing_tax_number gives none."""
	found = filing_tax_number(doc, Scope(scope))
	if found is None:
		return {}
	return {"number": found.number, "elster": found.elster, "tax_office": found.tax_office}


def _tax_number(row: dict | None) -> TaxNumber | None:
	if not row or not cstr(row.get("elster_number")).strip():
		return None
	return TaxNumber(
		cstr(row.get("number")).strip(),
		cstr(row.get("elster_number")).strip(),
		cstr(row.get("tax_office")).strip(),
	)


def economic_id(company: str, day: date) -> str | None:
	"""The Wirtschafts-Identifikationsnummer of the company on the day, without blanks and in capitals; for the server
	code of a filing."""
	row = _function(IDENTITY, "tax_registration")(company, ECONOMIC_ID, getdate(day), ignore_permissions=True)
	number = "".join(cstr(row.get("number") if row else "").split()).upper()
	return number or None


def vat_id(company: str, day: date) -> str | None:
	"""The company's own USt-IdNr. on the day by erp_germany.identity.vat_id: the VAT ID row of its tax registrations
	that holds on the day, or, without any such row, ERPNext's Tax ID where it has the form of one; every user may read
	it."""
	return cstr(_function(IDENTITY, "vat_id")(company, getdate(day))).strip() or None


def elster_tax_number(state: str | None, number: str | None) -> str | None:
	"""The 13 digits of ELSTER of a Steuernummer in the form of the notice of its state, or of the 13-digit form;
	None where it fits neither (erp_germany.tax_ids, the one conversion of the family)."""
	if not cstr(number).strip():
		return None
	return _function(TAX_IDS, "elster_tax_number")(state or None, cstr(number).strip())


# Tax regime


def regime(company: str, day: date) -> Regime | None:
	"""The tax regime of the company on the day; None where no row of it covers the day, which means unknown, or where
	its row names no taxation Steuerbote knows, which says as little."""
	row = _function(IDENTITY, "tax_regime")(company, getdate(day))
	return None if row is None or not _is_readable(row) else _regime(row)


def regimes(company: str, first: date, last: date) -> tuple[RegimePeriod, ...]:
	"""The rows of the tax regime of the company that cover a day from ``first`` through ``last``, in the order of their
	days (erp_germany.identity.tax_regimes); a day of the span none covers is unknown, and so is one whose row names no
	taxation Steuerbote knows."""
	rows = _function(IDENTITY, "tax_regimes")(company, getdate(first), getdate(last))
	return tuple(
		RegimePeriod(getdate(row["from_date"]), _date(row.get("to_date")), _regime(row))
		for row in rows
		if _is_readable(row)
	)


# What record_extension did: written through ERP-Germany, nothing to write since the pinned ERP-Germany lacks the
# function, or refused by it with one of the codes of TaxRegimeRefused.
RECORDED = "recorded"
UNAVAILABLE = "unavailable"
UNKNOWN_DAYS = "tax_regime.unknown_days"
COMPANY_NOT_SAVED = "tax_regime.company_not_saved"
REFUSAL_PREFIX = "tax_regime."
NOT_RECORDED = "not_recorded"
RECORD_SAVEPOINT = "steuerbote_record_extension"


def record_extension(company: str, year: int, reason: str) -> str:
	"""Record the Dauerfristverlängerung for the calendar year of the Antrag in the tax regime of the company through
	ERP-Germany's write function for sister apps: record_tax_regime(company, extension_day, 31 December,
	permanent_extension=True, reason, ignore_permissions=True). From extension_day, so that a founding year records no
	day before the company began, for which no regime exists; to 31 December, not an open end, since an open record
	would cover years nobody has recorded yet, which ERP-Germany refuses. The filed Antrag is
	the fact, so the function writes past the user's permission on Company; ``reason`` names the filing and its day,
	nothing else, for the comment ERP-Germany leaves on the company. Returns RECORDED, UNAVAILABLE while the
	pinned ERP-Germany lacks the function, the code of a refusal (TaxRegimeRefused), or NOT_RECORDED for any other
	failure. Nothing of it reaches the caller as an error, and the call runs in a savepoint that a failure rolls back:
	the Antrag is filed either way. A failure is logged with the company, the year and the code, never a value."""
	try:
		record = _function(IDENTITY, RECORD_TAX_REGIME)
	except AttributeError, ImportError:
		return UNAVAILABLE
	frappe.db.savepoint(RECORD_SAVEPOINT)
	try:
		record(
			company,
			extension_day(company, year),
			date(year, 12, 31),
			permanent_extension=True,
			reason=reason,
			ignore_permissions=True,
		)
	except Exception as error:
		frappe.db.rollback(save_point=RECORD_SAVEPOINT)
		code = cstr(getattr(error, "code", ""))
		if not code.startswith(REFUSAL_PREFIX):
			code = NOT_RECORDED
		frappe.log_error(
			"Steuerbote: Dauerfristverlängerung not recorded",
			f"{company} {year}: {code} ({type(error).__name__})",
		)
		return code
	return RECORDED


def regime_on(periods: tuple[RegimePeriod, ...], day: date) -> Regime | None:
	return next((period.regime for period in periods if period.covers(day)), None)


def _is_readable(row) -> bool:
	"""Whether the row names one of the two taxations; read as agreed consideration, any other value would be a guess."""
	return row.get("vat_taxation") in (AGREED, RECEIVED)


def _regime(row) -> Regime:
	return Regime(
		small_business=bool(cint(row.get("small_business"))),
		received_consideration=row.get("vat_taxation") == RECEIVED,
		permanent_extension=bool(cint(row.get("permanent_extension"))),
	)


class TaxationUnsettled(frappe.ValidationError):
	"""The tax regime does not say whether a calendar year is taxed by agreed or by received consideration: it is
	unknown, or it changes within the year. No return is computed or filed then, and no remark makes up for it."""


def taxation_changes(periods: tuple[RegimePeriod, ...]) -> list[tuple[date, Taxation]]:
	"""The taxation of the first period and each change of it after, with the first day of the period that has it. The
	days of a Kleinunternehmer count only where the periods have no others: no Umsatzsteuer is calculated for its
	turnover (§ 19 Abs. 1 UStG), so the taxation its row names, the default of the field, taxes nothing."""
	found: list[tuple[date, Taxation]] = []
	for period in [period for period in periods if not period.regime.small_business] or periods:
		taxation = Taxation.IST if period.regime.received_consideration else Taxation.SOLL
		if not found or found[-1][1] is not taxation:
			found.append((period.first, taxation))
	return found


def year_taxation(company: str, year: int) -> Taxation:
	"""The Besteuerung of a calendar year of the company: Soll taxes the vereinbarte Entgelte (§ 16 Abs. 1 Satz 1 UStG),
	Ist the vereinnahmten (§ 20 UStG). The one reader of it, from the tax regime in ERP-Germany.

	The permission of § 20 UStG „erstreckt sich wegen des Prinzips der Abschnittsbesteuerung stets auf das volle
	Kalenderjahr“ (UStAE 20.1 Abs. 1 Satz 4), so the days of the year the regime knows give the taxation of all of
	them, as in the year a company begins; that the period of a return is known is for its caller to ask. A year
	without a known day, or with both taxations, raises TaxationUnsettled: neither is ever taken for Soll."""
	start = year_day(year)
	changes = taxation_changes(regimes(company, start, date(year, 12, 31)))
	if len(changes) == 1:
		return changes[0][1]
	if changes:
		message = _(TAXATION_MIXED).format(company, year, formatdate(changes[1][0]))
	else:
		message = _(REGIME_UNKNOWN).format(company, formatdate(start))
	frappe.throw(message, TaxationUnsettled, title=_("Tax Regime"))


def settled_taxation(company: str, year: int) -> Taxation | None:
	"""year_taxation, but None where the regime does not settle it, for what is only compared and never filed."""
	changes = taxation_changes(regimes(company, year_day(year), date(year, 12, 31)))
	return changes[0][1] if len(changes) == 1 else None


def comparable(company: str, year: int, taxation: Taxation) -> bool:
	"""Whether amounts of a year the company files nothing for now may be computed with rows for ``taxation``: the year
	has it, or has no row and is taken for Soll, the rule of § 16 Abs. 1 Satz 1 UStG, as in a company that recorded its
	regime only from a later year on. A year of the other taxation or of both is not."""
	found = {
		changed for _first, changed in taxation_changes(regimes(company, year_day(year), date(year, 12, 31)))
	}
	return (found or {Taxation.SOLL}) == {taxation}


def was_taxed_by_receipt(company: str, year: int) -> bool:
	"""Whether a year before ``year`` has a day taxed by received consideration, so that an invoice of it may still wait
	for its payment (§ 20 UStG, UStAE 13.6 Abs. 3); the days of a Kleinunternehmer have no tax to wait for."""
	return _has_day_by_receipt(company, date.min, date(year - 1, 12, 31))


def invoice_taxation(company: str, year: int) -> Taxation:
	"""The taxation of the invoices of ``year`` for a payment received after it under Soll: Ist where the year has a day
	of it, so that a payment of such an invoice is never passed over, and Soll otherwise."""
	received = _has_day_by_receipt(company, year_day(year), date(year, 12, 31))
	return Taxation.IST if received else Taxation.SOLL


def _has_day_by_receipt(company: str, first: date, last: date) -> bool:
	return any(
		period.regime.received_consideration and not period.regime.small_business
		for period in regimes(company, first, last)
	)


def year_day(year: int) -> date:
	"""1 January of the year."""
	return date(year, 1, 1)


class YearStatus(StrEnum):
	"""The small-business status of a calendar year: small business on every day of it, on none, partly (since 2025
	the status ends with the turnover that exceeds 100,000 euros during the year, § 19 Abs. 1 Satz 1 UStG), or unknown
	where a day of the year that the company existed has no row of the regime."""

	SMALL = "small"
	REGULAR = "regular"
	PARTLY = "partly"
	UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class YearRegime:
	"""The regime of a year: its status, the first day the status changes within it (the day of the switch, Kz 136 of
	USt 2 A), the first unknown day, and the first day taxed by received consideration. ``first_row_day`` is the first
	day of the first row of the year where the year is unknown from 1 January only because the company has no Date of
	Establishment: it may not have existed before, so the advice is the Date of Establishment, not a row from 1 January.
	"""

	status: YearStatus
	switch_day: date | None = None
	unknown_day: date | None = None
	received_day: date | None = None
	first_row_day: date | None = None

	@property
	def needs_establishment(self) -> bool:
		return self.first_row_day is not None


def year_regime_of(periods: tuple[RegimePeriod, ...], year: int, began: date | None) -> YearRegime:
	"""The regime of the year from the rows that cover any of its days. The days count from the later of 1 January and
	``began``, the Date of Establishment of the company, so that a founding year counts from the day the company began;
	every counted day must be covered, or the year is unknown. Nobody's regime is assumed: without a Date of
	Establishment the days before the first row are unknown, and a year before the company began is unknown too."""
	start, end = date(year, 1, 1), date(year, 12, 31)
	if began is not None and began > end:
		return YearRegime(YearStatus.UNKNOWN, unknown_day=start)
	day = max(start, began) if began is not None else start
	rows = sorted(
		(period for period in periods if period.covers(day) or day <= period.first <= end),
		key=lambda p: p.first,
	)
	statuses: list[tuple[date, bool]] = []
	received_day = None
	while day <= end:
		row = next((period for period in rows if period.covers(day)), None)
		if row is None:
			later = [period.first for period in rows if period.first > day]
			first_row_day = min(later) if began is None and day == start and later else None
			return YearRegime(YearStatus.UNKNOWN, unknown_day=day, first_row_day=first_row_day)
		statuses.append((day, row.regime.small_business))
		if row.regime.received_consideration and received_day is None:
			received_day = day
		if row.last is None or row.last >= end:
			break
		day = row.last + timedelta(days=1)
	small = {flag for _, flag in statuses}
	if small == {True}:
		return YearRegime(YearStatus.SMALL, received_day=received_day)
	if small == {False}:
		return YearRegime(YearStatus.REGULAR, received_day=received_day)
	switch = next(
		day for (day, flag), (_, before) in zip(statuses[1:], statuses, strict=False) if flag != before
	)
	return YearRegime(YearStatus.PARTLY, switch_day=switch, received_day=received_day)


def year_regime(company: str, year: int) -> YearRegime:
	"""The regime of the calendar year of the company (year_regime_of), read with erp_germany.identity.tax_regimes,
	counted from its Date of Establishment."""
	periods = regimes(company, date(year, 1, 1), date(year, 12, 31))
	began = frappe.db.get_value("Company", company, "date_of_establishment")
	return year_regime_of(periods, year, getdate(began) if began else None)


def extension_day(company: str, year: int) -> date:
	"""The day a question of the Dauerfristverlängerung of a year asks about: the first day of the year on which the
	company files Voranmeldungen, the latest of the start of the first Voranmeldungszeitraum the VAT Return Settings
	set in the year, the first day of the company's earliest Steuernummer for the Umsatzsteuer and its Date of
	Establishment, so that a founding year asks about the day the company began (a quarter from April for a company
	founded on 12 May asks about 12 May); 1 January otherwise. The Antrag (USt 1 H) is filed by the deadline of that
	Voranmeldung (§ 46, § 48 Abs. 1 UStDV)."""
	from steuerbote.deadlines.obligations import first_voranmeldungszeitraum

	days = [date(year, 1, 1)]
	if frappe.db.exists("VAT Return Settings", company):
		rules_of_settings = frappe.get_doc("VAT Return Settings", company).get_period_rules()
		first = first_voranmeldungszeitraum(rules_of_settings, year)
		if first is not None:
			days.append(first.start)
	registered = [
		getdate(row.valid_from)
		for row in _rows(company, "tax_registrations")
		if row.kind == TAX_NUMBER and row.scope in (VAT, ALL_TAXES) and row.valid_from
	]
	if registered:
		days.append(min(registered))
	began = frappe.db.get_value("Company", company, "date_of_establishment")
	if began:
		days.append(getdate(began))
	latest = max(days)
	return latest if latest.year == year else date(year, 1, 1)


# Legal identity


def legal(company: str) -> dict:
	"""The legal identity of erp_germany.identity.legal_identity."""
	return _function(IDENTITY, "legal_identity")(company)


def legal_form(company: str) -> rules.LegalForm | None:
	"""The legal form as Steuerbote files for it, GmbH or UG; None without one, refused for another."""
	value = cstr(legal(company).get("legal_form")).strip()
	if not value:
		return None
	with identity_errors(company):
		if value not in LEGAL_FORMS:
			raise rules.SettingsError(rules.NOT_A_LEGAL_FORM, value)
	return LEGAL_FORMS[value]


def rechtsform(company: str) -> str | None:
	"""The key of the Rechtsform in KSt 1 line 9 and GewSt 1 A line 14; None without a legal form."""
	form = legal_form(company)
	return None if form is None else rules.rechtsform(form)


def legal_status(company: str, *, disclosure: bool = False) -> str:
	"""The legalStatus of the GCD."""
	form = legal_form(company)
	with identity_errors(company):
		return rules.legal_status(form, disclosure=disclosure)


def texts(company: str) -> dict[str, str | None]:
	"""Gegenstand des Unternehmens, Ort der Geschäftsleitung and Ort des Sitzes as entered, refused where the forms would
	not take them (the character set of ELSTER and the length of their fields)."""
	identity = legal(company)
	found = {fieldname: _text(identity.get(fieldname)) for fieldname in TEXTS}
	with identity_errors(company):
		for fieldname, (label, length) in TEXTS.items():
			rules.elster_text(found[fieldname], _(label), length)
	return found


def register(company: str) -> dict[str, str]:
	"""Registerart, Registernummer and Registergericht of the company and its Sitz."""
	identity = legal(company)
	return {
		"register_type": cstr(identity.get("register_type")).strip(),
		"register_number": cstr(identity.get("register_number")).strip(),
		"register_court": cstr(identity.get("register_court")).strip(),
		"registered_seat": cstr(identity.get("registered_office")).strip(),
	}


def address(company: str) -> rules.Address:
	"""The address for tax returns in the parts ELSTER takes, as the Erklärungen, the E-Bilanz and the Jahresabschluss
	write it."""
	identity = legal(company)
	with identity_errors(company):
		for fieldname, (label, length) in ADDRESS_TEXTS.items():
			rules.elster_text(_text(identity.get(fieldname)), _(label), length)
		country = _text(identity.get("filing_country"))
		if not country and (_text(identity.get("filing_street")) or _text(identity.get("filing_town"))):
			raise rules.SettingsError(ADDRESS_WITHOUT_COUNTRY)
		return rules.Address(
			street=_text(identity.get("filing_street")),
			house_number=_text(identity.get("filing_house_number")),
			house_number_suffix=_text(identity.get("filing_house_number_suffix")),
			supplement=_text(identity.get("filing_address_supplement")),
			postal_code=_text(identity.get("filing_postal_code")),
			city=_text(identity.get("filing_town")),
			country=country or GERMANY,
		)


def directors(company: str) -> list[rules.Director]:
	"""The managing directors of every period, with whether each signs the Jahresabschluss."""
	with identity_errors(company):
		found = [
			rules.Director(
				row=row.row_label,
				name=cstr(row.officer_name).strip(),
				from_date=getdate(row.from_date),
				to_date=_date(row.to_date),
				role=_text(row.get(OFFICER_TITLE)) or DIRECTOR_FUNCTION,
				signs=bool(cint(row.signs_annual_accounts)),
			)
			for row in _officer_rows(company)
			if row.role == MANAGING_DIRECTOR and row.from_date
		]
		rules.check_directors(found)
	return found


def shareholders(company: str) -> list[rules.Shareholder]:
	"""The shareholders of every holding period with their Steuernummer in the 13 digits of ELSTER. The numbers are
	for the KSt 1 alone (§ 139b Abs. 2 AO): never log or show them."""
	label = _("Shareholders")
	with identity_errors(company):
		found = []
		for row in _shareholder_rows(company):
			for fieldname, text_label in (
				("shareholder_name", "Name"),
				("street", "Street"),
				("foreign_tax_id", "Foreign Tax ID"),
			):
				rules.elster_text(
					row.get(fieldname),
					_("{0} in row {1} of {2}").format(_(text_label), row.row_label, label),
					999,
				)
			found.append(
				rules.Shareholder(
					row=row.row_label,
					name=cstr(row.shareholder_name).strip(),
					kind=row.kind,
					nominal_amount=_decimal(row.nominal_amount),
					percent=_decimal(row.percent),
					from_date=getdate(row.from_date),
					to_date=_date(row.to_date),
					tax_number=_shareholder_tax_number(row),
					idnr=_compact(row.tax_id_number),
					wid_nr=_compact(row.economic_id),
					foreign_id=_text(row.foreign_tax_id),
					street=_text(row.street),
					postal_code_and_town=_text(
						" ".join(part for part in (_text(row.postal_code), _text(row.town)) if part)
					),
				)
			)
		rules.check_shareholders(found)
	return found


def establishments(company: str) -> list[rules.Establishment]:
	"""The Betriebsstätten of every period with their Amtlicher Gemeindeschlüssel and Hebenummer."""
	label = _("Establishments")
	with identity_errors(company):
		found = []
		for row in _establishment_rows(company):
			rules.elster_text(
				row.get("municipality"),
				_("{0} in row {1} of {2}").format(_("Municipality"), row.row_label, label),
				999,
			)
			rules.elster_text(
				row.get("trade_tax_number"),
				_("{0} in row {1} of {2}").format(_("Trade Tax Number"), row.row_label, label),
				28,
			)
			found.append(
				rules.Establishment(
					row=row.row_label,
					municipality=cstr(row.municipality).strip(),
					postal_code=cstr(row.postal_code).strip(),
					ags=row.municipality_key,
					from_date=getdate(row.from_date),
					to_date=_date(row.to_date),
					hebenummer=_text(row.trade_tax_number),
				)
			)
		rules.check_establishments(found)
	return found


def _shareholder_tax_number(row) -> str | None:
	"""The 13 digits of a shareholder's Steuernummer; ERP-Germany has checked its form when the company was saved."""
	number = cstr(row.tax_number).strip()
	if not number:
		return None
	elster = elster_tax_number(row.tax_number_state, number)
	if elster is None:
		raise rules.SettingsError(SHAREHOLDER_TAX_NUMBER, row.row_label)
	return elster


# One small function per table that a filing reads over a span of time, each through the range function of
# ERP-Germany; the filings read every row (EVER) and apply the span of their period themselves. The rows come back in
# the order of their first day, which need not be the order of the company's form, so a message names a row by its
# name and first day (row_label), never by a number.
EVER = (date(1900, 1, 1), date(2999, 12, 31))


def _labelled(rows: list[dict], name_field: str) -> list:
	labelled = []
	for row in rows:
		first = row.get("from_date")
		label = f"„{cstr(row.get(name_field)).strip()}“"
		labelled.append(frappe._dict(row, row_label=f"{label} from {getdate(first)}" if first else label))
	return labelled


def _officer_rows(company: str) -> list:
	return _labelled(_function(IDENTITY, "officers_between")(company, *EVER), "officer_name")


def _shareholder_rows(company: str) -> list:
	rows = _function(IDENTITY, "shareholders_between")(company, *EVER, ignore_permissions=True)
	return _labelled(rows, "shareholder_name")


def _establishment_rows(company: str) -> list:
	rows = _function(IDENTITY, "establishments_between")(company, *EVER, ignore_permissions=True)
	return _labelled(rows, "municipality")


def _rows(company: str, table: str) -> list:
	"""The rows of a child table of the company; past permission level 1, for the server code of a filing."""
	if not frappe.db.exists("Company", company):
		raise frappe.DoesNotExistError(_("Company {0} not found").format(company))
	return list(frappe.get_doc("Company", company).get(table) or [])


def _text(value: object) -> str | None:
	return cstr(value).strip() or None


def _compact(value: object) -> str | None:
	return "".join(cstr(value).split()).upper() or None


def _date(value: object) -> date | None:
	return getdate(value) if value else None


def _decimal(value: object) -> Decimal:
	return Decimal(str(flt(value)))
