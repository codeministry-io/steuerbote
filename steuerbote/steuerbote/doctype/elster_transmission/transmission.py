"""Prüfen, Testsenden and Senden of a filing through ERiC, each run recorded as an ELSTER Transmission.

Three documents go to ELSTER this way: the VAT Return (Umsatzsteuer-Voranmeldung) and the VAT Return Extension
(form USt 1 H, Dauerfristverlängerung), both of the Datenart UStVA, and the Recapitulative Statement
(Zusammenfassende Meldung) of the Datenart ZMDO. The annual documents follow with their modules, the Erklärungen
USt, KSt and GewSt and the E-Bilanz, through the base steuerbote/steuerbote/annual_filing.py. All inherit
Transmittable, so that every run goes the same way.
transmit checks the document and puts the run into a background job, run_transmission, which writes the Nutzdaten
of the document, hands them to steuerbote.eric, through the worker of an installed runtime or the simulation, and
records the result. While it runs, the document is locked and cannot change, so that the job files exactly what it
sent. Only a Senden that ELSTER accepted files the document: the job submits it with flags.filing_transmission set.
A run whose job is gone is closed by the form or by the next run, a check as failed, a test send or send as
unknown, since it may have reached ELSTER. Certificate and password never become arguments of the job, nor does
anything that unlocks them: stash_certificate keeps them encrypted for a few minutes, for the user who entered them
and the document they entered them for, transmit hands them over to the transmission it starts for that user and
document, and the job takes them by the name of its transmission, once. After a Senden that ELSTER accepted or
whose outcome is unknown, the Finanzamt or the BZSt has the document as it was sent, or may have it: nothing of the
draft changes then but its remarks, Buchen submits it as it is, and after an unknown outcome the note of its filing.

A document that transmits has the fields company, year and transmission_in_progress and provides datenart(), the
Datenart it goes as (steuerbote.eric.datenart); nutzdaten(hersteller_id), the Nutzdaten for ERiC, which an
Erklärung writes without the Hersteller-ID; check_transmittable(), which refuses a document that cannot go yet; and
check_can_be_sent(), the guards of Senden, which files the document once. It may provide elster_tax_number(), the
Steuernummer whose Finanzamt receives it, by default that of the VAT Return Settings, and nutzdaten_datenlieferant(),
the DatenLieferant of the NutzdatenHeader that the E-Bilanz names. What ERiC prints after a send, its printout(), is
the Übertragungsprotokoll or, for an Erklärung, the Freizeichnungsdokument (steuerbote.eric.datenart); the record
keeps either in protocol_pdf.
"""

import base64
import binascii
from collections.abc import Collection
from datetime import date

import frappe
from frappe import _
from frappe.model import no_value_fields, table_fields
from frappe.model.document import Document
from frappe.rate_limiter import rate_limit
from frappe.recorder import do_not_record
from frappe.utils import cast, cint, escape_html, getdate, now_datetime, strip_html, today
from frappe.utils.background_jobs import is_job_enqueued

import steuerbote
from steuerbote.eric import secrets
from steuerbote.eric.datenart import FREIZEICHNUNGSDOKUMENT, Datenart
from steuerbote.eric.header import EnvelopeHeader
from steuerbote.eric.result import TESTMERKER, Operation, Outcome
from steuerbote.eric.runtime import RuntimeIntegrityError
from steuerbote.eric.service import PIN
from steuerbote.steuerbote import company_identity, guards
from steuerbote.steuerbote.doctype.elster_transmission import messages
from steuerbote.steuerbote.doctype.elster_transmission.elster_transmission import (
	DOCUMENT_TYPES,
	EXTERN,
	FAILED,
	RUNNING,
	SEND,
	SUCCEEDED,
	TEST_SEND,
	UNKNOWN,
	VALIDATE,
)
from steuerbote.steuerbote.doctype.eric_settings.eric_settings import eric_log_root
from steuerbote.steuerbote.doctype.vat_return import transmission_adapter

