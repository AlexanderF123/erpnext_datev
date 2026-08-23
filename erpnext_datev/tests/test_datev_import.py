# Copyright (c) 2026, ALYF GmbH and contributors
# For license information, please see license.txt

"""What a DATEV file means, checked without a site behind it."""

import unittest
from datetime import date

from erpnext_datev.utils.datev_import import (
	ACCOUNT_NAMES,
	OLDEST_FORMAT,
	TRANSACTIONS,
	check_header,
	decode,
	parse_header,
	read_amount,
	read_booking_date,
	read_datev_date,
	read_direction,
	read_lines,
	rows_of,
)

HEADER = (
	'"EXTF";700;21;"Buchungsstapel";9;20260820120000000;;"EN";"Administrator";;'
	'"1234567";"56789";20260101;4;20260601;20260630;"Juni";;"1";"0";"1";"EUR"'
)
HEADINGS = (
	'"Umsatz (ohne Soll/Haben-Kz)";"Soll/Haben-Kennzeichen";"Konto";'
	'"Gegenkonto (ohne BU-Schlüssel)";"BU-Schlüssel";"Belegdatum";"Belegfeld 1";"Buchungstext"'
)


def header_of(text: str):
	return parse_header(read_lines(text)[0])


class TestHeader(unittest.TestCase):
	def test_the_header_says_what_kind_of_file_this_is(self):
		header = header_of(HEADER)

		self.assertEqual(header.kennung, "EXTF")
		self.assertEqual(header.category, TRANSACTIONS)
		self.assertEqual(header.category_name, "Buchungsstapel")
		self.assertEqual(header.format_version, 700)

	def test_the_header_says_which_period_and_year_it_belongs_to(self):
		"""Without these, a booking date of DDMM has no year at all."""
		header = header_of(HEADER)

		self.assertEqual(header.fiscal_year_start, date(2026, 1, 1))
		self.assertEqual(header.from_date, date(2026, 6, 1))
		self.assertEqual(header.to_date, date(2026, 6, 30))

	def test_the_header_says_how_long_an_account_number_is(self):
		"""Read from the file, not assumed: a file read under the wrong
		assumption does not fail, it produces plausible wrong bookings."""
		self.assertEqual(header_of(HEADER).account_length, 4)

	def test_the_header_says_whether_the_practice_had_committed_the_batch(self):
		self.assertTrue(header_of(HEADER).locked)

	def test_a_short_header_is_an_older_file_and_not_a_broken_one(self):
		header = header_of('"EXTF";700;21;"Buchungsstapel";9')

		self.assertEqual(header.category, TRANSACTIONS)
		self.assertIsNone(header.from_date)

	def test_a_clean_header_has_nothing_to_report(self):
		self.assertEqual(check_header(header_of(HEADER)), [])

	def test_a_file_that_is_not_a_datev_file_is_refused(self):
		problems = check_header(header_of('"NOPE";700;21;"Buchungsstapel";9'))

		self.assertTrue(any(problem.subject == "Kennung" for problem in problems))

	def test_a_file_written_by_datev_itself_is_read_too(self):
		self.assertFalse(
			any(
				problem.subject == "Kennung"
				for problem in check_header(header_of(HEADER.replace("EXTF", "DTVF")))
			)
		)

	def test_a_format_older_than_the_one_this_understands_is_refused(self):
		"""Its columns sit elsewhere, and reading them as if they did not is
		exactly the failure worth preventing."""
		older = HEADER.replace(";700;", f";{OLDEST_FORMAT - 100};")
		problems = check_header(header_of(older))

		self.assertTrue(any(problem.subject == "Format" for problem in problems))

	def test_a_category_this_does_not_read_is_refused(self):
		problems = check_header(header_of('"EXTF";700;99;"Anlagenbuchführung";1'))

		self.assertTrue(any(problem.subject == "Datenkategorie" for problem in problems))

	def test_a_transaction_batch_without_a_period_is_refused(self):
		problems = check_header(header_of('"EXTF";700;21;"Buchungsstapel";9;;;;;;;;20260101;4'))

		self.assertTrue(any(problem.subject == "Zeitraum" for problem in problems))

	def test_a_transaction_batch_without_a_fiscal_year_is_refused(self):
		text = HEADER.replace(";20260101;4;", ";;4;")
		problems = check_header(header_of(text))

		self.assertTrue(any(problem.subject == "Wirtschaftsjahr" for problem in problems))

	def test_account_names_need_no_period(self):
		"""A chart of accounts is not a period, and asking for one would
		refuse every valid file of that kind."""
		self.assertEqual(check_header(header_of('"EXTF";700;20;"Kontenbeschriftungen";2')), [])

	def test_every_problem_is_reported_at_once(self):
		"""Whoever exported the file fixes them in one go; stopping at the
		first makes that three round trips."""
		problems = check_header(header_of('"NOPE";100;99;"Unsinn";1'))

		self.assertGreaterEqual(len(problems), 3)


