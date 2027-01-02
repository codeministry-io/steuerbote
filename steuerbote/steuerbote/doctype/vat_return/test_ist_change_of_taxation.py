"""The change of the taxation between two years: a Voranmeldung under Soll reports the invoices of the years bei Ist with
their payments (§ 20 Satz 3 UStG, UStAE 13.6 Abs. 3), one of the earlier year is filed after the mapping changed, and
what is not compared between the years says so. In this company 2026 is bei Ist and 2027 under Soll; a company under Soll
alone reads no payment. The companies, the customer and every amount are invented."""

from decimal import Decimal
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from steuerbote.steuerbote import company_identity, setup
from steuerbote.steuerbote.doctype.vat_return import vat_return
from steuerbote.tests import helpers
from steuerbote.ustva import Taxation

IGNORE_TEST_RECORD_DEPENDENCIES = ["Account", "Company", "DocType"]

COMPANY = "Steuerbote Test Ist-Wechsel GmbH"
ABBR = "STIW"
SOLL_COMPANY = "Steuerbote Test Nur Soll GmbH"
CUSTOMER = "Steuerbote Ist-Wechsel Kunde"
MAPPING = "VAT Return Mapping"
RETURN = "VAT Return"
IST_YEAR = 2026
YEAR = 2027
# After the first quarter of the year under Soll.
TODAY = f"{YEAR}-04-02 09:00:00"
IST_CASE = "IST-FALL-OFFEN"
OTHER_TAXATION = "BESTEUERUNG-ANDERS"


def money(value) -> Decimal:
	return Decimal(str(value or 0)).quantize(Decimal("0.01"))


