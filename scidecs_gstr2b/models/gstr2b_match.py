# -*- coding: utf-8 -*-
"""Matching. Reads vendor bills, writes only gstr2b.* records: a bill is never changed."""
from datetime import timedelta

from odoo import api, fields, models
from odoo.exceptions import UserError
from odoo.tools import format_date

from .compat import translator
from . import parser
from .gstr2b_line import HEAD_LABELS

HEADS = parser.HEADS
FIGURES = ("taxable",) + HEADS
# Bills dated this long before the oldest document are still looked at: a wrong bill date is a common mistake.
MARGIN = timedelta(days=60)
OLDEST = timedelta(days=1000)
# Tax lines carry one of these tags; which of them exist depends on the Odoo version.
TAG_PATTERNS = ("tax_tag_%s", "tax_tag_%s_rc", "tax_tag_non_itc_%s", "tax_tag_other_non_itc_%s",
                "tax_tag_non_itc_%s_rc", "tax_tag_other_non_itc_%s_rc")


class Bill:
    """Figures of one vendor bill, all positive for an ordinary bill or refund."""
    __slots__ = ("move", "id", "kind", "gstin", "number", "strict", "serial", "date", "value", "posted", "overseas",
                 "reverse_charge", "figures")

    @property
    def tax(self):
        return sum(self.figures[h] for h in HEADS)


