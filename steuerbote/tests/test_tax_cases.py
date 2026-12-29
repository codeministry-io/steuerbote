"""The tax cases of the tax templates on a site: the fields that follow from a case, the reader of the templates, the
small-business status of a company by year, the step of Steuerbote einrichten with its presets, and the classification
under § 13b UStG the case gives a purchase template. Companies, accounts and templates are invented."""

from datetime import date
from decimal import Decimal

import frappe
from frappe.tests import IntegrationTestCase

from steuerbote import suppliers
from steuerbote.setup.chart import Basis, Detection
from steuerbote.setup.steps import Outcome
from steuerbote.steuerbote import tax_cases
from steuerbote.steuerbote.setup import SetupContext
from steuerbote.tax_templates import classified_templates, purchase_template_cases
from steuerbote.taxcases.catalogue import Direction, TaxCase
from steuerbote.taxcases.check import Row, Template
from steuerbote.tests.helpers import insert_record, make_account, make_company, make_mapping
from steuerbote.ustva import Classification

# The companies, their accounts and templates are made by the tests themselves.
IGNORE_TEST_RECORD_DEPENDENCIES = ["Account", "Company", "DocType"]

COMPANY = "Steuerbote Test Steuerfälle GmbH"
ABBR = "STSF"
OTHER_COMPANY = "Steuerbote Test Andere Steuerfälle GmbH"
SALES = "Sales Taxes and Charges Template"
PURCHASE = "Purchase Taxes and Charges Template"
ITEM = "Item Tax Template"
MAPPING = "VAT Return Mapping"
ACCOUNTS = {
	"8400": ("Erlöse 19 % USt", "Income", {}),
	"1776": ("Umsatzsteuer 19 %", "Liability", {"account_type": "Tax", "tax_rate": 19}),
	"1771": ("Umsatzsteuer 7 %", "Liability", {"account_type": "Tax", "tax_rate": 7}),
	"1576": ("Abziehbare Vorsteuer 19 %", "Asset", {"account_type": "Tax", "tax_rate": 19}),
	"1571": ("Abziehbare Vorsteuer 7 %", "Asset", {"account_type": "Tax", "tax_rate": 7}),
	"1577": ("Abziehbare Vorsteuer nach § 13b UStG 19 %", "Asset", {"account_type": "Tax", "tax_rate": 19}),
	"1787": ("Umsatzsteuer nach § 13b UStG 19 %", "Liability", {"account_type": "Tax", "tax_rate": 19}),
}


