"""The legal and tax identity Steuerbote held moves to the company in ERP-Germany, once, in the post_model_sync patch
move_the_identity_to_erp_germany, the way ERP-Germany documents for a sister app (docs/schnittstellen.md of
ERP-Germany, „Beim Migrieren“).

Steuerbote up to 0.16.3 held parts of a company's identity in its VAT Return Settings and Annual Filing Settings. The
model sync of this release takes those fields off the forms, but Frappe keeps their columns, and the tables of the
removed child DocTypes stay when it deletes their DocType records (frappe.model.sync.remove_orphan_doctypes). So the
move reads the old values through the database after the model sync.

Order. The patch require_erp_germany_with_the_identity stops bench migrate before anything changes where ERP-Germany
or its identity is missing (erp_germany.identity.describe). After the model sync, which brings ERP-Germany's child
DocTypes, the move has ERP-Germany create its fields on Company through erp_germany.install.ensure_identity_schema,
whatever the order of the installed apps, so the bench migrate that updates both apps moves the identity. Where the
fields are still missing, bench migrate stops with exit status 1 and what it needs; Frappe then runs the patch again
with the next one. A site made by this release has nothing to move: Frappe marks the patches of a new installation as
done, and has_old_values finds no old column.

Each company is saved as a user would, with every check of ERP-Germany and ERPNext, in its own savepoint and only into
empty fields and tables. A company ERP-Germany refuses is skipped: its savepoint is rolled back, its old values stay in
the old columns, the output and the Error Log name it with the table and the row by their content and what to enter
by hand, never a value, and the step identity_from_0_16 of Steuerbote einrichten lists it with an action that moves it
again (move_again). bench migrate goes on and ends without error, so that one company's data does not stop the
update of every app; the filings of a skipped company refuse for want of its Steuernummer until it is moved or
entered.

What the move writes, steuerbote.patches.identity_move decides: only where the company holds nothing yet, with a
conflict in the output and the Error Log where it holds something else; the years of the tax regime to be recorded by
hand first. No output names a Steuernummer or an identification number. The own USt-IdNr. an operator entered in
0.16 becomes a VAT ID registration; where the company names another VAT ID, old_entered_vat_id keeps it readable, and
the ZM and the confirmations wait (vat_id_in_doubt).
"""

import json
import sys
from dataclasses import dataclass, field
from typing import Any

import click
import frappe
from frappe import _
from frappe.utils import cint, cstr, getdate

from steuerbote.patches import identity_move
from steuerbote.setup.steps import Action, Note, Outcome, StepResult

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
	"taxations": ("VAT Return Taxation Year", VAT_SETTINGS, ("year", "taxation")),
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
# The companies the move skipped, with the sentences that say why, as JSON. It lies in Frappe's DefaultValue under a
# parent of its own: the global defaults ("__default") go to every desk user at login (frappe.boot), this parent to
# nobody, and DefaultValue, a child table without a parent document, is not readable through the API. Only the server
# code of Steuerbote einrichten (System Manager, Accounts Manager) and of the filings reads it, and the sentences name
# a row by its kind and validity, never a value or a name.
NOT_MOVED = "steuerbote_identity_not_moved"
NOT_MOVED_PARENT = "__steuerbote_identity"
NOT_MOVED_TITLE = "Steuerbote: identity not moved to ERP-Germany"
MOVE_SAVEPOINT = "steuerbote_identity_move"
MANAGER = "System Manager"
ENSURE_IDENTITY_SCHEMA = "erp_germany.install.ensure_identity_schema"
TAX_IDS = "erp_germany.tax_ids"
DESCRIBE = "erp_germany.identity.describe"
MINIMUM = (
	"ERP-Germany with the legal and tax identity of a company (main at 5146c63545c918a242f81c64f08f0180e78a8b88 or a "
	"release that contains it)"
)
TOO_OLD = (
	"Steuerbote cannot move the legal and tax identity of the companies: the installed ERP-Germany has not created the "
	"fields and tables of the identity on the Company. Update it to {minimum}, then run bench migrate again; nothing of "
	"the old values is lost meanwhile, unless bench trim-tables or bench trim-database runs before."
)
SKIPPED = (
	"{0}: Steuerbote did not move its identity to ERP-Germany; its old values stay in the database. Enter them on the "
	"tab Legal and Tax of the company by hand, or correct what is named and use „Move Again“ under Identity from "
	"Steuerbote 0.16 in Steuerbote einrichten; do not run bench trim-tables or bench trim-database until then, which "
	"would delete the old values."
)
STEP_NOT_MOVED = (
	"Steuerbote 0.16 held parts of the legal and tax identity of {0}, which ERP-Germany refused to take: {1} Its filings "
	"refuse until the company holds them. Correct what is named on the tab Legal and Tax of the company and move them "
	"again, or enter them there by hand."
)
STEP_NOTHING = "Steuerbote holds nothing of the identity of {0} that is still to move to ERP-Germany."
STEP_OTHERS_WAIT = (
	"Steuerbote holds nothing of the identity of {0} that is still to move to ERP-Germany, but the identity of {1} from "
	"Steuerbote 0.16 waits: run Steuerbote einrichten for each of them."
)
STEP_BEFORE_ESTABLISHMENT = (
	"Steuerbote holds filings of {0} from {1}, before its date of establishment: the move from 0.16 wrote no tax regime "
	"and no registration for those years, and their filings refuse. Check the date of establishment (or of "
	"incorporation) on the company."
)
STEP_ALSO_WAIT = (
	"The identity from Steuerbote 0.16 also waits for {0}: run Steuerbote einrichten for each of them."
)
MOVE_AGAIN = "Move Again"
MOVED_AGAIN = "The identity of {0} is now with the company in ERP-Germany."
MESSAGES = (
	STEP_NOT_MOVED,
	STEP_NOTHING,
	STEP_OTHERS_WAIT,
	STEP_ALSO_WAIT,
	STEP_BEFORE_ESTABLISHMENT,
	MOVE_AGAIN,
	MOVED_AGAIN,
)
TO_RECORD_HEAD = (
	"Years of the tax regime to be recorded on the company (Steuerbote assumes no regime for them):"
)


