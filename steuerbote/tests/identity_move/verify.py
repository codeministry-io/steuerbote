"""After bench migrate from Steuerbote 0.16.3: the companies of the e2e seed and of old_facts hold in ERP-Germany what
the old fields held, and the old fields and DocTypes are gone.

	bench --site <site> execute steuerbote.tests.identity_move.verify.run

Every failed expectation is named; the run raises after all of them, naming fields, never numbers.
"""

from datetime import date

import frappe
from frappe.utils import getdate

from steuerbote.tests.e2e import data
from steuerbote.tests.identity_move import old_facts

GONE_FIELDS = {
	"VAT Return Settings": (
		"state",
		"tax_number",
		"elster_tax_number",
		"tax_office",
		"wid_nr",
		"ust_idnr",
		"taxation_type",
	),
	"VAT Return Prepayment": ("dauerfristverlaengerung",),
	"Annual Filing Year": ("kleinunternehmer",),
	"Annual Filing Settings": (
		"legal_form",
		"business_purpose",
		"management_seat",
		"registered_seat",
		"register_court",
		"register_type",
		"register_number",
		"income_tax_number",
		"elster_income_tax_number",
		"street",
		"house_number",
		"house_number_suffix",
		"address_supplement",
		"postal_code",
		"city",
		"country",
		"shareholders",
		"directors",
		"establishments",
	),
}
GONE_DOCTYPES = ("Annual Filing Director", "Annual Filing Shareholder", "Annual Filing Establishment")


# The tax regime each company must hold after the move, written down here rather than derived by the rules of the
# move: year -> (small business, Dauerfristverlängerung); a company or year not named has no row.
REGIMES = {
	data.COMPANY: {data.YEAR: (0, 1), data.YEAR + 1: (0, 0)},
	data.SENT_COMPANY: {data.YEAR: (0, 1)},
	data.ACCOUNTS_COMPANY: {data.YEAR: (0, 0), data.YEAR + 1: (1, 0)},
	old_facts.NO_STATUS_COMPANY: {},
	old_facts.FOUNDED_COMPANY: {data.YEAR: (0, 1)},
	old_facts.HOLDING_COMPANY: {data.YEAR: (0, 0)},
}
# The years taxed by received consideration, with the same values; the company without a status gets no row.
RECEIVED = {old_facts.HOLDING_COMPANY: {old_facts.IST_YEAR: (0, 0)}}


def run() -> None:
	problems = [
		*old_fields_gone(),
		*income_tax_company(),
		*accounts_company(),
		*first_company(),
		*regimes(),
		*unknown_regime_holds(),
		*holding(),
		*founded(),
		*skipped_as_seeded(),
	]
	if problems:
		raise AssertionError("The move of the identity left: " + "; ".join(problems))


def old_fields_gone() -> list[str]:
	problems = [
		f"{doctype}.{fieldname}"
		for doctype, fieldnames in GONE_FIELDS.items()
		for fieldname in fieldnames
		if frappe.get_meta(doctype).has_field(fieldname)
	]
	problems += [f"DocType {doctype}" for doctype in GONE_DOCTYPES if frappe.db.exists("DocType", doctype)]
	return problems


def _expect(problems: list[str], label: str, found: object, expected: object) -> None:
	if found != expected:
		problems.append(label)


