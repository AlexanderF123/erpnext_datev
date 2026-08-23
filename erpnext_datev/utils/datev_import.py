# Copyright (c) 2026, ALYF GmbH and contributors
# For license information, please see license.txt

"""Reading a DATEV file, before anything is done with what is in it.

Until now the data only went one way. This is the way back: the closing and
correcting entries a practice books belong in the system the rest of the year
lives in, and a chart of accounts that was set up in the practice should not
have to be typed again.

A DATEV file is a header line followed by a heading line followed by the data.
The header is the part worth reading carefully. It says what kind of data
follows, which format version it is in, which year it belongs to and how long
the account numbers are -- and a file read under the wrong assumption about
any of those does not fail, it produces plausible wrong bookings. So the
header is checked before a single row is looked at.

Kept free of Frappe: what a DATEV file means is a question of the format, and
the answer should be checkable without a site behind it.
"""

import csv
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from io import StringIO
from typing import NamedTuple

# What DATEV writes into the first field. Files come from DATEV itself or from
# software that produces its format; both are readable.
BY_DATEV = "DTVF"
BY_OTHER = "EXTF"
KENNUNGEN = (BY_DATEV, BY_OTHER)

# The categories this can read, by their number in the header.
TRANSACTIONS = "21"
ACCOUNT_NAMES = "20"
DEBTORS_CREDITORS = "16"
CATEGORIES = {
	TRANSACTIONS: "Buchungsstapel",
	ACCOUNT_NAMES: "Kontenbeschriftungen",
	DEBTORS_CREDITORS: "Debitoren/Kreditoren",
}

# The oldest format version whose column order this understands. Older files
# exist and are readable by DATEV, but their columns sit elsewhere, and
# reading them as if they did not is exactly the failure worth preventing.
OLDEST_FORMAT = 700

DELIMITER = ";"
QUOTE = '"'
ENCODING = "cp1252"

DEBIT = "S"
CREDIT = "H"

CENT = Decimal("0.01")


class Header(NamedTuple):
	"""The first line of the file, read out."""

	kennung: str
	format_version: int
	category: str
	format_name: str
	format_detail: str
	consultant_number: str
	client_number: str
	fiscal_year_start: date | None
	account_length: int
	from_date: date | None
	to_date: date | None
	description: str
	locked: bool
	currency: str

	@property
	def category_name(self) -> str:
		return CATEGORIES.get(self.category, self.category)


class Problem(NamedTuple):
	"""Something about the file that a person has to decide about.

	Carries the line it was found on, because "an account is unknown" without
	a line number is a sentence that costs somebody an hour.
	"""

	line: int
	subject: str
	message: str


def decode(content: bytes) -> str:
	"""DATEV writes Windows ANSI, but not everything that reaches us did.

	UTF-8 is tried first even though it is the less likely one, because it is
	the only one of the two that can say no: Windows ANSI maps almost every
	byte to some character, so text that is really UTF-8 decodes as ANSI
	without complaint and turns every umlaut into two pieces of rubbish. The
	other way round, real ANSI simply fails the UTF-8 check and falls through.
	"""
	for encoding in ("utf-8-sig", "utf-8", ENCODING):
		try:
			return content.decode(encoding)
		except UnicodeDecodeError:
			continue

	return content.decode(ENCODING, errors="replace")


def read_lines(text: str) -> list[list[str]]:
	return list(csv.reader(StringIO(text), delimiter=DELIMITER, quotechar=QUOTE))


def parse_header(fields: list[str]) -> Header:
	"""Read the first line of the file.

	Anything missing from the end is read as empty rather than as an error:
	the header has grown over the years and a shorter one is an older file,
	not a broken one. What must be there is checked separately, so that the
	reading and the judging stay apart.
	"""

	def at(index: int) -> str:
		return fields[index].strip() if index < len(fields) else ""

	return Header(
		kennung=at(0),
		format_version=int(at(1)) if at(1).isdigit() else 0,
		category=at(2),
		format_name=at(3),
		format_detail=at(4),
		consultant_number=at(10),
		client_number=at(11),
		fiscal_year_start=read_datev_date(at(12)),
		account_length=int(at(13)) if at(13).isdigit() else 0,
		from_date=read_datev_date(at(14)),
		to_date=read_datev_date(at(15)),
		description=at(16),
		locked=at(20) == "1",
		currency=at(21),
	)


