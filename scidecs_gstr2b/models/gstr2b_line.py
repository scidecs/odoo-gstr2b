# -*- coding: utf-8 -*-
from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError

from . import parser
from .compat import sql_constraints

STATUSES = [
    ("difference", "Matched with Differences"),
    ("possible", "Possible Match"),
    ("not_in_books", "In 2B, Not in Books"),
    ("not_in_2b", "In Books, Not in 2B"),
    ("manual_check", "Check by Hand"),
    ("matched", "Matched"),
    ("other_period", "In Another Period's 2B"),
    ("amended", "Replaced by Amendment"),
    ("rejected", "Rejected in IMS"),
    ("ignored", "Ignored"),
]
IGNORE_REASONS = [
    ("claimed", "Credit already taken in another period"),
    ("not_claimed", "Credit will not be claimed (blocked or personal)"),
    ("not_ours", "Not our purchase"),
    ("vendor", "Vendor will correct it"),
    ("duplicate", "Duplicate"),
    ("other", "Other"),
]
HEAD_LABELS = (("taxable", "Taxable"), ("igst", "IGST"), ("cgst", "CGST"), ("sgst", "SGST"), ("cess", "Cess"))


class Gstr2bLine(models.Model):
    """One row of the reconciliation: a document of the statement, with or without a bill, or a bill alone."""
    _name = "gstr2b.line"
    _description = "GSTR-2B Reconciliation Line"
    _order = "vendor_name, sort_date, id"
    _rec_name = "display_number"

    return_id = fields.Many2one("gstr2b.return", string="Statement", required=True, ondelete="cascade", index=True,
                                readonly=True)
    company_id = fields.Many2one(related="return_id.company_id", store=True, index=True)
    currency_id = fields.Many2one(related="company_id.currency_id")
    in_file = fields.Boolean(string="In 2B", readonly=True)
    key = fields.Char(readonly=True, index=True)
    status = fields.Selection(STATUSES, required=True, default="not_in_books", readonly=True, index=True)
    link_method = fields.Selection([("auto", "Automatic"), ("manual", "By hand")], string="Linked", readonly=True)
    differences = fields.Char(readonly=True)
    note = fields.Char(string="Hint", readonly=True)
    ignore_reason = fields.Selection(IGNORE_REASONS, readonly=True)
    ignore_note = fields.Char(readonly=True)

    # Vendor
    gstin = fields.Char(string="GSTIN", readonly=True, index=True)
    vendor_name = fields.Char(string="Vendor", readonly=True)
    partner_id = fields.Many2one("res.partner", string="Vendor in Odoo", readonly=True)
    display_number = fields.Char(string="Number", compute="_compute_display_number", store=True)
    sort_date = fields.Date(string="Document Date", compute="_compute_display_number", store=True)

    # Statement side
    section = fields.Selection([
        ("b2b", "B2B"), ("b2ba", "B2BA (amended)"), ("cdnr", "CDNR"), ("cdnra", "CDNRA (amended)"),
        ("ecom", "ECO"), ("ecoma", "ECOA (amended)"), ("isd", "ISD"), ("isda", "ISDA (amended)"),
        ("impg", "IMPG"), ("impgsez", "IMPGSEZ")], string="2B Table", readonly=True)
    doc_type = fields.Selection([
        ("invoice", "Invoice"), ("credit", "Credit Note"), ("debit", "Debit Note"), ("isd", "ISD Invoice"),
        ("isd_credit", "ISD Credit Note"), ("boe", "Bill of Entry")], string="Type", readonly=True)
    number = fields.Char(string="Number in 2B", readonly=True)
    date = fields.Date(string="Date in 2B", readonly=True)
    value = fields.Monetary(string="Invoice Value in 2B", readonly=True)
    taxable = fields.Monetary(string="Taxable in 2B", readonly=True)
    igst = fields.Monetary(string="IGST in 2B", readonly=True)
    cgst = fields.Monetary(string="CGST in 2B", readonly=True)
    sgst = fields.Monetary(string="SGST in 2B", readonly=True)
    cess = fields.Monetary(string="Cess in 2B", readonly=True)
    tax = fields.Monetary(string="GST in 2B", compute="_compute_tax", store=True)
    # Signed figures: what lists and the statement add up, so that a credit note is subtracted.
    tax_signed = fields.Monetary(string="GST in 2B (signed)", compute="_compute_tax", store=True)
    taxable_signed = fields.Monetary(string="Taxable in 2B (signed)", compute="_compute_tax", store=True)
    tax_effect = fields.Monetary(
        string="Effect on ITC", compute="_compute_tax_effect", store=True,
        help="GST of the document with its sign: credit notes are negative, an amendment counts for the change "
             "against its original.")
    reverse_charge = fields.Boolean(readonly=True)
    place_of_supply = fields.Char(string="Place of Supply (code)", readonly=True)
    port_code = fields.Char(readonly=True)
    itc_available = fields.Selection([("yes", "Yes"), ("no", "No"), ("other", "Other")], string="ITC Available",
                                     readonly=True, help="As given in the GSTR-2B file.")
    itc_reason = fields.Char(string="ITC Reason", readonly=True)
    ims_status = fields.Char(string="IMS Status (code)", readonly=True, help="The code in the file, unchanged.")
    irn = fields.Char(string="IRN", readonly=True)
    supplier_period = fields.Char(string="Vendor's Return Period", readonly=True)
    supplier_filed_on = fields.Date(string="Vendor Filed On", readonly=True)
    rejected = fields.Boolean(readonly=True)

    # Amendments
    amendment = fields.Boolean(readonly=True)
    original_number = fields.Char(readonly=True)
    original_date = fields.Date(readonly=True)
    original_type = fields.Char(readonly=True)
    original_line_id = fields.Many2one("gstr2b.line", string="Amends", readonly=True, ondelete="set null", index=True)
    amendment_ids = fields.One2many("gstr2b.line", "original_line_id", string="Amended By", readonly=True)

    # Books side: a copy of the figures at the last match, so the comparison can be read later
    move_id = fields.Many2one("account.move", string="Bill", readonly=True, ondelete="set null", index=True)
    suggested_move_id = fields.Many2one("account.move", string="Suggested Bill", readonly=True, ondelete="set null")
    refused_move_ids = fields.Many2many("account.move", "gstr2b_line_refused_move_rel", "line_id", "move_id",
                                        string="Not These Bills", readonly=True)
    books_number = fields.Char(string="Number in Odoo", readonly=True)
    books_date = fields.Date(string="Date in Odoo", readonly=True)
    books_value = fields.Monetary(string="Total in Odoo", readonly=True)
    books_taxable = fields.Monetary(string="Taxable in Odoo", readonly=True)
    books_igst = fields.Monetary(string="IGST in Odoo", readonly=True)
    books_cgst = fields.Monetary(string="CGST in Odoo", readonly=True)
    books_sgst = fields.Monetary(string="SGST in Odoo", readonly=True)
    books_cess = fields.Monetary(string="Cess in Odoo", readonly=True)
    books_tax = fields.Monetary(string="GST in Odoo", compute="_compute_tax", store=True)
    books_tax_signed = fields.Monetary(string="GST in Odoo (signed)", compute="_compute_tax", store=True)
    books_taxable_signed = fields.Monetary(string="Taxable in Odoo (signed)", compute="_compute_tax", store=True)
    followup_id = fields.Many2one("gstr2b.followup", readonly=True, ondelete="set null", index=True)

    sql_constraints(locals(), (
        "key_uniq", "unique(return_id, key)", "This document is already in the statement."))

    # ------------------------------------------------------------------ computes
    @api.depends("number", "books_number", "date", "books_date")
    def _compute_display_number(self):
        for line in self:
            line.display_number = line.number or line.books_number or "/"
            line.sort_date = line.date or line.books_date

    @api.depends("igst", "cgst", "sgst", "cess", "books_igst", "books_cgst", "books_sgst", "books_cess", "doc_type",
                 "taxable", "books_taxable")
    def _compute_tax(self):
        for line in self:
            line.tax = line.igst + line.cgst + line.sgst + line.cess
            line.books_tax = line.books_igst + line.books_cgst + line.books_sgst + line.books_cess
            sign = line._sign()
            line.tax_signed, line.books_tax_signed = sign * line.tax, sign * line.books_tax
            line.taxable_signed, line.books_taxable_signed = sign * line.taxable, sign * line.books_taxable

    @api.depends("tax", "doc_type", "amendment", "in_file", "original_line_id.tax", "original_line_id.doc_type")
    def _compute_tax_effect(self):
        for line in self:
            effect = line._sign() * line.tax if line.in_file else 0.0
            if line.amendment:
                original = line.original_line_id
                effect = effect - original._sign() * original.tax if original else 0.0
            line.tax_effect = effect

    def _sign(self):
        return -1 if self.doc_type in ("credit", "isd_credit") else 1

    # ------------------------------------------------------------------ import helpers
    @api.model
    def _itc_reason_text(self, code):
        # The advisory (point 11) names exactly these two cases.
        return {
            "P": self.env._("Vendor and place of supply are in the same state, you are in another state"),
            "C": self.env._("Reported after the time limit of section 16(4)"),
        }.get(code.upper(), code)

    @api.model
    def _vals_from_document(self, doc):
        code = doc["itc_code"]
        available = {"Y": "yes", "N": "no"}.get(code, "other")
        reason = self._itc_reason_text(doc["itc_reason_code"]) or (code if available == "other" else False)
        if doc["doc_type"] == "boe" and not code:
            # GSTR-2B lists imports only under "ITC available" (table 3, part A, section IV).
            available, reason = "yes", self.env._("Import: the file has no yes/no flag for it")
        return {
            "in_file": True,
            "key": doc["key"],
            "amendment": doc["section"] in parser.AMENDED_SECTIONS,
            "itc_available": available,
            "itc_reason": reason,
            **{name: doc[name] or False for name in (
                "gstin", "vendor_name", "number", "date", "original_number", "original_date", "original_type",
                "place_of_supply", "port_code", "ims_status", "irn", "supplier_period", "supplier_filed_on")},
            **{name: doc[name] for name in (
                "section", "doc_type", "rejected", "reverse_charge", "value", "taxable", "igst", "cgst", "sgst", "cess")},
        }

    @api.model
    def _figure_fields(self):
        return {"number", "date", "taxable", "igst", "cgst", "sgst", "cess", "itc_available", "rejected"}

    def _differs(self, name, value):
        current = self[name]
        if self._fields[name].type == "monetary":
            return abs((current or 0.0) - (value or 0.0)) > 0.004
        return (current or False) != (value or False)

    # ------------------------------------------------------------------ checks
    @api.constrains("move_id")
    def _check_one_document_per_bill(self):
        """A bill answers one document. Only an amendment may share the bill of its original."""
        if self.env.context.get("gstr2b_matching"):  # the matcher hands out each bill once, and checks per line are slow
            return
        for line in self.filtered(lambda l: l.in_file and l.move_id):
            family = line._family()
            other = self.search([("move_id", "=", line.move_id.id), ("in_file", "=", True),
                                 ("id", "not in", family.ids)], limit=1)
            if other:
                raise ValidationError(self.env._(
                    "Bill %(bill)s is already linked to %(number)s in %(statement)s. Unlink it there first.",
                    bill=line.move_id.display_name, number=other.number, statement=other.return_id.name))

    def _family(self):
        """This document with everything it amends and everything that amends it."""
        family = todo = self
        while todo:
            todo = (todo.original_line_id | todo.amendment_ids) - family
            family |= todo
        return family

    # ------------------------------------------------------------------ user actions
    def _check_can_change(self):
        self.return_id._check_editable()

    def action_confirm(self):
        """Accept the suggested bill."""
        self._check_can_change()
        for line in self:
            if line.status != "possible" or not line.suggested_move_id:
                raise UserError(self.env._("%s has no suggested bill to confirm.", line.display_number))
            line._link(line.suggested_move_id)
        return True

    def action_refuse(self):
        """The suggested bill is not the right one: do not suggest it again."""
        self._check_can_change()
        for line in self:
            if line.status == "possible" and line.suggested_move_id:
                line.refused_move_ids |= line.suggested_move_id
        self.return_id.action_match()
        return True

    def action_unlink_bill(self):
        self._check_can_change()
        for line in self.filtered(lambda l: l.in_file and l.move_id):
            line.refused_move_ids |= line.move_id
            line.write({"move_id": False, "link_method": False})
        self.return_id.action_match()
        return True

    def action_restore(self):
        """Undo "ignore"."""
        self._check_can_change()
        self.write({"ignore_reason": False, "ignore_note": False})
        self.return_id.action_match()
        return True

    def action_link_wizard(self):
        self.ensure_one()
        self._check_can_change()
        return {
            "type": "ir.actions.act_window", "res_model": "gstr2b.link", "view_mode": "form", "target": "new",
            "name": self.env._("Link a bill") if self.in_file else self.env._("Link to a 2B document"),
            "context": {"default_line_id": self.id},
        }

    def action_ignore_wizard(self):
        self._check_can_change()
        return {
            "type": "ir.actions.act_window", "res_model": "gstr2b.ignore", "view_mode": "form", "target": "new",
            "name": self.env._("Ignore"), "context": {"default_line_ids": [(6, 0, self.ids)]},
        }

    def action_open_bill(self):
        self.ensure_one()
        move = self.move_id or self.suggested_move_id
        if not move:
            raise UserError(self.env._("There is no bill on this line."))
        return {"type": "ir.actions.act_window", "res_model": "account.move", "view_mode": "form", "res_id": move.id}

    def _link(self, move):
        """Link a bill by hand. The bill itself is never changed."""
        self.ensure_one()
        if not self.in_file:
            raise UserError(self.env._("Link from the 2B document, not from the bill."))
        if move.state != "posted" or move.move_type not in ("in_invoice", "in_refund"):
            raise UserError(self.env._("Only a posted vendor bill or refund can be linked."))
        if move.company_id not in self.return_id._companies():
            raise UserError(self.env._("The bill belongs to another company."))
        self.write({
            "move_id": move.id, "link_method": "manual", "suggested_move_id": False,
            "refused_move_ids": [(3, move.id)], "ignore_reason": False, "ignore_note": False,
        })
        self.return_id._match()
