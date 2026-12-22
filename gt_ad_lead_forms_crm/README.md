# Ad Lead Forms to CRM

Golok Technology · Odoo 20 Community · 20.0.1.0.0 · USD 79 · OPL-1
Support and demos via patelyash.gokul@gmail.com.

Read-only Meta Instant Form acquisition with a restricted submission inbox and local CRM mapping previews.

## Setup

Install gt_ad_lead_forms_crm in a Community database with CRM and Sales available. Grant the appropriate addon role separately from native CRM access. The parent CRM menu requires a native sales role. Open CRM → Ad Lead Forms → Configuration. Register the Page under its owning company, choose an active team and CRM salesperson, then register each form with its exact source keys. Archive old sources instead of changing their identity. Ready describes the mapping only. Test Connection verifies lead access separately.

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

Each Page has an administrator-only computed environment variable name GT_META_C<company id>_P<page id>. Only a deployment operator provisions the secret outside Odoo. Only the private acquisition service resolves this reference.

## Source and mapping invariants

gt.ad.connection is unique per company and Page, with a second unique index across active Pages. gt.ad.form is unique within its connection. gt.ad.form.mapping allows one active entry per exact source key and target per form. Source IDs remain decimal strings including leading zeroes. A missing campaign, ad set or ad ID stays unknown. Absence does not establish organic origin.

Mapping uses a dynamic CRM-only selection. contact_name, email_from, phone, partner_name, function, city, street and zip are explicitly reviewed writable stored fields, including native editable computed fields. A deployment extension may override _approved_custom_fields to supply reviewed, non-sensitive x_ names. No custom field is approved by default. Review semantics and side effects before approval. Relational, restricted, related, company-dependent, readonly and computed custom fields are excluded. Selection keys must match exactly. Conversion accepts char, text, boolean, signed 32-bit integer, finite decimal float, selection, ISO calendar date and UTC timestamps YYYY-MM-DDTHH:MM:SSZ. The helper returns value or a structured error without raw input. Never execute answers or accept workflow, financial or ownership assignments.

## Ingestion and privacy contract

One gt.ad.submission represents one enquiry. A database unique key on provider and external_lead_id spans companies. Verify the live provider contract before deployment. Recheck active configuration, mapping and routing at processing time. Isolate inserts in savepoints and handle only the matching unique violation as a replay. Re-read in an authorized fresh transaction if needed after a concurrent commit. Never reveal another company's submission. Serialize processing and erasure on the same parent row. Commit CRM linkage, answers, attribution and imported state atomically only after every required step succeeds. Record a sanitized failure after rollback. No generic elevated RPC.

gt.ad.submission.answer stores mapped and unmapped values as JSON arrays of 1–32 strings up to 4096 characters each and 16384 total, rendered as text. Keep raw responses out of storage and chatter. Design the privacy service to remove answers and unnecessary links before setting the erasure timestamp and terminal state. Never refill erased rows. Treat provider IDs as potentially identifying. Review applicable retention and provider obligations before retaining any minimal replay marker or deleting it. No automatic retention policy is assumed. gt.ad.sync.log uses fixed codes and messages. _expired_batch selects up to 500 completed logs before a caller-supplied cutoff. Future retention jobs must authorize and audit any cleanup and generate correlation IDs internally.

## CRM and attribution contract

Phase 3 must test action_convert_to_opportunity, convert_opportunity, merge_opportunity, _merge_opportunity and _merge_dependences in crm_lead.py plus addons/crm/wizard/crm_merge_opportunities.py action_merge. Preserve links through conversion and archive (action_archive), reconcile primary collisions before native unlink and review deletion explicitly. No merge hooks are installed. Repeated external IDs are technical duplicates. Separate IDs with matching phone or email require commercial review and can describe separate enquiries.

Each enquiry links to at most one canonical CRM record. Many enquiries can share a deal. The first accepted primary remains primary even if an older enquiry arrives late. A partial unique index permits at most one primary per deal. Additional enquiries assist without adding revenue. Lock the deal during selection. Corrections require explicit authorization, audit and one transaction.

Count each eligible confirmed sale.order once via opportunity_id, excluding quotations and cancellations. Label amount_untaxed as untaxed confirmed order value. Keep expected revenue, recognized revenue, invoices and cash separate. Group by stable external IDs, never names alone. Report separate company totals, converting to company currency using the order confirmation date and company rate. Document rate and rounding before release.

## Verification

Use a disposable database and --test-tags=/gt_ad_lead_forms_crm. Synthetic fixtures and the requests mock helper live in tests/common.py. Development-only commands, screenshots and results are in .test/. Exclude that directory from distribution.

## Meta authorization and version policy

This extension polls Page-owned Facebook and Instagram Instant Forms. It does not grant Meta access. No webhook, OAuth renewal, CRM writes or email/phone matching are included.

