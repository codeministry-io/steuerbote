from decimal import Decimal
from unittest import TestCase

from steuerbote.taxcases.catalogue import (
	CASES,
	REDUCED_RATE,
	STANDARD_RATE,
	Case,
	Category,
	Direction,
	Notice,
	Rates,
	TaxCase,
	case_for,
	options,
	section_d_line,
)
from steuerbote.ustva.kennzahlen import LATEST_YEAR, catalogue_for
from steuerbote.ustva.residence import Classification


class CatalogueTest(TestCase):
	def test_every_case_belongs_once_to_each_kind_of_template_it_names(self):
		keys = [(case.direction, case.case) for case in CASES]
		self.assertEqual(len(keys), len(set(keys)))

	def test_the_kennzahlen_of_every_case_are_on_the_latest_form(self):
		catalogue = catalogue_for(LATEST_YEAR)
		for case in CASES:
			with self.subTest(case=case.case, direction=case.direction):
				self.assertEqual([number for number in case.kennzahlen if number not in catalogue], [])

	def test_the_sales_cases(self):
		self.assertEqual(
			options(Direction.SALES),
			(
				TaxCase.TAXABLE,
				TaxCase.ZERO_RATE,
				TaxCase.SMALL_BUSINESS,
				TaxCase.REVERSE_CHARGE,
				TaxCase.INTRA_COMMUNITY_SUPPLY,
				TaxCase.EXPORT,
				TaxCase.EU_SERVICE,
				TaxCase.NON_EU_SERVICE,
				TaxCase.DISTANCE_SALE,
				TaxCase.EXEMPT_WITH_DEDUCTION,
				TaxCase.EXEMPT_WITHOUT_DEDUCTION,
				TaxCase.NOT_TAXABLE,
			),
		)

	def test_the_purchase_cases(self):
		self.assertEqual(
			options(Direction.PURCHASE),
			(
				TaxCase.TAXABLE,
				TaxCase.REVERSE_CHARGE,
				TaxCase.INTRA_COMMUNITY_ACQUISITION,
				TaxCase.REVERSE_CHARGE_EU_SERVICE,
				TaxCase.REVERSE_CHARGE_ABROAD,
				TaxCase.IMPORT,
				TaxCase.FROM_SMALL_BUSINESS,
				TaxCase.EXEMPT,
				TaxCase.NOT_TAXABLE,
			),
		)

	def test_the_item_cases(self):
		self.assertEqual(
			options(Direction.ITEM),
			(TaxCase.STANDARD_RATE, TaxCase.REDUCED_RATE, TaxCase.ZERO_RATE, TaxCase.NO_TAX),
		)

	def test_a_case_is_found_by_its_value_for_its_kind_of_template_only(self):
		self.assertEqual(case_for(Direction.SALES, "Export").kennzahlen, ("43",))
		self.assertIsNone(case_for(Direction.PURCHASE, "Export"))
		self.assertIsNone(case_for(Direction.SALES, "Something Else"))
		self.assertIsNone(case_for(Direction.SALES, None))
		self.assertIsNone(case_for(Direction.SALES, ""))

	def test_the_same_value_follows_its_kind_of_template(self):
		self.assertEqual(case_for(Direction.SALES, TaxCase.TAXABLE).kennzahlen, ("81", "86", "35", "36"))
		self.assertEqual(case_for(Direction.PURCHASE, TaxCase.TAXABLE).kennzahlen, ("66",))
		self.assertEqual(case_for(Direction.SALES, TaxCase.REVERSE_CHARGE).kennzahlen, ("60",))
		self.assertEqual(
			case_for(Direction.PURCHASE, TaxCase.REVERSE_CHARGE).kennzahlen, ("73", "74", "84", "85", "67")
		)

	def test_what_follows_for_the_e_invoice_and_the_notice(self):
		expected = {
			(Direction.SALES, TaxCase.TAXABLE): (Category.STANDARD, None, None),
			(Direction.SALES, TaxCase.ZERO_RATE): (Category.ZERO, None, None),
			(Direction.SALES, TaxCase.SMALL_BUSINESS): (Category.EXEMPT, None, Notice.SMALL_BUSINESS),
			(Direction.SALES, TaxCase.REVERSE_CHARGE): (
				Category.REVERSE_CHARGE,
				"VATEX-EU-AE",
				Notice.REVERSE_CHARGE,
			),
			(Direction.SALES, TaxCase.INTRA_COMMUNITY_SUPPLY): (
				Category.INTRA_COMMUNITY,
				"VATEX-EU-IC",
				Notice.INTRA_COMMUNITY_SUPPLY,
			),
			(Direction.SALES, TaxCase.EXPORT): (Category.EXPORT, "VATEX-EU-G", Notice.EXPORT),
			(Direction.SALES, TaxCase.EU_SERVICE): (
				Category.REVERSE_CHARGE,
				"VATEX-EU-AE",
				Notice.EU_SERVICE,
			),
			(Direction.SALES, TaxCase.NON_EU_SERVICE): (
				Category.NOT_SUBJECT,
				"VATEX-EU-O",
				Notice.NON_EU_SERVICE,
			),
			(Direction.SALES, TaxCase.DISTANCE_SALE): (Category.STANDARD, None, None),
			(Direction.SALES, TaxCase.EXEMPT_WITH_DEDUCTION): (Category.EXEMPT, None, Notice.EXEMPT),
			(Direction.SALES, TaxCase.EXEMPT_WITHOUT_DEDUCTION): (Category.EXEMPT, None, Notice.EXEMPT),
			(Direction.SALES, TaxCase.NOT_TAXABLE): (Category.NOT_SUBJECT, "VATEX-EU-O", None),
			(Direction.PURCHASE, TaxCase.TAXABLE): (Category.STANDARD, None, None),
			(Direction.PURCHASE, TaxCase.REVERSE_CHARGE): (
				Category.REVERSE_CHARGE,
				"VATEX-EU-AE",
				Notice.REVERSE_CHARGE,
			),
			(Direction.PURCHASE, TaxCase.INTRA_COMMUNITY_ACQUISITION): (
				Category.INTRA_COMMUNITY,
				"VATEX-EU-IC",
				None,
			),
			(Direction.PURCHASE, TaxCase.REVERSE_CHARGE_EU_SERVICE): (
				Category.REVERSE_CHARGE,
				"VATEX-EU-AE",
				Notice.REVERSE_CHARGE,
			),
			(Direction.PURCHASE, TaxCase.REVERSE_CHARGE_ABROAD): (
				Category.REVERSE_CHARGE,
				"VATEX-EU-AE",
				Notice.REVERSE_CHARGE,
			),
			(Direction.PURCHASE, TaxCase.IMPORT): (Category.EXPORT, "VATEX-EU-G", None),
			(Direction.PURCHASE, TaxCase.FROM_SMALL_BUSINESS): (Category.EXEMPT, None, Notice.SMALL_BUSINESS),
			(Direction.PURCHASE, TaxCase.EXEMPT): (Category.EXEMPT, None, Notice.EXEMPT),
			(Direction.PURCHASE, TaxCase.NOT_TAXABLE): (Category.NOT_SUBJECT, "VATEX-EU-O", None),
			(Direction.ITEM, TaxCase.STANDARD_RATE): (None, None, None),
			(Direction.ITEM, TaxCase.REDUCED_RATE): (None, None, None),
			(Direction.ITEM, TaxCase.ZERO_RATE): (Category.ZERO, None, None),
			(Direction.ITEM, TaxCase.NO_TAX): (None, None, None),
		}
		self.assertEqual(
			{
				(case.direction, case.case): (case.category, case.exemption_code, case.notice)
				for case in CASES
			},
			expected,
		)

	def test_the_notice_keys_are_stable(self):
		self.assertEqual(
			[notice.value for notice in Notice],
			[
				"small-business",
				"reverse-charge",
				"intra-community-supply",
				"export",
				"eu-service",
				"non-eu-service",
				"exempt",
			],
		)

	def test_the_categories_are_the_codes_of_untdid_5305(self):
		self.assertEqual([category.value for category in Category], ["S", "Z", "E", "AE", "K", "G", "O"])

	def test_a_case_without_tax_on_the_invoice_has_a_category_other_than_standard(self):
		for case in CASES:
			with self.subTest(case=case.case, direction=case.direction):
				if case.rates is Rates.NONE:
					self.assertNotEqual(case.category, Category.STANDARD)

	def test_the_statutory_rates(self):
		self.assertEqual((STANDARD_RATE, REDUCED_RATE), (Decimal(19), Decimal(7)))

	def test_every_case_names_its_source(self):
		for case in CASES:
			with self.subTest(case=case.case, direction=case.direction):
				self.assertRegex(case.source, r"UStG|UStDV|Richtlinie|EN 16931")


