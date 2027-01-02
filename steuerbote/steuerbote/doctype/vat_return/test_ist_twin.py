"""The same month of one company once under Soll and once bei Ist-Versteuerung, without turnover whose tax hangs on the
payment: purchases with input tax, an intra-community delivery to a customer without USt-IdNr. and a service received
under § 13b UStG. Their timing does not change with the taxation (§ 13 Abs. 1 Nr. 6, § 13b Abs. 1 and 2, § 18b UStG),
so Berechnen gives the same Kennzahlen, hints and watched accounts, and an override with a reason and a row by hand
work as under Soll; only the mapping and the taxation of the year differ. The company, its customer and every amount
are invented."""

from decimal import Decimal

import frappe
from frappe.tests import IntegrationTestCase

from steuerbote.tests import helpers
from steuerbote.ustva import LATEST_YEAR, plausibility

IGNORE_TEST_RECORD_DEPENDENCIES = ["Account", "Company", "DocType"]

COMPANY = "Steuerbote Test Ist-Zwilling GmbH"
ABBR = "STZI"
EU_CUSTOMER = "Steuerbote Ist-Zwilling EU-Kunde"
MAPPING = "VAT Return Mapping"
YEAR = 2026
MONTH = 5
# The accounts of the month beside those of helpers.IST_ACCOUNTS, by number: name and root type.
ACCOUNTS = {
	"1576": ("Abziehbare Vorsteuer 19 %", "Asset"),
	"1577": ("Abziehbare Vorsteuer nach § 13b UStG 19 %", "Asset"),
	"1787": ("Umsatzsteuer nach § 13b UStG 19 %", "Liability"),
	"3123": (
		"Sonstige Leistungen eines im anderen EU-Land ansässigen Unternehmers 19 % Vorsteuer und 19 % Umsatzsteuer",
		"Expense",
	),
	"4980": ("Betriebsbedarf", "Expense"),
	"8125": ("Steuerfreie innergemeinschaftliche Lieferungen", "Income"),
}


def money(value) -> Decimal:
	return Decimal(str(value or 0)).quantize(Decimal("0.01"))


