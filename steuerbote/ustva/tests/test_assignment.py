from datetime import date, datetime
from decimal import Decimal
from unittest import TestCase

from steuerbote.ustva import StatutoryTax, Taxation, TaxCheck, calculate
from steuerbote.ustva.assignment import (
	DEFAULT_BASIS,
	DEFAULT_TREATMENT,
	INVOICE_DATE_KENNZAHLEN,
	Assignment,
	Booking,
	Change,
	Filing,
	LateTreatment,
	PeriodBasis,
	Placement,
	changes,
	filed_outside,
	invoice_date_accounts,
	periods_with_the_books,
	service_date,
	settled,
)
from steuerbote.ustva.calculation import LedgerLine
from steuerbote.ustva.defaults import SKR03
from steuerbote.ustva.mapping import AccountRule, Mapping, Side
from steuerbote.ustva.period import Period
from steuerbote.ustva.receipts import Receipts
from steuerbote.ustva.tests.vat_share import tax_of_payment

JULY = Period.month(2026, 7)
AUGUST = Period.month(2026, 8)
SEPTEMBER = Period.month(2026, 9)
OCTOBER = Period.month(2026, 10)
MONTHS_2026 = tuple(Period.month(2026, month) for month in range(1, 13))


def at(day: int, month: int, hour: int = 12) -> datetime:
	return datetime(2026, month, day, hour)


THIRD_OF_AUGUST = at(3, 8)
FOURTH_OF_SEPTEMBER = at(4, 9)


def booking(
	voucher: str = "Sales Invoice:SINV-0001",
	posting: date = date(2026, 8, 3),
	booked: datetime = THIRD_OF_AUGUST,
	service: date | None = None,
	account: str = "8400",
	credit: str = "1000.00",
) -> Booking:
	return Booking(account, voucher, posting, booked, credit=Decimal(credit), service_date=service)


def filed(period: Period, first: datetime, latest: datetime | None = None) -> Filing:
	return Filing(period, first, latest or first)


class ServiceDateTest(TestCase):
	"""Which date of a Sales Invoice names the time of its supply."""

	def test_the_end_of_the_billing_period_comes_first(self):
		self.assertEqual(
			service_date(
				to_date=date(2026, 7, 31),
				from_date=date(2026, 7, 1),
				delivery_date=date(2026, 6, 30),
				is_return=False,
				is_debit_note=False,
			),
			date(2026, 7, 31),
		)

	def test_a_period_with_a_start_only_takes_the_start(self):
		self.assertEqual(
			service_date(
				to_date=None,
				from_date=date(2026, 7, 1),
				delivery_date=None,
				is_return=False,
				is_debit_note=False,
			),
			date(2026, 7, 1),
		)

	def test_without_a_billing_period_the_latest_delivery_note_dates_the_supply(self):
		self.assertEqual(
			service_date(
				to_date=None,
				from_date=None,
				delivery_date=date(2026, 6, 30),
				is_return=False,
				is_debit_note=False,
			),
			date(2026, 6, 30),
		)

	def test_an_invoice_without_any_of_them_has_no_service_date(self):
		self.assertIsNone(
			service_date(
				to_date=None, from_date=None, delivery_date=None, is_return=False, is_debit_note=False
			)
		)

	def test_a_credit_note_or_a_debit_note_changes_the_base_when_it_is_issued(self):
		for is_return, is_debit_note in ((True, False), (False, True)):
			with self.subTest(is_return=is_return, is_debit_note=is_debit_note):
				self.assertIsNone(
					service_date(
						to_date=date(2026, 7, 31),
						from_date=date(2026, 7, 1),
						delivery_date=date(2026, 7, 15),
						is_return=is_return,
						is_debit_note=is_debit_note,
					)
				)


class BookingTest(TestCase):
	def test_is_the_ledger_line_of_its_voucher(self):
		self.assertEqual(
			booking().line(),
			LedgerLine("8400", Decimal("0.00"), Decimal("1000.00"), "Sales Invoice:SINV-0001"),
		)

	def test_refuses_what_a_ledger_line_refuses(self):
		with self.assertRaises(ValueError):
			booking(account=" 8400")
		with self.assertRaises(ValueError):
			booking(credit="0.001")

	def test_refuses_a_booking_without_its_voucher(self):
		with self.assertRaisesRegex(ValueError, "voucher"):
			booking(voucher="")


class FilingTest(TestCase):
	def test_the_latest_filing_does_not_precede_the_first(self):
		with self.assertRaisesRegex(ValueError, "first"):
			Filing(JULY, at(10, 8), at(9, 8))


