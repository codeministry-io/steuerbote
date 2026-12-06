"""A VAT Return of a month bei Ist-Versteuerung (a year made Ist by helpers.ist_year) goes the way of one under Soll,
because the form USt 1 A asks nothing about the taxation (catalogue in steuerbote/ustva/kennzahlen.py): the file for
the import into Mein ELSTER follows the schema of its year, Prüfen, Testsenden and Senden go through ERiC (Datenart
UStVA) with FakeEric of steuerbote/tests/transmitting.py, Prüfen with ERiC gives the preview of the return, a corrected
return carries Kz 10, and the print format Umsatzsteuer-Voranmeldung shows the Kennzahlen of the return. The company,
its customer and every amount are invented."""

from decimal import Decimal
from pathlib import Path

import frappe
from frappe.tests import IntegrationTestCase
from lxml import etree

from steuerbote.elster.tests import eric_schema
from steuerbote.steuerbote.doctype.vat_return.test_statutory_tax import PRINT_FORMAT, cells
from steuerbote.tests import helpers
from steuerbote.tests.transmitting import PROTOCOL, FakeEric, Transmitting
from steuerbote.ustva import LATEST_YEAR

IGNORE_TEST_RECORD_DEPENDENCIES = ["Account", "Company", "DocType"]

COMPANY = "Steuerbote Test Ist-Abgabe GmbH"
ABBR = "STIA"
CUSTOMER = "Steuerbote Ist-Abgabe Kunde"
YEAR = 2026


def money(value) -> Decimal:
	return Decimal(str(value or 0)).quantize(Decimal("0.01"))


def contents(url: str) -> bytes:
	return Path(frappe.get_doc("File", {"file_url": url}).get_full_path()).read_bytes()


def kennzahlen(document: bytes | str) -> dict[str, str]:
	"""Name and text of each Kennzahl of Umsatzsteuervoranmeldung in a file or in the Nutzdaten of a run."""
	(anmeldung,) = etree.fromstring(document).iter("{*}Umsatzsteuervoranmeldung")
	return {
		etree.QName(child).localname: child.text
		for child in anmeldung
		if etree.QName(child).localname.startswith("Kz")
	}


