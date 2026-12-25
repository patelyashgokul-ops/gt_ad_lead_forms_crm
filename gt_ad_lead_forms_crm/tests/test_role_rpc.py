"""Exercise the installed web dataset dispatcher with actual group memberships."""
from odoo import Command, fields
from odoo.tests import HttpCase, tagged
from odoo.tests.common import new_test_user

from .common import PREFIX


@tagged('post_install', '-at_install')
class TestRoleRPC(HttpCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        company = cls.env.company
        other = cls.env['res.company'].create({'name': 'RPC company B'})
        cls.users = {}
        for role in ('internal', 'sales', 'analyst', 'manager', 'admin', 'finance', 'foreign'):
            groups = ['base.group_user', 'base.group_allow_export']
            if role not in ('internal', 'analyst'):
                groups.append('sales_team.group_sale_manager')
            if role != 'internal':
                groups.append(PREFIX + ('admin' if role == 'foreign' else role))
            if role == 'finance':
                groups.append(PREFIX + 'sales')
            scope = other if role == 'foreign' else company
            cls.users[role] = new_test_user(
                cls.env, login='ad_rpc_' + role, groups=','.join(groups),
                company_id=scope.id, company_ids=[Command.set(scope.ids)],
                context={'no_reset_password': True})
        cls.page = cls.env['gt.ad.connection'].create(dict(name='RPC', external_page_id='812001'))
        cls.form = cls.env['gt.ad.form'].create(dict(
            name='RPC', connection_id=cls.page.id, external_form_id='812002'))
        cls.env['gt.ad.form.mapping'].create(dict(
            form_id=cls.form.id, source_field_key='email', target_field='email_from'))
        cls.deal = cls.env['crm.lead'].create(dict(
            name='RPC deal', type='opportunity', company_id=company.id,
            email_from='rpc.fixture@example.invalid', user_id=cls.users['sales'].id))
        cls.sub = cls.env['gt.ad.submission'].create(dict(
            form_id=cls.form.id, external_lead_id='812003', crm_lead_id=cls.deal.id,
            attribution_role='primary', processing_state='imported', primary_assigned_at=fields.Datetime.now()))
        cls.answer = cls.env['gt.ad.submission.answer'].create(dict(
            submission_id=cls.sub.id, source_field_key='city', answer_value=['Sample City']))
        cls.pending = cls.env['gt.ad.submission'].create(dict(
            form_id=cls.form.id, external_lead_id='812007', processing_state='duplicate_review',
            answer_ids=[Command.create(dict(source_field_key='email', answer_value=[cls.deal.email_from]))]))
        app = cls.env['gt.ad.webhook.config'].create(dict(name='RPC', external_app_id='812004'))
        cls.event = cls.env['gt.ad.webhook.event'].create(dict(
            company_id=company.id, config_id=app.id, connection_id=cls.page.id,
            external_form_id='812002', external_lead_id='812005', state='failed'))
        cls.env.flush_all()

    def rpc(self, model, method, *args, error=None):
        body = self.url_open(
            f'/web/dataset/call_kw/{model}/{method}',
            json=dict(id=1, jsonrpc='2.0', method='call',
                      params=dict(model=model, method=method, args=args, kwargs={}))).json()
        if error:
            self.assertEqual(body.get('error', {}).get('data', {}).get('name'),
                             'odoo.exceptions.' + error, (model, method))
            self.assertNotIn('Sample City', str(body))
        else:
            self.assertNotIn('error', body, (model, method, body.get('error', {}).get('message')))
            return body['result']

    def test_permissions_by_role(self):
        sub = self.sub._name
        domain = [('id', '=', self.sub.id)]
        denied = 'AccessError'
        for role, user in self.users.items():
            with self.subTest(role=role):
                self.authenticate(user.login, user.login)
                visible = role not in ('internal', 'foreign')
                personal = visible and role != 'analyst'
                manager = role in ('manager', 'admin')
                acl = denied if role == 'internal' else None
                ids = self.rpc(sub, 'search', domain, error=acl)
                count = self.rpc(sub, 'search_count', domain, error=acl)
                grouped = self.rpc(sub, 'read_group', domain, [], ['__count'], error=acl)
                if not acl:
                    self.assertEqual(ids, self.sub.ids if visible else [])
                    self.assertEqual(count, int(visible))
                    self.assertEqual(grouped, [[int(visible)]])
                self.rpc(sub, 'read', self.sub.ids, ['platform'], error=None if visible else denied)
                answers = self.rpc(self.answer._name, 'read', self.answer.ids, ['answer_value'],
                                   error=None if personal else denied)
                if personal:
                    self.assertEqual(answers[0]['answer_value'], ['Sample City'])
                self.rpc(sub, 'create', dict(form_id=self.form.id, external_lead_id='812006'), error=denied)
                imported = self.rpc(sub, 'load', ['form_id/.id', 'external_lead_id'],
                                    [[str(self.form.id), '812006']])
                self.assertFalse(imported['ids'])
                self.assertTrue(imported['messages'])
                self.rpc(sub, 'write', self.sub.ids, dict(attribution_role='assisted'), error=denied)
                self.rpc(sub, 'unlink', self.sub.ids, error=denied)
                self.rpc(sub, 'export_data', self.sub.ids, ['external_lead_id'], error=denied)
                self.rpc(self.page._name, 'read', self.page.ids, ['credential_reference'],
                         error=None if role == 'admin' else denied)
                self.rpc(self.form._name, 'action_sync', self.form.ids,
                         error='UserError' if manager else denied)
                self.rpc(sub, 'action_process', self.sub.ids, error=None if manager else denied)
                self.rpc(sub, 'action_erasure', self.sub.ids, error=None if role == 'admin' else denied)
                review = self.rpc(sub, 'action_review', self.pending.ids, error=None if manager else denied)
                if manager:
                    self.assertEqual(review['res_model'], 'gt.ad.review')
                self.rpc(self.event._name, 'action_retry', self.event.ids, error='UserError' if manager else denied)
                action = self.rpc('crm.lead', 'action_ad_enquiries', self.deal.ids,
                                  error=None if personal else denied)
                if personal:
                    self.assertEqual(action['domain'][0][2], self.sub.ids)
                filters = dict(form='812002')
                report = self.rpc('gt.ad.intelligence', 'report', filters, error=acl)
                if not acl:
                    self.assertEqual(report['metrics']['submissions'], int(visible) + int(manager))
                    self.assertEqual('value' in report['metrics'], role == 'finance')
                self.rpc('gt.ad.intelligence', 'report', filters, 'orders',
                         error=None if role == 'finance' else denied)
                self.rpc('gt.ad.intelligence', 'report', dict(filters, company='999999'), error=denied)
        self.env.invalidate_all()
        self.assertEqual(self.sub.attribution_role, 'primary')
        self.assertEqual(self.event.state, 'failed')
        self.assertEqual(self.answer.answer_value, ['Sample City'])
        self.assertFalse(self.sub.search_count([('external_lead_id', '=', '812006')]))
