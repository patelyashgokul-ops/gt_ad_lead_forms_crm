from hashlib import sha256

from psycopg2 import OperationalError
from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError

from .policy import MANAGER, RestrictedExport, routing
from ..services.identity import email_key, phone_key
from ..services.synchronization import authorized, revalidate, notice


class ConfigurationError(Exception):
    pass


class Decision(RestrictedExport, models.Model):
    _name = 'gt.ad.decision'
    _description = 'Enquiry decision'
    _order = 'id desc'
    _rec_name = 'decision'

    submission_id = fields.Many2one('gt.ad.submission', required=True, ondelete='restrict', index=True)
    company_id = fields.Many2one(related='submission_id.company_id', store=True)
    actor_id = fields.Many2one('res.users', required=True)
    decision = fields.Char(required=True)
    reason = fields.Char()
    previous_deal = fields.Integer()
    resulting_deal = fields.Integer()
    previous_role = fields.Char()
    resulting_role = fields.Char()
    correlation = fields.Char()


class Processing(models.Model):
    _inherit = 'gt.ad.submission'

    primary_assigned_at = fields.Datetime(copy=False)
    decision_ids = fields.One2many('gt.ad.decision', 'submission_id', groups=MANAGER)
    reviewer_id = fields.Many2one('res.users', groups=MANAGER, readonly=True)
    identity_status = fields.Char(groups=MANAGER)
    evidence = fields.Char(compute='_review_data', groups=MANAGER)
    candidate_count = fields.Integer(compute='_review_data', groups=MANAGER)
    contact_summary = fields.Char(compute='_review_data', groups=MANAGER, exportable=False)

    review_filter = fields.Char(compute='_review_data', search='_search_review_filter', groups=MANAGER)

    @api.model
    def _search_review_filter(self, operator, value):
        if operator != 'in':
            return NotImplemented
        if not self.env.su and not self.env.user.has_group(MANAGER):
            raise AccessError('Integration manager access required.')
        # Check access per candidate as this reader, including on search_count.
        pending = self.search([('processing_state', '=', 'duplicate_review')], limit=251)
        if len(pending) > 250:
            raise UserError('More than 250 reviews are open. Use the review list without evidence filters.')
        return [('id', 'in', [s.id for s in pending if set(s.review_filter.split()) & set(value)])]

    def _record_decision(self, action, target, role, reason=False, correlation=False):
        self.env['gt.ad.decision'].sudo().create(dict(
            submission_id=self.id, actor_id=self.env.uid, decision=action, reason=reason,
            previous_deal=self.crm_lead_id.id, resulting_deal=target.id,
            previous_role=self.attribution_role, resulting_role=role, correlation=correlation))

    def _prepare_import(self, validate=True):
        form, page = self.form_id, self.connection_id
        if (not form.active or not page.active or form.connection_id != page
                or self.company_id != page.company_id or self.external_page_id != page.external_page_id
                or self.external_form_id != form.external_form_id or self.provider != page.provider):
            raise ConfigurationError('ownership')
        if validate:
            ready, rows = revalidate(self)
        else:
            from ..services.mapping import evaluate
            ready, rows = evaluate(form, {a.source_field_key: a.answer_value for a in self.answer_ids})
        if not ready:
            raise ConfigurationError('mapping_invalid')
        values = {r['destination']: r['converted'] for r in rows if r['status'] == 'valid'}
        country = form.contact_country_id or page.contact_country_id
        if form.country_answer_key:
            explicit = self.answer_ids.filtered(lambda a: a.source_field_key == form.country_answer_key)
            if len(explicit) == 1 and len(explicit.answer_value) == 1:
                code = explicit.answer_value[0].strip().upper()
                if len(code) == 2 and code.isascii() and code.isalpha():
                    country = self.env['res.country'].search([('code', '=', code)], limit=1) or country
        email, e = email_key(values.get('email_from'))
        phone, p = phone_key(values.get('phone'), country)
        if validate:
            self.identity_status = f'Email {e}, phone {p}'
        return values, email, phone

    def _route(self):
        form, page = self.form_id, self.connection_id
        if form.routing_override:
            team, user, mode = form.team_id, form.user_id, form.crm_record_type
        else:
            team, user, mode = page.default_team_id, page.default_user_id, page.default_crm_record_type
        try:
            routing(self.company_id, team, user)
        except UserError:
            raise ConfigurationError('routing_invalid') from None
        if not team or not user or user.share or user not in (team.member_ids | team.user_id):
            raise ConfigurationError('routing_invalid')
        if (mode == 'lead' and (not team.use_leads or not user.has_group('crm.group_use_lead'))
                or mode == 'opportunity' and not team.use_opportunities):
            raise ConfigurationError('crm_type')
        return dict(team_id=team.id, user_id=user.id, type=mode, company_id=self.company_id.id,
                    partner_id=False, name=f'Meta enquiry - {self.form_snapshot or form.name} - {self.external_lead_id}')

    def _matches(self, email, phone):
        if not email and not phone:
            return {}
        self.env.flush_all()
        self.env.cr.execute("""
            SELECT l.id, bool_or(i.email=%s), bool_or(i.phone=%s)
            FROM gt_ad_identity i
            LEFT JOIN gt_ad_submission s ON s.id=i.submission_id AND s.processing_state='imported'
            JOIN crm_lead l ON l.id=coalesce(i.lead_id,s.crm_lead_id)
            WHERE l.company_id=%s AND (i.email=%s OR i.phone=%s)
            GROUP BY l.id ORDER BY l.id LIMIT 51
        """, (email or None, phone or None, self.company_id.id, email or None, phone or None), log_exceptions=False)
        return {k: 'Both' if e and p else 'Email' if e else 'Phone'
                for k, e, p in self.env.cr.fetchall()}

    def _inspect(self):
        sub = authorized(self)
        if sub.processing_state != 'duplicate_review':
            raise UserError('This enquiry is no longer awaiting review. Refresh the inbox.')
        try:
            values, email, phone = sub.sudo()._prepare_import(False)
        except ConfigurationError:
            raise UserError('Check the source and mapping before review.') from None
        matches = sub.sudo()._matches(email, phone)
        leads = sub.env['crm.lead'].with_context(active_test=False).browse(list(matches))
        if len(matches) > 50:
            raise UserError('Candidate results incomplete. A CRM manager must review the source contact data.')
        if not leads.has_access('read'):
            raise AccessError('Full CRM review required. Ask a CRM manager to check the candidate scope.')
        kinds = set(matches.values())
        label = ('Conflicting identity' if 'Email' in kinds and 'Phone' in kinds
                 else ', '.join(sorted(kinds)) or 'No current match')
        return values, matches, leads, label

    @api.depends_context('uid', 'company')
    @api.depends('processing_state')
    def _review_data(self):
        for sub in self:
            sub.evidence = sub.contact_summary = False
            sub.review_filter = '-'
            sub.candidate_count = 0
            if sub.processing_state == 'duplicate_review':
                try:
                    values, matches, _, label = sub._inspect()
                    sub.evidence = label
                    sub.candidate_count = len(matches)
                    tags = set(matches.values())
                    if 'Both' in tags:
                        tags.update(('Email', 'Phone'))
                    if label == 'Conflicting identity':
                        tags.add('Conflict')
                    if len(matches) > 1:
                        tags.add('Multiple')
                    sub.review_filter = ' '.join(sorted(tags)) or '-'
                    sub.contact_summary = ' / '.join(values[k] for k in ('contact_name','email_from','phone') if values.get(k))
                except UserError:
                    sub.evidence = 'Authorized review required'

    def _accept(self, mapped, email, phone, target=None, reason=False):
        linking = bool(target)
        if linking:
            # Ensure a concurrent reassignment using an older snapshot retries.
            self.env['gt.ad.identity']._refresh(target)
        else:
            route = self._route()
            target = self.env['crm.lead'].sudo(False).with_context(mail_create_nosubscribe=True).create(dict(mapped, **route))
            if (target.company_id != self.company_id or target.team_id.id != route['team_id']
                    or target.user_id.id != route['user_id'] or target.stage_id.is_won or target.partner_id):
                raise ConfigurationError('routing_invalid')
        role = 'assisted' if linking else 'primary'
        decision = 'linked_existing' if linking else 'separate_enquiry' if reason else 'new_deal'
        self._record_decision(decision, target, role, reason)
        self.env['gt.ad.identity'].create(dict(submission_id=self.id, email=email, phone=phone))
        self.write(dict(processing_state='imported', crm_lead_id=target.id, attribution_role=role,
                        primary_assigned_at=False if linking else fields.Datetime.now(),
                        duplicate_resolution=decision, last_error_code=False))

    def _lock_processing(self):
        self.env['gt.ad.coordination']._acquire(self.company_id)
        self.env.cr.execute('SELECT id FROM gt_ad_submission WHERE id=%s FOR UPDATE', (self.id,))
        if not self.env.cr.fetchone():
            raise UserError('Submission unavailable.')

    def _process_local(self, retry=False):
        sub = authorized(self).sudo()
        if sub.processing_state not in ('pending', 'processing', 'failed') or sub.crm_lead_id:
            return
        if sub.processing_state == 'failed' and not retry:
            return
        sub._lock_processing()
        if not sub.env['gt.ad.identity']._backfill():
            raise UserError('CRM contact indexing is in progress. Retry after scheduled processing.')
        if sub.processing_state == 'failed':
            sub.processing_state = 'pending'
        sub.write(dict(processing_state='processing', processing_attempt_count=sub.processing_attempt_count + 1,
                       last_error_code=False))
        try:
            with self.env.cr.savepoint():
                data = sub._prepare_import()
                sub._route()
                if sub._matches(*data[1:]):
                    sub.processing_state = 'duplicate_review'
                else:
                    sub._accept(*data)
            return
        except OperationalError:
            raise
        except ConfigurationError as exc:
            code = exc.args[0]
        except Exception:
            code = 'crm_failed'
        sub.write(dict(processing_state='failed', last_error_code=code,
                       mapping_state='issues' if code == 'mapping_invalid' else sub.mapping_state))

    def action_process(self):
        if not 1 <= len(self) <= 20:
            raise UserError('Select one to twenty enquiries.')
        for sub in self:
            authorized(sub).env['crm.lead'].check_access('create')
        for sub in self.sorted(lambda r: (r.company_id.id, r.id)):
            sub._process_local(retry=True)
        return notice('Check the processing status and any error details.', bool(self.filtered(lambda s: s.processing_state == 'failed')))

    @api.model
    def _cron_process(self):
        if not self.env['gt.ad.identity']._backfill():
            return
        pending = self.sudo().search([('processing_state', 'in', ['pending', 'processing']),
                                      ('crm_lead_id', '=', False), ('form_id.active', '=', True),
                                      ('connection_id.active', '=', True)], order='id', limit=20)
        for sub in pending.sorted(lambda r: (r.company_id.id, r.id)):
            sub._process_local()
            if self.env.context.get('cron_id') and not self.env['ir.cron']._commit_progress(1):
                return

    def action_review(self):
        sub = authorized(self)
        data = sub._inspect()
        wiz = sub.env['gt.ad.review']._open(sub, data)
        return dict(type='ir.actions.act_window', res_model=wiz._name, res_id=wiz.id,
                    view_mode='form', target='new', name='Review enquiry')


