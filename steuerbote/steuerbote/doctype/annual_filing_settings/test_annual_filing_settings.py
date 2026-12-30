from datetime import date
from decimal import Decimal

import frappe
from frappe.model.document import Document
from frappe.tests import IntegrationTestCase
from frappe.translate import clear_cache as clear_translation_cache

from steuerbote.steuerbote.doctype.annual_filing_settings import annual_filing_settings as settings_module
from steuerbote.steuerbote.doctype.annual_filing_settings.rules import (
	CarryForwardKind,
	SizeClass,
	Tax,
)
from steuerbote.tests.helpers import make_account, make_company, make_settings, regime_rows, set_identity

# ERPNext's test records for Company and Account expect its setup wizard, which the app's test site never runs.
IGNORE_TEST_RECORD_DEPENDENCIES = ["Account", "Company", "Country", "Finance Book"]

COMPANY = "Steuerbote Test Jahresmeldungen GmbH"
# Has no VAT Return Settings.
OTHER_COMPANY = "Steuerbote Test Jahresmeldungen ohne Einstellungen GmbH"
AGS = "09162000"


class IntegrationTestAnnualFilingSettings(IntegrationTestCase):
	@classmethod
	def setUpClass(cls) -> None:
		super().setUpClass()
		make_company(COMPANY, "STJM")
		make_company(OTHER_COMPANY, "STJO")
		make_settings(COMPANY, [(2026, "monthly", 1)])
		cls.retained_earnings = make_account(COMPANY, "0860", "Gewinnvortrag vor Verwendung", "Equity")
		cls.bank = make_account(COMPANY, "1200", "Bank", "Asset")
		cls.other_equity = make_account(OTHER_COMPANY, "0860", "Gewinnvortrag vor Verwendung", "Equity")

	def setUp(self) -> None:
		super().setUp()
		for company in (COMPANY, OTHER_COMPANY):
			frappe.delete_doc_if_exists("Annual Filing Settings", company)

	def make(self, company: str = COMPANY, **values: object) -> Document:
		return frappe.get_doc({"doctype": "Annual Filing Settings", "company": company, **values})

	def test_one_document_per_company_named_after_it(self):
		settings = self.make().insert()
		self.assertEqual(settings.name, COMPANY)
		self.assertEqual((settings.accounting_standard, settings.kleinst_mode), ("HAOE", "Hinterlegung"))
		with self.assertRaises(frappe.DuplicateEntryError):
			self.make().insert()

	def test_refuses_a_text_of_the_steuerberatung_the_forms_would_not_take(self):
		for values, message in (
			({"advisor_street": "y" * 56}, "has 56 characters; ELSTER takes at most 55"),
			({"advisor_town": "Łódź"}, "contains characters ELSTER does not take"),
		):
			with self.subTest(values=values), self.assertRaisesRegex(frappe.ValidationError, message):
				self.make(**values).insert()

	def test_the_years_keep_one_row_each_in_the_order_of_the_years(self):
		settings = self.make(
			years=[
				{"year": 2027, "no_vat_return": 1, "no_vat_return_reason": "Released by the Finanzamt"},
				{"year": 2026, "advisor_prepares": 1, "early_request_kst": "2027-09-30"},
			]
		).insert()
		self.assertEqual([(row.idx, row.year) for row in settings.years], [(1, 2026), (2, 2027)])
		year = settings.year_settings(2026)
		self.assertTrue(year.advisor_prepares)
		self.assertEqual(year.early_request_kst, date(2027, 9, 30))
		self.assertTrue(settings.year_settings(2027).no_vat_return)
		self.assertIsNone(settings.year_settings(2025))
		settings.append("years", {"year": 2026})
		with self.assertRaisesRegex(frappe.ValidationError, "The year 2026 is entered twice."):
			settings.save()

	def test_the_finanzamt_asks_early_only_within_the_days_of_149_abs_4_ao(self):
		for row, message in (
			({"year": 2026, "early_request_ust": "2027-09-30"}, "only when a Steuerberatung prepares it"),
			(
				{"year": 2026, "advisor_prepares": 1, "early_request_gewst": "2027-07-30"},
				"for a day from 31. Juli 2027 on and before 29. Februar 2028",
			),
			({"year": 2026, "exempt_264_3": 1, "exempt_264_3_reason": "x"}, None),
		):
			with self.subTest(row=row):
				frappe.delete_doc_if_exists("Annual Filing Settings", COMPANY)
				if message is None:
					self.make(years=[row]).insert()
				else:
					with self.assertRaisesRegex(frappe.ValidationError, message):
						self.make(years=[row]).insert()

	def test_the_tax_regime_of_a_small_business_leaves_no_umsatzsteuererklaerung_to_ask_for_early(self):
		"""Whether the company is a Kleinunternehmer in a year, its tax regime in ERP-Germany says on the first day of the
		year; an unknown regime refuses nothing."""
		row = {"year": 2026, "advisor_prepares": 1, "early_request_ust": "2027-09-30"}
		self.addCleanup(set_identity, COMPANY, tax_regimes=regime_rows())
		set_identity(COMPANY, tax_regimes=regime_rows(small_business=[2026]))
		with self.assertRaisesRegex(
			frappe.ValidationError, "A Kleinunternehmer files no Umsatzsteuererklärung for 2026"
		):
			self.make(years=[row]).insert()
		self.make(years=[{**row, "early_request_ust": None, "early_request_kst": "2027-09-30"}]).insert()
		frappe.delete_doc("Annual Filing Settings", COMPANY)
		set_identity(COMPANY, tax_regimes=regime_rows(first=2027))
		self.make(years=[row]).insert()
		frappe.delete_doc("Annual Filing Settings", COMPANY)
		set_identity(COMPANY, tax_regimes=regime_rows())
		self.make(years=[row]).insert()

	def test_only_the_jahresabschluss_writes_the_day_of_its_feststellung(self):
		settings = self.make(years=[{"year": 2026, "adopted_on": "2027-05-01"}]).insert()
		self.assertIsNone(settings.years[0].adopted_on)
		settings_module.record_adoption(COMPANY, 2026, date(2027, 6, 15))
		settings.reload()
		self.assertEqual(settings.years[0].adopted_on, date(2027, 6, 15))
		settings.years[0].adopted_on = "2027-01-01"
		settings.save()
		self.assertEqual(
			frappe.get_doc("Annual Filing Settings", COMPANY).years[0].adopted_on, date(2027, 6, 15)
		)
		settings.set("years", [])
		with self.assertRaisesRegex(
			frappe.ValidationError, "The year 2026 holds the Feststellung of its Jahresabschluss"
		):
			settings.save()
		settings.reload()
		settings.record_adoption(2027, date(2028, 5, 2))
		settings.record_adoption(2026, None)
		settings.reload()
		self.assertEqual(
			[(row.year, row.adopted_on) for row in settings.years], [(2026, None), (2027, date(2028, 5, 2))]
		)
		with self.assertRaisesRegex(frappe.ValidationError, "Enter the Annual Filing Settings of"):
			settings_module.record_adoption(OTHER_COMPANY, 2026, date(2027, 6, 15))

	def test_the_hebesaetze_of_the_gewerbesteuer(self):
		settings = self.make(
			trade_tax_rates=[
				{"ags": AGS, "year": 2027, "hebesatz": 490, "source": "Haushaltssatzung 2027"},
				{
					"ags": AGS,
					"year": 2026,
					"hebesatz": 490,
					"source": "Haushaltssatzung 2026",
					"source_date": "2026-01-15",
				},
			],
		).insert()
		self.assertEqual([row.year for row in settings.trade_tax_rates], [2026, 2027])
		self.assertEqual(settings.hebesatz(AGS, 2026).hebesatz, Decimal(490))
		self.assertIsNone(settings.hebesatz(AGS, 2028))
		for rows, message in (
			(
				{"trade_tax_rates": [{"ags": AGS, "year": 2027, "hebesatz": 250, "source": "x"}]},
				"sets at least 280 %",
			),
			(
				{"trade_tax_rates": [{"ags": AGS, "year": 2026, "hebesatz": 199, "source": "x"}]},
				"sets at least 200 %",
			),
			(
				{"trade_tax_rates": [{"ags": "17000000", "year": 2026, "hebesatz": 300, "source": "x"}]},
				"is not an Amtlicher",
			),
		):
			with self.subTest(message=message), self.assertRaisesRegex(frappe.ValidationError, message):
				self.make(company=OTHER_COMPANY, **rows).insert()

	def test_holdings_vorauszahlungen_carry_forwards_and_sizes(self):
		settings = self.make(
			holdings=[
				{
					"holding_name": "Beispiel AG",
					"year": 2026,
					"percent_on_1_january": 12.5,
					"percent_at_start_of_ez": 12.5,
				}
			],
			prepayments=[
				{"tax": "GewSt", "year": 2026, "due_date": "2026-02-15", "amount": 250, "ags": AGS},
				{"tax": "KSt", "year": 2026, "due_date": "2026-03-10", "amount": 1000},
			],
			carry_forwards=[
				{"kind": CarryForwardKind.LOSS.value, "as_of": "2025-12-31", "amount": 5000, "confirmed": 1}
			],
			size_history=[
				{
					"fiscal_year_end": "2025-12-31",
					"size_class": "Kleinst",
					"source": "Jahresabschluss 2025",
					"employees": 2.25,
				}
			],
		).insert()
		self.assertEqual(settings.get_holdings()[0].percent_on_1_january, Decimal("12.5"))
		self.assertEqual(
			[(p.tax, p.ags) for p in settings.get_prepayments()], [(Tax.GEWST, AGS), (Tax.KST, None)]
		)
		(carry_forward,) = settings.get_carry_forwards()
		self.assertTrue(carry_forward.confirmed)
		self.assertIs(settings.get_size_history()[0].size_class, SizeClass.KLEINST)
		for rows, message in (
			(
				{
					"prepayments": [
						{"tax": "KSt", "year": 2026, "due_date": "2026-03-10", "amount": 1, "ags": AGS}
					]
				},
				"goes to the Finanzamt",
			),
			(
				{
					"carry_forwards": [
						{"kind": CarryForwardKind.FEHLBETRAG.value, "as_of": "2025-12-31", "amount": 1}
					]
					* 2
				},
				"as of 31. Dezember 2025 is entered twice",
			),
			(
				{"holdings": [{"holding_name": "Beispiel AG", "year": 2026}] * 2},
				"The holding in Beispiel AG for 2026 is entered twice",
			),
			(
				{
					"size_history": [{"fiscal_year_end": "2025-12-31", "size_class": "Klein", "source": "x"}]
					* 2
				},
				"ending on 31. Dezember 2025 is entered twice",
			),
			(
				{"excluded_employment_types": [{"employment_type": "Apprentice"}] * 2},
				"The Employment Type Apprentice is listed twice",
			),
		):
			with self.subTest(message=message), self.assertRaisesRegex(frappe.ValidationError, message):
				self.make(company=OTHER_COMPANY, **rows).insert()

	def test_a_message_names_the_option_of_its_row(self):
		with self.assertRaisesRegex(frappe.ValidationError, r"Loss Carried Forward \(§ 10d EStG\) as of"):
			self.make(
				carry_forwards=[{"kind": CarryForwardKind.LOSS.value, "as_of": "2025-12-31", "amount": -1}]
			).insert()

	def test_the_closing_account_is_one_a_period_closing_voucher_takes(self):
		settings = self.make(closing_account=self.retained_earnings).insert()
		self.assertEqual(settings.closing_account, self.retained_earnings)
		for account in (self.bank, self.other_equity):
			with self.subTest(account=account):
				# A refused save leaves the document with the timestamp of the attempt, which the next save refuses.
				settings.reload()
				settings.closing_account = account
				with self.assertRaisesRegex(frappe.ValidationError, "must be a Liability or Equity account"):
					settings.save()

	def test_the_identity_of_the_company_is_none_of_the_settings(self):
		"""Legal form, seat, register, address, Steuernummer, shareholders, Geschäftsführer and Betriebsstätten are
		ERP-Germany's, on the company: the settings neither hold nor take them."""
		meta = frappe.get_meta("Annual Filing Settings")
		for fieldname in (
			"legal_form",
			"income_tax_number",
			"street",
			"shareholders",
			"directors",
			"establishments",
		):
			with self.subTest(fieldname=fieldname):
				self.assertFalse(meta.has_field(fieldname))
		self.assertFalse(frappe.get_meta("Annual Filing Year").has_field("kleinunternehmer"))
		self.assertFalse(frappe.db.exists("DocType", "Annual Filing Shareholder"))

	def test_lists_the_employment_types_left_out_of_the_headcount(self):
		settings = self.make(excluded_employment_types=[{"employment_type": " Apprentice "}]).insert()
		self.assertEqual(settings.employment_types_not_counted(), ["Apprentice"])

	def test_frappe_reads_the_german_translations_of_the_settings(self):
		clear_translation_cache()
		self.assertEqual(frappe._("Annual Filing Settings", lang="de"), "Einstellungen Jahresmeldungen")
		self.assertEqual(frappe._("Carry-Forwards", lang="de"), "Festgestellte Vorträge")
