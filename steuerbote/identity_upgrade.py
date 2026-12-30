"""The legal and tax identity Steuerbote held moves to the company in ERP-Germany, once, in this app's after_migrate.

Steuerbote up to 0.16.3 held parts of a company's identity in its VAT Return Settings and Annual Filing Settings. The
model sync of this release takes those fields off the forms, but Frappe keeps their columns, and the tables of the
removed child DocTypes stay when it deletes their DocType records (frappe.model.sync.remove_orphan_doctypes). So the
move reads the old values through the database after the model sync, when ERP-Germany has created its fields and
tables: ERP-Germany creates its Company fields in its own after_install and after_migrate and its child DocTypes in
the model sync.

Order. The patch require_erp_germany_with_the_identity stops bench migrate before anything changes where ERP-Germany
or its identity is missing. after_migrate then requires every field and table it writes. Where they are missing it
asks ERP-Germany to create them through its function erp_germany.install.ensure_identity_schema, where the installed version
has it; where ERP-Germany runs its after_migrate after this app's (it comes later in the installed apps), the move
waits for the next bench migrate and changes nothing; where it ran before and the fields are still missing, the
installed ERP-Germany is too old, and bench migrate stops with what it needs. A marker in the defaults of the site
(steuerbote_identity_moved) keeps the move to one run; a site made by this release has no old value and only sets it.

What the move writes, steuerbote.patches.identity_move decides: only where the company holds nothing yet, with a
conflict in the output and the Error Log where it holds something else; the years of the tax regime to be recorded by
hand first. ERP-Germany checks the company when it is saved; where it refuses a value, the output names the company,
the table and the row with what is wrong, never the value, and bench migrate stops before the marker is set, so that
the move runs again once the company holds the value by hand. No output names a Steuernummer or an identification
number. old_entered_vat_id keeps the own USt-IdNr. an operator entered in 0.16 readable where it differs from
ERPNext's tax_id, until ERP-Germany has a VAT-ID registration of its own.
"""

import sys

import click
import frappe
from frappe.utils import cstr, getdate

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
CHILD_DOCTYPES = (
	"Company Tax Registration",
	"Company Tax Regime",
	"Company Officer",
	"Company Shareholder",
	"Company Establishment",
)
# The documents whose years are years of filings, whose tax regime the filings need.
FILING_DOCUMENTS = ("VAT Return", "Recapitulative Statement", "VAT Return Extension")
MARKER = "steuerbote_identity_moved"
ENSURE_IDENTITY_SCHEMA = "erp_germany.install.ensure_identity_schema"
TAX_IDS = "erp_germany.tax_ids"
MINIMUM = (
	"ERP-Germany with the legal and tax identity of a company (main at 362ba3940f002c32ce66f2e0590e71226483bf28 or a "
	"release that contains it)"
)
TOO_OLD = (
	"Steuerbote cannot move the legal and tax identity of the companies: the installed ERP-Germany has not created the "
	"fields and tables of the identity on the Company. Update it to {minimum}, then run bench migrate again; nothing of "
	"the old values is lost meanwhile."
)
NEXT_MIGRATE = (
	"Steuerbote moves the legal and tax identity of the companies to ERP-Germany in the next bench migrate, once "
	"ERP-Germany has created its fields in this one. Run bench migrate once more; the old values stay until then."
)
REFUSED = "Steuerbote stopped the move of the identity, so that it runs again with the next bench migrate."
TO_RECORD_HEAD = (
	"Years of the tax regime to be recorded on the company (Steuerbote assumes no regime for them):"
)


def after_migrate() -> None:
	"""hooks.after_migrate: the move, once, when ERP-Germany holds the fields and tables it writes."""
	if frappe.db.get_default(MARKER):
		return
	if not has_old_values():
		frappe.db.set_default(MARKER, "1")
		return
	if not identity_ready():
		_ensure_identity_schema()
	if not identity_ready():
		if _owner_runs_later():
			click.echo(NEXT_MIGRATE)
			return
		_stop(TOO_OLD.format(minimum=MINIMUM))
	plans = {company: move(company) for company in companies()}
	_report(plans)
	frappe.db.set_default(MARKER, "1")