class InvoiceDateAccountsTest(TestCase):
	def test_are_the_accounts_of_kz_41_42_and_21(self):
		self.assertEqual(INVOICE_DATE_KENNZAHLEN, frozenset({"41", "42", "21"}))
		accounts = invoice_date_accounts(SKR03)
		expected = {rule.account_number for rule in SKR03.rules if rule.kennzahl in INVOICE_DATE_KENNZAHLEN}
		self.assertEqual(accounts, expected)
		self.assertIn("8125", accounts)
		self.assertIn("8336", accounts)
		self.assertNotIn("8400", accounts)

	def test_an_own_mapping_keeps_the_invoice_date_on_its_accounts_of_these_kennzahlen(self):
		mapping = Mapping(
			"Eigener Kontenrahmen",
			[AccountRule("8400", "81", Side.CREDIT), AccountRule("8501", "21", Side.CREDIT)],
		)
		self.assertEqual(invoice_date_accounts(mapping), frozenset({"8501"}))


class TaxDateTest(TestCase):
	def test_by_service_date_a_sales_invoice_counts_in_the_period_of_its_supply(self):
		assignment = Assignment(PeriodBasis.SERVICE_DATE, LateTreatment.CORRECTION, MONTHS_2026)
		self.assertEqual(assignment.tax_date(booking(service=date(2026, 7, 31))), date(2026, 7, 31))

	def test_a_supply_after_the_invoice_counts_when_it_is_performed(self):
		assignment = Assignment(PeriodBasis.SERVICE_DATE, LateTreatment.CORRECTION, MONTHS_2026)
		self.assertEqual(assignment.tax_date(booking(service=date(2026, 9, 30))), date(2026, 9, 30))

	def test_without_a_service_date_the_posting_date_counts(self):
		assignment = Assignment(PeriodBasis.SERVICE_DATE, LateTreatment.CORRECTION, MONTHS_2026)
		self.assertEqual(assignment.tax_date(booking(voucher="Journal Entry:JV-1")), date(2026, 8, 3))

	def test_by_posting_date_the_service_date_counts_for_nothing(self):
		assignment = Assignment(PeriodBasis.POSTING_DATE, LateTreatment.CORRECTION, MONTHS_2026)
		self.assertEqual(assignment.tax_date(booking(service=date(2026, 7, 31))), date(2026, 8, 3))

	def test_the_accounts_of_kz_41_42_and_21_keep_the_posting_date(self):
		assignment = Assignment(
			PeriodBasis.SERVICE_DATE,
			LateTreatment.CORRECTION,
			MONTHS_2026,
			invoice_date_accounts=invoice_date_accounts(SKR03),
		)
		self.assertEqual(
			assignment.tax_date(booking(account="8125", service=date(2026, 7, 31))), date(2026, 8, 3)
		)
		self.assertEqual(
			assignment.tax_date(booking(account="8400", service=date(2026, 7, 31))), date(2026, 7, 31)
		)

	def test_the_defaults_are_the_legal_rule_and_the_corrected_return(self):
		self.assertIs(DEFAULT_BASIS, PeriodBasis.SERVICE_DATE)
		self.assertIs(DEFAULT_TREATMENT, LateTreatment.CORRECTION)


