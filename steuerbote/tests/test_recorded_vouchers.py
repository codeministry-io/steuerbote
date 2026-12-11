"""The overrides of get_invalid_links in recorded_vouchers.py take the call of each Frappe 16 release.

Document._validate_links calls get_invalid_links of the document and of each row. Up to Frappe 16.62 it passes
is_submittable alone; from 16.63.0 it also passes the link values it fetched for all of them at once as
prefetched=. The image of a site and the bench of the tests may run either, so the overrides take both calls and
hand on to Frappe only what the release in use passed.
"""

from unittest import TestCase

import frappe
from frappe.tests import IntegrationTestCase

from steuerbote.steuerbote.recorded_vouchers import ProposedJournalEntries, RecordedVoucherRow

PREFETCHED = {("Journal Entry", ("docstatus",)): {"ACC-JV-2026-00001": {"docstatus": 2}}}
INVALID = [
	("provisions_entry", "ACC-JV-2026-00009", "Rückstellungen"),
	("company", "Steuerbote Test Links GmbH", "Unternehmen"),
]
CANCELLED = [
	("provisions_entry", "ACC-JV-2026-00001", "Rückstellungen"),
	("cost_center", "Hauptkostenstelle", "Kostenstelle"),
]


class FrappeUpTo1662:
	"""Document.get_invalid_links as Frappe 16.62.0 and earlier define it."""

	def get_invalid_links(self, is_submittable=False):
		self.received = {"is_submittable": is_submittable}
		return list(INVALID), list(CANCELLED)


class FrappeFrom1663:
	"""Document.get_invalid_links as Frappe 16.63.0 and later define it."""

	def get_invalid_links(self, is_submittable=False, prefetched=None):
		self.received = {"is_submittable": is_submittable, "prefetched": prefetched}
		return list(INVALID), list(CANCELLED)


class FilingUpTo1662(ProposedJournalEntries, FrappeUpTo1662):
	PROPOSED_ENTRIES = ("provisions_entry",)


class FilingFrom1663(ProposedJournalEntries, FrappeFrom1663):
	PROPOSED_ENTRIES = ("provisions_entry",)


class RowUpTo1662(RecordedVoucherRow, FrappeUpTo1662):
	pass


class RowFrom1663(RecordedVoucherRow, FrappeFrom1663):
	pass


UNPROPOSED = (
	[("company", "Steuerbote Test Links GmbH", "Unternehmen")],
	[("cost_center", "Hauptkostenstelle", "Kostenstelle")],
)


class ProposedJournalEntriesTest(TestCase):
	def test_the_call_of_frappe_from_16_63(self):
		filing = FilingFrom1663()
		self.assertEqual(filing.get_invalid_links(prefetched=PREFETCHED), UNPROPOSED)
		self.assertEqual(filing.received, {"is_submittable": False, "prefetched": PREFETCHED})

	def test_the_call_of_frappe_from_16_63_for_a_row(self):
		filing = FilingFrom1663()
		self.assertEqual(filing.get_invalid_links(is_submittable=True, prefetched=PREFETCHED), UNPROPOSED)
		self.assertEqual(filing.received, {"is_submittable": True, "prefetched": PREFETCHED})

	def test_the_call_of_frappe_up_to_16_62(self):
		filing = FilingUpTo1662()
		self.assertEqual(filing.get_invalid_links(), UNPROPOSED)
		self.assertEqual(filing.received, {"is_submittable": False})

	def test_the_call_of_frappe_up_to_16_62_for_a_row(self):
		filing = FilingUpTo1662()
		self.assertEqual(filing.get_invalid_links(is_submittable=True), UNPROPOSED)
		self.assertEqual(filing.received, {"is_submittable": True})


class RecordedVoucherRowTest(TestCase):
	def test_the_call_of_frappe_from_16_63(self):
		row = RowFrom1663()
		self.assertEqual(row.get_invalid_links(is_submittable=True, prefetched=PREFETCHED), ([], []))
		self.assertFalse(hasattr(row, "received"))

	def test_the_call_of_frappe_up_to_16_62(self):
		row = RowUpTo1662()
		self.assertEqual(row.get_invalid_links(is_submittable=True), ([], []))
		self.assertFalse(hasattr(row, "received"))


class InstalledFrappeTest(IntegrationTestCase):
	"""A recorded row takes the call of the Frappe the site runs."""

	def test_a_recorded_row_of_a_missing_voucher_passes_the_link_check(self):
		row = frappe.new_doc("VAT Return Hint")
		row.update({"voucher_type": "Sales Invoice", "voucher_no": "ACC-SINV-2026-99999"})
		row._action = "save"
		row._validate_links()
