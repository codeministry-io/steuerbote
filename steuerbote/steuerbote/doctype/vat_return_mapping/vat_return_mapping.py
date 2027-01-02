"""The Kontenzuordnung of a company: which account feeds which Kennzahl, what is checked and what is watched.

steuerbote.mapping_sync turns the rows into the core Mapping; this controller only reads and fills them. „Steuervorlagen
prüfen“ (check_tax_templates) lists the accounts of the company's tax templates that have no place in the mapping
(steuerbote.ustva.tax_templates), and watch_template_accounts watches them at the level Sperrt.

„Vorgaben laden“ (load_defaults) replaces the rows by the defaults of the chart and keeps, besides the version of
those defaults (defaults_version), the rows they gave (defaults_rows). „Vorgaben aktualisieren“ compares the rows
with the defaults of today and with those kept (compare_with_defaults, steuerbote.mappings.diff), so that it can tell
a change of the defaults from a change the user made, and takes over the differences chosen (update_from_defaults). A
mapping without rows that has not taken over the defaults of today waits for them (waits_for_defaults): Steuerbote
einrichten loads them into it, and its form names them above its fields.

„Zuordnung exportieren“ (export_mapping) writes the saved mapping into a file (steuerbote.mappings.transfer) and
attaches it privately. „Zuordnung importieren“ reads such a file, uploaded privately to the mapping or pasted, checks
its checksum, its chart, its accounts and its rows, shows what differs (compare_with_file) and takes over what the
user chose (import_file), with the version and the rows of the defaults the file names.

A mapping is for one Besteuerung (taxation): Soll, or bei Ist-Versteuerung Ist, whose rules give the base
of Kz 81 and 86 from the due tax accounts (base_from_tax, steuerbote.ustva.mapping). Vorgaben laden and Vorgaben
aktualisieren take the defaults of the taxation of the year of the latest form (LATEST_YEAR), against which the mapping
is checked, or of the one the user chooses where the company has years of both (taxations_of_the_years), and note it
with them: after a change the open returns of the year before need its mapping once more. A new mapping of a chart
without defaults takes that taxation, and the user changes it in the form, since its rows are the user's own.

The annual return reads the mapping too: the annual field and paragraph of a rule, and the rows of the accounts only
the annual return reads (annual_rules). Vorgaben laden fills those rows from the defaults of the chart
(steuerbote/ustjahr/defaults.py) and keeps the annual field and paragraph of a rule whose account keeps its Kennzahl;
Vorgaben aktualisieren and the file carry both like every other row. Saving checks them against the latest form USt 2
A (mapping_sync.check_annual_rows), and to_split gives the annual return the line of every account.

The classifications under § 13b UStG (reverse_charge) are no rows of the mapping of a chart: they name suppliers,
vouchers and tax templates of the company, which a person classified as a service of § 13b Absatz 1 UStG (Kz 46) or as
another supply of § 13b UStG (Kz 84). steuerbote.suppliers reads them; Vorgaben laden, Vorgaben aktualisieren and the
file leave them as they are. A row is a person's statement and comes before the residence of the supplier and the
tax case of a purchase tax template (steuerbote.taxcases), also for a template with a case; Vorgaben übernehmen of
Steuerbote einrichten leaves such a template alone. Steuervorlagen prüfen leaves out an account only templates of a
supply declared in the One-Stop-Shop name.
"""

import re
from collections.abc import Collection, Iterator
from collections.abc import Mapping as ReadOnlyMapping
from contextlib import contextmanager
from datetime import date

import frappe
from frappe import _
from frappe.core.doctype.file.utils import get_content_hash
from frappe.model.document import Document
from frappe.utils import escape_html, formatdate, getdate

