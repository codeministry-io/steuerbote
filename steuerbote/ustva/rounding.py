"""Rounding rules of the filings, the only place where steuerbote rounds an amount.

The Anleitung to form USt 1 A 2026 (BMF letter of 29 December 2025, GZ III C 3 - S 7344/00039/007/036)
says: "Tragen Sie bei den Bemessungsgrundlagen bitte nur Beträge in vollen Euro ein; bei den Umsatzsteuer-
und Vorsteuerbeträgen ist dagegen stets auch die Eintragung von Centbeträgen erforderlich."

Full euros means the cents are dropped, towards zero, for negative amounts as well. Tax amounts keep
their cents and are rounded half up. Every amount is a Decimal; floats are rejected because binary
floating point cannot represent cents exactly.

The annual filings round by the rules of their own laws and of the Jahresdokumentation of their Datenart, each
function below with its source.
"""

from collections.abc import Sequence
from decimal import ROUND_CEILING, ROUND_DOWN, ROUND_FLOOR, ROUND_HALF_UP, Decimal
from fractions import Fraction

EURO = Decimal("1")
CENT = Decimal("0.01")
HUNDRED = Decimal("100")
ZERO = Decimal("0")


def require_decimal(amount: object) -> Decimal:
	if isinstance(amount, Decimal):
		return amount
	raise TypeError(f"amounts must be Decimal, not {type(amount).__name__}")


def to_full_euros(amount: Decimal) -> Decimal:
	"""Drop the cents of a Bemessungsgrundlage, towards zero."""
	return _without_negative_zero(require_decimal(amount).quantize(EURO, rounding=ROUND_DOWN))


def to_cents(amount: Decimal) -> Decimal:
	"""Round a tax amount to cents, half up."""
	return _without_negative_zero(require_decimal(amount).quantize(CENT, rounding=ROUND_HALF_UP))


def tax_from_base(base: Decimal, rate_percent: Decimal) -> Decimal:
	"""The tax the form derives from a base, e.g. 19 % of Kennzahl 81."""
	return to_cents(require_decimal(base) * require_decimal(rate_percent) / HUNDRED)


def base_from_tax(tax: Decimal, rate_percent: Decimal) -> Decimal:
	"""The base whose tax at the rate is ``tax``: tax / rate, rounded to cents half up.

	Only for a voucher that books a tax but does not show its base, see steuerbote.ustva.calculation. At any rate up to
	100 % the tax of this base is ``tax`` again, since a cent of base moves the tax by less than a cent.
	"""
	return to_cents(require_decimal(tax) * HUNDRED / require_decimal(rate_percent))


def tax_share_of_payment(amount: Decimal, rate_percent: Decimal) -> Decimal:
	"""The tax contained in an amount received at the rate, amount * rate / (100 + rate), rounded to cents half up,
	half a cent away from zero.

	Bei Ist-Versteuerung the tax of a supply falls due with the consideration received (§ 13 Absatz 1 Nummer 1
	Buchstabe b, § 20 UStG, the Entgelt after § 10 Absatz 1 UStG), and the books take it from the amount paid (DATEV
	Dok.-Nr. 1080673). How a share without whole cents is rounded: keine Primärquelle; Annahme des Betreibers,
	vorläufig. None of the sources of docs/ustva-kennzahlen.md names a rounding of the share; commercial rounding to
	the cent is the operator's assumption until a Steuerberatung confirms it, and the payment that settles the invoice
	moves the rest of its tax, so that the moves add up to the tax the invoice shows. At 19 and 7 % an amount in whole
	cents never contains exactly half a cent. The share is computed exactly, with fractions, and rounded once, from
	the fraction, also for an amount beyond the precision of a Decimal division.
	"""
	share = Fraction(require_decimal(amount)) * Fraction(require_decimal(rate_percent))
	share /= Fraction(HUNDRED) + Fraction(rate_percent)
	cents = abs(share) * 100
	whole = (2 * cents.numerator + cents.denominator) // (2 * cents.denominator)
	# Built from its digits, since a Decimal operation would round a very large amount to the precision of the context.
	return Decimal((int(share < 0 and whole > 0), tuple(int(digit) for digit in str(whole)), -2))


def apportion_cents(parts: Sequence[Decimal], total: Decimal) -> tuple[Decimal, ...]:
	"""A tax in cents over the exact taxes of its parts: each part rounded half up, and the cents that the rounded parts
	miss or exceed on the part largest in amount, the first of equal ones.

	For the tax a voucher books over the bases it shows (steuerbote.ustva.calculation): each base keeps the tax its
	rate gives it, and what the booking rounded otherwise stays with the largest one, so the parts add up to the
	booking to the cent.
	"""
	exact = tuple(require_decimal(part) for part in parts)
	target = require_decimal(total)
	if not exact or not target.is_finite() or target != target.quantize(CENT):
		raise ValueError(f"cannot apportion {target} in cents over {len(exact)} parts")
	rounded = [to_cents(part) for part in exact]
	largest = max(range(len(exact)), key=lambda index: (abs(exact[index]), -index))
	rounded[largest] = _without_negative_zero(rounded[largest] + target - sum(rounded, ZERO))
	return tuple(rounded)


