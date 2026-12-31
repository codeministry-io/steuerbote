"""What the move of steuerbote/identity_upgrade.py writes, decided without a site. Every number is invented."""

from datetime import date
from unittest import TestCase

from steuerbote.patches import identity_move as move
from steuerbote.patches.identity_move import (
	CONFLICT,
	CONTRADICTORY_TAXATION,
	DERIVED,
	NOT_AN_OPTION,
	OPEN_BEFORE_FIRST,
	OPEN_FROM,
	RECEIVED_TO_RECORD,
	TO_RECORD,
	VAT_ID_KEPT,
	Note,
	Old,
	Target,
	plan,
)

DAY = date(2026, 1, 1)
VAT = {
	"state": "Bayern",
	"tax_number": "123/456/78901",
	"elster_tax_number": "9123045678901",
	"tax_office": "Musterstadt",
	"wid_nr": "de 123456788-00001",
	"ust_idnr": "DE123456788",
}
ANNUAL = {
	"legal_form": "UG",
	"business_purpose": "IT-Beratung",
	"management_seat": "Musterstadt",
	"registered_seat": "Musterstadt",
	"register_court": "Amtsgericht Musterstadt",
	"register_type": "HRB",
	"register_number": "99905",
	"street": "Musterweg",
	"house_number": "12",
	"house_number_suffix": "a",
	"address_supplement": "",
	"postal_code": "12345",
	"city": "Musterstadt",
	"country": "Germany",
	"income_tax_number": "",
	"elster_income_tax_number": "",
}
DIRECTOR = {
	"director_name": "Erika Beispiel",
	"role": "Geschäftsführerin",
	"from_date": "2020-01-01",
	"signs": 1,
}
SHAREHOLDER = {
	"shareholder_name": "Max Mustermann",
	"kind": "Natural Person",
	"percent": 100,
	"nominal_amount": 25000,
	"from_date": "2020-01-01",
	"street": "Musterstraße 2",
	"postal_code_and_town": "12345 Musterstadt",
	"idnr": "02476291358",
	"wid_nr": "",
}
ESTABLISHMENT = {
	"municipality": "Musterstadt",
	"postal_code": "12345",
	"ags": "09 999 999",
	"from_date": "2020-01-01",
}


def old(**values) -> Old:
	return Old(**{"vat": VAT, "annual": ANNUAL, "first_day": DAY, **values})


VALID_FROM_DERIVED = Note(DERIVED, "tax_registrations", detail=move.VALID_FROM)


class FieldsTest(TestCase):
	def test_writes_the_legal_identity_and_the_address_to_empty_fields(self):
		found = plan(old(), Target())
		self.assertEqual(found.fields["legal_form"], "UG (haftungsbeschränkt)")
		self.assertEqual(found.fields["place_of_management"], "Musterstadt")
		self.assertEqual(found.fields["registered_office"], "Musterstadt")
		self.assertEqual(found.fields["filing_house_number_suffix"], "a")
		self.assertEqual(found.fields["filing_town"], "Musterstadt")
		self.assertEqual(found.fields["filing_country"], "Germany")
		self.assertEqual(found.fields["tax_id"], "DE123456788")
		self.assertNotIn("filing_address_supplement", found.fields)
		self.assertEqual(found.notes, [VALID_FROM_DERIVED])

	def test_keeps_what_the_company_holds_and_names_only_a_different_value(self):
		target = Target(
			fields={
				"business_purpose": "IT-Beratung",
				"registered_office": "Beispielstadt",
				"tax_id": "DE999999999",
			}
		)
		found = plan(old(), target)
		self.assertNotIn("business_purpose", found.fields)
		self.assertNotIn("registered_office", found.fields)
		self.assertNotIn("tax_id", found.fields)
		self.assertEqual(
			found.notes,
			[Note(CONFLICT, "registered_office"), Note(VAT_ID_KEPT, "tax_id"), VALID_FROM_DERIVED],
		)

	def test_a_register_court_that_the_select_lacks_is_named_not_written(self):
		found = plan(old(), Target(register_courts=("Berlin (Charlottenburg)",)))
		self.assertNotIn("register_court", found.fields)
		self.assertIn(Note(NOT_AN_OPTION, "register_court"), found.notes)
		equal = plan(
			old(), Target(fields={"register_court": "Amtsgericht Musterstadt"}, register_courts=("Berlin",))
		)
		self.assertNotIn(Note(NOT_AN_OPTION, "register_court"), equal.notes)
		offered = plan(old(), Target(register_courts=("Amtsgericht Musterstadt",)))
		self.assertEqual(offered.fields["register_court"], "Amtsgericht Musterstadt")

	def test_the_same_vat_id_is_no_conflict(self):
		found = plan(old(), Target(fields={"tax_id": "de 123456788"}))
		self.assertNotIn("tax_id", found.fields)
		self.assertEqual(found.notes, [VALID_FROM_DERIVED])

	def test_another_legal_form_stays_as_it_is(self):
		self.assertEqual(
			plan(old(annual={**ANNUAL, "legal_form": "GmbH"}), Target()).fields["legal_form"], "GmbH"
		)

	def test_nothing_without_the_old_documents(self):
		found = plan(Old(), Target())
		self.assertTrue(found.empty)
		self.assertEqual(found.notes, [])