def run() -> None:
	"""The patch move_the_identity_to_erp_germany: every company that held identity in 0.16, each on its own."""
	if not has_old_values():
		return
	_ensure_identity_schema()
	if not identity_ready():
		_stop(TOO_OLD.format(minimum=MINIMUM))
	moved = {company: move(company) for company in companies()}
	_report({company: outcome.plan for company, outcome in moved.items()})
	skipped = {company: outcome.refused for company, outcome in moved.items() if outcome.refused}
	for company, sentences in skipped.items():
		click.echo("\n".join([*sentences, SKIPPED.format(company)]), err=True)
	_store_not_moved({**not_moved(), **skipped})


@dataclass(frozen=True)
class Moved:
	"""The plan of a company and, where ERP-Germany refused the save, the sentences that say why; none when it moved."""

	plan: identity_move.Plan
	refused: list[str] = field(default_factory=list)


def not_moved() -> dict[str, list[str]]:
	"""The companies the move skipped, with the sentences that say why."""
	return json.loads(frappe.db.get_default(NOT_MOVED, parent=NOT_MOVED_PARENT) or "{}")


def waits(company: str) -> bool:
	"""Whether the old identity of the company waits under Identity from Steuerbote 0.16."""
	return company in not_moved()


def _store_not_moved(found: dict[str, list[str]]) -> None:
	frappe.db.set_default(NOT_MOVED, json.dumps(found) if found else "", parent=NOT_MOVED_PARENT)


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
	"""ERP-Germany creates the fields of the identity on Company now, as its after_migrate would (idempotent; its child
	DocTypes exist after the model sync)."""
	frappe.get_attr(ENSURE_IDENTITY_SCHEMA)()
	frappe.clear_cache(doctype="Company")


def _stop(sentence: str) -> None:
	"""End bench migrate with a sentence for the operator instead of a traceback; nothing uncommitted stays."""
	frappe.db.rollback()
	click.echo(sentence, err=True)
	sys.exit(1)


def _report(plans: dict[str, identity_move.Plan]) -> None:
	"""The notes of the move, the years to be recorded first and as one block."""
	notes = [(company, note) for company, plan in plans.items() for note in plan.notes]
	years = (
		identity_move.TO_RECORD,
		identity_move.RECEIVED_TO_RECORD,
		identity_move.CONTRADICTORY_TAXATION,
	)
	first = (*years, identity_move.OPEN_FROM)
	to_record = [(company, note) for company, note in notes if note.kind in years]
	to_record += [(company, note) for company, note in notes if note.kind == identity_move.OPEN_FROM]
	if to_record:
		click.echo(TO_RECORD_HEAD)
		for company, note in to_record:
			click.echo("  " + note.text(company))
			if note.kind == identity_move.CONTRADICTORY_TAXATION:
				frappe.log_error("Steuerbote: identity moved to ERP-Germany", note.text(company))
	for company, note in notes:
		if note.kind in first:
			continue
		text = note.text(company)
		click.echo(text)
		if note.kind in (identity_move.CONFLICT, identity_move.NOT_AN_OPTION, identity_move.VAT_ID_KEPT):
			frappe.log_error("Steuerbote: identity moved to ERP-Germany", text)


