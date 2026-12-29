"""The tax cases of the tax templates on a site: the fields that follow from a case, the reader of the templates, the
small-business status of a company by year, the step of Steuerbote einrichten with its presets, and the classification
under § 13b UStG the case gives a purchase template. Companies, accounts and templates are invented."""

from datetime import date
from decimal import Decimal
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from steuerbote.ledger import load_lines
from steuerbote.setup.chart import Basis, Detection
from steuerbote.setup.steps import Outcome
from steuerbote.steuerbote import tax_cases
from steuerbote.steuerbote.setup import SetupContext
from steuerbote.suppliers import load_vouchers
from steuerbote.tax_templates import classified_templates, purchase_template_cases
from steuerbote.taxcases import check
from steuerbote.taxcases.catalogue import Direction, TaxCase
from steuerbote.taxcases.check import Problem as CheckProblem
from steuerbote.taxcases.check import Row, Template
from steuerbote.tests.helpers import (
	insert_record,
	make_account,
	make_company,
	make_mapping,
	make_settings,
	post_journal_entry,
	post_purchase_invoice,
)
from steuerbote.ustva import calculate
from steuerbote.ustva.residence import Problem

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
	"3123": ("Sonstige Leistungen EU 19 % Vorsteuer und 19 % Umsatzsteuer", "Expense", {}),
	"4980": ("Betriebsbedarf", "Expense", {}),
	"1600": ("Verbindlichkeiten aus Lieferungen und Leistungen", "Liability", {}),
}
AUSTRIA = "Donau Montage GmbH"
USA = "Harbor Analytics Inc."
SECTION_D = ("46", "47", "84", "85", "67", "83")


