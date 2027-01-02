from datetime import date, datetime
from decimal import Decimal
from unittest import TestCase

from steuerbote.steuerbote.doctype.vat_return.late import (
	BOOKED_AFTER_FILING,
	CANCELLED_AFTER_FILING,
	CHANGED_AMOUNT,
	CHANGED_SINCE_FILING,
	MOVED_HERE,
	MOVED_TO,
	NEEDS_CORRECTION,
	NOT_COMPARED,
	OTHER_TAXATION,
	OUTSIDE_MOVED_HERE,
	OUTSIDE_NEEDS_CORRECTION,
	REPORTED_BY_CORRECTION,
	Row,
	change_rows,
	correction_rows,
	current_rows,
	filed_rows,
	not_compared_row,
)
from steuerbote.ustva.assignment import Booking, Change, Placement
from steuerbote.ustva.period import Period

JULY = Period.month(2026, 7)
AUGUST = Period.month(2026, 8)
SEPTEMBER = Period.month(2026, 9)
BOOKED = datetime(2026, 9, 5, 9, 30)


def placement(
	tax_period: Period | None,
	period: Period | None,
	late: bool,
	voucher: str = "Sales Invoice:SINV-1",
	cancellation: bool = False,
):
	booking = Booking(
		"8400", voucher, date(2026, 9, 5), BOOKED, credit=Decimal("100.00"), cancellation=cancellation
	)
	return Placement(booking, date(2026, 7, 31), tax_period, period, late)


class CurrentRowsTest(TestCase):
	def test_a_booking_moved_into_the_period_is_reported_there(self):
		self.assertEqual(
			current_rows([placement(JULY, AUGUST, late=True)], AUGUST),
			[Row(JULY, BOOKED_AFTER_FILING, MOVED_HERE, ("Juli 2026",), "Sales Invoice", "SINV-1", BOOKED)],
		)

	def test_a_booking_for_an_earlier_filed_period_asks_for_its_corrected_return(self):
		(row,) = current_rows([placement(JULY, JULY, late=True)], SEPTEMBER)
		self.assertEqual((row.period, row.template, row.values), (JULY, NEEDS_CORRECTION, ("Juli 2026",)))
		self.assertTrue(row.needs_correction)

	def test_leaves_out_what_another_period_reports_and_what_is_not_late(self):
		self.assertEqual(
			current_rows(
				[
					placement(JULY, AUGUST, late=True),
					placement(JULY, JULY, late=False),
					placement(None, None, late=False),
					placement(SEPTEMBER, SEPTEMBER, late=True),
				],
				SEPTEMBER,
			),
			[],
		)


class FiledRowsTest(TestCase):
	def test_names_where_each_late_booking_of_the_period_went(self):
		rows = filed_rows(
			[
				placement(JULY, AUGUST, late=True, voucher="Sales Invoice:SINV-1"),
				placement(JULY, JULY, late=True, voucher="Journal Entry:JV-2"),
				placement(AUGUST, AUGUST, late=True, voucher="Sales Invoice:SINV-3"),
				placement(JULY, JULY, late=False, voucher="Sales Invoice:SINV-4"),
			],
			JULY,
		)
		self.assertEqual(
			[(row.voucher_no, row.template, row.values) for row in rows],
			[("SINV-1", MOVED_TO, ("August 2026",)), ("JV-2", NEEDS_CORRECTION, ("Juli 2026",))],
		)
		self.assertFalse(rows[0].needs_correction)


class CancellationRowsTest(TestCase):
	"""A voucher cancelled after the filing of its period is named as a cancellation, wherever it is reported."""

	def test_on_the_current_return(self):
		moved, kept = current_rows(
			[
				placement(JULY, SEPTEMBER, late=True, cancellation=True),
				placement(AUGUST, AUGUST, late=True, voucher="Journal Entry:JV-2", cancellation=True),
			],
			SEPTEMBER,
		)
		self.assertEqual((moved.kind, moved.template), (CANCELLED_AFTER_FILING, MOVED_HERE))
		self.assertEqual((kept.kind, kept.template), (CANCELLED_AFTER_FILING, NEEDS_CORRECTION))
		self.assertTrue(kept.needs_correction)

	def test_on_the_filed_return(self):
		(row,) = filed_rows([placement(JULY, JULY, late=True, cancellation=True)], JULY)
		self.assertEqual((row.kind, row.template), (CANCELLED_AFTER_FILING, NEEDS_CORRECTION))


class CorrectionRowsTest(TestCase):
	"""A corrected return names the bookings of its own period made after the filing it corrects, which it reports."""

	def test_names_the_late_bookings_of_its_period_it_reports(self):
		rows = correction_rows(
			[
				placement(JULY, JULY, late=True, voucher="Sales Invoice:SINV-1"),
				placement(JULY, JULY, late=True, voucher="Journal Entry:JV-2", cancellation=True),
				placement(JULY, AUGUST, late=True, voucher="Sales Invoice:SINV-3"),
				placement(AUGUST, AUGUST, late=True, voucher="Sales Invoice:SINV-4"),
				placement(JULY, JULY, late=False, voucher="Sales Invoice:SINV-5"),
			],
			JULY,
		)
		self.assertEqual(
			[(row.voucher_no, row.kind, row.template, row.values) for row in rows],
			[
				("SINV-1", BOOKED_AFTER_FILING, REPORTED_BY_CORRECTION, ("Juli 2026",)),
				("JV-2", CANCELLED_AFTER_FILING, REPORTED_BY_CORRECTION, ("Juli 2026",)),
			],
		)
		self.assertFalse(any(row.needs_correction for row in rows))


class ChangeRowsTest(TestCase):
	def test_names_the_amount_filed_and_the_amount_now(self):
		(row,) = change_rows(
			JULY, [Change("81", Decimal("1000.00"), Decimal("1500.00"))], lambda amount: f"{amount} €"
		)
		self.assertEqual(
			row, Row(JULY, CHANGED_SINCE_FILING, CHANGED_AMOUNT, ("81", "1000.00 €", "1500.00 €"))
		)
		self.assertTrue(row.needs_correction)

	def test_a_year_of_another_taxation_is_named_and_needs_no_correction(self):
		row = not_compared_row(JULY, "Ist")
		self.assertEqual(
			(row.period, row.kind, row.template, row.values),
			(JULY, NOT_COMPARED, OTHER_TAXATION, ("2026", "Ist")),
		)
		self.assertFalse(row.needs_correction)


class OutsideTest(TestCase):
	"""A period filed outside Steuerbote, before the start of its books, is corrected where it was filed."""

	def test_a_booking_for_it_names_where_its_correction_goes(self):
		(row,) = current_rows([placement(JULY, JULY, late=True)], SEPTEMBER, outside={JULY})
		self.assertEqual((row.template, row.values), (OUTSIDE_NEEDS_CORRECTION, ("Juli 2026",)))
		self.assertTrue(row.needs_correction)

	def test_a_booking_moved_out_of_it_is_reported_here(self):
		(row,) = current_rows([placement(JULY, AUGUST, late=True)], AUGUST, outside={JULY})
		self.assertEqual((row.template, row.values), (OUTSIDE_MOVED_HERE, ("Juli 2026",)))
		self.assertFalse(row.needs_correction)
