"""The way of the company of the seed bei Ist-Versteuerung through the desk, the same as that of the first company under
Soll: its VAT Return Settings with the row Ist of the year under Besteuerung je Jahr, its VAT Return Mapping from
"Vorgaben laden" for Ist, Berechnen of the Voranmeldung, the report UStVA Kennzahlen and the file for Mein ELSTER.

Bei Ist the tax arises in the period in which the Entgelt is received (§ 13 Abs. 1 Nr. 1 Buchst. b UStG, § 20 UStG):
the sale of September, paid in October, is in the Voranmeldung of October with the move of its tax by the payment, and
not in that of September.

The module imports neither pytest nor Playwright, see conftest.py.
"""

import re
from pathlib import Path
from urllib.parse import quote, urlencode
from xml.etree import ElementTree

from steuerbote.tests.e2e import data

# The file for Mein ELSTER of the month; the site gives it a suffix when the file of the first company of the same month
# is attached already under that name.
IMPORT_FILE = re.compile(rf"UStVA_{data.YEAR}_{data.MONTH}[0-9a-f]*\.xml")
KENNZAHLEN_REPORT = "/desk/query-report/UStVA Kennzahlen"
REPORT_RUN = "/api/method/frappe.desk.query_report.run"
KZ_81 = "Steuerpflichtige Umsätze zum Steuersatz von 19 %"


def report_row(desk, text: str):
	"""The row of the report's table that shows the text."""
	return desk.page.locator(".dt-scrollable .dt-row").filter(has_text=text)


def test_the_settings_tax_the_years_as_ist_under_besteuerung_je_jahr(desk, expect):
	desk.open(f"/desk/vat-return-settings/{quote(data.IST_COMPANY)}")
	expect(desk.grid_rows("taxation_years")).to_have_count(len(data.IST_YEARS))
	expect(desk.grid_cells("taxation_years", "year")).to_have_text(data.IST_YEAR_TEXTS)
	expect(desk.grid_cells("taxation_years", "taxation")).to_have_text(["Ist"] * len(data.IST_YEARS))


def test_the_mapping_of_vorgaben_laden_is_for_ist(desk, expect):
	desk.open(f"/desk/vat-return-mapping/{quote(data.IST_COMPANY)}")
	expect(desk.field("taxation")).to_contain_text("Ist")
	for account, kennzahl in data.IST_MAPPED_ACCOUNTS:
		expect(desk.grid_rows("rules").filter(has_text=account)).to_contain_text(kennzahl)


def test_berechnen_reports_the_sale_in_the_month_of_its_payment(desk, expect, ist_records):
	desk.open(f"/desk/vat-return/{ist_records['vat_return']}")
	desk.calculate()
	expect(desk.field("status")).to_contain_text("Bereit")
	expect(desk.field("taxation")).to_contain_text("Ist")
	expect(desk.grid_cells("kennzahlen", "kennzahl")).to_have_text(list(data.IST_KENNZAHLEN))
	expect(desk.grid_cells("kennzahlen", "reported")).to_have_text(list(data.IST_REPORTED))
	expect(desk.grid_cells("receipts", "payment")).to_have_text([data.IST_PAYMENT])
	expect(desk.grid_cells("receipts", "invoice")).to_have_text([data.IST_INVOICE])
	expect(desk.grid_cells("receipts", "expected_transfer")).to_have_text([data.IST_TAX_TEXT])
	expect(desk.grid_cells("receipts", "booked_transfer")).to_have_text([data.IST_TAX_TEXT])


def test_berechnen_reports_nothing_of_the_sale_in_the_month_of_its_invoice(desk, expect, ist_records):
	desk.open(f"/desk/vat-return/{ist_records['invoice_month_return']}")
	desk.calculate()
	expect(desk.field("taxation")).to_contain_text("Ist")
	expect(desk.grid_cells("kennzahlen", "kennzahl")).to_have_text(list(data.IST_INVOICE_MONTH_KENNZAHLEN))
	expect(desk.grid_rows("receipts")).to_have_count(0)


def test_ustva_kennzahlen_shows_the_payment_and_the_invoice_it_pays_behind_kz_81(desk, expect):
	filters = {
		"company": data.IST_COMPANY,
		"year": data.YEAR,
		"rhythm": "monthly",
		"period_index": data.MONTH,
	}
	desk.open(f"{KENNZAHLEN_REPORT}?{urlencode(filters)}")
	kz81 = report_row(desk, KZ_81)
	expect(kz81).to_have_count(1)
	kz81.locator(".dt-tree-node__toggle").click()
	payment = report_row(desk, data.IST_PAYMENT)
	expect(payment).to_have_count(1)
	expect(payment).to_contain_text(data.IST_CUSTOMER)
	expect(payment).to_contain_text(data.IST_INVOICE)


def test_ustva_kennzahlen_shows_no_kz_81_in_the_month_of_the_invoice(desk, expect):
	filters = {
		"company": data.IST_COMPANY,
		"year": data.YEAR,
		"rhythm": "monthly",
		"period_index": data.IST_INVOICE_MONTH,
	}
	with desk.page.expect_response(lambda response: REPORT_RUN in response.url) as answer:
		desk.open(f"{KENNZAHLEN_REPORT}?{urlencode(filters)}")
	assert answer.value.ok
	assert data.IST_PAYMENT not in answer.value.text()
	expect(report_row(desk, KZ_81)).to_have_count(0)


def test_xml_fuer_mein_elster_downloads_the_file_of_the_month_of_the_payment(desk, expect, ist_records):
	desk.open(f"/desk/vat-return/{ist_records['vat_return']}")
	download = desk.download(desk.button("XML für Mein ELSTER").click)
	assert IMPORT_FILE.fullmatch(download.suggested_filename), download.suggested_filename
	expect(desk.page.locator(".attachment-row")).to_contain_text([download.suggested_filename])
	assert kennzahlen_of(Path(download.path())) == data.IST_IMPORT_KENNZAHLEN


def kennzahlen_of(path: Path) -> dict[str, str]:
	"""The Kennzahlen of a file for Mein ELSTER by their element, with the amount as written."""
	root = ElementTree.parse(path).getroot()
	return {
		element.tag.split("}")[-1]: element.text
		for element in root.iter()
		if re.fullmatch(r"(\{[^}]*\})?Kz\d+", element.tag)
	}