class PlacementTest(TestCase):
	def test_a_booking_in_an_open_period_is_reported_there(self):
		placement = Assignment(PeriodBasis.SERVICE_DATE, LateTreatment.CORRECTION, MONTHS_2026).place(
			booking(service=date(2026, 7, 31))
		)
		self.assertEqual((placement.tax_period, placement.period, placement.late), (JULY, JULY, False))
		self.assertFalse(placement.moved)
		self.assertFalse(placement.needs_correction)
		self.assertEqual(placement.date, date(2026, 7, 31))

	def test_a_booking_before_the_filing_is_not_late(self):
		assignment = Assignment(
			PeriodBasis.SERVICE_DATE, LateTreatment.CORRECTION, MONTHS_2026, [filed(JULY, at(10, 8))]
		)
		placement = assignment.place(booking(service=date(2026, 7, 31), booked=at(3, 8)))
		self.assertFalse(placement.late)

	def test_with_the_corrected_return_a_late_booking_stays_in_the_period_of_its_supply(self):
		assignment = Assignment(
			PeriodBasis.SERVICE_DATE, LateTreatment.CORRECTION, MONTHS_2026, [filed(JULY, at(10, 8))]
		)
		placement = assignment.place(
			booking(posting=date(2026, 9, 20), booked=at(20, 9), service=date(2026, 7, 31))
		)
		self.assertEqual((placement.tax_period, placement.period), (JULY, JULY))
		self.assertTrue(placement.late)
		self.assertTrue(placement.needs_correction)

	def test_a_corrected_return_filed_after_the_booking_holds_it(self):
		assignment = Assignment(
			PeriodBasis.SERVICE_DATE,
			LateTreatment.CORRECTION,
			MONTHS_2026,
			[filed(JULY, at(10, 8), at(25, 9))],
		)
		placement = assignment.place(
			booking(posting=date(2026, 9, 20), booked=at(20, 9), service=date(2026, 7, 31))
		)
		self.assertFalse(placement.late)

	def test_in_the_current_period_a_late_booking_goes_to_the_period_being_prepared_when_it_was_booked(self):
		assignment = Assignment(
			PeriodBasis.SERVICE_DATE,
			LateTreatment.CURRENT_PERIOD,
			MONTHS_2026,
			[filed(JULY, at(10, 8)), filed(AUGUST, at(10, 9))],
		)
		placement = assignment.place(
			booking(posting=date(2026, 9, 5), booked=at(5, 9), service=date(2026, 7, 31))
		)
		self.assertEqual((placement.tax_period, placement.period), (JULY, AUGUST))
		self.assertTrue(placement.late)
		self.assertTrue(placement.moved)
		self.assertFalse(placement.needs_correction)
		self.assertEqual(placement.date, AUGUST.start)
		later = assignment.place(
			booking(posting=date(2026, 9, 20), booked=at(20, 9), service=date(2026, 7, 31))
		)
		self.assertEqual(later.period, SEPTEMBER)

	def test_in_the_current_period_the_first_filing_decides_so_a_correction_does_not_take_the_booking_back(
		self,
	):
		assignment = Assignment(
			PeriodBasis.SERVICE_DATE,
			LateTreatment.CURRENT_PERIOD,
			MONTHS_2026,
			[filed(JULY, at(10, 8), at(1, 10))],
		)
		placement = assignment.place(
			booking(posting=date(2026, 9, 20), booked=at(20, 9), service=date(2026, 7, 31))
		)
		self.assertEqual(placement.period, AUGUST)

	def test_a_booking_never_moves_into_the_next_year(self):
		december = Period.month(2026, 12)
		assignment = Assignment(
			PeriodBasis.SERVICE_DATE,
			LateTreatment.CURRENT_PERIOD,
			(*MONTHS_2026, Period.month(2027, 1)),
			[filed(december, datetime(2027, 1, 10))],
		)
		placement = assignment.place(
			booking(posting=date(2027, 1, 20), booked=datetime(2027, 1, 20), service=date(2026, 12, 31))
		)
		self.assertEqual((placement.tax_period, placement.period), (december, december))
		self.assertTrue(placement.needs_correction)

	def test_follows_a_change_of_rhythm_in_the_year(self):
		periods = (Period.quarter(2026, 1), Period.quarter(2026, 2), Period.quarter(2026, 3), OCTOBER)
		assignment = Assignment(
			PeriodBasis.SERVICE_DATE,
			LateTreatment.CURRENT_PERIOD,
			periods,
			[filed(Period.quarter(2026, 3), at(10, 10))],
		)
		placement = assignment.place(
			booking(posting=date(2026, 10, 20), booked=at(20, 10), service=date(2026, 8, 31))
		)
		self.assertEqual((placement.tax_period, placement.period), (Period.quarter(2026, 3), OCTOBER))

	def test_a_date_outside_the_periods_has_no_period_and_counts_by_its_date(self):
		assignment = Assignment(PeriodBasis.SERVICE_DATE, LateTreatment.CURRENT_PERIOD, (JULY,))
		placement = assignment.place(booking(posting=date(2026, 8, 3)))
		self.assertIsNone(placement.tax_period)
		self.assertIsNone(placement.period)
		self.assertFalse(placement.late)
		self.assertEqual(placement.date, date(2026, 8, 3))

	def test_refuses_periods_that_overlap_or_run_backwards(self):
		for periods in ((AUGUST, JULY), (Period.quarter(2026, 3), AUGUST)):
			with self.subTest(periods=periods), self.assertRaisesRegex(ValueError, "order"):
				Assignment(PeriodBasis.SERVICE_DATE, LateTreatment.CORRECTION, periods)


