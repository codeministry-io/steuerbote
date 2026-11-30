"""USt-IdNr.-Bestätigung: the record of one query to confirm a USt-IdNr. at the BZSt or at VIES.

Only the server writes it, with what was asked and what came back, and the answer as it came as a private file:
the record the BZSt returns is the proof of the query (UStAE 18e.1 Abs. 2 Satz 5), and „Das BZSt versendet keine
schriftliche Bestätigungsmitteilung.“ (BZSt, "Fragen und Antworten" zur USt-IdNr.). So nobody changes or deletes
a record or its answer once it is stored; steuerbote.steuerbote.record_files keeps the File of the answer as it
was stored. A confirmation of steuerbote.vatid can take two queries, and store() keeps each, the
later one pointing to the earlier, with the Zusammenfassende Meldung or the Umsatzsteuer-Voranmeldung it came from;
latest() gives the newest record of each number of a company, which the lines of a Zusammenfassende Meldung show
and the hints of a Voranmeldung read.

The customer or supplier a record names is no part of the proof: its name follows the partner (follow_party_name),
and so does its ID when Frappe renames the partner. A partner without any business can be deleted although records
name it (release_party); they keep its ID as text in deleted_party and its name, and link to it no more.
"""

from collections.abc import Iterable
from datetime import datetime
from types import MappingProxyType

import frappe
from frappe import _
from frappe.model.delete_doc import (
	check_if_doc_is_linked,
	get_dynamic_linked_docs,
	raise_link_exists_exception,
)
from frappe.model.document import Document
from frappe.utils.data import convert_utc_to_system_timezone

from steuerbote.steuerbote import guards
from steuerbote.steuerbote.doctype.vat_id_confirmation import records
from steuerbote.vatid.result import Confirmation

DOCTYPE = "VAT ID Confirmation"
LATEST_FIELDS = (
	"name",
	"requested",
	"requested_at",
	"service",
	"result",
	"status_code",
	"consultation_id",
	"valid_from",
	"valid_until",
)
# The field of a record that names the document whose USt-IdNrn. its confirmation asked about.
SOURCE_FIELDS: MappingProxyType[str, str] = MappingProxyType(
	{
		"Recapitulative Statement": "recapitulative_statement",
		"VAT Return": "vat_return",
		"Sales Invoice": "sales_invoice",
	}
)


