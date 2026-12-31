"""The double of the pure tests computes the tax of a payment as ERP-Germany does, by the cases both share."""

from decimal import Decimal
from unittest import TestCase

from steuerbote.ustva.tests.vat_share import CASES, moves, share, tax_of_payment


class VatShareDoubleTest(TestCase):
	def test_the_shares_of_the_cases(self):
		for case in CASES["shares"]:
			if Decimal(case["amount"]) >= 0:
				with self.subTest(case=case):
					self.assertEqual(share(tax_of_payment, case), case["share"])

	def test_the_moves_of_the_invoices_of_the_cases(self):
		for invoice in CASES["invoices"]:
			with self.subTest(invoice=invoice["name"]):
				self.assertEqual(moves(tax_of_payment, invoice), invoice["moves"])

	def test_more_than_is_left_of_the_tax_and_less_than_nothing_are_refused(self):
		for amount, transferred, settles in (
			("119.00", "10.00", False),
			("-119.00", "0.00", False),
			("1.00", "20.00", True),
		):
			with self.subTest(amount=amount), self.assertRaises(ValueError):
				tax_of_payment(
					Decimal(amount),
					Decimal("19"),
					tax=Decimal("19.00"),
					transferred=Decimal(transferred),
					settles=settles,
				)
