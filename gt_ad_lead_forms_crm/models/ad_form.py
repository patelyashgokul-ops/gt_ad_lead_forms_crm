from odoo import api, fields, models
from odoo.exceptions import ValidationError
from .policy import Identity, PLATFORM, RECORD_TYPES, routing, validate_ids


class LeadForm(Identity, models.Model):
    _name = 'gt.ad.form'
    _description = 'Meta Lead Form'
    _check_company_auto = True
    _fixed = ('connection_id', 'company_id', 'external_form_id', 'last_successful_sync')

    name = fields.Char(required=True)
    active = fields.Boolean(default=True)
    connection_id = fields.Many2one('gt.ad.connection', required=True, ondelete='restrict', check_company=True)
    company_id = fields.Many2one(related='connection_id.company_id', store=True, precompute=True, required=True)
    external_form_id = fields.Char(required=True)
    external_form_name = fields.Char()
    platform = fields.Selection(PLATFORM, default='unknown', required=True)
    mapping_ids = fields.One2many('gt.ad.form.mapping', 'form_id')
    routing_override = fields.Boolean()
    team_id = fields.Many2one('crm.team', check_company=True)
    user_id = fields.Many2one('res.users', check_company=True)
    crm_record_type = fields.Selection(RECORD_TYPES, default='lead', required=True)
    configuration_state = fields.Selection([
        ('draft', 'Draft'), ('ready', 'Ready'), ('attention_required', 'Attention required'),
        ('disabled', 'Disabled')], compute='_state')
    last_successful_sync = fields.Datetime(readonly=True, copy=False)
    _identity = models.Constraint('UNIQUE(connection_id, external_form_id)', 'Form already configured.')

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            validate_ids(vals)
            vals['last_successful_sync'] = False
        return super().create(vals_list)

    @api.constrains('connection_id', 'team_id', 'user_id')
    def _routing(self):
        for rec in self:
            rec.connection_id.check_access('read')
            routing(rec.company_id, rec.team_id, rec.user_id)

    @api.depends('active', 'connection_id.active', 'mapping_ids.active', 'mapping_ids.target_field')
    def _state(self):
        for rec in self:
            mappings = rec.mapping_ids.filtered('active')
            if not rec.active or not rec.connection_id.active:
                rec.configuration_state = 'disabled'
            elif not mappings:
                rec.configuration_state = 'draft'
            else:
                try:
                    mappings._validate_targets()
                except ValidationError:
                    rec.configuration_state = 'attention_required'
                else:
                    rec.configuration_state = 'ready'