def has_old_values() -> bool:
	"""Whether the database still holds what Steuerbote up to 0.16.3 held of the identity."""
	return (frappe.db.table_exists(VAT_SETTINGS) and frappe.db.has_column(VAT_SETTINGS, "tax_number")) or (
		frappe.db.table_exists(ANNUAL_SETTINGS) and frappe.db.has_column(ANNUAL_SETTINGS, "legal_form")
	)


def identity_ready() -> bool:
	"""Whether the Company has every field and table the move writes, and each child DocType exists."""
	meta = frappe.get_meta("Company", cached=False)
	fields = ["legal_form", *identity_move.ANNUAL_FIELDS.values(), *TABLES]
	return all(meta.has_field(fieldname) for fieldname in fields) and all(
		frappe.db.exists("DocType", doctype) for doctype in CHILD_DOCTYPES
	)


def _ensure_identity_schema() -> None:
	"""ERP-Germany's function that creates the fields and tables of the identity now (ensure_identity_schema, in review
	at ERP-Germany), where the installed version has it."""
	try:
		ensure = frappe.get_attr(ENSURE_IDENTITY_SCHEMA)
	except AttributeError, ImportError:
		return
	ensure()
	frappe.clear_cache(doctype="Company")


def _owner_runs_later() -> bool:
	"""Whether ERP-Germany runs its after_migrate after this app's in this bench migrate."""
	apps = frappe.get_installed_apps()
	return ERP_GERMANY in apps and "steuerbote" in apps and apps.index(ERP_GERMANY) > apps.index("steuerbote")


def _stop(sentence: str) -> None:
	"""End bench migrate with a sentence for the operator instead of a traceback; nothing uncommitted stays."""
	frappe.db.rollback()
	click.echo(sentence, err=True)
	sys.exit(1)


def _report(plans: dict[str, identity_move.Plan]) -> None:
	"""The notes of the move, the years to be recorded first and as one block."""
	notes = [(company, note) for company, plan in plans.items() for note in plan.notes]
	to_record = [(company, note) for company, note in notes if note.kind == identity_move.TO_RECORD]
	if to_record:
		click.echo(TO_RECORD_HEAD)
		for company, note in to_record:
			click.echo("  " + note.text(company))
	for company, note in notes:
		if note.kind == identity_move.TO_RECORD:
			continue
		text = note.text(company)
		click.echo(text)
		if note.kind in (identity_move.CONFLICT, identity_move.NOT_AN_OPTION, identity_move.VAT_ID_KEPT):
			frappe.log_error("Steuerbote: identity moved to ERP-Germany", text)


def old_entered_vat_id(company: str) -> str | None:
	"""The own USt-IdNr. an operator entered in the VAT Return Settings of 0.16, read from the column the model sync
	left; None where the column or the value is not there. A seam for own_vat_id until ERP-Germany has a VAT-ID
	registration of its own."""
	if not (frappe.db.table_exists(VAT_SETTINGS) and frappe.db.has_column(VAT_SETTINGS, "ust_idnr")):
		return None
	table = frappe.qb.DocType(VAT_SETTINGS)
	found = frappe.qb.from_(table).select(table.ust_idnr).where(table.name == company).run(pluck=True)
	value = "".join(cstr(found[0] if found else "").split()).upper()
	return value or None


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
		vat_id_registration=identity_move.VAT_ID in _kinds(),
	)
	found = identity_move.plan(old, target)
	if found.empty:
		return found
	doc.update(found.fields)
	for table, rows in found.rows.items():
		for row in rows:
			doc.append(table, row)
	# The save writes only the identity: ERPNext makes a chart of accounts and warehouses on saving a company that has
	# no accounts, which is not the move's to do.
	ignore_chart_of_accounts = frappe.local.flags.ignore_chart_of_accounts
	frappe.local.flags.ignore_chart_of_accounts = True
	try:
		doc.save(ignore_permissions=True)
	except frappe.ValidationError as error:
		frappe.local.message_log = []
		generic = (
			f"{company}: ERP-Germany or ERPNext refuses the identity Steuerbote held ({type(error).__name__}); enter it "
			"on the tab Legal and Tax of the company by hand."
		)
		sentences = refusals(company, found) or [generic]
		_stop("\n".join([*sentences, REFUSED]))
	finally:
		frappe.local.flags.ignore_chart_of_accounts = ignore_chart_of_accounts
	return found


