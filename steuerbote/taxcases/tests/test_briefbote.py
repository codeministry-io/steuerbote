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
		self.assertIs(taken_over(Direction.SALES, "Export", None), TaxCase.EXPORT)
		self.assertIs(taken_over(Direction.PURCHASE, "Tax exempt", ""), TaxCase.EXEMPT)

	def test_a_template_keeps_the_case_it_has(self):
		self.assertIsNone(taken_over(Direction.SALES, "Export", TaxCase.TAXABLE))

	def test_a_row_without_a_known_case_gives_none(self):
		self.assertIsNone(taken_over(Direction.SALES, "", None))
		self.assertIsNone(taken_over(Direction.SALES, "Supplier is a small business", None))
		self.assertIsNone(taken_over(Direction.ITEM, "Export", None))
