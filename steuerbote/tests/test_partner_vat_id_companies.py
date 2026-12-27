"""The confirmations of the USt-IdNr. of a partner on a site with two companies, for a user limited to the first by a
User Permission on Company: the form of the partner, the button „USt-IdNr. bestätigen“ with its background job, the
button of a draft Sales Invoice and the action of the setup step that switches the automatic check on. A user without
such a permission sees and asks for both companies, as before.

The confirmations run through the real core of steuerbote.vatid against FakeBzst, so no test reaches the network. The
partners and invoices are written as ERPNext keeps them. Every name and number is invented.
"""

from datetime import UTC, datetime
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import getdate

from steuerbote.steuerbote import partner_vat_ids as partner_module
from steuerbote.steuerbote import vat_id_setup
from steuerbote.steuerbote.doctype.vat_id_confirmation.vat_id_confirmation import store
from steuerbote.tests.helpers import insert_record, make_company, make_settings, make_user
from steuerbote.vatid.service import confirm
from steuerbote.vatid.tests.fakes import FakeBzst, FakeFetch, bzst

SETTINGS = "VAT Return Settings"
CONFIRMATION = "VAT ID Confirmation"
FIRST = "Steuerbote Test Partner Erste GmbH"
SECOND = "Steuerbote Test Partner Zweite GmbH"
# Invented German numbers with the right check digit, one per company.
OWN_FIRST = "DE123456788"
OWN_SECOND = "DE135792460"
# A customer of both companies and one of the second alone, without an address, so that each is asked simply.
SHARED = "Geteilter Kunde AT GmbH (Partner)"
SHARED_VAT_ID = "ATU12345678"
ONLY_SECOND = "Kunde der Zweiten AT GmbH (Partner)"
ONLY_SECOND_VAT_ID = "ATU87654321"
FIRST_DRAFT = "SINV-STPE-ENTWURF"
SECOND_DRAFT = "SINV-STPW-ENTWURF"
# The roles that send data off the site, read the companies and change customers.
ROLES = ("Accounts Manager", "Accounts User", "Sales Master Manager")
LIMITED = "steuerbote-partner-erste@example.com"
UNLIMITED = "steuerbote-partner-beide@example.com"
LIMITED_SYSTEM_MANAGER = "steuerbote-partner-system-erste@example.com"
SYSTEM_MANAGER = "steuerbote-partner-system@example.com"
JOB_ARGUMENTS = (
	"party_type",
	"party",
	"trigger",
	"source_doctype",
	"source_name",
	"company",
	"companies",
	"user",
)


def noon():
	day = getdate()
	return lambda: datetime(day.year, day.month, day.day, 12, 0, tzinfo=UTC)


def make_user_with_roles(email: str, roles: tuple[str, ...]) -> str:
	make_user(email, roles[0])
	user = frappe.get_doc("User", email)
	missing = [role for role in roles if role not in {row.role for row in user.roles}]
	if missing:
		user.add_roles(*missing)
	return email


def limit_to(user: str, company: str) -> None:
	if not frappe.db.exists("User Permission", {"user": user, "allow": "Company"}):
		frappe.get_doc(
			{
				"doctype": "User Permission",
				"user": user,
				"allow": "Company",
				"for_value": company,
				"apply_to_all_doctypes": 1,
			}
		).insert(ignore_permissions=True)


def insert_once(doctype: str, name: str, **fields) -> str:
	if not frappe.db.exists(doctype, name):
		insert_record(doctype, name=name, **fields)
	return name


