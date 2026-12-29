"""The tax templates take over the tax cases Briefbote's Einstellungen Geschäftspost gave them.

Briefbote classified the sales and purchase tax templates of a company in two tables of its settings; the catalogue of
Steuerbote now holds the case on the template itself (steuerbote_tax_case). The patch first creates Steuerbote's Custom
Fields, which bench migrate otherwise adds only after the patches, then gives every template without case the case of
its row (steuerbote.taxcases.briefbote) and a sales template without exemption reason Briefbote's reason, where
erpnext_germany gives the template that field. A template that has a case keeps it, so the patch can run again; on a
site without Briefbote's tables it does nothing.
"""

from frappe.utils.fixtures import sync_fixtures

from steuerbote.steuerbote.tax_cases import take_over_from_briefbote


def execute():
	sync_fixtures("steuerbote")
	take_over_from_briefbote()
