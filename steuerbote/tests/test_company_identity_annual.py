"""The identity of a company in ERP-Germany as the annual filings read it (steuerbote/steuerbote/company_identity.py):
legal form, texts, address, register, Geschäftsführer, shareholders and Betriebsstätten, the Steuernummer of each
scope, and the tax regime of a year. Every name and number is invented."""

from datetime import date
from decimal import Decimal

import frappe
from frappe.tests import IntegrationTestCase

from steuerbote.steuerbote import company_identity
from steuerbote.steuerbote.company_identity import Scope
from steuerbote.steuerbote.doctype.annual_filing_settings.rules import LegalForm, ShareholderKind
from steuerbote.steuerbote.doctype.annual_vat_return.annual_vat_return import regime_findings, switch_day_of
from steuerbote.tests.helpers import (
	ELSTER_TAX_NUMBER,
	change_identity,
	make_company,
	make_user,
	regime_rows,
	set_identity,
	tax_number_row,
)

COMPANY = "Steuerbote Test Identität GmbH"
ACCOUNTANT = "steuerbote-identitaet-buchhaltung@example.com"
OUTSIDER = "steuerbote-identitaet-vertrieb@example.com"
MAINTAIN = "tab Legal and Tax of the company"
SHAREHOLDER = {
	"shareholder_name": "Erika Mustermann",
	"kind": "Natural Person",
	"percent": 60,
	"nominal_amount": 15000,
	"from_date": "2026-01-01",
	"street": "Musterweg 2",
	"postal_code": "80331",
	"town": "München",
	"tax_number_state": "Bayern",
	"tax_number": "123/456/78903",
	"tax_id_number": "11234567890",
}
CORPORATE_SHAREHOLDER = {
	"shareholder_name": "Beispiel Beteiligungs GmbH",
	"kind": "Corporation",
	"percent": 40,
	"nominal_amount": 10000,
	"from_date": "2026-01-01",
	"tax_number": "9123045678911",
	"economic_id": "de 123456789",
}
IDENTITY = {
	"legal_form": "GmbH",
	"business_purpose": "Softwareentwicklung",
	"place_of_management": "München",
	"registered_office": "München",
	"register_court": "Amtsgericht München",
	"register_type": "HRB",
	"register_number": "99909",
	"filing_street": "Musterweg",
	"filing_house_number": "12",
	"filing_house_number_suffix": "a",
	"filing_postal_code": "80331",
	"filing_town": "München",
	"filing_country": "Germany",
	"tax_registrations": [
		tax_number_row(scope="VAT", tax_office="Finanzamt München"),
		tax_number_row("124/456/78902", scope="Income and Trade Taxes", tax_office="Finanzamt Musterstadt"),
		{"kind": "Economic ID", "number": "DE123456788", "valid_from": "2000-01-01"},
	],
	"tax_regimes": regime_rows(extended=[2026], small_business=[2027], received=[2028], last=2028),
	"officers": [
		{"officer_name": "Max Mustermann", "role": "Managing Director", "from_date": "2026-01-01"},
		{
			"officer_name": "Paula Prokura",
			"role": "Authorised Officer",
			"from_date": "2026-01-01",
			"signs_annual_accounts": 0,
		},
		{
			"officer_name": "Moritz Muster",
			"role": "Managing Director",
			"from_date": "2026-07-01",
			"signs_annual_accounts": 0,
		},
	],
	"shareholders": [SHAREHOLDER, CORPORATE_SHAREHOLDER],
	"establishments": [
		{
			"municipality": "München",
			"postal_code": "80331",
			"municipality_key": "09162000",
			"trade_tax_number": "4711",
			"from_date": "2026-01-01",
		}
	],
}


