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

    def action_ad_enquiries(self):
        self.ensure_one()
        self.check_access('read')
        self.check_field_access(self._fields['gt_ad_submission_ids'], 'read')
        action = self.env['ir.actions.actions']._for_xml_id('gt_ad_lead_forms_crm.action_submission')
        action['domain'] = [('id', 'in', self.gt_ad_submission_ids.ids)]
        return action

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

    @api.constrains('company_id', 'team_id', 'user_id', 'partner_id')
    def _ad_company(self):
        for company, leads in self.grouped('company_id').items():
            # Check only existence, including links invisible to the CRM editor.
            if self.env['gt.ad.submission'].sudo().search_count([
                    ('crm_lead_id', 'in', leads.ids), ('company_id', '!=', company.id)], limit=1):
                raise ValidationError('Linked enquiries require the original company.')


    gt_ad_origin = fields.Char(compute='_compute_ad_origin', groups=PERSONAL)
    gt_ad_platform = fields.Char(compute='_compute_ad_origin', groups=PERSONAL)

    @api.depends('gt_ad_primary_submission_id')
    def _compute_ad_origin(self):
        for lead in self:
            primary = lead.gt_ad_primary_submission_id
            hidden = not primary and self.env['gt.ad.submission'].sudo().search_count([
                ('crm_lead_id', '=', lead.id), ('processing_state', '=', 'erased'),
                ('attribution_role', '=', 'primary')], limit=1)
            lead.gt_ad_origin = 'Meta' if primary or hidden else 'Native CRM'
            lead.gt_ad_platform = primary.platform

    @api.model_create_multi
    def create(self, vals_list):
        if any(k.startswith('gt_ad_') for vals in vals_list for k in vals):
            raise ValidationError('Create the CRM record before reviewing enquiries.')
        leads = super().create(vals_list)
        self.env['gt.ad.identity']._refresh(leads)
        return leads

    def write(self, vals):
        if any(k.startswith('gt_ad_') for k in vals):
            raise ValidationError('Enquiry history is managed through duplicate review.')
        result = super().write(vals)
        if set(vals).intersection(('email_from', 'phone', 'country_id', 'partner_id', 'company_id', 'user_id', 'team_id')):
            self.env['gt.ad.identity']._refresh(self)
        return result

    @api.ondelete(at_uninstall=False)
    def _protect_enquiries(self):
        if self.env['gt.ad.submission'].sudo().search_count([('crm_lead_id', 'in', self.ids)], limit=1):
            raise ValidationError('This record has enquiry history. Archive it instead.')

    def _merge_opportunity(self, user_id=False, team_id=False, auto_unlink=True, max_length=5):
        with self.env.cr.savepoint():
            return super()._merge_opportunity(user_id, team_id, auto_unlink, max_length)

    def _merge_dependences(self, opportunities):
        from uuid import uuid4

        deals = self | opportunities
        subs = self.env['gt.ad.submission'].sudo().search([('crm_lead_id', 'in', deals.ids)])
        if subs:
            deals.check_access('write')
            if any(d.company_id != self.company_id for d in deals):
                raise ValidationError('Enquiry merges require one company.')
            self.env['gt.ad.coordination']._acquire(self.company_id)
            primaries = subs.filtered(lambda s: s.attribution_role == 'primary')
            if primaries and (len(primaries) != len(deals) or any(not s.primary_assigned_at for s in primaries)
                              or any(o.state == 'sale' for o in deals.sudo().order_ids)):
                raise ValidationError('Keep these deals separate. Their origins or confirmed sales require attribution review.')
            orders = deals.sudo().order_ids
            if orders and not orders.with_env(self.env).has_access('write'):
                raise ValidationError('Have an authorized sales manager review related orders before merging.')
            if any(o.company_id != self.company_id for o in orders):
                raise ValidationError('Review sales order companies before merging.')
            winner = primaries.sorted(lambda s: (s.primary_assigned_at, s.id))[:1]
            correlation = uuid4().hex
            for sub in subs:
                role = 'primary' if sub == winner else 'assisted'
                sub._record_decision('merge', self, role, correlation=correlation)
            (primaries - winner).write({'attribution_role': 'assisted'})
            subs.flush_recordset(['attribution_role'])
            subs.write({'crm_lead_id': self.id})
        return super()._merge_dependences(opportunities)


class Partner(models.Model):
    _inherit = 'res.partner'

    def write(self, vals):
        result = super().write(vals)
        if 'email' in vals or 'phone' in vals:
            leads = self.env['crm.lead'].sudo().with_context(active_test=False).search([
                ('partner_id', 'in', self.ids)])
            if leads:
                self.env['gt.ad.identity']._refresh(leads)
        return result
