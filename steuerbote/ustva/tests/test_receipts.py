from dataclasses import replace
from datetime import date
from decimal import Decimal
from functools import partial
from unittest import TestCase
from unittest.mock import Mock

from steuerbote.ustva import calculation, receipts
from steuerbote.ustva.calculation import LedgerLine
from steuerbote.ustva.mapping import AccountRule, Mapping, Side, Taxation, TaxCheck
from steuerbote.ustva.receipts import (
	Receipt,
	ReceiptCheck,
	Receipts,
	Transfer,
	TransferLine,
	transfer_pairs,
)
from steuerbote.ustva.tests.vat_share import tax_of_payment

calculate = partial(calculation.calculate, tax_of_payment=tax_of_payment)
check_receipts = partial(receipts.check_receipts, tax_of_payment=tax_of_payment)


def d(value: str) -> Decimal:
	return Decimal(value)


MAPPING = Mapping(
	"SKR03",
	(
		AccountRule("8400", "81", Side.CREDIT),
		AccountRule("8300", "86", Side.CREDIT),
		AccountRule("1776", "81", Side.CREDIT, base_from_tax=True),
		AccountRule("1771", "86", Side.CREDIT, base_from_tax=True),
	),
	(
		TaxCheck("Umsatzsteuer 19 %", ("8400",), ("1766",)),
		TaxCheck("Umsatzsteuer 7 %", ("8300",), ("1761",)),
	),
	taxation=Taxation.IST,
)
DAY = date(2027, 1, 8)


def receipt(
	payment: str,
	invoice: str,
	allocated: str,
	tax: dict[str, str],
	before: dict[str, str] | None = None,
	settles: bool = True,
) -> Receipt:
	return Receipt(
		payment=f"Payment Entry:{payment}",
		posting_date=DAY,
		invoice=invoice,
		allocated=d(allocated),
		invoice_tax={account: d(amount) for account, amount in tax.items()},
		transferred_before={account: d(amount) for account, amount in (before or {}).items()},
		settles=settles,
	)


def pair(
	payment: str, invoice: str, amount: str, not_due: str = "1766", due: str = "1776"
) -> tuple[TransferLine, ...]:
	"""The move of the tax of one invoice and rate in the table of taxes of a Payment Entry: Deduct on the account not
	yet due, Add on the due one, with the name of the invoice in the description."""
	return (
		TransferLine(
			f"Payment Entry:{payment}", not_due, "Actual", False, "Deduct", d(amount), f"Umbuchung {invoice}"
		),
		TransferLine(
			f"Payment Entry:{payment}", due, "Actual", False, "Add", d(amount), f"Umbuchung {invoice}"
		),
	)


def checked(receipts: tuple[Receipt, ...], transfers: tuple[TransferLine, ...]):
	return check_receipts(Receipts(receipts, transfers), MAPPING)


class TransferPairsTest(TestCase):
	def test_pairs_the_account_not_yet_due_with_the_due_one_and_the_rate(self):
		pairs = transfer_pairs(MAPPING)
		self.assertEqual(
			[(p.not_due, p.due, p.rate, p.kennzahl) for p in pairs],
			[
				("1766", ("1776",), d("19"), "81"),
				("1761", ("1771",), d("7"), "86"),
			],
		)

	def test_a_soll_mapping_has_none(self):
		soll = Mapping(
			"SKR03",
			(AccountRule("8400", "81", Side.CREDIT),),
			(TaxCheck("Umsatzsteuer 19 %", ("8400",), ("1776",)),),
		)
		self.assertEqual(transfer_pairs(soll), ())


class TransferCheckTest(TestCase):
	"""Je Zahlung, Rechnung und Satz the move of the tax is checked on the cent, without tolerance; the share of a part
	payment is rounded to cents half up (DATEV Dok.-Nr. 1080673, § 13 Absatz 1 Nummer 1 Buchstabe b UStG)."""

	def test_a_full_payment_moves_the_whole_tax(self):
		checks, rows = checked(
			(receipt("PE-1", "RE-1", "1190.00", {"1766": "190.00"}),), pair("PE-1", "RE-1", "190.00")
		)
		self.assertEqual(
			[check.label for check in checks],
			[
				"Umbuchung 19 %",
				"Umbuchung 7 %",
				"Nicht fällige Umsatzsteuer 19 % gegen offene Posten",
				"Nicht fällige Umsatzsteuer 7 % gegen offene Posten",
			],
		)
		self.assertTrue(all(check.passed for check in checks))
		self.assertEqual(checks[0].computed_tax, d("190.00"))
		self.assertEqual(checks[0].booked_tax, d("190.00"))
		self.assertEqual(checks[0].tolerance, d("0"))
		self.assertEqual(checks[0].base_accounts, ("1766",))
		self.assertEqual(checks[0].tax_accounts, ("1776",))
		self.assertEqual(
			rows,
			(
				ReceiptCheck(
					"Payment Entry:PE-1",
					"RE-1",
					(Transfer(d("19"), "1766", d("190.00"), d("190.00")),),
					derived_base=d("1000.00"),
					received_base=d("1000.00"),
				),
			),
		)
		self.assertEqual(rows[0].difference, d("0.00"))

	def test_a_part_payment_moves_the_tax_share_of_its_amount(self):
		checks, rows = checked(
			(receipt("PE-1", "RE-1", "595.00", {"1766": "190.00"}, settles=False),),
			pair("PE-1", "RE-1", "95.00"),
		)
		self.assertTrue(checks[0].passed)
		self.assertEqual(rows[0].transfers, (Transfer(d("19"), "1766", d("95.00"), d("95.00")),))
		self.assertEqual((rows[0].derived_base, rows[0].received_base), (d("500.00"), d("500.00")))

	def test_the_payment_that_settles_moves_the_rest_so_the_moves_add_up_to_the_tax(self):
		"""999.99 plus 190.00 tax: 595.00 move 95.00, the rest of 594.99 moves the other 95.00, not its share of 94.998."""
		first = receipt("PE-1", "RE-1", "595.00", {"1766": "190.00"}, settles=False)
		rest = receipt("PE-2", "RE-1", "594.99", {"1766": "190.00"}, {"1766": "95.00"})
		checks, rows = checked(
			(first, rest), (*pair("PE-1", "RE-1", "95.00"), *pair("PE-2", "RE-1", "95.00"))
		)
		self.assertTrue(checks[0].passed)
		self.assertEqual(rows[1].transfers, (Transfer(d("19"), "1766", d("95.00"), d("95.00")),))
		self.assertEqual((rows[1].derived_base, rows[1].received_base), (d("500.00"), d("499.99")))
		self.assertEqual(rows[1].difference, d("0.01"))

	def test_a_move_a_cent_off_is_a_deviation_naming_the_payment(self):
		checks, rows = checked(
			(receipt("PE-1", "RE-1", "1190.00", {"1766": "190.00"}),), pair("PE-1", "RE-1", "189.99")
		)
		self.assertFalse(checks[0].passed)
		self.assertEqual(
			[(dev.voucher, dev.computed_tax, dev.booked_tax) for dev in checks[0].deviations],
			[("Payment Entry:PE-1", d("190.00"), d("189.99"))],
		)
		self.assertEqual(rows[0].transfers[0].difference, d("-0.01"))

	def test_a_missing_move_is_a_deviation(self):
		checks, rows = checked((receipt("PE-1", "RE-1", "1190.00", {"1766": "190.00"}),), ())
		self.assertEqual(
			[(dev.voucher, dev.computed_tax, dev.booked_tax) for dev in checks[0].deviations],
			[("Payment Entry:PE-1", d("190.00"), d("0.00"))],
		)
		self.assertEqual((rows[0].derived_base, rows[0].received_base), (d("0.00"), d("1190.00")))

	def test_the_two_rows_of_a_move_must_agree(self):
		lines = (pair("PE-1", "RE-1", "190.00")[0], pair("PE-1", "RE-1", "180.00")[1])
		checks, _rows = checked((receipt("PE-1", "RE-1", "1190.00", {"1766": "190.00"}),), lines)
		self.assertEqual(
			[(dev.voucher, dev.computed_tax, dev.booked_tax) for dev in checks[0].deviations],
			[("Payment Entry:PE-1", d("190.00"), d("180.00"))],
		)

	def test_one_payment_on_two_invoices_finds_each_move_by_the_name_in_its_description(self):
		receipts = (
			receipt("PE-1", "RE-1", "1190.00", {"1766": "190.00"}),
			receipt("PE-1", "RE-2", "107.00", {"1761": "7.00"}),
		)
		transfers = (*pair("PE-1", "RE-1", "190.00"), *pair("PE-1", "RE-2", "7.00", "1761", "1771"))
		checks, rows = checked(receipts, transfers)
		self.assertTrue(all(check.passed for check in checks))
		self.assertEqual(
			[(row.invoice, row.transfers[0].booked) for row in rows],
			[("RE-1", d("190.00")), ("RE-2", d("7.00"))],
		)
		self.assertEqual(checks[1].computed_tax, d("7.00"))

	def test_a_name_is_matched_as_a_whole_word_only(self):
		"""RE-1 is not RE-1-1: a move whose description names another invoice moves nothing for RE-1."""
		lines = tuple(
			TransferLine(
				line.payment,
				line.account,
				line.charge_type,
				False,
				line.add_deduct,
				line.amount,
				"Umbuchung RE-1-1",
			)
			for line in pair("PE-1", "RE-1", "190.00")
		)
		checks, _rows = checked((receipt("PE-1", "RE-1", "1190.00", {"1766": "190.00"}),), lines)
		self.assertEqual([dev.booked_tax for dev in checks[0].deviations], [d("0.00")])

	def test_the_check_has_no_tolerance_whatever_the_tolerance_per_voucher(self):
		checks, _rows = checked(
			(receipt("PE-1", "RE-1", "1190.00", {"1766": "190.00"}),), pair("PE-1", "RE-1", "190.01")
		)
		self.assertEqual(checks[0].tolerance, d("0"))
		self.assertEqual(len(checks[0].deviations), 1)

	def test_without_receipts_every_check_passes_empty(self):
		checks, rows = checked((), ())
		self.assertEqual(rows, ())
		self.assertEqual(
			[(check.computed_tax, check.booked_tax, check.postings) for check in checks],
			[(d("0.00"), d("0.00"), 0)] * 4,
		)


