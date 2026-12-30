"""The Annual Filing Settings of a company: what its year-end filings read beyond the ledger and the company's identity.

The rules are in annual_filing_settings/rules.py. This controller reads the rows into the values of the rules and
refuses what the forms would not take. The identity of the company, its legal form, seat, register, address,
Steuernummern, shareholders, managing directors and Betriebsstätten, is ERP-Germany's and is read by
steuerbote/steuerbote/company_identity.py; the settings keep none of it.
"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import date
from decimal import Decimal
from enum import StrEnum

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, cstr, escape_html, flt, formatdate, getdate

from steuerbote.steuerbote import company_identity
from steuerbote.steuerbote.doctype.annual_filing_settings import rules

# A Period Closing Voucher closes the result only into such an account (check_closing_account of ERPNext 16).
CLOSING_ROOT_TYPES = ("Liability", "Equity")


class AnnualFilingSettings(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from steuerbote.steuerbote.doctype.annual_filing_carry_forward.annual_filing_carry_forward import (
			AnnualFilingCarryForward,
		)
		from steuerbote.steuerbote.doctype.annual_filing_employment_type.annual_filing_employment_type import (
			AnnualFilingEmploymentType,
		)
		from steuerbote.steuerbote.doctype.annual_filing_holding.annual_filing_holding import (
			AnnualFilingHolding,
		)
		from steuerbote.steuerbote.doctype.annual_filing_prepayment.annual_filing_prepayment import (
			AnnualFilingPrepayment,
		)
		from steuerbote.steuerbote.doctype.annual_filing_size_class.annual_filing_size_class import (
			AnnualFilingSizeClass,
		)
		from steuerbote.steuerbote.doctype.annual_filing_trade_tax_rate.annual_filing_trade_tax_rate import (
			AnnualFilingTradeTaxRate,
		)
		from steuerbote.steuerbote.doctype.annual_filing_year.annual_filing_year import AnnualFilingYear

		accounting_standard: DF.Literal["HAOE", "HGBM", "AO"]
		advisor_clerk: DF.Data | None
		advisor_client_number: DF.Data | None
		advisor_details: DF.Data | None
		advisor_first_name: DF.Data | None
		advisor_name: DF.Data | None
		advisor_phone: DF.Data | None
		advisor_street: DF.Data | None
		advisor_town: DF.Data | None
		carry_forwards: DF.Table[AnnualFilingCarryForward]
		closing_account: DF.Link | None
		commercial_finance_book: DF.Link | None
		company: DF.Link
		excluded_employment_types: DF.Table[AnnualFilingEmploymentType]
		holding_267a_3: DF.Check
		holdings: DF.Table[AnnualFilingHolding]
		income_tax_review_note: DF.SmallText | None
		income_tax_review_on: DF.Date | None
		kleinst_mode: DF.Literal["Hinterlegung", "Veröffentlichung"]
		prepayments: DF.Table[AnnualFilingPrepayment]
		section_8b_7: DF.Check
		section_8b_7_confirmed_on: DF.Date | None
		section_8b_7_note: DF.SmallText | None
		size_history: DF.Table[AnnualFilingSizeClass]
		tax_finance_book: DF.Link | None
		trade_tax_rates: DF.Table[AnnualFilingTradeTaxRate]
		years: DF.Table[AnnualFilingYear]
	# end: auto-generated types

	def validate(self) -> None:
		self.keep_adoption_dates()
		with settings_errors():
			self.normalize_identifiers()
			self.check_texts()
			for table, check in self.table_checks().items():
				if self.is_complete(table):
					check()
			self.check_small_business()
		self.check_closing_account()
		self.check_employment_types()
		self.sort_tables()

	def table_checks(self) -> dict[str, Callable[[], None]]:
		"""The checks of each table, which read every row of it."""
		return {
			"years": lambda: rules.check_years(self.get_years()),
			"trade_tax_rates": lambda: rules.check_trade_tax_rates(self.get_trade_tax_rates()),
			"holdings": lambda: rules.check_holdings(self.get_holdings()),
			"prepayments": lambda: rules.check_prepayments(self.get_prepayments()),
			"carry_forwards": lambda: rules.check_carry_forwards(self.get_carry_forwards()),
			"size_history": lambda: rules.check_size_history(self.get_size_history()),
			"excluded_employment_types": lambda: rules.check_employment_types(
				self.employment_types_not_counted()
			),
		}

	def is_complete(self, table: str) -> bool:
		"""Whether every row of a table has its mandatory values. Saving checks them only after validate, and that check
		names a row that lacks one, so the rules of a table wait for it."""
		meta = frappe.get_meta(self.meta.get_field(table).options)
		required = [field.fieldname for field in meta.fields if field.reqd]
		return all(cstr(row.get(name)).strip() for row in self.get(table) for name in required)

	def keep_adoption_dates(self) -> None:
		"""Only the Jahresabschluss writes the day of its Feststellung, through record_adoption: a save keeps the stored
		day, and a year that holds one keeps its row."""
		if self.flags.recording_adoption:
			return
		before = self.get_doc_before_save()
		stored = {
			cint(row.year): row.adopted_on for row in (before.years if before else []) if row.adopted_on
		}
		kept = {cint(row.year) for row in self.years}
		for year in sorted(set(stored) - kept):
			frappe.throw(
				_(
					"The year {0} holds the Feststellung of its Jahresabschluss on {1}, which only cancelling the "
					"Jahresabschluss removes."
				).format(year, formatdate(stored[year])),
				title=_("Annual Filing Settings"),
			)
		for row in self.years:
			row.adopted_on = stored.get(cint(row.year))

	def normalize_identifiers(self) -> None:
		"""Keep the Amtlicher Gemeindeschlüssel as the forms take it, without blanks."""
		for row in (*self.trade_tax_rates, *self.prepayments):
			row.ags = rules.normalized_ags(row.ags) if cstr(row.ags).strip() else None

	def check_texts(self) -> None:
		"""Refuse a text that the forms would not take, before a filing reads it."""
		for fieldname, length in rules.TEXT_LENGTHS.items():
			rules.elster_text(self.get(fieldname), _(self.meta.get_label(fieldname)), length)

	def check_small_business(self) -> None:
		"""A year in which the tax regime of the company in ERP-Germany makes it a Kleinunternehmer has no
		Umsatzsteuererklärung the Finanzamt could ask for early; a year whose regime is unknown is not refused."""
		if not self.company:
			return
		for year in self.get_years():
			if year.early_request_ust:
				status = company_identity.year_regime(self.company, year.year).status
				small = (
					None
					if status is company_identity.YearStatus.UNKNOWN
					else status is company_identity.YearStatus.SMALL
				)
				rules.check_small_business(year, small)

	def check_closing_account(self) -> None:
		"""The closing account is one that a Period Closing Voucher of the company takes."""
		if not self.closing_account:
			return
		account = frappe.db.get_value(
			"Account", self.closing_account, ["company", "root_type", "is_group", "disabled"], as_dict=True
		)
		if (
			not account
			or account.company != self.company
			or account.root_type not in CLOSING_ROOT_TYPES
			or account.is_group
			or account.disabled
		):
			frappe.throw(
				_(
					"The closing account {0} must be a Liability or Equity account of {1} that takes postings, as the "
					"Period Closing Voucher requires."
				).format(escape_html(self.closing_account), escape_html(cstr(self.company))),
				title=_("Annual Filing Settings"),
			)

	def check_employment_types(self) -> None:
		"""Where HRMS is installed, the Employment Types listed exist."""
		if not frappe.db.exists("DocType", "Employment Type"):
			return
		for name in self.employment_types_not_counted():
			if not frappe.db.exists("Employment Type", name):
				frappe.throw(
					_("There is no Employment Type {0}.").format(escape_html(name)),
					title=_("Annual Filing Settings"),
				)

	def sort_tables(self) -> None:
		"""Keep the rows of the tables by year in the order of their years, whatever order they were entered in."""
		for table, key in (
			("years", lambda row: cint(row.year)),
			("trade_tax_rates", lambda row: (cstr(row.ags), cint(row.year))),
			("holdings", lambda row: (cint(row.year), cstr(row.holding_name).casefold())),
			("prepayments", lambda row: (cint(row.year), cstr(row.due_date), cstr(row.tax))),
			("carry_forwards", lambda row: (cstr(row.as_of), cstr(row.kind))),
			("size_history", lambda row: cstr(row.fiscal_year_end)),
		):
			self.get(table).sort(key=key)
			for index, row in enumerate(self.get(table), start=1):
				row.idx = index

	def record_adoption(self, year: int, adopted_on: date | None) -> None:
		"""Write the day the shareholders adopted the Jahresabschluss of the fiscal year ending in ``year``, or clear it
		with None. The Jahresabschluss calls it on submit and on cancel, after its own permission check."""
		row = next((row for row in self.years if cint(row.year) == year), None)
		if row is None:
			row = self.append("years", {"year": year})
		row.adopted_on = adopted_on
		self.flags.recording_adoption = True
		try:
			self.save(ignore_permissions=True)
		finally:
			self.flags.recording_adoption = False

	def get_years(self) -> list[rules.YearSettings]:
		with settings_errors():
			return [
				rules.YearSettings(
					cint(row.year),
					advisor_prepares=bool(cint(row.advisor_prepares)),
					early_request_ust=_date(row.early_request_ust),
					early_request_kst=_date(row.early_request_kst),
					early_request_gewst=_date(row.early_request_gewst),
					adopted_on=_date(row.adopted_on),
					exempt_264_3=bool(cint(row.exempt_264_3)),
					exempt_264_3_reason=_text(row.exempt_264_3_reason),
					no_vat_return=bool(cint(row.no_vat_return)),
					no_vat_return_reason=_text(row.no_vat_return_reason),
					no_vat_return_note=_text(row.no_vat_return_note),
				)
				for row in self.years
			]

	def year_settings(self, year: int) -> rules.YearSettings | None:
		return rules.year_settings(self.get_years(), year)

	def get_trade_tax_rates(self) -> list[rules.TradeTaxRate]:
		with settings_errors():
			return [
				rules.TradeTaxRate(
					ags=row.ags,
					year=cint(row.year),
					hebesatz=_decimal(row.hebesatz),
					source=row.source,
					source_date=_date(row.source_date),
				)
				for row in self.trade_tax_rates
			]

	def hebesatz(self, ags: str, year: int) -> rules.TradeTaxRate | None:
		return rules.hebesatz_of(self.get_trade_tax_rates(), ags, year)

	def get_holdings(self) -> list[rules.Holding]:
		with settings_errors():
			return [
				rules.Holding(
					name=row.holding_name,
					year=cint(row.year),
					percent_on_1_january=_optional_decimal(row.percent_on_1_january),
					percent_at_start_of_ez=_optional_decimal(row.percent_at_start_of_ez),
					bought_on=_date(row.bought_on),
					sold_on=_date(row.sold_on),
					identifier=_text(row.identifier),
					country=row.country or None,
				)
				for row in self.holdings
			]

	def get_prepayments(self) -> list[rules.Prepayment]:
		with settings_errors():
			return [
				rules.Prepayment(
					tax=row.tax,
					year=cint(row.year),
					due_date=getdate(row.due_date),
					amount=_decimal(row.amount),
					notice_date=_date(row.notice_date),
					ags=_text(row.ags),
				)
				for row in self.prepayments
			]

	def get_carry_forwards(self) -> list[rules.CarryForward]:
		with settings_errors():
			return [
				rules.CarryForward(
					kind=row.kind,
					as_of=getdate(row.as_of),
					amount=_decimal(row.amount),
					notice_date=_date(row.notice_date),
					confirmed=bool(cint(row.confirmed)),
				)
				for row in self.carry_forwards
			]

	def get_size_history(self) -> list[rules.SizeRecord]:
		with settings_errors():
			return [
				rules.SizeRecord(
					fiscal_year_end=getdate(row.fiscal_year_end),
					size_class=row.size_class,
					source=row.source,
					balance_sheet_total=_optional_decimal(row.balance_sheet_total),
					revenue=_optional_decimal(row.revenue),
					employees=_optional_decimal(row.employees),
					reason=_text(row.reason),
				)
				for row in self.size_history
			]

	def employment_types_not_counted(self) -> list[str]:
		"""The Employment Types whose employees stay out of the headcount of § 267 Abs. 5 HGB."""
		return [cstr(row.employment_type).strip() for row in self.excluded_employment_types]


def settings_of(company: str) -> AnnualFilingSettings | None:
	"""The Annual Filing Settings of a company, or None when it has none."""
	if not frappe.db.exists("Annual Filing Settings", company):
		return None
	return frappe.get_doc("Annual Filing Settings", company)


def record_adoption(company: str, year: int, adopted_on: date | None) -> None:
	"""Write or clear the Feststellung of the Jahresabschluss of ``year`` in the settings of the company."""
	settings = settings_of(company)
	if settings is None:
		frappe.throw(
			_("Enter the Annual Filing Settings of {0} first.").format(escape_html(company)),
			title=_("Annual Filing Settings"),
		)
	settings.record_adoption(year, adopted_on)


@contextmanager
def settings_errors() -> Iterator[None]:
	"""Show a broken rule as a message in the language of the user, with the options it names translated."""
	try:
		yield
	except rules.SettingsError as error:
		values = [
			_(str(value))
			if isinstance(value, StrEnum)
			else escape_html(value)
			if isinstance(value, str)
			else value
			for value in error.values
		]
		frappe.throw(_(error.template).format(*values), title=_("Annual Filing Settings"))


def _text(value: object) -> str | None:
	return cstr(value).strip() or None


def _date(value: object) -> date | None:
	"""A date field as a date; getdate of nothing would give today."""
	return getdate(value) if value else None


def _decimal(value: object) -> Decimal:
	return Decimal(str(flt(value)))


def _optional_decimal(value: object) -> Decimal | None:
	return None if value is None or value == "" else _decimal(value)
