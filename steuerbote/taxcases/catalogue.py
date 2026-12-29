"""The tax cases of the UStG a tax template of ERPNext stands for, and what follows from each.

A company classifies each of its Sales Taxes and Charges Templates, Purchase Taxes and Charges Templates and Item Tax
Templates by one case (the Custom Field steuerbote_tax_case). The case is the one fact every app of the family reads
instead of deriving it again from titles, accounts or rows. From it follow:

- the Kennzahlen of form USt 1 A that the turnover or purchase of the case belongs to (``kennzahlen``), which the check
  of the template compares with the Kennzahlen its accounts feed in the Kontenzuordnung (check.py);
- the VAT category of the e-invoice, a code of UNTDID 5305 as EN 16931-1 restricts it (BT-118, BT-151), and the
  exemption reason code of the VATEX list of the Connecting Europe Facility (BT-121) where the category needs one and
  the case alone decides it (``category``, ``exemption_code``);
- the key of the legal notice an invoice or Gutschrift of the case prints (``notice``); the wording belongs to the app
  that prints;
- which rates the rows of the template may carry (``rates``).

An Item Tax Template only sets the rate of an item, so its case names the rate. Its category follows the template of
the document except for the zero rate of § 12 Absatz 3 UStG; an item of the standard rate on an intra-Community supply
stays a line of category K.

A sales template of a turnover to a consumer in another member state is taxable in Germany up to the threshold of
§ 3c Absatz 4 UStG and otherwise in the member state of the consumer, declared in the One-Stop-Shop (§ 18j UStG): its
case is DISTANCE_SALE only where its rows carry the rates of that state, and it feeds no Kennzahl of the Voranmeldung.
The domestic taxable case covers the standard and the reduced rate (§ 12 Absätze 1 und 2 UStG), as the templates of
ERPNext carry both accounts and leave the rate to the Item Tax Template of each item.

The § 19 UStG status of the company is no case of a template but of the company and its period; SMALL_BUSINESS is the
template a small business invoices with, FROM_SMALL_BUSINESS the purchase from one.

Category O (not subject to VAT) forbids the seller's VAT ID on the e-invoice (EN 16931-1, BR-O-02); leaving it out is
the duty of whoever writes the e-invoice, not of the catalogue. The catalogue has no case yet for the margin scheme
(§ 25a UStG), the triangular trade (§ 25b UStG, Kz 42), new vehicles (Kz 44 and 49) and tax-free intra-Community
acquisitions (Kz 91); docs/roadmap.md lists them.

This module is pure Python and never imports Frappe.
"""

import re
from dataclasses import dataclass
from decimal import Decimal
from enum import Enum, StrEnum

from steuerbote.ustva.residence import Classification

# § 12 Absatz 1 and 2 UStG.
STANDARD_RATE = Decimal(19)
REDUCED_RATE = Decimal(7)
STATUTORY_RATES = (STANDARD_RATE, REDUCED_RATE)
_KENNZAHL = re.compile(r"\d{2,3}")


class Direction(StrEnum):
	"""The kind of template a case belongs to."""

	SALES = "Sales"
	PURCHASE = "Purchase"
	ITEM = "Item"


class TaxCase(StrEnum):
	"""The cases, as the Select steuerbote_tax_case stores them."""

	TAXABLE = "Taxable in Germany"
	ZERO_RATE = "Zero Rate (§ 12 (3) UStG)"
	SMALL_BUSINESS = "Small Business (§ 19 UStG)"
	REVERSE_CHARGE = "Reverse Charge in Germany (§ 13b UStG)"
	INTRA_COMMUNITY_SUPPLY = "Intra-Community Supply"
	EXPORT = "Export"
	EU_SERVICE = "Service to a Business in Another Member State"
	NON_EU_SERVICE = "Service to a Business Outside the EU"
	DISTANCE_SALE = "Supply to Consumers in Another Member State (OSS)"
	EXEMPT_WITH_DEDUCTION = "Tax Exempt with Input Tax Deduction"
	EXEMPT_WITHOUT_DEDUCTION = "Tax Exempt without Input Tax Deduction"
	NOT_TAXABLE = "Not Taxable"
	INTRA_COMMUNITY_ACQUISITION = "Intra-Community Acquisition"
	REVERSE_CHARGE_EU_SERVICE = "Reverse Charge, Service from Another Member State"
	REVERSE_CHARGE_ABROAD = "Reverse Charge, Other Supply from Abroad"
	IMPORT = "Import from Outside the EU"
	FROM_SMALL_BUSINESS = "Supplier Is a Small Business"
	EXEMPT = "Tax Exempt"
	STANDARD_RATE = "Standard Rate"
	REDUCED_RATE = "Reduced Rate"
	NO_TAX = "No Tax"