def income_tax_company() -> list[str]:
	company = frappe.get_doc("Company", data.INCOME_TAX_COMPANY)
	problems: list[str] = []
	numbers = sorted(
		(row.scope, row.number, row.elster_number, row.state)
		for row in company.tax_registrations
		if row.kind == "Tax Number"
	)
	_expect(
		problems,
		f"{company.name}: Steuernummern for VAT and for the income taxes",
		numbers,
		[
			(
				"Income and Trade Taxes",
				old_facts.INCOME_TAX_NUMBER,
				old_facts.INCOME_ELSTER_TAX_NUMBER,
				"Bayern",
			),
			("VAT", old_facts.VAT_TAX_NUMBER, "9123045678901", "Bayern"),
		],
	)
	ids = [row.number for row in company.tax_registrations if row.kind == "Economic ID"]
	_expect(problems, f"{company.name}: W-IdNr.", ids, [old_facts.WID_NR])
	for fieldname, expected in (
		("legal_form", "GmbH"),
		("business_purpose", "IT-Beratung"),
		("place_of_management", "Musterstadt"),
		("registered_office", "Musterstadt"),
		("filing_street", "Musterstraße"),
		("filing_house_number", "1"),
		("filing_postal_code", "12345"),
		("filing_town", "Musterstadt"),
		("filing_country", "Germany"),
	):
		_expect(problems, f"{company.name}: {fieldname}", company.get(fieldname), expected)
	shareholders = [
		(row.shareholder_name, row.street, row.postal_code, row.town, row.tax_number_state)
		for row in company.shareholders
	]
	_expect(
		problems,
		f"{company.name}: shareholders",
		shareholders,
		[("Max Mustermann", "Musterstraße 2", "12345", "Musterstadt", "Bayern")],
	)
	numbers = [(row.tax_number, row.tax_id_number) for row in company.shareholders]
	_expect(
		problems,
		f"{company.name}: numbers of the shareholder",
		numbers,
		[(old_facts.SHAREHOLDER_TAX_NUMBER, old_facts.SHAREHOLDER_IDNR)],
	)
	establishments = [
		(row.municipality, row.municipality_key, row.trade_tax_number, row.from_date)
		for row in company.establishments
	]
	_expect(
		problems,
		f"{company.name}: establishments",
		establishments,
		[("Musterstadt", "09999999", old_facts.HEBENUMMER, date(2020, 1, 1))],
	)
	return problems


def accounts_company() -> list[str]:
	company = frappe.get_doc("Company", data.ACCOUNTS_COMPANY)
	problems: list[str] = []
	for fieldname, expected in (
		("legal_form", "GmbH"),
		("registered_office", "Musterstadt"),
		("register_type", "HRB"),
		("register_number", "99905"),
		("filing_street", "Musterweg"),
		("filing_house_number", "12"),
	):
		_expect(problems, f"{company.name}: {fieldname}", company.get(fieldname), expected)
	officers = [(row.officer_name, row.role, row.signs_annual_accounts) for row in company.officers]
	_expect(
		problems, f"{company.name}: officers", officers, [(data.ACCOUNTS_DIRECTOR, "Managing Director", 1)]
	)
	regimes = {row.from_date.year: row.small_business for row in company.tax_regimes}
	_expect(
		problems,
		f"{company.name}: small business by year",
		{year: regimes.get(year) for year in (data.YEAR, old_facts.SMALL_BUSINESS_YEAR)},
		{data.YEAR: 0, old_facts.SMALL_BUSINESS_YEAR: 1},
	)
	return problems


def first_company() -> list[str]:
	company = frappe.get_doc("Company", data.COMPANY)
	problems: list[str] = []
	extended = {row.from_date.year: row.permanent_extension for row in company.tax_regimes}
	_expect(
		problems,
		f"{company.name}: Dauerfristverlängerung by year",
		{year: extended.get(year) for year in (data.YEAR, data.YEAR + 1)},
		{data.YEAR: 1, data.YEAR + 1: 0},
	)
	_expect(
		problems,
		f"{company.name}: own USt-IdNr. as a VAT ID registration",
		[row.number for row in company.tax_registrations if row.kind == "VAT ID"],
		[data.OWN_VAT_ID],
	)
	_expect(
		problems,
		f"{company.name}: own USt-IdNr. by ERP-Germany",
		frappe.get_attr("erp_germany.identity.vat_id")(company.name, date(data.YEAR + 1, 3, 1)),
		data.OWN_VAT_ID,
	)
	sondervorauszahlung = frappe.get_all(
		"VAT Return Prepayment",
		filters={"parent": company.name, "parenttype": "VAT Return Settings", "year": data.YEAR},
		pluck="sondervorauszahlung",
	)
	_expect(
		problems,
		f"{company.name}: Sondervorauszahlung",
		[float(amount) for amount in sondervorauszahlung],
		[1100.0],
	)
	return problems


def regimes() -> list[str]:
	problems: list[str] = []
	for company, expected in REGIMES.items():
		rows = frappe.get_doc("Company", company).tax_regimes
		received = RECEIVED.get(company, {})
		for taxation, years in (("Agreed Consideration", expected), ("Received Consideration", received)):
			found = {
				row.from_date.year: (int(row.small_business), int(row.permanent_extension))
				for row in rows
				if row.vat_taxation == taxation
			}
			_expect(problems, f"{company}: years of {taxation}", found, years)
		_expect(problems, f"{company}: rows of the tax regime", len(rows), len(expected) + len(received))
	return problems