class RegistrationsTest(TestCase):
	def test_one_steuernummer_goes_under_all_taxes_with_the_w_idnr(self):
		found = plan(old(), Target())
		self.assertEqual(found.notes, [VALID_FROM_DERIVED])
		self.assertIn(
			"derived, not copied: valid from the date of establishment of the company, else its date of incorporation",
			VALID_FROM_DERIVED.text("Muster GmbH"),
		)
		rows = found.rows["tax_registrations"]
		self.assertEqual(
			rows,
			[
				{
					"kind": "Tax Number",
					"scope": "All Taxes",
					"state": "Bayern",
					"number": "123/456/78901",
					"tax_office": "Musterstadt",
					"valid_from": DAY,
				},
				{"kind": "Economic ID", "number": "DE123456788-00001", "valid_from": DAY},
			],
		)

	def test_the_same_number_for_the_income_taxes_stays_one_row(self):
		annual = {**ANNUAL, "income_tax_number": "123/456/78901", "elster_income_tax_number": "9123045678901"}
		rows = plan(old(annual=annual), Target()).rows["tax_registrations"]
		self.assertEqual([row["scope"] for row in rows if row["kind"] == "Tax Number"], ["All Taxes"])

	def test_another_number_for_the_income_taxes_gives_a_row_of_its_own(self):
		annual = {**ANNUAL, "income_tax_number": "181/815/08155", "elster_income_tax_number": "9181081508155"}
		rows = plan(old(annual=annual), Target()).rows["tax_registrations"]
		numbers = [(row["scope"], row["number"], row["state"], row["tax_office"]) for row in rows[:2]]
		self.assertEqual(
			numbers,
			[
				("VAT", "123/456/78901", "Bayern", "Musterstadt"),
				("Income and Trade Taxes", "181/815/08155", "Bayern", ""),
			],
		)

	def test_registrations_the_company_has_are_kept(self):
		present = [
			{"kind": "Tax Number", "scope": "All Taxes", "elster_number": "9123045678901"},
			{"kind": "Economic ID", "number": "DE123456788-00001"},
		]
		found = plan(old(), Target(tables={"tax_registrations": present}))
		self.assertNotIn("tax_registrations", found.rows)
		self.assertEqual(found.notes, [])

	def test_the_w_idnr_alone_gets_its_derived_validity(self):
		present = [{"kind": "Tax Number", "scope": "All Taxes", "elster_number": "9123045678901"}]
		found = plan(old(), Target(tables={"tax_registrations": present}))
		self.assertEqual([row["kind"] for row in found.rows["tax_registrations"]], ["Economic ID"])
		self.assertEqual(found.notes, [VALID_FROM_DERIVED])

	def test_other_registrations_of_the_company_are_a_conflict(self):
		present = [
			{"kind": "Tax Number", "scope": "VAT", "elster_number": "9181081508155"},
			{"kind": "Economic ID", "number": "DE999999999"},
		]
		annual = {**ANNUAL, "income_tax_number": "181/815/08155", "elster_income_tax_number": "9181081508155"}
		found = plan(old(annual=annual), Target(tables={"tax_registrations": present}))
		self.assertNotIn("tax_registrations", found.rows)
		self.assertEqual(found.notes, [Note(CONFLICT, "tax_registrations")] * 2)

	def test_without_vat_settings_nothing_to_register(self):
		self.assertNotIn("tax_registrations", plan(old(vat=None), Target()).rows)


