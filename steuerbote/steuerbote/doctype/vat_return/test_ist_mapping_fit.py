"""A VAT Return whose VAT Return Mapping is for another taxation than the tax regime of the company gives its year: a mapping
for Soll reads the turnover of a year bei Ist from the revenue accounts instead of the payments received (§ 20 UStG),
a mapping for Ist reads that of a year bei Soll from the payments instead of the invoices (§ 16 Abs. 1 Satz 1 UStG),
so Berechnen refuses either and names both taxations, and a return calculated before the mapping changed is neither
filed nor made into the file for Mein ELSTER, nor is one calculated under another taxation than its year has now. A
mapping is for one taxation (VAT Return Mapping.taxation), an import takes the taxation of its file. The company and every amount are invented."""

import re

import frappe
from frappe.tests import IntegrationTestCase

from steuerbote.tests import helpers
from steuerbote.ustva import LATEST_YEAR

IGNORE_TEST_RECORD_DEPENDENCIES = ["Account", "Company", "DocType"]

COMPANY = "Steuerbote Test Ist-Zuordnung passt GmbH"
ABBR = "STIP"
MAPPING = "VAT Return Mapping"
YEAR = 2026
MEIN_ELSTER = "mein_elster"


def unfit(mapping_taxation: str, year_taxation: str) -> str:
	"""The message of a mapping for ``mapping_taxation`` in a year the tax regime taxes as ``year_taxation``."""
	return re.escape(
		f"The VAT Return Mapping of {COMPANY} is for the taxation {mapping_taxation}, but the tax regime of the "
		f"company taxes {YEAR} as {year_taxation}: a return of {YEAR} is calculated and filed only with a mapping for "
		f"{year_taxation}."
	)


