from psycopg2.errors import UniqueViolation

from odoo.exceptions import AccessError, ValidationError, UserError
from odoo.modules.module import get_manifest
from odoo.tests import tagged
from .common import AdCase, MODULE
from ..models.policy import sanitized


@tagged('post_install', '-at_install')
class TestFoundation(AdCase):
    def test_002_manifest(self):
        manifest = get_manifest(MODULE)
        self.assertEqual(manifest['version'], '20.0.1.0.0')
        for name in ('crm', 'sale_crm', 'mail', 'utm'):
            self.assertEqual(self.env.ref('base.module_' + name).state, 'installed')

    def test_003_configuration(self):
        self.assertEqual(self.page.external_page_id, '00123')
        self.assertEqual(self.page.connection_state, 'draft')
        with self.assertRaises(AccessError):
            self.page.with_user(self.admin).write({'connection_state': 'connected'})
        for value in ('+12', '12a', 123):
            with self.assertRaises(ValidationError):
                self.page.create({'name': 'bad', 'external_page_id': value})

    def test_004_page(self):
        for c in (self.a, self.b):
            with self.assertRaises(UniqueViolation):
                self.page.create({'name': 'duplicate', 'company_id': c.id, 'external_page_id': '00123'})

    def test_005_identity(self):
        for rec, values in [(self.page, {'company_id': self.b.id}),
                            (self.form, {'connection_id': self.page.id}),
                            (self.mapping, {'form_id': self.second.id})]:
            with self.assertRaises(AccessError):
                rec.write(values)

    def test_006_team(self):
        with self.assertRaises(UserError):
            self.page.default_team_id = self.teams[1]

    def test_007_user(self):
        for user in (self.manager, self.foreign):
            with self.assertRaises(UserError):
                self.form.user_id = user

    def test_013_duplicate(self):
        with self.assertRaises(UniqueViolation):
            self.sub.create({'form_id': self.second.id, 'external_lead_id': '900'})

    def test_014_enquiries(self):
        self.pending.crm_lead_id = self.lead
        self.assertEqual(self.lead.gt_ad_submission_count, 2)
        self.sub.attribution_role = 'primary'
        self.assertEqual(self.lead.gt_ad_primary_submission_id, self.sub)
        with self.assertRaises(UniqueViolation):
            self.pending.attribution_role = 'primary'
            self.env.flush_all()

    def test_023_text(self):
        self.assertEqual(self.answer._fields['answer_text'].type, 'text')
        self.assertIn('<script>', self.answer.answer_text)
        with self.assertRaises(ValidationError):
            self.answer.answer_value = ['a'] * 33

    def test_024_redaction(self):
        self.assertEqual(sanitized('arbitrary raw response'), 'Integration error')
        log = self.env['gt.ad.sync.log'].create({'operation': 'retrieve', 'trigger_source': 'retry',
                                                  'connection_id': self.page.id, 'error_code': 'network'})
        self.assertEqual(log.sanitized_error_summary, 'Network unavailable')
        self.assertEqual(log.status, 'pending')

    def test_025_archive(self):
        self.form.action_archive()
        self.assertEqual(self.sub.form_id, self.form)
        self.assertEqual(self.form.mapping_ids.ids, self.mapping.ids)

    def test_026_link(self):
        lead = self.lead.create({'name': 'Foreign', 'user_id': self.foreign.id,
                                 'team_id': self.teams[1].id, 'company_id': self.b.id})
        with self.assertRaises(UserError):
            self.pending.crm_lead_id = lead

    def test_028_views(self):
        for name in ('connection', 'form', 'submission', 'sync_log'):
            action = self.env.ref(MODULE + '.action_' + name)
            for kind in ('list', 'form', 'search'):
                view = self.env[action.res_model].with_user(self.admin).get_view(view_type=kind)
                self.assertIn(kind, view['arch'])
        self.assertIn('ad_history', self.lead.with_user(self.owner).get_view(
            self.env.ref('crm.crm_lead_view_form').id, 'form')['arch'])

    def test_029_authorized_buttons(self):
        for name in ('connection', 'form', 'submission', 'sync_log'):
            from lxml import etree
            arch = etree.fromstring(self.env.ref(MODULE + '.' + name + '_form').arch_db)
            for button in arch.xpath('//button'):
                self.assertEqual(button.get('type'), 'object')
                self.assertIn(button.get('groups'), [MODULE + '.group_admin', MODULE + '.group_manager'])
                self.assertTrue(button.get('name').startswith('action_'))

    def test_erasure(self):
        from odoo import fields
        self.pending.write({'processing_state': 'erased', 'personal_data_erased_at': fields.Datetime.now()})
        with self.assertRaises(ValidationError):
            self.pending.processing_state = 'pending'
        with self.assertRaises(ValidationError):
            self.answer.create({'submission_id': self.pending.id, 'source_field_key': 'a', 'answer_value': ['x']})
