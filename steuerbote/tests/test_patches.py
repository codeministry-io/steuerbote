"""The patches of steuerbote/patches against the database of the test site."""

from dataclasses import replace
from datetime import date
from unittest.mock import MagicMock, patch

import frappe
from frappe.boot import get_bootinfo
from frappe.modules.patch_handler import PatchType, get_patches_from_app
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days

from steuerbote import identity_upgrade
from steuerbote.deadlines.annual import Note
from steuerbote.patches import fill_the_party_names_of_confirmations as party_names
from steuerbote.patches import identity_move
from steuerbote.patches import link_transmissions_to_their_document as transmissions
from steuerbote.patches import mark_the_bases_of_earlier_overrides_unknown as unknown_bases
from steuerbote.patches import move_the_identity_to_erp_germany as move_patch
from steuerbote.patches import require_erp_germany_with_the_identity as requirement
from steuerbote.patches import set_the_basis_of_overrides as bases
from steuerbote.patches import use_keys_for_kz_500 as kz500
from steuerbote.steuerbote import company_identity, deadlines
from steuerbote.tests.helpers import change_identity, make_company, make_user, set_identity
from steuerbote.ustva import Taxation

TAXATION_YEARS = "VAT Return Taxation Year"
TRANSMISSION = "ELSTER Transmission"
PATCH = "steuerbote.patches.link_transmissions_to_their_document"
BASES_PATCH = "steuerbote.patches.set_the_basis_of_overrides"
UNKNOWN_PATCH = "steuerbote.patches.mark_the_bases_of_earlier_overrides_unknown"
KZ500_PATCH = "steuerbote.patches.use_keys_for_kz_500"


