from datetime import date
from decimal import Decimal
from unittest import TestCase

from steuerbote.steuerbote.report.ustva_kennzahlen.attribution import (
	COLUMNS,
	SUM_LINES,
	Contribution,
	contributions,
	report_rows,
	vouchers_by_type,
)
from steuerbote.ustva import (
	KENNZAHLEN,
	AccountRule,
	LedgerLine,
	Mapping,
	Side,
	Supplier,
	TaxCheck,
	Voucher,
	calculate,
	default_mapping,
	derive_bases,
)
from steuerbote.ustva.defaults import SKR03, SKR04
from steuerbote.ustva.mapping import Taxation
from steuerbote.ustva.receipts import Receipt, Receipts, TransferLine
from steuerbote.ustva.tests.vat_share import tax_of_payment

ZERO = Decimal("0")


def d(value: str) -> Decimal:
	return Decimal(value)


def line(account: str, debit: str = "0", credit: str = "0", voucher: str | None = None) -> LedgerLine:
	return LedgerLine(account, Decimal(debit), Decimal(credit), voucher)


def verified_month() -> list[LedgerLine]:
	"""The month of VerifiedMonthTest in the core, booked as five journal entries."""
	return [
		line("1400", debit="1190", voucher="Journal Entry:JE-1"),
		line("8400", credit="1000", voucher="Journal Entry:JE-1"),
		line("1776", credit="190", voucher="Journal Entry:JE-1"),
		line("1400", debit="2000", voucher="Journal Entry:JE-2"),
		line("8336", credit="2000", voucher="Journal Entry:JE-2"),
		line("1400", debit="500", voucher="Journal Entry:JE-3"),
		line("8338", credit="500", voucher="Journal Entry:JE-3"),
		line("3123", debit="300", voucher="Journal Entry:JE-4"),
		line("1577", debit="57", voucher="Journal Entry:JE-4"),
		line("1787", credit="57", voucher="Journal Entry:JE-4"),
		line("1200", credit="300", voucher="Journal Entry:JE-4"),
		line("1576", debit="95", voucher="Journal Entry:JE-5"),
		line("1200", credit="95", voucher="Journal Entry:JE-5"),
	]


BAD_DEBT_MAPPING = Mapping(
	"own",
	(
		AccountRule("8400", "81", Side.CREDIT),
		AccountRule("2406", "81", Side.CREDIT, also_kennzahl="50", also_side=Side.DEBIT),
	),
	(TaxCheck("Umsatzsteuer 19 %", ("8400", "2406"), ("1776",)),),
)


class ContributionsTest(TestCase):
	def test_a_mapped_account_gives_its_balance_per_voucher_to_its_kennzahl(self):
		found = contributions(verified_month(), SKR03)
		self.assertEqual(
			found["81"], [Contribution("81", "Journal Entry:JE-1", ("8400",), d("0"), d("1000"), d("1000"))]
		)
		self.assertEqual(
			found["46"], [Contribution("46", "Journal Entry:JE-4", ("3123",), d("300"), d("0"), d("300"))]
		)
		self.assertEqual(
			found["67"], [Contribution("67", "Journal Entry:JE-4", ("1577",), d("57"), d("0"), d("57"))]
		)

	def test_accounts_without_rule_and_checked_tax_accounts_contribute_nothing(self):
		found = contributions(verified_month(), SKR03)
		accounts = {account for items in found.values() for item in items for account in item.accounts}
		self.assertEqual(accounts, {"8400", "8336", "8338", "3123", "1577", "1576"})

	def test_the_balance_is_taken_on_the_side_of_the_rule(self):
		found = contributions(
			[
				line("8400", credit="100", voucher="Sales Invoice:A"),
				line("8400", debit="30", voucher="Sales Invoice:B"),
			],
			SKR03,
		)
		self.assertEqual([item.amount for item in found["81"]], [d("100"), d("-30")])

	def test_lines_of_one_account_and_voucher_are_summed(self):
		found = contributions(
			[line("8400", credit="600.59", voucher="V"), line("8400", credit="400.40", voucher="V")], SKR03
		)
		self.assertEqual(
			found["81"], [Contribution("81", "V", ("8400",), d("0"), d("1000.99"), d("1000.99"))]
		)

	def test_the_derived_tax_of_a_voucher_comes_from_its_base_and_is_rounded_once(self):
		lines = [line("3123", debit="33.33", voucher=f"V{number}") for number in (1, 2, 3)]
		found = contributions(lines, SKR03)
		self.assertEqual(
			found["47"],
			[
				Contribution("47", f"V{number}", ("3123",), d("33.33"), d("0"), d("6.33"))
				for number in (1, 2, 3)
			],
		)

	def test_accounts_of_one_tax_kennzahl_and_rate_share_one_rounding_per_voucher(self):
		lines = [line("3125", debit="33.33", voucher="V1"), line("3120", debit="33.33", voucher="V1")]
		self.assertEqual(
			contributions(lines, SKR03)["85"],
			[Contribution("85", "V1", ("3125", "3120"), d("66.66"), d("0"), d("12.67"))],
		)

	def test_the_rates_of_one_voucher_are_rounded_separately(self):
		lines = [line("3123", debit="33.33", voucher="V1"), line("3113", debit="33.33", voucher="V1")]
		self.assertEqual(
			[(item.accounts, item.amount) for item in contributions(lines, SKR03)["47"]],
			[(("3123",), d("6.33")), (("3113",), d("2.33"))],
		)

	def test_an_also_kennzahl_takes_the_balance_on_its_own_side(self):
		lines = [
			line("8400", credit="1000", voucher="Sales Invoice:A"),
			line("2406", debit="100", voucher="Journal Entry:B"),
			line("1776", debit="19", voucher="Journal Entry:B"),
		]
		found = contributions(lines, BAD_DEBT_MAPPING)
		self.assertEqual([item.amount for item in found["81"]], [d("1000"), d("-100")])
		self.assertEqual(
			found["50"], [Contribution("50", "Journal Entry:B", ("2406",), d("100"), d("0"), d("100"))]
		)

	def test_lines_without_voucher_form_one_group(self):
		found = contributions([line("8400", credit="10"), line("8400", credit="5")], SKR03)
		self.assertEqual(found["81"], [Contribution("81", None, ("8400",), d("0"), d("15"), d("15"))])

	def test_vouchers_keep_the_order_of_their_first_line(self):
		lines = [
			line("8336", credit="1", voucher="B"),
			line("8400", credit="2", voucher="A"),
			line("8400", credit="3", voucher="B"),
		]
		self.assertEqual([item.voucher for item in contributions(lines, SKR03)["81"]], ["B", "A"])

	def test_lines_can_come_from_a_generator(self):
		found = contributions((line("8400", credit="1", voucher=f"V{n}") for n in range(3)), SKR03)
		self.assertEqual(len(found["81"]), 3)


