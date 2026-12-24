from odoo import fields, models
from odoo.exceptions import AccessError, UserError

from .policy import PREFIX

FINANCE = PREFIX + 'finance'


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    gt_ad_review = fields.Boolean(string='Ad attribution review required', readonly=True,
                                  copy=False, tracking=True, groups=FINANCE)

    def _prepare_create_values(self, vals_list):
        values = super()._prepare_create_values(vals_list)
        for vals in values:
            vals.pop('gt_ad_review', None)
        return values

    def write(self, vals):
        if 'gt_ad_review' in vals:
            raise AccessError('Use the attribution review action.')
        if 'opportunity_id' in vals:
            self.check_access('write')
            changed = self.filtered(lambda order: order.state == 'sale'
                                    and order.opportunity_id.id != vals['opportunity_id'])
            if changed:
                super(SaleOrder, changed.sudo()).write({'gt_ad_review': True})
        return super().write(vals)

    def action_accept_ad_origin(self):
        self.ensure_one()
        if not (self.env.user.has_group(FINANCE) and self.env.user.has_group('sales_team.group_sale_manager')):
            raise AccessError('Financial reporting and sales management rights required.')
        self.check_access('write')
        if not self.try_lock_for_update() or self.company_id != self.env.company or not self.gt_ad_review:
            raise UserError('Refresh the order in its own company.')
        self.opportunity_id.check_access('read')
        primary = self.env['gt.ad.submission'].search([
            ('company_id', '=', self.company_id.id), ('crm_lead_id', '=', self.opportunity_id.id),
            ('attribution_role', '=', 'primary'), ('primary_assigned_at', '!=', False)], limit=1)
        if not primary or self.state != 'sale':
            raise UserError('Check the confirmed order and primary enquiry before approval.')
        super().write({'gt_ad_review': False})
        self.message_post(body=f'Ad attribution approved for opportunity #{self.opportunity_id.id}, primary enquiry #{primary.id}.')
