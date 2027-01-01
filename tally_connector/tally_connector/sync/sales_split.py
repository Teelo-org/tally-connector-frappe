# Copyright (c) 2026, GirmanTech and contributors
# For license information, please see license.txt

"""
Sales ledgers by GST rate and by Local or Central supply.

Some accountants keep one sales ledger per GST rate and side ("SALES @ 18% LOCAL", "SALE @ 5% CENTRAL")
where ERPNext has one income account. Opt-in per Tally company (Split Sales by GST on its row in Tally
Settings > Companies); while it is off nothing here runs and a line goes to its income account's ledger.

Once it is on, every line needs a Tally Sales Ledger Map row and a gap is refused: falling back to the
general sales ledger would put the sale in the wrong place without anybody noticing.

Both facts come from what India Compliance stored on the submitted document, so nobody enters anything
more, and a Credit Note, which copies them from its invoice, lands on the same ledgers.
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import cint, flt

from tally_connector.tally_connector.sync.mapping import RATE_PRECISION
from tally_connector.tally_connector.sync.outbox import MappingError

SPLIT_MAP_DOCTYPE = "Tally Sales Ledger Map"
LOCAL, CENTRAL = "Local", "Central"
SALES_GROUP = "Sales Accounts"


def sales_group(settings=None) -> str:
	"""The Tally group sales ledgers are kept under."""
	parent = (
		settings.get("tally_sales_parent")
		if settings
		else frappe.db.get_single_value("Tally Settings", "tally_sales_parent")
	)
	return (parent or "").strip() or SALES_GROUP


def is_split(tally_company: str) -> bool:
	return bool(
		cint(
			frappe.db.get_value(
				"Tally Company Map",
				{"parent": "Tally Settings", "tally_company": tally_company},
				"split_sales_by_gst",
			)
		)
	)


def records_gst_rates() -> bool:
	"""The rates on a line are India Compliance's fields."""
	return frappe.get_meta("Sales Invoice Item").has_field("igst_rate")


def line_gst(si, row) -> tuple[float, str]:
	"""
	(full GST rate, Local or Central) of an invoice line. The tax charged decides: IGST is Central, CGST
	and SGST are Local. Only a line with no GST is decided by the place of supply, as India Compliance does.
	"""
	igst = flt(row.get("igst_rate"))
	rate = flt(igst + flt(row.get("cgst_rate")) + flt(row.get("sgst_rate")), RATE_PRECISION)
	if rate:
		return rate, CENTRAL if igst else LOCAL
	if si.get("gst_category") == "SEZ":
		return rate, CENTRAL
	to_state, from_state = (si.get("place_of_supply") or "")[:2], (si.get("company_gstin") or "")[:2]
	return rate, CENTRAL if to_state and to_state != from_state else LOCAL


def resolve_split_ledgers(si, tally_company: str) -> dict[str, tuple[str, str]]:
	"""{line name: (what it was mapped from, Tally ledger)}, or a MappingError naming every missing row."""
	if not records_gst_rates():
		raise MappingError(
			_("Split Sales by GST needs the India Compliance app, which records each line's GST rate.")
		)
	ledgers = {
		(row.account or "", flt(row.gst_rate, RATE_PRECISION), row.supply): row.tally_ledger_name
		for row in frappe.get_all(
			SPLIT_MAP_DOCTYPE,
			filters={"tally_company": tally_company},
			fields=["account", "gst_rate", "supply", "tally_ledger_name"],
		)
	}
	found, missing = {}, {}
	for row in si.items:
		rate, supply = line_gst(si, row)
		ledger = ledgers.get((row.income_account, rate, supply)) or ledgers.get(("", rate, supply))
		label = f"{rate:g}% {supply}"
		if ledger:
			found[row.name] = (f"{row.income_account}, {label}", ledger)
		else:
			missing.setdefault(label, []).append(str(row.idx))
	if missing:
		raise MappingError(
			_(
				"{0} splits sales by GST, but Tally Sales Ledger Map has no ledger for: {1}. Add the row, then retry."
			).format(
				tally_company,
				"; ".join(_("{0} (row {1})").format(k, ", ".join(v)) for k, v in missing.items()),
			)
		)
	return found
