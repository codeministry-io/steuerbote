"""The ledger of the Voranmeldung by Voranmeldungszeitraum, as steuerbote.ustva.assignment places it.

The VAT Return Settings of a company say how a booking finds its period (period_basis: by the date of the supply
or by the posting date) and what happens to a booking for a period already filed (late_documents: it stays there
for a corrected return, or it goes to the period open when it was booked). A period counts as filed with the
records that file its returns (transmission.filings: a Senden that ELSTER accepted or whose outcome is unknown,
or the note of a filing outside Steuerbote), the first and the latest of them by the time they were recorded.

VatLedger reads the bookings of a time once (ledger.load_bookings) and gives the ledger lines of each period in
it, the late bookings, the vouchers a period reports (reported_between) and, for a filed period, which Kennzahlen the
ledger gives other amounts today than the return filed for it. The Voranmeldung, its report UStVA Kennzahlen and the
Umsatzsteuererklärung read their lines here, so a year is the sum of its periods under the same rule.

A company whose books in ERPNext start in the middle of its life (books_start of the settings, steuerbote/setup/start.py)
filed the periods before the start outside Steuerbote, from other books, and records them as VAT Return Prior Filings.
Each period before the start counts as filed before any booking in ERPNext (assignment.filed_outside), whatever day it
was filed on: none of these bookings is in its return, so one that belongs there needs a corrected return where the
period was filed, or goes to the period open when it was booked; it never lands in such a period unnoticed.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

import frappe
from frappe.model.document import Document
from frappe.utils import cint, get_datetime

from steuerbote import prior_filings
from steuerbote.ledger import load_bookings
from steuerbote.steuerbote.doctype.elster_transmission.transmission import filings as filing_records
from steuerbote.steuerbote.doctype.vat_return_settings import rules
from steuerbote.ustva import LedgerLine, Period, Rhythm
from steuerbote.ustva.assignment import (
	DEFAULT_BASIS,
	DEFAULT_TREATMENT,
	INVOICE_DATE_KENNZAHLEN,
	Assignment,
	Filing,
	LateTreatment,
	PeriodBasis,
	Placement,
	filed_outside,
	periods_with_the_books,
	settled,
)

VAT_RETURN = "VAT Return"
KENNZAHL = "VAT Return Kennzahl"
SETTINGS = "VAT Return Settings"
MAPPING = "VAT Return Mapping"
MAPPING_RULE = "VAT Return Mapping Rule"
FILED = "Abgegeben"


@dataclass(frozen=True, slots=True)
class Reported:
	"""The vouchers a time reports, by voucher key such as „Payment Entry:ZE-1“, as VatLedger.reported_between gives
	them: ``vouchers`` with a booking that is no cancellation placed in the time, ``held`` every voucher of the ledger.
	The reader of the payments received bei Ist-Versteuerung takes the vouchers of a period by them
	(invoices.load_receipts), so that it checks exactly the payments whose move the ledger lines of the period hold."""

	start: date
	end: date
	vouchers: frozenset[str]
	held: frozenset[str]

	def reads(self, voucher: str, posting_date: date) -> bool:
		"""Whether the time reports the voucher: as the ledger placed it, or by its posting date for a voucher the ledger
		does not hold, which books on no account with a number."""
		if voucher in self.held:
			return voucher in self.vouchers
		return self.start <= posting_date <= self.end

	def names(self, doctype: str) -> list[str]:
		"""The names of the vouchers of ``doctype`` the time reports."""
		prefix = f"{doctype}:"
		return sorted(voucher.removeprefix(prefix) for voucher in self.vouchers if voucher.startswith(prefix))


def basis_of(settings: Document | None) -> PeriodBasis:
	"""The basis of the settings; settings saved before the field existed take the default."""
	return PeriodBasis((settings and settings.get("period_basis")) or DEFAULT_BASIS)


def treatment_of(settings: Document | None) -> LateTreatment:
	return LateTreatment((settings and settings.get("late_documents")) or DEFAULT_TREATMENT)


def filings(company: str, years: Iterable[int]) -> list[Filing]:
	"""When the Voranmeldungszeiträume of the company in these years were filed, first and latest."""
	returns = frappe.get_all(
		VAT_RETURN,
		filters={"company": company, "year": ["in", list(years)]},
		fields=["name", "year", "rhythm", "period_index"],
	)
	periods = {
		entry.name: Period(cint(entry.year), Rhythm(entry.rhythm), cint(entry.period_index))
		for entry in returns
	}
	times: dict[Period, list] = {}
	for record in filing_records(VAT_RETURN, list(periods)):
		if record.finished_at:
			times.setdefault(periods[record.document], []).append(get_datetime(record.finished_at))
	return [Filing(period, min(found), max(found)) for period, found in times.items()]


class VatLedger:
	"""The bookings of the company from ``start`` to ``end`` placed into the Voranmeldungszeiträume of these years by
	its settings; the accounts of Kz 41, 42 and 21 in its VAT Return Mapping keep the posting date. A company
	without settings has no periods and counts every booking by its date with the defaults."""

	def __init__(self, company: str, start: date, end: date) -> None:
		settings = frappe.get_doc(SETTINGS, company) if frappe.db.exists(SETTINGS, company) else None
		years = range(start.year, end.year + 1)
		rule_periods = (
			[period for year in years for period in rules.periods_of(settings.get_period_rules(), year)]
			if settings is not None
			else []
		)
		books_start = prior_filings.books_start(company)
		prior = [filed.period for filed in prior_filings.prior_filings(company, years)]
		periods = periods_with_the_books(rule_periods, prior, books_start, years)
		outside = filed_outside(periods, books_start)
		filed = [
			*outside,
			*(filing for filing in filings(company, years) if filing.period not in outside_periods(outside)),
		]
		self.company = company
		self.basis = basis_of(settings)
		self.treatment = treatment_of(settings)
		self.assignment = Assignment(
			self.basis, self.treatment, periods, filed, accounts_by_invoice_date(company)
		)
		self.periods = tuple(periods)
		self.filed = frozenset(filing.period for filing in filed)
		self.years = years
		self.first_filed = {filing.period: filing.first.date() for filing in filed}
		self.outside = outside_periods(outside)
		self.bookings = load_bookings(company, start, end, self.basis is PeriodBasis.SERVICE_DATE)
		self.placements = [self.assignment.place(booking) for booking in self.bookings]

	@classmethod
	def for_period(cls, company: str, period: Period) -> VatLedger:
		"""The ledger a return of ``period`` needs: from the start of the year before, for the comparison with the
		previous year and the periods filed before it, to the end of the period."""
		return cls(company, date(period.year - 1, 1, 1), period.end)

	@classmethod
	def for_year(cls, company: str, year: int) -> VatLedger:
		return cls(company, date(year, 1, 1), date(year, 12, 31))

	def period_of(self, day: date) -> tuple[Period, date | None]:
		"""The Voranmeldungszeitraum of ``day`` and the day it was first filed, None while it is not filed, as the
		reader of the payments received bei Ist-Versteuerung needs them for a cancelled payment
		(invoices.load_receipts). A day of a year outside the time of the ledger reads the periods of its year anew. A
		day of a year without periods in the settings takes its calendar month, which no return files: its
		cancellation, made in a period of the settings and so in another year, never counts as one within the period
		of the payment."""
		if day.year not in self.years:
			return VatLedger(self.company, day, day).period_of(day)
		period = next((period for period in self.periods if period.contains(day)), None)
		if period is None:
			return Period(day.year, Rhythm.MONTHLY, day.month), None
		return period, self.first_filed.get(period)

	def lines(self, period: Period) -> list[LedgerLine]:
		"""The ledger lines ``period`` reports, as Assignment.lines gives them, from the placements made once."""
		return self.lines_between(period.start, period.end)

	def lines_between(self, start: date, end: date) -> list[LedgerLine]:
		"""The ledger lines of a time without a voucher that its cancellation takes back in it (assignment.settled)."""
		placed = (placement for placement in self.placements if start <= placement.date <= end)
		return [placement.booking.line() for placement in settled(placed)]

	def reported_between(self, start: date, end: date) -> Reported:
		"""The vouchers the time from ``start`` to ``end`` reports by the placements made once: a voucher booked after the
		filing of its period counts where Assignment placed it, in the period open then with „Belege für abgegebene
		Zeiträume“ = Current Period, and a cancellation leaves the voucher where its own bookings are."""
		vouchers = frozenset(
			placement.booking.voucher
			for placement in self.placements
			if not placement.booking.cancellation and start <= placement.date <= end
		)
		return Reported(start, end, vouchers, frozenset(booking.voucher for booking in self.bookings))

	def posting_dates(self, period: Period) -> dict[str, date]:
		"""The first posting date of each voucher reported in ``period``, by voucher key."""
		dates: dict[str, date] = {}
		for placement in self.placements:
			booking = placement.booking
			if period.contains(placement.date):
				known = dates.get(booking.voucher)
				dates[booking.voucher] = min(known, booking.posting_date) if known else booking.posting_date
		return dates

	def late(self) -> list[Placement]:
		"""The first late booking of each voucher and period."""
		return self.assignment.late_vouchers(self.bookings)

	def filed_before(self, period: Period) -> list[Period]:
		"""The filed periods before ``period`` in the time of the ledger, in order."""
		return [earlier for earlier in self.periods if earlier in self.filed and earlier.start < period.start]


def outside_periods(filed: Iterable[Filing]) -> frozenset[Period]:
	return frozenset(filing.period for filing in filed)


def accounts_by_invoice_date(company: str) -> frozenset[str]:
	"""The accounts the VAT Return Mapping of the company gives Kz 41, 42 or 21 (assignment.invoice_date_accounts)."""
	return frozenset(
		frappe.get_all(
			MAPPING_RULE,
			filters={
				"parenttype": MAPPING,
				"parent": company,
				"kennzahl": ["in", sorted(INVOICE_DATE_KENNZAHLEN)],
			},
			pluck="account_number",
		)
	)


def filed_amounts(company: str, period: Period) -> dict[str, Decimal] | None:
	"""The ledger amounts the return filed for the period took, by Kennzahl; None without one."""
	name = frappe.db.get_value(
		VAT_RETURN,
		{
			"company": company,
			"year": period.year,
			"period_code": period.code,
			"docstatus": 1,
			"status": FILED,
		},
		"name",
		order_by="creation desc",
	)
	if not name:
		return None
	rows = frappe.get_all(
		KENNZAHL, filters={"parenttype": VAT_RETURN, "parent": name}, fields=["kennzahl", "amount"]
	)
	return {row.kennzahl: Decimal(str(row.amount or 0)).quantize(Decimal("0.01")) for row in rows}
