"""The tax cases of the tax templates on a site: the fields that follow from the case, the step „Tax Cases of the Tax
Templates“ of Steuerbote einrichten with its presets, and the functions other apps read.

Steuerbote ships the Custom Field steuerbote_tax_case on Sales Taxes and Charges Template, Purchase Taxes and Charges
Template and Item Tax Template, and beside it the fields that follow from the case in the catalogue
(steuerbote.taxcases.catalogue): steuerbote_vat_category, the VAT category of the e-invoice, and on the sales and
purchase templates steuerbote_vat_exemption_code and steuerbote_tax_notice, the key of the legal notice. Saving a
template sets them (set_derived_fields, doc_events validate), and every migrate sets them again from the catalogue of
the installed version (refresh_derived_fields, after_migrate). Other apps read these fields by name and never import
Steuerbote; where Steuerbote is not installed the fields are absent.

is_small_business tells whether a company is a small business under § 19 UStG on a day. The owner of the status is
the tax regime of the company by period in ERP-Germany; this function asks it where ERP-Germany is installed and
reads the year table of the Einstellungen Jahresmeldungen only on a site without it.
"""

import frappe
from frappe import _
from frappe.utils import getdate
from frappe.utils.fixtures import sync_fixtures

from steuerbote.setup.steps import Action, Note, Outcome, StepResult
from steuerbote.steuerbote import setup
from steuerbote.suppliers import TAX_TEMPLATE, classifications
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
NO_DAY = "The small-business status of {0} needs the day it is asked for."
MESSAGES = (NO_TEMPLATES, ALL_CLASSIFIED, PRESETS_FIT, APPLY_PRESETS, NO_PRESETS, NO_DAY)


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


ERP_GERMANY = "erp_germany"
ERP_GERMANY_SMALL_BUSINESS = "erp_germany.identity.is_small_business"


def is_small_business(company: str, day) -> bool | None:
	"""Whether the company is a small business under § 19 UStG on the day; None where nobody knows. Where ERP-Germany
	is installed and has erp_germany.identity.is_small_business (looked up at call time), its tax regime of the company
	by period answers, None included for a day no row of the regime covers. The year table of the Einstellungen
	Jahresmeldungen, Kleinunternehmer in the row of the year of the day, is the fallback of a site without ERP-Germany;
	a year without its row is None. A missing day is refused, never taken as today."""
	if not day:
		frappe.throw(_(NO_DAY).format(company))
	regime = _erp_germany_status()
	if regime is not None:
		status = regime(company, getdate(day))
		return None if status is None else bool(status)
	status = frappe.db.get_value(
		"Annual Filing Year",
		{"parenttype": "Annual Filing Settings", "parent": company, "year": getdate(day).year},
		"kleinunternehmer",
	)
	return None if status is None else bool(status)


def _erp_germany_status():
	"""ERP-Germany's function of the small-business status; None where the app or the function is not there."""
	if ERP_GERMANY not in frappe.get_installed_apps():
		return None
	try:
		return frappe.get_attr(ERP_GERMANY_SMALL_BUSINESS)
	except AttributeError, ImportError:
		return None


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
	proposed = presets.proposals(context.chart.chart, templates, stated_templates(company))
	if not proposed:
		return StepResult(Outcome.UNDECIDED, tuple(notes))
	notes.insert(0, Note(PRESETS_FIT, (context.chart.chart, len(proposed))))
	return StepResult(
		Outcome.UNDECIDED, tuple(notes), action=Action(APPLY_PRESETS, f"{__name__}.apply_presets")
	)


def stated_templates(company: str) -> frozenset[str]:
	"""The purchase templates a row of the table „Einordnung nach § 13b UStG“ of the company's mapping classifies."""
	return frozenset(name for doctype, name in classifications(company) if doctype == TAX_TEMPLATE)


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
	proposed = presets.proposals(setup.company_chart(company).chart, templates, stated_templates(company))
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
PURCHASE_REASON = "steuerbote_tax_exemption_reason"


def take_over_after_install() -> None:
	"""after_install: Frappe marks the patches of an app done when it installs it, so the take-over runs here too, on
	Steuerbote's Custom Fields, which the install adds only after this hook."""
	sync_fixtures("steuerbote")
	take_over_from_briefbote()


def take_over_from_briefbote() -> list[str]:
	"""Give every template without case the case Briefbote's Einstellungen Geschäftspost gave it (steuerbote.taxcases.
	briefbote), a sales template without exemption reason Briefbote's reason where erpnext_germany gives the template
	that field, and a purchase template Briefbote's reason in steuerbote_tax_exemption_reason. Returns the
	templates it classified; nothing where Briefbote's tables are gone. The tables are read as tables, since a migrate
	removes their DocTypes once Briefbote no longer ships them and keeps their rows."""
	classified: list[str] = []
	for table, field, direction in BRIEFBOTE_TABLES:
		if not frappe.db.table_exists(table, cached=False):
			continue
		doctype = DOCTYPES[direction]
		reason_field = EXEMPTION_REASON if direction is Direction.SALES else PURCHASE_REASON
		reasons = frappe.db.has_column(doctype, reason_field)
		rows = frappe.qb.Table(f"tab{table}")
		for row in (
			frappe.qb.from_(rows).select(rows[field], rows.tax_case, rows.exemption_reason).run(as_dict=True)
		):
			name = row.get(field)
			if not name or not frappe.db.exists(doctype, name):
				continue
			current = frappe.db.get_value(
				doctype, name, ["title", CASE_FIELD, *([reason_field] if reasons else [])], as_dict=True
			)
			values = {}
			case = briefbote.taken_over(direction, row.tax_case, current.get(CASE_FIELD), current.title or "")
			if case is not None:
				values[CASE_FIELD] = case.value
				values.update(derived(direction, case_for(direction, case)))
				classified.append(name)
			if reasons and row.exemption_reason and not current.get(reason_field):
				values[reason_field] = row.exemption_reason
			if values:
				frappe.db.set_value(doctype, name, values, update_modified=False)
	return classified