class LinesTest(TestCase):
	"""Every booking is reported in exactly one period: none twice, none lost."""

	def bookings(self) -> list[Booking]:
		return [
			booking("Sales Invoice:A", date(2026, 7, 20), at(20, 7), date(2026, 7, 15)),
			booking("Sales Invoice:B", date(2026, 8, 3), at(3, 8), date(2026, 7, 31)),
			booking("Sales Invoice:C", date(2026, 9, 5), at(5, 9), date(2026, 7, 31)),
			booking("Sales Invoice:D", date(2026, 9, 20), at(20, 9), date(2026, 8, 31)),
			booking("Journal Entry:E", date(2026, 8, 31), at(15, 9)),
			booking("Journal Entry:F", date(2026, 9, 30), at(30, 9), account="1776", credit="190.00"),
			booking("Sales Invoice:G", date(2026, 10, 2), at(2, 10), date(2026, 11, 30)),
		]

	def filings(self) -> list[Filing]:
		return [filed(JULY, at(10, 8)), filed(AUGUST, at(10, 9))]

	def test_each_booking_lands_in_exactly_one_period(self):
		for treatment in LateTreatment:
			for basis in PeriodBasis:
				with self.subTest(treatment=treatment, basis=basis):
					assignment = Assignment(basis, treatment, MONTHS_2026, self.filings())
					reported = [
						line for period in MONTHS_2026 for line in assignment.lines(self.bookings(), period)
					]
					self.assertCountEqual(reported, [item.line() for item in self.bookings()])

	def test_a_year_is_the_sum_of_its_periods(self):
		for treatment in LateTreatment:
			with self.subTest(treatment=treatment):
				assignment = Assignment(PeriodBasis.SERVICE_DATE, treatment, MONTHS_2026, self.filings())
				year = assignment.lines_between(self.bookings(), date(2026, 1, 1), date(2026, 12, 31))
				months = [
					line for period in MONTHS_2026 for line in assignment.lines(self.bookings(), period)
				]
				self.assertCountEqual(year, months)

	def test_with_the_corrected_return_the_periods_follow_the_service_dates(self):
		assignment = Assignment(
			PeriodBasis.SERVICE_DATE, LateTreatment.CORRECTION, MONTHS_2026, self.filings()
		)
		vouchers = {
			period.index: [line.voucher for line in assignment.lines(self.bookings(), period)]
			for period in (JULY, AUGUST, SEPTEMBER, OCTOBER, Period.month(2026, 11))
		}
		self.assertEqual(
			vouchers,
			{
				7: ["Sales Invoice:A", "Sales Invoice:B", "Sales Invoice:C"],
				8: ["Sales Invoice:D", "Journal Entry:E"],
				9: ["Journal Entry:F"],
				10: [],
				11: ["Sales Invoice:G"],
			},
		)

	def test_in_the_current_period_the_late_bookings_follow_the_open_period(self):
		assignment = Assignment(
			PeriodBasis.SERVICE_DATE, LateTreatment.CURRENT_PERIOD, MONTHS_2026, self.filings()
		)
		vouchers = {
			period.index: [line.voucher for line in assignment.lines(self.bookings(), period)]
			for period in (JULY, AUGUST, SEPTEMBER)
		}
		self.assertEqual(
			vouchers,
			{
				7: ["Sales Invoice:A", "Sales Invoice:B"],
				8: ["Sales Invoice:C"],
				9: ["Sales Invoice:D", "Journal Entry:E", "Journal Entry:F"],
			},
		)

	def test_by_posting_date_without_filings_the_lines_are_those_of_the_posting_dates(self):
		assignment = Assignment(PeriodBasis.POSTING_DATE, LateTreatment.CORRECTION, MONTHS_2026)
		for period in MONTHS_2026:
			with self.subTest(period=period):
				self.assertEqual(
					assignment.lines(self.bookings(), period),
					[item.line() for item in self.bookings() if period.contains(item.posting_date)],
				)

	def test_a_period_of_another_rhythm_takes_the_lines_of_its_days(self):
		assignment = Assignment(
			PeriodBasis.SERVICE_DATE, LateTreatment.CORRECTION, MONTHS_2026, self.filings()
		)
		third = assignment.lines(self.bookings(), Period.quarter(2026, 3))
		self.assertCountEqual(
			[line.voucher for line in third],
			[
				"Sales Invoice:A",
				"Sales Invoice:B",
				"Sales Invoice:C",
				"Sales Invoice:D",
				"Journal Entry:E",
				"Journal Entry:F",
			],
		)


class LateTest(TestCase):
	def test_names_the_bookings_after_the_filing_of_their_period_in_the_order_of_their_booking(self):
		bookings = [
			booking("Sales Invoice:D", date(2026, 9, 20), at(20, 9), date(2026, 7, 31)),
			booking("Sales Invoice:C", date(2026, 9, 5), at(5, 9), date(2026, 7, 31)),
			booking("Sales Invoice:B", date(2026, 8, 3), at(3, 8), date(2026, 7, 31)),
		]
		assignment = Assignment(
			PeriodBasis.SERVICE_DATE, LateTreatment.CORRECTION, MONTHS_2026, [filed(JULY, at(10, 8))]
		)
		self.assertEqual(
			[placement.booking.voucher for placement in assignment.late(bookings)],
			["Sales Invoice:C", "Sales Invoice:D"],
		)

	def test_names_a_voucher_once_with_all_its_accounts(self):
		bookings = [
			booking("Sales Invoice:C", date(2026, 9, 5), at(5, 9), date(2026, 7, 31)),
			booking(
				"Sales Invoice:C",
				date(2026, 9, 5),
				at(5, 9),
				date(2026, 7, 31),
				account="1776",
				credit="190.00",
			),
		]
		assignment = Assignment(
			PeriodBasis.SERVICE_DATE, LateTreatment.CORRECTION, MONTHS_2026, [filed(JULY, at(10, 8))]
		)
		(placement,) = assignment.late_vouchers(bookings)
		self.assertEqual(placement.booking.voucher, "Sales Invoice:C")