import steuerbote
from steuerbote.mapping_sync import (
	ACCOUNT,
	ANNUAL_FIELD,
	ANNUAL_RULE,
	CHECK,
	FILE_FORMAT,
	WATCHED,
	annual_default_items,
	annual_rows_for_accounts,
	annual_rows_of_items,
	annual_split,
	check_annual_rows,
	default_items,
	defaults_for_accounts,
	dump_items,
	file_body,
	items_of_file_body,
	items_of_rows,
	load_items,
	rows_of_items,
	rows_to_mapping,
	taxation_of_file_body,
)
from steuerbote.mappings import diff, taking_over, transfer
from steuerbote.steuerbote import company_identity, guards
from steuerbote.tax_templates import SALES_TEMPLATES, classified_templates, template_accounts
from steuerbote.taxcases.check import without_kennzahl
from steuerbote.ustjahr.split import Split, SplitError
from steuerbote.ustjahr.years import LATEST_YEAR as ANNUAL_YEAR
from steuerbote.ustva import (
	CATALOGUES,
	DEFAULTS,
	LATEST_YEAR,
	Mapping,
	MappingError,
	Taxation,
	UnknownYearError,
	WatchLevel,
)
from steuerbote.ustva.defaults import default_mapping, defaults_version, deliberately_without_kennzahl
from steuerbote.ustva.tax_templates import DueAccount, TemplateAccount, on_due_accounts, without_place

CHANGES = {
	diff.Change.ADDED: "Will Be Added",
	diff.Change.REMOVED: "Will Be Removed",
	diff.Change.CHANGED: "Will Change",
}
ORIGINS = {
	diff.Origin.DEFAULTS: "The defaults changed",
	diff.Origin.OWN: "Your own change",
	diff.Origin.UNKNOWN: "Origin unknown",
}
NO_FILE = "Upload the file or paste its content."
NO_SUCH_FILE = "There is no file {0} at this mapping."
PUBLIC_FILE = "{0} is a public file; Steuerbote imports a mapping only from a private file."
NO_TEXT = "The file holds no text."
OTHER_CHART = "The file holds a mapping of {0}, this mapping is one of {1}."
MISSING_ACCOUNTS = (
	"The company has no ledger account with the numbers {0}, which the file names. Create them and import the "
	"file again."
)
INVALID_FILE_MAPPING = "The file holds no valid mapping: {0}"
FILE_MESSAGES = (
	NO_FILE,
	NO_SUCH_FILE,
	PUBLIC_FILE,
	NO_TEXT,
	OTHER_CHART,
	MISSING_ACCOUNTS,
	INVALID_FILE_MAPPING,
)
# The documents of a classification under § 13b UStG that belong to one company.
COMPANY_DOCUMENTS = ("Purchase Invoice", "Journal Entry", "Purchase Taxes and Charges Template")
FIELD_LABELS = {
	"place": "Place in the Mapping",
	"kennzahl": "Kennzahl",
	"side": "Balance Side",
	"tax_rate": "Tax Rate (%)",
	"also_kennzahl": "Additional Kennzahl",
	"also_side": "Side for Additional Kennzahl",
	"level": "Watch Level",
	"base_accounts": "Base Accounts",
	"tax_accounts": "Tax Accounts",
	"derived_base": "Kz of the Base Without Base Account",
	"derived_base_eu": "Kz for Suppliers in Other Member States",
	"annual_field": "Annual Return Field",
	"paragraph": "Paragraph of the Exemption",
}
# The field a rule holds only when it gives the base of its Kennzahl from a due tax account, bei Ist
# (steuerbote.mapping_sync.OPTIONAL_RULE_FIELDS).
OPTIONAL_FIELD_LABELS = {"base_from_tax": "Base from the Tax"}