def busy_month(mapping: Mapping) -> list[LedgerLine]:
	"""Postings on both sides of every account of a mapping, spread over shared vouchers and none."""
	lines = []
	accounts = [rule.account_number for rule in mapping.rules] + [
		account for check in mapping.checks for account in check.tax_accounts
	]
	for index, account in enumerate(accounts):
		lines.append(
			line(account, debit=f"{index * 37 % 997}.{index * 13 % 100:02d}", voucher=f"V{index % 7}")
		)
		lines.append(
			line(account, credit=f"{index * 53 % 991}.{index * 29 % 100:02d}", voucher=f"V{index % 5}")
		)
		if index % 4 == 0:
			lines.append(line(account, credit=f"0.{index % 100:02d}"))
	return lines


class AgreementTest(TestCase):
	"""The vouchers of every Kennzahl add up to the amount the core computes for it."""

	def assert_agrees(self, lines: list[LedgerLine], mapping: Mapping, vouchers: dict | None = None) -> None:
		result = calculate(lines, mapping, vouchers=vouchers)
		found = contributions(lines, mapping, vouchers)
		self.assertGreater(len(found), 1)
		for number in result.values.keys() | found.keys():
			with self.subTest(kennzahl=number):
				if number == "83":
					self.assertNotIn(number, found)
					continue
				total = sum((item.amount for item in found.get(number, ())), ZERO)
				value = result.values.get(number)
				self.assertEqual(total, value.amount if value else ZERO)

	def test_the_verified_month(self):
		self.assert_agrees(verified_month(), SKR03)

	def test_every_rule_of_the_skr03_defaults(self):
		self.assert_agrees(busy_month(SKR03), SKR03)

	def test_every_rule_of_the_skr04_defaults(self):
		self.assert_agrees(busy_month(SKR04), SKR04)

	def test_a_bad_debt_with_its_also_kennzahl(self):
		self.assert_agrees(busy_month(BAD_DEBT_MAPPING), BAD_DEBT_MAPPING)

	def test_bases_derived_from_vouchers_without_base_account(self):
		self.assert_agrees(derived_purchases(), SKR03)

	def test_bases_derived_by_the_supplier_of_their_voucher(self):
		self.assert_agrees(derived_purchases(), SKR03, SUPPLIERS)


def derived_purchases() -> list[LedgerLine]:
	"""Purchases on expense accounts with the tax of § 13b UStG and of an acquisition, and one the lines do not
	explain, so that its base comes from its tax."""
	return [
		line("4980", debit="1000", voucher="Journal Entry:JE-1"),
		line("1577", debit="190", voucher="Journal Entry:JE-1"),
		line("1787", credit="190", voucher="Journal Entry:JE-1"),
		line("1600", credit="1000", voucher="Journal Entry:JE-1"),
		line("4930", debit="300", voucher="Journal Entry:JE-2"),
		line("1574", debit="57", voucher="Journal Entry:JE-2"),
		line("1774", credit="57", voucher="Journal Entry:JE-2"),
		line("4980", debit="100", voucher="Journal Entry:JE-3"),
		line("4970", debit="0.02", voucher="Journal Entry:JE-3"),
		line("1577", debit="19", voucher="Journal Entry:JE-3"),
		line("1787", credit="19", voucher="Journal Entry:JE-3"),
	]