class CancellationTest(TestCase):
	"""A cancelled voucher never was a supply or an invoice: its reversal counts on the day of the entries it reverses,
	booked when the voucher was cancelled, so an open period never reports it, and in a filed period it is a change
	after the filing, which the treatment of late bookings decides."""

	ORIGINAL = Booking("1776", "Journal Entry:JV-1", date(2026, 7, 10), at(10, 7), credit=Decimal("95.00"))

	def cancellation(self, booked: datetime = FOURTH_OF_SEPTEMBER, service: date | None = None) -> Booking:
		return Booking(
			"1776",
			"Journal Entry:JV-1",
			date(2026, 7, 10),
			booked,
			debit=Decimal("95.00"),
			service_date=service,
			cancellation=True,
		)

	def test_a_booking_is_no_cancellation_unless_it_says_so(self):
		self.assertFalse(self.ORIGINAL.cancellation)
		self.assertTrue(self.cancellation().cancellation)
		self.assertEqual(
			self.cancellation().line(),
			LedgerLine("1776", Decimal("95.00"), Decimal("0.00"), "Journal Entry:JV-1"),
		)

	def test_in_an_open_period_the_voucher_and_its_cancellation_leave_no_line_under_every_setting(self):
		for basis in PeriodBasis:
			for treatment in LateTreatment:
				with self.subTest(basis=basis, treatment=treatment):
					assignment = Assignment(basis, treatment, MONTHS_2026, [filed(AUGUST, at(10, 9))])
					for period in (JULY, AUGUST, SEPTEMBER):
						self.assertEqual(assignment.lines([self.ORIGINAL, self.cancellation()], period), [])
					self.assertEqual(assignment.late([self.ORIGINAL, self.cancellation()]), [])

	def test_after_the_filing_with_the_corrected_return_it_stays_in_the_filed_period(self):
		for basis in PeriodBasis:
			with self.subTest(basis=basis):
				assignment = Assignment(
					basis, LateTreatment.CORRECTION, MONTHS_2026, [filed(JULY, at(10, 8))]
				)
				(late,) = assignment.late([self.ORIGINAL, self.cancellation()])
				self.assertEqual((late.tax_period, late.period), (JULY, JULY))
				self.assertTrue(late.needs_correction)
				self.assertTrue(late.booking.cancellation)

	def test_after_the_filing_in_the_current_period_it_goes_to_the_period_open_when_it_was_cancelled(self):
		for basis in PeriodBasis:
			with self.subTest(basis=basis):
				assignment = Assignment(
					basis,
					LateTreatment.CURRENT_PERIOD,
					MONTHS_2026,
					[filed(JULY, at(10, 8)), filed(AUGUST, at(10, 9))],
				)
				(late,) = assignment.late([self.ORIGINAL, self.cancellation(at(4, 9))])
				self.assertEqual((late.tax_period, late.period), (JULY, AUGUST))
				(later,) = assignment.late([self.ORIGINAL, self.cancellation(at(14, 9))])
				self.assertEqual(later.period, SEPTEMBER)
				self.assertEqual(
					assignment.lines([self.ORIGINAL, self.cancellation(at(14, 9))], JULY),
					[self.ORIGINAL.line()],
				)

	def test_the_cancellation_of_a_sales_invoice_follows_its_supply(self):
		original = booking(posting=date(2026, 8, 3), booked=at(3, 8), service=date(2026, 7, 31))
		cancelled = Booking(
			"8400",
			original.voucher,
			original.posting_date,
			at(20, 8),
			debit=Decimal("1000.00"),
			service_date=date(2026, 7, 31),
			cancellation=True,
		)
		assignment = Assignment(PeriodBasis.SERVICE_DATE, LateTreatment.CORRECTION, MONTHS_2026)
		placements = [assignment.place(original), assignment.place(cancelled)]
		self.assertEqual([placement.period for placement in placements], [JULY, JULY])
		self.assertEqual(assignment.lines([original, cancelled], AUGUST), [])

	def test_a_voucher_booked_late_and_cancelled_late_is_named_for_both(self):
		late_original = Booking(
			"1776", "Journal Entry:JV-1", date(2026, 7, 10), at(20, 8), credit=Decimal("95.00")
		)
		assignment = Assignment(
			PeriodBasis.SERVICE_DATE, LateTreatment.CORRECTION, MONTHS_2026, [filed(JULY, at(10, 8))]
		)
		placements = assignment.late_vouchers([late_original, self.cancellation(at(4, 9))])
		self.assertEqual([placement.booking.cancellation for placement in placements], [False, True])


class SettledTest(TestCase):
	"""A voucher and its cancellation reported in the same period leave no line there; what the cancellation does not
	take back in that period stays."""

	def placement(self, booking: Booking, period: Period = JULY) -> Placement:
		return Placement(booking, date(2026, 7, 10), JULY, period, late=period != JULY)

	def test_leaves_out_a_voucher_its_cancellation_takes_back_in_the_period(self):
		original = CancellationTest.ORIGINAL
		cancelled = CancellationTest().cancellation()
		other = booking("Journal Entry:JV-2", date(2026, 7, 12), at(12, 7), account="1776", credit="10.00")
		self.assertEqual(
			settled([self.placement(original), self.placement(other), self.placement(cancelled)]),
			[self.placement(other)],
		)

	def test_keeps_a_voucher_whose_cancellation_is_reported_elsewhere(self):
		original = self.placement(CancellationTest.ORIGINAL)
		self.assertEqual(settled([original]), [original])

	def test_keeps_the_accounts_a_cancellation_does_not_take_back(self):
		original = CancellationTest.ORIGINAL
		partial = Booking(
			"1776",
			original.voucher,
			original.posting_date,
			at(4, 9),
			debit=Decimal("90.00"),
			cancellation=True,
		)
		placements = [self.placement(original), self.placement(partial)]
		self.assertEqual(settled(placements), placements)

	def test_a_voucher_without_a_cancellation_stays_even_if_it_sums_to_zero(self):
		there = booking("Journal Entry:JV-3", date(2026, 7, 12), at(12, 7), account="1776", credit="10.00")
		back = Booking("1776", "Journal Entry:JV-3", date(2026, 7, 12), at(12, 7), debit=Decimal("10.00"))
		placements = [self.placement(there), self.placement(back)]
		self.assertEqual(settled(placements), placements)


