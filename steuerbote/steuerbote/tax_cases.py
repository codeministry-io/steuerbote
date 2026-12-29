"""The tax cases of the tax templates on a site: the fields that follow from the case, the step „Tax Cases of the Tax
Templates“ of Steuerbote einrichten with its presets, and the functions other apps read.

Steuerbote ships the Custom Field steuerbote_tax_case on Sales Taxes and Charges Template, Purchase Taxes and Charges
Template and Item Tax Template, and beside it the fields that follow from the case in the catalogue
(steuerbote.taxcases.catalogue): steuerbote_vat_category, the VAT category of the e-invoice, and on the sales and
purchase templates steuerbote_vat_exemption_code and steuerbote_tax_notice, the key of the legal notice. Saving a
template sets them (set_derived_fields, doc_events validate), and every migrate sets them again from the catalogue of
the installed version (refresh_derived_fields, after_migrate). Other apps read these fields by name and never import
Steuerbote; where Steuerbote is not installed the fields are absent.

is_small_business tells whether a company is a small business under § 19 UStG on a day. Until ERP-Germany keeps the
tax regime of a company by period, it reads the year of that day in the Einstellungen Jahresmeldungen; it is the one
function every app reads the status through, and the one place that changes when the regime moves.
"""

import frappe
from frappe import _
from frappe.utils import getdate

from steuerbote.setup.steps import Action, Note, Outcome, StepResult
from steuerbote.steuerbote import setup
from steuerbote.tax_templates import CASE_FIELD, DIRECTIONS, classified_templates
from steuerbote.taxcases import briefbote, check, presets
from steuerbote.taxcases.catalogue import Case, Direction, TaxCase, case_for
from steuerbote.ustva import LATEST_YEAR

CATEGORY_FIELD = "steuerbote_vat_category"
EXEMPTION_CODE_FIELD = "steuerbote_vat_exemption_code"
NOTICE_FIELD = "steuerbote_tax_notice"
DOCTYPES = {direction: doctype for doctype, direction in DIRECTIONS.items()}
MAPPING = "VAT Return Mapping"
ROLES = ("System Manager", "Accounts Manager")
CASE_VALUES = frozenset(case.value for case in TaxCase)

NO_TEMPLATES = "{0} has no enabled tax template."
ALL_CLASSIFIED = (
	"Each of the {0} enabled tax templates of {1} has its tax case, and its rates and accounts fit it."
)
PRESETS_FIT = "The presets for {0} know {1} templates without tax case by their title and accounts; the action gives them their case."
APPLY_PRESETS = "Apply the Presets"
NO_PRESETS = "No template without tax case of {0} matches a preset."
MESSAGES = (NO_TEMPLATES, ALL_CLASSIFIED, PRESETS_FIT, APPLY_PRESETS, NO_PRESETS)


def derived(direction: Direction, case: Case | None) -> dict[str, str]:
	"""The fields that follow from the case of a template of the kind; empty values for no case."""
	values = {CATEGORY_FIELD: (case.category or "") if case else ""}
	if direction is not Direction.ITEM:
		values[EXEMPTION_CODE_FIELD] = (case.exemption_code or "") if case else ""
		values[NOTICE_FIELD] = (case.notice or "") if case else ""
	return values


def set_derived_fields(doc, method: str | None = None) -> None:
	"""doc_events validate of the three kinds of template: the fields that follow from the case."""
	direction = DIRECTIONS[doc.doctype]
	doc.update(derived(direction, case_for(direction, doc.get(CASE_FIELD))))


def refresh_derived_fields() -> None:
	"""after_migrate: the fields of every template as the catalogue of this version derives them from its case."""
	for direction, doctype in DOCTYPES.items():
		fields = derived(direction, None)
		for row in frappe.get_all(doctype, fields=["name", CASE_FIELD, *fields]):
			values = derived(direction, case_for(direction, row.get(CASE_FIELD)))
			if any((row.get(field) or "") != value for field, value in values.items()):
				frappe.db.set_value(doctype, row.name, values, update_modified=False)


def is_small_business(company: str, day) -> bool:
	"""Whether the company is a small business under § 19 UStG on the day: Kleinunternehmer in the row of the year of
	the day of its Einstellungen Jahresmeldungen."""
	return bool(
		frappe.db.get_value(
			"Annual Filing Year",
			{"parenttype": "Annual Filing Settings", "parent": company, "year": getdate(day).year},
			"kleinunternehmer",
		)
	)