SUPPLIERS = {
	"Journal Entry:JE-1": Voucher(date(2026, 3, 1), (Supplier("Vltava Software s.r.o.", "Czech Republic"),)),
	"Journal Entry:JE-3": Voucher(date(2026, 3, 3), (Supplier("Harbor Analytics Inc.", "United States"),)),
}


class DerivedBaseContributionsTest(TestCase):
	"""A base derived from a voucher without base account is a contribution of that voucher like any other."""

	def test_the_lines_of_the_voucher_give_the_base_and_its_tax(self):
		found = contributions(derived_purchases(), SKR03)
		self.assertEqual(
			found["84"][0],
			Contribution("84", "Journal Entry:JE-1", ("4980",), d("1000"), d("0"), d("1000.00")),
		)
		self.assertEqual(
			found["85"][0],
			Contribution("85", "Journal Entry:JE-1", ("4980",), d("1000"), d("0"), d("190.00")),
		)
		self.assertEqual(
			found["89"], [Contribution("89", "Journal Entry:JE-2", ("4930",), d("300"), d("0"), d("300.00"))]
		)

	def test_a_supplier_of_another_member_state_sends_the_base_and_its_tax_to_46_and_47(self):
		found = contributions(derived_purchases(), SKR03, SUPPLIERS)
		self.assertEqual(
			found["46"],
			[Contribution("46", "Journal Entry:JE-1", ("4980",), d("1000"), d("0"), d("1000.00"))],
		)
		self.assertEqual(
			found["47"], [Contribution("47", "Journal Entry:JE-1", ("4980",), d("1000"), d("0"), d("190.00"))]
		)
		self.assertEqual([item.voucher for item in found["84"]], ["Journal Entry:JE-3"])

	def test_a_base_from_the_tax_names_the_tax_account(self):
		found = contributions(derived_purchases(), SKR03)
		self.assertEqual(
			found["84"][1], Contribution("84", "Journal Entry:JE-3", ("1787",), d("0"), d("19"), d("100.00"))
		)


def asset_sales() -> list[LedgerLine]:
	"""A fixed asset sold through a Sales Invoice as ERPNext 16 posts it, without a revenue account, next to an item on
	a revenue account in the same invoice."""
	return [
		line("1400", debit="1190.00", voucher="Sales Invoice:SI-1"),
		line("0490", credit="1500.00", voucher="Sales Invoice:SI-1"),
		line("0499", debit="520.00", voucher="Sales Invoice:SI-1"),
		line("2310", debit="180.00", voucher="Sales Invoice:SI-1"),
		line("8400", credit="200.00", voucher="Sales Invoice:SI-1"),
		line("1776", credit="190.00", voucher="Sales Invoice:SI-1"),
	]


class AssetSaleContributionsTest(TestCase):
	"""The base of an asset sale is a contribution of its invoice to Kz 81 with the accounts that make it."""

	def test_the_invoice_contributes_its_revenue_and_its_asset_lines(self):
		found = contributions(asset_sales(), SKR03)
		self.assertEqual(
			found["81"],
			[
				Contribution("81", "Sales Invoice:SI-1", ("8400",), d("0"), d("200.00"), d("200.00")),
				Contribution(
					"81",
					"Sales Invoice:SI-1",
					("0490", "0499", "2310"),
					d("700.00"),
					d("1500.00"),
					d("800.00"),
				),
			],
		)

	def test_it_agrees_with_the_core(self):
		total = sum((item.amount for item in contributions(asset_sales(), SKR03)["81"]), ZERO)
		self.assertEqual(total, calculate(asset_sales(), SKR03).values["81"].amount)


POSTING_DATES = {f"Journal Entry:JE-{number}": date(2026, 3, number) for number in range(1, 6)}
ACCOUNT_NAMES = {
	"8400": "8400 - Erlöse 19 % USt - STKZ",
	"8336": "8336 - Erlöse sonstige Leistungen EU - STKZ",
	"8338": "8338 - Erlöse Drittland nicht steuerbar - STKZ",
	"3123": "3123 - Sonstige Leistungen EU 19 % - STKZ",
	"1577": "1577 - Vorsteuer nach § 13b UStG 19 % - STKZ",
	"1576": "1576 - Abziehbare Vorsteuer 19 % - STKZ",
}


PARTIES = {"Sales Invoice:SI-1": "Kunde GmbH", "Purchase Invoice:PI-1": "Lieferant AG"}


