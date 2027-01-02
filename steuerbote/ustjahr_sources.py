"""What the Umsatzsteuererklärung reads from ERPNext for its core in steuerbote/ustjahr.

- The ledger of the calendar year, the Besteuerungszeitraum (§ 16 Absatz 1 Satz 2 UStG), and that of each
  Voranmeldungszeitraum of it, through steuerbote/vat_periods.py as the Voranmeldung reads it, and the run of the
  Voranmeldung on each period with the VAT Return Mapping of the year (period_runs): the reconciliation sets the
  return against them. For a year the tax regime taxes bei Ist-Versteuerung (taxation_for) or after one, the payments
  received in the year (year_receipts) and in each period, as the Voranmeldung reads them (payments_received).
- The change of the accounts not yet due in a year bei Ist-Versteuerung (not_due_change), which the hint on the
  Umsatzerlöse names.
- The line of the annual return of each account: the VAT Return Mapping of the company, to_split(year).
- The filed Voranmeldungen of the year (filed_voranmeldungen): a VAT Return counts once it is submitted with the
  status Abgegeben, and a corrected return (Kz 10) sets the returns of its period before it to Ersetzt, so the latest
  filing of each period counts, as for the Dauerfristverlängerung (steuerbote/dauerfrist_sources.py). Each comes with
  its Kz 83 and Kz 39 as filed and every Kennzahl of its table Kennzahlen.
- The Sondervorauszahlung of the year from the VAT Return Settings, which the last Voranmeldung of a year with
  Dauerfristverlängerung deducts in Kz 39 (§ 48 Absatz 4 UStDV); without Dauerfristverlängerung there is none.
- The postings on the accounts of the payments to the Finanzamt (payment_lines), all of them, also the Journal
  Entries that the Voranmeldung leaves out, since a payment is one whatever the flag says.
- The day of the switch to the Regelbesteuerung, Kz 70 of the filed Voranmeldungen, for Kz 136 of the return.
- What section A of the form says of the company (company), and the Steuerberatung of a year it takes part in
  (advisor), from the Company and its identity in ERP-Germany, the VAT Return Settings and the Annual Filing Settings.
- The Umsatzerlöse of the year the return is compared with (annual_revenue): those of the festgestellter
  Jahresabschluss, else those of the filed E-Bilanz.
"""

import os
from collections.abc import Collection, Iterable
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path

import frappe
from frappe import _
from frappe.query_builder.functions import Sum
from frappe.utils import cint, getdate

from steuerbote import ebilanz_sources
from steuerbote.eric import datenart
from steuerbote.eric.fake import DOCUMENTATION_VARIABLE
from steuerbote.jahresmeldung import documentation
from steuerbote.jahresmeldung.lifecycle import Status
from steuerbote.jahresmeldung.overrides import to_amount
from steuerbote.ledger import closing_balances
from steuerbote.steuerbote import company_identity
from steuerbote.steuerbote.doctype.annual_filing_settings.annual_filing_settings import settings_of
from steuerbote.steuerbote.doctype.annual_vat_return import bridge, revenue
from steuerbote.steuerbote.doctype.vat_return.vat_return import DOCTYPE as VAT_RETURN
from steuerbote.steuerbote.doctype.vat_return.vat_return import (
	FILED,
	after_years_bei_ist,
	payments_received,
	payments_received_between,
	reads_payments,
	settings_for,
	tax_of_payment_for,
)
from steuerbote.steuerbote.report.e_bilanz_positionen.rows import REVENUE
from steuerbote.suppliers import load_vouchers
from steuerbote.ustjahr.soll import Filed
from steuerbote.ustjahr.split import Split
from steuerbote.ustva import (
	LedgerLine,
	Mapping,
	Period,
	Rhythm,
	StatutoryTax,
	UstvaResult,
	calculate,
)
from steuerbote.ustva.receipts import Receipts, transfer_pairs
from steuerbote.ustva.rounding import ZERO
from steuerbote.vat_periods import VatLedger

MAPPING_DOCTYPE = "VAT Return Mapping"
SETTINGS_DOCTYPE = "VAT Return Settings"
KENNZAHL_DOCTYPE = "VAT Return Kennzahl"
ANNUAL_ACCOUNTS = "Annual Accounts"
POSITION = "Electronic Balance Sheet Position"
DECEMBER = 12
LAST_OF_DECEMBER = 31


