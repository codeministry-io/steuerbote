"""The ledger of the Voranmeldung by Voranmeldungszeitraum: the bookings of steuerbote.ledger with the date of the
supply of a Sales Invoice, and their places by the VAT Return Settings and the filings (steuerbote.vat_periods)."""

from datetime import date, datetime

import frappe
from frappe.tests import IntegrationTestCase

from steuerbote.ledger import load_bookings, load_lines
from steuerbote.patches import set_the_assignment_to_the_voranmeldungszeitraum as patch
from steuerbote.steuerbote.doctype.vat_return.vat_return import mapping_for, payments_received
from steuerbote.tests.helpers import (
	cancel_voucher,
	ensure_fiscal_year,
	ist_year,
	make_account,
	make_company,
	make_customer,
	make_ist_company,
	make_mapping,
	make_settings,
	post_ist_payment_entry,
	post_ist_sales_invoice,
	post_journal_entry,
	post_ledger,
)
from steuerbote.tests.late_documents import ACCOUNTS, delivery_note, filed_return, sales_invoice, set_rule
from steuerbote.ustva import LedgerLine, Period
from steuerbote.ustva.assignment import PeriodBasis
from steuerbote.ustva.kennzahlen import LATEST_YEAR
from steuerbote.vat_periods import VatLedger, accounts_by_invoice_date, filings

COMPANY = "Steuerbote Test Leistungsdatum GmbH"
JULY = Period.month(2026, 7)
AUGUST = Period.month(2026, 8)
SEPTEMBER = Period.month(2026, 9)
NOVEMBER = Period.month(2026, 11)
DECEMBER = Period.month(2026, 12)
# Without „Unveränderliches Hauptbuch aktivieren“ the reversal keeps the date of the voucher; with it, it is posted on
# the day of the cancellation.
LEDGERS = {"without the immutable ledger": None, "with the immutable ledger": "2026-09-04"}


