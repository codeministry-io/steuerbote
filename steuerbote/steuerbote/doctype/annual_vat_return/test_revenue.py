"""The Umsatzerlöse of the year against the sales of the Umsatzsteuererklärung 2026, without a bench: the lines that
hold the Lieferungen und sonstigen Leistungen, the rounding of the lines and the tolerance, and the hint by the source
of the Umsatzerlöse. Every name and amount is invented."""

from decimal import Decimal
from unittest import TestCase

from steuerbote.steuerbote.doctype.annual_vat_return import revenue
from steuerbote.steuerbote.doctype.annual_vat_return.revenue import Revenue, Source
from steuerbote.ustjahr.form import Severity, catalogue_for

CATALOGUE = catalogue_for(2026)
SALES_19 = "E3003303"
"""Line 24, Kz 177: Lieferungen und sonstige Leistungen zu 19 %."""
WERTABGABE_19 = "E3003405"
"""Line 25, Kz 178: Lieferungen nach § 3 Absatz 1b UStG zu 19 %."""
EU_SALES = "E3103301"
"""Line 42, Kz 741: innergemeinschaftliche Lieferungen an Abnehmer mit Umsatzsteuer-Identifikationsnummer."""
VORSTEUER = "E3006201"
"""Line 85, Kz 320: Vorsteuerbeträge aus Rechnungen von anderen Unternehmern."""
TOLERANCE = Decimal("100")
ACCOUNTS = Revenue(Decimal("250000.40"), Source.ACCOUNTS, "JA-2026-00001")


def d(value: str) -> Decimal:
	return Decimal(value)


def amounts(**values: str) -> dict[str, Decimal]:
	named = {"sales": SALES_19, "wertabgabe": WERTABGABE_19, "eu": EU_SALES, "vorsteuer": VORSTEUER}
	return {named[key]: d(value) for key, value in values.items()}


class SalesFieldsTest(TestCase):
	def test_the_lines_of_the_lieferungen_und_sonstigen_leistungen(self):
		self.assertEqual(
			[field.line for field in revenue.sales_fields(CATALOGUE)],
			[24, 27, 30, 33, 34, 35, 42, 43, 44, 45, 46, 47, 48, 49, 51, 52, 53, 54, 65, 76, 78, 80, 81],
		)

	def test_the_unentgeltlichen_wertabgaben_earn_no_umsatzerloese(self):
		lines = {field.line for field in revenue.sales_fields(CATALOGUE)}
		self.assertEqual(lines & {25, 26, 28, 29, 31, 32}, set())

	def test_every_line_takes_a_kennzahl_of_the_sales_of_the_voranmeldung(self):
		for field in revenue.sales_fields(CATALOGUE):
			with self.subTest(line=field.line):
				self.assertIn(field.ustva, revenue.SALES)
				self.assertTrue(field.format.whole_euros)


class FindingsTest(TestCase):
	def found(self, given: Revenue | None, tolerance: Decimal = TOLERANCE, **values: str):
		return revenue.findings(CATALOGUE, amounts(**values), given, tolerance)

	def test_a_year_without_umsatzerloese_compares_nothing(self):
		self.assertEqual(self.found(None, sales="1000"), ())

	def test_the_cents_of_a_line_are_no_difference(self):
		self.assertEqual(self.found(ACCOUNTS, tolerance=d("0"), sales="250000"), ())

	def test_a_difference_within_a_euro_a_line_and_the_tolerance_gives_no_hint(self):
		self.assertEqual(self.found(ACCOUNTS, sales="200000", eu="49899"), ())
		(hint,) = self.found(ACCOUNTS, sales="200000", eu="49898")
		self.assertEqual(hint.values[4], "102.40")

	def test_the_hint_names_both_figures_the_lines_and_the_difference(self):
		(hint,) = self.found(ACCOUNTS, sales="240000", eu="5000", wertabgabe="3000", vorsteuer="7000")
		self.assertEqual((hint.code, hint.severity), ("SB-UMSATZERLOESE", Severity.HINT))
		self.assertFalse(hint.blocking)
		self.assertEqual(hint.fields, (SALES_19, EU_SALES))
		self.assertEqual(
			hint.text,
			"The Umsatzerlöse of the festgestellter Jahresabschluss JA-2026-00001 are 250000.40 euros, the "
			"Bemessungsgrundlagen of the Lieferungen und sonstigen Leistungen of the return 245000.00 euros (lines 24, "
			"42): a difference of 5000.40 euros, more than a euro a line and the tolerance of 100.00 euros. Sales of "
			"fixed assets, Anzahlungen and Erlöse that no line of the return takes explain such a difference; check it.",
		)

	def test_sales_beyond_the_umsatzerloese_give_a_negative_difference(self):
		(hint,) = self.found(ACCOUNTS, sales="260000")
		self.assertEqual(hint.values[2:5], ("260000.00", "24", "-9999.60"))

	def test_the_umsatzerloese_of_a_filed_e_bilanz(self):
		filed = Revenue(d("250000.40"), Source.EBILANZ, "EB-2026-00001")
		(hint,) = self.found(filed, sales="200000")
		self.assertEqual(hint.template, revenue.FROM_EBILANZ)
		self.assertTrue(
			hint.text.startswith("The Umsatzerlöse of the filed E-Bilanz EB-2026-00001 are 250000.40 euros")
		)

	def test_a_return_without_sales_says_so(self):
		(hint,) = self.found(ACCOUNTS, vorsteuer="7000")
		self.assertEqual((hint.template, hint.fields), (revenue.NONE_FROM_ACCOUNTS, ()))
		self.assertTrue(
			hint.text.startswith("The Umsatzerlöse of the festgestellter Jahresabschluss JA-2026-00001")
		)
		filed = Revenue(d("250000.40"), Source.EBILANZ, "EB-2026-00001")
		(hint,) = self.found(filed)
		self.assertEqual(hint.template, revenue.NONE_FROM_EBILANZ)

	def test_the_messages_are_those_of_the_hint(self):
		self.assertEqual(
			revenue.MESSAGES,
			(
				revenue.FROM_ACCOUNTS,
				revenue.FROM_EBILANZ,
				revenue.NONE_FROM_ACCOUNTS,
				revenue.NONE_FROM_EBILANZ,
				revenue.FROM_ACCOUNTS + revenue.IST_CHANGE,
				revenue.FROM_EBILANZ + revenue.IST_CHANGE,
				revenue.NONE_FROM_ACCOUNTS + revenue.IST_CHANGE,
				revenue.NONE_FROM_EBILANZ + revenue.IST_CHANGE,
			),
		)


