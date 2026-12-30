from pathlib import Path

app_name = "steuerbote"
app_title = "Steuerbote"
app_publisher = "encircle360 GmbH"
app_description = "ELSTER tax filings for ERPNext: Umsatzsteuer-Voranmeldung, Dauerfristverlängerung, Zusammenfassende Meldung, Umsatzsteuer-, Körperschaftsteuer- and Gewerbesteuererklärung, E-Bilanz and Jahresabschluss with Offenlegung for the Unternehmensregister"
app_email = "oss@encircle360.com"
app_license = "AGPL-3.0-or-later"
app_home = "/desk/steuern"

# ERP-Germany holds the legal and tax identity of a company that every filing reads (steuerbote/steuerbote/
# company_identity.py); a bench has it as the app erp_germany, which install-app installs first.
required_apps = ["frappe/erpnext", "erp_germany"]

# The apps screen and the app switcher of the desk list an app from this entry. Steuerbote also mounts its
# dock on the rail of ERPNext (dock/steuerbote), and where the desk has that rail, Frappe keeps a mounted app
# off the apps screen; the entry still offers Steuerbote as the default app of a user.
# There is no app_logo_url: Frappe takes the logo of the login page from those of all installed apps.
add_to_apps_screen = [
	{
		"name": app_name,
		"logo": "/assets/steuerbote/images/steuerbote-logo.svg",
		"title": app_title,
		"route": app_home,
		"has_permission": "steuerbote.permissions.has_app_permission",
	}
]

# The icon of the module on the rail and in the header of its sidebar.
app_include_icons = ["/assets/steuerbote/icons/module-icons.svg"]

# The custom field on the Journal Entry, and the print formats of the app as the defaults of their DocTypes:
# a standard DocType takes its default print format only from a Property Setter. The block Über Steuerbote of the
# workspace is a Custom HTML Block, which has no module; bench migrate imports it anew each time.
fixtures = [
	{"dt": "Custom Field", "filters": [["module", "=", "Steuerbote"]]},
	{"dt": "Property Setter", "filters": [["module", "=", "Steuerbote"]]},
	{"dt": "Custom HTML Block", "filters": [["name", "=", "Über Steuerbote"]]},
]

# The version of Steuerbote in the line „Erstellt mit Steuerbote“ of the printouts.
jinja = {
	"methods": [
		"steuerbote.steuerbote.about.steuerbote_version",
		"steuerbote.steuerbote.about.steuerbote_pdf_generator",
		"steuerbote.steuerbote.print_medium.steuerbote_print_medium",
		"steuerbote.steuerbote.print_medium.steuerbote_browser_page",
		"steuerbote.steuerbote.company_identity.steuerbote_tax_number",
		"steuerbote.steuerbote.doctype.vat_return_settings.vat_return_settings.steuerbote_own_vat_id",
	]
}

# ERPNext's "Delete Company Transactions" (Transaction Deletion Record) deletes the documents of every DocType
# linked to the company with frappe.db.delete, past on_trash, unless the DocType is listed here: the filings and
# the proof of the confirmations of USt-IdNrn. record what went to the tax authorities, and the Annual Filing
# Settings hold what no ledger gives again, such as the day of the Feststellung of a Jahresabschluss and the
# Vorträge and Vorauszahlungen of the notices. The annual documents join once the app brings their DocType: the
# record links each name of the list to its DocType and refuses one without it.
_ANNUAL_DOCUMENTS = (
	"Annual VAT Return",
	"Electronic Balance Sheet",
	"Corporate Income Tax Return",
	"Trade Tax Return",
	"Annual Accounts",
)
_DOCTYPES = Path(__file__).resolve().parent / "steuerbote" / "doctype"
company_data_to_be_ignored = [
	"VAT ID Confirmation",
	"Recapitulative Statement",
	"VAT Return Extension",
	"VAT Return",
	"ELSTER Transmission",
	"VAT Return Prior Filing",
	"Annual Filing Settings",
	*(name for name in _ANNUAL_DOCUMENTS if (_DOCTYPES / name.lower().replace(" ", "_")).is_dir()),
]

