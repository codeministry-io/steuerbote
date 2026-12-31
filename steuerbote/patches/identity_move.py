"""What the move of steuerbote/identity_upgrade.py writes to a company, decided on plain values without Frappe.

Steuerbote up to 0.16 held parts of a company's legal and tax identity in its VAT Return Settings and Annual Filing
Settings; ERP-Germany holds them now on ERPNext's Company (docs/schnittstellen.md of ERP-Germany, „Woher die Felder
kommen“). plan() takes what the old fields hold and what the company holds already and gives the fields and rows to
write and the notes for the operator:

- A field of the company is written only while it is empty; one that holds another value keeps it, as a conflict.
- A table of the company gets rows only while it has none of their kind; rows of their kind that say something else
  are a conflict, and nothing is added.
- The Steuernummer of the VAT Return Settings goes under all taxes, unless the Annual Filing Settings hold another one
  for Körperschaft- and Gewerbesteuer: then one row for the Umsatzsteuer and one for the income taxes, in the
  Bundesland of the VAT Return Settings. The old fields had no validity, so each registration is valid from the
  company's date of establishment (or of incorporation), else from 1 January of the first year Steuerbote holds
  anything of the company: a derived value, which a note names.
- The tax regime gets a row per calendar year only where the old data says all of it. The small-business status
  comes from the row of the year in the Annual Filing Years; a year without one gets no row, so the regime stays
  unknown, and a note lists the year as to be recorded. The Dauerfristverlängerung comes from the row of the year of
  the VAT Return Settings; without one it is none, as 0.16 read a missing row, unless an earlier row had it, which
  0.16 itself called not recorded: then the year is to be recorded as well. The taxation comes from the row of the
  year in the table VAT Return Taxation Year (Soll or Ist, § 20 UStG), which only a site has whose VAT Return Settings
  held it per year; a year without a row was taxed by agreed consideration. A year bei Ist that gets no row for want
  of another value is named as such; one whose rows contradict each other gets none, and one the company taxes
  otherwise is a conflict. Each value that does not stand in an old row, a Dauerfristverlängerung read from a missing row
  or the taxation of a company without VAT Return Settings, is derived, and a note says so. The year of the
  establishment starts on its day; a year before it gets no row.
- The rows are closed calendar years, so a note names the first day after them without a regime, or the first day of
  the company where nothing is recorded, and what to enter: a row without an end date, which holds until it is
  changed. Nothing is assumed for those days.

A note names the company field or table and the year, never a value: Steuernummern and identification numbers stay
out of the output of bench migrate and the Error Log.
"""

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date

Row = Mapping[str, object]

TAX_NUMBER = "Tax Number"
ECONOMIC_ID = "Economic ID"
VAT_ID = "VAT ID"
ALL_TAXES = "All Taxes"
VAT = "VAT"
INCOME_AND_TRADE_TAXES = "Income and Trade Taxes"
AGREED_CONSIDERATION = "Agreed Consideration"
RECEIVED_CONSIDERATION = "Received Consideration"
TAXATIONS = {"Soll": AGREED_CONSIDERATION, "Ist": RECEIVED_CONSIDERATION}
MANAGING_DIRECTOR = "Managing Director"
NATURAL_PERSON = "Natural Person"
SOLE_REPRESENTATION = "Sole Representation"
LEGAL_FORMS = {"GmbH": "GmbH", "UG": "UG (haftungsbeschränkt)"}

# Old field of the Annual Filing Settings -> field of the company.
ANNUAL_FIELDS = {
	"business_purpose": "business_purpose",
	"management_seat": "place_of_management",
	"registered_seat": "registered_office",
	"register_type": "register_type",
	"register_number": "register_number",
	"register_court": "register_court",
	"street": "filing_street",
	"house_number": "filing_house_number",
	"house_number_suffix": "filing_house_number_suffix",
	"address_supplement": "filing_address_supplement",
	"postal_code": "filing_postal_code",
	"city": "filing_town",
	"country": "filing_country",
}

CONFLICT = "conflict"
VAT_ID_KEPT = "vat id kept"
TO_RECORD = "to record"
RECEIVED_TO_RECORD = "received consideration to record"
CONTRADICTORY_TAXATION = "contradictory taxation"
OPEN_FROM = "open from"
OPEN_BEFORE_FIRST = "open before the first row"
DERIVED = "derived"
NOT_AN_OPTION = "not an option"
BEFORE_ESTABLISHMENT = "before the date of establishment"


