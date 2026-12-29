from decimal import Decimal
from unittest import TestCase

from steuerbote.setup.chart import SKR03, SKR04
from steuerbote.taxcases.catalogue import Direction, Rates, TaxCase, case_for
from steuerbote.taxcases.check import Row, Template, check
from steuerbote.taxcases.presets import PRESETS, Preset, proposals
from steuerbote.ustva import DEFAULTS

# The tax templates the setup of ERPNext 16 gives a company in Germany, by chart: title, kind and the account number,
# rate and Add or Deduct of each row, the rate as the account carries it where the row has none
# (erpnext/setup/setup_wizard/data/country_wise_tax.json, branch version-16, „SKR03 mit Kontonummern“ and „SKR04 mit
# Kontonummern“).
ERPNEXT = {
	SKR03: (
		("Lieferung oder sonstige Leistung im Inland", "Sales", (("1776", 19), ("1771", 7))),
		("Lieferung an Unternehmen in der EU", "Sales", ()),
		("Sonstige Leistung an Unternehmen in der EU", "Sales", ()),
		(
			"Lieferung oder sonstige Leistung an nicht-Unternehmen in der EU",
			"Sales",
			(("1776", 19), ("1771", 7)),
		),
		("Lieferung in Drittland", "Sales", ()),
		("Sonstige Leistung an Unternehmen in Drittland", "Sales", ()),
		("Sonstige Leistung an nicht-Unternehmen in Drittland", "Sales", (("1776", 19), ("1771", 7))),
		("Bauleistungen nach § 13b UStG", "Sales", ()),
		("Nullsteuersatz nach § 12 Abs. 3 UStG", "Sales", ()),
		("Lieferung aus dem Inland", "Purchase", (("1576", 19), ("1571", 7))),
		("Sonstige Leistung aus dem Inland", "Purchase", (("1576", 19), ("1571", 7))),
		("Lieferung aus der EU", "Purchase", (("1574", 19), ("1572", 7), ("1774", -19), ("1772", -7))),
		(
			"Sonstige Leistung aus der EU",
			"Purchase",
			(("1540", 19), ("1541", 7), ("1787", -19), ("1785", -7)),
		),
		(
			"Sonstige Leistung aus Drittland",
			"Purchase",
			(("1540", 19), ("1541", 7), ("1787", -19), ("1785", -7)),
		),
		("Lieferung aus Drittland", "Purchase", (("1576", 19), ("1571", 7), ("1588", 0))),
		(
			"Bauleistungen nach § 13b UStG",
			"Purchase",
			(("1540", 19), ("1541", 7), ("1787", -19), ("1785", -7)),
		),
	),
	SKR04: (
		("Lieferung oder sonstige Leistung im Inland", "Sales", (("3806", 19), ("3801", 7))),
		("Lieferung an Unternehmen in der EU", "Sales", ()),
		("Sonstige Leistung an Unternehmen in der EU", "Sales", ()),
		(
			"Lieferung oder sonstige Leistung an nicht-Unternehmen in der EU",
			"Sales",
			(("3806", 19), ("3801", 7)),
		),
		("Lieferung in Drittland", "Sales", ()),
		("Sonstige Leistung an Unternehmen in Drittland", "Sales", ()),
		("Sonstige Leistung an nicht-Unternehmen in Drittland", "Sales", (("3806", 19), ("3801", 7))),
		("Bauleistungen nach § 13b UStG", "Sales", ()),
		("Nullsteuersatz nach § 12 Abs. 3 UStG", "Sales", ()),
		("Lieferung aus dem Inland", "Purchase", (("1406", 19), ("1401", 7))),
		("Sonstige Leistung aus dem Inland", "Purchase", (("1406", 19), ("1401", 7))),
		("Lieferung aus der EU", "Purchase", (("1404", 19), ("1402", 7), ("3804", -19), ("3802", -7))),
		(
			"Sonstige Leistung aus der EU",
			"Purchase",
			(("1540", 19), ("1541", 7), ("3837", -19), ("3835", -7)),
		),
		(
			"Sonstige Leistung aus Drittland",
			"Purchase",
			(("1540", 19), ("1541", 7), ("3837", -19), ("3835", -7)),
		),
		("Lieferung aus Drittland", "Purchase", (("1406", 19), ("1401", 7), ("1433", 0))),
		(
			"Bauleistungen nach § 13b UStG",
			"Purchase",
			(("1540", 19), ("1541", 7), ("3837", -19), ("3835", -7)),
		),
	),
}
EXPECTED = {
	("Sales", "Lieferung oder sonstige Leistung im Inland"): TaxCase.TAXABLE,
	("Sales", "Lieferung an Unternehmen in der EU"): TaxCase.INTRA_COMMUNITY_SUPPLY,
	("Sales", "Sonstige Leistung an Unternehmen in der EU"): TaxCase.EU_SERVICE,
	("Sales", "Lieferung oder sonstige Leistung an nicht-Unternehmen in der EU"): TaxCase.TAXABLE,
	("Sales", "Lieferung in Drittland"): TaxCase.EXPORT,
	("Sales", "Sonstige Leistung an Unternehmen in Drittland"): TaxCase.NON_EU_SERVICE,
	("Sales", "Sonstige Leistung an nicht-Unternehmen in Drittland"): TaxCase.TAXABLE,
	("Sales", "Bauleistungen nach § 13b UStG"): TaxCase.REVERSE_CHARGE,
	("Sales", "Nullsteuersatz nach § 12 Abs. 3 UStG"): TaxCase.ZERO_RATE,
	("Purchase", "Lieferung aus dem Inland"): TaxCase.TAXABLE,
	("Purchase", "Sonstige Leistung aus dem Inland"): TaxCase.TAXABLE,
	("Purchase", "Lieferung aus der EU"): TaxCase.INTRA_COMMUNITY_ACQUISITION,
	("Purchase", "Sonstige Leistung aus der EU"): TaxCase.REVERSE_CHARGE_EU_SERVICE,
	("Purchase", "Sonstige Leistung aus Drittland"): TaxCase.REVERSE_CHARGE_ABROAD,
	("Purchase", "Lieferung aus Drittland"): TaxCase.IMPORT,
	("Purchase", "Bauleistungen nach § 13b UStG"): TaxCase.REVERSE_CHARGE,
	("Item", "19 %"): TaxCase.STANDARD_RATE,
	("Item", "7 %"): TaxCase.REDUCED_RATE,
	("Item", "0 %"): TaxCase.NO_TAX,
}


