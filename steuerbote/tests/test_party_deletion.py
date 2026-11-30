"""A customer or supplier created by mistake can be deleted although confirmations of its USt-IdNr. name it, and its
confirmations stay as the proof they are: whole, undeletable, readable, with the ID and the name of the partner as
text. A partner with transactions stays as ERPNext keeps it, and so does a partner whose confirmations a filing or an
invoice used as evidence. Whatever walks the partners copes with one that is gone.

The partners and their documents are written as ERPNext keeps them (helpers.insert_record), and deleted through
frappe.delete_doc, the way the desk deletes them.
"""

from contextlib import contextmanager
from unittest.mock import patch

import frappe
from frappe.desk.form.load import getdoc
from frappe.model.dynamic_links import invalidate_distinct_link_doctypes
from frappe.tests import IntegrationTestCase

from steuerbote.steuerbote import partner_vat_ids as partner_module
from steuerbote.steuerbote.doctype.vat_id_confirmation.vat_id_confirmation import store
from steuerbote.tests.helpers import insert_record, make_company, make_settings
from steuerbote.vatid.service import confirm
from steuerbote.vatid.tests.fakes import DETAILS, REQUESTED, REQUESTER, FakeBzst, FakeClock, FakeFetch, bzst

CONFIRMATION = "VAT ID Confirmation"
COMPANY = "Steuerbote Test Partner löschen GmbH"
# The own USt-IdNr. of the company, invented with a right check digit, as the tests of the partners take it.
OWN_VAT_ID = "DE123456788"
QUALIFIED = {"ergFirmenname": "A", "ergStrasse": "A", "ergPlz": "A", "ergOrt": "A"}
# An invented French number that no confirmation of the tests asked about, so the renewal finds it due.
NEVER_ASKED = "FR12345678901"
NAME_FIELDS = {"Customer": "customer_name", "Supplier": "supplier_name"}


