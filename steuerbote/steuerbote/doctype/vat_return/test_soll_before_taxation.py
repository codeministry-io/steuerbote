"""A Voranmeldung and an Umsatzsteuererklärung of a company under Soll, calculated before the field taxation existed,
go to the Finanzamt as they did. bench migrate adds the column taxation to VAT Return, Annual VAT Return and VAT Return
Mapping and leaves it empty on the documents already there. Such a document was computed under Soll, the only taxation
Steuerbote had then (§ 16 Abs. 1 Satz 1 UStG), so it is read as Soll: without Berechnen it makes the same file, is
checked through ERiC and is filed with the Kennzahlen it holds.

A company of SKR03 files quarterly. Its four Voranmeldungen of the year are filed in Mein ELSTER, its
Umsatzsteuererklärung is calculated, and a corrected Voranmeldung for the fourth quarter is calculated; then the
column taxation of both and of the mapping is emptied as bench migrate leaves it. The company and every amount are
invented."""

from decimal import Decimal
from pathlib import Path

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import flt

from steuerbote.tests import helpers
from steuerbote.tests.transmitting import Transmitting

IGNORE_TEST_RECORD_DEPENDENCIES = ["Account", "Annual VAT Return", "Company", "DocType", "VAT Return"]

COMPANY = "Steuerbote Test Soll vor der Besteuerung GmbH"
ABBR = "STSV"
YEAR = 2026
# After the end of the year: every quarter has ended, the Umsatzsteuererklärung can be calculated.
TODAY = f"{YEAR + 1}-03-01 09:00:00"
MEIN_ELSTER = "mein_elster"
VAT_RETURN = "VAT Return"
ANNUAL = "Annual VAT Return"
MAPPING = "VAT Return Mapping"
# The legal form and the address for tax returns of the company in the fields of ERP-Germany.
IDENTITY = {
	"legal_form": "GmbH",
	"filing_street": "Musterweg",
	"filing_house_number": "12",
	"filing_postal_code": "80331",
	"filing_town": "München",
	"filing_country": "Germany",
}
ACCOUNTS = {
	"8400": ("Erlöse 19 % USt", "Income"),
	"1776": ("Umsatzsteuer 19 %", "Liability"),
	"1576": ("Abziehbare Vorsteuer 19 %", "Asset"),
	"1200": ("Bank", "Asset"),
	"1400": ("Forderungen aus Lieferungen und Leistungen", "Asset"),
	"4980": ("Betriebsbedarf", "Expense"),
}


def money(value) -> Decimal:
	return Decimal(str(flt(value, 2))).quantize(Decimal("0.01"))


def contents(url: str) -> bytes:
	return Path(frappe.get_doc("File", {"file_url": url}).get_full_path()).read_bytes()


def kennzahlen(doc) -> list[tuple]:
	return [(row.kennzahl, money(row.final), money(row.tax)) for row in doc.kennzahlen]


