import re
import time
from odoo.exceptions import UserError
from ..services import synchronization as sync
from ..services.meta_client import VERSION, Failure, credential
from .policy import ERRORS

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
    external_page_name = fields.Char(readonly=True)
    graph_api_version = fields.Char(default=VERSION)
    credential_reference = fields.Char(compute='_reference', groups=ADMIN, exportable=False)
    contact_country_id = fields.Many2one('res.country', string='Default contact country')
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

    _managed = tuple(('subscription_checked subscription_result signature page_ok forms_ok leads_ok ads_ok page_verified_at problem '
                      'retry_at discovery_cursor external_page_name connection_state '
                      'last_connection_check last_successful_sync').split())
    signature = fields.Char(groups='base.group_no_one', exportable=False, copy=False)
    discovery_cursor = fields.Char(groups='base.group_no_one', exportable=False, copy=False)
    connect_seconds = fields.Integer(default=3, required=True)
    read_seconds = fields.Integer(default=6, required=True)
    _timeout = models.Constraint('CHECK(connect_seconds BETWEEN 1 AND 5 AND read_seconds BETWEEN 1 AND 15)')
    page_ok = fields.Boolean(readonly=True)
    forms_ok = fields.Boolean(readonly=True)
    leads_ok = fields.Boolean(readonly=True)
    ads_ok = fields.Boolean(readonly=True)
    page_verified_at = fields.Datetime(readonly=True)
    retry_at = fields.Datetime(readonly=True)
    problem = fields.Selection(list(ERRORS.items()), readonly=True)
    credential_status = fields.Char(compute='_health')

    def _health(self):
        for page in self:
            try:
                signature = credential(page)[1]
                page.credential_status = ('Changed – retest' if page.sudo().signature and
                                          signature != page.sudo().signature else 'Configured')
            except Failure:
                page.credential_status = 'Missing or invalid'

    def write(self, vals):
        result = super().write(vals)
        if {'active', 'graph_api_version'} & vals.keys():
            for page in self:
                page._system_update(connection_state='draft' if page.active else 'disconnected',
                                    page_ok=False, forms_ok=False, leads_ok=False, ads_ok=False,
                                    signature=False, discovery_cursor=False)
        return result

    def action_test(self):
        return sync.summary(sync.run(self, 'validate'))

    def action_discover(self):
        return sync.summary(sync.run(self, 'discover'))

    def action_sync(self):
        page = sync.authorized(self)
        forms = self.env['gt.ad.form'].with_context({}, allowed_company_ids=[page.company_id.id]).search([
            ('connection_id', '=', page.id), ('sync_enabled', '=', True),
            ('discovered_at', '!=', False)], order='due_at asc nulls first, id', limit=6)
        if not forms:
            raise UserError('Discover and enable forms first.')
        logs = page.env['gt.ad.sync.log'].sudo()
        deadline = time.monotonic() + 18
        for form in forms[:5]:
            logs |= sync.run(page, 'retrieve', form, deadline=deadline)
            if logs[-1].error_code or time.monotonic() >= deadline:
                break
        result = sync.summary(logs)
        if len(logs) < len(forms):
            result['params']['message'] += ' Remaining eligible forms will run on schedule.'
        return result