class TestLinkTransmissionsToTheirDocument(IntegrationTestCase):
	"""Records from before the Dynamic Link name a VAT Return in the column vat_return, which Frappe keeps when the
	field leaves the DocType. On a site installed without that field the tests add the column themselves."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.added_column = not frappe.db.has_column(TRANSMISSION, transmissions.OLD_FIELD)
		if cls.added_column:
			frappe.db.sql_ddl(
				f"alter table `tab{TRANSMISSION}` add column `{transmissions.OLD_FIELD}` varchar(140)"
			)
			cls.forget_columns()

	@classmethod
	def tearDownClass(cls):
		if cls.added_column:
			# A schema change commits, so the records of the tests are rolled back first.
			frappe.db.rollback()
			frappe.db.sql_ddl(f"alter table `tab{TRANSMISSION}` drop column `{transmissions.OLD_FIELD}`")
			cls.forget_columns()
		super().tearDownClass()

	@staticmethod
	def forget_columns() -> None:
		frappe.client_cache.delete_value(f"table_columns::tab{TRANSMISSION}")

	def record(self, name: str, vat_return: str | None, **fields) -> str:
		"""An ELSTER Transmission as the database holds it, with ``vat_return`` in the old column."""
		frappe.get_doc(
			{"doctype": TRANSMISSION, "name": name, "operation": "send", "status": "Erfolgreich", **fields}
		).db_insert()
		table = frappe.qb.DocType(TRANSMISSION)
		old_column = frappe.qb.update(table).set(table[transmissions.OLD_FIELD], vat_return)
		old_column.where(table.name == name).run()
		return name

	def linked(self, name: str) -> tuple[str | None, str | None]:
		return frappe.db.get_value(TRANSMISSION, name, ["document_type", "document"])

	def test_runs_after_the_doctypes_are_migrated(self):
		self.assertIn(PATCH, get_patches_from_app("steuerbote", PatchType.post_model_sync))
		self.assertNotIn(PATCH, get_patches_from_app("steuerbote", PatchType.pre_model_sync))

	def test_names_the_vat_return_of_a_record_by_the_dynamic_link(self):
		name = self.record("ELSTER-PATCH-00001", "UStVA-2026-99901")
		transmissions.execute()
		self.assertEqual(self.linked(name), ("VAT Return", "UStVA-2026-99901"))

	def test_keeps_a_record_that_names_its_document(self):
		name = self.record(
			"ELSTER-PATCH-00002", None, document_type="VAT Return Extension", document="DFV-2026-99902"
		)
		transmissions.execute()
		self.assertEqual(self.linked(name), ("VAT Return Extension", "DFV-2026-99902"))

	def test_runs_again_without_changing_a_record(self):
		name = self.record("ELSTER-PATCH-00003", "UStVA-2026-99903")
		transmissions.execute()
		transmissions.execute()
		self.assertEqual(self.linked(name), ("VAT Return", "UStVA-2026-99903"))

	def test_does_nothing_on_a_site_without_the_old_column(self):
		name = self.record("ELSTER-PATCH-00004", "UStVA-2026-99904")
		with patch.object(transmissions, "OLD_FIELD", "vat_return_of_no_site"):
			transmissions.execute()
		self.assertEqual(self.linked(name), (None, None))


class TestSetTheLedgerBasisOfOverrides(IntegrationTestCase):
	"""Overrides and corrections made before they kept the amount they were made against take the amount their row
	holds: the one the ledger or Berechnen gave at their last calculation, which is what they were confirmed against."""

	def row(self, doctype: str, name: str, **fields) -> str:
		frappe.get_doc(
			{
				"doctype": doctype,
				"name": name,
				"parent": "PATCH-PARENT",
				"parentfield": "x",
				"parenttype": "x",
				**fields,
			}
		).db_insert()
		return name

	def test_runs_after_the_doctypes_are_migrated(self):
		self.assertIn(BASES_PATCH, get_patches_from_app("steuerbote", PatchType.post_model_sync))

	def test_an_override_with_a_reason_takes_the_amount_of_its_row_once(self):
		line = "Recapitulative Statement Line"
		overridden = self.row(
			line,
			"PATCH-ZM-1",
			vat_id="ATU12345678",
			art="L",
			amount=55000.99,
			override=55000,
			override_reason="Nachweis",
		)
		plain = self.row(line, "PATCH-ZM-2", vat_id="FR12345678901", art="S", amount=300)
		kept = self.row(
			line,
			"PATCH-ZM-3",
			vat_id="ESX1234567X",
			art="L",
			amount=10,
			override=8,
			override_reason="x",
			override_basis=9,
		)
		kennzahl = self.row(
			"VAT Return Kennzahl",
			"PATCH-KZ-1",
			kennzahl="81",
			amount=1000,
			override=1100,
			override_reason="Spät",
		)
		annual = self.row(
			"Annual VAT Return Line",
			"PATCH-JA-1",
			feldkennung="E3003303",
			form_amount=1200,
			correction=1100,
			correction_reason="Spät",
		)
		bases.execute()
		bases.execute()
		self.assertEqual(
			[
				frappe.db.get_value(line, overridden, "override_basis"),
				frappe.db.get_value(line, plain, "override_basis"),
				frappe.db.get_value(line, kept, "override_basis"),
				frappe.db.get_value("VAT Return Kennzahl", kennzahl, "override_basis"),
				frappe.db.get_value("Annual VAT Return Line", annual, "correction_basis"),
			],
			[55000.99, 0, 9, 1000, 1200],
		)


class TestMarkTheBasesOfEarlierOverridesUnknown(IntegrationTestCase):
	"""The basis set_the_basis_of_overrides wrote is the amount of the day of the update, not the one an override was
	made against, and it kept no record of the rows it wrote: every override and correction of a document created
	before it ran gets the mark of an unknown basis, a line by hand and a row without a reason none."""

	def setUp(self):
		self.since = frappe.db.get_value("Patch Log", {"patch": BASES_PATCH}, "creation")
		self.assertIsNotNone(self.since)

	def document(self, doctype: str, name: str, days: int) -> str:
		frappe.get_doc({"doctype": doctype, "name": name}).db_insert()
		frappe.db.set_value(doctype, name, "creation", add_days(self.since, days), update_modified=False)
		return name

	def row(self, doctype: str, name: str, parent: str, parenttype: str, **fields) -> str:
		frappe.get_doc(
			{
				"doctype": doctype,
				"name": name,
				"parent": parent,
				"parentfield": "x",
				"parenttype": parenttype,
				**fields,
			}
		).db_insert()
		return name

	def unknown(self, doctype: str, name: str, field: str) -> int:
		return frappe.db.get_value(doctype, name, field)

	def test_runs_after_the_patch_that_set_the_bases(self):
		patches = get_patches_from_app("steuerbote", PatchType.post_model_sync)
		self.assertLess(patches.index(BASES_PATCH), patches.index(UNKNOWN_PATCH))

	def test_marks_the_overrides_of_documents_created_before_the_bases_were_set(self):
		older = self.document("VAT Return", "PATCH-UNKNOWN-UV-1", -1)
		newer = self.document("VAT Return", "PATCH-UNKNOWN-UV-2", 1)
		kennzahl = "VAT Return Kennzahl"
		overridden = self.row(
			kennzahl,
			"PATCH-UNKNOWN-KZ-1",
			older,
			"VAT Return",
			kennzahl="81",
			amount=1300,
			override=1100,
			override_reason="Spät",
			override_basis=1300,
		)
		plain = self.row(kennzahl, "PATCH-UNKNOWN-KZ-2", older, "VAT Return", kennzahl="86", amount=50)
		later = self.row(
			kennzahl,
			"PATCH-UNKNOWN-KZ-3",
			newer,
			"VAT Return",
			kennzahl="81",
			amount=1300,
			override=1100,
			override_reason="Spät",
			override_basis=1000,
		)
		statement = self.document("Recapitulative Statement", "PATCH-UNKNOWN-ZM-1", -1)
		line = "Recapitulative Statement Line"
		zm = self.row(
			line,
			"PATCH-UNKNOWN-ZM-L1",
			statement,
			"Recapitulative Statement",
			vat_id="ATU12345678",
			art="L",
			amount=57000.99,
			override=55000,
			override_reason="Nachweis",
			override_basis=57000.99,
		)
		by_hand = self.row(
			line,
			"PATCH-UNKNOWN-ZM-L2",
			statement,
			"Recapitulative Statement",
			vat_id="ATU99999999",
			art="L",
			override=2500,
			override_reason="Verbringen",
			manual=1,
		)
		annual = self.document("Annual VAT Return", "PATCH-UNKNOWN-USTE-1", -1)
		annual_line = self.row(
			"Annual VAT Return Line",
			"PATCH-UNKNOWN-JA-1",
			annual,
			"Annual VAT Return",
			feldkennung="E3003303",
			form_amount=1200,
			correction=1100,
			correction_reason="Spät",
			correction_basis=1200,
		)
		unknown_bases.execute()
		unknown_bases.execute()
		self.assertEqual(
			[
				self.unknown(kennzahl, overridden, "override_basis_unknown"),
				self.unknown(kennzahl, plain, "override_basis_unknown"),
				self.unknown(kennzahl, later, "override_basis_unknown"),
				self.unknown(line, zm, "override_basis_unknown"),
				self.unknown(line, by_hand, "override_basis_unknown"),
				self.unknown("Annual VAT Return Line", annual_line, "correction_basis_unknown"),
			],
			[1, 0, 0, 1, 0, 1],
		)
		self.assertEqual(frappe.db.get_value(kennzahl, overridden, "override_basis"), 1300)

	def test_does_nothing_on_a_site_where_the_bases_were_never_set(self):
		older = self.document("VAT Return", "PATCH-UNKNOWN-UV-3", -1)
		row = self.row(
			"VAT Return Kennzahl",
			"PATCH-UNKNOWN-KZ-4",
			older,
			"VAT Return",
			kennzahl="81",
			amount=10,
			override=8,
			override_reason="x",
			override_basis=10,
		)
		with patch.object(unknown_bases, "EARLIER_PATCH", "steuerbote.patches.of_no_site"):
			unknown_bases.execute()
		self.assertEqual(self.unknown("VAT Return Kennzahl", row, "override_basis_unknown"), 0)


class TestUseKeysForKz500(IntegrationTestCase):
	"""Documents from before the keys hold the code of Kz 500, 1 to 4, which the select field no longer offers."""

	FIELDS = (
		("VAT Return", "supplementary_code", "the view of the administration"),
		("VAT Return Extension", "supplementary_code", "the view of the administration"),
		("Annual VAT Return", "kz500", "the opinion of the administration"),
	)

	def test_runs_after_the_doctypes_are_migrated(self):
		self.assertIn(KZ500_PATCH, get_patches_from_app("steuerbote", PatchType.post_model_sync))

	def test_turns_each_code_into_its_key_and_runs_again_without_a_change(self):
		names = {}
		for doctype, fieldname, _view in self.FIELDS:
			for code in ("1", "2", "3", "4", ""):
				name = f"Steuerbote Test Kz500 {code or 'ohne'}"
				frappe.get_doc({"doctype": doctype, "name": name, fieldname: code}).db_insert()
				names[doctype, code] = name
		kz500.execute()
		kz500.execute()
		for doctype, fieldname, view in self.FIELDS:
			stored = {code: frappe.db.get_value(doctype, names[doctype, code], fieldname) for code in "1234"}
			with self.subTest(doctype=doctype):
				self.assertEqual(
					stored,
					{
						"1": "1 = Facts relevant to the tax could not be explained.",
						"2": f"2 = A legal view deliberately deviating from {view} is taken.",
						"3": "3 = Facts are to be examined in depth by a person.",
						"4": "4 = Several of the reasons above apply (multiple choice).",
					},
				)
				self.assertFalse(frappe.db.get_value(doctype, names[doctype, ""], fieldname))


class TestFillThePartyNamesOfConfirmations(IntegrationTestCase):
	"""Confirmations from before the name column name their partner by ID alone."""

	PATCH = "steuerbote.patches.fill_the_party_names_of_confirmations"

	def setUp(self):
		frappe.db.savepoint("party_names_test")
		self.addCleanup(frappe.db.rollback, save_point="party_names_test")

	def test_runs_after_the_doctypes_are_migrated(self):
		self.assertIn(self.PATCH, get_patches_from_app("steuerbote", PatchType.post_model_sync))

	def test_gives_each_confirmation_the_name_of_its_partner_and_runs_again(self):
		frappe.get_doc({"doctype": "Customer", "name": "10042", "customer_name": "Muster GmbH"}).db_insert()
		frappe.get_doc(
			{"doctype": "Supplier", "name": "70042", "supplier_name": "Beispiel Lieferant KG"}
		).db_insert()
		for name, party_type, party in (
			("Steuerbote Test Name K", "Customer", "10042"),
			("Steuerbote Test Name L", "Supplier", "70042"),
			("Steuerbote Test Name O", None, None),
		):
			frappe.get_doc(
				{"doctype": "VAT ID Confirmation", "name": name, "party_type": party_type, "party": party}
			).db_insert()
		party_names.execute()
		party_names.execute()
		self.assertEqual(
			{
				name: frappe.db.get_value("VAT ID Confirmation", name, "party_name")
				for name in ("Steuerbote Test Name K", "Steuerbote Test Name L", "Steuerbote Test Name O")
			},
			{
				"Steuerbote Test Name K": "Muster GmbH",
				"Steuerbote Test Name L": "Beispiel Lieferant KG",
				"Steuerbote Test Name O": None,
			},
		)


REQUIREMENT_PATCH = "steuerbote.patches.require_erp_germany_with_the_identity"
MOVE_PATCH = "steuerbote.patches.move_the_identity_to_erp_germany"
MOVE_COMPANY = "Steuerbote Test Übernahme Identität GmbH"
DESK_USER = "steuerbote-uebernahme@example.com"
OLD = identity_move.Old(
	vat={"state": "Bayern", "tax_number": "123/456/78901", "elster_tax_number": "9123045678901"},
	first_day=date(2026, 1, 1),
)


class TestRequireErpGermanyWithTheIdentity(IntegrationTestCase):
	"""bench migrate requires ERP-Germany with the identity before the model sync and stops with one sentence and no
	change otherwise; the jobs of tests.yml run it on a site of 0.16.3 without ERP-Germany and with one without the
	identity."""

	def test_runs_before_the_model_sync(self):
		self.assertIn(REQUIREMENT_PATCH, get_patches_from_app("steuerbote", PatchType.pre_model_sync))
		self.assertNotIn(REQUIREMENT_PATCH, get_patches_from_app("steuerbote", PatchType.post_model_sync))

	def test_passes_with_erp_germany_and_its_identity(self):
		self.assertIsNone(requirement.missing())
		requirement.execute()

	def test_stops_with_one_sentence_without_erp_germany_or_its_identity(self):
		without_app = patch.object(
			frappe, "get_installed_apps", return_value=["frappe", "erpnext", "steuerbote"]
		)
		without_identity = patch.object(frappe, "get_attr", side_effect=AttributeError("describe"))
		other_interface = patch(
			f"{requirement.DESCRIBE}", return_value={"interface": 2, "functions": list(requirement.FUNCTIONS)}
		)
		fewer_functions = patch(
			f"{requirement.DESCRIBE}", return_value={"interface": 1, "functions": ["vat_id"]}
		)
		for cause, state in (
			(without_app, requirement.NOT_INSTALLED),
			(without_identity, requirement.WITHOUT_IDENTITY),
			(other_interface, requirement.WITHOUT_IDENTITY),
			(fewer_functions, requirement.WITHOUT_IDENTITY),
		):
			with (
				self.subTest(state=state),
				cause,
				patch.object(frappe.db, "rollback"),
				patch("click.echo") as echo,
				self.assertRaises(SystemExit),
			):
				requirement.execute()
			sentence = echo.call_args.args[0]
			self.assertIn(state, sentence)
			self.assertIn("5146c63545c918a242f81c64f08f0180e78a8b88", sentence)
			self.assertIn("nothing has changed on the site", sentence)

	def test_any_failure_of_describe_is_an_erp_germany_that_is_not_ready(self):
		"""A describe() that fails before ERP-Germany's model sync, such as one that reads child DocTypes not made yet,
		stops with the same sentence and names only the class of the failure, never a traceback or a value."""
		failing = patch(
			requirement.DESCRIBE, side_effect=frappe.DoesNotExistError("Company Tax Registration 4711")
		)
		with (
			failing,
			patch.object(frappe.db, "rollback"),
			patch("click.echo") as echo,
			self.assertRaises(SystemExit),
		):
			requirement.execute()
		printed = " ".join(call.args[0] for call in echo.call_args_list)
		self.assertIn(requirement.WITHOUT_IDENTITY, printed)
		self.assertIn("DoesNotExistError", printed)
		self.assertNotIn("4711", printed)


class TestIdentityUpgrade(IntegrationTestCase):
	"""The move in the post_model_sync patch move_the_identity_to_erp_germany, as ERP-Germany documents it for a sister
	app: ensure_identity_schema first, then a normal save per company, each in its own savepoint; a company ERP-Germany
	refuses is skipped, logged without values and listed in Steuerbote einrichten. The jobs of tests.yml that move a site
	from 0.16.3 prove the move on the data of that release."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		make_company(MOVE_COMPANY, "STUM")

	def setUp(self):
		self.addCleanup(identity_upgrade._store_not_moved, {})
		self.addCleanup(set_identity, MOVE_COMPANY, tax_registrations=[])

	def test_the_list_of_companies_not_moved_reaches_no_boot_and_holds_no_names(self):
		"""Frappe sends the global defaults to every desk user at login: the list lies beside them, readable by the
		server code of Steuerbote einrichten only, and names a row by its kind and validity, never by a person."""
		row = identity_move.row_label(
			"shareholders",
			{"shareholder_name": "Max Mustermann", "kind": "Natural Person", "from_date": "2020-01-01"},
		)
		sentence = identity_move.refusal(MOVE_COMPANY, "Shareholders", row, "tax_id_number.form")
		identity_upgrade._store_not_moved({MOVE_COMPANY: [sentence]})
		self.assertEqual(identity_upgrade.not_moved(), {MOVE_COMPANY: [sentence]})
		self.assertNotIn("Mustermann", sentence)
		make_user(DESK_USER, "Accounts User")
		self.assertNotIn(identity_upgrade.NOT_MOVED, frappe.defaults.get_defaults())
		self.assertNotIn(identity_upgrade.NOT_MOVED, frappe.defaults.get_defaults(DESK_USER))
		with self.set_user(DESK_USER):
			boot = frappe.as_json(get_bootinfo())
		self.assertNotIn(identity_upgrade.NOT_MOVED, boot)
		self.assertNotIn("tax_id_number", boot)
		self.assertNotIn(sentence, boot)

	def test_a_waiting_company_says_so_in_its_refusals_its_deadlines_and_at_the_top_of_the_setup(self):
		"""The data of a company the move skipped waits under Identity from Steuerbote 0.16: a filing that refuses for a
		missing Steuernummer, the deadline list and Steuerbote einrichten point there, the step first."""
		identity_upgrade._store_not_moved({MOVE_COMPANY: ["refused"]})
		with self.assertRaises(frappe.ValidationError) as refused:
			company_identity.required_tax_number(MOVE_COMPANY, date(2026, 3, 31), company_identity.Scope.VAT)
		self.assertIn("Identity from Steuerbote 0.16", str(refused.exception))
		self.assertIn("Move Again", str(refused.exception))
		self.assertIn("Identity from Steuerbote 0.16", company_identity.maintain(MOVE_COMPANY))
		result = identity_upgrade.check_setup(frappe._dict(company=MOVE_COMPANY))
		self.assertTrue(result.urgent)
		other = identity_upgrade.check_setup(frappe._dict(company="Steuerbote Test Andere GmbH"))
		self.assertTrue(other.urgent)
		self.assertIn(MOVE_COMPANY, str(other.notes[0].values))
		self.assertEqual(deadlines.waiting_notes(MOVE_COMPANY), (Note.IDENTITY_WAITS,))
		self.assertIn("Identity from Steuerbote 0.16", deadlines.note_texts()[Note.IDENTITY_WAITS])
		identity_upgrade._store_not_moved({})
		self.assertNotIn("Identity from Steuerbote 0.16", company_identity.maintain(MOVE_COMPANY))
		self.assertEqual(deadlines.waiting_notes(MOVE_COMPANY), ())
		self.assertFalse(identity_upgrade.check_setup(frappe._dict(company=MOVE_COMPANY)).urgent)

	def test_many_waiting_companies_are_named_once(self):
		"""With several companies skipped, the step of a waiting company names its own reasons once and the others in
		one note, each company once."""
		self.addCleanup(identity_upgrade._store_not_moved, {})
		others = ["Steuerbote Test Zweite GmbH", "Steuerbote Test Dritte GmbH"]
		identity_upgrade._store_not_moved(
			{MOVE_COMPANY: ["refused", "refused"], **{other: ["refused"] for other in others}}
		)
		result = identity_upgrade.check_setup(frappe._dict(company=MOVE_COMPANY))
		own, rest = result.notes
		self.assertEqual(own.values, (MOVE_COMPANY, "refused"))
		self.assertEqual(rest.values, (", ".join(sorted(others)),))
		other = identity_upgrade.check_setup(frappe._dict(company=others[0]))
		self.assertEqual([note.values[-1].count(MOVE_COMPANY) for note in other.notes[1:]], [1])

	def test_reads_the_tables_of_the_derived_mark_from_describe(self):
		offered = {"row_fields": {"first_day_derived": ["tax_registrations", "tax_regimes"]}}
		with patch(identity_upgrade.DESCRIBE, return_value=offered):
			self.assertEqual(
				identity_upgrade.derived_marker_tables(), frozenset({"tax_registrations", "tax_regimes"})
			)
		with patch(identity_upgrade.DESCRIBE, return_value={"interface": 1}):
			self.assertEqual(identity_upgrade.derived_marker_tables(), frozenset())
		with patch(identity_upgrade.DESCRIBE, side_effect=frappe.DoesNotExistError("x")):
			self.assertEqual(identity_upgrade.derived_marker_tables(), frozenset())

	def test_names_filings_before_the_date_of_establishment(self):
		"""Filings from 2019 and a date of establishment in 2022: the step says the old data begins earlier and asks to
		check the date, without the date itself."""
		kept = frappe.db.get_value("Company", MOVE_COMPANY, "date_of_establishment")
		self.addCleanup(frappe.db.set_value, "Company", MOVE_COMPANY, "date_of_establishment", kept)
		frappe.db.set_value("Company", MOVE_COMPANY, "date_of_establishment", "2022-03-01")
		years = patch(
			"frappe.get_all", side_effect=lambda doctype, **kwargs: [2019] if doctype == "VAT Return" else []
		)
		with years:
			self.assertEqual(identity_upgrade.filings_before_establishment(MOVE_COMPANY), 2019)
			result = identity_upgrade.check_setup(frappe._dict(company=MOVE_COMPANY))
		(note,) = [
			note for note in result.notes if note.template == identity_upgrade.STEP_BEFORE_ESTABLISHMENT
		]
		self.assertEqual(note.values, (MOVE_COMPANY, 2019))
		frappe.db.set_value("Company", MOVE_COMPANY, "date_of_establishment", "2019-01-01")
		with years:
			self.assertIsNone(identity_upgrade.filings_before_establishment(MOVE_COMPANY))

	def test_runs_after_the_model_sync_and_not_after_migrate(self):
		self.assertIn(MOVE_PATCH, get_patches_from_app("steuerbote", PatchType.post_model_sync))
		self.assertNotIn(MOVE_PATCH, get_patches_from_app("steuerbote", PatchType.pre_model_sync))
		self.assertNotIn("steuerbote.identity_upgrade.after_migrate", frappe.get_hooks("after_migrate"))

	def test_a_site_of_this_release_has_nothing_to_move(self):
		self.assertFalse(identity_upgrade.has_old_values())
		with (
			patch.object(identity_upgrade, "_ensure_identity_schema") as ensure,
			patch.object(identity_upgrade, "move") as move,
		):
			move_patch.execute()
		ensure.assert_not_called()
		move.assert_not_called()

	def test_has_erp_germany_create_its_fields_first_and_stops_where_they_are_still_missing(self):
		with (
			patch.object(identity_upgrade, "has_old_values", return_value=True),
			patch.object(identity_upgrade, "_ensure_identity_schema") as ensure,
			patch.object(identity_upgrade, "companies", return_value=[]),
		):
			identity_upgrade.run()
		ensure.assert_called_once_with()
		with (
			patch.object(identity_upgrade, "has_old_values", return_value=True),
			patch.object(identity_upgrade, "identity_ready", return_value=False),
			patch.object(identity_upgrade, "_ensure_identity_schema"),
			patch.object(identity_upgrade, "move") as move,
			patch.object(frappe.db, "rollback"),
			patch("click.echo") as echo,
			self.assertRaises(SystemExit) as stopped,
		):
			identity_upgrade.run()
		self.assertEqual(stopped.exception.code, 1)
		self.assertIn("Update it to ERP-Germany", echo.call_args.args[0])
		self.assertIn("trim-tables", echo.call_args.args[0])
		move.assert_not_called()

	def test_moves_a_company_by_a_normal_save(self):
		with patch.object(identity_upgrade, "old_identity", return_value=OLD):
			moved = identity_upgrade.move(MOVE_COMPANY)
		self.assertEqual(moved.refused, [])
		rows = frappe.get_doc("Company", MOVE_COMPANY).tax_registrations
		self.assertEqual([(row.kind, row.number) for row in rows], [("Tax Number", "123/456/78901")])
		# ERP-Germany at the pin offers its mark of a derived first day on the tax registrations.
		self.assertEqual([row.first_day_derived for row in rows], [1])

	def test_skips_a_company_erp_germany_refuses_logs_it_without_values_and_lists_it(self):
		"""The other companies move; the refused one keeps its old values in the old columns, the Error Log and the
		output name it with what to enter by hand, never a number, and Steuerbote einrichten lists it with an action
		that moves it again."""
		identity_upgrade._store_not_moved({})
		refusing = patch(
			"frappe.model.document.Document.save", side_effect=frappe.ValidationError("123/456/78901 refused")
		)
		with (
			patch.object(identity_upgrade, "has_old_values", return_value=True),
			patch.object(identity_upgrade, "companies", return_value=[MOVE_COMPANY]),
			patch.object(identity_upgrade, "old_identity", return_value=OLD),
			patch("click.echo") as echo,
			patch("frappe.log_error") as log_error,
			refusing,
		):
			identity_upgrade.run()
		printed = " ".join(str(call.args[0]) for call in echo.call_args_list)
		self.assertIn(f"{MOVE_COMPANY}: ERP-Germany or ERPNext refuses", printed)
		self.assertIn("by hand", printed)
		self.assertIn("Steuerbote einrichten", printed)
		(log,) = [
			call for call in log_error.call_args_list if call.args[0] == identity_upgrade.NOT_MOVED_TITLE
		]
		self.assertIn(MOVE_COMPANY, log.args[1])
		for text in (printed, log.args[1]):
			self.assertNotIn("123/456/78901", text)
		self.assertEqual(list(identity_upgrade.not_moved()), [MOVE_COMPANY])
		self.assertEqual(frappe.get_doc("Company", MOVE_COMPANY).tax_registrations, [])
		result = identity_upgrade.check_setup(frappe._dict(company=MOVE_COMPANY))
		self.assertTrue(result.notes[0].open)
		self.assertEqual(result.action.method, "steuerbote.identity_upgrade.move_again")
		with patch.object(identity_upgrade, "old_identity", return_value=OLD):
			identity_upgrade.move_again(MOVE_COMPANY)
		self.assertEqual(identity_upgrade.not_moved(), {})
		self.assertEqual(
			identity_upgrade.check_setup(frappe._dict(company=MOVE_COMPANY)).outcome.value, "skipped"
		)

	def test_moving_again_keeps_a_new_refusal_listed_and_says_so(self):
		refused = frappe._dict(
			refused=["ERP-Germany refuses the row of the tax registrations Tax Number, All Taxes."]
		)
		self.addCleanup(identity_upgrade._store_not_moved, {})
		with (
			patch.object(identity_upgrade, "move", return_value=refused),
			patch("frappe.msgprint") as message,
		):
			identity_upgrade.move_again(MOVE_COMPANY)
		self.assertEqual(identity_upgrade.not_moved(), {MOVE_COMPANY: refused.refused})
		self.assertIn("Tax Number, All Taxes", message.call_args.args[0])

	def test_moving_again_is_for_a_system_manager(self):
		with (
			patch("frappe.only_for", side_effect=frappe.PermissionError),
			patch.object(identity_upgrade, "move") as move,
			self.assertRaises(frappe.PermissionError),
		):
			identity_upgrade.move_again(MOVE_COMPANY)
		move.assert_not_called()

	def test_asks_erp_germany_to_create_its_fields(self):
		ensure = MagicMock()
		with patch("frappe.get_attr", return_value=ensure) as get_attr, patch("frappe.clear_cache"):
			identity_upgrade._ensure_identity_schema()
		get_attr.assert_called_once_with(identity_upgrade.ENSURE_IDENTITY_SCHEMA)
		ensure.assert_called_once_with()

	def test_the_pinned_erp_germany_offers_what_the_move_calls(self):
		frappe.get_attr(identity_upgrade.ENSURE_IDENTITY_SCHEMA)()
		self.assertTrue(frappe.get_attr(requirement.DESCRIBE)()["schema"])

	def test_names_a_refused_value_by_table_and_row_never_the_value(self):
		found = identity_move.Plan(
			fields={"tax_id": "DE12345"},
			rows={
				"tax_registrations": [
					{
						"kind": "Tax Number",
						"number": "12/345/67890",
						"state": "Bayern",
						"valid_from": "2026-01-01",
					},
					{"kind": "Economic ID", "number": "DE1"},
				],
				"shareholders": [
					{
						"shareholder_name": "Max Mustermann",
						"from_date": "2020-01-01",
						"tax_id_number": "123",
						"tax_number": "9123045678901",
					}
				],
				"establishments": [{"municipality_key": "1234"}],
			},
		)
		sentences = identity_upgrade.refusals("Muster GmbH", found)
		self.assertEqual(len(sentences), 5)
		self.assertIn("the row Tax Number valid from 2026-01-01 of Tax Registrations", sentences[0])
		self.assertIn("the row Shareholder from 2020-01-01 of Shareholders", sentences[2])
		self.assertFalse([sentence for sentence in sentences if "Mustermann" in sentence])
		for sentence, value in zip(sentences, ("12/345/67890", "DE1", "123", "1234", "DE12345"), strict=True):
			self.assertNotIn(value, sentence)

	def test_reads_no_entered_vat_id_on_a_site_of_this_release(self):
		self.assertIsNone(identity_upgrade.old_entered_vat_id("Muster GmbH"))