def old_entered_vat_id(company: str) -> str | None:
	"""The own USt-IdNr. an operator entered in the VAT Return Settings of 0.16, read from the column the model sync
	left; None where the column or the value is not there. vat_id_in_doubt compares it with the company's VAT ID until a
	System Manager keeps the Tax ID (forget_old_entered_vat_id)."""
	if not (frappe.db.table_exists(VAT_SETTINGS) and frappe.db.has_column(VAT_SETTINGS, "ust_idnr")):
		return None
	table = frappe.qb.DocType(VAT_SETTINGS)
	found = frappe.qb.from_(table).select(table.ust_idnr).where(table.name == company).run(pluck=True)
	value = "".join(cstr(found[0] if found else "").split()).upper()
	return value or None


def forget_old_entered_vat_id(company: str) -> None:
	"""Empty the own USt-IdNr. of 0.16 in the column the model sync left, once a System Manager has confirmed that
	ERPNext's Tax ID is the company's own (vat_id_setup.keep_the_tax_id); nothing on a site without the column."""
	if not (frappe.db.table_exists(VAT_SETTINGS) and frappe.db.has_column(VAT_SETTINGS, "ust_idnr")):
		return
	table = frappe.qb.DocType(VAT_SETTINGS)
	frappe.qb.update(table).set(table.ust_idnr, None).where(table.name == company).run()


def companies() -> list[str]:
	found = set()
	for doctype in (VAT_SETTINGS, ANNUAL_SETTINGS):
		if frappe.db.table_exists(doctype):
			found.update(frappe.qb.from_(frappe.qb.DocType(doctype)).select("name").run(pluck=True))
	return sorted(name for name in found if frappe.db.exists("Company", name))


def move(company: str) -> Moved:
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
		derived_marker_tables=derived_marker_tables(),
	)
	found = identity_move.plan(old, target)
	if found.empty:
		return Moved(found)
	doc.update(found.fields)
	for table, rows in found.rows.items():
		for row in rows:
			doc.append(table, row)
	# The save writes only the identity: ERPNext makes a chart of accounts and warehouses on saving a company that has
	# no accounts, which is not the move's to do.
	ignore_chart_of_accounts = frappe.local.flags.ignore_chart_of_accounts
	frappe.local.flags.ignore_chart_of_accounts = True
	frappe.db.savepoint(MOVE_SAVEPOINT)
	try:
		doc.save(ignore_permissions=True)
	except frappe.ValidationError as error:
		frappe.db.rollback(save_point=MOVE_SAVEPOINT)
		frappe.local.message_log = []
		generic = (
			f"{company}: ERP-Germany or ERPNext refuses the identity Steuerbote held ({type(error).__name__}); enter it "
			"on the tab Legal and Tax of the company by hand."
		)
		sentences = refusals(company, found) or [generic]
		frappe.log_error(NOT_MOVED_TITLE, "\n".join([company, *sentences]))
		return Moved(found, sentences)
	finally:
		frappe.local.flags.ignore_chart_of_accounts = ignore_chart_of_accounts
	frappe.db.release_savepoint(MOVE_SAVEPOINT)
	return Moved(found)


def check_setup(context: Any) -> StepResult:
	"""The step identity_from_0_16 of Steuerbote einrichten: a company the move skipped, with why and the action that
	moves it again; otherwise nothing is left to move."""
	company = context.company
	waiting = not_moved()
	sentences = list(dict.fromkeys(waiting.get(company) or ()))
	others = ", ".join(sorted(name for name in waiting if name != company))
	earlier = filings_before_establishment(company)
	before = (Note(STEP_BEFORE_ESTABLISHMENT, (company, earlier), open=True),) if earlier else ()
	if not sentences:
		if others:
			return StepResult(
				Outcome.UNDECIDED,
				(Note(STEP_OTHERS_WAIT, (company, others), open=True), *before),
				urgent=True,
			)
		if before:
			return StepResult(Outcome.UNDECIDED, before)
		return StepResult(Outcome.SKIPPED, (Note(STEP_NOTHING, (company,)),))
	notes = [Note(STEP_NOT_MOVED, (company, " ".join(sentences)), open=True), *before]
	if others:
		notes.append(Note(STEP_ALSO_WAIT, (others,), open=True))
	return StepResult(
		Outcome.UNDECIDED,
		tuple(notes),
		action=Action(MOVE_AGAIN, f"{__name__}.move_again"),
		urgent=True,
	)


