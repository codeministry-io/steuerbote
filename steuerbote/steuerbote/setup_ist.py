"""What Steuerbote einrichten says bei Ist-Versteuerung beside the steps of steuerbote/steuerbote/setup.py.

Bei Ist-Versteuerung an invoice books the tax of a domestic turnover at 19 or 7 % on the account of output tax not yet
due, and only the payment moves it to the due account (DATEV Dok.-Nr. 1080673; § 13 Abs. 1 Nr. 1 Buchst. b UStG). The
notes here name what the company still has to set for that; under Soll they name nothing, so the setup of a company
under Soll reads as before. Messages are English templates with positional placeholders, which text_of in
steuerbote/steuerbote/setup.py translates, as those of setup.py.
"""

from steuerbote.setup.steps import Note

TEMPLATES_ON_DUE_ACCOUNTS = "Bei Ist-Versteuerung Check Tax Templates finds templates of sales taxes that book the tax of a domestic turnover on the due account: {0}. Point each template to the account not yet due, so that its tax is due only with the payment."
MESSAGES = (TEMPLATES_ON_DUE_ACCOUNTS,)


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
