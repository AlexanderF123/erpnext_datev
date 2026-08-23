// Copyright (c) 2026, ALYF GmbH and contributors
// For license information, please see license.txt

// Two stages, never one. Checking is always available; taking over only after
// a check, and only when nothing is left open. A one-stage import would have
// to decide by itself what an unknown account means, and every answer it could
// give is worse than asking.

frappe.ui.form.on("DATEV Import", {
	refresh(frm) {
		show_state(frm);
		add_buttons(frm);
	},

	datev_file(frm) {
		// A different file makes the old protocol a statement about something
		// that is no longer there.
		if (frm.doc.status !== "Draft") {
			frm.set_value("status", "Draft");
		}
	},
});

function add_buttons(frm) {
	if (frm.is_new()) {
		return;
	}

	if (frm.doc.status === "Draft" || frm.doc.status === "Checked") {
		frm.add_custom_button(__("Check File"), () => run(frm, "check", __("Reading ...")));
	}

	if (frm.doc.status === "Checked" && !open_findings(frm)) {
		frm.add_custom_button(__("Take Over"), () =>
			run(frm, "transfer", __("Taking over ..."))
		).addClass("btn-primary");
	}

	if (frm.doc.status === "Imported") {
		frm.add_custom_button(__("Take Back"), () => confirm_revert(frm));
	}
}

function open_findings(frm) {
	return (frm.doc.log || []).filter((row) => row.blocking).length;
}

function show_state(frm) {
	if (frm.doc.status === "Checked" && open_findings(frm)) {
		frm.dashboard.set_headline(
			__("{0} findings have to be resolved before this file can be taken over.", [
				open_findings(frm),
			])
		);
		return;
	}

	if (frm.doc.status === "Checked") {
		frm.dashboard.set_headline(
			__("Nothing open. {0} rows are ready to be taken over.", [frm.doc.row_count || 0])
		);
	}
}

function run(frm, method, message) {
	frm.call({ doc: frm.doc, method, freeze: true, freeze_message: message }).then(() =>
		frm.refresh()
	);
}

function confirm_revert(frm) {
	// All of it or none of it. An import half taken back is a state nobody can
	// reason about, least of all whoever has to explain the figures.
	frappe.confirm(__("Take the whole import back, including the batch it created?"), () =>
		run(frm, "revert", __("Taking back ..."))
	);
}
