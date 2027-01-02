"""The Umsatzsteuererklärung of a year bei Ist-Versteuerung (a year made Ist by helpers.ist_year) on the Frappe test
site: Kz 133 states the vereinnahmten Entgelte (form USt 2 A 2026, line 21), the lines of the year take the Entgelte
received as the filed Voranmeldungen did, line 125 is the sum of those Voranmeldungen, the reconciliation leaves no
rest, and the hint SB-UMSATZERLOESE names how the accounts not yet due changed in the year.

A company of SKR03 files quarterly. It invoices 1,000 euros at 19 % in January, paid in February, 2,000 euros at 19 %
in April, paid in June, 500 euros at 7 % in May, paid in August, and 300 euros at 19 % in December, still open at the
end of the year; each payment moves the tax of its invoice from the account not yet due to the due one. It files each
Voranmeldung in Mein ELSTER. The company, its customer and every amount are invented.
"""

from decimal import Decimal
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import flt
from lxml import etree

from steuerbote.steuerbote import company_identity
from steuerbote.tests import helpers
from steuerbote.ustva import LATEST_YEAR, Taxation

IGNORE_TEST_RECORD_DEPENDENCIES = ["Account", "Annual VAT Return", "Company", "DocType", "VAT Return"]

DOCTYPE = "Annual VAT Return"
COMPANY = "Steuerbote Test Ist-Jahreserklärung GmbH"
ABBR = "STIJ"
CUSTOMER = "Steuerbote Ist-Jahreserklärung Kunde"
YEAR = 2026
MEIN_ELSTER = "mein_elster"
ANNUAL_ACCOUNTS = "JA-STIJ-2026"
# The legal form and the address for tax returns of the company in the fields of ERP-Germany.
IDENTITY = {
	"legal_form": "GmbH",
	"filing_street": "Musterweg",
	"filing_house_number": "12",
	"filing_postal_code": "80331",
	"filing_town": "München",
	"filing_country": "Germany",
}
# Kz 133, „Die Steuer wurde berechnet nach“ (form USt 2 A 2026, line 21).
KZ_133 = "E3002203"
SALES_19, TAX_19 = "E3003303", "E3003304"
SALES_7, TAX_7 = "E3004401", "E3004402"


def money(value) -> Decimal:
	return Decimal(str(flt(value, 2))).quantize(Decimal("0.01"))


def kz_133(document: str) -> str:
	(element,) = (
		element
		for element in etree.fromstring(document.encode()).iter()
		if etree.QName(element).localname == KZ_133
	)
	return element.text


