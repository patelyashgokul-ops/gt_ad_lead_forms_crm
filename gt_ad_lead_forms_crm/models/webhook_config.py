import secrets
import time
from collections import Counter
from datetime import timedelta

from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError

from .policy import ADMIN, Identity, RestrictedExport, sanitized
from ..services import synchronization as sync, webhook
from ..services.meta_client import Failure, credential


class WebhookConfig(Identity, RestrictedExport, models.Model):
    _name = 'gt.ad.webhook.config'
    _description = 'Meta Webhook'
    _fixed = ('company_id', 'external_app_id', 'endpoint_key')
    _managed = ('verification_key', 'verified_at', 'authenticated_at', 'last_disposition')

    name = fields.Char(required=True)
    enabled = fields.Boolean()
    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company)
    external_app_id = fields.Char(required=True, string='Meta App ID')
    endpoint_key = fields.Char(required=True, readonly=True, copy=False, exportable=False)
    verification_key = fields.Char(groups='base.group_no_one', copy=False, exportable=False)
    verified_at = fields.Datetime(readonly=True, copy=False)
    authenticated_at = fields.Datetime(readonly=True, copy=False)
    last_disposition = fields.Char(readonly=True, copy=False)
    callback_url = fields.Char(compute='_health')
    references = fields.Char(compute='_health', exportable=False)
    health = fields.Char(compute='_health')
    queue_summary = fields.Text(compute='_health')
    connection_ids = fields.One2many('gt.ad.connection', 'webhook_id', readonly=True)
    _app = models.Constraint('UNIQUE(external_app_id)', 'App already registered.')
    _key = models.Constraint('UNIQUE(endpoint_key)')

    def _prepare_create_values(self, vals_list):
        values = super()._prepare_create_values(vals_list)
        for vals in values:
            vals['endpoint_key'] = secrets.token_hex(24)
            if not vals.get('external_app_id') or vals['external_app_id'].startswith('0'):
                raise ValidationError('Enter a positive canonical App ID without leading zeros.')
        return values

    def write(self, vals):
        result = super().write(vals)
        if 'enabled' in vals:
            self._system_update(verification_key=False, verified_at=False)
        return result

    def _verify(self, fingerprint):
        if self.verification_key != fingerprint:
            self.connection_ids._system_update(subscription_checked=False, subscription_result=False)
        self._system_update(verification_key=fingerprint, verified_at=sync.now())

    def _verified(self, fingerprint=None):
        try:
            return self.enabled and self.sudo().verification_key == (fingerprint or webhook.credentials(self)[2])
        except Failure:
            return False

    def _health(self):
        host = webhook.hostname(self.env.cr.dbname)
        for app in self:
            app.callback_url = 'https://' + host + webhook.PATH + app.endpoint_key if host and app.endpoint_key else False
            app.references = ' / '.join(webhook.keys(app)) if app.external_app_id and app.company_id else False
            events = self.env['gt.ad.webhook.event']
            domain = [('config_id', '=', app.id)]
            counts = dict(events._read_group(domain, ['state'], ['__count']))
            oldest = events.search(domain + [('state', '=', 'pending')], order='id', limit=1)
            latest = events.search(domain + [('state', '=', 'completed')], order='completed_at desc', limit=1)
            totals = events._read_group(domain, [], ['__count', 'deliveries:sum'])[0]
            deliveries = totals[1] or 0
            app.queue_summary = (f'Retained events {totals[0]} • Deliveries {deliveries} • Repeats {deliveries-totals[0]} • '
                                 f'Erased {counts.get("suppressed", 0)}\nPending %d • Retry %d • Configuration %d • Failed %d\n'
                                 'Oldest pending (UTC) %s • Last retained acquisition (UTC) %s') % (
                *(counts.get(k, 0) for k in ('pending', 'retry', 'waiting', 'failed')),
                oldest.received_at or '—', latest.completed_at or '—')
            try:
                webhook.credentials(app)
                app.health = ('Disabled' if not app.enabled else 'Configure deployment hostname' if not host
                              else 'Verify callback again' if not app._verified()
                              else 'Attention required' if counts.get('failed') or counts.get('waiting')
                              else 'Callback verified • acquisition recorded' if latest
                              else 'Callback verified • awaiting acquisition')
            except Failure:
                app.health = 'Missing or invalid credentials'

    def _accept(self, notifications):
        # One update serializes competing deliveries per app under repeatable read.
        self._system_update(authenticated_at=sync.now())
        self.flush_recordset()
        pages = self.env['gt.ad.connection'].search([
            ('webhook_id', '=', self.id), ('company_id', '=', self.company_id.id),
            ('connection_state', '=', 'connected'), ('page_ok', '=', True), ('leads_ok', '=', True),
            ('external_page_id', 'in', list({p for p, _, _ in notifications}))])
        allowed = {p.external_page_id: p for p in pages if p._current_token()}
        forms = self.env['gt.ad.form'].search([
            ('connection_id', 'in', pages.ids), ('external_form_id', 'in', list({f for _, f, _ in notifications})),
            ('sync_enabled', '=', True), ('discovered_at', '!=', False)], limit=1000)
        ready = {(f.connection_id.id, f.external_form_id) for f in forms}
        model = self.env['gt.ad.webhook.event']
        ids = list({lead for _, _, lead in notifications})
        existing = {e.external_lead_id: e for e in model.search([('external_lead_id', 'in', ids)])}
        prior = {s.external_lead_id: s for s in self.env['gt.ad.submission'].search([('external_lead_id', 'in', ids)])}
        new = {}
        warning = False
        for (page_id, form, lead), count in Counter(notifications).items():
            page = allowed.get(page_id)
            if not page:
                warning = 'Unauthorized or inactive Page'
                continue
            event, sub = existing.get(lead), prior.get(lead)
            if (lead in new or event and (event.config_id != self or event.connection_id != page or
                                          event.external_form_id != form)
                    or sub and (sub.connection_id != page or sub.external_form_id != form)):
                warning = 'Source identity conflict'
                continue
            if event:
                event.write(dict(deliveries=min(2147483647, event.deliveries + count), last_received_at=sync.now()))
                continue
            state = 'pending' if (page.id, form) in ready else 'waiting'
            if sub and sub.processing_state == 'erased':
                state = 'suppressed'
            new[lead] = dict(config_id=self.id, connection_id=page.id, company_id=self.company_id.id,
                             external_form_id=form, external_lead_id=lead, deliveries=count, state=state,
                             submission_id=sub.id if sub else False,
                             completed_at=sync.now() if state == 'suppressed' else False)
        if new:
            model.create(list(new.values()))
            if any(v['state'] == 'pending' for v in new.values()):
                self.env.ref('gt_ad_lead_forms_crm.cron_webhook')._trigger(coalesce=1)
        self._system_update(last_disposition=warning or ('Accepted' if notifications else 'No supported changes'))


