"""The own USt-IdNr. after the move from 0.16: where the number an operator entered in the VAT Return Settings of 0.16
differs from ERPNext's Tax ID of the company, Steuerbote cannot tell which one the company files under. Until
ERP-Germany has a VAT-ID registration of its own, the Zusammenfassende Meldung and the confirmations of USt-IdNrn. do
not go out, and the setup page says what to do. Every number is invented."""

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from steuerbote import identity_upgrade
from steuerbote.steuerbote import vat_id_setup
from steuerbote.steuerbote.doctype.recapitulative_statement.recapitulative_statement import (
	own_vat_id_findings,
)
from steuerbote.steuerbote.doctype.vat_id_confirmation.confirming import requester
from steuerbote.steuerbote.doctype.vat_return_settings.vat_return_settings import own_vat_id, vat_id_in_doubt
from steuerbote.tests.helpers import make_company, make_settings, set_identity

COMPANY = "Steuerbote Test USt-IdNr. unklar GmbH"
TAX_ID = "DE987654328"
ENTERED = "DE123456788"
OLD_VALUE = "steuerbote.identity_upgrade.old_entered_vat_id"


class TestOwnVatIdInDoubt(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_company(COMPANY, "STUU")
		make_settings(COMPANY, [(2026, "quarterly", 1)])
		set_identity(COMPANY, tax_id=TAX_ID)

	def test_an_entered_number_that_differs_from_the_tax_id_holds_the_zm_and_the_confirmations(self):
		with patch(OLD_VALUE, return_value=ENTERED):
			self.assertTrue(vat_id_in_doubt(COMPANY))
			self.assertIsNone(own_vat_id(COMPANY))
			with self.assertRaisesRegex(frappe.ValidationError, "differs from") as refused:
				requester(COMPANY)
			(finding,) = own_vat_id_findings(COMPANY)
			self.assertEqual((finding.code.value, finding.blocking), ("ZM-EIGENE-USTID-UNKLAR", True))
		for text in (str(refused.exception), finding.text):
			self.assertNotIn(ENTERED, text)
			self.assertNotIn(TAX_ID, text)

	def test_the_same_number_or_none_entered_leaves_the_tax_id(self):
		for entered in (TAX_ID, "de 987 654 328", None):
			with self.subTest(entered=entered), patch(OLD_VALUE, return_value=entered):
				self.assertFalse(vat_id_in_doubt(COMPANY))
				self.assertEqual(own_vat_id(COMPANY), TAX_ID)
				self.assertEqual(own_vat_id_findings(COMPANY), [])

	def test_the_setup_page_says_so_and_offers_to_keep_the_tax_id(self):
		with patch(OLD_VALUE, return_value=ENTERED):
			result = vat_id_setup.check_automatic_check(frappe._dict(company=COMPANY))
		self.assertEqual([note.template for note in result.notes], [vat_id_setup.VAT_ID_IN_DOUBT])
		self.assertTrue(result.notes[0].open)
		self.assertEqual(result.action.method, f"{vat_id_setup.__name__}.keep_the_tax_id")
		self.assertNotIn(ENTERED, str(result.notes[0].values))

	def test_keeping_the_tax_id_forgets_the_entered_number_for_a_system_manager_only(self):
		with patch.object(identity_upgrade, "forget_old_entered_vat_id") as forget:
			vat_id_setup.keep_the_tax_id(COMPANY)
		forget.assert_called_once_with(COMPANY)
		with (
			patch.object(identity_upgrade, "forget_old_entered_vat_id") as forget,
			patch("frappe.only_for", side_effect=frappe.PermissionError),
			self.assertRaises(frappe.PermissionError),
		):
			vat_id_setup.keep_the_tax_id(COMPANY)
		forget.assert_not_called()

	def test_a_site_of_this_release_has_nothing_to_forget(self):
		identity_upgrade.forget_old_entered_vat_id(COMPANY)
		self.assertIsNone(identity_upgrade.old_entered_vat_id(COMPANY))