class TaxationYearsTest(TestCase):
	"""The years VAT Return Settings held as Soll or Ist (table VAT Return Taxation Year) keep their taxation: a year bei
	Ist never moves as taxed by agreed consideration, and a year whose sources contradict each other is named."""

	def regimes(self, found) -> dict[int, str]:
		return {row["from_date"].year: row["vat_taxation"] for row in found.rows.get("tax_regimes", ())}

	def notes(self, found) -> list[Note]:
		return [note for note in found.notes if note.target == "tax_regimes" and note.kind != OPEN_FROM]

	def test_an_ist_year_with_its_status_moves_as_received_consideration(self):
		found = plan(
			old(
				years=[{"year": year, "kleinunternehmer": 0} for year in (2026, 2027, 2028)],
				prepayments=[{"year": year, "dauerfristverlaengerung": 0} for year in (2026, 2027, 2028)],
				taxations=[{"year": 2026, "taxation": "Ist"}, {"year": 2027, "taxation": "Soll"}],
			),
			Target(),
		)
		self.assertEqual(
			self.regimes(found),
			{2026: "Received Consideration", 2027: "Agreed Consideration", 2028: "Agreed Consideration"},
		)
		self.assertEqual(self.notes(found), [])

	def test_an_ist_year_without_its_status_gets_no_row_and_is_named_as_ist(self):
		"""Nothing says whether the company was a small business, so the row is a person's to write; the note keeps that
		the year is taxed by received consideration."""
		found = plan(
			old(taxations=[{"year": 2026, "taxation": "Ist"}, {"year": 2027, "taxation": "Soll"}]), Target()
		)
		self.assertNotIn("tax_regimes", found.rows)
		self.assertEqual(
			self.notes(found),
			[
				Note(TO_RECORD, "tax_regimes", 2026, move.SMALL_BUSINESS_ROW),
				Note(RECEIVED_TO_RECORD, "tax_regimes", 2026),
				Note(TO_RECORD, "tax_regimes", 2027, move.SMALL_BUSINESS_ROW),
			],
		)
		self.assertIn("Received Consideration", self.notes(found)[1].text("Muster GmbH"))
		self.assertIn("(2026)", self.notes(found)[1].text("Muster GmbH"))

	def test_an_ist_year_without_the_row_of_its_extension_is_named_as_ist(self):
		found = plan(
			old(
				years=[{"year": 2027, "kleinunternehmer": 0}],
				prepayments=[{"year": 2026, "dauerfristverlaengerung": 1}],
				taxations=[{"year": 2027, "taxation": "Ist"}],
			),
			Target(),
		)
		self.assertNotIn("tax_regimes", found.rows)
		self.assertIn(Note(TO_RECORD, "tax_regimes", 2027, move.EXTENSION_ROW), found.notes)
		self.assertIn(Note(RECEIVED_TO_RECORD, "tax_regimes", 2027), found.notes)

	def test_a_year_with_contradictory_rows_is_named_and_gets_no_row(self):
		for rows in (
			[{"year": 2026, "taxation": "Ist"}, {"year": 2026, "taxation": "Soll"}],
			[{"year": 2026, "taxation": ""}],
			[{"year": 2026, "taxation": "Durchschnittssätze"}],
		):
			with self.subTest(rows=rows):
				found = plan(
					old(
						years=[{"year": year, "kleinunternehmer": 0} for year in (2026, 2027)],
						taxations=rows,
					),
					Target(),
				)
				self.assertEqual(self.regimes(found), {2027: "Agreed Consideration"})
				self.assertIn(Note(CONTRADICTORY_TAXATION, "tax_regimes", 2026), found.notes)
				self.assertIn("(2026)", self.notes(found)[0].text("Muster GmbH"))

	def test_the_same_taxation_twice_is_no_contradiction(self):
		found = plan(
			old(
				years=[{"year": 2026, "kleinunternehmer": 0}],
				taxations=[{"year": 2026, "taxation": "Ist"}, {"year": 2026, "taxation": "Ist"}, {"year": 0}],
			),
			Target(),
		)
		self.assertEqual(self.regimes(found), {2026: "Received Consideration"})

	def test_a_regime_of_the_company_taxed_otherwise_is_a_conflict_with_and_without_the_status(self):
		"""Also where the company taxes only a part of the year otherwise."""
		whole = [{"from_date": "2026-01-01", "vat_taxation": "Agreed Consideration"}]
		part = [
			{"from_date": "2026-01-01", "to_date": "2026-06-30", "vat_taxation": "Received Consideration"},
			{"from_date": "2026-07-01", "vat_taxation": "Agreed Consideration"},
		]
		for present in (whole, part):
			for years in ([], [{"year": 2026, "kleinunternehmer": 0}]):
				with self.subTest(present=len(present), years=years):
					found = plan(
						old(years=years, taxations=[{"year": 2026, "taxation": "Ist"}]),
						Target(tables={"tax_regimes": present}),
					)
					self.assertNotIn("tax_regimes", found.rows)
					self.assertEqual(self.notes(found).count(Note(CONFLICT, "tax_regimes", 2026)), 1)

	def test_a_regime_of_the_company_taxed_as_before_is_kept_without_a_note(self):
		present = [{"from_date": "2026-01-01", "vat_taxation": "Received Consideration"}]
		for years in ([], [{"year": 2026, "kleinunternehmer": 0}]):
			with self.subTest(years=years):
				found = plan(
					old(years=years, taxations=[{"year": 2026, "taxation": "Ist"}]),
					Target(tables={"tax_regimes": present}),
				)
				kinds = {note.kind for note in self.notes(found)}
				self.assertFalse(kinds & {CONFLICT, RECEIVED_TO_RECORD, CONTRADICTORY_TAXATION})

	def test_a_regime_of_other_years_leaves_the_ist_year_to_be_recorded(self):
		"""Rows of other years, and one without a first day, say nothing of the year."""
		present = [
			{"from_date": "2025-01-01", "to_date": "2025-12-31"},
			{"from_date": "2027-01-01"},
			{"from_date": None},
		]
		found = plan(
			old(taxations=[{"year": 2026, "taxation": "Ist"}]), Target(tables={"tax_regimes": present})
		)
		self.assertIn(Note(RECEIVED_TO_RECORD, "tax_regimes", 2026), found.notes)
		self.assertNotIn(Note(CONFLICT, "tax_regimes", 2026), found.notes)

	def test_an_ist_year_starts_on_the_day_of_establishment(self):
		found = plan(
			old(
				established=date(2026, 7, 1),
				first_day=date(2026, 7, 1),
				years=[{"year": 2026, "kleinunternehmer": 0}],
				taxations=[{"year": 2025, "taxation": "Ist"}, {"year": 2026, "taxation": "Ist"}],
			),
			Target(),
		)
		self.assertEqual(
			[(row["from_date"], row["vat_taxation"]) for row in found.rows["tax_regimes"]],
			[(date(2026, 7, 1), "Received Consideration")],
		)
		self.assertIn(Note(move.BEFORE_ESTABLISHMENT, "tax_regimes", 2025), found.notes)


