from decimal import Decimal
from unittest import TestCase

from steuerbote.taxcases.catalogue import Direction, TaxCase
from steuerbote.taxcases.check import (
	ACCOUNT_OUTSIDE_CASE,
	ADDS_AND_DEDUCTS_DIFFER,
	CHARGES_TAX,
	DEDUCTS,
	EXEMPT_WITHOUT_REASON,
	MESSAGES,
	NO_CASE,
	NO_RATE,
	UNKNOWN_CASE,
	WRONG_RATE,
	Finding,
	Problem,
	Row,
	Template,
	check,
	reached,
	without_kennzahl,
)
from steuerbote.ustva import DEFAULTS

SKR03 = DEFAULTS["SKR03"]
NINETEEN, SEVEN, ZERO = Decimal(19), Decimal(7), Decimal(0)


def row(number: str | None, rate: Decimal, deducted: bool = False) -> Row:
	return Row(f"{number or 'Konto'} - MG", number, rate, deducted)


def sales(case: str | None, *rows: Row, name: str = "Vorlage - MG") -> Template:
	return Template(name, name.removesuffix(" - MG"), Direction.SALES, case, rows)


def purchase(case: str | None, *rows: Row, name: str = "Einkauf - MG") -> Template:
	return Template(name, name.removesuffix(" - MG"), Direction.PURCHASE, case, rows)


def item(case: str | None, *rows: Row, name: str = "19 % - MG") -> Template:
	return Template(name, name.removesuffix(" - MG"), Direction.ITEM, case, rows)


DOMESTIC_SALES = (row("1776", NINETEEN), row("1771", SEVEN))
IMPORT_ROWS = (row("1588", NINETEEN), row("1588", ZERO, deducted=True))
SELF_ASSESSED_13B = (
	row("1577", NINETEEN),
	row("1577", SEVEN),
	row("1787", NINETEEN, deducted=True),
	row("1785", SEVEN, deducted=True),
)


class CaseTest(TestCase):
	def test_a_template_with_its_case_and_fitting_rows_passes(self):
		templates = (
			sales(TaxCase.TAXABLE, *DOMESTIC_SALES),
			sales(TaxCase.INTRA_COMMUNITY_SUPPLY, name="EU - MG"),
			purchase(TaxCase.TAXABLE, row("1576", NINETEEN), row("1571", SEVEN)),
			purchase(TaxCase.REVERSE_CHARGE, *SELF_ASSESSED_13B, name="13b - MG"),
			purchase(TaxCase.IMPORT, *IMPORT_ROWS, name="Einfuhr - MG"),
			purchase(TaxCase.FROM_SMALL_BUSINESS, row("1576", ZERO), name="Klein - MG"),
			item(TaxCase.STANDARD_RATE, row("1776", NINETEEN), row("1771", ZERO)),
			item(TaxCase.REDUCED_RATE, row("1776", ZERO), row("1771", SEVEN), name="7 % - MG"),
			item(TaxCase.NO_TAX, row("1776", ZERO), name="0 % - MG"),
			sales(TaxCase.DISTANCE_SALE, row(None, Decimal(20)), name="OSS - MG"),
		)
		self.assertEqual(check(templates, SKR03), [])

	def test_a_template_without_a_case(self):
		self.assertEqual(
			check([sales(None, *DOMESTIC_SALES)]),
			[Finding("Vorlage - MG", Problem.NO_CASE, NO_CASE, ("Vorlage - MG",))],
		)

	def test_a_case_of_another_kind_of_template_is_unknown(self):
		self.assertEqual(
			check([purchase(TaxCase.EXPORT)]),
			[Finding("Einkauf - MG", Problem.UNKNOWN_CASE, UNKNOWN_CASE, ("Einkauf - MG", "Export"))],
		)

	def test_the_findings_follow_the_order_of_the_templates(self):
		found = check([sales(None, name="B - MG"), sales(None, name="A - MG")])
		self.assertEqual([finding.template for finding in found], ["B - MG", "A - MG"])


