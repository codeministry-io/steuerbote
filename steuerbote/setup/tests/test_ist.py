"""Steuerbote einrichten bei Ist-Versteuerung: the open points of the accounts not yet due of the defaults and of Disable
Rounded Total, and none under Soll. The accounts are those of the Standardkontenrahmen; nothing here is real data."""

from unittest import TestCase

from steuerbote.setup import ist
from steuerbote.setup.ist import (
	NOT_DUE_ACCOUNT_MISSING,
	NOT_DUE_ACCOUNT_NOT_TAX,
	ROUNDED_TOTAL_NOT_DISABLED,
	TAX,
)
from steuerbote.setup.steps import Note
from steuerbote.ustva import Taxation
from steuerbote.ustva.receipts import Case

ALL_TAX_SKR03 = {"1766": TAX, "1761": TAX}
ALL_TAX_SKR04 = {"3816": TAX, "3811": TAX}


class AccountsToReadTest(TestCase):
	def test_bei_ist_the_accounts_not_yet_due_the_payments_move_from(self):
		self.assertEqual(ist.accounts_to_read("SKR03", Taxation.IST), ("1766", "1761"))
		self.assertEqual(ist.accounts_to_read("SKR04", Taxation.IST), ("3816", "3811"))

	def test_under_soll_and_for_a_chart_without_defaults_none(self):
		self.assertEqual(ist.accounts_to_read("SKR03", Taxation.SOLL), ())
		self.assertEqual(ist.accounts_to_read("SKR04", Taxation.SOLL), ())
		self.assertEqual(ist.accounts_to_read("Eigener Kontenrahmen", Taxation.IST), ())
		self.assertEqual(ist.accounts_to_read(None, Taxation.IST), ())


class OpenPointsTest(TestCase):
	def test_nothing_is_open_when_the_accounts_are_tax_accounts_and_the_total_is_not_rounded(self):
		self.assertEqual(ist.open_points("SKR03", Taxation.IST, ALL_TAX_SKR03, True), ())
		self.assertEqual(ist.open_points("SKR04", Taxation.IST, ALL_TAX_SKR04, True), ())

	def test_each_missing_account_not_yet_due_is_an_open_point_with_its_kennzahl_and_due_account(self):
		"""The ERPNext template SKR03 holds no account not yet due (docs/ustva-kennzahlen.md [I11])."""
		self.assertEqual(
			ist.open_points("SKR03", Taxation.IST, {}, True),
			(
				Note(NOT_DUE_ACCOUNT_MISSING, ("1766", "81", "1776"), open=True),
				Note(NOT_DUE_ACCOUNT_MISSING, ("1761", "86", "1771"), open=True),
			),
		)
		self.assertEqual(
			ist.open_points("SKR04", Taxation.IST, {"3816": TAX}, True),
			(Note(NOT_DUE_ACCOUNT_MISSING, ("3811", "86", "3801"), open=True),),
		)

	def test_an_account_not_yet_due_without_the_account_type_tax_is_an_open_point(self):
		"""The ERPNext template SKR04 holds 3811 and 3816 without an Account Type (docs/ustva-kennzahlen.md [I11])."""
		self.assertEqual(
			ist.open_points("SKR04", Taxation.IST, {"3816": "", "3811": "Chargeable"}, True),
			(
				Note(NOT_DUE_ACCOUNT_NOT_TAX, ("3816", "81", "3806"), open=True),
				Note(NOT_DUE_ACCOUNT_NOT_TAX, ("3811", "86", "3801"), open=True),
			),
		)

	def test_a_rounded_total_is_an_open_point_naming_the_case_of_the_rounding_adjustment(self):
		self.assertEqual(
			ist.open_points("SKR03", Taxation.IST, ALL_TAX_SKR03, False),
			(Note(ROUNDED_TOTAL_NOT_DISABLED, (Case.ROUNDING_ADJUSTMENT.value,), open=True),),
		)
		self.assertEqual(Case.ROUNDING_ADJUSTMENT.value, 23)

	def test_the_points_of_the_accounts_come_first_then_the_rounded_total(self):
		self.assertEqual(
			[note.template for note in ist.open_points("SKR03", Taxation.IST, {"1761": "Chargeable"}, False)],
			[NOT_DUE_ACCOUNT_MISSING, NOT_DUE_ACCOUNT_NOT_TAX, ROUNDED_TOTAL_NOT_DISABLED],
		)

	def test_a_chart_without_defaults_names_only_the_rounded_total(self):
		self.assertEqual(ist.open_points("Eigener Kontenrahmen", Taxation.IST, {}, True), ())
		self.assertEqual(
			ist.open_points("Eigener Kontenrahmen", Taxation.IST, {}, False),
			(Note(ROUNDED_TOTAL_NOT_DISABLED, (23,), open=True),),
		)

	def test_under_soll_nothing_is_open(self):
		for chart in ("SKR03", "SKR04", "Eigener Kontenrahmen", None):
			with self.subTest(chart=chart):
				self.assertEqual(ist.open_points(chart, Taxation.SOLL, {}, False), ())

	def test_every_point_is_left_to_the_user_and_the_setup_makes_no_account_and_changes_no_setting(self):
		"""The points only name what is missing; the core returns notes and has nothing to write with."""
		points = ist.open_points("SKR03", Taxation.IST, {}, False)
		self.assertTrue(points)
		self.assertTrue(all(isinstance(note, Note) and note.open for note in points))

	def test_the_messages_are_the_templates_of_the_notes(self):
		self.assertEqual(
			ist.MESSAGES, (NOT_DUE_ACCOUNT_MISSING, NOT_DUE_ACCOUNT_NOT_TAX, ROUNDED_TOTAL_NOT_DISABLED)
		)
		for message, count in zip(ist.MESSAGES, (3, 3, 1), strict=True):
			with self.subTest(message=message):
				self.assertEqual(message.format(*range(count)).count("{"), 0)
				self.assertIn(f"{{{count - 1}}}", message)
