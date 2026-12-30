"""Berechnen, USt-IdNrn. prüfen, the CSV file for Mein ELSTER, overrides, the Berichtigung and the filing marks of
the Zusammenfassende Meldung, against invoices and payments written as ERPNext keeps them.

The confirmation runs through the real core of steuerbote.vatid; FakeBzst stands in for the transport and
answers as the eVatR API of the BZSt does, so no test reaches the network.
"""

import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, getdate, today
from frappe.utils.data import convert_utc_to_system_timezone

from steuerbote import zm_sources
from steuerbote.patches import mark_the_bases_of_earlier_overrides_unknown as unknown_bases
from steuerbote.steuerbote.doctype.recapitulative_statement import recapitulative_statement as controller
from steuerbote.steuerbote.doctype.recapitulative_statement.recapitulative_statement import run_confirmation
from steuerbote.steuerbote.doctype.vat_id_confirmation import confirming
from steuerbote.tests.helpers import (
	cancel_voucher,
	make_account,
	make_company,
	make_customer,
	make_mapping,
	make_settings,
	make_user,
	post_payment_entry,
	post_sales_invoice,
)
from steuerbote.vatid.exemption import consequence
from steuerbote.vatid.tests.fakes import BZST_ID, START, FakeBzst, FakeClock, bzst
from steuerbote.zm.lines import INVALID_ADVICE

# The companies, their accounts, customers and vouchers are made by the tests themselves.
IGNORE_TEST_RECORD_DEPENDENCIES = [
	"Account",
	"Address",
	"Company",
	"Customer",
	"DocType",
	"User",
	"VAT ID Confirmation",
]

DOCTYPE = "Recapitulative Statement"
# Files the ZM monthly from January 2026, the sonstige Leistungen in their own month, with a holiday list
# that has the Pfingstmontag.
COMPANY = "Steuerbote Test Zusammenfassende Meldung GmbH"
# Files the ZM quarterly from January 2026 and delivers for 60,000 euros in January.
QUARTERLY_COMPANY = "Steuerbote Test ZM Schwelle GmbH"
# Files like COMPANY and confirms the USt-IdNrn. of its customers, which are kept per company.
CONFIRMING_COMPANY = "Steuerbote Test USt-IdNr.-Prüfung GmbH"
# The example numbers of the OpenAPI document of the eVatR API and an invented French number.
OWN_VAT_ID = "DE123456788"
AUSTRIAN = "ATU12345678"
FRENCH = "FR12345678901"
ALPEN = "Alpen Handel GmbH (ZM)"
PARIS = "Paris Services SA (ZM)"
# May read nothing of the Zusammenfassende Meldung, let alone change it.
SALES_USER = "steuerbote-zm-vertrieb@example.com"
# The form of TransferTicketSType in headerbasis_datentypen.xsd, invented.
TICKET = "ab123cdefghijkmnopqrstuvwxyz0123"
HEADER = b"#v3.0\n#ve3.2.1\nUmsatzsteuer-Identifikationsnummer (USt-IdNr.),Summe (Euro),Art der Leistung\n"
VOUCHER_KEYS = ("voucher_type", "voucher_no", "customer", "party", "vat_id", "kennzahl", "art", "amount")

# SKR03: intra-community deliveries, their Skonti, Dreiecksgeschäfte, EU services, receivables and a bank.
ACCOUNTS = {
	"8125": ("Steuerfreie innergemeinschaftliche Lieferungen", "Income"),
	"8743": ("Gewährte Skonti innergemeinschaftliche Lieferungen", "Income"),
	"8130": ("Lieferungen des ersten Abnehmers bei Dreiecksgeschäften", "Income"),
	"8336": ("Erlöse sonstige Leistungen EU", "Income"),
	"1400": ("Forderungen aus Lieferungen und Leistungen", "Asset"),
	"1200": ("Bank", "Asset"),
}


def money(value) -> Decimal:
	return Decimal(str(value)).quantize(Decimal("0.01"))


def contents(url: str) -> bytes:
	return Path(frappe.get_doc("File", {"file_url": url}).get_full_path()).read_bytes()


def answer(status: str = "evatr-0000", http: int = 200, **fields):
	return bzst(status, http, **fields)