class ValuesTest(TestCase):
	def test_a_receipt_takes_decimals_only(self):
		with self.assertRaises(TypeError):
			Receipt("Payment Entry:PE-1", DAY, "RE-1", 1190.0, {"1766": d("190.00")}, {}, True)  # type: ignore[arg-type]
		with self.assertRaises(TypeError):
			TransferLine("Payment Entry:PE-1", "1766", "Actual", False, "Deduct", 190.0, "RE-1")  # type: ignore[arg-type]

	def test_a_transfer_line_adds_or_deducts(self):
		with self.assertRaisesRegex(ValueError, "Add or Deduct"):
			TransferLine("Payment Entry:PE-1", "1766", "Actual", False, "Plus", d("190.00"), "RE-1")


class RoundedShareTest(TestCase):
	"""A part payment whose tax share has no whole cents moves it rounded to cents half up, and the payment that settles
	the invoice moves the rest, so that the moves add up to the tax of the invoice (the operator's assumption, no
	primary source; docs/ustva-kennzahlen.md)."""

	def test_a_part_payment_moves_its_share_rounded(self):
		checks, rows = checked(
			(receipt("PE-1", "RE-1", "100.00", {"1766": "190.00"}, settles=False),),
			pair("PE-1", "RE-1", "15.97"),
		)
		self.assertTrue(all(check.passed for check in checks))
		self.assertEqual(rows[0].transfers, (Transfer(d("19"), "1766", d("15.97"), d("15.97")),))
		self.assertEqual(checks[0].computed_tax, d("15.97"))

	def test_a_move_a_cent_off_the_share_rounded_is_a_deviation(self):
		for moved in ("15.96", "15.98"):
			with self.subTest(moved=moved):
				checks, _rows = checked(
					(receipt("PE-1", "RE-1", "100.00", {"1766": "190.00"}, settles=False),),
					pair("PE-1", "RE-1", moved),
				)
				self.assertEqual(
					[(dev.voucher, dev.computed_tax, dev.booked_tax) for dev in checks[0].deviations],
					[("Payment Entry:PE-1", d("15.97"), d(moved))],
				)

	def test_three_payments_move_the_shares_rounded_and_the_rest(self):
		"""1,190.00 paid as 100.00, 500.00 and 590.00: 15.97, 79.83 and the rest 94.20, together 190.00."""
		receipts = (
			receipt("PE-1", "RE-1", "100.00", {"1766": "190.00"}, settles=False),
			receipt("PE-2", "RE-1", "500.00", {"1766": "190.00"}, {"1766": "15.97"}, settles=False),
			receipt("PE-3", "RE-1", "590.00", {"1766": "190.00"}, {"1766": "95.80"}),
		)
		transfers = (
			*pair("PE-1", "RE-1", "15.97"),
			*pair("PE-2", "RE-1", "79.83"),
			*pair("PE-3", "RE-1", "94.20"),
		)
		checks, rows = checked(receipts, transfers)
		self.assertTrue(all(check.passed for check in checks))
		self.assertEqual([row.transfers[0].expected for row in rows], [d("15.97"), d("79.83"), d("94.20")])
		self.assertEqual(checks[0].computed_tax, d("190.00"))

	def test_a_part_payment_whose_share_exceeds_what_is_left_of_the_tax_is_expected_to_move_what_is_left(
		self,
	):
		"""11.90 paid as 0.16, 11.73 and 0.01: earlier moves of 1.89 leave 0.01 of the tax of 1.90, so a move of the share
		of the second payment, 1.87, takes more than the invoice owes."""
		part = receipt("PE-2", "RE-1", "11.73", {"1766": "1.90"}, {"1766": "1.89"}, settles=False)
		checks, rows = checked((part,), pair("PE-2", "RE-1", "1.87"))
		self.assertEqual(rows[0].transfers, (Transfer(d("19"), "1766", d("0.01"), d("1.87")),))
		self.assertFalse(checks[0].passed)
		checks, _rows = checked((part,), pair("PE-2", "RE-1", "0.01"))
		self.assertTrue(checks[0].passed)

	def test_the_function_gets_the_number_of_the_earlier_payments(self):
		"""Ten payments of 0.60 of an invoice of 6.01 with 0.96 tax: the shares of the first nine, 0.10 each, leave 0.06
		for the tenth, which the rounding of the shares explains only with their number."""
		tenth = replace(
			receipt("PE-10", "RE-1", "0.60", {"1766": "0.96"}, {"1766": "0.90"}, settles=False), earlier=9
		)
		for received in (tenth, replace(tenth, allocated=d("-0.60"))):
			with self.subTest(allocated=received.allocated):
				function = Mock(side_effect=tax_of_payment)
				receipts.check_receipts(Receipts((received,)), MAPPING, function)
				self.assertEqual([call.kwargs["earlier"] for call in function.call_args_list], [9])
		checks, _rows = checked((tenth,), pair("PE-10", "RE-1", "0.06"))
		self.assertTrue(checks[0].passed)

	def test_a_part_paid_back_is_expected_to_take_its_share_back(self):
		"""119.00 of an invoice whose payments moved 100.00 go back to the customer: 19.00 of the tax with them, and never
		more than was moved."""
		for transferred, expected in (("100.00", "-19.00"), ("10.00", "-10.00")):
			with self.subTest(transferred=transferred):
				back = receipt(
					"PE-2", "RE-1", "-119.00", {"1766": "190.00"}, {"1766": transferred}, settles=False
				)
				_checks, rows = checked((back,), pair("PE-2", "RE-1", expected))
				self.assertEqual(rows[0].transfers, (Transfer(d("19"), "1766", d(expected), d(expected)),))

	def test_a_part_of_a_credit_note_is_expected_to_move_its_share(self):
		note = receipt("PE-2", "GS-1", "-119.00", {"1766": "-190.00"}, settles=False)
		_checks, rows = checked((note,), pair("PE-2", "GS-1", "-19.00"))
		self.assertEqual(rows[0].transfers, (Transfer(d("19"), "1766", d("-19.00"), d("-19.00")),))

	def test_a_credit_note_settled_with_its_invoice_moves_its_tax_back(self):
		"""1,071.00 received on 1,190.00 less a credit note of 119.00: 190.00 and -19.00, together 171.00."""
		invoice = receipt("PE-1", "RE-1", "1190.00", {"1766": "190.00"})
		note = receipt("PE-1", "GS-1", "-119.00", {"1766": "-19.00"})
		lines = (*pair("PE-1", "RE-1", "190.00"), *pair("PE-1", "GS-1", "-19.00"))
		checks, rows = checked((invoice, note), lines)
		self.assertTrue(checks[0].passed)
		self.assertEqual(sum(row.derived_base for row in rows), d("900.00"))

	def test_a_settling_payment_after_moves_beyond_the_tax_is_expected_to_take_them_back(self):
		paid = receipt("PE-2", "RE-1", "595.00", {"1766": "190.00"}, {"1766": "200.00"})
		checks, rows = checked((paid,), pair("PE-2", "RE-1", "95.00"))
		self.assertEqual(rows[0].transfers, (Transfer(d("19"), "1766", d("-10.00"), d("95.00")),))
		self.assertFalse(checks[0].passed)

	def test_a_part_payment_at_7_percent_moves_its_share_rounded(self):
		checks, rows = checked(
			(receipt("PE-1", "RE-1", "100.00", {"1761": "70.00"}, settles=False),),
			pair("PE-1", "RE-1", "6.54", "1761", "1771"),
		)
		self.assertTrue(all(check.passed for check in checks))
		self.assertEqual(rows[0].transfers, (Transfer(d("7"), "1761", d("6.54"), d("6.54")),))


