"""The Zusammenfassende Meldung of a company bei Ist-Versteuerung (a year made Ist by helpers.ist_year) is the one it
has under Soll: an intra-community delivery and a sonstige Leistung after § 3a Abs. 2 UStG, invoiced in March and paid
in April, are reported in March with the same lines, vouchers, reconciliation with Kz 41, 42 and 21, USt-IdNr.-Prüfung
and hints, and the VAT Return reports Kz 41 and 21 in March as under Soll, because § 18a Abs. 8 and § 18b Satz 2 and 3
UStG tie their period to the invoice and the turnover, not to the payment. The company, its customers and every amount
are invented."""

from decimal import Decimal
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from steuerbote.steuerbote.doctype.recapitulative_statement import recapitulative_statement as controller
from steuerbote.steuerbote.doctype.recapitulative_statement.recapitulative_statement import run_confirmation
from steuerbote.tests import helpers
from steuerbote.ustva import LATEST_YEAR
from steuerbote.vatid.tests.fakes import FakeBzst, FakeClock, bzst

IGNORE_TEST_RECORD_DEPENDENCIES = [
	"Account",
	"Address",
	"Company",
	"Customer",
	"DocType",
	"VAT ID Confirmation",
]

COMPANY = "Steuerbote Test Ist-ZM GmbH"
ABBR = "STIZ"
YEAR = 2026
# The example number of the OpenAPI document of the eVatR API and invented numbers of the customers.
OWN_VAT_ID = "DE123456788"
AUSTRIAN = "ATU12345678"
FRENCH = "FR12345678901"
ALPEN = "Steuerbote Ist-ZM Alpen GmbH"
PARIS = "Steuerbote Ist-ZM Paris SA"
# The revenue of the turnover the Zusammenfassende Meldung reports, by number: name.
REVENUE = {
	"8125": "Steuerfreie innergemeinschaftliche Lieferungen",
	"8336": "Erlöse sonstige Leistungen EU",
}


def money(value) -> Decimal:
	return Decimal(str(value or 0)).quantize(Decimal("0.01"))


