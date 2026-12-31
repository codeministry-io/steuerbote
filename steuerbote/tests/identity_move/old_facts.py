"""Facts the move of the identity must carry, added with the DocTypes of Steuerbote 0.16.3 after its e2e seed:

	bench --site <site> execute steuerbote.tests.identity_move.old_facts.run

It runs on the code of 0.16.3 only, which still has these fields: the company of the income taxes gets VAT Return
Settings with a Steuernummer and a W-IdNr. and, in its Annual Filing Settings, a Steuernummer for Körperschaft- and
Gewerbesteuer at another Finanzamt, so that its Erklärungen go under that one; the company of the Jahresabschluss is a
small business in 2027 and not in 2026; the first company has the Dauerfristverlängerung in 2026 with its
Sondervorauszahlung, as the seed gives it, and none in 2027. The shareholder of the company of the income taxes gets a
Steuernummer and an Identifikationsnummer, its Betriebsstätte a Hebenummer. Three companies come with it: one that
filed only Voranmeldungen and never stated its Kleinunternehmer status, with a draft for the first quarter (its regime
stays unknown after the move, and compare.py expects the draft to say so), one
founded on 1 July of the year that files monthly from July, where a change of the filing period may start, with the
Dauerfristverlängerung and a draft Voranmeldung for July, and a holding whose VAT Return Settings name only the Bundesland and whose Annual Filing Settings hold its
Steuernummer for Körperschaft- and Gewerbesteuer, with a draft KSt 1 of the year. The company founded on 1 July has
that day as its date of establishment, so its Steuernummer and its regime start then after the move. Every company with VAT Return Settings but the first of these three
states its status for the year and the next. One more company holds a Steuernummer that ERP-Germany refuses on saving
the company (district 000, written past the checks of 0.16.3), so that the move skips it, lists it and keeps its old
values. A change of the tax office cannot be expressed in 0.16.3, which held one Steuernummer per kind without validity.
The holding is taxed by received consideration in the next year, and so is the
company without a status: 0.16.3 has no table for it, so taxation_years() makes the one that a Steuerbote with
Ist-Versteuerung per year held. Every number is invented.
"""

import frappe

from steuerbote.tests import income_tax
from steuerbote.tests.e2e import data, seed
from steuerbote.tests.helpers import ensure_fiscal_year, make_company, make_mapping, make_settings

VAT_TAX_NUMBER = "123/456/78901"
INCOME_TAX_NUMBER = "181/815/08155"
INCOME_ELSTER_TAX_NUMBER = "9181081508155"
WID_NR = "DE123456788-00001"
SMALL_BUSINESS_YEAR = data.YEAR + 1
SHAREHOLDER_TAX_NUMBER = "123/456/78903"
SHAREHOLDER_IDNR = "11234567890"
HEBENUMMER = "4711"
NO_STATUS_COMPANY = "Steuerbote E2E Ohne Status GmbH"
REFUSED_COMPANY = "Steuerbote E2E Abgelehnt GmbH"
# District 000 is no district (ERP-Germany, erp_germany.tax_ids.formal_problems); invented.
REFUSED_TAX_NUMBER = "123/000/78901"
REFUSED_ELSTER_TAX_NUMBER = "9123000078901"
FOUNDED_COMPANY = "Steuerbote E2E Gründung GmbH"
HOLDING_ESTABLISHED = "2019-03-01"
FOUNDED_ON = f"{data.YEAR}-07-01"
HOLDING_COMPANY = "Steuerbote E2E Holding GmbH"
TAXATION_YEAR = "VAT Return Taxation Year"
IST_YEAR = data.YEAR + 1


def run() -> None:
	income_tax_numbers()
	shareholder_numbers()
	small_business()
	no_extension_next_year()
	without_status()
	founded_in_the_year()
	holding()
	refused_by_erp_germany()
	status_of_the_companies()
	taxation_years()
	frappe.db.commit()