class VATIDConfirmation(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		answered_at: DF.Datetime | None
		city_match: DF.Literal["", "A", "B", "C", "D"]
		company: DF.Link | None
		consultation_id: DF.SmallText | None
		deleted_party: DF.Data | None
		details_city: DF.SmallText | None
		details_name: DF.SmallText | None
		details_postcode: DF.SmallText | None
		details_street: DF.SmallText | None
		fallback_reason: DF.SmallText | None
		http_status: DF.Int
		message: DF.SmallText | None
		name_match: DF.Literal["", "A", "B", "C", "D"]
		outcome: DF.Literal["valid", "invalid", "unknown"]
		party: DF.DynamicLink | None
		party_name: DF.Data | None
		party_type: DF.Link | None
		postcode_match: DF.Literal["", "A", "B", "C", "D"]
		previous: DF.Link | None
		qualified: DF.Check
		recapitulative_statement: DF.Link | None
		requested: DF.Data
		requested_at: DF.Datetime | None
		requester: DF.Data
		response_file: DF.Attach | None
		result: DF.Literal["valid", "invalid", "unknown"]
		sales_invoice: DF.Link | None
		service: DF.Literal["bzst", "vies"]
		service_date: DF.Date | None
		service_time: DF.Datetime | None
		started_by: DF.Literal[
			"",
			"Manual",
			"Partner Changed",
			"Invoice",
			"Renewal",
			"VAT Return",
			"Recapitulative Statement",
		]
		status_code: DF.SmallText | None
		street_match: DF.Literal["", "A", "B", "C", "D"]
		unavailable: DF.Check
		user: DF.Link | None
		valid_from: DF.Date | None
		valid_until: DF.Date | None
		vat_return: DF.Link | None
	# end: auto-generated types

	def validate(self) -> None:
		if not self.is_new():
			frappe.throw(
				_("A VAT ID Confirmation keeps the answer of a query as it came and cannot be changed.")
			)

	def on_trash(self) -> None:
		frappe.throw(
			_("{0} is the proof of a query to confirm a USt-IdNr. and cannot be deleted.").format(self.name)
		)


def store(
	confirmation: Confirmation,
	company: str,
	source: tuple[str, str] | None = None,
	party: tuple[str, str] | None = None,
	started_by: str | None = None,
) -> str:
	"""Record each query of the confirmation, the first first, with its answer as a private file; ``source`` is the
	DocType and the name of the document whose USt-IdNrn. the confirmation asked about, ``party`` the customer or
	supplier whose number it is, and ``started_by`` what started it. Returns the name of the record of the last
	query."""
	origin = _origin(source, party, started_by)
	previous = None
	for query, values in zip(confirmation.queries(), records.records(confirmation), strict=True):
		record = guards.insert_record(
			frappe.get_doc(
				{
					"doctype": DOCTYPE,
					**values,
					**{name: _site_time(values[name]) for name in records.TIME_FIELDS},
					"company": company,
					**origin,
					"user": frappe.session.user,
					"previous": previous,
				}
			)
		)
		if query.response_text:
			file = frappe.get_doc(
				{
					"doctype": "File",
					"file_name": records.response_file_name(record.name, query),
					"attached_to_doctype": DOCTYPE,
					"attached_to_name": record.name,
					"attached_to_field": "response_file",
					"is_private": 1,
					"content": query.response_text.encode("utf-8"),
				}
			).insert(ignore_permissions=True)
			frappe.db.set_value(DOCTYPE, record.name, "response_file", file.file_url, update_modified=False)
		previous = record.name
	return previous


def _origin(
	source: tuple[str, str] | None, party: tuple[str, str] | None, started_by: str | None
) -> dict[str, str | None]:
	"""Where a query came from. The query has reached the service when it is stored, so a partner deleted while it
	ran costs no proof: the record keeps its ID as text."""
	origin = {SOURCE_FIELDS[source[0]]: source[1]} if source else {}
	if party:
		party_type, party_id = party
		if frappe.db.exists(party_type, party_id):
			origin |= {"party_type": party_type, "party": party_id, "party_name": party_name(*party)}
		else:
			origin |= {"party_type": party_type, "deleted_party": party_id}
	if started_by:
		origin["started_by"] = started_by
	return origin


# What a record of another company keeps of the query it shares: everything the service answered and was asked.
SHARED_FIELDS = (
	"requested",
	"requester",
	"service",
	"outcome",
	"result",
	"status_code",
	"message",
	"consultation_id",
	"qualified",
	"unavailable",
	"requested_at",
	"answered_at",
	"service_time",
	"service_date",
	"valid_from",
	"valid_until",
	"details_name",
	"details_street",
	"details_postcode",
	"details_city",
	"name_match",
	"street_match",
	"postcode_match",
	"city_match",
	"fallback_reason",
	"http_status",
)


def share(
	names: Iterable[str],
	company: str,
	source: tuple[str, str] | None = None,
	party: tuple[str, str] | None = None,
	started_by: str | None = None,
) -> str:
	"""Record for the company the queries of the records ``names``, the first first, which another company of the
	same own USt-IdNr. made: the service received each once, under that USt-IdNr., and the answer is the proof for
	both (UStAE 18e.1 Abs. 2 Satz 5). The answer file is copied; ``source``, ``party`` and ``started_by`` as for store.
	Returns the name of the record of the last query."""
	previous = None
	for name in names:
		row = frappe.db.get_value(DOCTYPE, name, [*SHARED_FIELDS, "response_file"], as_dict=True)
		origin = _origin(source, party, started_by)
		record = guards.insert_record(
			frappe.get_doc(
				{
					"doctype": DOCTYPE,
					**{field: row[field] for field in SHARED_FIELDS},
					"company": company,
					**origin,
					"user": frappe.session.user,
					"previous": previous,
				}
			)
		)
		if row.response_file:
			original = frappe.get_doc("File", {"file_url": row.response_file, "attached_to_name": name})
			file = frappe.get_doc(
				{
					"doctype": "File",
					"file_name": original.file_name.replace(name, record.name, 1),
					"attached_to_doctype": DOCTYPE,
					"attached_to_name": record.name,
					"attached_to_field": "response_file",
					"is_private": 1,
					"content": original.get_content(),
				}
			).insert(ignore_permissions=True)
			frappe.db.set_value(DOCTYPE, record.name, "response_file", file.file_url, update_modified=False)
		previous = record.name
	return previous


# The field of the name of a partner, which ERPNext keeps beside an ID that may be a number of a naming series.
PARTY_NAME_FIELDS = MappingProxyType({"Customer": "customer_name", "Supplier": "supplier_name"})


def party_name(party_type: str, party: str) -> str | None:
	"""The name of the customer or supplier now, None for another party type or one that does not exist."""
	field = PARTY_NAME_FIELDS.get(party_type)
	return frappe.db.get_value(party_type, party, field) if field else None


def follow_party_name(party_type: str, party: str, name: str | None) -> None:
	"""Give the records of the partner the name it has now. The name is no part of the proof, which the query, its
	answer and its file are, so it follows the partner as the link to it does when the partner gets another ID."""
	table = frappe.qb.DocType(DOCTYPE)
	(
		frappe.qb.update(table)
		.set(table.party_name, name)
		.where(table.party_type == party_type)
		.where(table.party == party)
		.run()
	)


def release_party(doc: Document, method: str | None = None) -> None:
	"""doc_events on_trash of Customer and Supplier: a partner without any business, such as one created by mistake,
	can be deleted although records of its confirmations name it.

	Frappe refuses to delete a document that another links to, through a Dynamic Link as through a Link
	(check_if_doc_is_dynamically_linked in frappe/model/delete_doc.py), and a record cannot be deleted, so it would
	hold the partner for good. Its records let it go: they keep its ID as text in deleted_party beside its name and
	link to it no more, as when Frappe renames the partner. They do so only once nothing else holds the partner; the
	checks of Frappe run here first without the records, and an invoice, a payment or an entry of the ledger refuses
	the deletion with the message of Frappe, the records untouched. A partner whose records a filing or an invoice used
	as evidence stays, by the link of the records: the records of „USt-IdNrn. prüfen“ name the filing, not the
	invoices behind it, which can be cancelled and deleted."""
	records = frappe.get_all(
		DOCTYPE,
		filters={"party_type": doc.doctype, "party": doc.name},
		fields=["name", *SOURCE_FIELDS.values()],
	)
	if not records or any(record.get(field) for record in records for field in SOURCE_FIELDS.values()):
		return
	if not doc.flags.force_delete:
		_refuse_while_linked(doc)
	table = frappe.qb.DocType(DOCTYPE)
	(
		frappe.qb.update(table)
		.set(table.deleted_party, doc.name)
		.set(table.party, None)
		.where(table.party_type == doc.doctype)
		.where(table.party == doc.name)
		.run()
	)


def _refuse_while_linked(doc: Document) -> None:
	"""The checks frappe.delete_doc runs after on_trash, without the records of the partner, with the message it
	gives for a document that can be disabled, as a customer and a supplier can."""
	try:
		check_if_doc_is_linked(doc)
		for link in get_dynamic_linked_docs(doc):
			if link["reference_doctype"] != DOCTYPE:
				raise_link_exists_exception(
					doc, link["reference_doctype"], link["reference_docname"], link["at_position"]
				)
	except frappe.LinkExistsError:
		frappe.throw(
			_("You can disable this {0} instead of deleting it.").format(_(doc.doctype)),
			frappe.LinkExistsError,
		)


def latest(company: str, vat_ids: Iterable[str]) -> dict[str, frappe._dict]:
	"""The newest record of each USt-IdNr. that the company asked about, by the number: queries run one after
	the other and each is stored when it is answered."""
	numbers = sorted({vat_id for vat_id in vat_ids if vat_id})
	if not numbers:
		return {}
	found: dict[str, frappe._dict] = {}
	for record in frappe.get_all(
		DOCTYPE,
		filters={"company": company, "requested": ["in", numbers]},
		fields=list(LATEST_FIELDS),
		order_by="creation desc",
	):
		found.setdefault(record.requested, record)
	return found


def _site_time(moment: datetime | None) -> datetime | None:
	"""A moment with its zone as the Datetime fields of the site keep it: in the time zone of the system."""
	return None if moment is None else convert_utc_to_system_timezone(moment).replace(tzinfo=None)