@dataclass(frozen=True)
class Note:
	"""What the operator learns: a conflict that kept the value of the company, a year of the tax regime to be recorded
	by hand, a value derived rather than copied, or a value the company's field does not offer. ``target`` is the field
	or table of the company, ``year`` the year of a tax regime, ``detail`` what is missing or how a value was derived."""

	kind: str
	target: str
	year: int | None = None
	detail: str = ""
	day: date | None = None

	def text(self, company: str) -> str:
		year = f" ({self.year})" if self.year is not None else ""
		if self.kind == CONFLICT:
			return f"{company}: {self.target}{year} holds other values than Steuerbote held; the company keeps its own."
		if self.kind == TO_RECORD:
			return (
				f"{company}: {self.target}{year} to be recorded on the company: Steuerbote held no {self.detail} for the "
				"year, so its regime stays unknown and each filing of the year says so."
			)
		if self.kind == RECEIVED_TO_RECORD:
			return (
				f"{company}: Steuerbote taxed the year of {self.target}{year} by the consideration received (Ist-Versteuerung, "
				f"§ 20 UStG). Choose {RECEIVED_CONSIDERATION} in the row to be recorded, which the form does not preset."
			)
		if self.kind == CONTRADICTORY_TAXATION:
			return (
				f"{company}: {self.target}{year} to be recorded on the company: the VAT Return Settings held no single "
				"taxation for the year, Soll or Ist, so Steuerbote writes none. The permission of the Finanzamt (§ 20 "
				"UStG) says which one holds."
			)
		if self.kind == OPEN_FROM:
			return (
				f"{company}: no tax regime is recorded from {self.day} on, so each filing from that day on says its "
				f"regime is unknown. Enter on the tab Legal and Tax one row of the tax regime from {self.day} without an "
				"end date, with the Kleinunternehmer status, the taxation and the Dauerfristverlängerung as they are: a "
				"row without an end date holds until it is changed."
			)
		if self.kind == OPEN_BEFORE_FIRST:
			return (
				f"{company}: no tax regime is recorded from {self.day} on, and the company holds no date of "
				"establishment, so Steuerbote cannot tell whether it existed then. Enter the date of establishment on "
				f"the company, or a row of the tax regime from {self.day} if the company existed then."
			)
		if self.kind == DERIVED:
			return f"{company}: {self.target}{year} derived, not copied: {self.detail}."
		if self.kind == BEFORE_ESTABLISHMENT:
			return (
				f"{company}: the old data begins in {self.year}, before the date of establishment of the company, so the "
				"move writes no tax regime and no registration for the years before it, and their filings refuse. Check "
				"the date of establishment (or of incorporation) on the company."
			)
		if self.kind == VAT_ID_KEPT:
			return (
				f"{company}: the own USt-IdNr. Steuerbote held differs from the field tax_id of the company. Until "
				"ERP-Germany has a VAT-ID registration of its own, the Zusammenfassende Meldung and the confirmations of "
				"USt-IdNrn. use only tax_id; the number Steuerbote held stays in the database column ust_idnr of the VAT "
				"Return Settings."
			)
		return f"{company}: {self.target} does not offer the value Steuerbote held; enter it on the company by hand."


@dataclass(frozen=True)
class Old:
	"""What the old fields of Steuerbote hold for one company; ``vat`` and ``annual`` are None without the document."""

	vat: Row | None = None
	annual: Row | None = None
	years: Sequence[Row] = ()
	prepayments: Sequence[Row] = ()
	taxations: Sequence[Row] = ()
	"""The taxation per calendar year, Soll or Ist, of a site whose VAT Return Settings held it."""
	directors: Sequence[Row] = ()
	shareholders: Sequence[Row] = ()
	establishments: Sequence[Row] = ()
	first_day: date = date(2000, 1, 1)
	established: date | None = None
	"""The company's date of establishment, where ERPNext holds one."""
	filing_years: Sequence[int] = ()
	"""The years of the company's Voranmeldungen, Zusammenfassende Meldungen, Dauerfristverlängerungen and rules of
	the Voranmeldungszeitraum: years whose regime the filings need."""
	income_state: str | None = None
	"""The Bundesland of the Steuernummer for KSt and GewSt where the VAT Return Settings name none, derived from its
	13-digit form."""


