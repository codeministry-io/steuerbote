"""A change of a customer or supplier waits before its confirmation is asked: the partner is marked, and every five
minutes the changes whose wait is over are sent with the values the partner has then. A partner made by mistake can
be deleted, and a number typed wrong corrected, before anything leaves the site. Nothing else waits: the button, the
invoice that needs a confirmation of its day and the daily renewal ask at once.

The confirmations run through the real core of steuerbote.vatid against FakeBzst, so no test reaches the network.
The partners are written as ERPNext keeps them, so the tests call the hooks themselves.
"""

from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import get_datetime, getdate

from steuerbote.steuerbote import partner_vat_ids as partner_module
from steuerbote.tests.helpers import (
	insert_record,
	make_account,
	make_company,
	make_customer,
	make_mapping,
	make_settings,
)
from steuerbote.uninstall import remove_scheduled_jobs
from steuerbote.vatid.tests.fakes import FakeBzst, bzst

SETTINGS = "VAT Return Settings"
CONFIRMATION = "VAT ID Confirmation"
COMPANY = "Steuerbote Test Wartezeit GmbH"
OWN_VAT_ID = "DE123456788"
# Austrian numbers the tests of the partners use: the example of the OpenAPI document of the eVatR API stands for the
# number typed wrong, an invented one for the corrected number.
TYPED_WRONG = "ATU12345678"
CORRECTED = "ATU99999999"
PARTNER = "Wartezeit Handel GmbH (Partner)"
QUALIFIED = {"ergFirmenname": "A", "ergStrasse": "A", "ergPlz": "A", "ergOrt": "A"}
PENDING = "vat_id_pending_since"
CHANGED_AT = datetime(2026, 11, 30, 14, 20)


def noon():
	day = getdate()
	return lambda: datetime(day.year, day.month, day.day, 12, 0, tzinfo=UTC)