class TestPartnerVatIdCompanies(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		for company, abbr, own in ((FIRST, "STPE", OWN_FIRST), (SECOND, "STPW", OWN_SECOND)):
			make_company(company, abbr)
			if not frappe.db.exists(SETTINGS, company):
				make_settings(company, [(2026, "monthly", 1)], ust_idnr=own, vat_id_check_german=0)
		insert_once("Customer", SHARED, customer_name=SHARED, tax_id=SHARED_VAT_ID)
		insert_once("Customer", ONLY_SECOND, customer_name=ONLY_SECOND, tax_id=ONLY_SECOND_VAT_ID)
		insert_once("Sales Invoice", "SINV-STPE-GETEILT", company=FIRST, customer=SHARED, docstatus=1)
		insert_once("Sales Invoice", "SINV-STPW-GETEILT", company=SECOND, customer=SHARED, docstatus=1)
		insert_once("Sales Invoice", "SINV-STPW-ZWEITE", company=SECOND, customer=ONLY_SECOND, docstatus=1)
		insert_once("Sales Invoice", FIRST_DRAFT, company=FIRST, customer=SHARED, docstatus=0)
		insert_once("Sales Invoice", SECOND_DRAFT, company=SECOND, customer=SHARED, docstatus=0)
		make_user_with_roles(LIMITED, ROLES)
		make_user_with_roles(UNLIMITED, ROLES)
		limit_to(LIMITED, FIRST)
		make_user(LIMITED_SYSTEM_MANAGER, "System Manager")
		make_user(SYSTEM_MANAGER, "System Manager")
		limit_to(LIMITED_SYSTEM_MANAGER, FIRST)

	def setUp(self):
		super().setUp()
		frappe.db.savepoint("partner_vat_id_companies_test")
		self.addCleanup(frappe.db.rollback, save_point="partner_vat_id_companies_test")

	def run_job(self, service, enqueue):
		"""The job the button queued, with the arguments it was queued with, against the fake transport."""
		arguments = {
			key: enqueue.call_args.kwargs[key] for key in JOB_ARGUMENTS if key in enqueue.call_args.kwargs
		}
		with (
			patch.object(partner_module, "UrllibFetch", lambda: service),
			patch.object(partner_module, "_clock", noon()),
			patch("frappe.db.commit"),
			patch("frappe.publish_realtime") as publish,
		):
			partner_module.run_party_confirmation(**arguments)
		(event,) = (call for call in publish.call_args_list if call.args[0] == partner_module.PARTY_EVENT)
		return event

	def companies_of_the_form(self, party: str) -> list[str]:
		return [row["company"] for row in partner_module.vat_id_state("Customer", party)["companies"]]

	# The form of the partner

	def test_the_form_shows_a_user_limited_to_one_company_only_that_company(self):
		record = store(
			confirm(SHARED_VAT_ID, OWN_SECOND, None, FakeFetch(bzst("evatr-0000")), noon()),
			SECOND,
			party=("Customer", SHARED),
		)
		with self.set_user(LIMITED):
			state = partner_module.vat_id_state("Customer", SHARED)
		self.assertEqual([row["company"] for row in state["companies"]], [FIRST])
		self.assertNotIn(SECOND, str(state))
		self.assertNotIn(record, str(state))
		self.assertTrue(state["assigned"])
		with self.set_user(LIMITED), patch("frappe.defaults.get_user_default", return_value=SECOND):
			state = partner_module.vat_id_state("Customer", ONLY_SECOND)
		self.assertEqual(
			(state["companies"], state["sent"], state["can_ask"], state["assigned"]),
			([], False, False, False),
		)
		with self.set_user(LIMITED), patch("frappe.defaults.get_user_default", return_value=FIRST):
			state = partner_module.vat_id_state("Customer", ONLY_SECOND)
		self.assertEqual(
			([row["company"] for row in state["companies"]], state["can_ask"], state["assigned"]),
			([FIRST], True, False),
		)

	def test_the_form_shows_a_user_without_a_limit_every_company_of_the_partner(self):
		with self.set_user(UNLIMITED):
			self.assertEqual(self.companies_of_the_form(SHARED), [FIRST, SECOND])
			state = partner_module.vat_id_state("Customer", ONLY_SECOND)
		self.assertEqual(
			([row["company"] for row in state["companies"]], state["assigned"]), ([SECOND], True)
		)

	# The button of the partner

	def test_the_button_of_a_user_limited_to_one_company_asks_for_that_company_alone(self):
		with self.set_user(LIMITED), patch("frappe.enqueue") as enqueue:
			self.assertTrue(partner_module.confirm_vat_id("Customer", SHARED))
		self.assertEqual(
			(enqueue.call_args.kwargs["trigger"], enqueue.call_args.kwargs["companies"]), ("Manual", [FIRST])
		)
		service = FakeBzst({SHARED_VAT_ID: [bzst("evatr-0000"), bzst("evatr-0000")]})
		event = self.run_job(service, enqueue)
		self.assertEqual(
			[(query["anfragendeUstid"], query["angefragteUstid"]) for query in service.requests],
			[(OWN_FIRST, SHARED_VAT_ID)],
			"the job runs as whoever runs it, and asks no company the user may not read",
		)
		self.assertEqual(frappe.get_all(CONFIRMATION, filters={"party": SHARED}, pluck="company"), [FIRST])
		self.assertEqual(
			({key: event.args[1][key] for key in ("asked", "failed")}, event.kwargs["user"]),
			({"asked": 1, "failed": []}, LIMITED),
		)

	def test_the_answer_to_a_user_limited_to_one_company_names_only_that_company(self):
		with self.set_user(LIMITED), patch("frappe.enqueue") as enqueue:
			partner_module.confirm_vat_id("Customer", SHARED)
		event = self.run_job(FakeBzst({}), enqueue)
		self.assertEqual((event.args[1]["asked"], event.args[1]["failed"]), (0, [FIRST]))

	def test_the_button_asks_for_the_company_of_the_user_only_where_the_user_may_read_it(self):
		with (
			self.set_user(LIMITED),
			patch("frappe.defaults.get_user_default", return_value=SECOND),
			patch("frappe.enqueue") as enqueue,
			self.assertRaisesRegex(frappe.ValidationError, "No company confirms USt-IdNrn. yet"),
		):
			partner_module.confirm_vat_id("Customer", ONLY_SECOND)
		enqueue.assert_not_called()
		with (
			self.set_user(LIMITED),
			patch("frappe.defaults.get_user_default", return_value=FIRST),
			patch("frappe.enqueue") as enqueue,
		):
			self.assertTrue(partner_module.confirm_vat_id("Customer", ONLY_SECOND))
		self.assertEqual(enqueue.call_args.kwargs["companies"], [FIRST])

	def test_the_button_of_a_user_without_a_limit_asks_for_every_company_of_the_partner(self):
		with self.set_user(UNLIMITED), patch("frappe.enqueue") as enqueue:
			self.assertTrue(partner_module.confirm_vat_id("Customer", SHARED))
		self.assertEqual(enqueue.call_args.kwargs["companies"], [FIRST, SECOND])
		service = FakeBzst({SHARED_VAT_ID: [bzst("evatr-0000"), bzst("evatr-0000")]})
		event = self.run_job(service, enqueue)
		self.assertEqual(
			sorted(query["anfragendeUstid"] for query in service.requests), sorted([OWN_FIRST, OWN_SECOND])
		)
		self.assertEqual(
			sorted(frappe.get_all(CONFIRMATION, filters={"party": SHARED}, pluck="company")), [FIRST, SECOND]
		)
		self.assertEqual((event.args[1]["asked"], event.args[1]["failed"]), (2, []))

	def test_an_automatic_trigger_still_asks_every_company_by_its_settings(self):
		frappe.db.set_value(SETTINGS, FIRST, {"vat_id_check_on_change": 1, "vat_id_change_delay": 0})
		frappe.db.set_value(SETTINGS, SECOND, {"vat_id_check_on_change": 1, "vat_id_change_delay": 0})
		with self.set_user(LIMITED):
			companies = partner_module.companies_for("Customer", SHARED, partner_module.CHANGED)
		self.assertEqual([policy.company for policy in companies], [FIRST, SECOND])

	# The button of a draft Sales Invoice

	def test_a_user_limited_to_one_company_learns_nothing_of_an_invoice_of_another(self):
		with self.set_user(LIMITED), patch("frappe.enqueue") as enqueue:
			with self.assertRaises(frappe.ValidationError) as unknown:
				partner_module.confirm_invoice_customer("SINV-STPW-GIBT-ES-NICHT")
			with self.assertRaises(frappe.ValidationError) as foreign:
				partner_module.confirm_invoice_customer(SECOND_DRAFT)
			enqueue.assert_not_called()
			self.assertTrue(partner_module.confirm_invoice_customer(FIRST_DRAFT))
		self.assertEqual(str(foreign.exception), str(unknown.exception))
		self.assertNotIn(SHARED, str(foreign.exception))
		self.assertEqual(enqueue.call_args.kwargs["source_name"], FIRST_DRAFT)

	def test_a_user_without_a_limit_confirms_the_customer_of_an_invoice_of_either_company(self):
		with self.set_user(UNLIMITED), patch("frappe.enqueue") as enqueue:
			self.assertTrue(partner_module.confirm_invoice_customer(SECOND_DRAFT))
		self.assertEqual(
			(enqueue.call_args.kwargs["source_name"], enqueue.call_args.kwargs["party"]),
			(SECOND_DRAFT, SHARED),
		)

	# The setup step

	def test_a_system_manager_limited_to_one_company_switches_on_the_automatic_check_of_that_company_alone(
		self,
	):
		automatic = ["vat_id_check_on_change", "vat_id_renewal"]
		with self.set_user(LIMITED_SYSTEM_MANAGER):
			with self.assertRaises(frappe.PermissionError):
				vat_id_setup.enable_automatic_check(SECOND)
			vat_id_setup.enable_automatic_check(FIRST)
		self.assertEqual(frappe.db.get_value(SETTINGS, SECOND, automatic), (0, 0))
		self.assertEqual(frappe.db.get_value(SETTINGS, FIRST, automatic), (1, 1))
		with self.set_user(SYSTEM_MANAGER):
			vat_id_setup.enable_automatic_check(SECOND)
		self.assertEqual(frappe.db.get_value(SETTINGS, SECOND, automatic), (1, 1))