def rows_of(
	lines: list[LedgerLine],
	mapping: Mapping = SKR03,
	shown: frozenset[str] = frozenset(),
	cancelled: frozenset[str] = frozenset(),
	**extra_values: str,
) -> list[dict]:
	extra = {number: Decimal(amount) for number, amount in extra_values.items()}
	return report_rows(
		calculate(lines, mapping, extra_values=extra),
		mapping.catalogue,
		contributions(lines, mapping),
		posting_dates=POSTING_DATES,
		account_names=ACCOUNT_NAMES,
		parties=PARTIES,
		print_label="Drucken",
		cancelled_label="Storniert",
		currency="EUR",
		cancelled=cancelled,
		shown=shown,
	)


class ReportRowsTest(TestCase):
	def test_kennzahlen_vouchers_and_sums_follow_the_form(self):
		self.assertEqual(
			[
				(row["indent"], row["kennzahl"], row["line"], row["voucher_no"])
				for row in rows_of(verified_month())
			],
			[
				(0, "81", 13, None),
				(1, "81", None, "JE-1"),
				(0, "46", 30, None),
				(1, "46", None, "JE-4"),
				(0, "47", 30, None),
				(1, "47", None, "JE-4"),
				(0, "21", 35, None),
				(1, "21", None, "JE-2"),
				(0, "45", 36, None),
				(1, "45", None, "JE-3"),
				(0, None, 37, None),
				(0, "66", 38, None),
				(1, "66", None, "JE-5"),
				(0, "67", 41, None),
				(1, "67", None, "JE-4"),
				(0, None, 45, None),
				(0, None, 48, None),
				(0, "83", 50, None),
			],
		)

	def test_a_kennzahl_row_carries_the_form_label_and_both_amounts(self):
		rows = rows_of([line("8400", credit="1000.99", voucher="Journal Entry:JE-1")])
		self.assertEqual(
			rows[0],
			{
				"kennzahl": "81",
				"line": 13,
				"label": KENNZAHLEN["81"].label,
				"posting_date": None,
				"voucher_type": None,
				"voucher_no": None,
				"print_link": None,
				"party": None,
				"account": None,
				"debit": None,
				"credit": None,
				"amount": d("1000.99"),
				"reported": d("1000"),
				"previous_period": None,
				"previous_year": None,
				"difference": None,
				"indent": 0,
				"parent_kennzahl": None,
				"bold": 1,
				"currency": "EUR",
			},
		)

	def test_a_voucher_row_names_its_voucher_account_and_postings(self):
		rows = rows_of(verified_month())
		self.assertEqual(
			rows[5],
			{
				"kennzahl": "47",
				"line": None,
				"label": None,
				"posting_date": date(2026, 3, 4),
				"voucher_type": "Journal Entry",
				"voucher_no": "JE-4",
				"print_link": '<a href="/printview?doctype=Journal%20Entry&amp;name=JE-4" target="_blank">Drucken</a>',
				"party": None,
				"account": ACCOUNT_NAMES["3123"],
				"debit": d("300"),
				"credit": d("0"),
				"amount": d("57.00"),
				"reported": None,
				"previous_period": None,
				"previous_year": None,
				"difference": None,
				"indent": 1,
				"parent_kennzahl": "47",
				"bold": 0,
				"currency": "EUR",
			},
		)

	def test_the_sums_of_the_form_and_kz_83_carry_the_amounts_as_reported(self):
		rows = {row["line"]: row for row in rows_of(verified_month()) if row["indent"] == 0}
		self.assertEqual(
			[
				(rows[number]["label"], rows[number]["amount"], rows[number]["reported"])
				for number in (37, 45, 48)
			],
			[
				(label, None, d(amount))
				for (_, label, _), amount in zip(SUM_LINES, ("247.00", "95.00", "95.00"), strict=True)
			],
		)
		self.assertEqual((rows[50]["amount"], rows[50]["reported"]), (d("95.00"), d("95.00")))

	def test_the_sondervorauszahlung_is_a_kennzahl_without_vouchers(self):
		rows = rows_of([], **{"39": "1200.00"})
		self.assertEqual(
			[(row["kennzahl"], row["line"], row["amount"], row["reported"]) for row in rows],
			[
				(None, 37, None, d("0.00")),
				(None, 45, None, d("0.00")),
				(None, 48, None, d("0.00")),
				("39", 49, d("1200.00"), d("1200.00")),
				("83", 50, d("-1200.00"), d("-1200.00")),
			],
		)

	def test_a_kennzahl_whose_vouchers_cancel_out_still_shows_them(self):
		rows = rows_of(
			[
				line("8400", credit="100", voucher="Journal Entry:JE-1"),
				line("8400", debit="100", voucher="Journal Entry:JE-2"),
			]
		)
		self.assertEqual(
			[(row["kennzahl"], row["amount"], row["reported"]) for row in rows[:3]],
			[("81", d("0"), d("0")), ("81", d("100"), None), ("81", d("-100"), None)],
		)

	def test_a_derived_tax_from_several_accounts_lists_their_numbers(self):
		voucher = "Purchase Invoice:PI-1"
		rows = rows_of(
			[line("3125", debit="33.33", voucher=voucher), line("3120", debit="33.33", voucher=voucher)]
		)
		tax = next(row for row in rows if row["parent_kennzahl"] == "85")
		self.assertEqual(
			(
				tax["account"],
				tax["label"],
				tax["voucher_type"],
				tax["voucher_no"],
				tax["debit"],
				tax["amount"],
			),
			(None, "3125, 3120", "Purchase Invoice", "PI-1", d("66.66"), d("12.67")),
		)

	def test_an_account_without_known_name_shows_its_number(self):
		rows = rows_of([line("8401", credit="10", voucher="Journal Entry:JE-1")])
		self.assertEqual((rows[1]["account"], rows[1]["label"]), (None, "8401"))

	def test_lines_without_voucher_show_no_voucher(self):
		rows = rows_of([line("8400", credit="10")])
		self.assertEqual(
			(
				rows[1]["posting_date"],
				rows[1]["voucher_type"],
				rows[1]["voucher_no"],
				rows[1]["print_link"],
				rows[1]["party"],
			),
			(None, "", "", None, None),
		)

	def test_an_invoice_names_its_customer_or_supplier(self):
		rows = rows_of(
			[
				line("8400", credit="100", voucher="Sales Invoice:SI-1"),
				line("8400", credit="50", voucher="Journal Entry:JE-1"),
				line("1576", debit="19", voucher="Purchase Invoice:PI-1"),
			]
		)
		self.assertEqual(
			[(row["voucher_no"], row["party"]) for row in rows if row["indent"]],
			[("SI-1", "Kunde GmbH"), ("JE-1", None), ("PI-1", "Lieferant AG")],
		)

	def test_a_cancelled_voucher_keeps_its_row_without_a_link_to_its_print_view(self):
		voucher = "Sales Invoice:SI-1"
		rows = rows_of(
			[line("8400", credit="100", voucher=voucher), line("8400", debit="100", voucher=voucher)],
			cancelled=frozenset({voucher}),
		)
		self.assertEqual(
			[
				(
					row["kennzahl"],
					row["voucher_type"],
					row["voucher_no"],
					row["party"],
					row["debit"],
					row["credit"],
					row["amount"],
					row["print_link"],
				)
				for row in rows[:2]
			],
			[
				("81", None, None, None, None, None, d("0"), None),
				("81", "Sales Invoice", "SI-1", "Kunde GmbH", d("100"), d("100"), d("0"), "Storniert"),
			],
		)

	def test_a_cancelled_voucher_is_known_by_its_type_and_name(self):
		rows = rows_of(
			[
				line("8400", credit="100", voucher="Sales Invoice:X-1"),
				line("8400", credit="50", voucher="Journal Entry:X-1"),
			],
			cancelled=frozenset({"Sales Invoice:X-1"}),
		)
		self.assertEqual(
			[(row["voucher_type"], row["voucher_no"], row["print_link"]) for row in rows if row["indent"]],
			[
				("Sales Invoice", "X-1", "Storniert"),
				(
					"Journal Entry",
					"X-1",
					'<a href="/printview?doctype=Journal%20Entry&amp;name=X-1" target="_blank">Drucken</a>',
				),
			],
		)

	def test_the_link_to_the_print_view_escapes_voucher_and_label(self):
		voucher = "Sales Invoice:SI/2026&<1>"
		rows = report_rows(
			calculate([line("8400", credit="100", voucher=voucher)], SKR03),
			SKR03.catalogue,
			contributions([line("8400", credit="100", voucher=voucher)], SKR03),
			posting_dates={},
			account_names={},
			parties={},
			print_label='Drucken & "Vorschau"',
			cancelled_label="Storniert",
			currency="EUR",
		)
		self.assertEqual(
			rows[1]["print_link"],
			'<a href="/printview?doctype=Sales%20Invoice&amp;name=SI%2F2026%26%3C1%3E" target="_blank">'
			"Drucken &amp; &quot;Vorschau&quot;</a>",
		)

	def test_the_label_of_a_cancelled_voucher_is_escaped(self):
		voucher = "Sales Invoice:SI-1"
		lines = [line("8400", credit="100", voucher=voucher)]
		rows = report_rows(
			calculate(lines, SKR03),
			SKR03.catalogue,
			contributions(lines, SKR03),
			posting_dates={},
			account_names={},
			parties={},
			print_label="Drucken",
			cancelled_label='Storniert & "<weg>"',
			currency="EUR",
			cancelled={voucher},
		)
		self.assertEqual(rows[1]["print_link"], "Storniert &amp; &quot;&lt;weg&gt;&quot;")

	def test_a_kennzahl_to_show_appears_without_amount_or_vouchers(self):
		rows = rows_of(
			[line("8400", credit="10", voucher="Journal Entry:JE-1")], shown=frozenset({"41", "86"})
		)
		self.assertEqual(
			[
				(row["kennzahl"], row["line"], row["amount"], row["reported"])
				for row in rows
				if not row["indent"]
			],
			[
				("81", 13, d("10"), d("10")),
				("86", 14, d("0"), d("0")),
				("41", 19, d("0"), d("0")),
				(None, 37, None, d("1.90")),
				(None, 45, None, d("1.90")),
				(None, 48, None, d("1.90")),
				("83", 50, d("1.90"), d("1.90")),
			],
		)

	def test_every_row_has_every_column(self):
		for row in rows_of(verified_month()):
			self.assertLessEqual(set(COLUMNS), row.keys())


