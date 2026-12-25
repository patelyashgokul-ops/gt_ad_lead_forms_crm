from odoo import api, fields, models
from odoo.exceptions import ValidationError
from ..services import synchronization as sync
from odoo.exceptions import UserError
from .policy import Identity, PLATFORM, RECORD_TYPES, routing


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
    external_form_name = fields.Char(readonly=True)
    platform = fields.Selection(PLATFORM, default='unknown', required=True)
    mapping_ids = fields.One2many('gt.ad.form.mapping', 'form_id')
    country_answer_key = fields.Char(string='ISO country answer key',
                                     help='Optional trusted question returning a two-letter country code.')
    contact_country_id = fields.Many2one('res.country', string='Default contact country')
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
            vals['last_successful_sync'] = False
        return super().create(vals_list)

    @api.constrains('connection_id', 'team_id', 'user_id')
    def _routing(self):
        for rec in self:
            rec.connection_id.check_access('read')
            routing(rec.company_id, rec.team_id, rec.user_id)

    @api.depends('review_keys', 'active', 'connection_id.active', 'mapping_ids.active', 'mapping_ids.target_field')
    def _state(self):
        for rec in self:
            mappings = rec.mapping_ids.filtered('active')
            if not rec.active or not rec.connection_id.active:
                rec.configuration_state = 'disabled'
            elif rec.review_keys:
                rec.configuration_state = 'attention_required'
            elif not mappings:
                rec.configuration_state = 'draft'
            else:
                try:
                    mappings._validate_targets()
                except ValidationError:
                    rec.configuration_state = 'attention_required'
                else:
                    rec.configuration_state = 'ready'

    _managed = tuple(('coverage_gap external_form_name provider_status questions discovered_at review_keys '
                      'last_successful_sync window_start window_end resume_cursor cursor_history due_at attempts paused').split())
    provider_status = fields.Char(readonly=True)
    questions = fields.Json(readonly=True)
    discovered_at = fields.Datetime(readonly=True)
    review_keys = fields.Json(readonly=True)
    sync_enabled = fields.Boolean(string='Enable polling and webhook acquisition', copy=False)
    coverage_gap = fields.Datetime(readonly=True, string="Unverified coverage from")
    history_days = fields.Integer(default=7, required=True)
    overlap_minutes = fields.Integer(default=60, required=True)
    interval_minutes = fields.Integer(default=15, required=True)
    page_limit = fields.Integer(default=3, required=True)
    _bounds = models.Constraint("""CHECK(history_days BETWEEN 1 AND 90 AND overlap_minutes BETWEEN 0 AND 1440
        AND interval_minutes BETWEEN 15 AND 1440 AND page_limit BETWEEN 1 AND 10)""")
    window_start = fields.Datetime(readonly=True)
    window_end = fields.Datetime(readonly=True)
    cursor_history = fields.Json(groups='base.group_no_one', exportable=False, copy=False)
    resume_cursor = fields.Char(groups='base.group_no_one', exportable=False, copy=False)
    due_at = fields.Datetime(readonly=True)
    attempts = fields.Integer(readonly=True)
    paused = fields.Boolean(readonly=True)
    pending_count = fields.Integer(compute='_pending')

    def _pending(self):
        counts = dict(self.env['gt.ad.submission']._read_group(
            [('form_id', 'in', self.ids), ('processing_state', '=', 'pending')],
            ['form_id'], ['__count']))
        for form in self:
            form.pending_count = counts.get(form, 0)

    def action_refresh(self):
        return sync.summary(sync.run(self.connection_id, 'refresh', self))

    def action_sync(self):
        return sync.summary(sync.run(self.connection_id, 'retrieve', self))

    def action_validate(self):
        form = sync.authorized(self)
        rules = form.mapping_ids
        if not rules:
            raise UserError('Configure at least one mapping.')
        rules._validate_targets()
        rules._policies()
        if not form.discovered_at or any(r.source_field_key not in (form.questions or {}) for r in rules):
            raise UserError('Refresh questions and correct missing source keys.')
        form._system_update(review_keys=False)
        return sync.notice('Mappings reviewed and validated.')

    def action_preview(self, samples=None):
        form = sync.authorized(self)
        if samples is None:
            samples = {key: ['Example'] for key in (form.questions or {})}
        if not isinstance(samples, dict) or len(samples) > 100:
            raise UserError('Supply up to 100 sample answers.')
        for key, values in samples.items():
            if (not isinstance(key, str) or len(key) > 256 or not isinstance(values, list)
                    or not 1 <= len(values) <= 32 or any(not isinstance(v, str) or len(v) > 4096 for v in values)):
                raise UserError('Use lists of bounded text values.')
        return preview(form, samples)

    @api.model
    def _cron_sync(self):
        self.env['gt.ad.submission']._cron_process()
        domain = [('active', '=', True), ('sync_enabled', '=', True), ('paused', '=', False),
                  ('discovered_at', '!=', False), ('connection_id.active', '=', True),
                  ('connection_id.connection_state', '=', 'connected'),
                  '|', ('due_at', '=', False), ('due_at', '<=', sync.now()),
                  '|', ('connection_id.retry_at', '=', False), ('connection_id.retry_at', '<=', sync.now())]
        forms = self.sudo().search(domain, order='due_at asc nulls first, id', limit=20)
        for index, form in enumerate(forms):
            try:
                with self.env.cr.savepoint():
                    if form.filtered_domain(domain):
                        scoped = form.with_context({}, allowed_company_ids=[form.company_id.id])
                        sync.run(scoped.connection_id, 'retrieve', scoped, scheduled=True)
            except UserError:
                continue
            if self.env.context.get('cron_id') and not self.env['ir.cron']._commit_progress(
                    1, remaining=len(forms) - index - 1):
                break


def preview(form, answers):
    import json
    from markupsafe import Markup

    ready, rows = sync.evaluate(form, answers)
    columns = ('source', 'original', 'destination', 'converted', 'status', 'message')
    titles = ('Question key', 'Original answers', 'CRM field', 'Converted value', 'Status', 'Validation')

    def display(value):
        if value is None:
            return '—'
        if isinstance(value, list):
            return json.dumps(value, ensure_ascii=False)
        return str(value)

    headings = Markup('').join(Markup('<th>{}</th>').format(t) for t in titles)
    body = Markup('').join(
        Markup('<tr>{}</tr>').format(Markup('').join(
            Markup('<td class="text-break">{}</td>').format(display(row[key])) for key in columns
        )) for row in rows
    )
    result = Markup('<table class="table table-striped"><thead><tr>{}</tr></thead>'
                    '<tbody>{}</tbody></table>').format(headings, body)
    return dict(type='ir.actions.act_window', name='Mapping ready' if ready else 'Review mappings',
                res_model='gt.ad.preview', views=[(False, 'form')], target='new',
                context={'default_result': str(result)})


class Preview(models.TransientModel):
    _name = 'gt.ad.preview'
    _description = 'Unsaved mapping preview'

    result = fields.Html(readonly=True, exportable=False, sanitize=True)

    @api.model_create_multi
    def create(self, vals_list):
        # The web client's initial onchange needs create access. Never store previews.
        raise UserError('Mapping previews cannot be saved.')
