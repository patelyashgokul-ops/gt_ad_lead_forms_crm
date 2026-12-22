from odoo import api, fields, models
from odoo.exceptions import ValidationError
from .policy import PERSONAL


class Lead(models.Model):
    _inherit = 'crm.lead'

    gt_ad_submission_ids = fields.One2many('gt.ad.submission', 'crm_lead_id', readonly=True,
                                           groups=PERSONAL, exportable=False)
    gt_ad_submission_count = fields.Integer(compute='_ad_history', groups=PERSONAL)
    gt_ad_primary_submission_id = fields.Many2one('gt.ad.submission', compute='_ad_history',
                                                   groups=PERSONAL, exportable=False)
    gt_ad_primary_campaign_id = fields.Char(compute='_ad_history', groups=PERSONAL)
    gt_ad_primary_adset_id = fields.Char(compute='_ad_history', groups=PERSONAL)
    gt_ad_primary_ad_id = fields.Char(compute='_ad_history', groups=PERSONAL)

    @api.depends_context('uid', 'company')
    @api.depends('gt_ad_submission_ids.attribution_role')
    def _ad_history(self):
        for lead in self:
            submissions = lead.gt_ad_submission_ids
            primary = submissions.filtered(lambda s: s.attribution_role == 'primary')[:1]
            lead.gt_ad_submission_count = len(submissions)
            lead.gt_ad_primary_submission_id = primary
            lead.gt_ad_primary_campaign_id = primary.external_campaign_id
            lead.gt_ad_primary_adset_id = primary.external_adset_id
            lead.gt_ad_primary_ad_id = primary.external_ad_id

    @api.constrains('company_id', 'team_id', 'user_id')
    def _ad_company(self):
        for lead in self:
            # Check only existence, including links invisible to the CRM editor.
            if self.env['gt.ad.submission'].sudo().search_count([
                    ('crm_lead_id', '=', lead.id), ('company_id', '!=', lead.company_id.id)], limit=1):
                raise ValidationError('Linked enquiries require the original company.')