class VatPeriodsTest(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_company(COMPANY, "STLD")
		cls.account = {
			number: make_account(COMPANY, number, name, root_type)
			for number, (name, root_type) in ACCOUNTS.items()
		}
		make_settings(COMPANY, [(2026, "monthly", 1)])
		make_mapping(COMPANY)

	def setUp(self):
		frappe.db.savepoint("vat_periods_test")
		self.addCleanup(frappe.db.rollback, save_point="vat_periods_test")

	def invoice(self, name: str, posting: str, booked: str, **fields) -> str:
		return sales_invoice(COMPANY, self.account, name, posting, booked, **fields)

	def file(self, period: Period, at: str) -> None:
		filed_return(COMPANY, period, at)

	def set_rule(self, basis: str = "By Service Date", late: str = "Corrected Return") -> None:
		set_rule(COMPANY, basis, late)

	def vouchers(self, lines: list[LedgerLine]) -> list[str]:
		return sorted({line.voucher for line in lines})

	def test_new_settings_take_the_legal_rule_and_the_corrected_return(self):
		settings = frappe.get_doc("VAT Return Settings", COMPANY)
		self.assertEqual(
			(settings.period_basis, settings.late_documents), ("By Service Date", "Corrected Return")
		)

	def test_the_patch_gives_settings_without_a_rule_the_defaults_and_keeps_a_choice(self):
		frappe.db.set_value(
			"VAT Return Settings", COMPANY, {"period_basis": "", "late_documents": "Current Period"}
		)
		patch.execute()
		self.assertEqual(
			frappe.db.get_value("VAT Return Settings", COMPANY, ["period_basis", "late_documents"]),
			("By Service Date", "Current Period"),
		)

	def test_the_bookings_of_a_sales_invoice_carry_the_end_of_its_billing_period(self):
		voucher = self.invoice(
			"SINV-LD-0001", "2026-08-03", "2026-08-03 09:00:00", from_date="2026-07-01", to_date="2026-07-31"
		)
		bookings = [
			b for b in load_bookings(COMPANY, "2026-07-01", "2026-07-31", True) if b.voucher == voucher
		]
		self.assertEqual(len(bookings), 3)
		self.assertEqual({b.service_date for b in bookings}, {date(2026, 7, 31)})
		self.assertEqual({b.posting_date for b in bookings}, {date(2026, 8, 3)})
		self.assertEqual({b.booked_at for b in bookings}, {datetime(2026, 8, 3, 9)})

	def test_by_posting_date_an_invoice_of_a_later_month_is_not_read_for_the_month_of_its_supply(self):
		voucher = self.invoice("SINV-LD-0002", "2026-08-03", "2026-08-03 09:00:00", to_date="2026-07-31")
		self.assertNotIn(
			voucher, {b.voucher for b in load_bookings(COMPANY, "2026-07-01", "2026-07-31", False)}
		)

	def test_a_delivery_note_dates_the_supply_of_an_invoice_without_a_billing_period(self):
		voucher = self.invoice("SINV-LD-0003", "2026-08-05", "2026-08-05 09:00:00")
		delivery_note(COMPANY, "DN-LD-0003", "2026-07-30", "SINV-LD-0003")
		ledger = VatLedger(COMPANY, date(2026, 1, 1), date(2026, 12, 31))
		self.assertIn(voucher, self.vouchers(ledger.lines(JULY)))
		self.assertNotIn(voucher, self.vouchers(ledger.lines(AUGUST)))

	def test_by_service_date_the_month_of_the_supply_reports_the_invoice(self):
		voucher = self.invoice("SINV-LD-0004", "2026-09-20", "2026-09-20 09:00:00", to_date="2026-07-31")
		ledger = VatLedger.for_period(COMPANY, SEPTEMBER)
		self.assertIn(voucher, self.vouchers(ledger.lines(JULY)))
		self.assertNotIn(voucher, self.vouchers(ledger.lines(SEPTEMBER)))
		self.assertEqual(ledger.posting_dates(JULY)[voucher], date(2026, 9, 20))

	def test_by_posting_date_the_month_of_the_posting_reports_it(self):
		self.set_rule("By Posting Date")
		voucher = self.invoice("SINV-LD-0005", "2026-09-20", "2026-09-20 09:00:00", to_date="2026-07-31")
		ledger = VatLedger.for_period(COMPANY, SEPTEMBER)
		self.assertIs(ledger.basis, PeriodBasis.POSTING_DATE)
		self.assertIn(voucher, self.vouchers(ledger.lines(SEPTEMBER)))
		self.assertNotIn(voucher, self.vouchers(ledger.lines(JULY)))

	def test_a_credit_note_counts_when_it_is_issued(self):
		voucher = self.invoice(
			"SINV-LD-0006",
			"2026-09-20",
			"2026-09-20 09:00:00",
			net="-100.00",
			tax="-19.00",
			to_date="2026-07-31",
			is_return=1,
		)
		ledger = VatLedger.for_period(COMPANY, SEPTEMBER)
		self.assertIn(voucher, self.vouchers(ledger.lines(SEPTEMBER)))

	def test_an_intra_community_delivery_keeps_the_date_of_its_invoice(self):
		self.assertIn("8125", accounts_by_invoice_date(COMPANY))
		voucher = self.invoice(
			"SINV-LD-0007",
			"2026-08-03",
			"2026-08-03 09:00:00",
			tax="0",
			to_date="2026-07-31",
			revenue="8125",
		)
		ledger = VatLedger.for_period(COMPANY, AUGUST)

		def revenue_of(period: Period) -> list[str]:
			return [line.voucher for line in ledger.lines(period) if line.account_number == "8125"]

		self.assertEqual(revenue_of(AUGUST), [voucher])
		self.assertEqual(revenue_of(JULY), [])

	def test_a_journal_entry_counts_on_its_posting_date(self):
		a = self.account
		ensure_fiscal_year(COMPANY, "2026-08-31")
		entry = post_journal_entry(
			COMPANY, "2026-08-31", [(a["1200"], 119, 0), (a["8400"], 0, 100), (a["1776"], 0, 19)]
		)
		ledger = VatLedger.for_period(COMPANY, AUGUST)
		self.assertIn(f"Journal Entry:{entry.name}", self.vouchers(ledger.lines(AUGUST)))

	def test_a_year_is_the_sum_of_its_months(self):
		self.invoice("SINV-LD-0008", "2026-09-20", "2026-09-20 09:00:00", to_date="2026-07-31")
		self.invoice("SINV-LD-0009", "2026-07-20", "2026-07-20 09:00:00")
		ledger = VatLedger.for_year(COMPANY, 2026)
		months = [line for month in range(1, 13) for line in ledger.lines(Period.month(2026, month))]
		self.assertCountEqual(ledger.lines_between(date(2026, 1, 1), date(2026, 12, 31)), months)

	def test_a_filing_is_recorded_with_its_first_and_latest_time(self):
		self.file(JULY, "2026-08-10 12:00:00")
		(filing,) = filings(COMPANY, [2026])
		self.assertEqual(filing.period, JULY)
		self.assertEqual(
			(filing.first, filing.latest), (datetime(2026, 8, 10, 12), datetime(2026, 8, 10, 12))
		)

	def test_an_invoice_booked_after_the_filing_of_its_month_needs_a_corrected_return(self):
		self.file(JULY, "2026-08-10 12:00:00")
		voucher = self.invoice("SINV-LD-0010", "2026-09-20", "2026-09-20 09:00:00", to_date="2026-07-31")
		ledger = VatLedger.for_period(COMPANY, SEPTEMBER)
		(late,) = [placement for placement in ledger.late() if placement.booking.voucher == voucher]
		self.assertEqual((late.tax_period, late.period), (JULY, JULY))
		self.assertTrue(late.needs_correction)
		self.assertIn(voucher, self.vouchers(ledger.lines(JULY)))
		self.assertEqual(ledger.filed_before(SEPTEMBER), [JULY])

	def test_in_the_current_period_it_goes_to_the_month_open_when_it_was_booked(self):
		self.set_rule(late="Current Period")
		self.file(JULY, "2026-08-10 12:00:00")
		voucher = self.invoice("SINV-LD-0011", "2026-09-20", "2026-09-20 09:00:00", to_date="2026-07-31")
		ledger = VatLedger.for_period(COMPANY, SEPTEMBER)
		self.assertIn(voucher, self.vouchers(ledger.lines(AUGUST)))
		self.assertNotIn(voucher, self.vouchers(ledger.lines(JULY)))

	def test_load_lines_still_reads_by_posting_date(self):
		voucher = self.invoice("SINV-LD-0012", "2026-08-03", "2026-08-03 09:00:00", to_date="2026-07-31")
		self.assertIn(voucher, self.vouchers(load_lines(COMPANY, "2026-08-01", "2026-08-31")))

	def balances(self, lines: list[LedgerLine], voucher: str) -> dict[str, object]:
		found: dict[str, object] = {}
		for line in lines:
			if line.voucher == voucher:
				found[line.account_number] = found.get(line.account_number, 0) + line.debit - line.credit
		return found

	def test_a_voucher_cancelled_before_its_month_is_filed_is_reported_nowhere(self):
		for index, (ledger_kind, immutable_on) in enumerate(LEDGERS.items()):
			with self.subTest(ledger=ledger_kind):
				voucher = self.invoice(f"SINV-LD-002{index}", "2026-07-10", "2026-07-10 09:00:00")
				cancel_voucher("Sales Invoice", f"SINV-LD-002{index}", immutable_on, "2026-09-04 10:00:00")
				ledger = VatLedger.for_period(COMPANY, SEPTEMBER)
				self.assertEqual(self.balances(ledger.lines(JULY), voucher), {})
				self.assertEqual(self.balances(ledger.lines(SEPTEMBER), voucher), {})
				self.assertEqual(ledger.late(), [])

	def test_a_cancellation_reads_as_one_whatever_the_ledger_flags(self):
		for index, (ledger_kind, immutable_on) in enumerate(LEDGERS.items()):
			with self.subTest(ledger=ledger_kind):
				name = f"SINV-LD-003{index}"
				self.invoice(name, "2026-07-10", "2026-07-10 09:00:00")
				cancel_voucher("Sales Invoice", name, immutable_on, "2026-09-04 10:00:00")
				bookings = [
					booking
					for booking in load_bookings(COMPANY, "2026-07-01", "2026-07-31", by_service_date=True)
					if booking.voucher == f"Sales Invoice:{name}"
				]
				self.assertEqual(
					sorted((booking.cancellation, booking.posting_date) for booking in bookings),
					[(False, date(2026, 7, 10))] * 3 + [(True, date(2026, 7, 10))] * 3,
				)
				self.assertEqual(
					{booking.booked_at for booking in bookings if booking.cancellation},
					{datetime(2026, 9, 4, 10)},
				)

	def test_a_cancellation_after_the_filing_of_its_month_needs_a_corrected_return(self):
		self.file(JULY, "2026-08-10 12:00:00")
		for index, (ledger_kind, immutable_on) in enumerate(LEDGERS.items()):
			with self.subTest(ledger=ledger_kind):
				name = f"SINV-LD-004{index}"
				voucher = self.invoice(name, "2026-07-10", "2026-07-10 09:00:00")
				cancel_voucher("Sales Invoice", name, immutable_on, "2026-09-04 10:00:00")
				ledger = VatLedger.for_period(COMPANY, SEPTEMBER)
				(late,) = [placement for placement in ledger.late() if placement.booking.voucher == voucher]
				self.assertTrue(late.booking.cancellation)
				self.assertEqual((late.tax_period, late.period), (JULY, JULY))
				self.assertTrue(late.needs_correction)
				self.assertEqual(self.balances(ledger.lines(SEPTEMBER), voucher), {})

	def test_in_the_current_period_a_cancellation_after_the_filing_goes_to_the_month_open_when_it_was_made(
		self,
	):
		self.set_rule(late="Current Period")
		self.file(JULY, "2026-08-10 12:00:00")
		for index, (ledger_kind, immutable_on) in enumerate(LEDGERS.items()):
			with self.subTest(ledger=ledger_kind):
				name = f"SINV-LD-005{index}"
				voucher = self.invoice(name, "2026-07-10", "2026-07-10 09:00:00")
				cancel_voucher("Sales Invoice", name, immutable_on, "2026-09-04 10:00:00")
				ledger = VatLedger.for_period(COMPANY, SEPTEMBER)
				self.assertEqual(
					self.balances(ledger.lines(AUGUST), voucher),
					{"1400": -1190, "8400": 1000, "1776": 190},
				)
				self.assertEqual(
					self.balances(ledger.lines(JULY), voucher), {"1400": 1190, "8400": -1000, "1776": -190}
				)

	def test_a_voucher_cancelled_before_its_own_date_leaves_the_month_of_the_cancellation_alone(self):
		a = self.account
		post_ledger(
			COMPANY,
			"Journal Entry",
			"JV-LD-0060",
			"2026-12-31",
			[(a["1776"], 95, 0), (a["1200"], 0, 95)],
		)
		cancel_voucher("Journal Entry", "JV-LD-0060", "2026-11-25", "2026-11-25 10:00:00")
		voucher = "Journal Entry:JV-LD-0060"
		self.assertEqual(self.balances(VatLedger.for_period(COMPANY, NOVEMBER).lines(NOVEMBER), voucher), {})
		self.assertEqual(self.balances(VatLedger.for_period(COMPANY, DECEMBER).lines(DECEMBER), voucher), {})


IST_COMPANY = "Steuerbote Test Leistungsdatum Ist GmbH"
IST_CUSTOMER = "Steuerbote Leistungsdatum Ist Kunde"


class IstVatPeriodsTest(IntegrationTestCase):
	"""Bei Ist-Versteuerung the tax of a supply falls due with the payment (§ 13 Abs. 1 Nr. 1 Buchst. b UStG, UStAE
	13.6 Abs. 1 Satz 3), and the Payment Entry moves it from the account not yet due to the due one on its own posting
	date. It has no date of a supply, so it counts in the period of its posting date under both rules of the
	settings, the date of the supply of the invoice it pays left aside; a payment booked after the filing of its
	period is a voucher for a filed period like any other, and one cancelled in its period before the filing leaves no
	line. The company, its customer and every amount are invented."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.accounts = make_ist_company(IST_COMPANY, "STLI")
		if not frappe.db.exists("Customer", IST_CUSTOMER):
			make_customer(IST_CUSTOMER, "Germany")
		if not frappe.db.exists("VAT Return Settings", IST_COMPANY):
			make_settings(IST_COMPANY, [(2026, "monthly", 1)])
		if not frappe.db.exists("VAT Return Mapping", IST_COMPANY):
			with ist_year(IST_COMPANY, LATEST_YEAR):
				make_mapping(IST_COMPANY)
		ensure_fiscal_year(IST_COMPANY, "2026-01-01")
		frappe.cache.delete_value("fiscal_years")

	def setUp(self):
		frappe.db.savepoint("ist_vat_periods_test")
		self.addCleanup(frappe.db.rollback, save_point="ist_vat_periods_test")
		self.enterContext(ist_year(IST_COMPANY, 2026))

	def invoice(self, name: str, posting: str, **fields) -> str:
		return post_ist_sales_invoice(
			IST_COMPANY,
			self.accounts,
			name,
			IST_CUSTOMER,
			posting,
			[("8400", "1000", "1766", "190")],
			**fields,
		)

	def payment(self, name: str, posting: str, invoice: str, booked: str | None = None) -> str:
		"""A Payment Entry of the whole invoice that moves its tax of 190 euros, entered at ``booked`` or now."""
		post_ist_payment_entry(
			IST_COMPANY,
			self.accounts,
			name,
			IST_CUSTOMER,
			posting,
			[(invoice, "1190")],
			[(invoice, "1766", "1776", "190")],
		)
		if booked:
			frappe.db.set_value(
				"GL Entry",
				{"voucher_type": "Payment Entry", "voucher_no": name},
				"creation",
				booked,
				update_modified=False,
			)
		return f"Payment Entry:{name}"

	def balances(self, lines: list[LedgerLine], voucher: str) -> dict[str, object]:
		found: dict[str, object] = {}
		for line in lines:
			if line.voucher == voucher:
				found[line.account_number] = found.get(line.account_number, 0) + line.debit - line.credit
		return found

	def test_a_payment_in_the_month_after_the_supply_counts_in_the_month_of_the_payment(self):
		for index, basis in enumerate(("By Service Date", "By Posting Date")):
			with self.subTest(basis=basis):
				set_rule(IST_COMPANY, basis)
				self.invoice(f"RE-LI-1{index}", "2026-07-20", to_date="2026-07-31")
				voucher = self.payment(f"ZE-LI-1{index}", "2026-08-14", f"RE-LI-1{index}")
				ledger = VatLedger.for_period(IST_COMPANY, AUGUST)
				self.assertEqual(
					self.balances(ledger.lines(AUGUST), voucher),
					{"1200": 1190, "1400": -1190, "1766": 190, "1776": -190},
				)
				self.assertEqual(self.balances(ledger.lines(JULY), voucher), {})

	def test_a_payment_booked_after_the_filing_of_its_month_needs_a_corrected_return(self):
		filed_return(IST_COMPANY, SEPTEMBER, "2026-10-10 12:00:00")
		self.invoice("RE-LI-20", "2026-09-02", to_date="2026-08-31")
		voucher = self.payment("ZE-LI-20", "2026-09-15", "RE-LI-20", booked="2026-10-20 09:00:00")
		ledger = VatLedger.for_period(IST_COMPANY, NOVEMBER)
		(late,) = [placement for placement in ledger.late() if placement.booking.voucher == voucher]
		self.assertEqual((late.tax_period, late.period), (SEPTEMBER, SEPTEMBER))
		self.assertTrue(late.needs_correction)
		self.assertEqual(self.balances(ledger.lines(SEPTEMBER), voucher)["1776"], -190)

	def test_the_payments_received_of_a_month_are_those_whose_move_its_ledger_reports(self):
		"""The reader of the payments received takes a payment in the period whose ledger lines hold its move, so that
		the Verprobung per payment and the cases check every move the Kennzahlen take: a payment booked after the filing
		of its month is read in the month open then with „Belege für abgegebene Zeiträume“ = Current Period, and in its
		own month for a corrected return else (steuerbote.ustva.assignment)."""
		october = Period.month(2026, 10)
		settings_period = {"Current Period": october, "Corrected Return": SEPTEMBER}
		filed_return(IST_COMPANY, SEPTEMBER, "2026-10-10 12:00:00")
		for index, (late, reported) in enumerate(settings_period.items()):
			with self.subTest(late=late):
				set_rule(IST_COMPANY, "By Service Date", late)
				self.invoice(f"RE-LI-5{index}", "2026-09-02")
				voucher = self.payment(
					f"ZE-LI-5{index}", "2026-09-15", f"RE-LI-5{index}", booked="2026-10-20 09:00:00"
				)
				settings = frappe.get_doc("VAT Return Settings", IST_COMPANY)
				mapping = mapping_for(IST_COMPANY, 2026)
				for period in (SEPTEMBER, october):
					ledger = VatLedger.for_period(IST_COMPANY, period)
					read = payments_received(settings, mapping, period, ledger)
					expected = period == reported
					self.assertEqual("1776" in self.balances(ledger.lines(period), voucher), expected)
					self.assertEqual(voucher in {receipt.payment for receipt in read.receipts}, expected)
					self.assertEqual(voucher in {transfer.payment for transfer in read.transfers}, expected)

	def test_a_payment_cancelled_in_its_month_before_the_filing_leaves_no_line(self):
		filed_return(IST_COMPANY, AUGUST, "2026-09-10 12:00:00")
		for index, (ledger_kind, immutable_on) in enumerate(
			{"without the immutable ledger": None, "with the immutable ledger": "2026-08-20"}.items()
		):
			with self.subTest(ledger=ledger_kind):
				self.invoice(f"RE-LI-3{index}", "2026-08-03")
				voucher = self.payment(
					f"ZE-LI-3{index}", "2026-08-14", f"RE-LI-3{index}", "2026-08-14 09:00:00"
				)
				cancel_voucher("Payment Entry", f"ZE-LI-3{index}", immutable_on, "2026-08-20 10:00:00")
				ledger = VatLedger.for_period(IST_COMPANY, NOVEMBER)
				self.assertEqual(self.balances(ledger.lines(AUGUST), voucher), {})
				self.assertEqual(self.balances(ledger.lines(SEPTEMBER), voucher), {})
				self.assertEqual([found for found in ledger.late() if found.booking.voucher == voucher], [])

	def test_a_payment_of_a_filed_month_cancelled_later_needs_a_corrected_return(self):
		filed_return(IST_COMPANY, JULY, "2026-08-10 12:00:00")
		for index, (ledger_kind, immutable_on) in enumerate(LEDGERS.items()):
			with self.subTest(ledger=ledger_kind):
				self.invoice(f"RE-LI-4{index}", "2026-07-03")
				voucher = self.payment(
					f"ZE-LI-4{index}", "2026-07-14", f"RE-LI-4{index}", "2026-07-14 09:00:00"
				)
				cancel_voucher("Payment Entry", f"ZE-LI-4{index}", immutable_on, "2026-09-04 10:00:00")
				ledger = VatLedger.for_period(IST_COMPANY, SEPTEMBER)
				(late,) = [found for found in ledger.late() if found.booking.voucher == voucher]
				self.assertTrue(late.booking.cancellation)
				self.assertEqual((late.tax_period, late.period), (JULY, JULY))
				self.assertTrue(late.needs_correction)
				self.assertEqual(self.balances(ledger.lines(SEPTEMBER), voucher), {})
