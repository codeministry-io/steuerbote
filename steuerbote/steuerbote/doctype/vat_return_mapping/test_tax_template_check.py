"""Steuervorlagen prüfen: the accounts of a company's tax templates without a place in its VAT Return Mapping, at the
mapping and as hints of Berechnen."""

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import fmt_money

from steuerbote.steuerbote import setup
from steuerbote.tax_templates import template_accounts
from steuerbote.tests import helpers
from steuerbote.tests.helpers import (
	insert_record,
	make_account,
	make_company,
	make_mapping,
	make_settings,
	post_journal_entry,
)
from steuerbote.ustva import LATEST_YEAR

# The companies, their accounts and templates are made by the tests themselves.
IGNORE_TEST_RECORD_DEPENDENCIES = ["Account", "Company", "DocType"]

COMPANY = "Steuerbote Test Steuervorlagen GmbH"
ABBR = "STSV"
OTHER_COMPANY = "Steuerbote Test Steuervorlagen Zwei GmbH"
OTHER_ABBR = "STSW"

# SKR03 numbers: 1776 is checked, 1576 mapped, 1548 watched and 1767 (OSS) deliberately without Kennzahl by the
# defaults; 1775 and 1773 have no place there.
ACCOUNTS = {
	"8400": ("Erlöse 19 % USt", "Income"),
	"1776": ("Umsatzsteuer 19 %", "Liability"),
	"1775": ("Umsatzsteuer 16 %", "Liability"),
	"1773": ("Umsatzsteuer Altfall", "Liability"),
	"1767": ("Umsatzsteuer aus im anderen EU-Land steuerpflichtigen Lieferungen", "Liability"),
	"1576": ("Abziehbare Vorsteuer 19 %", "Asset"),
	"1548": ("Vorsteuer im Folgejahr abziehbar", "Asset"),
	"1200": ("Bank", "Asset"),
}
WITHOUT_NUMBER = "Steuer Sonderfall"
CHECK = "STEUERVORLAGE-OHNE-KENNZAHL"
BALANCE = "STEUERVORLAGE-SALDO-OHNE-KENNZAHL"


def euros(amount: int) -> str:
	return fmt_money(amount, currency="EUR")


def make_template(
	company: str, abbr: str, doctype: str, title: str, accounts: list[str], disabled: int = 0
) -> str:
	"""A tax template with a row per account, as ERPNext keeps it."""
	name = f"{title} - {abbr}"
	insert_record(doctype, name=name, title=title, company=company, disabled=disabled)
	table, field = {
		"Sales Taxes and Charges Template": ("Sales Taxes and Charges", "account_head"),
		"Purchase Taxes and Charges Template": ("Purchase Taxes and Charges", "account_head"),
		"Item Tax Template": ("Item Tax Template Detail", "tax_type"),
	}[doctype]
	for idx, account in enumerate(accounts, start=1):
		insert_record(
			table,
			name=f"{name}-{idx}",
			parent=name,
			parenttype=doctype,
			parentfield="taxes",
			idx=idx,
			description=title,
			**{field: account},
		)
	return name


