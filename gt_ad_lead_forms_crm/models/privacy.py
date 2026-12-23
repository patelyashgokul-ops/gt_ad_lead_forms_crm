from datetime import timedelta

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError

from .policy import ADMIN, Identity, RestrictedExport
from ..services.synchronization import authorized, now


class PrivacySubmission(models.Model):
    _inherit = 'gt.ad.submission'

    erased_by = fields.Many2one('res.users', groups=ADMIN)
    erasure_reason = fields.Selection([('request', 'Authorized request'), ('policy', 'Retention policy')], groups=ADMIN)

    def _privacy_scope(self):
        self.ensure_one()
        domain = [('submission_id', '=', self.id)]
        events = self.env['gt.ad.webhook.event'].search([
            ('external_lead_id', '=', self.external_lead_id), ('connection_id', '=', self.connection_id.id),
            ('external_form_id', '=', self.external_form_id)])
        keys = self.env['gt.ad.identity'].search(domain)
        reviews = self.env['gt.ad.review'].search(domain)
        summary = (f'Submission #{self.id} ({self.processing_state}) • {len(self.answer_ids)} answers • '
                   f'{len(keys)} matching rows • {len(reviews)} open reviews\n'
                   f'Queue: {events.state or "none"} • {len(self.decision_ids)} coded decisions retained\n'
                   f'Native CRM follow-up: {self.crm_lead_id.id or "no linked deal"}. '
                   'Review contacts, chatter, attachments, orders and financial records separately. '
                   'These records remain unchanged. Source IDs, attribution and the replay marker remain.')
        return events, reviews, summary

    def action_erasure(self):
        sub = authorized(self, ADMIN).sudo()
        if sub.processing_state == 'erased':
            raise UserError('Already erased.')
        wizard = sub.env['gt.ad.erase']._open(sub)
        return dict(type='ir.actions.act_window', name='Erase integration personal data',
                    res_model=wizard._name, res_id=wizard.id, target='new', views=[(False, 'form')])

    def _erase(self, reason, preview=None):
        with self.env.cr.savepoint():
            events, reviews, summary = self._privacy_scope()
            if events and not events.try_lock_for_update():
                raise UserError('Acquisition in progress. Retry later.')
            self._lock_processing()
            if self.processing_state == 'erased' or preview is not None and summary != preview:
                raise UserError('Scope changed. Reopen the preview.')
            if events:
                events.write(dict(state='suppressed', submission_id=self.id, next_attempt=False, completed_at=now()))
            reviews.unlink()
            self.answer_ids.unlink()
            self.write(dict(processing_state='erased', identity_status=False, personal_data_erased_at=now(),
                            erased_by=self.env.uid, erasure_reason=reason, last_error_code=False,
                            campaign_name=False, adset_name=False, ad_name=False, form_snapshot=False))


class Erase(RestrictedExport, models.TransientModel):
    _name = 'gt.ad.erase'
    _description = 'Integration Erasure Preview'

    submission_id = fields.Many2one('gt.ad.submission', readonly=True, required=True)
    summary = fields.Text(readonly=True, required=True)

    @api.model_create_multi
    def create(self, vals_list):
        raise AccessError('Start from an authorized submission.')

    def _open(self, sub):
        return super(Erase, self).create(dict(submission_id=sub.id, summary=sub._privacy_scope()[2]))

    def action_confirm(self):
        self.ensure_one()
        self.check_access('read')
        sub = authorized(self.submission_id, ADMIN).sudo()
        sub._erase('request', self.summary)
        self.sudo().unlink()
        return {'type': 'ir.actions.client', 'tag': 'reload'}


class Retention(Identity, models.Model):
    _name = 'gt.ad.retention'
    _description = 'Integration Retention Policy'
    _rec_name = 'company_id'
    _fixed = ('company_id',)
    _managed = ('last_run', 'outcome')

    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company)
    enabled = fields.Boolean()
    event_days = fields.Integer(default=30, required=True)
    log_days = fields.Integer(default=90, required=True)
    answer_days = fields.Integer(default=0, required=True, help='Zero disables automatic erasure.')
    review_days = fields.Integer(default=90, required=True, help='Flag unresolved data and replay markers for human review.')
    last_run = fields.Datetime(readonly=True)
    outcome = fields.Char(readonly=True)
    _company = models.Constraint('UNIQUE(company_id)')
    _bounds = models.Constraint("""CHECK (event_days BETWEEN 1 AND 3650 AND log_days BETWEEN 1 AND 3650
        AND answer_days BETWEEN 0 AND 3650 AND review_days BETWEEN 1 AND 3650)""")

    def _clean(self):
        scope = [('company_id', '=', self.company_id.id)]
        def cutoff(days):
            return now() - timedelta(days=days)

        events = self.env['gt.ad.webhook.event'].search(scope + [
            ('state', 'in', ['completed', 'suppressed']), ('completed_at', '<', cutoff(self.event_days))],
            order='id', limit=100).try_lock_for_update()
        logs = self.env['gt.ad.sync.log'].search(scope + [
            ('status', 'not in', ['pending', 'running']), ('completed_at', '<', cutoff(self.log_days))],
            order='id', limit=100).try_lock_for_update()
        events.unlink()
        logs.unlink()
        model = self.env['gt.ad.submission']
        erased = 0
        if self.answer_days:
            for sub in model.search(scope + [('processing_state', '=', 'imported'),
                                             ('write_date', '<', cutoff(self.answer_days))], limit=20, order='id'):
                sub._erase('policy')
                erased += 1
        review = model.search_count(scope + [('processing_state', '!=', 'imported'),
                                             ('write_date', '<', cutoff(self.review_days))], limit=1000)
        self._system_update(last_run=now(), outcome=(
            f'Removed {len(events)} events, {len(logs)} logs. Erased {erased} submissions. '
            f'Review unresolved or erased records (up to 1000): {review}'))

    @api.model
    def _cron_cleanup(self):
        for rule in self.sudo().search([('enabled', '=', True)], order='last_run asc nulls first, id', limit=20):
            if not rule.try_lock_for_update():
                continue
            try:
                with self.env.cr.savepoint():
                    rule.with_context({}, allowed_company_ids=[rule.company_id.id])._clean()
            except Exception:
                rule._system_update(last_run=now(), outcome='Cleanup rolled back. Review policy and retry.')
            if self.env.context.get('cron_id') and not self.env['ir.cron']._commit_progress(1):
                break