class RegimesTest(TestCase):
	def test_a_row_per_year_the_old_data_says_all_of(self):
		"""2026: both tables have the year. 2027: the Kleinunternehmer status only; no row of the Dauerfristverlängerung
		after a year with it, which 0.16 called not recorded. 2028: no row of the Dauerfristverlängerung after a year
		without it, read as none (derived). 2025: the Dauerfristverlängerung only, no status: to be recorded."""
		years = [
			{"year": 2026, "kleinunternehmer": 0},
			{"year": 2028, "kleinunternehmer": 1},
		]
		prepayments = [
			{"year": 2025, "dauerfristverlaengerung": 1},
			{"year": 2026, "dauerfristverlaengerung": 0},
		]
		found = plan(old(years=years, prepayments=prepayments), Target())
		rows = found.rows["tax_regimes"]
		self.assertEqual(
			[
				(row["from_date"], row["to_date"], row["small_business"], row["permanent_extension"])
				for row in rows
			],
			[(date(2026, 1, 1), date(2026, 12, 31), 0, 0), (date(2028, 1, 1), date(2028, 12, 31), 1, 0)],
		)
		self.assertEqual({row["vat_taxation"] for row in rows}, {"Agreed Consideration"})
		self.assertEqual(
			[note for note in found.notes if note.target == "tax_regimes"],
			[
				Note(TO_RECORD, "tax_regimes", 2025, move.SMALL_BUSINESS_ROW),
				Note(DERIVED, "tax_regimes", 2028, move.EXTENSION_FROM_NO_ROW),
				Note(OPEN_FROM, "tax_regimes", day=date(2029, 1, 1)),
			],
		)

	def test_a_year_after_an_extension_without_its_row_is_to_be_recorded(self):
		years = [{"year": 2026, "kleinunternehmer": 0}, {"year": 2027, "kleinunternehmer": 0}]
		prepayments = [{"year": 2026, "dauerfristverlaengerung": 1}]
		found = plan(old(years=years, prepayments=prepayments), Target())
		self.assertEqual([row["from_date"] for row in found.rows["tax_regimes"]], [date(2026, 1, 1)])
		self.assertIn(Note(TO_RECORD, "tax_regimes", 2027, move.EXTENSION_ROW), found.notes)
		self.assertIn("to be recorded on the company", found.notes[-2].text("Muster GmbH"))

	def test_without_vat_settings_the_taxation_is_derived(self):
		found = plan(old(vat=None, years=[{"year": 2026, "kleinunternehmer": 0}]), Target())
		self.assertEqual(
			[note for note in found.notes if note.target == "tax_regimes"],
			[
				Note(DERIVED, "tax_regimes", 2026, move.EXTENSION_FROM_NO_ROW),
				Note(DERIVED, "tax_regimes", 2026, move.TAXATION_WITHOUT_SETTINGS),
				Note(OPEN_FROM, "tax_regimes", day=date(2027, 1, 1)),
			],
		)

	def test_no_row_where_only_unknown_years_remain(self):
		found = plan(old(prepayments=[{"year": 2026, "dauerfristverlaengerung": 1}]), Target())
		self.assertNotIn("tax_regimes", found.rows)
		self.assertIn(Note(TO_RECORD, "tax_regimes", 2026, move.SMALL_BUSINESS_ROW), found.notes)

	def test_no_rows_without_years(self):
		self.assertNotIn("tax_regimes", plan(old(), Target()).rows)

	def test_a_regime_the_company_has_is_compared_and_kept(self):
		years = [{"year": 2026, "kleinunternehmer": 1}, {"year": 2027, "kleinunternehmer": 0}, {"year": 2028}]
		present = [
			{"from_date": "2026-01-01", "to_date": date(2026, 12, 31), "small_business": 1},
			{"from_date": date(2027, 1, 1), "small_business": 0, "vat_taxation": "Received Consideration"},
			{"from_date": None},
		]
		found = plan(old(years=years), Target(tables={"tax_regimes": present}))
		self.assertNotIn("tax_regimes", found.rows)
		self.assertEqual(
			[note for note in found.notes if note.target == "tax_regimes"],
			[Note(CONFLICT, "tax_regimes", 2027), Note(CONFLICT, "tax_regimes", 2028)],
		)

	def test_a_year_no_row_of_the_company_covers_is_a_conflict(self):
		present = [{"from_date": "2027-01-01", "to_date": "2027-12-31"}]
		found = plan(
			old(years=[{"year": 2026, "kleinunternehmer": 0}]), Target(tables={"tax_regimes": present})
		)
		self.assertEqual(
			[note for note in found.notes if note.target == "tax_regimes"],
			[Note(CONFLICT, "tax_regimes", 2026), Note(OPEN_FROM, "tax_regimes", day=date(2028, 1, 1))],
		)


