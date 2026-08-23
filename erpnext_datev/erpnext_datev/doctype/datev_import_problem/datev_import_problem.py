# Copyright (c) 2026, ALYF GmbH and contributors
# For license information, please see license.txt

from frappe.model.document import Document


class DATEVImportProblem(Document):
	"""One finding from checking a DATEV file.

	Carries the line it was found on, because "an account is unknown" without
	a line number is a sentence that costs somebody an hour.
	"""

	pass
