# Copyright (c) 2026, ALYF GmbH and Contributors
# See license.txt

"""Taking a DATEV file back in, from the file to the batch and back out again."""

import frappe
from frappe.tests.utils import FrappeTestCase

TEST_COMPANY = "_Test Company"
FISCAL_YEAR_START = "20260101"
FROM_DATE = "20260601"
TO_DATE = "20260630"

HEADINGS = (
	'"Umsatz (ohne Soll/Haben-Kz)";"Soll/Haben-Kennzeichen";"Konto";'
	'"Gegenkonto (ohne BU-Schlüssel)";"BU-Schlüssel";"Belegdatum";"Belegfeld 1";'
	'"Belegfeld 2";"Buchungstext";"KOST1 - Kostenstelle"'
)

ACCOUNT_HEADINGS = '"Konto";"Kontenbeschriftung";"Sprach-ID"'


def header(category: str = "21", format_name: str = "Buchungsstapel", **overrides) -> str:
	fields = [
		'"EXTF"',
		"700",
		category,
		f'"{format_name}"',
		"9",
		"20260820120000000",
		"",
		'"EN"',
		'"Administrator"',
		"",
		'"1234567"',
		'"56789"',
		overrides.get("fiscal_year_start", FISCAL_YEAR_START),
		"4",
		overrides.get("from_date", FROM_DATE),
		overrides.get("to_date", TO_DATE),
		'"Juni"',
		"",
		"1",
		"0",
		"0",
		'"EUR"',
	]
	return ";".join(fields)


def ensure_account(number: str, label: str, root_type: str) -> str:
	existing = frappe.get_all(
		"Account", filters={"company": TEST_COMPANY, "account_number": number}, pluck="name"
	)
	if existing:
		return existing[0]

	parent = frappe.get_all(
		"Account",
		filters={"company": TEST_COMPANY, "is_group": 1, "root_type": root_type},
		pluck="name",
		order_by="lft asc",
		limit=1,
	)[0]

	return (
		frappe.get_doc(
			{
				"doctype": "Account",
				"company": TEST_COMPANY,
				"account_name": label,
				"account_number": number,
				"parent_account": parent,
				"root_type": root_type,
				"is_group": 0,
			}
		)
		.insert()
		.name
	)


