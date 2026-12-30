"""Before the model sync takes the old fields of the identity off the forms, bench migrate requires ERP-Germany with
the legal and tax identity of a company on the site. Without it, it stops here with one sentence and changes nothing,
so that the operator installs or updates ERP-Germany and runs bench migrate again. The move of the old values runs in
this app's after_migrate (steuerbote/identity_upgrade.py)."""

import sys

import click
import frappe

from steuerbote import identity_upgrade

# What this release reads of ERP-Germany: the interface its describe() names and the functions of erp_germany.identity
# it lists there, and the checks of erp_germany.tax_ids. A version without the identity has no describe().
DESCRIBE = "erp_germany.identity.describe"
INTERFACE = 1
FUNCTIONS = (
	"legal_identity",
	"officers_between",
	"shareholders_between",
	"establishments_between",
	"tax_registration",
	"vat_id",
	"tax_regime",
	"tax_regimes",
	"is_small_business",
	"record_tax_regime",
)
TAX_IDS = (
	"erp_germany.tax_ids.validate",
	"erp_germany.tax_ids.elster_tax_number",
	"erp_germany.tax_ids.state_of",
)
SCHEMA = "erp_germany.install.ensure_identity_schema"
MISSING = (
	"Steuerbote now reads the legal and tax identity of a company from ERP-Germany, which this site {state}. Install or "
	"update {minimum} (bench get-app, then bench --site <site> install-app erp_germany where it is not installed) and "
	"run bench migrate again; nothing has changed on the site."
)
NOT_INSTALLED = "does not have"
WITHOUT_IDENTITY = "has in a version without the identity"


def missing() -> str | None:
	"""Why the site cannot take this release: ERP-Germany not installed, or installed without the identity."""
	if identity_upgrade.ERP_GERMANY not in frappe.get_installed_apps():
		return NOT_INSTALLED
	try:
		described = frappe.get_attr(DESCRIBE)()
		for name in (*TAX_IDS, SCHEMA):
			frappe.get_attr(name)
	except AttributeError, ImportError:
		return WITHOUT_IDENTITY
	if described.get("interface") != INTERFACE or not set(FUNCTIONS) <= set(described.get("functions") or ()):
		return WITHOUT_IDENTITY
	return None


def execute() -> None:
	state = missing()
	if state is None:
		return
	frappe.db.rollback()
	click.echo(MISSING.format(state=state, minimum=identity_upgrade.MINIMUM), err=True)
	sys.exit(1)
