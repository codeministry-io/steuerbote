from frappe.model.document import Document


class VATReturnReceipt(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		booked_transfer: DF.Currency
		derived_base: DF.Currency
		difference: DF.Currency
		expected_transfer: DF.Currency
		invoice: DF.DynamicLink | None
		invoice_type: DF.Link | None
		parent: DF.Data
		parentfield: DF.Data
		parenttype: DF.Data
		payment: DF.DynamicLink | None
		payment_type: DF.Link | None
		rate: DF.Percent
		received_base: DF.Currency
	# end: auto-generated types

	pass