class ChangesTest(TestCase):
	def test_names_each_kennzahl_whose_amount_differs_from_the_filed_one(self):
		self.assertEqual(
			changes(
				{"81": Decimal("1000.00"), "66": Decimal("19.00")},
				{"81": Decimal("1500.00"), "66": Decimal("19.00"), "86": Decimal("100.00")},
			),
			(
				Change("81", Decimal("1000.00"), Decimal("1500.00")),
				Change("86", Decimal("0"), Decimal("100.00")),
			),
		)

	def test_a_kennzahl_that_is_gone_now_reads_zero(self):
		self.assertEqual(
			changes({"81": Decimal("1000.00")}, {}), (Change("81", Decimal("1000.00"), Decimal("0")),)
		)

	def test_leaves_out_kz_83_and_kz_39_which_follow_from_the_others_and_the_settings(self):
		self.assertEqual(changes({"83": Decimal(1), "39": Decimal(2)}, {"83": Decimal(3)}), ())

	def test_the_difference_is_the_amount_now_less_the_amount_filed(self):
		self.assertEqual(Change("81", Decimal("1000.00"), Decimal("1500.00")).difference, Decimal("500.00"))


class BeforeTheBooksTest(TestCase):
	"""Periods before the start of the books in ERPNext were filed outside Steuerbote, from other books."""

	def test_a_period_filed_before_steuerbote_replaces_those_of_the_rules_in_its_months(self):
		rules = [Period.month(2026, month) for month in range(1, 13)]
		prior = [Period.quarter(2026, 1), Period.month(2026, 4)]
		self.assertEqual(
			periods_with_the_books(rules, prior, date(2026, 7, 1), (2026,)),
			(
				Period.quarter(2026, 1),
				*(Period.month(2026, month) for month in range(4, 13)),
			),
		)

	def test_a_month_before_the_start_without_a_period_counts_as_a_month(self):
		rules = [Period.month(2026, month) for month in range(7, 13)]
		self.assertEqual(
			periods_with_the_books(rules, [], date(2026, 3, 1), (2026,)),
			(Period.month(2026, 1), Period.month(2026, 2), *rules),
		)

	def test_without_a_start_the_periods_of_the_rules_stay(self):
		rules = [Period.month(2026, month) for month in range(1, 13)]
		self.assertEqual(
			periods_with_the_books(rules, [Period.quarter(2026, 1)], None, (2026,)), tuple(rules)
		)

	def test_every_period_before_the_start_counts_as_filed_before_any_booking(self):
		periods = (Period.month(2026, 5), Period.month(2026, 6), JULY)
		filings = filed_outside(periods, date(2026, 7, 1))
		self.assertEqual(
			[filing.period for filing in filings], [Period.month(2026, 5), Period.month(2026, 6)]
		)
		self.assertEqual(
			{(filing.first, filing.latest) for filing in filings}, {(datetime.min, datetime.min)}
		)
		self.assertEqual(filed_outside(periods, None), ())

	def test_a_booking_for_a_period_before_the_start_is_late_whenever_it_was_booked(self):
		june = Period.month(2026, 6)
		periods = (june, JULY, AUGUST)
		for treatment, reported in ((LateTreatment.CORRECTION, june), (LateTreatment.CURRENT_PERIOD, JULY)):
			with self.subTest(treatment=treatment):
				assignment = Assignment(
					PeriodBasis.SERVICE_DATE, treatment, periods, filed_outside(periods, date(2026, 7, 1))
				)
				placement = assignment.place(
					booking(posting=date(2026, 7, 2), booked=at(2, 7), service=date(2026, 6, 30))
				)
				self.assertTrue(placement.late)
				self.assertEqual((placement.tax_period, placement.period), (june, reported))


