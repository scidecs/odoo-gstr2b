# -*- coding: utf-8 -*-
from markupsafe import Markup

from odoo import _
from odoo import api, fields, models
from odoo.tools import format_date

from .compat import check_access, translator


class Gstr2bFollowup(models.Model):
    """What to ask one vendor about one statement. The email is only drafted; a user sends it."""
    _name = "gstr2b.followup"
    _description = "GSTR-2B Vendor Follow-up"
    _inherit = ["mail.thread"]
    _order = "state desc, tax_at_risk desc, id"

    name = fields.Char(string="Vendor", required=True, readonly=True)
    return_id = fields.Many2one("gstr2b.return", string="Statement", required=True, ondelete="cascade", index=True,
                                readonly=True)
    company_id = fields.Many2one(related="return_id.company_id", store=True, index=True)
    currency_id = fields.Many2one(related="company_id.currency_id")
    key = fields.Char(required=True, readonly=True)
    gstin = fields.Char(string="GSTIN", readonly=True)
    partner_id = fields.Many2one("res.partner", string="Vendor in Odoo", readonly=True)
    email = fields.Char(related="partner_id.email")
    phone = fields.Char(related="partner_id.phone")
    line_ids = fields.One2many("gstr2b.line", "followup_id", readonly=True)
    missing_count = fields.Integer(string="Not in 2B", compute="_compute_counts", store=True)
    difference_count = fields.Integer(string="Differences", compute="_compute_counts", store=True)
    unknown_count = fields.Integer(string="Not in Books", compute="_compute_counts", store=True)
    tax_at_risk = fields.Monetary(
        string="GST Not Covered", compute="_compute_counts", store=True,
        help="GST on your bills that is not in GSTR-2B, plus the GST your bills have above the vendor's figures.")
    state = fields.Selection([("done", "Done"), ("contacted", "Contacted"), ("todo", "To Contact")],
                             default="todo", required=True, tracking=True)

    @api.depends("line_ids.status", "line_ids.tax", "line_ids.books_tax")
    def _compute_counts(self):
        for rec in self:
            missing = rec.line_ids.filtered(lambda l: l.status == "not_in_2b")
            different = rec.line_ids.filtered(lambda l: l.status == "difference")
            rec.missing_count = len(missing)
            rec.difference_count = len(different)
            rec.unknown_count = len(rec.line_ids.filtered(lambda l: l.status == "not_in_books"))
            rec.tax_at_risk = sum(l.books_tax for l in missing if l.doc_type != "credit") + sum(
                max(l.books_tax - l.tax, 0.0) for l in different if l.doc_type != "credit")

    def action_done(self):
        self.write({"state": "done"})

    def action_todo(self):
        self.write({"state": "todo"})

    def action_open_lines(self):
        self.ensure_one()
        action = self.env["ir.actions.act_window"]._for_xml_id("scidecs_gstr2b.action_gstr2b_line")
        action["domain"] = [("followup_id", "=", self.id)]
        action["context"] = {}
        action["display_name"] = self.name
        return action

    def action_draft_email(self):
        """Open the normal Odoo email window with the text filled in. Nothing is sent until the user presses Send."""
        self.ensure_one()
        check_access(self, "write")
        return {
            "type": "ir.actions.act_window", "res_model": "mail.compose.message", "view_mode": "form",
            "views": [(False, "form")], "target": "new", "name": _("Email to %s", self.name),
            "context": {
                "default_model": self._name,
                "default_res_ids": self.ids,
                "default_composition_mode": "comment",
                "default_partner_ids": self.partner_id.ids,
                "default_subject": self._email_subject(),
                "default_body": self._email_body(),
            },
        }

    def message_post(self, **kwargs):
        message = super().message_post(**kwargs)
        if kwargs.get("message_type") == "comment" and kwargs.get("partner_ids"):
            self.filtered(lambda r: r.state == "todo").write({"state": "contacted"})
        return message

    # ------------------------------------------------------------------ email text
    def _email_subject(self):
        ret = self.return_id
        return _("GSTR-2B %(period)s: please check these invoices (%(company)s)",
                          period=ret.date_to.strftime("%b %Y"), company=ret.company_id.name)

    def _email_table(self, lines, title, columns):
        if not lines:
            return Markup("")
        cell = Markup("<td style='padding:4px 8px;border:1px solid #ddd;'>%s</td>")
        head = Markup("").join(
            Markup("<th style='padding:4px 8px;border:1px solid #ddd;text-align:left;'>%s</th>") % label
            for label, _get in columns)
        rows = Markup("").join(
            Markup("<tr>%s</tr>") % Markup("").join(cell % (get(line) or "") for _label, get in columns) for line in lines)
        return Markup("<p><b>%s</b></p><table style='border-collapse:collapse;font-size:13px;'>"
                      "<thead><tr>%s</tr></thead><tbody>%s</tbody></table><br/>") % (title, head, rows)

    def _email_body(self):
        self.ensure_one()
        _ = translator(self.env)
        ret = self.return_id
        types = dict(self.env["gstr2b.line"]._fields["doc_type"]._description_selection(self.env))

        def day(value):
            return format_date(self.env, value) if value else ""

        def pick(status):
            return self.line_ids.filtered(lambda l: l.status == status)

        books = [
            (_("Type"), lambda l: types.get(l.doc_type)), (_("Number"), lambda l: l.books_number),
            (_("Date"), lambda l: day(l.books_date)), (_("Taxable value"), lambda l: ret._money(l.books_taxable)),
            (_("GST"), lambda l: ret._money(l.books_tax))]
        both = [
            (_("Number"), lambda l: l.number), (_("Date"), lambda l: day(l.date)),
            (_("Your GSTR-1 (taxable / GST)"), lambda l: "%s / %s" % (ret._money(l.taxable), ret._money(l.tax))),
            (_("Our record (taxable / GST)"), lambda l: "%s / %s" % (ret._money(l.books_taxable), ret._money(l.books_tax))),
            (_("What differs"), lambda l: l.differences)]
        reported = [
            (_("Type"), lambda l: types.get(l.doc_type)), (_("Number"), lambda l: l.number),
            (_("Date"), lambda l: day(l.date)), (_("Taxable value"), lambda l: ret._money(l.taxable)),
            (_("GST"), lambda l: ret._money(l.tax))]
        parts = [
            Markup("<p>%s</p>") % _("Dear %s,", self.partner_id.name or self.name),
            Markup("<p>%s</p>") % _(
                "We compared our purchase records with our GSTR-2B for %(period)s (our GSTIN: %(gstin)s) and need your "
                "help with the documents below.", period=ret.date_to.strftime("%B %Y"), gstin=ret.gstin),
            self._email_table(pick("not_in_2b"), _(
                "Not in our GSTR-2B. Please report them in your next GSTR-1, or tell us the period you reported them in:"),
                books),
            self._email_table(pick("difference"), _(
                "Reported with different details. Please check, and amend them if the mistake is on your side:"), both),
            self._email_table(pick("not_in_books"), _(
                "Reported by you, but we have no such document. Please send us a copy:"), reported),
            Markup("<p>%s</p>") % _("If any of these is a mistake on our side, please reply and we will correct it."),
            Markup("<p>%s<br/>%s</p>") % (_("Regards,"), ret.company_id.name),
        ]
        return Markup("").join(parts)
