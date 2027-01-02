"""The fields of the Umsatzsteuererklärung from the ledger of the year, and the amounts as the return files them."""

from dataclasses import replace
from datetime import date
from decimal import Decimal
from types import MappingProxyType
from unittest import TestCase

from steuerbote.ustjahr.calculation import (
	BOOKED_TAX_CODE,
	BOOKED_TAX_OUTSIDE_TOLERANCE,
	MANUAL_NO_PARAGRAPH,
	MANUAL_NOT_FED,
	MANUAL_WITHOUT_REASON,
	MESSAGES,
	NACHSTEUER,
	NOT_AN_INPUT,
	NOT_CENTS,
	NOT_WHOLE_EUROS,
	CalculationError,
	FieldValue,
	ManualLine,
	business_period,
	calculate,
	entries,
)
from steuerbote.ustjahr.form import CATALOGUES, SOLL, Finding, Severity
from steuerbote.ustjahr.split import AnnualRule, Choice, split
from steuerbote.ustva import Taxation
from steuerbote.ustva import calculate as calculate_ustva
from steuerbote.ustva.calculation import AccountBalance, LedgerLine, StatutoryTax
from steuerbote.ustva.mapping import (
	DERIVED_BASE_KENNZAHLEN,
	DERIVED_TURNOVER_KENNZAHLEN,
	AccountRule,
	Mapping,
	Side,
	TaxCheck,
	WatchedAccount,
	WatchLevel,
)
from steuerbote.ustva.receipts import OpenInvoice, Receipt, Receipts, TransferLine
from steuerbote.ustva.residence import Supplier, Voucher
from steuerbote.ustva.rounding import ZERO, tax_from_base, to_full_euros
from steuerbote.ustva.tests.vat_share import tax_of_payment

CATALOGUE = CATALOGUES[2026]
RATE_19 = Decimal("19")
MAPPING = Mapping(
	"test",
	(
		AccountRule("8400", "81", Side.CREDIT),
		AccountRule("8910", "81", Side.CREDIT),
		AccountRule("2406", "81", Side.CREDIT, also_kennzahl="50", also_side=Side.DEBIT),
		AccountRule("8300", "86", Side.CREDIT),
		AccountRule("8125", "41", Side.CREDIT),
		AccountRule("8100", "48", Side.CREDIT),
		AccountRule("8105", "48", Side.CREDIT),
		AccountRule("3425", "89", Side.DEBIT),
		AccountRule("3123", "46", Side.DEBIT, RATE_19),
		AccountRule("1576", "66", Side.DEBIT),
		AccountRule("1574", "61", Side.DEBIT),
		AccountRule("1577", "67", Side.DEBIT),
		AccountRule("1558", "64", Side.DEBIT),
		AccountRule("1559", "64", Side.DEBIT),
		AccountRule("1782", "65", Side.CREDIT),
		AccountRule("1794", "69", Side.CREDIT),
	),
	checks=(
		TaxCheck("Umsatzsteuer 19 %", ("8400", "8910", "2406"), ("1776",)),
		TaxCheck("Umsatzsteuer 7 %", ("8300",), ("1771",)),
		TaxCheck("Umsatzsteuer aus innergemeinschaftlichem Erwerb 19 %", ("3425",), ("1774",)),
		TaxCheck("Umsatzsteuer nach § 13b UStG 19 %", ("3123",), ("1787",)),
	),
	watched=("1769", "3075", "3151"),
	year=2026,
)
ROLES = {"1558": "E3008701", "1559": "E3008702", "8910": "E3003405", "1794": "E3101702", "8105": "E3104401"}
ANNUAL_RULES = (
	AnnualRule("3552", "E3100801", Side.DEBIT),
	AnnualRule("3075", "E3102804", Side.DEBIT),
	AnnualRule("1769", "E3102805", Side.CREDIT),
	AnnualRule("3553", "E3101701", Side.DEBIT),
)
SPLIT = split(MAPPING, (Choice("8100", "E3104502", "4 Nummer 14"),), ROLES, ANNUAL_RULES)


def line(account: str, debit: str = "0", credit: str = "0", voucher: str | None = None) -> LedgerLine:
	return LedgerLine(account, Decimal(debit), Decimal(credit), voucher)


def sale(
	voucher: str, base: str, account: str = "8400", tax_account: str = "1776", rate: str = "19"
) -> list[LedgerLine]:
	net = Decimal(base)
	tax = tax_from_base(net, Decimal(rate))
	return [
		line("1400", debit=str(net + tax), voucher=voucher),
		line(account, credit=base, voucher=voucher),
		line(tax_account, credit=str(tax), voucher=voucher),
	]


def amounts(result, *elements: str) -> tuple[Decimal, ...]:
	return tuple(result.values[element].amount for element in elements)