class TestSollBeforeTaxation(Transmitting, IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		helpers.make_company(COMPANY, ABBR)
		a = {
			number: helpers.make_account(COMPANY, number, name, root_type)
			for number, (name, root_type) in ACCOUNTS.items()
		}
		helpers.ensure_fiscal_year(COMPANY, f"{YEAR}-06-30")
		frappe.cache.delete_value("fiscal_years")
		if not frappe.db.exists("VAT Return Settings", COMPANY):
			helpers.make_settings(
				COMPANY,
				[(YEAR, "quarterly", 1)],
				filer_name=COMPANY,
				street="Musterweg 12",
				postal_code="80331",
				city="München",
			)
		if not frappe.db.exists(MAPPING, COMPANY):
			helpers.make_mapping(COMPANY)
		if not frappe.db.exists("Annual Filing Settings", COMPANY):
			helpers.set_identity(COMPANY, **IDENTITY)
			frappe.get_doc({"doctype": "Annual Filing Settings", "company": COMPANY}).insert(
				ignore_permissions=True
			)
		if frappe.db.exists(VAT_RETURN, {"company": COMPANY}):
			return
		with cls.freeze_time(TODAY):
			for quarter, (sale, purchase) in enumerate(((1000, 200), (2000, 300), (1500, 0), (3000, 400)), 1):
				month = quarter * 3 - 1
				tax = sale * 19 // 100
				helpers.post_journal_entry(
					COMPANY,
					f"{YEAR}-{month:02d}-10",
					[(a["1400"], sale + tax, 0), (a["8400"], 0, sale), (a["1776"], 0, tax)],
				)
				if purchase:
					helpers.post_journal_entry(
						COMPANY,
						f"{YEAR}-{month:02d}-20",
						[
							(a["4980"], purchase, 0),
							(a["1576"], purchase * 19 // 100, 0),
							(a["1200"], 0, purchase + purchase * 19 // 100),
						],
					)
				filed = cls.vat_return(quarter)
				filed.mark_filed_outside(filed_via=MEIN_ELSTER)

	@classmethod
	def vat_return(cls, quarter: int, **fields):
		doc = frappe.get_doc(
			{
				"doctype": VAT_RETURN,
				"company": COMPANY,
				"year": YEAR,
				"rhythm": "quarterly",
				"period_index": quarter,
				**fields,
			}
		).insert()
		doc.calculate()
		doc.reload()
		return doc

	def setUp(self):
		super().setUp()
		frappe.db.savepoint("soll_before_taxation_test")
		self.addCleanup(frappe.db.rollback, save_point="soll_before_taxation_test")
		self.enterContext(self.freeze_time(TODAY))

	def calculated_before_the_change(self):
		"""The Umsatzsteuererklärung and the corrected Voranmeldung, calculated, then without taxation."""
		annual = frappe.get_doc({"doctype": ANNUAL, "company": COMPANY, "year": YEAR}).insert()
		annual.calculate()
		annual.reload()
		correction = self.vat_return(4, is_correction=1)
		self.assertEqual(
			(annual.taxation, annual.status, correction.taxation, correction.status),
			("Soll", "Bereit", "Soll", "Bereit"),
		)
		self.assertEqual(frappe.db.get_value(MAPPING, COMPANY, "taxation"), "Soll")
		return annual, correction

	def migrated(self, *documents) -> None:
		"""Empty the column taxation as bench migrate leaves it on documents made before it existed."""
		for doctype, name in ((doc.doctype, doc.name) for doc in documents):
			frappe.db.set_value(doctype, name, "taxation", None, update_modified=False)
		frappe.db.set_value(MAPPING, COMPANY, "taxation", None, update_modified=False)
		for doctype, name in [*((doc.doctype, doc.name) for doc in documents), (MAPPING, COMPANY)]:
			self.assertFalse(frappe.db.get_value(doctype, name, "taxation"))

	def test_a_return_and_an_erklaerung_without_taxation_are_filed_as_soll_without_berechnen(self):
		annual, correction = self.calculated_before_the_change()
		nutzdaten = annual.nutzdaten("00000")
		lines = [(row.feldkennung, money(row.form_amount)) for row in annual.lines]
		file = contents(correction.make_import_file())
		filed_kennzahlen = kennzahlen(correction)
		self.migrated(annual, correction)

		annual = frappe.get_doc(ANNUAL, annual.name)
		self.assertEqual(annual.nutzdaten("00000"), nutzdaten)
		checked, _, _ = self.transmitted(annual, "validate")
		self.assertEqual((checked.status, checked.outcome), ("Erfolgreich", "valid"))
		annual.mark_filed_outside(filed_via=MEIN_ELSTER)
		annual.reload()
		self.assertEqual((annual.docstatus, annual.status), (1, "Abgegeben"))
		self.assertEqual([(row.feldkennung, money(row.form_amount)) for row in annual.lines], lines)

		correction = frappe.get_doc(VAT_RETURN, correction.name)
		self.assertEqual(contents(correction.make_import_file()), file)
		checked, _, _ = self.transmitted(correction, "validate")
		self.assertEqual((checked.status, checked.outcome), ("Erfolgreich", "valid"))
		correction.mark_filed_outside(filed_via=MEIN_ELSTER)
		correction.reload()
		self.assertEqual((correction.docstatus, correction.status), (1, "Abgegeben"))
		self.assertEqual(kennzahlen(correction), filed_kennzahlen)
		for doctype, name in ((ANNUAL, annual.name), (VAT_RETURN, correction.name)):
			self.assertFalse(frappe.db.get_value(doctype, name, "taxation"))
