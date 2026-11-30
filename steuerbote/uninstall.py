"""What uninstalling Steuerbote removes beyond what Frappe removes with the module."""

import frappe


def remove_scheduled_jobs() -> None:
	"""before_uninstall: the Scheduled Job Types of the app's scheduler_events, which Frappe keeps until the next
	bench migrate and the scheduler would run on without the app."""
	frappe.db.delete("Scheduled Job Type", {"method": ["like", "steuerbote.%"]})