class LinesTest(TestCase):
	def test_a_line_holds_the_exact_amount_of_its_accounts_over_the_year(self):
		result = calculate([*sale("R1", "1000.50"), *sale("R2", "234.49")], SPLIT)
		value = result.values["E3003303"]
		self.assertEqual(value, FieldValue("E3003303", Decimal("1234.99"), ZERO, ZERO, Decimal("1234")))
		self.assertEqual(value.amount, Decimal("1234.99"))

	def test_the_lines_of_a_kennzahl_that_splits_add_up_to_it(self):
		lines = [*sale("R1", "1000.00"), *sale("R2", "80.00", account="8910")]
		result = calculate(lines, SPLIT)
		self.assertEqual(amounts(result, "E3003303", "E3003405"), (Decimal("1000.00"), Decimal("80.00")))
		self.assertEqual(result.ustva.values["81"].amount, Decimal("1080.00"))

	def test_bases_are_the_whole_euros_of_the_exact_annual_amount(self):
		result = calculate([line("8400", credit="1234.99"), line("8125", debit="10.50")], SPLIT)
		self.assertEqual(result.values["E3003303"].form, Decimal("1234"))
		self.assertEqual(result.values["E3103301"].form, Decimal("-10"))

	def test_taxes_of_their_own_are_cents(self):
		result = calculate([line("1576", debit="100.01"), line("1576", credit="0.02")], SPLIT)
		self.assertEqual(result.values["E3006201"].form, Decimal("99.99"))

	def test_a_rate_line_takes_its_rate_of_the_exact_annual_base_half_up(self):
		"""Option B of the research: the tax of the exact annual base, unverified as the practice of ERiC."""
		result = calculate(sale("R1", "1000.50"), SPLIT)
		value = result.values["E3003304"]
		self.assertEqual(value.ledger, Decimal("190.0950"))
		self.assertEqual(value.form, Decimal("190.10"))
		self.assertEqual(result.values["E3003303"].form, Decimal("1000"))

	def test_twelve_months_ending_in_99_cents_stay_within_the_euro_of_erics_rate_rule(self):
		"""Rule 30639 allows 1 euro between the tax and 19 % of the base filed in whole euros. Twelve Voranmeldungen
		of 100.99 each filed 100 euros and 19.00 euros, 228.00 together, 2.09 euros off 19 % of the 1211 euros of the
		year; the tax of the exact annual base is 0.17 euros off."""
		months = [line("8400", credit="100.99", voucher=f"R{month}") for month in range(1, 13)]
		monthly = sum((tax_from_base(to_full_euros(Decimal("100.99")), RATE_19) for _ in range(12)), ZERO)
		result = calculate(months, SPLIT)
		base, tax = result.values["E3003303"].form, result.values["E3003304"].form
		self.assertEqual((base, tax, monthly), (Decimal("1211"), Decimal("230.26"), Decimal("228.00")))
		self.assertGreater(abs(monthly - base * RATE_19 / 100), Decimal("1"))
		self.assertLessEqual(abs(tax - base * RATE_19 / 100), Decimal("0.19"))

	def test_a_tax_of_its_own_is_derived_per_voucher_as_in_the_voranmeldung(self):
		lines = [line("3123", debit="33.33", voucher=f"E{number}") for number in range(3)]
		lines += [line("1577", debit="6.33", voucher=f"E{number}") for number in range(3)]
		result = calculate(lines, SPLIT)
		self.assertEqual(amounts(result, "E3102205", "E3102206"), (Decimal("99.99"), Decimal("18.99")))
		self.assertEqual(result.values["E3102206"].amount, result.ustva.values["47"].amount)
		self.assertEqual(result.values["E3006502"].amount, Decimal("18.99"))

	def test_a_mapped_tax_account_feeds_the_tax_of_its_line(self):
		mapping = Mapping(
			"test",
			(AccountRule("3123", "46", Side.DEBIT), AccountRule("1787", "47", Side.CREDIT)),
			year=2026,
		)
		result = calculate([line("3123", debit="100.00"), line("1787", credit="19.00")], split(mapping))
		self.assertEqual(amounts(result, "E3102205", "E3102206"), (Decimal("100.00"), Decimal("19.00")))

	def test_the_informational_kennzahl_of_a_rule_goes_to_its_line(self):
		"""A bad debt reduces Kz 81 and reports the reduction in Kz 50, which is Kz 650 in line 84."""
		result = calculate([line("2406", debit="500.00")], SPLIT)
		self.assertEqual(amounts(result, "E3003303", "E3106101"), (Decimal("-500.00"), Decimal("500.00")))

	def test_a_repayment_under_section_15a_goes_into_its_column_without_sign(self):
		result = calculate([line("1559", credit="500.00"), line("1558", debit="1500.00")], SPLIT)
		self.assertEqual(amounts(result, "E3008701", "E3008702"), (Decimal("1500.00"), Decimal("500.00")))
		self.assertEqual(result.ustva.values["64"].amount, Decimal("1000.00"))

	def test_accounts_only_the_annual_return_reads_add_their_balance(self):
		lines = [line("3552", debit="2000.00"), line("3075", debit="400.00"), line("1769", credit="76.00")]
		result = calculate(lines, SPLIT)
		self.assertEqual(
			result.values["E3100801"], FieldValue("E3100801", ZERO, Decimal("2000.00"), ZERO, Decimal("2000"))
		)
		self.assertEqual(amounts(result, "E3102804", "E3102805"), (Decimal("400.00"), Decimal("76.00")))

	def test_lines_by_hand_add_their_amount(self):
		manual = (ManualLine("E3008701", Decimal("300.00"), "§ 44 Absatz 3 UStDV, not booked"),)
		result = calculate([line("1558", debit="1500.00")], SPLIT, manual)
		value = result.values["E3008701"]
		self.assertEqual(
			(value.ledger, value.manual, value.amount),
			(Decimal("1500.00"), Decimal("300.00"), Decimal("1800.00")),
		)
		self.assertEqual(result.manual, manual)

	def test_a_line_by_hand_on_a_base_moves_its_rate_line(self):
		result = calculate([], SPLIT, (ManualLine("E3003303", Decimal("100.00"), "a sale the books lack"),))
		self.assertEqual(
			result.values["E3003304"],
			FieldValue("E3003304", ZERO, ZERO, Decimal("19.0000"), Decimal("19.00")),
		)

	def test_only_the_fields_with_an_amount_are_listed_in_the_order_of_the_form(self):
		result = calculate([line("1576", debit="10.00"), *sale("R1", "100.00")], SPLIT)
		self.assertEqual(list(result.values), ["E3003303", "E3003304", "E3006201"])
		self.assertEqual(calculate([], SPLIT).values, {})

	def test_the_reported_amounts_are_those_of_the_form(self):
		result = calculate(sale("R1", "1000.50"), SPLIT)
		self.assertEqual(dict(result.reported), {"E3003303": Decimal("1000"), "E3003304": Decimal("190.10")})

	def test_takes_the_year_of_the_split(self):
		self.assertEqual(calculate([], SPLIT).year, 2026)


