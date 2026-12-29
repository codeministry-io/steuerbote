from unittest import TestCase

from steuerbote.taxcases.briefbote import PURCHASE_CASES, SALES_CASES, taken_over
from steuerbote.taxcases.catalogue import Direction, TaxCase, case_for


class TakenOverTest(TestCase):
	def test_every_sales_case_of_briefbote_has_its_case_in_the_catalogue(self):
		self.assertEqual(
			SALES_CASES,
			{
				"Taxable in Germany": TaxCase.TAXABLE,
				"Intra-Community supply": TaxCase.INTRA_COMMUNITY_SUPPLY,
				"Service to a business in another EU country": TaxCase.EU_SERVICE,
				"Reverse charge in Germany": TaxCase.REVERSE_CHARGE,
				"Export": TaxCase.EXPORT,
				"Service to a business outside the EU": TaxCase.NON_EU_SERVICE,
				"Tax exempt": TaxCase.EXEMPT_WITHOUT_DEDUCTION,
			},
		)
		for case in SALES_CASES.values():
			self.assertIsNotNone(case_for(Direction.SALES, case))

	def test_every_purchase_case_of_briefbote_has_its_case_in_the_catalogue(self):
		self.assertEqual(
			PURCHASE_CASES,
			{
				"Taxable in Germany": TaxCase.TAXABLE,
				"Reverse charge in Germany": TaxCase.REVERSE_CHARGE,
				"Supplier is a small business": TaxCase.FROM_SMALL_BUSINESS,
				"Tax exempt": TaxCase.EXEMPT,
			},
		)
		for case in PURCHASE_CASES.values():
			self.assertIsNotNone(case_for(Direction.PURCHASE, case))

	def test_a_row_gives_its_case_to_a_template_without_one(self):
		self.assertIs(taken_over(Direction.SALES, "Export", None, "Eigene Ausfuhr"), TaxCase.EXPORT)
		self.assertIs(taken_over(Direction.PURCHASE, "Tax exempt", "", "Arztpraxis"), TaxCase.EXEMPT)

	def test_a_template_keeps_the_case_it_has(self):
		self.assertIsNone(taken_over(Direction.SALES, "Export", TaxCase.TAXABLE, "Eigene Ausfuhr"))

	def test_a_row_without_a_known_case_gives_none(self):
		self.assertIsNone(taken_over(Direction.SALES, "", None, "Eigene"))
		self.assertIsNone(taken_over(Direction.SALES, "Supplier is a small business", None, "Eigene"))
		self.assertIsNone(taken_over(Direction.ITEM, "Export", None, "Eigene"))

	def test_a_purchase_reverse_charge_becomes_the_domestic_case_only_where_the_presets_agree(self):
		"""Briefbote's purchase „Reverse charge in Germany“ covered every reverse charge a person put there; only the
		title the presets know as the domestic case says it is § 13b Absatz 2 Nummer 4 and the like."""
		self.assertIs(
			taken_over(
				Direction.PURCHASE, "Reverse charge in Germany", None, "Bauleistungen nach § 13b UStG"
			),
			TaxCase.REVERSE_CHARGE,
		)
		self.assertIsNone(
			taken_over(Direction.PURCHASE, "Reverse charge in Germany", None, "Sonstige Leistung aus der EU")
		)
		self.assertIsNone(taken_over(Direction.PURCHASE, "Reverse charge in Germany", None, "Eigene 13b"))
		self.assertIs(
			taken_over(Direction.SALES, "Reverse charge in Germany", None, "Eigene 13b"),
			TaxCase.REVERSE_CHARGE,
		)