@dataclass(frozen=True)
class Target:
	"""What the company holds already: its fields and the rows of its tables."""

	fields: Mapping[str, object] = field(default_factory=dict)
	tables: Mapping[str, Sequence[Row]] = field(default_factory=dict)
	register_courts: tuple[str, ...] | None = None
	"""The options of register_court where it is a select, None where it is text."""
	vat_id_registration: bool = False
	"""Whether the tax registrations of ERP-Germany offer the kind VAT ID, the own USt-IdNr. ahead of tax_id."""
	derived_marker_tables: frozenset[str] = frozenset()
	"""The tables whose rows ERP-Germany marks as having a derived first day (FIRST_DAY_DERIVED), as describe() lists
	them under row_fields."""


@dataclass
class Plan:
	fields: dict[str, object] = field(default_factory=dict)
	rows: dict[str, list[dict[str, object]]] = field(default_factory=dict)
	notes: list[Note] = field(default_factory=list)

	@property
	def empty(self) -> bool:
		return not self.fields and not self.rows


def first_day(years: Iterable[int | None], creation_year: int, established: date | None = None) -> date:
	"""The derived first day of the rows the move writes, by the rule every app's data move follows: the company's Date
	of Establishment (or of incorporation) where set, also when it is earlier than anything Steuerbote holds; else
	1 January of the first year Steuerbote holds anything of the company, else of the year the company was made. Never
	the day of the migration."""
	if established is not None:
		return established
	found = [year for year in years if year]
	return date(min(found) if found else creation_year, 1, 1)


def split_town(text: object) -> tuple[str, str]:
	"""Postal code and town from „12345 Musterstadt“; all of it is the town where it does not start with digits."""
	value = " ".join(_text(text).split())
	code, _, town = value.partition(" ")
	if code.isdigit() and town:
		return code, town
	return "", value


def plan(old: Old, target: Target) -> Plan:
	result = Plan()
	_fields(old, target, result)
	_registrations(old, target, result)
	_regimes(old, target, result)
	_people(old, target, result)
	_mark_derived(old, target, result)
	return result


# ERP-Germany's mark on a row whose first day a move derived, until a person confirms it.
FIRST_DAY_DERIVED = "first_day_derived"


def _mark_derived(old: Old, target: Target, result: Plan) -> None:
	"""The registrations the move writes start on the derived first day (first_day), and the row of the tax regime of
	the founding year on the date of establishment, where 0.16 held only a status for the calendar year: both carry
	ERP-Germany's mark where its table offers it. The other rows carry what 0.16 held: officers, shareholders and
	Betriebsstätten their own first days, the tax regime the calendar years it stated."""
	if "tax_registrations" in target.derived_marker_tables:
		for row in result.rows.get("tax_registrations", ()):
			row[FIRST_DAY_DERIVED] = 1
	if "tax_regimes" in target.derived_marker_tables and old.established is not None:
		for row in result.rows.get("tax_regimes", ()):
			if row["from_date"] == old.established and (old.established.month, old.established.day) != (1, 1):
				row[FIRST_DAY_DERIVED] = 1


def _text(value: object) -> str:
	return "" if value is None else str(value).strip()


def _compact(value: object) -> str:
	return "".join(_text(value).split()).upper()


def _set(result: Plan, target: Target, fieldname: str, value: object) -> None:
	value = _text(value)
	if not value:
		return
	present = _text(target.fields.get(fieldname))
	if not present:
		result.fields[fieldname] = value
	elif present != value:
		result.notes.append(Note(CONFLICT, fieldname))


def _fields(old: Old, target: Target, result: Plan) -> None:
	if old.annual is not None:
		form = _text(old.annual.get("legal_form"))
		_set(result, target, "legal_form", LEGAL_FORMS.get(form, form))
		for source, fieldname in ANNUAL_FIELDS.items():
			value = old.annual.get(source)
			courts = target.register_courts
			if (
				fieldname == "register_court"
				and courts is not None
				and _text(value)
				and _text(value) not in courts
			):
				if _text(value) != _text(target.fields.get(fieldname)):
					result.notes.append(Note(NOT_AN_OPTION, fieldname))
				continue
			_set(result, target, fieldname, value)
	if old.vat is not None:
		_own_vat_id(old, target, result)


