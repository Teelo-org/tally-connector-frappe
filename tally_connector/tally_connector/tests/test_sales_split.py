# Copyright (c) 2026, GirmanTech and contributors
# For license information, please see license.txt

"""Split Sales by GST: each line to the sales ledger of its GST rate and Local or Central supply."""

from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from tally_connector.tally_connector.sync import sales_invoice as SI
from tally_connector.tally_connector.sync import sales_split
from tally_connector.tally_connector.sync.outbox import MappingError
from tally_connector.tally_connector.sync.sales_split import (
	CENTRAL,
	LOCAL,
	SPLIT_MAP_DOCTYPE,
	is_split,
	line_gst,
	resolve_split_ledgers,
)
from tally_connector.tally_connector.tests.test_sales_invoice import PayloadCase, row, tax

CO = "Split Test Tally Co"
LEDGERS = {
	(5, LOCAL): "SALE @ 5% LOCAL",
	(5, CENTRAL): "SALE @ 5% CENTRAL",
	(18, LOCAL): "SALES @ 18% LOCAL",
	(18, CENTRAL): "SALES @ 18% CENTRAL",
}


def mirror(name, group="Sales Accounts"):
	frappe.get_doc(
		{
			"doctype": "Tally Ledger",
			"tally_company": CO,
			"ledger_name": name,
			"unique_key": f"{CO}::{name}",
			"parent_group": group,
			"is_present": 1,
		}
	).insert(ignore_permissions=True)


def split_row(rate, supply, ledger, account=None, company=CO):
	return frappe.get_doc(
		{
			"doctype": SPLIT_MAP_DOCTYPE,
			"tally_company": company,
			"gst_rate": rate,
			"supply": supply,
			"tally_ledger_name": ledger,
			"account": account,
		}
	).insert(ignore_permissions=True, ignore_links=True)


def line(name="R1", idx=1, cgst=0.0, igst=0.0, account="Income"):
	return frappe._dict(
		name=name, idx=idx, income_account=account, cgst_rate=cgst, sgst_rate=cgst, igst_rate=igst
	)


def sale(*items, **fields):
	si = SimpleNamespace(items=items, company_gstin="30AAAAA0000A1Z5", **fields)
	si.get = lambda field, default=None: getattr(si, field, default)
	return si


class TestLineGst(IntegrationTestCase):
	def test_the_tax_charged_decides(self):
		si = sale(place_of_supply="30-Goa")
		self.assertEqual(line_gst(si, line(cgst=9)), (18.0, LOCAL))
		self.assertEqual(line_gst(si, line(cgst=2.5)), (5.0, LOCAL))
		self.assertEqual(line_gst(si, line(igst=18)), (18.0, CENTRAL))

	def test_a_line_with_no_gst_goes_by_place_of_supply(self):
		for fields, supply in (
			({"place_of_supply": "30-Goa"}, LOCAL),
			({"place_of_supply": "27-Maharashtra"}, CENTRAL),
			({"place_of_supply": "96-Other Countries"}, CENTRAL),
			({"place_of_supply": "30-Goa", "gst_category": "SEZ"}, CENTRAL),
			({}, LOCAL),
		):
			with self.subTest(fields):
				self.assertEqual(line_gst(sale(**fields), line()), (0.0, supply))


class SplitCase(IntegrationTestCase):
	def setUp(self):
		self.addCleanup(frappe.db.rollback)
		for ledger in LEDGERS.values():
			mirror(ledger)
		# These tests run without India Compliance too.
		patcher = patch.object(sales_split, "records_gst_rates", return_value=True)
		self.records_gst_rates = patcher.start()
		self.addCleanup(patcher.stop)

	def add_rows(self):
		for (rate, supply), ledger in LEDGERS.items():
			split_row(rate, supply, ledger)


