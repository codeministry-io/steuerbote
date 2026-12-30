"""The DocTypes of the Annual Filing Settings fit their rules, read from their files without a bench."""

import json
import re
from pathlib import Path
from unittest import TestCase

from steuerbote.steuerbote.doctype.annual_filing_settings.rules import (
	TEXT_LENGTHS,
	CarryForwardKind,
	SizeClass,
	Tax,
)

DOCTYPE_DIR = Path(__file__).resolve().parents[1]
SETTINGS = DOCTYPE_DIR / "annual_filing_settings"
ARCHITECTURE = Path(__file__).resolve().parents[4] / "docs" / "architektur.md"
LAYOUT = frozenset({"Section Break", "Column Break"})
# The child DocTypes of the prefix annual_filing_ that belong to the annual documents rather than to their settings:
# the table Befunde of steuerbote/steuerbote/annual_filing.py, whose files steuerbote/tests/test_annual_filing_files.py
# checks.
OF_THE_ANNUAL_DOCUMENTS = frozenset({"annual_filing_finding"})


def read(name: str) -> dict:
	return json.loads((DOCTYPE_DIR / name / f"{name}.json").read_text(encoding="utf-8"))


def fields(name: str) -> dict[str, dict]:
	return {field["fieldname"]: field for field in read(name)["fields"]}


def options(name: str, fieldname: str) -> list[str]:
	return fields(name)[fieldname]["options"].split("\n")


class SettingsFilesTest(TestCase):
	def setUp(self):
		self.settings = read("annual_filing_settings")
		self.fields = fields("annual_filing_settings")

	def test_one_document_per_company_of_the_module(self):
		self.assertEqual(
			{key: self.settings[key] for key in ("name", "module", "autoname", "naming_rule")},
			{
				"name": "Annual Filing Settings",
				"module": "Steuerbote",
				"autoname": "field:company",
				"naming_rule": "By fieldname",
			},
		)
		company = self.fields["company"]
		self.assertEqual((company["options"], company["reqd"], company["unique"]), ("Company", 1, 1))

	def test_accounts_managers_and_system_managers_change_the_settings_and_accounts_users_read_them(self):
		"""As the VAT Return Settings: what the settings say goes to the Finanzamt with every filing. No field has a
		permission level of its own: the private data of the company, its shareholders and tax registrations, are
		ERP-Germany's on permission level 1 of Company."""
		self.assertEqual(
			self.settings["permissions"],
			[
				{
					"create": 1,
					"delete": 1,
					"email": 1,
					"export": 1,
					"print": 1,
					"read": 1,
					"report": 1,
					"role": "System Manager",
					"share": 1,
					"write": 1,
				},
				{"create": 1, "read": 1, "role": "Accounts Manager", "write": 1},
				{"read": 1, "role": "Accounts User"},
			],
		)

	def test_no_field_has_a_permission_level_and_no_version_is_kept(self):
		raised = {
			(name, field["fieldname"])
			for name in [path.name for path in sorted(DOCTYPE_DIR.glob("annual_filing_*"))]
			for field in read(name)["fields"]
			if field.get("permlevel")
		}
		self.assertEqual(raised, set())
		self.assertEqual(self.settings["track_changes"], 0)

	def test_the_identity_of_the_company_is_not_a_field_of_the_settings(self):
		"""Legal form, seat, register, address, Steuernummer, shareholders, managing directors and Betriebsstätten are
		ERP-Germany's, on the company (steuerbote/steuerbote/company_identity.py)."""
		for fieldname in (
			"legal_form",
			"business_purpose",
			"management_seat",
			"registered_seat",
			"register_court",
			"register_type",
			"register_number",
			"income_tax_number",
			"elster_income_tax_number",
			"street",
			"house_number",
			"postal_code",
			"city",
			"country",
			"shareholders",
			"directors",
			"establishments",
		):
			with self.subTest(fieldname=fieldname):
				self.assertNotIn(fieldname, self.fields)
		self.assertNotIn("kleinunternehmer", fields("annual_filing_year"))
		for name in ("annual_filing_director", "annual_filing_shareholder", "annual_filing_establishment"):
			with self.subTest(doctype=name):
				self.assertFalse((DOCTYPE_DIR / name).exists())

	def test_the_options_are_those_of_the_rules(self):
		self.assertEqual(options("annual_filing_prepayment", "tax"), list(Tax))
		self.assertEqual(options("annual_filing_carry_forward", "kind"), list(CarryForwardKind))
		self.assertEqual(options("annual_filing_size_class", "size_class"), list(SizeClass))

	def test_the_fields_take_the_lengths_of_the_forms(self):
		self.assertEqual({name: self.fields[name]["length"] for name in TEXT_LENGTHS}, dict(TEXT_LENGTHS))

	def test_every_table_is_a_child_doctype_of_the_settings(self):
		tables = {field["options"] for field in self.fields.values() if field["fieldtype"] == "Table"}
		children = {
			read(path.name)["name"]
			for path in DOCTYPE_DIR.glob("annual_filing_*")
			if path.name not in OF_THE_ANNUAL_DOCUMENTS and read(path.name).get("istable")
		}
		self.assertEqual(tables, children)
		self.assertEqual(len(tables), 7)

	def test_the_field_order_names_every_field_once(self):
		for path in sorted(DOCTYPE_DIR.glob("annual_filing_*")):
			definition = read(path.name)
			with self.subTest(doctype=definition["name"]):
				self.assertEqual(
					definition["field_order"], [field["fieldname"] for field in definition["fields"]]
				)
				self.assertEqual(len(set(definition["field_order"])), len(definition["field_order"]))

	def test_only_the_jahresabschluss_writes_the_day_of_its_feststellung(self):
		self.assertEqual(fields("annual_filing_year")["adopted_on"].get("read_only"), 1)

	def test_the_form_calls_no_method(self):
		script = (SETTINGS / "annual_filing_settings.js").read_text(encoding="utf-8")
		self.assertEqual(re.findall(r'frm\.call\("(\w+)"', script), [])

	def test_the_architecture_describes_every_field_of_the_settings(self):
		text = ARCHITECTURE.read_text(encoding="utf-8")
		start = text.index("### Einstellungen Jahresmeldungen (`Annual Filing Settings`)")
		section = text[start : text.index("\n### ", start + 1)]
		described = {
			name
			for line in section.splitlines()
			if line.startswith("| `")
			for name in re.findall(r"`(\w+)`", line.split(" | ")[0])
		}
		data_fields = {name for name, field in self.fields.items() if field["fieldtype"] not in LAYOUT}
		self.assertEqual(described, data_fields)