def floor_euro(amount: Decimal) -> Decimal:
	"""Round down to whole euros: the Körperschaftsteuer and the Steuermessbetrag.

	„Die sich im Zuge der Festsetzung ergebenden einzelnen Körperschaftsteuerbeträge sind jeweils zu Gunsten des
	Steuerpflichtigen auf volle Euro-Beträge zu runden.“ (§ 31 Abs. 1 Satz 2 KStG); rule 8900331 of
	Jahresdokumentation_E30_2025.ods computes the Körperschaftsteuer as Abrunden([E8007504] * 0.15), „auf volle Euro
	abgerundet“. „Der Steuermessbetrag ist erforderlichenfalls auf volle Euro nach unten abzurunden“ (R 14.1 Satz 3
	GewStR 2009, Amtliches Gewerbesteuer-Handbuch 2024). Both round amounts that are not negative; a negative amount
	goes down as well, away from zero.
	"""
	return _without_negative_zero(require_decimal(amount).quantize(EURO, rounding=ROUND_FLOOR))


def floor_hundred(amount: Decimal) -> Decimal:
	"""Round down to full 100 euros: the Gewerbeertrag.

	„Der Gewerbeertrag ist auf volle 100 Euro nach unten abzurunden“ (§ 11 Abs. 1 Satz 3 GewStG). A negative amount
	goes down as well, to the next lower multiple of 100.
	"""
	hundreds = (require_decimal(amount) / HUNDRED).quantize(EURO, rounding=ROUND_FLOOR)
	return _without_negative_zero(hundreds * HUNDRED)


def truncate_cents(amount: Decimal) -> Decimal:
	"""Drop the fractions of a cent, towards zero: the Solidaritätszuschlag.

	„Bruchteile eines Cents bleiben außer Ansatz.“ (§ 4 Satz 3 SolZG)
	"""
	return _without_negative_zero(require_decimal(amount).quantize(CENT, rounding=ROUND_DOWN))


def ceil_euro(amount: Decimal) -> Decimal:
	"""Round up to whole euros, where the rules of the Jahresdokumentation say Aufrunden.

	Jahresdokumentation_E30_2025.ods rounds up the sum of the single gains of § 8b Abs. 2 KStG, given in cents, to
	their total in whole euros, Aufrunden(Summe(.../Einzel*/E8561211)) (rule 8956040, GK), and the 70 % of the
	Gesamtbetrag der Einkünfte above the million deducted in full, up to which § 10d Abs. 2 Satz 1 EStG lets a loss be
	deducted, Aufrunden({[E8008501] - [E8008502] - [E8008601]} * 0.7) (rule 8900170, Verluste). A negative amount goes
	up as well, towards zero.
	"""
	return _without_negative_zero(require_decimal(amount).quantize(EURO, rounding=ROUND_CEILING))


def half_up_euro(amount: Decimal) -> Decimal:
	"""Round half up to whole euros: an amount a declaration takes in whole euros where no source names the direction.

	Unverified. The Anleitung zur KSt 2025 of ELSTER names no rounding of the declared amounts, and the Anleitung zur
	Gewerbesteuererklärung 2025 asks for each field to be rounded in favour of the filer: „Cent-Beträge runden Sie
	bitte zu Ihren Gunsten auf volle Euro-Beträge auf oder ab“ (section „Allgemeines“). Where a law or a rule of the
	Jahresdokumentation names a direction, floor_euro or ceil_euro rounds; half up stands in for the others until the
	ELSTER hotline or a Steuerberatung confirms a rule.
	"""
	return _without_negative_zero(require_decimal(amount).quantize(EURO, rounding=ROUND_HALF_UP))


def _without_negative_zero(amount: Decimal) -> Decimal:
	return amount + ZERO


def ceil_cents(amount: Decimal) -> Decimal:
	"""Round up to the cent, towards positive infinity, so that a minimum never falls short: the gesetzliche
	Rücklage of an UG takes „ein Viertel des um einen Verlustvortrag aus dem Vorjahr geminderten
	Jahresüberschusses“ (§ 5a Abs. 3 Satz 1 GmbHG), and a quarter of an amount in cents can have four decimals."""
	return _without_negative_zero(require_decimal(amount).quantize(CENT, rounding=ROUND_CEILING))


def apportion_full_euros(amounts: Sequence[Decimal], total: Decimal | None = None) -> tuple[Decimal, ...]:
	"""Full euros for parts that add up to ``total`` in full euros, by default their own sum rounded half up.

	Each part is rounded half up; the euros the rounded parts miss or exceed go one by one to the parts with cents
	nearest the next euro, so a part stays within a euro of itself and a whole part or zero stays as it is. The
	Jahresabschluss in full euros is an assumption: that the register requires it is unverified, and § 244 HGB
	asks only for euros. Rounding position by position, however, would let a total part from its positions and
	the Aktiva from the Passiva, so the positions of steuerbote.hgb.statement are apportioned this way from the
	totals down.
	"""
	parts = tuple(require_decimal(amount) for amount in amounts)
	target = half_up_euro(sum(parts, ZERO)) if total is None else require_decimal(total)
	if target != target.quantize(EURO):
		raise ValueError(f"the total must be in full euros, not {target}")
	rounded = [half_up_euro(part) for part in parts]
	missing = int(target - sum(rounded, ZERO))
	with_cents = [index for index, part in enumerate(parts) if part != part.quantize(EURO)]
	if abs(missing) > len(with_cents):
		raise ValueError(f"the parts cannot reach {target} without moving a part in full euros")
	step = EURO if missing > 0 else -EURO
	nearest = sorted(with_cents, key=lambda index: (rounded[index] - parts[index]) * step)
	for index in nearest[: abs(missing)]:
		rounded[index] += step
	return tuple(_without_negative_zero(part) for part in rounded)