class TestDATEVImport(FrappeTestCase):
	def setUp(self):
		self.expense = ensure_account("4980", "DATEV Import Aufwand", "Expense")
		self.bank = ensure_account("1200", "DATEV Import Bank", "Asset")

	# --- helpers ----------------------------------------------------------

	def make_import(self, *rows: str, headings: str = HEADINGS, head: str | None = None):
		content = "\r\n".join([head or header(), headings, *rows]) + "\r\n"
		file = frappe.get_doc(
			{
				"doctype": "File",
				"file_name": f"datev-{frappe.generate_hash(length=8)}.csv",
				"content": content.encode("cp1252", errors="replace"),
				"decode": False,
				"is_private": 1,
			}
		).insert()

		return frappe.get_doc(
			{"doctype": "DATEV Import", "company": TEST_COMPANY, "datev_file": file.file_url}
		).insert()

	def booking(
		self,
		amount="119,00",
		direction="S",
		account="4980",
		against="1200",
		key="",
		date="1506",
		document="RE-1",
		document_2="",
		text="Buerobedarf",
		cost_center="",
	):
		return (
			f'{amount};"{direction}";"{account}";"{against}";"{key}";{date};'
			f'"{document}";"{document_2}";"{text}";"{cost_center}"'
		)

	def findings(self, doc) -> list[str]:
		return [row.message for row in doc.log]

	# --- stage one: what is in the file -----------------------------------

	def test_checking_reads_what_the_file_says_about_itself(self):
		doc = self.make_import(self.booking())
		doc.check()

		self.assertEqual(doc.status, "Checked")
		self.assertEqual(doc.category_name, "Buchungsstapel")
		self.assertEqual(doc.account_length, 4)
		self.assertEqual(str(doc.period_from), "2026-06-01")
		self.assertEqual(doc.row_count, 1)

	def test_a_clean_file_has_nothing_open(self):
		doc = self.make_import(self.booking(), self.booking(amount="50,00", direction="H"))
		doc.check()

		self.assertEqual(doc.problem_count, 0)
		self.assertEqual(doc.row_count, 2)

	def test_an_unknown_account_is_named_rather_than_mapped(self):
		"""Silently posting to the nearest account that exists is how an
		import turns into a reconciliation job six weeks later."""
		doc = self.make_import(self.booking(account="9999"))
		doc.check()

		self.assertEqual(doc.problem_count, 1)
		self.assertIn("9999", self.findings(doc)[0])

	def test_an_unknown_tax_key_is_named(self):
		doc = self.make_import(self.booking(key="99"))
		doc.check()

		self.assertTrue(any("99" in message for message in self.findings(doc)))

	def test_a_row_that_is_not_a_booking_is_named_field_by_field(self):
		doc = self.make_import(self.booking(amount="abc", direction="X", date="laufend"))
		doc.check()

		subjects = {row.subject for row in doc.log}
		self.assertEqual(
			subjects,
			{"Umsatz (ohne Soll/Haben-Kz)", "Soll/Haben-Kennzeichen", "Belegdatum"},
		)

	def test_a_finding_says_which_line_it_is_on(self):
		"""Without a line number it is a sentence that costs somebody an hour."""
		doc = self.make_import(self.booking(), self.booking(account="9999"))
		doc.check()

		self.assertEqual(doc.log[0].line, 4)

	def test_a_file_that_is_not_a_datev_file_is_refused_before_its_rows(self):
		doc = self.make_import(self.booking(), head=header().replace('"EXTF"', '"NOPE"'))
		doc.check()

		self.assertTrue(any(row.subject == "Kennung" for row in doc.log))

	def test_checking_again_replaces_the_old_protocol(self):
		"""A protocol that outlives what it was about is worse than none."""
		doc = self.make_import(self.booking(account="9999"))
		doc.check()
		self.assertEqual(doc.problem_count, 1)

		doc.datev_file = self.make_import(self.booking()).datev_file
		doc.check()

		self.assertEqual(doc.problem_count, 0)

	# --- stage two: taking it over ----------------------------------------

	def test_a_file_cannot_be_taken_over_before_it_is_checked(self):
		doc = self.make_import(self.booking())

		with self.assertRaises(frappe.ValidationError):
			doc.transfer()

	def test_a_file_with_open_findings_cannot_be_taken_over(self):
		doc = self.make_import(self.booking(account="9999"))
		doc.check()

		with self.assertRaises(frappe.ValidationError):
			doc.transfer()

	def test_taking_over_produces_a_draft_batch_and_posts_nothing(self):
		"""What makes the import reversible: it is read, corrected and posted
		by a person, exactly like a batch typed by hand."""
		doc = self.make_import(self.booking())
		doc.check()
		doc.transfer()

		batch = frappe.get_doc("Posting Batch", doc.posting_batch)
		self.assertEqual(doc.status, "Imported")
		self.assertEqual(batch.status, "Open")
		self.assertEqual(len(batch.entries), 1)

	def test_a_booking_arrives_with_everything_the_file_said_about_it(self):
		doc = self.make_import(
			self.booking(amount="119,00", direction="S", document="RE-4711", document_2="K-22", text="Miete")
		)
		doc.check()
		doc.transfer()

		entry = frappe.get_doc("Posting Batch", doc.posting_batch).entries[0]
		self.assertEqual(entry.amount, 119.0)
		self.assertEqual(entry.direction, "Debit")
		self.assertEqual(entry.account, self.expense)
		self.assertEqual(entry.against_account, self.bank)
		self.assertEqual(str(entry.posting_date), "2026-06-15")
		self.assertEqual(entry.document_number, "RE-4711")
		self.assertEqual(entry.document_number_2, "K-22")
		self.assertEqual(entry.remark, "Miete")

	def test_haben_arrives_as_credit(self):
		doc = self.make_import(self.booking(direction="H"))
		doc.check()
		doc.transfer()

		self.assertEqual(frappe.get_doc("Posting Batch", doc.posting_batch).entries[0].direction, "Credit")

	def test_the_batch_says_where_it_came_from(self):
		"""Origin is how the import finds what it created when it is taken
		back, and how anybody reading the batch later knows it was not typed."""
		doc = self.make_import(self.booking())
		doc.check()
		doc.transfer()

		batch = frappe.get_doc("Posting Batch", doc.posting_batch)
		self.assertEqual(batch.datev_import, doc.name)
		self.assertIn(doc.name, batch.title)

	# --- account names -----------------------------------------------------

	def test_account_names_go_to_the_company_label_not_to_the_account_name(self):
		"""The chart of accounts is a fixed thing an auditor expects to
		recognise; a name that changes underneath it is worse than one that
		differs."""
		before = frappe.get_value("Account", self.expense, "account_name")
		doc = self.make_import(
			'"4980";"Bueromaterial Kanzlei";"de-DE"',
			headings=ACCOUNT_HEADINGS,
			head=header(category="20", format_name="Kontenbeschriftungen"),
		)
		doc.check()
		doc.transfer()

		account = frappe.get_doc("Account", self.expense)
		self.assertEqual(account.account_label, "Bueromaterial Kanzlei")
		self.assertEqual(account.account_name, before)

	def test_an_account_name_for_an_account_we_do_not_have_is_named(self):
		doc = self.make_import(
			'"9999";"Gibt es nicht";"de-DE"',
			headings=ACCOUNT_HEADINGS,
			head=header(category="20", format_name="Kontenbeschriftungen"),
		)
		doc.check()

		self.assertEqual(doc.problem_count, 1)

	# --- taking it back ----------------------------------------------------

	def test_an_import_can_be_taken_back_as_long_as_nothing_is_posted(self):
		doc = self.make_import(self.booking())
		doc.check()
		doc.transfer()
		batch = doc.posting_batch

		doc.revert()

		self.assertEqual(doc.status, "Reverted")
		self.assertIsNone(doc.posting_batch)
		self.assertFalse(frappe.db.exists("Posting Batch", batch))

	def test_a_posted_batch_is_not_taken_back_but_reversed(self):
		"""Once it is in the ledger it is corrected the way every other
		mistake is: by a general reversal."""
		doc = self.make_import(self.booking())
		doc.check()
		doc.transfer()
		frappe.get_doc("Posting Batch", doc.posting_batch).post()

		with self.assertRaises(frappe.ValidationError):
			doc.revert()

	def test_nothing_that_was_not_imported_can_be_taken_back(self):
		doc = self.make_import(self.booking())
		doc.check()

		with self.assertRaises(frappe.ValidationError):
			doc.revert()

	def test_an_import_that_still_stands_is_not_deleted(self):
		doc = self.make_import(self.booking())
		doc.check()
		doc.transfer()

		with self.assertRaises(frappe.ValidationError):
			doc.delete()
