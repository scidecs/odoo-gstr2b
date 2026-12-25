# -*- coding: utf-8 -*-
import json
from datetime import date

from odoo.tests import BaseCase, tagged

from ..models import parser

OWN = "24AAGCC7144L6ZE"


def statement(period="042026", docdata=None, rejected=None, gstin=OWN, **extra):
    """A synthetic GSTR-2B file in the shape of the portal's JSON."""
    data = {"gstin": gstin, "rtnprd": period, "version": "1.0", "gendt": "14-05-2026", "docdata": docdata or {}, **extra}
    if rejected:
        data["docRejdata"] = rejected
    return json.dumps({"chksum": "synthetic", "data": data}).encode()


def supplier(gstin, docs, key="inv", name="Test Vendor"):
    return {"ctin": gstin, "trdnm": name, "supfildt": "11-05-2026", "supprd": "042026", key: docs}


def doc(number, day, taxable, igst=0, cgst=0, sgst=0, cess=0, key="inum", **extra):
    return {key: number, "dt": day, "val": round(taxable + igst + cgst + sgst + cess, 2), "txval": taxable, "igst": igst,
            "cgst": cgst, "sgst": sgst, "cess": cess, "pos": "24", "rev": "N", "itcavl": "Y", "rsn": "", "typ": "R", **extra}


