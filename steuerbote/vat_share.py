"""The tax contained in a payment received, as ERP-Germany computes it for every app of the family.

Bei Ist-Versteuerung (§ 20 UStG) the tax falls due with the consideration received, and each payment moves its share of
the tax of the invoice (steuerbote/ustva/receipts.py). How that share is rounded is decided once, in
erp_germany.vat_share, so that Steuerbote checks the moves by the rule the bookings follow. The function is looked up
when it is needed, never imported (docs/schnittstellen.md of ERP-Germany), and handed to the core, which knows no
Frappe.
"""

from collections.abc import Callable
from decimal import Decimal

import frappe
from frappe import _

TAX_OF_PAYMENT = "erp_germany.vat_share.tax_of_payment"


def tax_of_payment() -> Callable[..., Decimal]:
	"""erp_germany.vat_share.tax_of_payment of the installed ERP-Germany; one without it is refused, since a share
	computed otherwise could differ from the bookings by a cent."""
	try:
		return frappe.get_attr(TAX_OF_PAYMENT)
	except ImportError, AttributeError:
		frappe.throw(
			_(
				"The installed ERP-Germany is too old for the Ist-Versteuerung: it does not compute the tax of a payment ({0}). Update ERP-Germany."
			).format(TAX_OF_PAYMENT),
			title=_("ERP-Germany"),
		)
