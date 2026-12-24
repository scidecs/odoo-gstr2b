# -*- coding: utf-8 -*-
from markupsafe import Markup

from odoo import api, fields, models
from odoo.exceptions import UserError

from . import parser
from .compat import check_access, sql_constraints, translator
from .gstr2b_line import STATUSES

OPEN_STATUSES = ("difference", "possible", "not_in_books", "not_in_2b", "manual_check")


class Gstr2bReturn(models.Model):
    _name = "gstr2b.return"
    _description = "GSTR-2B Reconciliation"
    _inherit = ["mail.thread"]
    _order = "date_to desc, id desc"

    name = fields.Char(compute="_compute_name", store=True)
    company_id = fields.Many2one("res.company", required=True, readonly=True, index=True,
                                 default=lambda self: self.env.company)
    currency_id = fields.Many2one(related="company_id.currency_id")
    gstin = fields.Char(string="GSTIN", required=True, readonly=True)
    period = fields.Char(required=True, readonly=True, help="Return period as in the file: MMYYYY.")
    frequency = fields.Selection(
        [("monthly", "Monthly"), ("quarterly", "Quarterly (QRMP)")], default="monthly", required=True,
        help="Decides which bills count as bills of this period: one month, or the three months ending with it.")
    date_from = fields.Date(compute="_compute_dates", store=True)
    date_to = fields.Date(compute="_compute_dates", store=True)
    generated_on = fields.Date(readonly=True, help="Date the portal generated the statement.")
    imported_on = fields.Datetime(readonly=True)
    matched_on = fields.Datetime(readonly=True, string="Last Matched")
    amount_tolerance = fields.Float(
        default=1.0, required=True, digits=(16, 2),
        help="Taxable value and each tax (IGST, CGST, SGST, cess) may differ by this much and still count as matched.")
    date_tolerance = fields.Integer(
        default=3, required=True, help="The bill date may differ by this many days and still count as matched.")
    file_warnings = fields.Text(readonly=True)
    line_ids = fields.One2many("gstr2b.line", "return_id", readonly=True)
    followup_ids = fields.One2many("gstr2b.followup", "return_id", readonly=True)

    document_count = fields.Integer(compute="_compute_counts", string="Documents in 2B")
    open_count = fields.Integer(compute="_compute_counts", string="To Check")
    matched_count = fields.Integer(compute="_compute_counts", string="Matched")
    difference_count = fields.Integer(compute="_compute_counts", string="Differences")
    possible_count = fields.Integer(compute="_compute_counts", string="Possible")
    not_in_books_count = fields.Integer(compute="_compute_counts", string="Not in Books")
    not_in_2b_count = fields.Integer(compute="_compute_counts", string="Not in 2B")
    followup_count = fields.Integer(compute="_compute_counts", string="Vendors to Contact")
    summary = fields.Html(compute="_compute_counts", sanitize=False)
    itc_available = fields.Monetary(compute="_compute_counts", string="ITC Available")
    itc_unavailable = fields.Monetary(compute="_compute_counts", string="ITC Not Available")
    itc_note = fields.Char(compute="_compute_counts")

    sql_constraints(locals(), (
        "period_uniq", "unique(company_id, gstin, period)", "This period is already imported for this company."))

    @api.depends("period", "gstin", "frequency")
    def _compute_name(self):
        for rec in self:
            if not parser.PERIOD_RE.match(rec.period or ""):
                rec.name = rec.period
                continue
            start, end = parser.period_dates(rec.period, rec.frequency == "quarterly")
            label = end.strftime("%b %Y") if rec.frequency != "quarterly" else "%s - %s" % (
                start.strftime("%b"), end.strftime("%b %Y"))
            rec.name = "GSTR-2B %s (%s)" % (label, rec.gstin)

    @api.depends("period", "frequency")
    def _compute_dates(self):
        for rec in self:
            rec.date_from = rec.date_to = False
            if parser.PERIOD_RE.match(rec.period or ""):
                rec.date_from, rec.date_to = parser.period_dates(rec.period, rec.frequency == "quarterly")

    @api.constrains("amount_tolerance", "date_tolerance")
    def _check_tolerance(self):
        for rec in self:
            if rec.amount_tolerance < 0 or rec.date_tolerance < 0:
                raise UserError(self.env._("A tolerance cannot be negative."))

    # ------------------------------------------------------------------ figures
    @api.depends("line_ids.status", "line_ids.tax_effect", "line_ids.books_tax", "line_ids.itc_available",
                 "followup_ids.state")
    def _compute_counts(self):
        Line = self.env["gstr2b.line"]
        figures = {}
        for ret, status, in_file, count, tax, books in Line._read_group(
                [("return_id", "in", self.ids)], ["return_id", "status", "in_file"],
                ["__count", "tax_effect:sum", "books_tax_effect:sum"]):
            row = figures.setdefault(ret.id, {}).setdefault(status, [0, 0.0, 0.0, 0])
            row[0] += count
            row[1] += tax
            row[2] += books
            row[3] += count if in_file else 0
        itc = {}
        for ret, available, tax in Line._read_group(
                [("return_id", "in", self.ids), ("in_file", "=", True), ("rejected", "=", False)],
                ["return_id", "itc_available"], ["tax_effect:sum"]):
            itc[ret.id, available] = tax
        unknown = {ret.id: count for ret, count in Line._read_group(
            [("return_id", "in", self.ids), ("amendment", "=", True), ("original_line_id", "=", False),
             ("rejected", "=", False)], ["return_id"], ["__count"])}
        followups = {ret.id: count for ret, count in self.env["gstr2b.followup"]._read_group(
            [("return_id", "in", self.ids), ("state", "=", "todo")], ["return_id"], ["__count"])}
        for rec in self:
            rows = figures.get(rec.id, {})
            for status in ("matched", "difference", "possible", "not_in_books", "not_in_2b"):
                rec["%s_count" % status] = rows.get(status, [0])[0]
            rec.document_count = sum(r[3] for r in rows.values())
            rec.open_count = sum(rows[s][0] for s in OPEN_STATUSES if s in rows)
            rec.followup_count = followups.get(rec.id, 0)
            rec.itc_available = itc.get((rec.id, "yes"), 0.0)
            rec.itc_unavailable = itc.get((rec.id, "no"), 0.0)
            rec.itc_note = self.env._(
                "%s amended documents are left out of the ITC figures: their originals are in a period that is not "
                "imported, so the change in tax is not known.", unknown[rec.id]) if unknown.get(rec.id) else False
            rec.summary = rec._summary_html(rows)

    def _summary_html(self, rows):
        self.ensure_one()
        advice = self._status_advice()
        body = Markup("").join(
            Markup("<tr><td><b>%s</b><div class='text-muted small'>%s</div></td><td class='text-end'>%s</td>"
                   "<td class='text-end'>%s</td><td class='text-end'>%s</td></tr>") % (
                label, advice[status], rows[status][0],
                self._money(rows[status][1]) if rows[status][3] else "",
                self._money(rows[status][2]) if rows[status][2] else "")
            for status, label in self._status_labels() if status in rows)
        if not body:
            return Markup("<p class='text-muted'>%s</p>") % self.env._("Nothing to show yet: import a file and match it.")
        return Markup(
            "<table class='table table-sm mb-0'><thead><tr><th>%s</th><th class='text-end'>%s</th>"
            "<th class='text-end'>%s</th><th class='text-end'>%s</th></tr></thead><tbody>%s</tbody></table>") % (
            self.env._("Result"), self.env._("Documents"), self.env._("GST in 2B"), self.env._("GST in Odoo"), body)

    def _money(self, value):
        return self.currency_id.format(value) if self.currency_id else "%.2f" % value

    @api.model
    def _status_labels(self):
        return self.env["gstr2b.line"]._fields["status"]._description_selection(self.env)

    @api.model
    def _status_advice(self):
        _ = translator(self.env)
        advice = {
            "matched": _("Same vendor, number, date and amounts."),
            "difference": _("Linked, but something is not the same. Correct the bill or ask the vendor to amend."),
            "possible": _("Looks like one of your bills. Confirm it or say it is not."),
            "not_in_books": _("The vendor reported it, but no posted bill was found."),
            "not_in_2b": _("Your bill of this period is not in any imported 2B. Ask the vendor to report it."),
            "manual_check": _("Imports and ISD credit: check them yourself and link a bill if there is one."),
            "other_period": _("Your bill of this period is in the 2B of another period."),
            "amended": _("Replaced by an amendment in this or a later 2B."),
            "rejected": _("Rejected in the Invoice Management System (IMS), so not part of your ITC."),
            "ignored": _("Set aside by a user, with a reason."),
        }
        assert set(advice) == {status for status, _label in STATUSES}
        return advice

    # ------------------------------------------------------------------ import
    @api.model
    def _import_statement(self, company, data, part=False):
        """Create or update the statement of one period. Returns (record, counts, other statements to match again)."""
        ret = self.search([("company_id", "=", company.id), ("gstin", "=", data["gstin"]),
                           ("period", "=", data["period"])], limit=1)
        if not ret:
            last = self.search([("company_id", "=", company.id)], limit=1)
            ret = self.create({
                "company_id": company.id, "gstin": data["gstin"], "period": data["period"],
                "frequency": last.frequency or "monthly",
                "amount_tolerance": last.amount_tolerance if last else 1.0,
                "date_tolerance": last.date_tolerance if last else 3,
            })
        Line = self.env["gstr2b.line"]
        existing = {line.key: line for line in ret.line_ids if line.in_file}
        reopened = self.browse()
        create, counts = [], {"new": 0, "changed": 0, "same": 0, "removed": 0}
        for doc in data["documents"]:
            vals = Line._vals_from_document(doc)
            line = existing.pop(doc["key"], None)
            if not line:
                create.append(dict(vals, return_id=ret.id))
                counts["new"] += 1
                continue
            changed = {k: v for k, v in vals.items() if line._differs(k, v)}
            if changed:
                # An earlier "ignore" was a decision about the old figures.
                if line.ignore_reason and set(changed) & Line._figure_fields():
                    changed.update(ignore_reason=False, ignore_note=False)
                line.write(changed)
                counts["changed"] += 1
            else:
                counts["same"] += 1
        Line.create(create)
        if not part and existing:
            gone = Line.browse([line.id for line in existing.values()])
            counts["removed"] = len(gone)
            # The original of an amendment that is no longer there is open again.
            reopened = (gone.original_line_id | gone.amendment_ids).return_id - ret
            gone.unlink()
        warnings = ret._warning_texts(data["warnings"], part)
        if part and ret.file_warnings:
            warnings = list(dict.fromkeys(ret.file_warnings.splitlines() + warnings))
        ret.write({
            "generated_on": data["generated_on"] or ret.generated_on,
            "imported_on": fields.Datetime.now(),
            "file_warnings": "\n".join(warnings) or False,
        })
        return ret, counts, reopened

    @api.model
    def _warning_texts(self, warnings, part=False):
        _ = translator(self.env)
        out = []
        for code, v in warnings:
            if code == "unknown_table":
                out.append(_("Table '%s' is in the file but this app does not know it. Check it on the GST portal.", v["table"]))
            elif code == "bad_row":
                out.append(_("Not imported: document %(number)s in table %(table)s could not be read.",
                             number=v["number"], table=v["table"]))
            elif code == "bad_date":
                out.append(_("Document %(number)s has a date that could not be read (%(date)s).",
                             number=v["number"], date=v["date"]))
            elif code == "repeated":
                out.append(_("Document %(number)s of %(gstin)s is in the file more than once.",
                             number=v["number"], gstin=v["gstin"]))
            elif code == "totals" and not part:
                out.append(_("The taxable value of table %(table)s adds up to %(found)s, but the file's own summary says "
                             "%(expected)s. The file may be incomplete: download it again.",
                             table=v["table"], found=v["found"], expected=v["expected"]))
            elif code == "reversal":
                out.append(_("The file also has an ITC reversal summary (Rule 37A). This app does not read it: see the "
                             "ITC Reversal tab on the GST portal."))
        return list(dict.fromkeys(out))

    # ------------------------------------------------------------------ actions
    def _check_editable(self):
        """Raise the usual access error before any work when the user may only read."""
        check_access(self, "write")

    def action_match(self):
        self._check_editable()
        for ret in self:
            ret._match()
        return True

    def action_import(self):
        return self.env["ir.actions.act_window"]._for_xml_id("scidecs_gstr2b.action_gstr2b_import")

    def action_export(self):
        self.ensure_one()
        return self.env["gstr2b.export"].create({"return_id": self.id}).action_download()

    def action_open_lines(self):
        self.ensure_one()
        status = self.env.context.get("gstr2b_status")
        action = self.env["ir.actions.act_window"]._for_xml_id("scidecs_gstr2b.action_gstr2b_line")
        action["domain"] = [("return_id", "=", self.id)]
        action["context"] = {"search_default_%s" % status: 1} if status else {"search_default_group_status": 1}
        action["display_name"] = self.name
        return action

    def action_open_followups(self):
        self.ensure_one()
        action = self.env["ir.actions.act_window"]._for_xml_id("scidecs_gstr2b.action_gstr2b_followup")
        action["domain"] = [("return_id", "=", self.id)]
        action["context"] = {}
        action["display_name"] = self.env._("Vendors to contact")
        return action
