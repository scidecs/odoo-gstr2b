# -*- coding: utf-8 -*-
{
    "name": "GSTR-2B Reconciliation",
    "summary": "Match your purchase bills with GSTR-2B",
    "description": """
GSTR-2B Reconciliation
======================
Import the GSTR-2B JSON file from the GST portal and compare it with your vendor bills and refunds: matched, different,
missing in your books, missing in GSTR-2B. Amendments, credit notes, ITC availability, an Excel export and a ready email
draft per vendor. Your bills are only read, never changed. Free, for Odoo 17, 18, 19 and 20, Community and Enterprise.

Not yet tried with a real file from the GST portal: tested with files we made ourselves. Compare your first month with the
portal. A file the app does not recognise is refused with a clear message, never imported in part.
""",
    "version": "19.0.1.0.0",
    "category": "Accounting",
    "author": "Scidecs",
    "maintainer": "Scidecs",
    "website": "https://www.scidecs.com/contact?source=odoo-store-gstr2b",
    "support": "hello@scidecs.com",
    "license": "LGPL-3",
    "depends": ["account", "mail", "l10n_in"],
    "data": [
        "security/ir.model.access.csv",
        "security/ir_rule_data.xml",
        "views/gstr2b_return_views.xml",
        "views/gstr2b_line_views.xml",
        "views/gstr2b_followup_views.xml",
        "views/gstr2b_wizard_views.xml",
        "views/menus.xml",
        "data/scidecs_usage_data.xml",
    ],
    "images": ["static/description/cover.png"],
    "application": True,
    "installable": True,
    "auto_install": False,
}