class TestPartyDeletion(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_company(COMPANY, "STPL")
		if not frappe.db.exists("VAT Return Settings", COMPANY):
			make_settings(COMPANY, [(2026, "monthly", 1)], ust_idnr=OWN_VAT_ID, vat_id_renewal=1)

	def setUp(self):
		super().setUp()
		frappe.db.savepoint("party_deletion_test")
		self.addCleanup(frappe.db.rollback, save_point="party_deletion_test")

	@contextmanager
	def case(self, **params):
		"""A subtest whose data goes with it, whether it passes or fails."""
		with self.subTest(**params):
			frappe.db.savepoint("party_deletion_case")
			try:
				yield
			finally:
				frappe.db.rollback(save_point="party_deletion_case")

	def party(self, party_type: str, name: str, title: str) -> str:
		"""A partner with a number of a naming series as its ID and a name a person reads."""
		insert_record(party_type, name=name, **{NAME_FIELDS[party_type]: title, "tax_id": REQUESTED})
		return name

	def confirmed(
		self, party: tuple[str, str], started_by: str = "Partner Changed", source=None
	) -> list[str]:
		"""A simple and a qualified query about the partner's number, as the automatic check stores them; returns
		both records, the first first."""
		answers = FakeFetch(bzst("evatr-0000"), bzst("evatr-0000", **QUALIFIED))
		last = store(
			confirm(REQUESTED, REQUESTER, DETAILS, answers, FakeClock()),
			COMPANY,
			source,
			party=party,
			started_by=started_by,
		)
		return [frappe.db.get_value(CONFIRMATION, last, "previous"), last]

	def refusal(self, doctype: str, name: str) -> str:
		"""Delete the document, which must be refused, and return what the user reads: Frappe's message that names
		the first document linked to it, and for a partner, which can be disabled, the advice to disable it."""
		frappe.clear_messages()
		with self.assertRaises(frappe.LinkExistsError):
			frappe.delete_doc(doctype, name)
		self.assertTrue(frappe.db.exists(doctype, name))
		return " ".join(str(message.get("message")) for message in frappe.local.message_log)

	def assert_still_names(self, records: list[str], party: tuple[str, str]) -> None:
		for record in records:
			self.assertEqual(
				frappe.db.get_value(CONFIRMATION, record, ["party_type", "party", "deleted_party"]),
				(*party, None),
			)

	# A partner without any business

	def test_a_partner_with_only_confirmations_is_deleted_and_its_confirmations_stay_whole(self):
		for party_type, number, title in (
			("Customer", "10051", "Versehen Kunde GmbH"),
			("Supplier", "70051", "Versehen Lieferant KG"),
		):
			with self.case(party_type=party_type):
				party = self.party(party_type, number, title)
				records = self.confirmed((party_type, party))
				before = {
					record: frappe.get_doc(CONFIRMATION, record).as_dict(no_default_fields=True)
					for record in records
				}

				frappe.delete_doc(party_type, party)

				self.assertFalse(frappe.db.exists(party_type, party))
				for record in records:
					kept = frappe.get_doc(CONFIRMATION, record).as_dict(no_default_fields=True)
					self.assertEqual(
						(kept.party_type, kept.party, kept.deleted_party, kept.party_name),
						(party_type, None, party, title),
					)
					self.assertEqual(
						{key: value for key, value in kept.items() if key not in ("party", "deleted_party")},
						{
							key: value
							for key, value in before[record].items()
							if key not in ("party", "deleted_party")
						},
						"the query, its answer and its file stay as they were stored",
					)
				answer = frappe.get_doc(
					"File", {"attached_to_doctype": CONFIRMATION, "attached_to_name": records[-1]}
				)
				self.assertTrue(answer.get_content())
				with self.assertRaisesRegex(frappe.ValidationError, "cannot be deleted"):
					frappe.delete_doc(CONFIRMATION, records[-1])

	def test_the_form_and_the_list_read_a_confirmation_whose_partner_is_deleted(self):
		party = self.party("Customer", "10052", "Gelöscht Kunde GmbH")
		(_first, record) = self.confirmed(("Customer", party))
		frappe.delete_doc("Customer", party)

		frappe.local.response = frappe._dict({"docs": []})
		getdoc(CONFIRMATION, record)
		(loaded,) = frappe.response.docs
		self.assertEqual((loaded.party, loaded.deleted_party), (None, party))
		listed = frappe.get_list(
			CONFIRMATION,
			filters={"deleted_party": party},
			fields=["name", "party_type", "party", "party_name", "deleted_party"],
			order_by="creation asc",
		)
		self.assertEqual(
			[(row.party_type, row.party, row.party_name, row.deleted_party) for row in listed],
			[("Customer", None, "Gelöscht Kunde GmbH", party)] * 2,
		)

	# A partner with business

	def test_a_partner_with_transactions_stays_and_its_confirmations_keep_naming_it(self):
		"""ERPNext refuses to delete a partner that an invoice, a payment or an entry of the ledger names, with a
		confirmation as without one, and the refusal leaves the confirmations as they were."""
		cases = {
			"Sales Invoice": lambda party: insert_record(
				"Sales Invoice",
				name="SINV-STPL-0001",
				company=COMPANY,
				customer=party,
				customer_name=party,
				docstatus=1,
			),
			"Payment Entry": lambda party: insert_record(
				"Payment Entry",
				name="PE-STPL-0001",
				company=COMPANY,
				payment_type="Receive",
				party_type="Customer",
				party=party,
				docstatus=1,
			),
			"GL Entry": lambda party: insert_record(
				"GL Entry",
				company=COMPANY,
				account="Debitoren - STPL",
				party_type="Customer",
				party=party,
				debit=100,
				credit=0,
				voucher_type="Journal Entry",
				voucher_no="ACC-JV-STPL-0001",
				is_cancelled=0,
				docstatus=1,
			),
		}
		for doctype, transaction in cases.items():
			with self.case(transaction=doctype):
				party = self.party("Customer", "10053", "Mit Umsatz Kunde GmbH")
				transaction(party)
				# A row written past the ORM leaves Frappe's cache of the party types a Dynamic Link holds as it
				# was; ERPNext's own insert refreshes it.
				for table in ("Payment Entry", "GL Entry"):
					invalidate_distinct_link_doctypes(table, "party_type", "Customer")
				records = self.confirmed(("Customer", party))
				refusal = self.refusal("Customer", party)
				self.assertIn(f"linked with {doctype}", refusal)
				self.assertIn("You can disable this Customer instead of deleting it.", refusal)
				self.assert_still_names(records, ("Customer", party))

	def test_a_partner_whose_confirmation_an_invoice_used_stays_by_the_invoice(self):
		"""A confirmation started at a draft invoice names the invoice, so the invoice cannot go before it and keeps
		its customer."""
		party = self.party("Customer", "10054", "Rechnung Kunde GmbH")
		invoice = insert_record(
			"Sales Invoice", name="SINV-STPL-0002", company=COMPANY, customer=party, docstatus=0
		)
		records = self.confirmed(("Customer", party), "Invoice", ("Sales Invoice", invoice))
		self.assertIn("linked with Sales Invoice", self.refusal("Customer", party))
		self.assertIn("linked with VAT ID Confirmation", self.refusal("Sales Invoice", invoice))
		self.assert_still_names(records, ("Customer", party))

	def test_a_partner_whose_confirmation_a_filing_used_as_evidence_stays_without_any_transaction(self):
		"""The confirmations of „USt-IdNrn. prüfen“ at a Zusammenfassende Meldung or a Voranmeldung name the filing,
		not the invoices behind it. ERPNext deletes a cancelled invoice, and its ledger entries with „Delete
		Accounting and Stock Ledger entries on deletion of transaction“, and the lines of a statement keep no customer
		from being deleted (ignore_links_on_delete): a customer the filing reported can end up without any transaction.
		Its confirmation is evidence of the filing, so it keeps the customer from being deleted."""
		statement = insert_record(
			"Recapitulative Statement", name="ZM-STPL-0001", company=COMPANY, year=2026, docstatus=0
		)
		vat_return = insert_record(
			"VAT Return", name="UStVA-STPL-0001", company=COMPANY, year=2026, docstatus=0
		)
		for doctype, filing in (("Recapitulative Statement", statement), ("VAT Return", vat_return)):
			with self.case(filing=doctype):
				party = self.party("Customer", "10055", "Gemeldet Kunde GmbH")
				insert_record(
					"Recapitulative Statement Voucher",
					name="ZM-STPL-0001-1",
					parent=statement,
					parenttype="Recapitulative Statement",
					parentfield="vouchers",
					idx=1,
					voucher_type="Sales Invoice",
					voucher_no="SINV-STPL-GELÖSCHT",
					customer=party,
				)
				records = self.confirmed(("Customer", party), doctype, (doctype, filing))
				self.assertIn("linked with VAT ID Confirmation", self.refusal("Customer", party))
				self.assert_still_names(records, ("Customer", party))
		party = self.party("Customer", "10056", "Nur gemeldet Kunde GmbH")
		insert_record(
			"Recapitulative Statement Voucher",
			name="ZM-STPL-0001-2",
			parent=statement,
			parenttype="Recapitulative Statement",
			parentfield="vouchers",
			idx=2,
			voucher_type="Sales Invoice",
			voucher_no="SINV-STPL-GELÖSCHT",
			customer=party,
		)
		frappe.delete_doc("Customer", party)
		self.assertFalse(frappe.db.exists("Customer", party), "the line of the statement alone keeps nobody")

	# What walks the partners

	def test_a_query_whose_partner_went_meanwhile_is_kept_with_the_id_of_the_partner(self):
		"""The query has reached the service when it is stored; a partner deleted while it ran must not cost the
		proof."""
		answers = FakeFetch(bzst("evatr-0000"))
		record = store(
			confirm(REQUESTED, REQUESTER, None, answers, FakeClock()),
			COMPANY,
			party=("Customer", "10057"),
			started_by="Renewal",
		)
		self.assertEqual(
			frappe.db.get_value(CONFIRMATION, record, ["party_type", "party", "deleted_party", "party_name"]),
			("Customer", None, "10057", None),
		)

	def test_the_job_and_the_renewal_of_a_deleted_partner_ask_nothing_and_fail_nothing(self):
		party = self.party("Customer", "10058", "Weg Kunde GmbH")
		self.confirmed(("Customer", party))
		frappe.delete_doc("Customer", party)
		errors = frappe.db.count("Error Log")
		service = FakeBzst({})
		self.assertFalse(partner_module.request("Customer", party, partner_module.CHANGED))
		with (
			patch.object(partner_module, "UrllibFetch", lambda: service),
			patch.object(partner_module, "_clock", FakeClock()),
			patch.object(partner_module.time, "sleep"),
			patch.object(
				partner_module,
				"policies",
				lambda: list(filter(None, [partner_module.company_policy(COMPANY)])),
			),
			patch.object(partner_module, "partners_of", lambda policy: [("Customer", party, NEVER_ASKED)]),
			patch.object(partner_module, "refresh_statuses"),
			patch("frappe.db.commit"),
			patch("frappe.publish_realtime"),
		):
			partner_module.run_party_confirmation("Customer", party, partner_module.CHANGED)
			partner_module.renew_confirmations()
		self.assertEqual(service.requests, [])
		self.assertEqual(frappe.db.count("Error Log"), errors)