class PeopleTest(TestCase):
	def test_directors_shareholders_and_establishments(self):
		found = plan(
			old(directors=[DIRECTOR], shareholders=[SHAREHOLDER], establishments=[ESTABLISHMENT]), Target()
		)
		(officer,) = found.rows["officers"]
		self.assertEqual(
			officer,
			{
				"officer_name": "Erika Beispiel",
				"officer_kind": "Natural Person",
				"role": "Managing Director",
				"representation": "Sole Representation",
				"is_shareholder": 0,
				"signs_annual_accounts": 1,
				"from_date": date(2020, 1, 1),
				"to_date": None,
			},
		)
		(shareholder,) = found.rows["shareholders"]
		self.assertEqual((shareholder["postal_code"], shareholder["town"]), ("12345", "Musterstadt"))
		self.assertEqual((shareholder["tax_id_number"], shareholder["economic_id"]), ("02476291358", ""))
		(establishment,) = found.rows["establishments"]
		self.assertEqual(establishment["municipality_key"], "09999999")

	def test_rows_the_company_has_are_kept_and_others_are_a_conflict(self):
		same = {"officer_name": "erika beispiel", "from_date": date(2020, 1, 1)}
		other = {"shareholder_name": "Erika Muster", "from_date": "2021-01-01"}
		found = plan(
			old(directors=[DIRECTOR], shareholders=[SHAREHOLDER]),
			Target(tables={"officers": [same], "shareholders": [other]}),
		)
		self.assertNotIn("officers", found.rows)
		self.assertNotIn("shareholders", found.rows)
		self.assertEqual(found.notes, [VALID_FROM_DERIVED, Note(CONFLICT, "shareholders")])


class HelpersTest(TestCase):
	def test_split_town(self):
		self.assertEqual(move.split_town("12345  Musterstadt"), ("12345", "Musterstadt"))
		self.assertEqual(move.split_town("Musterstadt"), ("", "Musterstadt"))
		self.assertEqual(move.split_town("A-1010 Wien"), ("", "A-1010 Wien"))
		self.assertEqual(move.split_town(None), ("", ""))

	def test_first_day(self):
		self.assertEqual(move.first_day([2027, None, 2025], 2024), date(2025, 1, 1))
		self.assertEqual(move.first_day([], 2024), date(2024, 1, 1))

	def test_the_date_of_establishment_is_the_first_day_whenever_it_is_set(self):
		"""One rule for the derived first day of every app's data move: the Date of Establishment where set, also when
		it is earlier than the first record, else 1 January of the year of the earliest record."""
		self.assertEqual(move.first_day([2026], 2026, date(2026, 5, 12)), date(2026, 5, 12))
		self.assertEqual(move.first_day([2026], 2026, date(2019, 3, 1)), date(2019, 3, 1))
		self.assertEqual(move.first_day([2026], 2026, None), date(2026, 1, 1))

	def test_notes_name_no_value(self):
		self.assertEqual(
			Note(CONFLICT, "tax_id").text("Muster GmbH"),
			"Muster GmbH: tax_id holds other values than Steuerbote held; the company keeps its own.",
		)
		self.assertEqual(
			Note(TO_RECORD, "tax_regimes", 2025, move.SMALL_BUSINESS_ROW).text("Muster GmbH"),
			"Muster GmbH: tax_regimes (2025) to be recorded on the company: Steuerbote held no row of the "
			"Kleinunternehmer status for the year, so its regime stays unknown and each filing of the year says so.",
		)
		self.assertIn("by hand", Note(NOT_AN_OPTION, "register_court").text("Muster GmbH"))