class KennzahlenOfTheYearTest(TestCase):
	"""The lines hold the amounts of the Kennzahlen of the Voranmeldung over the year, Kennzahl by Kennzahl."""

	def test_the_lines_of_each_kennzahl_add_up_to_its_amount_over_the_year(self):
		lines = [
			*sale("R1", "1000.50"),
			*sale("R2", "80.33", account="8910"),
			*sale("R3", "70.00", account="8300", tax_account="1771", rate="7"),
			line("2406", debit="100.00", voucher="A1"),
			line("1776", debit="19.00", voucher="A1"),
			line("8125", credit="5000.00", voucher="R4"),
			line("8100", credit="1200.00", voucher="R5"),
			line("8105", credit="800.00", voucher="R6"),
			line("3425", debit="300.00", voucher="E1"),
			line("1774", credit="57.00", voucher="E1"),
			line("1574", debit="57.00", voucher="E1"),
			*[line("3123", debit="33.33", voucher=f"E{number}") for number in range(2, 5)],
			*[line("1787", credit="6.33", voucher=f"E{number}") for number in range(2, 5)],
			line("1577", debit="18.99", voucher="E5"),
			line("1576", debit="250.00", voucher="E6"),
			line("1558", debit="300.00", voucher="J1"),
			line("1559", credit="120.00", voucher="J2"),
			line("1782", credit="40.00", voucher="J3"),
			line("1794", credit="38.00", voucher="J4"),
		]
		result = calculate(lines, SPLIT)
		year = calculate_ustva(lines, MAPPING)
		self.assertEqual(result.ustva, year)
		for number, value in year.values.items():
			if number == "83":
				continue
			children = CATALOGUE.children(number)
			with self.subTest(kennzahl=number):
				total = sum(
					(
						child.sign * result.values[child.element].ledger
						for child in children
						if child.element in result.values
					),
					ZERO,
				)
				self.assertEqual(total, value.amount)


DERIVING = Mapping(
	"test",
	(
		AccountRule("3425", "89", Side.DEBIT),
		AccountRule("3125", "84", Side.DEBIT, RATE_19),
		AccountRule("1574", "61", Side.DEBIT),
		AccountRule("1577", "67", Side.DEBIT),
	),
	checks=(
		TaxCheck(
			"Umsatzsteuer aus innergemeinschaftlichem Erwerb 19 %", ("3425",), ("1774",), derived_base="89"
		),
		TaxCheck("Umsatzsteuer nach § 13b UStG 19 %", ("3125",), ("1787",), derived_base="84"),
	),
	year=2026,
)


class DerivedBaseTest(TestCase):
	"""A base the Voranmeldung derives from a voucher without base account goes to the line of its Kennzahl."""

	lines = (
		line("4980", debit="1000.00", voucher="J1"),
		line("1577", debit="190.00", voucher="J1"),
		line("1787", credit="190.00", voucher="J1"),
		*[line("4980", debit="33.33", voucher=f"J{number}") for number in range(2, 5)],
		*[line("1787", credit="6.33", voucher=f"J{number}") for number in range(2, 5)],
		*[line("1577", debit="6.33", voucher=f"J{number}") for number in range(2, 5)],
		line("3125", debit="500.00", voucher="J5"),
		line("1787", credit="95.00", voucher="J5"),
		line("1577", debit="95.00", voucher="J5"),
		line("4930", debit="200.00", voucher="J6"),
		line("1574", debit="38.00", voucher="J6"),
		line("1774", credit="38.00", voucher="J6"),
	)

	def test_the_lines_of_each_kennzahl_add_up_to_its_amount_over_the_year(self):
		result = calculate(self.lines, split(DERIVING))
		year = calculate_ustva(self.lines, DERIVING)
		self.assertEqual(result.ustva, year)
		self.assertEqual(
			{number: value.amount for number, value in year.values.items() if number != "83"},
			{
				"84": Decimal("1599.99"),
				"85": Decimal("303.99"),
				"89": Decimal("200.00"),
				"61": Decimal("38.00"),
				"67": Decimal("303.99"),
			},
		)
		for number, value in year.values.items():
			if number == "83":
				continue
			with self.subTest(kennzahl=number):
				child = CATALOGUE.default_child(number)
				self.assertEqual(result.values[child.element].ledger, value.amount)

	def test_every_kennzahl_that_takes_a_derived_base_has_a_line_for_it_and_its_tax(self):
		mapping_catalogue = DERIVING.catalogue
		for number in DERIVED_BASE_KENNZAHLEN:
			with self.subTest(kennzahl=number):
				self.assertIsNotNone(CATALOGUE.default_child(number))
				tax = mapping_catalogue[number].tax_kennzahl
				if tax is not None:
					self.assertIsNotNone(CATALOGUE.default_child(tax))


class AssetSaleTest(TestCase):
	"""A fixed asset sold through a Sales Invoice books its output tax without a revenue account; over the year its base
	goes to the line of Kz 81 as in each Voranmeldung (DERIVED_TURNOVER_KENNZAHLEN)."""

	lines = (
		line("1400", debit="952.00", voucher="Sales Invoice:SI-1"),
		line("0490", credit="1500.00", voucher="Sales Invoice:SI-1"),
		line("0499", debit="520.00", voucher="Sales Invoice:SI-1"),
		line("2310", debit="180.00", voucher="Sales Invoice:SI-1"),
		line("1776", credit="152.00", voucher="Sales Invoice:SI-1"),
		line("8400", credit="1000.00", voucher="Sales Invoice:SI-2"),
		line("1776", credit="190.00", voucher="Sales Invoice:SI-2"),
	)

	def test_the_line_of_kz_81_takes_the_sale(self):
		mapping = Mapping(
			"test",
			(AccountRule("8400", "81", Side.CREDIT),),
			checks=(TaxCheck("Umsatzsteuer 19 %", ("8400",), ("1776",), derived_base="81"),),
			year=2026,
		)
		result = calculate(self.lines, split(mapping))
		self.assertEqual(result.ustva, calculate_ustva(self.lines, mapping))
		self.assertEqual(result.ustva.values["81"].amount, Decimal("1800.00"))
		child = CATALOGUE.default_child("81")
		self.assertEqual(result.values[child.element].ledger, Decimal("1800.00"))

	def test_every_turnover_kennzahl_that_takes_a_derived_base_has_a_line(self):
		for number in DERIVED_TURNOVER_KENNZAHLEN:
			with self.subTest(kennzahl=number):
				self.assertIsNotNone(CATALOGUE.default_child(number))


