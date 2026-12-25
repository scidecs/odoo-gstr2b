# -*- coding: utf-8 -*-
import base64
import io
import re

import xlsxwriter

from odoo import fields, models

from ..models.compat import check_access, translator

COLUMNS = (
    "status", "vendor_name", "gstin", "doc_type", "section", "number", "date", "value", "taxable", "igst", "cgst", "sgst",
    "cess", "tax", "books_number", "books_date", "books_value", "books_taxable", "books_igst", "books_cgst", "books_sgst",
    "books_cess", "books_tax", "differences", "itc_available", "itc_reason", "reverse_charge", "place_of_supply",
    "original_number", "original_date", "supplier_period", "supplier_filed_on", "note", "ignore_reason", "ignore_note")


class Gstr2bExport(models.TransientModel):
    _name = "gstr2b.export"
    _description = "Export GSTR-2B Reconciliation"

    return_id = fields.Many2one("gstr2b.return", required=True, ondelete="cascade")
    file = fields.Binary(readonly=True, attachment=False)
    filename = fields.Char(readonly=True)

    def action_download(self):
        self.ensure_one()
        ret = self.return_id
        check_access(ret, "read")
        self.write({
            "file": base64.b64encode(self._workbook()).decode(),
            "filename": "GSTR-2B_%s_%s.xlsx" % (re.sub(r"\W", "", ret.gstin), ret.period),
        })
        return {
            "type": "ir.actions.act_url", "target": "self",
            "url": "/web/content/%s/%s/file/%s?download=true" % (self._name, self.id, self.filename),
        }

    def _workbook(self):
        _ = translator(self.env)
        ret = self.return_id
        Line = self.env["gstr2b.line"]
        # strings_to_formulas off: a vendor name starting with "=" stays text.
        output = io.BytesIO()
        book = xlsxwriter.Workbook(output, {
            "in_memory": True, "strings_to_formulas": False, "strings_to_urls": False, "strings_to_numbers": False})
        bold = book.add_format({"bold": True, "bg_color": "#E5E2FF", "text_wrap": True, "valign": "top"})
        money = book.add_format({"num_format": "#,##0.00"})
        day = book.add_format({"num_format": "dd-mm-yyyy", "align": "left"})
        title = book.add_format({"bold": True, "font_size": 14})
        lines = ret.line_ids.sorted(lambda l: (l.vendor_name or "", str(l.sort_date or ""), l.id))
        labels = dict(ret._status_labels())

        sheet = book.add_worksheet(_("Summary")[:31])
        sheet.set_column(0, 0, 34)
        sheet.set_column(1, 3, 18)
        sheet.write_string(0, 0, ret.name, title)
        sheet.write_string(1, 0, ret.company_id.name)
        for col, label in enumerate((_("Result"), _("Documents"), _("GST in 2B"), _("GST in Odoo"))):
            sheet.write_string(3, col, label, bold)
        row = 4
        for status, label in labels.items():
            some = lines.filtered(lambda l, s=status: l.status == s)
            sheet.write_string(row, 0, label)
            sheet.write_number(row, 1, len(some))
            sheet.write_number(row, 2, sum(some.mapped("tax_signed")), money)
            sheet.write_number(row, 3, sum(some.mapped("books_tax_signed")), money)
            row += 1
        row += 1
        for label, value in ((_("ITC available (as in the file)"), ret.itc_available),
                             (_("ITC not available (as in the file)"), ret.itc_unavailable)):
            sheet.write_string(row, 0, label)
            sheet.write_number(row, 2, value, money)
            row += 1
        for warning in [ret.itc_note or ""] + (ret.file_warnings or "").splitlines():
            if warning:
                sheet.write_string(row, 0, warning)
                row += 1

        def add(name, some):
            sheet = book.add_worksheet(re.sub(r"[\[\]:*?/\\']", " ", name)[:31])
            sheet.freeze_panes(1, 2)
            for col, field_name in enumerate(COLUMNS):
                field = Line._fields[field_name]
                sheet.write_string(0, col, field._description_string(self.env), bold)
                sheet.set_column(col, col, {"monetary": 14, "date": 12}.get(field.type, 18))
                choices = dict(field._description_selection(self.env)) if field.type == "selection" else {}
                for index, line in enumerate(some, 1):
                    value = line[field_name]
                    if field.type == "monetary":
                        if line.in_file if not field_name.startswith("books_") else line.books_number:
                            sheet.write_number(index, col, value, money)
                    elif field.type == "boolean":
                        sheet.write_string(index, col, _("Yes") if value else "")
                    elif value and field.type == "date":
                        sheet.write_datetime(index, col, fields.Datetime.to_datetime(value), day)
                    elif value:
                        sheet.write_string(index, col, str(choices.get(value, value)))
            sheet.autofilter(0, 0, max(len(some), 1), len(COLUMNS) - 1)

        add(_("All"), lines)
        for status, label in labels.items():
            some = lines.filtered(lambda l, s=status: l.status == s)
            if some:
                add(label, some)
        sheet = book.add_worksheet(_("Vendors to contact")[:31])
        sheet.set_column(0, 1, 28)
        sheet.set_column(2, 7, 16)
        names = ("name", "gstin", "missing_count", "difference_count", "unknown_count", "tax_at_risk", "state")
        followups = ret.followup_ids.sorted(lambda f: -f.tax_at_risk)
        for col, field_name in enumerate(names):
            field = followups._fields[field_name]
            sheet.write_string(0, col, field._description_string(self.env), bold)
            choices = dict(field._description_selection(self.env)) if field.type == "selection" else {}
            for index, followup in enumerate(followups, 1):
                value = followup[field_name]
                if field.type in ("integer", "monetary"):
                    sheet.write_number(index, col, value, money if field.type == "monetary" else None)
                elif value:
                    sheet.write_string(index, col, str(choices.get(value, value)))
        book.close()
        return output.getvalue()