def looks_like_vat_id(value: object) -> bool:
	"""ERP-Germany's form of a VAT ID of any state (identity_rules.looks_like_vat_id): two letters, then two to thirteen
	letters or digits with at least one digit. A Steuernummer typed into tax_id does not have it."""
	compact = _compact(value)
	return bool(re.fullmatch(r"[A-Z]{2}[0-9A-Z+*]{2,13}", compact)) and any(
		char.isdigit() for char in compact
	)


def _own_vat_id(old: Old, target: Target, result: Plan) -> None:
	"""The own USt-IdNr. entered in 0.16. Where ERP-Germany has VAT ID registrations, it becomes one, valid from the
	derived first day, unless the company has one already; a VAT ID of another number in tax_id, which ERP-Germany
	would refuse beside such a row, is a conflict instead, and the number stays readable for vat_id_in_doubt. Without
	VAT ID registrations it goes into an empty tax_id."""
	vat_id = _compact(old.vat.get("ust_idnr"))
	present = _compact(target.fields.get("tax_id"))
	if not vat_id or present == vat_id:
		return
	if not target.vat_id_registration:
		if not present:
			result.fields["tax_id"] = vat_id
		else:
			result.notes.append(Note(VAT_ID_KEPT, "tax_id"))
		return
	rows = target.tables.get("tax_registrations") or ()
	held = {_compact(row.get("number")) for row in rows if row.get("kind") == VAT_ID}
	if held:
		if vat_id not in held:
			result.notes.append(Note(CONFLICT, "tax_registrations"))
		return
	if looks_like_vat_id(present):
		result.notes.append(Note(CONFLICT, "tax_id"))
		return
	result.rows.setdefault("tax_registrations", []).append(
		{"kind": VAT_ID, "number": vat_id, "valid_from": old.first_day}
	)
	_derive_valid_from(result)


def _derive_valid_from(result) -> None:
	"""Note once that the first day of the written registrations is derived."""
	note = Note(DERIVED, "tax_registrations", detail=VALID_FROM)
	if note not in result.notes:
		result.notes.append(note)


def _registration(scope: str, state: object, number: object, office: object, day: date) -> dict[str, object]:
	return {
		"kind": TAX_NUMBER,
		"scope": scope,
		"state": _text(state),
		"number": _text(number),
		"tax_office": _text(office),
		"valid_from": day,
	}


def _registrations(old: Old, target: Target, result: Plan) -> None:
	vat, annual = old.vat or {}, old.annual or {}
	wanted: list[dict[str, object]] = []
	state, elster = vat.get("state"), _compact(vat.get("elster_tax_number"))
	income = _compact(annual.get("elster_income_tax_number"))
	if not _text(vat.get("tax_number")) and income and _text(annual.get("income_tax_number")):
		income_state = _text(state) or _text(old.income_state)
		wanted.append(
			_registration(
				INCOME_AND_TRADE_TAXES, income_state, annual.get("income_tax_number"), "", old.first_day
			)
		)
		if not _text(state):
			result.notes.append(Note(DERIVED, "tax_registrations", detail=STATE_FROM_ELSTER))
	elif _text(vat.get("tax_number")):
		if income and income != elster:
			wanted.append(
				_registration(VAT, state, vat.get("tax_number"), vat.get("tax_office"), old.first_day)
			)
			wanted.append(
				_registration(
					INCOME_AND_TRADE_TAXES, state, annual.get("income_tax_number"), "", old.first_day
				)
			)
		else:
			wanted.append(
				_registration(ALL_TAXES, state, vat.get("tax_number"), vat.get("tax_office"), old.first_day)
			)
	present = list(target.tables.get("tax_registrations") or ())
	numbers = {
		(_text(row.get("scope")) or ALL_TAXES, _compact(row.get("elster_number")))
		for row in present
		if row.get("kind") == TAX_NUMBER
	}
	if wanted:
		if not numbers:
			result.rows.setdefault("tax_registrations", []).extend(wanted)
			_derive_valid_from(result)
		else:
			expected = {(row["scope"], _registration_elster(row, vat, annual)) for row in wanted}
			if not expected <= numbers:
				result.notes.append(Note(CONFLICT, "tax_registrations"))
	wid_nr = _compact(vat.get("wid_nr"))
	if wid_nr:
		ids = {_compact(row.get("number")) for row in present if row.get("kind") == ECONOMIC_ID}
		if not ids:
			result.rows.setdefault("tax_registrations", []).append(
				{"kind": ECONOMIC_ID, "number": wid_nr, "valid_from": old.first_day}
			)
			_derive_valid_from(result)
		elif wid_nr not in ids:
			result.notes.append(Note(CONFLICT, "tax_registrations"))