NOVEMBER = Period.month(2026, 11)
DECEMBER = Period.month(2026, 12)
JANUARY = Period.month(2027, 1)
IST_PERIODS = (NOVEMBER, DECEMBER, JANUARY)
# Kz 49 has no account in the SKR03 defaults; 8136 stands for one a company maps to it.
IST_MAPPING = Mapping(
	"SKR03",
	(
		AccountRule("8400", "81", Side.CREDIT),
		AccountRule("8910", "81", Side.CREDIT),
		AccountRule("1776", "81", Side.CREDIT, base_from_tax=True),
		AccountRule("8125", "41", Side.CREDIT),
		AccountRule("8130", "42", Side.CREDIT),
		AccountRule("8336", "21", Side.CREDIT),
		AccountRule("8135", "44", Side.CREDIT),
		AccountRule("8136", "49", Side.CREDIT),
		AccountRule("3425", "89", Side.DEBIT),
		AccountRule("3123", "46", Side.DEBIT, Decimal("19")),
		AccountRule("1574", "61", Side.DEBIT),
		AccountRule("1577", "67", Side.DEBIT),
	),
	(
		TaxCheck("Umsatzsteuer 19 %", ("8400",), ("1766",)),
		TaxCheck("Umsatzsteuer aus innergemeinschaftlichem Erwerb 19 %", ("3425",), ("1774",)),
		TaxCheck("Umsatzsteuer nach § 13b UStG 19 %", ("3123",), ("1787",)),
	),
	year=2026,
	taxation=Taxation.IST,
)


def ist_voucher(
	voucher: str,
	posting: date,
	*postings: tuple[str, str, str],
	service: date | None = None,
	booked: datetime | None = None,
) -> list[Booking]:
	return [
		Booking(
			account,
			voucher,
			posting,
			booked or datetime.combine(posting, datetime.min.time()),
			Decimal(debit),
			Decimal(credit),
			service_date=service,
		)
		for account, debit, credit in postings
	]


def ist_bookings() -> list[Booking]:
	"""An invoice of 1,000.00 plus 19 % for a service of 18 November, paid on 8 January with the move of its tax from
	1766 to 1776 in the Payment Entry; a second payment cancelled in its own month; a Wertabgabe, an
	innergemeinschaftlicher Erwerb and a service under § 13b UStG in November; the tax-free supplies of Kz 41, 42, 21,
	44 and 49 invoiced on 2 December for supplies of 25 November, the one of Kz 41 paid in January."""
	supplied, invoiced = date(2026, 11, 25), date(2026, 12, 2)
	cancelled = [
		Booking(
			b.account_number,
			b.voucher,
			b.posting_date,
			datetime(2027, 1, 20),
			b.credit,
			b.debit,
			cancellation=True,
		)
		for b in ist_voucher(
			"Payment Entry:PE-2",
			date(2027, 1, 12),
			("1200", "595.00", "0"),
			("1400", "0", "595.00"),
			("1766", "95.00", "0"),
			("1776", "0", "95.00"),
		)
	]
	return [
		*ist_voucher(
			"Sales Invoice:RE-1",
			date(2026, 11, 20),
			("1400", "1190.00", "0"),
			("8400", "0", "1000.00"),
			("1766", "0", "190.00"),
			service=date(2026, 11, 18),
		),
		*ist_voucher(
			"Payment Entry:PE-1",
			date(2027, 1, 8),
			("1200", "1190.00", "0"),
			("1400", "0", "1190.00"),
			("1766", "190.00", "0"),
			("1776", "0", "190.00"),
		),
		*ist_voucher(
			"Payment Entry:PE-2",
			date(2027, 1, 12),
			("1200", "595.00", "0"),
			("1400", "0", "595.00"),
			("1766", "95.00", "0"),
			("1776", "0", "95.00"),
		),
		*cancelled,
		*ist_voucher(
			"Journal Entry:WA-1",
			date(2026, 11, 30),
			("1880", "119.00", "0"),
			("8910", "0", "100.00"),
			("1776", "0", "19.00"),
		),
		*ist_voucher(
			"Purchase Invoice:IE-1",
			date(2026, 11, 10),
			("3425", "1000.00", "0"),
			("1574", "190.00", "0"),
			("1774", "0", "190.00"),
			("1600", "0", "1000.00"),
		),
		*ist_voucher(
			"Purchase Invoice:RC-1",
			date(2026, 11, 12),
			("3123", "1000.00", "0"),
			("1577", "190.00", "0"),
			("1787", "0", "190.00"),
			("1600", "0", "1000.00"),
		),
		*ist_voucher(
			"Sales Invoice:EU-41",
			invoiced,
			("1400", "500.00", "0"),
			("8125", "0", "500.00"),
			service=supplied,
		),
		*ist_voucher(
			"Sales Invoice:EU-42",
			invoiced,
			("1400", "300.00", "0"),
			("8130", "0", "300.00"),
			service=supplied,
		),
		*ist_voucher(
			"Sales Invoice:EU-21",
			invoiced,
			("1400", "400.00", "0"),
			("8336", "0", "400.00"),
			service=supplied,
		),
		*ist_voucher(
			"Sales Invoice:EU-44",
			invoiced,
			("1400", "20000.00", "0"),
			("8135", "0", "20000.00"),
			service=supplied,
		),
		*ist_voucher(
			"Sales Invoice:EU-49",
			invoiced,
			("1400", "15000.00", "0"),
			("8136", "0", "15000.00"),
			service=supplied,
		),
		*ist_voucher(
			"Payment Entry:PE-3", date(2027, 1, 9), ("1200", "500.00", "0"), ("1400", "0", "500.00")
		),
	]


