from frappe.model.document import Document


class VATReturnTaxationYear(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		parent: DF.Data
		parentfield: DF.Data
		parenttype: DF.Data
		taxation: DF.Literal["Soll", "Ist"]
		year: DF.Int
	# end: auto-generated types

	pass