class DerivedBaseBySupplierTest(TestCase):
	"""Over the year a derived base of § 13b UStG goes to Kz 46 or 84 by the supplier of its voucher, as in each
	Voranmeldung."""

	mapping = Mapping(
		"test",
		(
			AccountRule("3123", "46", Side.DEBIT, RATE_19),
			AccountRule("3125", "84", Side.DEBIT, RATE_19),
			AccountRule("1577", "67", Side.DEBIT),
		),
		checks=(
			TaxCheck(
				"Umsatzsteuer nach § 13b UStG 19 %",
				("3123", "3125"),
				("1787",),
				derived_base="84",
				derived_base_eu="46",
			),
		),
		year=2026,
	)
	lines = (
		line("4980", debit="1000.00", voucher="J1"),
		line("1577", debit="190.00", voucher="J1"),
		line("1787", credit="190.00", voucher="J1"),
		line("4980", debit="500.00", voucher="J2"),
		line("1577", debit="95.00", voucher="J2"),
		line("1787", credit="95.00", voucher="J2"),
	)
	vouchers = MappingProxyType(
		{
			"J1": Voucher(date(2026, 3, 2), (Supplier("Vltava Software s.r.o.", "Czech Republic"),)),
			"J2": Voucher(date(2026, 3, 9), (Supplier("Harbor Analytics Inc.", "United States"),)),
		}
	)

	def test_the_supplier_sends_the_base_to_the_line_of_its_kennzahl(self):
		result = calculate(self.lines, split(self.mapping), vouchers=self.vouchers)
		self.assertEqual(result.ustva, calculate_ustva(self.lines, self.mapping, vouchers=self.vouchers))
		for number, amount in (("46", "1000.00"), ("47", "190.00"), ("84", "500.00"), ("85", "95.00")):
			with self.subTest(kennzahl=number):
				self.assertEqual(
					result.values[CATALOGUE.default_child(number).element].ledger, Decimal(amount)
				)

	def test_without_the_suppliers_every_base_stays_in_84(self):
		result = calculate(self.lines, split(self.mapping))
		self.assertEqual(result.values[CATALOGUE.default_child("84").element].ledger, Decimal("1500.00"))


class VerprobungTest(TestCase):
	def test_the_verprobung_and_the_watched_accounts_come_from_one_run_over_the_year(self):
		lines = [*sale("R1", "100.00"), line("8400", credit="10.00", voucher="R2")]
		result = calculate(lines, SPLIT)
		self.assertEqual(result.checks, calculate_ustva(lines, MAPPING).checks)
		self.assertFalse(result.checks[0].passed)
		self.assertFalse(result.ready)
		self.assertTrue(calculate(sale("R1", "100.00"), SPLIT).ready)

	def test_a_watched_account_blocks_unless_the_annual_return_reads_it(self):
		result = calculate(
			[line("3151", debit="10.00"), line("3075", debit="10.00"), line("1769", credit="1.90")], SPLIT
		)
		self.assertEqual(result.ustva.unmapped, ("1769", "3075", "3151"))
		self.assertEqual(result.unmapped, ("3151",))
		self.assertFalse(result.ready)
		self.assertTrue(calculate([line("3075", debit="10.00")], SPLIT).ready)

	def test_the_accounts_watched_for_a_hint_come_along(self):
		mapping = Mapping(
			"test",
			(AccountRule("8400", "81", Side.CREDIT),),
			watched=(WatchedAccount("8603", WatchLevel.HINT),),
			year=2026,
		)
		result = calculate([line("8603", credit="12.00")], split(mapping))
		self.assertEqual(result.hinted, (AccountBalance("8603", ZERO, Decimal("12.00")),))
		self.assertTrue(result.ready)


class ParagraphTest(TestCase):
	"""Lines 46, 52 and 54: „Umsätze nach § … UStG“ (form USt 2 A 2026)."""

	def test_the_paragraph_of_an_account_with_a_balance_names_its_line(self):
		result = calculate([line("8100", credit="1200.00")], SPLIT)
		self.assertEqual(dict(result.paragraphs), {"E3104501": ("4 Nummer 14",)})

	def test_an_account_without_a_balance_names_no_paragraph(self):
		result = calculate([line("8100", credit="1200.00"), line("8100", debit="1200.00")], SPLIT)
		self.assertEqual(dict(result.paragraphs), {})

	def test_the_paragraphs_of_several_accounts_and_lines_by_hand_are_kept_once_in_order(self):
		mapping = Mapping(
			"test",
			(
				AccountRule("8100", "48", Side.CREDIT),
				AccountRule("8101", "48", Side.CREDIT),
				AccountRule("8102", "48", Side.CREDIT),
			),
			year=2026,
		)
		choices = (
			Choice("8100", "E3104502", "4 Nummer 14"),
			Choice("8101", "E3104502", "4 Nummer 16"),
			Choice("8102", "E3104502", "4 Nummer 14"),
		)
		manual = (ManualLine("E3104502", Decimal("10.00"), "by hand", "4 Nummer 21"),)
		lines = [line(account, credit="10.00") for account in ("8100", "8101", "8102")]
		result = calculate(lines, split(mapping, choices), manual)
		self.assertEqual(dict(result.paragraphs), {"E3104501": ("4 Nummer 14", "4 Nummer 16", "4 Nummer 21")})


class NachsteuerTest(TestCase):
	"""Kz 65 holds the Steuer infolge des Wechsels der Besteuerungsform and the Nachsteuer wegen Steuersatzänderung
	(USt 1 A 2026, line 46), which the annual return parts into line 39 (Kz 317) and line 40 (Kz 319)."""

	def test_a_kz_65_by_default_goes_into_kz_319_with_a_hint(self):
		result = calculate([line("1782", credit="40.00")], SPLIT)
		self.assertEqual(result.values["E3005901"].amount, Decimal("40.00"))
		self.assertEqual(
			result.findings,
			(Finding("NACHSTEUER-ZEILE", Severity.HINT, NACHSTEUER, ("1782",), ("E3005901", "E3102901")),),
		)
		self.assertEqual(
			result.findings[0].text,
			"The Nachsteuer of account 1782 goes into Kz 319 (line 40), the Nachsteuer wegen Steuersatzänderung. "
			"Steuer infolge des Wechsels der Besteuerungsform belongs in Kz 317 (line 39): give the mapping rule "
			"that annual field if it applies.",
		)

	def test_no_hint_without_a_balance_or_with_an_annual_field_of_the_rule(self):
		self.assertEqual(calculate([], SPLIT).findings, ())
		chosen = split(MAPPING, (Choice("1782", "E3102901"),), ROLES, ANNUAL_RULES)
		result = calculate([line("1782", credit="40.00")], chosen)
		self.assertEqual((result.values["E3102901"].amount, result.findings), (Decimal("40.00"), ()))