class TestTaxTemplateCheck(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_company(COMPANY, ABBR)
		a = cls.account = {
			number: make_account(COMPANY, number, name, root_type)
			for number, (name, root_type) in ACCOUNTS.items()
		}
		cls.without_number = make_account(COMPANY, None, WITHOUT_NUMBER, "Liability")
		make_settings(COMPANY, [(2026, "monthly", 1)])
		make_mapping(COMPANY)
		sales, purchases, items = (
			"Sales Taxes and Charges Template",
			"Purchase Taxes and Charges Template",
			"Item Tax Template",
		)
		cls.templates = {
			"19": make_template(COMPANY, ABBR, sales, "Inland 19 %", [a["1776"]]),
			"16": make_template(COMPANY, ABBR, sales, "Inland 16 %", [a["1775"], a["1776"]]),
			"oss": make_template(COMPANY, ABBR, sales, "OSS Österreich", [a["1767"]]),
			"purchases": make_template(COMPANY, ABBR, purchases, "Einkauf Inland", [a["1576"], a["1548"]]),
			"items": make_template(COMPANY, ABBR, items, "Artikel 16 %", [a["1775"], cls.without_number]),
		}
		make_template(COMPANY, ABBR, sales, "Altfall", [a["1773"]], disabled=1)
		make_company(OTHER_COMPANY, OTHER_ABBR)
		other = make_account(OTHER_COMPANY, "1775", "Umsatzsteuer 16 %", "Liability")
		make_template(OTHER_COMPANY, OTHER_ABBR, sales, "Inland 16 %", [other])
		post_journal_entry(COMPANY, "2026-10-12", [(a["1200"], 16, 0), (a["1775"], 0, 16)])

	def roll_back_afterwards(self) -> None:
		frappe.db.savepoint("tax_template_test")
		self.addCleanup(frappe.db.rollback, save_point="tax_template_test")

	def calculated(self, period: int):
		doc = frappe.get_doc(
			{
				"doctype": "VAT Return",
				"company": COMPANY,
				"year": 2026,
				"rhythm": "monthly",
				"period_index": period,
			}
		).insert()
		doc.calculate()
		doc.reload()
		return doc

	def test_reads_every_account_of_the_enabled_templates_of_the_company(self):
		t = self.templates
		self.assertEqual(
			[
				(account.account, account.account_number, account.account_name, account.templates)
				for account in template_accounts(COMPANY)
			],
			[
				(self.account["1548"], "1548", ACCOUNTS["1548"][0], (t["purchases"],)),
				(self.account["1576"], "1576", ACCOUNTS["1576"][0], (t["purchases"],)),
				(self.account["1767"], "1767", ACCOUNTS["1767"][0], (t["oss"],)),
				(self.account["1775"], "1775", ACCOUNTS["1775"][0], (t["16"], t["items"])),
				(self.account["1776"], "1776", ACCOUNTS["1776"][0], (t["16"], t["19"])),
				(self.without_number, None, WITHOUT_NUMBER, (t["items"],)),
			],
		)

	def test_the_check_names_the_accounts_without_a_place_in_the_mapping(self):
		mapping = frappe.get_doc("VAT Return Mapping", COMPANY)
		self.assertEqual(
			mapping.check_tax_templates(),
			[
				{
					"account": self.account["1775"],
					"account_number": "1775",
					"account_name": ACCOUNTS["1775"][0],
					"templates": [self.templates["16"], self.templates["items"]],
				},
				{
					"account": self.without_number,
					"account_number": "",
					"account_name": WITHOUT_NUMBER,
					"templates": [self.templates["items"]],
				},
			],
		)

	def test_the_check_reads_the_mapping_as_the_form_holds_it(self):
		mapping = frappe.get_doc("VAT Return Mapping", COMPANY)
		mapping.append(
			"watched", {"account": self.account["1775"], "account_number": "1775", "level": "hint"}
		)
		self.assertEqual([row["account_number"] for row in mapping.check_tax_templates()], [""])

	def test_watching_adds_the_accounts_with_a_number_at_the_level_blocking_and_saves(self):
		self.roll_back_afterwards()
		mapping = frappe.get_doc("VAT Return Mapping", COMPANY)
		self.assertEqual(mapping.watch_template_accounts(), [self.account["1775"]])
		saved = frappe.get_doc("VAT Return Mapping", COMPANY)
		self.assertIn(
			(self.account["1775"], "1775", "blocking"),
			[(r.account, r.account_number, r.level) for r in saved.watched],
		)
		self.assertEqual([row["account"] for row in saved.check_tax_templates()], [self.without_number])
		with self.assertRaisesRegex(frappe.ValidationError, "mit Kontonummer|with an account number"):
			saved.watch_template_accounts()

	def test_berechnen_names_each_account_without_place_and_a_balance_on_one_holds_the_return(self):
		doc = self.calculated(10)
		self.assertEqual((doc.ready, doc.status), (0, "Berechnet"))
		with_balance = (
			f"Konto 1775 Umsatzsteuer 16 % aus den Steuervorlagen „{self.templates['16']}“ und "
			f"„{self.templates['items']}“ hat keinen Platz in der Kontenzuordnung und im Zeitraum einen "
			f"Saldo von {euros(16)} im Haben (Soll {euros(0)}, Haben {euros(16)}), der in keine Kennzahl "
			"eingeht. Ordnen Sie es in der Kontenzuordnung unter „Zuordnungen“ einer Kennzahl zu, prüfen Sie es "
			"unter „Verprobungen“ als Steuerkonto, oder beobachten Sie es unter „Beobachtete Konten“. Bis dahin "
			"ist die Meldung nicht bereit."
		)
		without_number = (
			f"Konto {WITHOUT_NUMBER} aus der Steuervorlage „{self.templates['items']}“ hat keine "
			"Kontonummer, deshalb kann keine Regel der Kontenzuordnung es zuordnen."
		)
		self.assertEqual(
			[(row.code, row.severity, row.text) for row in doc.hints if row.code in (CHECK, BALANCE)],
			[(BALANCE, "Fehler", with_balance), (CHECK, "Hinweis", without_number)],
		)

	def test_a_month_without_postings_names_the_account_without_a_balance(self):
		doc = self.calculated(9)
		self.assertIn(
			"hat keinen Platz in der Kontenzuordnung; im Zeitraum hat es keinen Saldo.",
			next(row.text for row in doc.hints if row.code == CHECK),
		)

	def test_an_account_watched_after_the_check_holds_the_return_instead(self):
		self.roll_back_afterwards()
		frappe.get_doc("VAT Return Mapping", COMPANY).watch_template_accounts()
		doc = self.calculated(10)
		self.assertEqual((doc.ready, doc.status), (0, "Berechnet"))
		self.assertEqual([row.account_number for row in doc.unmapped], ["1775"])
		self.assertEqual([row.code for row in doc.hints if row.code in (CHECK, BALANCE)], [CHECK])


ACQUIRING = "Steuerbote Test Erwerb GmbH"
ACQUIRING_ABBR = "STEW"
# ERPNext's own SKR03 chart with its German tax set-up: the template of an acquisition from the EU books the input tax on
# 1574 and the tax owed on 1774, but the chart has no account 3425 for the base, so the defaults keep no Verprobung of
# the acquisitions at 19 %.
ACQUIRING_ACCOUNTS = {
	"4930": ("Bürobedarf", "Expense"),
	"1574": ("Abziehbare Vorsteuer aus innergemeinschaftlichem Erwerb 19 %", "Asset"),
	"1774": ("Umsatzsteuer aus innergemeinschaftlichem Erwerb 19 %", "Liability"),
	"1200": ("Bank", "Asset"),
}


class TestAcquisitionWithoutBaseAccount(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_company(ACQUIRING, ACQUIRING_ABBR)
		a = cls.account = {
			number: make_account(ACQUIRING, number, name, root_type)
			for number, (name, root_type) in ACQUIRING_ACCOUNTS.items()
		}
		make_settings(ACQUIRING, [(2026, "monthly", 1)])
		make_mapping(ACQUIRING)
		cls.template = make_template(
			ACQUIRING,
			ACQUIRING_ABBR,
			"Purchase Taxes and Charges Template",
			"Lieferung aus der EU",
			[a["1574"], a["1774"]],
		)
		post_journal_entry(
			ACQUIRING,
			"2026-10-15",
			[(a["4930"], 200, 0), (a["1574"], 38, 0), (a["1774"], 0, 38), (a["1200"], 0, 200)],
		)

	def roll_back_afterwards(self) -> None:
		frappe.db.savepoint("acquisition_test")
		self.addCleanup(frappe.db.rollback, save_point="acquisition_test")

	def calculated(self):
		doc = frappe.get_doc(
			{
				"doctype": "VAT Return",
				"company": ACQUIRING,
				"year": 2026,
				"rhythm": "monthly",
				"period_index": 10,
			}
		).insert()
		doc.calculate()
		doc.reload()
		return doc

	def test_input_tax_of_an_acquisition_whose_tax_has_no_place_is_not_ready_and_names_the_mapping(self):
		self.roll_back_afterwards()
		doc = self.calculated()
		self.assertEqual(
			{row.kennzahl: row.amount for row in doc.kennzahlen if row.kennzahl in ("61", "89")}, {"61": 38}
		)
		self.assertEqual((doc.ready, doc.status), (0, "Berechnet"))
		errors = {row.code: row.text for row in doc.hints if row.severity == "Fehler"}
		self.assertEqual(set(errors), {BALANCE, "VORSTEUER-UEBER-ERWERBSTEUER"})
		self.assertIn(
			"Die Vorgaben für SKR03 prüfen es in der Verprobung „Umsatzsteuer aus innergemeinschaftlichem Erwerb "
			"19 %“, die die Bemessungsgrundlage eines Belegs ohne Grundlagenkonto in Kz 89 meldet. Die Verprobung "
			"braucht ein Grundlagenkonto der Vorgabe, etwa 3425",
			errors[BALANCE],
		)

	def test_with_the_base_account_of_the_defaults_the_verprobung_derives_the_base_and_the_return_is_consistent(
		self,
	):
		self.roll_back_afterwards()
		make_account(
			ACQUIRING,
			"3425",
			"Innergemeinschaftlicher Erwerb 19 % Vorsteuer und 19 % Umsatzsteuer",
			"Expense",
		)
		mapping = frappe.get_doc("VAT Return Mapping", ACQUIRING)
		offered = [row["id"] for row in mapping.compare_with_defaults()["differences"] if row["proposes"]]
		self.assertIn("check:Umsatzsteuer aus innergemeinschaftlichem Erwerb 19 %", offered)
		mapping.update_from_defaults(offered)
		doc = self.calculated()
		self.assertEqual(
			{row.kennzahl: row.amount for row in doc.kennzahlen if row.kennzahl in ("61", "89")},
			{"61": 38, "89": 200},
		)
		self.assertEqual([row.code for row in doc.hints if row.severity == "Fehler"], [])


IST_COMPANY = "Steuerbote Test Ist-Steuervorlagen GmbH"
IST_ABBR = "STIT"
ON_DUE_ACCOUNT = "STEUERVORLAGE-FAELLIGES-KONTO"


class TestIstTaxTemplateCheck(IntegrationTestCase):
	"""Bei Ist-Versteuerung (a year made Ist by helpers.ist_year) an invoice books its tax on the account not yet due
	until the payment (DATEV Dok.-Nr. 1080673), so Berechnen and Steuerbote einrichten name a template of sales taxes
	that books the tax of a domestic turnover on the due account, with the account not yet due of the defaults; under
	Soll they name none."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		a = cls.account = helpers.make_ist_company(IST_COMPANY, IST_ABBR)
		# With 1576, 1776 and 8400 Steuerbote einrichten finds the chart SKR03 from the accounts.
		a["1576"] = frappe.db.get_value(
			"Account", {"company": IST_COMPANY, "account_number": "1576"}
		) or make_account(IST_COMPANY, "1576", "Abziehbare Vorsteuer 19 %", "Asset")
		sales = "Sales Taxes and Charges Template"
		cls.on_due = make_template(IST_COMPANY, IST_ABBR, sales, "Inland 19 %", [a["1776"]])
		cls.not_due = make_template(IST_COMPANY, IST_ABBR, sales, "Inland 7 %", [a["1761"]])
		make_template(IST_COMPANY, IST_ABBR, "Purchase Taxes and Charges Template", "Einkauf", [a["1771"]])
		if not frappe.db.exists("VAT Return Settings", IST_COMPANY):
			make_settings(IST_COMPANY, [(2026, "monthly", 1)])
		if not frappe.db.exists("VAT Return Mapping", IST_COMPANY):
			make_mapping(IST_COMPANY)
		helpers.ensure_fiscal_year(IST_COMPANY, "2026-01-01")
		frappe.cache.delete_value("fiscal_years")

	def setUp(self):
		frappe.db.savepoint("ist_tax_template_test")
		self.addCleanup(frappe.db.rollback, save_point="ist_tax_template_test")

	def calculated(self, period: int):
		doc = frappe.get_doc(
			{
				"doctype": "VAT Return",
				"company": IST_COMPANY,
				"year": 2026,
				"rhythm": "monthly",
				"period_index": period,
			}
		).insert()
		doc.calculate()
		doc.reload()
		return doc

	def ist_mapping(self) -> None:
		mapping = frappe.get_doc("VAT Return Mapping", IST_COMPANY)
		with helpers.ist_year(IST_COMPANY, LATEST_YEAR):
			mapping.load_defaults()
			mapping.save()

	def mapping_notes(self) -> list[str]:
		"""The notes of Steuerbote einrichten on the mapping it makes."""
		frappe.delete_doc("VAT Return Mapping", IST_COMPANY)
		done = setup.set_up(IST_COMPANY)
		(step,) = (step for step in done["steps"] if step["key"] == "vat_return_mapping")
		return [note["text"] for note in step["notes"]]

	def test_bei_ist_berechnen_warns_of_the_template_of_sales_taxes_on_the_due_account(self):
		self.ist_mapping()
		with helpers.ist_year(IST_COMPANY, 2026):
			doc = self.calculated(9)
		self.assertEqual(doc.taxation, "Ist")
		self.assertEqual(
			[(row.code, row.severity, row.text) for row in doc.hints if row.code == ON_DUE_ACCOUNT],
			[
				(
					ON_DUE_ACCOUNT,
					"Warnung",
					f"Die Steuervorlage „{self.on_due}“ bucht die Umsatzsteuer eines Inlandsumsatzes (Kz 81) auf das "
					"fällige Konto 1776 Umsatzsteuer 19 %. Bei Ist-Versteuerung gehört die Steuer einer "
					"Ausgangsrechnung bis zur Zahlung auf das nicht fällige Konto, und erst die Zahlung bucht sie um: "
					"Stellen Sie die Vorlage auf das Konto 1766 der Vorgaben um.",
				)
			],
		)

	def test_under_soll_berechnen_names_no_template_on_a_due_account(self):
		doc = self.calculated(9)
		self.assertEqual(doc.taxation, "Soll")
		self.assertNotIn(ON_DUE_ACCOUNT, [row.code for row in doc.hints])

	def test_bei_ist_steuerbote_einrichten_names_the_template_on_the_due_account(self):
		with helpers.ist_year(IST_COMPANY, LATEST_YEAR):
			notes = self.mapping_notes()
		self.assertEqual(frappe.db.get_value("VAT Return Mapping", IST_COMPANY, "taxation"), "Ist")
		self.assertIn(
			"Bei Ist-Versteuerung Check Tax Templates finds templates of sales taxes that book the tax of a domestic "
			f"turnover on the due account: 1776 → 1766 ({self.on_due}). Point each template to the account not yet "
			"due, so that its tax is due only with the payment.",
			notes,
		)

	def test_under_soll_steuerbote_einrichten_names_no_template_on_a_due_account(self):
		notes = self.mapping_notes()
		self.assertEqual(frappe.db.get_value("VAT Return Mapping", IST_COMPANY, "taxation"), "Soll")
		self.assertFalse([note for note in notes if "due account" in note], notes)
