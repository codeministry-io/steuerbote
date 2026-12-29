"""The cases of the tax templates ERPNext 16 sets up for a company in Germany, for SKR03 and SKR04.

The setup of ERPNext gives a company a set of sales, purchase and item tax templates by the country and the chart of
accounts (erpnext/setup/setup_wizard/data/country_wise_tax.json, „SKR03 mit Kontonummern“ and „SKR04 mit
Kontonummern“). Both sets carry the same titles; their rows name the accounts of their chart. A preset proposes its case
for a template without case of its kind whose title it knows and whose rows name exactly its accounts, so a template a
company renamed into a title of ERPNext or pointed at other accounts is left for a person to classify. An Item Tax
Template names every tax account of the chart, so its preset knows the title only.

Three titles of ERPNext name a turnover to a consumer: within the threshold of § 3c Absatz 4 UStG a supply to a consumer
in another member state is taxable in Germany, and so is a service to a consumer outside the EU where § 3a Absatz 1
UStG places it at the seat of the supplier; their presets propose TAXABLE. A company that declares such turnover in the
One-Stop-Shop classifies its own template as DISTANCE_SALE. „Sonstige Leistung aus der EU“ proposes the service of
§ 13b Absatz 1 UStG and „Sonstige Leistung aus Drittland“ every other reverse charge from abroad (§ 13b Absatz 2
Nummer 1 UStG).

This module is pure Python and never imports Frappe.
"""

from collections.abc import Collection, Iterable
from dataclasses import dataclass
from types import MappingProxyType

from steuerbote.taxcases.catalogue import Direction, TaxCase
from steuerbote.taxcases.check import Template


@dataclass(frozen=True, slots=True)
class Preset:
	"""The case of a template ERPNext sets up: its kind, its case, its title and the numbers of the accounts its rows
	name, None for an Item Tax Template."""

	direction: Direction
	case: TaxCase
	title: str
	accounts: frozenset[str] | None

	def __post_init__(self) -> None:
		object.__setattr__(self, "direction", Direction(self.direction))
		object.__setattr__(self, "case", TaxCase(self.case))
		if self.accounts is not None:
			object.__setattr__(self, "accounts", frozenset(self.accounts))


_S, _P, _I = Direction.SALES, Direction.PURCHASE, Direction.ITEM


def _chart(
	output_19: str,
	output_7: str,
	input_19: str,
	input_7: str,
	acquisition_input: tuple[str, str],
	acquisition_tax: tuple[str, str],
	reverse_charge_tax: tuple[str, str],
	import_tax: str,
) -> tuple[Preset, ...]:
	"""The presets of a chart from the accounts its templates name; § 13b input tax is 1540 and 1541 in both sets."""
	output = {output_19, output_7}
	domestic_input = {input_19, input_7}
	reverse_charge = {"1540", "1541", *reverse_charge_tax}
	return (
		Preset(_S, TaxCase.TAXABLE, "Lieferung oder sonstige Leistung im Inland", output),
		Preset(_S, TaxCase.INTRA_COMMUNITY_SUPPLY, "Lieferung an Unternehmen in der EU", ()),
		Preset(_S, TaxCase.EU_SERVICE, "Sonstige Leistung an Unternehmen in der EU", ()),
		Preset(
			_S, TaxCase.TAXABLE, "Lieferung oder sonstige Leistung an nicht-Unternehmen in der EU", output
		),
		Preset(_S, TaxCase.EXPORT, "Lieferung in Drittland", ()),
		Preset(_S, TaxCase.NON_EU_SERVICE, "Sonstige Leistung an Unternehmen in Drittland", ()),
		Preset(_S, TaxCase.TAXABLE, "Sonstige Leistung an nicht-Unternehmen in Drittland", output),
		Preset(_S, TaxCase.REVERSE_CHARGE, "Bauleistungen nach § 13b UStG", ()),
		Preset(_S, TaxCase.ZERO_RATE, "Nullsteuersatz nach § 12 Abs. 3 UStG", ()),
		Preset(_P, TaxCase.TAXABLE, "Lieferung aus dem Inland", domestic_input),
		Preset(_P, TaxCase.TAXABLE, "Sonstige Leistung aus dem Inland", domestic_input),
		Preset(
			_P,
			TaxCase.INTRA_COMMUNITY_ACQUISITION,
			"Lieferung aus der EU",
			{*acquisition_input, *acquisition_tax},
		),
		Preset(_P, TaxCase.REVERSE_CHARGE_EU_SERVICE, "Sonstige Leistung aus der EU", reverse_charge),
		Preset(_P, TaxCase.REVERSE_CHARGE_ABROAD, "Sonstige Leistung aus Drittland", reverse_charge),
		Preset(_P, TaxCase.IMPORT, "Lieferung aus Drittland", {*domestic_input, import_tax}),
		Preset(_P, TaxCase.REVERSE_CHARGE, "Bauleistungen nach § 13b UStG", reverse_charge),
		Preset(_I, TaxCase.STANDARD_RATE, "19 %", None),
		Preset(_I, TaxCase.REDUCED_RATE, "7 %", None),
		Preset(_I, TaxCase.NO_TAX, "0 %", None),
	)


PRESETS = MappingProxyType(
	{
		"SKR03": _chart(
			"1776", "1771", "1576", "1571", ("1574", "1572"), ("1774", "1772"), ("1787", "1785"), "1588"
		),
		"SKR04": _chart(
			"3806", "3801", "1406", "1401", ("1404", "1402"), ("3804", "3802"), ("3837", "3835"), "1433"
		),
	}
)


def proposals(
	chart: str | None, templates: Iterable[Template], stated: Collection[str] = ()
) -> dict[str, TaxCase]:
	"""The case the presets of the chart propose for each template without case, by the name of the template; nothing
	for a chart without presets. A template of ``stated``, which a row of the table „Einordnung nach § 13b UStG“ of the
	Kontenzuordnung classifies, is a person's statement the presets leave alone."""
	presets = {(preset.direction, preset.title): preset for preset in PRESETS.get(chart or "", ())}
	found: dict[str, TaxCase] = {}
	for template in templates:
		if template.case or template.name in stated:
			continue
		preset = presets.get((template.direction, template.title))
		if preset is None:
			continue
		numbers = {row.account_number for row in template.rows if row.account_number}
		if preset.accounts is None or numbers == preset.accounts:
			found[template.name] = preset.case
	return found