class WithoutExpectationTest(TestCase):
	"""A part payment that pays an invoice of two rates in part has no expected move until a Steuerberatung names the
	rule with its source: it is not compared here but held as a case of its own."""

	def test_a_part_payment_of_an_invoice_with_two_rates_has_no_expected_move(self):
		checks, rows = checked(
			(receipt("PE-1", "RE-1", "595.00", {"1766": "95.00", "1761": "7.00"}, settles=False),),
			pair("PE-1", "RE-1", "95.00"),
		)
		self.assertTrue(all(check.passed for check in checks))
		self.assertEqual([transfer.expected for transfer in rows[0].transfers], [None, None])

	def test_a_part_payment_of_an_invoice_with_a_part_without_tax_not_yet_due_has_no_expected_move(self):
		"""RE-1: 1,000.00 at 19 % on 8400 with 190.00 on 1766, and 500.00 tax-free on 8120. The 1,190.00 received do not
		say how much of them is the Entgelt at 19 %."""
		part = replace(
			receipt("PE-1", "RE-1", "1190.00", {"1766": "190.00"}, settles=False),
			invoice_accounts=("1766", "8120", "8400"),
		)
		for moved in ("190.00", "133.79"):
			with self.subTest(moved=moved):
				checks, rows = check_receipts(Receipts((part,), pair("PE-1", "RE-1", moved)), CASES)
				self.assertTrue(all(check.passed for check in checks))
				self.assertEqual(rows[0].transfers, (Transfer(d("19"), "1766", None, d(moved)),))

	def test_a_part_payment_of_an_invoice_whose_accounts_all_take_its_rate_keeps_its_share(self):
		part = replace(
			receipt("PE-1", "RE-1", "595.00", {"1766": "190.00"}, settles=False),
			invoice_accounts=("1766", "8400"),
		)
		checks, rows = checked((part,), pair("PE-1", "RE-1", "95.00"))
		self.assertTrue(all(check.passed for check in checks))
		self.assertEqual(rows[0].transfers, (Transfer(d("19"), "1766", d("95.00"), d("95.00")),))

	def test_a_settling_payment_of_an_invoice_with_a_part_without_tax_not_yet_due_moves_the_rest(self):
		paid = replace(
			receipt("PE-1", "RE-1", "1690.00", {"1766": "190.00"}), invoice_accounts=("1766", "8120", "8400")
		)
		checks, rows = check_receipts(Receipts((paid,), pair("PE-1", "RE-1", "190.00")), CASES)
		self.assertTrue(all(check.passed for check in checks))
		self.assertEqual(rows[0].transfers, (Transfer(d("19"), "1766", d("190.00"), d("190.00")),))

	def test_a_settling_payment_of_an_invoice_with_two_rates_moves_the_rest_of_each(self):
		receipts = (receipt("PE-1", "RE-1", "702.00", {"1766": "95.00", "1761": "7.00"}),)
		transfers = (*pair("PE-1", "RE-1", "95.00"), *pair("PE-1", "RE-1", "7.00", "1761", "1771"))
		checks, rows = checked(receipts, transfers)
		self.assertTrue(all(check.passed for check in checks))
		self.assertEqual((rows[0].derived_base, rows[0].received_base), (d("600.00"), d("600.00")))


class PairsOfOtherChecksTest(TestCase):
	def test_a_check_whose_bases_take_no_base_from_tax_has_no_pair(self):
		mapping = Mapping(
			"SKR03",
			(
				*MAPPING.rules,
				AccountRule("3123", "46", Side.DEBIT, Decimal("19")),
			),
			(*MAPPING.checks, TaxCheck("Umsatzsteuer nach § 13b UStG 19 %", ("3123",), ("1787",))),
			taxation=Taxation.IST,
		)
		self.assertEqual([pair.not_due for pair in transfer_pairs(mapping)], ["1766", "1761"])


class DeductRowTest(TestCase):
	def test_a_deduct_row_that_misses_the_move_is_a_deviation_too(self):
		"""The Add row moves the right tax to the due account, but the Deduct row takes less from the account not yet due."""
		lines = (pair("PE-1", "RE-1", "180.00")[0], pair("PE-1", "RE-1", "190.00")[1])
		checks, _rows = checked((receipt("PE-1", "RE-1", "1190.00", {"1766": "190.00"}),), lines)
		self.assertEqual(
			[(dev.voucher, dev.computed_tax, dev.booked_tax) for dev in checks[0].deviations],
			[("Payment Entry:PE-1", d("190.00"), d("180.00"))],
		)


def payment_lines(payment: str, amount: str, transfer: str) -> list[LedgerLine]:
	voucher = f"Payment Entry:{payment}"
	return [
		LedgerLine("1200", d(amount), d("0"), voucher),
		LedgerLine("1400", d("0"), d(amount), voucher),
		LedgerLine("1766", d(transfer), d("0"), voucher),
		LedgerLine("1776", d("0"), d(transfer), voucher),
	]


class CalculateWithReceiptsTest(TestCase):
	"""calculate() takes the payments received bei Ist and only then, and their checks join the Verprobungen."""

	def test_bei_ist_the_payments_are_needed(self):
		with self.assertRaisesRegex(ValueError, "bei Ist calculate needs the payments received"):
			calculate(payment_lines("PE-1", "1190.00", "190.00"), MAPPING)

	def test_bei_ist_the_tax_of_a_payment_is_never_computed_without_its_function(self):
		with self.assertRaisesRegex(ValueError, "bei Ist calculate needs the function"):
			calculation.calculate([], MAPPING, receipts=Receipts())

	def test_under_soll_no_payments_are_given(self):
		soll = Mapping(
			"SKR03",
			(AccountRule("8400", "81", Side.CREDIT),),
			(TaxCheck("Umsatzsteuer 19 %", ("8400",), ("1776",)),),
		)
		with self.assertRaisesRegex(ValueError, "the payments received are only for Ist"):
			calculate([], soll, receipts=Receipts())
		with self.assertRaisesRegex(ValueError, "after years bei Ist calculate needs the payments received"):
			calculate([], replace(soll, ist_invoices=()))
		self.assertEqual(calculate([], soll).receipts, ())

	def test_the_checks_of_the_moves_follow_the_verprobungen_and_the_rows_are_in_the_result(self):
		receipts = Receipts(
			(receipt("PE-1", "RE-1", "1190.00", {"1766": "190.00"}),), pair("PE-1", "RE-1", "190.00")
		)
		result = calculate(payment_lines("PE-1", "1190.00", "190.00"), MAPPING, receipts=receipts)
		self.assertEqual(
			[check.label for check in result.checks],
			[
				"Umsatzsteuer 19 %",
				"Umsatzsteuer 7 %",
				"Fällige Umsatzsteuer 19 %",
				"Fällige Umsatzsteuer 7 %",
				"Umbuchung 19 %",
				"Umbuchung 7 %",
				"Nicht fällige Umsatzsteuer 19 % gegen offene Posten",
				"Nicht fällige Umsatzsteuer 7 % gegen offene Posten",
			],
		)
		self.assertTrue(result.checks[4].passed)
		self.assertEqual(
			[(row.payment, row.invoice, row.difference) for row in result.receipts],
			[("Payment Entry:PE-1", "RE-1", d("0.00"))],
		)
		self.assertEqual(result.reported("81"), d("1000"))

	def test_a_move_a_cent_off_holds_the_return_whatever_the_tolerance_per_voucher(self):
		receipts = Receipts(
			(receipt("PE-1", "RE-1", "1190.00", {"1766": "190.00"}),), pair("PE-1", "RE-1", "189.99")
		)
		lines = payment_lines("PE-1", "1190.00", "189.99")
		result = calculate(lines, MAPPING, receipts=receipts, tolerance=d("0.05"))
		moves = next(check for check in result.checks if check.label == "Umbuchung 19 %")
		self.assertEqual(
			[(dev.voucher, dev.difference) for dev in moves.deviations], [("Payment Entry:PE-1", d("-0.01"))]
		)
		self.assertFalse(result.ready)


def open_invoice(
	invoice: str, tax: dict[str, str], moved: dict[str, str] | None = None, settled: bool = False
):
	from steuerbote.ustva.receipts import OpenInvoice

	return OpenInvoice(
		invoice,
		{account: d(amount) for account, amount in tax.items()},
		{account: d(amount) for account, amount in (moved or {}).items()},
		settled,
	)


def open_items(invoices, balances: dict[str, str], opening: dict[str, str] | None = None):
	"""The checks of the open items, by label."""
	checks, _rows = check_receipts(
		Receipts(
			open_invoices=tuple(invoices),
			not_due_balances={a: d(b) for a, b in balances.items()},
			opening_balances={a: d(b) for a, b in (opening or {}).items()},
		),
		MAPPING,
	)
	return {check.label: check for check in checks if "offene Posten" in check.label}


