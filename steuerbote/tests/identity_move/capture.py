"""The filings and the identity facts of a site as JSON, with the code of Steuerbote 0.16.3 and with this one:

	bench --site <site> execute steuerbote.tests.identity_move.capture.run --kwargs "{'path': '<file>'}"

For each document that goes to ELSTER: the envelope header of a Prüfen in the simulation and its Nutzdaten, or the
class and the message of the error that stops them; for each draft the status and the codes of the hints and findings
of a fresh Berechnen, rolled back, and what its check before a transmission says; for each Jahresabschluss the data of the Offenlegung (address, register,
signatures) and its XBRL where the site can write it; for each draft VAT Return the deadline that saving it computes;
for each company its small-business status and its Dauerfristverlängerung on 1 January of 2025 to 2028, read from the
old tables before the move as the move reads them (a year is known where the Annual Filing Years hold it and the
Dauerfristverlängerung is in its row or, without one, not carried from an earlier year with it; any other year is
unknown) and from ERP-Germany after it. The day the files carry is pinned, so both runs write the
same one. Nothing is kept: the run ends with a rollback.
"""

import dataclasses
import json
import re
import sys
from contextlib import ExitStack
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch

import frappe
import frappe.utils
import frappe.utils.data

TODAY = datetime(2027, 3, 1, 12, 0)
YEARS = (2025, 2026, 2027, 2028)
TRANSMITTED = (
	"VAT Return",
	"VAT Return Extension",
	"Recapitulative Statement",
	"Annual VAT Return",
	"Corporate Income Tax Return",
	"Trade Tax Return",
	"Electronic Balance Sheet",
)


def run(path: str) -> None:
	try:
		with pinned_today():
			found = capture()
		Path(path).write_text(json.dumps(found, indent=1, sort_keys=True, default=str), encoding="utf-8")
	finally:
		frappe.db.rollback()


def pinned_today() -> ExitStack:
	"""Frappe's now_datetime, through which getdate(), nowdate() and today() give the day, and every copy a module of
	Steuerbote imported, at TODAY."""
	original = frappe.utils.data.now_datetime
	stack = ExitStack()
	stack.enter_context(patch.object(frappe.utils.data, "now_datetime", return_value=TODAY))
	stack.enter_context(patch.object(frappe.utils, "now_datetime", return_value=TODAY))
	for name, module in list(sys.modules.items()):
		if name.startswith("steuerbote") and getattr(module, "now_datetime", None) is original:
			stack.enter_context(patch.object(module, "now_datetime", return_value=TODAY))
	return stack


def capture() -> dict:
	from steuerbote.ebilanz.tests import taxonomy as mini_taxonomy
	from steuerbote.steuerbote.doctype.eric_settings import eric_settings

	with patch.object(eric_settings, "taxonomy_view", return_value=mini_taxonomy.view()):
		documents = {
			f"{doctype}/{name}": transmitted(frappe.get_doc(doctype, name))
			for doctype in TRANSMITTED
			if frappe.db.exists("DocType", doctype)
			for name in frappe.get_all(doctype, pluck="name", order_by="name")
		}
		documents.update(
			{
				f"Annual Accounts/{name}": annual_accounts(frappe.get_doc("Annual Accounts", name))
				for name in frappe.get_all("Annual Accounts", pluck="name", order_by="name")
			}
		)
		calculations = {
			f"{doctype}/{name}": calculated(doctype, name)
			for doctype in (*TRANSMITTED, "Annual Accounts")
			if frappe.db.exists("DocType", doctype)
			for name in frappe.get_all(doctype, filters={"docstatus": 0}, pluck="name", order_by="name")
		}
	deadlines = {
		name: deadline(name)
		for name in frappe.get_all("VAT Return", filters={"docstatus": 0}, pluck="name", order_by="name")
	}
	companies = {name: facts(name) for name in frappe.get_all("Company", pluck="name", order_by="name")}
	return {
		"documents": documents,
		"calculations": calculations,
		"deadlines": deadlines,
		"companies": companies,
		"companies_of": companies_of(),
	}


def companies_of() -> dict[str, str]:
	"""The company of each document by its key in the sections, for what compare.py expects of one company."""
	found = {}
	for doctype in (*TRANSMITTED, "Annual Accounts"):
		if frappe.db.exists("DocType", doctype):
			for row in frappe.get_all(doctype, fields=["name", "company"]):
				found[f"{doctype}/{row.name}"] = row.company
	for row in frappe.get_all("VAT Return", filters={"docstatus": 0}, fields=["name", "company"]):
		found[row.name] = row.company
	return found