class TestTaxationYearsOfTheOldSettings(IntegrationTestCase):
	"""The years a site held as Soll or Ist in its VAT Return Settings, in the table VAT Return Taxation Year, which
	Frappe leaves in the database when its DocType goes."""

	@classmethod
	def setUpClass(cls):
		# DDL commits in MariaDB: the table is made before the class writes anything and dropped after its rollback.
		cls.addClassCleanup(cls._drop_table)
		frappe.db.sql_ddl(
			f"create table if not exists `tab{TAXATION_YEARS}` (name varchar(140) primary key, parent varchar(140), "
			"parenttype varchar(140), parentfield varchar(140), idx int, year int, taxation varchar(140))"
		)
		cls._forget_the_tables()
		super().setUpClass()
		make_company(MOVE_COMPANY, "STUM")

	@classmethod
	def _drop_table(cls):
		frappe.db.sql_ddl(f"drop table if exists `tab{TAXATION_YEARS}`")
		cls._forget_the_tables()

	@staticmethod
	def _forget_the_tables():
		frappe.client_cache.delete_value("db_tables")
		frappe.client_cache.delete_value(f"table_columns::tab{TAXATION_YEARS}")

	def hold(self, *rows: tuple[int, str]) -> None:
		table = frappe.qb.DocType(TAXATION_YEARS)
		for index, (year, taxation) in enumerate(rows, start=1):
			frappe.qb.into(table).columns(
				"name", "parent", "parenttype", "parentfield", "idx", "year", "taxation"
			).insert(
				f"{year}-{index}",
				MOVE_COMPANY,
				"VAT Return Settings",
				"taxation_years",
				index,
				year,
				taxation,
			).run()

	def setUp(self):
		self.addCleanup(frappe.db.delete, TAXATION_YEARS)
		change_identity(self, MOVE_COMPANY, tax_regimes=[])

	def test_the_move_writes_an_ist_year_as_received_consideration(self):
		self.hold((2026, "Ist"), (2027, "Soll"))
		held = identity_upgrade.old_identity(MOVE_COMPANY)
		self.assertEqual(
			[(row["year"], row["taxation"]) for row in held.taxations], [(2026, "Ist"), (2027, "Soll")]
		)
		stated = replace(held, years=[{"year": year, "kleinunternehmer": 0} for year in (2026, 2027)])
		with patch.object(identity_upgrade, "old_identity", return_value=stated):
			self.assertEqual(identity_upgrade.move(MOVE_COMPANY).refused, [])
		self.assertEqual(company_identity.year_taxation(MOVE_COMPANY, 2026), Taxation.IST)
		self.assertEqual(company_identity.year_taxation(MOVE_COMPANY, 2027), Taxation.SOLL)

	def test_an_ist_year_without_its_status_stays_unknown_and_is_never_soll(self):
		self.hold((2026, "Ist"))
		moved = identity_upgrade.move(MOVE_COMPANY)
		self.assertIn(
			identity_move.Note(identity_move.RECEIVED_TO_RECORD, "tax_regimes", 2026), moved.plan.notes
		)
		with self.assertRaises(company_identity.TaxationUnsettled):
			company_identity.year_taxation(MOVE_COMPANY, 2026)

	def test_the_output_names_the_years_a_person_has_to_settle(self):
		self.hold((2026, "Ist"), (2027, "Ist"), (2027, "Soll"))
		found = identity_upgrade.move(MOVE_COMPANY).plan
		with patch("click.echo") as echo, patch.object(frappe, "log_error") as log_error:
			identity_upgrade._report({MOVE_COMPANY: found})
		printed = [call.args[0] for call in echo.call_args_list]
		self.assertEqual(printed[0], identity_upgrade.TO_RECORD_HEAD)
		self.assertTrue(any("(2026)" in line and "Received Consideration" in line for line in printed))
		contradictory = identity_move.Note(identity_move.CONTRADICTORY_TAXATION, "tax_regimes", 2027)
		self.assertIn(contradictory.text(MOVE_COMPANY), "\n".join(printed))
		self.assertIn(contradictory.text(MOVE_COMPANY), [call.args[1] for call in log_error.call_args_list])


class TestOldSettingsWithoutTaxationYears(IntegrationTestCase):
	def test_a_site_that_never_held_the_taxation_per_year_has_none_to_move(self):
		self.assertFalse(frappe.db.table_exists(TAXATION_YEARS))
		make_company(MOVE_COMPANY, "STUM")
		self.assertEqual(identity_upgrade.old_identity(MOVE_COMPANY).taxations, [])