class TestChangeDelay(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_company(COMPANY, "STWZ")
		cls.goods = make_account(COMPANY, "8125", "Steuerfreie innergemeinschaftliche Lieferungen", "Income")
		if not frappe.db.exists(SETTINGS, COMPANY):
			make_settings(COMPANY, [(2026, "monthly", 1)], ust_idnr=OWN_VAT_ID, vat_id_check_on_change=1)
		make_mapping(COMPANY)

	def setUp(self):
		super().setUp()
		frappe.db.savepoint("change_delay_test")
		self.addCleanup(frappe.db.rollback, save_point="change_delay_test")
		make_customer(PARTNER, "Austria", TYPED_WRONG, city="Graz")
		insert_record(
			"Party Account",
			name=f"{PARTNER}-{COMPANY}",
			parent=PARTNER,
			parenttype="Customer",
			parentfield="accounts",
			idx=1,
			company=COMPANY,
		)

	def change(self, at: datetime = CHANGED_AT, **values):
		"""Save the partner with the values at the moment ``at``, as the desk does, hooks included."""
		doc = frappe.get_doc("Customer", PARTNER)
		doc._doc_before_save = frappe.get_doc("Customer", PARTNER)
		doc.update(values)
		with patch.object(partner_module, "now_datetime", lambda: at), patch("frappe.enqueue") as enqueue:
			partner_module.keep_pending_mark(doc)
			doc.db_update()
			partner_module.on_party_update(doc)
		return enqueue

	def sweep(self, at: datetime):
		with patch.object(partner_module, "now_datetime", lambda: at), patch("frappe.enqueue") as enqueue:
			partner_module.send_pending_confirmations()
		return enqueue

	def run_job(self, service, **kwargs):
		with (
			patch.object(partner_module, "UrllibFetch", lambda: service),
			patch.object(partner_module, "_clock", noon()),
			patch("frappe.db.commit"),
			patch("frappe.publish_realtime"),
		):
			partner_module.run_party_confirmation(**kwargs)

	def pending(self):
		return frappe.db.get_value("Customer", PARTNER, PENDING)

	def test_a_change_waits_and_the_changes_within_the_wait_give_one_query_with_the_corrected_number(self):
		enqueue = self.change(customer_name="Wartezeit Handel GmbH")
		enqueue.assert_not_called()
		self.assertEqual(get_datetime(self.pending()), CHANGED_AT)
		state = partner_module.vat_id_state("Customer", PARTNER)
		self.assertEqual(get_datetime(state["pending_at"]), CHANGED_AT + timedelta(minutes=15))

		enqueue = self.change(CHANGED_AT + timedelta(minutes=5), tax_id=CORRECTED)
		enqueue.assert_not_called()
		self.assertEqual(get_datetime(self.pending()), CHANGED_AT, "a later change does not move the wait")

		self.sweep(CHANGED_AT + timedelta(minutes=14)).assert_not_called()
		self.assertTrue(self.pending())
		enqueue = self.sweep(CHANGED_AT + timedelta(minutes=15))
		(call,) = enqueue.call_args_list
		self.assertEqual(
			{key: call.kwargs[key] for key in ("party_type", "party", "trigger")},
			{"party_type": "Customer", "party": PARTNER, "trigger": "Partner Changed"},
		)
		self.assertIsNone(self.pending())
		self.sweep(CHANGED_AT + timedelta(minutes=20)).assert_not_called()

		service = FakeBzst({CORRECTED: [bzst("evatr-0000"), bzst("evatr-0000", **QUALIFIED)]})
		self.run_job(service, party_type="Customer", party=PARTNER, trigger="Partner Changed")
		self.assertEqual({query["angefragteUstid"] for query in service.requests}, {CORRECTED})
		self.assertEqual(frappe.db.count(CONFIRMATION, {"party": PARTNER}), 2)

	def test_a_partner_deleted_within_the_wait_is_never_asked_about(self):
		self.change(customer_name="Versehen GmbH")
		self.assertTrue(self.pending())
		frappe.delete_doc("Customer", PARTNER)
		self.sweep(CHANGED_AT + timedelta(hours=1)).assert_not_called()
		self.assertEqual(frappe.db.count(CONFIRMATION, {"deleted_party": PARTNER}), 0)

	def test_a_partner_that_lost_its_number_or_its_dealings_within_the_wait_is_not_asked_about(self):
		for values in ({"tax_id": None}, {}):
			with self.subTest(values=values):
				frappe.db.savepoint("lost")
				try:
					self.change(customer_name="Wartezeit Handel AG")
					if values:
						frappe.db.set_value("Customer", PARTNER, values)
					else:
						frappe.db.delete("Party Account", {"parent": PARTNER})
					self.sweep(CHANGED_AT + timedelta(hours=1)).assert_not_called()
					self.assertIsNone(self.pending(), "nothing left to send")
				finally:
					frappe.db.rollback(save_point="lost")

	def test_a_wait_of_0_asks_at_once_as_before(self):
		frappe.db.set_value(SETTINGS, COMPANY, "vat_id_change_delay", 0)
		enqueue = self.change(customer_name="Sofort GmbH")
		self.assertEqual(enqueue.call_args.kwargs["trigger"], "Partner Changed")
		self.assertIsNone(self.pending())

	def test_saving_the_form_keeps_the_mark_the_server_set(self):
		"""The form holds the partner as it loaded it, without the mark that its save set after; the next save keeps
		the mark and so the time the form shows."""
		self.change(customer_name="Wartezeit Handel GmbH")
		doc = frappe.get_doc("Customer", PARTNER)
		doc.set(PENDING, None)
		partner_module.keep_pending_mark(doc)
		self.assertEqual(get_datetime(doc.get(PENDING)), CHANGED_AT)
		new = frappe.new_doc("Customer")
		new.set(PENDING, CHANGED_AT)
		partner_module.keep_pending_mark(new)
		self.assertIsNone(new.get(PENDING), "a copy starts without a mark")

	def test_the_button_asks_at_once_and_its_job_clears_the_mark(self):
		self.change(customer_name="Wartezeit Handel GmbH")
		with patch("frappe.enqueue") as enqueue:
			self.assertTrue(partner_module.confirm_vat_id("Customer", PARTNER))
		self.assertEqual(enqueue.call_args.kwargs["trigger"], "Manual")
		service = FakeBzst({TYPED_WRONG: [bzst("evatr-0000"), bzst("evatr-0000", **QUALIFIED)]})
		self.run_job(service, party_type="Customer", party=PARTNER, trigger="Manual")
		self.assertIsNone(self.pending())
		self.sweep(CHANGED_AT + timedelta(hours=1)).assert_not_called()

	def test_an_invoice_that_needs_a_confirmation_does_not_wait_for_the_mark(self):
		"""The invoice is refused as before without a confirmation of its day, and the waiting confirmation is asked
		at once, not after the invoice is committed, which the refusal never is."""
		self.change(customer_name="Wartezeit Handel GmbH")
		invoice = frappe.get_doc(
			{
				"doctype": "Sales Invoice",
				"company": COMPANY,
				"customer": PARTNER,
				"customer_name": PARTNER,
				"tax_id": TYPED_WRONG,
				"posting_date": getdate(),
				"items": [{"item_name": "Ware", "qty": 1, "rate": 100, "income_account": self.goods}],
			}
		)
		with (
			patch("frappe.enqueue") as enqueue,
			self.assertRaisesRegex(frappe.ValidationError, "is asked now"),
		):
			partner_module.check_invoice(invoice)
		(call,) = enqueue.call_args_list
		self.assertEqual(
			{key: call.kwargs[key] for key in ("party", "trigger", "company", "enqueue_after_commit")},
			{"party": PARTNER, "trigger": "Invoice", "company": COMPANY, "enqueue_after_commit": False},
		)
		service = FakeBzst({TYPED_WRONG: [bzst("evatr-0000"), bzst("evatr-0000", **QUALIFIED)]})
		job = ("party_type", "party", "trigger", "company")
		self.run_job(service, **{key: call.kwargs[key] for key in job})
		self.assertEqual(len(service.requests), 2)
		self.assertIsNone(self.pending())
		partner_module.check_invoice(invoice)

	def test_the_uninstall_leaves_no_scheduled_job_of_the_app(self):
		"""bench migrate makes a Scheduled Job Type of each entry of scheduler_events and removes it only on its next
		run, after the app is gone."""
		sweep = "steuerbote.steuerbote.partner_vat_ids.send_pending_confirmations"
		if not frappe.db.exists("Scheduled Job Type", {"method": sweep}):
			frappe.get_doc(
				{
					"doctype": "Scheduled Job Type",
					"method": sweep,
					"frequency": "Cron",
					"cron_format": "*/5 * * * *",
				}
			).insert()
		remove_scheduled_jobs()
		self.assertEqual(
			frappe.get_all(
				"Scheduled Job Type", filters={"method": ["like", "steuerbote.%"]}, pluck="method"
			),
			[],
		)
		self.assertEqual(frappe.get_meta("Custom Field").get_field("module").options, "Module Def")
		self.assertEqual(
			frappe.db.get_value("Custom Field", {"dt": "Customer", "fieldname": PENDING}, "module"),
			"Steuerbote",
		)
