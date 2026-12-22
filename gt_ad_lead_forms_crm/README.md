# Ad Lead Forms to CRM

Golok Technology · Odoo 20 Community · 20.0.1.0.0 · USD 79 · OPL-1
Support and demos via patelyash.gokul@gmail.com.

This foundation configures Meta Pages, Facebook and Instagram Instant Forms and CRM routing. It supports historical enquiry review. There is no network client, webhook, automatic CRM creation, matching, revenue computation or scheduler.

## Setup

Install gt_ad_lead_forms_crm in a Community database with CRM and Sales available. Grant the appropriate addon role separately from native CRM access. The parent CRM menu requires a native sales role. Open CRM → Ad Lead Forms → Configuration. Register the Page under its owning company, choose an active team and CRM salesperson, then register each form with its exact source keys. Archive old sources instead of changing their identity. Ready describes the mapping only. Connection status remains Draft until verified API validation becomes available.

## Verified source

Local checkout C:/PycharmProjects/odoo20/odoo-20.0 at 296f75f32e96875088f17b95bc6ae31032cef3b1 reports Odoo Server 20.0. Paths below are relative to that checkout.

* addons/crm/models/crm_lead.py defines crm.lead, company_id, team_id, user_id and the writable contact fields below. addons/sales_team/models/crm_team.py defines crm.team.company_id. odoo/addons/base/models/res_company.py and res_users.py define res.company and res.users.company_ids and has_group.
* addons/crm/views/crm_menu_views.xml and crm_lead_views.xml provide crm.crm_menu_root and crm.crm_lead_view_form. The extension inserts a notebook page and uses native list, form and search views. No privileged drill-down.
* addons/crm/security/ir.access.csv, odoo/addons/base/models/ir_access.py and odoo/orm/domains.py implement unified permissions and the access domain operator. odoo/orm/table_objects.py provides models.Constraint and models.UniqueIndex. odoo/tests/common.py provides TransactionCase and new_test_user. Tagged tests run post_install.
* addons/sale_crm/models/sale_order.py provides sale.order.opportunity_id. addons/sale/models/sale_order.py provides state, amount_untaxed and currency_id. addons/utm/models/utm_campaign.py defines utm.campaign. No automatic UTM creation.
* Direct dependencies are crm for the inherited model and views, and sale_crm for the native order bridge. CRM brings mail and utm. All four local manifests declare LGPL-3. This separate extension uses public module interfaces and distributes no core code. Odoo lists [OPL-1](https://www.odoo.com/documentation/20.0/developer/reference/backend/module.html) as a supported license. LICENSE references the published license text. The manifest uses live_test_url for the mailto link as read by odoo/addons/base/models/ir_module.py.

## Access boundaries

| Addon group | Scope within enabled companies |
| --- | --- |
| Ad Lead Sales User | Read submissions and answers only for readable linked CRM records |
| Ad Lead Marketing Analyst | Read linked attribution without answer access or the CRM link field |
| Ad Lead Integration Manager | Read Pages, edit forms and mappings, review all enquiries including unlinked answers and sanitized logs |
| Ad Lead Integration Administrator | Inherits Manager and manages Page configuration including viewing the deployment reference |

Roles are additive. No role implies native CRM privileges. Assign only to trusted internal users. Global company domains intersect role grants on all six tables. Sales rules require a nonempty CRM link and its native read domain. Answers require parent access and independently check CRM access. Submission and answer writes and deletes have no business ACL. Exports are blocked even through nested record traversal. Read access still permits copying visible data. The CRM company guard performs a privileged existence check solely to reject inconsistent reassignment. History and counts run as the reader. Linked CRM deletion is restricted pending merge support.

Each Page has an administrator-only computed environment variable name GT_META_C<company id>_P<page id>. Only a deployment operator provisions the secret outside Odoo. No secret is read or saved here. Phase 2 must resolve only the generated name on a private, company-checked path, fail closed when absent and avoid logging headers, payloads, exception strings or tokens. Only verified success may mark a connection connected. The optional version string is syntax-checked only.

## Source and mapping invariants

gt.ad.connection is unique per company and Page, with a second unique index across active Pages. gt.ad.form is unique within its connection. gt.ad.form.mapping allows one active entry per exact source key and target per form. Source IDs remain decimal strings including leading zeroes. A missing campaign, ad set or ad ID stays unknown. Absence does not establish organic origin.

Mapping uses a dynamic CRM-only selection. contact_name, email_from, phone, partner_name, function, city, street and zip are explicitly reviewed writable stored fields, including native editable computed fields. A deployment extension may override _approved_custom_fields to supply reviewed, non-sensitive x_ names. No custom field is approved by default. Review semantics and side effects before approval. Relational, restricted, related, company-dependent, readonly and computed custom fields are excluded. Selection keys must match exactly. Conversion accepts char, text, boolean, signed 32-bit integer, finite decimal float, selection, ISO calendar date and UTC timestamps YYYY-MM-DDTHH:MM:SSZ. The helper returns value or a structured error without raw input. Never execute answers or accept workflow, financial or ownership assignments.

## Ingestion and privacy contract

One gt.ad.submission represents one enquiry. A database unique key on provider and external_lead_id spans companies. Phase 2 must verify current official Meta versions, Page permissions, authorized ownership, endpoint contracts, pagination, rate limits and error handling before live use. Recheck active configuration, mapping and routing at processing time. Isolate inserts in savepoints and handle only the matching unique violation as a replay. Re-read in an authorized fresh transaction if needed after a concurrent commit. Never reveal another company's submission. Serialize processing and erasure on the same parent row. Commit CRM linkage, answers, attribution and imported state atomically only after every required step succeeds. Record a sanitized failure after rollback. No generic elevated RPC.

gt.ad.submission.answer stores mapped and unmapped values as JSON arrays of 1–32 strings up to 4096 characters each and 16384 total, rendered as text. Keep raw responses out of storage and chatter. Design the privacy service to remove answers and unnecessary links before setting the erasure timestamp and terminal state. Never refill erased rows. Treat provider IDs as potentially identifying. Review applicable retention and provider obligations before retaining any minimal replay marker or deleting it. No automatic retention policy is assumed. gt.ad.sync.log uses fixed codes and messages. _expired_batch selects up to 500 completed logs before a caller-supplied cutoff. Phase 2 must authorize and audit any cleanup and generate correlation IDs internally.

## CRM and attribution contract

Phase 3 must test action_convert_to_opportunity, convert_opportunity, merge_opportunity, _merge_opportunity and _merge_dependences in crm_lead.py plus addons/crm/wizard/crm_merge_opportunities.py action_merge. Preserve links through conversion and archive (action_archive), reconcile primary collisions before native unlink and review deletion explicitly. No merge hooks are installed. Repeated external IDs are technical duplicates. Separate IDs with matching phone or email require commercial review and can describe separate enquiries.

Each enquiry links to at most one canonical CRM record. Many enquiries can share a deal. The first accepted primary remains primary even if an older enquiry arrives late. A partial unique index permits at most one primary per deal. Additional enquiries assist without adding revenue. Lock the deal during selection. Corrections require explicit authorization, audit and one transaction.

Count each eligible confirmed sale.order once via opportunity_id, excluding quotations and cancellations. Label amount_untaxed as untaxed confirmed order value. Keep expected revenue, recognized revenue, invoices and cash separate. Group by stable external IDs, never names alone. Report separate company totals, converting to company currency using the order confirmation date and company rate. Document rate and rounding before release.

## Verification

Use a disposable database and --test-tags=/gt_ad_lead_forms_crm. Synthetic fixtures and the requests mock helper live in tests/common.py. Development-only commands, screenshots and results are in .test/. Exclude that directory from distribution.