class OpenItemsTest(TestCase):
	"""At the end of the period the balance of each account not yet due is the tax not yet due of the Sales Invoices
	open on that day, per rate (tax on „Umsatzsteuer nicht fällig“ until the payment, DATEV Dok.-Nr. 1080673), without
	tolerance; every difference is a deviation naming the invoice it hangs on."""

	LABEL = "Nicht fällige Umsatzsteuer 19 % gegen offene Posten"

	def test_one_check_per_rate_with_tolerance_zero(self):
		checks = open_items((), {})
		self.assertEqual(list(checks), [self.LABEL, "Nicht fällige Umsatzsteuer 7 % gegen offene Posten"])
		self.assertTrue(all(check.passed and check.tolerance == d("0") for check in checks.values()))
		self.assertEqual(
			(checks[self.LABEL].base_accounts, checks[self.LABEL].tax_accounts), (("1766",), ("1766",))
		)

	def test_the_same_month_without_an_error_has_no_finding(self):
		invoices = (
			open_invoice("RE-1", {"1766": "190.00"}, {"1766": "95.00"}),
			open_invoice("RE-2", {"1766": "38.00"}),
			open_invoice("RE-3", {"1766": "19.00"}, {"1766": "19.00"}, settled=True),
		)
		check = open_items(invoices, {"1766": "133.00"})[self.LABEL]
		self.assertTrue(check.passed)
		self.assertEqual(
			(check.computed_tax, check.booked_tax, check.postings), (d("133.00"), d("133.00"), 2)
		)

	def test_a_month_with_a_missing_move_names_the_settled_invoice(self):
		"""The deviation names the invoice by its voucher key, as every deviation of the return names its voucher."""
		invoices = (open_invoice("RE-1", {"1766": "190.00"}, settled=True),)
		check = open_items(invoices, {"1766": "190.00"})[self.LABEL]
		self.assertEqual(
			[(dev.voucher, dev.computed_tax, dev.booked_tax) for dev in check.deviations],
			[("Sales Invoice:RE-1", d("0.00"), d("190.00"))],
		)

	def test_a_settled_invoice_with_a_rest_of_a_cent_is_a_deviation(self):
		invoices = (open_invoice("RE-1", {"1766": "190.00"}, {"1766": "189.99"}, settled=True),)
		check = open_items(invoices, {"1766": "0.01"})[self.LABEL]
		self.assertEqual(
			[(dev.voucher, dev.difference) for dev in check.deviations], [("Sales Invoice:RE-1", d("0.01"))]
		)

	def test_a_reduction_booked_on_the_account_leaves_a_settled_invoice_without_a_rest(self):
		"""1,190.00 paid with 2 % cash discount: 3.80 of the tax go with the discount and 186.20 are moved."""
		invoice = replace(
			open_invoice("RE-1", {"1766": "190.00"}, {"1766": "186.20"}, settled=True),
			reduced={"1766": d("3.80")},
		)
		self.assertTrue(open_items((invoice,), {"1766": "0.00"})[self.LABEL].passed)
		lost = replace(open_invoice("RE-2", {"1766": "190.00"}, settled=True), reduced={"1766": d("190.00")})
		self.assertTrue(open_items((lost,), {"1766": "0.00"})[self.LABEL].passed)

	def test_the_cents_of_rounded_shares_beside_a_credit_note_are_no_deviation(self):
		"""The tax of 119.04 less a credit note of 23.82 is 15.21, the share of the 95.22 paid 15.20."""
		invoice = open_invoice("RE-1", {"1766": "15.21"}, {"1766": "15.20"}, settled=True)
		self.assertFalse(open_items((invoice,), {"1766": "0.01"})[self.LABEL].passed)
		rounded = replace(invoice, rounding=d("0.01"))
		self.assertTrue(open_items((rounded,), {"1766": "0.01"})[self.LABEL].passed)
		beyond = replace(rounded, transferred={"1766": d("15.19")})
		self.assertFalse(open_items((beyond,), {"1766": "0.02"})[self.LABEL].passed)

	def test_an_amount_owed_back_to_the_customer_keeps_its_tax_until_the_refund(self):
		"""A credit note of 238.00 after the full payment: the customer has 238.00 to come, whose 38.00 tax was moved."""
		invoice = replace(
			open_invoice("RE-1", {"1766": "152.00"}, {"1766": "190.00"}, settled=True), refundable=True
		)
		check = open_items((invoice,), {"1766": "-38.00"})[self.LABEL]
		self.assertTrue(check.passed)
		self.assertEqual((check.computed_tax, check.booked_tax), (d("-38.00"), d("-38.00")))
		left = replace(invoice, transferred={"1766": d("100.00")})
		self.assertFalse(open_items((left,), {"1766": "52.00"})[self.LABEL].passed)

	def test_the_opening_balance_of_the_account_is_no_difference(self):
		"""The tax not yet due a company brings into its books by an opening entry belongs to no Sales Invoice."""
		check = open_items((), {"1766": "1900.00"}, {"1766": "1900.00"})[self.LABEL]
		self.assertTrue(check.passed)
		self.assertEqual((check.computed_tax, check.booked_tax), (d("1900.00"), d("1900.00")))
		self.assertFalse(open_items((), {"1766": "1900.01"}, {"1766": "1900.00"})[self.LABEL].passed)
		self.assertFalse(open_items((), {"1766": "-10.00"}, {"1766": "-10.00"})[self.LABEL].passed)

	def test_an_open_invoice_moved_beyond_its_tax_is_a_deviation(self):
		invoices = (open_invoice("RE-1", {"1766": "190.00"}, {"1766": "200.00"}),)
		check = open_items(invoices, {"1766": "-10.00"})[self.LABEL]
		self.assertEqual(
			[(dev.voucher, dev.difference) for dev in check.deviations], [("Sales Invoice:RE-1", d("-10.00"))]
		)

	def test_a_difference_of_a_cent_no_invoice_explains_is_a_deviation_without_tolerance(self):
		invoices = (open_invoice("RE-1", {"1766": "190.00"}),)
		check = open_items(invoices, {"1766": "190.01"})[self.LABEL]
		self.assertEqual(
			[(dev.voucher, dev.computed_tax, dev.booked_tax) for dev in check.deviations],
			[(None, d("190.00"), d("190.01"))],
		)

	def test_a_credit_note_before_the_payment_lowers_the_tax_not_yet_due(self):
		invoices = (open_invoice("RE-1", {"1766": "171.00"}),)
		self.assertTrue(open_items(invoices, {"1766": "171.00"})[self.LABEL].passed)

	def test_an_invoice_of_two_rates_counts_on_both_accounts(self):
		invoices = (open_invoice("RE-1", {"1766": "95.00", "1761": "7.00"}),)
		checks = open_items(invoices, {"1766": "95.00", "1761": "7.00"})
		self.assertTrue(all(check.passed for check in checks.values()))
		self.assertEqual(checks["Nicht fällige Umsatzsteuer 7 % gegen offene Posten"].computed_tax, d("7.00"))

	def test_open_items_take_decimals_only(self):
		from steuerbote.ustva.receipts import OpenInvoice

		with self.assertRaises(TypeError):
			OpenInvoice("RE-1", {"1766": 190.0}, {}, False)
		with self.assertRaises(TypeError):
			Receipts(not_due_balances={"1766": 190.0})

	def test_calculate_holds_the_return_for_an_open_item_a_cent_off(self):
		receipts = Receipts(
			open_invoices=(open_invoice("RE-1", {"1766": "190.00"}),), not_due_balances={"1766": d("190.01")}
		)
		result = calculate([], MAPPING, receipts=receipts, tolerance=d("0.05"))
		self.assertFalse(next(check for check in result.checks if check.label == self.LABEL).passed)
		self.assertFalse(result.ready)


CASES = Mapping(
	"SKR03",
	(
		*MAPPING.rules,
		AccountRule("8290", "35", Side.CREDIT, tax_rate=d("10.7")),
		AccountRule("8120", "43", Side.CREDIT),
		AccountRule("8125", "43", Side.CREDIT),
	),
	MAPPING.checks,
	taxation=Taxation.IST,
)


def case_receipt(**facts) -> Receipt:
	"""A full payment of RE-1 by a customer, with the facts of a case."""
	return replace(receipt("PE-1", "RE-1", "1190.00", {"1766": "190.00"}), party="Kunde A", **facts)


def advance(payment: str = "PE-2", amount: str = "500.00") -> Receipt:
	"""A payment of a customer that names no invoice."""
	return Receipt(
		payment=f"Payment Entry:{payment}",
		posting_date=DAY,
		invoice="",
		allocated=d("0.00"),
		invoice_tax={},
		transferred_before={},
		settles=False,
		party="Kunde A",
		unallocated=d(amount),
	)


def cases_of(receipts: tuple[Receipt, ...] = (), lines=(), **given) -> list[tuple]:
	"""The cases bei Ist calculate() names: number, voucher, party, facts and amount."""
	result = calculate(list(lines), CASES, receipts=Receipts(receipts, **given))
	return [(case.case.value, case.voucher, case.party, case.facts, case.amount) for case in result.ist_cases]


def posting(account: str, voucher: str | None, amount: str = "100.00") -> LedgerLine:
	return LedgerLine(account, d("0"), d(amount), voucher)


