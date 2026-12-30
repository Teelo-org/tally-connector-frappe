# Copyright (c) 2026, GirmanTech and contributors
# For license information, please see license.txt

"""
A Tally company's ledgers, open bills and stock items in one Excel file, to match a client's records against
before they are loaded into ERPNext.

Only exports are sent to Tally and nothing is saved in ERPNext. It does not need the connector to be enabled, so
the books can be read while posting is off. Amounts are debit positive: a customer who owes us is positive.
"""

from __future__ import annotations

import io

import frappe
from frappe import _
from frappe.utils import getdate, now_datetime, nowdate

from tally_connector.tally_connector.sync.company_check import company_counter
from tally_connector.tally_connector.sync.outbox import get_settings
from tally_connector.tally_connector.tally_client import TallyClient
from tally_connector.tally_connector.xml_builder import (
	build_ledger_snapshot_xml,
	build_open_bills_xml,
	build_stock_items_collection_xml,
)
from tally_connector.tally_connector.xml_reader import (
	inspect_response,
	parse_bills,
	parse_ledgers,
	parse_party_balances,
	parse_stock_items,
)

LEDGER_COLUMNS = (
	"Ledger",
	"Group",
	"GSTIN",
	"State",
	"GST registration type",
	"Closing balance (Dr +)",
	"Currency",
	"Balance in currency",
	"Bill-wise",
	"Aliases",
	"Tax type",
	"Tax rate",
	"GUID",
)
BILL_COLUMNS = (
	"Ledger",
	"Bill",
	"Bill date",
	"Pending (Dr +)",
	"Currency",
	"Pending in currency",
	"Advance",
)
ITEM_COLUMNS = ("Stock item", "Stock group", "Unit", "Closing quantity", "Closing value (Dr +)", "GUID")


def known_companies() -> list[str]:
	"""Every Tally company named in Tally Settings, also the rows not enabled yet."""
	settings = get_settings()
	if not settings:
		return []
	names = [row.tally_company for row in settings.get("tally_companies") or []]
	names.append(settings.tally_company)
	return list(dict.fromkeys(name.strip() for name in names if (name or "").strip()))


def read_books(tally_company: str, as_on=None) -> dict[str, tuple[tuple[str, ...], list[tuple]]]:
	"""Sheet name -> (columns, rows). Throws when any part could not be read: a short list would mislead."""
	if tally_company not in known_companies():
		frappe.throw(_("{0} is not a Tally company in Tally Settings.").format(tally_company))
	as_on = getdate(as_on or nowdate())
	client = TallyClient.from_settings(get_settings())
	# A request naming a company Tally has not loaded hangs Tally; ask first.
	_counter, error = company_counter(client, tally_company)
	if error:
		frappe.throw(error, title=_("Tally did not answer"))

	raw = _export(client, build_ledger_snapshot_xml(tally_company, as_on), _("ledgers"))
	balances = {rec.name: rec for rec in parse_party_balances(raw)}
	ledgers = parse_ledgers(raw)
	if not ledgers:
		# Tally always has at least Cash and Profit & Loss A/c.
		frappe.throw(_("Tally listed no ledgers for {0}.").format(tally_company))
	bills = parse_bills(_export(client, build_open_bills_xml(tally_company, as_on), _("open bills")))
	items = parse_stock_items(
		_export(client, build_stock_items_collection_xml(tally_company, as_on), _("stock items"))
	)
	return {
		"Ledgers": (LEDGER_COLUMNS, [_ledger_row(rec, balances[rec.name]) for rec in ledgers]),
		"Open bills": (
			BILL_COLUMNS,
			[
				(
					b.ledger,
					b.name,
					getdate(b.bill_date) if b.bill_date else None,
					b.balance,
					b.currency,
					b.foreign or None,
					"Yes" if b.is_advance else "No",
				)
				for b in bills
			],
		),
		"Stock items": (
			ITEM_COLUMNS,
			[(i.name, i.parent, i.base_unit, i.closing_quantity, i.closing_value, i.guid) for i in items],
		),
	}


def workbook(tally_company: str, as_on=None) -> tuple[str, bytes]:
	from openpyxl import Workbook

	as_on = getdate(as_on or nowdate())
	books = read_books(tally_company, as_on)
	book = Workbook()
	about = book.active
	about.title = "About"
	summary = [
		("Tally company", tally_company),
		("As on", as_on),
		("Read at", now_datetime().replace(microsecond=0)),
		*((title, len(rows)) for title, (_columns, rows) in books.items()),
	]
	_write(about, summary)
	for title, (columns, rows) in books.items():
		sheet = book.create_sheet(title)
		sheet.freeze_panes = "A2"
		_write(sheet, [columns, *rows])
	out = io.BytesIO()
	book.save(out)
	return f"tally-books-{frappe.scrub(tally_company).replace('_', '-')}-{as_on}.xlsx", out.getvalue()


def _export(client, xml: str, what: str) -> str:
	result = client.post_xml(xml)
	error = result.error or _("no answer")
	if result.ok:
		error, _notes = inspect_response(result.raw or "")
	if error:
		frappe.throw(
			_("Could not read {0} from Tally: {1}").format(what, error), title=_("Tally did not answer")
		)
	return result.raw or ""


def _ledger_row(rec, balance) -> tuple:
	return (
		rec.name,
		rec.parent,
		rec.gstin,
		rec.state,
		rec.registration_type,
		balance.balance,
		balance.currency,
		balance.foreign or None,
		"Yes" if rec.is_billwise else "No",
		"\n".join(rec.aliases),
		rec.tax_type,
		rec.tax_rate or None,
		rec.guid,
	)


def _write(sheet, rows) -> None:
	"""Text stays text: a name that starts with "=" must not become a formula."""
	from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

	for number, values in enumerate(rows, 1):
		for column, value in enumerate(values, 1):
			cell = sheet.cell(number, column)
			if isinstance(value, str):
				cell.value = ILLEGAL_CHARACTERS_RE.sub("", value)
				cell.data_type = "s"
			else:
				cell.value = value