class Gstr2bReturn(models.Model):
    _inherit = "gstr2b.return"

    # ------------------------------------------------------------------ books
    def _companies(self):
        """The company and its branches that file under the same GSTIN."""
        self.ensure_one()
        # Only ids and GSTINs of branches are read here, to refuse a match that would silently miss their bills.
        branches = self.env["res.company"].sudo().search([("id", "child_of", self.company_id.id)])
        companies = branches.filtered(
            lambda c: c == self.company_id or not c.vat or c.vat.strip().upper() == self.gstin)
        missing = companies - self.env.user.sudo().company_ids
        if missing:
            raise UserError(self.env._(
                "This GSTIN also covers these branches, which you have no access to: %s. Ask an administrator for access, "
                "or their bills would wrongly look missing.", ", ".join(missing.mapped("name"))))
        return self.env["res.company"].browse(companies.ids)

    @api.model
    def _gst_taxes(self):
        """{tax id: igst / cgst / sgst / cess} for every tax that posts GST, archived ones included."""
        heads = {}
        for head in HEADS:
            names = [p % head for p in TAG_PATTERNS] + (["tax_tag_state_cess"] if head == "cess" else [])
            for name in names:
                tag = self.env.ref("l10n_in.%s" % name, raise_if_not_found=False)
                if tag:
                    heads[tag.id] = head
        taxes = {}
        for tax in self.env["account.tax"].with_context(active_test=False).search([("type_tax_use", "!=", "sale")]):
            tags = (tax.invoice_repartition_line_ids | tax.refund_repartition_line_ids).tag_ids
            head = next((heads[t.id] for t in tags if t.id in heads), None)
            if head:
                taxes[tax.id] = head
        return taxes

    def _load_bills(self, move_ids=(), date_from=None, date_to=None):
        """{move id: Bill} for the posted and draft bills of the period window, plus ``move_ids``."""
        self.ensure_one()
        companies = self._companies()
        env = self.env(context=dict(self.env.context, allowed_company_ids=companies.ids))
        in_window = ["&", ("invoice_date", ">=", date_from), ("invoice_date", "<=", date_to)] if date_from else [
            ("id", "=", 0)]
        moves = env["account.move"].search([
            ("company_id", "in", companies.ids), ("move_type", "in", ("in_invoice", "in_refund")),
            ("state", "in", ("posted", "draft")), "|", ("id", "in", list(move_ids))] + in_window)
        taxes = self.with_env(env)._gst_taxes()
        amounts = {}
        AccountLine = env["account.move.line"]
        for move, tax, _rep, balance in AccountLine._read_group(
                [("move_id", "in", moves.ids), ("tax_line_id", "in", list(taxes))],
                ["move_id", "tax_line_id", "tax_repartition_line_id"], ["balance:sum"]):
            amounts.setdefault((move.id, tax), []).append(balance)
        base_taxes = env["account.tax"].with_context(active_test=False).search([
            "|", ("id", "in", list(taxes)), ("children_tax_ids", "in", list(taxes))])
        taxable = {move.id: balance for move, balance in AccountLine._read_group(
            [("move_id", "in", moves.ids), ("display_type", "=", "product"), ("tax_ids", "in", base_taxes.ids)],
            ["move_id"], ["balance:sum"])}

        bills = {}
        for move in moves:
            sign = 1 if move.move_type == "in_invoice" else -1
            bill = Bill()
            bill.move, bill.id = move, move.id
            bill.kind = "bill" if sign == 1 else "credit"
            bill.gstin = (move.partner_id.vat or move.commercial_partner_id.vat or "").replace(" ", "").upper()
            bill.number = (move.ref or "").strip()
            bill.strict = parser.strict_number(bill.number)
            bill.serial = parser.serial_number(bill.number)
            bill.date = move.invoice_date
            bill.value = abs(move.amount_total_signed)
            bill.posted = move.state == "posted"
            bill.overseas = move.l10n_in_gst_treatment == "overseas"
            bill.reverse_charge = False
            bill.figures = dict.fromkeys(FIGURES, 0.0)
            bill.figures["taxable"] = round(sign * taxable.get(move.id, 0.0), 2)
            bills[move.id] = bill
        for (move_id, tax), balances in amounts.items():
            bill = bills[move_id]
            sign = 1 if bill.kind == "bill" else -1
            signed = [sign * b for b in balances]
            total = sum(signed)
            if tax.l10n_in_reverse_charge:
                # Credit and liability cancel out on the bill; the tax is the credit side.
                bill.reverse_charge = True
                total = sum(b for b in signed if b > 0)
            bill.figures[taxes[tax.id]] = round(bill.figures[taxes[tax.id]] + total, 2)
        return bills

    # ------------------------------------------------------------------ comparison
    def _amounts_match(self, line, bill):
        return all(abs(line[f] - bill.figures[f]) <= self.amount_tolerance + 0.004 for f in FIGURES)

    @staticmethod
    def _days(line, bill):
        return abs((line.date - bill.date).days) if line.date and bill.date else 0

    def _differences(self, line, bill):
        """List of readable differences; empty when the two agree within the tolerances."""
        _ = translator(self.env)
        out = []
        for field, label in HEAD_LABELS:
            if abs(line[field] - bill.figures[field]) > self.amount_tolerance + 0.004:
                out.append(_("%(label)s: 2B %(statement)s, Odoo %(books)s", label=label,
                             statement="%.2f" % line[field], books="%.2f" % bill.figures[field]))
        if line.date and not bill.date or self._days(line, bill) > self.date_tolerance:
            out.append(_("Date: 2B %(statement)s, Odoo %(books)s", statement=format_date(self.env, line.date),
                         books=format_date(self.env, bill.date) if bill.date else "-"))
        if parser.strict_number(line.number) != bill.strict:
            out.append(_("Number: 2B %(statement)s, Odoo %(books)s", statement=line.number, books=bill.number or "-"))
        if line.gstin and line.gstin != bill.gstin:
            out.append(_("GSTIN: 2B %(statement)s, Odoo %(books)s", statement=line.gstin, books=bill.gstin or "-"))
        if (line.doc_type == "credit") != (bill.kind == "credit"):
            out.append(_("Type: a credit note on one side, an invoice on the other"))
        return out

    def _suggestion_score(self, line, bill):
        """0 = nothing in common worth showing. Higher is better. Only ever used for a suggestion."""
        strict = parser.strict_number(line.number)
        serial = parser.serial_number(line.number)
        days = min(self._days(line, bill), 400)
        same_amounts = bool(line.tax) and self._amounts_match(line, bill)
        same_number = strict and strict == bill.strict
        score = 0
        if line.gstin == bill.gstin:
            if same_number:
                score = 90
            elif same_amounts and days <= MARGIN.days:
                score = 80
            elif serial and serial == bill.serial and len(serial) > 1 and days <= 31:
                score = 60
        elif same_number and len(strict) >= 3:
            if not bill.gstin:
                score = 75 if same_amounts else 55
            elif line.gstin[2:12] == bill.gstin[2:12]:  # same PAN: the vendor's registration in another state
                score = 78 if same_amounts else 65
            elif same_amounts:
                score = 58
        return score and score - days / 100.0

    # ------------------------------------------------------------------ matching
    def _match(self):
        self.ensure_one()
        docs = self.line_ids.filtered("in_file")
        self._link_amendments()
        dates = [d for d in docs.mapped("date") if d] + [self.date_from]
        start = max(min(dates), self.date_to - OLDEST) - MARGIN
        bills = self._load_bills(docs.move_id.ids, start, self.date_to + MARGIN)
        posted = {i: b for i, b in bills.items() if b.posted}

        # What is fixed: links made by hand, ignored documents, bills taken by other periods.
        links = {line.id: posted[line.move_id.id] for line in docs
                 if (line.link_method == "manual" or line.ignore_reason) and line.move_id.id in posted
                 and not line.rejected}
        elsewhere = self.env["gstr2b.line"].search([
            ("in_file", "=", True), ("move_id", "in", list(posted)), ("return_id", "!=", self.id)])
        taken = {b.id for b in links.values()} | set(elsewhere.move_id.ids)

        open_docs = docs.filtered(
            lambda l: l.id not in links and not l.rejected and not l.ignore_reason
            and l.section not in parser.MANUAL_SECTIONS)

        def adopt():
            """An amendment and its original answer the same bill, whichever of them found it."""
            for line in open_docs:
                if line.id in links or not (line.original_line_id or line.amendment_ids):
                    continue
                for relative in line._family() - line:
                    bill = links.get(relative.id) if relative.return_id == self else posted.get(relative.move_id.id)
                    if bill and bill.move not in line.refused_move_ids:
                        links[line.id] = bill
                        break

        adopt()
        # Documents that were amended come last: their amendment has the right figures.
        rounds = (open_docs.filtered(lambda l: not l.amendment_ids), open_docs.filtered("amendment_ids"))

        by_number, by_serial = {}, {}
        for bill in posted.values():
            if bill.strict and bill.gstin:
                by_number.setdefault((bill.gstin, bill.kind, bill.strict), []).append(bill)
            if bill.serial and bill.gstin:
                by_serial.setdefault((bill.gstin, bill.kind, bill.serial), []).append(bill)

        def kind(line):
            return "credit" if line.doc_type == "credit" else "bill"

        def same_year(line, bill):
            return not line.date or not bill.date or self._days(line, bill) <= MARGIN.days or (
                parser.financial_year(line.date) == parser.financial_year(bill.date))

        def candidates(line, index, number):
            return [b for b in index.get((line.gstin, kind(line), number), ())
                    if b.id not in taken and b.move not in line.refused_move_ids and same_year(line, b)] if number else []

        def take(line, bill):
            links[line.id] = bill
            taken.add(bill.id)

        def order(line):
            return lambda b: (sum(abs(line[f] - b.figures[f]) for f in FIGURES), self._days(line, b), b.id)

        # 1. same number and amounts, 2. same number, 3. number written differently but everything else the same
        passes = ((True, by_number, parser.strict_number), (False, by_number, parser.strict_number),
                  (True, by_serial, parser.serial_number))
        for group in rounds:
            for exact_amounts, index, number_of in passes:
                for line in group:
                    if line.id in links:
                        continue
                    found = candidates(line, index, number_of(line.number))
                    if exact_amounts:
                        found = [b for b in found if self._amounts_match(line, b)]
                    if index is by_serial:
                        found = [b for b in found if self._days(line, b) <= self.date_tolerance]
                    if found:
                        take(line, min(found, key=order(line)))
            adopt()

        # Suggestions, best first; each bill is suggested once.
        rest = open_docs.filtered(lambda l: l.id not in links and not l.amendment_ids)
        suggestions = {}
        if rest:
            groups = {}
            for bill in posted.values():
                if bill.id in taken:
                    continue
                for group in {("g", bill.gstin), ("n", bill.strict)}:
                    if group[1]:
                        groups.setdefault((group, bill.kind), []).append(bill)
            scored = []
            for line in rest:
                refused = set(line.refused_move_ids.ids)
                near = {b.id: b for g in (("g", line.gstin), ("n", parser.strict_number(line.number)))
                        for b in groups.get((g, kind(line)), ())}
                for bill in near.values():
                    score = bill.id not in refused and self._suggestion_score(line, bill)
                    if score:
                        scored.append((-score, line.id, bill.id))
            used = set()
            for _score, line_id, bill_id in sorted(scored):
                if line_id not in suggestions and bill_id not in used:
                    suggestions[line_id] = posted[bill_id]
                    used.add(bill_id)

        drafts, doubles = {}, {}
        for bill in bills.values():
            if bill.strict and bill.gstin:
                target = doubles if bill.posted else drafts
                target.setdefault((bill.gstin, bill.kind, bill.strict), []).append(bill)
        partners = self._partners_by_gstin(docs.mapped("gstin"))
        moved = docs.filtered(lambda l: l.move_id and l.move_id.id != (links[l.id].id if l.id in links else False))
        moved.write({"move_id": False})
        for line in docs.with_context(gstr2b_matching=True):
            same = (line.gstin, kind(line), parser.strict_number(line.number))
            line._set_result(
                links.get(line.id), suggestions.get(line.id), partners.get(line.gstin),
                drafts.get(same, []), doubles.get(same, []))
        self._sync_books_lines(bills, suggested={b.id for b in suggestions.values()})
        (self | elsewhere.return_id | docs.original_line_id.return_id)._update_followups()
        self.matched_on = fields.Datetime.now()

    def _link_amendments(self):
        """Find the original of every amended document of the company; either may have been imported first."""
        Line = self.env["gstr2b.line"]
        amended = Line.search([("company_id", "=", self.company_id.id), ("amendment", "=", True),
                               ("original_line_id", "=", False), ("return_id.gstin", "=", self.gstin)])
        for line in amended.sorted(lambda l: (l.return_id.date_to, l.id)):
            if not line.original_number:
                continue
            same = Line.search([
                ("company_id", "=", self.company_id.id), ("return_id.gstin", "=", self.gstin), ("in_file", "=", True),
                ("gstin", "=", line.gstin), ("doc_type", "=", line.original_type or line.doc_type),
                ("number", "=ilike", line.original_number.replace("\\", "\\\\").replace("%", r"\%").replace("_", r"\_")),
                ("id", "!=", line.id), ("rejected", "=", False), ("return_id.date_to", "<=", line.return_id.date_to),
                ("amendment_ids", "=", False)])
            if line.original_date:
                same = same.filtered(lambda l: l.date and parser.financial_year(l.date) == parser.financial_year(
                    line.original_date))
            # Not a later amendment of this very line, and the most recent one when it was amended before.
            same = (same - line._family()).filtered(
                lambda l: not l.amendment or (l.return_id.date_to, l.id) < (line.return_id.date_to, line.id))
            if same:
                line.original_line_id = same.sorted(lambda l: (l.return_id.date_to, l.amendment, l.id))[-1]
                original = line.original_line_id
                if original.return_id != self and original.status != "ignored":
                    original.status = "rejected" if original.rejected else "amended"

    def _partners_by_gstin(self, gstins):
        found = {}
        for partner in self.env["res.partner"].search(
                [("vat", "in", list({g for g in gstins if g})), ("company_id", "in", (False, self.company_id.id))],
                order="parent_id desc, id desc"):
            found[partner.vat] = partner  # the last one wins: a company before its contacts, the oldest first
        return found

    # ------------------------------------------------------------------ bills without a document
    def _sync_books_lines(self, bills, suggested):
        """Keep one line per bill of this period that has GST and is not linked in this statement."""
        Line = self.env["gstr2b.line"]
        here = set(self.line_ids.filtered("in_file").move_id.ids) | suggested
        linked_elsewhere = {}
        for line in Line.search([("in_file", "=", True), ("move_id", "in", list(bills)), ("return_id", "!=", self.id)]):
            linked_elsewhere[line.move_id.id] = line
        current = {line.move_id.id: line for line in self.line_ids if not line.in_file}
        create = []
        for bill in bills.values():
            if not (bill.posted and bill.date and self.date_from <= bill.date <= self.date_to):
                continue
            if bill.id in here or not bill.tax or bill.overseas or (bill.reverse_charge and not bill.gstin):
                continue
            other = linked_elsewhere.get(bill.id)
            line = current.pop(bill.id, Line)
            vals = dict(
                Line._books_vals(bill),
                status="ignored" if line.ignore_reason else "other_period" if other else "not_in_2b",
                note=self.env._("Found in %s", other.return_id.name) if other else (
                    False if bill.gstin else self.env._("The vendor has no GSTIN in Odoo, so it cannot be matched by GSTIN.")),
                gstin=bill.gstin or False, vendor_name=bill.move.commercial_partner_id.name,
                partner_id=bill.move.commercial_partner_id.id, move_id=bill.id,
                doc_type="credit" if bill.kind == "credit" else "invoice")
            if line:
                line.write({k: v for k, v in vals.items() if line._changed(k, v)})
            else:
                create.append(dict(vals, return_id=self.id, in_file=False, key="bill|%s" % bill.id))
        Line.browse([line.id for line in current.values()]).unlink()
        Line.create(create)
        # The same bill may be waiting in the statement of another period.
        waiting = Line.search([("in_file", "=", False), ("return_id", "!=", self.id), ("company_id", "=", self.company_id.id),
                               ("status", "in", ("not_in_2b", "other_period"))])
        linked = {line.move_id.id: line for line in Line.search(
            [("in_file", "=", True), ("move_id", "in", waiting.move_id.ids)])}
        for line in waiting:
            other = linked.get(line.move_id.id)
            status = "other_period" if other else "not_in_2b"
            if line.status != status:
                line.write({"status": status, "note": self.env._("Found in %s", other.return_id.name) if other else False})
        if waiting:
            waiting.return_id._update_followups()

    # ------------------------------------------------------------------ vendors to contact
    def _update_followups(self):
        Followup = self.env["gstr2b.followup"]
        for ret in self:
            groups = {}
            for line in ret.line_ids:
                if line.status in ("not_in_2b", "difference", "not_in_books"):
                    key = line.gstin or "partner-%s" % line.partner_id.id
                    groups.setdefault(key, self.env["gstr2b.line"])
                    groups[key] |= line
            existing = {f.key: f for f in ret.followup_ids}
            for key, lines in groups.items():
                partner = lines.partner_id[:1]
                vals = {"name": partner.name or lines[0].vendor_name or key, "gstin": lines[0].gstin,
                        "partner_id": partner.id}
                followup = existing.pop(key, None)
                if followup:
                    if followup.line_ids != lines and followup.state == "done" and lines - followup.line_ids:
                        vals["state"] = "todo"
                    followup.write({k: v for k, v in vals.items() if (followup[k].id if k == "partner_id" else followup[k]) != v})
                else:
                    followup = Followup.create(dict(vals, key=key, return_id=ret.id))
                (followup.line_ids - lines).write({"followup_id": False})
                (lines - followup.line_ids).write({"followup_id": followup.id})
            for followup in existing.values():
                followup.line_ids.write({"followup_id": False})
                # Keep the ones a user worked on: their emails are in the chatter.
                if followup.state == "todo":
                    followup.unlink()
                else:
                    followup.state = "done"


