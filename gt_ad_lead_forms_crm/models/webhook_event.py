import secrets
import time
from datetime import timedelta

from psycopg2 import OperationalError
from odoo import api, fields, models
from odoo.exceptions import UserError

from .policy import RestrictedExport, sanitized
from ..services import synchronization as sync
from ..services.meta_client import Failure

STATES = [('pending', 'Pending'), ('retry', 'Scheduled retry'), ('waiting', 'Configuration required'),
          ('completed', 'Completed'), ('failed', 'Failed'), ('cancelled', 'Cancelled'),
          ('suppressed', 'Erased • suppressed')]
LIMIT = 5


class Event(RestrictedExport, models.Model):
    _name = 'gt.ad.webhook.event'
    _description = 'Meta Webhook Event'
    _order = 'id desc'
    _rec_name = 'external_lead_id'
    _check_company_auto = True

    company_id = fields.Many2one('res.company', required=True)
    config_id = fields.Many2one('gt.ad.webhook.config', required=True, check_company=True, ondelete='restrict')
    connection_id = fields.Many2one('gt.ad.connection', required=True, check_company=True, ondelete='restrict', index=True)
    external_form_id = fields.Char(required=True)
    external_lead_id = fields.Char(required=True)
    received_at = fields.Datetime(default=sync.now, required=True)
    last_received_at = fields.Datetime(default=sync.now, required=True)
    deliveries = fields.Integer(default=1)
    state = fields.Selection(STATES, required=True, default='pending', index=True)
    attempts = fields.Integer()
    next_attempt = fields.Datetime(index=True)
    attempted_at = fields.Datetime()
    completed_at = fields.Datetime(index=True)
    last_failure = fields.Char()
    history = fields.Text()
    submission_id = fields.Many2one('gt.ad.submission', check_company=True, ondelete='restrict')
    crm_status = fields.Selection(related='submission_id.processing_state')
    _unique = models.Constraint('UNIQUE(external_lead_id)')

    def _audit(self, reason):
        return ((self.history or '') + f'\n{sync.now()} UTC • {self.env.uid} • {reason}')[-4096:]

    def _form(self):
        page = self.connection_id
        if (not page.active or page.company_id != self.company_id or page.webhook_id != self.config_id
                or not self.config_id._verified() or not page.page_ok or not page.leads_ok
                or page.connection_state != 'connected' or not page._current_token()):
            return False
        return self.env['gt.ad.form'].search([
            ('connection_id', '=', page.id), ('external_form_id', '=', self.external_form_id),
            ('active', '=', True), ('sync_enabled', '=', True), ('discovered_at', '!=', False)], limit=1)

    def _prior(self):
        sub = self.env['gt.ad.submission'].search([('external_lead_id', '=', self.external_lead_id)], limit=1)
        if sub and (sub.connection_id != self.connection_id or sub.external_form_id != self.external_form_id):
            raise Failure('ownership')
        return sub

    def _recover(self, mode):
        if not 1 <= len(self) <= 20:
            raise UserError('Select one to twenty events.')
        for row in self.sorted('id'):
            event = sync.authorized(row).sudo()
            if not event.try_lock_for_update() or event.state not in ('failed', 'retry', 'waiting', 'pending'):
                raise UserError('Only idle unresolved events are eligible.')
            if mode == 'cancel':
                event.write(dict(state='cancelled', next_attempt=False, history=event._audit('Cancelled as invalid')))
                continue
            page = event.connection_id
            if (event.state == 'pending' or not event._form() or page.retry_at and page.retry_at > sync.now()
                    or event.next_attempt and event.next_attempt > sync.now()):
                raise UserError('Check Page, callback, discovery, form activation and retry times.')
            if (mode == 'reset') != (event.attempts >= LIMIT):
                raise UserError('Use Reset exhausted budget only after five attempts.')
            try:
                if event._prior().processing_state == 'erased':
                    raise UserError('Erased submission.')
            except Failure:
                raise UserError('Source identity conflict.') from None
            event.write(dict(state='pending', next_attempt=False, attempts=0 if mode == 'reset' else event.attempts,
                             history=event._audit('Budget reset' if mode == 'reset' else 'Configuration revalidated')))
        return sync.notice('Queue updated.')

    def action_retry(self):
        return self._recover('retry')

    def action_reset(self):
        return self._recover('reset')

    def action_cancel(self):
        return self._recover('cancel')

    def _failure(self, exc):
        page = self.connection_id
        if exc.delay:
            page._system_update(retry_at=sync.now() + timedelta(seconds=exc.delay))
        if exc.code in sync.STOP - {'ownership'}:
            page._system_update(connection_state='attention_required', signature=False, leads_ok=False, problem=exc.code)
        retry = exc.code in sync.RETRY | {'limit', 'storage'} and self.attempts < LIMIT
        delay = max(exc.delay, 60 * 2 ** min(self.attempts, LIMIT) + secrets.randbelow(60))
        self.write(dict(state='retry' if retry else 'failed', last_failure=sanitized(exc.code),
                        next_attempt=sync.now() + timedelta(seconds=delay) if retry else False,
                        history=self._audit(f'Attempt {self.attempts} • {exc.code}')))

    def _work(self):
        if (not self.try_lock_for_update() or self.state not in ('pending', 'retry')
                or self.next_attempt and self.next_attempt > sync.now()):
            return
        page = self.connection_id
        if page.retry_at and page.retry_at > sync.now():
            return
        form = self._form()
        if not form:
            self.write(dict(state='waiting', last_failure='Verify Page and App, discover and enable the form.'))
            return
        if not page.try_lock_for_update(allow_referencing=True) or not form.try_lock_for_update():
            return
        self.write(dict(attempted_at=sync.now(), next_attempt=False))
        try:
            sub = self._prior()
            if not sub:
                self.attempts += 1
                vals, answers = sync.single(form, self.external_lead_id)
                if vals['external_lead_id'] != self.external_lead_id:
                    raise Failure('ownership')
                sync.persist(form, vals, answers)
                sub = self._prior()
        except Failure as exc:
            self._failure(exc)
            return
        erased = sub.processing_state == 'erased'
        self.write(dict(submission_id=sub.id, completed_at=sync.now(), state='suppressed' if erased else 'completed'))
        if sub.processing_state == 'pending':
            try:
                with self.env.cr.savepoint():
                    sub._process_local()
            except UserError:
                # Index backfill can defer processing to the existing local job.
                return

    @api.model
    def _cron_queue(self):
        deadline = time.monotonic() + 45
        self.env.flush_all()
        self.env.cr.execute("""
            WITH activity AS (
                SELECT connection_id, max(attempted_at) AS last_attempt
                  FROM gt_ad_webhook_event GROUP BY connection_id
            ), due AS (
                SELECT e.id, e.connection_id,
                       row_number() OVER (PARTITION BY e.connection_id ORDER BY e.id) AS turn
                FROM gt_ad_webhook_event e JOIN gt_ad_connection p ON p.id=e.connection_id
                WHERE e.state IN ('pending','retry') AND (e.next_attempt IS NULL OR e.next_attempt<=%s)
                  AND (p.retry_at IS NULL OR p.retry_at<=%s)
            )
            SELECT due.id FROM due JOIN activity USING (connection_id)
            ORDER BY turn, last_attempt NULLS FIRST, due.id LIMIT 20
        """, (sync.now(), sync.now()))
        ids = [row[0] for row in self.env.cr.fetchall()]
        for index, key in enumerate(ids):
            event = self.sudo().browse(key).exists()
            if event:
                try:
                    with self.env.cr.savepoint():
                        event.with_context({}, allowed_company_ids=[event.company_id.id])._work()
                except OperationalError:
                    raise
                except Exception:
                    if event.try_lock_for_update() and event.state in ('pending', 'retry'):
                        event.attempts += 1
                        event._failure(Failure('storage'))
            if self.env.context.get('cron_id') and not self.env['ir.cron']._commit_progress(
                    1, remaining=len(ids) - index - 1):
                break
            if time.monotonic() >= deadline:
                break