def unknown_regime_holds() -> list[str]:
	"""The company that never stated its status files no Voranmeldung on an assumed regime: its regime is unknown, and
	a return of the year holds with BESTEUERUNG-UNBEKANNT."""
	from steuerbote.steuerbote.doctype.vat_return.vat_return import period_regime
	from steuerbote.ustva import Period
	from steuerbote.ustva.obligations import regime_hints

	period = Period.quarter(data.YEAR, 1)
	regime = period_regime(old_facts.NO_STATUS_COMPANY, period)
	problems: list[str] = []
	_expect(problems, f"{old_facts.NO_STATUS_COMPANY}: regime of the first quarter", regime, None)
	codes = [str(hint.code) for hint in regime_hints(period, regime)]
	_expect(problems, f"{old_facts.NO_STATUS_COMPANY}: hints of a return", codes, ["BESTEUERUNG-UNBEKANNT"])
	return problems


def holding() -> list[str]:
	company = frappe.get_doc("Company", old_facts.HOLDING_COMPANY)
	numbers = [
		(row.scope, row.number, row.elster_number, row.state, row.valid_from, row.get("first_day_derived"))
		for row in company.tax_registrations
		if row.kind == "Tax Number"
	]
	problems: list[str] = []
	# The Date of Establishment is the first day, also where it lies before anything Steuerbote held, and the row carries
	# ERP-Germany's mark of a derived first day.
	_expect(
		problems,
		f"{company.name}: Steuernummer for the income taxes without a VAT number",
		numbers,
		[
			(
				"Income and Trade Taxes",
				old_facts.INCOME_TAX_NUMBER,
				old_facts.INCOME_ELSTER_TAX_NUMBER,
				"Bayern",
				getdate(old_facts.HOLDING_ESTABLISHED),
				1,
			)
		],
	)
	return problems


def skipped_as_seeded() -> list[str]:
	"""ERP-Germany took every company but the one whose Steuernummer it refuses: the move skipped and listed that one
	only, with a sentence that names the table and not the number, kept its old values in the old column, wrote nothing
	of it, and its filings refuse with the pointer to Identity from Steuerbote 0.16."""
	from steuerbote import identity_upgrade
	from steuerbote.steuerbote import company_identity

	company = old_facts.REFUSED_COMPANY
	problems: list[str] = []
	waiting = identity_upgrade.not_moved()
	_expect(problems, "companies not moved", sorted(waiting), [company])
	sentences = " ".join(waiting.get(company, []))
	if "Tax Registrations" not in sentences or old_facts.REFUSED_TAX_NUMBER in sentences:
		problems.append(f"{company}: sentence of the refusal")
	old = identity_upgrade._record(identity_upgrade.VAT_SETTINGS, company, ("tax_number",)) or {}
	_expect(
		problems, f"{company}: old Steuernummer kept", old.get("tax_number"), old_facts.REFUSED_TAX_NUMBER
	)
	_expect(problems, f"{company}: nothing written", frappe.get_doc("Company", company).tax_registrations, [])
	try:
		company_identity.required_tax_number(company, date(data.YEAR, 3, 31), company_identity.Scope.VAT)
	except frappe.ValidationError as refused:
		if "Identity from Steuerbote 0.16" not in str(refused):
			problems.append(f"{company}: refusal of its filings without the pointer to the waiting identity")
	else:
		problems.append(f"{company}: filings not refused")
	return problems


def founded() -> list[str]:
	company = frappe.get_doc("Company", old_facts.FOUNDED_COMPANY)
	numbers = [
		(row.scope, row.number, row.valid_from)
		for row in company.tax_registrations
		if row.kind == "Tax Number"
	]
	problems: list[str] = []
	_expect(
		problems,
		f"{company.name}: Steuernummer",
		numbers,
		[("All Taxes", old_facts.VAT_TAX_NUMBER, date(data.YEAR, 7, 1))],
	)
	_expect(
		problems,
		f"{company.name}: first day of its tax regime",
		[row.from_date for row in company.tax_regimes],
		[date(data.YEAR, 7, 1)],
	)
	return problems
