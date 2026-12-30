"""The tax cases on the templates without a site: the Custom Fields carry the cases of the catalogue, the hooks reach
the module, the step follows the Kontenzuordnung, the patch is registered and every text reads in German."""

import json
from pathlib import Path
from types import MappingProxyType
from unittest import TestCase

from steuerbote import hooks
from steuerbote.taxcases import check
from steuerbote.taxcases.catalogue import Direction, TaxCase, options
from steuerbote.tests.test_setup_files import messages, translations

APP = Path(__file__).resolve().parents[1]
MODULE = APP / "steuerbote" / "tax_cases.py"
FIXTURES = APP / "fixtures" / "custom_field.json"
DOCTYPES = {
	Direction.SALES: "Sales Taxes and Charges Template",
	Direction.PURCHASE: "Purchase Taxes and Charges Template",
	Direction.ITEM: "Item Tax Template",
}
DERIVED = ("steuerbote_vat_category", "steuerbote_vat_exemption_code", "steuerbote_tax_notice")


def custom_fields() -> dict[tuple[str, str], dict]:
	return {
		(field["dt"], field["fieldname"]): field for field in json.loads(FIXTURES.read_text(encoding="utf-8"))
	}


class CustomFieldFilesTest(TestCase):
	def setUp(self):
		self.fields = custom_fields()

	def test_each_kind_of_template_offers_the_cases_of_its_kind(self):
		for direction, doctype in DOCTYPES.items():
			with self.subTest(doctype=doctype):
				field = self.fields[(doctype, "steuerbote_tax_case")]
				self.assertEqual(field["fieldtype"], "Select")
				self.assertEqual(
					field["options"].split("\n"), ["", *(case.value for case in options(direction))]
				)
				self.assertEqual((field["read_only"], field["reqd"], field["module"]), (0, 0, "Steuerbote"))

	def test_the_fields_that_follow_from_the_case_are_read_only(self):
		for direction, doctype in DOCTYPES.items():
			names = DERIVED if direction is not Direction.ITEM else DERIVED[:1]
			for name in names:
				with self.subTest(doctype=doctype, field=name):
					field = self.fields[(doctype, name)]
					self.assertEqual((field["fieldtype"], field["read_only"]), ("Data", 1))
			if direction is Direction.ITEM:
				self.assertNotIn((doctype, "steuerbote_tax_notice"), self.fields)
				self.assertNotIn((doctype, "steuerbote_vat_exemption_code"), self.fields)

	def test_the_fields_stand_in_a_section_after_the_taxes(self):
		for doctype in DOCTYPES.values():
			with self.subTest(doctype=doctype):
				section = self.fields[(doctype, "steuerbote_tax_case_section")]
				self.assertEqual((section["fieldtype"], section["insert_after"]), ("Section Break", "taxes"))
				self.assertEqual(
					self.fields[(doctype, "steuerbote_tax_case")]["insert_after"],
					"steuerbote_tax_case_section",
				)


