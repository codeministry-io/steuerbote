"""The accounts the tax templates of a company name, against the Kontenzuordnung.

ERPNext books the tax of an invoice on the accounts of its tax templates. The Voranmeldung carries „die Steuer für
den Voranmeldungszeitraum“ (§ 18 Absatz 1 Satz 1 UStG), but an account that the mapping neither maps, nor checks as
a tax account of a Verprobung, nor watches enters no Kennzahl and holds nothing (Mapping.has_place): what a template
books there drops out of the return unseen. The defaults leave some accounts without Kennzahl on purpose, such as the
Umsatzsteuer of the OSS procedure, which the company declares in the Steuererklärung of the besonderes
Besteuerungsverfahren instead (§ 18j Absatz 4 UStG); defaults.deliberately_without_kennzahl lists them, and they are
not reported. Neither is an account that only templates name whose tax case feeds no Kennzahl, such as a template of
the case „Supply to Consumers in Another Member State (OSS)“ of a chart of the company's own. An account without number has no place at all, since the mapping works with account numbers.

Berechnen names each account without place with its templates and its balance in the period. An account without a
balance in the period is a hint. A balance on it is an error that holds the return: the tax it carries is missing from
the Kennzahlen, as on ERPNext's own SKR03 chart, whose template of an acquisition books the tax owed on 1774 while the
chart has no base account for the Verprobung of the defaults that checks 1774 (Vorgaben laden keeps a Verprobung only
with a base account). The error says where the account gets its place: the Verprobung or the rule of the defaults that
names it, or else the three tables of the Kontenzuordnung.
"""

from collections.abc import Collection, Iterable
from collections.abc import Mapping as ReadOnlyMapping
from dataclasses import dataclass
from decimal import Decimal

from steuerbote.ustva.calculation import AccountBalance, LedgerLine
from steuerbote.ustva.mapping import Mapping, TaxCheck, is_account_number
from steuerbote.ustva.plausibility import Code, Figures, Hint
from steuerbote.ustva.rounding import ZERO


@dataclass(frozen=True, slots=True)
class TemplateAccount:
	"""An account that tax templates of a company name, and those templates.

	``account`` is the name of the account in ERPNext and ``account_name`` the name the texts give it;
	``account_number`` is None for an account without number, which no rule can map.
	"""

	account: str
	account_number: str | None
	account_name: str
	templates: tuple[str, ...]

	def __post_init__(self) -> None:
		if not self.account:
			raise ValueError("a template account names no account")
		if self.account_number is not None and not is_account_number(self.account_number):
			raise ValueError(f"{self.account_number!r} is not an account number")
		object.__setattr__(self, "templates", tuple(self.templates))
		if not self.templates:
			raise ValueError(f"{self.account} is named by no template")


def without_place(
	accounts: Iterable[TemplateAccount],
	mapping: Mapping,
	deliberately_without_kennzahl: Collection[str] = frozenset(),
	templates_without_kennzahl: Collection[str] = frozenset(),
) -> tuple[TemplateAccount, ...]:
	"""The accounts that have no place in the mapping, in the order given.

	An account the defaults leave without Kennzahl on purpose, one of ``deliberately_without_kennzahl``, is left
	out, and so is an account that only templates name whose tax case feeds no Kennzahl of the Voranmeldung, those of
	``templates_without_kennzahl`` (steuerbote.taxcases.check.without_kennzahl); an account without number never has a
	place.
	"""
	return tuple(
		account
		for account in accounts
		if not set(account.templates) <= set(templates_without_kennzahl)
		and (
			account.account_number is None
			or not (
				mapping.has_place(account.account_number)
				or account.account_number in deliberately_without_kennzahl
			)
		)
	)


def balances(lines: Iterable[LedgerLine], account_numbers: Collection[str]) -> dict[str, AccountBalance]:
	"""The debits and credits of the period on the accounts asked for, by account number.

	An account without a posting in the lines has no entry.
	"""
	debits: dict[str, Decimal] = {}
	credits: dict[str, Decimal] = {}
	for line in lines:
		if line.account_number in account_numbers:
			debits[line.account_number] = debits.get(line.account_number, ZERO) + line.debit
			credits[line.account_number] = credits.get(line.account_number, ZERO) + line.credit
	return {number: AccountBalance(number, debits[number], credits[number]) for number in debits}


