# -*- coding: utf-8 -*-
from odoo import _
from odoo import fields, models
from odoo.exceptions import UserError

from ..models.gstr2b_line import IGNORE_REASONS


class Gstr2bIgnore(models.TransientModel):
    _name = "gstr2b.ignore"
    _description = "Ignore GSTR-2B Lines"

    line_ids = fields.Many2many("gstr2b.line", required=True)
    reason = fields.Selection(IGNORE_REASONS, required=True)
    note = fields.Char()

    def action_ignore(self):
        self.ensure_one()
        self.line_ids._check_can_change()
        if self.reason == "other" and not (self.note or "").strip():
            raise UserError(_("Write a short note for the reason 'Other'."))
        self.line_ids.write({"ignore_reason": self.reason, "ignore_note": self.note})
        self.line_ids.return_id.action_match()
        return {"type": "ir.actions.act_window_close"}