class Gstr2bLine(models.Model):
    _inherit = "gstr2b.line"

    @api.model
    def _books_vals(self, bill):
        vals = {"books_%s" % f: bill.figures[f] if bill else 0.0 for f in FIGURES}
        vals.update(books_number=(bill.number or bill.move.name) if bill else False, books_date=bill.date if bill else False,
                    books_value=bill.value if bill else 0.0)
        return vals

    def _changed(self, name, value):
        field = self._fields[name]
        if field.type == "many2one":
            return (self[name].id or False) != (value or False)
        return self._differs(name, value)

    def _set_result(self, bill, suggestion, partner, drafts, doubles):
        """Write the outcome for one document of the statement."""
        self.ensure_one()
        _ = translator(self.env)
        ret = self.return_id
        differences, note = [], False
        shown = bill or suggestion
        if shown and self.section not in parser.MANUAL_SECTIONS:
            differences = ret._differences(self, shown)
        if self.ignore_reason:
            status = "ignored"
        elif self.rejected:
            status = "rejected"
        elif self.amendment_ids.filtered(lambda l: not l.rejected):
            status = "amended"
            later = self.amendment_ids[-1:]
            note = _("Amended by %(number)s in %(statement)s", number=later.number, statement=later.return_id.name)
        elif bill:
            status = "difference" if differences else "matched"
        elif self.section in parser.MANUAL_SECTIONS:
            status = "manual_check"
        elif suggestion:
            status = "possible"
        else:
            status = "not_in_books"
            if drafts:
                note = _("Draft bill with this number: %s. Post it, then match again.", drafts[0].move.display_name)
        if bill and not note:
            others = [b for b in doubles if b.id != bill.id]
            if others:
                note = _("Another bill has the same number: %s. Check for a duplicate.", others[0].move.display_name)
        if self.amendment and not note:
            note = _("Amends %(number)s of %(date)s", number=self.original_number or "-",
                     date=format_date(self.env, self.original_date) if self.original_date else "-")
        partner = (bill.move.commercial_partner_id if bill else partner) or self.env["res.partner"]
        vals = dict(
            self._books_vals(shown), status=status, note=note, differences="; ".join(differences) or False,
            move_id=bill.id if bill else False, suggested_move_id=suggestion.id if suggestion else False,
            link_method=(self.link_method or "auto") if bill else False, partner_id=partner.id)
        vals = {k: v for k, v in vals.items() if self._changed(k, v)}
        if vals:
            self.write(vals)
