"""What Steuerbote einrichten says bei Ist-Versteuerung beside the steps of steuerbote/steuerbote/setup.py.

Bei Ist-Versteuerung an invoice books the tax of a domestic turnover at 19 or 7 % on the account of output tax not yet
due, and only the payment moves it to the due account (DATEV Dok.-Nr. 1080673; § 13 Abs. 1 Nr. 1 Buchst. b UStG). The
notes here name what the company still has to set for that: templates of sales taxes on a due account, and the open
points of steuerbote/setup/ist.py, accounts not yet due that are missing or no tax accounts and a rounded total, and say
that the permission of the Finanzamt is not checked. Under
Soll they name nothing, so the setup of a company under Soll reads as before. They only read: the setup makes no
account and changes no setting of ERPNext. Messages are English templates with positional placeholders, which text_of
in steuerbote/steuerbote/setup.py translates, as those of setup.py.
"""

import frappe

from steuerbote.setup import ist
from steuerbote.setup.steps import Note
from steuerbote.ustva import Taxation

TEMPLATES_ON_DUE_ACCOUNTS = "Bei Ist-Versteuerung Check Tax Templates finds templates of sales taxes that book the tax of a domestic turnover on the due account: {0}. Point each template to the account not yet due, so that its tax is due only with the payment."
PERMISSION_NOT_CHECKED = "Steuerbote takes the Ist-Versteuerung from the tax regime of the company and does not check whether the Finanzamt permitted it or whether the turnover of the year before stays within 800,000 euros (§ 20 Satz 1 UStG)."
MESSAGES = (TEMPLATES_ON_DUE_ACCOUNTS, PERMISSION_NOT_CHECKED)


def due_template_notes(mapping) -> list[Note]:
	"""Bei Ist the templates of sales taxes of the company that book the tax of a domestic turnover on a due account,
	each account with the account not yet due of the defaults and its templates (VAT Return
	Mapping.templates_on_due_accounts); none under Soll."""
	found = mapping.templates_on_due_accounts()
	if not found:
		return []
	accounts = "; ".join(
		f"{due.account.account_number} → {due.not_due or '?'} ({', '.join(due.account.templates)})"
		for due in found
	)
	return [Note(TEMPLATES_ON_DUE_ACCOUNTS, (accounts,), open=True)]


def ist_notes(mapping) -> list[Note]:
	"""Bei Ist the notes of a mapping the setup made with defaults: its templates of sales taxes on a due account,
	then its open points, and that the conditions of § 20 UStG are left to the company; none under Soll."""
	notes = [*due_template_notes(mapping), *open_points(mapping)]
	if mapping.get_taxation() is Taxation.IST:
		notes.append(Note(PERMISSION_NOT_CHECKED))
	return notes


def open_points(mapping) -> list[Note]:
	"""Bei Ist the open points of steuerbote.setup.ist for the chart and the taxation of the mapping, from the Account
	Type of the ledger accounts of the company and Disable Rounded Total of the Global Defaults; under Soll none, and
	nothing is read."""
	taxation = mapping.get_taxation()
	if taxation is not Taxation.IST:
		return []
	numbers = ist.accounts_to_read(mapping.chart, taxation)
	accounts = frappe.get_all(
		"Account",
		filters={"company": mapping.company, "is_group": 0, "account_number": ["in", numbers or [""]]},
		fields=["account_number", "account_type"],
	)
	account_types = {account.account_number: account.account_type or "" for account in accounts}
	disabled = bool(frappe.db.get_single_value("Global Defaults", "disable_rounded_total"))
	return list(ist.open_points(mapping.chart, taxation, account_types, disabled))
