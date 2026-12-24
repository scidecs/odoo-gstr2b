# -*- coding: utf-8 -*-
{
    "name": "GSTR-2B Reconciliation",
    "summary": "Match your purchase bills with GSTR-2B",
    "description": """
GSTR-2B Reconciliation
======================
Match your purchase bills with GSTR-2B. Free, for Odoo 18, 19 and 20, Community and Enterprise.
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
        "views/menus.xml",
        "data/scidecs_usage_data.xml",
    ],
    "images": ["static/description/cover.png"],
    "application": True,
    "installable": True,
    "auto_install": False,
}