class TestIstYear(IntegrationTestCase):
	"""One class, so that the ledger and the Voranmeldungen of the year are made once; each test removes its returns."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.accounts = a = helpers.make_ist_company(COMPANY, ABBR)
		if not frappe.db.exists("Customer", CUSTOMER):
			helpers.make_customer(CUSTOMER, "Germany")
		helpers.ensure_fiscal_year(COMPANY, f"{YEAR}-06-30")
		frappe.cache.delete_value("fiscal_years")
		if not frappe.db.exists("VAT Return Settings", COMPANY):
			helpers.make_settings(
				COMPANY,
				[(YEAR, "quarterly", 1)],
				filer_name=COMPANY,
				street="Musterweg 12",
				postal_code="80331",
				city="München",
				comparison_threshold_amount=10,
			)
		if not frappe.db.exists("VAT Return Mapping", COMPANY):
			with helpers.ist_year(COMPANY, LATEST_YEAR):
				helpers.make_mapping(COMPANY)
		if not frappe.db.exists("Annual Filing Settings", COMPANY):
			helpers.set_identity(COMPANY, **IDENTITY)
			frappe.get_doc({"doctype": "Annual Filing Settings", "company": COMPANY}).insert(
				ignore_permissions=True
			)

		def invoice(name: str, day: str, revenue: str, net: str, not_due: str, tax: str) -> None:
			helpers.post_ist_sales_invoice(COMPANY, a, name, CUSTOMER, day, [(revenue, net, not_due, tax)])

		def payment(
			name: str, day: str, invoice: str, amount: str, not_due: str, due: str, moved: str
		) -> None:
			helpers.post_ist_payment_entry(
				COMPANY, a, name, CUSTOMER, day, [(invoice, amount)], [(invoice, not_due, due, moved)]
			)

		with helpers.ist_year(COMPANY, YEAR):
			invoice("RE-IJ-1", f"{YEAR}-01-12", "8400", "1000", "1766", "190")
			payment("ZE-IJ-1", f"{YEAR}-02-05", "RE-IJ-1", "1190", "1766", "1776", "190")
			cls.file_quarter(1)
			invoice("RE-IJ-2", f"{YEAR}-04-10", "8400", "2000", "1766", "380")
			invoice("RE-IJ-3", f"{YEAR}-05-04", "8300", "500", "1761", "35")
			payment("ZE-IJ-2", f"{YEAR}-06-10", "RE-IJ-2", "2380", "1766", "1776", "380")
			cls.file_quarter(2)
			payment("ZE-IJ-3", f"{YEAR}-08-03", "RE-IJ-3", "535", "1761", "1771", "35")
			cls.file_quarter(3)
			invoice("RE-IJ-4", f"{YEAR}-12-15", "8400", "300", "1766", "57")
			cls.file_quarter(4)

	@classmethod
	def file_quarter(cls, index: int) -> None:
		doc = frappe.get_doc(
			{
				"doctype": "VAT Return",
				"company": COMPANY,
				"year": YEAR,
				"rhythm": "quarterly",
				"period_index": index,
				"remarks": "Erfunden: abgegeben in Mein ELSTER.",
			}
		).insert()
		doc.calculate()
		doc.reload()
		doc.mark_filed_outside(filed_via=MEIN_ELSTER)

	def setUp(self):
		super().setUp()
		self.addCleanup(self.discard_returns)
		self.enterContext(helpers.ist_year(COMPANY, YEAR))

	def discard_returns(self):
		for name in frappe.get_all(DOCTYPE, filters={"company": COMPANY}, pluck="name"):
			frappe.db.set_value(DOCTYPE, name, "docstatus", 2, update_modified=False)
			frappe.delete_doc(DOCTYPE, name, force=True, ignore_permissions=True)
		frappe.db.delete("Annual Accounts", {"name": ANNUAL_ACCOUNTS})

	def calculated(self):
		doc = frappe.get_doc({"doctype": DOCTYPE, "company": COMPANY, "year": YEAR}).insert()
		doc.calculate()
		doc.reload()
		return doc

	def test_kz_133_states_the_vereinnahmten_entgelte_for_a_year_bei_ist_and_the_vereinbarten_else(self):
		"""„Die Steuer wurde berechnet nach 2 = vereinnahmten Entgelten (§ 20 UStG)“ for the year the settings make Ist,
		1 = vereinbarten Entgelten for a year under Soll (form USt 2 A 2026, line 21; test_bridge for Soll). Kz 133 is
		the taxation the lines were computed under, which Berechnen keeps on the return: settings that tax the year
		otherwise since then do not change it, they hold the return until Berechnen runs again."""
		doc = self.calculated()
		self.assertEqual(doc.taxation, "Ist")
		self.assertEqual(kz_133(doc.nutzdaten("00000")), "2")
		with patch.object(company_identity, "year_taxation", lambda _company, _year: Taxation.SOLL):
			self.assertEqual(kz_133(frappe.get_doc(DOCTYPE, doc.name).nutzdaten("00000")), "2")

	def test_berechnen_refuses_a_mapping_for_another_taxation_than_that_of_the_year(self):
		"""A company with a mapping for Ist, such as the defaults of its latest year give it, and a year 2026 under Soll:
		Berechnen of the Umsatzsteuererklärung 2026 refuses the mapping as the Voranmeldung does
		(vat_return.require_mapping_of_the_taxation), instead of failing in the core."""
		doc = frappe.get_doc({"doctype": DOCTYPE, "company": COMPANY, "year": YEAR}).insert()
		with (
			patch.object(company_identity, "year_taxation", lambda _company, _year: Taxation.SOLL),
			self.assertRaises(frappe.ValidationError) as raised,
		):
			doc.calculate()
		self.assertIn(
			f"The VAT Return Mapping of {COMPANY} is for the taxation Ist, but the tax regime of the company taxes {YEAR} as "
			"Soll",
			str(raised.exception),
		)

	def test_a_year_the_tax_regime_does_not_settle_is_neither_calculated_nor_filed(self):
		"""Without a row for the year, or with one that ends within it, no acknowledgement and no remark lets the return
		go: whether the Entgelte agreed or received count is not known (§ 16 Abs. 1 Satz 1, § 20 UStG)."""
		doc = self.calculated()
		self.assertEqual((doc.status, doc.ready), ("Bereit", 1))
		row = frappe.db.get_value("Company Tax Regime", {"parent": COMPANY, "from_date": f"{YEAR}-01-01"})
		self.addCleanup(frappe.db.set_value, "Company Tax Regime", row, "to_date", f"{YEAR}-12-31")
		self.addCleanup(frappe.db.set_value, "Company Tax Regime", row, "from_date", f"{YEAR}-01-01")
		for first, last in ((f"{YEAR}-01-01", f"{YEAR}-06-30"), ("1999-01-01", "1999-12-31")):
			frappe.db.set_value("Company Tax Regime", row, {"from_date": first, "to_date": last})
			stored = frappe.get_doc(DOCTYPE, doc.name)
			for check in (
				stored.check_fit_for_filing,
				stored.check_transmittable,
				stored.require_fit_for_export,
			):
				with (
					self.subTest(first=first, check=check.__name__),
					self.assertRaises(company_identity.TaxationUnsettled),
				):
					check()
		with self.assertRaises(company_identity.TaxationUnsettled):
			doc.calculate()

	def test_a_return_whose_year_is_taxed_otherwise_since_berechnen_is_neither_filed_nor_sent(self):
		"""Calculated bei Ist, then the settings tax the year as Soll: the return is not filed, sent, checked through
		ERiC or made into a file, whether the mapping still is for Ist or was changed to Soll as well, until Berechnen
		computes its lines under the taxation of the year."""
		doc = self.calculated()
		self.assertEqual((doc.status, doc.ready), ("Bereit", 1))
		mapping_taxation = frappe.db.get_value("VAT Return Mapping", COMPANY, "taxation")
		self.addCleanup(frappe.db.set_value, "VAT Return Mapping", COMPANY, "taxation", mapping_taxation)
		with patch.object(company_identity, "year_taxation", lambda _company, _year: Taxation.SOLL):
			for mapping in ("Ist", "Soll"):
				frappe.db.set_value("VAT Return Mapping", COMPANY, "taxation", mapping)
				stored = frappe.get_doc(DOCTYPE, doc.name)
				for check in (
					stored.check_fit_for_filing,
					stored.check_transmittable,
					stored.check_can_be_sent,
					stored.require_fit_for_export,
				):
					with (
						self.subTest(mapping=mapping, check=check.__name__),
						self.assertRaises(frappe.ValidationError),
					):
						check()

	def test_a_return_of_the_year_bei_ist_goes_after_the_mapping_changed(self):
		"""After a change to Soll from the next year on the mapping is for Soll; the lines of the year stay those of Ist."""
		doc = self.calculated()
		self.addCleanup(frappe.db.set_value, "VAT Return Mapping", COMPANY, "taxation", "Ist")
		frappe.db.set_value("VAT Return Mapping", COMPANY, "taxation", "Soll")
		stored = frappe.get_doc(DOCTYPE, doc.name)
		stored.check_fit_for_filing()
		stored.check_transmittable()

	def test_a_payment_cancelled_in_the_year_is_no_case_of_the_year(self):
		"""Received in September, cancelled in November after the Voranmeldung of its quarter: a case of the
		Voranmeldungen (15), but nothing of it is left in the year."""
		frappe.db.savepoint("ist_year_cancelled")
		self.addCleanup(frappe.db.rollback, save_point="ist_year_cancelled")
		helpers.post_ist_payment_entry(
			COMPANY,
			self.accounts,
			"ZE-IJ-6",
			CUSTOMER,
			f"{YEAR}-09-20",
			[("RE-IJ-4", "357")],
			[("RE-IJ-4", "1766", "1776", "57")],
		)
		helpers.cancel_ist_payment("ZE-IJ-6", f"{YEAR}-11-20", immutable=False)
		doc = self.calculated()
		self.assertEqual([row.text for row in doc.findings if row.code == "SB-IST-FALL"], [])
		self.assertEqual((doc.status, doc.ready), ("Bereit", 1))

	def test_the_lines_of_the_year_take_the_entgelte_received_and_the_return_is_ready(self):
		doc = self.calculated()
		self.assertEqual(
			{row.feldkennung: (money(row.form_amount), money(row.ledger_amount)) for row in doc.lines},
			{
				SALES_19: (money(3000), money(3000)),
				TAX_19: (money(570), money(570)),
				SALES_7: (money(500), money(500)),
				TAX_7: (money(35), money(35)),
			},
		)
		self.assertEqual([row.code for row in doc.findings if row.blocking], [])
		self.assertEqual((doc.status, doc.ready), ("Bereit", 1))

	def test_a_case_bei_ist_of_the_year_holds_the_return_with_its_voucher(self):
		"""A payment of November that names no invoice, booked after every Voranmeldung of the year was filed, is case 1
		of the run over the year: it holds the Umsatzsteuererklärung as it holds a Voranmeldung, and the findings name
		it with its voucher."""
		frappe.db.savepoint("ist_year_case")
		self.addCleanup(frappe.db.rollback, save_point="ist_year_case")
		helpers.post_ist_payment_entry(
			COMPANY, self.accounts, "ZE-IJ-5", CUSTOMER, f"{YEAR}-11-20", [], unallocated="500"
		)
		doc = self.calculated()
		found = [row for row in doc.findings if row.code == "SB-IST-FALL"]
		self.assertEqual([(row.severity, row.blocking) for row in found], [("Fehler", 1)])
		self.assertIn("Fall 1, Anzahlung vor der Rechnung", found[0].text)
		self.assertIn("Payment Entry ZE-IJ-5", found[0].text)
		self.assertEqual((doc.status, doc.ready), ("Berechnet", 0))

	def test_line_125_is_the_sum_of_the_voranmeldungen_bei_ist(self):
		doc = self.calculated()
		self.assertEqual(
			[
				money(doc.get(field))
				for field in ("soll_voranmeldungen", "sondervorauszahlung", "soll_computed")
			],
			[money(605), money(0), money(605)],
		)
		self.assertEqual(
			[money(doc.get(field)) for field in ("vorauszahlungssoll", "kz816", "kz820")],
			[money(605), money(605), money(0)],
		)

	def test_the_reconciliation_with_the_voranmeldungen_bei_ist_leaves_no_rest(self):
		doc = self.calculated()
		self.assertEqual(
			[(row.period_code, row.due, row.cause) for row in doc.periods],
			[(code, 1, "No Difference") for code in ("41", "42", "43", "44")],
		)
		rows = {row.kennzahl: row for row in doc.reconciliation}
		self.assertEqual(list(rows), ["81", "86", "820"])
		self.assertEqual(
			[money(rows["81"].get(field)) for field in ("filed", "annual", "late", "rest")],
			[money(3000), money(3000), money(0), money(0)],
		)
		self.assertEqual(
			[money(rows["86"].get(field)) for field in ("filed", "annual", "late", "rest")],
			[money(500), money(500), money(0), money(0)],
		)
		self.assertEqual([money(row.rest) for row in doc.reconciliation], [money(0)] * 3)

	def test_the_hint_on_the_umsatzerloese_names_the_change_of_the_accounts_not_yet_due(self):
		"""The Umsatzerlöse count the invoice of December, the return its Entgelt only once it is paid: the tax of
		57 euros on 1766 at the end of the year, none at its start, is the part of the difference the hint names."""
		helpers.insert_record(
			"Annual Accounts",
			name=ANNUAL_ACCOUNTS,
			company=COMPANY,
			year=YEAR,
			docstatus=1,
			status="Festgestellt",
			umsatzerloese=3800,
		)
		(hint,) = (row for row in self.calculated().findings if row.code == "SB-UMSATZERLOESE")
		self.assertEqual((hint.blocking, hint.severity), (0, "Hinweis"))
		self.assertEqual(
			hint.text,
			f"The Umsatzerlöse of the festgestellter Jahresabschluss {ANNUAL_ACCOUNTS} are 3800.00 euros, the "
			"Bemessungsgrundlagen of the Lieferungen und sonstigen Leistungen of the return 3500.00 euros (lines 24, 27): "
			"a difference of 300.00 euros, more than a euro a line and the tolerance of 10.00 euros. Sales of fixed "
			"assets, Anzahlungen and Erlöse that no line of the return takes explain such a difference; check it. Bei "
			"Ist-Versteuerung the tax on the accounts not yet due 1766, 1761 changed in the year by 57.00 euros: it is "
			"the tax of invoices not yet paid, whose Entgelte are among the Umsatzerlöse but enter the return only with "
			"their payment.",
		)
