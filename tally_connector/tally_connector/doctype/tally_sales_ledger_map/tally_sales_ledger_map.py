# Copyright (c) 2026, GirmanTech and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt

from tally_connector.tally_connector.sync.mapping import RATE_PRECISION, ledger_group_chain, make_unique_key
from tally_connector.tally_connector.sync.sales_split import sales_group


class TallySalesLedgerMap(Document):
	def validate(self):
		self.tally_company = (self.tally_company or "").strip()
		self.tally_ledger_name = (self.tally_ledger_name or "").strip()
		self.gst_rate = flt(self.gst_rate, RATE_PRECISION)
		if self.gst_rate < 0:
			frappe.throw(_("GST Rate cannot be below zero."))
		self.unique_key = make_unique_key(
			self.tally_company, self.account or "", f"{self.gst_rate:g}", self.supply
		)
		twin = frappe.db.get_value(
			self.doctype, {"unique_key": self.unique_key, "name": ["!=", self.name]}, "tally_ledger_name"
		)
		if twin:
			frappe.throw(
				_("{0}% {1} already has a row for {2}: '{3}'.").format(
					f"{self.gst_rate:g}", self.supply, self.tally_company, twin
				)
			)
		if not frappe.db.exists(
			"Tally Ledger",
			{"tally_company": self.tally_company, "ledger_name": self.tally_ledger_name, "is_present": 1},
		):
			frappe.throw(
				_(
					"Tally ledger '{0}' is not in the mirror for {1}. Check the spelling, or run Discover Ledgers."
				).format(self.tally_ledger_name, self.tally_company)
			)
		group = sales_group()
		chain = ledger_group_chain(self.tally_company, self.tally_ledger_name) or []
		if group not in chain:
			frappe.throw(
				_("Tally ledger '{0}' is under {1}, not under {2}.").format(
					self.tally_ledger_name, chain[0] if chain else "?", group
				)
			)
