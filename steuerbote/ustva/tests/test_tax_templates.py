"""The accounts of the tax templates against the Kontenzuordnung: which have no place, and their hints."""

from decimal import Decimal
from unittest import TestCase

from steuerbote.ustva import Taxation, default_mapping, tax_templates
from steuerbote.ustva.calculation import AccountBalance, LedgerLine
from steuerbote.ustva.defaults import SKR03, deliberately_without_kennzahl
from steuerbote.ustva.plausibility import Code, Severity
from steuerbote.ustva.tax_templates import TemplateAccount, balances, hints, without_place
from steuerbote.ustva.tests.test_plausibility import FIGURES


def d(value: str) -> Decimal:
	return Decimal(value)


def account(
	number: str | None, name: str = "Umsatzsteuer 16 %", *templates: str, docname: str | None = None
) -> TemplateAccount:
	return TemplateAccount(
		account=(f"{number} - {name} - STB" if number else f"{name} - STB") if docname is None else docname,
		account_number=number,
		account_name=name,
		templates=templates or ("Inland 16 % - STB",),
	)


OSS = account("1767", "Umsatzsteuer aus im anderen EU-Land steuerpflichtigen Lieferungen", "OSS - STB")
OUTPUT_TAX_19 = account("1776", "Umsatzsteuer 19 %", "Inland 19 % - STB")
INPUT_TAX_19 = account("1576", "Abziehbare Vorsteuer 19 %", "Einkauf Inland - STB")
WATCHED = account("1548", "Vorsteuer im Folgejahr abziehbar", "Einkauf Folgejahr - STB")
WITHOUT_PLACE = account("1775", "Umsatzsteuer 16 %", "Inland 16 % - STB", "Artikel 16 % - STB")
WITHOUT_NUMBER = account(None, "Steuer Sonderfall", "Sonderfall - STB")


class TemplateAccountTest(TestCase):
	def test_an_account_without_number_has_none(self):
		self.assertIsNone(WITHOUT_NUMBER.account_number)

	def test_the_number_is_one_a_rule_could_match(self):
		for number in ("", " 1775", "1775 "):
			with self.subTest(number=number), self.assertRaisesRegex(ValueError, "not an account number"):
				account(number)

	def test_names_the_account_in_erpnext(self):
		with self.assertRaisesRegex(ValueError, "names no account"):
			account("1775", docname="")

	def test_comes_from_at_least_one_template(self):
		with self.assertRaisesRegex(ValueError, "1775 - Umsatzsteuer 16 % - STB is named by no template"):
			TemplateAccount("1775 - Umsatzsteuer 16 % - STB", "1775", "Umsatzsteuer 16 %", ())

	def test_keeps_its_templates_as_a_tuple(self):
		self.assertEqual(
			TemplateAccount("1775 - X - STB", "1775", "X", ["A - STB", "B - STB"]).templates,  # type: ignore[arg-type]
			("A - STB", "B - STB"),
		)


class WithoutPlaceTest(TestCase):
	def test_accounts_the_mapping_maps_checks_or_watches_have_a_place(self):
		self.assertEqual(without_place((OUTPUT_TAX_19, INPUT_TAX_19, WATCHED), SKR03), ())

	def test_an_account_without_rule_check_or_watched_entry_has_none(self):
		self.assertEqual(without_place((OUTPUT_TAX_19, WITHOUT_PLACE), SKR03), (WITHOUT_PLACE,))

	def test_an_account_deliberately_without_kennzahl_is_left_out(self):
		self.assertEqual(without_place((OSS,), SKR03), (OSS,))
		self.assertEqual(without_place((OSS,), SKR03, deliberately_without_kennzahl("SKR03")), ())

	def test_an_account_without_number_never_has_a_place(self):
		self.assertEqual(
			without_place((WITHOUT_NUMBER,), SKR03, deliberately_without_kennzahl("SKR03")), (WITHOUT_NUMBER,)
		)

	def test_keeps_the_order_given(self):
		self.assertEqual(
			without_place((WITHOUT_NUMBER, OUTPUT_TAX_19, WITHOUT_PLACE), SKR03),
			(WITHOUT_NUMBER, WITHOUT_PLACE),
		)

	def test_an_account_only_templates_without_kennzahl_name_is_left_out(self):
		own_oss = account(None, "Umsatzsteuer Österreich", "OSS Österreich - STB")
		self.assertEqual(without_place((own_oss,), SKR03, (), {"OSS Österreich - STB"}), ())

	def test_an_account_another_template_names_as_well_keeps_its_hint(self):
		self.assertEqual(without_place((WITHOUT_PLACE,), SKR03, (), {"Inland 16 % - STB"}), (WITHOUT_PLACE,))


