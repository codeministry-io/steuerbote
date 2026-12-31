from collections.abc import Iterator
from contextlib import contextmanager
from decimal import Decimal

import frappe
from frappe import _
from frappe.contacts.doctype.address.address import get_default_address
from frappe.model.document import Document
from frappe.utils import cint, cstr, escape_html, flt, formatdate, getdate

from steuerbote import identity_upgrade, prior_filings
from steuerbote.elster import ustva_xml, zm_xml
from steuerbote.setup import rhythm, start
from steuerbote.steuerbote import company_identity
from steuerbote.steuerbote.doctype.vat_return import bridge
from steuerbote.steuerbote.doctype.vat_return_settings import rules
from steuerbote.ustva import Rhythm, Taxation
from steuerbote.zm.rhythm import Rule as ZmRule

SONDERVORAUSZAHLUNG_WITHOUT_DAUERFRIST = (
	"The Sondervorauszahlung of {0} requires the Dauerfristverlängerung of that year, which the tax regime of {1} on {2} "
	"does not state."
)
# Shown wherever the own USt-IdNr. is needed while vat_id_in_doubt holds; names no number.
VAT_ID_IN_DOUBT = (
	"The own USt-IdNr. that Steuerbote 0.16 held for {0} differs from the Tax ID of the company, so Steuerbote cannot "
	"tell which one the company files under; the Zusammenfassende Meldung and the confirmations of USt-IdNrn. wait. "
	"Enter the right one as a tax registration of the kind VAT ID on the tab Legal and Tax of the company, or confirm "
	"the Tax ID with „Keep the Tax ID“ under Automatic VAT ID Check in Steuerbote einrichten."
)
FOUNDING_YEARS_MONTHLY = (
	"{0} began on {1}, and from 2027 the month is the Voranmeldungszeitraum in the year a company begins and the next "
	"(§ 18 Absatz 2 Satz 4 UStG; the exception of Satz 6 ended with 2026), but the settings give the quarter in {2}. "
	"Keep it only if the Finanzamt set it."
)
MESSAGES = (SONDERVORAUSZAHLUNG_WITHOUT_DAUERFRIST, VAT_ID_IN_DOUBT, FOUNDING_YEARS_MONTHLY)


