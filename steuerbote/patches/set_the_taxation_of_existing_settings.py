"""The VAT Return Settings hold the taxation per calendar year (taxation_years) and, for every year without a row, the
taxation of the field taxation_type, which is always Soll: the vereinbarte Entgelte (§ 16 Abs. 1 Satz 1 UStG), as
Steuerbote taxed every company until then. Settings saved without a value in taxation_type get Soll, so that each of
their years is taxed as before; the patch writes no row of taxation_years, since only the Finanzamt can permit a year
bei Ist (§ 20 UStG).

The patch runs after the DocTypes are migrated, when the table exists, and fills only empty values, so it can run
again and leaves every value as it is.
"""

import frappe

from steuerbote.ustva import Taxation

SETTINGS = "VAT Return Settings"


def execute() -> None:
	table = frappe.qb.DocType(SETTINGS)
	(
		frappe.qb.update(table)
		.set(table.taxation_type, Taxation.SOLL.value)
		.where(table.taxation_type.isnull() | (table.taxation_type == ""))
	).run()
