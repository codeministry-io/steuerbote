"""The tax cases Briefbote kept in its Einstellungen Geschäftspost, and the case of the catalogue each becomes.

Briefbote classified each sales tax template of a company in the table Business Document Tax Case and each purchase
tax template in Business Document Purchase Tax Case. The patch take_over_the_tax_cases_of_briefbote gives a template
without case the case of its row once. Briefbote's „Tax exempt“ of a sale named an exemption without input tax
deduction in every row its rule set up, so it becomes EXEMPT_WITHOUT_DEDUCTION.

This module is pure Python and never imports Frappe.
"""

from types import MappingProxyType

from steuerbote.taxcases.catalogue import Direction, TaxCase

SALES_CASES = MappingProxyType(
	{
		"Taxable in Germany": TaxCase.TAXABLE,
		"Intra-Community supply": TaxCase.INTRA_COMMUNITY_SUPPLY,
		"Service to a business in another EU country": TaxCase.EU_SERVICE,
		"Reverse charge in Germany": TaxCase.REVERSE_CHARGE,
		"Export": TaxCase.EXPORT,
		"Service to a business outside the EU": TaxCase.NON_EU_SERVICE,
		"Tax exempt": TaxCase.EXEMPT_WITHOUT_DEDUCTION,
	}
)
PURCHASE_CASES = MappingProxyType(
	{
		"Taxable in Germany": TaxCase.TAXABLE,
		"Reverse charge in Germany": TaxCase.REVERSE_CHARGE,
		"Supplier is a small business": TaxCase.FROM_SMALL_BUSINESS,
		"Tax exempt": TaxCase.EXEMPT,
	}
)
_BY_DIRECTION = {Direction.SALES: SALES_CASES, Direction.PURCHASE: PURCHASE_CASES}


def taken_over(direction: Direction, briefbote_case: str | None, current: str | None) -> TaxCase | None:
	"""The case a template takes over from a row of Briefbote: none where it has one or the row names no known case."""
	if current:
		return None
	return _BY_DIRECTION.get(Direction(direction), {}).get(briefbote_case or "")
