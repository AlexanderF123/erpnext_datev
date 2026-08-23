# Copyright (c) 2026, ALYF GmbH and contributors
# For license information, please see license.txt

"""Taking a DATEV file back in.

Two stages, never one. Checking says what the file contains and what about it
cannot be resolved; only after that can it be taken over. A one-stage import
would have to decide by itself what an unknown account means, and the only
answers available to it -- guess, or drop the row -- are both worse than
asking.

Nothing is posted here. A transaction batch becomes a Buchungsstapel, which is
a draft: it is read, corrected and posted by a person, exactly like one typed
by hand. That is what makes an import reversible, and being reversible until
it is committed is the whole point of importing into a batch rather than into
the ledger.
"""

import frappe
from frappe import _
from frappe.model.document import Document

from erpnext_datev.utils.datev_import import (
	ACCOUNT_NAMES,
	DEBIT,
	DEBTORS_CREDITORS,
	TRANSACTIONS,
	Problem,
	check_header,
	decode,
	parse_header,
	read_amount,
	read_booking_date,
	read_direction,
	read_lines,
	rows_of,
)

DRAFT = "Draft"
CHECKED = "Checked"
IMPORTED = "Imported"
REVERTED = "Reverted"

# The Buchungsstapel columns this reads. Named rather than taken by position,
# because DATEV moves columns between format versions and the file's own
# heading line says where they are.
AMOUNT = "Umsatz (ohne Soll/Haben-Kz)"
DIRECTION = "Soll/Haben-Kennzeichen"
ACCOUNT = "Konto"
AGAINST_ACCOUNT = "Gegenkonto (ohne BU-Schlüssel)"
TAX_KEY = "BU-Schlüssel"
BOOKING_DATE = "Belegdatum"
DOCUMENT_1 = "Belegfeld 1"
DOCUMENT_2 = "Belegfeld 2"
BOOKING_TEXT = "Buchungstext"
COST_CENTER = "KOST1 - Kostenstelle"

ACCOUNT_NUMBER = "Konto"
ACCOUNT_LABEL = "Kontenbeschriftung"


