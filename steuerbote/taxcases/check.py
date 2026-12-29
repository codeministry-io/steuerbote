"""The check of the tax templates of a company against the catalogue: every template has exactly one case its kind of
template knows, its rates fit that case, and its accounts feed the Kennzahlen of the case in the Kontenzuordnung.

A row carries a rate as ERPNext computes the tax of an invoice with it: the rate of the row, or, where the row has
none, the rate of its account (Account.tax_rate), which ERPNext's own templates use; an Item Tax Template gives each
account its rate. A row of a purchase template adds the tax or deducts it (add_deduct_tax).

An account feeds the Kennzahlen of its rule, with the informational Kennzahl of the rule, and, as a tax account of a
Verprobung, the Kennzahlen of the base accounts of the Verprobung and the base it derives, each with the Kennzahl of
its tax (reached). An account without a place in the mapping is left to Steuervorlagen prüfen
(steuerbote.ustva.tax_templates), an account without number or rate is not checked, and an Item Tax Template names
the accounts of every case and is checked for its rates only.

Messages are English templates with positional placeholders, which the Frappe layer translates before formatting
them. This module is pure Python and never imports Frappe.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from steuerbote.taxcases.catalogue import (
	REDUCED_RATE,
	STANDARD_RATE,
	STATUTORY_RATES,
	Case,
	Direction,
	Notice,
	Rates,
	case_for,
)
from steuerbote.ustva.mapping import Mapping

NO_CASE = "Tax template {0} has no tax case."
UNKNOWN_CASE = "Tax template {0} names the tax case {1}, which this kind of template does not have."
CHARGES_TAX = (
	"Tax template {0} is classified as „{1}“, which charges no tax, but it carries {2} on account {3}."
)
NO_RATE = "Tax template {0} is classified as „{1}“, which charges tax, but none of its rows carries a rate."
WRONG_RATE = "Tax template {0} is classified as „{1}“, which takes {2}, but it carries {3} on account {4}."
DEDUCTS = "Tax template {0} is classified as „{1}“, but it deducts {2} on account {3}: only a case in which the company owes the tax itself deducts it again."
ADDS_AND_DEDUCTS_DIFFER = "Tax template {0} is classified as „{1}“, in which the company owes the tax itself and deducts it again, but it adds {2} and deducts {3}."
ACCOUNT_OUTSIDE_CASE = "Account {0} of tax template {1} feeds Kz {2} in the VAT Return Mapping, but the tax case „{3}“ belongs to Kz {4}."
EXEMPT_WITHOUT_REASON = "Tax template {0} is classified as „{1}“, but names no reason of the exemption, which its invoices must state (§ 14 Abs. 4 Satz 1 Nr. 8 UStG)."
MESSAGES = (
	NO_CASE,
	UNKNOWN_CASE,
	CHARGES_TAX,
	NO_RATE,
	WRONG_RATE,
	DEDUCTS,
	ADDS_AND_DEDUCTS_DIFFER,
	ACCOUNT_OUTSIDE_CASE,
	EXEMPT_WITHOUT_REASON,
)
ZERO = Decimal(0)


class Problem(StrEnum):
	NO_CASE = "no case"
	UNKNOWN_CASE = "unknown case"
	RATE = "rate"
	ACCOUNT = "account"
	REASON = "reason"


@dataclass(frozen=True, slots=True)
class Row:
	"""A row of a template: its account, the number of the account (None without one), the rate it carries and whether
	it deducts the tax."""

	account: str
	account_number: str | None
	rate: Decimal
	deducted: bool = False

	def __post_init__(self) -> None:
		if not self.account:
			raise ValueError("a row of a tax template names an account")


@dataclass(frozen=True, slots=True)
class Template:
	"""A template of the company: its name, its title, its kind, the case it stores (None without one), its rows and
	the reason of an exemption it names ("" for none, None where the site has no field for it)."""

	name: str
	title: str
	direction: Direction
	case: str | None
	rows: tuple[Row, ...] = ()
	exemption_reason: str | None = None

	def __post_init__(self) -> None:
		object.__setattr__(self, "direction", Direction(self.direction))
		object.__setattr__(self, "rows", tuple(self.rows))


@dataclass(frozen=True, slots=True)
class Finding:
	template: str
	problem: Problem
	text: str
	values: tuple[str, ...]


def check(templates: Iterable[Template], mapping: Mapping | None = None) -> list[Finding]:
	"""The findings of the templates, in their order; with ``mapping``, the Kontenzuordnung of the company, also those
	of their accounts."""
	found: list[Finding] = []
	for template in templates:
		if not template.case:
			found.append(Finding(template.name, Problem.NO_CASE, NO_CASE, (template.name,)))
			continue
		case = case_for(template.direction, template.case)
		if case is None:
			found.append(
				Finding(template.name, Problem.UNKNOWN_CASE, UNKNOWN_CASE, (template.name, template.case))
			)
			continue
		rates = list(_rates(template, case))
		found.extend(rates)
		if case.notice is Notice.EXEMPT and template.exemption_reason == "":
			found.append(
				Finding(
					template.name, Problem.REASON, EXEMPT_WITHOUT_REASON, (template.name, case.case.value)
				)
			)
		if mapping is not None and not rates and template.direction is not Direction.ITEM:
			found.extend(_accounts(template, case, mapping))
	return found


def without_kennzahl(templates: Iterable[Template]) -> frozenset[str]:
	"""The templates that carry the rates of another member state, a supply declared in the One-Stop-Shop: an account
	only they name needs no place in the Kontenzuordnung. Every other case without Kennzahl charges no tax, so a rate
	on its template is tax the Voranmeldung must see, and an Item Tax Template names the accounts of every case; their
	accounts stay in the check."""
	return frozenset(
		template.name
		for template in templates
		if template.direction is not Direction.ITEM
		and (case := case_for(template.direction, template.case)) is not None
		and case.rates is Rates.FOREIGN
		and not list(_rates(template, case))
	)


def reached(mapping: Mapping, account_number: str) -> frozenset[str]:
	"""The Kennzahlen an account feeds in the mapping (see the module); none for an account without place."""
	catalogue = mapping.catalogue
	bases: set[str] = set()
	rule = mapping.rule_for(account_number)
	if rule is not None:
		bases.update(number for number in (rule.kennzahl, rule.also_kennzahl) if number)
	for tax_check in mapping.checks:
		if account_number in tax_check.tax_accounts:
			bases.update(
				base_rule.kennzahl
				for base in tax_check.base_accounts
				if (base_rule := mapping.rule_for(base)) is not None
			)
			bases.update(number for number in (tax_check.derived_base, tax_check.derived_base_eu) if number)
	taxes = {catalogue[number].tax_kennzahl for number in bases if number in catalogue}
	return frozenset(bases | {number for number in taxes if number})


def _rates(template: Template, case: Case) -> Iterable[Finding]:
	rated = [row for row in template.rows if row.rate != ZERO]
	label = case.case.value
	if case.rates is Rates.FOREIGN:
		return
	if case.rates is Rates.NONE:
		for row in rated:
			yield _rate(template, CHARGES_TAX, label, _percent(row.rate), row.account)
		return
	if not rated:
		yield _rate(template, NO_RATE, label)
		return
	allowed = _allowed(case.rates)
	for row in rated:
		if row.rate not in allowed:
			yield _rate(template, WRONG_RATE, label, _percents(allowed), _percent(row.rate), row.account)
	if case.rates is Rates.DOMESTIC:
		for row in rated:
			if row.deducted:
				yield _rate(template, DEDUCTS, label, _percent(row.rate), row.account)
	if case.rates is Rates.SELF_ASSESSED:
		added = sorted(row.rate for row in rated if not row.deducted)
		deducted = sorted(row.rate for row in rated if row.deducted)
		if added != deducted:
			yield _rate(template, ADDS_AND_DEDUCTS_DIFFER, label, _percents(added), _percents(deducted))


def _allowed(rates: Rates) -> tuple[Decimal, ...]:
	if rates is Rates.STANDARD:
		return (STANDARD_RATE,)
	if rates is Rates.REDUCED:
		return (REDUCED_RATE,)
	return STATUTORY_RATES


def _accounts(template: Template, case: Case, mapping: Mapping) -> Iterable[Finding]:
	if not case.kennzahlen:
		return
	for row in template.rows:
		if row.account_number is None or row.rate == ZERO:
			continue
		fed = reached(mapping, row.account_number)
		if fed and not fed & set(case.kennzahlen):
			yield Finding(
				template.name,
				Problem.ACCOUNT,
				ACCOUNT_OUTSIDE_CASE,
				(
					row.account_number,
					template.name,
					", ".join(sorted(fed, key=int)),
					case.case.value,
					", ".join(case.kennzahlen),
				),
			)


def _rate(template: Template, text: str, *values: str) -> Finding:
	return Finding(template.name, Problem.RATE, text, (template.name, *values))


def _percent(rate: Decimal) -> str:
	return f"{format(rate.normalize(), 'f')} %"


def _percents(rates: Iterable[Decimal]) -> str:
	return ", ".join(_percent(rate) for rate in rates)