class RateTest(TestCase):
	def test_a_case_without_tax_carries_no_rate(self):
		self.assertEqual(
			check([sales(TaxCase.EXPORT, row("1776", NINETEEN))]),
			[
				Finding(
					"Vorlage - MG",
					Problem.RATE,
					CHARGES_TAX,
					("Vorlage - MG", "Export", "19 %", "1776 - MG"),
				)
			],
		)

	def test_a_taxable_case_needs_a_rate(self):
		self.assertEqual(
			check([sales(TaxCase.TAXABLE)]),
			[Finding("Vorlage - MG", Problem.RATE, NO_RATE, ("Vorlage - MG", "Taxable in Germany"))],
		)

	def test_a_domestic_case_takes_the_statutory_rates_only(self):
		self.assertEqual(
			check([sales(TaxCase.TAXABLE, row("1776", Decimal(16)))]),
			[
				Finding(
					"Vorlage - MG",
					Problem.RATE,
					WRONG_RATE,
					("Vorlage - MG", "Taxable in Germany", "19 %, 7 %", "16 %", "1776 - MG"),
				)
			],
		)

	def test_a_rate_is_written_without_trailing_zeros(self):
		(finding,) = check([sales(TaxCase.TAXABLE, row("1776", Decimal("5.50")))])
		self.assertEqual(finding.values[3], "5.5 %")

	def test_a_domestic_purchase_deducts_nothing(self):
		self.assertEqual(
			check([purchase(TaxCase.TAXABLE, row("1576", NINETEEN), row("1776", NINETEEN, deducted=True))]),
			[
				Finding(
					"Einkauf - MG",
					Problem.RATE,
					DEDUCTS,
					("Einkauf - MG", "Taxable in Germany", "19 %", "1776 - MG"),
				)
			],
		)

	def test_a_self_assessed_case_adds_and_deducts_the_same_rates(self):
		self.assertEqual(
			check([purchase(TaxCase.REVERSE_CHARGE_ABROAD, row("1577", NINETEEN), row("1787", SEVEN, True))]),
			[
				Finding(
					"Einkauf - MG",
					Problem.RATE,
					ADDS_AND_DEDUCTS_DIFFER,
					("Einkauf - MG", "Reverse Charge, Other Supply from Abroad", "19 %", "7 %"),
				)
			],
		)

	def test_a_self_assessed_case_takes_the_statutory_rates_only(self):
		found = check(
			[
				purchase(
					TaxCase.INTRA_COMMUNITY_ACQUISITION,
					row("1574", Decimal(20)),
					row("1774", Decimal(20), True),
				)
			]
		)
		self.assertEqual([finding.text for finding in found], [WRONG_RATE, WRONG_RATE])

	def test_a_self_assessed_case_needs_a_rate(self):
		self.assertEqual([finding.text for finding in check([purchase(TaxCase.REVERSE_CHARGE)])], [NO_RATE])

	def test_an_import_adds_a_statutory_rate(self):
		self.assertEqual([finding.text for finding in check([purchase(TaxCase.IMPORT)])], [NO_RATE])
		found = check([purchase(TaxCase.IMPORT, row("1588", Decimal(20)))])
		self.assertEqual([finding.text for finding in found], [WRONG_RATE])

	def test_an_item_case_gives_its_one_rate(self):
		self.assertEqual(
			check([item(TaxCase.STANDARD_RATE, row("1771", SEVEN))]),
			[
				Finding(
					"19 % - MG",
					Problem.RATE,
					WRONG_RATE,
					("19 % - MG", "Standard Rate", "19 %", "7 %", "1771 - MG"),
				)
			],
		)
		self.assertEqual([finding.text for finding in check([item(TaxCase.REDUCED_RATE)])], [NO_RATE])
		found = check([item(TaxCase.ZERO_RATE, row("1771", SEVEN))])
		self.assertEqual([finding.text for finding in found], [CHARGES_TAX])


class AccountTest(TestCase):
	def test_an_account_whose_kennzahlen_belong_to_another_case(self):
		self.assertEqual(
			check([purchase(TaxCase.IMPORT, row("1576", NINETEEN), row("1588", ZERO, True))], SKR03),
			[
				Finding(
					"Einkauf - MG",
					Problem.ACCOUNT,
					ACCOUNT_OUTSIDE_CASE,
					("1576", "Einkauf - MG", "66", "Import from Outside the EU", "62"),
				)
			],
		)

	def test_a_tax_account_of_a_verprobung_feeds_the_kennzahlen_of_its_bases(self):
		self.assertEqual(reached(SKR03, "1776"), frozenset({"81"}))
		self.assertEqual(reached(SKR03, "1787"), frozenset({"46", "47", "84", "85"}))
		self.assertEqual(reached(SKR03, "1576"), frozenset({"66"}))

	def test_an_account_without_place_is_left_to_the_check_of_the_mapping(self):
		self.assertEqual(reached(SKR03, "1540"), frozenset())
		templates = [
			purchase(TaxCase.REVERSE_CHARGE_EU_SERVICE, row("1540", NINETEEN), row("1787", NINETEEN, True))
		]
		self.assertEqual(check(templates, SKR03), [])

	def test_an_account_without_number_or_rate_is_not_checked(self):
		templates = [sales(TaxCase.TAXABLE, row(None, NINETEEN), row("1576", ZERO), row("1776", NINETEEN))]
		self.assertEqual(check(templates, SKR03), [])

	def test_the_kennzahlen_of_a_rule_include_its_informational_kennzahl(self):
		bad_debt = next(rule for rule in SKR03.rules if rule.also_kennzahl)
		self.assertIn(bad_debt.also_kennzahl, reached(SKR03, bad_debt.account_number))

	def test_an_account_of_a_case_without_kennzahl_is_not_checked(self):
		self.assertEqual(check([sales(TaxCase.DISTANCE_SALE, row("1576", NINETEEN))], SKR03), [])

	def test_item_templates_name_the_accounts_of_every_case_and_are_not_checked_against_one(self):
		self.assertEqual(check([item(TaxCase.STANDARD_RATE, row("1576", NINETEEN))], SKR03), [])

	def test_a_template_with_a_wrong_rate_is_not_checked_for_its_accounts(self):
		found = check([sales(TaxCase.TAXABLE, row("1576", Decimal(16)))], SKR03)
		self.assertEqual([finding.problem for finding in found], [Problem.RATE])