class DATEVImport(Document):
	def validate(self):
		if not self.status:
			self.status = DRAFT

	def on_trash(self):
		if self.status == IMPORTED:
			frappe.throw(
				_("Take the import back before deleting it, so that what it created goes with it."),
				title=_("Import Still Stands"),
			)

	# --- stage one: what is in the file ---------------------------------

	@frappe.whitelist()
	def check(self):
		"""Read the file and say what is in it and what is wrong with it."""
		self.check_permission("write")

		header, rows = self.read()
		self.apply(header)
		self.log = []
		problems = check_header(header)

		if not problems:
			problems.extend(self.check_rows(header, rows))

		for problem in problems:
			self.append(
				"log",
				{
					"line": problem.line,
					"subject": problem.subject,
					"message": problem.message,
					"blocking": 1,
				},
			)

		self.row_count = len(rows)
		self.problem_count = len(problems)
		self.status = CHECKED
		self.save()

		return {"rows": self.row_count, "problems": self.problem_count}

	def read(self):
		content = read_file(self.datev_file)
		lines = read_lines(decode(content))
		if not lines:
			frappe.throw(_("This file is empty."))

		return parse_header(lines[0]), rows_of(lines)

	def apply(self, header):
		self.category = header.category
		self.category_name = header.category_name
		self.format_version = header.format_version
		self.account_length = header.account_length
		self.fiscal_year_start = header.fiscal_year_start
		self.period_from = header.from_date
		self.period_to = header.to_date
		self.locked = int(header.locked)

	def check_rows(self, header, rows) -> list[Problem]:
		if header.category == TRANSACTIONS:
			return self.check_transactions(header, rows)

		if header.category == ACCOUNT_NAMES:
			return self.check_account_names(rows)

		if header.category == DEBTORS_CREDITORS:
			# Read and reported, but not taken over: writing party master data
			# touches invoicing, and that is a decision of its own.
			return []

		return []

	def check_transactions(self, header, rows) -> list[Problem]:
		"""Everything about a row that would have to be guessed at.

		An unknown account is named rather than mapped. Silently posting to
		the nearest account that exists is how an import turns into a
		reconciliation job six weeks later.
		"""
		accounts = account_numbers(self.company)
		keys = tax_keys()
		problems = []

		for line, row in rows:
			if read_amount(row.get(AMOUNT)) is None:
				problems.append(Problem(line, AMOUNT, _("This is not an amount.")))

			if read_direction(row.get(DIRECTION)) is None:
				problems.append(Problem(line, DIRECTION, _("Neither S nor H, so the side is unknown.")))

			if read_booking_date(row.get(BOOKING_DATE), header.fiscal_year_start) is None:
				problems.append(Problem(line, BOOKING_DATE, _("This is not a booking date.")))

			for field in (ACCOUNT, AGAINST_ACCOUNT):
				number = (row.get(field) or "").strip()
				if not number:
					problems.append(Problem(line, field, _("No account number.")))
				elif number not in accounts:
					problems.append(
						Problem(line, field, _("{0} is not an account of this company.").format(number))
					)

			key = (row.get(TAX_KEY) or "").strip()
			if key and key not in keys:
				problems.append(Problem(line, TAX_KEY, _("Tax key {0} is not set up here.").format(key)))

		return problems

	def check_account_names(self, rows) -> list[Problem]:
		accounts = account_numbers(self.company)
		problems = []

		for line, row in rows:
			number = (row.get(ACCOUNT_NUMBER) or "").strip()
			if not number:
				problems.append(Problem(line, ACCOUNT_NUMBER, _("No account number.")))
			elif number not in accounts:
				problems.append(
					Problem(
						line,
						ACCOUNT_NUMBER,
						_("{0} is not an account of this company. Create it first.").format(number),
					)
				)

		return problems

	# --- stage two: taking it over ---------------------------------------

	@frappe.whitelist()
	def transfer(self):
		"""Take the file over, once it has been checked and is clean."""
		self.check_permission("write")

		if self.status != CHECKED:
			frappe.throw(_("Check the file first."), title=_("Not Checked Yet"))

		blocking = [problem for problem in self.log if problem.blocking]
		if blocking:
			frappe.throw(
				_("{0} findings have to be resolved first.").format(len(blocking)),
				title=_("Findings Open"),
			)

		header, rows = self.read()
		if header.category == TRANSACTIONS:
			self.imported_count = self.transfer_transactions(header, rows)
		elif header.category == ACCOUNT_NAMES:
			self.imported_count = self.transfer_account_names(rows)
		else:
			frappe.throw(
				_("{0} can be checked but not taken over yet.").format(self.category_name),
				title=_("Not Supported"),
			)

		self.status = IMPORTED
		self.save()

		return self.imported_count

	def transfer_transactions(self, header, rows) -> int:
		"""Turn the file into a Buchungsstapel: a draft, not a posting.

		Read, corrected and posted by a person afterwards, exactly like one
		typed by hand -- which is what leaves the import reversible.
		"""
		require_bookkeeping()
		accounts = account_numbers(self.company)
		keys = tax_keys()

		batch = frappe.new_doc("Posting Batch")
		batch.company = self.company
		batch.title = _("From DATEV: {0}").format(self.name)
		batch.from_date = header.from_date
		batch.to_date = header.to_date
		batch.fiscal_year = fiscal_year_for(header.from_date)
		batch.datev_import = self.name

		for _line, row in rows:
			key = (row.get(TAX_KEY) or "").strip()
			batch.append(
				"entries",
				{
					"posting_date": read_booking_date(row.get(BOOKING_DATE), header.fiscal_year_start),
					"amount": read_amount(row.get(AMOUNT)),
					"direction": "Debit" if read_direction(row.get(DIRECTION)) == DEBIT else "Credit",
					"account": accounts[(row.get(ACCOUNT) or "").strip()],
					"against_account": accounts[(row.get(AGAINST_ACCOUNT) or "").strip()],
					"tax_key": keys.get(key),
					"document_number": (row.get(DOCUMENT_1) or "").strip() or None,
					"document_number_2": (row.get(DOCUMENT_2) or "").strip() or None,
					"remark": (row.get(BOOKING_TEXT) or "").strip() or None,
					"cost_center": cost_center(self.company, row.get(COST_CENTER)),
				},
			)

		batch.insert()
		self.posting_batch = batch.name
		return len(batch.entries)

	def transfer_account_names(self, rows) -> int:
		"""Put the practice's account names on our accounts.

		Written to the company label, never to the account name itself: the
		chart of accounts is a fixed thing an auditor expects to recognise,
		and a name that changes underneath it is worse than one that differs.
		"""
		accounts = account_numbers(self.company)
		changed = 0

		for _line, row in rows:
			label = (row.get(ACCOUNT_LABEL) or "").strip()
			name = accounts.get((row.get(ACCOUNT_NUMBER) or "").strip())
			if not label or not name:
				continue

			account = frappe.get_doc("Account", name)
			if account.get("account_label") == label:
				continue

			account.account_label = label
			account.save()
			changed += 1

		return changed

	# --- taking it back --------------------------------------------------

	@frappe.whitelist()
	def revert(self):
		"""Undo the whole import, as long as nothing has been posted from it.

		All of it or none of it. An import half taken back is a state nobody
		can reason about, least of all the person who has to explain the
		figures afterwards.
		"""
		self.check_permission("write")

		if self.status != IMPORTED:
			frappe.throw(_("Nothing to take back."), title=_("Not Imported"))

		batch_name = self.posting_batch
		if batch_name:
			batch = frappe.get_doc("Posting Batch", batch_name)
			if batch.status != "Open":
				frappe.throw(
					_("{0} has been posted. A posted batch is corrected by a general reversal.").format(
						batch.name
					),
					title=_("Already Posted"),
				)

		self.posting_batch = None
		self.status = REVERTED
		self.imported_count = 0
		self.save()

		# Saved before the batch is deleted, because the link is what would
		# otherwise stop the deletion. Should the deletion fail anyway, the
		# request rolls back and both stay as they were -- which is the point
		# of all of it or none of it.
		if batch_name:
			frappe.delete_doc("Posting Batch", batch_name)