def erpnext_templates(chart: str, abbreviation: str = "MG") -> list[Template]:
	templates = [
		Template(
			f"{title} - {abbreviation}",
			title,
			Direction(kind),
			None,
			tuple(
				Row(f"{number} - {abbreviation}", number, Decimal(abs(rate)), rate < 0)
				for number, rate in rows
			),
		)
		for title, kind, rows in ERPNEXT[chart]
	]
	numbers = sorted({row.account_number for template in templates for row in template.rows})
	items = (("19 %", Decimal(19)), ("7 %", Decimal(7)), ("0 %", Decimal(0)))
	for title, rate in items:
		rows = tuple(
			Row(f"{number} - {abbreviation}", number, rate if _rated(chart, number, rate) else Decimal(0))
			for number in numbers
		)
		templates.append(Template(f"{title} - {abbreviation}", title, Direction.ITEM, None, rows))
	return templates


def _rated(chart: str, number: str, rate: Decimal) -> bool:
	for _title, _kind, rows in ERPNEXT[chart]:
		for each, given in rows:
			if each == number:
				return abs(given) == rate
	return False


class PresetTest(TestCase):
	def test_the_presets_classify_every_template_erpnext_sets_up(self):
		for chart in (SKR03, SKR04):
			with self.subTest(chart=chart):
				found = proposals(chart, erpnext_templates(chart))
				expected = {f"{title} - MG": case for (_kind, title), case in EXPECTED.items()}
				self.assertEqual(found, expected)

	def test_every_preset_names_a_case_of_its_kind_of_template(self):
		for chart, presets in PRESETS.items():
			for preset in presets:
				with self.subTest(chart=chart, title=preset.title):
					self.assertIsNotNone(case_for(preset.direction, preset.case))

	def test_the_erpnext_templates_with_their_presets_pass_the_check_but_two_findings(self):
		for chart in (SKR03, SKR04):
			with self.subTest(chart=chart):
				templates = erpnext_templates(chart)
				found = proposals(chart, templates)
				classified = [
					Template(t.name, t.title, t.direction, found.get(t.name), t.rows) for t in templates
				]
				findings = check(classified, DEFAULTS[chart])
				self.assertEqual(
					sorted((finding.template, finding.values[0]) for finding in findings),
					sorted(
						[
							("Lieferung aus Drittland - MG", DEFAULT_INPUT_TAX[chart][0]),
							("Lieferung aus Drittland - MG", DEFAULT_INPUT_TAX[chart][1]),
						]
					),
				)

	def test_a_template_that_has_a_case_keeps_it(self):
		templates = erpnext_templates(SKR03)
		first = templates[0]
		templates[0] = Template(first.name, first.title, first.direction, TaxCase.DISTANCE_SALE, first.rows)
		self.assertNotIn(first.name, proposals(SKR03, templates))

	def test_a_template_with_a_row_in_the_classification_of_the_mapping_gets_no_proposal(self):
		"""The row of the table „Einordnung nach § 13b UStG“ is a person's statement; the presets leave it alone."""
		templates = erpnext_templates(SKR03)
		found = proposals(SKR03, templates, stated={"Sonstige Leistung aus der EU - MG"})
		self.assertNotIn("Sonstige Leistung aus der EU - MG", found)
		self.assertIn("Lieferung aus der EU - MG", found)

	def test_a_template_with_other_accounts_than_its_preset_gets_no_proposal(self):
		templates = [
			Template(
				"Lieferung aus dem Inland - MG",
				"Lieferung aus dem Inland",
				Direction.PURCHASE,
				None,
				(Row("1406 - MG", "1406", Decimal(19)),),
			)
		]
		self.assertEqual(proposals(SKR03, templates), {})

	def test_a_template_of_another_kind_or_title_gets_no_proposal(self):
		templates = [
			Template("Export - MG", "Lieferung in Drittland", Direction.PURCHASE, None, ()),
			Template("Eigene - MG", "Eigene Vorlage", Direction.SALES, None, ()),
		]
		self.assertEqual(proposals(SKR04, templates), {})

	def test_a_chart_without_presets_proposes_nothing(self):
		self.assertEqual(proposals(None, erpnext_templates(SKR03)), {})
		self.assertEqual(proposals("Eigener Kontenrahmen", erpnext_templates(SKR03)), {})

	def test_an_item_preset_names_no_accounts(self):
		self.assertTrue(
			all(preset.accounts is None for preset in PRESETS[SKR03] if preset.direction is Direction.ITEM)
		)

	def test_a_preset_takes_its_values_as_given(self):
		preset = Preset("Purchase", "Import from Outside the EU", "Lieferung aus Drittland", ["1588"])
		self.assertEqual(
			(preset.direction, preset.case, preset.accounts),
			(Direction.PURCHASE, TaxCase.IMPORT, frozenset({"1588"})),
		)

	def test_no_preset_case_charges_tax_without_a_rate(self):
		for preset in PRESETS[SKR03]:
			case = case_for(preset.direction, preset.case)
			with self.subTest(title=preset.title):
				if case.rates is Rates.NONE and preset.accounts is not None:
					self.assertEqual(preset.accounts, frozenset())


# ERPNext's template of an import adds the Einfuhrumsatzsteuer as Vorsteuer on the accounts of Kz 66, which belongs in
# Kz 62 (§ 15 Absatz 1 Satz 1 Nummer 2 UStG, line 40 of form USt 1 A 2026): the check names both accounts.
DEFAULT_INPUT_TAX = {SKR03: ("1571", "1576"), SKR04: ("1401", "1406")}
