"""Bei Ist-Versteuerung the tax of a payment comes from ERP-Germany (erp_germany.vat_share), looked up when it is
needed: the function of the installed version meets the cases the pure tests use (steuerbote/ustva/tests/vat_share.py),
and a version without it is refused instead of computed without."""

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from steuerbote import vat_share
from steuerbote.ustva.tests.vat_share import CASES, moves, share


class IntegrationTestVatShare(IntegrationTestCase):
	def test_the_function_of_erp_germany_meets_the_shared_cases(self):
		function = vat_share.tax_of_payment()
		for case in CASES["shares"]:
			if not case["amount"].startswith("-"):
				with self.subTest(case=case):
					self.assertEqual(share(function, case), case["share"])
		for invoice in CASES["invoices"]:
			with self.subTest(invoice=invoice["name"]):
				self.assertEqual(moves(function, invoice), invoice["moves"])

	def test_an_erp_germany_without_the_function_is_refused_as_too_old(self):
		for error in (ImportError, ModuleNotFoundError, AttributeError):
			with (
				self.subTest(error=error.__name__),
				patch.object(frappe, "get_attr", side_effect=error),
				self.assertRaisesRegex(
					frappe.ValidationError, "The installed ERP-Germany is too old for the Ist-Versteuerung"
				),
			):
				vat_share.tax_of_payment()