# The rows that record a voucher of the ledger as Berechnen found it keep no voucher from being cancelled or deleted
# (steuerbote/steuerbote/recorded_vouchers.py).
ignore_links_on_delete = [
	"VAT Return Deviation",
	"VAT Return Hint",
	"VAT Return Late Change",
	"Recapitulative Statement Hint",
	"Recapitulative Statement Voucher",
]

# The records of what Steuerbote did, which only Steuerbote writes and nobody renames (steuerbote/steuerbote/guards.py).
_RECORDS = ("ELSTER Transmission", "VAT ID Confirmation", "Deadline Reminder")

# The files of an ELSTER Transmission and the answer kept with a VAT ID Confirmation stay as they were stored. A
# customer or supplier whose USt-IdNr., name or address changes is confirmed in the background, and a Sales Invoice
# behind Kz 41, 42 or 21 needs a current confirmation of its customer on submit (steuerbote/steuerbote/partner_vat_ids.py).
# A customer or supplier without any business can be deleted although confirmations name it; they keep its ID as text
# (release_party in steuerbote/steuerbote/doctype/vat_id_confirmation/vat_id_confirmation.py).
# A deleted Journal Entry that an annual filing proposed is forgotten by it (steuerbote/steuerbote/recorded_vouchers.py).
doc_events = {
	"File": {
		"before_validate": "steuerbote.steuerbote.record_files.keep_unchanged",
		"on_trash": "steuerbote.steuerbote.record_files.keep_while_recorded",
		"before_rename": "steuerbote.steuerbote.record_files.keep_name",
	},
	**{
		doctype: {
			"before_insert": "steuerbote.steuerbote.guards.refuse_unless_recorded",
			"before_rename": "steuerbote.steuerbote.guards.refuse_rename",
		}
		for doctype in _RECORDS
	},
	**{
		doctype: {
			"before_save": "steuerbote.steuerbote.partner_vat_ids.keep_pending_mark",
			"on_update": "steuerbote.steuerbote.partner_vat_ids.on_party_update",
			"on_trash": "steuerbote.steuerbote.doctype.vat_id_confirmation.vat_id_confirmation.release_party",
		}
		for doctype in ("Customer", "Supplier")
	},
	"Address": {"on_update": "steuerbote.steuerbote.partner_vat_ids.on_address_update"},
	# ERiC checks a new or changed Steuernummer of the company's tax registrations in ERP-Germany when it is saved.
	"Company": {
		"validate": "steuerbote.steuerbote.doctype.vat_return.transmission_adapter.check_company_tax_numbers"
	},
	"Sales Invoice": {"before_submit": "steuerbote.steuerbote.partner_vat_ids.check_invoice"},
	"Journal Entry": {"on_trash": "steuerbote.steuerbote.recorded_vouchers.forget_proposed_entry"},
	**{
		doctype: {"validate": "steuerbote.steuerbote.tax_cases.set_derived_fields"}
		for doctype in (
			"Sales Taxes and Charges Template",
			"Purchase Taxes and Charges Template",
			"Item Tax Template",
		)
	},
}

# Drucken in the print view prints the PDF of the generator for the print formats of Steuerbote.
page_js = {"print": "public/js/print_view.js"}

# The form of a customer or supplier confirms its USt-IdNr. and shows where its confirmations stand; a draft Sales
# Invoice confirms that of its customer.
doctype_js = {
	"Customer": "public/js/partner_vat_id.js",
	"Supplier": "public/js/partner_vat_id.js",
	"Sales Invoice": "public/js/sales_invoice_vat_id.js",
}

# The connections of a customer and a supplier list the confirmations of its USt-IdNr.
override_doctype_dashboards = {
	"Customer": "steuerbote.steuerbote.partner_vat_ids.customer_dashboard",
	"Supplier": "steuerbote.steuerbote.partner_vat_ids.supplier_dashboard",
}

# Every day the recipients in the VAT Return Settings of each company hear of its deadlines not filed. Every week
# Steuerbote loads the Mindestversionsliste of ERiC and tells the System Managers of what the installed runtimes
# lack, as the ERiC licence asks the Softwarehersteller to check regularly for new versions (§ 5 Abs. 4). Every
# morning, after the maintenance window of the BZSt from 23:00 to 05:00, the confirmations of USt-IdNrn. that are
# due are renewed. Every five minutes the confirmations of changed partners whose wait is over are sent.
scheduler_events = {
	"daily": ["steuerbote.steuerbote.deadlines.send_reminders"],
	"weekly": ["steuerbote.steuerbote.doctype.eric_settings.eric_settings.check_versions"],
	"cron": {
		"30 6 * * *": ["steuerbote.steuerbote.partner_vat_ids.renew_confirmations"],
		"*/5 * * * *": ["steuerbote.steuerbote.partner_vat_ids.send_pending_confirmations"],
	},
}

