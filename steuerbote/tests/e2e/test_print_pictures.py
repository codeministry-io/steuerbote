"""The printouts of the documents of the seed as a person gets them on paper: Drucken in the print view of each
document prints the PDF of the PDF generator of the site, and the Vorschau der Offenlegung of the Jahresabschluss is
the PDF it attaches. Each PDF goes through the checks of the print proof (printouts.py), with the words of the
preview of the print view as the words of the printout: the title and the number of its document and „Seite n von
N“ on every page, the running foot in the bottom margin, no word broken without a hyphen. Its first page, and the
second where the part that matters is printed there, are the pictures of the printouts, druck-*.png under --output,
named as in docs/bilder, beside the whole PDF as druck-*.pdf. The Dauerfristverlängerung of the seed has no picture:
without a filed Voranmeldung of the year before, its printout holds nothing but zeros. Nor has the Zusammenfassende
Meldung, whose head of the column of the amounts breaks „Bemessungsgrundlagen“ without a hyphen; its printout is
checked all the same.

The module imports neither pytest nor Playwright, see conftest.py.
"""

from pathlib import Path

from steuerbote.tests import printouts
from steuerbote.tests.e2e import data
from steuerbote.tests.e2e import test_annual_accounts as annual_accounts
from steuerbote.tests.e2e import test_annual_vat_return as annual_vat_return
from steuerbote.tests.e2e import test_ebilanz as ebilanz
from steuerbote.tests.e2e import test_income_tax_returns as income_tax
from steuerbote.tests.e2e.pictures import picture_of_page
from steuerbote.tests.e2e.test_print_button import pages_of

OFFENLEGUNG = "Offenlegung"
# As in the print proof: a last page holds at least this many lines.
LAST_PAGE_LINES = 8


def picture_name(picture: str, page: int) -> str:
	"""The file of the picture of a page: the first page under the name of the picture, any other with its number."""
	return f"{picture}.png" if page == 1 else f"{picture}-seite-{page}.png"


def drucken(desk, expect, doctype: str, name: str, title: str) -> tuple[bytes, str]:
	"""Open the print view of the document in its default print format, a format of Steuerbote, and click Drucken:
	the PDF and the HTML of the preview, which holds every word the PDF prints."""
	desk.open(f"/desk/print/{doctype}/{name}")
	preview = desk.page.locator("iframe").filter(visible=True).content_frame.locator("body")
	expect(preview).to_contain_text(title)
	page_html = preview.evaluate("body => body.outerHTML")
	pdf, opened = desk.printed()
	assert opened == [], f"Drucken opened {opened} instead of printing the PDF"
	return pdf, page_html


def pictured(
	printout: tuple[bytes, str], name: str, title: str, screenshots: Path, picture: str, pages=(1,)
) -> None:
	"""Keep the PDF of the document beside its pictures, check it as the print proof checks its printouts and save
	the pictures of its pages."""
	pdf, page_html = printout
	assert pdf.startswith(b"%PDF"), pdf[:200]
	(screenshots / f"{picture}.pdf").write_bytes(pdf)
	printed = pages_of(pdf)
	last = max(pages, default=1)
	assert len(printed) >= last, f"{len(printed)} pages, the pictures show page {last}"
	expected = printouts.Expectations(
		pages=(1, 60),
		on_every_page=(name, title),
		headings=printouts.HEADINGS,
		last_page_lines=LAST_PAGE_LINES,
		words=printouts.words_of(page_html) if page_html else frozenset(),
	)
	assert printouts.check(printed, expected) == []
	for page in pages:
		picture_of_page(pdf, screenshots / picture_name(picture, page), page)


def test_the_voranmeldung_prints_the_kennzahlen_in_the_order_of_the_form(desk, expect, records, screenshots):
	name, title = records["vat_return"], f"Umsatzsteuer-Voranmeldung {data.YEAR}"
	pdf = drucken(desk, expect, "VAT Return", name, title)
	pictured(pdf, name, title, screenshots, "druck-voranmeldung")


def test_the_zusammenfassende_meldung_prints_its_lines_and_the_sums_of_each_art(
	desk, expect, records, screenshots
):
	name, title = records["statement"], "Zusammenfassende Meldung"
	pdf = drucken(desk, expect, "Recapitulative Statement", name, f"{title} {data.MONTH_LABEL}")
	pictured(pdf, name, title, screenshots, "druck-zusammenfassende-meldung", pages=())


def test_the_umsatzsteuererklaerung_prints_the_form_and_the_vorauszahlungssoll(
	desk, expect, base_url, screenshots
):
	name, title = annual_vat_return.seeded_return(desk, base_url), f"Umsatzsteuererklärung {data.YEAR}"
	pdf = drucken(desk, expect, annual_vat_return.DOCTYPE, name, title)
	pictured(pdf, name, title, screenshots, "druck-umsatzsteuererklaerung", pages=(1, 2))


def test_the_koerperschaftsteuererklaerung_prints_the_form_with_its_anlagen(
	desk, expect, base_url, screenshots
):
	doctype = income_tax.CORPORATE
	name, title = income_tax.seeded(desk, base_url, doctype), f"{income_tax.TITLES[doctype]} {data.YEAR}"
	pdf = drucken(desk, expect, doctype, name, title)
	pictured(pdf, name, title, screenshots, "druck-koerperschaftsteuererklaerung", pages=(1, 2))


def test_the_gewerbesteuererklaerung_prints_the_form_and_the_berechnung(desk, expect, base_url, screenshots):
	doctype = income_tax.TRADE
	name, title = income_tax.seeded(desk, base_url, doctype), f"{income_tax.TITLES[doctype]} {data.YEAR}"
	pdf = drucken(desk, expect, doctype, name, title)
	pictured(pdf, name, title, screenshots, "druck-gewerbesteuererklaerung")


def test_the_e_bilanz_prints_the_bilanz_in_kontoform(desk, expect, base_url, screenshots):
	name, title = ebilanz.seeded(desk, base_url), f"E-Bilanz {data.YEAR}"
	pdf = drucken(desk, expect, ebilanz.DOCTYPE, name, title)
	pictured(pdf, name, title, screenshots, "druck-ebilanz")


def test_the_jahresabschluss_prints_the_bilanz_and_the_gewinn_und_verlustrechnung(
	desk, expect, base_url, screenshots
):
	name, title = annual_accounts.seeded(desk, base_url), f"Jahresabschluss zum 31.12.{data.YEAR}"
	pdf = drucken(desk, expect, annual_accounts.DOCTYPE, name, title)
	pictured(pdf, name, title, screenshots, "druck-jahresabschluss")


def test_the_vorschau_der_offenlegung_is_the_pdf_of_what_the_register_shows(desk, base_url, screenshots):
	name = annual_accounts.opened(desk, base_url)
	response = desk.run_doc_method(
		"make_disclosure_preview", desk.menu_item(OFFENLEGUNG, "Vorschau der Offenlegung").click
	)
	assert response.ok, f"make_disclosure_preview answered {response.status}: {response.text()[:2000]}"
	attached = desk.page.request.get(f"{base_url}{response.json()['message']}")
	assert attached.ok, f"{attached.url} answered {attached.status}"
	title = f"Vorschau der Offenlegung 31.12.{data.YEAR}"
	pictured((attached.body(), ""), name, title, screenshots, "druck-vorschau-offenlegung")
