"""The Dauerfristverlängerung, the Sondervorauszahlung and the deadlines of one company come out the same whether its
years are under Soll or bei Ist-Versteuerung. None of their rules tells the one from the other: § 18 Absatz 1 Satz 1
and Absatz 2 UStG and § 46 UStDV for the Voranmeldung, §§ 46 to 48 UStDV for the Dauerfristverlängerung and the
Sondervorauszahlung, § 18a Absatz 1 UStG for the Zusammenfassende Meldung, § 18 Abs. 3 Satz 1 UStG, § 31 Abs. 1 and 1a
KStG, § 14a Satz 1 GewStG, § 5b Abs. 1 EStG and § 149 Abs. 2 to 4 AO for the Erklärungen of the year, and § 108 Absatz 3
AO for the shift from a holiday.

The company runs twice on the same vouchers, the same Voranmeldungen filed for the previous year, the same
Dauerfristverlängerung and the same holidays: once wholly under Soll and once wholly bei Ist, with the previous year
and the year Ist in its settings, its VAT Return Mapping from the defaults for Ist and its filed Voranmeldungen at Ist.
Each run checks that it is what it says, so that a run that stays at Soll cannot pass. The company, its customer and
every amount are invented."""

from contextlib import ExitStack
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from steuerbote.dauerfrist.period import sondervorauszahlung_deadline
from steuerbote.steuerbote import deadlines
from steuerbote.steuerbote.report.offene_fristen.offene_fristen import execute
from steuerbote.tests import helpers
from steuerbote.tests.annual_deadlines import make_annual_company
from steuerbote.ustva import LATEST_YEAR, Taxation
from steuerbote.ustva.period import next_working_day

IGNORE_TEST_RECORD_DEPENDENCIES = ["Account", "Company", "VAT Return"]

COMPANY = "Steuerbote Test Fristen-Zwilling GmbH"
ABBR = "STFZ"
EU_CUSTOMER = "Steuerbote Fristen-Zwilling EU-Kunde"
YEAR = LATEST_YEAR
PRIOR_YEAR = LATEST_YEAR - 1
# 20 January of the year: within the horizon lie the Sondervorauszahlung, the Voranmeldungen from January,
# the Zusammenfassende Meldung for January and the Erklärungen of the previous year.
TODAY = f"{YEAR}-01-20 06:00:00"
HORIZON = 200
# The settings and the annual settings were made in the year, after the deadlines of the previous year.
SINCE = f"{YEAR}-01-04 08:00:00"
# The calendar of a year comes back after 28 years, so these years hold every weekday of 10 February.
CALENDAR_CYCLE = 28
# Kz 83 of each month of the previous year, as filed: twelve months make a base whose eleventh part is Kz 38.
KZ83 = Decimal("1100.00")
EU_DELIVERY = Decimal("2000.00")
HERSTELLER_ID = "00000"
RECIPIENTS = "buchhaltung@example.com"
ADDRESS = {"street": "Hauptstraße 1", "postal_code": "80331", "city": "München"}
MAPPING = "VAT Return Mapping"
EXTENSION = "VAT Return Extension"
VA = "Umsatzsteuer-Voranmeldung"
SVZ = "Sondervorauszahlung"
ZM = "Zusammenfassende Meldung"
ANNUAL = ("Umsatzsteuererklärung", "Körperschaftsteuererklärung", "Gewerbesteuererklärung", "E-Bilanz")
FORM_FIELDS = (
	"context",
	"rhythm",
	"first_period_label",
	"deadline",
	"crediting_period_label",
	"status",
	"provisional",
	"missing_periods",
	"kz83",
	"kz39",
	"months_active",
	"computed_base",
	"base",
	"sondervorauszahlung",
	"findings",
)


def holiday_and_moved_due(year: int) -> tuple[date, date]:
	"""A holiday of the company on the day the Sondervorauszahlung of ``year`` falls due, and the day it moves the
	Sondervorauszahlung to. It falls due on 10 February (§ 48 Absatz 2 UStDV) or, when that is a Saturday or a
	Sunday, on the next working day (§ 108 Absatz 3 AO); a holiday on that day moves it to the working day after."""
	due = next_working_day(date(year, 2, 10))
	return due, next_working_day(due + timedelta(days=1))