class IstCaseTest(TestCase):
	"""Bei Ist every case of the closed list whose treatment no Steuerberatung has settled with a source is named with
	its number and voucher, and holds the return; none is computed silently."""

	def test_a_full_payment_of_an_invoice_in_euro_is_no_case(self):
		self.assertEqual(cases_of((receipt("PE-1", "RE-1", "1190.00", {"1766": "190.00"}),)), [])

	def test_1_a_payment_that_names_no_invoice(self):
		self.assertEqual(cases_of((advance(),)), [(1, "Payment Entry:PE-2", "Kunde A", (), d("500.00"))])

	def test_1_a_payment_that_names_no_invoice_and_leaves_nothing_not_allocated(self):
		self.assertEqual(
			cases_of((advance(amount="0.00"),)), [(1, "Payment Entry:PE-2", "Kunde A", (), d("0.00"))]
		)

	def test_1_a_payment_allocated_to_a_sales_order_alone(self):
		"""ERPNext counts an amount allocated to a Sales Order as allocated; the reader gives it as an amount not
		allocated to an invoice, with the order it names."""
		order = replace(advance(amount="1190.00"), other_references=("Sales Order:SO-1",))
		self.assertEqual(
			cases_of((order,)), [(1, "Payment Entry:PE-2", "Kunde A", ("Sales Order:SO-1",), d("1190.00"))]
		)

	def test_1_a_payment_of_an_invoice_and_a_sales_order(self):
		share = case_receipt(unallocated=d("500.00"), other_references=("Sales Order:SO-1",))
		self.assertEqual(
			cases_of((share,)), [(1, "Payment Entry:PE-1", "Kunde A", ("Sales Order:SO-1",), d("500.00"))]
		)

	def test_1_a_journal_entry_that_credits_a_customer_without_an_invoice(self):
		journal = replace(advance(), payment="Journal Entry:JV-1")
		self.assertEqual(cases_of((journal,)), [(1, "Journal Entry:JV-1", "Kunde A", (), d("500.00"))])

	def test_1_a_payment_with_an_amount_not_allocated_is_named_once(self):
		second = replace(case_receipt(unallocated=d("10.00")), invoice="RE-2")
		self.assertEqual(
			cases_of((case_receipt(unallocated=d("10.00")), second)),
			[(1, "Payment Entry:PE-1", "Kunde A", (), d("10.00"))],
		)

	def test_2_a_payment_or_invoice_in_a_foreign_currency(self):
		self.assertEqual(
			cases_of((case_receipt(currency="USD"),)), [(2, "Payment Entry:PE-1", "Kunde A", ("USD",), None)]
		)

	def test_3_a_turnover_at_another_rate(self):
		self.assertEqual(
			cases_of(lines=[posting("8290", "Sales Invoice:RE-5")]),
			[(3, "Sales Invoice:RE-5", "", ("8290",), None)],
		)

	def test_4_a_posting_on_an_account_without_a_pair(self):
		from steuerbote.ustva.receipts import Case

		self.assertEqual(
			cases_of(
				lines=[posting("1762", "Sales Invoice:RE-6", "19.00")],
				case_accounts={"1762": Case.ACCOUNT_WITHOUT_PAIR},
			),
			[(4, "Sales Invoice:RE-6", "", ("1762",), None)],
		)

	def test_5_a_turnover_without_a_due_tax_account(self):
		self.assertEqual(
			cases_of(lines=[posting("8120", "Sales Invoice:RE-7")]),
			[(5, "Sales Invoice:RE-7", "", ("8120",), None)],
		)

	def test_6_a_payment_of_an_invoice_of_a_year_under_soll(self):
		self.assertEqual(
			cases_of((case_receipt(invoice_taxation=Taxation.SOLL),)),
			[(6, "Payment Entry:PE-1", "Kunde A", ("RE-1",), None)],
		)

	def test_a_payment_of_an_invoice_taxed_under_soll_is_no_case_unless_it_moves_tax(self):
		"""Its tax fell due with the supply (§ 13 Absatz 1 Nummer 1 Buchstabe a UStG) and stands on the due account, so
		the payment moves none and nothing is taxed again, whether the invoice is from before the start or not."""
		taxed = replace(
			case_receipt(invoice_taxation=Taxation.SOLL, invoice_before_start=True), invoice_tax={}
		)
		self.assertEqual(cases_of((taxed,)), [])
		self.assertTrue(calculate([], CASES, receipts=Receipts((taxed,))).ready)
		self.assertEqual(
			[case[0] for case in cases_of((taxed,), transfers=pair("PE-1", "RE-1", "190.00"))], [6, 7]
		)

	def test_7_a_payment_of_an_invoice_before_the_start_or_an_opening_invoice(self):
		self.assertEqual(
			cases_of((case_receipt(invoice_before_start=True),)),
			[(7, "Payment Entry:PE-1", "Kunde A", ("RE-1",), None)],
		)

	def test_8_a_posting_on_the_clearing_account(self):
		from steuerbote.ustva.receipts import Case

		self.assertEqual(
			cases_of(
				lines=[posting("1390", "Journal Entry:JV-1")], case_accounts={"1390": Case.CLEARING_ACCOUNT}
			),
			[(8, "Journal Entry:JV-1", "", ("1390",), None)],
		)

	def test_9_a_deduction_in_the_payment(self):
		self.assertEqual(
			cases_of((case_receipt(deductions=d("23.80")),)),
			[(9, "Payment Entry:PE-1", "Kunde A", (), d("23.80"))],
		)

	def test_9_a_posting_on_an_account_of_cash_discounts(self):
		from steuerbote.ustva.receipts import Case

		self.assertEqual(
			cases_of(lines=[posting("8736", "Journal Entry:JV-2")], case_accounts={"8736": Case.DISCOUNT}),
			[(9, "Journal Entry:JV-2", "", ("8736",), None)],
		)

	def test_10_a_posting_on_an_account_of_bad_debts(self):
		from steuerbote.ustva.receipts import Case

		self.assertEqual(
			cases_of(lines=[posting("2400", "Journal Entry:JV-3")], case_accounts={"2400": Case.BAD_DEBT}),
			[(10, "Journal Entry:JV-3", "", ("2400",), None)],
		)

	def test_11_an_amount_allocated_above_the_rest_of_the_invoice(self):
		self.assertEqual(
			cases_of((case_receipt(outstanding=d("1000.00")),)),
			[(11, "Payment Entry:PE-1", "Kunde A", ("RE-1",), d("190.00"))],
		)

	def test_11_an_amount_allocated_up_to_the_rest_is_no_case(self):
		self.assertEqual(cases_of((case_receipt(outstanding=d("1190.00")),)), [])

	def test_11_a_credit_note_settled_in_part_or_in_full_is_no_case_and_one_beyond_its_rest_is(self):
		"""The amounts of a credit note are negative, so more than its rest lies below it."""
		for allocated, case in (("-59.50", None), ("-119.00", None), ("-129.00", "-10.00")):
			with self.subTest(allocated=allocated):
				note = receipt("PE-1", "GS-1", allocated, {"1766": "-19.00"})
				note = replace(note, party="Kunde A", outstanding=d("-119.00"), invoice_is_return=True)
				expected = [(11, "Payment Entry:PE-1", "Kunde A", ("GS-1",), d(case))] if case else []
				self.assertEqual(cases_of((note,)), expected)

	def test_11_an_amount_paid_back_on_an_invoice_is_not_above_its_rest(self):
		back = receipt("PE-1", "RE-1", "-119.00", {"1766": "190.00"}, {"1766": "95.00"}, settles=False)
		self.assertEqual(cases_of((replace(back, outstanding=d("595.00")),)), [])

	def test_12_a_refund_to_a_customer(self):
		self.assertEqual(
			cases_of((case_receipt(to_customer=True, invoice_is_return=True),)),
			[(12, "Payment Entry:PE-1", "Kunde A", ("RE-1",), None)],
		)

	def test_12_a_credit_note_on_an_invoice_already_paid(self):
		from steuerbote.ustva.receipts import CreditNote

		paid = CreditNote("Sales Invoice:RE-1-R", "RE-1", "Kunde A", d("1190.00"))
		unpaid = CreditNote("Sales Invoice:RE-2-R", "RE-2", "Kunde B", d("0.00"))
		self.assertEqual(
			cases_of(credit_notes=(paid, unpaid)), [(12, "Sales Invoice:RE-1-R", "Kunde A", ("RE-1",), None)]
		)

	def test_a_voucher_is_named_once_per_case_with_all_its_accounts(self):
		lines = [
			posting("8125", "Sales Invoice:RE-8"),
			posting("8120", "Sales Invoice:RE-8"),
			posting("8120", None),
		]
		self.assertEqual(
			cases_of(lines=lines),
			[(5, "Sales Invoice:RE-8", "", ("8120", "8125"), None), (5, None, "", ("8120",), None)],
		)

	def test_the_cases_come_in_the_order_of_their_numbers(self):
		found = cases_of(
			(case_receipt(outstanding=d("1000.00"), currency="USD"),),
			lines=[posting("8120", "Sales Invoice:RE-7")],
		)
		self.assertEqual([case[0] for case in found], [2, 5, 11])

	def test_16_a_journal_entry_that_debits_a_customer_on_an_invoice(self):
		"""A returned direct debit booked as a Journal Entry is the payment to a customer, not one received."""
		back = case_receipt(payment="Journal Entry:JV-9", to_customer=True)
		self.assertEqual(cases_of((back,)), [(16, "Journal Entry:JV-9", "Kunde A", ("RE-1",), None)])

	def test_26_a_payment_received_in_another_period_than_its_posting_date(self):
		found = cases_of((case_receipt(received_on=date(2026, 12, 31)),))
		self.assertEqual(found, [(26, "Payment Entry:PE-1", "Kunde A", ("2026-12-31",), None)])

	def test_27_a_base_from_the_rounded_tax_a_euro_or_more_beside_the_consideration(self):
		"""100 payments of 9.99: 839.00 received, 160.00 tax moved, whose base is 842.11."""
		many = [
			replace(
				receipt(f"PE-{n}", f"RE-{n}", "9.99", {"1766": "1.60"}),
				party="Kunde A",
			)
			for n in range(100)
		]
		lines = [line for n in range(100) for line in pair(f"PE-{n}", f"RE-{n}", "1.60")]
		self.assertEqual(cases_of(tuple(many), transfers=tuple(lines)), [(27, None, "", (), d("3.00"))])
		self.assertEqual(cases_of(tuple(many[:5]), transfers=tuple(lines[:10])), [])

	def test_the_notices_hold_no_return(self):
		"""Kz 43 and the like carry no tax, the day of the payment and the rounding are questions of the period and of
		cents: the return names them, and nothing in it is missing."""
		late = case_receipt(received_on=date(2026, 12, 31), settles=False, invoice_tax={})
		result = calculate([posting("8120", "Sales Invoice:RE-7")], CASES, receipts=Receipts((late,)))
		self.assertEqual([case.case.value for case in result.ist_cases], [5, 26])
		self.assertFalse(any(case.holds for case in result.ist_cases))
		self.assertTrue(result.ready)

	def test_a_case_holds_the_return(self):
		result = calculate([], CASES, receipts=Receipts((advance(),)))
		self.assertFalse(result.ready)
		self.assertTrue(calculate([], CASES, receipts=Receipts()).ready)

	def test_under_soll_there_are_no_cases(self):
		soll = Mapping("SKR03", (AccountRule("8120", "43", Side.CREDIT),))
		self.assertEqual(calculate([posting("8120", "Sales Invoice:RE-7")], soll).ist_cases, ())

	def test_a_payment_that_names_no_invoice_and_a_refund_are_no_rows_of_the_payments(self):
		refund = case_receipt(to_customer=True, invoice_is_return=True)
		_checks, rows = check_receipts(Receipts((advance(), refund)), CASES)
		self.assertEqual(rows, ())

	def test_the_facts_of_a_case_take_decimals_only(self):
		from steuerbote.ustva.receipts import CreditNote

		with self.assertRaises(TypeError):
			case_receipt(unallocated=10.0)
		with self.assertRaises(TypeError):
			case_receipt(deductions=10.0)
		with self.assertRaises(TypeError):
			case_receipt(outstanding=10.0)
		with self.assertRaises(TypeError):
			CreditNote("Sales Invoice:RE-1-R", "RE-1", "Kunde A", 10.0)


