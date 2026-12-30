from decimal import Decimal
from unittest.mock import patch

import frappe
from frappe.model.document import Document
from frappe.tests import IntegrationTestCase
from frappe.translate import clear_cache as clear_translation_cache

from steuerbote.tests.helpers import insert_record, make_user, regime_rows, set_identity
from steuerbote.ustva import Rhythm
from steuerbote.zm.rhythm import Rhythm as ZmRhythm
from steuerbote.zm.rhythm import Rule as ZmRule

# ERPNext's test records for Company expect its setup wizard, which the app's test site never runs.
IGNORE_TEST_RECORD_DEPENDENCIES = ["Company"]

COMPANY = "Steuerbote Test Einstellungen GmbH"
ABBR = "STBEIN"
# Has a phone, an email and a primary address with a phone and an email of its own, all invented.
CONTACT_COMPANY = "Steuerbote Test Datenlieferant GmbH"
CONTACT = {"phone_no": "089 7654321", "email": "steuern@example.org"}
ACCOUNTANT = "steuerbote-einstellungen-buchhaltung@example.com"
MANAGER = "steuerbote-einstellungen-leitung@example.com"


def make_company(name: str, abbr: str) -> str:
	"""A company without chart of accounts and warehouses, which the settings do not need.

	ERPNext gives the default warehouses of a company the warehouse type "Transit", which only its
	setup wizard creates.
	"""
	if not frappe.db.exists("Company", name):
		ignore_chart_of_accounts = frappe.local.flags.ignore_chart_of_accounts
		frappe.local.flags.ignore_chart_of_accounts = True
		try:
			frappe.get_doc(
				{
					"doctype": "Company",
					"company_name": name,
					"abbr": abbr,
					"default_currency": "EUR",
					"country": "Germany",
				}
			).insert()
		finally:
			frappe.local.flags.ignore_chart_of_accounts = ignore_chart_of_accounts
	return name