def _failure(error: Exception) -> dict:
	frappe.local.message_log = []
	return {"error": type(error).__name__, "message": normalized(str(error))}


def normalized(text: str) -> str:
	"""A message without markup and with single blanks, as both runs write it."""
	return " ".join(re.sub(r"<[^>]+>", " ", text).split())


def calculated(doctype: str, name: str) -> dict:
	"""Berechnen of a draft and the check before a transmission, rolled back: the status and the codes of the hints and
	findings, or the error of each."""
	frappe.db.savepoint("capture_calculation")
	try:
		doc = frappe.get_doc(doctype, name)
		try:
			doc.calculate()
			doc.reload()
			found = {"status": doc.get("status"), "codes": codes(doc)}
		except Exception as error:
			found = _failure(error)
		check = getattr(doc, "check_transmittable", None)
		if check is not None:
			try:
				check()
				found["transmittable"] = "ok"
			except Exception as error:
				found["transmittable"] = _failure(error)
		return found
	finally:
		frappe.db.rollback(save_point="capture_calculation")


def codes(doc) -> dict:
	"""The codes of the rows of the tables of hints and findings, or the text of findings kept as text."""
	found = {}
	for fieldname in ("hints", "findings"):
		value = doc.get(fieldname)
		if isinstance(value, list):
			found[fieldname] = sorted(str(row.get("code") or "") for row in value)
		elif value:
			found[fieldname] = normalized(str(value))
	return found


def transmitted(doc) -> dict:
	from steuerbote.eric.result import Operation
	from steuerbote.steuerbote.doctype.elster_transmission.transmission import envelope_header

	try:
		header = envelope_header(doc, frappe.get_single("ERiC Settings"), Operation.VALIDATE, True)
		return {"header": dataclasses.asdict(header), "nutzdaten": doc.nutzdaten(header.hersteller_id)}
	except Exception as error:
		return _failure(error)


def annual_accounts(doc) -> dict:
	from steuerbote.steuerbote.doctype.annual_accounts import xbrl_export

	found = {}
	for key, build in (("master_data", xbrl_export.master_data), ("notes", xbrl_export.notes)):
		try:
			found[key] = repr(build(doc))
		except Exception as error:
			found[key] = _failure(error)
	return found


def deadline(name: str) -> dict:
	frappe.db.savepoint("capture_deadline")
	try:
		doc = frappe.get_doc("VAT Return", name)
		doc.save(ignore_permissions=True)
		return {"deadline": str(doc.deadline)}
	except Exception as error:
		return _failure(error)
	finally:
		frappe.db.rollback(save_point="capture_deadline")


def facts(company: str) -> dict:
	if frappe.get_meta("Annual Filing Year").has_field("kleinunternehmer"):
		return old_facts(company)
	return new_facts(company)


def old_facts(company: str) -> dict:
	small = {
		int(row.year): bool(row.kleinunternehmer)
		for row in frappe.get_all(
			"Annual Filing Year",
			filters={"parent": company, "parenttype": "Annual Filing Settings"},
			fields=["year", "kleinunternehmer"],
		)
	}
	extended = {
		int(row.year): bool(row.dauerfristverlaengerung)
		for row in frappe.get_all(
			"VAT Return Prepayment",
			filters={"parent": company, "parenttype": "VAT Return Settings"},
			fields=["year", "dauerfristverlaengerung"],
		)
	}
	found = {}
	for year in YEARS:
		carried = _carried(extended, year)
		known = year in small and (year in extended or not carried)
		found[str(year)] = {
			"small_business": small[year] if known else None,
			"permanent_extension": extended.get(year, False) if known else None,
		}
	return found


def _carried(extended: dict[int, bool], year: int) -> bool:
	"""Whether the latest earlier row of the Dauerfristverlängerung had it: 0.16 then called the year not recorded."""
	earlier = [found for found in extended if found < year]
	return bool(earlier) and extended[max(earlier)]


def new_facts(company: str) -> dict:
	is_small_business = frappe.get_attr("erp_germany.identity.is_small_business")
	tax_regime = frappe.get_attr("erp_germany.identity.tax_regime")
	found = {}
	for year in YEARS:
		day = date(year, 1, 1)
		regime = tax_regime(company, day)
		found[str(year)] = {
			"small_business": is_small_business(company, day),
			"permanent_extension": None if regime is None else bool(regime["permanent_extension"]),
		}
	return found