class OwnVatIdTest(TestCase):
	def test_a_different_own_vat_id_stays_readable_and_the_note_says_what_stops(self):
		found = plan(old(), Target(fields={"tax_id": "123/456/78901"}))
		self.assertNotIn("tax_id", found.fields)
		self.assertIn(Note(VAT_ID_KEPT, "tax_id"), found.notes)
		text = Note(VAT_ID_KEPT, "tax_id").text("Muster GmbH")
		self.assertIn("Zusammenfassende Meldung", text)
		self.assertIn("database column ust_idnr of the VAT Return Settings", text)
		self.assertNotIn("DE123456788", text)

	def test_it_goes_to_the_vat_id_registration_once_erp_germany_offers_one(self):
		for tax_id in ("123/456/78901", None):
			found = plan(old(), Target(fields={"tax_id": tax_id}, vat_id_registration=True))
			rows = [row for row in found.rows["tax_registrations"] if row["kind"] == "VAT ID"]
			with self.subTest(tax_id=tax_id):
				self.assertEqual(rows, [{"kind": "VAT ID", "number": "DE123456788", "valid_from": DAY}])
				self.assertNotIn("tax_id", found.fields)
				self.assertNotIn(Note(VAT_ID_KEPT, "tax_id"), found.notes)
				self.assertEqual(found.notes.count(VALID_FROM_DERIVED), 1)

	def test_another_vat_id_in_tax_id_is_a_conflict_since_erp_germany_refuses_both(self):
		"""ERP-Germany refuses to save a company whose tax_id has the form of a VAT ID that no VAT ID row names."""
		found = plan(old(), Target(fields={"tax_id": "ATU12345678"}, vat_id_registration=True))
		self.assertNotIn("VAT ID", [row["kind"] for row in found.rows.get("tax_registrations", [])])
		self.assertIn(Note(CONFLICT, "tax_id"), found.notes)

	def test_the_same_vat_id_in_tax_id_needs_no_row(self):
		found = plan(old(), Target(fields={"tax_id": "de 123456788"}, vat_id_registration=True))
		self.assertNotIn("VAT ID", [row["kind"] for row in found.rows.get("tax_registrations", [])])

	def test_the_form_of_a_vat_id(self):
		self.assertTrue(move.looks_like_vat_id("ATU12345678"))
		self.assertTrue(move.looks_like_vat_id("de 123456788"))
		self.assertFalse(move.looks_like_vat_id("123/456/78901"))
		self.assertFalse(move.looks_like_vat_id("DEABC"))

	def test_a_vat_id_registration_the_company_has_is_kept_or_a_conflict(self):
		same = [{"kind": "VAT ID", "number": "de123456788"}]
		other = [{"kind": "VAT ID", "number": "DE999999999"}]
		for present, conflict in ((same, False), (other, True)):
			target = Target(
				fields={"tax_id": "123/456/78901"},
				tables={"tax_registrations": present},
				vat_id_registration=True,
			)
			found = plan(old(), target)
			with self.subTest(conflict=conflict):
				self.assertNotIn("VAT ID", [row["kind"] for row in found.rows.get("tax_registrations", [])])
				self.assertEqual(Note(CONFLICT, "tax_registrations") in found.notes, conflict)


INCOME = {**ANNUAL, "income_tax_number": "181/815/08155", "elster_income_tax_number": "9181081508155"}


class IncomeOnlyTest(TestCase):
	def test_the_number_for_the_income_taxes_counts_without_a_vat_number(self):
		vat = {**VAT, "tax_number": None, "elster_tax_number": None, "wid_nr": None}
		rows = plan(old(vat=vat, annual=INCOME), Target()).rows["tax_registrations"]
		self.assertEqual(
			[(row["scope"], row["state"], row["number"]) for row in rows],
			[("Income and Trade Taxes", "Bayern", "181/815/08155")],
		)

	def test_without_vat_settings_the_bundesland_comes_from_the_13_digit_form(self):
		found = plan(old(vat=None, annual=INCOME, income_state="Bayern"), Target())
		(row,) = found.rows["tax_registrations"]
		self.assertEqual((row["scope"], row["state"]), ("Income and Trade Taxes", "Bayern"))
		self.assertIn(Note(DERIVED, "tax_registrations", detail=move.STATE_FROM_ELSTER), found.notes)