class TestRecapitulativeStatement(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.account = cls.make_monthly_company(COMPANY, "STZM")
		cls.confirming_account = cls.make_monthly_company(CONFIRMING_COMPANY, "STZP")
		holidays = frappe.get_doc(
			{
				"doctype": "Holiday List",
				"holiday_list_name": "Steuerbote Test Feiertage 2026",
				"from_date": "2026-01-01",
				"to_date": "2026-12-31",
				"holidays": [{"holiday_date": "2026-05-25", "description": "Pfingstmontag"}],
			}
		).insert(ignore_permissions=True)
		frappe.db.set_value("Company", COMPANY, "default_holiday_list", holidays.name)
		cls.alpen_address = make_customer(ALPEN, "Austria", AUSTRIAN, city="Wien")
		cls.paris_address = make_customer(PARIS, "France", FRENCH, city="Paris", primary=False)
		for month in (3, 4, 7, 8):
			cls.post_month(COMPANY, "STZM", cls.account, month)
		for month in (5, 6):
			cls.post_month(CONFIRMING_COMPANY, "STZP", cls.confirming_account, month)

		make_company(QUARTERLY_COMPANY, "STZQ")
		quarterly = {
			number: make_account(QUARTERLY_COMPANY, number, name, root_type)
			for number, (name, root_type) in ACCOUNTS.items()
		}
		make_settings(
			QUARTERLY_COMPANY,
			[(2026, "monthly", 1)],
			vat_id=OWN_VAT_ID,
			zm_rules=[{"year": 2026, "valid_from_month": 1, "rhythm": "quarterly"}],
		)
		make_mapping(QUARTERLY_COMPANY)
		post_sales_invoice(
			QUARTERLY_COMPANY,
			"SINV-STZQ-01-1",
			ALPEN,
			"2026-01-15",
			[(quarterly["1400"], 60000, 0), (quarterly["8125"], 0, 60000)],
		)

	@classmethod
	def make_monthly_company(cls, company: str, abbr: str) -> dict[str, str]:
		"""A company that files the ZM monthly from January 2026, the sonstige Leistungen in their own month."""
		make_company(company, abbr)
		account = {
			number: make_account(company, number, name, root_type)
			for number, (name, root_type) in ACCOUNTS.items()
		}
		make_settings(
			company,
			[(2026, "monthly", 1)],
			vat_id=OWN_VAT_ID,
			zm_rules=[{"year": 2026, "valid_from_month": 1, "rhythm": "monthly", "services_monthly": 1}],
		)
		make_mapping(company)
		return account

	@classmethod
	def post_month(cls, company: str, abbr: str, account: dict[str, str], month: int) -> None:
		"""An intra-community delivery to Alpen paid with a Skonto of 200 euros and a service to Paris."""
		a = account
		day = f"2026-{month:02d}-10"
		invoice = post_sales_invoice(
			company,
			f"SINV-{abbr}-{month:02d}-1",
			ALPEN,
			day,
			[(a["1400"], 10000, 0), (a["8125"], 0, 10000)],
			customer_address=cls.alpen_address,
		)
		post_sales_invoice(
			company,
			f"SINV-{abbr}-{month:02d}-2",
			PARIS,
			day,
			[(a["1400"], 3000, 0), (a["8336"], 0, 3000)],
			customer_address=cls.paris_address,
		)
		post_payment_entry(
			company,
			f"PE-{abbr}-{month:02d}-1",
			ALPEN,
			f"2026-{month:02d}-20",
			[invoice],
			[(a["1200"], 9800, 0), (a["8743"], 200, 0), (a["1400"], 0, 10000)],
		)

	def statement(self, index: int, company: str = COMPANY, kind: str = "month", **fields):
		return frappe.get_doc(
			{
				"doctype": DOCTYPE,
				"company": company,
				"year": 2026,
				"period_kind": kind,
				"period_index": index,
				**fields,
			}
		).insert()

	def calculated(self, index: int, **fields):
		doc = self.statement(index, **fields)
		doc.calculate()
		doc.reload()
		return doc

	def line(self, doc, vat_id: str):
		return next(row for row in doc.lines if row.vat_id == vat_id)

	def rows_of(self, doc, table: str) -> list[dict]:
		"""The values of the rows of a table, without the fields Frappe sets on every save."""
		return [row.as_dict(no_default_fields=True, no_child_table_fields=True) for row in doc.get(table)]

	def roll_back_afterwards(self) -> None:
		"""Undo what the test files, so that its Meldezeitraum stays open for the tests after it."""
		frappe.db.savepoint("recapitulative_statement_test")
		self.addCleanup(frappe.db.rollback, save_point="recapitulative_statement_test")

	def confirm(self, doc, service: FakeBzst):
		"""USt-IdNrn. prüfen, with the job run at once against the fake transport."""
		with patch("frappe.enqueue") as enqueue:
			numbers = doc.confirm_vat_ids()
		(call,) = enqueue.call_args_list
		with (
			patch.object(controller, "UrllibFetch", lambda: service),
			patch.object(controller, "_clock", FakeClock()),
			patch("frappe.db.commit") as commit,
			patch("frappe.publish_realtime") as publish,
		):
			run_confirmation(name=call.kwargs["name"])
		doc.reload()
		return numbers, call, commit, publish

	def test_a_line_names_its_customer_as_it_is_called_now(self):
		"""The line and its vouchers name the customer with its name and its ID, and a customer renamed after
		Berechnen reads with its new name once the statement is saved, without Berechnen; the stored text of a voucher
		never names a partner that no longer reads so."""
		self.roll_back_afterwards()
		doc = self.calculated(3)
		frappe.db.set_value("Customer", ALPEN, "customer_name", "Alpen Handel und Söhne GmbH")
		doc.save()
		doc.reload()
		label = f"Alpen Handel und Söhne GmbH ({ALPEN})"
		self.assertEqual(self.line(doc, AUSTRIAN).party, label)
		self.assertEqual({row.party for row in doc.vouchers if row.customer == ALPEN}, {label})

	def test_berechnen_makes_a_line_per_vat_id_and_art_from_two_invoices_and_a_skonto_payment(self):
		doc = self.calculated(3)
		self.assertEqual(
			(doc.period_label, doc.quart, str(doc.from_date), str(doc.to_date), str(doc.deadline)),
			("März 2026", 23, "2026-03-01", "2026-03-31", "2026-04-27"),
		)
		self.assertEqual(
			[
				(row.vat_id, row.art, row.party, money(row.amount), money(row.reported), row.in_file)
				for row in doc.lines
			],
			[
				(AUSTRIAN, "L", ALPEN, money(9800), money(9800), 1),
				(FRENCH, "S", PARIS, money(3000), money(3000), 1),
			],
		)
		self.assertEqual(
			[
				(row.voucher_type, row.voucher_no, row.kennzahl, money(row.amount), row.vat_id, row.customer)
				for row in doc.vouchers
			],
			[
				("Sales Invoice", "SINV-STZM-03-1", "41", money(10000), AUSTRIAN, ALPEN),
				("Payment Entry", "PE-STZM-03-1", "41", money(-200), AUSTRIAN, ALPEN),
				("Sales Invoice", "SINV-STZM-03-2", "21", money(3000), FRENCH, PARIS),
			],
		)
		self.assertEqual(
			(money(doc.total_l), money(doc.total_d), money(doc.total_s)), (money(9800), money(0), money(3000))
		)
		self.assertEqual(
			[
				(
					row.art,
					row.kennzahl,
					money(row.ledger),
					money(row.statement),
					row.balanced,
					row.filed_known,
				)
				for row in doc.reconciliation
			],
			[
				("L", "41", money(9800), money(9800), 1, 0),
				("D", "42", money(0), money(0), 1, 0),
				("S", "21", money(3000), money(3000), 1, 0),
			],
		)
		self.assertEqual((doc.status, doc.ready), ("Berechnet", 0))
		self.assertEqual(
			[(row.severity, row.code, row.party) for row in doc.hints],
			[
				("Fehler", "ZM-USTID-UNBESTAETIGT", ALPEN),
				("Fehler", "ZM-USTID-UNBESTAETIGT", PARIS),
				("Hinweis", "ZM-ABWEICHUNG-VORPERIODE", ""),
				("Hinweis", "ZM-ABWEICHUNG-VORPERIODE", ""),
			],
		)
		self.assertEqual(
			[
				(row.vat_id, row.art, money(row.current), money(row.previous), row.flagged)
				for row in doc.comparison
			],
			[(AUSTRIAN, "L", money(9800), money(0), 1), (FRENCH, "S", money(3000), money(0), 1)],
		)

	def test_sonstige_leistungen_compare_with_the_last_zm_that_reports_them(self):
		"""Without „sonstige Leistungen monatlich“ the ZM for June holds the sonstige Leistungen of April to June,
		which compare with those of January to March in the ZM for March, and the ZM for July holds and compares
		none (§ 18a Absatz 2 Satz 2 UStG)."""
		company = "Steuerbote Test ZM Quartalsleistungen GmbH"
		make_company(company, "STZL")
		a = {
			number: make_account(company, number, name, root_type)
			for number, (name, root_type) in ACCOUNTS.items()
		}
		make_settings(
			company,
			[(2026, "monthly", 1)],
			vat_id=OWN_VAT_ID,
			zm_rules=[{"year": 2026, "valid_from_month": 1, "rhythm": "monthly"}],
		)
		make_mapping(company)
		for number in (2, 5):
			post_sales_invoice(
				company,
				f"SINV-STZL-{number:02d}-1",
				PARIS,
				f"2026-{number:02d}-12",
				[(a["1400"], 3000, 0), (a["8336"], 0, 3000)],
				customer_address=self.paris_address,
			)
		for number in (6, 7):
			post_sales_invoice(
				company,
				f"SINV-STZL-{number:02d}-2",
				ALPEN,
				f"2026-{number:02d}-03",
				[(a["1400"], 1000, 0), (a["8125"], 0, 1000)],
				customer_address=self.alpen_address,
			)
		june = self.calculated(6, company=company)
		self.assertEqual(
			[
				(row.vat_id, row.art, money(row.current), money(row.previous), row.flagged)
				for row in june.comparison
			],
			[(AUSTRIAN, "L", money(1000), money(0), 1), (FRENCH, "S", money(3000), money(3000), 0)],
		)
		(hint,) = (row.text for row in june.hints if row.code == "ZM-ABWEICHUNG-VORPERIODE")
		self.assertIn(f"Die Zeile {AUSTRIAN} (L) liegt mit", hint)
		self.assertIn("der Vorperiode Mai 2026", hint)
		july = self.calculated(7, company=company)
		self.assertEqual(
			[
				(row.vat_id, row.art, money(row.current), money(row.previous), row.flagged)
				for row in july.comparison
			],
			[(AUSTRIAN, "L", money(1000), money(1000), 0)],
		)
		self.assertNotIn("ZM-ABWEICHUNG-VORPERIODE", [row.code for row in july.hints])

	def test_the_file_and_the_filing_wait_for_berechnen_after_the_ledger_changed(self):
		"""Berechnen reads the ledger once, and an invoice posted afterwards is in no line until it runs again, so
		the file and the filing read the ledger of the months anew and name the voucher."""
		a = self.account
		post_sales_invoice(
			COMPANY, "SINV-STZM-10-1", ALPEN, "2026-10-05", [(a["1400"], 4000, 0), (a["8125"], 0, 4000)]
		)
		doc = self.calculated(10, remarks="Die USt-IdNr. ist am Liefertag bestätigt worden.")
		post_sales_invoice(
			COMPANY, "SINV-STZM-10-2", ALPEN, "2026-10-20", [(a["1400"], 1500, 0), (a["8125"], 0, 1500)]
		)
		attempts = {
			"CSV für Mein ELSTER": doc.make_csv_file,
			"In Mein ELSTER abgegeben": lambda: doc.mark_filed_outside(filed_via="mein_elster"),
		}
		for button, attempt in attempts.items():
			with (
				self.subTest(button=button),
				self.assertRaisesRegex(
					frappe.ValidationError, "Beleg SINV-STZM-10-2 geht laut Hauptbuch mit .* in Kz 41 ein"
				),
			):
				attempt()
			doc.reload()
		self.assertEqual(doc.docstatus, 0)
		doc.calculate()
		doc.reload()
		self.assertEqual(contents(doc.make_csv_file()), HEADER + b"ATU12345678,5500,L")
		doc.mark_filed_outside(filed_via="mein_elster")
		self.assertEqual(frappe.db.get_value(DOCTYPE, doc.name, "status"), "Abgegeben")

	def test_the_lines_agree_with_the_voranmeldung_and_go_into_the_csv_file(self):
		vat_return = frappe.get_doc(
			{
				"doctype": "VAT Return",
				"company": COMPANY,
				"year": 2026,
				"rhythm": "monthly",
				"period_index": 4,
			}
		).insert()
		vat_return.calculate()
		vat_return.reload()
		vat_return.mark_filed_outside("In Mein ELSTER abgegeben")
		doc = self.calculated(4)
		self.assertEqual(doc.deadline, date(2026, 5, 26))
		self.assertEqual(
			[(row.art, money(row.reported), money(row.filed), row.filed_known) for row in doc.reconciliation],
			[
				("L", money(9800), money(9800), 1),
				("D", money(0), money(0), 1),
				("S", money(3000), money(3000), 1),
			],
		)
		self.assertNotIn("ZM-ABGLEICH-VORANMELDUNG", [row.code for row in doc.hints])
		self.assertNotIn("ZM-ABWEICHUNG-VORPERIODE", [row.code for row in doc.hints])
		with self.assertRaisesRegex(frappe.ValidationError, "The statement is not ready"):
			doc.make_csv_file()
		doc.remarks = "Beide USt-IdNrn. sind am 1. April 2026 qualifiziert bestätigt worden."
		doc.save()
		url = doc.make_csv_file()
		file = frappe.get_doc("File", {"file_url": url, "attached_to_name": doc.name})
		self.assertEqual(
			(file.attached_to_doctype, file.is_private, file.file_name), (DOCTYPE, 1, "ZM-2026-04.csv")
		)
		self.assertEqual(contents(url), HEADER + b"ATU12345678,9800,L\nFR12345678901,3000,S")
		self.assertEqual(doc.make_csv_file(), url)

	def test_ust_idnrn_pruefen_asks_the_bzst_and_keeps_every_answer(self):
		doc = self.calculated(5, company=CONFIRMING_COMPANY)
		qualified = {"ergFirmenname": "A", "ergStrasse": "A", "ergPlz": "A", "ergOrt": "A"}
		service = FakeBzst(
			{
				AUSTRIAN: [answer(), answer(**qualified)],
				FRENCH: [answer(), answer(**{**qualified, "ergStrasse": "D"})],
			}
		)
		numbers, call, commit, publish = self.confirm(doc, service)
		self.assertEqual(numbers, 2)
		self.assertEqual(call.args, (controller.CONFIRMATION_JOB,))
		self.assertEqual(
			{key: call.kwargs[key] for key in ("queue", "job_id", "enqueue_after_commit", "name")},
			{
				"queue": "long",
				"job_id": f"steuerbote:ustid:{doc.name}",
				"enqueue_after_commit": True,
				"name": doc.name,
			},
		)
		self.assertEqual(commit.call_count, 2)
		self.assertEqual(
			[
				(
					query["anfragendeUstid"],
					query["angefragteUstid"],
					query.get("firmenname"),
					query.get("ort"),
				)
				for query in service.requests
			],
			[
				(OWN_VAT_ID, AUSTRIAN, None, None),
				(OWN_VAT_ID, AUSTRIAN, ALPEN, "Wien"),
				(OWN_VAT_ID, FRENCH, None, None),
				(OWN_VAT_ID, FRENCH, PARIS, "Paris"),
			],
		)
		self.assertEqual((doc.status, doc.ready, doc.confirmation_in_progress), ("Bereit", 1, 0))
		self.assertNotIn("ZM-USTID-UNBESTAETIGT", [row.code for row in doc.hints])
		records = frappe.get_all(
			"VAT ID Confirmation",
			filters={"recapitulative_statement": doc.name},
			fields=[
				"name",
				"requested",
				"requester",
				"qualified",
				"previous",
				"result",
				"street_match",
				"requested_at",
			],
			order_by="creation asc",
		)
		self.assertEqual(
			[(record.requested, record.requester, record.qualified, record.result) for record in records],
			[
				(AUSTRIAN, OWN_VAT_ID, 0, "valid"),
				(AUSTRIAN, OWN_VAT_ID, 1, "valid"),
				(FRENCH, OWN_VAT_ID, 0, "valid"),
				(FRENCH, OWN_VAT_ID, 1, "valid"),
			],
		)
		self.assertEqual((records[1].previous, records[3].previous), (records[0].name, records[2].name))
		self.assertEqual(records[3].street_match, "D")
		self.assertEqual(records[0].requested_at, convert_utc_to_system_timezone(START).replace(tzinfo=None))
		self.assertEqual(
			[
				(
					row.vat_id,
					row.confirmation,
					row.confirmation_outcome,
					row.confirmation_service,
					row.consultation_id,
				)
				for row in doc.lines
			],
			[
				(AUSTRIAN, records[1].name, "valid", "bzst", BZST_ID),
				(FRENCH, records[3].name, "valid", "bzst", BZST_ID),
			],
		)
		self.assertEqual(doc.lines[0].confirmation_date, getdate(records[1].requested_at))
		answer_file = frappe.get_doc(
			"File", {"attached_to_doctype": "VAT ID Confirmation", "attached_to_name": records[0].name}
		)
		self.assertEqual((answer_file.is_private, answer_file.file_name), (1, f"{records[0].name}-bzst.json"))
		self.assertEqual(json.loads(contents(answer_file.file_url))["status"], "evatr-0000")
		(event,) = (call for call in publish.call_args_list if call.args[0] == confirming.CONFIRMATION_EVENT)
		self.assertEqual(event.args[0], confirming.CONFIRMATION_EVENT)
		self.assertEqual(
			event.args[1],
			{"document_type": DOCTYPE, "document": doc.name, "confirmed": 2, "failed": [], "error": None},
		)

	def test_an_invalid_number_holds_the_statement_until_its_line_is_overridden_with_a_reason(self):
		doc = self.calculated(6, company=CONFIRMING_COMPANY)
		service = FakeBzst(
			{
				AUSTRIAN: [answer(), answer(ergFirmenname="A", ergStrasse="A", ergPlz="A", ergOrt="A")],
				FRENCH: [answer("evatr-2001", 404)],
			}
		)
		self.confirm(doc, service)
		self.assertEqual((doc.status, self.line(doc, FRENCH).blocked), ("Berechnet", 1))
		self.assertEqual(self.line(doc, FRENCH).confirmation_outcome, "invalid")
		self.assertIn(
			("Fehler", "ZM-USTID-UNGUELTIG", PARIS),
			[(row.severity, row.code, row.party) for row in doc.hints],
		)
		self.line(doc, FRENCH).override = 3000
		with self.assertRaisesRegex(frappe.ValidationError, "needs a Begründung"):
			doc.save()
		doc.reload()
		row = self.line(doc, FRENCH)
		row.override = 3000
		row.override_reason = "Die Nummer war am Leistungstag laut Bestätigung vom 2. Juni 2026 gültig."
		doc.save()
		doc.reload()
		self.assertEqual((doc.status, doc.ready), ("Bereit", 1))
		self.assertEqual(
			(self.line(doc, FRENCH).blocked, money(self.line(doc, FRENCH).reported)), (0, money(3000))
		)
		doc.calculate()
		doc.reload()
		self.assertEqual(
			(doc.status, self.line(doc, FRENCH).override_reason),
			("Bereit", "Die Nummer war am Leistungstag laut Bestätigung vom 2. Juni 2026 gültig."),
		)

	def test_a_credit_note_reduces_the_line_of_its_customer(self):
		"""A credit note is a Sales Invoice with is_return that ERPNext posts against the income of the invoice it
		returns: its share of Kz 41 is negative and reduces the line of the customer in its Meldezeitraum (§ 18a
		Absatz 7 Satz 2 with § 17 UStG)."""
		a = self.confirming_account
		invoice = post_sales_invoice(
			CONFIRMING_COMPANY,
			"SINV-STZP-09-1",
			ALPEN,
			"2026-09-03",
			[(a["1400"], 5000, 0), (a["8125"], 0, 5000)],
			customer_address=self.alpen_address,
		)
		post_sales_invoice(
			CONFIRMING_COMPANY,
			"SINV-STZP-09-2",
			ALPEN,
			"2026-09-21",
			[(a["8125"], 1200, 0), (a["1400"], 0, 1200)],
			customer_address=self.alpen_address,
			is_return=1,
			return_against=invoice,
		)
		doc = self.calculated(9, company=CONFIRMING_COMPANY)
		self.assertEqual(
			[(row.voucher_no, row.kennzahl, money(row.amount), row.vat_id) for row in doc.vouchers],
			[
				("SINV-STZP-09-1", "41", money(5000), AUSTRIAN),
				("SINV-STZP-09-2", "41", money(-1200), AUSTRIAN),
			],
		)
		self.assertEqual(
			[(row.vat_id, row.art, money(row.amount), money(row.reported)) for row in doc.lines],
			[(AUSTRIAN, "L", money(3800), money(3800))],
		)

	def test_a_cancellation_after_the_filing_lands_where_the_settings_say_with_the_immutable_ledger(self):
		"""With „Unveränderliches Hauptbuch aktivieren“ ERPNext posts the reversal of a cancelled invoice on the day
		of the cancellation; the ZM counts it on the day of the invoice, entered when it was cancelled, as the
		Voranmeldung does (ledger.load_bookings, assignment). With „Belege für abgegebene Zeiträume“ set to the period
		open at the time, as here, the month filed stays as filed, and the month of the cancellation reports the
		amount with a minus sign under the customer of the invoice, as the Anleitung zur ZM wants „Stornierungen von
		Rechnungen“ in the Meldezeitraum of the change (IV.10)."""
		self.roll_back_afterwards()
		frappe.db.set_value("VAT Return Settings", COMPANY, "late_documents", "Current Period")
		a = self.account
		post_sales_invoice(
			COMPANY,
			"SINV-STZM-11-1",
			ALPEN,
			"2026-11-04",
			[(a["1400"], 2500, 0), (a["8125"], 0, 2500)],
			customer_address=self.alpen_address,
		)
		november = self.calculated(11, remarks="Die USt-IdNr. ist am Liefertag bestätigt worden.")
		november.mark_filed_outside(filed_via="mein_elster")
		november.reload()
		cancel_voucher("Sales Invoice", "SINV-STZM-11-1", immutable_on="2026-12-03")
		self.assertEqual(november.ledger_changes_since_filing(), [])
		december = self.calculated(12, remarks="Stornierung der Rechnung SINV-STZM-11-1 vom 3. Dezember 2026")
		self.assertEqual(
			[(row.voucher_no, money(row.amount), row.customer, row.vat_id) for row in december.vouchers],
			[("SINV-STZM-11-1", money(-2500), ALPEN, AUSTRIAN)],
		)
		self.assertEqual(
			[(row.vat_id, row.art, row.party, money(row.reported)) for row in december.lines],
			[(AUSTRIAN, "L", ALPEN, money(-2500))],
		)
		self.assertEqual(contents(december.make_csv_file()), HEADER + b"ATU12345678,-2500,L")

	def test_a_cancellation_falls_in_the_same_month_of_the_zm_and_the_voranmeldung_under_every_setting(self):
		"""The ZM reads a cancelled voucher as the Voranmeldung does (ledger.load_bookings, assignment): before the
		month of the voucher is filed, voucher and reversal cancel out there; after the filing, a corrected return and a
		Berichtigung of that month (§ 18a Abs. 10 UStG), or with „im laufenden Zeitraum melden“ the month open at the
		cancellation. Kz 41 keeps the posting date under both bases (§ 18b Satz 2 UStG), so the four combinations of
		the two settings give the same month in both."""
		company = make_company("Steuerbote Test ZM Stornierung GmbH", "STZC")
		a = {
			number: make_account(company, number, name, root_type)
			for number, (name, root_type) in ACCOUNTS.items()
		}
		make_settings(
			company,
			[(2026, "monthly", 1)],
			vat_id=OWN_VAT_ID,
			zm_rules=[{"year": 2026, "valid_from_month": 1, "rhythm": "monthly", "services_monthly": 1}],
		)
		make_mapping(company)
		for basis in ("By Service Date", "By Posting Date"):
			for treatment in ("Corrected Return", "Current Period"):
				for filed in (False, True):
					with self.subTest(basis=basis, treatment=treatment, filed=filed):
						frappe.db.savepoint("zm_cancellation_case")
						try:
							self.cancellation_case(company, a, basis, treatment, filed)
						finally:
							frappe.db.rollback(save_point="zm_cancellation_case")

	def cancellation_case(self, company: str, a: dict, basis: str, treatment: str, filed: bool) -> None:
		frappe.db.set_value(
			"VAT Return Settings", company, {"period_basis": basis, "late_documents": treatment}
		)
		post_sales_invoice(
			company, "SINV-STZC-05-1", ALPEN, "2026-05-12", [(a["1400"], 5000, 0), (a["8125"], 0, 5000)]
		)
		may = self.statement(5, company=company, remarks="Testabgabe")
		may.calculate()
		may.reload()
		if filed:
			vat_may = self.vat_return(company, 5)
			vat_may.mark_filed_outside("In Mein ELSTER abgegeben")
			may.mark_filed_outside(filed_via="mein_elster")
			may.reload()
		cancel_voucher("Sales Invoice", "SINV-STZC-05-1", immutable_on="2026-06-03")
		june = self.statement(6, company=company)
		june.calculate()
		june.reload()
		vat_june = self.vat_return(company, 6)
		zm_june = [(row.vat_id, money(row.reported)) for row in june.lines]
		kz41_june = [money(row.amount) for row in vat_june.kennzahlen if row.kennzahl == "41"]
		if not filed:
			may.calculate()
			may.reload()
			self.assertEqual((list(may.lines), zm_june, kz41_june), ([], [], []))
			self.assertEqual(
				[row.kennzahl for row in self.vat_return(company, 5).kennzahlen if row.kennzahl == "41"], []
			)
		elif treatment == "Corrected Return":
			self.assertEqual((zm_june, kz41_june), ([], []))
			(change,) = may.ledger_changes_since_filing()
			self.assertIn("SINV-STZC-05-1", change)
			correction = frappe.get_doc(DOCTYPE, may.make_correction())
			self.assertEqual(
				[
					(row.vat_id, money(row.reported), money(row.filed_amount), row.in_file)
					for row in correction.lines
				],
				[(AUSTRIAN, money(0), money(5000), 1)],
			)
			self.assertIn(
				"SINV-STZC-05-1", [row["voucher_no"] for row in vat_may.changes_since_filing() or ()]
			)
		else:
			self.assertEqual(may.ledger_changes_since_filing(), [])
			self.assertEqual((zm_june, kz41_june), ([(AUSTRIAN, money(-5000))], [money(-5000)]))

	def vat_return(self, company: str, month: int):
		doc = frappe.get_doc(
			{
				"doctype": "VAT Return",
				"company": company,
				"year": 2026,
				"rhythm": "monthly",
				"period_index": month,
				"remarks": "Testabgabe",
			}
		).insert()
		doc.calculate()
		doc.reload()
		return doc

	def test_a_filed_statement_says_when_the_ledger_of_its_months_changed_since_the_filing(self):
		"""Without „Unveränderliches Hauptbuch aktivieren“ ERPNext takes a cancelled invoice out of its own month,
		so the ledger of a filed month changes and no later ZM shows the cancellation: the filed statement names
		the voucher, and so does the Berichtigung made from it, which takes the change in."""
		a = self.account
		post_sales_invoice(
			COMPANY, "SINV-STZM-09-1", ALPEN, "2026-09-08", [(a["1400"], 6000, 0), (a["8125"], 0, 6000)]
		)
		post_sales_invoice(
			COMPANY, "SINV-STZM-09-2", ALPEN, "2026-09-18", [(a["1400"], 1000, 0), (a["8125"], 0, 1000)]
		)
		doc = self.calculated(9, remarks="Die USt-IdNr. ist am Liefertag bestätigt worden.")
		self.assertEqual(doc.ledger_changes_since_filing(), [])
		doc.mark_filed_outside(filed_via="mein_elster")
		doc.reload()
		self.assertEqual(doc.ledger_changes_since_filing(), [])
		cancel_voucher("Sales Invoice", "SINV-STZM-09-2")
		(change,) = doc.ledger_changes_since_filing()
		self.assertRegex(
			change, r"^Beleg SINV-STZM-09-2 geht laut Hauptbuch mit .* in Kz 41 ein, in die ZM mit "
		)
		with patch.object(controller.frappe, "msgprint") as msgprint:
			correction = frappe.get_doc(DOCTYPE, doc.make_correction())
		self.assertTrue(any(change in str(call.args[0]) for call in msgprint.call_args_list))
		self.assertEqual(
			[
				(row.vat_id, money(row.reported), money(row.filed_amount), row.in_file)
				for row in correction.lines
			],
			[(AUSTRIAN, money(6000), money(7000), 1)],
		)

	def test_a_line_of_its_own_with_a_reason_is_reported_and_kept(self):
		"""A Verbringen (§ 6a Absatz 2 UStG) is reported under the company's own USt-IdNr. in the other member
		state, with an override for a line without vouchers."""
		doc = self.statement(8)
		doc.append(
			"lines",
			{
				"vat_id": "ESX1234567X",
				"art": "L",
				"override": 5000,
				"override_reason": "Verbringen nach Madrid",
			},
		)
		doc.save()
		doc.calculate()
		doc.reload()
		spanish = self.line(doc, "ESX1234567X")
		self.assertEqual(
			(
				money(spanish.amount),
				money(spanish.reported),
				spanish.blocked,
				spanish.in_file,
				spanish.manual,
			),
			(money(0), money(5000), 0, 1, 1),
		)
		self.assertEqual(money(doc.total_l), money(14800))
		(goods,) = (row for row in doc.reconciliation if row.art == "L")
		self.assertEqual(
			(money(goods.ledger), money(goods.statement), money(goods.manual), money(goods.reported)),
			(money(9800), money(9800), money(5000), money(14800)),
		)
		self.assertEqual(goods.balanced, 1)
		(hint,) = (row for row in doc.hints if row.code == "ZM-ZEILE-VON-HAND")
		self.assertEqual(hint.severity, "Hinweis")
		self.assertRegex(
			hint.text,
			r"^Die Zeile ESX1234567X \(L\) ist von Hand eingetragen und steht ohne Beleg im Hauptbuch mit .+ in "
			r"der ZM; Begründung: Verbringen nach Madrid\.$",
		)
		doc.remarks = "Die USt-IdNrn. der Kunden sind am Liefertag bestätigt worden."
		doc.save()
		self.assertEqual(
			contents(doc.make_csv_file()),
			HEADER + b"ATU12345678,9800,L\nESX1234567X,5000,L\nFR12345678901,3000,S",
		)

	def test_a_line_of_its_own_needs_the_vat_id_it_reports(self):
		"""§ 18a Absatz 7 Satz 1 Nummer 2 UStG reports a Verbringen under the company's own USt-IdNr. in the member
		state the goods went to."""
		doc = self.calculated(8)
		doc.append("lines", {"art": "L", "override": 5000, "override_reason": "Verbringen nach Madrid"})
		with self.assertRaisesRegex(frappe.ValidationError, "needs the USt-IdNr. it reports"):
			doc.save()

	def test_a_berichtigung_reports_what_changed_against_the_filing(self):
		doc = self.calculated(7)
		doc.remarks = "Die USt-IdNrn. sind am Liefertag bestätigt worden."
		doc.save()
		doc.mark_filed_outside(filed_via="mein_elster", transferticket=TICKET)
		doc.reload()
		self.assertEqual(
			(doc.docstatus, doc.status, doc.filed_via, doc.filed_on, doc.transferticket, doc.filed_by),
			(1, "Abgegeben", "mein_elster", getdate(today()), TICKET, "Administrator"),
		)
		with self.assertRaisesRegex(frappe.ValidationError, "is filed already as"):
			self.statement(7)
		a = self.account
		post_sales_invoice(
			COMPANY, "SINV-STZM-07-3", ALPEN, "2026-07-25", [(a["1400"], 500, 0), (a["8125"], 0, 500)]
		)
		correction = frappe.get_doc(DOCTYPE, doc.make_correction())
		self.assertEqual(
			(correction.meldeart, correction.corrects, correction.status, correction.period_label),
			("Berichtigung", doc.name, "Berechnet", "Juli 2026"),
		)
		self.assertEqual(
			[
				(row.vat_id, row.art, money(row.reported), money(row.filed_amount), row.in_file)
				for row in correction.lines
			],
			[(AUSTRIAN, "L", money(10300), money(9800), 1), (FRENCH, "S", money(3000), money(3000), 0)],
		)
		with self.assertRaisesRegex(frappe.ValidationError, "is a draft for Juli 2026 already"):
			doc.make_correction()
		correction.remarks = "Nachberechnung nach der Lieferung vom 25. Juli 2026."
		correction.save()
		url = correction.make_csv_file()
		self.assertEqual(
			frappe.db.get_value("File", {"file_url": url}, "file_name"), "ZM-2026-07-berichtigt.csv"
		)
		self.assertEqual(contents(url), HEADER + b"ATU12345678,10300,L")
		correction.mark_filed_outside(filed_via="mein_elster")
		doc.reload()
		correction.reload()
		self.assertEqual((doc.status, correction.status), ("Ersetzt", "Abgegeben"))
		with self.assertRaisesRegex(frappe.ValidationError, "latest filed Zusammenfassende Meldung"):
			doc.make_correction()

	def test_a_late_invoice_after_an_override_holds_the_berichtigung_until_the_override_is_confirmed(self):
		"""§ 18a Absatz 10 UStG: the Berichtigung reports the full correct sum of a line (Anleitung zur ZM, IV.12.2). An
		override made against the ledger amount of the filing must not hide a voucher booked later for the same
		customer: the Berichtigung takes the override with its basis, and the line holds it until the override is
		confirmed or removed. A release of the number lifts its block without touching the amount."""
		self.roll_back_afterwards()
		doc = self.calculated(4)
		austrian, french = self.line(doc, AUSTRIAN), self.line(doc, FRENCH)
		austrian.override = 9800
		austrian.override_reason = "Die Nummer war am Liefertag bestätigt."
		french.acceptance_reason = "Bestätigung vom Leistungstag liegt in der Akte."
		doc.save()
		doc.reload()
		self.assertEqual((doc.status, doc.ready), ("Bereit", 1))
		self.assertEqual(
			[
				(row.vat_id, money(row.override_basis), row.acceptance_reason or None, row.blocked)
				for row in doc.lines
			],
			[
				(AUSTRIAN, money(9800), None, 0),
				(FRENCH, money(0), "Bestätigung vom Leistungstag liegt in der Akte.", 0),
			],
		)
		self.assertIn("ZM-USTID-FREIGEGEBEN", [row.code for row in doc.hints])
		doc.calculate()
		doc.reload()
		self.assertEqual(
			(doc.status, money(self.line(doc, AUSTRIAN).override_basis)), ("Bereit", money(9800))
		)
		doc.mark_filed_outside(filed_via="mein_elster")
		a = self.account
		post_sales_invoice(
			COMPANY, "SINV-STZM-04-3", ALPEN, "2026-04-28", [(a["1400"], 2000, 0), (a["8125"], 0, 2000)]
		)
		correction = frappe.get_doc(DOCTYPE, doc.make_correction())
		line = self.line(correction, AUSTRIAN)
		self.assertEqual(
			(money(line.amount), money(line.reported), money(line.override_basis), line.blocked),
			(money(11800), money(9800), money(9800), 1),
		)
		self.assertEqual(correction.status, "Berechnet")
		(stale,) = (row for row in correction.hints if row.code == "ZM-KORREKTUR-UEBERHOLT")
		self.assertEqual(stale.severity, "Fehler")
		self.assertIn("das Hauptbuch bucht jetzt", stale.text)
		self.assertEqual(
			self.line(correction, FRENCH).acceptance_reason, "Bestätigung vom Leistungstag liegt in der Akte."
		)
		line.override = 0
		line.override_reason = ""
		line.acceptance_reason = "Die Nummer war am Liefertag bestätigt."
		correction.save()
		correction.reload()
		line = self.line(correction, AUSTRIAN)
		self.assertEqual((correction.status, money(line.reported), line.in_file), ("Bereit", money(11800), 1))
		self.assertEqual(contents(correction.make_csv_file()), HEADER + b"ATU12345678,11800,L")

	def test_a_confirmed_override_holds_nothing_after_the_ledger_changed(self):
		"""Changing the amount or the Begründung of an override confirms it against the ledger amount the line shows."""
		self.roll_back_afterwards()
		doc = self.calculated(4)
		row = self.line(doc, AUSTRIAN)
		row.override = 9800
		row.override_reason = "Nachweis in der Akte."
		doc.save()
		a = self.account
		post_sales_invoice(
			COMPANY, "SINV-STZM-04-4", ALPEN, "2026-04-29", [(a["1400"], 100, 0), (a["8125"], 0, 100)]
		)
		doc.reload()
		doc.calculate()
		doc.reload()
		self.assertEqual(self.line(doc, AUSTRIAN).blocked, 1)
		self.assertIn("ZM-KORREKTUR-UEBERHOLT", [hint.code for hint in doc.hints])
		row = self.line(doc, AUSTRIAN)
		row.override = 9900
		doc.save()
		doc.reload()
		self.assertEqual(
			(money(self.line(doc, AUSTRIAN).override_basis), self.line(doc, AUSTRIAN).blocked),
			(money(9900), 0),
		)
		self.assertNotIn("ZM-KORREKTUR-UEBERHOLT", [hint.code for hint in doc.hints])

	def test_an_override_from_before_the_basis_holds_the_statement_and_its_berichtigung_until_confirmed(self):
		"""The upgrade to 0.15.0 gave an override the ledger amount of the day of the update as its basis. Where a late
		invoice had been calculated before, the override hid it; the patch after it marks the basis unknown, and the
		line holds the statement and its Berichtigung until a change of the override confirms it."""
		self.roll_back_afterwards()
		doc = self.calculated(4)
		row = self.line(doc, AUSTRIAN)
		row.override = 9800
		row.override_reason = "Die Nummer war am Liefertag bestätigt."
		self.line(doc, FRENCH).acceptance_reason = "Bestätigung vom Leistungstag liegt in der Akte."
		doc.save()
		a = self.account
		post_sales_invoice(
			COMPANY, "SINV-STZM-04-5", ALPEN, "2026-04-29", [(a["1400"], 2000, 0), (a["8125"], 0, 2000)]
		)
		doc.reload()
		row = self.line(doc, AUSTRIAN)
		# What 0.14.0 kept and the patch of 0.15.0 wrote: the ledger amount at the last calculation as the basis.
		frappe.db.set_value("Recapitulative Statement Line", row.name, "override_basis", 11800)
		since = frappe.db.get_value("Patch Log", {"patch": unknown_bases.EARLIER_PATCH}, "creation")
		frappe.db.set_value(DOCTYPE, doc.name, "creation", add_days(since, -1), update_modified=False)
		doc.reload()
		doc.calculate()
		doc.reload()
		self.assertEqual((doc.status, self.line(doc, AUSTRIAN).blocked), ("Bereit", 0))
		unknown_bases.execute()
		doc.reload()
		doc.calculate()
		doc.reload()
		line = self.line(doc, AUSTRIAN)
		self.assertEqual(
			(money(line.amount), money(line.override_basis), line.override_basis_unknown, line.blocked),
			(money(11800), money(11800), 1, 1),
		)
		(stale,) = (hint for hint in doc.hints if hint.code == "ZM-KORREKTUR-UEBERHOLT")
		self.assertIn("nicht festhielt", stale.text)
		self.assertEqual((doc.status, doc.ready), ("Berechnet", 0))
		line.override_reason = (
			"Die Nummer war am Liefertag bestätigt; die Rechnung vom 29. April ist enthalten."
		)
		line.override = 11800
		doc.save()
		doc.reload()
		line = self.line(doc, AUSTRIAN)
		self.assertEqual(
			(money(line.override_basis), line.override_basis_unknown, line.blocked), (money(11800), 0, 0)
		)
		self.assertNotIn("ZM-KORREKTUR-UEBERHOLT", [hint.code for hint in doc.hints])

	def test_a_berichtigung_takes_the_unknown_basis_of_the_filed_statement(self):
		"""A Berichtigung of a statement filed before the update takes its overrides with the mark, so the late invoice
		cannot hide behind them there either."""
		self.roll_back_afterwards()
		doc = self.calculated(4)
		row = self.line(doc, AUSTRIAN)
		row.override = 9800
		row.override_reason = "Die Nummer war am Liefertag bestätigt."
		self.line(doc, FRENCH).acceptance_reason = "Bestätigung vom Leistungstag liegt in der Akte."
		doc.save()
		doc.mark_filed_outside(filed_via="mein_elster")
		doc.reload()
		frappe.db.set_value(
			"Recapitulative Statement Line", self.line(doc, AUSTRIAN).name, "override_basis_unknown", 1
		)
		doc.reload()
		correction = frappe.get_doc(DOCTYPE, doc.make_correction())
		line = self.line(correction, AUSTRIAN)
		self.assertEqual((line.override_basis_unknown, line.blocked, correction.status), (1, 1, "Berechnet"))

	def test_a_save_keeps_the_names_of_the_rows_that_stay(self):
		"""Every save builds the lines and findings anew; the version of the statement shows what changed, not every
		row removed and added."""
		self.roll_back_afterwards()
		doc = self.calculated(4)
		names = ([row.name for row in doc.lines], [row.name for row in doc.hints])
		doc.remarks = "Geprüft."
		doc.save()
		doc.reload()
		self.assertEqual(([row.name for row in doc.lines], [row.name for row in doc.hints]), names)
		doc.calculate()
		doc.reload()
		self.assertEqual([row.name for row in doc.lines], names[0])

	def test_a_month_is_filed_once_also_when_the_rhythm_changes_afterwards(self):
		"""The I. Kalendervierteljahr filed quarterly holds the Lieferungen of January; after the rules turn
		monthly from January, a ZM for January would file them again under another quart."""
		company = make_company("Steuerbote Test ZM Rhythmuswechsel GmbH", "STZW")
		account = {
			number: make_account(company, number, name, root_type)
			for number, (name, root_type) in ACCOUNTS.items()
		}
		settings = make_settings(
			company,
			[(2026, "monthly", 1)],
			vat_id=OWN_VAT_ID,
			zm_rules=[{"year": 2026, "valid_from_month": 1, "rhythm": "quarterly"}],
		)
		make_mapping(company)
		post_sales_invoice(
			company,
			"SINV-STZW-01-1",
			ALPEN,
			"2026-01-15",
			[(account["1400"], 1000, 0), (account["8125"], 0, 1000)],
		)
		quarter = self.statement(1, company=company, kind="quarter")
		self.assertEqual(
			(quarter.goods_from, quarter.goods_to, quarter.services_from, quarter.services_to),
			(date(2026, 1, 1), date(2026, 3, 31), date(2026, 1, 1), date(2026, 3, 31)),
		)
		quarter.calculate()
		quarter.reload()
		quarter.remarks = "Die USt-IdNr. ist am Liefertag bestätigt worden."
		quarter.save()
		quarter.mark_filed_outside(filed_via="mein_elster")
		settings.reload()
		settings.zm_rules[0].rhythm = "monthly"
		settings.save()
		with self.assertRaisesRegex(
			frappe.ValidationError,
			f"Januar 2026 reports months whose Lieferungen or sonstige Leistungen {quarter.name}",
		):
			self.statement(1, company=company)

	def test_a_save_takes_only_overrides_and_lines_of_its_own_from_the_rows_it_sends(self):
		"""Frappe keeps no read-only field from a save through the API, so the rows of a save cannot confirm a
		number, drop the threshold, change a voucher or make a new statement ready: confirmations come from their
		records, vouchers and the other findings from what Berechnen stored."""
		doc = self.calculated(3)
		for row in doc.lines:
			row.confirmation_outcome = "valid"
		doc.vouchers[0].amount = 1
		doc.save()
		doc.reload()
		self.assertEqual(doc.status, "Berechnet")
		self.assertEqual(
			[row.code for row in doc.hints if row.code == "ZM-USTID-UNBESTAETIGT"],
			["ZM-USTID-UNBESTAETIGT"] * 2,
		)
		self.assertEqual({row.confirmation_outcome for row in doc.lines}, {"unconfirmed"})
		self.assertEqual(money(doc.vouchers[0].amount), money(10000))

		quarter = self.statement(1, company=QUARTERLY_COMPANY, kind="quarter")
		quarter.calculate()
		quarter.reload()
		row = self.line(quarter, AUSTRIAN)
		row.override = 60000
		row.override_reason = "Die Nummer ist bestätigt."
		quarter.set("hints", [hint for hint in quarter.hints if hint.code != "ZM-SCHWELLE"])
		quarter.save()
		quarter.reload()
		self.assertEqual(quarter.status, "Berechnet")
		self.assertIn("ZM-SCHWELLE", [hint.code for hint in quarter.hints])

		forged = self.statement(
			4,
			status="Bereit",
			ready=1,
			vouchers=[{key: row.get(key) for key in VOUCHER_KEYS} for row in doc.vouchers],
		)
		self.assertEqual((forged.status, forged.ready, forged.vouchers), ("Entwurf", 0, []))
		forged.update({"status": "Berechnet", "ready": 1})
		forged.save()
		self.assertEqual(frappe.db.get_value(DOCTYPE, forged.name, ["status", "ready"]), ("Entwurf", 0))

	def test_a_save_keeps_the_reconciliation_the_comparison_the_status_and_the_filing_as_stored(self):
		"""What Berechnen found besides the lines stays as it stored it, the status as well, also when a save sends
		the statement back as a draft, and the filing as its note or Senden stored it."""
		self.roll_back_afterwards()
		doc = self.calculated(4)
		found = {table: self.rows_of(doc, table) for table in ("reconciliation", "comparison")}
		self.assertTrue(all(found.values()))
		for row in doc.reconciliation:
			row.update({"ledger": 1, "difference": 0, "deviating_vouchers": 0, "balanced": 1})
		doc.set("comparison", [])
		doc.update(
			{
				"status": "Entwurf",
				"filed_via": "eric",
				"filed_on": "2026-05-20",
				"transferticket": TICKET,
				"filing_note": "Abgegeben",
				"filed_by": "Administrator",
			}
		)
		doc.save()
		doc.reload()
		self.assertEqual({table: self.rows_of(doc, table) for table in found}, found)
		self.assertEqual(
			(doc.status, doc.filed_via, doc.filed_on, doc.transferticket, doc.filing_note, doc.filed_by),
			("Berechnet", None, None, None, None, None),
		)

	def test_a_new_statement_keeps_of_its_rows_only_what_the_form_lets_the_user_enter(self):
		"""An insert through the API keeps no read-only field either: a line comes with its USt-IdNr., Art and
		override, and Berechnen finds the rest; a new statement has no filing."""
		self.roll_back_afterwards()
		doc = self.statement(
			4,
			filed_via="eric",
			filed_on="2026-05-20",
			transferticket=TICKET,
			filed_by="Administrator",
			lines=[
				{
					"vat_id": AUSTRIAN,
					"art": "L",
					"override": 9000,
					"override_reason": "Gutschrift vom 30. April",
					"party": "Erfunden",
					"amount": 99999,
					"reported": 99999,
					"filed_amount": 5,
					"in_file": 1,
					"manual": 1,
					"confirmation_outcome": "valid",
				}
			],
		)
		doc.reload()
		(row,) = doc.lines
		self.assertEqual(
			(row.vat_id, row.art, money(row.override), row.override_reason),
			(AUSTRIAN, "L", money(9000), "Gutschrift vom 30. April"),
		)
		self.assertEqual(
			(row.party or None, money(row.amount), money(row.reported), money(row.filed_amount), row.in_file),
			(None, money(0), money(0), money(0), 0),
		)
		self.assertEqual((row.manual, row.confirmation_outcome or None), (0, None))
		self.assertEqual(
			(doc.status, doc.filed_via, doc.filed_on, doc.transferticket, doc.filed_by),
			("Entwurf", None, None, None, None),
		)

	def test_lines_changed_past_the_save_are_not_filed(self):
		"""The lines and their sums follow the vouchers and the overrides on every save, and what the lines of a
		filing report is what a Berichtigung later corrects. Written past the save, here straight into the database,
		they are neither transmitted nor made into the file for Mein ELSTER nor filed, until Berechnen runs again."""
		self.roll_back_afterwards()
		doc = self.calculated(4, remarks="Die USt-IdNrn. sind am Liefertag bestätigt worden.")
		refused = "do not agree with its vouchers and overrides as stored"
		line = self.line(doc, AUSTRIAN).name
		for record, field, value in (
			(("Recapitulative Statement Line", line), "reported", 1),
			(("Recapitulative Statement Line", line), "in_file", 0),
			((DOCTYPE, doc.name), "total_l", 1),
		):
			stored = frappe.db.get_value(*record, field)
			frappe.db.set_value(*record, field, value)
			with self.subTest(field=field):
				with (
					patch("frappe.enqueue") as enqueue,
					self.assertRaisesRegex(frappe.ValidationError, refused),
				):
					doc.transmit("validate")
				enqueue.assert_not_called()
				for attempt in (doc.make_csv_file, lambda: doc.mark_filed_outside(filed_via="mein_elster")):
					with self.assertRaisesRegex(frappe.ValidationError, refused):
						attempt()
					doc.reload()
			frappe.db.set_value(*record, field, stored)
		frappe.db.set_value(DOCTYPE, doc.name, "total_l", 1)
		doc.reload()
		doc.calculate()
		doc.reload()
		doc.mark_filed_outside(filed_via="mein_elster")
		self.assertEqual(
			(doc.docstatus, money(self.line(doc, AUSTRIAN).reported), money(doc.total_l)),
			(1, money(9800), money(9800)),
		)

	def test_a_statement_is_filed_only_through_the_filing_marks(self):
		doc = self.statement(8)
		with self.assertRaisesRegex(frappe.ValidationError, "Calculate the statement before filing it"):
			doc.mark_filed_outside(filed_via="mein_elster")
		doc.reload()
		doc.calculate()
		doc.reload()
		with self.assertRaisesRegex(frappe.ValidationError, "not by Buchen alone"):
			doc.submit()
		doc.reload()
		with self.assertRaisesRegex(frappe.ValidationError, "The statement is not ready"):
			doc.mark_filed_outside(filed_via="mein_elster")
		doc.reload()
		for arguments, message in (
			({"filed_via": "other_way"}, "Note how and when the statement was filed"),
			({"filed_via": "fax"}, "knows no way of filing"),
			({"filed_via": "mein_elster", "transferticket": "123"}, "is no Transferticket"),
			({"filed_via": "mein_elster", "filed_on": add_days(today(), 1)}, "cannot be filed in the future"),
		):
			with self.subTest(arguments=arguments), self.assertRaisesRegex(frappe.ValidationError, message):
				doc.mark_filed_outside(**arguments)
		doc.reload()
		doc.remarks = "Die Bestätigungen liegen der Steuerberatung vor."
		doc.save()
		note = "Am 20. September 2026 von der Steuerberatung im BZSt-Online-Portal abgegeben"
		doc.mark_filed_outside(remarks=note, filed_via="other_way")
		doc.reload()
		self.assertEqual(
			(doc.docstatus, doc.status, doc.filed_via, doc.filing_note), (1, "Abgegeben", "other_way", note)
		)
		with self.assertRaisesRegex(
			frappe.ValidationError, "Only a draft Zusammenfassende Meldung can be calculated"
		):
			doc.calculate()
		with self.assertRaisesRegex(frappe.ValidationError, "cannot be cancelled"):
			doc.cancel()
		self.assertTrue(doc.make_csv_file())

	def test_the_status_of_a_filed_statement_stays_as_filed(self):
		"""Whether a Meldezeitraum is filed, and what a Berichtigung corrects, follow the status of its statements:
		once submitted, only the filing of a Berichtigung replaces a statement."""
		self.roll_back_afterwards()
		doc = self.calculated(3, remarks="Die USt-IdNrn. sind am Liefertag bestätigt worden.")
		doc.mark_filed_outside(filed_via="mein_elster")
		doc.reload()
		doc.status = "Ersetzt"
		with self.assertRaises(frappe.UpdateAfterSubmitError):
			doc.save()
		self.assertEqual(frappe.db.get_value(DOCTYPE, doc.name, "status"), "Abgegeben")

	def test_a_number_valid_all_through_the_months_counts_for_them_and_a_finding_says_how_old_it_is(self):
		"""The BZSt answers for the moment of the query. A number that lost its validity after the months of the
		statement (evatr-2006 with gueltigBis after them) was valid for them; one that lost it within them was not,
		and the finding names the day of the query it rests on."""
		company = "Steuerbote Test ZM Gültigkeit GmbH"
		a = self.make_monthly_company(company, "STZG")
		post_sales_invoice(
			company,
			"SINV-STZG-06-1",
			ALPEN,
			"2026-06-10",
			[(a["1400"], 2000, 0), (a["8125"], 0, 2000)],
			customer_address=self.alpen_address,
		)
		post_sales_invoice(
			company,
			"SINV-STZG-06-2",
			PARIS,
			"2026-06-12",
			[(a["1400"], 700, 0), (a["8336"], 0, 700)],
			customer_address=self.paris_address,
		)
		doc = self.calculated(6, company=company)
		service = FakeBzst(
			{
				AUSTRIAN: [answer("evatr-2006", gueltigAb="2019-01-01", gueltigBis="2026-07-15")],
				FRENCH: [answer("evatr-2006", gueltigAb="2019-01-01", gueltigBis="2026-06-15")],
			}
		)
		self.confirm(doc, service)
		self.assertEqual(
			[(row.vat_id, row.confirmation_outcome, row.blocked) for row in doc.lines],
			[(AUSTRIAN, "invalid", 0), (FRENCH, "invalid", 1)],
		)
		self.assertEqual(
			[(row.code, row.text) for row in doc.hints if row.code.startswith("ZM-USTID")],
			[
				(
					"ZM-USTID-UNGUELTIG",
					" ".join(
						(
							f"Die USt-IdNr. {FRENCH} ist laut Bestätigungsabfrage vom 20. November 2026 ungültig.",
							consequence("21"),
							INVALID_ADVICE,
						)
					),
				)
			],
		)

	def test_a_quarterly_rhythm_above_the_threshold_holds_the_statement(self):
		doc = self.statement(1, company=QUARTERLY_COMPANY, kind="quarter")
		self.assertEqual(
			(doc.period_label, doc.quart, doc.deadline), ("I. Kalendervierteljahr 2026", 1, date(2026, 4, 27))
		)
		doc.calculate()
		doc.reload()
		(threshold,) = (row for row in doc.hints if row.code == "ZM-SCHWELLE")
		self.assertEqual(threshold.severity, "Fehler")
		self.assertIn("Ab Januar 2026 ist die ZM deshalb monatlich abzugeben", threshold.text)
		self.assertEqual(doc.status, "Berechnet")
		row = self.line(doc, AUSTRIAN)
		row.override = 60000
		row.override_reason = "Die Nummer ist bestätigt."
		doc.save()
		doc.reload()
		self.assertEqual((self.line(doc, AUSTRIAN).blocked, doc.status), (0, "Berechnet"))

	def test_the_period_comes_from_the_rhythm_of_the_settings(self):
		with self.assertRaisesRegex(
			frappe.ValidationError, "give no Zusammenfassende Meldung for Januar 2026"
		):
			self.statement(1, company=QUARTERLY_COMPANY)
		with self.assertRaisesRegex(frappe.ValidationError, "There is no Meldezeitraum 13"):
			self.statement(13)
		with self.assertRaisesRegex(frappe.ValidationError, "both the Anzeige and its Widerruf"):
			self.statement(3, anzeige=1, widerruf=1)
		with self.assertRaisesRegex(
			frappe.ValidationError, "comes only with a monthly Zusammenfassende Meldung"
		):
			self.statement(1, company=QUARTERLY_COMPANY, kind="quarter", anzeige=1)

	def test_a_weekly_day_off_of_the_holiday_list_moves_no_deadline(self):
		"""The Pfingstmontag of COMPANY moves the deadline of April to 26 May; a Monday the list of another company
		only marks as its weekly day off does not."""
		mondays_off = frappe.get_doc(
			{
				"doctype": "Holiday List",
				"holiday_list_name": "Steuerbote Test Montags frei 2026",
				"from_date": "2026-01-01",
				"to_date": "2026-12-31",
				"holidays": [{"holiday_date": "2026-05-25", "description": "Montag", "weekly_off": 1}],
			}
		).insert(ignore_permissions=True)
		frappe.db.set_value("Company", CONFIRMING_COMPANY, "default_holiday_list", mondays_off.name)
		self.addCleanup(frappe.db.set_value, "Company", CONFIRMING_COMPANY, "default_holiday_list", None)
		self.assertEqual(self.statement(4, company=CONFIRMING_COMPANY).deadline, date(2026, 5, 25))
		self.assertEqual(self.statement(4).deadline, date(2026, 5, 26))

	def test_a_company_needs_the_rhythm_of_the_zm_and_its_own_ust_idnr(self):
		company = make_company("Steuerbote Test ZM ohne Regeln GmbH", "STZO")
		make_settings(company, [(2026, "monthly", 1)])
		with self.assertRaisesRegex(frappe.ValidationError, "no rhythm of the Zusammenfassende Meldung yet"):
			self.statement(3, company=company)
		doc = self.calculated(3)
		frappe.db.set_value("Company", COMPANY, "tax_id", None)
		with (
			patch("frappe.enqueue") as enqueue,
			self.assertRaisesRegex(frappe.ValidationError, "Enter the own USt-IdNr."),
		):
			doc.confirm_vat_ids()
		enqueue.assert_not_called()
		frappe.db.set_value("Company", COMPANY, "tax_id", OWN_VAT_ID)

	def test_berechnen_reads_nothing_for_a_user_who_may_not_change_the_statement(self):
		doc = self.statement(3)
		with (
			self.set_user(make_user(SALES_USER, "Sales User")),
			patch.object(zm_sources, "shares") as shares,
			self.assertRaises(frappe.PermissionError),
		):
			doc.calculate()
		shares.assert_not_called()

	def test_a_running_confirmation_keeps_the_statement_as_it_is(self):
		doc = self.calculated(3)
		with patch("frappe.enqueue"):
			doc.confirm_vat_ids()
		doc.reload()
		doc.remarks = "Eine Änderung während der Prüfung"
		with self.assertRaisesRegex(frappe.ValidationError, "are being confirmed"):
			doc.save()
		with (
			patch.object(confirming, "is_job_enqueued", return_value=True),
			patch("frappe.enqueue") as enqueue,
			self.assertRaisesRegex(frappe.ValidationError, "Wait for the result"),
		):
			doc.confirm_vat_ids()
		enqueue.assert_not_called()
		doc.reload()
		with patch.object(confirming, "is_job_enqueued", return_value=False):
			doc.run_method("onload")
			self.assertTrue(doc.get_onload()["confirmation"]["stale"])
			doc.release_stale_confirmation()
		self.assertEqual(frappe.db.get_value(DOCTYPE, doc.name, "confirmation_in_progress"), 0)
