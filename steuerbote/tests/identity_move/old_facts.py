"""Facts the move of the identity must carry, added with the DocTypes of Steuerbote 0.16.3 after its e2e seed:

	bench --site <site> execute steuerbote.tests.identity_move.old_facts.run

It runs on the code of 0.16.3 only, which still has these fields: the company of the income taxes gets VAT Return
Settings with a Steuernummer and a W-IdNr. and, in its Annual Filing Settings, a Steuernummer for Körperschaft- and
Gewerbesteuer at another Finanzamt, so that its Erklärungen go under that one; the company of the Jahresabschluss is a
small business in 2027 and not in 2026; the first company has the Dauerfristverlängerung in 2026 with its
Sondervorauszahlung, as the seed gives it, and none in 2027, and states for both years that it is no small business.
Every number is invented.
"""

import frappe

from steuerbote.tests.e2e import data

VAT_TAX_NUMBER = "123/456/78901"
INCOME_TAX_NUMBER = "181/815/08155"
INCOME_ELSTER_TAX_NUMBER = "9181081508155"
WID_NR = "DE123456788-00001"
SMALL_BUSINESS_YEAR = data.YEAR + 1


def run() -> None:
	income_tax_numbers()
	small_business()
	no_extension_next_year()
	status_of_the_first_company()
	frappe.db.commit()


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


def status_of_the_first_company() -> None:
	"""Each company with rows of the Dauerfristverlängerung, the first and the one of the sent drafts, states its
	Kleinunternehmer status for their years and the year after, so that the move can write their regime; without it,
	they would stay unknown, as the move leaves a year without its status."""
	companies = frappe.get_all(
		"VAT Return Prepayment", filters={"parenttype": "VAT Return Settings"}, pluck="parent", distinct=True
	)
	for company in sorted(set(companies)):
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