class TestIstLaterPayment(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.accounts = helpers.make_ist_company(COMPANY, ABBR)
		for number, name in REVENUE.items():
			cls.accounts[number] = frappe.db.get_value(
				"Account", {"company": COMPANY, "account_number": number}
			) or helpers.make_account(COMPANY, number, name, "Income")
		cls.address = {}
		for customer, country, vat_id, city in (
			(ALPEN, "Austria", AUSTRIAN, "Wien"),
			(PARIS, "France", FRENCH, "Paris"),
		):
			cls.address[customer] = frappe.db.get_value(
				"Address", f"{customer}-Billing"
			) or helpers.make_customer(customer, country, vat_id, city=city)
		if not frappe.db.exists("VAT Return Settings", COMPANY):
			helpers.make_settings(
				COMPANY,
				[(YEAR, "monthly", 1)],
				ust_idnr=OWN_VAT_ID,
				zm_rules=[{"year": YEAR, "valid_from_month": 1, "rhythm": "monthly", "services_monthly": 1}],
				street="Hauptstraße 1",
				postal_code="80331",
				city="München",
			)
		if not frappe.db.exists("VAT Return Mapping", COMPANY):
			helpers.make_mapping(COMPANY)
		helpers.ensure_fiscal_year(COMPANY, f"{YEAR}-01-01")
		frappe.cache.delete_value("fiscal_years")

	def setUp(self):
		frappe.db.savepoint("ist_later_payment_test")
		self.addCleanup(frappe.db.rollback, save_point="ist_later_payment_test")
		# Soll and Ist side by side without the year before: 2025 as a year without Kennzahlen.
		helpers.without_the_catalogue_of(self)

	def invoiced_in_march_and_paid_in_april(self) -> None:
		a = self.accounts
		for number, (invoice, customer, amount) in {
			"8125": ("RE-ZM-1", ALPEN, "10000"),
			"8336": ("RE-ZM-2", PARIS, "3000"),
		}.items():
			helpers.post_sales_invoice(
				COMPANY,
				invoice,
				customer,
				f"{YEAR}-03-10",
				[(a["1400"], amount, 0), (a[number], 0, amount)],
				items=[(a[number], amount)],
				customer_address=self.address[customer],
			)
			helpers.post_receivable(
				COMPANY, "Sales Invoice", invoice, f"{YEAR}-03-10", a["1400"], customer, invoice, amount
			)
		helpers.post_ist_payment_entry(COMPANY, a, "ZE-ZM-1", ALPEN, f"{YEAR}-04-08", [("RE-ZM-1", "10000")])
		helpers.post_ist_payment_entry(COMPANY, a, "ZE-ZM-2", PARIS, f"{YEAR}-04-09", [("RE-ZM-2", "3000")])

	def statement(self, month: int):
		doc = frappe.get_doc(
			{
				"doctype": "Recapitulative Statement",
				"company": COMPANY,
				"year": YEAR,
				"period_kind": "month",
				"period_index": month,
			}
		).insert()
		doc.calculate()
		doc.reload()
		return doc

	def vat_return(self, month: int):
		doc = frappe.get_doc(
			{
				"doctype": "VAT Return",
				"company": COMPANY,
				"year": YEAR,
				"rhythm": "monthly",
				"period_index": month,
			}
		).insert()
		doc.calculate()
		doc.reload()
		return doc

	def confirmed(self, doc):
		"""USt-IdNrn. prüfen, with the job run at once against a fake eVatR that confirms both numbers qualified."""
		qualified = {"ergFirmenname": "A", "ergStrasse": "A", "ergPlz": "A", "ergOrt": "A"}
		service = FakeBzst(
			{
				AUSTRIAN: [bzst("evatr-0000", 200), bzst("evatr-0000", 200, **qualified)],
				FRENCH: [bzst("evatr-0000", 200), bzst("evatr-0000", 200, **qualified)],
			}
		)
		with patch("frappe.enqueue") as enqueue:
			doc.confirm_vat_ids()
		(call,) = enqueue.call_args_list
		with (
			patch.object(controller, "UrllibFetch", lambda: service),
			patch.object(controller, "_clock", FakeClock()),
			patch("frappe.db.commit"),
			patch("frappe.publish_realtime"),
		):
			run_confirmation(name=call.kwargs["name"])
		doc.reload()
		return doc, [(query["angefragteUstid"], query.get("firmenname")) for query in service.requests]

	def seen(self) -> dict:
		"""What the statements of March and April and the VAT Returns of both months report and say, before and after
		USt-IdNrn. prüfen."""
		seen = {}
		for month in (3, 4):
			doc = self.statement(month)
			seen[f"zm {month}"] = {
				"period": (str(doc.from_date), str(doc.to_date), str(doc.deadline)),
				"lines": [
					(row.vat_id, row.art, row.party, money(row.amount), money(row.reported), row.in_file)
					for row in doc.lines
				],
				"vouchers": [
					(
						row.voucher_type,
						row.voucher_no,
						row.kennzahl,
						money(row.amount),
						row.vat_id,
						row.customer,
					)
					for row in doc.vouchers
				],
				"reconciliation": [
					(row.art, row.kennzahl, money(row.ledger), money(row.statement), row.balanced)
					for row in doc.reconciliation
				],
				"hints": [(row.severity, row.code, row.party) for row in doc.hints],
				"totals": (money(doc.total_l), money(doc.total_d), money(doc.total_s)),
			}
			if doc.lines:
				doc, requests = self.confirmed(doc)
				seen[f"zm {month} confirmed"] = {
					"requests": requests,
					"lines": [(row.vat_id, row.confirmation_outcome) for row in doc.lines],
					"hints": [(row.severity, row.code, row.party) for row in doc.hints],
					"state": (doc.status, doc.ready),
				}
			vat_return = self.vat_return(month)
			seen[f"vat return {month}"] = {
				"kennzahlen": [(row.kennzahl, money(row.final)) for row in vat_return.kennzahlen],
				"hints": [(row.severity, row.code, row.voucher_no) for row in vat_return.hints],
			}
		return seen

	def test_a_delivery_and_a_service_paid_in_the_next_month_are_reported_bei_ist_as_under_soll(self):
		self.invoiced_in_march_and_paid_in_april()
		frappe.db.savepoint("under_soll")
		under_soll = self.seen()
		frappe.db.rollback(save_point="under_soll")
		self.assertEqual(
			under_soll["zm 3"]["lines"],
			[
				(AUSTRIAN, "L", ALPEN, money(10000), money(10000), 1),
				(FRENCH, "S", PARIS, money(3000), money(3000), 1),
			],
		)
		self.assertEqual((under_soll["zm 4"]["lines"], under_soll["zm 4"]["vouchers"]), ([], []))
		self.assertEqual(
			under_soll["vat return 3"]["kennzahlen"],
			[("41", money(10000)), ("21", money(3000)), ("83", money(0))],
		)
		mapping = frappe.get_doc("VAT Return Mapping", COMPANY)
		with helpers.ist_year(COMPANY, LATEST_YEAR):
			mapping.load_defaults()
			mapping.save()
		with helpers.ist_year(COMPANY, YEAR):
			self.assertEqual(frappe.get_doc("VAT Return Settings", COMPANY).taxation_for(YEAR).value, "Ist")
			self.assertEqual(frappe.db.get_value("VAT Return Mapping", COMPANY, "taxation"), "Ist")
			self.assertEqual(self.seen(), under_soll)