class TestIstMappingFit(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		helpers.make_ist_company(COMPANY, ABBR)
		if not frappe.db.exists("VAT Return Settings", COMPANY):
			helpers.make_settings(
				COMPANY, [(YEAR, "monthly", 1)], street="Hauptstraße 1", postal_code="80331", city="München"
			)
		if not frappe.db.exists(MAPPING, COMPANY):
			helpers.make_mapping(COMPANY)
		helpers.ensure_fiscal_year(COMPANY, f"{YEAR}-01-01")
		frappe.cache.delete_value("fiscal_years")

	def setUp(self):
		frappe.db.savepoint("ist_mapping_fit_test")
		self.addCleanup(frappe.db.rollback, save_point="ist_mapping_fit_test")

	def new_return(self, month: int):
		return frappe.get_doc(
			{
				"doctype": "VAT Return",
				"company": COMPANY,
				"year": YEAR,
				"rhythm": "monthly",
				"period_index": month,
			}
		).insert()

	def import_ist_mapping(self) -> None:
		"""The mapping of the company for Soll takes over every row of the file of a mapping for Ist, as Zuordnung
		importieren does with a file exported where the year of the latest form is a year bei Ist."""
		mapping = frappe.get_doc(MAPPING, COMPANY)
		with helpers.ist_year(COMPANY, LATEST_YEAR):
			mapping.load_defaults()
			mapping.save()
			text = mapping.export_mapping()["content"]
		mapping.load_defaults()
		mapping.save()
		self.assertEqual(mapping.taxation, "Soll")
		comparison = mapping.compare_with_file(content=text)
		self.assertEqual(comparison["taxation"], "Ist")
		chosen = [difference["id"] for difference in comparison["differences"]]
		mapping.import_file(content=text, chosen=chosen)
		self.assertEqual(frappe.db.get_value(MAPPING, COMPANY, "taxation"), "Ist")

	def assert_held(self, doc) -> None:
		self.assertEqual(frappe.db.get_value("VAT Return", doc.name, ["ready", "status"]), (0, "Entwurf"))

	def test_an_imported_mapping_for_ist_holds_a_return_of_a_year_bei_soll(self):
		self.import_ist_mapping()
		doc = self.new_return(1)
		with self.assertRaisesRegex(frappe.ValidationError, unfit("Ist", "Soll")):
			doc.calculate()
		self.assert_held(doc)

	def test_a_mapping_for_soll_holds_a_return_of_a_year_bei_ist(self):
		with helpers.ist_year(COMPANY, YEAR):
			doc = self.new_return(2)
			with self.assertRaisesRegex(frappe.ValidationError, unfit("Soll", "Ist")):
				doc.calculate()
		self.assert_held(doc)

	def test_a_return_calculated_before_the_mapping_changed_is_not_filed(self):
		"""Calculated with the mapping for Soll of a year bei Soll, the return holds amounts of Soll; after an import
		of a mapping for Ist it is neither made into the file for Mein ELSTER nor filed, remarks or not."""
		doc = self.new_return(3)
		doc.calculate()
		doc = frappe.get_doc("VAT Return", doc.name)
		doc.remarks = "Abgabe trotz Hinweisen, erfunden für den Test"
		doc.save()
		self.import_ist_mapping()
		doc = frappe.get_doc("VAT Return", doc.name)
		with self.assertRaisesRegex(frappe.ValidationError, unfit("Ist", "Soll")):
			doc.make_import_file()
		doc = frappe.get_doc("VAT Return", doc.name)
		with self.assertRaisesRegex(frappe.ValidationError, unfit("Ist", "Soll")):
			doc.mark_filed_outside(filed_via=MEIN_ELSTER)
		self.assertEqual(frappe.db.get_value("VAT Return", doc.name, "docstatus"), 0)

	def assert_not_filed(self, name: str, calculated_under: str, year_taxation: str) -> None:
		"""The return ``name``, calculated under ``calculated_under``, of a year the settings now tax as
		``year_taxation`` with a mapping for it: neither Prüfen and Testsenden, nor Senden, nor the file for Mein
		ELSTER, nor the note of its filing outside Steuerbote, until Berechnen computes it again."""
		message = re.escape(
			f"{name} was calculated under the taxation {calculated_under}, but the tax regime of the company taxes {YEAR} "
			f"as {year_taxation}: calculate it again, so that its Kennzahlen follow the taxation of the year."
		)
		for step in ("check_transmittable", "check_can_be_sent", "make_import_file", "mark_filed_outside"):
			doc = frappe.get_doc("VAT Return", name)
			arguments = {"filed_via": MEIN_ELSTER} if step == "mark_filed_outside" else {}
			with self.subTest(step), self.assertRaisesRegex(frappe.ValidationError, message):
				getattr(doc, step)(**arguments)
		self.assertEqual(frappe.db.get_value("VAT Return", name, "docstatus"), 0)

	def test_a_return_calculated_bei_ist_is_not_filed_once_its_year_and_its_mapping_are_soll(self):
		"""Calculated bei Ist, the return holds the Entgelte received (§ 20 UStG); the settings then tax its year as
		Soll and Vorgaben laden makes the mapping one for Soll, so mapping and settings fit again, but its Kennzahlen
		are still those of Ist, not the vereinbarten Entgelte of a month under Soll (§ 16 Abs. 1 Satz 1 UStG)."""
		self.import_ist_mapping()
		with helpers.ist_year(COMPANY, YEAR):
			doc = self.new_return(5)
			doc.calculate()
			doc = frappe.get_doc("VAT Return", doc.name)
			doc.remarks = "Abgabe trotz Hinweisen, erfunden für den Test"
			doc.save()
		self.assertEqual(doc.taxation, "Ist")
		mapping = frappe.get_doc(MAPPING, COMPANY)
		mapping.load_defaults()
		mapping.save()
		self.assertEqual(mapping.taxation, "Soll")
		self.assert_not_filed(doc.name, "Ist", "Soll")

	def test_a_return_calculated_bei_soll_is_not_filed_once_its_year_and_its_mapping_are_ist(self):
		doc = self.new_return(6)
		doc.calculate()
		doc = frappe.get_doc("VAT Return", doc.name)
		doc.remarks = "Abgabe trotz Hinweisen, erfunden für den Test"
		doc.save()
		self.assertEqual(doc.taxation, "Soll")
		self.import_ist_mapping()
		with helpers.ist_year(COMPANY, YEAR):
			self.assert_not_filed(doc.name, "Soll", "Ist")

	def test_a_mapping_of_the_taxation_of_the_year_calculates_the_return(self):
		doc = self.new_return(4)
		doc.calculate()
		self.assertIn(frappe.db.get_value("VAT Return", doc.name, "status"), ("Berechnet", "Bereit"))