def without_the_function(get_attr):
	"""frappe.get_attr of an ERP-Germany that lacks is_small_business; every other path resolves as before."""

	def lookup(path, *args, **kwargs):
		if path == tax_cases.ERP_GERMANY_SMALL_BUSINESS:
			raise AttributeError(path)
		return get_attr(path, *args, **kwargs)

	return lookup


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
		make_settings(COMPANY, [(2026, "monthly", 1)])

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
					"",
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
		insert_record(
			"Annual Filing Year",
			parent=COMPANY,
			parenttype="Annual Filing Settings",
			parentfield="years",
			year=2028,
			kleinunternehmer=0,
		)
		self.assertIs(tax_cases.is_small_business(COMPANY, date(2027, 3, 1)), True)
		self.assertIs(tax_cases.is_small_business(COMPANY, "2027-12-31"), True)
		self.assertIs(tax_cases.is_small_business(COMPANY, date(2028, 1, 1)), False)

	def test_a_year_without_its_row_leaves_the_status_unknown(self):
		self.assertIsNone(tax_cases.is_small_business(COMPANY, date(2026, 12, 31)))
		self.assertIsNone(tax_cases.is_small_business(OTHER_COMPANY, date(2027, 3, 1)))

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

	def service(self, name: str, supplier: str, day: str, net: str, template: str) -> None:
		"""A Purchase Invoice of a service under § 13b UStG on an expense account, the supplier on its payable line."""
		a = self.account
		tax = str(Decimal(net) * Decimal("0.19"))
		post_purchase_invoice(
			COMPANY,
			name,
			supplier,
			day,
			[(a["4980"], net, 0), (a["1577"], tax, 0), (a["1787"], 0, tax)],
			items=[(a["4980"], net)],
			taxes_and_charges=template,
		)
		insert_record(
			"GL Entry",
			company=COMPANY,
			posting_date=day,
			account=a["1600"],
			debit=0,
			credit=net,
			party_type="Supplier",
			party=supplier,
			voucher_type="Purchase Invoice",
			voucher_no=name,
			is_cancelled=0,
			is_opening="No",
			docstatus=1,
		)

	def section_d(self) -> tuple[dict[str, Decimal], list[Problem]]:
		lines = load_lines(COMPANY, date(2026, 5, 1), date(2026, 5, 31))
		mapping = frappe.get_doc(MAPPING, COMPANY).to_mapping(2026)
		result = calculate(lines, mapping, vouchers=load_vouchers(COMPANY, lines, mapping))
		return {kennzahl: result.reported(kennzahl) for kennzahl in SECTION_D}, [
			finding.problem for finding in result.findings
		]

	def test_the_case_of_a_purchase_template_changes_no_figure_where_the_residence_is_known(self):
		"""A supplier in Austria on a template of another supply from abroad, one in the United States on the template
		of a service from another member state: the residence decides as without the cases, and a warning names each
		contradiction."""
		rows = [("1577", 0), ("1787", 0, "Deduct")]
		abroad = self.template(PURCHASE, "Leistung Ausland", None, rows)
		eu = self.template(PURCHASE, "Leistung EU", None, rows)
		insert_record("Supplier", name=AUSTRIA, supplier_name=AUSTRIA, country="Austria")
		insert_record("Supplier", name=USA, supplier_name=USA, country="United States")
		self.service("PI-STSF-1", AUSTRIA, "2026-05-04", "1000", abroad.name)
		self.service("PI-STSF-2", USA, "2026-05-05", "500", eu.name)
		before, problems = self.section_d()
		self.assertEqual((before["46"], before["84"]), (Decimal("1000"), Decimal("500")))
		self.assertEqual(problems, [])
		for doc, case in ((abroad, TaxCase.REVERSE_CHARGE_ABROAD), (eu, TaxCase.REVERSE_CHARGE_EU_SERVICE)):
			doc.reload()
			doc.steuerbote_tax_case = case
			doc.save()
		after, problems = self.section_d()
		self.assertEqual(after, before)
		self.assertEqual(problems, [Problem.TEMPLATE_CASE_CONTRADICTS_RESIDENCE] * 2)
		self.assertEqual(
			sorted(purchase_template_cases([abroad.name, eu.name])), sorted([abroad.name, eu.name])
		)
		self.assertEqual(purchase_template_cases([]), {})

	def test_a_row_of_the_mapping_for_a_template_is_kept_and_the_presets_leave_the_template_alone(self):
		template = self.template(
			PURCHASE, "Sonstige Leistung aus dem Inland", None, [("1576", 0), ("1571", 0)]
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
		mapping.save()
		with self.assertRaisesRegex(frappe.ValidationError, "matches a preset"):
			tax_cases.apply_presets(COMPANY)
		template.reload()
		template.steuerbote_tax_case = TaxCase.TAXABLE
		template.save()
		mapping.reload()
		mapping.save()

	def test_a_template_without_tax_that_books_on_an_unmapped_account_holds_the_return(self):
		"""A sales template classified as not taxable that carries 19 % on a new account without place: its balance
		holds the return as it does for a template without case, so Kz 83 is never short unseen."""
		unmapped = make_account(
			COMPANY, "1779", "Umsatzsteuer Sonderfall", "Liability", account_type="Tax", tax_rate=19
		)
		frappe.get_doc(
			{
				"doctype": SALES,
				"title": "Nicht steuerbar",
				"company": COMPANY,
				"steuerbote_tax_case": TaxCase.NOT_TAXABLE,
				"taxes": [
					{
						"charge_type": "On Net Total",
						"account_head": unmapped,
						"rate": 19,
						"description": "USt",
					}
				],
			}
		).insert(ignore_permissions=True)
		a = self.account
		post_journal_entry(
			COMPANY, "2026-10-12", [(a["1600"], 119, 0), (a["8400"], 0, 100), (unmapped, 0, 19)]
		)
		doc = frappe.get_doc(
			{
				"doctype": "VAT Return",
				"company": COMPANY,
				"year": 2026,
				"rhythm": "monthly",
				"period_index": 10,
			}
		).insert()
		doc.calculate()
		doc.reload()
		self.assertIn("STEUERVORLAGE-SALDO-OHNE-KENNZAHL", [row.code for row in doc.hints])
		self.assertFalse(doc.ready)

	def test_the_small_business_status_comes_from_erp_germany_where_it_is_installed(self):
		asked = []
		with (
			patch.object(frappe, "get_installed_apps", return_value=["frappe", "erpnext", "erp_germany"]),
			patch.object(
				frappe, "get_attr", return_value=lambda company, on: asked.append((company, on)) or True
			),
		):
			self.assertTrue(tax_cases.is_small_business(COMPANY, date(2026, 3, 1)))
		self.assertEqual(asked, [(COMPANY, date(2026, 3, 1))])

	def test_an_unknown_status_of_erp_germany_stays_unknown(self):
		with (
			patch.object(frappe, "get_installed_apps", return_value=["frappe", "erpnext", "erp_germany"]),
			patch.object(frappe, "get_attr", return_value=lambda company, on: None),
		):
			self.assertIsNone(tax_cases.is_small_business(COMPANY, date(2026, 3, 1)))

	def test_an_erp_germany_without_the_function_leaves_the_year_table_to_answer(self):
		insert_record(
			"Annual Filing Year",
			parent=COMPANY,
			parenttype="Annual Filing Settings",
			parentfield="years",
			year=2029,
			kleinunternehmer=1,
		)
		with (
			patch.object(frappe, "get_installed_apps", return_value=["frappe", "erpnext", "erp_germany"]),
			patch.object(frappe, "get_attr", side_effect=without_the_function(frappe.get_attr)),
		):
			self.assertIs(tax_cases.is_small_business(COMPANY, date(2029, 3, 1)), True)

	def test_a_missing_day_of_the_small_business_status_is_refused(self):
		for day in (None, ""):
			with self.subTest(day=day), self.assertRaises(frappe.ValidationError):
				tax_cases.is_small_business(COMPANY, day)

	def test_an_exempt_purchase_template_carries_its_reason(self):
		template = self.template(PURCHASE, "Arztleistungen", TaxCase.EXEMPT)
		(found,) = (each for each in classified_templates(COMPANY) if each.name == template.name)
		self.assertEqual(found.exemption_reason, "")
		self.assertEqual([finding.problem for finding in check.check([found])], [CheckProblem.REASON])
		template.steuerbote_tax_exemption_reason = "§ 4 Nr. 14 UStG"
		template.save()
		(found,) = (each for each in classified_templates(COMPANY) if each.name == template.name)
		self.assertEqual(found.exemption_reason, "§ 4 Nr. 14 UStG")
		self.assertEqual(check.check([found]), [])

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


TAKE_OVER_COMPANY = "Steuerbote Test Übernahme GmbH"
TAKE_OVER_ABBR = "STXB"
# Briefbote's tables of tax cases as it kept them: the columns the take-over reads.
BRIEFBOTE_SCHEMA = {
	"Business Document Tax Case": "taxes_and_charges",
	"Business Document Purchase Tax Case": "purchase_taxes_and_charges",
}


class IntegrationTestTakeOver(IntegrationTestCase):
	"""The take-over of Briefbote's tax cases against tables of the old schema, made and filled by the test. DDL
	commits, so the class removes its tables and templates itself."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.skip = any(frappe.db.table_exists(table, cached=False) for table in BRIEFBOTE_SCHEMA)
		if cls.skip:
			return
		make_company(TAKE_OVER_COMPANY, TAKE_OVER_ABBR)
		accounts = {
			number: make_account(
				TAKE_OVER_COMPANY, number, name, "Liability", account_type="Tax", tax_rate=19
			)
			for number, name in (("1577", "Vorsteuer 13b"), ("1787", "Umsatzsteuer 13b"))
		}
		cls.templates = {
			title: cls.insert(doctype, title, accounts)
			for doctype, title in (
				(SALES, "Eigene Ausfuhr"),
				(PURCHASE, "Arztpraxis"),
				(PURCHASE, "Bauleistungen nach § 13b UStG"),
				(PURCHASE, "Eigene 13b"),
			)
		}
		for table, field in BRIEFBOTE_SCHEMA.items():
			frappe.db.sql_ddl(
				f"create table `tab{table}` (name varchar(140) primary key, parent varchar(140), "
				f"parenttype varchar(140), parentfield varchar(140), idx int, {field} varchar(140), "
				"tax_case varchar(140), exemption_reason text)"
			)
		t = cls.templates
		for index, (table, template, case, reason) in enumerate(
			(
				("Business Document Tax Case", t["Eigene Ausfuhr"], "Export", ""),
				("Business Document Purchase Tax Case", t["Arztpraxis"], "Tax exempt", "§ 4 Nr. 14 UStG"),
				(
					"Business Document Purchase Tax Case",
					t["Bauleistungen nach § 13b UStG"],
					"Reverse charge in Germany",
					"",
				),
				("Business Document Purchase Tax Case", t["Eigene 13b"], "Reverse charge in Germany", ""),
			),
			start=1,
		):
			rows = frappe.qb.Table(f"tab{table}")
			frappe.qb.into(rows).columns(
				"name",
				"parent",
				"parenttype",
				"parentfield",
				"idx",
				BRIEFBOTE_SCHEMA[table],
				"tax_case",
				"exemption_reason",
			).insert(
				f"row-{index}",
				TAKE_OVER_COMPANY,
				"Business Document Settings",
				"tax_cases",
				index,
				template,
				case,
				reason,
			).run()

	@classmethod
	def insert(cls, doctype: str, title: str, accounts: dict[str, str]) -> str:
		taxes = []
		if doctype == PURCHASE and "13b" in title:
			taxes = [
				{
					"charge_type": "On Net Total",
					"category": "Total",
					"add_deduct_tax": add,
					"account_head": account,
					"rate": 0,
					"description": title,
				}
				for add, account in (("Add", accounts["1577"]), ("Deduct", accounts["1787"]))
			]
		return (
			frappe.get_doc({"doctype": doctype, "title": title, "company": TAKE_OVER_COMPANY, "taxes": taxes})
			.insert(ignore_permissions=True)
			.name
		)

	@classmethod
	def tearDownClass(cls):
		if not cls.skip:
			for title, name in cls.templates.items():
				frappe.delete_doc(PURCHASE if title != "Eigene Ausfuhr" else SALES, name, force=True)
			# The DDL commits the deletions above with it.
			for table in BRIEFBOTE_SCHEMA:
				frappe.db.sql_ddl(f"drop table if exists `tab{table}`")
		super().tearDownClass()

	def setUp(self):
		if self.skip:
			self.skipTest("Briefbote keeps its tables of tax cases on this site")

	def test_the_cases_and_the_purchase_reason_are_taken_over_where_the_presets_agree(self):
		t = self.templates
		classified = tax_cases.take_over_from_briefbote()
		self.assertEqual(
			sorted(classified),
			sorted([t["Eigene Ausfuhr"], t["Arztpraxis"], t["Bauleistungen nach § 13b UStG"]]),
		)
		self.assertEqual(
			frappe.db.get_value(SALES, t["Eigene Ausfuhr"], ["steuerbote_tax_case", "steuerbote_tax_notice"]),
			("Export", "export"),
		)
		self.assertEqual(
			frappe.db.get_value(
				PURCHASE, t["Arztpraxis"], ["steuerbote_tax_case", "steuerbote_tax_exemption_reason"]
			),
			("Tax Exempt", "§ 4 Nr. 14 UStG"),
		)
		self.assertEqual(
			frappe.db.get_value(PURCHASE, t["Bauleistungen nach § 13b UStG"], "steuerbote_tax_case"),
			"Reverse Charge in Germany (§ 13b UStG)",
		)
		self.assertFalse(frappe.db.get_value(PURCHASE, t["Eigene 13b"], "steuerbote_tax_case"))
		self.assertEqual(tax_cases.take_over_from_briefbote(), [])

	def test_the_take_over_runs_after_the_install_too(self):
		with (
			patch.object(tax_cases, "take_over_from_briefbote") as take_over,
			patch.object(tax_cases, "sync_fixtures") as sync,
		):
			tax_cases.take_over_after_install()
		sync.assert_called_once_with("steuerbote")
		take_over.assert_called_once_with()