class WithoutKennzahlTest(TestCase):
	"""Only a template that carries the rates of another member state leaves its accounts without place in the
	Kontenzuordnung: every other case without Kennzahl charges no tax, so a rate on it is tax the return must see."""

	def test_only_a_supply_declared_in_the_one_stop_shop_leaves_its_accounts_out(self):
		templates = (
			sales(TaxCase.DISTANCE_SALE, row(None, Decimal(20)), name="OSS - MG"),
			sales(TaxCase.NOT_TAXABLE, name="Nicht steuerbar - MG"),
			purchase(TaxCase.EXEMPT, name="Steuerfrei - MG"),
			sales(TaxCase.TAXABLE, name="Inland - MG"),
			sales(None, name="Ohne - MG"),
			purchase(TaxCase.EXPORT, name="Falsch - MG"),
		)
		self.assertEqual(without_kennzahl(templates), frozenset({"OSS - MG"}))

	def test_a_case_without_tax_that_carries_a_rate_keeps_its_accounts_in_the_check(self):
		"""A template classified as not taxable that books 19 % on a new account: the balance must hold the return."""
		template = sales(TaxCase.NOT_TAXABLE, row("1779", NINETEEN), name="Nicht steuerbar - MG")
		self.assertEqual(without_kennzahl([template]), frozenset())

	def test_an_item_template_never_leaves_its_accounts_out(self):
		self.assertEqual(without_kennzahl([item(TaxCase.NO_TAX, name="0 % - MG")]), frozenset())


class ExemptionReasonTest(TestCase):
	def test_an_exempt_template_without_reason_is_a_finding(self):
		template = Template("Frei - MG", "Frei", Direction.PURCHASE, TaxCase.EXEMPT, (), "")
		self.assertEqual(
			check([template]),
			[Finding("Frei - MG", Problem.REASON, EXEMPT_WITHOUT_REASON, ("Frei - MG", "Tax Exempt"))],
		)

	def test_a_reason_or_a_site_without_the_field_is_no_finding(self):
		with_reason = Template("Frei - MG", "Frei", Direction.PURCHASE, TaxCase.EXEMPT, (), "§ 4 Nr. 11 UStG")
		without_field = Template(
			"Unterricht - MG", "Unterricht", Direction.SALES, TaxCase.EXEMPT_WITH_DEDUCTION
		)
		self.assertEqual(check([with_reason, without_field]), [])

	def test_only_the_cases_with_the_notice_of_an_exemption_need_a_reason(self):
		template = Template("Export - MG", "Export", Direction.SALES, TaxCase.EXPORT, (), "")
		self.assertEqual(check([template]), [])


class MessagesTest(TestCase):
	def test_every_message_is_listed(self):
		self.assertEqual(
			MESSAGES,
			(
				NO_CASE,
				UNKNOWN_CASE,
				CHARGES_TAX,
				NO_RATE,
				WRONG_RATE,
				DEDUCTS,
				ADDS_AND_DEDUCTS_DIFFER,
				ACCOUNT_OUTSIDE_CASE,
				EXEMPT_WITHOUT_REASON,
			),
		)

	def test_a_template_refuses_an_unknown_direction(self):
		with self.assertRaises(ValueError):
			Template("A", "A", "Elsewhere", None, ())

	def test_a_row_needs_an_account(self):
		with self.assertRaises(ValueError):
			Row("", "1776", NINETEEN)