class VouchersByTypeTest(TestCase):
	def test_groups_the_voucher_names_of_the_wanted_types(self):
		vouchers = [
			"Sales Invoice:SI-2",
			"Journal Entry:JE-1",
			"Sales Invoice:SI-1",
			None,
			"Purchase Invoice:PI-1",
			"Sales Invoice:SI-2",
		]
		self.assertEqual(
			vouchers_by_type(vouchers, ("Sales Invoice", "Purchase Invoice")),
			{"Sales Invoice": ["SI-1", "SI-2"], "Purchase Invoice": ["PI-1"]},
		)

	def test_without_vouchers_of_the_types_there_is_nothing_to_read(self):
		self.assertEqual(vouchers_by_type(["Journal Entry:JE-1", None], ("Sales Invoice",)), {})

	def test_without_types_groups_the_vouchers_of_every_type(self):
		vouchers = [
			"Payment Entry:PE-1",
			None,
			"Journal Entry:JE-2",
			"Journal Entry:JE-1",
			"Payment Entry:PE-1",
		]
		self.assertEqual(
			vouchers_by_type(vouchers), {"Payment Entry": ["PE-1"], "Journal Entry": ["JE-1", "JE-2"]}
		)


# Bei Ist-Versteuerung: the defaults bei Ist of SKR03, an invoice of the month on the account not yet due and payments
# that move the tax of invoices of other periods to the due account (DATEV Dok.-Nr. 1080673). Names and amounts are
# invented.
IST = default_mapping("SKR03", 2026, Taxation.IST)
IST_DAY = date(2026, 6, 10)