def check_setup(context: setup.SetupContext) -> StepResult:
	"""The step tax_cases: every enabled template of the company has its case and fits it; otherwise the findings, and
	the presets of the chart as an action where they know templates without case."""
	company = context.company
	templates = classified_templates(company)
	if not templates:
		return StepResult(Outcome.SKIPPED, (Note(NO_TEMPLATES, (company,)),))
	mapping = frappe.get_doc(MAPPING, company).to_mapping(LATEST_YEAR)
	findings = check.check(templates, mapping)
	if not findings:
		return StepResult(Outcome.SKIPPED, (Note(ALL_CLASSIFIED, (len(templates), company)),))
	notes = [
		Note(finding.text, tuple(_value(value) for value in finding.values), open=True)
		for finding in findings
	]
	proposed = presets.proposals(context.chart.chart, templates)
	if not proposed:
		return StepResult(Outcome.UNDECIDED, tuple(notes))
	notes.insert(0, Note(PRESETS_FIT, (context.chart.chart, len(proposed))))
	return StepResult(
		Outcome.UNDECIDED, tuple(notes), action=Action(APPLY_PRESETS, f"{__name__}.apply_presets")
	)


def _value(value: str) -> str:
	return _(value) if value in CASE_VALUES else value


@frappe.whitelist(methods=["POST"])
def apply_presets(company: str | None = None) -> list[str]:
	"""The action of tax_cases: give every template without case that a preset of the company's chart knows its case.
	Returns the templates it classified."""
	frappe.only_for(ROLES, message=True)
	if not company or not frappe.db.exists("Company", company):
		frappe.throw(_("There is no company {0}.").format(company or ""))
	frappe.has_permission("Company", "read", doc=company, throw=True)
	templates = classified_templates(company)
	directions = {template.name: template.direction for template in templates}
	proposed = presets.proposals(setup.company_chart(company).chart, templates)
	if not proposed:
		frappe.throw(_(NO_PRESETS).format(company))
	for name, case in proposed.items():
		doc = frappe.get_doc(DOCTYPES[directions[name]], name)
		doc.set(CASE_FIELD, case.value)
		doc.save()
	return list(proposed)


# Briefbote's tables of tax cases, each with the field that names its template and the kind of template.
BRIEFBOTE_TABLES = (
	("Business Document Tax Case", "taxes_and_charges", Direction.SALES),
	("Business Document Purchase Tax Case", "purchase_taxes_and_charges", Direction.PURCHASE),
)
EXEMPTION_REASON = "tax_exemption_reason"


def take_over_from_briefbote() -> list[str]:
	"""Give every template without case the case Briefbote's Einstellungen Geschäftspost gave it, and a sales template
	without exemption reason Briefbote's reason, where erpnext_germany gives the template that field. Returns the
	templates it classified; nothing where Briefbote's tables are gone. The tables are read as tables, since a migrate
	removes their DocTypes once Briefbote no longer ships them and keeps their rows."""
	classified: list[str] = []
	for table, field, direction in BRIEFBOTE_TABLES:
		if not frappe.db.table_exists(table):
			continue
		doctype = DOCTYPES[direction]
		reasons = direction is Direction.SALES and frappe.db.has_column(doctype, EXEMPTION_REASON)
		rows = frappe.qb.Table(f"tab{table}")
		for row in (
			frappe.qb.from_(rows).select(rows[field], rows.tax_case, rows.exemption_reason).run(as_dict=True)
		):
			name = row.get(field)
			if not name or not frappe.db.exists(doctype, name):
				continue
			current = frappe.db.get_value(
				doctype, name, [CASE_FIELD, *([EXEMPTION_REASON] if reasons else [])], as_dict=True
			)
			values = {}
			case = briefbote.taken_over(direction, row.tax_case, current.get(CASE_FIELD))
			if case is not None:
				values[CASE_FIELD] = case.value
				values.update(derived(direction, case_for(direction, case)))
				classified.append(name)
			if reasons and row.exemption_reason and not current.get(EXEMPTION_REASON):
				values[EXEMPTION_REASON] = row.exemption_reason
			if values:
				frappe.db.set_value(doctype, name, values, update_modified=False)
	return classified
