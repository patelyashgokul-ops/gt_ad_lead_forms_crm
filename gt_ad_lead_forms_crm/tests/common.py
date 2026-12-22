from unittest.mock import patch

from odoo import Command
from odoo.tests.common import TransactionCase, new_test_user
from ..models.policy import PREFIX

MODULE = 'gt_ad_lead_forms_crm'


class AdCase(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.a = cls.env.company
        cls.b = cls.env['res.company'].create({'name': 'Fixture B'})

        def user(login, company, role, sales=False):
            groups = 'base.group_user,' + PREFIX + role
            if sales:
                groups += ',sales_team.group_sale_salesman'
            return new_test_user(cls.env, login='fixture_' + login, groups=groups, context={'no_reset_password': True},
                                 company_id=company.id, company_ids=[Command.set(company.ids)])

        cls.owner = user('owner', cls.a, 'sales', True)
        cls.other = user('other', cls.a, 'sales', True)
        cls.foreign = user('foreign', cls.b, 'sales', True)
        cls.manager = user('manager', cls.a, 'manager')
        cls.admin = user('admin', cls.a, 'admin')
        cls.analyst = user('analyst', cls.a, 'analyst')
        cls.teams = cls.env['crm.team'].create([{'name': c.name, 'company_id': c.id} for c in (cls.a, cls.b)])
        cls.page = cls.env['gt.ad.connection'].with_user(cls.admin).create({
            'name': 'Fixture', 'external_page_id': '00123', 'default_team_id': cls.teams[0].id,
            'default_user_id': cls.owner.id}).with_env(cls.env)
        cls.form, cls.second = cls.env['gt.ad.form'].with_user(cls.manager).create([
            {'name': n, 'external_form_id': n, 'connection_id': cls.page.id}
            for n in ('31', '32')]).with_env(cls.env)
        cls.mapping = cls.env['gt.ad.form.mapping'].with_user(cls.manager).create({
            'form_id': cls.form.id, 'source_field_key': 'email', 'target_field': 'email_from'})
        cls.lead = cls.env['crm.lead'].create({'name': 'Fixture deal', 'company_id': cls.a.id,
                                               'user_id': cls.owner.id, 'team_id': cls.teams[0].id})
        cls.sub = cls.env['gt.ad.submission'].create({
            'form_id': cls.form.id, 'external_lead_id': '900', 'crm_lead_id': cls.lead.id})
        cls.pending = cls.env['gt.ad.submission'].create({'form_id': cls.second.id, 'external_lead_id': '901'})
        cls.answer = cls.env['gt.ad.submission.answer'].create({
            'submission_id': cls.sub.id, 'source_field_key': 'other', 'answer_value': ['<script>1</script>', 'b']})

    @staticmethod
    def mock_http(responses):
        return patch('requests.sessions.Session.request', autospec=True, side_effect=responses)