class BalancesTest(TestCase):
	def test_sums_debits_and_credits_of_the_accounts_asked_for(self):
		lines = [
			LedgerLine("1775", credit=d("160.00"), voucher="Sales Invoice:A"),
			LedgerLine("1775", debit=d("16.00"), voucher="Sales Invoice:B"),
			LedgerLine("8400", credit=d("1000.00"), voucher="Sales Invoice:A"),
		]
		self.assertEqual(balances(lines, ["1775"]), {"1775": AccountBalance("1775", d("16.00"), d("160.00"))})

	def test_an_account_without_postings_has_none(self):
		self.assertEqual(balances([], ["1775"]), {})


class HintsTest(TestCase):
	def test_a_balance_without_place_holds_the_return_and_says_where_to_give_it_one(self):
		(hint,) = hints((WITHOUT_PLACE,), {"1775": AccountBalance("1775", d("16.00"), d("160.00"))}, FIGURES)
		self.assertEqual(
			(hint.code, hint.severity), (Code.TAX_TEMPLATE_BALANCE_WITHOUT_PLACE, Severity.ERROR)
		)
		self.assertEqual(
			hint.text,
			"Konto 1775 Umsatzsteuer 16 % aus den Steuervorlagen „Inland 16 % - STB“ und „Artikel 16 % - STB“ "
			"hat keinen Platz in der Kontenzuordnung und im Zeitraum einen Saldo von 144,00 € im Haben "
			"(Soll 16,00 €, Haben 160,00 €), der in keine Kennzahl eingeht. Ordnen Sie es in der Kontenzuordnung "
			"unter „Zuordnungen“ einer Kennzahl zu, prüfen Sie es unter „Verprobungen“ als Steuerkonto, oder "
			"beobachten Sie es unter „Beobachtete Konten“. Bis dahin ist die Meldung nicht bereit.",
		)
		self.assertEqual((hint.voucher_type, hint.voucher_no, hint.party), ("", "", ""))

	def test_the_verprobung_of_the_defaults_that_checks_the_account_is_named_with_its_base_account(self):
		owed = account(
			"1774", "Umsatzsteuer aus innergemeinschaftlichem Erwerb 19 %", "Lieferung aus der EU - STB"
		)
		(hint,) = hints(
			(owed,), {"1774": AccountBalance("1774", d("0"), d("38.00"))}, FIGURES, defaults=SKR03
		)
		self.assertEqual(hint.code, Code.TAX_TEMPLATE_BALANCE_WITHOUT_PLACE)
		self.assertTrue(
			hint.text.endswith(
				"der in keine Kennzahl eingeht. Die Vorgaben für SKR03 prüfen es in der Verprobung „Umsatzsteuer aus "
				"innergemeinschaftlichem Erwerb 19 %“, die die Bemessungsgrundlage eines Belegs ohne Grundlagenkonto "
				"in Kz 89 meldet. Die Verprobung braucht ein Grundlagenkonto der Vorgabe, etwa 3425: Legen Sie es an, "
				"wenn es im Kontenplan fehlt (es braucht keine Buchungen), und übernehmen Sie die Verprobung in der "
				"Kontenzuordnung mit „Vorgaben aktualisieren“. Bis dahin ist die Meldung nicht bereit."
			),
			hint.text,
		)

	def test_an_account_the_defaults_map_is_named_with_its_kennzahl(self):
		(hint,) = hints(
			(INPUT_TAX_19,), {"1576": AccountBalance("1576", d("19.00"), d("0"))}, FIGURES, defaults=SKR03
		)
		self.assertIn(
			"der in keine Kennzahl eingeht. Die Vorgaben für SKR03 ordnen es Kz 66 zu: Übernehmen Sie die Zeile in "
			"der Kontenzuordnung mit „Vorgaben aktualisieren“. Bis dahin ist die Meldung nicht bereit.",
			hint.text,
		)

	def test_a_verprobung_without_a_kennzahl_for_a_derived_base_names_its_base_account_only(self):
		owed = account(
			"1779", "Umsatzsteuer aus innergemeinschaftlichem Erwerb ohne Vorsteuerabzug", "EU - STB"
		)
		(hint,) = hints((owed,), {"1779": AccountBalance("1779", d("0"), d("7.00"))}, FIGURES, defaults=SKR03)
		self.assertIn(
			"Die Vorgaben für SKR03 prüfen es in der Verprobung „Umsatzsteuer aus innergemeinschaftlichem Erwerb ohne "
			"Vorsteuerabzug“. Die Verprobung braucht ein Grundlagenkonto der Vorgabe, etwa 3430:",
			hint.text,
		)

	def test_an_account_the_defaults_do_not_name_gets_the_tables_of_the_mapping(self):
		(hint,) = hints(
			(WITHOUT_PLACE,), {"1775": AccountBalance("1775", d("0"), d("16.00"))}, FIGURES, defaults=SKR03
		)
		self.assertIn("Ordnen Sie es in der Kontenzuordnung unter „Zuordnungen“ einer Kennzahl zu", hint.text)

	def test_an_account_without_a_balance_stays_a_hint(self):
		(hint,) = hints((WITHOUT_PLACE,), {}, FIGURES, defaults=SKR03)
		self.assertEqual((hint.code, hint.severity), (Code.TAX_TEMPLATE_WITHOUT_PLACE, Severity.HINT))

	def test_a_debit_balance(self):
		(hint,) = hints((WITHOUT_PLACE,), {"1775": AccountBalance("1775", d("50.00"), d("0"))}, FIGURES)
		self.assertIn("einen Saldo von 50,00 € im Soll (Soll 50,00 €, Haben 0,00 €)", hint.text)

	def test_says_when_the_account_has_no_balance_in_the_period(self):
		for found in ({}, {"1775": AccountBalance("1775", d("16.00"), d("16.00"))}):
			with self.subTest(balances=found):
				(hint,) = hints((account("1775", "Umsatzsteuer 16 %"),), found, FIGURES)
				self.assertEqual(
					hint.text,
					"Konto 1775 Umsatzsteuer 16 % aus der Steuervorlage „Inland 16 % - STB“ hat keinen Platz in "
					"der Kontenzuordnung; im Zeitraum hat es keinen Saldo.",
				)

	def test_names_three_templates_and_more_in_a_list(self):
		three = account("1775", "Umsatzsteuer 16 %", "A - STB", "B - STB", "C - STB")
		(hint,) = hints((three,), {}, FIGURES)
		self.assertIn("aus den Steuervorlagen „A - STB“, „B - STB“ und „C - STB“ hat", hint.text)

	def test_an_account_without_number_can_have_no_rule(self):
		(hint,) = hints((WITHOUT_NUMBER,), {}, FIGURES)
		self.assertEqual(
			hint.text,
			"Konto Steuer Sonderfall aus der Steuervorlage „Sonderfall - STB“ hat keine Kontonummer, "
			"deshalb kann keine Regel der Kontenzuordnung es zuordnen.",
		)

	def test_one_hint_per_account_in_the_order_given(self):
		found = hints((WITHOUT_NUMBER, WITHOUT_PLACE), {}, FIGURES)
		self.assertEqual(
			[hint.text.split(" aus ")[0] for hint in found],
			["Konto Steuer Sonderfall", "Konto 1775 Umsatzsteuer 16 %"],
		)


