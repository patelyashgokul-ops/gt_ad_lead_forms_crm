import uuid
from odoo import api, fields, models
from odoo.exceptions import ValidationError
from .policy import ERRORS, sanitized


class SyncLog(models.Model):
    _name = 'gt.ad.sync.log'
    _description = 'Ad Synchronization Log'
    _order = 'started_at desc, id desc'
    _rec_name = 'correlation_reference'
    _check_company_auto = True

    connection_id = fields.Many2one('gt.ad.connection', required=True, ondelete='restrict', check_company=True)
    company_id = fields.Many2one(related='connection_id.company_id', store=True, precompute=True, required=True)
    form_id = fields.Many2one('gt.ad.form', check_company=True)
    submission_id = fields.Many2one('gt.ad.submission', check_company=True)
    operation = fields.Selection([('validate', 'Validate'), ('retrieve', 'Retrieve'),
                                  ('discover','Discovery'), ('refresh','Questions'), ('process', 'Process')], required=True)
    trigger_source = fields.Selection([(s, s.title()) for s in ('manual', 'scheduled', 'webhook', 'retry')],
                                      required=True)
    started_at = fields.Datetime(default=fields.Datetime.now, required=True, index=True)
    completed_at = fields.Datetime()
    status = fields.Selection([(s, s.replace('_', ' ').title()) for s in
                               ('pending', 'running', 'success', 'issues', 'incomplete', 'partial_failure', 'failed')],
                              default='pending', required=True)
    received_count = fields.Integer()
    created_count = fields.Integer()
    duplicate_count = fields.Integer()
    failed_count = fields.Integer()
    error_code = fields.Selection(list(ERRORS.items()))
    sanitized_error_summary = fields.Char(compute='_summary')
    correlation_reference = fields.Char(default=lambda self: uuid.uuid4().hex, required=True)

    @api.depends('error_code')
    def _summary(self):
        for rec in self:
            rec.sanitized_error_summary = sanitized(rec.error_code)

    @api.constrains('submission_id', 'connection_id', 'form_id')
    def _source(self):
        for rec in self:
            form = rec.submission_id.form_id or rec.form_id
            if form and (form.connection_id != rec.connection_id or rec.form_id and rec.form_id != form):
                raise ValidationError('Log source mismatch.')

    @api.model
    def _expired_batch(self, cutoff):
        return self.search([('completed_at', '<', cutoff), ('status', 'in',
                            ['success','issues','incomplete', 'partial_failure', 'failed'])], limit=500, order='completed_at, id')

    request_count = fields.Integer()
    page_count = fields.Integer()
    issue_count = fields.Integer()
    pending_count = fields.Integer()
    excluded_count = fields.Integer()
    window_start = fields.Datetime()
    window_end = fields.Datetime()
    window_complete = fields.Boolean()
    retry_at = fields.Datetime()