def _registration_elster(row: Row, vat: Row, annual: Row) -> str:
	if row["scope"] == INCOME_AND_TRADE_TAXES:
		return _compact(annual.get("elster_income_tax_number"))
	return _compact(vat.get("elster_tax_number"))


VALID_FROM = (
	"valid from the date of establishment of the company, else its date of incorporation, or without either from "
	"1 January of the first year Steuerbote holds anything of it"
)
STATE_FROM_ELSTER = "the Bundesland of the Steuernummer for KSt and GewSt from its 13-digit form"
EXTENSION_FROM_NO_ROW = "no Dauerfristverlängerung, since Steuerbote held no row of it for the year"
TAXATION_WITHOUT_SETTINGS = (
	"taxation by agreed consideration, the only one Steuerbote knew, without VAT Return Settings"
)
SMALL_BUSINESS_ROW = "row of the Kleinunternehmer status"
EXTENSION_ROW = "row of the Dauerfristverlängerung after a year with it"


def _regimes(old: Old, target: Target, result: Plan) -> None:
	_regime_rows(old, target, result)
	_open_from(
		old, list(target.tables.get("tax_regimes") or ()) or result.rows.get("tax_regimes", []), result
	)


def _regime_rows(old: Old, target: Target, result: Plan) -> None:
	small = {int(row["year"]): bool(row.get("kleinunternehmer")) for row in old.years if row.get("year")}
	extended = {
		int(row["year"]): bool(row.get("dauerfristverlaengerung"))
		for row in old.prepayments
		if row.get("year")
	}
	taxations = _taxations(old)
	present = list(target.tables.get("tax_regimes") or ())
	wanted: dict[int, dict[str, object]] = {}
	established = old.established
	years = sorted(
		set(small) | set(extended) | set(taxations) | {int(found) for found in old.filing_years if found}
	)
	before = [year for year in years if established is not None and year < established.year]
	if before:
		result.notes.append(Note(BEFORE_ESTABLISHMENT, "tax_regimes", before[0]))
	for year in years:
		if year in before:
			continue
		if year in taxations and taxations[year] is None:
			result.notes.append(Note(CONTRADICTORY_TAXATION, "tax_regimes", year))
			continue
		if year not in small:
			result.notes.append(Note(TO_RECORD, "tax_regimes", year, SMALL_BUSINESS_ROW))
			_keep_the_taxation(year, taxations.get(year), present, result)
			continue
		if year not in extended and _carried(extended, year):
			result.notes.append(Note(TO_RECORD, "tax_regimes", year, EXTENSION_ROW))
			_keep_the_taxation(year, taxations.get(year), present, result)
			continue
		start = date(year, 1, 1)
		wanted[year] = {
			"from_date": established if established is not None and established > start else start,
			"to_date": date(year, 12, 31),
			"small_business": int(small[year]),
			"vat_taxation": taxations.get(year, AGREED_CONSIDERATION),
			"permanent_extension": int(extended.get(year, False)),
		}
	if not wanted:
		return
	if not present:
		result.rows["tax_regimes"] = list(wanted.values())
		for year in wanted:
			if year not in extended:
				result.notes.append(Note(DERIVED, "tax_regimes", year, EXTENSION_FROM_NO_ROW))
			if old.vat is None:
				result.notes.append(Note(DERIVED, "tax_regimes", year, TAXATION_WITHOUT_SETTINGS))
		return
	for year, row in wanted.items():
		covering = next((found for found in present if _covers(found, date(year, 1, 1))), None)
		if (
			covering is None
			or any(
				_regime_value(covering, key) != row[key]
				for key in ("small_business", "vat_taxation", "permanent_extension")
			)
			or (year in taxations and _taxed_otherwise(present, year, taxations[year]))
		):
			result.notes.append(Note(CONFLICT, "tax_regimes", year))


