"""The accounts the tax templates of a company name, as the template accounts of steuerbote.ustva.tax_templates.

ERPNext takes the taxes of an invoice from templates: each row of a Sales Taxes and Charges Template or a Purchase
Taxes and Charges Template names an account (taxes[].account_head), and an Item Tax Template names the account of
each rate it sets for an item (taxes[].tax_type), every template for one company (field company; ERPNext 16.60.0,
DocTypes sales_taxes_and_charges_template, purchase_taxes_and_charges_template and item_tax_template with their
tables). A Tax Rule only picks one of these templates for an invoice (sales_tax_template, purchase_tax_template) and
never a disabled one (get_tax_template in erpnext/accounts/doctype/tax_rule/tax_rule.py), so the templates of the
company cover the accounts of its Tax Rules. A disabled template gives no invoice its taxes, since the search of a
link field offers no disabled record (frappe/desk/search.py), and is left out. Only the rows are read, through
Frappe's query builder with parameters.

classified_templates reads the same templates with the tax case each stores (steuerbote_tax_case) and the rate of each
row, for the catalogue of tax cases (steuerbote.taxcases).
"""

from decimal import Decimal

import frappe
from frappe.query_builder.functions import Coalesce

from steuerbote.taxcases.catalogue import Case, Direction, case_for
from steuerbote.taxcases.check import Row, Template
from steuerbote.ustva.tax_templates import TemplateAccount

# Each kind of template, its table and the field of the table that names the account.
TEMPLATES = (
	("Sales Taxes and Charges Template", "Sales Taxes and Charges", "account_head"),
	("Purchase Taxes and Charges Template", "Purchase Taxes and Charges", "account_head"),
	("Item Tax Template", "Item Tax Template Detail", "tax_type"),
)
# The templates of sales taxes alone, whose rows give the tax rows of a Sales Invoice.
SALES_TEMPLATES = TEMPLATES[:1]


def template_accounts(
	company: str, templates: tuple[tuple[str, str, str], ...] = TEMPLATES
) -> list[TemplateAccount]:
	"""Every account the enabled tax templates of the company name, each with these templates.

	The accounts come by account number, those without number last, each kind of template and its templates in
	the order of ``templates``, all of TEMPLATES unless given, and their names.
	"""
	found: dict[str, tuple[str | None, str, list[str]]] = {}
	for doctype, table, field in templates:
		for row in _rows(company, doctype, table, field):
			number = (row.account_number or "").strip() or None
			_number, _name, names = found.setdefault(
				row.account, (number, row.account_name or row.account, [])
			)
			if row.template not in names:
				names.append(row.template)
	return [
		TemplateAccount(account, number, name, tuple(names))
		for account, (number, name, names) in sorted(
			found.items(), key=lambda item: (item[1][0] is None, item[1][0] or "", item[0])
		)
	]


def _rows(company: str, doctype: str, table: str, field: str) -> list[frappe._dict]:
	template = frappe.qb.DocType(doctype)
	row = frappe.qb.DocType(table)
	account = frappe.qb.DocType("Account")
	return (
		frappe.qb.from_(row)
		.inner_join(template)
		.on(template.name == row.parent)
		.left_join(account)
		.on(account.name == row[field])
		.select(
			row[field].as_("account"),
			account.account_number,
			account.account_name,
			template.name.as_("template"),
		)
		.where(row.parenttype == doctype)
		.where(template.company == company)
		.where(template.disabled == 0)
		.where(Coalesce(row[field], "") != "")
		.orderby(template.name)
		.orderby(row.idx)
		.run(as_dict=True)
	)


# Each kind of template with the field of its rows that holds the rate; a row of a purchase template also adds or
# deducts its tax (add_deduct_tax).
RATE_FIELDS = {
	"Sales Taxes and Charges Template": "rate",
	"Purchase Taxes and Charges Template": "rate",
	"Item Tax Template": "tax_rate",
}
DIRECTIONS = {
	"Sales Taxes and Charges Template": Direction.SALES,
	"Purchase Taxes and Charges Template": Direction.PURCHASE,
	"Item Tax Template": Direction.ITEM,
}
CASE_FIELD = "steuerbote_tax_case"
# The reason of an exemption: Steuerbote's own field on the purchase template, erpnext_germany's on the sales template.
REASON_FIELDS = {
	"Sales Taxes and Charges Template": "tax_exemption_reason",
	"Purchase Taxes and Charges Template": "steuerbote_tax_exemption_reason",
}


def classified_templates(company: str) -> list[Template]:
	"""The enabled tax templates of the company with the case each stores and its rows, for steuerbote.taxcases.

	The rate of a row of a sales or purchase template is its own or, where it has none, the rate of its account
	(Account.tax_rate), from which ERPNext computes the tax of such a row; an Item Tax Template gives every account its
	rate. The reason of an exemption comes from REASON_FIELDS, None where the site has no such field, as a sales
	template without erpnext_germany. Each kind of template comes in the order of TEMPLATES, its templates by name and
	their rows in their order.
	"""
	found: list[Template] = []
	for doctype, table, field in TEMPLATES:
		reason_field = REASON_FIELDS.get(doctype)
		if reason_field and not frappe.db.has_column(doctype, reason_field):
			reason_field = None
		templates = frappe.get_all(
			doctype,
			filters={"company": company, "disabled": 0},
			fields=["name", "title", CASE_FIELD, *([reason_field] if reason_field else [])],
			order_by="name asc",
		)
		if not templates:
			continue
		direction = DIRECTIONS[doctype]
		rate_field = RATE_FIELDS[doctype]
		fields = ["parent", field, rate_field]
		if direction is Direction.PURCHASE:
			fields.append("add_deduct_tax")
		rows = frappe.get_all(
			table,
			filters={"parenttype": doctype, "parent": ["in", [template.name for template in templates]]},
			fields=fields,
			order_by="idx asc",
			parent_doctype=doctype,
		)
		heads = sorted({row[field] for row in rows if row[field]})
		accounts = {
			account.name: account
			for account in frappe.get_all(
				"Account",
				filters={"name": ["in", heads or [""]]},
				fields=["name", "account_number", "tax_rate"],
			)
		}
		by_template: dict[str, list[Row]] = {}
		for row in rows:
			if not row[field]:
				continue
			account = accounts.get(row[field])
			rate = Decimal(str(row[rate_field] or 0))
			if not rate and direction is not Direction.ITEM and account is not None:
				rate = Decimal(str(account.tax_rate or 0))
			number = (account.account_number or "").strip() if account is not None else ""
			by_template.setdefault(row.parent, []).append(
				Row(row[field], number or None, rate, row.get("add_deduct_tax") == "Deduct")
			)
		found.extend(
			Template(
				template.name,
				template.title or template.name,
				direction,
				template.get(CASE_FIELD) or None,
				tuple(by_template.get(template.name, ())),
				(template.get(reason_field) or "").strip() if reason_field else None,
			)
			for template in templates
		)
	return found


def purchase_template_cases(names: list[str]) -> dict[str, Case]:
	"""The case of each Purchase Taxes and Charges Template of the names that has one, by name."""
	if not names:
		return {}
	rows = frappe.get_all(
		"Purchase Taxes and Charges Template", filters={"name": ["in", names]}, fields=["name", CASE_FIELD]
	)
	found = {row.name: case_for(Direction.PURCHASE, row.get(CASE_FIELD)) for row in rows}
	return {name: case for name, case in found.items() if case is not None}