class OverpaymentOfTwoInvoicesTest(TestCase):
	def test_one_payment_above_the_rest_of_two_invoices_names_the_sum(self):
		second = replace(case_receipt(outstanding=d("1180.00")), invoice="RE-2")
		self.assertEqual(
			cases_of((case_receipt(outstanding=d("1000.00")), second)),
			[(11, "Payment Entry:PE-1", "Kunde A", ("RE-1", "RE-2"), d("200.00"))],
		)


EU = Mapping(
	"SKR03",
	(
		*CASES.rules,
		AccountRule("8128", "41", Side.CREDIT),
		AccountRule("8130", "44", Side.CREDIT),
		AccountRule("8135", "49", Side.CREDIT),
		AccountRule("8337", "42", Side.CREDIT),
		AccountRule("8336", "21", Side.CREDIT),
	),
	CASES.checks,
	taxation=Taxation.IST,
)
JANUARY = date(2027, 1, 1)


def sales_invoice(name: str = "RE-1", **facts):
	from steuerbote.ustva.receipts import SalesInvoice

	return SalesInvoice(f"Sales Invoice:{name}", party="Kunde A", **facts)


def cancelled(on: date, filed_on: date | None = None) -> Receipt:
	"""The full payment of RE-1 on 8 January, cancelled on ``on``, its period January filed on ``filed_on``."""
	from steuerbote.ustva.period import Period

	return case_receipt(cancelled_on=on, period=Period.month(2027, 1), period_filed_on=filed_on)


def spike_cases(receipts=(), transfers=(), mapping: Mapping = CASES, **given) -> list[tuple]:
	"""The cases calculate() names for the cases found by the trial bookings: number, voucher, party, facts, amount."""
	result = calculate([], mapping, receipts=Receipts(tuple(receipts), tuple(transfers), **given))
	return [(case.case.value, case.voucher, case.party, case.facts, case.amount) for case in result.ist_cases]