class TestIstTwin(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.accounts = helpers.make_ist_company(COMPANY, ABBR)
		for number, (name, root_type) in ACCOUNTS.items():
			cls.accounts[number] = frappe.db.get_value(
				"Account", {"company": COMPANY, "account_number": number}
			) or helpers.make_account(COMPANY, number, name, root_type)
		if not frappe.db.exists("Customer", EU_CUSTOMER):
			helpers.make_customer(EU_CUSTOMER, "Austria")
		if not frappe.db.exists("VAT Return Settings", COMPANY):
			helpers.make_settings(
				COMPANY, [(YEAR, "monthly", 1)], street="Hauptstraße 1", postal_code="80331", city="München"
			)
		if not frappe.db.exists(MAPPING, COMPANY):
			helpers.make_mapping(COMPANY)
		helpers.ensure_fiscal_year(COMPANY, f"{YEAR}-01-01")
		frappe.cache.delete_value("fiscal_years")

	def setUp(self):
		frappe.db.savepoint("ist_twin_test")
		self.addCleanup(frappe.db.rollback, save_point="ist_twin_test")
		# The twin compares Soll and Ist without the year before: 2025 as a year without Kennzahlen.
		# test_the_ist_month_compares_with_the_soll_year_before_only_by_a_hint stops this for the real 2025.
		self.without_2025 = helpers.without_the_catalogue_of(self)
		self.book_the_month()

	def book_the_month(self) -> None:
		a = self.accounts
		day = f"{YEAR}-{MONTH:02d}"
		helpers.post_ledger(
			COMPANY,
			"Journal Entry",
			"JV-ZW-1",
			f"{day}-04",
			[(a["4980"], "100", 0), (a["1576"], "19", 0), (a["1200"], 0, "119")],
		)
		helpers.post_sales_invoice(
			COMPANY,
			"RE-ZW-2",
			EU_CUSTOMER,
			f"{day}-11",
			[(a["1400"], "2000", 0), (a["8125"], 0, "2000")],
			items=[(a["8125"], "2000")],
		)
		helpers.post_ledger(
			COMPANY,
			"Journal Entry",
			"JV-ZW-3",
			f"{day}-18",
			[(a["3123"], "500", 0), (a["1577"], "95", 0), (a["1787"], 0, "95"), (a["1200"], 0, "500")],
		)

	def calculated(self):
		doc = frappe.get_doc(
			{
				"doctype": "VAT Return",
				"company": COMPANY,
				"year": YEAR,
				"rhythm": "monthly",
				"period_index": MONTH,
			}
		).insert()
		doc.calculate()
		doc = frappe.get_doc("VAT Return", doc.name)
		row = next(row for row in doc.kennzahlen if row.kennzahl == "66")
		row.update({"override": 20, "override_reason": "Vorsteuer einer Rechnung vom Monatsende, erfunden"})
		doc.append(
			"kennzahlen",
			{"kennzahl": "45", "override": 300, "override_reason": "Leistung im Drittland, erfunden"},
		)
		doc.save()
		doc.reload()
		return doc

	def seen(self, doc) -> dict:
		"""What the return files and says, but for Kz 81, 86 and the taxation."""
		return {
			"kennzahlen": [
				(
					row.kennzahl,
					money(row.reported),
					money(row.tax),
					money(row.override),
					row.override_reason,
					money(row.final),
				)
				for row in doc.kennzahlen
				if row.kennzahl not in ("81", "86")
			],
			"hints": [
				(row.severity, row.code, row.text, row.voucher_type, row.voucher_no) for row in doc.hints
			],
			"watched": [(row.account_number, money(row.debit), money(row.credit)) for row in doc.unmapped],
			"comparison": [tuple(row.as_dict(no_default_fields=True).values()) for row in doc.comparison],
		}

	def test_the_month_bei_ist_files_and_says_what_it_does_under_soll(self):
		soll = self.calculated()
		self.assertEqual(soll.taxation, "Soll")
		under_soll = self.seen(soll)
		self.assertTrue(under_soll["hints"])
		frappe.delete_doc("VAT Return", soll.name)
		mapping = frappe.get_doc(MAPPING, COMPANY)
		with helpers.ist_year(COMPANY, LATEST_YEAR):
			mapping.load_defaults()
			mapping.save()
		with helpers.ist_year(COMPANY, YEAR):
			ist = self.calculated()
		self.assertEqual(ist.taxation, "Ist")
		self.assertEqual(self.seen(ist), under_soll)
		kennzahlen = {row.kennzahl: money(row.final) for row in ist.kennzahlen}
		self.assertEqual(
			(kennzahlen["41"], kennzahlen["46"], kennzahlen["66"], kennzahlen["45"]),
			(money(2000), money(500), money(20), money(300)),
		)

	def test_the_ist_month_compares_with_the_soll_year_before_only_by_a_hint(self):
		"""With the real 2025 the Ist return of 2026 of a company that was on Soll in 2025 does not compare with
		2025: the year before was computed under another taxation, which the hint BESTEUERUNG-ANDERS names; the
		Soll twin compares with 2025 and has no such hint."""
		self.without_2025.stop()
		soll = self.calculated()
		not_compared = {plausibility.Code.MAPPING_UNFIT.value, plausibility.Code.OTHER_TAXATION.value}
		self.assertFalse(not_compared & {row.code for row in soll.hints})
		frappe.delete_doc("VAT Return", soll.name)
		mapping = frappe.get_doc(MAPPING, COMPANY)
		with helpers.ist_year(COMPANY, LATEST_YEAR):
			mapping.load_defaults()
			mapping.save()
		with helpers.ist_year(COMPANY, YEAR):
			ist = self.calculated()
		self.assertEqual(ist.taxation, "Ist")
		self.assertIn(plausibility.Code.OTHER_TAXATION.value, {row.code for row in ist.hints})