# --- what the import is built from ------------------------------------------


def read_file(file_url: str) -> bytes:
	"""The attached file, as bytes.

	Read through the File document rather than off the path, so that a
	private file stays subject to the permissions it was attached with.
	"""
	name = frappe.get_all("File", filters={"file_url": file_url}, pluck="name", limit=1)
	if not name:
		frappe.throw(_("The file is no longer there."))

	content = frappe.get_doc("File", name[0]).get_content()
	return content.encode("cp1252", errors="replace") if isinstance(content, str) else content


def account_numbers(company: str) -> dict[str, str]:
	"""Account numbers of the company, as DATEV would write them."""
	return {
		row.account_number.strip(): row.name
		for row in frappe.get_all(
			"Account",
			filters={"company": company, "is_group": 0, "account_number": ("is", "set")},
			fields=["name", "account_number"],
		)
		if row.account_number
	}


def tax_keys() -> dict[str, str]:
	"""BU-Schlüssel to Tax Key, or nothing where the module is not installed."""
	if not frappe.db.exists("DocType", "Tax Key"):
		return {}

	return {
		row.key_number.strip(): row.name
		for row in frappe.get_all("Tax Key", fields=["name", "key_number"])
		if row.key_number
	}


def cost_center(company: str, number: str | None) -> str | None:
	"""KOST1 as a cost center of ours, or nothing.

	Matched by name and left empty where it does not match. A cost center
	guessed at is worse than one missing: the missing one shows up in the
	month end checklist, the guessed one does not.
	"""
	text = (number or "").strip()
	if not text:
		return None

	found = frappe.get_all(
		"Cost Center",
		filters={"company": company, "is_group": 0, "cost_center_name": text},
		pluck="name",
		limit=1,
	)
	return found[0] if found else None


def fiscal_year_for(day) -> str:
	year = frappe.db.get_value(
		"Fiscal Year",
		{"year_start_date": ("<=", day), "year_end_date": (">=", day), "disabled": 0},
		"name",
	)
	if not year:
		frappe.throw(_("No fiscal year covers {0}.").format(frappe.utils.format_date(day)))

	return year


def require_bookkeeping():
	"""A transaction batch needs somewhere to land.

	The Buchungsstapel lives in erpnext_germany. This app stays installable
	without it -- the DATEV interface has other work to do -- so the
	dependency is checked where it is needed and said plainly.
	"""
	if not frappe.db.exists("DocType", "Posting Batch"):
		frappe.throw(
			_("Importing a transaction batch needs the Bookkeeping module of erpnext_germany."),
			title=_("Module Missing"),
		)
