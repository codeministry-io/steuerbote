"""Steuerbote einrichten on a site for a company whose year is bei Ist-Versteuerung (helpers.ist_year): the mapping from
the defaults bei Ist, an open point for each account not yet due of the defaults that the company lacks or that is no
tax account and for a rounded total, nothing made or changed beyond what the setup makes under Soll, a second run
that changes nothing, and a payment of an opening invoice or of an invoice before the start of the books as a case
that holds the return (steuerbote/setup/ist.py, steuerbote/ustva/receipts.py case 7). The companies, customers,
accounts and amounts are invented."""

from datetime import date

import frappe
from frappe.tests import IntegrationTestCase

from steuerbote.setup import ist
from steuerbote.setup.steps import Note, Outcome
from steuerbote.steuerbote import setup
from steuerbote.tests import helpers
from steuerbote.tests.test_company_setup import company_with, hooked, outcomes, result_of, texts_of
from steuerbote.ustva import LATEST_YEAR

TODAY = date(2026, 11, 23)
SETTINGS = "VAT Return Settings"
MAPPING = "VAT Return Mapping"
GLOBAL_DEFAULTS = "Global Defaults"
IST_CASE = "IST-FALL-OFFEN"
CUSTOMER = "Steuerbote Einrichtung Ist Kunde"

# Each company has the accounts by which Steuerbote einrichten tells its chart (steuerbote/setup/chart.py).
SKR03_SIGNATURE = {
	"8400": ("Erlöse 19 % USt", "Income"),
	"1776": ("Umsatzsteuer 19 %", "Liability"),
	"1576": ("Abziehbare Vorsteuer 19 %", "Asset"),
}
SKR04_SIGNATURE = {
	"4400": ("Erlöse 19 % USt", "Income"),
	"3806": ("Umsatzsteuer 19 %", "Liability"),
	"1406": ("Abziehbare Vorsteuer 19 %", "Asset"),
}
TAX = {"account_type": "Tax"}
# name, abbreviation, accounts by number as (name, root type, fields of the account)
COMPANIES = {
	"skr03": (
		"Steuerbote Test Einrichtung Ist SKR03 GmbH",
		"STEI3",
		{
			**{number: (*account, {}) for number, account in SKR03_SIGNATURE.items()},
			"1766": ("Umsatzsteuer nicht fällig 19 %", "Liability", TAX),
			"1761": ("Umsatzsteuer nicht fällig 7 %", "Liability", TAX),
		},
	),
	"skr03_bare": (
		"Steuerbote Test Einrichtung Ist SKR03 Ohne GmbH",
		"STEIO",
		{number: (*account, {}) for number, account in SKR03_SIGNATURE.items()},
	),
	"skr04": (
		"Steuerbote Test Einrichtung Ist SKR04 GmbH",
		"STEI4",
		{
			**{number: (*account, {}) for number, account in SKR04_SIGNATURE.items()},
			"3816": ("Umsatzsteuer nicht fällig 19 %", "Liability", TAX),
			"3811": ("Umsatzsteuer nicht fällig 7 %", "Liability", TAX),
		},
	),
	"skr04_untyped": (
		"Steuerbote Test Einrichtung Ist SKR04 Ohne Art GmbH",
		"STEIA",
		{
			**{number: (*account, {}) for number, account in SKR04_SIGNATURE.items()},
			"3816": ("Umsatzsteuer nicht fällig 19 %", "Liability", {}),
			"3811": ("Umsatzsteuer nicht fällig 7 %", "Liability", {}),
		},
	),
	"skr04_bare": (
		"Steuerbote Test Einrichtung Ist SKR04 Ohne GmbH",
		"STEIB",
		{number: (*account, {}) for number, account in SKR04_SIGNATURE.items()},
	),
	"opening": ("Steuerbote Test Einrichtung Ist Eröffnung GmbH", "STEIE", {}),
}


def company(key: str) -> str:
	return COMPANIES[key][0]


