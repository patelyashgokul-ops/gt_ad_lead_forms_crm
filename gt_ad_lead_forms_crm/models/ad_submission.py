from odoo import api, fields, models
from odoo.exceptions import ValidationError
from .policy import Identity, RestrictedExport, PERSONAL, PLATFORM, ERRORS, sanitized


class Submission(Identity, RestrictedExport, models.Model):
    _name = 'gt.ad.submission'
    _description = 'Ad Lead Submission'
    _order = 'received_at desc, id desc'
    _rec_name = 'external_lead_id'
    _check_company_auto = True
    _fixed = ('provider', 'external_lead_id', 'form_id', 'connection_id', 'company_id',
              'external_page_id', 'external_form_id', 'external_ad_id', 'external_campaign_id',
              'external_adset_id', 'platform', 'submitted_at', 'received_at')

    provider = fields.Selection([('meta', 'Meta')], required=True, default='meta')
    form_id = fields.Many2one('gt.ad.form', required=True, ondelete='restrict', check_company=True)
    connection_id = fields.Many2one(related='form_id.connection_id', store=True, precompute=True, required=True)
    company_id = fields.Many2one(related='form_id.company_id', store=True, precompute=True, required=True)
    external_page_id = fields.Char(related='connection_id.external_page_id', store=True)
    external_form_id = fields.Char(related='form_id.external_form_id', store=True)
    external_lead_id = fields.Char(required=True)
    external_campaign_id = fields.Char()
    external_adset_id = fields.Char()
    external_ad_id = fields.Char()
    platform = fields.Selection(PLATFORM, required=True, default='unknown')
    submitted_at = fields.Datetime(index=True)
    received_at = fields.Datetime(default=fields.Datetime.now, required=True, index=True)
    crm_lead_id = fields.Many2one('crm.lead', ondelete='restrict', check_company=True, index=True,
                                  groups=PERSONAL)
    processing_state = fields.Selection([
        ('pending', 'Pending'), ('processing', 'Processing'), ('imported', 'Imported'),
        ('duplicate_review', 'Duplicate review'), ('failed', 'Failed'), ('erased', 'Erased')],
        required=True, default='pending')
    duplicate_resolution = fields.Selection([
        ('not_evaluated', 'Not evaluated'), ('new_deal', 'New deal'),
        ('linked_existing', 'Linked existing'), ('separate_enquiry', 'Separate enquiry')],
        required=True, default='not_evaluated')
    attribution_role = fields.Selection([
        ('unassigned', 'Unassigned'), ('primary', 'Primary'), ('assisted', 'Assisted')],
        default='unassigned', required=True)
    answer_ids = fields.One2many('gt.ad.submission.answer', 'submission_id', groups=PERSONAL)
    processing_attempt_count = fields.Integer()
    last_error_code = fields.Selection(list(ERRORS.items()))
    last_error_summary = fields.Char(compute='_summary')
    personal_data_erased_at = fields.Datetime()
    form_snapshot = fields.Char()
    campaign_name = fields.Char()
    adset_name = fields.Char()
    ad_name = fields.Char()
    traffic = fields.Selection([('organic','Organic'), ('paid','Paid')])
    metadata_state = fields.Selection([(x,x.title()) for x in ('organic','available','partial','unknown')], default='unknown')
    mapping_state = fields.Selection([('unchecked','Unchecked'), ('ready','Ready'), ('issues','Needs correction')], default='unchecked')
    acquisition_state = fields.Selection([('received','Received')], default='received')
    _unique = models.Constraint('UNIQUE(provider, external_lead_id)', 'Duplicate external enquiry.')
    _primary = models.UniqueIndex("(crm_lead_id) WHERE attribution_role = 'primary'")
    _link = models.Constraint("""CHECK (crm_lead_id IS NOT NULL OR
        (processing_state != 'imported' AND attribution_role = 'unassigned'))""")
    _erasure = models.Constraint("CHECK ((processing_state = 'erased') = (personal_data_erased_at IS NOT NULL))")

    @api.depends('last_error_code')
    def _summary(self):
        for rec in self:
            rec.last_error_summary = sanitized(rec.last_error_code)

    @api.constrains('form_id', 'crm_lead_id', 'processing_state')
    def _consistent(self):
        for rec in self:
            if rec.crm_lead_id and rec.crm_lead_id.company_id != rec.company_id:
                raise ValidationError('CRM and submission companies must match.')
            if rec.processing_state == 'erased' and rec.answer_ids:
                raise ValidationError('Remove personal answers before erasure.')

    def write(self, vals):
        if any(rec.processing_state == 'erased' for rec in self):
            raise ValidationError('Erased submissions are locked.')
        result = super().write(vals)
        if vals.get('processing_state') == 'erased':
            self.env['gt.ad.identity'].sudo().search([('submission_id', 'in', self.ids)]).unlink()
        return result

    def action_preview(self):
        from ..services.synchronization import authorized
        from .ad_form import preview
        sub = authorized(self)
        return preview(sub.form_id, {a.source_field_key: a.answer_value for a in sub.answer_ids})

    def action_revalidate(self):
        from ..services.synchronization import authorized, revalidate, notice
        sub = authorized(self)
        ready, _ = revalidate(sub.sudo())
        return notice('Mapping ready.' if ready else 'Review mapping issues.', not ready)
