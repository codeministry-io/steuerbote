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
  Bundesland of the VAT Return Settings. The old fields had no validity, so each registration is valid from 1 January
  of the first year Steuerbote holds anything of the company: a derived value, which a note names.
- The tax regime gets a row per calendar year only where the old data says all of it. The small-business status
  comes from the row of the year in the Annual Filing Years; a year without one gets no row, so the regime stays
  unknown, and a note lists the year as to be recorded. The Dauerfristverlängerung comes from the row of the year of
  the VAT Return Settings; without one it is none, as 0.16 read a missing row, unless an earlier row had it, which
  0.16 itself called not recorded: then the year is to be recorded as well. Taxation by agreed consideration is the
  only one 0.16 knew. Each value that does not stand in an old row, a Dauerfristverlängerung read from a missing row
  or the taxation of a company without VAT Return Settings, is derived, and a note says so.

A note names the company field or table and the year, never a value: Steuernummern and identification numbers stay
out of the output of bench migrate and the Error Log.
"""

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
DERIVED = "derived"
NOT_AN_OPTION = "not an option"


@dataclass(frozen=True)
class Note:
	"""What the operator learns: a conflict that kept the value of the company, a year of the tax regime to be recorded
	by hand, a value derived rather than copied, or a value the company's field does not offer. ``target`` is the field
	or table of the company, ``year`` the year of a tax regime, ``detail`` what is missing or how a value was derived."""

	kind: str
	target: str
	year: int | None = None
	detail: str = ""

	def text(self, company: str) -> str:
		year = f" ({self.year})" if self.year is not None else ""
		if self.kind == CONFLICT:
			return f"{company}: {self.target}{year} holds other values than Steuerbote held; the company keeps its own."
		if self.kind == TO_RECORD:
			return (
				f"{company}: {self.target}{year} to be recorded on the company: Steuerbote held no {self.detail} for the "
				"year, so its regime stays unknown and each filing of the year says so."
			)
		if self.kind == DERIVED:
			return f"{company}: {self.target}{year} derived, not copied: {self.detail}."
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
	directors: Sequence[Row] = ()
	shareholders: Sequence[Row] = ()
	establishments: Sequence[Row] = ()
	first_day: date = date(2000, 1, 1)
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


@dataclass
class Plan:
	fields: dict[str, object] = field(default_factory=dict)
	rows: dict[str, list[dict[str, object]]] = field(default_factory=dict)
	notes: list[Note] = field(default_factory=list)

	@property
	def empty(self) -> bool:
		return not self.fields and not self.rows


def first_day(years: Iterable[int | None], creation_year: int) -> date:
	"""1 January of the first year Steuerbote holds anything of the company, else of the year the company was made."""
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
	return result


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
		vat_id = _compact(old.vat.get("ust_idnr"))
		present = _compact(target.fields.get("tax_id"))
		if vat_id and not present:
			result.fields["tax_id"] = vat_id
		elif vat_id and present != vat_id:
			if not target.vat_id_registration:
				result.notes.append(Note(VAT_ID_KEPT, "tax_id"))
				return
			rows = target.tables.get("tax_registrations") or ()
			held = {_compact(row.get("number")) for row in rows if row.get("kind") == VAT_ID}
			if not held:
				result.rows.setdefault("tax_registrations", []).append(
					{"kind": VAT_ID, "number": vat_id, "valid_from": old.first_day}
				)
			elif vat_id not in held:
				result.notes.append(Note(CONFLICT, "tax_registrations"))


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
			result.notes.append(Note(DERIVED, "tax_registrations", detail=VALID_FROM))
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
			note = Note(DERIVED, "tax_registrations", detail=VALID_FROM)
			if note not in result.notes:
				result.notes.append(note)
		elif wid_nr not in ids:
			result.notes.append(Note(CONFLICT, "tax_registrations"))


def _registration_elster(row: Row, vat: Row, annual: Row) -> str:
	if row["scope"] == INCOME_AND_TRADE_TAXES:
		return _compact(annual.get("elster_income_tax_number"))
	return _compact(vat.get("elster_tax_number"))


VALID_FROM = "valid from 1 January of the first year Steuerbote holds anything of the company"
STATE_FROM_ELSTER = "the Bundesland of the Steuernummer for KSt and GewSt from its 13-digit form"
EXTENSION_FROM_NO_ROW = "no Dauerfristverlängerung, since Steuerbote held no row of it for the year"
TAXATION_WITHOUT_SETTINGS = (
	"taxation by agreed consideration, the only one Steuerbote knew, without VAT Return Settings"
)
SMALL_BUSINESS_ROW = "row of the Kleinunternehmer status"
EXTENSION_ROW = "row of the Dauerfristverlängerung after a year with it"


def _regimes(old: Old, target: Target, result: Plan) -> None:
	small = {int(row["year"]): bool(row.get("kleinunternehmer")) for row in old.years if row.get("year")}
	extended = {
		int(row["year"]): bool(row.get("dauerfristverlaengerung"))
		for row in old.prepayments
		if row.get("year")
	}
	wanted: dict[int, dict[str, object]] = {}
	for year in sorted(set(small) | set(extended) | {int(found) for found in old.filing_years if found}):
		if year not in small:
			result.notes.append(Note(TO_RECORD, "tax_regimes", year, SMALL_BUSINESS_ROW))
			continue
		if year not in extended and _carried(extended, year):
			result.notes.append(Note(TO_RECORD, "tax_regimes", year, EXTENSION_ROW))
			continue
		wanted[year] = {
			"from_date": date(year, 1, 1),
			"to_date": date(year, 12, 31),
			"small_business": int(small[year]),
			"vat_taxation": AGREED_CONSIDERATION,
			"permanent_extension": int(extended.get(year, False)),
		}
	if not wanted:
		return
	present = list(target.tables.get("tax_regimes") or ())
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
		if covering is None or any(
			_regime_value(covering, key) != row[key]
			for key in ("small_business", "vat_taxation", "permanent_extension")
		):
			result.notes.append(Note(CONFLICT, "tax_regimes", year))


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
	return [note for note in notes if note.kind == TO_RECORD] + [
		note for note in notes if note.kind != TO_RECORD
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


def refusal(company: str, table: str, row: int | None, code: str) -> str:
	"""A sentence for a value ERP-Germany refuses, naming the company, the table and the row, never the value."""
	where = f"row {row} of {table}" if row is not None else table
	what = REFUSALS.get(code, f"a value it refuses ({code})")
	return f"{company}: ERP-Germany refuses {what} in {where}; enter it on the tab Legal and Tax of the company by hand."
