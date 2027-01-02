"""The identity of a company as the filings read it from ERP-Germany (steuerbote/steuerbote/company_identity.py): the
Steuernummer in the 13 digits of ELSTER for every state, by the one conversion of the family (erp_germany.tax_ids),
the scope and the Finanzamt a filing goes under, the tax regime in three states, the private data past permission
level 1 only for what builds a filing, ERiC's check of a new Steuernummer when the company is saved, and the
Voranmeldung that holds where the regime is unknown."""

from datetime import date
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from steuerbote.steuerbote import company_identity
from steuerbote.steuerbote.company_identity import Scope, filing_day
from steuerbote.steuerbote.doctype.elster_transmission.transmission import vat_return_tax_number
from steuerbote.steuerbote.doctype.vat_return.vat_return import has_dauerfrist, period_regime
from steuerbote.steuerbote.doctype.vat_return_settings.vat_return_settings import own_vat_id
from steuerbote.tests.helpers import (
	insert_record,
	make_account,
	make_company,
	make_mapping,
	make_settings,
	make_user,
	post_journal_entry,
	regime_rows,
	set_identity,
	tax_number_row,
)
from steuerbote.ustva import Period, Taxation
from steuerbote.ustva.obligations import PeriodRegime

COMPANY = "Steuerbote Test Identität Umsatzsteuer GmbH"
STATES_COMPANY = "Steuerbote Test Bundesländer GmbH"
ACCOUNTANT = "steuerbote-identitaet-ust-buchhaltung@example.com"
AFTER_2026 = "2027-01-04 09:00:00"
ERIC_CHECK = "steuerbote.steuerbote.doctype.vat_return.transmission_adapter.steuernummer_valid"

# One invented Steuernummer per state, as the Finanzamt prints it and in the 13 digits of ELSTER: the examples the
# conversion of Steuerbote was tested with before ERP-Germany took it over, which it must convert alike.
EXAMPLES = {
	"Baden-Württemberg": ("12/345/67890", "2812034567890"),
	"Bayern": ("123/456/78901", "9123045678901"),
	"Berlin": ("21/345/67890", "1121034567890"),
	"Brandenburg": ("048/123/45678", "3048012345678"),
	"Bremen": ("71/345/67890", "2471034567890"),
	"Hamburg": ("41/345/67890", "2241034567890"),
	"Hessen": ("012/345/67890", "2612034567890"),
	"Mecklenburg-Vorpommern": ("081/234/56789", "4081023456789"),
	"Niedersachsen": ("51/345/67890", "2351034567890"),
	"Nordrhein-Westfalen": ("123/4567/8901", "5123045678901"),
	"Rheinland-Pfalz": ("61/345/67890", "2761034567890"),
	"Saarland": ("012/345/67890", "1012034567890"),
	"Sachsen": ("201/234/56789", "3201023456789"),
	"Sachsen-Anhalt": ("101/234/56789", "3101023456789"),
	"Schleswig-Holstein": ("81/345/67890", "2181034567890"),
	"Thüringen": ("151/234/56789", "4151023456789"),
}
ACCOUNTS = {
	"8400": ("Erlöse 19 % USt", "Income"),
	"1776": ("Umsatzsteuer 19 %", "Liability"),
	"1400": ("Forderungen aus Lieferungen und Leistungen", "Asset"),
}