class TestResolve(SplitCase):
	def test_each_line_to_its_own_ledger(self):
		self.add_rows()
		found = resolve_split_ledgers(sale(line("A", cgst=9), line("B", cgst=2.5)), CO)
		self.assertEqual(
			{k: v[1] for k, v in found.items()}, {"A": "SALES @ 18% LOCAL", "B": "SALE @ 5% LOCAL"}
		)
		found = resolve_split_ledgers(sale(line("A", igst=18), line("B", igst=5)), CO)
		self.assertEqual(
			{k: v[1] for k, v in found.items()}, {"A": "SALES @ 18% CENTRAL", "B": "SALE @ 5% CENTRAL"}
		)

	def test_every_gap_is_named_and_nothing_falls_back(self):
		self.add_rows()
		si = sale(line("A", 1, cgst=9), line("B", 2, cgst=6), line("C", 3), place_of_supply="30-Goa")
		with self.assertRaisesRegex(MappingError, r"12% Local \(row 2\); 0% Local \(row 3\)"):
			resolve_split_ledgers(si, CO)

	def test_another_companys_rows_do_not_count(self):
		self.add_rows()
		with self.assertRaisesRegex(MappingError, "18% Local"):
			resolve_split_ledgers(sale(line(cgst=9)), "Another Tally Co")

	def test_a_row_for_the_account_goes_first(self):
		self.add_rows()
		account = "Installation Income - X"
		mirror("Installation Income")
		split_row(18, LOCAL, "Installation Income", account=account)
		found = resolve_split_ledgers(sale(line("A", cgst=9, account=account), line("B", cgst=9)), CO)
		self.assertEqual((found["A"][1], found["B"][1]), ("Installation Income", "SALES @ 18% LOCAL"))

	def test_refused_without_india_compliance(self):
		self.records_gst_rates.return_value = False
		with self.assertRaisesRegex(MappingError, "India Compliance"):
			resolve_split_ledgers(sale(line(cgst=9)), CO)


class TestMapRow(SplitCase):
	def test_refusals(self):
		mirror("Freight", "Indirect Expenses")
		split_row(18, LOCAL, "SALES @ 18% LOCAL")
		for args, message in (
			((18, LOCAL, "SALE @ 5% LOCAL"), "already has a row"),
			((18, CENTRAL, "Sales @ 18 typo"), "not in the mirror"),
			((18, CENTRAL, "Freight"), "under Indirect Expenses"),
			((-1, CENTRAL, "SALE @ 5% LOCAL"), "below zero"),
		):
			with self.subTest(args), self.assertRaisesRegex(frappe.ValidationError, message):
				split_row(*args)

	def test_a_zero_rate_is_allowed(self):
		self.assertEqual(split_row(0, LOCAL, "SALE @ 5% LOCAL").gst_rate, 0)


class TestSwitch(IntegrationTestCase):
	def test_off_unless_ticked_for_that_company(self):
		self.addCleanup(frappe.db.rollback)
		frappe.db.delete("Tally Company Map")
		for name, ticked in ((CO, 1), ("Plain Co", 0)):
			frappe.get_doc(
				{
					"doctype": "Tally Company Map",
					"parent": "Tally Settings",
					"parenttype": "Tally Settings",
					"parentfield": "tally_companies",
					"tally_company": name,
					"split_sales_by_gst": ticked,
				}
			).db_insert()
		self.assertEqual([is_split(c) for c in (CO, "Plain Co", "Unknown Co")], [True, False, False])


class TestPayloadSplit(PayloadCase):
	def split_build(self, **kw):
		found = {"R1": ("Income, 18% Local", "S18 L"), "R2": ("Income, 5% Local", "S5 L")}
		with (
			patch.object(SI, "is_split", return_value=True),
			patch.object(SI, "resolve_split_ledgers", return_value=found),
		):
			return self.build(**kw)

	def test_one_invoice_posts_to_several_ledgers_and_still_balances(self):
		rows = [row("R1", "A", 2.0, 1000.0), row("R2", "B", 1.0, 400.0)]
		payload = self.split_build(rows=rows, taxes=(tax(200.0),), total=1600.0)
		self.assertEqual(
			[(l["ledger"], l["amount"]) for l in payload["inventory_lines"]],
			[("S18 L", 1000.0), ("S5 L", 400.0)],
		)
		self.sales_ledgers.assert_called_once_with(
			{"Income, 18% Local": "S18 L", "Income, 5% Local": "S5 L"}, "T", "Sales Accounts"
		)

	def test_service_lines_are_split_too(self):
		rows = [row("R1", "A", 2.0, 1000.0), row("R2", "B", 1.0, 400.0)]
		payload = self.split_build(rows=rows, taxes=(tax(200.0),), total=1600.0, stock=0)
		self.assertEqual(
			{l["ledger"]: l["amount"] for l in payload["ledger_lines"]},
			{"S18 L": 1000.0, "S5 L": 400.0, "Output CGST": 200.0},
		)

	def test_a_credit_note_reverses_the_same_ledger(self):
		payload = self.split_build(
			rows=[row("R2", "B", -1.0, -500.0)], taxes=[tax(-25.0)], total=-525.0, is_return=1
		)
		self.assertEqual([(l["ledger"], l["amount"]) for l in payload["inventory_lines"]], [("S5 L", -500.0)])