class SpikeCaseTest(TestCase):
	"""Bei Ist the cases the trial bookings showed outside the first scope are numbered on from 13 and hold the return
	like the others until a Steuerberatung settles their treatment with a source."""

	def test_13_a_part_payment_of_an_invoice_of_two_rates(self):
		part = case_receipt(
			allocated=d("500.00"), invoice_tax={"1766": d("95.00"), "1761": d("7.00")}, settles=False
		)
		self.assertEqual(spike_cases((part,)), [(13, "Payment Entry:PE-1", "Kunde A", ("RE-1",), None)])

	def test_13_a_part_payment_of_an_invoice_with_a_part_without_tax_not_yet_due(self):
		"""RE-1: 1,000.00 at 19 % on 8400 with 190.00 on 1766, and 500.00 tax-free on 8120 (Kz 43), 1,690.00; a part
		payment of 1,190.00 in a later month. A move of the whole tax of the invoice passes the check of the moves, so
		only the case keeps the return from Bereit."""
		part = case_receipt(
			allocated=d("1190.00"),
			settles=False,
			outstanding=d("1690.00"),
			invoice_accounts=("1766", "8120", "8400"),
		)
		self.assertEqual(
			spike_cases((part,), pair("PE-1", "RE-1", "190.00")),
			[(13, "Payment Entry:PE-1", "Kunde A", ("RE-1",), None)],
		)
		lines = [
			LedgerLine("1200", d("1190.00"), d("0"), "Payment Entry:PE-1"),
			LedgerLine("1400", d("0"), d("1190.00"), "Payment Entry:PE-1"),
			LedgerLine("1766", d("190.00"), d("0"), "Payment Entry:PE-1"),
			LedgerLine("1776", d("0"), d("190.00"), "Payment Entry:PE-1"),
		]
		result = calculate(lines, CASES, receipts=Receipts((part,), pair("PE-1", "RE-1", "190.00")))
		self.assertTrue(all(check.passed for check in result.checks))
		self.assertFalse(result.ready)

	def test_13_a_part_payment_with_any_account_beside_the_rate_of_its_invoice(self):
		"""Any account the invoice credits beside the base accounts of the Verprobung of its one account not yet due is
		such a part, of whichever Kennzahl or none (here 8125 and the unmapped 8999); an invoice whose accounts all take
		that rate is none, and so is one whose accounts the caller does not give."""
		for accounts, found in (
			(("1766", "8125", "8400"), True),
			(("1766", "8400", "8999"), True),
			(("1766", "8400"), False),
			((), False),
		):
			with self.subTest(accounts=accounts):
				part = case_receipt(allocated=d("595.00"), settles=False, invoice_accounts=accounts)
				cases = spike_cases((part,), pair("PE-1", "RE-1", "95.00"))
				self.assertEqual(
					cases, [(13, "Payment Entry:PE-1", "Kunde A", ("RE-1",), None)] if found else []
				)

	def test_13_asks_for_the_accounts_only_of_an_invoice_with_its_tax_on_one_account_of_a_pair(self):
		"""An invoice without tax not yet due, or with it on 1760, which no move pairs with a due account (case 4 of its
		postings), has no rate whose share a part payment would take."""
		for tax in ({}, {"1760": d("95.00")}):
			with self.subTest(tax=tax):
				part = case_receipt(
					allocated=d("595.00"),
					settles=False,
					invoice_tax=tax,
					invoice_accounts=(*tax, "8120", "8400"),
				)
				self.assertEqual(spike_cases((part,)), [])

	def test_13_a_settling_payment_of_an_invoice_with_a_part_without_tax_not_yet_due_is_no_case(self):
		paid = case_receipt(allocated=d("1690.00"), invoice_accounts=("1766", "8120", "8400"))
		self.assertEqual(spike_cases((paid,), pair("PE-1", "RE-1", "190.00")), [])

	def test_14_is_retired_a_part_payment_whose_share_has_no_whole_cents_is_no_case(self):
		"""Its share is rounded to cents half up (erp_germany.vat_share), so it holds the return no longer."""
		part = case_receipt(allocated=d("100.00"), settles=False)
		self.assertEqual(spike_cases((part,), pair("PE-1", "RE-1", "15.97")), [])

	def test_a_part_payment_with_a_share_in_whole_cents_is_no_case_either(self):
		part = case_receipt(allocated=d("595.00"), settles=False)
		self.assertEqual(spike_cases((part,), pair("PE-1", "RE-1", "95.00")), [])

	def test_15_a_cancellation_in_the_next_month_before_the_period_of_the_payment_is_filed(self):
		self.assertEqual(
			spike_cases((cancelled(date(2027, 2, 3)),)),
			[(15, "Payment Entry:PE-1", "Kunde A", ("RE-1", "2027-02-03"), None)],
		)

	def test_15_a_cancellation_in_the_next_month_after_the_period_of_the_payment_is_filed(self):
		found = spike_cases((cancelled(date(2027, 2, 15), filed_on=date(2027, 2, 10)),))
		self.assertEqual([case[:2] for case in found], [(15, "Payment Entry:PE-1")])

	def test_15_a_cancellation_in_the_period_of_the_payment_after_it_is_filed(self):
		found = spike_cases((cancelled(date(2027, 1, 31), filed_on=date(2027, 1, 30)),))
		self.assertEqual([case[:2] for case in found], [(15, "Payment Entry:PE-1")])

	def test_a_cancellation_in_the_period_of_the_payment_before_it_is_filed_leaves_nothing(self):
		receipts = Receipts((cancelled(date(2027, 1, 20)),), pair("PE-1", "RE-1", "190.00"))
		self.assertEqual(spike_cases((cancelled(date(2027, 1, 20)),)), [])
		self.assertEqual(check_receipts(receipts, CASES)[1], ())

	def test_a_cancellation_in_the_period_of_the_payment_before_it_is_filed_leaves_none_of_its_facts(self):
		"""The cancelled payment leaves nothing, as every cancelled voucher: none of the facts it had while it stood, an
		amount not allocated, a currency, a deduction, an invoice of a year under Soll or before the start, an
		overpayment, a payment to the customer, an allocation undone, names a case for it."""
		facts = {
			"unallocated": {"unallocated": d("100.00")},
			"currency": {"currency": "USD"},
			"deductions": {"deductions": d("23.80")},
			"invoice_taxation": {"invoice_taxation": Taxation.SOLL},
			"invoice_before_start": {"invoice_before_start": True},
			"outstanding": {"outstanding": d("1000.00")},
			"to_customer": {"to_customer": True},
			"refund": {"to_customer": True, "invoice_is_return": True},
			"unreconciled": {"unreconciled": ("RE-1",)},
			"no_invoice": {
				"invoice": "",
				"allocated": d("0.00"),
				"invoice_tax": {},
				"unallocated": d("500.00"),
			},
		}
		for name, given in facts.items():
			with self.subTest(name):
				self.assertEqual(spike_cases((replace(cancelled(date(2027, 1, 20)), **given),)), [])

	def test_15_a_cancellation_outside_its_period_keeps_the_facts_of_the_payment(self):
		cancelled_late = replace(cancelled(date(2027, 2, 3)), deductions=d("23.80"))
		self.assertEqual([case[0] for case in spike_cases((cancelled_late,))], [9, 15])

	def test_15_a_cancellation_needs_the_period_of_the_payment(self):
		with self.assertRaisesRegex(ValueError, "period of the payment"):
			case_receipt(cancelled_on=date(2027, 2, 3))

	def test_16_a_payment_to_a_customer_that_names_no_credit_note(self):
		chargeback = case_receipt(to_customer=True)
		unnamed = replace(advance("PE-3"), to_customer=True)
		self.assertEqual(
			spike_cases((chargeback, unnamed)),
			[
				(16, "Payment Entry:PE-1", "Kunde A", ("RE-1",), None),
				(16, "Payment Entry:PE-3", "Kunde A", (), d("500.00")),
			],
		)

	def test_17_a_payment_in_the_invoice(self):
		self.assertEqual(
			spike_cases(invoices=(sales_invoice(is_pos=True),)),
			[(17, "Sales Invoice:RE-1", "Kunde A", (), None)],
		)

	def test_18_a_write_off_in_the_invoice(self):
		self.assertEqual(
			spike_cases(invoices=(sales_invoice(write_off=d("0.50")),)),
			[(18, "Sales Invoice:RE-1", "Kunde A", (), d("0.50"))],
		)

	def test_19_an_allocation_undone_while_the_payment_and_its_move_stand(self):
		undone = replace(advance("PE-1", "1190.00"), unreconciled=("RE-1",))
		self.assertEqual(
			spike_cases((undone,), pair("PE-1", "RE-1", "190.00")),
			[
				(1, "Payment Entry:PE-1", "Kunde A", (), d("1190.00")),
				(19, "Payment Entry:PE-1", "Kunde A", ("RE-1",), None),
			],
		)

	def test_20_a_payment_booked_as_a_journal_entry_on_an_invoice(self):
		journal = replace(case_receipt(), payment="Journal Entry:JV-9")
		self.assertEqual(spike_cases((journal,)), [(20, "Journal Entry:JV-9", "Kunde A", ("RE-1",), None)])
		self.assertEqual(check_receipts(Receipts((journal,)), CASES)[1], ())

	def test_20_an_offset_of_the_credit_note_of_the_invoice_is_no_payment_but_keeps_its_other_cases(self):
		offset = replace(case_receipt(), payment="Journal Entry:JV-9", offsets="GS-1")
		self.assertEqual(spike_cases((offset,)), [])
		under_soll = replace(offset, invoice_taxation=Taxation.SOLL)
		self.assertEqual(spike_cases((under_soll,)), [(6, "Journal Entry:JV-9", "Kunde A", ("RE-1",), None)])

	def test_21_a_move_that_names_an_invoice_only_as_part_of_a_longer_name(self):
		self.assertEqual(
			spike_cases((case_receipt(),), pair("PE-1", "RE-1-1", "190.00"))[0],
			(21, "Payment Entry:PE-1", "Kunde A", ("Umbuchung RE-1-1",), None),
		)

	def test_21_a_move_that_names_an_invoice_the_payment_does_not_name_even_with_a_single_reference(self):
		found = spike_cases((case_receipt(),), pair("PE-1", "RE-7", "190.00"))
		self.assertEqual(
			[case[:4] for case in found], [(21, "Payment Entry:PE-1", "Kunde A", ("Umbuchung RE-7",))]
		)

	def test_21_a_move_that_names_two_invoices_of_the_payment(self):
		second = replace(case_receipt(), invoice="RE-2")
		lines = tuple(
			replace(line, description="Umbuchung RE-1 RE-2") for line in pair("PE-1", "RE-1", "190.00")
		)
		self.assertEqual([case[0] for case in spike_cases((case_receipt(), second), lines)], [21])

	def test_22_a_row_included_in_the_paid_amount(self):
		deduct, add = pair("PE-1", "RE-1", "190.00")
		found = spike_cases((case_receipt(),), (replace(deduct, included_in_paid_amount=True), add))
		self.assertEqual(found, [(22, "Payment Entry:PE-1", "Kunde A", ("1766", "1776"), None)])

	def test_22_a_row_of_another_charge_type(self):
		deduct, add = pair("PE-1", "RE-1", "190.00")
		found = spike_cases((case_receipt(),), (deduct, replace(add, charge_type="On Paid Amount")))
		self.assertEqual(found, [(22, "Payment Entry:PE-1", "Kunde A", ("1766", "1776"), None)])

	def test_22_a_row_on_an_account_outside_the_pairs(self):
		stray = TransferLine(
			"Payment Entry:PE-1", "1770", "Actual", False, "Add", d("5.00"), "Umbuchung RE-1"
		)
		found = spike_cases((case_receipt(),), (*pair("PE-1", "RE-1", "190.00"), stray))
		self.assertEqual(found, [(22, "Payment Entry:PE-1", "Kunde A", ("1770",), None)])

	def test_22_a_deduct_without_its_add(self):
		deduct, _add = pair("PE-1", "RE-1", "190.00")
		found = spike_cases((case_receipt(),), (deduct,))
		self.assertEqual(found, [(22, "Payment Entry:PE-1", "Kunde A", ("1766", "1776"), None)])

	def test_22_a_deduct_and_an_add_that_differ(self):
		deduct, add = pair("PE-1", "RE-1", "190.00")
		found = spike_cases((case_receipt(),), (deduct, replace(add, amount=d("189.00"))))
		self.assertEqual(found, [(22, "Payment Entry:PE-1", "Kunde A", ("1766", "1776"), None)])

	def test_23_an_invoice_with_a_rounding_adjustment(self):
		self.assertEqual(
			spike_cases(invoices=(sales_invoice(rounding_adjustment=d("-0.02")),)),
			[(23, "Sales Invoice:RE-1", "Kunde A", (), d("-0.02"))],
		)

	def test_24_an_invoice_without_tax_rows_on_a_revenue_account_at_19_percent(self):
		self.assertEqual(
			spike_cases(invoices=(sales_invoice(has_taxes=False, accounts=("8400",)),)),
			[(24, "Sales Invoice:RE-1", "Kunde A", ("8400",), None)],
		)

	def test_an_invoice_without_tax_rows_in_kz_41_44_49_42_or_21_is_no_case(self):
		for account in ("8128", "8130", "8135", "8337", "8336"):
			with self.subTest(account=account):
				invoice = sales_invoice(has_taxes=False, accounts=(account,))
				self.assertEqual(spike_cases(invoices=(invoice,), mapping=EU), [])

	def test_an_ordinary_invoice_with_its_taxes_is_no_case(self):
		self.assertEqual(spike_cases(invoices=(sales_invoice(accounts=("8400",)),)), [])

	def test_the_facts_of_an_invoice_take_decimals_only(self):
		with self.assertRaises(TypeError):
			sales_invoice(write_off=0.5)
		with self.assertRaises(TypeError):
			sales_invoice(rounding_adjustment=0.02)


class ReducedByThePaymentTest(TestCase):
	"""A payment with a cash discount that closes the invoice: ERPNext allocates 1,190.00 and books 23.80 as deductions,
	20.00 on the revenue and 3.80 on the account not yet due, so 186.20 of the tax are left to move."""

	def test_the_settling_payment_moves_the_tax_less_what_the_discount_takes(self):
		paid = replace(receipt("PE-1", "RE-1", "1190.00", {"1766": "190.00"}), reduced={"1766": d("3.80")})
		checks, rows = checked((paid,), pair("PE-1", "RE-1", "186.20"))
		self.assertTrue(checks[0].passed)
		self.assertEqual(rows[0].transfers[0].expected, d("186.20"))
		self.assertFalse(checked((paid,), pair("PE-1", "RE-1", "190.00"))[0][0].passed)

	def test_the_consideration_received_is_the_amount_paid_less_its_tax(self):
		paid = replace(
			receipt("PE-1", "RE-1", "1190.00", {"1766": "190.00"}),
			reduced={"1766": d("3.80")},
			deductions=d("23.80"),
		)
		_checks, rows = checked((paid,), pair("PE-1", "RE-1", "186.20"))
		self.assertEqual((rows[0].derived_base, rows[0].received_base), (d("980.00"), d("980.00")))

	def test_a_part_payment_moves_its_share_less_what_the_discount_takes(self):
		paid = replace(
			receipt("PE-1", "RE-1", "595.00", {"1766": "190.00"}, settles=False), reduced={"1766": d("1.90")}
		)
		self.assertTrue(checked((paid,), pair("PE-1", "RE-1", "93.10"))[0][0].passed)


def advance_lines(payment: str, amount: str) -> tuple[TransferLine, ...]:
	return tuple(replace(line, description="Umbuchung Anzahlung") for line in pair(payment, "", amount))