class IntegrationTestCompanyIdentityAnnual(IntegrationTestCase):
	@classmethod
	def setUpClass(cls) -> None:
		super().setUpClass()
		make_company(COMPANY, "STID")
		set_identity(COMPANY, **IDENTITY)

	def test_the_legal_form_of_erp_germany_gives_the_keys_of_the_forms(self):
		self.assertIs(company_identity.legal_form(COMPANY), LegalForm.GMBH)
		self.assertEqual(
			(company_identity.rechtsform(COMPANY), company_identity.legal_status(COMPANY)), ("350", "GMBH")
		)
		change_identity(self, COMPANY, legal_form="UG (haftungsbeschränkt)")
		self.assertEqual(
			(
				company_identity.rechtsform(COMPANY),
				company_identity.legal_status(COMPANY),
				company_identity.legal_status(COMPANY, disclosure=True),
			),
			("370", "UG", "GMBH"),
		)

	def test_another_legal_form_is_refused_with_the_place_to_maintain_it(self):
		change_identity(self, COMPANY, legal_form="AG")
		with self.assertRaises(frappe.ValidationError) as raised:
			company_identity.rechtsform(COMPANY)
		self.assertIn("AG is not a legal form Steuerbote files for: GmbH or UG.", str(raised.exception))
		self.assertIn(MAINTAIN, str(raised.exception))
		change_identity(self, COMPANY, legal_form=None)
		self.assertIsNone(company_identity.rechtsform(COMPANY))

	def test_the_texts_and_the_address_as_the_forms_take_them(self):
		self.assertEqual(
			company_identity.texts(COMPANY),
			{
				"business_purpose": "Softwareentwicklung",
				"place_of_management": "München",
				"registered_office": "München",
			},
		)
		address = company_identity.address(COMPANY)
		self.assertEqual(
			(address.street_line, address.postal_code, address.city), ("Musterweg 12a", "80331", "München")
		)
		self.assertTrue(address.in_germany)
		self.assertEqual(
			company_identity.register(COMPANY),
			{
				"register_type": "HRB",
				"register_number": "99909",
				"register_court": "Amtsgericht München",
				"registered_seat": "München",
			},
		)

	def test_an_address_without_a_country_is_refused_rather_than_taken_for_germany(self):
		change_identity(self, COMPANY, filing_country=None)
		with self.assertRaises(frappe.ValidationError) as raised:
			company_identity.address(COMPANY)
		self.assertIn("but no country", str(raised.exception))
		self.assertIn("Legal and Tax of the company", str(raised.exception))

	def test_a_text_too_long_for_elster_is_refused_when_a_filing_reads_it(self):
		"""ERP-Germany keeps the Gegenstand des Unternehmens as long as the articles say it; GewSt 1 A line 4 takes 25
		characters (E4000201), so the filing refuses it and names where to shorten it."""
		change_identity(self, COMPANY, business_purpose="Entwicklung von Software und Beratung")
		with self.assertRaises(frappe.ValidationError) as raised:
			company_identity.texts(COMPANY)
		self.assertIn("Business Purpose has 37 characters; ELSTER takes at most 25.", str(raised.exception))
		self.assertIn(MAINTAIN, str(raised.exception))
		for values, message in (
			({"filing_house_number": "12a"}, "12a is not a house number"),
			({"filing_postal_code": "8033"}, "8033 is not a German postal code"),
			({"filing_town": "Łódź"}, "Town contains characters ELSTER does not take"),
		):
			with self.subTest(values=values):
				change_identity(self, COMPANY, **values)
				with self.assertRaisesRegex(frappe.ValidationError, message):
					company_identity.address(COMPANY)
				set_identity(COMPANY, **{key: IDENTITY[key] for key in values})

	def test_the_managing_directors_sign_with_their_function(self):
		first, second = company_identity.directors(COMPANY)
		self.assertEqual(
			(first.name, first.role, first.signs, first.from_date),
			("Max Mustermann", "Geschäftsführer", True, date(2026, 1, 1)),
		)
		self.assertEqual((second.name, second.signs), ("Moritz Muster", False))

	def test_the_shareholders_with_their_numbers_converted_by_erp_germany(self):
		"""erp_germany.tax_ids converts the Steuernummer of the notice of Bayern; the 13-digit form needs no state."""
		first, second = company_identity.shareholders(COMPANY)
		self.assertEqual(
			(first.name, first.kind, first.percent, first.nominal_amount, first.tax_number, first.idnr),
			(
				"Erika Mustermann",
				ShareholderKind.NATURAL_PERSON,
				Decimal(60),
				Decimal(15000),
				"9123045678903",
				"11234567890",
			),
		)
		self.assertEqual((first.street, first.postal_code_and_town), ("Musterweg 2", "80331 München"))
		self.assertEqual(
			(second.kind, second.tax_number, second.wid_nr, second.postal_code_and_town),
			(ShareholderKind.CORPORATION, "9123045678911", "DE123456789", None),
		)

	def test_shares_that_do_not_add_up_are_refused_when_a_filing_reads_them(self):
		change_identity(self, COMPANY, shareholders=[{**SHAREHOLDER, "percent": 58}, CORPORATE_SHAREHOLDER])
		with self.assertRaisesRegex(frappe.ValidationError, "add up to 98 %; ELSTER takes 99 to 100 %"):
			company_identity.shareholders(COMPANY)

	def test_the_betriebsstaetten_with_gemeindeschluessel_and_hebenummer(self):
		(place,) = company_identity.establishments(COMPANY)
		self.assertEqual(
			(place.municipality, place.postal_code, place.ags, place.hebenummer, place.from_date),
			("München", "80331", "09162000", "4711", date(2026, 1, 1)),
		)

	def test_each_scope_has_its_steuernummer_at_its_finanzamt(self):
		"""Two Steuernummern at two Finanzämter: the Umsatzsteuer goes under the one, Körperschaft- and Gewerbesteuer
		and the E-Bilanz under the other."""
		day = date(2026, 12, 31)
		vat = company_identity.tax_number(COMPANY, day, Scope.VAT)
		income = company_identity.tax_number(COMPANY, day, Scope.INCOME)
		self.assertEqual(
			(vat.number, vat.elster, vat.tax_office),
			("123/456/78901", ELSTER_TAX_NUMBER, "Finanzamt München"),
		)
		self.assertEqual(
			(income.number, income.elster, income.tax_office_number, income.tax_office),
			("124/456/78902", "9124045678902", "9124", "Finanzamt Musterstadt"),
		)
		self.assertEqual(company_identity.economic_id(COMPANY, day), "DE123456788")
		self.assertIsNone(company_identity.tax_number(COMPANY, date(1999, 12, 31), Scope.VAT))
		with self.assertRaises(frappe.ValidationError) as raised:
			company_identity.required_tax_number(COMPANY, date(1999, 12, 31), Scope.INCOME)
		self.assertIn(MAINTAIN, str(raised.exception))

	def test_the_printout_of_a_filing_shows_its_steuernummer_to_whoever_may_read_the_filing(self):
		"""The printout is the filing as sent: an Accounts User, who may read the Körperschaftsteuererklärung but not
		permission level 1 of Company, sees the Steuernummer it goes under; a user who may not read the filing sees
		none, and neither sees it outside a filing (tax_number_for_display)."""
		doc = frappe._dict(
			doctype="Corporate Income Tax Return", company=COMPANY, to_date="2026-12-31", year=2026
		)
		expected = {
			"number": "124/456/78902",
			"elster": "9124045678902",
			"tax_office": "Finanzamt Musterstadt",
		}
		self.assertEqual(company_identity.steuerbote_tax_number(doc, "Income and Trade Taxes"), expected)
		self.assertEqual(company_identity.steuerbote_tax_number(frappe._dict(company=COMPANY), "VAT"), {})
		make_user(ACCOUNTANT, "Accounts User")
		with self.set_user(ACCOUNTANT):
			self.assertEqual(company_identity.steuerbote_tax_number(doc, "Income and Trade Taxes"), expected)
			self.assertIsNone(company_identity.tax_number_for_display(COMPANY, date(2026, 12, 31), Scope.VAT))
			self.assertEqual(
				company_identity.tax_number(COMPANY, date(2026, 12, 31), Scope.VAT).elster, ELSTER_TAX_NUMBER
			)
		make_user(OUTSIDER, "Sales User")
		with self.set_user(OUTSIDER):
			self.assertEqual(company_identity.steuerbote_tax_number(doc, "Income and Trade Taxes"), {})

	def test_the_regime_of_a_year_is_known_or_unknown_but_never_assumed(self):
		known = company_identity.regime(COMPANY, company_identity.year_day(2026))
		self.assertEqual(
			(known.small_business, known.received_consideration, known.permanent_extension),
			(False, False, True),
		)
		self.assertTrue(company_identity.regime(COMPANY, date(2027, 1, 1)).small_business)
		self.assertTrue(company_identity.regime(COMPANY, date(2028, 1, 1)).received_consideration)
		self.assertIsNone(company_identity.regime(COMPANY, date(2029, 1, 1)))
		periods = company_identity.regimes(COMPANY, date(2019, 1, 1), date(2029, 12, 31))
		self.assertIsNone(company_identity.regime_on(periods, date(2019, 12, 31)))
		self.assertTrue(company_identity.regime_on(periods, date(2027, 6, 30)).small_business)

	def test_the_umsatzsteuererklaerung_reports_an_unknown_regime_and_computes_received_consideration(self):
		"""A year with an unknown day is an error naming the day and where to maintain it; taxation by received
		consideration is none, since the return computes it and states it in Kz 133."""
		for year, code in (
			(2026, None),
			(2027, None),
			(2028, None),
			(2029, "SB-BESTEUERUNG-UNBEKANNT"),
		):
			found = regime_findings(COMPANY, year, company_identity.year_regime(COMPANY, year))
			with self.subTest(year=year):
				self.assertEqual([finding.code for finding in found], [code] if code else [])
				for finding in found:
					self.assertEqual(finding.values, (COMPANY, f"01.01.{year}"))
		(unknown,) = regime_findings(
			COMPANY,
			2029,
			company_identity.YearRegime(company_identity.YearStatus.UNKNOWN, unknown_day=date(2029, 1, 1)),
		)
		self.assertEqual(unknown.template, company_identity.REGIME_UNKNOWN)
		self.assertIn("Legal and Tax of the company {0}", unknown.template)

	def test_kz136_takes_the_day_of_the_switch_and_refuses_another(self):
		"""In a year partly of a Kleinunternehmer Kz 136 takes the day of the switch the regime knows; an empty or
		another day is an error, so that the return never contradicts the regime."""
		partly = company_identity.YearRegime(company_identity.YearStatus.PARTLY, switch_day=date(2026, 8, 5))
		self.assertEqual(switch_day_of(partly, None), date(2026, 8, 5))
		self.assertEqual(switch_day_of(partly, date(2026, 9, 1)), date(2026, 9, 1))
		regular = company_identity.YearRegime(company_identity.YearStatus.REGULAR)
		self.assertIsNone(switch_day_of(regular, None))
		for kz136, codes in (
			(date(2026, 8, 5), ["SB-KLEINUNTERNEHMER-TEILJAHR"]),
			(date(2026, 9, 1), ["SB-KLEINUNTERNEHMER-TEILJAHR", "SB-KZ136-BESTEUERUNG"]),
			(None, ["SB-KLEINUNTERNEHMER-TEILJAHR", "SB-KZ136-BESTEUERUNG"]),
		):
			with self.subTest(kz136=kz136):
				found = regime_findings(COMPANY, 2026, partly, kz136)
				self.assertEqual([finding.code for finding in found], codes)
				self.assertTrue(all(finding.severity.name == "ERROR" for finding in found[1:]))

	def test_a_year_unknown_only_for_want_of_a_date_of_establishment_asks_for_that_date(self):
		regime = company_identity.YearRegime(
			company_identity.YearStatus.UNKNOWN, unknown_day=date(2026, 1, 1), first_row_day=date(2026, 7, 1)
		)
		(found,) = regime_findings(COMPANY, 2026, regime)
		self.assertEqual(
			(found.code, found.template, found.values),
			(
				"SB-BESTEUERUNG-UNBEKANNT",
				company_identity.REGIME_BEFORE_FIRST_ROW,
				(COMPANY, 2026, "01.07.2026"),
			),
		)
		self.assertIn("Date of Establishment", found.template)