class FilingYearsTest(TestCase):
	def test_a_year_of_filings_without_a_status_is_to_be_recorded_and_comes_first(self):
		found = plan(old(filing_years=[2026, 2027]), Target(fields={"registered_office": "Beispielstadt"}))
		self.assertNotIn("tax_regimes", found.rows)
		notes = move.ordered(found.notes)
		self.assertEqual(
			notes[:2],
			[
				Note(TO_RECORD, "tax_regimes", 2026, move.SMALL_BUSINESS_ROW),
				Note(TO_RECORD, "tax_regimes", 2027, move.SMALL_BUSINESS_ROW),
			],
		)
		self.assertTrue(all(note.kind != TO_RECORD for note in notes[2:]))

	def test_a_year_of_filings_with_its_status_gets_its_row(self):
		found = plan(old(filing_years=[2026], years=[{"year": 2026, "kleinunternehmer": 0}]), Target())
		self.assertEqual([row["from_date"] for row in found.rows["tax_regimes"]], [date(2026, 1, 1)])


class RefusalTest(TestCase):
	def test_names_table_and_row_by_its_content_never_the_value(self):
		row = move.row_label(
			"shareholders",
			{"shareholder_name": "Max Mustermann", "kind": "Natural Person", "from_date": date(2020, 1, 1)},
		)
		self.assertEqual(
			move.refusal("Muster GmbH", "Shareholders", row, "tax_id_number.form"),
			"Muster GmbH: ERP-Germany refuses a value that is no steuerliche Identifikationsnummer in the row "
			"Natural Person from 2020-01-01 of Shareholders; enter it on the tab Legal and Tax of the company by hand.",
		)
		self.assertNotIn("Mustermann", row)
		self.assertIn(
			"Tax Registrations;", move.refusal("Muster GmbH", "Tax Registrations", None, "vat_id.form")
		)
		registration = move.row_label(
			"tax_registrations", {"kind": "Tax Number", "scope": "VAT", "number": "123", "valid_from": DAY}
		)
		self.assertEqual(registration, "Tax Number (VAT) valid from 2026-01-01")
		self.assertIn(
			"(tax_number.new)",
			move.refusal("Muster GmbH", "Tax Registrations", registration, "tax_number.new"),
		)
		self.assertEqual(
			move.row_label("establishments", {"municipality": "Musterstadt", "from_date": DAY}),
			"Betriebsstätte from 2026-01-01",
		)


class FoundingYearTest(TestCase):
	"""A company founded on 12 May 2026: its registrations and its regime start that day, not on 1 January, since
	nobody stated anything of the days before."""

	FOUNDED = date(2026, 5, 12)

	def test_registrations_and_regime_start_on_the_day_of_establishment(self):
		found = plan(
			old(
				first_day=self.FOUNDED,
				established=self.FOUNDED,
				years=[{"year": 2026, "kleinunternehmer": 0}],
				prepayments=[{"year": 2026, "dauerfristverlaengerung": 1}],
			),
			Target(),
		)
		self.assertEqual({row["valid_from"] for row in found.rows["tax_registrations"]}, {self.FOUNDED})
		self.assertEqual(
			[(row["from_date"], row["to_date"]) for row in found.rows["tax_regimes"]],
			[(self.FOUNDED, date(2026, 12, 31))],
		)

	def test_a_year_before_the_establishment_gets_no_row(self):
		found = plan(
			old(established=self.FOUNDED, years=[{"year": 2025, "kleinunternehmer": 0}]),
			Target(),
		)
		self.assertNotIn("tax_regimes", found.rows)