class VATReturnMapping(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from steuerbote.steuerbote.doctype.vat_return_annual_rule.vat_return_annual_rule import (
			VATReturnAnnualRule,
		)
		from steuerbote.steuerbote.doctype.vat_return_mapping_check.vat_return_mapping_check import (
			VATReturnMappingCheck,
		)
		from steuerbote.steuerbote.doctype.vat_return_mapping_reverse_charge.vat_return_mapping_reverse_charge import (
			VATReturnMappingReverseCharge,
		)
		from steuerbote.steuerbote.doctype.vat_return_mapping_rule.vat_return_mapping_rule import (
			VATReturnMappingRule,
		)
		from steuerbote.steuerbote.doctype.vat_return_watched_account.vat_return_watched_account import (
			VATReturnWatchedAccount,
		)

		annual_rules: DF.Table[VATReturnAnnualRule]
		chart: DF.Literal["SKR03", "SKR04", "Eigener Kontenrahmen"]
		checks: DF.Table[VATReturnMappingCheck]
		company: DF.Link
		defaults_rows: DF.LongText | None
		defaults_version: DF.Data | None
		reverse_charge: DF.Table[VATReturnMappingReverseCharge]
		rules: DF.Table[VATReturnMappingRule]
		taxation: DF.Literal["Soll", "Ist"]
		watched: DF.Table[VATReturnWatchedAccount]
	# end: auto-generated types

	def onload(self) -> None:
		"""The defaults the form names above its fields while the mapping waits for them."""
		self.set_onload("defaults_to_load", self.defaults_of_today() if self.waits_for_defaults() else None)
		self.set_onload("taxations", [taxation.value for taxation in self.taxations_of_the_years()])

	def validate(self):
		self.set_taxation_of_a_chart_of_its_own()
		self.validate_accounts()
		self.validate_reverse_charge()
		self.current_items()
		self.to_mapping(LATEST_YEAR)
		self.validate_annual_rows()
		self.defaults_taken_over()

	def set_taxation_of_a_chart_of_its_own(self) -> None:
		"""A chart without defaults gets no taxation from Vorgaben laden: its rows are the user's own, and a new mapping
		is for the taxation of the year of the latest form. A stored one keeps the taxation its rows are for until the
		user changes it in the form, together with the rows that differ."""
		if self.chart not in DEFAULTS and (self.is_new() or not self.taxation):
			self.taxation = self.taxation_of_the_year().value

	def taxations_of_the_years(self) -> list[Taxation]:
		"""The taxations of the years Steuerbote has a form for, Soll first, as far as the tax regime settles them: two
		for a company that changed its taxation, whose returns of either year need a mapping of their own."""
		if not self.company:
			return []
		found = {company_identity.settled_taxation(self.company, year) for year in CATALOGUES}
		return [taxation for taxation in (Taxation.SOLL, Taxation.IST) if taxation in found]

	def _taxation_of_the_defaults(self, chosen: str | None) -> Taxation:
		"""The taxation the user chose for the defaults, or that of the year of the latest form."""
		if not chosen:
			return self.taxation_of_the_year()
		if chosen not in list(Taxation):
			frappe.throw(_("{0} is no taxation: Steuerbote knows Soll and Ist.").format(escape_html(chosen)))
		return Taxation(chosen)

	def taxation_of_the_year(self) -> Taxation:
		"""The taxation of the company in the year of the latest form, whose defaults the mapping takes; Soll, the rule of
		§ 16 Abs. 1 Satz 1 UStG, while the tax regime does not settle that year. It only picks the defaults, and the
		mapping names it: no return is computed while the taxation of its year is unknown, nor with a mapping for another
		one (vat_return.require_mapping_of_the_taxation)."""
		known = company_identity.settled_taxation(self.company, LATEST_YEAR) if self.company else None
		return known or Taxation.SOLL

	def get_taxation(self) -> Taxation:
		"""The taxation the rows are for; a mapping not yet saved holds the default, Soll."""
		return Taxation(self.taxation or Taxation.SOLL)

	def validate_accounts(self):
		"""The form offers only ledger accounts of the company; rows that arrive another way are checked here."""
		names = sorted(
			{row.account for row in (*self.rules, *self.watched, *self.annual_rules) if row.account}
		)
		if not names:
			return
		for account in frappe.get_all(
			"Account", filters={"name": ["in", names]}, fields=["name", "company", "is_group"]
		):
			if account.company != self.company:
				frappe.throw(
					_("Account {0} does not belong to company {1}.").format(
						frappe.bold(account.name), frappe.bold(self.company)
					)
				)
			if account.is_group:
				frappe.throw(
					_("Account {0} is a group and takes no postings.").format(frappe.bold(account.name))
				)

	def validate_reverse_charge(self):
		"""A classification under § 13b UStG names each document once, and a voucher or tax template of the company."""
		seen: set[tuple[str, str]] = set()
		for row in self.reverse_charge:
			key = (row.reference_doctype, row.reference_name)
			if key in seen:
				frappe.throw(
					_("{0} {1} is classified twice under § 13b UStG.").format(
						_(row.reference_doctype), frappe.bold(row.reference_name)
					)
				)
			seen.add(key)
			if (
				row.reference_doctype in COMPANY_DOCUMENTS
				and frappe.db.get_value(row.reference_doctype, row.reference_name, "company") != self.company
			):
				frappe.throw(
					_("{0} {1} does not belong to company {2}.").format(
						_(row.reference_doctype), frappe.bold(row.reference_name), frappe.bold(self.company)
					)
				)

	def to_mapping(self, year: int) -> Mapping:
		"""The core Mapping of the rows for the taxation of the mapping, validated against the form of ``year``."""
		try:
			return rows_to_mapping(
				self.chart,
				[row.as_dict() for row in self.rules],
				[row.as_dict() for row in self.checks],
				[row.as_dict() for row in self.watched],
				year,
				self.get_taxation(),
			)
		except (MappingError, UnknownYearError) as error:
			frappe.throw(str(error), title=_("Invalid VAT Return Mapping"))

	def validate_annual_rows(self):
		"""The annual fields, paragraphs and rows for the annual return only, against the latest form USt 2 A."""
		with mapping_errors():
			check_annual_rows(self.chart, *self._rows(), ANNUAL_YEAR, self.get_taxation())

	def to_split(self, year: int) -> Split:
		"""The line of the annual return of ``year`` for each account of the mapping: its annual field, the default
		of its role in the chart, or the default line of its Kennzahl, and the rows for the annual return only, for the
		taxation of the mapping."""
		with mapping_errors():
			return annual_split(self.chart, *self._rows(), year, self.get_taxation())

	def current_items(self) -> dict[diff.Key, dict]:
		"""The rows as items of steuerbote.mappings.diff; an account or a label in two rows is refused."""
		with mapping_errors():
			return items_of_rows(*self._rows())

	def _rows(self) -> tuple[list[dict], list[dict], list[dict], list[dict]]:
		"""The rows of the rules, checks, watched accounts and rows for the annual return only, as plain dicts."""
		return (
			[row.as_dict() for row in self.rules],
			[row.as_dict() for row in self.checks],
			[row.as_dict() for row in self.watched],
			[row.as_dict() for row in self.annual_rules],
		)

	def defaults_taken_over(self) -> dict[diff.Key, dict] | None:
		"""The rows the defaults gave when Vorgaben laden or Vorgaben aktualisieren took them over last, as items;
		None for a mapping that never took them over, or did so before Steuerbote kept them."""
		if not self.defaults_rows:
			return None
		with mapping_errors():
			return load_items(self.defaults_rows)

	def defaults_of_today(self) -> str | None:
		"""The version of the defaults of today for the chart of the mapping and the taxation of the year of the latest
		form, None for a chart without defaults."""
		return defaults_version(self.chart, self.taxation_of_the_year()) if self.chart in DEFAULTS else None

	def waits_for_defaults(self) -> bool:
		"""Whether the mapping has no rows and has not taken over the defaults of today, which Steuerbote einrichten
		then loads into it (steuerbote.mappings.taking_over)."""
		return taking_over.waits_for_defaults(
			(self.rules, self.checks, self.watched, self.annual_rules),
			self.defaults_version,
			self.defaults_of_today(),
		)

	@frappe.whitelist(methods=["POST"])
	@guards.on_stored("write", new=True)
	def load_defaults(self, taxation: str | None = None) -> list[str]:
		"""Replace the rows by the defaults of the chart for the chosen ``taxation``, by default that of the year of the
		latest form, reduced to the ledger accounts of the company, and note the taxation, the version of the defaults
		and the rows they gave.

		A watched account keeps the level its row had, and a rule the annual field and paragraph its row had, as
		long as its account keeps its Kennzahl; the rows kept as taken over hold neither, so that Vorgaben
		aktualisieren sees what was kept as the user's own. Returns the accounts of the defaults that the company does
		not have, for the message of the form.
		"""
		self._require_defaults()
		chosen = self._taxation_of_the_defaults(taxation)
		names = self._account_names()
		levels = {row.account_number: row.level for row in self.watched if row.account_number}
		choices = {
			(row.account_number, row.kennzahl): {"annual_field": row.annual_field, "paragraph": row.paragraph}
			for row in self.rules
			if row.account_number and (row.annual_field or row.paragraph)
		}
		defaults = defaults_for_accounts(self.chart, LATEST_YEAR, names.keys(), levels, chosen)
		self.set(
			"rules",
			[
				{
					"account": names[row["account_number"]],
					**row,
					**choices.get((row["account_number"], row["kennzahl"]), {}),
				}
				for row in defaults.rule_rows
			],
		)
		self.set("checks", defaults.check_rows)
		self.set(
			"watched", [{"account": names[row["account_number"]], **row} for row in defaults.watched_rows]
		)
		annual = annual_rows_for_accounts(self.chart, ANNUAL_YEAR, names.keys())
		self.set("annual_rules", [{"account": names[row["account_number"]], **row} for row in annual])
		self._note_defaults(names.keys(), chosen)
		return defaults.missing

	@frappe.whitelist(methods=["POST"])
	@guards.on_stored("read", new=True)
	def compare_with_defaults(self, taxation: str | None = None) -> dict:
		"""Vorgaben aktualisieren: each difference between the rows and the defaults of today for the chosen
		``taxation``, by default that of the year of the latest form, with whether it comes from the defaults, which the form proposes to take over, or from
		the user, and the taxation of those defaults beside the one the mapping is for."""
		self._require_defaults()
		chosen = self._taxation_of_the_defaults(taxation)
		base = self.defaults_taken_over()
		comparison = diff.compare(self.current_items(), self._defaults_now(chosen), base)
		return {
			"version": defaults_version(self.chart, chosen),
			"taken_over": self.defaults_version or "",
			"taxation": chosen.value,
			"taxation_taken_over": self.get_taxation().value,
			"base_known": base is not None,
			"differences": [presented(difference) for difference in comparison.differences],
			"unchanged": len(comparison.unchanged),
		}

	@frappe.whitelist(methods=["POST"])
	@guards.on_stored("write")
	def update_from_defaults(
		self, chosen: list[str] | None = None, acknowledge: bool = False, taxation: str | None = None
	) -> int:
		"""Take over the chosen differences of compare_with_defaults, by their id, keep every other row, note the
		defaults of today and their taxation as taken over, and save. Taking over none notes them only with ``acknowledge``, the word of
		the user that the differences are declined, which the dialog of the form gives; without it the mapping stays as
		it is (steuerbote.mappings.taking_over.notes_defaults). Returns how many differences it took over."""
		self._require_defaults()
		of_the_defaults = self._taxation_of_the_defaults(taxation)
		current, proposed = self.current_items(), self._defaults_now(of_the_defaults)
		keys = chosen_keys(diff.compare(current, proposed, self.defaults_taken_over()), chosen or [])
		if not taking_over.notes_defaults(len(keys), acknowledge):
			return 0
		self._set_items(diff.apply(current, proposed, keys))
		self._note_defaults(self._account_names().keys(), of_the_defaults)
		self.save()
		return len(keys)

	@frappe.whitelist(methods=["POST"])
	@guards.on_stored("write")
	def export_mapping(self) -> dict:
		"""Zuordnung exportieren: the mapping as saved, with the defaults it took over, as a file attached privately,
		where a file of the same content attached before is kept instead. Returns the name, the address and the text
		of the file, which the form hands to the browser to save."""
		saved = frappe.get_doc(self.doctype, self.name)
		today = getdate()
		text = transfer.write(
			FILE_FORMAT,
			file_body(saved.current_items(), saved.defaults_taken_over(), saved.get_taxation()),
			app_version=steuerbote.__version__,
			company=saved.company,
			chart=saved.chart,
			defaults_version=saved.defaults_version or "",
			exported_on=today,
		)
		file_name = export_file_name(saved.company, today)
		return {
			"file_name": file_name,
			"file_url": saved._attach(file_name, text.encode("utf-8")),
			"content": text,
		}

	@frappe.whitelist(methods=["POST"])
	@guards.on_stored("read")
	def compare_with_file(self, file_url: str | None = None, content: str | None = None) -> dict:
		"""Zuordnung importieren: what the file of a mapping, uploaded privately to this mapping or pasted, would change
		here, each difference proposed, what its header says and the taxation of its mapping."""
		header, items, _defaults, taxation = self._read_file(file_url, content)
		comparison = diff.compare(self.current_items(), items, None)
		return {
			"taxation": taxation.value,
			"company": header.company,
			"chart": header.chart,
			"defaults_version": header.defaults_version,
			"exported_on": formatdate(header.exported_on),
			"app_version": header.app_version,
			"differences": [
				{**presented(difference), "proposes": True} for difference in comparison.differences
			],
			"unchanged": len(comparison.unchanged),
		}

	@frappe.whitelist(methods=["POST"])
	@guards.on_stored("write")
	def import_file(
		self, file_url: str | None = None, content: str | None = None, chosen: list[str] | None = None
	) -> int:
		"""Take over the chosen differences of compare_with_file, by their id, keep every other row, note the taxation
		and the defaults the file names as taken over, and save. Returns how many differences it took over."""
		header, items, defaults, taxation = self._read_file(file_url, content)
		current = self.current_items()
		keys = chosen_keys(diff.compare(current, items, None), chosen or [])
		self._set_items(diff.apply(current, items, keys))
		self.taxation = taxation.value
		self.defaults_version = header.defaults_version or None
		self.defaults_rows = None if defaults is None else dump_items(defaults)
		self.save()
		return len(keys)

	def _read_file(
		self, file_url: str | None, content: str | None
	) -> tuple[transfer.Header, dict[diff.Key, dict], dict[diff.Key, dict] | None, Taxation]:
		"""The header, the rows, the defaults and the taxation of a file this mapping can take: of its kind, unchanged
		since the export, of the chart of the mapping, with accounts the company has and rows the core takes for that
		taxation."""
		title = _("Import Mapping")
		try:
			found = transfer.read(self._file_text(file_url, content), FILE_FORMAT)
		except transfer.TransferError as error:
			frappe.throw(transfer.message(error, _, escape_html), title=title)
		if found.header.chart != self.chart:
			frappe.throw(_(OTHER_CHART).format(escape_html(found.header.chart), self.chart), title=title)
		try:
			items, defaults = items_of_file_body(found.body)
			taxation = taxation_of_file_body(found.body)
		except MappingError as error:
			frappe.throw(_(INVALID_FILE_MAPPING).format(escape_html(str(error))), title=title)
		if missing := sorted(numbers_of(items) - self._account_names().keys()):
			frappe.throw(_(MISSING_ACCOUNTS).format(escape_html(", ".join(missing))), title=title)
		try:
			rows = rows_of_items(items)
			rows_to_mapping(self.chart, *rows, LATEST_YEAR, taxation)
			check_annual_rows(self.chart, *rows, annual_rows_of_items(items), ANNUAL_YEAR, taxation)
		except (MappingError, UnknownYearError) as error:
			frappe.throw(_(INVALID_FILE_MAPPING).format(escape_html(str(error))), title=title)
		except SplitError as error:
			frappe.throw(
				_(INVALID_FILE_MAPPING).format(escape_html(_(error.template).format(*error.values))),
				title=title,
			)
		return found.header, items, defaults, taxation

	def _file_text(self, file_url: str | None, content: str | None) -> str:
		"""The pasted content, or else the text of the private file at the address, attached to this mapping."""
		if content and content.strip():
			return content
		if not file_url:
			frappe.throw(_(NO_FILE))
		attached = frappe.get_all(
			"File",
			filters={
				"file_url": file_url,
				"attached_to_doctype": self.doctype,
				"attached_to_name": self.name,
			},
			fields=["name", "is_private"],
			limit=1,
		)
		if not attached:
			frappe.throw(_(NO_SUCH_FILE).format(escape_html(file_url)))
		if not attached[0].is_private:
			frappe.throw(_(PUBLIC_FILE).format(escape_html(file_url)))
		text = frappe.get_doc("File", attached[0].name).get_content()
		if not isinstance(text, str):
			frappe.throw(_(NO_TEXT))
		return text

	def _attach(self, file_name: str, content: bytes) -> str:
		"""Attach the file privately; a file of the same content attached before is kept instead."""
		attached = frappe.db.get_value(
			"File",
			{
				"attached_to_doctype": self.doctype,
				"attached_to_name": self.name,
				"content_hash": get_content_hash(content),
			},
			"file_url",
		)
		if attached:
			return attached
		file = frappe.get_doc(
			{
				"doctype": "File",
				"file_name": file_name,
				"attached_to_doctype": self.doctype,
				"attached_to_name": self.name,
				"is_private": 1,
				"content": content,
			}
		)
		file.insert()
		return file.file_url

	def _require_defaults(self) -> None:
		if not self.company:
			frappe.throw(_("Select the company first."))
		if self.chart not in DEFAULTS:
			frappe.throw(_("There are no defaults for {0}.").format(self.chart))

	def _account_names(self) -> dict[str, str]:
		"""The ledger accounts of the company with a number, the name of each by its number."""
		return {
			account.account_number: account.name
			for account in frappe.get_all(
				"Account",
				filters={"company": self.company, "is_group": 0, "account_number": ["!=", ""]},
				fields=["name", "account_number"],
			)
		}

	def _defaults_now(self, taxation: Taxation) -> dict[diff.Key, dict]:
		return self._defaults_for(self._account_names().keys(), taxation)

	def _note_defaults(self, numbers: Collection[str], taxation: Taxation) -> None:
		self.taxation = taxation.value
		self.defaults_version = defaults_version(self.chart, taxation)
		self.defaults_rows = dump_items(self._defaults_for(numbers, taxation))

	def _defaults_for(self, numbers: Collection[str], taxation: Taxation) -> dict[diff.Key, dict]:
		"""The items the defaults of the chart for a taxation give for these accounts: those of the Voranmeldung and
		the rows for the annual return only."""
		return {
			**default_items(self.chart, LATEST_YEAR, numbers, taxation),
			**annual_default_items(self.chart, ANNUAL_YEAR, numbers),
		}

	def _set_items(self, items: dict[diff.Key, dict]) -> None:
		"""Write the items into the rows, each account by the name of the account of the company with its number."""
		names = self._account_names()
		with mapping_errors():
			rows = rows_of_items(items)
		self.set("rules", [{"account": names.get(row["account_number"]), **row} for row in rows.rule_rows])
		self.set("checks", rows.check_rows)
		self.set(
			"watched", [{"account": names.get(row["account_number"]), **row} for row in rows.watched_rows]
		)
		self.set(
			"annual_rules",
			[{"account": names.get(row["account_number"]), **row} for row in annual_rows_of_items(items)],
		)

	@frappe.whitelist(methods=["POST"])
	@guards.on_stored("read", new=True)
	def check_tax_templates(self) -> list[dict]:
		"""Steuervorlagen prüfen: the accounts the tax templates of the company name that the mapping, as the form
		holds it, gives no place, each with its number, its name and its templates."""
		return [
			{
				"account": account.account,
				"account_number": account.account_number or "",
				"account_name": account.account_name,
				"templates": list(account.templates),
			}
			for account in self._template_accounts_without_place()
		]

	@frappe.whitelist(methods=["POST"])
	@guards.on_stored("write")
	def watch_template_accounts(self) -> list[str]:
		"""Watch every account of check_tax_templates that has an account number at the level Sperrt, then save.

		Returns the accounts it adds. An account without number can have no row, since every row of the mapping
		names its account by number.
		"""
		added = [account for account in self._template_accounts_without_place() if account.account_number]
		if not added:
			frappe.throw(
				_("No account of the tax templates with an account number lacks a place in the mapping.")
			)
		for account in added:
			self.append(
				"watched",
				{
					"account": account.account,
					"account_number": account.account_number,
					"level": WatchLevel.BLOCKING.value,
				},
			)
		self.save()
		return [account.account for account in added]

	def templates_on_due_accounts(self) -> tuple[DueAccount, ...]:
		"""Bei Ist the accounts of the company's templates of sales taxes that book the tax of a domestic turnover on
		a due account of Kz 81 or 86, each with the account not yet due of the defaults of the chart; none under Soll
		(steuerbote.ustva.tax_templates.on_due_accounts)."""
		if not self.company:
			frappe.throw(_("Select the company first."))
		mapping = self.to_mapping(LATEST_YEAR)
		defaults = (
			default_mapping(self.chart, LATEST_YEAR, mapping.taxation) if self.chart in DEFAULTS else None
		)
		return on_due_accounts(template_accounts(self.company, SALES_TEMPLATES), mapping, defaults)

	def _template_accounts_without_place(self) -> tuple[TemplateAccount, ...]:
		if not self.company:
			frappe.throw(_("Select the company first."))
		return without_place(
			template_accounts(self.company),
			self.to_mapping(LATEST_YEAR),
			deliberately_without_kennzahl(self.chart),
			without_kennzahl(classified_templates(self.company)),
		)


def export_file_name(company: str, day: date) -> str:
	"""Kontenzuordnung-<company>-<day>.json, the company with its letters and digits and a hyphen for the rest."""
	return f"Kontenzuordnung-{re.sub(r'[^\w]+', '-', company).strip('-')}-{day.isoformat()}.json"


def numbers_of(items: ReadOnlyMapping[diff.Key, ReadOnlyMapping[str, str | None]]) -> set[str]:
	"""Every account number the items name: those of the accounts, of the rows for the annual return and of the
	checks."""
	numbers = {key for kind, key in items if kind != CHECK}
	for (kind, _key), fields in items.items():
		if kind == CHECK:
			for part in ("base_accounts", "tax_accounts"):
				numbers.update(number for number in (fields[part] or "").split(", ") if number)
	return numbers


def chosen_keys(comparison: diff.Comparison, chosen: Collection[str]) -> set[diff.Key]:
	"""The keys of the differences the form chose by their id; an id that names no difference changes nothing."""
	ids = set(chosen)
	return {difference.key for difference in comparison.differences if difference_id(difference) in ids}


def difference_id(difference: diff.Difference) -> str:
	kind, key = difference.key
	return f"{kind}:{key}"


def presented(difference: diff.Difference) -> dict:
	"""A difference as the dialog of the form shows it, in the language of the user."""
	kind, key = difference.key
	return {
		"id": difference_id(difference),
		"subject": subject(kind, key),
		"change": _(CHANGES[difference.change]),
		"fields": ", ".join(_((FIELD_LABELS | OPTIONAL_FIELD_LABELS)[name]) for name in difference.fields)
		if difference.change is diff.Change.CHANGED
		else "",
		"current": described(kind, difference.current),
		"proposed": described(kind, difference.proposed),
		"origin": _(ORIGINS[difference.origin]),
		"proposes": difference.proposes,
	}


def subject(kind: str, key: str) -> str:
	"""What a difference concerns: an account, a check, the annual field of an account or a row for the annual
	return only."""
	if kind == ACCOUNT:
		return _("Account {0}").format(key)
	if kind == CHECK:
		return _("Tax Check {0}").format(key)
	if kind == ANNUAL_FIELD:
		return _("Annual Return Field of Account {0}").format(key)
	return _("Account {0} for the Annual Return Only").format(key)


def described(kind: str, fields: dict | None) -> str:
	"""The place of an account or the accounts of a check in a few words; empty where there is none."""
	if fields is None:
		return ""
	if kind in (ANNUAL_FIELD, ANNUAL_RULE):
		return described_for_the_annual_return(fields)
	if kind == CHECK:
		text = _("Bases {0}; tax accounts {1}; {2}").format(
			fields["base_accounts"], fields["tax_accounts"], _(fields["side"])
		)
		if fields.get("derived_base"):
			text += "; " + _("base without base account in Kz {0}").format(fields["derived_base"])
		if fields.get("derived_base_eu"):
			text += "; " + _("suppliers in other member states in Kz {0}").format(fields["derived_base_eu"])
		return text
	if fields["place"] == WATCHED:
		return _("Watched, level {0}").format(_(fields["level"]))
	text = _("Kz {0}, {1}").format(fields["kennzahl"], _(fields["side"]))
	if fields["tax_rate"]:
		text += ", " + _("tax rate {0} %").format(fields["tax_rate"])
	if fields["also_kennzahl"]:
		text += ", " + _("also Kz {0}, {1}").format(fields["also_kennzahl"], _(fields["also_side"]))
	if fields.get("base_from_tax"):
		text += ", " + _("base from the tax")
	return text


def described_for_the_annual_return(fields: dict) -> str:
	"""The field of the annual return, the side of a row for the annual return only and the paragraph."""
	parts = []
	if fields["annual_field"]:
		parts.append(_("Field {0}").format(fields["annual_field"]))
	if fields.get("side"):
		parts.append(_(fields["side"]))
	if fields["paragraph"]:
		parts.append(_("paragraph {0}").format(fields["paragraph"]))
	return ", ".join(parts)


@contextmanager
def mapping_errors() -> Iterator[None]:
	"""Show a row the core refuses as the message of the mapping, a line the annual return refuses in German."""
	try:
		yield
	except (MappingError, UnknownYearError) as error:
		frappe.throw(str(error), title=_("Invalid VAT Return Mapping"))
	except SplitError as error:
		frappe.throw(_(error.template).format(*error.values), title=_("Invalid VAT Return Mapping"))