def ist_payment(
	payment: str, moves: list[tuple[str, str, str, str]], unmoved: str = "0"
) -> tuple[list[LedgerLine], list[TransferLine], list[Receipt]]:
	"""A Payment Entry that pays invoices and moves their tax per (invoice, account not yet due, due account, tax):
	its GL Entries, the rows of its table of taxes and a receipt per invoice paid in full. ``unmoved`` is tax moved
	without an invoice in the description."""
	voucher = f"Payment Entry:{payment}"
	lines, transfers, receipts = [], [], []
	for invoice, not_due, due, tax in moves:
		rate = Decimal("19") if not_due == "1766" else Decimal("7")
		gross = (d(tax) * (100 + rate) / rate).quantize(Decimal("0.01"))
		lines += [
			line("1200", debit=str(gross), voucher=voucher),
			line("1400", credit=str(gross), voucher=voucher),
			line(not_due, debit=tax, voucher=voucher),
			line(due, credit=tax, voucher=voucher),
		]
		description = f"Umbuchung {invoice}"
		transfers += [
			TransferLine(voucher, not_due, "Actual", False, "Deduct", d(tax), description),
			TransferLine(voucher, due, "Actual", False, "Add", d(tax), description),
		]
		receipts.append(
			Receipt(voucher, IST_DAY, invoice, gross, {not_due: d(tax)}, {}, True, party="Kunde Ist")
		)
	if d(unmoved):
		lines += [line("1766", debit=unmoved, voucher=voucher), line("1776", credit=unmoved, voucher=voucher)]
		transfers += [
			TransferLine(voucher, "1766", "Actual", False, "Deduct", d(unmoved), "Umbuchung"),
			TransferLine(voucher, "1776", "Actual", False, "Add", d(unmoved), "Umbuchung"),
		]
	return lines, transfers, receipts


def ist_month() -> tuple[list[LedgerLine], Receipts]:
	"""An invoice of the month, not yet paid; a payment of an invoice of May; a payment of two invoices of April at 19
	and 7 %; a Journal Entry on the due account."""
	lines = [
		line("1400", debit="1190", voucher="Sales Invoice:RE-6"),
		line("8400", credit="1000", voucher="Sales Invoice:RE-6"),
		line("1766", credit="190", voucher="Sales Invoice:RE-6"),
		line("1200", debit="19", voucher="Journal Entry:JE-6"),
		line("1776", credit="19", voucher="Journal Entry:JE-6"),
	]
	transfers, receipts = [], []
	for payment, moves in (
		("ZE-1", [("RE-5", "1766", "1776", "190.00")]),
		("ZE-2", [("RE-4", "1766", "1776", "38.00"), ("RE-3", "1761", "1771", "14.00")]),
	):
		paid_lines, paid_transfers, paid = ist_payment(payment, moves)
		lines += paid_lines
		transfers += paid_transfers
		receipts += paid
	return lines, Receipts(tuple(receipts), tuple(transfers))


