from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged
from .common import AdCase


@tagged('post_install', '-at_install')
class TestSecurity(AdCase):
    def test_context_cannot_forge_identity(self):
        with self.assertRaises(ValidationError):
            self.page.with_user(self.admin).with_context(default_external_page_id='invalid').create(
                {'name': 'Bad default'})
        page = self.page.with_user(self.admin).with_context(default_connection_state='connected').create(
            {'name': 'Draft only', 'external_page_id': '6677'})
        self.assertEqual(page.connection_state, 'draft')

    def test_nested_export(self):
        with self.assertRaises(AccessError):
            self.lead.with_user(self.owner)._export_rows([['gt_ad_submission_ids', 'external_lead_id']])

    def test_015_processing(self):
        with self.assertRaises(AccessError):
            self.sub.with_user(self.manager).with_context(skip_checks=True).processing_state = 'imported'

    def test_016_attribution(self):
        with self.assertRaises(AccessError):
            self.sub.with_user(self.owner).attribution_role = 'primary'

    def test_017_configuration(self):
        page = self.page.create({'name': 'B', 'external_page_id': '555', 'company_id': self.b.id})
        form = self.form.create({'name': 'B', 'external_form_id': '556', 'connection_id': page.id})
        mapping = self.mapping.sudo().create({'form_id': form.id, 'source_field_key': 'a', 'target_field': 'city'})
        log = self.env['gt.ad.sync.log'].create({'connection_id': page.id, 'operation': 'process',
                                                'trigger_source': 'manual'})
        for rec in (page, form, mapping, log):
            with self.assertRaises(AccessError):
                rec.with_user(self.admin).read(['company_id'])

    def test_018_submission(self):
        for rec in (self.sub, self.answer):
            with self.assertRaises(AccessError):
                rec.with_user(self.foreign).with_context(allowed_company_ids=self.b.ids).read(['company_id'])

    def test_019_analyst(self):
        self.assertTrue(self.sub.with_user(self.analyst).read(['external_campaign_id']))
        for rec, field in [(self.answer, 'answer_value'), (self.sub, 'answer_ids'),
                           (self.pending, 'external_lead_id')]:
            with self.assertRaises(AccessError):
                rec.with_user(self.analyst).read([field])

    def test_020_credentials(self):
        self.assertTrue(self.page.with_user(self.admin).credential_reference.startswith('GT_META_'))
        for user in (self.manager, self.owner, self.analyst):
            with self.assertRaises(AccessError):
                self.page.with_user(user).read(['credential_reference'])

    def test_021_private(self):
        self.assertFalse(self.lead.with_user(self.other).has_access('read'))
        for rec in (self.sub, self.answer):
            model = rec.with_user(self.other)
            domain = [('id', '=', rec.id)]
            self.assertFalse(model.search(domain))
            self.assertEqual(model.search_count(domain), 0)
            self.assertEqual(model._read_group(domain, [], ['__count']), [(0,)])
            with self.assertRaises(AccessError):
                model.read(['company_id'])

    def test_022_history(self):
        lead = self.lead.with_user(self.owner)
        self.assertEqual(lead.gt_ad_submission_count, 1)
        self.assertEqual(lead.gt_ad_submission_ids.ids, self.sub.ids)
        self.assertEqual(lead.action_ad_enquiries()['domain'], [('id', 'in', self.sub.ids)])
        with self.assertRaises(AccessError):
            self.lead.with_user(self.other).action_ad_enquiries()
        self.assertTrue(self.answer.with_user(self.owner).read(['answer_text']))
        self.assertFalse(self.pending.with_user(self.owner).has_access('read'))
        with self.assertRaises(AccessError):
            self.sub.with_user(self.owner).export_data(['external_lead_id'])

    def test_027_crud(self):
        for user in (self.owner, self.analyst, self.manager, self.admin):
            rec = self.sub.with_user(user)
            with self.assertRaises(AccessError):
                rec.create({'form_id': self.form.id, 'external_lead_id': '992'})
            with self.assertRaises(AccessError):
                rec.write({'processing_attempt_count': 100})
            with self.assertRaises(AccessError):
                rec.unlink()
        with self.assertRaises(AccessError):
            self.form.with_user(self.manager).unlink()

