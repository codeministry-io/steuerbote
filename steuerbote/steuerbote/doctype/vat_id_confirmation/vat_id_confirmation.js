// A record Steuerbote keeps as proof: nobody changes it, the Administrator, who holds every permission, included.
frappe.ui.form.on("VAT ID Confirmation", {
	onload(frm) {
		frm.set_read_only();
	},
	refresh(frm) {
		frm.disable_save();
		if (frm.doc.deleted_party) {
			frm.dashboard.set_headline(
				__("{0} {1} ({2}) was deleted. This confirmation keeps its ID and its name.", [
					__(frm.doc.party_type),
					frappe.utils.escape_html(frm.doc.party_name || ""),
					frappe.utils.escape_html(frm.doc.deleted_party),
				]),
				"orange",
			);
		}
	},
});