def ist_contributions(lines, receipts, mapping=IST):
	result = calculate(lines, mapping, receipts=receipts, tax_of_payment=tax_of_payment)
	return result, contributions(lines, mapping, receipts=result.receipts)


class IstContributionsTest(TestCase):
	"""Bei Ist the base of Kz 81 and 86 is the tax the payments move to the due account, divided by the rate
	(calculation.py): behind them stand the vouchers of the moves, each with the invoice it pays, and they add up to
	the Kennzahl; the revenue accounts of the invoices give them nothing."""

	def test_behind_kz_81_and_86_stand_the_moves_with_the_invoices_they_pay(self):
		_result, found = ist_contributions(*ist_month())
		self.assertEqual(
			found["81"],
			[
				Contribution("81", "Journal Entry:JE-6", ("1776",), d("0"), d("19"), d("100.00")),
				Contribution(
					"81", "Payment Entry:ZE-1", ("1776",), d("0"), d("190.00"), d("1000.00"), "RE-5"
				),
				Contribution("81", "Payment Entry:ZE-2", ("1776",), d("0"), d("38.00"), d("200.00"), "RE-4"),
			],
		)
		self.assertEqual(
			found["86"],
			[Contribution("86", "Payment Entry:ZE-2", ("1771",), d("0"), d("14.00"), d("200.00"), "RE-3")],
		)

	def test_the_invoice_of_the_month_and_its_revenue_account_give_kz_81_nothing(self):
		_result, found = ist_contributions(*ist_month())
		vouchers = {item.voucher for items in found.values() for item in items}
		self.assertNotIn("Sales Invoice:RE-6", vouchers)
		self.assertNotIn("8400", {account for item in found["81"] for account in item.accounts})

	def test_the_vouchers_add_up_to_the_kennzahl_of_the_core(self):
		result, found = ist_contributions(*ist_month())
		for number in ("81", "86"):
			with self.subTest(kennzahl=number):
				self.assertEqual(
					sum((item.amount for item in found[number]), ZERO), result.values[number].amount
				)

	def test_a_payment_of_two_invoices_at_one_rate_stands_once_per_invoice(self):
		lines, transfers, receipts = ist_payment(
			"ZE-3", [("RE-7", "1766", "1776", "19.00"), ("RE-8", "1766", "1776", "57.00")]
		)
		_result, found = ist_contributions(lines, Receipts(tuple(receipts), tuple(transfers)))
		self.assertEqual(
			[(item.voucher, item.invoice, item.credit, item.amount) for item in found["81"]],
			[
				("Payment Entry:ZE-3", "RE-7", d("19.00"), d("100.00")),
				("Payment Entry:ZE-3", "RE-8", d("57.00"), d("300.00")),
			],
		)

	def test_a_move_without_an_invoice_stands_beside_the_invoices_of_its_payment(self):
		lines, transfers, receipts = ist_payment("ZE-4", [("RE-9", "1766", "1776", "19.00")], unmoved="38.00")
		_result, found = ist_contributions(lines, Receipts(tuple(receipts), tuple(transfers)))
		self.assertEqual(
			[(item.invoice, item.credit, item.amount) for item in found["81"]],
			[("RE-9", d("19.00"), d("100.00")), (None, d("38.00"), d("200.00"))],
		)

	def test_the_cents_of_the_bases_add_up_to_the_base_of_the_kennzahl(self):
		"""Three moves of 0.10 € give bases of 0.5263… € each, and the Kennzahl the base of 0.30 €, 1.58 €
		(rounding.base_from_tax); the cent the rounded bases exceed it by stays with the first, as rounding.
		apportion_cents does for the tax a voucher books."""
		lines, transfers, receipts = [], [], []
		for number in (1, 2, 3):
			paid = ist_payment(f"ZE-1{number}", [(f"RE-1{number}", "1766", "1776", "0.10")])
			lines += paid[0]
			transfers += paid[1]
			receipts += paid[2]
		result, found = ist_contributions(lines, Receipts(tuple(receipts), tuple(transfers)))
		self.assertEqual(result.values["81"].amount, d("1.58"))
		self.assertEqual([item.amount for item in found["81"]], [d("0.52"), d("0.53"), d("0.53")])

	def test_a_reversed_move_takes_its_base_off(self):
		lines = [
			line("1766", credit="19.00", voucher="Payment Entry:ZE-5"),
			line("1776", debit="19.00", voucher="Payment Entry:ZE-5"),
			line("1766", debit="38.00", voucher="Payment Entry:ZE-6"),
			line("1776", credit="38.00", voucher="Payment Entry:ZE-6"),
		]
		result, found = ist_contributions(lines, Receipts())
		self.assertEqual(
			[(item.voucher, item.debit, item.credit, item.amount) for item in found["81"]],
			[
				("Payment Entry:ZE-5", d("19.00"), d("0"), d("-100.00")),
				("Payment Entry:ZE-6", d("0"), d("38.00"), d("200.00")),
			],
		)
		self.assertEqual(result.values["81"].amount, d("100.00"))

	def test_every_other_kennzahl_stands_as_under_soll(self):
		"""A bad debt at 19 % gives its Kz 50 as under Soll, while its Kz 81 stands only behind the moves."""
		lines = [*ist_month()[0], line("2406", debit="500", voucher="Journal Entry:JE-7")]
		result, found = ist_contributions(lines, ist_month()[1])
		self.assertEqual(
			found["50"], [Contribution("50", "Journal Entry:JE-7", ("2406",), d("500"), d("0"), d("500"))]
		)
		for number in result.values.keys() | found.keys():
			with self.subTest(kennzahl=number):
				if number == "83":
					continue
				total = sum((item.amount for item in found.get(number, ())), ZERO)
				value = result.values.get(number)
				self.assertEqual(total, value.amount if value else ZERO)

	def test_a_base_derived_from_an_account_not_yet_due_stands_not_behind_kz_81(self):
		"""An invoice whose base stands on an account without a rule gets a base derived from its tax by a Verprobung
		that derives one; bei Ist Kz 81 takes nothing of it (calculation.py)."""
		deriving = Mapping(
			"SKR03",
			(
				AccountRule("8400", "81", Side.CREDIT),
				AccountRule("1776", "81", Side.CREDIT, base_from_tax=True),
			),
			(TaxCheck("Umsatzsteuer nicht fällig 19 %", ("8400",), ("1766",), derived_base="81"),),
			taxation=Taxation.IST,
		)
		lines, transfers, receipts = ist_payment("ZE-10", [("RE-13", "1766", "1776", "19.00")])
		lines += [
			line("1400", debit="1190", voucher="Journal Entry:JE-8"),
			line("1590", credit="1000", voucher="Journal Entry:JE-8"),
			line("1766", credit="190", voucher="Journal Entry:JE-8"),
		]
		self.assertTrue(derive_bases(lines, deriving))
		result, found = ist_contributions(lines, Receipts(tuple(receipts), tuple(transfers)), deriving)
		self.assertEqual(
			[(item.voucher, item.amount) for item in found["81"]], [("Payment Entry:ZE-10", d("100.00"))]
		)
		self.assertEqual(result.values["81"].amount, d("100.00"))

	def test_a_payment_that_moves_no_tax_of_its_invoice_stands_not_behind_kz_81(self):
		lines, transfers, receipts = ist_payment("ZE-8", [("RE-11", "1766", "1776", "19.00")])
		unmoved = Receipt(
			"Payment Entry:ZE-9",
			IST_DAY,
			"RE-12",
			d("119.00"),
			{"1766": d("19.00")},
			{},
			True,
			party="Kunde Ist",
		)
		result, found = ist_contributions(lines, Receipts((*receipts, unmoved), tuple(transfers)))
		self.assertIn("Payment Entry:ZE-9", [check.payment for check in result.receipts])
		self.assertEqual(
			[(item.voucher, item.invoice) for item in found["81"]], [("Payment Entry:ZE-8", "RE-11")]
		)

	def test_under_soll_no_invoice_is_named(self):
		found = contributions(verified_month(), SKR03)
		self.assertEqual({item.invoice for items in found.values() for item in items}, {None})


