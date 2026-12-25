# -*- coding: utf-8 -*-
import io
import zipfile

from odoo import fields, models
from odoo.exceptions import UserError

from ..models.compat import check_access, file_bytes, translator
from ..models import parser

MAX_FILE = 100 * 1024 * 1024
MAX_FILES = 60


class Gstr2bImport(models.TransientModel):
    _name = "gstr2b.import"
    _description = "Import GSTR-2B"

    file = fields.Binary(string="GSTR-2B File", attachment=False)
    filename = fields.Char()
    is_part = fields.Boolean(
        string="This is one part of a larger statement",
        help="Tick this for the second and later parts when one month came in several files: what is already "
             "imported for the month is kept. Otherwise the file replaces the month.")

    def _json_files(self):
        """[(name, bytes)] of the uploaded JSON, or of every JSON in the uploaded ZIP."""
        self.ensure_one()
        content = file_bytes(self.file)
        if len(content) > MAX_FILE:
            raise UserError(self.env._("The file is larger than 100 MB."))
        if content[:2] != b"PK":
            return [(self.filename or "gstr2b.json", content)]
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                members = [i for i in archive.infolist() if not i.is_dir()
                           and i.filename.lower().endswith(".json") and not i.filename.startswith("__MACOSX")]
                if not members:
                    raise parser.FileError("excel")
                if len(members) > MAX_FILES or sum(i.file_size for i in members) > MAX_FILE:
                    raise UserError(self.env._("The ZIP is too large: at most %s JSON files and 100 MB.", MAX_FILES))
                return [(i.filename.rsplit("/", 1)[-1], archive.read(i)) for i in members]
        except (zipfile.BadZipFile, RuntimeError, NotImplementedError, OSError):
            raise UserError(self.env._("The ZIP file could not be opened.")) from None

    def _error_text(self, error, name):
        _ = translator(self.env)
        if error.code == "unrecognised":
            rows = [_("Table %(table)s, document %(number)s", table=table, number=number) if number else
                    _("Table %s", table) for table, number in error.detail]
            if len(rows) > 10:
                rows = rows[:10] + [_("and %s more", len(rows) - 10)]
            return _(
                "Nothing was imported. %(file)s has parts this app does not recognise, and half a statement would make "
                "good bills look unreported:\n\n%(parts)s\n\nCheck that this is the unchanged GSTR-2B JSON file from the GST "
                "portal. If it is, send these table names (not the file) to hello@scidecs.com so we can add them.",
                file=name, parts="\n".join("- " + row for row in rows))
        return {
            "excel": _("This is not a JSON file. On the GST portal open Returns Dashboard > GSTR-2B > Download and choose "
                       "'Generate JSON file to download'. The Excel file is not supported."),
            "not_json": _("The file is not readable JSON. Download it again from the GST portal."),
            "not_2b": _("This JSON is not a GSTR-2B statement. Check that you downloaded GSTR-2B, not GSTR-1 or GSTR-2A."),
            "no_gstin": _("The file has no valid GSTIN, so it cannot be imported."),
            "no_period": _("The file has no valid return period (%s).", error.detail or "-"),
        }[error.code]

    def _company_for(self, gstin):
        companies = self.env.companies.filtered(lambda c: (c.vat or "").strip().upper() == gstin)
        if self.env.company in companies:
            return self.env.company
        if companies:
            return companies[0]
        raise UserError(self.env._(
            "The file is for GSTIN %(gstin)s. The company %(company)s has %(own)s. Switch to the right company, or "
            "correct its Tax ID.", gstin=gstin, company=self.env.company.name, own=self.env.company.vat or "-"))

    def action_import(self):
        self.ensure_one()
        check_access(self.env["gstr2b.return"], "create")
        statements = []
        name = self.filename or ""
        try:
            for name, content in self._json_files():
                statements.append((name, content, parser.parse(content)))
        except parser.FileError as error:
            raise UserError(self._error_text(error, name)) from None
        statements.sort(key=lambda s: (s[2]["period"][2:], s[2]["period"][:2]))

        returns = others = self.env["gstr2b.return"]
        for name, content, data in statements:
            company = self._company_for(data["gstin"])
            Return = self.env["gstr2b.return"].with_company(company)
            # Several files of the same month in one ZIP are parts of one statement.
            part = self.is_part or any(r.period == data["period"] and r.gstin == data["gstin"] for r in returns)
            ret, counts, reopened = Return._import_statement(company, data, part=part)
            returns |= ret
            others |= reopened
            ret.message_post(
                body=self.env._(
                    "Imported %(file)s: %(new)s new, %(changed)s changed, %(same)s unchanged, %(removed)s no longer in the file.",
                    file=name, **counts),
                attachments=[(name, content)])
        for ret in (returns | others).sorted("date_to"):
            ret._match()
        action = self.env["ir.actions.act_window"]._for_xml_id("scidecs_gstr2b.action_gstr2b_return")
        if len(returns) == 1:
            action.update(view_mode="form", views=[(False, "form")], res_id=returns.id)
        return dict(action, target="main")