def filings_before_establishment(company: str) -> int | None:
	"""The first year of the company's filings in Steuerbote where it lies before the year of its date of establishment
	(or of incorporation): the move wrote no tax regime and no registration for those years."""
	established, incorporated = frappe.db.get_value(
		"Company", company, ["date_of_establishment", "date_of_incorporation"]
	) or (None, None)
	began = established or incorporated
	if not began:
		return None
	years = [
		cint(year)
		for doctype in FILING_DOCUMENTS
		for year in frappe.get_all(doctype, filters={"company": company}, pluck="year")
		if cint(year)
	]
	first = min(years, default=None)
	return first if first is not None and first < getdate(began).year else None


@frappe.whitelist(methods=["POST"])
def move_again(company: str | None = None) -> None:
	"""The action of identity_from_0_16: a System Manager who may read the company moves its old values again, after
	correcting what ERP-Germany refused; a refusal again names it."""
	frappe.only_for(MANAGER, message=True)
	if not company or not frappe.db.exists("Company", company):
		frappe.throw(_("There is no company {0}.").format(company or ""))
	frappe.has_permission("Company", "read", doc=company, throw=True)
	outcome = move(company)
	found = not_moved()
	if outcome.refused:
		found[company] = outcome.refused
		_store_not_moved(found)
		# A message, not an error: an error would roll back the stored refusal with the request.
		frappe.msgprint("<br>".join(outcome.refused), title=_("Not Moved"), indicator="red")
		return
	found.pop(company, None)
	_store_not_moved(found)
	frappe.msgprint(_(MOVED_AGAIN).format(company))


def refusals(company: str, found: identity_move.Plan) -> list[str]:
	"""What ERP-Germany refuses of the values the move writes, by the checks of its documented module
	erp_germany.tax_ids, as sentences without the values."""
	validate = frappe.get_attr(f"{TAX_IDS}.validate")
	checks = []
	for row in found.rows.get("tax_registrations", []):
		label = identity_move.row_label("tax_registrations", row)
		if row.get("kind") == identity_move.TAX_NUMBER:
			checks.append(("Tax Registrations", label, "tax_number", row.get("number"), row.get("state")))
		elif row.get("kind") == identity_move.ECONOMIC_ID:
			checks.append(("Tax Registrations", label, "economic_id", row.get("number"), None))
	for row in found.rows.get("shareholders", []):
		label = identity_move.row_label("shareholders", row)
		for kind, fieldname in (
			("tax_number", "tax_number"),
			("tax_id_number", "tax_id_number"),
			("economic_id", "economic_id"),
		):
			if row.get(fieldname):
				checks.append(("Shareholders", label, kind, row.get(fieldname), row.get("tax_number_state")))
	for row in found.rows.get("establishments", []):
		label = identity_move.row_label("establishments", row)
		checks.append(("Establishments", label, "municipality_key", row.get("municipality_key"), None))
	if found.fields.get("tax_id", "").startswith("DE"):
		checks.append(("the field tax_id", None, "vat_id", found.fields["tax_id"], None))
	sentences = []
	for table, label, kind, value, state in checks:
		for finding in validate(kind, cstr(value), state=state or None):
			if finding.severity == "blocking":
				sentences.append(identity_move.refusal(company, table, label, finding.code))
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
	years = [row.get("year") for key in ("years", "taxations") for row in children[key]] + filing_years
	for doctype in DATED:
		if frappe.db.table_exists(doctype) and frappe.db.has_column(doctype, "year"):
			years += frappe.get_all(doctype, filters={"company": company}, pluck="year")
	creation, established, incorporated = frappe.db.get_value(
		"Company", company, ["creation", "date_of_establishment", "date_of_incorporation"]
	)
	established = getdate(established or incorporated) if (established or incorporated) else None
	return identity_move.Old(
		vat=vat,
		annual=annual,
		established=established,
		first_day=identity_move.first_day(
			(int(year) for year in years if year), getdate(creation).year, established
		),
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


def derived_marker_tables() -> frozenset[str]:
	"""The tables on which ERP-Germany offers its mark of a derived first day, by describe()["row_fields"]; none where
	the installed version does not describe it."""
	try:
		described = frappe.get_attr(DESCRIBE)()
	except Exception:
		return frozenset()
	fields = (described.get("row_fields") or {}) if isinstance(described, dict) else {}
	return frozenset(fields.get(identity_move.FIRST_DAY_DERIVED) or ())
