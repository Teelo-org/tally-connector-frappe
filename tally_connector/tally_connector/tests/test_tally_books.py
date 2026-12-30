# Copyright (c) 2026, GirmanTech and contributors
# For license information, please see license.txt

"""Reading a Tally company's ledgers, open bills and stock items into one Excel file."""

from __future__ import annotations

import io
from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from openpyxl import load_workbook

from tally_connector.tally_connector import api
from tally_connector.tally_connector import xml_builder as X
from tally_connector.tally_connector.sync import tally_books as TB
from tally_connector.tally_connector.tests.test_balance_compare import BILLS_XML


def _reply(body: str) -> str:
	return (
		"<ENVELOPE><HEADER><VERSION>1</VERSION><STATUS>1</STATUS></HEADER><BODY><DESC><CMPINFO>"
		"<LEDGER>9</LEDGER><STOCKITEM>9</STOCKITEM></CMPINFO></DESC><DATA><COLLECTION>"
		f"{body}</COLLECTION></DATA></BODY></ENVELOPE>"
	)


COUNTERS = _reply('<COMPANY NAME="Test Co"><ALTVCHID TYPE="Number">5</ALTVCHID></COMPANY>')
LEDGERS = _reply(
	'<LEDGER NAME="Acme"><PARENT>Sundry Debtors</PARENT><PARTYGSTIN>08abcde1234f1z5</PARTYGSTIN>'
	"<ISBILLWISEON>Yes</ISBILLWISEON><CLOSINGBALANCE>-1180.00</CLOSINGBALANCE></LEDGER>"
	'<LEDGER NAME="=Cash"><PARENT>Cash-in-Hand</PARENT><CLOSINGBALANCE></CLOSINGBALANCE></LEDGER>'
)
ITEMS = _reply(
	'<STOCKITEM NAME="Panel 550"><PARENT>Modules</PARENT><BASEUNITS>Nos</BASEUNITS>'
	"<CLOSINGBALANCE> 12 Nos</CLOSINGBALANCE><CLOSINGVALUE>-60000.00</CLOSINGVALUE></STOCKITEM>"
)


class Client:
	def __init__(self, **replies):
		self.replies = {
			"counters": COUNTERS,
			"ERPNextLedgerSnapshot": LEDGERS,
			"ERPNextOpenBills": BILLS_XML,
			"ERPNextStockItems": ITEMS,
			**replies,
		}
		self.sent = []

	def post_xml(self, xml):
		self.sent.append(xml)
		key = next((k for k in self.replies if k in xml), "counters")
		raw = self.replies[key]
		return SimpleNamespace(ok=raw is not None, raw=raw, error="" if raw is not None else "timed out")


class TestTallyBooks(IntegrationTestCase):
	def _run(self, client, company="Test Co"):
		settings = frappe._dict(
			enabled=0, tally_company="", tally_companies=[frappe._dict(tally_company="Test Co", enabled=0)]
		)
		with (
			patch.object(TB, "get_settings", return_value=settings),
			patch.object(TB.TallyClient, "from_settings", return_value=client),
		):
			return TB.workbook(company, "2026-12-31")

	def test_reads_everything_with_the_connector_switched_off(self):
		client = Client()
		filename, content = self._run(client)
		self.assertEqual(filename, "tally-books-test-co-2026-12-31.xlsx")
		book = load_workbook(io.BytesIO(content))
		self.assertEqual(book.sheetnames, ["About", "Ledgers", "Open bills", "Stock items"])
		rows = list(book["Ledgers"].iter_rows(values_only=True))
		self.assertEqual(rows[0], TB.LEDGER_COLUMNS)
		self.assertEqual(rows[1][:3], ("Acme", "Sundry Debtors", "08ABCDE1234F1Z5"))
		self.assertEqual(rows[1][5], 1180)
		self.assertEqual(book["Ledgers"]["A3"].data_type, "s", "a name is never a formula")
		bill = next(book["Open bills"].iter_rows(min_row=2, values_only=True))
		self.assertEqual((bill[0], bill[1], bill[3], bill[6]), ("Initech", "SUP-77", -500, "No"))
		item = next(book["Stock items"].iter_rows(min_row=2, values_only=True))
		self.assertEqual(item[:5], ("Panel 550", "Modules", "Nos", "12 Nos", 60000))

	def test_only_exports_are_sent(self):
		client = Client()
		self._run(client)
		self.assertEqual(len(client.sent), 4)
		for xml in client.sent:
			self.assertIn("<TALLYREQUEST>Export</TALLYREQUEST>", xml)
			self.assertNotIn("Import", xml)
		xml = X.build_stock_items_collection_xml("A & B", "2026-12-31")
		self.assertIn("<SVCURRENTCOMPANY>A &amp; B</SVCURRENTCOMPANY>", xml)
		self.assertIn('<SVTODATE TYPE="Date">20261231</SVTODATE>', xml)

	def test_a_company_not_loaded_is_never_asked_for(self):
		client = Client(counters=COUNTERS.replace("Test Co", "Other Co"))
		with self.assertRaisesRegex(frappe.ValidationError, "is not loaded in Tally"):
			self._run(client)
		self.assertEqual(len(client.sent), 1)

	def test_a_company_not_in_settings_is_refused_before_tally(self):
		client = Client()
		with self.assertRaises(frappe.ValidationError):
			self._run(client, company="Someone Else")
		self.assertEqual(client.sent, [])

	def test_a_part_that_fails_gives_no_file(self):
		with self.assertRaisesRegex(frappe.ValidationError, "stock items"):
			self._run(Client(ERPNextStockItems=None))
		with self.assertRaises(frappe.ValidationError):
			self._run(Client(ERPNextLedgerSnapshot=_reply("")))

	def test_a_user_without_settings_access_cannot_download(self):
		with self.set_user("Guest"), self.assertRaises(frappe.PermissionError):
			api.download_tally_books("Test Co")