def year_lines(company: str, year: int) -> list[LedgerLine]:
	"""The ledger lines of the calendar year, each on the day the Voranmeldung counts it (steuerbote.vat_periods): a
	booking never moves into another year, so the year holds exactly what its Voranmeldungszeiträume hold."""
	start, end = date(year, 1, 1), date(year, DECEMBER, LAST_OF_DECEMBER)
	return VatLedger(company, start, end).lines_between(start, end)


def year_receipts(company: str, year: int, mapping: Mapping) -> Receipts | None:
	"""Bei Ist-Versteuerung the payments received in the calendar year with the rows of their tables of taxes, and at
	its end the invoices with tax not yet due and the balance of each account not yet due, as the Voranmeldung reads
	them for its period (payments_received); None for a year taxed bei Soll without years bei Ist before it.

	A payment cancelled in the calendar year it was received in is left out: whether it changed a Voranmeldung already
	filed is a case of the Voranmeldungen (Case.CANCELLATION), and the year holds neither its tax nor its Entgelt."""
	start, end = date(year, 1, 1), date(year, DECEMBER, LAST_OF_DECEMBER)
	read = payments_received_between(
		settings_for(company), mapping, year, start, end, VatLedger(company, start, end)
	)
	if read is None:
		return None
	return replace(
		read,
		receipts=tuple(
			receipt
			for receipt in read.receipts
			if receipt.cancelled_on is None or receipt.cancelled_on.year != receipt.posting_date.year
		),
	)


def not_due_change(company: str, year: int, mapping: Mapping) -> revenue.NotDue | None:
	"""Bei Ist-Versteuerung, and under Soll after years bei Ist, the accounts not yet due of the mapping (receipts.transfer_pairs) and how much the tax on
	them changed in the calendar year, credit less debit from the end of the year before to the end of the year;
	None for any other year and for a chart whose accounts are not known."""
	accounts = tuple(dict.fromkeys(pair.not_due for pair in transfer_pairs(mapping)))
	if not (reads_payments(mapping) and accounts):
		return None
	before = closing_balances(company, date(year - 1, DECEMBER, LAST_OF_DECEMBER), accounts)
	after = closing_balances(company, date(year, DECEMBER, LAST_OF_DECEMBER), accounts)
	return revenue.NotDue(accounts, sum((before[account] - after[account] for account in accounts), ZERO))


def annual_split(company: str, year: int) -> Split:
	"""The line of the annual return of each account of the VAT Return Mapping of the company."""
	if not frappe.db.exists(MAPPING_DOCTYPE, company):
		frappe.throw(
			_(
				"{0} has no VAT Return Mapping. Create one for the company, for example from the defaults of its chart, before calculating a VAT Return."
			).format(company)
		)
	split = frappe.get_doc(MAPPING_DOCTYPE, company).to_split(year)
	return replace(split, mapping=after_years_bei_ist(company, year, split.mapping))


def period_runs(
	company: str,
	periods: Iterable[Period],
	mapping: Mapping,
	tolerance: Decimal,
	statutory_tax: StatutoryTax = StatutoryTax.FROM_BASE,
) -> dict[Period, UstvaResult]:
	"""The run of the Voranmeldung on today's ledger of each period, as Berechnen of a VAT Return runs it without the
	Sondervorauszahlung, which the reconciliation takes from Kz 39 of the filed return, with the tax of the bases at a
	statutory rate as the settings choose it and, for a year taxed bei Ist or after one, the payments received in the period."""
	periods = list(periods)
	if not periods:
		return {}
	ledger = VatLedger(
		company, min(period.start for period in periods), max(period.end for period in periods)
	)
	runs = {}
	settings = settings_for(company)
	for period in periods:
		lines = ledger.lines(period)
		runs[period] = calculate(
			lines,
			mapping,
			tolerance=tolerance,
			vouchers=load_vouchers(company, lines, mapping),
			statutory_tax=statutory_tax,
			receipts=payments_received(settings, mapping, period, ledger),
			tax_of_payment=tax_of_payment_for(mapping),
		)
	return runs


