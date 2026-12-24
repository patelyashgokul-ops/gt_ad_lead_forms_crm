from unittest.mock import patch

from odoo import Command, fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged

from .common import AdCase, PREFIX
from ..services.identity import email_key, phone_key
from ..services.synchronization import persist

EMAIL = 'buyer@example.org'
PHONE = '+91 98765 43210'


@tagged('post_install', '-at_install')
class TestProcessing(AdCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.owner.write({'group_ids': [Command.link(cls.env.ref(PREFIX+'manager').id)]})
        cls.teams[0].user_id = cls.owner
        cls.page.default_crm_record_type = 'opportunity'
        cls.page.contact_country_id = cls.env.ref('base.in')
        for form in (cls.form, cls.second):
            for key, target in [('phone', 'phone'), ('name', 'contact_name'), ('email', 'email_from')]:
                if form == cls.form and key == 'email':
                    continue
                cls.mapping.sudo().create(dict(form_id=form.id, source_field_key=key, target_field=target))

    def enquiry(self, number, email=EMAIL, phone=None, form=None, process=True):
        form = form or self.form
        values = dict(form_id=form.id, external_lead_id=str(number),
                      submitted_at='2020-01-01 00:00:00' if number == 102 else '2021-01-01 00:00:00',
                      platform='facebook' if form == self.form else 'instagram')
        answers = {'name': ['Synthetic'], 'user_id': ['99999']}
        if email:
            answers['email'] = [email]
        if phone:
            answers['phone'] = [phone]
        self.assertEqual(persist(form, values, answers), 'ready')
        sub = self.sub.search([('external_lead_id', '=', str(number))])
        if process:
            sub._process_local()
        return sub

    def wizard(self, sub, target=None, action='link'):
        wiz = self.env['gt.ad.review'].with_user(self.owner).browse(sub.with_user(self.owner).action_review()['res_id'])
        self.assertTrue(wiz.incoming)
        self.assertTrue(wiz.candidates)
        wiz.write(dict(choice=action, target_id=target.id if target else False,
                       reason='same' if target else 'different'))
        return wiz

    def test_email(self):
        self.assertEqual(email_key(' Buyer@Example.ORG '), (EMAIL, 'valid'))
        self.assertEqual(email_key(''), (False, 'missing'))
        for bad in ('a@', 'a b@xyz.com', 'x..y@example.org', 'bad'):
            self.assertEqual(email_key(bad), (False, 'invalid'))
        for name in ('buy.er', 'buyer+ad'):
            self.assertEqual(email_key(name+'@example.org')[0], name+'@example.org')
        self.assertEqual(email_key('a@bücher.de'), email_key('a@xn--bcher-kva.de'))

    def test_phone(self):
        for value in (PHONE, '0091 (98765) 43210', '+91-98765-43210'):
            self.assertEqual(phone_key(value), ('+919876543210', 'valid'))
        self.assertEqual(phone_key('09876543210', self.page.contact_country_id), phone_key(PHONE))
        self.assertEqual(phone_key('09876543210'), (False, 'uncertain'))
        self.assertFalse(phone_key('+1234567890')[0])
        self.assertNotEqual(phone_key('+12025550123'), phone_key('+442025550123'))

    def test_cross_form(self):
        partners = self.env['res.partner'].search_count([])
        orders = self.env['sale.order'].search_count([])
        a = self.enquiry(101, phone=PHONE)
        self.assertEqual(a.processing_state, 'imported', a.last_error_code)
        lead = a.crm_lead_id
        self.assertEqual((lead.contact_name, lead.user_id, lead.team_id, lead.type),
                         ('Synthetic', self.owner, self.teams[0], 'opportunity'))
        self.assertFalse(lead.partner_id)
        self.assertFalse(lead.gt_ad_primary_ad_id)
        self.assertEqual(persist(self.form, {'external_lead_id':'101'}, {}), 'duplicate')
        a._process_local()
        b = self.enquiry(102, EMAIL.upper(), '09876543210', self.second)
        self.assertEqual(b.evidence, 'Both')
        self.wizard(b, lead).action_apply()
        self.assertEqual(lead.gt_ad_primary_submission_id, a)
        self.assertEqual(b.attribution_role, 'assisted')
        self.assertEqual(lead.gt_ad_submission_count, 2)
        c = self.enquiry(103, form=self.second)
        self.assertEqual(c.evidence, 'Email')
        wiz = self.wizard(c, action='separate')
        wiz.action_apply()
        with self.assertRaises(UserError):
            wiz.action_apply()
        self.assertEqual(c.decision_ids.reason, 'different')
        self.assertEqual(len((a|b|c).crm_lead_id), 2)
        self.assertEqual(c.attribution_role, 'primary')
        self.assertEqual(self.env['res.partner'].search_count([]), partners)
        self.assertEqual(self.env['sale.order'].search_count([]), orders)

    def test_conflict(self):
        a = self.enquiry(201)
        b = self.enquiry(202, None, PHONE)
        c = self.enquiry(203, EMAIL, PHONE, self.second)
        self.assertEqual(c.evidence, 'Conflicting identity')
        self.assertEqual(c.candidate_count, 2)
        for tag in ('Email','Phone','Conflict','Multiple'):
            self.assertIn(c.id, self.sub.with_user(self.owner).search([('review_filter','in',[tag])]).ids)
        self.wizard(c, action='defer').action_apply()
        self.assertFalse(c.crm_lead_id)
        self.assertEqual(c.processing_state, 'duplicate_review')
        self.wizard(c, a.crm_lead_id).action_apply()
        b.crm_lead_id.phone = False
        self.assertEqual(self.enquiry(204, None, PHONE, self.second).evidence, 'Phone')
        self.assertEqual(self.enquiry(205, None).processing_state, 'imported')

    def test_native(self):
        self.lead.email_from = EMAIL
        before = self.lead.read(['name','user_id','team_id','partner_id','email_from','campaign_id','stage_id'])
        sub = self.enquiry(301)
        self.wizard(sub, self.lead).action_apply()
        self.assertEqual(self.lead.read(list(before[0])), before)
        self.assertEqual(sub.attribution_role, 'assisted')
        self.assertFalse(self.lead.gt_ad_primary_submission_id)
        self.assertIn(sub.id, self.lead.with_user(self.owner).gt_ad_submission_ids.ids)

    def test_stale(self):
        a = self.enquiry(401)
        b = self.enquiry(402)
        wizard = self.wizard(b, a.crm_lead_id)
        a.crm_lead_id.email_from = 'changed@example.org'
        with self.assertRaises(UserError):
            wizard.action_apply()
        with self.assertRaises(UserError):
            self.wizard(b, self.lead).action_apply()
        self.assertFalse(b.crm_lead_id)

    def test_restricted(self):
        a = self.enquiry(501)
        a.crm_lead_id.user_id = self.other
        b = self.enquiry(502)
        limited = b.with_user(self.owner)
        self.assertEqual(limited.candidate_count, 0)
        with self.assertRaises(AccessError):
            limited.action_review()
        for user in (self.analyst, self.other, self.foreign):
            with self.assertRaises(AccessError):
                b.with_user(user).action_process()
            with self.assertRaises(AccessError):
                b.with_user(user).action_review()
        with self.assertRaises(AccessError):
            b.with_user(self.owner).with_context(skip_checks=True).write({'attribution_role':'primary'})
        with self.assertRaises(AccessError):
            self.env['gt.ad.identity'].with_user(self.owner).search([])

    def test_history(self):
        a = self.enquiry(601)
        lead = a.crm_lead_id
        initial = lead.stage_id
        lead.action_set_won()
        self.assertEqual(self.enquiry(602).processing_state, 'duplicate_review')
        self.assertEqual(lead.won_status, 'won')
        lead.stage_id = initial
        lead.action_set_lost()
        self.assertEqual(self.enquiry(603).processing_state, 'duplicate_review')
        self.assertFalse(lead.active)
        lead.action_unarchive()
        lead.action_archive()
        self.assertEqual(self.enquiry(604).processing_state, 'duplicate_review')
        self.assertFalse(lead.active)
        self.assertEqual(lead.gt_ad_primary_submission_id, a)
        with self.assertRaises(UserError):
            lead.unlink()
        with self.assertRaises(UserError):
            lead.write(dict(company_id=self.b.id, team_id=False, user_id=False))
        self.lead.create({'name':'Unlinked'}).unlink()

    def test_merge(self):
        a = self.enquiry(701)
        b = self.enquiry(702)
        self.wizard(b, a.crm_lead_id).action_apply()
        c = self.enquiry(703, 'other@example.org')
        deals = (a|c).crm_lead_id
        order = self.env['sale.order'].create(dict(partner_id=self.owner.partner_id.id,
                                                     opportunity_id=c.crm_lead_id.id))
        self.env['crm.merge.opportunity'].with_context(active_ids=deals.ids).create({}).action_merge()
        self.assertEqual(len(deals.exists()), 1)
        self.assertEqual(len((a|b|c).crm_lead_id), 1)
        self.assertEqual(order.opportunity_id, a.crm_lead_id)
        self.assertEqual(a.crm_lead_id.gt_ad_primary_submission_id, a)
        self.assertEqual((b.attribution_role,c.attribution_role), ('assisted','assisted'))
        self.assertEqual(len((a|b|c).decision_ids.filtered('correlation')), 3)

    def test_mixed_merge(self):
        sub = self.enquiry(801)
        old = sub.crm_lead_id
        with self.assertRaises(UserError):
            (self.lead | old).merge_opportunity()
        self.assertEqual(sub.crm_lead_id, old)
        self.assertEqual(sub.attribution_role, 'primary')

    def test_conversion(self):
        self.owner.write({'group_ids':[Command.link(self.env.ref('crm.group_use_lead').id)]})
        self.teams[0].use_leads = True
        self.form.write(dict(routing_override=True, team_id=self.teams[0].id,
                             user_id=self.owner.id, crm_record_type='lead'))
        sub = self.enquiry(811)
        lead = sub.crm_lead_id
        self.assertEqual(lead.type, 'lead')
        report = self.env['gt.ad.intelligence'].with_user(self.owner)
        filters = dict(period='custom', start='2021-01-01', end='2021-01-01', form='31')
        self.assertEqual(report.report(filters)['metrics']['lead'], 1)
        for number in (812,813):
            self.wizard(self.enquiry(number),lead).action_apply()
        self.env['crm.lead2opportunity.partner.mass'].with_context(active_ids=lead.ids).create({}).action_apply()
        self.assertEqual(lead.type, 'opportunity')
        self.assertEqual(report.report(filters)['metrics']['opportunities'], 1)
        self.assertEqual(lead.gt_ad_primary_submission_id, sub)
        self.assertEqual(lead.gt_ad_submission_count, 3)

    def test_retry(self):
        sub = self.enquiry(820, process=False)
        self.mapping.required = True
        self.page.default_crm_record_type = 'lead'
        sub.action_process()
        self.assertEqual(sub.last_error_code, 'crm_type')
        self.page.default_crm_record_type = 'opportunity'
        self.owner.active = False
        sub.action_process()
        self.assertEqual(sub.last_error_code, 'routing_invalid')
        self.owner.active = True
        self.teams[0].user_id = self.owner
        sub.action_process()
        self.assertEqual(sub.processing_state, 'imported')

    def test_atomic(self):
        sub = self.enquiry(830, process=False)
        count = self.lead.search_count([])
        for model in ('gt.ad.decision','gt.ad.identity'):
            with patch.object(type(self.env[model]),'create',side_effect=ValueError(EMAIL)):
                sub.action_process()
            self.assertEqual(sub.processing_state, 'failed')
            self.assertNotIn(EMAIL, sub.last_error_summary)
            self.assertFalse(sub.crm_lead_id or sub.decision_ids)
            self.assertEqual(self.lead.search_count([]), count)
        original = type(sub).write

        def reject_primary(records, values):
            result = original(records, values)
            if values.get('attribution_role') == 'primary':
                records.flush_recordset()
                raise UserError('Simulated failure after attribution')
            return result

        with patch.object(type(sub), 'write', reject_primary):
            sub.action_process()
        self.assertEqual(sub.processing_state, 'failed')
        self.assertFalse(sub.crm_lead_id or sub.decision_ids or sub.primary_assigned_at)
        self.assertEqual(self.lead.search_count([]), count)
        sub.action_process()
        self.assertEqual(sub.processing_state, 'imported')

    def test_erased(self):
        self.pending.write(dict(processing_state='erased',personal_data_erased_at=fields.Datetime.now()))
        self.pending._process_local(retry=True)
        self.assertFalse(self.pending.crm_lead_id)

    def test_company(self):
        self.teams[1].user_id = self.foreign
        page = self.page.create(dict(name='Other', external_page_id='888', company_id=self.b.id,
            default_user_id=self.foreign.id, default_team_id=self.teams[1].id, default_crm_record_type='opportunity'))
        form = self.form.create(dict(name='Other', external_form_id='889', connection_id=page.id))
        self.mapping.sudo().create(dict(form_id=form.id, source_field_key='email', target_field='email_from'))
        a = self.enquiry(841)
        b = self.enquiry(842, form=form)
        self.assertEqual(b.crm_lead_id.company_id, self.b)
        self.assertEqual(a.crm_lead_id.company_id, self.a)
        self.assertEqual((a.attribution_role, b.attribution_role), ('primary','primary'))
        c = self.enquiry(843)
        self.assertEqual(c.candidate_count, 1)
        with self.assertRaises(UserError):
            self.wizard(c, b.crm_lead_id).action_apply()
        self.assertFalse(c.crm_lead_id)

    def test_neutral(self):
        shared = self.lead.create(dict(name='Shared',company_id=False,user_id=False,team_id=False,email_from=EMAIL))
        self.assertFalse(shared.company_id)
        self.assertEqual(self.enquiry(850).processing_state,'imported')
        self.assertFalse(shared.company_id)

    def test_mapping_and_cron(self):
        sub = self.enquiry(860, None, process=False)
        self.mapping.required = True
        self.sub._cron_process()
        self.assertEqual(sub.last_error_code, 'mapping_invalid')
        self.assertFalse(sub.crm_lead_id)
        self.mapping.required = False
        sub.action_process()
        self.assertEqual(sub.processing_state,'imported')

    def test_rollback_after_merge(self):
        a = self.enquiry(871)
        b = self.enquiry(872,'other@example.org')
        deals = (a|b).crm_lead_id
        with patch.object(type(deals),'unlink',side_effect=UserError('Simulated failure')):
            with self.assertRaises(UserError):
                deals.merge_opportunity()
        self.assertEqual(len((a|b).crm_lead_id),2)
        self.assertEqual((a|b).mapped('attribution_role'), ['primary','primary'])
        self.assertFalse((a|b).decision_ids.filtered('correlation'))


    def test_explicit_country(self):
        self.page.contact_country_id = self.env.ref('base.us')
        self.form.country_answer_key = 'country'
        sub = self.enquiry(880, None, '09876543210', process=False)
        self.answer.create(dict(submission_id=sub.id, source_field_key='country', answer_value=['IN']))
        sub.action_process()
        other = self.enquiry(881, None, PHONE, self.second)
        self.assertEqual(other.evidence, 'Phone')

    def test_approval(self):
        a = self.enquiry(882)
        b = self.enquiry(883)
        wiz = self.wizard(b, a.crm_lead_id)
        wiz.reason = False
        with self.assertRaises(UserError):
            wiz.action_apply()
        with self.assertRaises(AccessError):
            wiz.write({'submission_id':a.id})
        with self.assertRaises(AccessError):
            a.decision_ids.with_user(self.owner).write({'reason':'shared'})
        with self.assertRaises(AccessError):
            a.decision_ids.with_user(self.owner).unlink()
        with self.assertRaises(AccessError):
            self.env['gt.ad.review'].with_user(self.owner).create(dict(submission_id=b.id))
        self.assertEqual(b.processing_state, 'duplicate_review')
        with self.assertRaises(UserError):
            self.lead.with_user(self.owner).write({'gt_ad_primary_submission_id':a.id})
        with self.assertRaises(UserError):
            self.lead.with_user(self.owner).create({'name':'Forgery', 'gt_ad_primary_submission_id':a.id})
        with self.assertRaises(AccessError):
            b.with_user(self.owner).create({'form_id':self.form.id, 'external_lead_id':'998',
                'processing_state':'imported', 'crm_lead_id':self.lead.id, 'attribution_role':'primary'})

    def test_form_route(self):
        alternate = self.teams.create(dict(name='Other team',company_id=self.a.id,user_id=self.other.id))
        self.form.write(dict(routing_override=True,team_id=alternate.id,user_id=self.other.id,
                             crm_record_type='opportunity'))
        sub = self.enquiry(884)
        self.assertEqual(sub.crm_lead_id.team_id, alternate)
        self.assertEqual(sub.crm_lead_id.user_id, self.other)

    def test_backfill(self):
        self.lead.write(dict(email_from=EMAIL))
        self.env['gt.ad.identity'].search([('lead_id','=',self.lead.id)]).unlink()
        self.assertTrue(self.env['gt.ad.identity']._backfill())
        self.assertEqual(self.enquiry(885).evidence,'Email')

    def test_manual(self):
        sub = self.enquiry(886,process=False)
        sub.with_user(self.owner).with_context(default_partner_id=self.owner.partner_id.id).action_process()
        self.assertEqual(sub.processing_state, 'imported', sub.last_error_code)
        self.assertFalse(sub.crm_lead_id.partner_id)
