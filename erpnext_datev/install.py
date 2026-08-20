import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields


def after_install():
	make_custom_fields()


def make_custom_fields():
	custom_fields = {
		"Party Account": [
			dict(
				fieldname="debtor_creditor_number",
				label="Debtor/Creditor Number",
				fieldtype="Data",
				insert_after="account",
				translatable=0,
			)
		]
	}

	# Where the Bookkeeping module is installed, an imported batch says so on
	# itself. Origin is not a note in a comment field: it is how the import
	# finds what it created when it is taken back, and how anybody reading the
	# batch six months later knows it was not typed here.
	if frappe.db.exists("DocType", "Posting Batch"):
		custom_fields["Posting Batch"] = [
			dict(
				fieldname="datev_import",
				label="DATEV Import",
				fieldtype="Link",
				options="DATEV Import",
				insert_after="title",
				read_only=1,
				no_copy=1,
				translatable=0,
			)
		]

	create_custom_fields(custom_fields)