def refusals(company: str, found: identity_move.Plan) -> list[str]:
	"""What ERP-Germany refuses of the values the move writes, by the checks of its documented module
	erp_germany.tax_ids, as sentences without the values."""
	validate = frappe.get_attr(f"{TAX_IDS}.validate")
	checks = []
	for number, row in enumerate(found.rows.get("tax_registrations", []), 1):
		if row.get("kind") == identity_move.TAX_NUMBER:
			checks.append(("Tax Registrations", number, "tax_number", row.get("number"), row.get("state")))
		elif row.get("kind") == identity_move.ECONOMIC_ID:
			checks.append(("Tax Registrations", number, "economic_id", row.get("number"), None))
	for number, row in enumerate(found.rows.get("shareholders", []), 1):
		for kind, fieldname in (
			("tax_number", "tax_number"),
			("tax_id_number", "tax_id_number"),
			("economic_id", "economic_id"),
		):
			if row.get(fieldname):
				checks.append(("Shareholders", number, kind, row.get(fieldname), row.get("tax_number_state")))
	for number, row in enumerate(found.rows.get("establishments", []), 1):
		checks.append(("Establishments", number, "municipality_key", row.get("municipality_key"), None))
	if found.fields.get("tax_id", "").startswith("DE"):
		checks.append(("the field tax_id", None, "vat_id", found.fields["tax_id"], None))
	sentences = []
	for table, number, kind, value, state in checks:
		for finding in validate(kind, cstr(value), state=state or None):
			if finding.severity == "blocking":
				sentences.append(identity_move.refusal(company, table, number, finding.code))
	return sentences


def _kinds() -> list[str]:
	"""The kinds of ERP-Germany's tax registrations."""
	field = frappe.get_meta("Company Tax Registration").get_field("kind")
	return [option for option in cstr(field.options if field else "").split("\n") if option]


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
	filing_years = [row.get("year") for row in children["prepayments"]] + _period_rule_years(company)
	for doctype in FILING_DOCUMENTS:
		if frappe.db.table_exists(doctype) and frappe.db.has_column(doctype, "year"):
			filing_years += frappe.get_all(doctype, filters={"company": company}, pluck="year")
	years = [row.get("year") for row in children["years"]] + filing_years
	for doctype in DATED:
		if frappe.db.table_exists(doctype) and frappe.db.has_column(doctype, "year"):
			years += frappe.get_all(doctype, filters={"company": company}, pluck="year")
	creation = frappe.db.get_value("Company", company, "creation")
	return identity_move.Old(
		vat=vat,
		annual=annual,
		first_day=identity_move.first_day((int(year) for year in years if year), getdate(creation).year),
		filing_years=sorted({int(year) for year in filing_years if year}),
		income_state=_state_of(annual),
		**children,
	)


def _state_of(annual: dict | None) -> str | None:
	"""The Bundesland of the 13-digit Steuernummer for KSt and GewSt (erp_germany.tax_ids.state_of)."""
	elster = cstr((annual or {}).get("elster_income_tax_number")).strip()
	return frappe.get_attr(f"{TAX_IDS}.state_of")(elster) if elster else None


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