def filed_voranmeldungen(company: str, year: int) -> tuple[Filed, ...]:
	"""The latest filed VAT Return of each Voranmeldungszeitraum of the company in ``year``."""
	returns = frappe.get_all(
		VAT_RETURN,
		filters={"company": company, "year": year, "docstatus": 1, "status": FILED},
		fields=["name", "rhythm", "period_index", "kz83", "sondervorauszahlung"],
		order_by="creation desc",
	)
	if not returns:
		return ()
	rows = frappe.get_all(
		KENNZAHL_DOCTYPE,
		filters={"parenttype": VAT_RETURN, "parent": ["in", [entry.name for entry in returns]]},
		fields=["parent", "kennzahl", "amount", "reported", "final"],
	)
	kennzahlen: dict[str, list] = {}
	for row in rows:
		kennzahlen.setdefault(row.parent, []).append(row)
	return bridge.latest_per_period(
		Filed(
			Period(year, Rhythm(entry.rhythm), cint(entry.period_index)),
			entry.name,
			to_amount(entry.kz83),
			to_amount(entry.sondervorauszahlung),
			bridge.filed_kennzahlen(kennzahlen.get(entry.name, ())),
		)
		for entry in returns
	)


def switch_to_regelbesteuerung(company: str, year: int) -> date | None:
	"""The day of the switch from the Kleinunternehmer-Regelung that a filed Voranmeldung of the year names in Kz 70,
	the earliest if several do."""
	days = frappe.get_all(
		VAT_RETURN,
		filters={
			"company": company,
			"year": year,
			"docstatus": 1,
			"status": FILED,
			"regelbesteuerung_from": ["is", "set"],
		},
		pluck="regelbesteuerung_from",
	)
	return min((getdate(day) for day in days), default=None)


def sondervorauszahlung(settings, year: int) -> Decimal:
	"""The Sondervorauszahlung of the year in the VAT Return Settings, in a year whose tax regime in ERP-Germany has the
	Dauerfristverlängerung on its first day; nothing where it has none or is unknown, which the return reports."""
	regime = company_identity.regime(settings.company, company_identity.extension_day(settings.company, year))
	return to_amount(settings.sondervorauszahlung(year)) if regime and regime.permanent_extension else ZERO


def payment_lines(
	company: str, year: int, accounts: Collection[str], settlement: Collection[str] = ()
) -> list[LedgerLine]:
	"""The postings of the year on the accounts of the payments to the Finanzamt, per voucher and account, without
	cancelled entries, opening entries and Period Closing Vouchers, and without the vouchers that book only on these
	accounts and those of the Umsatzsteuer of a year (``settlement``): such a voucher reclassifies, it pays nothing."""
	if not accounts:
		return []
	gl_entry = frappe.qb.DocType("GL Entry")
	account = frappe.qb.DocType("Account")
	other_gl_entry = frappe.qb.DocType("GL Entry").as_("other_gl_entry")
	other_account = frappe.qb.DocType("Account").as_("other_account")
	tax_accounts = [*accounts, *settlement]
	paying = (
		frappe.qb.from_(other_gl_entry)
		.inner_join(other_account)
		.on(other_account.name == other_gl_entry.account)
		.select(other_gl_entry.voucher_no)
		.where(other_gl_entry.company == company)
		.where(other_gl_entry.is_cancelled == 0)
		.where(other_gl_entry.posting_date.between(date(year, 1, 1), date(year, DECEMBER, LAST_OF_DECEMBER)))
		.where(other_account.account_number.isnull() | other_account.account_number.notin(tax_accounts))
	)
	rows = (
		frappe.qb.from_(gl_entry)
		.inner_join(account)
		.on(account.name == gl_entry.account)
		.select(
			account.account_number,
			gl_entry.voucher_type,
			gl_entry.voucher_no,
			Sum(gl_entry.debit).as_("debit"),
			Sum(gl_entry.credit).as_("credit"),
		)
		.where(gl_entry.company == company)
		.where(gl_entry.posting_date.between(date(year, 1, 1), date(year, DECEMBER, LAST_OF_DECEMBER)))
		.where(gl_entry.is_cancelled == 0)
		.where(gl_entry.is_opening == "No")
		.where(gl_entry.voucher_type != "Period Closing Voucher")
		.where(account.account_number.isin(list(accounts)))
		.where(gl_entry.voucher_no.isin(paying))
		.groupby(account.account_number, gl_entry.voucher_type, gl_entry.voucher_no)
		.run(as_dict=True)
	)
	return [
		LedgerLine(
			account_number=row.account_number.strip(),
			debit=to_amount(row.debit),
			credit=to_amount(row.credit),
			voucher=f"{row.voucher_type}:{row.voucher_no}",
		)
		for row in rows
	]