class IstReportRowsTest(TestCase):
	def test_a_voucher_row_of_a_move_names_the_paid_invoice(self):
		lines, receipts = ist_month()
		result, found = ist_contributions(lines, receipts)
		rows = report_rows(
			result,
			IST.catalogue,
			found,
			posting_dates={},
			account_names={"1776": "1776 - Umsatzsteuer 19 % - STB"},
			parties={"Payment Entry:ZE-1": "Kunde Ist"},
			print_label="Drucken",
			cancelled_label="Storniert",
			currency="EUR",
			paid_invoices=True,
		)
		(row,) = [row for row in rows if row.get("voucher_no") == "ZE-1"]
		self.assertEqual(
			(row["kennzahl"], row["party"], row["paid_invoice"], row["account"], row["amount"]),
			("81", "Kunde Ist", "RE-5", "1776 - Umsatzsteuer 19 % - STB", d("1000.00")),
		)
		(journal,) = [row for row in rows if row.get("voucher_no") == "JE-6"]
		self.assertIsNone(journal["paid_invoice"])
		self.assertNotIn("paid_invoice", COLUMNS)

	def test_under_soll_the_rows_have_no_paid_invoice(self):
		rows = rows_of(verified_month())
		self.assertFalse([row for row in rows if "paid_invoice" in row])
