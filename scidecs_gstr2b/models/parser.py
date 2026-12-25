# -*- coding: utf-8 -*-
"""Read a GSTR-2B JSON file into plain dictionaries. No Odoo code in here.

What the tables mean comes from GSTN's own GSTR-2B advisory, manual and FAQ (links in README.md). GSTN's API
page with the JSON keys is not open to the public, so the keys were cross-checked between independent sources
(see README.md, "Where the field names come from"). A file with anything that is not listed here is refused as a
whole: half a statement would make good bills look unreported.
"""
import json
import re
from datetime import date, datetime

GSTIN_RE = re.compile(r"^\d{2}[A-Z0-9]{13}$")
PERIOD_RE = re.compile(r"^(0[1-9]|1[0-2])(20\d{2})$")
HEADS = ("igst", "cgst", "sgst", "cess")

# section: (key of the document list, number key, date key, original number key, original date key)
SECTIONS = {
    "b2b": ("inv", "inum", "dt", None, None),
    "b2ba": ("inv", "inum", "dt", "oinum", "oidt"),
    "cdnr": ("nt", "ntnum", "dt", None, None),
    "cdnra": ("nt", "ntnum", "dt", "ontnum", "ontdt"),
    "ecom": ("inv", "inum", "dt", None, None),
    "ecoma": ("inv", "inum", "dt", "oinum", "oidt"),
    "isd": ("doclist", "docnum", "docdt", None, None),
    "isda": ("doclist", "docnum", "docdt", "odocnum", "odocdt"),
    "impg": (None, "boenum", "boedt", None, None),
    "impgsez": ("boe", "boenum", "boedt", None, None),
}
AMENDED_SECTIONS = ("b2ba", "cdnra", "ecoma", "isda")
# No vendor bill carries the same number and amounts as these, so they are never matched automatically.
MANUAL_SECTIONS = ("isd", "isda", "impg", "impgsez")


class FileError(Exception):
    """The file cannot be used; the message is for the user. ``code`` picks the translated text."""

    def __init__(self, code, detail=()):
        super().__init__(code, detail)
        self.code = code
        self.detail = detail


def parse_date(value):
    try:
        return datetime.strptime(str(value or "").strip(), "%d-%m-%Y").date()
    except ValueError:
        return None


def amount(value):
    """Number as a float; empty is 0. Raises ValueError on anything else."""
    if value in (None, ""):
        return 0.0
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError(value)
    number = float(value)
    if number != number or abs(number) > 1e15:
        raise ValueError(value)
    return round(number, 2)


def text(value, size=200):
    return str(value).strip()[:size] if value not in (None, "") and not isinstance(value, (dict, list)) else ""


def financial_year(day):
    """2026-04-01 -> 2026 (the year the Indian financial year starts in)."""
    return day.year if day.month >= 4 else day.year - 1


