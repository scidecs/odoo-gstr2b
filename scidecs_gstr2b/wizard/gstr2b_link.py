# -*- coding: utf-8 -*-
from odoo import _
from odoo import api, fields, models
from odoo.exceptions import UserError


class Gstr2bLink(models.TransientModel):
    _name = "gstr2b.link"
    _description = "Link a Bill to a GSTR-2B Document"

    line_id = fields.Many2one("gstr2b.line", required=True, readonly=True)
    in_file = fields.Boolean(related="line_id.in_file")
    company_id = fields.Many2one(related="line_id.company_id")
    return_id = fields.Many2one(related="line_id.return_id")
    partner_id = fields.Many2one("res.partner", string="Vendor", help="Only narrows the list of bills.")
    move_id = fields.Many2one("account.move", string="Bill")
    document_id = fields.Many2one("gstr2b.line", string="2B Document")

    @api.model
    def default_get(self, fields_list):
        values = super().default_get(fields_list)
        line = self.env["gstr2b.line"].browse(values.get("line_id") or self.env.context.get("default_line_id"))
        if line and "partner_id" in fields_list:
            values["partner_id"] = line.partner_id.id
        if line and "move_id" in fields_list and line.suggested_move_id:
            values["move_id"] = line.suggested_move_id.id
        return values

    def action_link(self):
        self.ensure_one()
        self.line_id._check_can_change()
        if self.in_file:
            if not self.move_id:
                raise UserError(_("Choose the bill."))
            self.line_id._link(self.move_id)
        else:
            if not self.document_id:
                raise UserError(_("Choose the 2B document."))
            self.document_id._link(self.line_id.move_id)
        return {"type": "ir.actions.act_window_close"}