def company(name: str, year: int) -> bridge.Company:
	"""Section A of the form: the name of the company, phone and email of the VAT Return Settings, and the W-IdNr. on
	the last day of the year, the Art des Unternehmens and the address for tax returns from the identity of the company
	in ERP-Germany (steuerbote/steuerbote/company_identity.py)."""
	contact = frappe.db.get_value(SETTINGS_DOCTYPE, name, ["phone", "email"], as_dict=True) or frappe._dict()
	return bridge.Company(
		name=frappe.db.get_value("Company", name, "company_name") or name,
		wid_nr=company_identity.sending_economic_id(name, date(year, 12, 31)),
		business_purpose=company_identity.texts(name)["business_purpose"],
		address=company_identity.address(name),
		phone=contact.phone,
		email=contact.email,
	)


def advisor(name: str, year: int) -> bridge.Advisor | None:
	"""The Steuerberatung of the Annual Filing Settings, in a year they mark as prepared with its Mitwirkung (§ 149
	Absatz 3 AO); None in any other year."""
	settings = settings_of(name)
	year_settings = settings.year_settings(year) if settings else None
	if year_settings is None or not year_settings.advisor_prepares:
		return None
	return bridge.Advisor(
		name=settings.advisor_name,
		first_name=settings.advisor_first_name,
		street=settings.advisor_street,
		town=settings.advisor_town,
		phone=settings.advisor_phone,
		details=settings.advisor_details,
		client_number=settings.advisor_client_number,
		clerk=settings.advisor_clerk,
	)


def annual_revenue(company: str, year: int) -> revenue.Revenue | None:
	"""The Umsatzerlöse of the year: those of the festgestellter Jahresabschluss, the Annual Accounts of the company and
	year that is submitted and not replaced, else those of the GuV of the E-Bilanz filed for the year, „Umsatzerlöse
	(GKV)“ as it reports them; None without either."""
	accounts = frappe.get_all(
		ANNUAL_ACCOUNTS,
		filters={
			"company": company,
			"year": year,
			"docstatus": 1,
			"status": ["!=", Status.REPLACED.value],
		},
		fields=["name", "umsatzerloese"],
		order_by="creation desc",
		limit=1,
	)
	if accounts:
		return revenue.Revenue(
			to_amount(accounts[0].umsatzerloese), revenue.Source.ACCOUNTS, accounts[0].name
		)
	name = ebilanz_sources.filed_ebilanz(company, year)
	if name is None:
		return None
	reported = frappe.db.get_value(
		POSITION, {"parent": name, "parenttype": ebilanz_sources.DOCTYPE, "concept": REVENUE}, "reported"
	)
	return revenue.Revenue(to_amount(reported), revenue.Source.EBILANZ, name)


def rule_text_source(year: int) -> Path | None:
	"""The Jahresdokumentation E50 of the year in the ERiC documentation the site names in STEUERBOTE_ERIC_DOC_DIR, None
	where it names none or the file is missing."""
	configured = os.environ.get(DOCUMENTATION_VARIABLE)
	if not configured:
		return None
	try:
		path = documentation.jahresdokumentation_path(
			documentation.find(Path(configured)), datenart.ust(year)
		)
	except OSError, ValueError, documentation.DocumentationError:
		return None
	return path if path.is_file() else None


def rule_texts(year: int) -> dict[str, str] | None:
	"""The official text of each rule of the Jahresdokumentation E50 of the year, by its Fehlercode, from the ERiC
	documentation the site names in STEUERBOTE_ERIC_DOC_DIR; None where the site has no such documentation, so that
	the findings name the rule by its code and condition and say where its text would come from."""
	path = rule_text_source(year)
	if path is None:
		return None
	try:
		return bridge.rule_texts(documentation.read(path).rules)
	except OSError, ValueError, documentation.DocumentationError:
		return None