def _taxations(old: Old) -> dict[int, str | None]:
	"""The taxation of ERP-Germany per year the VAT Return Settings held one for; None where their rows contradict each
	other or name none."""
	held: dict[int, set[str | None]] = {}
	for row in old.taxations:
		if row.get("year"):
			held.setdefault(int(row["year"]), set()).add(TAXATIONS.get(_text(row.get("taxation"))))
	return {year: next(iter(found)) if len(found) == 1 else None for year, found in held.items()}


def _keep_the_taxation(year: int, taxation: str | None, present: Sequence[Row], result: Plan) -> None:
	"""The notes on the taxation Steuerbote held for a year that gets no row: a conflict where the company taxes it
	otherwise, else, where the company has no row for the year, that it is one bei Ist."""
	if taxation is None:
		return
	if _taxed_otherwise(present, year, taxation):
		result.notes.append(Note(CONFLICT, "tax_regimes", year))
	elif taxation == RECEIVED_CONSIDERATION and not _of_the_year(present, year):
		result.notes.append(Note(RECEIVED_TO_RECORD, "tax_regimes", year))


def _taxed_otherwise(present: Sequence[Row], year: int, taxation: str | None) -> bool:
	return any(_regime_value(row, "vat_taxation") != taxation for row in _of_the_year(present, year))


def _of_the_year(rows: Sequence[Row], year: int) -> list[Row]:
	"""The rows of the tax regime that hold on any day of the year."""
	found = []
	for row in rows:
		first, last = _day(row.get("from_date")), _day(row.get("to_date"))
		if first is not None and first.year <= year and (last is None or last.year >= year):
			found.append(row)
	return found


def _open_from(old: Old, rows: Sequence[Row], result: Plan) -> None:
	"""The note on the first day without a regime after the rows, or from the first day of a company with filings and
	none."""
	if not rows:
		if old.filing_years:
			kind = OPEN_FROM
			if old.established is None and (old.first_day.month, old.first_day.day) == (1, 1):
				kind = OPEN_BEFORE_FIRST
			result.notes.append(Note(kind, "tax_regimes", day=old.first_day))
		return
	starts = [day for day in (_day(row.get("from_date")) for row in rows) if day is not None]
	first = min(starts, default=None)
	if old.established is None and first is not None and (first.month, first.day) != (1, 1):
		result.notes.append(Note(OPEN_BEFORE_FIRST, "tax_regimes", day=date(first.year, 1, 1)))
	ends = [_day(row.get("to_date")) for row in rows]
	if any(end is None for end in ends):
		return
	result.notes.append(Note(OPEN_FROM, "tax_regimes", day=date.fromordinal(max(ends).toordinal() + 1)))


def _carried(extended: dict[int, bool], year: int) -> bool:
	"""Whether the latest earlier row of the Dauerfristverlängerung had it, which 0.16 did not take as ended."""
	earlier = [found for found in extended if found < year]
	return bool(earlier) and extended[max(earlier)]


def _day(value: object) -> date | None:
	if not value:
		return None
	if isinstance(value, date):
		return value
	return date.fromisoformat(str(value)[:10])


def _covers(row: Row, day: date) -> bool:
	first, last = _day(row.get("from_date")), _day(row.get("to_date"))
	return first is not None and first <= day and (last is None or day <= last)


def _regime_value(row: Row, key: str) -> object:
	if key == "vat_taxation":
		return _text(row.get(key)) or AGREED_CONSIDERATION
	return int(bool(row.get(key)))


