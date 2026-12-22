import re

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError
from .policy import ADMIN, Identity, RECORD_TYPES, routing


class Connection(Identity, models.Model):
    _name = 'gt.ad.connection'
    _description = 'Meta Page Connection'
    _check_company_auto = True
    _fixed = ('company_id', 'external_page_id', 'provider', 'connection_state',
              'last_connection_check', 'last_successful_sync', 'credential_reference')

    name = fields.Char(required=True)
    active = fields.Boolean(default=True)
    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company)
    provider = fields.Selection([('meta', 'Meta')], default='meta', required=True)
    external_page_id = fields.Char(required=True)
    external_page_name = fields.Char()
    graph_api_version = fields.Char()
    credential_reference = fields.Char(compute='_reference', groups=ADMIN, exportable=False)
    default_team_id = fields.Many2one('crm.team', check_company=True)
    default_user_id = fields.Many2one('res.users', check_company=True)
    default_crm_record_type = fields.Selection(RECORD_TYPES, required=True, default='lead')
    connection_state = fields.Selection([
        ('draft', 'Draft'), ('connected', 'Connected'),
        ('attention_required', 'Attention required'), ('disconnected', 'Disconnected')],
        default='draft', required=True, readonly=True, copy=False)
    last_connection_check = fields.Datetime(readonly=True, copy=False)
    last_successful_sync = fields.Datetime(readonly=True, copy=False)
    _page = models.Constraint('UNIQUE(company_id, external_page_id)', 'Page already configured.')
    _active_page = models.UniqueIndex('(external_page_id) WHERE active',
                                      'This Page already has an active connection.')

    @api.depends('company_id', 'external_page_id')
    def _reference(self):
        for rec in self:
            rec.credential_reference = (f'GT_META_C{rec.company_id.id}_P{rec.external_page_id}'
                                        if rec.external_page_id else False)

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('connection_state', 'draft') != 'draft' or 'credential_reference' in vals:
                raise AccessError('Only verified connections can change status.')
            vals.update(connection_state='draft', last_connection_check=False, last_successful_sync=False)
        return super().create(vals_list)

    @api.constrains('graph_api_version')
    def _version_format(self):
        for rec in self:
            if rec.graph_api_version and not re.fullmatch(r'v[0-9]{1,3}\.[0-9]{1,2}', rec.graph_api_version):
                raise ValidationError('Use a version in vN.N format.')

    @api.constrains('default_team_id', 'default_user_id', 'company_id')
    def _routing(self):
        for rec in self:
            routing(rec.company_id, rec.default_team_id, rec.default_user_id)