def hints(
	unplaced: Iterable[TemplateAccount],
	balances: ReadOnlyMapping[str, AccountBalance],
	figures: Figures,
	defaults: Mapping | None = None,
) -> list[Hint]:
	"""A hint per account without place, in the order given: the account, its templates and its balance.

	``balances`` holds the debits and credits of the period by account number; an account it lacks has no
	balance. An account with a balance is an error that says where it gets its place, from ``defaults``, the default
	mapping of the chart, when it names the account. An account without number gets a hint of its own, since no rule can
	map it.
	"""
	return [_hint(account, balances, figures, defaults) for account in unplaced]


def _hint(
	account: TemplateAccount,
	balances: ReadOnlyMapping[str, AccountBalance],
	figures: Figures,
	defaults: Mapping | None,
) -> Hint:
	templates = _templates(account.templates)
	if account.account_number is None:
		text = (
			f"Konto {account.account_name} aus {templates} hat keine Kontonummer, deshalb kann keine Regel der "
			"Kontenzuordnung es zuordnen."
		)
		return Hint(Code.TAX_TEMPLATE_WITHOUT_PLACE, text)
	subject = (
		f"Konto {account.account_number} {account.account_name} aus {templates} hat keinen Platz in der "
		"Kontenzuordnung"
	)
	balance = balances.get(account.account_number)
	if balance is None or not balance.balance:
		return Hint(Code.TAX_TEMPLATE_WITHOUT_PLACE, f"{subject}; im Zeitraum hat es keinen Saldo.")
	side = "Soll" if balance.balance > ZERO else "Haben"
	totals = f"Soll {figures.money(balance.debit)}, Haben {figures.money(balance.credit)}"
	text = (
		f"{subject} und im Zeitraum einen Saldo von {figures.money(abs(balance.balance))} im {side} ({totals}), "
		f"der in keine Kennzahl eingeht. {_remedy(account.account_number, defaults)} Bis dahin ist die Meldung nicht "
		"bereit."
	)
	return Hint(Code.TAX_TEMPLATE_BALANCE_WITHOUT_PLACE, text)


def _remedy(number: str, defaults: Mapping | None) -> str:
	"""Where an account gets its place: in the Verprobung of the defaults that checks it, which needs one of its base
	accounts in the chart, or in the rule of the defaults that maps it, else in one of the tables of the mapping."""
	if defaults is not None:
		check = next((check for check in defaults.checks if number in check.tax_accounts), None)
		if check is not None:
			return _check_remedy(defaults.chart, check)
		rule = defaults.rule_for(number)
		if rule is not None:
			return (
				f"Die Vorgaben für {defaults.chart} ordnen es Kz {rule.kennzahl} zu: Übernehmen Sie die Zeile in der "
				"Kontenzuordnung mit „Vorgaben aktualisieren“."
			)
	return (
		"Ordnen Sie es in der Kontenzuordnung unter „Zuordnungen“ einer Kennzahl zu, prüfen Sie es unter "
		"„Verprobungen“ als Steuerkonto, oder beobachten Sie es unter „Beobachtete Konten“."
	)


def _check_remedy(chart: str, check: TaxCheck) -> str:
	derived = (
		f", die die Bemessungsgrundlage eines Belegs ohne Grundlagenkonto in Kz {check.derived_base} meldet"
		if check.derived_base is not None
		else ""
	)
	return (
		f"Die Vorgaben für {chart} prüfen es in der Verprobung „{check.label}“{derived}. Die Verprobung braucht ein "
		f"Grundlagenkonto der Vorgabe, etwa {check.base_accounts[0]}: Legen Sie es an, wenn es im Kontenplan fehlt "
		"(es braucht keine Buchungen), und übernehmen Sie die Verprobung in der Kontenzuordnung mit „Vorgaben "
		"aktualisieren“."
	)


def _templates(names: tuple[str, ...]) -> str:
	quoted = [f"„{name}“" for name in names]
	if len(quoted) == 1:
		return f"der Steuervorlage {quoted[0]}"
	return f"den Steuervorlagen {', '.join(quoted[:-1])} und {quoted[-1]}"