def period_dates(period, quarterly=False):
    """'042026' -> (date(2026, 4, 1), date(2026, 4, 30)); a quarterly period starts two months earlier."""
    month, year = int(period[:2]), int(period[2:])
    end = date(year + month // 12, month % 12 + 1, 1).toordinal() - 1
    if quarterly:
        month -= 2
        if month < 1:
            month, year = month + 12, year - 1
    return date(year, month, 1), date.fromordinal(end)


def _root(payload):
    """The block that holds ``docdata``: the portal file wraps it in ``data`` once, API tools may do so twice."""
    for _i in range(4):
        if not isinstance(payload, dict):
            break
        if isinstance(payload.get("docdata"), dict) or isinstance(payload.get("docRejdata"), dict):
            return payload
        payload = payload.get("data")
    raise FileError("not_2b")


def _doc_type(section, doc, original=False):
    if section in ("cdnr", "cdnra"):
        code = text(doc.get("onttyp" if original else "typ")).upper()
        return {"C": "credit", "D": "debit"}.get(code)
    if section in ("isd", "isda"):
        code = text(doc.get("odoctyp" if original else "doctyp")).upper()
        return {"ISDI": "isd", "ISDC": "isd_credit"}.get(code)
    if section in ("impg", "impgsez"):
        return "boe"
    return "invoice"


def _document(section, supplier, doc, rejected):
    _list, number_key, date_key, onumber_key, odate_key = SECTIONS[section]
    items = doc.get("items") or []
    if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
        raise ValueError("items")
    figures = {}
    for key in ("txval",) + HEADS:
        # Files up to September 2024 carry the amounts per tax rate, later ones carry one total per document.
        if doc.get(key) in (None, "") and items:
            figures[key] = round(sum(amount(i.get(key)) for i in items), 2)
        else:
            figures[key] = amount(doc.get(key))
    if not any(source.get(key) not in (None, "") for source in [doc] + items for key in ("txval",) + HEADS):
        raise ValueError("no amounts")
    manual = section in ("isd", "isda")
    return {
        "section": section,
        "rejected": rejected,
        "doc_type": _doc_type(section, doc),
        "gstin": text(supplier.get("ctin"), 15).upper(),
        "vendor_name": text(supplier.get("trdnm")),
        "number": text(doc.get(number_key), 64),
        "date": parse_date(doc.get(date_key)),
        "original_number": text(doc.get(onumber_key), 64) if onumber_key else "",
        "original_date": parse_date(doc.get(odate_key)) if odate_key else None,
        "original_type": _doc_type(section, doc, original=True) if onumber_key else None,
        "value": amount(doc.get("val")),
        "taxable": figures["txval"],
        "igst": figures["igst"],
        "cgst": figures["cgst"],
        "sgst": figures["sgst"],
        "cess": figures["cess"],
        "reverse_charge": text(doc.get("rev")).upper() == "Y",
        "place_of_supply": text(doc.get("pos"), 4),
        # Bills of entry carry no availability flag.
        "itc_code": text(doc.get("itcelg" if manual else "itcavl"), 8).upper(),
        "itc_reason_code": text(doc.get("rsn"), 40),
        "ims_status": text(doc.get("imsStatus"), 8),
        "irn": text(doc.get("irn"), 64),
        "port_code": text(doc.get("portcode"), 16),
        "supplier_period": text(supplier.get("supprd"), 6),
        "supplier_filed_on": parse_date(supplier.get("supfildt")),
    }


def document_key(doc):
    """Identity of a document inside one statement, so a second import updates instead of duplicating."""
    day = doc["date"]
    when = str(day or "") if doc["doc_type"] == "boe" else str(financial_year(day) if day else "")
    return "|".join([doc["section"], doc["gstin"], doc["doc_type"], doc["port_code"], doc["number"].upper(), when])


def parse(content):
    """Return ``{gstin, period, generated_on, version, documents, warnings}``.

    ``warnings`` is a list of ``(code, values)``; the caller turns them into translated text. A table or a document
    that cannot be read raises ``FileError("unrecognised")`` with a list of ``(table, number)``.
    """
    if content[:2] == b"PK" or content[:4] == b"\xd0\xcf\x11\xe0":
        raise FileError("excel")
    try:
        payload = json.loads(content.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise FileError("not_json") from None
    root = _root(payload)
    gstin = text(root.get("gstin"), 20).upper()
    period = text(root.get("rtnprd"), 10)
    if not GSTIN_RE.match(gstin):
        raise FileError("no_gstin")
    if not PERIOD_RE.match(period):
        raise FileError("no_period", period)

    documents, warnings, problems, seen, totals = [], [], [], {}, {}
    for block, rejected in (("docdata", False), ("docRejdata", True)):
        tables = root.get(block)
        if not tables:
            continue
        if not isinstance(tables, dict):
            problems.append((block, ""))
            continue
        for section, suppliers in tables.items():
            if not suppliers:
                continue
            if section not in SECTIONS:
                problems.append((text(section, 40), ""))
                continue
            list_key = SECTIONS[section][0]
            for supplier in suppliers if isinstance(suppliers, list) else [suppliers]:
                if not isinstance(supplier, dict):
                    problems.append((section, "?"))
                    continue
                docs = supplier.get(list_key) if list_key else [supplier]
                if not isinstance(docs, list) or not docs:
                    problems.append((section, text(supplier.get("ctin")) or "?"))
                    continue
                for raw in docs:
                    number = text(raw.get(SECTIONS[section][1])) if isinstance(raw, dict) else ""
                    try:
                        doc = _document(section, supplier, raw, rejected)
                    except (ValueError, TypeError, AttributeError):
                        problems.append((section, number or "?"))
                        continue
                    if not (doc["number"] and doc["doc_type"] and doc["date"] and (doc["gstin"] or section == "impg")):
                        problems.append((section, number or "?"))
                        continue
                    key = document_key(doc)
                    seen[key] = seen.get(key, 0) + 1
                    if seen[key] > 1:
                        warnings.append(("repeated", {"number": number, "gstin": doc["gstin"]}))
                        key = "%s#%s" % (key, seen[key])
                    doc["key"] = key
                    documents.append(doc)
                    if not rejected:
                        totals[section] = totals.get(section, 0.0) + doc["taxable"]
    if problems:
        raise FileError("unrecognised", list(dict.fromkeys(problems)))
    # The statement carries its own supplier-wise totals: use them to notice an incomplete file.
    summary = root.get("cpsumm")
    if isinstance(summary, dict):
        for section in ("b2b", "cdnr"):
            rows = summary.get(section)
            if not isinstance(rows, list) or not rows:
                continue
            try:
                expected = sum(amount(r.get("txval")) for r in rows)
            except (ValueError, AttributeError):
                continue
            if abs(expected - totals.get(section, 0.0)) > 1:
                warnings.append(("totals", {
                    "table": section, "expected": "%.2f" % expected, "found": "%.2f" % totals.get(section, 0.0)}))
    if root.get("itcrev"):
        warnings.append(("reversal", {}))
    return {
        "gstin": gstin,
        "period": period,
        "generated_on": parse_date(root.get("gendt")),
        "version": text(root.get("version"), 10),
        "documents": documents,
        "warnings": warnings,
    }


# ---------------------------------------------------------------- document numbers
_FY_RE = re.compile(r"(?<!\d)(?:20)?(\d{2})\s*[-/_ ]\s*(?:20)?(\d{2})(?!\d)")
_FY_SOLID_RE = re.compile(r"(?<!\d)(?:20(\d{2})(?:20)?(\d{2})|(\d{2})(\d{2}))(?!\d)")


def strict_number(number):
    """'inv/2026-27/012' -> 'INV202627012': same characters, whatever the separators and the case."""
    return re.sub(r"[^A-Z0-9]", "", (number or "").upper())


def serial_number(number):
    """The running number alone: 'INV/2026-27/0012' -> '12'. Financial years and leading zeros are dropped."""
    def drop(match):
        parts = [int(p) for p in match.groups() if p]
        return " " if 17 <= parts[0] <= 60 and parts[1] == parts[0] + 1 else match.group(0)
    value = _FY_RE.sub(drop, number or "")
    shorter = _FY_SOLID_RE.sub(drop, value)
    runs = re.findall(r"\d+", shorter) or re.findall(r"\d+", value)
    return (runs[-1].lstrip("0") or "0") if runs else ""