class TestIstChangeOfTaxation(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		if not frappe.db.exists("Customer", CUSTOMER):
			helpers.make_customer(CUSTOMER, "Germany")
		cls.accounts = helpers.make_ist_company(COMPANY, ABBR)
		cls.soll = helpers.make_ist_company(SOLL_COMPANY, "STNS")
		for company in (COMPANY, SOLL_COMPANY):
			if not frappe.db.exists("VAT Return Settings", company):
				helpers.make_settings(
					company,
					[(IST_YEAR, "monthly", 1)],
					street="Hauptstraße 1",
					postal_code="80331",
					city="München",
				)
			if not frappe.db.exists(MAPPING, company):
				helpers.make_mapping(company)
			for year in (IST_YEAR, YEAR):
				helpers.ensure_fiscal_year(company, f"{year}-01-01")
		frappe.cache.delete_value("fiscal_years")

	def setUp(self):
		frappe.db.savepoint("ist_change_test")
		self.addCleanup(frappe.db.rollback, save_point="ist_change_test")
		self.enterContext(self.freeze_time(TODAY))

	def after_ist(self) -> None:
		self.enterContext(helpers.ist_year(COMPANY, IST_YEAR))

	def invoice(self, name: str, day: str, tax_account: str = "1766") -> None:
		helpers.post_ist_sales_invoice(
			COMPANY, self.accounts, name, CUSTOMER, day, [("8400", "1000", tax_account, "190")]
		)

	def payment(self, name: str, day: str, invoice: str, *moved: str) -> None:
		helpers.post_ist_payment_entry(
			COMPANY,
			self.accounts,
			name,
			CUSTOMER,
			day,
			[(invoice, "1190")],
			[(invoice, "1766", "1776", tax) for tax in moved],
		)

	def calculated(self, year: int, month: int, company: str = COMPANY, **fields):
		doc = frappe.get_doc(
			{
				"doctype": RETURN,
				"company": company,
				"year": year,
				"rhythm": "monthly",
				"period_index": month,
				**fields,
			}
		).insert()
		doc.calculate()
		doc.reload()
		return doc

	def load_defaults(self, taxation: Taxation) -> None:
		mapping = frappe.get_doc(MAPPING, COMPANY)
		mapping.load_defaults(taxation=taxation.value)
		mapping.save()
		self.assertEqual(mapping.taxation, taxation.value)

	def amounts(self, doc) -> dict[str, Decimal]:
		return {row.kennzahl: money(row.final) for row in doc.kennzahlen if money(row.final)}

	def assert_nothing_held(self, doc) -> None:
		"""No case and no deviation; the return of a year whose forms are provisional is never ready."""
		self.assertEqual((self.codes(doc, IST_CASE), list(doc.deviations), list(doc.unmapped)), ([], [], []))

	def codes(self, doc, code: str) -> list[str]:
		return [row.text for row in doc.hints if row.code == code]

	def test_a_payment_of_an_invoice_of_the_year_bei_ist_is_reported_under_soll(self):
		"""Of December bei Ist, paid in February under Soll: its tax falls due with the payment, beside an invoice of
		February that is reported as issued and adds nothing when it is paid in March."""
		self.after_ist()
		self.invoice("RE-IW-1", f"{IST_YEAR}-12-10")
		self.invoice("RE-IW-2", f"{YEAR}-02-10", "1776")
		self.payment("ZE-IW-1", f"{YEAR}-02-20", "RE-IW-1", "190")
		self.payment("ZE-IW-2", f"{YEAR}-03-05", "RE-IW-2")
		february = self.calculated(YEAR, 2)
		self.assertEqual(self.amounts(february)["81"], Decimal("2000.00"))
		self.assert_nothing_held(february)
		march = self.calculated(YEAR, 3)
		self.assertNotIn("81", self.amounts(march))
		self.assert_nothing_held(march)

	def test_a_payment_that_leaves_the_tax_not_yet_due_holds_the_return(self):
		self.after_ist()
		self.invoice("RE-IW-1", f"{IST_YEAR}-12-10")
		self.payment("ZE-IW-1", f"{YEAR}-02-20", "RE-IW-1")
		doc = self.calculated(YEAR, 2)
		self.assertEqual((doc.ready, doc.status), (0, "Berechnet"))
		(text,) = self.codes(doc, IST_CASE)
		self.assertIn("Fall 28, Rechnung aus einem Jahr mit Ist", text)

	def test_a_move_for_an_invoice_of_the_year_under_soll_holds_the_return(self):
		"""The invoice of February kept the tax template of the year bei Ist: its turnover is reported with the invoice,
		and the payment that moves its tax would report it again."""
		self.after_ist()
		self.invoice("RE-IW-3", f"{YEAR}-02-10")
		self.payment("ZE-IW-3", f"{YEAR}-03-05", "RE-IW-3", "190")
		doc = self.calculated(YEAR, 3)
		self.assertEqual((doc.ready, doc.status), (0, "Berechnet"))
		(text,) = self.codes(doc, IST_CASE)
		self.assertIn("Fall 6, Rechnung aus einem Jahr mit Soll", text)
		self.assertIn("RE-IW-3", text)

	def test_a_company_under_soll_alone_reads_no_payment(self):
		"""It needs no function for the tax of a payment of ERP-Germany and is computed as before Steuerbote knew Ist, also
		where its regime names no row for the year compared."""
		helpers.post_ist_sales_invoice(
			SOLL_COMPANY, self.soll, "RE-NS-1", CUSTOMER, f"{IST_YEAR}-02-10", [("8400", "500", "1776", "95")]
		)
		frappe.db.delete(
			helpers.REGIME_ROW,
			{"parent": SOLL_COMPANY, "from_date": ["<", f"{YEAR}-01-01"]},
		)
		frappe.clear_document_cache("Company", SOLL_COMPANY)
		refused = AssertionError("read under Soll")
		with (
			patch.object(vat_return.vat_share, "tax_of_payment", side_effect=refused),
			patch.object(vat_return.invoices, "load_receipts", side_effect=refused),
		):
			doc = self.calculated(YEAR, 2, SOLL_COMPANY)
		self.assert_nothing_held(doc)
		row = next(row for row in doc.comparison if row.kennzahl == "81")
		self.assertEqual(money(row.previous_year), Decimal("500.00"))
		self.assertEqual(self.codes(doc, OTHER_TAXATION), [])

	def test_a_late_booking_of_a_year_without_a_row_is_compared_under_soll(self):
		"""The regime of the company starts in January; its December was filed before, and an invoice booked for it since
		changes Kz 81."""
		december = self.calculated(IST_YEAR, 12, SOLL_COMPANY)
		december.mark_filed_outside(filed_via="mein_elster")
		helpers.post_ist_sales_invoice(
			SOLL_COMPANY, self.soll, "RE-NS-1", CUSTOMER, f"{IST_YEAR}-12-10", [("8400", "500", "1776", "95")]
		)
		frappe.db.delete(helpers.REGIME_ROW, {"parent": SOLL_COMPANY, "from_date": ["<", f"{YEAR}-01-01"]})
		frappe.clear_document_cache("Company", SOLL_COMPANY)
		january = self.calculated(YEAR, 1, SOLL_COMPANY)
		self.assertIn("Changed since Filing", [row.kind for row in january.late_changes])
		self.assertNotIn("Not Compared", [row.kind for row in january.late_changes])

	def test_an_open_return_of_the_year_before_is_filed_after_the_mapping_changed(self):
		"""December bei Ist is calculated, then the mapping becomes one for Soll: the return keeps the Kennzahlen of its
		own taxation and is filed; calculated again it is refused."""
		self.after_ist()
		self.load_defaults(Taxation.IST)
		self.invoice("RE-IW-1", f"{IST_YEAR}-12-10")
		self.payment("ZE-IW-1", f"{IST_YEAR}-12-20", "RE-IW-1", "190")
		december = self.calculated(IST_YEAR, 12)
		self.assertEqual((december.taxation, december.status), ("Ist", "Bereit"))
		self.load_defaults(Taxation.SOLL)
		december = frappe.get_doc(RETURN, december.name)
		self.assertTrue(december.make_import_file())
		december.mark_filed_outside(filed_via="mein_elster")
		december.reload()
		self.assertEqual((december.status, self.amounts(december)["81"]), ("Abgegeben", Decimal("1000.00")))

		january = self.calculated(YEAR, 1)
		(text,) = self.codes(january, OTHER_TAXATION)
		self.assertIn("andere Besteuerung", text)
		notices = [row for row in january.late_changes if row.kind == "Not Compared"]
		self.assertEqual([row.period_label for row in notices], [december.period_label])
		self.assertIn(str(IST_YEAR), notices[0].message)
		self.assertFalse(notices[0].get("needs_correction"))
		self.assertEqual([row["kind"] for row in december.changes_since_filing()], ["Not Compared"])

	def test_the_setup_reads_the_tax_of_a_year_bei_ist_from_its_payments(self):
		self.after_ist()
		self.load_defaults(Taxation.IST)
		self.invoice("RE-IW-1", f"{IST_YEAR}-02-10")
		self.invoice("RE-IW-2", f"{IST_YEAR}-02-10")
		self.payment("ZE-IW-1", f"{IST_YEAR}-03-05", "RE-IW-1", "190")
		self.assertEqual(setup.previous_year_tax(COMPANY, IST_YEAR), (Decimal("190.00"), None))
		self.payment("ZE-IW-2", f"{IST_YEAR}-03-05", "RE-IW-2")
		tax, note = setup.previous_year_tax(COMPANY, IST_YEAR)
		self.assertEqual((tax, note.template), (None, setup.NOT_READY))

	def test_the_setup_proposes_no_rhythm_from_a_mapping_of_another_taxation(self):
		self.enterContext(helpers.ist_year(COMPANY, IST_YEAR))
		tax, note = setup.previous_year_tax(COMPANY, IST_YEAR)
		self.assertEqual((tax, note.template, note.values), (None, setup.OTHER_TAXATION, (IST_YEAR,)))

	def test_the_days_bei_ist_before_a_year(self):
		self.assertFalse(company_identity.was_taxed_by_receipt(COMPANY, YEAR))
		self.after_ist()
		self.assertFalse(company_identity.was_taxed_by_receipt(COMPANY, IST_YEAR))
		self.assertTrue(company_identity.was_taxed_by_receipt(COMPANY, YEAR))