def check_header(header: Header) -> list[Problem]:
	"""Everything about the header that would make the rows unreadable.

	Reported all at once rather than at the first one found: whoever exported
	the file will fix them in one go, and a check that stops at the first
	problem makes that three round trips.
	"""
	problems = []

	if header.kennung not in KENNUNGEN:
		problems.append(Problem(1, "Kennung", f"{header.kennung or '(empty)'} is not a DATEV file marker."))

	if header.format_version and header.format_version < OLDEST_FORMAT:
		problems.append(
			Problem(
				1,
				"Format",
				f"Format version {header.format_version} is older than {OLDEST_FORMAT};"
				" its columns are in different places.",
			)
		)

	if header.category not in CATEGORIES:
		problems.append(
			Problem(1, "Datenkategorie", f"{header.category or '(empty)'} is not a category this reads.")
		)

	if header.category == TRANSACTIONS and not (header.from_date and header.to_date):
		problems.append(Problem(1, "Zeitraum", "A transaction batch has to say which period it covers."))

	if header.category == TRANSACTIONS and not header.fiscal_year_start:
		problems.append(
			Problem(
				1,
				"Wirtschaftsjahr",
				"Without the start of the fiscal year, a booking date of DDMM has no year.",
			)
		)

	return problems


def read_datev_date(text: str) -> date | None:
	"""A date as DATEV writes it in the header: YYYYMMDD."""
	digits = (text or "").strip()
	if len(digits) != 8 or not digits.isdigit():
		return None

	try:
		return date(int(digits[0:4]), int(digits[4:6]), int(digits[6:8]))
	except ValueError:
		return None


def read_booking_date(text: str, fiscal_year_start: date | None) -> date | None:
	"""A booking date as DATEV writes it in a row: DDMM, or DDMMYYYY.

	The short form carries no year, which is why the header has to say when
	the fiscal year starts. A day before that start belongs to the next
	calendar year -- that is how a fiscal year running July to June works, and
	getting it wrong misfiles half the file by twelve months.
	"""
	digits = (text or "").strip()
	if not digits.isdigit():
		return None

	if len(digits) == 8:
		try:
			return date(int(digits[4:8]), int(digits[2:4]), int(digits[0:2]))
		except ValueError:
			return None

	if len(digits) not in (3, 4) or not fiscal_year_start:
		return None

	digits = digits.zfill(4)
	day, month = int(digits[0:2]), int(digits[2:4])
	year = fiscal_year_start.year if month >= fiscal_year_start.month else fiscal_year_start.year + 1

	try:
		return date(year, month, day)
	except ValueError:
		return None


def read_amount(text: str) -> float | None:
	"""An amount as DATEV writes it: a comma for the decimal point.

	A thousands separator is taken out rather than refused. DATEV does not
	write one, but files that passed through a spreadsheet on the way often
	do, and refusing the whole file over a full stop helps nobody.
	"""
	cleaned = (text or "").strip().replace(".", "").replace(",", ".")
	if not cleaned:
		return None

	try:
		return float(Decimal(cleaned).quantize(CENT, rounding=ROUND_HALF_UP))
	except (InvalidOperation, ValueError):
		return None


def read_direction(text: str) -> str | None:
	"""Soll or Haben. Anything else is not a direction."""
	marker = (text or "").strip().upper()
	return marker if marker in (DEBIT, CREDIT) else None


def rows_of(lines: list[list[str]]) -> list[tuple[int, dict]]:
	"""The data rows, each with the line number it came from.

	The first line is the header and the second is the column headings; the
	headings are what the rows are read against, because DATEV moves columns
	between format versions and the file says where they are.
	"""
	if len(lines) < 2:
		return []

	headings = [heading.strip() for heading in lines[1]]
	rows = []
	for number, fields in enumerate(lines[2:], start=3):
		if not any(field.strip() for field in fields):
			continue

		rows.append((number, dict(zip(headings, fields, strict=False))))

	return rows
