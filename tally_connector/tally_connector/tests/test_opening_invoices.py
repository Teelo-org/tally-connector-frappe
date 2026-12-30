# Copyright (c) 2026, GirmanTech and contributors
# For license information, please see license.txt

"""
Opening invoices (unpaid when the site went live) are in Tally's opening balances already: they are
never posted, and a payment or a return against one uses the bill name Tally holds for it.
"""

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from tally_connector.tally_connector.sync import documents, purchase_invoice, sales_invoice
from tally_connector.tally_connector.sync.outbox import MappingError
from tally_connector.tally_connector.sync.payment_entry import bill_allocations

MODULES = {"Sales Invoice": sales_invoice, "Purchase Invoice": purchase_invoice}


class TestOpeningInvoices(IntegrationTestCase):
	def original_bill(self, doctype, is_opening="Yes", bill_ref="", log=""):
		module = MODULES[doctype]
		row = frappe._dict(is_opening=is_opening, tally_bill_ref=bill_ref)
		with (
			patch.object(module, "find_log", return_value=log),
			patch.object(
				frappe.db,
				"get_value",
				side_effect=lambda dt, *a, **k: ("Failed", "{}") if dt == "Tally Sync Log" else row,
			),
		):
			return module._original_bill("INV-1")

	def test_the_bill_name_in_tally_is_used(self):
		for doctype in MODULES:
			with self.subTest(doctype):
				self.assertEqual(self.original_bill(doctype, bill_ref=" OLD/26/7 "), ("OLD/26/7", []))

	def test_a_failed_push_from_before_does_not_hold_the_payment(self):
		for doctype in MODULES:
			with self.subTest(doctype):
				self.assertEqual(
					self.original_bill(doctype, bill_ref="OLD/26/7", log="TSL-1"), ("OLD/26/7", [])
				)

	def test_a_blank_bill_name_is_refused(self):
		for doctype in MODULES:
			with self.subTest(doctype), self.assertRaisesRegex(MappingError, "Tally Bill Reference"):
				self.original_bill(doctype)

	def test_any_other_invoice_missing_from_tally_is_still_refused(self):
		for doctype in MODULES:
			with self.subTest(doctype), self.assertRaisesRegex(MappingError, "is not in Tally"):
				self.original_bill(doctype, is_opening="No", bill_ref="IGNORED")

	def test_a_payment_is_set_against_the_old_bill(self):
		pe = frappe._dict(
			name="PAY-1",
			references=[
				frappe._dict(
					reference_doctype="Sales Invoice", reference_name="INV-1", allocated_amount=1000.0
				)
			],
		)
		with patch.object(sales_invoice, "_original_bill", return_value=("OLD/26/7", [])):
			bills, waits = bill_allocations(pe, 1180.0)
		self.assertEqual(
			[(b["name"], b["amount"], b["bill_type"]) for b in bills],
			[("OLD/26/7", 1000.0, "Agst Ref"), ("PAY-1", 180.0, "On Account")],
		)
		self.assertEqual(waits, [])

	def submit(self, doctype, is_opening):
		doc = frappe._dict(doctype=doctype, name="INV-1", is_opening=is_opening)
		with (
			patch.object(documents, "is_rule_enabled", return_value=True),
			patch.object(documents, "set_source_fields") as status,
			patch.object(documents, "_enqueue_job") as job,
		):
			documents.on_submit(doc)
		return status.called, job.called

	def test_submitting_one_queues_nothing(self):
		for doctype in MODULES:
			with self.subTest(doctype):
				self.assertEqual(self.submit(doctype, "Yes"), (False, False))
				self.assertEqual(self.submit(doctype, "No"), (True, True))

	def sync(self, doctype, trigger):
		doc = frappe._dict(doctype=doctype, name="INV-1", docstatus=1, is_opening="Yes")
		with (
			patch.object(frappe, "get_doc", return_value=doc),
			patch.object(documents, "get_settings", return_value=frappe._dict(enabled=1)),
			patch.object(documents, "get_or_create_log") as log,
		):
			result = documents._sync_document(doctype, "INV-1", trigger)
		self.assertFalse(log.called)
		return result

	def test_sync_to_tally_by_hand_is_refused_with_the_reason(self):
		for doctype in MODULES:
			with self.subTest(doctype):
				self.assertTrue(self.sync(doctype, "submit")["skipped"])
				with self.assertRaisesRegex(frappe.ValidationError, "opening invoice"):
					self.sync(doctype, "manual")

	def test_both_invoices_have_the_field(self):
		for doctype in MODULES:
			with self.subTest(doctype):
				field = frappe.get_meta(doctype).get_field("tally_bill_ref")
				self.assertTrue(field and field.allow_on_submit)