class ManualLineTest(TestCase):
	def test_a_line_by_hand_needs_a_reason(self):
		for reason in ("", "   "):
			with self.subTest(reason=reason), self.assertRaises(CalculationError) as caught:
				ManualLine("E3008701", Decimal("1.00"), reason)
			self.assertEqual(
				(caught.exception.template, caught.exception.values), (MANUAL_WITHOUT_REASON, ("E3008701",))
			)

	def test_a_line_by_hand_is_in_cents(self):
		with self.assertRaisesRegex(ValueError, "ledger amounts must be finite cents"):
			ManualLine("E3008701", Decimal("1.001"), "reason")
		with self.assertRaises(TypeError):
			ManualLine("E3008701", 1.0, "reason")  # type: ignore[arg-type]

	def test_refuses_a_paragraph_for_a_line_that_names_none(self):
		with self.assertRaises(CalculationError) as caught:
			calculate([], SPLIT, (ManualLine("E3003303", Decimal("1.00"), "reason", "4 Nummer 1"),))
		self.assertEqual(
			(caught.exception.template, caught.exception.values), (MANUAL_NO_PARAGRAPH, ("E3003303",))
		)

	def test_refuses_a_line_by_hand_for_a_field_no_account_feeds(self):
		for element in ("E3003304", "E3006001", "E3000901", SOLL, "E3005401", "E9999999"):
			with self.subTest(element=element), self.assertRaises(CalculationError) as caught:
				calculate([], SPLIT, (ManualLine(element, Decimal("1.00"), "reason"),))
			self.assertEqual(
				(caught.exception.template, caught.exception.values), (MANUAL_NOT_FED, (element,))
			)


EXAMPLE_2026 = {
	"E3003405": Decimal("5276"),
	"E3003406": Decimal("1002.44"),
	"E3003703": Decimal("-14292"),
	"E3003704": Decimal("-1000.44"),
}


class EntriesTest(TestCase):
	"""The amounts as the return files them: zeros left out, pairs together, the sums of the form, Kz 816, line 125
	and Kz 820 always."""

	def test_the_example_of_the_eric_documentation(self):
		"""Beispiele/USt_2026.xml of the ERiC documentation 44.3.6.0: its amounts and its section K."""
		self.assertEqual(
			dict(entries(CATALOGUE, EXAMPLE_2026, Decimal("902.00"))),
			{
				**EXAMPLE_2026,
				"E3006001": Decimal("2.00"),
				"E3009201": Decimal("2.00"),
				"E3009801": Decimal("2.00"),
				"E3010201": Decimal("2.00"),
				"E3010601": Decimal("2.00"),
				"E3011101": Decimal("2.00"),
				"E3011301": Decimal("902.00"),
				"E3011401": Decimal("-900.00"),
			},
		)

	def test_follows_the_order_of_the_form(self):
		filed = entries(CATALOGUE, {"E3006201": Decimal("10.00"), **EXAMPLE_2026}, ZERO)
		order = [field.element for field in CATALOGUE.fields]
		self.assertEqual(list(filed), sorted(filed, key=order.index))

	def test_leaves_zeros_out(self):
		filed = entries(CATALOGUE, {**EXAMPLE_2026, "E3006201": ZERO, "E3103301": ZERO}, ZERO)
		self.assertNotIn("E3006201", filed)
		self.assertNotIn("E3103301", filed)
		self.assertNotIn("E3006901", filed)

	def test_files_a_base_and_its_tax_together(self):
		"""Rule 30649 takes Kz 177 and its tax only together: a base of 0.40 euros is 0 euros with 0.08 euros tax."""
		filed = entries(CATALOGUE, {"E3003303": ZERO, "E3003304": Decimal("0.08")}, ZERO)
		self.assertEqual((filed["E3003303"], filed["E3003304"]), (ZERO, Decimal("0.08")))
		filed = entries(CATALOGUE, {"E3002801": Decimal("10")}, ZERO)
		self.assertNotIn("E3003303", filed)

	def test_a_sum_is_filed_when_a_part_is_even_if_it_is_zero(self):
		filed = entries(CATALOGUE, {"E3006201": Decimal("10.00"), "E3006401": Decimal("-10.00")}, ZERO)
		self.assertEqual((filed["E3006901"], filed["E3009901"], filed["E3010201"]), (ZERO, ZERO, ZERO))
		self.assertNotIn("E3006001", filed)
		self.assertNotIn("E3009201", filed)
		self.assertNotIn("E3009801", filed)

	def test_section_k_follows_the_form(self):
		values = {
			"E3003303": Decimal("10000"),
			"E3003304": Decimal("1900.00"),
			"E3100902": Decimal("1000"),
			"E3100903": Decimal("190.00"),
			"E3102805": Decimal("38.00"),
			"E3101702": Decimal("19.00"),
			"E3102206": Decimal("57.00"),
			"E3006201": Decimal("500.00"),
			"E3006301": Decimal("190.00"),
			"E3008701": Decimal("100.00"),
			"E3008802": Decimal("40.00"),
			"E3010301": Decimal("5.00"),
			"E3010401": Decimal("3.00"),
		}
		filed = entries(CATALOGUE, values, Decimal("1000.00"))
		expected = {
			"E3006001": "1900.00",
			"E3101501": "190.00",
			"E3102904": "38.00",
			"E3102401": "19.00",
			"E3102601": "57.00",
			"E3006901": "690.00",
			"E3008901": "100.00",
			"E3008902": "40.00",
			"E3009201": "1900.00",
			"E3009401": "190.00",
			"E3009602": "38.00",
			"E3009501": "19.00",
			"E3009502": "57.00",
			"E3009801": "2204.00",
			"E3009901": "690.00",
			"E3010001": "100.00",
			"E3010201": "1414.00",
			"E3009701": "40.00",
			"E3010601": "1462.00",
			"E3011101": "1462.00",
			"E3011301": "1000.00",
			"E3011401": "462.00",
		}
		for element, amount in expected.items():
			with self.subTest(element=element):
				self.assertEqual(filed[element], Decimal(amount))

	def test_kz_816_line_125_and_kz_820_are_always_filed(self):
		"""Rules 30070, 30915 and 30620."""
		filed = entries(CATALOGUE, {"E3103301": Decimal("100")}, Decimal("-50.00"))
		self.assertEqual(
			{element: filed[element] for element in ("E3011101", SOLL, "E3011401")},
			{"E3011101": ZERO, SOLL: Decimal("-50.00"), "E3011401": Decimal("50.00")},
		)

	def test_a_year_without_amounts_files_kz_177_with_zero(self):
		"""Rule 30449 wants one amount of the form; the research suggests Kz 177 = 0 with its tax, unverified."""
		self.assertEqual(
			dict(entries(CATALOGUE, {}, Decimal("100.00"))),
			{
				"E3003303": ZERO,
				"E3003304": ZERO,
				"E3006001": ZERO,
				"E3009201": ZERO,
				"E3009801": ZERO,
				"E3010201": ZERO,
				"E3010601": ZERO,
				"E3011101": ZERO,
				"E3011301": Decimal("100.00"),
				"E3011401": Decimal("-100.00"),
			},
		)
		self.assertIn("E3003303", entries(CATALOGUE, {"E3003303": ZERO}, ZERO))

	def test_refuses_an_amount_for_a_field_the_form_computes_or_the_company_states(self):
		for element in ("E3006001", SOLL, "E3011101", "E3000901", "E9999999"):
			with self.subTest(element=element), self.assertRaises(CalculationError) as caught:
				entries(CATALOGUE, {element: Decimal("1.00")}, ZERO)
			self.assertEqual((caught.exception.template, caught.exception.values), (NOT_AN_INPUT, (element,)))

	def test_refuses_cents_where_the_form_takes_whole_euros(self):
		with self.assertRaises(CalculationError) as caught:
			entries(CATALOGUE, {"E3003303": Decimal("10.50")}, ZERO)
		self.assertEqual(
			(caught.exception.template, caught.exception.values), (NOT_WHOLE_EUROS, ("E3003303", "10.50"))
		)

	def test_refuses_fractions_of_a_cent(self):
		with self.assertRaises(CalculationError) as caught:
			entries(CATALOGUE, {"E3006201": Decimal("10.005")}, ZERO)
		self.assertEqual(
			(caught.exception.template, caught.exception.values), (NOT_CENTS, ("E3006201", "10.005"))
		)
		with self.assertRaises(CalculationError) as caught:
			entries(CATALOGUE, {}, Decimal("0.001"))
		self.assertEqual((caught.exception.template, caught.exception.values), (NOT_CENTS, (SOLL, "0.001")))

	def test_takes_decimals_only(self):
		with self.assertRaises(TypeError):
			entries(CATALOGUE, {"E3006201": 10.0}, ZERO)  # type: ignore[dict-item]