class Review(RestrictedExport, models.TransientModel):
    _name = 'gt.ad.review'
    _description = 'Duplicate enquiry review'

    submission_id = fields.Many2one('gt.ad.submission', required=True, readonly=True)
    snapshot = fields.Char(readonly=True, required=True, groups='base.group_no_one')
    incoming = fields.Text(compute='_display_review')
    candidates = fields.Text(compute='_display_review')
    candidate_ids = fields.Many2many('crm.lead', compute='_display_review')
    target_id = fields.Many2one('crm.lead')
    choice = fields.Selection([('link', 'Link to existing deal'), ('separate', 'Create separate deal'),
                               ('defer', 'Leave pending')], required=True, default='defer')
    reason = fields.Selection([('same', 'Same requirement'), ('different', 'Different requirement'),
                               ('shared', 'Shared contact'), ('repeat', 'Repeat purchase')])

    @api.model_create_multi
    def create(self, vals_list):
        raise AccessError('Open a submission to start review.')

    def write(self, vals):
        if vals.get('target_id'):
            self.check_access('write')
            for wizard in self:
                if vals['target_id'] not in wizard.submission_id._inspect()[1]:
                    raise UserError('Select a current candidate.')
        if set(vals) - {'choice', 'target_id', 'reason'}:
            raise AccessError('Review source is locked.')
        return super().write(vals)

    def _version(self, sub, data):
        values, matches, leads, _ = data
        sub.env.flush_all()
        sub.env.cr.execute("""
            SELECT id, xmin::text, name, email_from, phone, stage_id, active, user_id, team_id FROM crm_lead WHERE id=ANY(%s) ORDER BY id
        """, (leads.ids,))
        versions = sub.env.cr.fetchall()
        history = sub.env['gt.ad.submission'].sudo().search([('crm_lead_id','in',leads.ids)], order='id')
        return sha256(repr((sub.id, values, matches, versions, history.ids,
                            sub.form_id.write_date, sub.connection_id.write_date)).encode()).hexdigest()

    def _open(self, sub, data):
        return super(Review, self.sudo()).create(dict(submission_id=sub.id, snapshot=self._version(sub, data)))

    @api.depends('submission_id')
    def _display_review(self):
        for wiz in self:
            sub = authorized(wiz.submission_id)
            values, matches, leads, label = sub._inspect()
            wiz.incoming = '\n'.join([f'{sub.form_id.name} · {sub.platform} · Ad {sub.external_ad_id or "unknown"}',
                                      str(sub.received_at)] + [f'{sub.env["crm.lead"]._fields[k].string}: {v}' for k,v in values.items()])
            wiz.candidate_ids = leads
            wiz.candidates = '\n'.join([label] + [
                f'{lead.name} · {matches[lead.id]} · {lead.won_status} · {lead.stage_id.name or "-"}'
                f'{" (archived)" if not lead.active else ""}\n'
                + ' · '.join(filter(None, (lead.contact_name, lead.email_from, lead.phone))) + '\n'
                f'{lead.team_id.name or "-"} / {lead.user_id.name or "-"} · '
                f'Primary {lead.gt_ad_primary_submission_id.external_lead_id or "-"} · '
                f'Enquiries: {lead.gt_ad_submission_count}' for lead in leads])

    def action_apply(self):
        self.ensure_one()
        self.check_access('write')
        sub = authorized(self.submission_id)
        trusted = sub.sudo()
        trusted._lock_processing()
        data = sub._inspect()
        if self.sudo().snapshot != self._version(sub, data):
            raise UserError('Review changed. Reopen this enquiry.')
        if data[2]:
            self.env.cr.execute('SELECT id FROM crm_lead WHERE id=ANY(%s) ORDER BY id FOR UPDATE',
                                (data[2].ids,))
        if self.choice == 'defer':
            trusted.reviewer_id = self.env.uid
            trusted._record_decision('deferred', trusted.crm_lead_id, 'unassigned')
            return {'type': 'ir.actions.act_window_close'}
        if not self.reason:
            raise UserError('Choose a business reason.')
        target = None
        if self.choice == 'link':
            if self.target_id.id not in data[1]:
                raise UserError('Select a current candidate.')
            target = data[2].browse(self.target_id.id)
            target.check_access('write')
        else:
            sub.env['crm.lead'].check_access('create')
        try:
            with self.env.cr.savepoint():
                trusted.reviewer_id = self.env.uid
                trusted._accept(*trusted._prepare_import(), target=target, reason=self.reason)
        except OperationalError:
            raise
        except Exception:
            raise UserError('Review could not be saved. Check mapping, routing and CRM permissions.') from None
        return {'type': 'ir.actions.act_window_close'}