class IntegrationTestVATReturnSettings(IntegrationTestCase):
	@classmethod
	def setUpClass(cls) -> None:
		super().setUpClass()
		make_company(COMPANY, ABBR)
		set_identity(COMPANY, tax_regimes=regime_rows(extended=[2026]))
		make_company(CONTACT_COMPANY, "STBDL")
		frappe.db.set_value("Company", CONTACT_COMPANY, CONTACT)
		# Saving an address renders it with the default Address Template, which only the setup wizard makes, so
		# the address is written as ERPNext keeps it.
		address = insert_record(
			"Address",
			name=f"{CONTACT_COMPANY}-Billing",
			address_title=CONTACT_COMPANY,
			address_type="Billing",
			address_line1="Musterstraße 12",
			pincode="80331",
			city="München",
			country="Germany",
			phone="089 1111111",
			email_id="zentrale@example.org",
			is_primary_address=1,
			is_your_company_address=1,
		)
		insert_record(
			"Dynamic Link",
			name=f"{address}-Link",
			parent=address,
			parenttype="Address",
			parentfield="links",
			idx=1,
			link_doctype="Company",
			link_name=CONTACT_COMPANY,
		)

	def setUp(self) -> None:
		super().setUp()
		frappe.delete_doc_if_exists("VAT Return Settings", COMPANY)

	def make_settings(self, **values: object) -> Document:
		return frappe.get_doc(
			{
				"doctype": "VAT Return Settings",
				"company": COMPANY,
				"period_rules": [{"year": 2026, "rhythm": "monthly", "valid_from_month": 1}],
				**values,
			}
		)

	def test_refuses_recipients_of_the_reminder_that_are_no_text(self):
		"""Through the API a list instead of the lines of the field is refused with a message, not a traceback."""
		with self.assertRaisesRegex(frappe.ValidationError, "one address per line"):
			self.make_settings(deadline_recipients=["buchhaltung@example.org"]).insert()

	def test_keeps_the_defaults_and_no_identity_of_the_company(self):
		"""The Steuernummer, the W-IdNr., the own USt-IdNr. and the tax regime are the company's in ERP-Germany; the
		settings hold none of them."""
		self.make_settings().insert()
		settings = frappe.get_doc("VAT Return Settings", COMPANY)
		self.assertEqual((settings.name, settings.chart, settings.tolerance), (COMPANY, "SKR03", 0.01))
		for fieldname in (
			"state",
			"tax_number",
			"elster_tax_number",
			"tax_office",
			"wid_nr",
			"ust_idnr",
			"taxation_type",
		):
			self.assertFalse(settings.meta.has_field(fieldname))
		self.assertFalse(frappe.get_meta("VAT Return Prepayment").has_field("dauerfristverlaengerung"))

	def test_looks_up_the_rules_of_the_saved_rows(self):
		self.make_settings(
			period_rules=[
				{"year": 2026, "rhythm": "monthly", "valid_from_month": 1},
				{"year": 2026, "rhythm": "quarterly", "valid_from_month": 7},
				{"year": 2028, "rhythm": "none", "valid_from_month": 1},
			],
			prepayments=[
				{"year": 2026, "sondervorauszahlung": 1234.56},
				{"year": 2027},
			],
		).insert()
		settings = frappe.get_doc("VAT Return Settings", COMPANY)
		with self.assertRaisesRegex(frappe.ValidationError, "No filing period is set for month 12 of 2025"):
			settings.rhythm_for(2025, 12)
		self.assertIs(settings.rhythm_for(2026, 6), Rhythm.MONTHLY)
		self.assertIs(settings.rhythm_for(2026, 7), Rhythm.QUARTERLY)
		self.assertIs(settings.rhythm_for(2027, 3), Rhythm.QUARTERLY)
		with self.assertRaisesRegex(frappe.ValidationError, "No Voranmeldung is due for month 1 of 2028"):
			settings.rhythm_for(2028, 1)
		self.assertEqual(settings.sondervorauszahlung(2026), Decimal("1234.56"))
		self.assertEqual(settings.sondervorauszahlung(2027), Decimal("0"))

	def test_sorts_the_period_rules(self):
		self.make_settings(
			period_rules=[
				{"year": 2026, "rhythm": "quarterly", "valid_from_month": 7},
				{"year": 2025, "rhythm": "quarterly", "valid_from_month": 1},
				{"year": 2026, "rhythm": "monthly", "valid_from_month": 1},
			]
		).insert()
		settings = frappe.get_doc("VAT Return Settings", COMPANY)
		self.assertEqual(
			[(row.idx, row.year, row.valid_from_month) for row in settings.period_rules],
			[(1, 2025, 1), (2, 2026, 1), (3, 2026, 7)],
		)

	def test_refuses_a_change_that_does_not_start_a_quarter(self):
		"""The first rule of a company starts in the month it began; a later change starts with a quarter."""
		with self.assertRaisesRegex(frappe.ValidationError, "1, 4, 7 or 10, not in month 8"):
			self.make_settings(
				period_rules=[
					{"year": 2026, "rhythm": "monthly", "valid_from_month": 5},
					{"year": 2026, "rhythm": "quarterly", "valid_from_month": 8},
				]
			).insert()

	def test_a_first_rule_outside_a_quarter_needs_a_company_that_begins(self):
		"""Deleting older rows does not let a company that filed before start its rules in May: only the year of its
		Date of Establishment, or a company without an earlier filing, starts its first rule in any month."""
		rule = [{"year": 2026, "rhythm": "monthly", "valid_from_month": 5}]
		exists = frappe.db.exists
		filed = patch.object(
			frappe.db,
			"exists",
			side_effect=lambda doctype, *args, **kwargs: (
				doctype == "VAT Return" or exists(doctype, *args, **kwargs)
			),
		)
		with filed, self.assertRaisesRegex(frappe.ValidationError, "has filed nothing in Steuerbote before"):
			self.make_settings(period_rules=rule).validate()
		self.make_settings(period_rules=rule).validate()

	def test_warns_when_a_company_that_begins_in_2027_files_quarterly(self):
		"""§ 18 Abs. 2 Satz 4 UStG makes the month the Voranmeldungszeitraum again from 2027 in the year a company begins
		and the next; the quarter is saved with a warning, since the Finanzamt may have set it."""
		kept = frappe.db.get_value("Company", COMPANY, "date_of_establishment")
		self.addCleanup(frappe.db.set_value, "Company", COMPANY, "date_of_establishment", kept)
		frappe.db.set_value("Company", COMPANY, "date_of_establishment", "2027-05-12")
		frappe.clear_messages()
		self.make_settings(
			period_rules=[{"year": 2027, "rhythm": "quarterly", "valid_from_month": 4}]
		).validate()
		self.assertIn("§ 18 Absatz 2 Satz 4 UStG", str(frappe.message_log))
		self.assertIn("2027, 2028", str(frappe.message_log))

	def test_refuses_two_rules_with_the_same_start(self):
		with self.assertRaisesRegex(frappe.ValidationError, "of 2026 from month 7 is entered twice"):
			self.make_settings(
				period_rules=[
					{"year": 2026, "rhythm": "quarterly", "valid_from_month": 7},
					{"year": 2026, "rhythm": "monthly", "valid_from_month": 7},
				]
			).insert()

	def test_refuses_two_rows_for_the_same_year(self):
		with self.assertRaisesRegex(frappe.ValidationError, "Sondervorauszahlung of 2026 is entered twice"):
			self.make_settings(prepayments=[{"year": 2026}, {"year": 2026}]).insert()

	def test_frappe_reads_the_german_translations_of_the_app(self):
		clear_translation_cache()
		self.assertEqual(
			frappe._("VAT Return Settings", lang="de"), "Einstellungen Umsatzsteuer-Voranmeldung"
		)
		self.assertEqual(frappe._("Filing Period", lang="de"), "Voranmeldungszeitraum")

	def test_a_sondervorauszahlung_the_regime_does_not_back_is_saved_with_a_message(self):
		"""§ 47 Abs. 1 UStDV: the Sondervorauszahlung comes with the Dauerfristverlängerung, which the tax regime of the
		company states. Filing the Antrag writes the amount before the regime may show the extension, so the save
		says so instead of refusing; the last Voranmeldung of the year holds until both agree."""
		frappe.clear_messages()
		self.make_settings(prepayments=[{"year": 2026, "sondervorauszahlung": 500}]).insert()
		self.assertNotIn("Sondervorauszahlung", str(frappe.message_log))
		frappe.delete_doc("VAT Return Settings", COMPANY)
		for year, expected in (
			(2027, "The Sondervorauszahlung of 2027 requires the Dauerfristverlängerung of that year"),
			(2031, f"The tax regime of {COMPANY} on"),
		):
			with self.subTest(year=year):
				frappe.clear_messages()
				self.make_settings(prepayments=[{"year": year, "sondervorauszahlung": 500}]).insert()
				self.assertIn(expected, str(frappe.message_log))
				self.assertIn("orange", str(frappe.message_log))
				self.assertEqual(
					frappe.get_doc("VAT Return Settings", COMPANY).sondervorauszahlung(year), Decimal("500")
				)
				frappe.delete_doc("VAT Return Settings", COMPANY)

	def test_keeps_the_datenlieferant_as_elster_takes_it(self):
		self.make_settings(
			filer_name="Beispiel GmbH",
			street="Hauptstraße 1",
			postal_code="80331",
			city="München",
			phone="089 1234567",
			email="erika@example.org",
		).insert()
		settings = frappe.get_doc("VAT Return Settings", COMPANY)
		self.assertEqual(
			(settings.filer_name, settings.street, settings.postal_code, settings.city),
			("Beispiel GmbH", "Hauptstraße 1", "80331", "München"),
		)
		self.assertEqual((settings.phone, settings.email), ("089 1234567", "erika@example.org"))

	def contact_settings(self, **values: object) -> Document:
		settings = self.make_settings(company=CONTACT_COMPANY, **values).insert()
		self.addCleanup(frappe.delete_doc, "VAT Return Settings", settings.name)
		return settings

	def test_an_empty_datenlieferant_comes_from_the_company_and_its_address(self):
		"""The DatenLieferant of the file for ELSTER holds name, street, postal code, town, phone and email
		(Jahresdokumentation UStVA 2026, sheet "Anmeldungssteuern - Felder")."""
		settings = self.contact_settings()
		self.assertEqual(
			(
				settings.filer_name,
				settings.street,
				settings.postal_code,
				settings.city,
				settings.phone,
				settings.email,
			),
			(CONTACT_COMPANY, "Musterstraße 12", "80331", "München", "089 7654321", "steuern@example.org"),
		)

	def test_what_the_user_entered_stays_and_an_emptied_field_is_filled_again(self):
		settings = self.contact_settings(filer_name="Beispiel Holding", street="Postfach 10 20 30")
		self.assertEqual(
			(settings.filer_name, settings.street, settings.city),
			("Beispiel Holding", "Postfach 10 20 30", "München"),
		)
		settings.city = ""
		settings.save()
		self.assertEqual(frappe.db.get_value("VAT Return Settings", CONTACT_COMPANY, "city"), "München")

	def test_phone_and_email_come_from_the_address_when_the_company_has_none(self):
		frappe.db.set_value("Company", CONTACT_COMPANY, {"phone_no": None, "email": None})
		self.addCleanup(frappe.db.set_value, "Company", CONTACT_COMPANY, CONTACT)
		settings = self.contact_settings()
		self.assertEqual((settings.phone, settings.email), ("089 1111111", "zentrale@example.org"))

	def test_without_an_address_only_the_name_comes_from_the_company(self):
		settings = self.make_settings().insert()
		self.assertEqual(
			(settings.filer_name, settings.street, settings.postal_code, settings.city),
			(COMPANY, None, None, None),
		)

	def test_refuses_a_datenlieferant_that_elster_does_not_take(self):
		with self.assertRaisesRegex(frappe.ValidationError, "town of the Datenlieferant contains characters"):
			self.make_settings(city="Łódź").insert()
		with self.assertRaisesRegex(frappe.ValidationError, "has 31 characters, ELSTER takes at most 30"):
			self.make_settings(street="x" * 31).insert()
		self.assertFalse(frappe.db.exists("VAT Return Settings", COMPANY))

	def test_the_teilnehmernummer_of_the_zm_is_optional_and_one_the_bzst_assigns(self):
		"""Jahresdokumentation ZMDO 2, rule 170015024: seven or eight digits from 0300000 on; without one the ZM
		writes 1111111, „da das BZSt keine neuen Teilnehmernummern vergibt“."""
		self.assertIsNone(self.make_settings().insert().teilnehmernummer)
		frappe.delete_doc("VAT Return Settings", COMPANY)
		self.assertEqual(
			self.make_settings(teilnehmernummer=" 0300 000 ").insert().teilnehmernummer, "0300000"
		)
		frappe.delete_doc("VAT Return Settings", COMPANY)
		for number in ("0299999", "123456", "12a4567"):
			with (
				self.subTest(number=number),
				self.assertRaisesRegex(
					frappe.ValidationError, f"{number} is not a Teilnehmernummer of the BZSt"
				),
			):
				self.make_settings(teilnehmernummer=number).insert()

	def test_sorts_and_reads_the_rhythm_of_the_zusammenfassende_meldung(self):
		self.make_settings(
			zm_rules=[
				{"year": 2026, "valid_from_month": 5, "rhythm": "monthly", "services_monthly": 1},
				{"year": 2026, "valid_from_month": 1, "rhythm": "quarterly", "reason": "Unter 50.000 Euro"},
			]
		).insert()
		settings = frappe.get_doc("VAT Return Settings", COMPANY)
		self.assertEqual(
			[(row.idx, row.valid_from_month, row.rhythm) for row in settings.zm_rules],
			[(1, 1, "quarterly"), (2, 5, "monthly")],
		)
		self.assertEqual(
			settings.get_zm_rules(),
			[
				ZmRule(2026, 1, ZmRhythm.QUARTERLY),
				ZmRule(2026, 5, ZmRhythm.MONTHLY, services_monthly=True),
			],
		)

	def test_refuses_a_rhythm_of_the_zusammenfassende_meldung_the_core_refuses(self):
		for rules, message in (
			([{"year": 2026, "valid_from_month": 5, "rhythm": "quarterly"}], "in month 1, 4, 7 or 10"),
			(
				[{"year": 2026, "valid_from_month": 1, "rhythm": "quarterly", "services_monthly": 1}],
				"only when it is filed monthly",
			),
			(
				[
					{"year": 2026, "valid_from_month": 1, "rhythm": "yearly"},
					{"year": 2026, "valid_from_month": 7, "rhythm": "monthly"},
				],
				"covers the calendar year 2026",
			),
		):
			with self.subTest(message=message), self.assertRaisesRegex(frappe.ValidationError, message):
				self.make_settings(zm_rules=rules).insert()

	def test_an_accounts_user_reads_the_settings_and_an_accounts_manager_changes_them(self):
		"""Rhythm, Sondervorauszahlung and tolerance of the Verprobung decide what is filed and when, so only who may
		file a return may change them."""
		self.make_settings().insert()
		for user, role, may_change in (
			(ACCOUNTANT, "Accounts User", False),
			(MANAGER, "Accounts Manager", True),
		):
			make_user(user, role)
			with self.subTest(role=role), self.set_user(user):
				self.assertTrue(frappe.has_permission("VAT Return Settings", "read", COMPANY))
				settings = frappe.get_doc("VAT Return Settings", COMPANY)
				settings.tolerance = 100
				if may_change:
					settings.save()
				else:
					with self.assertRaises(frappe.PermissionError):
						settings.save()
				self.assertEqual(frappe.has_permission("VAT Return Settings", "create"), may_change)