class BusinessPeriodTest(TestCase):
	"""Lines 19 and 20: „Dauer der Unternehmereigenschaft (falls nicht vom 1. Januar bis zum 31. Dezember 2026)“."""

	def test_a_company_founded_during_the_year_files_from_its_start(self):
		self.assertEqual(business_period(2026, date(2026, 3, 15)), (date(2026, 3, 15), date(2026, 12, 31)))

	def test_a_company_of_the_whole_year_names_no_period(self):
		for began in (None, date(2026, 1, 1), date(2019, 6, 1)):
			with self.subTest(began=began):
				self.assertIsNone(business_period(2026, began))

	def test_a_company_founded_after_the_year_files_no_return_for_it(self):
		with self.assertRaisesRegex(ValueError, "began on 2027-01-04, after 2026"):
			business_period(2026, date(2027, 1, 4))


class MessagesTest(TestCase):
	def test_lists_every_template_once_for_the_translations(self):
		self.assertEqual(
			MESSAGES,
			(
				MANUAL_WITHOUT_REASON,
				MANUAL_NOT_FED,
				MANUAL_NO_PARAGRAPH,
				NOT_AN_INPUT,
				NOT_WHOLE_EUROS,
				NOT_CENTS,
				NACHSTEUER,
				BOOKED_TAX_OUTSIDE_TOLERANCE,
			),
		)

	def test_an_error_keeps_template_and_values_apart(self):
		error = CalculationError(NOT_AN_INPUT, "E3006001")
		self.assertEqual(
			(error.template, error.values, str(error)),
			(NOT_AN_INPUT, ("E3006001",), NOT_AN_INPUT.format("E3006001")),
		)
		self.assertIsInstance(error, ValueError)


BOOKED = StatutoryTax.AS_BOOKED


def booked_sale(voucher: str, net: str, tax: str, account: str = "8400") -> list[LedgerLine]:
	return [line(account, credit=net, voucher=voucher), line("1776", credit=tax, voucher=voucher)]


