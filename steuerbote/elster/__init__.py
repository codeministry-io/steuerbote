"""ELSTER: the data of a company in the form the electronic filing takes it.

This package is pure Python. It never imports Frappe, so it can be tested without a bench. The Steuernummer comes in
the 13 digits of ELSTER from the company's tax registrations in ERP-Germany, whose module erp_germany.tax_ids is the
one conversion of the app family (steuerbote/steuerbote/company_identity.py).
"""