class AdvanceTest(TestCase):
	"""The tax of an amount received before the supply falls due with the amount received, as every other (§ 13 Absatz 1
	Nummer 1 Buchstabe b UStG). Its payment moves it with the word Anzahlung while there is no invoice to name, and the
	move belongs to the one invoice the payment is allocated to later."""

	def test_the_move_of_an_advance_is_no_move_without_an_invoice(self):
		found = cases_of((advance("PE-1", "1190.00"),), transfers=advance_lines("PE-1", "190.00"))
		self.assertEqual([case[0] for case in found], [1])

	def test_the_move_of_an_advance_belongs_to_the_one_invoice_it_is_allocated_to(self):
		paid = receipt("PE-1", "RE-1", "1190.00", {"1766": "190.00"})
		lines = advance_lines("PE-1", "190.00")
		self.assertTrue(checked((paid,), lines)[0][0].passed)
		self.assertEqual(cases_of((paid,), transfers=lines), [])

	def test_the_move_of_an_advance_allocated_to_two_invoices_belongs_to_none(self):
		paid = (
			receipt("PE-1", "RE-1", "595.00", {"1766": "95.00"}),
			receipt("PE-1", "RE-2", "595.00", {"1766": "95.00"}),
		)
		self.assertEqual(
			[case[0] for case in cases_of(paid, transfers=advance_lines("PE-1", "190.00"))], [21]
		)


SOLL = Mapping(
	"SKR03",
	(AccountRule("8400", "81", Side.CREDIT), AccountRule("8300", "86", Side.CREDIT)),
	(
		TaxCheck("Umsatzsteuer 19 %", ("8400",), ("1776",), derived_base="81"),
		TaxCheck("Umsatzsteuer 7 %", ("8300",), ("1771",)),
	),
	watched=("1766", "1761"),
)
AFTER_IST = replace(SOLL, ist_invoices=(("1766", ("1776",)), ("1761", ("1771",))))


class SollAfterIstTest(TestCase):
	"""After the change from Ist to Soll the payment of an invoice of a year bei Ist still makes its tax fall due: the
	Ist-Versteuerung holds on for the turnover of its years (UStAE 13.6 Abs. 3), and no turnover stays untaxed (§ 20
	Satz 3 UStG). Assumption, to be confirmed by a Steuerberatung."""

	def paid(self, moved: str | None = "190.00", mapping: Mapping = AFTER_IST, **facts):
		given = replace(case_receipt(), **facts)
		return calculate(
			payment_lines("PE-1", "1190.00", moved) if moved else payment_lines("PE-1", "1190.00", "0.00"),
			mapping,
			receipts=Receipts((given,), pair("PE-1", "RE-1", moved) if moved else ()),
		)

	def test_the_moved_tax_gives_the_base_and_the_return_is_ready(self):
		for statutory in calculation.StatutoryTax:
			with self.subTest(statutory=statutory):
				result = calculate(
					payment_lines("PE-1", "1190.00", "190.00"),
					AFTER_IST,
					receipts=Receipts((case_receipt(),), pair("PE-1", "RE-1", "190.00")),
					statutory_tax=statutory,
				)
				self.assertEqual(result.reported("81"), d("1000"))
				self.assertEqual(result.kz83, d("190.00"))
				self.assertEqual((result.unmapped, result.ist_cases), ((), ()))
				self.assertTrue(result.ready)
				self.assertEqual([base.from_tax for base in result.derived], [True])

	def test_it_adds_to_the_turnover_of_the_period_and_works_at_7_percent(self):
		lines = [
			*payment_lines("PE-1", "1190.00", "190.00"),
			LedgerLine("1400", d("214.00"), d("0"), "Sales Invoice:RE-9"),
			LedgerLine("8300", d("0"), d("200.00"), "Sales Invoice:RE-9"),
			LedgerLine("1771", d("0"), d("14.00"), "Sales Invoice:RE-9"),
			LedgerLine("1761", d("7.00"), d("0"), "Payment Entry:PE-7"),
			LedgerLine("1771", d("0"), d("7.00"), "Payment Entry:PE-7"),
		]
		result = calculate(lines, AFTER_IST, receipts=Receipts())
		self.assertEqual((result.reported("81"), result.reported("86")), (d("1000"), d("300")))
		self.assertTrue(result.ready)

	def test_a_payment_that_moves_no_or_another_tax_is_a_case(self):
		for moved in (None, "189.99"):
			with self.subTest(moved=moved):
				result = self.paid(moved)
				self.assertEqual(
					[(c.case.value, c.voucher, c.facts) for c in result.ist_cases],
					[(28, "Payment Entry:PE-1", ("RE-1",))],
				)
				self.assertFalse(result.ready)

	def test_a_move_whose_rows_differ_gives_no_base(self):
		voucher = "Payment Entry:PE-1"
		lines = [
			LedgerLine("1766", d("190.00"), d("0"), voucher),
			LedgerLine("1776", d("0"), d("180.00"), voucher),
		]
		result = calculate(lines, AFTER_IST, receipts=Receipts())
		self.assertEqual(result.reported("81"), d("0"))
		self.assertEqual(result.unmapped, ("1766",))

	def test_lines_without_a_voucher_are_no_move(self):
		lines = [LedgerLine("1766", d("19.00"), d("0")), LedgerLine("1776", d("0"), d("19.00"))]
		result = calculate(lines, AFTER_IST, receipts=Receipts())
		self.assertEqual((result.derived, result.unmapped), ((), ("1766",)))

	def test_a_journal_entry_on_such_an_invoice_is_case_20_and_moves_nothing_expected(self):
		self.assertEqual(
			[c.case.value for c in self.paid(None, payment="Journal Entry:JV-1").ist_cases], [20]
		)

	def test_a_posting_on_revenue_too_is_no_move(self):
		voucher = "Journal Entry:JV-1"
		lines = [
			LedgerLine("1766", d("19.00"), d("0"), voucher),
			LedgerLine("1776", d("0"), d("19.00"), voucher),
			LedgerLine("8400", d("0"), d("100.00"), voucher),
		]
		self.assertEqual(calculate(lines, AFTER_IST, receipts=Receipts()).unmapped, ("1766",))

	def test_the_payment_of_an_invoice_of_a_year_under_soll_is_none_of_it(self):
		"""Nor are an amount without an invoice, a turnover without tax or a row of taxes of another payment: under Soll
		they are what they were."""
		soll = case_receipt(invoice_taxation=Taxation.SOLL, unallocated=d("10.00"))
		result = calculate(
			[posting("8120", "Sales Invoice:RE-7")],
			replace(AFTER_IST, rules=(*AFTER_IST.rules, AccountRule("8120", "43", Side.CREDIT))),
			receipts=Receipts((soll, advance()), pair("PE-2", "RE-5", "1.00")),
		)
		self.assertEqual((result.ist_cases, result.receipts), ((), ()))
		self.assertTrue(result.ready)
		self.assertEqual(self.paid(unallocated=d("10.00")).ist_cases, ())

	def test_a_payment_that_moves_the_tax_of_an_invoice_of_a_year_under_soll_is_a_case(self):
		"""The invoice of the year under Soll booked its tax on the account not yet due by mistake; its turnover was
		reported with the invoice, and the move would report it again."""
		result = self.paid(invoice_taxation=Taxation.SOLL)
		self.assertEqual(
			[(c.case.value, c.voucher, c.party, c.facts) for c in result.ist_cases],
			[(6, "Payment Entry:PE-1", "Kunde A", ("RE-1",))],
		)
		self.assertFalse(result.ready)

	def test_without_the_accounts_of_the_chart_every_payment_of_an_ist_year_is_a_case(self):
		result = self.paid(None, mapping=replace(SOLL, ist_invoices=()), invoice_tax={})
		self.assertEqual([case.case.value for case in result.ist_cases], [28])

	def test_tax_on_an_account_without_a_verprobung_is_a_case(self):
		mapping = replace(AFTER_IST, rules=AFTER_IST.rules[:1], checks=AFTER_IST.checks[:1])
		self.assertEqual([p.not_due for p in transfer_pairs(mapping)], ["1766"])
		result = self.paid(None, mapping=mapping, invoice_tax={"1761": d("7.00")})
		self.assertEqual([case.case.value for case in result.ist_cases], [28])

	def test_only_a_mapping_under_soll_names_the_accounts_of_ist_years(self):
		from steuerbote.ustva.mapping import MappingError

		with self.assertRaisesRegex(MappingError, "ist_invoices is only for Soll"):
			replace(MAPPING, ist_invoices=())


class ComparedOnlyTest(TestCase):
	"""A period that is only compared needs its Kennzahlen, not the payments behind them."""

	def test_the_kennzahlen_come_from_the_ledger_alone(self):
		lines = payment_lines("PE-1", "1190.00", "190.00")
		for mapping in (MAPPING, AFTER_IST):
			with self.subTest(taxation=mapping.taxation):
				checked = calculate(lines, mapping, receipts=Receipts())
				compared = calculation.calculate(lines, mapping, checked=False)
				self.assertEqual(compared.values, checked.values)
				self.assertEqual((compared.checks, compared.unmapped, compared.ist_cases), ((), (), ()))


class CaseNumbersTest(TestCase):
	def test_the_cases_are_numbered_1_to_28_and_14_is_retired_with_its_number(self):
		"""Case 14, a part payment whose share has no whole cents, is retired since the share is rounded; the numbers
		after it stay, so that a number in a return or a note keeps its meaning."""
		from steuerbote.ustva.receipts import Case

		self.assertEqual([case.value for case in Case], [n for n in range(1, 29) if n != 14])
		with self.assertRaises(ValueError):
			Case(14)