def taxation_years() -> None:
	"""The table VAT Return Taxation Year as a Steuerbote with the taxation per year in its VAT Return Settings held it,
	without its DocType, as Frappe leaves it when the DocType goes: the next year bei Ist for a company that states its
	Kleinunternehmer status and for the one that does not."""
	frappe.db.sql_ddl(
		f"create table if not exists `tab{TAXATION_YEAR}` (name varchar(140) primary key, parent varchar(140), "
		"parenttype varchar(140), parentfield varchar(140), idx int, year int, taxation varchar(140))"
	)
	table = frappe.qb.DocType(TAXATION_YEAR)
	frappe.qb.from_(table).delete().run()
	for company in (HOLDING_COMPANY, NO_STATUS_COMPANY):
		frappe.qb.into(table).columns(
			"name", "parent", "parenttype", "parentfield", "idx", "year", "taxation"
		).insert(company, company, "VAT Return Settings", "taxation_years", 1, IST_YEAR, "Ist").run()


def shareholder_numbers() -> None:
	settings = frappe.get_doc("Annual Filing Settings", data.INCOME_TAX_COMPANY)
	shareholder = settings.shareholders[0]
	shareholder.tax_number_state = "Bayern"
	shareholder.tax_number = SHAREHOLDER_TAX_NUMBER
	shareholder.idnr = SHAREHOLDER_IDNR
	settings.establishments[0].hebenummer = HEBENUMMER
	settings.save(ignore_permissions=True)


def refused_by_erp_germany() -> None:
	make_company(REFUSED_COMPANY, "STE2A")
	if not frappe.db.exists("VAT Return Settings", REFUSED_COMPANY):
		make_settings(REFUSED_COMPANY, [(data.YEAR, "quarterly", 1)])
	frappe.db.set_value(
		"VAT Return Settings",
		REFUSED_COMPANY,
		{"tax_number": REFUSED_TAX_NUMBER, "elster_tax_number": REFUSED_ELSTER_TAX_NUMBER},
		update_modified=False,
	)


def without_status() -> None:
	make_company(NO_STATUS_COMPANY, "STE2O")
	if not frappe.db.exists("VAT Return Settings", NO_STATUS_COMPANY):
		make_settings(NO_STATUS_COMPANY, [(data.YEAR, "quarterly", 1)])
	ensure_fiscal_year(NO_STATUS_COMPANY, f"{data.YEAR}-01-01")
	if not frappe.db.exists("VAT Return Mapping", {"company": NO_STATUS_COMPANY}):
		make_mapping(NO_STATUS_COMPANY)
	if not frappe.db.exists("VAT Return", {"company": NO_STATUS_COMPANY}):
		frappe.get_doc(
			{
				"doctype": "VAT Return",
				"company": NO_STATUS_COMPANY,
				"year": data.YEAR,
				"rhythm": "quarterly",
				"period_index": 1,
			}
		).insert(ignore_permissions=True)


def founded_in_the_year() -> None:
	make_company(FOUNDED_COMPANY, "STE2F")
	frappe.db.set_value("Company", FOUNDED_COMPANY, "date_of_establishment", FOUNDED_ON)
	if not frappe.db.exists("VAT Return Settings", FOUNDED_COMPANY):
		make_settings(FOUNDED_COMPANY, [(data.YEAR, "monthly", 7)], [(data.YEAR, True, "0.00")])
	if not frappe.db.exists("VAT Return", {"company": FOUNDED_COMPANY}):
		frappe.get_doc(
			{
				"doctype": "VAT Return",
				"company": FOUNDED_COMPANY,
				"year": data.YEAR,
				"rhythm": "monthly",
				"period_index": 7,
			}
		).insert(ignore_permissions=True)