class Category(StrEnum):
	"""The VAT categories of EN 16931-1, codes of UNTDID 5305 (code list of the CEF eInvoicing, „VAT category code“)."""

	STANDARD = "S"
	ZERO = "Z"
	EXEMPT = "E"
	REVERSE_CHARGE = "AE"
	INTRA_COMMUNITY = "K"
	EXPORT = "G"
	NOT_SUBJECT = "O"


class Notice(StrEnum):
	"""The keys of the legal notices; the app that prints holds their wording in its languages."""

	SMALL_BUSINESS = "small-business"
	REVERSE_CHARGE = "reverse-charge"
	INTRA_COMMUNITY_SUPPLY = "intra-community-supply"
	EXPORT = "export"
	EU_SERVICE = "eu-service"
	NON_EU_SERVICE = "non-eu-service"
	EXEMPT = "exempt"


class Rates(Enum):
	"""Which rates the rows of a template may carry, each rate as the row or else its account gives it.

	NONE: no row carries a rate, the invoice shows no German tax. DOMESTIC: the statutory rates, added only.
	SELF_ASSESSED: the company owes the tax itself and deducts it again, so the rows add and deduct the same statutory
	rates. IMPORT: the statutory rates added, the Einfuhrumsatzsteuer against a deducted row of any rate. FOREIGN: the
	rates of another member state, any. STANDARD and REDUCED: the one rate of an item.
	"""

	NONE = "none"
	DOMESTIC = "domestic"
	SELF_ASSESSED = "self-assessed"
	IMPORT = "import"
	FOREIGN = "foreign"
	STANDARD = "standard"
	REDUCED = "reduced"


@dataclass(frozen=True, slots=True)
class Case:
	direction: Direction
	case: TaxCase
	kennzahlen: tuple[str, ...]
	category: Category | None
	exemption_code: str | None
	notice: Notice | None
	rates: Rates
	source: str

	def __post_init__(self) -> None:
		object.__setattr__(self, "direction", Direction(self.direction))
		object.__setattr__(self, "case", TaxCase(self.case))
		object.__setattr__(self, "kennzahlen", tuple(self.kennzahlen))
		for number in self.kennzahlen:
			if not _KENNZAHL.fullmatch(number):
				raise ValueError(f"{self.case}: {number!r} is no Kennzahl")
		if self.category is None and self.direction is not Direction.ITEM:
			raise ValueError(f"{self.case}: only an item case leaves the category to the document")
		if self.category is not None:
			object.__setattr__(self, "category", Category(self.category))
		if self.notice is not None:
			object.__setattr__(self, "notice", Notice(self.notice))
		object.__setattr__(self, "rates", Rates(self.rates))
		if not self.source:
			raise ValueError(f"{self.case}: a case names its source")