class OpenFromTest(TestCase):
	"""The move writes closed calendar years; it names the first day without a regime and what to enter, and assumes
	nothing for it."""

	def test_names_the_day_after_the_last_recorded_year(self):
		years = [{"year": 2026, "kleinunternehmer": 0}, {"year": 2027, "kleinunternehmer": 0}]
		found = plan(old(years=years), Target())
		self.assertIn(Note(OPEN_FROM, "tax_regimes", day=date(2028, 1, 1)), found.notes)
		self.assertEqual(max(row["to_date"] for row in found.rows["tax_regimes"]), date(2027, 12, 31))

	def test_without_any_row_it_names_the_first_day_of_the_company(self):
		found = plan(old(filing_years=[2026], established=DAY), Target())
		self.assertIn(Note(OPEN_FROM, "tax_regimes", day=DAY), found.notes)

	def test_an_open_ended_row_of_the_company_leaves_nothing_open(self):
		present = [
			{"from_date": date(2026, 1, 1), "to_date": None, "small_business": 0, "permanent_extension": 0}
		]
		found = plan(
			old(years=[{"year": 2026, "kleinunternehmer": 0}]), Target(tables={"tax_regimes": present})
		)
		self.assertFalse([note for note in found.notes if note.kind == OPEN_FROM])

	def test_without_vat_return_settings_and_rows_nothing_is_named(self):
		self.assertFalse([note for note in plan(old(vat=None), Target()).notes if note.kind == OPEN_FROM])

	def test_without_a_date_of_establishment_it_asks_for_it_before_a_row_from_1_january(self):
		"""A year whose first row starts after 1 January, or a company with filings and no row at all, while the company
		holds no date of establishment: whether it existed on 1 January is unknown, so the note asks for the date of
		establishment, or a row from 1 January only if the company existed then."""
		present = [
			{"from_date": date(2026, 7, 1), "to_date": None, "small_business": 0, "permanent_extension": 0}
		]
		found = plan(old(filing_years=[2026]), Target(tables={"tax_regimes": present}))
		(note,) = [note for note in found.notes if note.kind == OPEN_BEFORE_FIRST]
		self.assertEqual(note.day, date(2026, 1, 1))
		text = note.text("Muster GmbH")
		self.assertIn("date of establishment", text)
		self.assertIn("if the company existed then", text)
		founded = plan(
			old(filing_years=[2026], established=date(2026, 7, 1)), Target(tables={"tax_regimes": present})
		)
		self.assertFalse([note for note in founded.notes if note.kind == OPEN_BEFORE_FIRST])
		without_rows = plan(old(filing_years=[2026]), Target())
		self.assertIn(OPEN_BEFORE_FIRST, [note.kind for note in without_rows.notes])

	def test_the_text_says_what_to_enter_and_comes_first(self):
		note = Note(OPEN_FROM, "tax_regimes", day=date(2028, 1, 1))
		text = note.text("Muster GmbH")
		self.assertIn("from 2028-01-01 on", text)
		self.assertIn("without an end date", text)
		self.assertIn("holds until it is changed", text)
		self.assertEqual(move.ordered([Note(CONFLICT, "tax_id"), note])[0], note)


class DerivedMarkerTest(TestCase):
	"""ERP-Germany marks a row whose first day an app's move derived (first_day_derived), on the tables its describe()
	lists; the move sets it on the registrations it writes from the derived first day and on the row of the tax regime
	of the founding year, whose first day comes from the date of establishment, and nowhere else."""

	def test_marks_the_registrations_where_erp_germany_offers_the_field(self):
		marked = plan(old(), Target(derived_marker_tables=frozenset({"tax_registrations", "tax_regimes"})))
		rows = marked.rows["tax_registrations"]
		self.assertTrue(rows)
		self.assertTrue(all(row[move.FIRST_DAY_DERIVED] == 1 for row in rows))
		for table in ("officers", "shareholders", "establishments"):
			for row in marked.rows.get(table, ()):
				with self.subTest(table=table):
					self.assertNotIn(move.FIRST_DAY_DERIVED, row)

	def test_leaves_the_field_out_where_erp_germany_does_not_offer_it(self):
		unmarked = plan(old(), Target())
		self.assertTrue(all(move.FIRST_DAY_DERIVED not in row for row in unmarked.rows["tax_registrations"]))

	def test_marks_the_regime_row_of_the_founding_year_only(self):
		years = [{"year": 2026, "kleinunternehmer": 0}, {"year": 2027, "kleinunternehmer": 0}]
		founded = old(years=years, established=date(2026, 5, 12), first_day=date(2026, 5, 12))
		marked = plan(founded, Target(derived_marker_tables=frozenset({"tax_regimes"})))
		self.assertEqual(
			[(row["from_date"], row.get(move.FIRST_DAY_DERIVED)) for row in marked.rows["tax_regimes"]],
			[(date(2026, 5, 12), 1), (date(2027, 1, 1), None)],
		)
		unmarked = plan(founded, Target())
		self.assertTrue(all(move.FIRST_DAY_DERIVED not in row for row in unmarked.rows["tax_regimes"]))


class BeforeEstablishmentTest(TestCase):
	def test_names_old_data_before_the_date_of_establishment(self):
		"""Statuses and filings before the date of establishment get no rows: the note says the old data begins
		earlier, so that the date is checked, without a value."""
		years = [{"year": year, "kleinunternehmer": 0} for year in (2019, 2020, 2022)]
		found = plan(
			old(
				years=years,
				filing_years=[2019, 2021],
				established=date(2022, 3, 1),
				first_day=date(2022, 3, 1),
			),
			Target(),
		)
		self.assertEqual([row["from_date"].year for row in found.rows["tax_regimes"]], [2022])
		(note,) = [note for note in found.notes if note.kind == move.BEFORE_ESTABLISHMENT]
		self.assertEqual(note.year, 2019)
		self.assertIn("date of establishment", note.text("Muster GmbH"))
		self.assertNotIn("2022-03-01", note.text("Muster GmbH"))
		self.assertEqual(
			[
				note.kind for note in plan(old(years=years[2:], established=date(2022, 3, 1)), Target()).notes
			].count(move.BEFORE_ESTABLISHMENT),
			0,
		)
