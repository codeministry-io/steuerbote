"""What the patch move_the_identity_to_erp_germany writes, decided without a site. Every number is invented."""

from datetime import date
from unittest import TestCase

from steuerbote.patches import identity_move as move
from steuerbote.patches.identity_move import ASSUMED, CONFLICT, NOT_AN_OPTION, Note, Old, Target, plan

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
		self.assertEqual(found.notes, [])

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
		self.assertEqual(found.notes, [Note(CONFLICT, "registered_office"), Note(CONFLICT, "tax_id")])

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
		self.assertEqual(found.notes, [])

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
		rows = plan(old(), Target()).rows["tax_registrations"]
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


class RegimesTest(TestCase):
	def test_a_row_per_year_of_either_table(self):
		years = [{"year": 2026, "kleinunternehmer": 0}, {"year": 2027, "kleinunternehmer": 1}]
		prepayments = [
			{"year": 2025, "dauerfristverlaengerung": 1},
			{"year": 2026, "dauerfristverlaengerung": 1},
		]
		found = plan(old(years=years, prepayments=prepayments), Target())
		rows = found.rows["tax_regimes"]
		self.assertEqual(
			[
				(row["from_date"], row["to_date"], row["small_business"], row["permanent_extension"])
				for row in rows
			],
			[
				(date(2025, 1, 1), date(2025, 12, 31), 0, 1),
				(date(2026, 1, 1), date(2026, 12, 31), 0, 1),
				(date(2027, 1, 1), date(2027, 12, 31), 1, 0),
			],
		)
		self.assertEqual({row["vat_taxation"] for row in rows}, {"Agreed Consideration"})
		self.assertEqual(found.notes, [Note(ASSUMED, "tax_regimes", 2025)])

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
			found.notes, [Note(CONFLICT, "tax_regimes", 2027), Note(CONFLICT, "tax_regimes", 2028)]
		)

	def test_a_year_no_row_of_the_company_covers_is_a_conflict(self):
		present = [{"from_date": "2027-01-01", "to_date": "2027-12-31"}]
		found = plan(
			old(years=[{"year": 2026, "kleinunternehmer": 0}]), Target(tables={"tax_regimes": present})
		)
		self.assertEqual(found.notes, [Note(CONFLICT, "tax_regimes", 2026)])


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
		self.assertEqual(found.notes, [Note(CONFLICT, "shareholders")])


class HelpersTest(TestCase):
	def test_split_town(self):
		self.assertEqual(move.split_town("12345  Musterstadt"), ("12345", "Musterstadt"))
		self.assertEqual(move.split_town("Musterstadt"), ("", "Musterstadt"))
		self.assertEqual(move.split_town("A-1010 Wien"), ("", "A-1010 Wien"))
		self.assertEqual(move.split_town(None), ("", ""))

	def test_first_day(self):
		self.assertEqual(move.first_day([2027, None, 2025], 2024), date(2025, 1, 1))
		self.assertEqual(move.first_day([], 2024), date(2024, 1, 1))

	def test_notes_name_no_value(self):
		self.assertEqual(
			Note(CONFLICT, "tax_id").text("Muster GmbH"),
			"Muster GmbH: tax_id holds other values than Steuerbote held; the company keeps its own.",
		)
		self.assertEqual(
			Note(ASSUMED, "tax_regimes", 2025).text("Muster GmbH"),
			"Muster GmbH: tax_regimes (2025) written as no small business, since Steuerbote held no row of the year.",
		)
		self.assertIn("by hand", Note(NOT_AN_OPTION, "register_court").text("Muster GmbH"))