class TestIstFiling(Transmitting, IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.accounts = helpers.make_ist_company(COMPANY, ABBR)
		if not frappe.db.exists("Customer", CUSTOMER):
			helpers.make_customer(CUSTOMER, "Germany")
		if not frappe.db.exists("VAT Return Settings", COMPANY):
			helpers.make_settings(
				COMPANY,
				[(YEAR, "monthly", 1)],
				filer_name=COMPANY,
				street="Hauptstraße 1",
				postal_code="80331",
				city="München",
			)
		if not frappe.db.exists("VAT Return Mapping", COMPANY):
			with helpers.ist_year(COMPANY, LATEST_YEAR):
				helpers.make_mapping(COMPANY)
		helpers.ensure_fiscal_year(COMPANY, f"{YEAR}-01-01")
		frappe.cache.delete_value("fiscal_years")

	def setUp(self):
		super().setUp()
		frappe.db.savepoint("ist_filing_test")
		self.addCleanup(frappe.db.rollback, save_point="ist_filing_test")
		self.enterContext(helpers.ist_year(COMPANY, YEAR))

	def paid(self, month: int) -> None:
		"""An invoice of 1,000 euros and 190 euros of tax in the month before, paid with 595 euros in the month: the
		month files Kz 81 of 500 euros and the 95 euros of tax moved."""
		invoice = f"RE-IA-{month}"
		helpers.post_ist_sales_invoice(
			COMPANY,
			self.accounts,
			invoice,
			CUSTOMER,
			f"{YEAR}-{month - 1:02d}-12",
			[("8400", "1000", "1766", "190")],
		)
		helpers.post_ist_payment_entry(
			COMPANY,
			self.accounts,
			f"ZE-IA-{month}",
			CUSTOMER,
			f"{YEAR}-{month:02d}-05",
			[(invoice, "595")],
			[(invoice, "1766", "1776", "95")],
		)

	def calculated(self, month: int, **fields):
		doc = frappe.get_doc(
			{
				"doctype": "VAT Return",
				"company": COMPANY,
				"year": YEAR,
				"rhythm": "monthly",
				"period_index": month,
				**fields,
			}
		).insert()
		doc.calculate()
		doc.reload()
		return doc

	def ready(self, month: int, **fields):
		doc = self.calculated(month, **fields)
		self.assertEqual((doc.taxation, doc.ready, doc.status), ("Ist", 1, "Bereit"))
		return doc

	def test_the_file_for_mein_elster_files_the_entgelt_received_and_follows_the_schema_of_its_year(self):
		self.paid(3)
		doc = self.ready(3)
		document = contents(doc.make_import_file())
		self.assertEqual(kennzahlen(document), {"Kz81": "500", "Kz83": "95.00"})
		schema = eric_schema.nutzdaten_schema(YEAR)
		self.assertTrue(schema.validate(etree.ElementTree(etree.fromstring(document))), schema.error_log)

	def test_pruefen_and_testsenden_go_through_the_simulation_as_under_soll(self):
		self.paid(4)
		doc = self.ready(4)
		checked, _, run = self.transmitted(doc, "validate")
		self.assertEqual(
			(checked.operation, checked.status, checked.outcome, checked.simulated),
			("validate", "Erfolgreich", "valid", 1),
		)
		self.assertIn("SIM-000", self.codes(checked))
		self.assertEqual(kennzahlen(run.call_args.args[1]), {"Kz09": "00000", "Kz81": "500", "Kz83": "95.00"})
		sent, _, _ = self.transmitted(doc, "test_send")
		self.assertEqual(
			(sent.status, sent.outcome, sent.simulated, sent.testmerker),
			("Erfolgreich", "accepted", 1, "700000004"),
		)
		doc.reload()
		self.assertEqual((doc.docstatus, doc.status), (0, "Bereit"))

	def test_senden_files_the_return_and_a_correction_carries_kz10(self):
		self.use_runtime()
		self.paid(5)
		first = self.ready(5)
		fake = FakeEric()
		self.transmitted(first, "send", fake, self.stash(first))
		self.assertEqual((first.docstatus, first.status), (1, "Abgegeben"))
		correction = self.ready(5, is_correction=1)
		self.transmitted(correction, "send", fake, self.stash(correction))
		first.reload()
		self.assertEqual((first.status, correction.docstatus, correction.status), ("Ersetzt", 1, "Abgegeben"))
		filed, corrected = (kennzahlen(run["nutzdaten"]) for run in fake.runs)
		self.assertEqual(filed, {"Kz09": "12345", "Kz81": "500", "Kz83": "95.00"})
		self.assertEqual(corrected, {**filed, "Kz10": "1"})

	def test_the_print_format_shows_the_kennzahlen_of_the_return(self):
		self.paid(6)
		doc = self.ready(6)
		row = next(row for row in doc.kennzahlen if row.kennzahl == "81")
		self.assertEqual(
			(money(row.final), money(row.tax), money(doc.kz83)), (money(500), money(95), money(95))
		)
		printed = cells(frappe.get_print("VAT Return", doc.name, print_format=PRINT_FORMAT, no_letterhead=1))
		self.assertIn("13 | Steuerpflichtige Umsätze zum Steuersatz von 19 % | 81 | 500 | | 95,00 |", printed)

	def test_pruefen_with_eric_gives_the_preview_of_the_return(self):
		self.use_runtime()
		self.paid(7)
		doc = self.ready(7)
		checked, _, _ = self.transmitted(doc, "validate", FakeEric())
		self.assertEqual(
			(checked.operation, checked.status, checked.outcome, checked.simulated),
			("validate", "Erfolgreich", "valid", 0),
		)
		self.assertEqual(self.attachment(checked, "protocol_pdf").get_content(), PROTOCOL)
		self.assertEqual(
			kennzahlen(self.attachment(checked, "xml").get_content()),
			{"Kz09": "12345", "Kz81": "500", "Kz83": "95.00"},
		)
		doc.reload()
		self.assertEqual((doc.docstatus, doc.status), (0, "Bereit"))