class TestValues(unittest.TestCase):
	def test_an_amount_uses_a_comma_for_the_decimal_point(self):
		self.assertEqual(read_amount("1190,00"), 1190.0)
		self.assertEqual(read_amount("0,01"), 0.01)

	def test_a_thousands_separator_is_taken_out_rather_than_refused(self):
		"""DATEV does not write one, but files that went through a
		spreadsheet often do, and refusing the file helps nobody."""
		self.assertEqual(read_amount("1.190,00"), 1190.0)

	def test_something_that_is_not_an_amount_is_not_one(self):
		self.assertIsNone(read_amount("abc"))
		self.assertIsNone(read_amount(""))
		self.assertIsNone(read_amount(None))

	def test_soll_and_haben_are_the_only_directions(self):
		self.assertEqual(read_direction("S"), "S")
		self.assertEqual(read_direction("h"), "H")
		self.assertIsNone(read_direction("X"))
		self.assertIsNone(read_direction(""))

	def test_a_header_date_is_year_month_day(self):
		self.assertEqual(read_datev_date("20260630"), date(2026, 6, 30))
		self.assertIsNone(read_datev_date("2026063"))
		self.assertIsNone(read_datev_date("20260631"))

	def test_a_booking_date_of_four_digits_takes_its_year_from_the_fiscal_year(self):
		self.assertEqual(read_booking_date("1506", date(2026, 1, 1)), date(2026, 6, 15))

	def test_a_booking_date_before_the_start_of_the_year_belongs_to_the_next_one(self):
		"""That is how a fiscal year running July to June works, and getting
		it wrong misfiles half the file by twelve months."""
		self.assertEqual(read_booking_date("1503", date(2026, 7, 1)), date(2027, 3, 15))
		self.assertEqual(read_booking_date("1508", date(2026, 7, 1)), date(2026, 8, 15))

	def test_a_booking_date_can_also_carry_its_own_year(self):
		self.assertEqual(read_booking_date("15062026", None), date(2026, 6, 15))

	def test_a_booking_date_without_a_fiscal_year_has_no_year_to_take(self):
		self.assertIsNone(read_booking_date("1506", None))

	def test_something_that_is_not_a_booking_date_is_not_one(self):
		self.assertIsNone(read_booking_date("3202", date(2026, 1, 1)))
		self.assertIsNone(read_booking_date("laufend", date(2026, 1, 1)))


class TestRows(unittest.TestCase):
	def file(self, *rows: str) -> list[list[str]]:
		return read_lines("\r\n".join([HEADER, HEADINGS, *rows]))

	def test_rows_are_read_against_the_headings_in_the_file(self):
		"""DATEV moves columns between format versions, and the file says
		where they are."""
		rows = rows_of(self.file('1190,00;"S";"4980";"1200";"9";1506;"RE-1";"Buerobedarf"'))
		_line, row = rows[0]

		self.assertEqual(row["Konto"], "4980")
		self.assertEqual(row["Gegenkonto (ohne BU-Schlüssel)"], "1200")
		self.assertEqual(row["Buchungstext"], "Buerobedarf")

	def test_a_row_carries_the_line_it_came_from(self):
		rows = rows_of(
			self.file('1,00;"S";"4980";"1200";"";1506;"";""', '2,00;"S";"4980";"1200";"";1506;"";""')
		)

		self.assertEqual([line for line, _row in rows], [3, 4])

	def test_empty_lines_are_not_rows(self):
		self.assertEqual(rows_of(self.file(";;;;;;;", "")), [])

	def test_a_file_with_no_data_has_no_rows(self):
		self.assertEqual(rows_of(read_lines(HEADER)), [])
		self.assertEqual(rows_of([]), [])

	def test_a_semicolon_inside_a_booking_text_does_not_split_the_row(self):
		rows = rows_of(self.file('1,00;"S";"4980";"1200";"";1506;"";"Miete; Nebenkosten"'))
		_line, row = rows[0]

		self.assertEqual(row["Buchungstext"], "Miete; Nebenkosten")


class TestEncoding(unittest.TestCase):
	def test_windows_ansi_is_what_datev_writes(self):
		self.assertEqual(decode("Bürobedarf".encode("cp1252")), "Bürobedarf")

	def test_a_file_that_came_back_as_utf_8_is_read_as_utf_8(self):
		"""Guessing wrongly turns every umlaut into rubbish."""
		self.assertEqual(decode("Bürobedarf".encode()), "Bürobedarf")

	def test_a_file_with_a_byte_order_mark_loses_it(self):
		self.assertEqual(decode("Konto".encode("utf-8-sig")), "Konto")


class TestCategories(unittest.TestCase):
	def test_the_categories_this_reads_are_named(self):
		self.assertEqual(header_of(HEADER).category_name, "Buchungsstapel")
		self.assertEqual(
			header_of('"EXTF";700;20;"Kontenbeschriftungen";2').category_name, "Kontenbeschriftungen"
		)
		self.assertEqual(ACCOUNT_NAMES, "20")