class IntegrationTestTaxCases(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_company(COMPANY, ABBR)
		make_company(OTHER_COMPANY, "STSA")
		cls.account = {
			number: make_account(COMPANY, number, name, root_type, **fields)
			for number, (name, root_type, fields) in ACCOUNTS.items()
		}
		make_mapping(COMPANY)

	def setUp(self):
		frappe.db.savepoint("tax_cases_test")
		self.addCleanup(frappe.db.rollback, save_point="tax_cases_test")

	def template(self, doctype: str, title: str, case: str | None = None, rows=(), **fields):
		"""A template of the company; each row an account number, a rate and, for a purchase, Add or Deduct."""
		table = []
		for number, rate, *deduct in rows:
			row = {"account_head": self.account[number], "rate": rate, "description": number}
			if doctype == ITEM:
				row = {"tax_type": self.account[number], "tax_rate": rate}
			else:
				row["charge_type"] = "On Net Total"
			if doctype == PURCHASE:
				row["category"] = "Total"
				row["add_deduct_tax"] = deduct[0] if deduct else "Add"
			table.append(row)
		return frappe.get_doc(
			{
				"doctype": doctype,
				"title": title,
				"company": COMPANY,
				"taxes": table,
				"steuerbote_tax_case": case,
				**fields,
			}
		).insert(ignore_permissions=True)

	def test_saving_a_template_sets_what_follows_from_its_case(self):
		doc = self.template(SALES, "Ausfuhr", TaxCase.EXPORT)
		self.assertEqual(
			(doc.steuerbote_vat_category, doc.steuerbote_vat_exemption_code, doc.steuerbote_tax_notice),
			("G", "VATEX-EU-G", "export"),
		)
		doc.steuerbote_tax_case = TaxCase.TAXABLE
		doc.append(
			"taxes",
			{
				"charge_type": "On Net Total",
				"account_head": self.account["1776"],
				"rate": 0,
				"description": "USt",
			},
		)
		doc.save()
		self.assertEqual(
			(doc.steuerbote_vat_category, doc.steuerbote_vat_exemption_code, doc.steuerbote_tax_notice),
			("S", "", ""),
		)
		doc.steuerbote_tax_case = ""
		doc.save()
		self.assertEqual(
			(doc.steuerbote_vat_category, doc.steuerbote_vat_exemption_code, doc.steuerbote_tax_notice),
			("", "", ""),
		)

	def test_an_item_template_takes_its_category_from_the_zero_rate_only(self):
		standard = self.template(ITEM, "19 %", TaxCase.STANDARD_RATE, [("1776", 19)])
		zero = self.template(ITEM, "Null", TaxCase.ZERO_RATE, [("1776", 0)])
		self.assertEqual((standard.steuerbote_vat_category, zero.steuerbote_vat_category), ("", "Z"))

	def test_a_migrate_sets_the_fields_again_from_the_case(self):
		doc = self.template(PURCHASE, "Bauleistungen", TaxCase.REVERSE_CHARGE)
		frappe.db.set_value(PURCHASE, doc.name, {"steuerbote_vat_category": "S", "steuerbote_tax_notice": ""})
		tax_cases.refresh_derived_fields()
		self.assertEqual(
			frappe.db.get_value(PURCHASE, doc.name, ["steuerbote_vat_category", "steuerbote_tax_notice"]),
			("AE", "reverse-charge"),
		)

	def test_the_reader_gives_each_row_the_rate_of_its_account_where_it_has_none(self):
		sales = self.template(SALES, "Inland", TaxCase.TAXABLE, [("1776", 0), ("1771", 7)])
		purchase = self.template(PURCHASE, "Leistungen EU", None, [("1577", 0), ("1787", 0, "Deduct")])
		self.template(SALES, "Alt", TaxCase.TAXABLE, [("1776", 0)], disabled=1)
		self.template(ITEM, "Artikel 7 %", TaxCase.REDUCED_RATE, [("1776", 0), ("1771", 7)])
		a = self.account
		self.assertEqual(
			classified_templates(COMPANY),
			[
				Template(
					sales.name,
					"Inland",
					Direction.SALES,
					TaxCase.TAXABLE,
					(Row(a["1776"], "1776", Decimal(19)), Row(a["1771"], "1771", Decimal(7))),
				),
				Template(
					purchase.name,
					"Leistungen EU",
					Direction.PURCHASE,
					None,
					(Row(a["1577"], "1577", Decimal(19)), Row(a["1787"], "1787", Decimal(19), True)),
				),
				Template(
					f"Artikel 7 % - {ABBR}",
					"Artikel 7 %",
					Direction.ITEM,
					TaxCase.REDUCED_RATE,
					(Row(a["1776"], "1776", Decimal(0)), Row(a["1771"], "1771", Decimal(7))),
				),
			],
		)
		self.assertEqual(classified_templates(OTHER_COMPANY), [])

	def test_the_small_business_status_follows_the_year_of_the_day(self):
		insert_record(
			"Annual Filing Year",
			parent=COMPANY,
			parenttype="Annual Filing Settings",
			parentfield="years",
			year=2027,
			kleinunternehmer=1,
		)
		self.assertTrue(tax_cases.is_small_business(COMPANY, date(2027, 3, 1)))
		self.assertTrue(tax_cases.is_small_business(COMPANY, "2027-12-31"))
		self.assertFalse(tax_cases.is_small_business(COMPANY, date(2026, 12, 31)))
		self.assertFalse(tax_cases.is_small_business(OTHER_COMPANY, date(2027, 3, 1)))

	def test_the_step_offers_the_presets_and_passes_once_they_are_applied(self):
		self.template(SALES, "Lieferung oder sonstige Leistung im Inland", rows=[("1776", 0), ("1771", 0)])
		self.template(SALES, "Lieferung in Drittland")
		self.template(PURCHASE, "Lieferung aus dem Inland", rows=[("1576", 0), ("1571", 0)])
		context = SetupContext(COMPANY, date(2026, 12, 29), Detection("SKR03", Basis.ACCOUNTS), {})
		result = tax_cases.check_setup(context)
		self.assertEqual(result.outcome, Outcome.UNDECIDED)
		self.assertEqual(result.action.method, "steuerbote.steuerbote.tax_cases.apply_presets")
		self.assertEqual(
			(result.notes[0].template, result.notes[0].values), (tax_cases.PRESETS_FIT, ("SKR03", 3))
		)
		self.assertEqual(
			sorted(tax_cases.apply_presets(COMPANY)),
			[
				f"Lieferung aus dem Inland - {ABBR}",
				f"Lieferung in Drittland - {ABBR}",
				f"Lieferung oder sonstige Leistung im Inland - {ABBR}",
			],
		)
		self.assertEqual(
			frappe.db.get_value(SALES, f"Lieferung in Drittland - {ABBR}", "steuerbote_tax_notice"), "export"
		)
		result = tax_cases.check_setup(context)
		self.assertEqual(
			(result.outcome, result.notes[0].template), (Outcome.SKIPPED, tax_cases.ALL_CLASSIFIED)
		)

	def test_the_step_names_a_template_whose_case_does_not_fit(self):
		self.template(SALES, "Eigene Ausfuhr", TaxCase.EXPORT, [("1776", 19)])
		context = SetupContext(COMPANY, date(2026, 12, 29), Detection("SKR03", Basis.ACCOUNTS), {})
		result = tax_cases.check_setup(context)
		self.assertEqual(result.outcome, Outcome.UNDECIDED)
		self.assertIsNone(result.action)
		self.assertTrue(all(note.open for note in result.notes))
		self.assertIn(f"Eigene Ausfuhr - {ABBR}", result.notes[0].values)

	def test_the_presets_need_a_template_they_know(self):
		self.template(SALES, "Eigene Vorlage")
		with self.assertRaisesRegex(frappe.ValidationError, "matches a preset"):
			tax_cases.apply_presets(COMPANY)

	def test_a_reverse_charge_case_classifies_the_purchase_template_under_13b(self):
		eu = self.template(
			PURCHASE, "Leistung EU", TaxCase.REVERSE_CHARGE_EU_SERVICE, [("1577", 0), ("1787", 0, "Deduct")]
		)
		abroad = self.template(
			PURCHASE, "Leistung Ausland", TaxCase.REVERSE_CHARGE_ABROAD, [("1577", 0), ("1787", 0, "Deduct")]
		)
		domestic = self.template(PURCHASE, "Einkauf", TaxCase.TAXABLE, [("1576", 0)])
		plain = self.template(PURCHASE, "Ohne Fall", None, [("1577", 0), ("1787", 0, "Deduct")])
		cases = purchase_template_cases([eu.name, abroad.name, domestic.name, plain.name])
		self.assertEqual(sorted(cases), sorted([eu.name, abroad.name, domestic.name]))
		stated = {("Purchase Taxes and Charges Template", plain.name): Classification.OTHER}
		self.assertIs(suppliers._template_classification(eu.name, cases, stated), Classification.EU_SERVICE)
		self.assertIs(suppliers._template_classification(abroad.name, cases, stated), Classification.OTHER)
		self.assertIsNone(suppliers._template_classification(domestic.name, cases, stated))
		self.assertIs(suppliers._template_classification(plain.name, cases, stated), Classification.OTHER)
		self.assertIsNone(suppliers._template_classification(None, cases, stated))
		self.assertEqual(purchase_template_cases([]), {})

	def test_the_mapping_refuses_a_row_for_a_template_with_a_case(self):
		template = self.template(
			PURCHASE, "Leistung EU", TaxCase.REVERSE_CHARGE_EU_SERVICE, [("1577", 0), ("1787", 0, "Deduct")]
		)
		mapping = frappe.get_doc(MAPPING, COMPANY)
		mapping.append(
			"reverse_charge",
			{
				"reference_doctype": PURCHASE,
				"reference_name": template.name,
				"classification": "Other Reverse Charge",
			},
		)
		with self.assertRaisesRegex(frappe.ValidationError, "has a tax case"):
			mapping.save()

	def test_the_check_of_the_mapping_leaves_out_an_account_only_oss_templates_name(self):
		oss = make_account(
			COMPANY, None, "Umsatzsteuer Österreich", "Liability", account_type="Tax", tax_rate=20
		)
		frappe.get_doc(
			{
				"doctype": SALES,
				"title": "OSS Österreich",
				"company": COMPANY,
				"steuerbote_tax_case": TaxCase.DISTANCE_SALE,
				"taxes": [
					{"charge_type": "On Net Total", "account_head": oss, "rate": 20, "description": "AT"}
				],
			}
		).insert(ignore_permissions=True)
		accounts = [row["account"] for row in frappe.get_doc(MAPPING, COMPANY).check_tax_templates()]
		self.assertNotIn(oss, accounts)

	def test_without_the_tables_of_briefbote_nothing_is_taken_over(self):
		if frappe.db.table_exists("Business Document Tax Case"):
			self.skipTest("Briefbote keeps its tables of tax cases on this site")
		self.assertEqual(tax_cases.take_over_from_briefbote(), [])
