# Copyright (c) 2026, GirmanTech and contributors
# For license information, please see license.txt

"""
Payment Entries pushed from ERPNext, for sites where payments are entered in ERPNext: a Pay is a
Payment voucher (Dr party, Cr bank), a Receive is a Receipt (Dr bank, Cr party), and invoices the
entry is allocated to become Agst Ref bills on the party line, with any rest On Account.
"""

import unittest

from tally_connector.tally_connector.voucher_renderer import render_import
from tally_connector.tally_connector.xml_builder import payment_voucher


def voucher(**kw):
	args = dict(
		date="2026-12-02",
		party_ledger="Customer A",
		cash_ledger="HDFC Bank",
		amount=1180.0,
		narration="ACC-PAY-0001",
		remote_id="r1",
	)
	args.update(kw)
	return payment_voucher(**args)


class TestPaymentPush(unittest.TestCase):
	def test_a_pay_debits_the_party_as_before(self):
		v = voucher()
		party, bank = v.ledger_lines
		self.assertEqual((party.amount, bank.amount), (1180.0, -1180.0))
		self.assertEqual(party.bills, ())

	def test_a_receive_credits_the_party(self):
		v = voucher(receive=True, voucher_type="Receipt")
		party, bank = v.ledger_lines
		self.assertTrue(party.is_party)
		self.assertEqual((party.amount, bank.amount), (-1180.0, 1180.0))
		self.assertEqual(v.voucher_type, "Receipt")

	def test_allocated_invoices_become_bills_on_the_party_side(self):
		v = voucher(
			receive=True,
			voucher_type="Receipt",
			bills=[
				{"name": "SINV-26-00002", "amount": 1000.0, "bill_type": "Agst Ref"},
				{"name": "ACC-PAY-0001", "amount": 180.0, "bill_type": "On Account"},
			],
		)
		bills = v.ledger_lines[0].bills
		self.assertEqual([(b.name, b.amount, b.bill_type) for b in bills], [
			("SINV-26-00002", -1000.0, "Agst Ref"),
			("ACC-PAY-0001", -180.0, "On Account"),
		])
		xml = render_import(v, "Teelo")
		self.assertIn("<VOUCHERTYPENAME>Receipt</VOUCHERTYPENAME>", xml)
		self.assertIn("<BILLTYPE>Agst Ref</BILLTYPE>", xml)
		# A credit is a positive AMOUNT in Tally.
		self.assertIn("<AMOUNT>1000.00</AMOUNT>", xml)


if __name__ == "__main__":
	unittest.main()