class InterfaceFieldsTest(TestCase):
	"""The fields other apps read by name (docs/architektur.md, „Steuerfälle der Steuervorlagen“, Schnittstelle):
	their names and types are an interface and change only together with the apps that read them."""

	INTERFACE = MappingProxyType(
		{
			("Sales Taxes and Charges Template", "steuerbote_tax_case"): "Select",
			("Sales Taxes and Charges Template", "steuerbote_vat_category"): "Data",
			("Sales Taxes and Charges Template", "steuerbote_vat_exemption_code"): "Data",
			("Sales Taxes and Charges Template", "steuerbote_tax_notice"): "Data",
			("Purchase Taxes and Charges Template", "steuerbote_tax_case"): "Select",
			("Purchase Taxes and Charges Template", "steuerbote_vat_category"): "Data",
			("Purchase Taxes and Charges Template", "steuerbote_vat_exemption_code"): "Data",
			("Purchase Taxes and Charges Template", "steuerbote_tax_notice"): "Data",
			("Purchase Taxes and Charges Template", "steuerbote_tax_exemption_reason"): "Small Text",
			("Item Tax Template", "steuerbote_tax_case"): "Select",
			("Item Tax Template", "steuerbote_vat_category"): "Data",
		}
	)

	def test_the_fields_other_apps_read_keep_their_names_and_types(self):
		fields = custom_fields()
		self.assertEqual({key: fields[key]["fieldtype"] for key in self.INTERFACE}, dict(self.INTERFACE))

	def test_the_interface_is_named_in_the_docs(self):
		docs = (APP.parent / "docs" / "architektur.md").read_text(encoding="utf-8")
		for _doctype, fieldname in self.INTERFACE:
			with self.subTest(field=fieldname):
				self.assertIn(f"`{fieldname}`", docs)

	def test_the_small_business_status_is_left_to_erp_germany(self):
		"""The tax regime of the company in ERP-Germany holds it; Steuerbote offers no function of its own for it."""
		source = (APP / "steuerbote" / "tax_cases.py").read_text(encoding="utf-8")
		self.assertNotIn("def is_small_business", source)
		self.assertNotIn("Annual Filing Year", source)

	def test_the_reason_of_an_exempt_purchase_is_a_field_the_user_writes(self):
		field = custom_fields()[("Purchase Taxes and Charges Template", "steuerbote_tax_exemption_reason")]
		self.assertEqual((field["read_only"], field["module"]), (0, "Steuerbote"))
		self.assertEqual(field["depends_on"], 'eval:doc.steuerbote_tax_notice=="exempt"')


class HookFilesTest(TestCase):
	def test_the_take_over_of_briefbote_runs_after_the_install(self):
		self.assertIn("steuerbote.steuerbote.tax_cases.take_over_after_install", hooks.after_install)

	def test_saving_a_template_sets_the_fields_that_follow_from_its_case(self):
		for doctype in DOCTYPES.values():
			with self.subTest(doctype=doctype):
				self.assertEqual(
					hooks.doc_events[doctype],
					{"validate": "steuerbote.steuerbote.tax_cases.set_derived_fields"},
				)

	def test_every_migrate_sets_them_again(self):
		self.assertIn("steuerbote.steuerbote.tax_cases.refresh_derived_fields", hooks.after_migrate)

	def test_the_step_follows_the_mapping_and_the_default_accounts(self):
		steps = {step["key"]: step for step in hooks.steuerbote_setup_steps}
		step = steps["tax_cases"]
		self.assertEqual(step["run"], "steuerbote.steuerbote.tax_cases.check_setup")
		self.assertEqual(step["needs"], ["vat_return_mapping"])
		self.assertLess(steps["company_default_accounts"]["order"], step["order"])
		self.assertLess(step["order"], steps["vat_id_label"]["order"])

	def test_the_patch_takes_over_the_cases_of_briefbote(self):
		patches = (APP / "patches.txt").read_text(encoding="utf-8").split("[post_model_sync]", 1)[1]
		self.assertIn("steuerbote.patches.take_over_the_tax_cases_of_briefbote", patches.split())


class TranslationFilesTest(TestCase):
	def test_every_case_reads_in_german(self):
		self.assertEqual(sorted({case.value for case in TaxCase} - translations().keys()), [])

	def test_every_text_of_the_check_and_the_step_reads_in_german(self):
		texts = {*check.MESSAGES, *messages(MODULE), "Tax Cases of the Tax Templates"}
		self.assertEqual(sorted(texts - translations().keys()), [])

	def test_every_label_and_description_of_the_fields_reads_in_german(self):
		texts = {
			text
			for (doctype, _name), field in custom_fields().items()
			if doctype in DOCTYPES.values()
			for text in (field.get("label"), field.get("description"))
			if text
		}
		self.assertEqual(sorted(texts - translations().keys()), [])
