"""The legal and tax identity Steuerbote held moves to the company in ERP-Germany.

Before the model sync of this release removes them, the patch reads the old fields and tables of the VAT Return
Settings and the Annual Filing Settings of each company and writes them to ERP-Germany's fields and tables of the
Company, as steuerbote.patches.identity_move decides: only where the company holds nothing yet, with a conflict in the
output and the Error Log where it holds something else. It runs again without harm. ERP-Germany checks the company when
it is saved; where it refuses what Steuerbote held, the patch stops, so that bench migrate ends before the old fields
are gone, and names the company and the fields to enter by hand. No output names a Steuernummer or an identification
number.
"""

import click
import frappe
from frappe.utils import getdate

from steuerbote.patches import identity_move

ERP_GERMANY = "erp_germany"
VAT_SETTINGS = "VAT Return Settings"
ANNUAL_SETTINGS = "Annual Filing Settings"
VAT_FIELDS = ("state", "tax_number", "elster_tax_number", "tax_office", "wid_nr", "ust_idnr")
ANNUAL_FIELDS = (
	"legal_form",
	"income_tax_number",
	"elster_income_tax_number",
	*identity_move.ANNUAL_FIELDS,
)
CHILDREN = {
	"years": ("Annual Filing Year", ANNUAL_SETTINGS, ("year", "kleinunternehmer")),
	"prepayments": ("VAT Return Prepayment", VAT_SETTINGS, ("year", "dauerfristverlaengerung")),
	"directors": (
		"Annual Filing Director",
		ANNUAL_SETTINGS,
		("director_name", "role", "from_date", "to_date", "is_shareholder", "signs"),
	),
	"shareholders": (
		"Annual Filing Shareholder",
		ANNUAL_SETTINGS,
		(
			"shareholder_name",
			"kind",
			"percent",
			"nominal_amount",
			"from_date",
			"to_date",
			"street",
			"postal_code_and_town",
			"tax_number_state",
			"tax_number",
			"idnr",
			"wid_nr",
			"foreign_id",
		),
	),
	"establishments": (
		"Annual Filing Establishment",
		ANNUAL_SETTINGS,
		("municipality", "postal_code", "ags", "hebenummer", "from_date", "to_date"),
	),
}
# The documents whose years tell since when Steuerbote holds anything of a company.
DATED = (
	"VAT Return",
	"Recapitulative Statement",
	"VAT Return Extension",
	"Annual VAT Return",
	"Corporate Income Tax Return",
	"Trade Tax Return",
	"Electronic Balance Sheet",
	"Annual Accounts",
)
TABLES = ("tax_registrations", "tax_regimes", "officers", "shareholders", "establishments")


def execute():
	if ERP_GERMANY not in frappe.get_installed_apps():
		raise frappe.ValidationError(
			"Steuerbote reads the legal and tax identity of a company from ERP-Germany now. Install it first: "
			"bench --site <site> install-app erp_germany, then run bench migrate again."
		)
	for company in companies():
		move(company)


def companies() -> list[str]:
	found = set()
	for doctype in (VAT_SETTINGS, ANNUAL_SETTINGS):
		if frappe.db.table_exists(doctype):
			found.update(frappe.qb.from_(frappe.qb.DocType(doctype)).select("name").run(pluck=True))
	return sorted(name for name in found if frappe.db.exists("Company", name))


def move(company: str) -> identity_move.Plan:
	old = old_identity(company)
	doc = frappe.get_doc("Company", company)
	meta = frappe.get_meta("Company")
	court = meta.get_field("register_court")
	courts = None
	if court is not None and court.fieldtype == "Select":
		courts = tuple(option for option in (court.options or "").split("\n") if option)
	target = identity_move.Target(
		fields={fieldname: doc.get(fieldname) for fieldname in _fieldnames(meta)},
		tables={table: [row.as_dict() for row in doc.get(table) or []] for table in TABLES},
		register_courts=courts,
	)
	found = identity_move.plan(old, target)
	for note in found.notes:
		text = note.text(company)
		click.echo(text)
		if note.kind in (identity_move.CONFLICT, identity_move.NOT_AN_OPTION):
			frappe.log_error("Steuerbote: identity moved to ERP-Germany", text)
	if found.empty:
		return found
	doc.update(found.fields)
	for table, rows in found.rows.items():
		for row in rows:
			doc.append(table, row)
	# The save writes only the identity: ERPNext makes a chart of accounts and warehouses on saving a company that has
	# no accounts, which is not the patch's to do.
	ignore_chart_of_accounts = frappe.local.flags.ignore_chart_of_accounts
	frappe.local.flags.ignore_chart_of_accounts = True
	try:
		doc.save(ignore_permissions=True)
	except frappe.ValidationError as error:
		frappe.local.message_log = []
		written = ", ".join([*found.fields, *found.rows])
		raise frappe.ValidationError(
			f"ERP-Germany or ERPNext refuses the legal and tax identity Steuerbote held for {company} ({written}; "
			f"{type(error).__name__}). Enter it on the tab Legal and Tax of the company by hand, then run bench migrate "
			"again."
		) from None
	finally:
		frappe.local.flags.ignore_chart_of_accounts = ignore_chart_of_accounts
	return found


def _fieldnames(meta) -> list[str]:
	names = ["legal_form", "tax_id", *identity_move.ANNUAL_FIELDS.values()]
	return [name for name in names if meta.has_field(name)]


def old_identity(company: str) -> identity_move.Old:
	vat = _record(VAT_SETTINGS, company, VAT_FIELDS)
	annual = _record(ANNUAL_SETTINGS, company, ANNUAL_FIELDS)
	children = {
		key: _children(doctype, parenttype, company, fields)
		for key, (doctype, parenttype, fields) in CHILDREN.items()
	}
	years = [row.get("year") for key in ("years", "prepayments") for row in children[key]]
	years += _period_rule_years(company)
	for doctype in DATED:
		if frappe.db.table_exists(doctype) and frappe.db.has_column(doctype, "year"):
			years += frappe.get_all(doctype, filters={"company": company}, pluck="year")
	creation = frappe.db.get_value("Company", company, "creation")
	return identity_move.Old(
		vat=vat,
		annual=annual,
		first_day=identity_move.first_day((int(year) for year in years if year), getdate(creation).year),
		**children,
	)


def _record(doctype: str, company: str, fields: tuple[str, ...]) -> dict | None:
	if not frappe.db.table_exists(doctype):
		return None
	table = frappe.qb.DocType(doctype)
	present = [fieldname for fieldname in fields if frappe.db.has_column(doctype, fieldname)]
	rows = frappe.qb.from_(table).select(table.name, *(table[name] for name in present))
	rows = rows.where(table.name == company).run(as_dict=True)
	return rows[0] if rows else None


def _children(doctype: str, parenttype: str, company: str, fields: tuple[str, ...]) -> list[dict]:
	"""The rows of an old table, nothing where the site lacks the table or a column of it, as a site made by this
	release lacks the old ones."""
	if not frappe.db.table_exists(doctype):
		return []
	table = frappe.qb.DocType(doctype)
	present = [fieldname for fieldname in fields if frappe.db.has_column(doctype, fieldname)]
	if len(present) != len(fields):
		return []
	return (
		frappe.qb.from_(table)
		.select(*(table[name] for name in present))
		.where((table.parent == company) & (table.parenttype == parenttype))
		.orderby(table.idx)
		.run(as_dict=True)
	)


def _period_rule_years(company: str) -> list[int]:
	return [row["year"] for row in _children("VAT Return Period Rule", VAT_SETTINGS, company, ("year",))]