def ist_points(done) -> list[tuple[str, tuple, bool]]:
	"""The notes of the step of the mapping that the setup gives bei Ist only (steuerbote/setup/ist.py)."""
	return [
		(note.template, note.values, note.open)
		for note in result_of(done, "vat_return_mapping").notes
		if note.template in ist.MESSAGES
	]


def snapshot(name: str) -> tuple:
	"""What the setup must leave as it is: the accounts of the company and the Global Defaults of ERPNext."""
	accounts = frappe.get_all(
		"Account", filters={"company": name}, fields=["name", "account_type", "modified"], order_by="name"
	)
	defaults = frappe.get_doc(GLOBAL_DEFAULTS).as_dict()
	return [tuple(account.values()) for account in accounts], {
		field: defaults.get(field) for field in ("disable_rounded_total", "default_currency", "modified")
	}


class TestCompanySetupIst(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.accounts = {}
		for key, (name, abbr, accounts) in COMPANIES.items():
			if key == "opening":
				cls.accounts[key] = helpers.make_ist_company(name, abbr)
				for number, (label, root_type) in SKR03_SIGNATURE.items():
					cls.accounts[key][number] = frappe.db.get_value(
						"Account", {"company": name, "account_number": number}
					) or helpers.make_account(name, number, label, root_type)
				continue
			fields = {"chart_of_accounts": "SKR04 mit Kontonummern"} if key.startswith("skr04") else {}
			cls.accounts[key] = company_with(name, abbr, {}, **fields)
			for number, (label, root_type, account_fields) in accounts.items():
				cls.accounts[key][number] = frappe.db.get_value(
					"Account", {"company": name, "account_number": number}
				) or helpers.make_account(name, number, label, root_type, **account_fields)
		if not frappe.db.exists("Customer", CUSTOMER):
			helpers.make_customer(CUSTOMER, "Germany")
		helpers.ensure_fiscal_year(company("opening"), "2026-01-01")
		frappe.cache.delete_value("fiscal_years")

	def setUp(self):
		frappe.db.savepoint("company_setup_ist_test")
		self.addCleanup(frappe.db.rollback, save_point="company_setup_ist_test")
		# These tests check the steps of the Voranmeldung; a step a module adds through the hook has tests of its own.
		self.enterContext(hooked([]))
		for name, _abbr, _accounts in COMPANIES.values():
			frappe.delete_doc_if_exists(MAPPING, name, force=True)
			frappe.delete_doc_if_exists(SETTINGS, name, force=True)
		self.rounded_total(disabled=True)

	def rounded_total(self, disabled: bool) -> None:
		"""Disable Rounded Total of the Global Defaults for the test; the site gets its own value back after it."""
		before = frappe.db.get_single_value(GLOBAL_DEFAULTS, "disable_rounded_total")
		frappe.db.set_single_value(GLOBAL_DEFAULTS, "disable_rounded_total", int(disabled))
		self.addCleanup(frappe.db.set_single_value, GLOBAL_DEFAULTS, "disable_rounded_total", before)

	def set_up_ist(self, key: str):
		with helpers.ist_year(company(key), LATEST_YEAR):
			return setup.run(company(key), TODAY)

	def test_bei_ist_the_mapping_comes_from_the_defaults_bei_ist_of_each_chart(self):
		for key, chart, due, not_due in (
			("skr03", "SKR03", "1776", "1766"),
			("skr04", "SKR04", "3806", "3816"),
		):
			with self.subTest(chart=chart):
				done = self.set_up_ist(key)
				self.assertEqual(outcomes(done)["vat_return_mapping"], Outcome.CREATED)
				mapping = frappe.get_doc(MAPPING, company(key))
				self.assertEqual((mapping.chart, mapping.taxation), (chart, "Ist"))
				self.assertEqual(mapping.defaults_version, f"{chart} Ist 2026.1")
				self.assertEqual(
					[(row.account_number, row.kennzahl) for row in mapping.rules if row.base_from_tax],
					[(due, "81")],
				)
				self.assertIn(not_due, [row.tax_accounts for row in mapping.checks])
				self.assertEqual(ist_points(done), [], "accounts of the type Tax and no rounded total")

	def test_the_setup_says_that_it_does_not_check_the_permission(self):
		"""The conditions of § 20 Satz 1 UStG, among them 800,000 euros of Gesamtumsatz in the year before; not an open
		point, since nothing of it can be settled in ERPNext, and nothing under Soll."""
		text = (
			"Steuerbote takes the Ist-Versteuerung from the tax regime of the company and does not check whether the "
			"Finanzamt permitted it or whether the turnover of the year before stays within 800,000 euros (§ 20 Satz 1 "
			"UStG)."
		)
		done = self.set_up_ist("skr03")
		self.assertIn(text, texts_of(done, "vat_return_mapping"))
		self.assertEqual(ist_points(done), [])
		self.assertNotIn(text, texts_of(setup.run(company("skr03_bare"), TODAY), "vat_return_mapping"))

	def test_each_missing_account_not_yet_due_is_an_open_point(self):
		for key, expected in (
			(
				"skr03_bare",
				[
					(ist.NOT_DUE_ACCOUNT_MISSING, ("1766", "81", "1776"), True),
					(ist.NOT_DUE_ACCOUNT_MISSING, ("1761", "86", "1771"), True),
				],
			),
			(
				"skr04_bare",
				[
					(ist.NOT_DUE_ACCOUNT_MISSING, ("3816", "81", "3806"), True),
					(ist.NOT_DUE_ACCOUNT_MISSING, ("3811", "86", "3801"), True),
				],
			),
		):
			with self.subTest(company=key):
				done = self.set_up_ist(key)
				self.assertEqual(ist_points(done), expected)
		self.assertIn(
			"Bei Ist-Versteuerung an invoice books the tax of Kz 81 on the account not yet due 3816, and the payment "
			"moves it to 3806; the company has no ledger account 3816. Create it with the Account Type Tax and take it "
			"into the mapping with Update Defaults.",
			texts_of(done, "vat_return_mapping"),
		)

	def test_an_account_not_yet_due_without_the_account_type_tax_is_an_open_point(self):
		done = self.set_up_ist("skr04_untyped")
		self.assertEqual(
			ist_points(done),
			[
				(ist.NOT_DUE_ACCOUNT_NOT_TAX, ("3816", "81", "3806"), True),
				(ist.NOT_DUE_ACCOUNT_NOT_TAX, ("3811", "86", "3801"), True),
			],
		)

	def test_a_rounded_total_is_an_open_point_and_the_setup_leaves_the_global_defaults(self):
		self.rounded_total(disabled=False)
		before = snapshot(company("skr03"))
		done = self.set_up_ist("skr03")
		self.assertEqual(ist_points(done), [(ist.ROUNDED_TOTAL_NOT_DISABLED, (23,), True)])
		self.assertIn(
			"Bei Ist-Versteuerung set Disable Rounded Total in the Global Defaults: until a Steuerberatung names with "
			"a source how the rounding adjustment of an invoice counts, an invoice with one holds the Voranmeldung as "
			"case 23.",
			texts_of(done, "vat_return_mapping"),
		)
		self.assertEqual(snapshot(company("skr03")), before)
		self.assertEqual(frappe.db.get_single_value(GLOBAL_DEFAULTS, "disable_rounded_total"), 0)

	def test_the_setup_makes_no_account_and_changes_none(self):
		for key in ("skr03_bare", "skr04_untyped"):
			with self.subTest(company=key):
				self.rounded_total(disabled=False)
				before = snapshot(company(key))
				self.set_up_ist(key)
				self.assertEqual(snapshot(company(key)), before)

	def test_under_soll_the_same_setup_names_no_such_point(self):
		self.rounded_total(disabled=False)
		for key in ("skr03_bare", "skr04_untyped"):
			with self.subTest(company=key):
				done = setup.run(company(key), TODAY)
				self.assertEqual(frappe.db.get_value(MAPPING, company(key), "taxation"), "Soll")
				self.assertEqual(ist_points(done), [])
				self.assertFalse(
					[text for text in texts_of(done, "vat_return_mapping") if "Ist-Versteuerung" in text]
				)

	def test_a_second_run_makes_nothing_changes_nothing_and_still_names_the_open_points(self):
		self.rounded_total(disabled=False)
		first = self.set_up_ist("skr03_bare")
		modified = {
			doctype: frappe.db.get_value(doctype, company("skr03_bare"), "modified")
			for doctype in (SETTINGS, MAPPING)
		}
		before = snapshot(company("skr03_bare"))
		second = self.set_up_ist("skr03_bare")
		self.assertFalse(setup.report(company("skr03_bare"), second)["changed"])
		self.assertEqual(outcomes(second)["vat_return_mapping"], Outcome.SKIPPED)
		self.assertEqual(
			{
				doctype: frappe.db.get_value(doctype, company("skr03_bare"), "modified")
				for doctype in (SETTINGS, MAPPING)
			},
			modified,
		)
		self.assertEqual(snapshot(company("skr03_bare")), before)
		self.assertEqual(ist_points(second), ist_points(first))
		self.assertEqual(len(ist_points(second)), 3)

	def test_a_payment_of_an_opening_invoice_or_of_one_before_the_start_of_the_books_is_a_case(self):
		"""The start of the books and the opening work as under Soll; a payment after the start of an invoice from
		before it holds the return as case 7 until a Steuerberatung names its treatment with a source."""
		name, accounts = company("opening"), self.accounts["opening"]
		helpers.make_settings(name, [(2026, "monthly", 1)], books_start="2026-06-01")
		self.set_up_ist("opening")
		self.assertEqual(frappe.db.get_value(MAPPING, name, "taxation"), "Ist")
		self.assertEqual(str(frappe.db.get_value(SETTINGS, name, "books_start")), "2026-06-01")
		for invoice, day, fields in (
			("RE-EI-1", "2026-05-31", {"is_opening": "Yes"}),
			("RE-EI-2", "2026-05-20", {}),
		):
			helpers.post_ist_sales_invoice(
				name, accounts, invoice, CUSTOMER, day, [("8400", "1000", "1766", "190")], **fields
			)
		for payment, invoice, day in (
			("ZE-EI-1", "RE-EI-1", "2026-06-10"),
			("ZE-EI-2", "RE-EI-2", "2026-06-11"),
		):
			helpers.post_ist_payment_entry(
				name,
				accounts,
				payment,
				CUSTOMER,
				day,
				[(invoice, "1190")],
				[(invoice, "1766", "1776", "190")],
			)
		with helpers.ist_year(name, 2026), helpers.ist_year(name, LATEST_YEAR):
			doc = frappe.get_doc(
				{
					"doctype": "VAT Return",
					"company": name,
					"year": 2026,
					"rhythm": "monthly",
					"period_index": 6,
				}
			).insert()
			doc.calculate()
			doc.reload()
		self.assertEqual(doc.taxation, "Ist")
		named = sorted(
			row.voucher_no for row in doc.hints if row.code == IST_CASE and row.text.startswith("Fall 7,")
		)
		self.assertEqual(named, ["ZE-EI-1", "ZE-EI-2"], [(row.code, row.text) for row in doc.hints])
		self.assertEqual((doc.ready, doc.status), (0, "Berechnet"))

	def test_the_open_points_are_notes_of_the_step_of_the_mapping(self):
		self.rounded_total(disabled=False)
		done = self.set_up_ist("skr03_bare")
		notes = result_of(done, "vat_return_mapping").notes
		self.assertIn(Note(ist.ROUNDED_TOTAL_NOT_DISABLED, (23,), open=True), notes)
		self.assertEqual(
			[note.template for note in notes if note.template in ist.MESSAGES][-1],
			ist.ROUNDED_TOTAL_NOT_DISABLED,
		)