@tagged("post_install", "-at_install")
class TestParser(BaseCase):

    def test_document_fields(self):
        data = parser.parse(statement(docdata={"b2b": [supplier("27AAAAA0000A1Z5", [
            doc("INV/1", "05-04-2026", 1000.5, igst=180.09, itcavl="N", rsn="P", imsStatus="N", irn="abc")])]}))
        self.assertEqual((data["gstin"], data["period"], data["generated_on"]), (OWN, "042026", date(2026, 5, 14)))
        row = data["documents"][0]
        self.assertEqual((row["number"], row["date"], row["taxable"], row["igst"]), ("INV/1", date(2026, 4, 5), 1000.5, 180.09))
        self.assertEqual((row["itc_code"], row["itc_reason_code"], row["supplier_period"]), ("N", "P", "042026"))
        self.assertFalse(data["warnings"])

    def test_older_files_with_rates(self):
        """Up to September 2024 the amounts are per tax rate."""
        raw = {"inum": "A1", "dt": "05-04-2024", "val": 2300, "itcavl": "Y", "items": [
            {"num": 1, "rt": 18, "txval": 1000, "igst": 180}, {"num": 2, "rt": 12, "txval": 1000, "igst": 120, "cess": 1.5}]}
        row = parser.parse(statement(docdata={"b2b": [supplier("27AAAAA0000A1Z5", [raw])]}))["documents"][0]
        self.assertEqual((row["taxable"], row["igst"], row["cess"]), (2000, 300, 1.5))

    def test_every_table(self):
        data = parser.parse(statement(docdata={
            "b2ba": [supplier("27AAAAA0000A1Z5", [doc("N2", "05-04-2026", 10, oinum="N1", oidt="01-03-2026")])],
            "cdnr": [supplier("27AAAAA0000A1Z5", [doc("C1", "05-04-2026", 10, key="ntnum", typ="C"),
                                                  doc("D1", "05-04-2026", 10, key="ntnum", typ="D")], "nt")],
            "cdnra": [supplier("27AAAAA0000A1Z5", [doc("C2", "05-04-2026", 10, key="ntnum", typ="C", ontnum="C1",
                                                       ontdt="01-03-2026", onttyp="C")], "nt")],
            "ecom": [supplier("27AAAAA0000A1Z5", [doc("E1", "05-04-2026", 10)])],
            "ecoma": [supplier("27AAAAA0000A1Z5", [doc("E2", "05-04-2026", 10, oinum="E1", oidt="01-03-2026")])],
            "isd": [supplier("27AAAAA0000A1Z5", [{"doctyp": "ISDC", "docnum": "I1", "docdt": "05-04-2026", "igst": 5,
                                                  "itcelg": "Y"}], "doclist")],
            "isda": [supplier("27AAAAA0000A1Z5", [{"doctyp": "ISDI", "docnum": "I2", "docdt": "05-04-2026", "igst": 5,
                                                   "itcelg": "N", "odocnum": "I1", "odocdt": "05-03-2026", "odoctyp": "ISDI"}],
                              "doclist")],
            "impg": [{"boenum": "2566282", "boedt": "05-04-2026", "portcode": "INMAA1", "txval": 100, "igst": 18}],
            "impgsez": [{"ctin": "27AAAAA0000A1Z5", "trdnm": "SEZ", "boe": [
                {"boenum": "9", "boedt": "05-04-2026", "portcode": "INMAA1", "txval": 100, "igst": 18}]}],
        }))
        self.assertFalse(data["warnings"])
        kinds = {d["number"]: d["doc_type"] for d in data["documents"]}
        self.assertEqual(kinds, {"N2": "invoice", "C1": "credit", "D1": "debit", "C2": "credit", "E1": "invoice",
                                 "E2": "invoice", "I1": "isd_credit", "I2": "isd", "2566282": "boe", "9": "boe"})
        amended = {d["number"]: d["original_number"] for d in data["documents"] if d["original_number"]}
        self.assertEqual(amended, {"N2": "N1", "C2": "C1", "E2": "E1", "I2": "I1"})

    def test_unrecognised_parts_refuse_the_file(self):
        good, gstin = doc("OK", "05-04-2026", 10), "27AAAAA0000A1Z5"
        no_amounts = {k: v for k, v in good.items() if k not in ("txval", "igst", "cgst", "sgst", "cess")}
        for tables, problem in (
                ({"newtable": [{"a": 1}]}, ("newtable", "")),
                ({"b2b": "text"}, ("b2b", "?")),
                ({"b2b": [{"ctin": gstin}]}, ("b2b", gstin)),
                ({"b2b": [supplier(gstin, ["text"])]}, ("b2b", "?")),
                ({"b2b": [supplier(gstin, [dict(good, inum="")])]}, ("b2b", "?")),
                ({"b2b": [supplier(gstin, [dict(good, txval="x")])]}, ("b2b", "OK")),
                ({"b2b": [supplier(gstin, [dict(good, dt="2026-04-05")])]}, ("b2b", "OK")),
                ({"b2b": [supplier(gstin, [no_amounts])]}, ("b2b", "OK")),
                ({"b2b": [supplier(gstin, [dict(no_amounts, items=["x"])])]}, ("b2b", "OK")),
                ({"b2b": [supplier("", [good])]}, ("b2b", "OK")),
                ({"cdnr": [supplier(gstin, [doc("N", "05-04-2026", 10, key="ntnum", typ="X")], "nt")]}, ("cdnr", "N"))):
            for blocks in ({"docdata": tables}, {"rejected": tables}):
                with self.assertRaises(parser.FileError) as caught:
                    parser.parse(statement(**blocks))
                self.assertEqual((caught.exception.code, caught.exception.detail), ("unrecognised", [problem]))
        self.assertFalse(parser.parse(statement(docdata={"newtable": []}))["warnings"], "An empty table has nothing to miss")

    def test_warnings(self):
        good = doc("OK", "05-04-2026", 10)
        data = parser.parse(statement(docdata={"b2b": [supplier("27AAAAA0000A1Z5", [good, good])]},
                                      itcrev={"a": 1}, cpsumm={"b2b": [{"txval": 5000}]}))
        self.assertEqual(len({d["key"] for d in data["documents"]}), 2)
        self.assertEqual(sorted(c for c, _v in data["warnings"]), ["repeated", "reversal", "totals"])

    def test_wrong_files(self):
        for content, code in (
                (b"PK\x03\x04", "excel"), (b"hello", "not_json"), (b"\xff\xfe\x00", "not_json"), (b"[]", "not_2b"),
                (b'{"b2b": []}', "not_2b"), (b"null", "not_2b"), (b"[" * 200000, "not_json"),
                (statement(gstin="123"), "no_gstin"), (statement(period="132026"), "no_period")):
            with self.assertRaises(parser.FileError) as caught:
                parser.parse(content)
            self.assertEqual(caught.exception.code, code)

    def test_numbers_and_periods(self):
        self.assertEqual(parser.strict_number("inv/2026-27/012"), "INV202627012")
        for number, serial in (("INV/2026-27/0012", "12"), ("INV-26-27-12", "12"), ("2627/00012", "12"), ("A202627-7", "7"),
                               ("INV/1718", "1718"), ("ABC", ""), ("INV000", "0"), (False, ""), ("GST/04/2026/55", "55")):
            self.assertEqual(parser.serial_number(number), serial, number)
        self.assertEqual(parser.period_dates("022028"), (date(2028, 2, 1), date(2028, 2, 29)))
        self.assertEqual(parser.period_dates("122026"), (date(2026, 12, 1), date(2026, 12, 31)))
        self.assertEqual(parser.period_dates("012027", True), (date(2026, 11, 1), date(2027, 1, 31)))
        self.assertEqual(parser.financial_year(date(2027, 3, 31)), 2026)
