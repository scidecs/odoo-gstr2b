# -*- coding: utf-8 -*-
"""Small shims so one code base installs on Odoo 17, 18, 19 and 20."""
import base64

from odoo import _, models, release

ODOO_MAJOR = int(str(release.version_info[0]).split("~")[-1].split(".")[0])

# Odoo 19+ ignores ``_sql_constraints``; ``models.Constraint`` does not exist on
# Odoo 17 and 18. Both forms yield the same PostgreSQL constraint name.
HAS_CONSTRAINT = hasattr(models, "Constraint")

# ``type='json'`` is a deprecated alias of ``jsonrpc`` since Odoo 19.
JSON_ROUTE = "jsonrpc" if ODOO_MAJOR >= 19 else "json"


def sql_constraints(namespace, *specs):
    """Declare ``(key, definition, message)`` constraints in a model body."""
    if HAS_CONSTRAINT:
        for key, definition, message in specs:
            namespace["_%s" % key] = models.Constraint(definition, message)
    else:
        namespace["_sql_constraints"] = [tuple(spec) for spec in specs]


def has_field(env, model, field):
    return field in env[model]._fields


def check_access(records, operation):
    """Raise the usual access error; ``check_access`` itself is new in Odoo 18."""
    if hasattr(models.BaseModel, "check_access"):
        records.check_access(operation)
    else:
        records.check_access_rights(operation)
        records.check_access_rule(operation)


def file_bytes(value):
    """Content of a Binary field: base64 up to Odoo 19, an object with the content itself on Odoo 20."""
    return value.content if hasattr(value, "content") else base64.b64decode(value or b"")


def translator(env):
    """The ``_`` to use in a method; ``env._`` is new in Odoo 18."""
    return env._ if hasattr(env, "_") else _
