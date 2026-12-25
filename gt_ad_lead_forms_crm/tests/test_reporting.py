import json

from odoo import Command, fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged

from .common import AdCase, PREFIX


@tagged('post_install', '-at_install')
class TestIntelligence(AdCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.admin.write(dict(group_ids=[Command.link(cls.env.ref(g).id) for g in (PREFIX+'finance', 'sales_team.group_sale_manager')]))
        cls.report = cls.env['gt.ad.intelligence'].with_user(cls.admin)
        cls.lead.write(dict(type='opportunity', expected_revenue=99999))
        cls.product = cls.env['product.product'].create(dict(name='Synthetic service', type='service'))
        cls.base = dict(period='custom', start='2025-01-01', end='2025-01-31', group='ad')
        cls.first = cls.touch('5001', cls.lead)

    @classmethod
    def touch(cls, key, lead, ad='30', role='primary', day='2025-01-15 00:00:00', **extra):
        values = dict(form_id=cls.form.id, external_lead_id=key, crm_lead_id=lead.id,
                      submitted_at=day, platform='facebook' if role == 'primary' else 'instagram',
                      external_campaign_id=ad, external_ad_id=ad, traffic='paid',
                      ad_name='Equal', campaign_name='Same', attribution_role=role,
                      primary_assigned_at=day if role == 'primary' else False,
                      processing_state='imported', duplicate_resolution='new_deal' if role == 'primary' else 'linked_existing')
        return cls.sub.create(dict(values, **extra))

    def order(self, amount, lead=None, confirm=True, currency=None):
        values = dict(partner_id=self.owner.partner_id.id, opportunity_id=(lead or self.lead).id,
                      order_line=[Command.create(dict(product_id=self.product.id, product_uom_qty=2,
                                   price_unit=amount, discount=50, tax_ids=[Command.clear()]))])
        if currency:
            values['pricelist_id'] = self.env['product.pricelist'].create(
                dict(name='Test prices', currency_id=currency.id)).id
        order = self.env['sale.order'].create(values)
        if confirm:
            order.action_confirm()
            order.date_order = '2025-02-10 00:00:00'
        self.assertEqual(order.amount_untaxed, amount)
        return order

    def metrics(self, **filters):
        return self.report.report(dict(self.base, **filters))['metrics']

    def check(self, **expected):
        actual = self.metrics()
        self.assertEqual({k: actual[k] for k in expected}, expected)

    def test_primary_and_assists(self):
        self.touch('5002', self.lead, '40', 'assisted', '2025-01-01 00:00:00')
        a = self.order(5000)
        self.check(submissions=2, imported=2, deals=1, open=1, linked=1, assisted=1, orders=1, value=5000)
        for group in ('ad', 'campaign'):
            data = self.report.report(dict(self.base, group=group))
            self.assertEqual({r['key']:r['value'] for r in data['rows']}, {'30':5000, '40':0})
        self.assertEqual(self.metrics(platform='instagram')['deals'], 0)
        self.assertEqual(self.metrics(platform='instagram')['assisted'], 1)
        self.assertEqual(self.metrics(ad='40')['value'], 0)
        self.assertEqual(self.metrics(ad='30')['value'], 5000)
        self.assertEqual(self.report.report(self.base, 'orders')['domain'][0][2], a.ids)
        self.assertEqual(self.report.report(self.base, 'deals')['domain'][0][2], self.lead.ids)

    def test_grains(self):
        for key in ('5002', '5003'):
            self.touch(key, self.lead, '40', 'assisted')
        self.order(3000)
        self.order(2000)
        self.check(submissions=3, deals=1, assisted=1, orders=2, value=5000)
        self.assertEqual(self.metrics(ad='40')['assisted'], 1)
        self.touch('5004', self.lead, '50', 'assisted')
        self.check(assisted=1, orders=2, value=5000)

    def test_lifecycle(self):
        a = self.order(1000)
        b = self.order(2000, confirm=False)
        self.order(3000)._action_cancel()
        self.check(orders=1, value=1000)
        b.state = 'sent'
        self.check(orders=1, value=1000)
        b.action_confirm()
        self.check(orders=2, value=3000)
        a._action_cancel()
        self.check(orders=1, value=2000)
        b.order_line.price_unit = 1250
        self.check(value=1250)
        b.order_line = [Command.create(dict(product_id=self.product.id, price_unit=250, tax_ids=[Command.clear()]))]
        self.check(value=1500, orders=1)

    def test_reassignment(self):
        second = self.lead.copy()
        self.touch('5002', second, '40')
        order = self.order(1000)
        order.opportunity_id = second
        self.check(orders=0, review=1, value=0)
        with self.assertRaises(AccessError):
            order.gt_ad_review = False
        order.with_user(self.admin).action_accept_ad_origin()
        self.assertEqual(self.metrics(ad='40')['value'], 1000)

    def test_foreign(self):
        self.assertEqual(self.a.currency_id, self.env.ref('base.USD'))
        eur = self.env.ref('base.EUR')
        eur.active = True
        self.order(1000)
        foreign = self.order(1000, currency=eur)
        self.assertEqual(foreign.currency_id, eur)
        rates = self.env['res.currency.rate']
        rates.create(dict(company_id=self.a.id, currency_id=eur.id, name='2025-02-20', rate=2))
        self.check(orders=2, missing=1, value=1000)
        rates.create(dict(company_id=self.a.id, currency_id=eur.id, name='2025-02-09', rate=1/1.1))
        self.check(orders=2, missing=0, value=2100)
        rates.create(dict(company_id=self.a.id, currency_id=eur.id, name=fields.Date.today(), rate=4))
        self.check(value=2100)

    def test_existing(self):
        old = self.lead.copy()
        self.order(10000, old)
        self.touch('5002', old, '40', 'assisted')
        values = self.metrics(ad='40')
        self.assertEqual([values[k] for k in ('submissions','assisted','existing','deals','value')], [1,1,1,0,0])

    def test_outcomes(self):
        self.check(open=1, rate=0, closed=None, value=0)
        self.lead.action_set_won()
        self.check(won=1, rate=100, closed=100, value=0)
        self.lead.stage_id = self.env['crm.stage'].search([('is_won', '=', False)], limit=1)
        self.lead.action_set_lost()
        self.check(lost=1, rate=0, closed=0)
        self.lead.write(dict(active=True, stage_id=self.env['crm.stage'].search([('is_won','=',False)],limit=1).id))
        self.check(open=1)
        self.lead.write(dict(active=False, probability=35))
        self.check(archived=1, lost=0)

    def test_unqualified(self):
        self.lead.type = 'lead'
        self.check(deals=1, lead=1, opportunities=0, rate=None, coverage=100)

    def test_cohort(self):
        self.order(123)
        self.touch('5002', self.lead, '40', 'assisted', '2025-02-01 00:00:00')
        self.check(value=123, submissions=1, assisted=0)
        self.assertEqual(self.metrics(mode='activity')['value'], 0)
        feb = dict(start='2025-02-01', end='2025-02-28')
        self.assertEqual(self.metrics(**feb)['value'], 0)
        self.assertEqual(self.metrics(mode='activity', **feb)['value'], 123)
        self.admin.tz = 'America/New_York'
        self.check(submissions=2, assisted=1)

    def test_access(self):
        self.order(200)
        for user in (self.owner, self.analyst, self.manager):
            service = self.report.with_user(user)
            data = service.report(self.base)
            self.assertNotIn('value', data['metrics'])
            for key in ['credential', 'answer_value', 'email_from', 'phone', 'external_lead_id']:
                self.assertNotIn(key, json.dumps(data, default=str))
            with self.assertRaises(AccessError):
                service.report(self.base, 'orders')
        with self.assertRaises(AccessError):
            self.report.with_user(self.analyst).report(self.base, 'submissions')
        self.assertEqual(self.report.with_user(self.analyst).report(self.base)['metrics']['deals'], 1)
        self.assertEqual(self.report.with_user(self.other).report(self.base)['metrics']['deals'], 0)
        with self.assertRaises(AccessError):
            self.report.with_user(self.foreign).report(dict(self.base, company=str(self.a.id)))
        self.assertEqual(self.report.with_user(self.foreign).report(self.base)['metrics']['submissions'], 0)

    def test_params(self):
        for bad in [dict(domain=[]),dict(group='email_from'),dict(start='2022-01-01'),
                    dict(end='no'),dict(offset='-1'),dict(seller=1)]:
            with self.assertRaises(ValidationError):
                self.metrics(**bad)
        self.assertEqual(self.metrics(form='31',team=str(self.lead.team_id.id),seller=str(self.owner.id))['deals'],1)
        self.assertEqual(self.metrics(form='32')['deals'],0)

    def test_quality_and_erasure(self):
        self.touch('5002', self.lead, False, 'assisted', traffic=False, platform='unknown')
        self.touch('5003', self.lead, False, 'assisted', traffic='organic')
        self.check(incomplete=1)
        self.assertEqual(self.metrics(quality='Organic')['submissions'], 1)
        self.assertEqual(self.metrics(platform='unknown')['submissions'], 1)
        self.first._erase('request')
        self.check(erased=1, deals=1)
        self.assertFalse(self.first.ad_name)

    def test_erased_unknown_source_and_orders(self):
        order = self.order(450)
        additional = self.touch('5099', self.lead, False, 'assisted', traffic=False)
        additional._erase('request')
        self.first._erase('request')
        self.check(deals=1, erased=2, incomplete=1, orders=1, value=450)
        limited = self.metrics(quality='Erased · limited')
        self.assertEqual((limited['submissions'], limited['assisted'], limited['value']), (1, 1, 0))
        self.assertEqual((order.state, order.opportunity_id, order.amount_untaxed), ('sale', self.lead, 450))

    def test_distinct_win_rate_denominators(self):
        for key in ('5011', '5012', '5013'):
            deal = self.lead.copy()
            self.touch(key, deal)
        self.lead.action_set_won()
        deal.action_set_lost()
        self.check(opportunities=4, open=2, won=1, lost=1, rate=25, closed=50, orders=0, value=0)

    def test_merge(self):
        other = self.lead.copy()
        self.touch('5002', other, '40')
        order = self.order(300, other, confirm=False)
        self.env['crm.merge.opportunity'].with_context(active_ids=(self.lead|other).ids).create({}).action_merge()
        order.action_confirm()
        self.check(deals=1, orders=1, value=300, assisted=1)
        third = order.opportunity_id.copy()
        self.touch('5003', third, '50')
        with self.assertRaises(UserError):
            (order.opportunity_id | third).merge_opportunity()
        self.check(deals=2, orders=1, value=300)

    def test_pagination(self):
        for i in range(20):
            self.touch(str(6000+i), self.lead, str(100+i), 'assisted')
        data = self.report.report(self.base)
        self.assertEqual(len(data['rows']), 15)
        self.assertEqual(data['metrics']['submissions'],21)
        self.assertEqual(len(self.report.report(dict(self.base,offset='15'))['rows']),6)
        self.assertIsNone(self.metrics(ad='999999')['rate'])

    def test_order_rounding_and_archive(self):
        euro = self.env.ref('base.EUR')
        euro.active = True
        self.env['res.currency.rate'].create(dict(company_id=self.a.id, currency_id=euro.id,
                                                  name='2025-02-09', rate=1/1.104))
        for _ in range(2):
            self.order(1, currency=euro)
        self.order(0)
        self.lead.action_set_lost()
        self.check(orders=3, lost=1, value=2.20)

    def test_unauthorized_and_native_views(self):
        with self.assertRaises(AccessError):
            self.report.with_user(self.env.ref('base.public_user')).report({})
        with self.assertRaises(AccessError):
            self.report.with_user(self.owner).report(self.base, 'failures')
        for view_id, kind in self.report.report(self.base, 'submissions')['views'][2:]:
            arch = self.sub.with_user(self.admin).get_view(view_id,kind)['arch']
            self.assertNotIn('amount_untaxed', arch)
            self.assertNotIn('crm_lead_id', arch)

    def test_orders_and_invoice_independence(self):
        self.order(450)
        unrelated = self.lead.copy()
        self.order(700, unrelated)
        self.check(orders=1, value=450)
        self.env['account.move'].create(dict(move_type='out_refund',partner_id=self.owner.partner_id.id,
            invoice_line_ids=[Command.create(dict(product_id=self.product.id,price_unit=450))]))
        self.check(orders=1, value=450)

    def test_company_currencies(self):
        self.order(10000)
        inr = self.env.ref('base.INR')
        inr.active = True
        self.b.currency_id = inr
        self.foreign.write(dict(group_ids=[Command.link(self.env.ref(PREFIX+'finance').id)]))
        page = self.page.with_company(self.b).create(dict(name='India', external_page_id='9898'))
        form = self.form.with_company(self.b).create(dict(connection_id=page.id, name='India', external_form_id='1212'))
        lead = self.env['crm.lead'].with_company(self.b).create(dict(name='India', type='opportunity',
            company_id=self.b.id, user_id=self.foreign.id, team_id=self.teams[1].id))
        self.touch('6000', lead, form_id=form.id)
        partner = self.env['res.partner'].with_company(self.b).create(dict(name='Synthetic customer'))
        prices = self.env['product.pricelist'].with_company(self.b).create(dict(name='India',currency_id=inr.id))
        order = self.env['sale.order'].with_company(self.b).create(dict(partner_id=partner.id,
            user_id=self.foreign.id, opportunity_id=lead.id, pricelist_id=prices.id,
            order_line=[Command.create(dict(product_id=self.product.id,price_unit=500000,tax_ids=[Command.clear()]))]))
        order.action_confirm()
        data = self.report.with_user(self.foreign).report(self.base)
        self.assertEqual((data['currency'], data['metrics']['value']), ('INR', 500000))
        self.check(value=10000, orders=1)

    def test_operational_and_mapping(self):
        self.sub.create(dict(form_id=self.form.id, external_lead_id='5002', mapping_state='issues',
                             processing_state='failed', submitted_at='2025-01-21 00:00:00'))
        self.check(submissions=2, imported=1, linked=0)
        first = self.report.report(self.base)
        second = self.report.report(dict(self.base,ad='30'))
        self.assertEqual(first['health'], second['health'])
        self.assertGreaterEqual(first['health']['mapping'], 1)
        self.assertEqual(self.report.report(self.base,'mapping')['res_model'], 'gt.ad.submission')