class IstTest(TestCase):
	"""Bei Ist-Versteuerung an invoice books its tax on an account not yet due, and the return takes its Entgelt only
	in the period of the payment (§ 13 Abs. 1 Nr. 1 Buchst. b UStG): the hint names how much those accounts changed in
	the year, the tax of the invoices among the Umsatzerlöse whose Entgelte the return does not take yet."""

	NOT_DUE = revenue.NotDue(("1766", "1761"), d("950.10"))

	def found(self, given: Revenue | None, not_due: revenue.NotDue | None = NOT_DUE, **values: str):
		return revenue.findings(CATALOGUE, amounts(**values), given, TOLERANCE, not_due)

	def test_the_hint_names_the_change_of_the_accounts_not_yet_due(self):
		(hint,) = self.found(ACCOUNTS, sales="245000")
		self.assertEqual(hint.template, revenue.FROM_ACCOUNTS + revenue.IST_CHANGE)
		self.assertEqual(hint.values[6:], ("1766, 1761", "950.10"))
		self.assertEqual(
			hint.text,
			"The Umsatzerlöse of the festgestellter Jahresabschluss JA-2026-00001 are 250000.40 euros, the "
			"Bemessungsgrundlagen of the Lieferungen und sonstigen Leistungen of the return 245000.00 euros (lines 24): a "
			"difference of 5000.40 euros, more than a euro a line and the tolerance of 100.00 euros. Sales of fixed "
			"assets, Anzahlungen and Erlöse that no line of the return takes explain such a difference; check it. Bei "
			"Ist-Versteuerung the tax on the accounts not yet due 1766, 1761 changed in the year by 950.10 euros: it is "
			"the tax of invoices not yet paid, whose Entgelte are among the Umsatzerlöse but enter the return only with "
			"their payment.",
		)

	def test_a_decrease_is_named_with_its_sign(self):
		(hint,) = self.found(ACCOUNTS, revenue.NotDue(("1766",), d("-19")), sales="260000")
		self.assertEqual(hint.values[6:], ("1766", "-19.00"))

	def test_each_source_and_a_return_without_sales_have_their_hint_bei_ist(self):
		filed = Revenue(d("250000.40"), Source.EBILANZ, "EB-2026-00001")
		for given, values, template in (
			(filed, {"sales": "200000"}, revenue.FROM_EBILANZ),
			(ACCOUNTS, {"vorsteuer": "7000"}, revenue.NONE_FROM_ACCOUNTS),
			(filed, {}, revenue.NONE_FROM_EBILANZ),
		):
			with self.subTest(template=template):
				(hint,) = self.found(given, **values)
				self.assertEqual(hint.template, template + revenue.IST_CHANGE)

	def test_no_difference_gives_no_hint_bei_ist_either(self):
		self.assertEqual(self.found(ACCOUNTS, sales="250000"), ())
		self.assertEqual(self.found(None, sales="1000"), ())

	def test_under_soll_the_hint_stays_as_it_is(self):
		(hint,) = self.found(ACCOUNTS, None, sales="245000")
		self.assertEqual((hint.template, len(hint.values)), (revenue.FROM_ACCOUNTS, 6))