class VATReturnSettings(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from steuerbote.steuerbote.doctype.vat_return_period_rule.vat_return_period_rule import (
			VATReturnPeriodRule,
		)
		from steuerbote.steuerbote.doctype.vat_return_prepayment.vat_return_prepayment import (
			VATReturnPrepayment,
		)
		from steuerbote.steuerbote.doctype.zm_rule.zm_rule import ZMRule

		books_start: DF.Date | None
		chart: DF.Literal["SKR03", "SKR04", "Eigener Kontenrahmen"]
		city: DF.Data | None
		company: DF.Link
		comparison_threshold_amount: DF.Currency
		comparison_threshold_percent: DF.Percent
		deadline_recipients: DF.SmallText | None
		email: DF.Data | None
		filer_name: DF.Data | None
		late_documents: DF.Literal["Corrected Return", "Current Period"]
		max_confirmation_age: DF.Int
		period_basis: DF.Literal["By Service Date", "By Posting Date"]
		period_rules: DF.Table[VATReturnPeriodRule]
		phone: DF.Data | None
		postal_code: DF.Data | None
		prepayments: DF.Table[VATReturnPrepayment]
		reminder_days: DF.Int
		statutory_tax: DF.Literal["From the Base in Full Euros", "As Booked"]
		street: DF.Data | None
		teilnehmernummer: DF.Data | None
		tolerance: DF.Currency
		vat_id_change_delay: DF.Int
		vat_id_check_german: DF.Check
		vat_id_check_on_change: DF.Check
		vat_id_check_suppliers: DF.Check
		vat_id_goods_max_age: DF.Int
		vat_id_invoice_goods: DF.Literal["Block", "Warn", "Off"]
		vat_id_invoice_services: DF.Literal["Block", "Warn", "Off"]
		vat_id_renewal: DF.Check
		zm_rules: DF.Table[ZMRule]
	# end: auto-generated types

	def onload(self) -> None:
		self.set_onload("filed_periods", filed_periods(self.company))

	def validate(self) -> None:
		self.set_datenlieferant()
		self.check_for_elster()
		self.set_teilnehmernummer()
		self.sort_period_rules()
		self.sort_zm_rules()
		with settings_errors():
			rules.check_period_rules(self.get_period_rules())
			rules.check_prepayments(self.get_prepayments())
			rules.check_zm_rules(self.get_zm_rules())
		self.check_sondervorauszahlungen()
		self.check_founding_years()
		self.check_books_start()
		self.check_reminder()

	def check_founding_years(self) -> None:
		"""A warning where a company that began after 2026 files quarterly in its first two years (founding_years_values);
		the save goes through, since the Finanzamt may have set the quarter."""
		values = founding_years_values(self.company, self.get_period_rules())
		if values:
			frappe.msgprint(
				_(FOUNDING_YEARS_MONTHLY).format(*values),
				title=_("Voranmeldungszeitraum"),
				indicator="orange",
			)

	def check_sondervorauszahlungen(self) -> None:
		"""A Sondervorauszahlung comes with the Dauerfristverlängerung of its year (§ 47 Abs. 1 UStDV), which the tax
		regime of the company states: a message where the regime of the first day of the year says there is none or is
		unknown. It does not refuse the save, since filing the Antrag writes the amount before the regime may show the
		extension; the last Voranmeldung of the year holds until both agree (ustva.obligations.regime_hints)."""
		for prepayment in self.get_prepayments():
			if not prepayment.sondervorauszahlung:
				continue
			day = company_identity.extension_day(self.company, prepayment.year)
			regime = company_identity.regime(self.company, day)
			if regime is None:
				message = _(company_identity.REGIME_UNKNOWN).format(
					escape_html(self.company), frappe.format(day, "Date")
				)
			elif not regime.permanent_extension:
				message = (
					_(SONDERVORAUSZAHLUNG_WITHOUT_DAUERFRIST).format(
						prepayment.year, escape_html(self.company), frappe.format(day, "Date")
					)
					+ " "
					+ company_identity.maintain(self.company)
				)
			else:
				continue
			frappe.msgprint(message, title=_("VAT Return Settings"), indicator="orange")

	def check_reminder(self) -> None:
		"""Every line of the recipients of the reminder is an e-mail address, so that a typo does not silently mean no
		reminder; without a default outgoing e-mail account the reminder reaches nobody, which the save says."""
		from steuerbote.steuerbote import deadlines

		if self.deadline_recipients is not None and not isinstance(self.deadline_recipients, str):
			frappe.throw(_("The recipients of the reminder are text: one address per line."))
		invalid = deadlines.invalid_recipients(self.deadline_recipients)
		if invalid:
			frappe.throw(
				_(
					"These lines of the recipients of the reminder are no e-mail addresses: {0}. Enter one address per line."
				).format(escape_html(", ".join(invalid)))
			)
		if (self.deadline_recipients or "").strip() and not deadlines.outgoing_account():
			frappe.msgprint(
				_(
					"The site has no default outgoing e-mail account, so the reminder of the deadlines reaches nobody. Set one up as an Email Account, and review the Email Queue before: every mail waiting there goes out with it."
				),
				indicator="orange",
			)

	def check_books_start(self) -> None:
		"""The books start on the first day of a month (steuerbote/setup/start.py), after no period a VAT Return filed
		through Steuerbote holds and on no period entered as filed before Steuerbote."""
		if not self.books_start:
			return
		day = getdate(self.books_start)
		try:
			start.check_start(day)
		except start.StartError as error:
			frappe.throw(_(error.template).format(*error.values))
		filed = frappe.get_all(
			"VAT Return",
			filters={"company": self.company, "docstatus": 1, "from_date": ["<", day]},
			fields=["name", "period_label"],
			order_by="from_date desc",
			limit=1,
		)
		if filed:
			frappe.throw(
				_(
					"{0} files {1} through Steuerbote, so the books of the company cannot start after it."
				).format(filed[0].name, filed[0].period_label)
			)
		later = [
			filed
			for filed in prior_filings.prior_filings(self.company)
			if not start.before_start(filed.period.start, day)
		]
		if later:
			frappe.throw(
				_(
					"{0} enters {1} as filed before Steuerbote: the books of the company start after that period."
				).format(later[0].name, later[0].period.label)
			)

	def set_datenlieferant(self) -> None:
		"""Fill an empty part of the Datenlieferant from the company and its address; what the user entered stays."""
		if self.company:
			self.update(bridge.datenlieferant_defaults(self, company_contact(self.company)))

	def check_for_elster(self) -> None:
		"""Refuse a Datenlieferant that ELSTER would not take, before the first file is made."""
		with xml_errors(_("VAT Return Settings")):
			for attribute, field in ustva_xml.DATENLIEFERANT.items():
				ustva_xml.elster_text(
					self.get(bridge.DATENLIEFERANT_FIELDS[attribute]), field.label, field.length
				)

	def set_teilnehmernummer(self) -> None:
		"""The Teilnehmernummer the BZSt assigned for the Zusammenfassende Meldung, as its Nutzdaten write it."""
		with xml_errors(_("VAT Return Settings")):
			self.teilnehmernummer = zm_xml.teilnehmernummer(self.teilnehmernummer)

	def sort_period_rules(self) -> None:
		self.period_rules.sort(key=lambda row: (cint(row.year), cint(row.valid_from_month)))
		for index, row in enumerate(self.period_rules, start=1):
			row.idx = index

	def sort_zm_rules(self) -> None:
		self.zm_rules.sort(key=lambda row: (cint(row.year), cint(row.valid_from_month)))
		for index, row in enumerate(self.zm_rules, start=1):
			row.idx = index

	def rhythm_for(self, year: int, month: int) -> Rhythm:
		"""The Voranmeldungszeitraum of a month."""
		with settings_errors():
			return rules.rhythm_for(self.get_period_rules(), year, month)

	def taxation_for(self, year: int) -> Taxation:
		"""The Besteuerung of a calendar year, Soll or Ist, as the tax regime of the company in ERP-Germany says
		(company_identity.year_taxation); TaxationUnsettled where it does not. Every place that needs it passes the
		year of its period."""
		return company_identity.year_taxation(self.company, cint(year))

	def sondervorauszahlung(self, year: int) -> Decimal:
		"""The Sondervorauszahlung of the year, deducted in Kz 39 of its last Voranmeldung."""
		with settings_errors():
			return rules.sondervorauszahlung(self.get_prepayments(), year)

	def get_period_rules(self) -> list[rules.PeriodRule]:
		"""The rows as rules; the earliest is the first rule of the company, which may start in any month where the
		company begins its activity in its year (rules.begins_its_activity)."""
		starts = [(cint(row.year), cint(row.valid_from_month)) for row in self.period_rules]
		first = min(starts, default=None)
		if first is not None and not self._begins_its_activity(first[0]):
			first = None
		return [
			rules.PeriodRule(cint(row.year), row.rhythm, cint(row.valid_from_month), first=start == first)
			for row, start in zip(self.period_rules, starts, strict=True)
		]

	def _begins_its_activity(self, year: int) -> bool:
		established = frappe.db.get_value("Company", self.company, "date_of_establishment")
		filed_before = bool(
			self.company
			and frappe.db.exists("VAT Return", {"company": self.company, "year": ["<", year], "docstatus": 1})
		)
		return rules.begins_its_activity(
			year, getdate(established).year if established else None, filed_before
		)

	def get_zm_rules(self) -> list[ZmRule]:
		"""The rhythm of the Zusammenfassende Meldung as the rules of steuerbote.zm.rhythm."""
		with settings_errors():
			return [
				rules.zm_rule(
					cint(row.year), cint(row.valid_from_month), row.rhythm, bool(cint(row.services_monthly))
				)
				for row in self.zm_rules
			]

	def get_prepayments(self) -> list[rules.Prepayment]:
		return [
			rules.Prepayment(cint(row.year), sondervorauszahlung=Decimal(str(flt(row.sondervorauszahlung))))
			for row in self.prepayments
		]


def own_vat_id(company: str) -> str | None:
	"""The company's own German USt-IdNr. as the confirmations and the Zusammenfassende Meldung write it: what
	ERP-Germany names as the company's VAT ID today (company_identity.vat_id) where it is a German USt-IdNr. with a check
	digit that fits, by the check of erp_germany.tax_ids; None otherwise, since the BZSt and ERiC refuse any other, and
	None while vat_id_in_doubt holds. A confirmation and a ZM go out today, so the day is today's."""
	if not company or not frappe.db.exists("Company", company) or vat_id_in_doubt(company):
		return None
	value = company_identity.vat_id(company, getdate())
	if not value or frappe.get_attr(f"{company_identity.TAX_IDS}.validate")("vat_id", value):
		return None
	return "".join(value.split()).upper()


def vat_id_in_doubt(company: str) -> bool:
	"""Whether the own USt-IdNr. an operator entered in Steuerbote 0.16 differs from the one ERP-Germany gives today. The
	move writes the entered number into a VAT ID registration, and then the two agree; they differ only where the move
	reported a conflict (the company named another one). While they differ, own_vat_id gives none."""
	entered = _compact_vat_id(identity_upgrade.old_entered_vat_id(company))
	if not entered:
		return False
	return entered != _compact_vat_id(company_identity.vat_id(company, getdate()))


def _compact_vat_id(value: object) -> str:
	return "".join(cstr(value).split()).upper()


def steuerbote_own_vat_id(company: str) -> str | None:
	"""own_vat_id for the print formats (jinja.methods): ERPNext's Tax ID, which every user of the company may read."""
	return own_vat_id(company)


def filed_periods(company: str) -> list[str]:
	"""The periods of the company with a filed VAT Return, in the order of the periods."""
	if not company:
		return []
	returns = frappe.get_all(
		"VAT Return",
		filters={"company": company, "docstatus": 1, "status": "Abgegeben"},
		fields=["period_label", "from_date"],
		order_by="from_date asc",
	)
	return list(dict.fromkeys(row.period_label for row in returns if row.period_label))


def company_contact(company: str) -> dict[str, str | None]:
	"""The name, phone and email of a company and the street, postal code and town of its address, under the
	names of the Datenlieferant; phone and email come from the address where the company has none.

	The address is the one get_default_address of Frappe picks among those linked to the company: its primary
	address, else any of them.
	"""
	record = frappe.db.get_value("Company", company, ["company_name", "phone_no", "email"], as_dict=True)
	name = get_default_address("Company", company)
	address = (
		frappe.db.get_value(
			"Address", name, ["address_line1", "pincode", "city", "phone", "email_id"], as_dict=True
		)
		if name
		else None
	)
	record, address = record or {}, address or {}
	return {
		"name": record.get("company_name"),
		"street": address.get("address_line1"),
		"postal_code": address.get("pincode"),
		"city": address.get("city"),
		"phone": record.get("phone_no") or address.get("phone"),
		"email": record.get("email") or address.get("email_id"),
	}


@contextmanager
def settings_errors() -> Iterator[None]:
	"""Show a broken rule as a message in the language of the user."""
	try:
		yield
	except rules.SettingsError as error:
		frappe.throw(_(error.template).format(*error.values), title=_("VAT Return Settings"))


@contextmanager
def xml_errors(title: str) -> Iterator[None]:
	"""Show a value that ELSTER does not take as a message in the language of the user."""
	try:
		yield
	except ustva_xml.XmlError as error:
		label = _(error.label) if error.label else ""
		frappe.throw(_(error.template).format(*error.values, label=label), title=title)


def founding_years_values(company: str, period_rules) -> tuple[str, str, str] | None:
	"""The values of the warning FOUNDING_YEARS_MONTHLY for the years of rhythm.quarterly_in_founding_years, or None."""
	began = frappe.db.get_value("Company", company, "date_of_establishment") if company else None
	years = rhythm.quarterly_in_founding_years(period_rules, getdate(began) if began else None)
	if not years:
		return None
	return (company, formatdate(began), ", ".join(str(year) for year in years))