HOLIDAY, MOVED_DUE = holiday_and_moved_due(YEAR)


def money(value) -> Decimal:
	return Decimal(str(value or 0)).quantize(Decimal("0.01"))


def plain(value):
	"""A float of Frappe as the money it is, so that the comparison reads amounts and not their binary form."""
	return money(value) if isinstance(value, float) else value


class TestIstYears(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.accounts = helpers.make_ist_company(COMPANY, ABBR)
		cls.accounts["8125"] = frappe.db.get_value(
			"Account", {"company": COMPANY, "account_number": "8125"}
		) or helpers.make_account(COMPANY, "8125", "Steuerfreie innergemeinschaftliche Lieferungen", "Income")
		if not frappe.db.exists("Customer", EU_CUSTOMER):
			helpers.make_customer(EU_CUSTOMER, "Austria", tax_id="ATU12345675")
		if not frappe.db.exists("VAT Return Settings", COMPANY):
			helpers.make_settings(
				COMPANY,
				[(PRIOR_YEAR, "monthly", 1)],
				[(YEAR, True, 0)],
				zm_rules=[{"year": PRIOR_YEAR, "valid_from_month": 1, "rhythm": "monthly"}],
				deadline_recipients=RECIPIENTS,
				reminder_days=HORIZON,
				filer_name=COMPANY,
				**ADDRESS,
			)
			frappe.db.set_value("VAT Return Settings", COMPANY, "creation", SINCE, update_modified=False)
		if not frappe.db.exists("Annual Filing Settings", COMPANY):
			make_annual_company(COMPANY, ABBR, SINCE)
			# make_annual_company gives the company the tax regime of its years anew, without the extension.
			helpers.set_identity(COMPANY, tax_regimes=helpers.regime_rows(extended=[YEAR]))
		holidays = f"Steuerbote Test Fristen-Zwilling {YEAR}"
		if not frappe.db.exists("Holiday List", holidays):
			frappe.get_doc(
				{
					"doctype": "Holiday List",
					"holiday_list_name": holidays,
					"from_date": f"{PRIOR_YEAR}-01-01",
					"to_date": f"{YEAR + 1}-12-31",
					"holidays": [{"holiday_date": HOLIDAY.isoformat(), "description": "Testtag"}],
				}
			).insert(ignore_permissions=True)
		frappe.db.set_value("Company", COMPANY, "default_holiday_list", holidays)
		for year in (PRIOR_YEAR, YEAR):
			helpers.ensure_fiscal_year(COMPANY, f"{year}-01-01")
		frappe.cache.delete_value("fiscal_years")

	def run_as(self, taxation: Taxation) -> dict:
		"""The company wholly under ``taxation``: what it files and what it is reminded of. Everything the run writes
		is rolled back, so that the other run starts from the same company."""
		frappe.db.savepoint("ist_years_test")
		try:
			with ExitStack() as stack:
				if taxation is Taxation.IST:
					for year in (PRIOR_YEAR, YEAR):
						stack.enter_context(helpers.ist_year(COMPANY, year))
				helpers.make_mapping(COMPANY)
				self.file_the_previous_year(taxation)
				self.book_the_year()
				self.assert_the_run_is(taxation)
				return self.seen()
		finally:
			frappe.db.rollback(save_point="ist_years_test")

	def file_the_previous_year(self, taxation: Taxation) -> None:
		"""Each month of the previous year filed with its Kz 83 as stored, at the taxation of the run."""
		for month in range(1, 13):
			helpers.insert_record(
				"VAT Return",
				name=f"UStVA-{ABBR}-{PRIOR_YEAR}-{month:02d}",
				company=COMPANY,
				year=PRIOR_YEAR,
				rhythm="monthly",
				period_index=month,
				taxation=taxation.value,
				kz83=KZ83,
				sondervorauszahlung=0,
				status="Abgegeben",
				docstatus=1,
			)

	def book_the_year(self) -> None:
		"""An intra-community delivery in January of the year, which the Zusammenfassende Meldung for January
		reports."""
		helpers.post_sales_invoice(
			COMPANY,
			f"RE-{ABBR}-1",
			EU_CUSTOMER,
			f"{YEAR}-01-12",
			[(self.accounts["1400"], EU_DELIVERY, 0), (self.accounts["8125"], 0, EU_DELIVERY)],
			items=[(self.accounts["8125"], EU_DELIVERY)],
		)

	def assert_the_run_is(self, taxation: Taxation) -> None:
		settings = frappe.get_doc("VAT Return Settings", COMPANY)
		filed = frappe.get_all(
			"VAT Return", filters={"company": COMPANY, "year": PRIOR_YEAR}, pluck="taxation"
		)
		self.assertEqual(
			(
				settings.taxation_for(PRIOR_YEAR),
				settings.taxation_for(YEAR),
				frappe.db.get_value(MAPPING, COMPANY, "taxation"),
				set(filed),
				len(filed),
			),
			(taxation, taxation, taxation.value, {taxation.value}, 12),
		)

	def seen(self) -> dict:
		with self.freeze_time(TODAY):
			form = frappe.get_doc({"doctype": EXTENSION, "company": COMPANY, "year": YEAR}).insert()
			form.calculate()
			form.reload()
			ust1h = form.nutzdaten(HERSTELLER_ID)
			_, rows = execute({"company": COMPANY, "horizon": HORIZON})
			with patch.object(frappe, "sendmail") as sendmail:
				self.assertTrue(deadlines.remind(COMPANY, date.fromisoformat(TODAY[:10])))
		self.assertNotEqual(money(form.sondervorauszahlung), money(0))
		mail = sendmail.call_args.kwargs
		reminded = frappe.get_all(
			"Deadline Reminder",
			filters={"company": COMPANY},
			fields=["kind", "period_label", "due_date"],
			order_by="due_date, kind, period_label",
		)
		for kind in (VA, SVZ, ZM, *ANNUAL):
			with self.subTest(kind=kind):
				self.assertIn(kind, {row["kind"] for row in rows})
				self.assertIn(kind, {row.kind for row in reminded})
		self.assertIn((ZM, f"Januar {YEAR}"), {(row["kind"], row["period_label"]) for row in rows})
		return {
			"form": {field: plain(form.get(field)) for field in FORM_FIELDS},
			"base": [
				(row.period_label, row.period_code, row.vat_return, money(row.kz83), money(row.kz39))
				for row in form.base_rows
			],
			"ust1h": ust1h,
			"offene_fristen": [{key: plain(value) for key, value in row.items()} for row in rows],
			"reminder": [(row.kind, row.period_label, row.due_date) for row in reminded],
			"mail": (mail["recipients"], mail["subject"], mail["message"], mail["args"]["text"]),
		}

	def test_the_dauerfrist_and_the_deadlines_bei_ist_are_those_under_soll(self):
		under_soll = self.run_as(Taxation.SOLL)
		bei_ist = self.run_as(Taxation.IST)
		self.assertEqual(bei_ist, under_soll)
		self.assertEqual(
			(money(under_soll["form"]["base"]), money(under_soll["form"]["sondervorauszahlung"])),
			(money(KZ83 * 12), money(KZ83 * 12 / 11)),
		)
		self.assertIn((SVZ, str(YEAR), MOVED_DUE), under_soll["reminder"])
		self.assertIn("<Kz38>1200</Kz38>", under_soll["ust1h"])

	def test_the_holiday_moves_the_sondervorauszahlung_in_every_year_the_twin_may_run_in(self):
		"""The holiday lies on the day the Sondervorauszahlung falls due and moves it, whatever weekday 10 February
		of the year is, so that a year change needs no edit of this test."""
		for year in range(YEAR, YEAR + CALENDAR_CYCLE):
			holiday, moved_due = holiday_and_moved_due(year)
			with self.subTest(year=year):
				self.assertEqual(
					(sondervorauszahlung_deadline(year), sondervorauszahlung_deadline(year, {holiday})),
					(holiday, moved_due),
				)