DueAccount = tax_templates.DueAccount
on_due_accounts = tax_templates.on_due_accounts
due_account_hints = tax_templates.due_account_hints


class OnDueAccountsTest(TestCase):
	"""Bei Ist-Versteuerung an invoice books its tax on the account not yet due until the payment (DATEV Dok.-Nr.
	1080673), so a template of sales taxes that books the tax of a domestic turnover at 19 or 7 % on the due account is
	named, with the account not yet due of the defaults; under Soll the check stays as it is."""

	def ist(self, chart: str):
		return default_mapping(chart, 2026, Taxation.IST)

	def test_bei_ist_a_template_on_the_due_account_is_named_with_the_account_not_yet_due_of_the_defaults(
		self,
	):
		for chart, due, kennzahl, not_due in (
			("SKR03", "1776", "81", "1766"),
			("SKR03", "1771", "86", "1761"),
			("SKR04", "3806", "81", "3816"),
			("SKR04", "3801", "86", "3811"),
		):
			with self.subTest(chart=chart, due=due):
				template = account(due, "Umsatzsteuer", "Inland - STB")
				self.assertEqual(
					on_due_accounts((template,), self.ist(chart), self.ist(chart)),
					(DueAccount(template, kennzahl, not_due),),
				)

	def test_bei_ist_a_template_on_the_account_not_yet_due_is_right(self):
		for chart, not_due in (("SKR03", "1766"), ("SKR03", "1761"), ("SKR04", "3816"), ("SKR04", "3811")):
			with self.subTest(chart=chart, not_due=not_due):
				template = account(not_due, "Umsatzsteuer nicht fällig", "Inland - STB")
				self.assertEqual(on_due_accounts((template,), self.ist(chart), self.ist(chart)), ())

	def test_under_soll_no_template_is_named(self):
		for chart, numbers in (("SKR03", ("1776", "1766", "1771")), ("SKR04", ("3806", "3816", "3801"))):
			with self.subTest(chart=chart):
				soll = default_mapping(chart, 2026)
				templates = tuple(account(number, "Umsatzsteuer", "Inland - STB") for number in numbers)
				self.assertEqual(on_due_accounts(templates, soll, soll), ())

	def test_other_accounts_and_accounts_without_number_are_no_due_account(self):
		templates = (OSS, INPUT_TAX_19, WITHOUT_PLACE, WITHOUT_NUMBER)
		self.assertEqual(on_due_accounts(templates, self.ist("SKR03"), self.ist("SKR03")), ())

	def test_without_defaults_the_account_not_yet_due_comes_from_the_mapping(self):
		template = account("1776", "Umsatzsteuer 19 %", "Inland 19 % - STB")
		self.assertEqual(
			on_due_accounts((template,), self.ist("SKR03")), (DueAccount(template, "81", "1766"),)
		)

	def test_a_due_account_the_defaults_pair_with_no_account_not_yet_due_names_none(self):
		template = account("1776", "Umsatzsteuer 19 %", "Inland 19 % - STB")
		self.assertEqual(
			on_due_accounts((template,), self.ist("SKR03"), default_mapping("SKR03", 2026)),
			(DueAccount(template, "81", None),),
		)

	def test_the_hint_names_the_templates_the_due_account_and_the_account_not_yet_due(self):
		template = account("1776", "Umsatzsteuer 19 %", "Inland 19 % - STB", "Artikel 19 % - STB")
		(hint,) = due_account_hints((DueAccount(template, "81", "1766"),))
		self.assertEqual((hint.code, hint.severity), (Code.TAX_TEMPLATE_ON_DUE_ACCOUNT, Severity.WARNING))
		self.assertEqual(hint.code.value, "STEUERVORLAGE-FAELLIGES-KONTO")
		self.assertEqual(
			hint.text,
			"Die Steuervorlagen „Inland 19 % - STB“ und „Artikel 19 % - STB“ buchen die Umsatzsteuer eines "
			"Inlandsumsatzes (Kz 81) auf das fällige Konto 1776 Umsatzsteuer 19 %. Bei Ist-Versteuerung gehört die "
			"Steuer einer Ausgangsrechnung bis zur Zahlung auf das nicht fällige Konto, und erst die Zahlung bucht "
			"sie um: Stellen Sie die Vorlage auf das Konto 1766 der Vorgaben um.",
		)

	def test_the_hint_without_an_account_not_yet_due_points_to_the_mapping(self):
		template = account("1776", "Umsatzsteuer 19 %", "Inland 19 % - STB")
		(hint,) = due_account_hints((DueAccount(template, "81", None),))
		self.assertTrue(
			hint.text.startswith(
				"Die Steuervorlage „Inland 19 % - STB“ bucht die Umsatzsteuer eines Inlandsumsatzes (Kz 81) auf das "
				"fällige Konto 1776 Umsatzsteuer 19 %."
			)
		)
		self.assertTrue(
			hint.text.endswith(
				"Stellen Sie die Vorlage auf das nicht fällige Konto um, das die Kontenzuordnung unter "
				"„Verprobungen“ zu Kz 81 prüft."
			)
		)

	def test_one_hint_per_account_in_the_order_given(self):
		found = (
			DueAccount(account("1776", "Umsatzsteuer 19 %", "A - STB"), "81", "1766"),
			DueAccount(account("1771", "Umsatzsteuer 7 %", "B - STB"), "86", "1761"),
		)
		self.assertEqual(
			[hint.text.split(" buch")[0] for hint in due_account_hints(found)],
			["Die Steuervorlage „A - STB“", "Die Steuervorlage „B - STB“"],
		)