# Uninstalling deletes the custom fields of the module with it (frappe.installer.remove_app deletes every record that
# links to the Module Def), but not the Scheduled Job Types, which bench migrate removes only on the next run.
after_install = ["steuerbote.steuerbote.tax_cases.take_over_after_install"]
before_uninstall = ["steuerbote.uninstall.remove_scheduled_jobs"]

# bench migrate runs after every update of the app; the ERiC Settings then show the version it brings, and each
# customer and supplier with a USt-IdNr. gets the status of its confirmation once.
after_migrate = [
	"steuerbote.steuerbote.doctype.eric_settings.eric_settings.refresh_produkt_version",
	"steuerbote.steuerbote.partner_vat_ids.fill_statuses",
	"steuerbote.steuerbote.tax_cases.refresh_derived_fields",
]

# The steps Steuerbote einrichten runs besides its own (steuerbote/steuerbote/setup.py): a company whose identity of
# Steuerbote 0.16 ERP-Germany refused to take, the start in Steuerbote, the
# check of the deadlines and the reminder, the Kontenzuordnung Ertragsteuern and the Bilanzzuordnung, each with the
# defaults of SKR03 or SKR04.
steuerbote_setup_steps = [
	{
		"key": "identity_from_0_16",
		"label": "Identity from Steuerbote 0.16",
		"order": 30,
		"run": "steuerbote.identity_upgrade.check_setup",
	},
	{
		"key": "books_start",
		"label": "Start in Steuerbote",
		"order": 35,
		"needs": ["vat_return_settings", "vat_return_mapping"],
		"run": "steuerbote.steuerbote.setup.check_books_start",
	},
	{
		"key": "deadlines",
		"label": "Deadlines and Reminder",
		"order": 36,
		"needs": ["vat_return_settings"],
		"run": "steuerbote.steuerbote.deadlines.check_setup",
	},
	{
		"key": "income_tax_mapping",
		"label": "Income Tax Mapping",
		"order": 40,
		"run": "steuerbote.steuerbote.doctype.income_tax_mapping.setup.run",
	},
	{
		"key": "balance_sheet_mapping",
		"label": "Balance Sheet Mapping",
		"order": 50,
		"run": "steuerbote.steuerbote.doctype.balance_sheet_mapping.setup.run",
	},
	{
		"key": "exchange_accounts",
		"label": "Exchange Rate Accounts",
		"order": 55,
		"run": "steuerbote.steuerbote.exchange_setup.check",
	},
	{
		"key": "company_default_accounts",
		"label": "Default Accounts of the Company",
		"order": 56,
		"run": "steuerbote.steuerbote.default_accounts_setup.check",
	},
	{
		"key": "tax_cases",
		"label": "Tax Cases of the Tax Templates",
		"order": 58,
		"needs": ["vat_return_mapping"],
		"run": "steuerbote.steuerbote.tax_cases.check_setup",
	},
	{
		"key": "vat_id_label",
		"label": "Label of the VAT ID",
		"order": 60,
		"run": "steuerbote.steuerbote.vat_id_setup.check_tax_id_label",
	},
	{
		"key": "erpnext_germany_vat_id_check",
		"label": "VAT ID Check of erpnext_germany",
		"order": 70,
		"run": "steuerbote.steuerbote.vat_id_setup.check_erpnext_germany",
	},
	{
		"key": "vat_id_automatic_check",
		"label": "Automatic VAT ID Check",
		"order": 75,
		"needs": ["vat_return_settings"],
		"run": "steuerbote.steuerbote.vat_id_setup.check_automatic_check",
	},
	{
		"key": "eric_settings",
		"label": "ERiC Settings",
		"order": 80,
		"run": "steuerbote.steuerbote.doctype.eric_settings.setup.run",
	},
]