_S, _P, _I = Direction.SALES, Direction.PURCHASE, Direction.ITEM
# The Kennzahlen and lines are those of form USt 1 A 2026 (BMF letter of 29 December 2025) and its Anleitung USt 1 E;
# the categories and codes those of EN 16931-1 and the VATEX list. A case that charges no tax has no Kennzahl of its
# own for the tax; a self-assessed case names the base, the tax owed and the Vorsteuer.
CASES: tuple[Case, ...] = (
	Case(
		_S,
		TaxCase.TAXABLE,
		("81", "86", "35", "36"),
		Category.STANDARD,
		None,
		None,
		Rates.DOMESTIC,
		"§ 1 Absatz 1 Nummer 1, § 12 Absätze 1 und 2 UStG; lines 13, 14 and 16",
	),
	Case(
		_S,
		TaxCase.ZERO_RATE,
		("87",),
		Category.ZERO,
		None,
		None,
		Rates.NONE,
		"§ 12 Absatz 3 UStG; line 15",
	),
	Case(
		_S,
		TaxCase.SMALL_BUSINESS,
		("48",),
		Category.EXEMPT,
		None,
		Notice.SMALL_BUSINESS,
		Rates.NONE,
		"§ 19 Absatz 1 UStG, § 34a Satz 1 Nummer 5 UStDV; line 23",
	),
	Case(
		_S,
		TaxCase.REVERSE_CHARGE,
		("60",),
		Category.REVERSE_CHARGE,
		"VATEX-EU-AE",
		Notice.REVERSE_CHARGE,
		Rates.NONE,
		"§ 13b Absatz 2 und 5, § 14a Absatz 5 UStG; line 34",
	),
	Case(
		_S,
		TaxCase.INTRA_COMMUNITY_SUPPLY,
		("41",),
		Category.INTRA_COMMUNITY,
		"VATEX-EU-IC",
		Notice.INTRA_COMMUNITY_SUPPLY,
		Rates.NONE,
		"§ 4 Nummer 1 Buchstabe b, § 6a, § 14a Absatz 3 UStG; line 19",
	),
	Case(
		_S,
		TaxCase.EXPORT,
		("43",),
		Category.EXPORT,
		"VATEX-EU-G",
		Notice.EXPORT,
		Rates.NONE,
		"§ 4 Nummer 1 Buchstabe a, § 6 UStG; line 22",
	),
	Case(
		_S,
		TaxCase.EU_SERVICE,
		("21",),
		Category.REVERSE_CHARGE,
		"VATEX-EU-AE",
		Notice.EU_SERVICE,
		Rates.NONE,
		"§ 3a Absatz 2, § 14a Absatz 1, § 18b Satz 1 Nummer 2 UStG; line 35",
	),
	Case(
		_S,
		TaxCase.NON_EU_SERVICE,
		("45",),
		Category.NOT_SUBJECT,
		"VATEX-EU-O",
		Notice.NON_EU_SERVICE,
		Rates.NONE,
		"§ 3a Absatz 2 UStG, UStAE 14.1 Absatz 20; line 36",
	),
	Case(
		_S,
		TaxCase.DISTANCE_SALE,
		(),
		Category.STANDARD,
		None,
		None,
		Rates.FOREIGN,
		"§ 3a Absatz 5, § 3c, § 18j UStG; declared in the One-Stop-Shop, not in the Voranmeldung",
	),
	Case(
		_S,
		TaxCase.EXEMPT_WITH_DEDUCTION,
		("43",),
		Category.EXEMPT,
		None,
		Notice.EXEMPT,
		Rates.NONE,
		"§ 4 Nummer 2 bis 7, § 15 Absatz 3 Nummer 1 UStG; line 22",
	),
	Case(
		_S,
		TaxCase.EXEMPT_WITHOUT_DEDUCTION,
		("48",),
		Category.EXEMPT,
		None,
		Notice.EXEMPT,
		Rates.NONE,
		"§ 4 Nummer 8 bis 29, § 15 Absatz 2 UStG; line 23",
	),
	Case(
		_S,
		TaxCase.NOT_TAXABLE,
		(),
		Category.NOT_SUBJECT,
		"VATEX-EU-O",
		None,
		Rates.NONE,
		"§ 1 Absatz 1 UStG, EN 16931-1 BR-O",
	),
	Case(
		_P,
		TaxCase.TAXABLE,
		("66",),
		Category.STANDARD,
		None,
		None,
		Rates.DOMESTIC,
		"§ 15 Absatz 1 Satz 1 Nummer 1 UStG; line 38",
	),
	Case(
		_P,
		TaxCase.REVERSE_CHARGE,
		("73", "74", "84", "85", "67"),
		Category.REVERSE_CHARGE,
		"VATEX-EU-AE",
		Notice.REVERSE_CHARGE,
		Rates.SELF_ASSESSED,
		"§ 13b Absatz 2 Nummer 2 bis 12, Absatz 5 UStG, § 15 Absatz 1 Satz 1 Nummer 4 UStG; lines 31, 32 and 41",
	),
	Case(
		_P,
		TaxCase.INTRA_COMMUNITY_ACQUISITION,
		("89", "93", "90", "95", "98", "61"),
		Category.INTRA_COMMUNITY,
		"VATEX-EU-IC",
		None,
		Rates.SELF_ASSESSED,
		"§ 1a, § 15 Absatz 1 Satz 1 Nummer 3 UStG, Art. 219a der Richtlinie 2006/112/EG; lines 25 to 28 and 39",
	),
	Case(
		_P,
		TaxCase.REVERSE_CHARGE_EU_SERVICE,
		("46", "47", "67"),
		Category.REVERSE_CHARGE,
		"VATEX-EU-AE",
		Notice.REVERSE_CHARGE,
		Rates.SELF_ASSESSED,
		"§ 3a Absatz 2, § 13b Absatz 1 und 5, § 15 Absatz 1 Satz 1 Nummer 4 UStG; lines 30 and 41",
	),
	Case(
		_P,
		TaxCase.REVERSE_CHARGE_ABROAD,
		("84", "85", "67"),
		Category.REVERSE_CHARGE,
		"VATEX-EU-AE",
		Notice.REVERSE_CHARGE,
		Rates.SELF_ASSESSED,
		"§ 13b Absatz 2 Nummer 1 und Absatz 5, § 15 Absatz 1 Satz 1 Nummer 4 UStG; lines 32 and 41",
	),
	# The category of a purchase is the one the supplier's invoice carries: the supplier of an import exports (G).
	Case(
		_P,
		TaxCase.IMPORT,
		("62",),
		Category.EXPORT,
		"VATEX-EU-G",
		None,
		Rates.IMPORT,
		"§ 1 Absatz 1 Nummer 4, § 15 Absatz 1 Satz 1 Nummer 2 UStG; line 40",
	),
	Case(
		_P,
		TaxCase.FROM_SMALL_BUSINESS,
		(),
		Category.EXEMPT,
		None,
		Notice.SMALL_BUSINESS,
		Rates.NONE,
		"§ 19 Absatz 1 UStG: the supplier charges no tax, the company deducts none",
	),
	Case(
		_P,
		TaxCase.EXEMPT,
		(),
		Category.EXEMPT,
		None,
		Notice.EXEMPT,
		Rates.NONE,
		"§ 4 UStG: the supplier charges no tax, the company deducts none",
	),
	Case(
		_P,
		TaxCase.NOT_TAXABLE,
		(),
		Category.NOT_SUBJECT,
		"VATEX-EU-O",
		None,
		Rates.NONE,
		"§ 1 Absatz 1 UStG, EN 16931-1 BR-O",
	),
	# An item case names the Kennzahl of its rate for the reader; the check compares only the rates of an Item Tax
	# Template, whose accounts belong to every case.
	Case(
		_I,
		TaxCase.STANDARD_RATE,
		("81",),
		None,
		None,
		None,
		Rates.STANDARD,
		"§ 12 Absatz 1 UStG; line 13",
	),
	Case(
		_I,
		TaxCase.REDUCED_RATE,
		("86",),
		None,
		None,
		None,
		Rates.REDUCED,
		"§ 12 Absatz 2 UStG; line 14",
	),
	Case(
		_I,
		TaxCase.ZERO_RATE,
		("87",),
		Category.ZERO,
		None,
		None,
		Rates.NONE,
		"§ 12 Absatz 3 UStG; line 15",
	),
	Case(
		_I,
		TaxCase.NO_TAX,
		(),
		None,
		None,
		None,
		Rates.NONE,
		"§ 12 UStG: the item carries no rate, the template of the document decides the case",
	),
)
_BY_KEY = {(case.direction, case.case.value): case for case in CASES}
# The line of section D of form USt 1 A 2026 a reverse charge of a purchase takes (steuerbote.ustva.residence).
_SECTION_D = {
	TaxCase.REVERSE_CHARGE_EU_SERVICE: Classification.EU_SERVICE,
	TaxCase.REVERSE_CHARGE_ABROAD: Classification.OTHER,
	TaxCase.REVERSE_CHARGE: Classification.OTHER,
}


def case_for(direction: Direction, value: str | None) -> Case | None:
	"""The case a template of the kind stores as ``value``; None for no value or one the kind does not know."""
	return _BY_KEY.get((Direction(direction), value or ""))


def options(direction: Direction) -> tuple[TaxCase, ...]:
	"""The cases of a kind of template, in the order of its Select."""
	return tuple(case.case for case in CASES if case.direction is Direction(direction))


def section_d_line(case: Case | None) -> Classification | None:
	"""The line of section D a purchase of the case takes: Kz 46 for the service of § 13b Absatz 1 UStG, Kz 84 for
	every other supply of § 13b UStG; None for a case that is no reverse charge of a purchase."""
	if case is None or case.direction is not Direction.PURCHASE:
		return None
	return _SECTION_D.get(case.case)