class Page(models.Model):
    _inherit = 'gt.ad.connection'

    webhook_id = fields.Many2one('gt.ad.webhook.config', check_company=True, ondelete='restrict', groups=ADMIN)
    subscription_checked = fields.Datetime(readonly=True)
    subscription_result = fields.Char(readonly=True)
    subscription = fields.Char(compute='_subscription')

    def _current_token(self):
        try:
            token, fingerprint = credential(self)
            app = self.sudo().webhook_id
            return bool(app and self.sudo().signature == fingerprint
                        and token.encode() not in webhook.credentials(app)[:2])
        except Failure:
            return False

    def _subscription(self):
        for page in self:
            app = page.sudo().webhook_id
            current = app and app._verified() and page._current_token()
            page.subscription = page.subscription_result if current and page.subscription_result else 'Check subscription'

    @api.constrains('webhook_id', 'company_id')
    def _app_owner(self):
        for page in self.sudo():
            if page.webhook_id and page.webhook_id.company_id != page.company_id:
                raise ValidationError('Use a webhook owned by this company.')

    def write(self, vals):
        result = super().write(vals)
        if {'webhook_id', 'active', 'graph_api_version'} & vals.keys():
            self._system_update(subscription_checked=False, subscription_result=False)
        return result

    def action_subscription(self):
        page = sync.authorized(self, ADMIN)
        sync.guard(page, 'subscription', None)
        if not page.webhook_id or not page.webhook_id._verified() or not page._current_token():
            raise UserError('Select the Meta App and verify its callback first.')
        try:
            graph = sync.verified(page, time.monotonic() + 15)
            after = None
            while True:
                rows, after = graph.get('subscriptions', page.external_page_id, after)
                if any(isinstance(row, dict) and row.get('id') == page.webhook_id.external_app_id
                       and isinstance(row.get('subscribed_fields'), list)
                       and 'leadgen' in row['subscribed_fields'] for row in rows):
                    result = 'Page leadgen subscription confirmed'
                    break
                if not after:
                    result = 'Subscription not confirmed'
                    break
        except Failure as exc:
            result = sanitized(exc.code)
            if exc.delay:
                page._system_update(retry_at=sync.now() + timedelta(seconds=exc.delay))
        page._system_update(subscription_checked=sync.now(), subscription_result=result)
        return sync.notice(result, not result.startswith('Page leadgen'))
