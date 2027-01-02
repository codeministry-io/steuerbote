"""Steuerbote einrichten bei Ist-Versteuerung: what the company still has to set before its books carry the tax of a
domestic turnover until the payment, as open points of the step that makes the VAT Return Mapping.

Bei Ist-Versteuerung (§ 20 UStG) the tax of a supply falls due in the period in which the consideration is received
(§ 13 Absatz 1 Nummer 1 Buchstabe b UStG). An invoice books the tax of a domestic turnover at 19 or 7 % on an account
not yet due, and the payment moves it to the due account (DATEV Dok.-Nr. 1080673); the defaults bei Ist name these
accounts (steuerbote.ustva.defaults, the pairs of steuerbote.ustva.receipts.transfer_pairs). ERPNext books the tax of
an invoice on the account of the row of its tax template and offers there only accounts of the types Tax, Chargeable
and Expense Account; its template SKR03 holds no account not yet due and its template SKR04 holds them without an
Account Type (ERPNext 16.60.0, docs/ustva-kennzahlen.md [I11]). So each account not yet due of a pair is an open point
while the company has no ledger account of its number or one of another type than Tax.

ERPNext rounds the total of an invoice unless Disable Rounded Total is set in the Global Defaults, and an invoice with a
rounding adjustment holds the Voranmeldung bei Ist until a Steuerberatung names its treatment with a source (case 23 of
steuerbote.ustva.receipts); so the rounded total is an open point too.

The points name what is missing; Steuerbote makes no account and changes no setting of ERPNext, as under Soll. Under
Soll there is nothing to name. Messages are English templates with positional placeholders, which the Frappe layer
translates. This module is pure Python and never imports Frappe.
"""

from collections.abc import Mapping as ReadOnlyMapping

from steuerbote.setup.steps import Note
from steuerbote.ustva import Taxation
from steuerbote.ustva.defaults import IST_DEFAULTS
from steuerbote.ustva.receipts import Case, TransferPair, transfer_pairs

NOT_DUE_ACCOUNT_MISSING = "Bei Ist-Versteuerung an invoice books the tax of Kz {1} on the account not yet due {0}, and the payment moves it to {2}; the company has no ledger account {0}. Create it with the Account Type Tax and take it into the mapping with Update Defaults."
NOT_DUE_ACCOUNT_NOT_TAX = "Bei Ist-Versteuerung an invoice books the tax of Kz {1} on the account not yet due {0}, and the payment moves it to {2}; the account {0} does not have the Account Type Tax, which a row of a tax template needs. Set its Account Type to Tax."
ROUNDED_TOTAL_NOT_DISABLED = "Bei Ist-Versteuerung set Disable Rounded Total in the Global Defaults: until a Steuerberatung names with a source how the rounding adjustment of an invoice counts, an invoice with one holds the Voranmeldung as case {0}."
MESSAGES = (NOT_DUE_ACCOUNT_MISSING, NOT_DUE_ACCOUNT_NOT_TAX, ROUNDED_TOTAL_NOT_DISABLED)

# The Account Type of ERPNext a row of a tax template books on.
TAX = "Tax"


def accounts_to_read(chart: str | None, taxation: Taxation) -> tuple[str, ...]:
	"""The numbers of the accounts not yet due of the defaults of the chart bei Ist, whose ledger accounts the caller
	reads with their Account Type; none under Soll and none for a chart without defaults."""
	return tuple(pair.not_due for pair in _pairs(chart, taxation))


def open_points(
	chart: str | None,
	taxation: Taxation,
	account_types: ReadOnlyMapping[str, str],
	rounded_total_disabled: bool,
) -> tuple[Note, ...]:
	"""The open points of the setup bei Ist: each account not yet due of accounts_to_read that ``account_types`` (the
	Account Type of each ledger account of the company by its number) lacks or gives another type than Tax, in the
	order of the defaults, then the rounded total while it is not disabled. None under Soll."""
	if taxation is not Taxation.IST:
		return ()
	notes = []
	for pair in _pairs(chart, taxation):
		values = (pair.not_due, pair.kennzahl, ", ".join(pair.due))
		if pair.not_due not in account_types:
			notes.append(Note(NOT_DUE_ACCOUNT_MISSING, values, open=True))
		elif account_types[pair.not_due] != TAX:
			notes.append(Note(NOT_DUE_ACCOUNT_NOT_TAX, values, open=True))
	if not rounded_total_disabled:
		notes.append(Note(ROUNDED_TOTAL_NOT_DISABLED, (Case.ROUNDING_ADJUSTMENT.value,), open=True))
	return tuple(notes)


def _pairs(chart: str | None, taxation: Taxation) -> tuple[TransferPair, ...]:
	if taxation is not Taxation.IST or chart not in IST_DEFAULTS:
		return ()
	return transfer_pairs(IST_DEFAULTS[chart])