Use a dedicated Meta app and test Page. Arrange Page and ad account advertising access for the token issuer. Check ads_management, pages_read_engagement, pages_show_list, leads_retrieval and pages_manage_ads against the [retrieval guide](https://developers.facebook.com/docs/marketing-api/guides/lead-ads/retrieving/v2.8/). Assign the person and CRM in Leads Access Manager if access is customized. For external customer assets complete applicable App Review, advanced access, business verification and data handling requirements in the app dashboard before production. These requirements depend on app mode and use case. Do not request webhook permissions for polling alone.

The only enabled Graph version is v26.0. The [Meta changelog](https://developers.facebook.com/docs/graph-api/changelog/v27.0) identifies v27.0 as latest but lists v26.0 with an undetermined end date. Its table gives expiry dates of 2027-01-21, 2027-05-20, 2027-10-08, 2028-02-18 and 2028-07-29 for v21 through v25 respectively. Recheck version availability including Marketing API changes before deployment. Existing settings are not automatically switched. Explicitly set v26.0 on legacy Pages and test. Other versions cannot make requests.

The read-only contract uses /me?fields=id,name with a Page token, /PAGE/leadgen_forms and /FORM with id,name,status,page_id,questions, /FORM/leads and /LEAD with id,created_time,form_id,field_data. Optional fields are platform, is_organic and the id and name of each ad, adset and campaign. See [Page forms](https://developers.facebook.com/docs/graph-api/reference/page/leadgen_forms), [form SDK](https://github.com/facebook/facebook-python-business-sdk/blob/main/facebook_business/adobjects/leadgenform.py) and [lead SDK](https://github.com/facebook/facebook-python-business-sdk/blob/main/facebook_business/adobjects/lead.py). The [creation guide](https://developers.facebook.com/docs/marketing-api/guides/lead-ads/create/v2.8/) also shows a Page-prefixed question path. This client requests questions as form fields. The SDK and examples do not prove availability for a specific token or version. The version-specific question shape, nested fields, error codes, cursors, retention, app approvals and both platform responses need live confirmation.

## Operating instructions

1. In CRM → Ad Lead Forms, an integration administrator creates a connection with the exact decimal Page ID under the owning company. Set the displayed GT_META_C…_P… reference as an environment variable in the Odoo service secret manager. Use a dedicated customer Page token, restrict process access, isolate databases in separate service environments and disable wire, debug SQL and RPC payload logging. Never paste secrets into Odoo or command arguments. Restart all workers after provisioning or replacing a token. Revoke replaced credentials. The stored digest binds verification to the credential and Page. On a mismatch the next acquisition stops before transmission. Use Test Connection after every change. Token expiry is not inferred.
2. Test Connection checks Page identity, form access and a lead read on the first available form. Empty leads are valid. No forms means lead access remains untested. Resolve permission errors in Meta and retest. The ad capability indicates returned identifiers, not blanket ad account access.
3. Discover Forms. Repeat after an incomplete discovery. For an already verified Page, register a known ID manually and Refresh Questions to confirm ownership. Review the question keys and map exact keys such as email to email_from. Refresh preserves routing and mappings. Review flagged changes, correct keys and click Validate Mapping. JSON selection aliases map source strings to valid destination keys. Only text fields allow explicit newline joining. Offset timestamps convert to UTC. Preview Sample uses synthetic strings. Preview Mapping on a submission uses stored values. Revalidate Mapping updates local status without another request. Never assume a previous validation remains current after mapping edits.
4. Set history (1–90 days, default 7), overlap (0–1440 minutes, default 60), interval (15–1440 minutes) and pages per run (1–10). Enable sync on each verified form explicitly. Synchronize Leads runs one form. Synchronize Enabled Forms handles up to five within a shared time budget. A 15-minute scheduled action polls due forms. Keep Odoo scheduled workers enabled. A mapping issue leaves the record pending. Fix and revalidate locally.
5. History depends on Meta availability. No guaranteed 90-day backfill. Each scan follows next indicators from the beginning, rebuilding only validated cursors. No server time filter is assumed. The first run fixes a UTC window. Later scans start at the previous completed end minus overlap. Missing timestamps are retained as unknown and deduplicated. A temporary continuation survives bounded batches. Expired continuations restart the same window. Only exhaustion advances the completed end. Increase overlap for late arrivals. High-volume Pages may require many scans.
6. Rate limits defer all calls on the Page. Check retry time and logs. Network failures retry with bounded exponential delay, up to five attempts per scheduled sequence. After a pause correct the cause, retest when required and manually synchronize the affected form. An identity conflict requires operator investigation. Never transfer historical ownership. A failed acquisition with no canonical record is retried from its form.
7. Use Meta's lead testing tool on approved synthetic forms before release. Check Facebook and Instagram independently, single and bulk retrieval, snapshots, permissions, repeat sync, local mapping and log redaction. Stop if any production data would be involved.

## Internal contracts

services/synchronization.py provides authorized, guard, single, run, retrieve, persist and revalidate. Only call persist with the result of services/parser.py parse for the same authorized, locked form and a clean company context. For Phase 3 select pending, mapping_state ready, then revalidate current targets and permissions before processing. services/mapping.py evaluate returns readiness and rows. services/meta_client.py classify supplies fixed codes. A submission and all answers share a savepoint. Already visible replays never write. Repeatable-read races roll back the item and retry in a later transaction. Page then form row locks release on commit or rollback. Manual actions use the request transaction. Cron commits through _commit_progress between forms. Worker termination rolls back the unfinished transaction and leaves the last committed boundary intact.

Request count includes fallback calls. Page count includes decoded edge responses. Received counts lead items including excluded out-of-window items. Created and pending count new rows. Issues are a subset of new rows. Duplicates count same-source replays. Failed counts invalid or unpersisted items. Transport failures are run-level error codes. A partial failure retains successful items. Incomplete means more work remains. Limit access to answers and logs and define customer retention procedures before deployment.