class IntegrationTestCompanyIdentity(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_company(COMPANY, "STIU")
		cls.account = {
			number: make_account(COMPANY, number, name, root_type)
			for number, (name, root_type) in ACCOUNTS.items()
		}
		with patch(ERIC_CHECK, return_value=None):
			make_settings(
				COMPANY, [(2026, "monthly", 1)], street="Hauptstraße 1", postal_code="80331", city="München"
			)
		make_mapping(COMPANY)
		make_company(STATES_COMPANY, "STBL")

	def setUp(self):
		super().setUp()
		self.enterContext(patch(ERIC_CHECK, return_value=None))

	def restore_identity(self) -> None:
		self.addCleanup(
			set_identity,
			COMPANY,
			tax_registrations=[tax_number_row()],
			tax_regimes=regime_rows(),
			tax_id=None,
		)

	def test_every_state_converts_its_steuernummer_as_before(self):
		"""ERP-Germany fills the 13 digits when the company is saved, and the filings take them; for the example of each
		state they are the digits the conversion of Steuerbote gave."""
		for state, (notice, elster) in EXAMPLES.items():
			with self.subTest(state=state):
				set_identity(STATES_COMPANY, tax_registrations=[tax_number_row(notice, state)])
				found = company_identity.tax_number(STATES_COMPANY, date(2026, 6, 30), Scope.VAT)
				self.assertEqual((found.number, found.elster), (notice, elster))
				self.assertEqual(company_identity.elster_tax_number(state, notice), elster)

	def test_a_filing_takes_the_number_of_its_scope_else_the_one_for_all_taxes(self):
		"""Two Steuernummern at different Finanzämter: the Voranmeldung goes under that for VAT, the
		Körperschaftsteuererklärung under that for income and trade taxes, each to its Finanzamt."""
		self.restore_identity()
		set_identity(
			COMPANY,
			tax_registrations=[
				tax_number_row(scope="VAT", tax_office="Finanzamt Musterstadt"),
				tax_number_row(
					"181/815/08155", scope="Income and Trade Taxes", tax_office="Finanzamt Beispielstadt"
				),
			],
		)
		day = date(2026, 12, 31)
		vat = company_identity.tax_number(COMPANY, day, Scope.VAT)
		income = company_identity.tax_number(COMPANY, day, Scope.INCOME)
		self.assertEqual(
			(vat.elster, vat.tax_office, vat.tax_office_number),
			("9123045678901", "Finanzamt Musterstadt", "9123"),
		)
		self.assertEqual(
			(income.elster, income.tax_office, income.tax_office_number),
			("9181081508155", "Finanzamt Beispielstadt", "9181"),
		)
		set_identity(COMPANY, tax_registrations=[tax_number_row()])
		self.assertEqual(company_identity.tax_number(COMPANY, day, Scope.INCOME).elster, "9123045678901")

	def test_a_number_counts_on_the_days_of_its_validity(self):
		self.restore_identity()
		set_identity(
			COMPANY,
			tax_registrations=[
				tax_number_row(valid_from="2020-01-01", valid_to="2026-06-30"),
				tax_number_row("181/815/08155", valid_from="2026-07-01"),
			],
		)
		self.assertEqual(
			company_identity.tax_number(COMPANY, date(2026, 6, 30), Scope.VAT).elster, "9123045678901"
		)
		self.assertEqual(
			company_identity.tax_number(COMPANY, date(2026, 7, 1), Scope.VAT).elster, "9181081508155"
		)
		self.assertIsNone(company_identity.tax_number(COMPANY, date(2019, 12, 31), Scope.VAT))
		with self.assertRaisesRegex(frappe.ValidationError, "has no Steuernummer for VAT"):
			company_identity.required_tax_number(COMPANY, date(2019, 12, 31), Scope.VAT)

	def test_the_day_of_a_filing_is_the_last_day_of_its_period_and_the_sending_day_picks_the_number(self):
		self.restore_identity()
		set_identity(
			COMPANY,
			tax_registrations=[
				tax_number_row(valid_to="2026-06-30"),
				tax_number_row("181/815/08155", valid_from="2026-07-01"),
			],
		)
		june = frappe._dict(company=COMPANY, to_date="2026-06-30", year=2026)
		extension = frappe._dict(company=COMPANY, year=2027)
		self.assertEqual(filing_day(june), date(2026, 6, 30))
		self.assertEqual(filing_day(extension), date(2027, 1, 1))
		with self.freeze_time("2026-06-30 09:00:00"):
			self.assertEqual(vat_return_tax_number(COMPANY, filing_day(june)), "9123045678901")
		with self.freeze_time("2027-01-04 09:00:00"):
			self.assertEqual(vat_return_tax_number(COMPANY, filing_day(june)), "9181081508155")
			self.assertEqual(vat_return_tax_number(COMPANY, filing_day(extension)), "9181081508155")

	def test_a_filing_reads_the_steuernummer_for_a_user_who_may_not_see_it(self):
		"""An Accounts User may make a Voranmeldung but not read permission level 1 of Company: what builds the filing
		reads the number past it, what shows it to the user does not."""
		make_user(ACCOUNTANT, "Accounts User")
		day = date(2026, 6, 30)
		with self.set_user(ACCOUNTANT):
			self.assertEqual(company_identity.tax_number(COMPANY, day, Scope.VAT).elster, "9123045678901")
			self.assertIsNone(company_identity.tax_number_for_display(COMPANY, day, Scope.VAT))
		self.assertEqual(
			company_identity.tax_number_for_display(COMPANY, day, Scope.VAT).number, "123/456/78901"
		)

	def test_the_regime_has_three_states(self):
		self.restore_identity()
		set_identity(
			COMPANY, tax_regimes=regime_rows(extended=[2026], received=[2027], first=2026, last=2027)
		)
		self.assertEqual(
			company_identity.regime(COMPANY, date(2026, 3, 1)),
			company_identity.Regime(
				small_business=False, received_consideration=False, permanent_extension=True
			),
		)
		self.assertTrue(company_identity.regime(COMPANY, date(2027, 3, 1)).received_consideration)
		self.assertIsNone(company_identity.regime(COMPANY, date(2025, 12, 31)))
		self.assertEqual(period_regime(COMPANY, Period.month(2026, 3)), PeriodRegime(False, True))
		self.assertIsNone(period_regime(COMPANY, Period.month(2028, 1)))
		self.assertTrue(has_dauerfrist(COMPANY, Period.month(2026, 3)))
		self.assertFalse(has_dauerfrist(COMPANY, Period.month(2027, 3)))
		self.assertFalse(has_dauerfrist(COMPANY, Period.month(2028, 1)))
		self.assertEqual(
			[
				(period.first, period.last, period.regime.permanent_extension)
				for period in company_identity.regimes(COMPANY, date(2025, 1, 1), date(2027, 6, 30))
			],
			[(date(2026, 1, 1), date(2026, 12, 31), True), (date(2027, 1, 1), date(2027, 12, 31), False)],
		)

	def new_return(self, month: int):
		doc = frappe.get_doc(
			{
				"doctype": "VAT Return",
				"company": COMPANY,
				"year": 2026,
				"rhythm": "monthly",
				"period_index": month,
			}
		).insert()
		self.addCleanup(frappe.delete_doc, "VAT Return", doc.name, force=True)
		return doc

	def calculated(self, month: int):
		a = self.account
		post_journal_entry(
			COMPANY, f"2026-{month:02d}-10", [(a["1400"], 119, 0), (a["8400"], 0, 100), (a["1776"], 0, 19)]
		)
		doc = self.new_return(month)
		doc.calculate()
		doc.reload()
		return doc

	def test_a_voranmeldung_whose_regime_is_unknown_holds_and_keeps_the_earlier_deadline(self):
		self.enterContext(self.freeze_time(AFTER_2026, tick=True))
		self.restore_identity()
		set_identity(COMPANY, tax_regimes=regime_rows(first=2027, last=2027))
		doc = self.calculated(5)
		self.assertEqual((doc.ready, doc.status), (0, "Berechnet"))
		self.assertIn("BESTEUERUNG-UNBEKANNT", [row.code for row in doc.hints])
		self.assertEqual(str(doc.deadline), "2026-06-10")

	def held(self, month: int, code: str) -> None:
		"""Berechnen leaves no amount of the ledger and names the code, and no remark lets the return be filed, checked
		through ERiC, sent or made into the file for Mein ELSTER."""
		doc = self.calculated(month)
		self.assertEqual((doc.ready, doc.status, doc.taxation or ""), (0, "Berechnet", ""))
		self.assertEqual([row.code for row in doc.hints], [code])
		self.assertEqual((doc.kennzahlen, doc.checks, doc.unmapped, doc.comparison), ([], [], [], []))
		doc.remarks = "Von der Steuerberatung geprüft"
		doc.save()
		for check in (doc._check_fit_for_filing, doc.check_transmittable, doc._require_import_file):
			with self.subTest(check=check.__name__), self.assertRaises(company_identity.TaxationUnsettled):
				check()

	def test_no_remark_lifts_the_hold_of_an_unknown_regime_and_the_return_has_no_amounts(self):
		self.enterContext(self.freeze_time(AFTER_2026, tick=True))
		self.restore_identity()
		set_identity(COMPANY, tax_regimes=regime_rows(first=2027, last=2027))
		self.held(1, "BESTEUERUNG-UNBEKANNT")

	def test_a_period_before_the_first_row_of_its_year_holds_although_the_year_is_known(self):
		self.enterContext(self.freeze_time(AFTER_2026, tick=True))
		self.restore_identity()
		(row,) = regime_rows(first=2026, last=2026)
		set_identity(COMPANY, tax_regimes=[{**row, "from_date": "2026-07-01"}])
		self.held(2, "BESTEUERUNG-UNBEKANNT")

	def test_a_year_with_both_taxations_holds(self):
		"""The permission of § 20 UStG covers the whole calendar year (UStAE 20.1 Abs. 1 Satz 4)."""
		self.enterContext(self.freeze_time(AFTER_2026, tick=True))
		self.restore_identity()
		set_identity(COMPANY, tax_regimes=self.mixed(2026))
		self.held(3, "BESTEUERUNG-GEMISCHT")

	@staticmethod
	def mixed(year: int) -> list[dict]:
		(row,) = regime_rows(first=year, last=year)
		return [
			{**row, "to_date": f"{year}-06-30"},
			{**row, "from_date": f"{year}-07-01", "vat_taxation": "Received Consideration"},
		]

	def test_a_held_return_is_calculated_again_once_the_regime_is_entered(self):
		"""The empty return of a year that turns out to be Soll is no nil return: it is filed only after Berechnen."""
		self.enterContext(self.freeze_time(AFTER_2026, tick=True))
		self.restore_identity()
		set_identity(COMPANY, tax_regimes=[])
		doc = self.calculated(4)
		set_identity(COMPANY, tax_regimes=regime_rows())
		doc.remarks = "Nachgetragen"
		doc.save()
		with self.assertRaisesRegex(frappe.ValidationError, "so it holds no Kennzahlen: calculate it again"):
			doc._check_fit_for_filing()
		doc.calculate()
		doc.reload()
		self.assertEqual(doc.taxation, "Soll")
		self.assertIn("81", [row.kennzahl for row in doc.kennzahlen])
		doc._check_fit_for_filing()

	def test_the_taxation_of_a_year_comes_from_the_known_days_of_the_year(self):
		self.restore_identity()
		(row,) = regime_rows(first=2027, last=2027, received=[2027])
		set_identity(COMPANY, tax_regimes=[*self.mixed(2026), {**row, "from_date": "2027-05-12"}])
		self.assertIs(company_identity.year_taxation(COMPANY, 2027), Taxation.IST)
		self.assertIs(company_identity.settled_taxation(COMPANY, 2027), Taxation.IST)
		for year, sentence in (
			(2025, "is unknown"),
			(2026, "changes between agreed and received consideration"),
		):
			with self.subTest(year=year):
				self.assertIsNone(company_identity.settled_taxation(COMPANY, year))
				with self.assertRaisesRegex(company_identity.TaxationUnsettled, sentence):
					company_identity.year_taxation(COMPANY, year)

	def test_whether_the_rows_of_a_mapping_may_be_compared_with_a_year(self):
		"""A year without a row is compared as one of Soll, the rule of § 16 Abs. 1 Satz 1 UStG, as before the taxation
		was read; a year of the other taxation or of both never is."""
		days = [(date(2026, 1, 1), date(2026, 6, 30)), (date(2026, 7, 1), None)]
		for received, expected in (
			([False, False], (True, False)),
			([True, True], (False, True)),
			([False, True], (False, False)),
			([], (True, False)),
		):
			rows = tuple(
				company_identity.RegimePeriod(
					first,
					last,
					company_identity.Regime(
						small_business=False, received_consideration=ist, permanent_extension=False
					),
				)
				for (first, last), ist in zip(days, received, strict=False)
			)
			with self.subTest(received=received):
				with patch.object(company_identity, "regimes", return_value=rows):
					found = tuple(
						company_identity.comparable(COMPANY, 2026, taxation)
						for taxation in (Taxation.SOLL, Taxation.IST)
					)
				self.assertEqual(found, expected)

	def test_the_days_of_a_small_business_do_not_mix_the_taxation_of_a_year(self):
		"""A Kleinunternehmer calculates no Umsatzsteuer (§ 19 Abs. 1 UStG), so the taxation its row names taxes nothing:
		the year has the taxation of its regular days, and that of the row where it has none."""
		self.restore_identity()
		(row,) = regime_rows(first=2026, last=2026)
		small = {**row, "to_date": "2026-06-30", "small_business": 1}
		regular = {**row, "from_date": "2026-07-01"}
		received = {"vat_taxation": "Received Consideration"}
		for rows, taxation in (
			([small, {**regular, **received}], Taxation.IST),
			([{**small, **received}, regular], Taxation.SOLL),
			([{**row, **received, "small_business": 1}], Taxation.IST),
		):
			with self.subTest(taxation=taxation, rows=len(rows)):
				set_identity(COMPANY, tax_regimes=rows)
				self.assertIs(company_identity.year_taxation(COMPANY, 2026), taxation)
				self.assertIs(company_identity.settled_taxation(COMPANY, 2026), taxation)

	def test_a_row_without_a_taxation_steuerbote_knows_reads_as_unknown(self):
		self.restore_identity()
		name = frappe.db.get_value("Company Tax Regime", {"parent": COMPANY, "from_date": "2026-01-01"})
		frappe.db.set_value("Company Tax Regime", name, "vat_taxation", "Something Else")
		frappe.clear_document_cache("Company", COMPANY)
		self.assertIsNone(company_identity.regime(COMPANY, date(2026, 3, 1)))
		with self.assertRaises(company_identity.TaxationUnsettled):
			company_identity.year_taxation(COMPANY, 2026)

	def test_a_voranmeldung_by_received_consideration_is_not_computed_with_a_mapping_for_soll(self):
		"""The mapping reads the agreed Entgelte from the revenue accounts, so Berechnen refuses it for a year the regime
		taxes by received consideration and leaves no amount."""
		self.enterContext(self.freeze_time(AFTER_2026, tick=True))
		self.restore_identity()
		set_identity(COMPANY, tax_regimes=regime_rows(received=[2026]))
		doc = self.new_return(6)
		with self.assertRaisesRegex(frappe.ValidationError, "is for the taxation Soll, but the tax regime"):
			doc.calculate()
		doc.reload()
		self.assertEqual((doc.ready, doc.status, doc.kennzahlen), (0, "Entwurf", []))

	def test_the_dauerfristverlaengerung_of_the_regime_moves_the_deadline(self):
		self.restore_identity()
		set_identity(COMPANY, tax_regimes=regime_rows(extended=[2026]))
		self.assertEqual(str(self.new_return(7).deadline), "2026-09-10")

	def test_eric_checks_a_new_or_changed_steuernummer_when_the_company_is_saved(self):
		self.restore_identity()
		with patch(ERIC_CHECK, return_value=False) as checked:
			with self.assertRaisesRegex(
				frappe.ValidationError, "ERiC refuses the Steuernummer 181/815/08155"
			):
				set_identity(COMPANY, tax_registrations=[tax_number_row("181/815/08155")])
			checked.assert_called_once_with("9181081508155")
		with patch(ERIC_CHECK, return_value=False) as checked:
			set_identity(COMPANY, business_purpose="Beratung")
			checked.assert_not_called()

	def test_the_own_vat_id_is_the_tax_id_of_the_company_with_a_check_digit_that_fits(self):
		self.restore_identity()
		set_identity(COMPANY, tax_id="de 987 654 328")
		self.assertEqual(own_vat_id(COMPANY), "DE987654328")
		set_identity(COMPANY, tax_id="DE987654321")
		self.assertIsNone(own_vat_id(COMPANY))
		set_identity(COMPANY, tax_id="ATU12345678")
		self.assertIsNone(own_vat_id(COMPANY))
		set_identity(COMPANY, tax_id=None)
		self.assertIsNone(own_vat_id(COMPANY))

	def test_the_antrag_records_the_extension_of_its_year_through_erp_germany(self):
		"""ERP-Germany's write function for sister apps takes the extension for the calendar year, past the user's
		permission on Company and with the filing and its day as the reason; an ERP-Germany without the function writes
		nothing."""
		import erp_germany.identity

		self.assertTrue(hasattr(erp_germany.identity, company_identity.RECORD_TAX_REGIME))
		with patch.object(company_identity, "_function", side_effect=AttributeError):
			self.assertEqual(
				company_identity.record_extension(COMPANY, 2027, "DFV-2027-00001"),
				company_identity.UNAVAILABLE,
			)
		with patch.object(erp_germany.identity, company_identity.RECORD_TAX_REGIME) as record:
			self.assertEqual(
				company_identity.record_extension(COMPANY, 2027, "DFV-2027-00001"), company_identity.RECORDED
			)
		record.assert_called_once_with(
			COMPANY,
			date(2027, 1, 1),
			date(2027, 12, 31),
			permanent_extension=True,
			reason="DFV-2027-00001",
			ignore_permissions=True,
		)

	def test_a_refusal_of_erp_germany_never_stops_the_antrag(self):
		"""A refusal (TaxRegimeRefused) comes back as its code and any other failure as NOT_RECORDED, never as an error
		and rolled back to a savepoint, so the Antrag is filed either way."""
		import erp_germany.identity

		for code in (company_identity.UNKNOWN_DAYS, company_identity.COMPANY_NOT_SAVED, "tax_regime.nothing"):
			refusing = patch.object(
				erp_germany.identity,
				company_identity.RECORD_TAX_REGIME,
				side_effect=erp_germany.identity.TaxRegimeRefused(code, "refused"),
			)
			with self.subTest(code=code), refusing:
				self.assertEqual(company_identity.record_extension(COMPANY, 2027, "DFV-2027-00001"), code)
		broken = patch.object(
			erp_germany.identity, company_identity.RECORD_TAX_REGIME, side_effect=KeyError("x")
		)
		with broken:
			self.assertEqual(
				company_identity.record_extension(COMPANY, 2027, "DFV-2027-00001"),
				company_identity.NOT_RECORDED,
			)

	def test_the_setup_step_lists_a_filed_antrag_whose_extension_the_regime_lacks(self):
		from steuerbote.steuerbote.deadlines import extensions_not_recorded

		self.restore_identity()
		set_identity(COMPANY, tax_regimes=regime_rows(extended=[2026]))
		for year in (2026, 2027):
			name = insert_record(
				"VAT Return Extension", name=f"STIU-DFV-{year}", company=COMPANY, year=year, docstatus=1
			)
			self.addCleanup(frappe.db.delete, "VAT Return Extension", {"name": name})
		self.assertEqual(extensions_not_recorded(COMPANY, 2027), [("STIU-DFV-2027", 2027)])
		self.assertEqual(extensions_not_recorded(COMPANY, 2026), [])

	def test_a_managing_director_signs_with_the_title_of_the_officer_row_once_erp_germany_has_it(self):
		"""Seam OFFICER_TITLE: a title on the officer row, such as Geschäftsführerin, is the function the Jahresabschluss
		proposes; without one it is Geschäftsführer, and either stays editable on the document."""
		rows = [
			frappe._dict(
				idx=1,
				officer_name="Erika Mustermann",
				role="Managing Director",
				from_date="2026-01-01",
				signs_annual_accounts=1,
				officer_title="Geschäftsführerin",
			),
			frappe._dict(
				idx=2,
				officer_name="Max Mustermann",
				role="Managing Director",
				from_date="2026-01-01",
				signs_annual_accounts=1,
			),
		]
		with patch.object(company_identity, "_officer_rows", return_value=rows):
			self.assertEqual(
				[director.role for director in company_identity.directors(COMPANY)],
				["Geschäftsführerin", "Geschäftsführer"],
			)

	def test_a_year_is_small_business_only_where_every_day_of_it_is(self):
		"""Since 2025 the status ends with the turnover that exceeds 100,000 euros (§ 19 Abs. 1 Satz 1 UStG): a regime
		small business until July and regular from 5 August makes the year partly of a Kleinunternehmer, with the day of
		the switch; a founding year counts from the Date of Establishment, and a gap is unknown."""
		self.restore_identity()
		kept = frappe.db.get_value("Company", COMPANY, "date_of_establishment")
		self.addCleanup(frappe.db.set_value, "Company", COMPANY, "date_of_establishment", kept)
		frappe.db.set_value("Company", COMPANY, "date_of_establishment", "2025-05-01")
		small = {"vat_taxation": "Agreed Consideration", "permanent_extension": 0}
		set_identity(
			COMPANY,
			tax_regimes=[
				{**small, "from_date": "2025-05-01", "to_date": "2026-08-04", "small_business": 1},
				{**small, "from_date": "2026-08-05", "to_date": "2027-06-30", "small_business": 0},
				{**small, "from_date": "2027-08-01", "small_business": 0},
			],
		)
		self.assertEqual(
			company_identity.year_regime(COMPANY, 2025).status, company_identity.YearStatus.SMALL
		)
		partly = company_identity.year_regime(COMPANY, 2026)
		self.assertEqual(
			(partly.status, partly.switch_day), (company_identity.YearStatus.PARTLY, date(2026, 8, 5))
		)
		gap = company_identity.year_regime(COMPANY, 2027)
		self.assertEqual(
			(gap.status, gap.unknown_day), (company_identity.YearStatus.UNKNOWN, date(2027, 7, 1))
		)
		self.assertEqual(
			company_identity.year_regime(COMPANY, 2028).status, company_identity.YearStatus.REGULAR
		)
		self.assertEqual(
			company_identity.year_regime(COMPANY, 2024).status, company_identity.YearStatus.UNKNOWN
		)

	def test_days_before_the_first_row_of_the_regime_are_unknown_unless_the_company_had_not_begun(self):
		"""A company that exists since 2019 and enters its regime from 1 July on has an unknown first half; without a
		Date of Establishment every day before the first row is unknown, the founding year among them."""
		self.restore_identity()
		kept = frappe.db.get_value("Company", COMPANY, "date_of_establishment")
		self.addCleanup(frappe.db.set_value, "Company", COMPANY, "date_of_establishment", kept)
		set_identity(
			COMPANY,
			tax_regimes=[
				{
					"from_date": "2026-07-01",
					"small_business": 0,
					"vat_taxation": "Agreed Consideration",
					"permanent_extension": 0,
				}
			],
		)
		for began in ("2019-03-01", None):
			with self.subTest(began=began):
				frappe.db.set_value("Company", COMPANY, "date_of_establishment", began)
				found = company_identity.year_regime(COMPANY, 2026)
				self.assertEqual(
					(found.status, found.unknown_day), (company_identity.YearStatus.UNKNOWN, date(2026, 1, 1))
				)
				# Without a Date of Establishment the advice is that date, not a row before the company may have existed.
				self.assertEqual(found.first_row_day, None if began else date(2026, 7, 1))
		frappe.db.set_value("Company", COMPANY, "date_of_establishment", "2026-07-01")
		self.assertEqual(
			company_identity.year_regime(COMPANY, 2026).status, company_identity.YearStatus.REGULAR
		)

	def test_the_dauerfristverlaengerung_of_a_founding_year_asks_the_day_the_company_began(self):
		"""A company founded on 12 May with its Steuernummer and regime from then on: its first rule starts in May, the
		form of the year asks about 12 May, not 1 January, and records the extension from that day on, monthly or with
		a quarter from April alike."""
		self.restore_identity()
		founded = make_company("Steuerbote Test Gründung GmbH", "STGR")
		frappe.db.set_value("Company", founded, "date_of_establishment", "2026-05-12")
		self.addCleanup(frappe.db.set_value, "Company", founded, "date_of_establishment", None)
		self.addCleanup(frappe.delete_doc_if_exists, "VAT Return Settings", founded)
		set_identity(
			founded,
			tax_registrations=[tax_number_row(valid_from="2026-05-12")],
			tax_regimes=[
				{
					"from_date": "2026-05-12",
					"small_business": 0,
					"vat_taxation": "Agreed Consideration",
					"permanent_extension": 0,
				}
			],
		)
		for rhythm, month in (("monthly", 5), ("quarterly", 4)):
			with self.subTest(rhythm=rhythm):
				frappe.delete_doc_if_exists("VAT Return Settings", founded)
				make_settings(founded, [(2026, rhythm, month)])
				self.assertEqual(company_identity.extension_day(founded, 2026), date(2026, 5, 12))
				self.assertEqual(company_identity.extension_day(founded, 2027), date(2027, 1, 1))
		extension = frappe._dict(company=founded, year=2026, identity_day=lambda: date(2026, 5, 12))
		self.assertEqual(vat_return_tax_number(founded, filing_day(extension)), "9123045678901")
		import erp_germany.identity

		with patch.object(erp_germany.identity, company_identity.RECORD_TAX_REGIME) as record:
			company_identity.record_extension(founded, 2026, "DFV-2026-00001")
		self.assertEqual(record.call_args.args[1:], (date(2026, 5, 12), date(2026, 12, 31)))

	def test_a_filing_sent_after_a_change_of_office_goes_to_the_new_office(self):
		"""§ 26 Satz 1 AO: the new Finanzamt is competent from the change on, for earlier periods as well. A return for
		June sent after the move on 1 July goes under the new Steuernummer, in either scope; the company must have had a
		Steuernummer for the period."""
		self.restore_identity()
		set_identity(
			COMPANY,
			tax_registrations=[
				tax_number_row(valid_to="2026-06-30"),
				tax_number_row("181/815/08155", valid_from="2026-07-01"),
			],
		)
		june = date(2026, 6, 30)
		with self.freeze_time("2026-07-15 09:00:00"):
			for scope in (Scope.VAT, Scope.INCOME):
				with self.subTest(scope=scope):
					self.assertEqual(
						company_identity.sending_tax_number(COMPANY, june, scope).elster, "9181081508155"
					)
			self.assertEqual(vat_return_tax_number(COMPANY, june), "9181081508155")
			with self.assertRaisesRegex(frappe.ValidationError, "has no Steuernummer for VAT"):
				company_identity.sending_tax_number(COMPANY, date(1999, 12, 31), Scope.VAT)
		with self.freeze_time("2026-06-20 09:00:00"):
			self.assertEqual(
				company_identity.sending_tax_number(COMPANY, june, Scope.VAT).elster, "9123045678901"
			)

	def test_the_print_of_a_sent_filing_shows_the_steuernummer_it_carried(self):
		self.restore_identity()
		set_identity(
			COMPANY,
			tax_registrations=[
				tax_number_row(valid_to="2026-06-30", tax_office="Finanzamt Musterstadt"),
				tax_number_row(
					"181/815/08155", valid_from="2026-07-01", tax_office="Finanzamt Beispielstadt"
				),
			],
		)
		doc = frappe._dict(doctype="VAT Return", company=COMPANY, to_date="2026-06-30", year=2026)
		doc.sent_tax_number = lambda: "9123045678901"
		with self.freeze_time("2026-07-15 09:00:00"):
			self.assertEqual(
				company_identity.steuerbote_tax_number(doc, "VAT"),
				{"number": "123/456/78901", "elster": "9123045678901", "tax_office": "Finanzamt Musterstadt"},
			)
			doc.sent_tax_number = lambda: None
			self.assertEqual(company_identity.steuerbote_tax_number(doc, "VAT")["elster"], "9181081508155")