class StatutoryTaxTest(TestCase):
	"""With the tax as booked, the tax of a rate line of Kz 81, 86, 89 and 93 is the tax its vouchers book, so that the
	Voranmeldungen and the annual return add up to the cent, as long as ERiC takes it."""

	def test_a_rate_line_takes_the_tax_its_vouchers_book(self):
		lines = [
			*booked_sale("R1", "33.33", "6.33"),
			*booked_sale("R2", "33.33", "6.33"),
			*booked_sale("R3", "33.33", "6.33"),
		]
		from_base, booked = calculate(lines, SPLIT), calculate(lines, SPLIT, statutory_tax=BOOKED)
		self.assertEqual(
			(from_base.values["E3003304"].form, booked.values["E3003304"].form),
			(Decimal("19.00"), Decimal("18.99")),
		)
		self.assertEqual(booked.values["E3003303"].form, Decimal("99"))
		self.assertEqual(booked.values["E3003304"].ledger, from_base.values["E3003304"].ledger)
		self.assertEqual(booked.ustva.values["81"].tax, Decimal("18.99"))
		self.assertEqual(booked.findings, ())

	def test_twelve_voranmeldungen_and_the_annual_return_add_up_to_the_cent(self):
		months = [booked_sale(f"R{month}", "100.99", "19.19") for month in range(1, 13)]
		monthly = sum(
			(calculate_ustva(lines, MAPPING, statutory_tax=BOOKED).values["81"].tax for lines in months), ZERO
		)
		result = calculate([posting for lines in months for posting in lines], SPLIT, statutory_tax=BOOKED)
		self.assertEqual((monthly, result.values["E3003304"].form), (Decimal("230.28"), Decimal("230.28")))
		self.assertEqual(result.values["E3003303"].form, Decimal("1211"))

	def test_the_lines_of_a_kennzahl_that_splits_take_the_tax_of_their_accounts(self):
		lines = [
			*booked_sale("R1", "33.33", "6.33"),
			*booked_sale("R2", "33.33", "6.33", account="8910"),
			line("8400", credit="33.33", voucher="R3"),
			line("8910", credit="33.33", voucher="R3"),
			line("1776", credit="12.67", voucher="R3"),
		]
		result = calculate(lines, SPLIT, statutory_tax=BOOKED)
		self.assertEqual(
			(result.values["E3003304"].form, result.values["E3003406"].form),
			(Decimal("12.67"), Decimal("12.66")),
		)

	def test_a_tax_booked_without_a_base_goes_to_the_default_line_of_its_kennzahl(self):
		result = calculate([line("1776", credit="0.50", voucher="R1")], SPLIT, statutory_tax=BOOKED)
		self.assertNotIn("E3003303", result.values)
		self.assertEqual(result.values["E3003304"], FieldValue("E3003304", ZERO, ZERO, ZERO, Decimal("0.50")))
		self.assertEqual(entries(CATALOGUE, result.reported, ZERO)["E3003303"], ZERO)

	def test_a_line_by_hand_on_the_base_adds_the_tax_of_its_rate(self):
		manual = (ManualLine("E3003303", Decimal("100.00"), "a sale the books lack"),)
		result = calculate(booked_sale("R1", "33.33", "6.33"), SPLIT, manual, statutory_tax=BOOKED)
		self.assertEqual(result.values["E3003304"].form, Decimal("25.33"))

	def test_a_tax_more_than_a_euro_away_from_the_base_as_filed_falls_back_with_a_hint(self):
		result = calculate(booked_sale("R1", "100.00", "21.50"), SPLIT, statutory_tax=BOOKED)
		self.assertEqual(result.values["E3003304"].form, Decimal("19.00"))
		self.assertEqual(
			result.findings,
			(
				Finding(
					BOOKED_TAX_CODE,
					Severity.HINT,
					BOOKED_TAX_OUTSIDE_TOLERANCE,
					("E3003304", "21,50", "2,50", "19", "100", "19,00"),
					("E3003304",),
				),
			),
		)
		self.assertIn(BOOKED_TAX_OUTSIDE_TOLERANCE, MESSAGES)

	def test_one_euro_away_is_still_taken(self):
		result = calculate(booked_sale("R1", "100.00", "20.00"), SPLIT, statutory_tax=BOOKED)
		self.assertEqual((result.values["E3003304"].form, result.findings), (Decimal("20.00"), ()))

	def test_seven_percent_and_the_acquisitions_take_their_booked_tax_too(self):
		lines = [
			line("8300", credit="10.93", voucher="R1"),
			line("1771", credit="0.77", voucher="R1"),
			line("3425", debit="500.53", voucher="E1"),
			line("1574", debit="95.10", voucher="E1"),
			line("1774", credit="95.10", voucher="E1"),
		]
		result = calculate(lines, SPLIT, statutory_tax=BOOKED)
		taxes = {element: result.values[element].form for element in ("E3004402", "E3100903")}
		self.assertEqual(taxes, {"E3004402": Decimal("0.77"), "E3100903": Decimal("95.10")})


IST_MAPPING = Mapping(
	"SKR03",
	(AccountRule("8400", "81", Side.CREDIT), AccountRule("1776", "81", Side.CREDIT, base_from_tax=True)),
	(TaxCheck("Umsatzsteuer nicht fällig 19 %", ("8400",), ("1766",)),),
	taxation=Taxation.IST,
	year=2026,
)
IST_SPLIT = split(IST_MAPPING)
PAYMENT = "Payment Entry:ZE-1"