class IstAssignmentTest(TestCase):
	"""Bei Ist the move of the tax from the account not yet due to the due one counts in the period of the posting date
	of the Payment Entry that carries it, whatever the date of the supply and the basis (§ 13 Absatz 1 Nummer 1
	Buchstabe b UStG; UStAE 13.6 Absatz 1 Satz 3): a payment names no supply, so it counts on its posting date. The
	Wertabgabe, the innergemeinschaftlicher Erwerb, the tax of § 13b UStG and the Vorsteuer keep the period they have
	under Soll (§ 13 Absatz 1 Nummer 2 and 6, § 13b Absatz 1 and 2 UStG; UStAE 13.6 Absatz 2, 15.2 Absatz 2), and so do
	Kz 41, 42, 21, 44 and 49, which § 18b Satz 1 to 3 UStG ties to the invoice and the supply, not to the payment."""

	def assignment(self, basis: PeriodBasis) -> Assignment:
		return Assignment(
			basis, DEFAULT_TREATMENT, IST_PERIODS, invoice_date_accounts=invoice_date_accounts(IST_MAPPING)
		)

	def vouchers(self, basis: PeriodBasis, period: Period) -> list[str]:
		lines = self.assignment(basis).lines(ist_bookings(), period)
		return list(dict.fromkeys(line.voucher for line in lines))

	def reported(self, basis: PeriodBasis, period: Period) -> dict[str, Decimal]:
		lines = self.assignment(basis).lines(ist_bookings(), period)
		result = calculate(
			lines,
			IST_MAPPING.for_year(period.year),
			statutory_tax=StatutoryTax.FROM_BASE,
			receipts=Receipts(),
			tax_of_payment=tax_of_payment,
		)
		return {number: value.reported for number, value in result.values.items()}

	def test_the_payment_counts_in_its_own_period_under_both_bases(self):
		for basis in PeriodBasis:
			with self.subTest(basis=basis):
				self.assertEqual(self.vouchers(basis, JANUARY), ["Payment Entry:PE-1", "Payment Entry:PE-3"])
				self.assertEqual(self.reported(basis, JANUARY)["81"], Decimal("1000"))

	def test_the_invoice_counts_in_the_period_of_its_supply_and_reports_no_turnover_there(self):
		for basis in PeriodBasis:
			with self.subTest(basis=basis):
				self.assertIn("Sales Invoice:RE-1", self.vouchers(basis, NOVEMBER))
				self.assertEqual(self.reported(basis, NOVEMBER)["81"], Decimal("100"))

	def test_a_payment_cancelled_in_its_period_before_its_filing_leaves_no_line(self):
		for basis in PeriodBasis:
			with self.subTest(basis=basis):
				self.assertNotIn("Payment Entry:PE-2", self.vouchers(basis, JANUARY))

	def test_wertabgabe_erwerb_and_13b_keep_the_period_they_have_under_soll(self):
		for basis in PeriodBasis:
			with self.subTest(basis=basis):
				november = self.vouchers(basis, NOVEMBER)
				for voucher in ("Journal Entry:WA-1", "Purchase Invoice:IE-1", "Purchase Invoice:RC-1"):
					self.assertIn(voucher, november)
				reported = self.reported(basis, NOVEMBER)
				self.assertEqual(reported["89"], Decimal("1000"))
				self.assertEqual(reported["46"], Decimal("1000"))
				self.assertEqual(reported["47"], Decimal("190.00"))
				self.assertEqual(reported["61"], Decimal("190.00"))
				self.assertEqual(reported["67"], Decimal("190.00"))

	def test_the_supplies_of_section_18b_keep_their_periods_and_their_payment_moves_nothing(self):
		"""Kz 41, 42 and 21 go by the invoice date under every basis, Kz 44 and 49 by the supply under SERVICE_DATE, as
		under Soll; the payment of the supply of Kz 41 in January reports nothing."""
		on_invoice = ["Sales Invoice:EU-41", "Sales Invoice:EU-42", "Sales Invoice:EU-21"]
		on_supply = ["Sales Invoice:EU-44", "Sales Invoice:EU-49"]
		self.assertEqual(self.vouchers(PeriodBasis.SERVICE_DATE, DECEMBER), on_invoice)
		self.assertTrue(set(on_supply) <= set(self.vouchers(PeriodBasis.SERVICE_DATE, NOVEMBER)))
		self.assertEqual(self.vouchers(PeriodBasis.POSTING_DATE, DECEMBER), on_invoice + on_supply)
		for basis in PeriodBasis:
			with self.subTest(basis=basis):
				january = self.reported(basis, JANUARY)
				self.assertEqual(set(january) & {"41", "42", "21", "44", "49"}, set())

	def test_the_tax_free_supplies_are_reported_with_their_amounts(self):
		self.assertEqual(
			{k: v for k, v in self.reported(PeriodBasis.POSTING_DATE, DECEMBER).items() if k != "83"},
			{
				"41": Decimal("500"),
				"42": Decimal("300"),
				"21": Decimal("400"),
				"44": Decimal("20000"),
				"49": Decimal("15000"),
			},
		)
