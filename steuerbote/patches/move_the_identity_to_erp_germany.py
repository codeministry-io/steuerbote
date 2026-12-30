"""After the model sync, the legal and tax identity Steuerbote up to 0.16.3 held moves to the company in ERP-Germany:
steuerbote/identity_upgrade.py."""

from steuerbote import identity_upgrade


def execute() -> None:
	identity_upgrade.run()