TRANSMISSION = "ELSTER Transmission"
ERIC_SETTINGS = "ERiC Settings"
OPERATIONS = (VALIDATE, TEST_SEND, SEND)
LOCK_FIELD = "transmission_in_progress"
TRANSMISSION_JOB = "steuerbote.steuerbote.doctype.elster_transmission.transmission.run_transmission"
TRANSMISSION_EVENT = "steuerbote_elster_transmission"
# The worker of steuerbote.eric is ended after two minutes; the job keeps time to record the result.
TRANSMISSION_TIMEOUT = 300
TRANSMIT_ATTEMPTS = 3
# One case per delivery, so its NutzdatenTicket is 1 (ERiC-Entwicklerhandbuch 44.3.6.0, p. 95).
NUTZDATEN_TICKET = "1"
# Kz 09 and the header of the simulation: five digits as ELSTER wants them, and no Hersteller-ID anyone has.
SIMULATION_HERSTELLER_ID = "00000"
DEFAULT_PRODUKT_NAME = "steuerbote"
# The .pfx file of an ELSTER certificate has a few kilobytes.
MAX_CERTIFICATE_BYTES = 32 * 1024
MAX_ENCODED_CERTIFICATE = 4 * -(-MAX_CERTIFICATE_BYTES // 3)
# Each stash stays in the Redis cache for up to its 15 minutes, which evicts what it cannot hold.
STASH_LIMIT = 10
STASH_SECONDS = secrets.TTL_SECONDS
# What a document that ELSTER has, or may have, still changes: its remarks, which are Steuerbote's own and go into no
# Nutzdaten.
# The remarks, and the Steuernummer of an exported file, which building the file writes.
EXPORT_TAX_NUMBER = "export_steuernummer"
CHANGEABLE_AFTER_SENDING = frozenset({"remarks", EXPORT_TAX_NUMBER})


class Transmittable:
	"""A document that goes to ELSTER through ERiC, mixed into its controller before Document."""

	def elster_state(self) -> dict:
		"""For the banner and the buttons of the form: whether ERiC runs as a simulation, whether the lock of a
		transmission is stale, whether ELSTER accepted the document while its submission failed, the Senden that
		locks the draft, which then keeps all but its remarks (refuse_if_sent), with status and Transferticket, and
		what ERiC prints after a send of it."""
		simulation = frappe.get_cached_doc(ERIC_SETTINGS).simulation
		draft = self.docstatus == 0 and not self.is_new()
		sent = self.sent_record() if draft else None
		locked = None
		if sent:
			locked = {"transmission": sent.name, "status": sent.status, "transferticket": sent.transferticket}
		return {
			"simulation": bool(cint(simulation)),
			"stale": draft and self._has_stale_transmission(),
			"sent": draft and self.was_accepted(),
			"locked": locked,
			"printout": self.printout(),
		}

	def printout(self) -> str:
		"""What ERiC prints after an accepted send of the document: the Übertragungsprotokoll, or the
		Freizeichnungsdokument of an Erklärung (ERiC-Entwicklerhandbuch 44.3.6.0, Kap. 5.1.4.3 and 5.1.4.4)."""
		return self.datenart().printout

	def elster_tax_number(self) -> str:
		"""The 13-digit Steuernummer the document goes under, whose Finanzamt receives it: the company's Steuernummer for
		VAT on the day of the filing (filing_day)."""
		return vat_return_tax_number(self.company, company_identity.filing_day(self))

	def sent_tax_number(self) -> str | None:
		"""The 13-digit Steuernummer the filing of the document carried, as its record keeps it: the accepted Senden,
		or the filing outside Steuerbote with the number of the day it was handed in."""
		filed = next((row for row in self.filings() if row.status == SUCCEEDED), None)
		return frappe.db.get_value(TRANSMISSION, filed.name, "steuernummer") or None if filed else None

	def goes_to_another_authority(self) -> bool:
		"""Whether the document goes to an authority other than the Finanzamt and so carries no Steuernummer; the
		Zusammenfassende Meldung, which goes to the BZSt, says so."""
		return False

	def remember_export_tax_number(self, elster: str | None) -> None:
		"""Keep the 13-digit Steuernummer an exported file of the draft carries, as the file was built; a filing outside
		Steuerbote with that file goes under it."""
		if self.docstatus == 0 and self.meta.has_field(EXPORT_TAX_NUMBER):
			self.db_set(EXPORT_TAX_NUMBER, elster or None, update_modified=False)

	def filed_outside_tax_number(self, filed_on) -> str | None:
		"""The 13-digit Steuernummer of a filing outside Steuerbote: the one its exported file carried when it was
		built, else the one of the day it was handed in (company_identity.filed_tax_number); None for a Datenart that
		goes to another authority."""
		if self.goes_to_another_authority():
			return None
		exported = self.get(EXPORT_TAX_NUMBER) if self.meta.has_field(EXPORT_TAX_NUMBER) else None
		if exported:
			return exported
		scope = self.tax_scope() if callable(getattr(self, "tax_scope", None)) else company_identity.Scope.VAT
		found = company_identity.filed_tax_number(
			self.company, company_identity.filing_day(self), getdate(filed_on or today()), scope
		)
		return found.elster if found else None

	def nutzdaten_datenlieferant(self) -> str | None:
		"""The DatenLieferant of the NutzdatenHeader, which the envelope carries for a Datenart that names one; the
		E-Bilanz does (steuerbote/steuerbote/annual_filing.py), the documents of the UStVA and ZMDO name none."""
		return None

	@frappe.whitelist(methods=["POST"])
	@guards.on_stored("write")
	def transmit(self, operation: str, token: str | None = None) -> str:
		"""Prüfen, Testsenden or Senden: check that the document can go, then run it in a background job.

		Testsenden and Senden take certificate and password as ``token`` from stash_certificate(), which this
		request hands over to its transmission; the job is given the transmission only. They send the data of the
		document to ELSTER, also as a test, so they need the permission to submit it; Prüfen needs the permission to
		change it. Returns the name of the ELSTER Transmission that records the run.
		"""
		if operation not in OPERATIONS:
			frappe.throw(_("Steuerbote knows no ELSTER procedure {0}.").format(escape_html(str(operation))))
		if operation != VALIDATE:
			guards.require_permission_to_send(self)
		for _attempt in range(TRANSMIT_ATTEMPTS):
			try:
				return self._transmit(operation, token)
			except frappe.QueryDeadlockError:
				# MariaDB refuses a transaction whose snapshot predates a concurrent update of the naming series
				# of the ELSTER Transmission; only a new transaction gets past it.
				frappe.db.rollback()
		frappe.throw(
			_("Another transmission of {0} was being recorded at the same moment. Start {1} again.").format(
				escape_html(self.company), self.name
			),
			title=_("ELSTER Transmission"),
		)

	def _transmit(self, operation: str, token: str | None) -> str:
		self.lock_for_transmission()
		self.check_transmittable()
		self._close_stale_transmission()
		settings = frappe.get_single(ERIC_SETTINGS)
		simulation = bool(cint(settings.simulation))
		if not simulation:
			require_privacy_notice(settings)
		if operation == SEND:
			if simulation:
				frappe.throw(
					_(
						"Senden needs an installed ERiC runtime and a Hersteller-ID. In the simulation, only Prüfen and Testsenden are possible."
					)
				)
			self.check_can_be_sent()
		if operation != VALIDATE and not simulation and not token:
			frappe.throw(_("Choose the certificate file and enter its password."))
		if not simulation:
			self._require_runtime(Operation(operation), settings.hersteller_id or "")
		transmission = self.new_transmission(operation, simulated=simulation)
		if operation != VALIDATE and not simulation:
			self.hand_over_certificate(token, transmission.name)
		self.db_set(LOCK_FIELD, 1, update_modified=False)
		frappe.enqueue(
			TRANSMISSION_JOB,
			queue="long",
			timeout=TRANSMISSION_TIMEOUT,
			job_id=transmission_job_id(transmission.name),
			enqueue_after_commit=True,
			name=self.name,
			operation=operation,
			transmission=transmission.name,
		)
		return transmission.name

	def _require_runtime(self, operation: Operation, hersteller_id: str) -> None:
		"""Refuse at the button what the job would refuse for want of a runtime, so that no failed record is left; a
		runtime whose files differ from its manifest is left to the job, which records why it does not load it."""
		kind = self.datenart()
		try:
			found = transmission_adapter.detect_runtime(kind, operation, hersteller_id, eric_log_root())
		except RuntimeIntegrityError:
			return
		if found is None:
			no_runtime(kind)

	def hand_over_certificate(self, token: str, transmission: str) -> None:
		"""Give the certificate that the user entered for this document to the transmission, under whose name its
		job alone takes it."""
		try:
			secrets.hand_over(
				token, transmission, user=frappe.session.user, document=(self.doctype, self.name)
			)
		except secrets.SecretsMismatch:
			frappe.throw(
				_(
					"The certificate was entered for another document or by another user. Enter it again for {0}."
				).format(self.name)
			)
		except secrets.SecretsExpired:
			certificate_gone()

	@frappe.whitelist(methods=["POST"])
	@guards.on_stored("write")
	def release_stale_transmission(self) -> None:
		"""Close the run whose background job is gone, a worker that stopped for instance, and lift its lock,
		so that the document can be used again; the form calls this when it finds such a lock."""
		self.lock_for_transmission()
		self._close_stale_transmission()

	def lock_for_transmission(self) -> None:
		"""Hold the row of the document until the request ends and read it fresh: two requests cannot start a
		transmission together, and every check sees what the job will send."""
		frappe.db.get_value(self.doctype, self.name, "name", for_update=True)
		self.reload()

	def refuse_changes_while_transmitting(self) -> None:
		"""The job files exactly what it sent, so the document stays as it is while a transmission runs. The
		flag in the database counts: the form may hold a copy from before the transmission started."""
		if self.is_new() or self.flags.filing_transmission:
			return
		if cint(frappe.db.get_value(self.doctype, self.name, LOCK_FIELD)):
			frappe.throw(
				_("A transmission of {0} is running. Wait for its result before changing it.").format(
					self.name
				)
			)

	def _close_stale_transmission(self) -> None:
		"""Refuse a second run while one is queued or running; close the record of a run whose job is gone
		and lift the lock."""
		if not cint(self.get(LOCK_FIELD)):
			return
		running = self._running_transmissions()
		if any(is_job_enqueued(transmission_job_id(name)) for name in running):
			frappe.throw(_("A transmission of {0} is running. Wait for its result.").format(self.name))
		for name in running:
			close_stale_transmission(frappe.get_doc(TRANSMISSION, name))
		self.db_set(LOCK_FIELD, 0, update_modified=False)

	def _has_stale_transmission(self) -> bool:
		if not cint(self.get(LOCK_FIELD)):
			return False
		return not any(is_job_enqueued(transmission_job_id(name)) for name in self._running_transmissions())

	def _running_transmissions(self) -> list[str]:
		return frappe.get_all(
			TRANSMISSION,
			filters={"document_type": self.doctype, "document": self.name, "status": RUNNING},
			pluck="name",
		)

	def filings(self) -> list[dict]:
		"""The records that file this document, see filings()."""
		return filings(self.doctype, [self.name])

	def was_accepted(self) -> bool:
		"""Whether ELSTER accepted a real Senden of the document."""
		return self.accepted_send() is not None

	def accepted_send(self) -> dict | None:
		"""The record of a real Senden of the document that ELSTER accepted, if there is one."""
		return next(
			(row for row in self.filings() if row.operation == SEND and row.status == SUCCEEDED), None
		)

	def sent_record(self) -> dict | None:
		"""The record of the latest real Senden of the document that ELSTER accepted or whose outcome is unknown,
		if there is one."""
		return next((row for row in self.filings() if row.operation == SEND), None)

	def refuse_changes_after_sending(self, filing: Collection[str] = ()) -> None:
		"""A draft that ELSTER accepted, or may have received, is filed as it was sent, also when its submission
		failed: a save keeps every value but the remarks, Buchen submits the draft as it is, and the note of its
		filing after an unknown outcome sets the fields of ``filing`` besides. A change goes to the Finanzamt or the
		BZSt as a new document that corrects it."""
		before = self.get_doc_before_save()
		if before is None or before.docstatus != 0:
			return
		if changed_fields(before, self, {*CHANGEABLE_AFTER_SENDING, *filing}):
			self.refuse_if_sent()

	def refuse_if_sent(self) -> None:
		"""Refuse to change a draft that ELSTER has, or may have, by a save, by Berechnen or by discarding it."""
		sent = self.sent_record()
		if sent is None:
			return
		if sent.status == UNKNOWN:
			frappe.throw(
				_(
					"Whether {0} reached ELSTER is unknown, so {1} stays as it was sent. Check in Mein ELSTER whether it arrived: if it did, note its filing; if not, a System Manager deletes {0}, then it can change again. Only its remarks can change meanwhile."
				).format(sent.name, self.name)
			)
		frappe.throw(
			_(
				"{0} was transmitted with Transferticket {1}: it can only be submitted with Buchen as it was sent, and a change needs a new document that corrects it. Only its remarks can still change."
			).format(self.name, sent.transferticket)
		)

	def before_discard(self) -> None:
		"""Discarding a draft cancels it in ERPNext, which takes nothing back from ELSTER."""
		self.refuse_if_sent()

	def latest_run(self) -> dict | None:
		"""For the form: the latest Prüfen, Testsenden or Senden of the document that has finished, with how many
		errors and hints ERiC or the simulation gave and the first of each (messages.summary)."""
		if self.is_new():
			return None
		latest = frappe.get_all(
			TRANSMISSION,
			filters={
				"document_type": self.doctype,
				"document": self.name,
				"operation": ["in", OPERATIONS],
				"status": ["!=", RUNNING],
			},
			order_by="creation desc",
			limit=1,
			pluck="name",
		)
		if not latest:
			return None
		transmission = frappe.get_doc(TRANSMISSION, latest[0])
		return {
			"name": transmission.name,
			"operation": transmission.operation,
			"status": transmission.status,
			"simulated": cint(transmission.simulated),
			**messages.summary(transmission.messages),
		}

	def new_transmission(
		self,
		operation: str,
		*,
		simulated: bool,
		status: str = RUNNING,
		remarks: str | None = None,
		filed_via: str | None = None,
		transferticket: str | None = None,
		filed_on=None,
	) -> Document:
		now = now_datetime()
		return guards.insert_record(
			frappe.get_doc(
				{
					"doctype": TRANSMISSION,
					"document_type": self.doctype,
					"document": self.name,
					"company": self.company,
					"operation": operation,
					"status": status,
					"simulated": int(simulated),
					"user": frappe.session.user,
					"started_at": now,
					"finished_at": None if status == RUNNING else now,
					"remarks": remarks,
					"filed_via": filed_via,
					"transferticket": transferticket,
					"filed_on": filed_on,
					"steuernummer": self.filed_outside_tax_number(filed_on)
					if operation == EXTERN and status == SUCCEEDED
					else None,
				}
			)
		)


def dashboard(doctype: str) -> dict:
	"""The connections of a document of ``doctype`` to its ELSTER Transmissions, which name it by
	document_type and document."""
	return {
		"fieldname": "document",
		"dynamic_links": {"document": [doctype, "document_type"]},
		"transactions": [{"label": _("ELSTER"), "items": [TRANSMISSION]}],
	}


def filings(doctype: str, names: list[str]) -> list[dict]:
	"""The records of the given documents that file them, or may have: a real Senden that ELSTER accepted or
	whose outcome is unknown, and a filing outside Steuerbote; the latest first. A cancelled document counts
	as well, since cancelling it in ERPNext takes nothing back from the Finanzamt."""
	if not names:
		return []
	return frappe.get_all(
		TRANSMISSION,
		filters={
			"document_type": doctype,
			"document": ["in", names],
			"operation": ["in", (SEND, EXTERN)],
			"status": ["in", (SUCCEEDED, UNKNOWN)],
			"simulated": 0,
		},
		fields=["name", "document", "operation", "status", "transferticket", "finished_at"],
		order_by="creation desc",
	)


def changed_fields(before: Document, after: Document, kept: Collection[str] = ()) -> list[str]:
	"""The fields of a document whose values differ between two versions of it, each value as Frappe casts it for
	its fieldtype and a table row by row; the fields of ``kept`` do not count."""
	return [
		field.fieldname
		for field in after.meta.fields
		if field.fieldname not in kept
		and not field.get("is_virtual")
		and (field.fieldtype in table_fields or field.fieldtype not in no_value_fields)
		and _values(before, field) != _values(after, field)
	]


def _values(doc: Document, field) -> object:
	if field.fieldtype not in table_fields:
		return cast(field.fieldtype, doc.get(field.fieldname))
	columns = [
		column for column in frappe.get_meta(field.options).fields if column.fieldtype not in no_value_fields
	]
	return [
		tuple(cast(column.fieldtype, row.get(column.fieldname)) for column in columns)
		for row in doc.get(field.fieldname) or ()
	]


def transmission_job_id(transmission: str) -> str:
	return f"steuerbote:elster:{transmission}"


def close_stale_transmission(transmission: Document) -> None:
	"""Close a run whose job is gone, and drop the certificate it was handed. A check never left the server, a
	test send or a send may have reached ELSTER, so its outcome is unknown."""
	secrets.discard(transmission.name)
	transferred = transmission.operation in (TEST_SEND, SEND) and not cint(transmission.simulated)
	outcome = Outcome.UNKNOWN if transferred else Outcome.FAILED
	transmission.update(
		{
			"status": UNKNOWN if transferred else FAILED,
			"outcome": outcome.value,
			"finished_at": now_datetime(),
		}
	)
	note = (
		_(
			"The transmission did not finish and its result is unknown. Before sending again, check in Mein ELSTER whether {0} arrived."
		).format(transmission.document)
		if transferred
		else _(
			"The run did not finish because its background job is gone. Nothing reached ELSTER; start it again."
		)
	)
	transmission.append("messages", {"severity": "error", "text": note})
	record(transmission)


def require_privacy_notice(settings: Document) -> None:
	"""ERiC licence, § 5 Abs. 1 and 2: the end user acknowledges the Datenschutzhinweise of the tax
	administration before using the software."""
	if not cint(settings.privacy_notice_confirmed):
		frappe.throw(
			_(
				"Before ERiC is used, the Datenschutzhinweise of the tax administration have to be read and confirmed in the ERiC Settings."
			)
		)


def record(transmission: Document) -> None:
	"""Save an ELSTER Transmission, which only Steuerbote changes."""
	guards.save_record(transmission)


@frappe.whitelist(methods=["POST"])
@do_not_record
def stash_certificate(
	document_type: str | None = None,
	document: str | None = None,
	password_protected_certificate: str | None = None,
	certificate_password: str | None = None,
) -> str:
	"""Keep the certificate (.pfx, base64) and its password for the next transmission of the document in the
	one-shot store of steuerbote.eric.secrets; returns the token that transmit() of the document takes in their
	place, for this user only. Each user stashes at most STASH_LIMIT times in STASH_SECONDS.

	Neither may escape the store on the way. The Recorder of the Administrator keeps the form of every request it
	records, so this one is never recorded. Sentry receives the raw form with an error it reports, and the dialog
	of a server error in the desk copies the arguments of the request, so whatever fails here ends as a
	ValidationError, which neither reports, with a message that names neither and no exception chained to it.
	Every parameter and local name carries "password" or "secret", which Frappe masks in its logs, its tracebacks
	and that dialog.
	"""
	try:
		token = _stash(document_type, document, password_protected_certificate, certificate_password)
	except frappe.ValidationError, frappe.PermissionError:
		raise
	except Exception:
		token = None
	if token is None:
		frappe.throw(_("The certificate could not be kept for the transmission. Try again in a moment."))
	return token


@rate_limit(limit=STASH_LIMIT, seconds=STASH_SECONDS, ip_based=False, user_based=True)
def _stash(
	document_type: str | None,
	document: str | None,
	password_protected_certificate: str | None,
	certificate_password: str | None,
) -> str:
	if document_type not in DOCUMENT_TYPES or not document:
		frappe.throw(
			_("Steuerbote transmits no document of type {0} to ELSTER.").format(_(document_type or ""))
		)
	if not frappe.db.exists(document_type, document):
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	guards.require_permission_to_send(frappe.get_doc(document_type, document))
	if len(password_protected_certificate or "") > MAX_ENCODED_CERTIFICATE:
		frappe.throw(
			_("Steuerbote takes certificate files of at most {0} KiB.").format(MAX_CERTIFICATE_BYTES >> 10)
		)
	try:
		decoded_secret = base64.b64decode(password_protected_certificate or "", validate=True)
	except binascii.Error, ValueError:
		decoded_secret = b""
	if len(decoded_secret) > MAX_CERTIFICATE_BYTES:
		frappe.throw(
			_("Steuerbote takes certificate files of at most {0} KiB.").format(MAX_CERTIFICATE_BYTES >> 10)
		)
	if not decoded_secret:
		frappe.throw(_("The certificate file could not be read. Choose the .pfx file of the ELSTER account."))
	if not PIN.fullmatch(certificate_password or ""):
		frappe.throw(
			_(
				"The certificate password has 6 to 128 characters: letters, digits, spaces and punctuation, without umlauts."
			)
		)
	return secrets.stash(
		decoded_secret, certificate_password, user=frappe.session.user, document=(document_type, document)
	)


def run_transmission(name: str, operation: str, transmission: str) -> None:
	"""Background job of Transmittable.transmit: one run through ERiC or its simulation.

	Whatever happens ends in the ELSTER Transmission, the lock of the document is released and the user who
	started the run gets a realtime notice. Only a Senden that ELSTER accepted changes the document: the job
	submits it, which files it. A run whose record was closed meanwhile as stale does nothing, since the lock
	of the document may belong to another run by now, and drops its certificate from the store.
	"""
	transmission = frappe.get_doc(TRANSMISSION, transmission)
	if transmission.status != RUNNING:
		secrets.discard(transmission.name)
		return
	doctype = transmission.document_type
	result = None
	frappe.db.savepoint("elster_transmission")
	try:
		doc = frappe.get_doc(doctype, name)
		result, nutzdaten = _call_eric(doc, Operation(operation), transmission)
		_record_result(transmission, result, nutzdaten, doc.datenart())
		if _files_the_document(result):
			_file_sent_document(doctype, name, transmission)
	except Exception as error:
		frappe.db.rollback(save_point="elster_transmission")
		_record_failure(transmission, _failure_text(error), result)
	finally:
		frappe.db.set_value(doctype, name, LOCK_FIELD, 0, update_modified=False)
	frappe.publish_realtime(
		TRANSMISSION_EVENT,
		{
			"document_type": doctype,
			"document": name,
			"transmission": transmission.name,
			"operation": transmission.operation,
			"status": transmission.status,
			"simulated": cint(transmission.simulated),
			"schema_unchecked": messages.summary(transmission.messages)["schema_unchecked"],
		},
		user=transmission.user,
		after_commit=True,
	)


def _call_eric(doc: Document, operation: Operation, transmission: Document):
	settings = frappe.get_single(ERIC_SETTINGS)
	simulation = bool(cint(settings.simulation))
	if not simulation:
		require_privacy_notice(settings)
	certificate_secret, certificate_password = _take_certificate(doc, transmission)
	header = envelope_header(doc, settings, operation, simulation)
	nutzdaten = doc.nutzdaten(header.hersteller_id)
	transmission.steuernummer = None if doc.datenart().recipient else doc.elster_tax_number()
	runtime_info = (
		None if simulation else _installed_runtime(doc, operation, header.hersteller_id, transmission)
	)
	result = transmission_adapter.run(
		operation, nutzdaten, header, runtime_info, certificate_secret, certificate_password
	)
	return result, nutzdaten


def envelope_header(
	doc: Document, settings: Document, operation: Operation, simulation: bool
) -> EnvelopeHeader:
	"""The header of the delivery. Its Hersteller-ID is the one of the ERiC Settings, which the runtime and
	Kz 09 of the Nutzdaten of the UStVA carry as well; only the simulation runs without one.

	The document names its Datenart. Voranmeldung and form USt 1 H are both the datenartVersion UStVA_<Jahr>,
	which the Datenartversionmatrix of the ERiC documentation 44.3.6.0 gives „Mit UStDV und UStSV“, with the
	plugin checkUStVA_<Jahr>, for the Finanzamt of the Steuernummer; the Zusammenfassende Meldung is ZMDO for BF.
	The Steuernummer is the one the document goes under (elster_tax_number), and a Datenart whose NutzdatenHeader names
	the DatenLieferant, the E-Bilanz, takes the one of the document.
	"""
	hersteller_id = settings.hersteller_id or (SIMULATION_HERSTELLER_ID if simulation else "")
	datenlieferant = settings.datenlieferant or (doc.company if simulation else "")
	if not hersteller_id:
		frappe.throw(_("Enter the Hersteller-ID in the ERiC Settings."))
	if not datenlieferant:
		frappe.throw(_("Enter the Datenlieferant in the ERiC Settings."))
	kind = doc.datenart()
	return EnvelopeHeader(
		hersteller_id=hersteller_id,
		datenlieferant=datenlieferant,
		produkt_name=settings.produkt_name or DEFAULT_PRODUKT_NAME,
		produkt_version=steuerbote.__version__,
		empfaenger=kind.recipient or finanzamt(doc),
		datenart_version=kind.version,
		testmerker=TESTMERKER if operation is Operation.TEST_SEND else None,
		nutzdaten_ticket=NUTZDATEN_TICKET,
		nutzdaten_datenlieferant=doc.nutzdaten_datenlieferant() if kind.nutzdaten_datenlieferant else None,
	)


def finanzamt(doc: Document) -> str:
	"""The Bundesfinanzamtsnummer: "die ersten 4 Stellen der 13-stelligen Steuernummer" (ERiC-API-Referenz), of the
	Steuernummer the document goes under."""
	return doc.elster_tax_number()[:4]


def vat_return_tax_number(company: str, day: date) -> str:
	"""The 13 digits of the Steuernummer for VAT a filing of the period ending on the day goes under: the one
	registered on the day it is sent (company_identity.sending_tax_number), read past permission level 1."""
	return company_identity.sending_tax_number(company, day, company_identity.Scope.VAT).elster


def _take_certificate(doc: Document, transmission: Document) -> tuple[bytes | None, str | None]:
	"""What transmit handed over to a Testsenden or Senden outside the simulation, for the user who started it and
	for this document."""
	if transmission.operation == VALIDATE or cint(transmission.simulated):
		return None, None
	try:
		return secrets.take(transmission.name, user=transmission.user, document=(doc.doctype, doc.name))
	except secrets.SecretsExpired:
		certificate_gone()


def _installed_runtime(doc: Document, operation: Operation, hersteller_id: str, transmission: Document):
	"""The runtime with the plugin of the Datenart of the document; ERiC writes its eric.log beside the site, one
	per run."""
	kind = doc.datenart()
	try:
		runtime_info = transmission_adapter.detect_runtime(
			kind, operation, hersteller_id, eric_log_root() / transmission.name
		)
	except RuntimeIntegrityError as error:
		frappe.throw(
			_(
				"The libraries of the installed ERiC {0} differ from its manifest: {1}. Steuerbote does not load them; remove the directory of the version and install it again."
			).format(error.version, ", ".join(error.problems))
		)
	if runtime_info is None:
		no_runtime(kind)
	return runtime_info


def no_runtime(kind: Datenart) -> None:
	frappe.throw(
		_(
			"No installed ERiC runtime has the plugin {0} of the Datenart {1}. Install a runtime with it in the ERiC Settings; a beta serves Prüfen and Testsenden only."
		).format(kind.plugin, kind.version)
	)


def certificate_gone() -> None:
	frappe.throw(
		_(
			"The certificate and its password are no longer available. Start the transmission again and enter them anew."
		)
	)


def _status(result) -> str:
	if result.ok:
		return SUCCEEDED
	return UNKNOWN if result.outcome is Outcome.UNKNOWN else FAILED


def _files_the_document(result) -> bool:
	return result.operation is Operation.SEND and result.outcome is Outcome.ACCEPTED and not result.simulated


def _record_result(transmission: Document, result, nutzdaten: str, kind: Datenart) -> None:
	sent_number = transmission.get("steuernummer")
	transmission.reload()
	transmission.update(
		{
			"steuernummer": sent_number,
			"status": _status(result),
			"outcome": result.outcome.value,
			"simulated": int(result.simulated),
			"eric_version": result.eric_version,
			"transferticket": result.transferticket,
			"testmerker": result.testmerker,
			"finished_at": now_datetime(),
		}
	)
	transmission.set("messages", _message_rows(result, kind))
	response = result.server_response_xml
	files = {
		"xml": ("nutzdaten.xml", nutzdaten.encode()),
		"protocol_pdf": (printout_file(kind), result.protocol_pdf),
		"response_xml": ("serverantwort.xml", response.encode() if response else None),
	}
	for fieldname, (suffix, content) in files.items():
		transmission.set(fieldname, _attach_to_transmission(transmission, fieldname, suffix, content))
	record(transmission)


def printout_file(kind: Datenart) -> str:
	"""The end of the name of the file of what ERiC prints: freizeichnungsdokument.pdf for an Erklärung, else
	protokoll.pdf, the Übertragungsprotokoll or the preview of a check."""
	return "freizeichnungsdokument.pdf" if kind.printout == FREIZEICHNUNGSDOKUMENT else "protokoll.pdf"


def _message_rows(result, kind: Datenart | None = None) -> list[dict]:
	"""The messages of the run, each field ERiC names by its path named as the Vordruck names it (messages.readable)."""
	rows = []
	for message in result.messages:
		text, field = message.text, message.field
		if kind is not None:
			text, field = messages.readable(text or "", field, kind.name, kind.year)
		rows.append({"severity": message.severity, "code": message.code, "text": text, "field": field})
	return rows


def _attach_to_transmission(
	transmission: Document, fieldname: str, suffix: str, content: bytes | None
) -> str | None:
	"""A private File on the ELSTER Transmission; returns its address for the field.

	A file that cannot be stored is named in the messages instead: the record of the run, its Transferticket
	above all, matters more than any one of its files.
	"""
	if not content:
		return None
	file_name = f"{transmission.document}-{transmission.operation}-{suffix}"
	frappe.db.savepoint("elster_file")
	try:
		file = frappe.get_doc(
			{
				"doctype": "File",
				"file_name": file_name,
				"attached_to_doctype": TRANSMISSION,
				"attached_to_name": transmission.name,
				"attached_to_field": fieldname,
				"is_private": 1,
				"content": content,
			}
		).insert(ignore_permissions=True)
	except Exception as error:
		frappe.db.rollback(save_point="elster_file")
		transmission.append(
			"messages",
			{
				"severity": "error",
				"text": _("The file {0} of the transmission could not be stored: {1}").format(
					file_name, _failure_text(error)
				),
			},
		)
		return None
	return file.file_url


def _file_sent_document(doctype: str, name: str, transmission: Document) -> None:
	"""Submit the document the Finanzamt has now. If that fails, the record says so: sending it again would
	file it twice."""
	frappe.db.savepoint("elster_filing")
	try:
		doc = frappe.get_doc(doctype, name)
		doc.flags.filing_transmission = transmission.name
		doc.submit()
	except Exception as error:
		frappe.db.rollback(save_point="elster_filing")
		transmission.reload()
		transmission.append(
			"messages", {"severity": "error", "text": _not_filed_text(transmission, _failure_text(error))}
		)
		record(transmission)


def _record_failure(transmission: Document, text: str, result) -> None:
	"""Record a run that broke off; with the result of ERiC, what ERiC answered is kept, the Transferticket
	of a Senden above all."""
	transmission.reload()
	outcome = result.outcome if result else Outcome.FAILED
	transmission.update(
		{
			"status": _status(result) if result else FAILED,
			"outcome": outcome.value,
			"finished_at": now_datetime(),
		}
	)
	if result:
		transmission.update(
			{
				"simulated": int(result.simulated),
				"eric_version": result.eric_version,
				"transferticket": result.transferticket,
				"testmerker": result.testmerker,
			}
		)
		transmission.set("messages", _message_rows(result))
		if _files_the_document(result):
			text = _not_filed_text(transmission, text)
	transmission.append("messages", {"severity": "error", "text": text})
	record(transmission)


def _not_filed_text(transmission: Document, reason: str) -> str:
	return _(
		"Transmitted with Transferticket {0}, but {1} could not be submitted: {2} Do not send it again; submit it once the cause is resolved."
	).format(transmission.transferticket, transmission.document, reason)


def _failure_text(error: Exception) -> str:
	"""What the user reads about a failure: the message of an expected error, else a pointer to the Error Log."""
	if isinstance(error, frappe.ValidationError | ValueError):
		return strip_html(str(error)).strip()
	frappe.log_error(title=_("ELSTER transmission failed"))
	return _("An unexpected error stopped the transmission. The Error Log has the details.")