class IstTest(TestCase):
	"""Bei Ist-Versteuerung the year takes the Entgelte received, derived from the tax the payments moved to the due
	account (§ 13 Abs. 1 Nr. 1 Buchst. b UStG), and its run over the year checks the payments received in it as the
	Voranmeldung does: an invoice of 1,000 euros paid in the year, one of 300 euros still open at its end."""

	LINES = (
		*sale("RE-1", "1000", tax_account="1766"),
		line("1200", debit="1190.00", voucher=PAYMENT),
		line("1400", credit="1190.00", voucher=PAYMENT),
		line("1766", debit="190.00", voucher=PAYMENT),
		line("1776", credit="190.00", voucher=PAYMENT),
		*sale("RE-2", "300", tax_account="1766"),
	)
	RECEIPTS = Receipts(
		(
			Receipt(
				payment=PAYMENT,
				posting_date=date(2026, 2, 5),
				invoice="RE-1",
				allocated=Decimal("1190.00"),
				invoice_tax={"1766": Decimal("190.00")},
				transferred_before={},
				settles=True,
			),
		),
		(
			TransferLine(PAYMENT, "1766", "Actual", False, "Deduct", Decimal("190.00"), "Umbuchung RE-1"),
			TransferLine(PAYMENT, "1776", "Actual", False, "Add", Decimal("190.00"), "Umbuchung RE-1"),
		),
		open_invoices=(OpenInvoice("RE-2", {"1766": Decimal("57.00")}, {}, settled=False),),
		not_due_balances={"1766": Decimal("57.00")},
	)

	def test_the_year_takes_the_entgelte_received_and_checks_the_payments(self):
		result = calculate(self.LINES, IST_SPLIT, receipts=self.RECEIPTS, tax_of_payment=tax_of_payment)
		self.assertEqual(amounts(result, "E3003303", "E3003304"), (Decimal("1000"), Decimal("190.00")))
		self.assertEqual([(row.payment, row.invoice) for row in result.ustva.receipts], [(PAYMENT, "RE-1")])
		self.assertTrue(all(check.passed for check in result.ustva.checks), result.ustva.checks)

	def test_a_case_bei_ist_holds_the_year(self):
		"""A case of the run over the year that waits for its treatment with a source holds the annual return as it
		holds the Voranmeldung, also for a company without Voranmeldungen."""
		self.assertTrue(
			calculate(self.LINES, IST_SPLIT, receipts=self.RECEIPTS, tax_of_payment=tax_of_payment).ready
		)
		advance = Receipt(
			payment="Payment Entry:ZE-2",
			posting_date=date(2026, 3, 2),
			invoice="",
			allocated=Decimal("0.00"),
			invoice_tax={},
			transferred_before={},
			settles=False,
			unallocated=Decimal("500.00"),
		)
		receipts = replace(self.RECEIPTS, receipts=(*self.RECEIPTS.receipts, advance))
		result = calculate(self.LINES, IST_SPLIT, receipts=receipts, tax_of_payment=tax_of_payment)
		self.assertEqual(
			[(case.case.value, case.voucher) for case in result.ustva.ist_cases], [(1, "Payment Entry:ZE-2")]
		)
		self.assertTrue(all(check.passed for check in result.checks), result.checks)
		self.assertEqual(result.unmapped, ())
		self.assertFalse(result.ready)

	def test_a_notice_bei_ist_holds_nothing(self):
		receipt = replace(self.RECEIPTS.receipts[0], received_on=date(2026, 1, 31))
		result = calculate(
			self.LINES,
			IST_SPLIT,
			receipts=replace(self.RECEIPTS, receipts=(receipt,)),
			tax_of_payment=tax_of_payment,
		)
		self.assertEqual([case.case.value for case in result.ustva.ist_cases], [26])
		self.assertTrue(result.ready)

	def test_a_journal_entry_on_the_due_account_holds_the_year(self):
		"""A voucher other than the move of a payment that books on the due account feeds Kz 81 with its tax divided by
		the rate; it is a deviation of the check of the due account and holds the annual return as under Soll."""
		journal = (
			line("1200", debit="19.00", voucher="Journal Entry:JV-1"),
			line("1776", credit="19.00", voucher="Journal Entry:JV-1"),
		)
		result = calculate(
			(*self.LINES, *journal), IST_SPLIT, receipts=self.RECEIPTS, tax_of_payment=tax_of_payment
		)
		failed = [check for check in result.checks if not check.passed]
		self.assertEqual(
			[(check.label, [dev.voucher for dev in check.deviations]) for check in failed],
			[("Fällige Umsatzsteuer 19 %", ["Journal Entry:JV-1"])],
		)
		self.assertFalse(result.ready)

	def test_bei_ist_the_payments_received_are_needed(self):
		with self.assertRaisesRegex(ValueError, "bei Ist calculate needs the payments received"):
			calculate(self.LINES, IST_SPLIT)


DERIVED_PAYMENT = "Payment Entry:ZE-9"
IST_DERIVED_SPLIT = split(
	replace(
		IST_MAPPING,
		checks=(TaxCheck("Umsatzsteuer nicht fällig 19 %", ("8400",), ("1766",), derived_base="81"),),
	)
)


class IstDerivedBaseTest(TestCase):
	"""Bei Ist the base of Kz 81 and 86 is the tax moved to the due accounts by the payments received, divided by the
	rate (§ 13 Abs. 1 Nr. 1 Buchst. b UStG). A base derived for an invoice that books the tax not yet due without a base
	account of the Verprobung, here a sale of an asset on an unmapped account, shows the invoice, not the payment: it
	takes part in the Verprobung and feeds no line of the annual return, as it feeds no Kennzahl of the Voranmeldung."""

	INVOICE = (
		line("1400", debit="119.00", voucher="RE-9"),
		line("2315", credit="100.00", voucher="RE-9"),
		line("1766", credit="19.00", voucher="RE-9"),
	)
	PAYMENT_LINES = (
		line("1200", debit="119.00", voucher=DERIVED_PAYMENT),
		line("1400", credit="119.00", voucher=DERIVED_PAYMENT),
		line("1766", debit="19.00", voucher=DERIVED_PAYMENT),
		line("1776", credit="19.00", voucher=DERIVED_PAYMENT),
	)
	PAID = Receipts(
		(
			Receipt(
				payment=DERIVED_PAYMENT,
				posting_date=date(2026, 5, 4),
				invoice="RE-9",
				allocated=Decimal("119.00"),
				invoice_tax={"1766": Decimal("19.00")},
				transferred_before={},
				settles=True,
			),
		),
		(
			TransferLine(
				DERIVED_PAYMENT, "1766", "Actual", False, "Deduct", Decimal("19.00"), "Umbuchung RE-9"
			),
			TransferLine(DERIVED_PAYMENT, "1776", "Actual", False, "Add", Decimal("19.00"), "Umbuchung RE-9"),
		),
	)
	OPEN = Receipts(
		(),
		(),
		open_invoices=(OpenInvoice("RE-9", {"1766": Decimal("19.00")}, {}, settled=False),),
		not_due_balances={"1766": Decimal("19.00")},
	)

	def test_a_derived_base_of_a_paid_invoice_counts_once_through_its_payment(self):
		lines = (*self.INVOICE, *self.PAYMENT_LINES)
		month = calculate_ustva(
			lines, IST_DERIVED_SPLIT.mapping, receipts=self.PAID, tax_of_payment=tax_of_payment
		)
		result = calculate(lines, IST_DERIVED_SPLIT, receipts=self.PAID, tax_of_payment=tax_of_payment)
		self.assertEqual(month.values["81"].amount, Decimal("100.00"))
		self.assertEqual([base.voucher for base in result.ustva.derived], ["RE-9"])
		self.assertEqual(amounts(result, "E3003303", "E3003304"), (Decimal("100.00"), Decimal("19.00")))
		self.assertTrue(result.ready, (result.checks, result.ustva.receipts))

	def test_a_derived_base_of_an_open_invoice_feeds_no_line(self):
		month = calculate_ustva(
			self.INVOICE, IST_DERIVED_SPLIT.mapping, receipts=self.OPEN, tax_of_payment=tax_of_payment
		)
		result = calculate(self.INVOICE, IST_DERIVED_SPLIT, receipts=self.OPEN, tax_of_payment=tax_of_payment)
		self.assertNotIn("81", month.values)
		self.assertEqual([base.voucher for base in result.ustva.derived], ["RE-9"])
		self.assertNotIn("E3003303", result.values)
		self.assertNotIn("E3003304", result.values)
		self.assertTrue(result.ready, result.checks)
