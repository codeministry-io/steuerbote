"""The tax of a payment for the pure tests, in place of erp_germany.vat_share.tax_of_payment.

Bei Ist-Versteuerung ERP-Germany computes the tax a payment carries, once for every app of the family, and Steuerbote
hands its function to the core (steuerbote/vat_share.py). The pure tests run without ERP-Germany, so they hand over this
double instead. Its cases are those of ERP-Germany: vat_share_cases.json is a copy of tests/vat_share_cases.json of
ERP-Germany, commit 6fae13f69d935f93c48c7c7cfb671cd5563a86b5. test_vat_share.py checks the double against them, and
steuerbote/tests/test_vat_share.py the function of the installed ERP-Germany against the same file.
"""

import json
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

CASES = json.loads(Path(__file__).with_name("vat_share_cases.json").read_text(encoding="utf-8"))


def tax_of_payment(
	amount: Decimal, rate: Decimal, *, tax: Decimal, transferred: Decimal, settles: bool
) -> Decimal:
	"""The share of the amount rounded to the cent, or for the payment that settles the invoice the rest of its tax;
	ValueError for more than that rest or less than nothing."""
	rest = tax - transferred
	part = rest if settles else (amount * rate / (100 + rate)).quantize(Decimal("0.01"), ROUND_HALF_UP)
	if not 0 <= part <= rest:
		raise ValueError(f"the payment would carry {part} of a tax of which {rest} is left")
	return part


def moves(function, invoice: dict) -> list[str]:
	"""What the payments of an invoice of the cases move by ``function``, one after the other."""
	gross, tax, rate = (Decimal(invoice[key]) for key in ("gross", "tax", "rate"))
	paid = transferred = Decimal("0.00")
	found = []
	for payment in map(Decimal, invoice["payments"]):
		paid += payment
		part = function(payment, rate, tax=tax, transferred=transferred, settles=paid == gross)
		transferred += part
		found.append(str(part))
	return found


def share(function, case: dict) -> str:
	"""The share of a single amount by ``function``, of an invoice whose tax it cannot exhaust."""
	return str(
		function(
			Decimal(case["amount"]),
			Decimal(case["rate"]),
			tax=Decimal("100000.00"),
			transferred=Decimal("0.00"),
			settles=False,
		)
	)