def _people(old: Old, target: Target, result: Plan) -> None:
	directors = [
		{
			"officer_name": _text(row.get("director_name")),
			"officer_kind": NATURAL_PERSON,
			"role": MANAGING_DIRECTOR,
			"representation": SOLE_REPRESENTATION,
			"is_shareholder": int(bool(row.get("is_shareholder"))),
			"signs_annual_accounts": int(bool(row.get("signs"))),
			"from_date": _day(row.get("from_date")),
			"to_date": _day(row.get("to_date")),
		}
		for row in old.directors
	]
	_table(result, target, "officers", directors, ("officer_name", "from_date"))
	shareholders = []
	for row in old.shareholders:
		postal_code, town = split_town(row.get("postal_code_and_town"))
		shareholders.append(
			{
				"shareholder_name": _text(row.get("shareholder_name")),
				"kind": _text(row.get("kind")),
				"percent": row.get("percent"),
				"nominal_amount": row.get("nominal_amount"),
				"from_date": _day(row.get("from_date")),
				"to_date": _day(row.get("to_date")),
				"street": _text(row.get("street")),
				"postal_code": postal_code,
				"town": town,
				"tax_number_state": _text(row.get("tax_number_state")),
				"tax_number": _text(row.get("tax_number")),
				"tax_id_number": _text(row.get("idnr")),
				"economic_id": _text(row.get("wid_nr")),
				"foreign_tax_id": _text(row.get("foreign_id")),
			}
		)
	_table(result, target, "shareholders", shareholders, ("shareholder_name", "from_date"))
	establishments = [
		{
			"municipality": _text(row.get("municipality")),
			"postal_code": _text(row.get("postal_code")),
			"municipality_key": _compact(row.get("ags")),
			"trade_tax_number": _text(row.get("hebenummer")),
			"from_date": _day(row.get("from_date")),
			"to_date": _day(row.get("to_date")),
		}
		for row in old.establishments
	]
	_table(result, target, "establishments", establishments, ("municipality_key", "from_date"))


def _key(row: Row, names: tuple[str, ...]) -> tuple:
	return tuple(_day(row.get(name)) if name.endswith("_date") else _compact(row.get(name)) for name in names)


def _table(
	result: Plan, target: Target, table: str, wanted: list[dict[str, object]], names: tuple[str, ...]
) -> None:
	if not wanted:
		return
	present = list(target.tables.get(table) or ())
	if not present:
		result.rows[table] = wanted
	elif {_key(row, names) for row in wanted} != {_key(row, names) for row in present}:
		result.notes.append(Note(CONFLICT, table))


def ordered(notes: Iterable[Note]) -> list[Note]:
	"""The notes with the years to be recorded first, which the operator must act on before the filings of those years
	go out."""
	notes = list(notes)
	first = (TO_RECORD, OPEN_FROM, OPEN_BEFORE_FIRST)
	return [note for kind in first for note in notes if note.kind == kind] + [
		note for note in notes if note.kind not in first
	]


# What a blocking finding of erp_germany.tax_ids.validate means, without the number, for the output of the move.
REFUSALS = {
	"tax_number.needs_state": "a Steuernummer in the form of the notice without its Bundesland",
	"tax_number.not_of_state": "a Steuernummer that does not fit its Bundesland",
	"tax_number.form": "a value that is no Steuernummer",
	"tax_number.without_tax_office": "a Bavarian Steuernummer without the number of its tax office",
	"tax_number.district": "a Steuernummer with a district that is not allowed",
	"tax_number.personal_number": "a Steuernummer with a personal number that is not allowed",
	"tax_id_number.form": "a value that is no steuerliche Identifikationsnummer",
	"economic_id.form": "a value that is no Wirtschafts-Identifikationsnummer",
	"foreign_vat_id.country": "a foreign VAT ID without its country",
	"foreign_vat_id.form": "a foreign VAT ID that does not fit its country",
	"municipality_key.form": "an Amtlicher Gemeindeschlüssel without eight digits",
	"vat_id.form": "an own USt-IdNr. that is not DE and nine digits",
}


def row_label(table: str, row: Row) -> str:
	"""A row by what it is, not by a number, which the company's form may show in another order: its kind and its
	validity. Never a number or a name it holds, since the sentence is stored and the rows lie on permission level 1."""
	if table == "tax_registrations":
		scope, day = _text(row.get("scope")), _day(row.get("valid_from"))
		return (
			f"{_text(row.get('kind'))}{f' ({scope})' if scope else ''}{f' valid from {day}' if day else ''}"
		)
	what = (_text(row.get("kind")) or "Shareholder") if table == "shareholders" else "Betriebsstätte"
	day = _day(row.get("from_date"))
	return f"{what}{f' from {day}' if day else ''}"


def refusal(company: str, table: str, row: str | None, code: str) -> str:
	"""A sentence for a value ERP-Germany refuses, naming the company, the table and the row (row_label), never the
	value."""
	where = f"the row {row} of {table}" if row is not None else table
	what = REFUSALS.get(code, f"a value it refuses ({code})")
	return f"{company}: ERP-Germany refuses {what} in {where}; enter it on the tab Legal and Tax of the company by hand."
