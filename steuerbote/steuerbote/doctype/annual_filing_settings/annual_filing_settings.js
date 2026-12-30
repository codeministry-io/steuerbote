frappe.ui.form.on("Annual Filing Settings", {
	setup(frm) {
		frm.set_query("closing_account", (doc) => ({
			filters: {
				company: doc.company,
				is_group: 0,
				disabled: 0,
				root_type: ["in", ["Liability", "Equity"]],
			},
		}));
	},
});
