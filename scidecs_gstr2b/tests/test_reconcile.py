# -*- coding: utf-8 -*-
import base64
import io
import zipfile

from lxml import etree

from odoo import Command, fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import new_test_user, tagged
from odoo.addons.account.tests.common import AccountTestInvoicingCommon

from ..models.compat import file_bytes
from .test_parser import OWN, doc, statement, supplier

V1 = "24ABCPM8965E1ZE"  # same state: CGST + SGST
V2 = "27DJMPM8965E1ZE"  # other state: IGST


# Odoo 17 takes the chart of accounts as an argument; later versions use a decorator.
MODERN = hasattr(AccountTestInvoicingCommon, "setup_country")


def in_india(method):
    return AccountTestInvoicingCommon.setup_country("in")(method) if MODERN else method


@tagged("post_install", "-at_install")
class TestReconcile(AccountTestInvoicingCommon):

    @classmethod
    @in_india
    def setUpClass(cls):
        super().setUpClass(**({} if MODERN else {"chart_template_ref": "in"}))
        india = cls.env.ref("base.in")
        cls.company = cls.company_data["company"]
        cls.company.write({"vat": OWN, "state_id": cls.env.ref("base.state_in_gj").id, "country_id": india.id})
        cls.v1, cls.v2 = cls.env["res.partner"].create([
            {"name": "Vendor One", "vat": V1, "country_id": india.id, "state_id": cls.env.ref("base.state_in_gj").id,
             "is_company": True, "email": "one@example.com"},
            {"name": "=Vendor <b>Two</b>", "vat": V2, "country_id": india.id,
             "state_id": cls.env.ref("base.state_in_mh").id, "is_company": True}])
        ref = cls.env["account.chart.template"].with_company(cls.company).ref
        cls.gst18, cls.igst18, cls.igst18_rc = ref("sgst_purchase_18"), ref("igst_purchase_18"), ref("igst_purchase_18_rc")
        cls.Return = cls.env["gstr2b.return"]

    def bill(self, partner, number, day, amount, tax, move_type="in_invoice", post=True, company=None):
        move = self.env["account.move"].with_company(company or self.company).create({
            "move_type": move_type, "partner_id": partner.id, "ref": number, "invoice_date": day, "date": day,
            "invoice_line_ids": [Command.create({
                "name": "Goods", "quantity": 1, "price_unit": amount, "tax_ids": [Command.set(tax.ids)]})]})
        if post:
            move.action_post()
        return move

    def load(self, content, name="2b.json", env=None, **vals):
        wizard = (env or self.env)["gstr2b.import"].create({"file": base64.b64encode(content).decode(), "filename": name, **vals})
        action = wizard.action_import()
        return self.Return.browse(action["res_id"]) if action.get("res_id") else self.Return.search([])

    def line(self, ret, number):
        found = ret.line_ids.filtered(lambda l: l.display_number == number)
        self.assertEqual(len(found), 1, number)
        return found

    # ------------------------------------------------------------------ main flow
    def test_all_results(self):
        same = self.bill(self.v1, "V1/001", "2026-04-05", 1000, self.gst18)
        less = self.bill(self.v2, "V2-77", "2026-04-06", 1000, self.igst18)
        typo = self.bill(self.v2, "8O", "2026-04-07", 500, self.igst18)
        missing = self.bill(self.v1, "V1/099", "2026-04-20", 300, self.gst18)
        refund = self.bill(self.v1, "CN/5", "2026-04-21", 100, self.gst18, "in_refund")
        before = {m.id: (m.write_date, m.state, m.ref) for m in same | less | typo | missing | refund}
        ret = self.load(statement(docdata={
            "b2b": [
                supplier(V1, [doc("v1-001", "06-04-2026", 1000, cgst=90, sgst=90), doc("V1/500", "09-04-2026", 50, cgst=4.5, sgst=4.5)]),
                supplier(V2, [doc("V2/77", "06-04-2026", 1200, igst=216), doc("80", "07-04-2026", 500, igst=90, itcavl="N", rsn="C")])],
            "cdnr": [supplier(V1, [doc("CN/5", "21-04-2026", 100, cgst=9, sgst=9, key="ntnum", typ="C")], "nt")],
            "impg": [{"boenum": "2566282", "boedt": "05-04-2026", "portcode": "INMAA1", "txval": 100, "igst": 18}],
        }, rejected={"b2b": [supplier(V1, [doc("REJ", "05-04-2026", 10, cgst=1, sgst=1)])]}))

        self.assertEqual(self.line(ret, "v1-001").status, "matched", "Separators, case and one day do not matter")
        self.assertEqual(self.line(ret, "v1-001").move_id, same)
        different = self.line(ret, "V2/77")
        self.assertEqual((different.status, different.move_id), ("difference", less))
        self.assertIn("Taxable: 2B 1200.00, Odoo 1000.00", different.differences)
        self.assertIn("IGST: 2B 216.00, Odoo 180.00", different.differences)
        possible = self.line(ret, "80")
        self.assertEqual((possible.status, possible.suggested_move_id, possible.move_id.id), ("possible", typo, False))
        self.assertEqual((possible.itc_available, "16(4)" in possible.itc_reason), ("no", True))
        self.assertEqual(self.line(ret, "V1/500").status, "not_in_books")
        books = self.line(ret, "V1/099")
        self.assertEqual((books.status, books.move_id, books.books_cgst, books.books_sgst), ("not_in_2b", missing, 27, 27))
        self.assertEqual((self.line(ret, "CN/5").status, self.line(ret, "CN/5").move_id), ("matched", refund))
        self.assertEqual(self.line(ret, "2566282").status, "manual_check")
        self.assertEqual(self.line(ret, "REJ").status, "rejected")
        self.assertEqual((ret.document_count, ret.matched_count, ret.open_count), (7, 2, 5))
        self.assertAlmostEqual(ret.itc_available, 180 + 9 + 216 - 18 + 18)
        self.assertAlmostEqual(ret.itc_unavailable, 90)
        self.assertIn("Possible Match", ret.summary)

        possible.action_confirm()
        self.assertEqual((possible.status, possible.move_id, possible.link_method), ("difference", typo, "manual"))
        self.assertIn("Number", possible.differences)
        ret.action_match()
        self.assertEqual(possible.move_id, typo, "A link made by hand stays")
        self.env.flush_all()
        for move in same | less | typo | missing | refund:
            move.invalidate_recordset()
            self.assertEqual(before[move.id], (move.write_date, move.state, move.ref), "Bills are never changed")

    def test_empty_database(self):
        self.assertFalse(self.Return.search([("company_id", "=", self.company.id)]))
        ret = self.load(statement())
        self.assertEqual((ret.document_count, len(ret.line_ids)), (0, 0))
        self.assertIn("Nothing to show", ret.summary)
        ret.action_export()

    def test_import_again(self):
        self.bill(self.v1, "A1", "2026-04-05", 1000, self.gst18)
        first = {"b2b": [supplier(V1, [doc("A1", "05-04-2026", 1000, cgst=90, sgst=90), doc("A2", "05-04-2026", 10, cgst=1, sgst=1),
                                       doc("A3", "05-04-2026", 10, cgst=1, sgst=1)])]}
        ret = self.load(statement(docdata=first))
        ids = {l.number: l.id for l in ret.line_ids}
        self.line(ret, "A2").write({"ignore_reason": "not_ours"})
        self.line(ret, "A3").write({"ignore_reason": "not_ours"})
        self.assertEqual(self.load(statement(docdata=first)), ret)
        self.assertEqual({l.number: l.id for l in ret.line_ids}, ids, "Nothing is duplicated")
        self.assertEqual(self.line(ret, "A2").status, "ignored")
        # A2 has a new amount, A3 is gone, A4 is new
        ret2 = self.load(statement(docdata={"b2b": [supplier(V1, [
            doc("A1", "05-04-2026", 1000, cgst=90, sgst=90), doc("A2", "05-04-2026", 20, cgst=2, sgst=2),
            doc("A4", "05-04-2026", 10, cgst=1, sgst=1)])]}))
        self.assertEqual(ret2, ret)
        self.assertEqual(set(ret.line_ids.mapped("number")), {"A1", "A2", "A4"})
        self.assertEqual((self.line(ret, "A1").id, self.line(ret, "A1").status), (ids["A1"], "matched"))
        self.assertEqual(self.line(ret, "A2").status, "not_in_books", "The old decision was about the old amount")
        # a second part keeps what is there
        self.load(statement(docdata={"b2b": [supplier(V1, [doc("B1", "05-04-2026", 10, cgst=1, sgst=1)])]}), is_part=True)
        self.assertEqual(set(ret.line_ids.mapped("number")), {"A1", "A2", "A4", "B1"})

    def test_zip_with_parts_and_months(self):
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w") as archive:
            archive.writestr("b.json", statement("052026", {"b2b": [supplier(V1, [doc("M1", "05-05-2026", 10)])]}))
            archive.writestr("a1.json", statement("042026", {"b2b": [supplier(V1, [doc("P1", "05-04-2026", 10)])]}))
            archive.writestr("a2.json", statement("042026", {"b2b": [supplier(V1, [doc("P2", "05-04-2026", 10)])]}))
        returns = self.load(output.getvalue(), "2b.zip").filtered(lambda r: r.company_id == self.company)
        self.assertEqual(returns.mapped("period"), ["052026", "042026"])
        self.assertEqual(set(returns[1].line_ids.mapped("number")), {"P1", "P2"})

    def test_bad_input(self):
        for content in (b"", b"nonsense", b"PK\x03\x04broken", b'{"data": {}}', statement(gstin=V2)):
            with self.assertRaises(UserError):
                self.load(content)
        self.assertFalse(self.Return.search([("company_id", "=", self.company.id)]))
        ret = self.load(statement(docdata={"b2b": [supplier(V1, [doc("1", "05-04-2026", 10)])]}))
        with self.assertRaises(UserError) as caught:
            self.load(statement(docdata={"what": [1], "b2b": [supplier(V1, [doc("2", "05-04-2026", 10)])]}), name="odd.json")
        for part in ("Nothing was imported", "odd.json", "what"):
            self.assertIn(part, str(caught.exception))
        self.assertEqual(ret.line_ids.mapped("number"), ["1"], "Not even the readable part of the file")
        with self.assertRaises(UserError):
            ret.amount_tolerance = -1

    # ------------------------------------------------------------------ matching details
    def test_tolerances(self):
        self.bill(self.v2, "T1", "2026-04-05", 1000, self.igst18)
        ret = self.load(statement(docdata={"b2b": [supplier(V2, [doc("T1", "15-04-2026", 1000.9, igst=180.5)])]}))
        line = self.line(ret, "T1")
        self.assertEqual(line.status, "difference")
        self.assertNotIn("Taxable", line.differences)
        self.assertIn("Date", line.differences)
        ret.date_tolerance = 10
        ret.action_match()
        self.assertEqual(line.status, "matched")
        ret.amount_tolerance = 0
        ret.action_match()
        self.assertIn("Taxable", line.differences)

    def test_list_totals_match_the_statement(self):
        """Credit notes are subtracted, in the groups of the list as on the statement and in the export."""
        self.bill(self.v2, "S1", "2026-04-05", 1000, self.igst18)
        self.bill(self.v2, "S2", "2026-04-06", 100, self.igst18, "in_refund")
        ret = self.load(statement(docdata={
            "b2b": [supplier(V2, [doc("S1", "05-04-2026", 1000, igst=180)])],
            "cdnr": [supplier(V2, [doc("S2", "06-04-2026", 100, igst=18, key="ntnum", typ="C")], "nt")]}))
        arch = etree.fromstring(self.env.ref("scidecs_gstr2b.view_gstr2b_line_list").arch)
        summed = arch.xpath("//field[@sum]/@name")
        self.assertEqual(len(summed), 4)
        self.assertEqual(set(arch.xpath("//field/@name")) & {"tax", "books_tax", "taxable", "books_taxable"}, set())
        [(status, *totals)] = self.env["gstr2b.line"]._read_group(
            [("return_id", "=", ret.id)], ["status"], ["%s:sum" % name for name in summed])
        self.assertEqual(status, "matched")
        self.assertEqual(dict(zip(summed, totals)), {
            "taxable_signed": 900, "books_taxable_signed": 900, "tax_signed": 162, "books_tax_signed": 162})
        self.assertEqual(ret.summary.count(ret._money(162)), 2)
        self.assertEqual(ret.itc_available, 162)

    def test_wrong_tax_type_is_a_difference(self):
        self.bill(self.v2, "H1", "2026-04-05", 1000, self.gst18)
        ret = self.load(statement(docdata={"b2b": [supplier(V2, [doc("H1", "05-04-2026", 1000, igst=180)])]}))
        self.assertIn("IGST: 2B 180.00, Odoo 0.00", self.line(ret, "H1").differences)

    def test_number_written_differently(self):
        bill = self.bill(self.v1, "12", "2026-04-05", 1000, self.gst18)
        other_month = self.bill(self.v1, "INV/03/7", "2026-03-05", 700, self.gst18)
        ret = self.load(statement(docdata={"b2b": [supplier(V1, [
            doc("INV/2026-27/0012", "05-04-2026", 1000, cgst=90, sgst=90), doc("INV/04/7", "05-04-2026", 700, cgst=63, sgst=63)])]}))
        self.assertEqual((self.line(ret, "INV/2026-27/0012").move_id, self.line(ret, "INV/2026-27/0012").status), (bill, "difference"))
        monthly = self.line(ret, "INV/04/7")
        self.assertEqual((monthly.status, monthly.suggested_move_id), ("possible", other_month), "Another month: only a hint")

    def test_same_number_next_year(self):
        self.bill(self.v1, "INV/1", "2025-04-05", 1000, self.gst18)
        ret = self.load(statement(docdata={"b2b": [supplier(V1, [doc("INV/1", "05-04-2026", 1000, cgst=90, sgst=90)])]}))
        self.assertFalse(ret.line_ids.move_id)

    def test_duplicate_and_draft_bills(self):
        self.bill(self.v1, "D1", "2026-04-05", 1000, self.gst18)
        double = self.env["account.move"].create({
            "move_type": "in_invoice", "partner_id": self.v1.id, "ref": "d-1", "invoice_date": "2026-04-05",
            "invoice_line_ids": [Command.create({"name": "x", "price_unit": 1000, "tax_ids": [Command.set(self.gst18.ids)]})]})
        double.action_post()
        self.bill(self.v1, "D2", "2026-04-05", 10, self.gst18, post=False)
        ret = self.load(statement(docdata={"b2b": [supplier(V1, [
            doc("D1", "05-04-2026", 1000, cgst=90, sgst=90), doc("D2", "05-04-2026", 10, cgst=.9, sgst=.9)])]}))
        linked = ret.line_ids.filtered(lambda l: l.in_file and l.number == "D1")
        self.assertEqual(linked.status, "matched")
        self.assertIn("same number", linked.note)
        self.assertEqual(ret.line_ids.filtered(lambda l: not l.in_file).status, "not_in_2b")
        draft = ret.line_ids.filtered(lambda l: l.number == "D2")
        self.assertEqual(draft.status, "not_in_books")
        self.assertIn("Draft", draft.note)

    def test_vendor_without_gstin_and_other_registration(self):
        plain = self.env["res.partner"].create({"name": "No GSTIN", "country_id": self.env.ref("base.in").id})
        bill = self.bill(plain, "XY-100", "2026-04-05", 1000, self.gst18)
        branch = self.bill(self.v1, "BR-200", "2026-04-05", 1000, self.gst18)
        ret = self.load(statement(docdata={"b2b": [
            supplier("24ZZZZZ0000Z1Z5", [doc("XY-100", "05-04-2026", 1000, cgst=90, sgst=90)]),
            supplier("29" + V1[2:], [doc("BR-200", "05-04-2026", 1000, cgst=90, sgst=90)])]}))
        self.assertEqual((self.line(ret, "XY-100").status, self.line(ret, "XY-100").suggested_move_id), ("possible", bill))
        self.assertIn("GSTIN", self.line(ret, "XY-100").differences)
        self.assertEqual((self.line(ret, "BR-200").status, self.line(ret, "BR-200").suggested_move_id), ("possible", branch))

    def test_reverse_charge_and_exempt(self):
        self.bill(self.v2, "RC1", "2026-04-05", 1000, self.igst18_rc)
        self.bill(self.v2, "EX1", "2026-04-05", 1000, self.env["account.tax"])
        ret = self.load(statement(docdata={"b2b": [supplier(V2, [doc("RC1", "05-04-2026", 1000, igst=180, rev="Y")])]}))
        self.assertEqual(self.line(ret, "RC1").status, "matched")
        self.assertEqual(self.line(ret, "RC1").books_igst, 180)
        self.assertEqual(len(ret.line_ids), 1, "A bill without GST does not belong in GSTR-2B")

    def test_bill_reported_later(self):
        bill = self.bill(self.v1, "L1", "2026-04-28", 1000, self.gst18)
        april = self.load(statement())
        self.assertEqual(april.line_ids.status, "not_in_2b")
        self.assertEqual(april.followup_ids.partner_id, self.v1)
        may = self.load(statement("052026", {"b2b": [supplier(V1, [doc("L1", "28-04-2026", 1000, cgst=90, sgst=90)])]}))
        self.assertEqual((may.line_ids.status, may.line_ids.move_id), ("matched", bill))
        self.assertEqual(april.line_ids.status, "other_period")
        self.assertFalse(april.followup_ids, "Nothing left to ask the vendor")
        may.line_ids.action_unlink_bill()
        self.assertEqual(may.line_ids.filtered("in_file").status, "not_in_books", "An unlinked bill is not linked again")
        self.assertEqual(april.line_ids.status, "not_in_2b")

    def test_quarterly(self):
        self.bill(self.v1, "Q1", "2026-04-28", 1000, self.gst18)
        ret = self.load(statement("062026"))
        self.assertFalse(ret.line_ids)
        ret.frequency = "quarterly"
        ret.action_match()
        self.assertEqual(ret.line_ids.status, "not_in_2b")
        self.assertIn("Apr - Jun 2026", ret.name)

    # ------------------------------------------------------------------ amendments
    def test_amendment_in_a_later_period(self):
        bill = self.bill(self.v1, "INV-9", "2026-04-05", 1000, self.gst18)
        april = self.load(statement(docdata={"b2b": [supplier(V1, [doc("INV-6", "05-04-2026", 900, cgst=81, sgst=81)])]}))
        original = self.line(april, "INV-6")
        amended = {"b2ba": [supplier(V1, [doc("INV-9", "05-04-2026", 1000, cgst=90, sgst=90, oinum="INV-6", oidt="05-04-2026")])]}
        may = self.load(statement("052026", amended))
        self.assertEqual((may.line_ids.status, may.line_ids.move_id, may.line_ids.original_line_id), ("matched", bill, original))
        self.assertEqual(original.status, "amended")
        self.assertAlmostEqual(may.itc_available, 18, msg="Only the change against the original counts")
        april.action_match()
        self.assertEqual((original.status, original.move_id), ("amended", bill))
        self.load(statement("052026", amended))
        self.assertEqual(len(may.line_ids), 1)
        # The vendor's amendment disappears from May: April is open again
        self.load(statement("052026"))
        self.assertNotEqual(original.status, "amended")

    def test_amendment_imported_before_its_original(self):
        may = self.load(statement("052026", {"cdnra": [supplier(V1, [doc(
            "CN2", "05-04-2026", 100, cgst=9, sgst=9, key="ntnum", typ="C", ontnum="CN1", ontdt="04-04-2026", onttyp="C")], "nt")]}))
        self.assertFalse(may.line_ids.original_line_id)
        self.assertTrue(may.itc_note)
        self.assertEqual(may.itc_available, 0)
        april = self.load(statement(docdata={"cdnr": [supplier(V1, [doc(
            "CN1", "04-04-2026", 150, cgst=13.5, sgst=13.5, key="ntnum", typ="C")], "nt")]}))
        self.assertEqual(april.line_ids.status, "amended")
        self.assertEqual(may.line_ids.original_line_id, april.line_ids)
        may.invalidate_recordset()
        self.assertAlmostEqual(may.itc_available, 9)

    def test_original_and_amendment_in_one_file(self):
        bill = self.bill(self.v1, "S1", "2026-04-05", 1000, self.gst18)
        ret = self.load(statement(docdata={
            "b2b": [supplier(V1, [doc("S1", "05-04-2026", 900, cgst=81, sgst=81)])],
            "b2ba": [supplier(V1, [doc("S1", "05-04-2026", 1000, cgst=90, sgst=90, oinum="S1", oidt="05-04-2026")])]}))
        first = ret.line_ids.filtered(lambda l: l.section == "b2b")
        second = ret.line_ids - first
        self.assertEqual((first.status, second.status, second.move_id), ("amended", "matched", bill))
        self.assertAlmostEqual(ret.itc_available, 180)

    # ------------------------------------------------------------------ by hand
    def test_link_ignore_and_restore(self):
        bill = self.bill(self.v1, "ZZ", "2026-04-05", 555, self.gst18)
        ret = self.load(statement(docdata={"b2b": [supplier(V1, [doc("K1", "05-04-2026", 1000, cgst=90, sgst=90),
                                                                 doc("K2", "05-04-2026", 1000, cgst=90, sgst=90)])]}))
        books, k1, k2 = self.line(ret, "ZZ"), self.line(ret, "K1"), self.line(ret, "K2")
        self.env["gstr2b.link"].create({"line_id": books.id, "document_id": k1.id}).action_link()
        self.assertFalse(books.exists())
        self.assertEqual((k1.move_id, k1.status, k1.link_method), (bill, "difference", "manual"))
        with self.assertRaises(ValidationError):
            self.env["gstr2b.link"].create({"line_id": k2.id, "move_id": bill.id}).action_link()
        with self.assertRaises(UserError):
            self.env["gstr2b.link"].create({"line_id": k2.id}).action_link()
        with self.assertRaises(UserError):
            self.env["gstr2b.ignore"].create({"line_ids": k1.ids, "reason": "other"}).action_ignore()
        self.env["gstr2b.ignore"].create({"line_ids": (k1 | k2).ids, "reason": "vendor", "note": "Called"}).action_ignore()
        self.assertEqual((k1 | k2).mapped("status"), ["ignored", "ignored"])
        self.assertEqual(k1.move_id, bill, "Ignoring a difference keeps the link")
        ret.action_match()
        (k1 | k2).action_restore()
        self.assertEqual((k1.status, k2.status), ("difference", "not_in_books"))
        k1.action_unlink_bill()
        self.assertEqual((k1.status, k1.move_id.id), ("not_in_books", False))
        self.assertEqual(self.line(ret, "ZZ").status, "not_in_2b")

    def test_refuse_suggestion(self):
        self.bill(self.v2, "8O", "2026-04-07", 500, self.igst18)
        ret = self.load(statement(docdata={"b2b": [supplier(V2, [doc("80", "07-04-2026", 500, igst=90)])]}))
        line = self.line(ret, "80")
        line.action_refuse()
        self.assertEqual((line.status, line.suggested_move_id.id), ("not_in_books", False))
        self.assertEqual(self.line(ret, "8O").status, "not_in_2b")
        with self.assertRaises(UserError):
            line.action_confirm()

    def test_cancelled_bill_is_released(self):
        bill = self.bill(self.v1, "X1", "2026-04-05", 1000, self.gst18)
        ret = self.load(statement(docdata={"b2b": [supplier(V1, [doc("X1", "05-04-2026", 1000, cgst=90, sgst=90)])]}))
        bill.button_draft()
        bill.button_cancel()
        ret.action_match()
        self.assertEqual((ret.line_ids.status, ret.line_ids.move_id.id), ("not_in_books", False))

    # ------------------------------------------------------------------ vendors, export
    def test_followup_and_email_draft(self):
        self.bill(self.v1, "F1", "2026-04-05", 1000, self.gst18)
        self.bill(self.v2, "<script>F2</script>", "2026-04-05", 2000, self.igst18)
        ret = self.load(statement(docdata={"b2b": [supplier(V1, [doc("F9", "05-04-2026", 10, cgst=.9, sgst=.9)])]}))
        one = ret.followup_ids.filtered(lambda f: f.partner_id == self.v1)
        two = ret.followup_ids - one
        self.assertEqual((one.missing_count, one.unknown_count, one.tax_at_risk, two.tax_at_risk), (1, 1, 180, 360))
        mails = self.env["mail.mail"].search_count([])
        action = one.action_draft_email()
        self.assertEqual(self.env["mail.mail"].search_count([]), mails, "Only a draft: nothing is sent")
        composer = self.env["mail.compose.message"].with_context(**action["context"]).create({})
        self.assertIn("F1", composer.body)
        self.assertIn("F9", composer.body)
        self.assertEqual(composer.partner_ids, self.v1)
        self.assertEqual(one.state, "todo")
        composer._action_send_mail()
        self.assertEqual(one.state, "contacted")
        body = two._email_body()
        self.assertNotIn("<script>", body)
        self.assertNotIn("<b>Two", body)
        ret.action_match()
        self.assertEqual(one.state, "contacted")

    def test_export(self):
        self.bill(self.v2, "=1+1", "2026-04-05", 1000, self.igst18)
        ret = self.load(statement(docdata={"b2b": [supplier(V1, [doc("E1", "05-04-2026", 10.55, cgst=1, sgst=1)])]}))
        action = ret.action_export()
        export = self.env["gstr2b.export"].browse(int(action["url"].split("/")[4]))
        with zipfile.ZipFile(io.BytesIO(file_bytes(export.file))) as book:
            workbook, strings, sheet = (etree.fromstring(book.read("xl/%s.xml" % name)) for name in (
                "workbook", "sharedStrings", "worksheets/sheet2"))
        self.assertEqual(workbook.xpath("//*[local-name()='sheet']/@name")[:2], ["Summary", "All"])
        self.assertEqual(len(sheet.xpath("//*[local-name()='row']")), 3)
        self.assertIn(10.55, [float(v) for v in sheet.xpath("//*[local-name()='c'][not(@t)]/*[local-name()='v']/text()")])
        self.assertIn("=1+1", strings.xpath("//*[local-name()='t']/text()"))
        self.assertFalse(sheet.xpath("//*[local-name()='f']"), "Text from vendors never becomes a formula")

    # ------------------------------------------------------------------ rights and companies
    def test_access_rights(self):
        bill = self.bill(self.v1, "R1", "2026-04-05", 1000, self.gst18)
        content = statement(docdata={"b2b": [supplier(V1, [doc("R1", "05-04-2026", 1000, cgst=90, sgst=90)])]})
        common = {"company_id": self.company.id, "company_ids": [Command.set(self.company.ids)]}
        clerk = new_test_user(self.env, "gstr2b_clerk", groups="base.group_user,account.group_account_invoice", **common)
        reader = new_test_user(self.env, "gstr2b_reader", groups="base.group_user,account.group_account_readonly", **common)
        nobody = new_test_user(self.env, "gstr2b_nobody", groups="base.group_user", **common)
        ret = self.load(content, env=self.env(user=clerk)).with_user(clerk)
        self.assertEqual(ret.line_ids.move_id, bill)
        ret.line_ids.action_unlink_bill()
        ret.action_export()
        with self.assertRaises(AccessError):
            ret.unlink()
        ret = ret.with_user(reader)
        self.assertEqual(ret.document_count, 1)
        for call in (ret.action_match, ret.line_ids.action_ignore_wizard, ret.line_ids.action_restore):
            with self.assertRaises(AccessError):
                call()
        with self.assertRaises(AccessError):
            ret.with_user(nobody).read(["name"])
        with self.assertRaises(AccessError):
            self.load(content, env=self.env(user=nobody))

    def test_companies_are_separate(self):
        if MODERN:
            other = self.setup_other_company(name="Other Co")["company"]
        else:
            other = self.company_data_2["company"]
        other.write({"vat": V2, "country_id": self.env.ref("base.in").id})
        self.bill(self.v1, "C1", "2026-04-05", 1000, self.gst18)
        docs = {"b2b": [supplier(V1, [doc("C1", "05-04-2026", 1000, cgst=90, sgst=90)])]}
        both = self.env(context=dict(self.env.context, allowed_company_ids=[self.company.id, other.id]))
        theirs = self.load(statement(docdata=docs, gstin=V2), env=both)
        self.assertEqual((theirs.company_id, theirs.line_ids.status), (other, "not_in_books"), "Not our bill")
        ours = self.load(statement(docdata=docs), env=both)
        self.assertEqual((ours.company_id, ours.line_ids.status), (self.company, "matched"))
        user = new_test_user(self.env, "gstr2b_one", groups="base.group_user,account.group_account_invoice",
                             company_id=self.company.id, company_ids=[Command.set(self.company.ids)])
        self.assertEqual(self.Return.with_user(user).search([]), ours)
        self.assertEqual(self.env["gstr2b.line"].with_user(user).search([]), ours.line_ids)
        with self.assertRaises(AccessError):
            theirs.with_user(user).read(["name"])

    def test_branch_with_the_same_gstin(self):
        branch = self.env["res.company"].create({
            "name": "Branch", "parent_id": self.company.id, "country_id": self.env.ref("base.in").id, "vat": OWN})
        self.env.cr.precommit.run()  # Odoo gives the branch its chart of accounts at this point
        self.env.user.company_ids |= branch
        bill = self.bill(self.v1, "BB1", "2026-04-05", 1000, self.gst18, company=branch)
        self.assertEqual(bill.company_id, branch)
        ret = self.load(statement(docdata={"b2b": [supplier(V1, [doc("BB1", "05-04-2026", 1000, cgst=90, sgst=90)])]}))
        self.assertEqual((ret.line_ids.status, ret.line_ids.move_id), ("matched", bill))
        user = new_test_user(self.env, "gstr2b_head", groups="base.group_user,account.group_account_invoice",
                             company_id=self.company.id, company_ids=[Command.set(self.company.ids)])
        with self.assertRaises(UserError):
            ret.with_user(user).action_match()

    def test_settings_are_carried_over(self):
        ret = self.load(statement())
        ret.write({"amount_tolerance": 5, "date_tolerance": 9})
        may = self.load(statement("052026"))
        self.assertEqual((may.amount_tolerance, may.date_tolerance), (5, 9))
        self.assertEqual(may.matched_on.date(), fields.Date.today())

    def test_scheduled_jobs_do_not_stop(self):
        jobs = self.env["ir.cron"].with_context(active_test=False).search([("model_id.model", "=like", "gstr2b.%")])
        self.assertTrue(jobs)
        if "numbercall" in jobs._fields:  # Odoo 17 switches a job off after this many calls
            self.assertEqual(set(jobs.mapped("numbercall")), {-1})

    def test_usage_counts_only(self):
        self.load(statement(docdata={"b2b": [supplier(V1, [doc("U1", "05-04-2026", 10)])]}))
        stats = self.env["gstr2b.usage"]._stats()
        self.assertGreaterEqual(stats["documents"], 1)
        self.assertNotIn(V1, str(stats))