class CaseTest(TestCase):
	def test_a_case_refuses_an_unknown_kennzahl_format(self):
		with self.assertRaises(ValueError):
			Case(Direction.SALES, TaxCase.EXPORT, ("4 3",), Category.EXPORT, None, None, Rates.NONE, "UStG")

	def test_only_an_item_case_leaves_the_category_to_the_document(self):
		with self.assertRaises(ValueError):
			Case(Direction.SALES, TaxCase.EXPORT, ("43",), None, None, None, Rates.NONE, "§ 6 UStG")
		case = Case(Direction.ITEM, TaxCase.NO_TAX, (), None, None, None, Rates.NONE, "§ 12 UStG")
		self.assertIsNone(case.category)

	def test_a_case_needs_a_source(self):
		with self.assertRaises(ValueError):
			Case(Direction.SALES, TaxCase.EXPORT, ("43",), Category.EXPORT, None, None, Rates.NONE, "")

	def test_a_case_takes_its_values_as_given(self):
		case = Case("Sales", "Export", ["43"], "G", "VATEX-EU-G", "export", "none", "§ 6 UStG")
		self.assertEqual(
			(case.direction, case.case, case.kennzahlen, case.category, case.notice, case.rates),
			(Direction.SALES, TaxCase.EXPORT, ("43",), Category.EXPORT, Notice.EXPORT, Rates.NONE),
		)


class SectionDTest(TestCase):
	def test_the_line_of_section_d_follows_the_reverse_charge_cases_of_a_purchase(self):
		self.assertIs(
			section_d_line(case_for(Direction.PURCHASE, TaxCase.REVERSE_CHARGE_EU_SERVICE)),
			Classification.EU_SERVICE,
		)
		for value in (TaxCase.REVERSE_CHARGE_ABROAD, TaxCase.REVERSE_CHARGE):
			with self.subTest(case=value):
				self.assertIs(section_d_line(case_for(Direction.PURCHASE, value)), Classification.OTHER)

	def test_every_other_case_leaves_the_line_open(self):
		for value in (TaxCase.TAXABLE, TaxCase.INTRA_COMMUNITY_ACQUISITION, TaxCase.IMPORT):
			with self.subTest(case=value):
				self.assertIsNone(section_d_line(case_for(Direction.PURCHASE, value)))
		self.assertIsNone(section_d_line(case_for(Direction.SALES, TaxCase.REVERSE_CHARGE)))
		self.assertIsNone(section_d_line(None))