def holding() -> None:
	make_company(HOLDING_COMPANY, "STE2H")
	frappe.db.set_value("Company", HOLDING_COMPANY, "date_of_establishment", HOLDING_ESTABLISHED)
	if not frappe.db.exists("VAT Return Settings", HOLDING_COMPANY):
		frappe.get_doc(
			{"doctype": "VAT Return Settings", "company": HOLDING_COMPANY, "state": "Bayern"}
		).insert(ignore_permissions=True, ignore_mandatory=True)
	if not frappe.db.exists("Annual Filing Settings", HOLDING_COMPANY):
		frappe.get_doc(
			{
				"doctype": "Annual Filing Settings",
				"company": HOLDING_COMPANY,
				**seed.INCOME_TAX_SETTINGS,
				"income_tax_number": INCOME_TAX_NUMBER,
			}
		).insert(ignore_permissions=True)
	income_tax.make_accounts(HOLDING_COMPANY, seed.INCOME_TAX_ACCOUNTS)
	ensure_fiscal_year(HOLDING_COMPANY, f"{data.YEAR}-01-01")
	if not frappe.db.exists("Income Tax Mapping", {"company": HOLDING_COMPANY}):
		income_tax.make_income_tax_mapping(HOLDING_COMPANY)
	if not frappe.db.exists("Corporate Income Tax Return", {"company": HOLDING_COMPANY}):
		frappe.get_doc(
			{"doctype": "Corporate Income Tax Return", "company": HOLDING_COMPANY, "year": data.YEAR}
		).insert(ignore_permissions=True)


def income_tax_numbers() -> None:
	company = data.INCOME_TAX_COMPANY
	if not frappe.db.exists("VAT Return Settings", company):
		frappe.get_doc(
			{
				"doctype": "VAT Return Settings",
				"company": company,
				"state": "Bayern",
				"tax_number": VAT_TAX_NUMBER,
				"tax_office": "Finanzamt Musterstadt",
				"wid_nr": WID_NR,
				"period_rules": [{"year": data.YEAR, "rhythm": "quarterly", "valid_from_month": 1}],
				"street": "Musterstraße 1",
				"postal_code": "12345",
				"city": "Musterstadt",
			}
		).insert(ignore_permissions=True)
	settings = frappe.get_doc("Annual Filing Settings", company)
	settings.income_tax_number = INCOME_TAX_NUMBER
	settings.save(ignore_permissions=True)
	if settings.elster_income_tax_number != INCOME_ELSTER_TAX_NUMBER:
		raise AssertionError("the Steuernummer for KSt and GewSt did not convert as expected")


def small_business() -> None:
	settings = frappe.get_doc("Annual Filing Settings", data.ACCOUNTS_COMPANY)
	for year, flag in ((data.YEAR, 0), (SMALL_BUSINESS_YEAR, 1)):
		row = next((row for row in settings.years if row.year == year), None) or settings.append(
			"years", {"year": year}
		)
		row.kleinunternehmer = flag
	settings.save(ignore_permissions=True)


def no_extension_next_year() -> None:
	settings = frappe.get_doc("VAT Return Settings", data.COMPANY)
	if not any(row.year == data.YEAR + 1 for row in settings.prepayments):
		settings.append("prepayments", {"year": data.YEAR + 1, "dauerfristverlaengerung": 0})
	settings.save(ignore_permissions=True)


def status_of_the_companies() -> None:
	"""Each company with VAT Return Settings but the one without status states its Kleinunternehmer status for the
	years of its Dauerfristverlängerung, the year and the next, so that the move can write their regime; without it,
	they stay unknown, as the move leaves a year without its status."""
	companies = frappe.get_all("VAT Return Settings", pluck="name")
	for company in sorted(set(companies) - {NO_STATUS_COMPANY}):
		years = frappe.get_all(
			"VAT Return Prepayment",
			filters={"parenttype": "VAT Return Settings", "parent": company},
			pluck="year",
		)
		if frappe.db.exists("Annual Filing Settings", company):
			settings = frappe.get_doc("Annual Filing Settings", company)
		else:
			settings = frappe.get_doc(
				{"doctype": "Annual Filing Settings", "company": company, "legal_form": "GmbH"}
			)
		for year in sorted({int(year) for year in years} | {data.YEAR, data.YEAR + 1}):
			if not any(row.year == year for row in settings.years):
				settings.append("years", {"year": year, "kleinunternehmer": 0})
		settings.save(ignore_permissions=True)
