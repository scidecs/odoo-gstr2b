# GSTR-2B Reconciliation

Compare your Odoo vendor bills with the GSTR-2B statement from the GST portal. Free, LGPL-3, for Odoo 17, 18, 19 and 20,
Community and Enterprise. **Not yet tried with a real file from the GST portal.** Published by [Scidecs](https://www.scidecs.com).

## What it does

- Imports the GSTR-2B **JSON** file (or a ZIP of several) for a month. Importing again updates, it never duplicates.
- Compares every document with posted vendor bills and refunds by GSTIN, number, date, taxable value, IGST, CGST, SGST and cess.
- Sorts the result: matched, matched with differences, possible match, in 2B but not in books, in books but not in 2B.
- Handles amendments (B2BA, CDNRA, ECOA, ISDA): linked to their original, and only the change counts in the ITC figure.
- Shows ITC availability and the reason exactly as the file gives them.
- Lets you confirm or refuse a suggestion, link, unlink, and ignore with a reason. These decisions survive a new match.
- Lists what to ask each vendor, with an email draft. You review it and press Send; the app never sends by itself.
- Exports everything to Excel.
- Only reads your bills. It never changes a bill, a tax or a payment, and does not file anything.

## Install and use

1. Copy `scidecs_gstr2b` into your addons folder, restart Odoo, update the apps list and install the app. It needs
   Odoo's own `l10n_in` (Indian accounting).
2. Set your company's Tax ID to the GSTIN you file with, and the GSTIN of your vendors on their contacts.
3. GST portal: *Returns Dashboard > GSTR-2B > Download > Generate JSON file to download*.
4. Odoo: *GSTR-2B > Import*, choose the file, press *Import and Match*.
5. Work through the result, correct bills in Accounting where needed, then press *Match Again*.

Who can use it: *Invoicing* users can import and match; *read-only* accounting users can look; accounting *administrators* can delete a statement.

## How matching works

| Step | Rule | Result |
|---|---|---|
| 1 | Same GSTIN, type and number (separators and capitals ignored), same financial year or within 60 days | Linked. *Matched* when date and all amounts are within the tolerances, else *Matched with differences* |
| 2 | Same GSTIN, same running number (financial year and leading zeros dropped), same amounts and date | Linked, shown as a difference in the number |
| 3 | Same amounts and vendor, or same number with no GSTIN / another GSTIN | *Possible match*: you decide |

Default tolerances: 1.00 per amount and 3 days. Change them on the statement (*Matching Settings*). A credit note is only
compared with vendor refunds. Bills without GST and bills from overseas vendors are not expected in GSTR-2B, so they are not listed as missing.

## Limits

- **It has not been tried with a real GSTR-2B file from the GST portal.** All tests use files we made ourselves. Try one month and compare the totals with the portal.
- A file with a table, date or amount the app does not recognise is refused as a whole and the message names the part. Nothing is imported half.
- The portal's Excel file is not supported: its column layout could not be confirmed.
- Imports (IMPG, IMPGSEZ) and ISD credit are listed for a check by hand, not matched automatically.
- The import amendment tables added from October 2025 and the Rule 37A reversal summary are not read. A file that has import amendments is therefore refused; for a file with the reversal summary the app shows a note.
- One GSTR-2B document links to one bill. If you split an invoice over several bills, use *Ignore* with a note.
- The app does not connect to the GST portal or IMS, does not decide whether you may claim credit, and does not fill GSTR-3B.
- Bills need Odoo's Indian GST taxes: home-made taxes without the GST tags count as zero GST.

## Where the field names come from

Meaning of the tables, periods and ITC flags, from GSTN:
[GSTR-2B advisory](https://tutorial.gst.gov.in/offlineutilities/returns/GSTR2B/GSTR-2B_Advisory.pdf),
[manual](https://tutorial.gst.gov.in/userguide/returns/Manual_gstr2b.htm),
[FAQ](https://tutorial.gst.gov.in/userguide/returns/FAQ_gstr2b.htm).

GSTN's API page (developer.gst.gov.in) with the JSON keys could not be opened, so the **keys are not confirmed from an
official GSTN page**. They were cross-checked between independent sources instead:

- the GSTR-2B test files of [India Compliance](https://github.com/resilient-tech/india-compliance) (API versions 3 and 4), for all tables;
- a [published fixture](https://github.com/pankajkumar-codes/distributor-saas/pull/610) that its author says copies the shape of a real October 2026 portal download, for B2B and CDNR.

ITC reason codes `P` and `C` are India Compliance's reading and agree with the two cases in point 11 of the advisory. Any other code is shown unchanged, and so is the IMS status code.

## Together with Odoo Enterprise

Enterprise `l10n_in_reports` has its own GSTR-2B matching through a GST service provider. This app uses its own models
(`gstr2b.*`), adds no fields to bills or companies and overrides nothing in Odoo.

## Development

`python3 scripts/make_series.py <17|18|19|20> <folder>` writes the module for one Odoo version. Tests: `--test-tags /scidecs_gstr2b`.

## Usage reporting and update alerts

After an install or upgrade from Apps, an administrator is asked once for an email or phone number for update alerts and set-up help. *Skip* sends no contact details and you are not asked again. The daily usage report is separate: see it, or turn it off, in Updates & Alerts.

The app checks once a day for updates and critical fixes and shows them in *GSTR-2B > Updates & Alerts*. The daily report
contains an install ID, the Odoo address, company names and country, Odoo and app versions, user counts,
record counts for this app and an alert contact if you entered one. Never GSTINs, vendors, invoices, amounts or the GSTR-2B file.
Turn it off on the same screen. Each administrator gets one to-do per new version, removed after the upgrade.
