import hmac
import json
import os
from datetime import timedelta
from unittest.mock import patch

from odoo import Command
from odoo.exceptions import AccessError, UserError
from odoo.tests import HttpCase, tagged

from .common import AdCase, PREFIX
from .test_acquisition import batch, item, lead, response, error
from ..services import synchronization as sync, webhook
from ..services.meta_client import credential, Failure

HOST = 'hooks.example.org'
SECRET = 'synthetic-app-secret-004'
TOKEN = 'synthetic-verify-004'


def setup(case):
    app = case.env['gt.ad.webhook.config'].create(dict(name='Synthetic', external_app_id='12678', enabled=True))
    secret, token = webhook.keys(app)
    env = patch.dict(os.environ, {secret: SECRET, token: TOKEN, case.page.credential_reference: 'PAGE_TEST_ONLY',
                                 'GT_META_HOST_' + case.env.cr.dbname: HOST})
    env.start()
    case.addCleanup(env.stop)
    case.page.webhook_id = app
    case.page._system_update(page_ok=True, leads_ok=True, connection_state='connected',
                             signature=credential(case.page)[1])
    case.form._system_update(discovered_at=sync.now(), questions={'email': {'type': 'EMAIL'}})
    case.form.sync_enabled = True
    case.app = app
    case.events = case.env['gt.ad.webhook.event']


def change(key='486', page='00123', form='31'):
    return dict(field='leadgen', value=dict(page_id=page, form_id=form, leadgen_id=key))


def payload(*changes):
    return json.dumps(dict(object='page', entry=[dict(id='00123', changes=list(changes))]), indent=2).encode()


def signature(raw):
    return 'sha256=' + hmac.digest(SECRET.encode(), raw, 'sha256').hex()


@tagged('post_install', '-at_install')
class TestCallback(HttpCase):
    def setUp(self):
        super().setUp()
        self.page = self.env['gt.ad.connection'].create(dict(name='Callback', external_page_id='00123'))
        self.form = self.env['gt.ad.form'].create(dict(name='Form', external_form_id='31', connection_id=self.page.id))
        setup(self)
        self.path = webhook.PATH + self.app.endpoint_key
        self.params = {'hub.mode': 'subscribe', 'hub.challenge': '00079', 'hub.verify_token': TOKEN}
        self.env.flush_all()

    def get(self, **kwargs):
        return self.url_open(self.path, params=dict(self.params, **kwargs), headers={'Connection': 'close', 'Host': HOST})

    def post(self, raw, sig=None, mime='application/json'):
        headers = {'Content-Type': mime, 'Connection': 'close', 'Host': HOST}
        if sig != '':
            headers['X-Hub-Signature-256'] = sig or signature(raw)
        return self.url_open(self.path, data=raw, headers=headers)

    def test_challenge(self):
        for args in [{'hub.mode': 'bad'}, {'hub.verify_token': 'bad'}, {'hub.challenge': 'x'},
                     {'hub.challenge': '1'*65}, {'db': self.env.cr.dbname}]:
            res = self.get(**args)
            self.assertEqual(res.status_code, 403)
            self.assertNotIn(TOKEN, res.text)
        self.assertEqual(self.get(**{'hub.verify_token': None}).status_code, 403)
        self.assertEqual(self.get().text, '00079')
        self.assertFalse(self.events.search([('config_id','=',self.app.id)]))
        self.assertFalse(self.env['gt.ad.submission'].search([('form_id', '=', self.form.id)]))
        self.assertEqual(self.url_open(self.path, method='PUT', headers={'Connection': 'close', 'Host': HOST}).status_code, 405)
        with patch('odoo.addons.gt_ad_lead_forms_crm.controllers.meta_webhook.db_list', return_value=['a','b']):
            self.assertEqual(self.get().status_code, 403)
        self.app.enabled = False
        self.env.flush_all()
        self.assertEqual(self.get().status_code, 403)
        self.path = webhook.PATH + '0'*48
        self.assertEqual(self.get().status_code, 403)

    def test_signed_delivery(self):
        self.assertEqual(self.get().status_code, 200)
        raw = payload(change())
        sig = signature(raw)
        for bad in ['', 'bad', 'sha1='+'0'*40, 'sha256='+'0'*64, sig+','+sig, sig+'0'*500]:
            self.assertEqual(self.post(raw, bad).status_code, 403)
        self.assertEqual(self.post(raw+b' ', sig).status_code, 403)
        self.assertEqual(self.post(raw, mime='text/plain').status_code, 415)
        self.assertEqual(self.post(b'{' ).status_code, 400)
        # Send only the oversized declaration. Sending a body while Odoo closes
        # the socket can reset a Windows client before it reads the status.
        oversized = self.url_open(self.path, method='POST', headers={
            'Host': HOST, 'Connection': 'close', 'Content-Type': 'application/json',
            'Content-Length': str(webhook.MAX_BODY + 1), 'X-Hub-Signature-256': sig})
        self.assertEqual(oversized.status_code, 413)
        with self.assertRaises(ValueError):
            webhook.parse(b' '*1048577)
        self.assertEqual(self.post(payload(*[change()]*1001)).status_code, 400)
        self.assertEqual(self.post(b'['*50+b']'*50).status_code, 400)
        self.assertFalse(self.events.search([('config_id','=',self.app.id)]))
        with patch.object(type(self.events), 'create', side_effect=RuntimeError('private')):
            res = self.post(raw)
            self.assertEqual(res.status_code, 503)
            self.assertNotIn('private', res.text)
        with patch.object(sync, 'single') as fetch:
            for _ in range(10):
                self.assertEqual(self.post(raw).status_code, 200)
            fetch.assert_not_called()
        self.env.invalidate_all()
        event = self.events.search([('config_id','=',self.app.id)])
        self.assertEqual((len(event), event.deliveries, event.state), (1, 10, 'pending'))
        self.assertFalse(event.submission_id)
        self.assertFalse(self.env['gt.ad.submission'].search([('external_lead_id', '=', '486')]))


@tagged('post_install', '-at_install')
class TestWebhook(AdCase):
    def setUp(self):
        super().setUp()
        setup(self)
        self.app._verify(webhook.credentials(self.app)[2])
        self.teams[0].user_id = self.owner
        self.page.default_crm_record_type = 'opportunity'
        self.owner.write({'group_ids': [Command.link(self.env.ref(PREFIX+'manager').id)]})

    def enqueue(self, key='486', form='31', count=1):
        self.app._accept([('00123', form, key)] * count)
        return self.events.search([('external_lead_id', '=', key)])

    def run_queue(self, *responses):
        with self.mock_http(list(responses)) as http:
            self.events._cron_queue()
        return http.call_count

    def test_parser(self):
        big = 10**47 + 1
        body = json.loads(payload(change(big), change('1'), change(page='2'), {}, change(form=True),
                                  *[change(k) for k in (True, 1.2, [], {}, None, '-1', '1'*129)]))
        body['entry'].append(dict(id=42, changes=[change(444, 42)]))
        self.assertEqual(webhook.parse(json.dumps(body).encode()),
                         [('00123', '31', str(big)), ('00123', '31', '1'), ('42', '31', '444')])
        for raw in (b'{"object":"page","entry":[],"entry":[]}', b'NaN', b'{}', b'[]'):
            with self.assertRaises(ValueError):
                webhook.parse(raw)
        raw = payload(change())
        self.assertFalse(webhook.signed(b'wrong', raw, signature(raw)))
        self.assertTrue(webhook.signed(SECRET.encode(), raw, signature(raw)))

    def test_subscription(self):
        rows = batch(dict(id='12678', subscribed_fields=['leadgen']))
        with self.mock_http([response(rows)]) as http:
            self.page.with_user(self.admin).action_subscription()
            self.assertIn('/00123/subscribed_apps', str(http.call_args))
        self.assertIn('confirmed', self.page.subscription)
        with self.assertRaises(AccessError):
            self.page.with_user(self.manager).action_subscription()
        os.environ[webhook.keys(self.app)[0]] += 'changed'
        self.assertFalse(self.app._verified())
        event = self.enqueue()
        self.assertEqual(self.run_queue(), 0)
        self.assertEqual(event.state, 'waiting')

    def test_acquisition_and_replay(self):
        event = self.enqueue(count=10)
        self.assertEqual(self.run_queue(response(item()), response(lead('486', platform='fb'))), 2)
        sub = event.submission_id
        self.assertEqual((event.state, event.deliveries, sub.processing_state, sub.attribution_role),
                         ('completed', 10, 'imported', 'primary'))
        self.assertEqual(len(sub.answer_ids), 2)
        self.assertFalse(sub.external_ad_id)
        self.assertFalse(self.form.last_successful_sync)
        self.assertEqual(self.enqueue(), event)
        self.assertEqual(self.run_queue(), 0)
        with self.mock_http([response(item()), response(batch(lead('486', platform='fb')))]):
            log = sync.run(self.page, 'retrieve', self.form, scheduled=True)
        self.assertEqual((log.duplicate_count, log.created_count), (1, 0))
        self.assertEqual(len(sub.crm_lead_id.gt_ad_submission_ids), 1)
        report = self.env['gt.ad.intelligence'].with_user(self.owner)
        metrics = report.report({'form': '31', 'platform': 'facebook'})['metrics']
        self.assertEqual((metrics['submissions'], metrics['deals']), (1, 1))

    def test_missed_then_notification(self):
        old = sync.now() - timedelta(days=120)
        self.form._system_update(last_successful_sync=old)
        with self.mock_http([response(item()), response(batch(lead('486')))]):
            self.form._cron_sync()
        self.assertTrue(self.form.coverage_gap)
        self.assertGreater(self.form.last_successful_sync, old)
        event = self.enqueue()
        self.assertEqual(self.run_queue(), 0)
        self.assertEqual(event.submission_id.processing_state, 'imported')

    def test_source(self):
        self.app._accept([('99','31','486')])
        self.assertFalse(self.events.search([('config_id','=',self.app.id)]))
        event = self.enqueue(form='43')
        self.assertEqual(event.state, 'waiting')
        with self.assertRaises(UserError):
            event.with_user(self.manager).action_retry()
        self.enqueue()
        self.assertEqual(event.deliveries, 1)
        self.assertIn('conflict', self.app.last_disposition)
        self.page.active = False
        self.assertEqual(self.run_queue(), 0)

    def test_identity(self):
        for key, row in [('101',lead('333')), ('102',lead('102', form_id='32'))]:
            event = self.enqueue(key)
            self.run_queue(response(item()), response(row))
            self.assertEqual(event.state, 'failed')
            self.assertFalse(event.submission_id)

    def test_temporary(self):
        event = self.enqueue()
        self.run_queue(response({},503))
        self.assertEqual((event.state,event.attempts), ('retry',1))
        self.assertTrue(sync.now() < event.next_attempt <= sync.now()+timedelta(seconds=180))
        self.enqueue()
        self.assertEqual(event.attempts,1)
        event.next_attempt = sync.now()
        self.run_queue(response(item()), response(lead('486')))
        self.assertEqual((event.state,event.attempts), ('completed',2))
        self.assertIn('provider', event.history)

    def test_mapping_issue_retries_locally_only(self):
        self.mapping.required = True
        event = self.enqueue()
        self.assertEqual(self.run_queue(response(item()), response(lead('486', field_data=[]))), 2)
        sub = event.submission_id
        self.assertEqual((event.state, sub.mapping_state, sub.processing_state),
                         ('completed', 'issues', 'failed'))
        self.assertEqual(self.enqueue(), event)
        self.assertEqual(self.run_queue(), 0)
        self.mapping.required = False
        with self.mock_http([]) as provider:
            sub.with_user(self.owner).action_process()
            provider.assert_not_called()
        self.assertEqual((sub.processing_state, sub.attribution_role), ('imported', 'primary'))
        self.assertEqual(event.attempts, 1)

    def test_budget(self):
        event = self.enqueue()
        for i in range(5):
            event.next_attempt = sync.now()
            self.run_queue(response({},503))
            self.assertEqual(event.attempts, i+1)
        self.assertEqual(event.state,'failed')
        self.enqueue()
        with self.assertRaises(UserError):
            event.with_user(self.manager).action_retry()
        event.with_user(self.manager).action_reset()
        self.assertIn('Attempt 5',event.history)
        self.assertEqual(event.attempts,0)
        self.run_queue(error(190))
        self.assertEqual(event.state,'failed')
        self.assertEqual(self.page.connection_state,'attention_required')

    def test_rate(self):
        event = self.enqueue()
        self.run_queue(response({},429))
        self.assertTrue(self.page.retry_at)
        with self.assertRaises(UserError):
            event.with_user(self.manager).action_retry()
        self.assertEqual(self.run_queue(),0)
        event.with_user(self.manager).action_cancel()
        with self.assertRaises(UserError):
            event.with_user(self.manager).action_retry()

    def test_security(self):
        event = self.enqueue()
        for user in [self.owner,self.analyst,self.manager]:
            with self.assertRaises(AccessError):
                self.app.with_user(user).read(['endpoint_key'])
            with self.assertRaises(AccessError):
                event.with_user(user).write({'state':'completed'})
            with self.assertRaises(AccessError):
                self.sub.with_user(user).action_erasure()
        with self.assertRaises(AccessError):
            event.with_user(self.analyst).action_cancel()
        with self.assertRaises(AccessError):
            event.with_user(self.manager).export_data(['external_lead_id'])
        other = self.app.create(dict(company_id=self.b.id, external_app_id='315',name='B'))
        with self.assertRaises(AccessError):
            other.with_user(self.admin).read(['name'])
        with self.assertRaises(AccessError):
            self.env['gt.ad.erase'].with_user(self.admin).create(dict(submission_id=self.sub.id,summary='fake'))

    def test_erasure(self):
        event = self.enqueue()
        self.run_queue(response(item()),response(lead('486')))
        sub = event.submission_id
        deal = sub.crm_lead_id
        orders = self.env['sale.order'].search_count([])
        wizard = self.env['gt.ad.erase'].with_user(self.admin).browse(sub.with_user(self.admin).action_erasure()['res_id'])
        self.assertIn('2 answers', wizard.summary)
        self.assertIn(str(deal.id), wizard.summary)
        with self.assertRaises(AccessError):
            wizard.with_user(self.manager).action_confirm()
        wizard.action_confirm()
        self.assertFalse(sub.answer_ids)
        self.assertFalse(self.env['gt.ad.identity'].search([('submission_id','=',sub.id)]))
        self.assertEqual(event.state,'suppressed')
        for user in (self.analyst, self.other):
            with self.assertRaises(AccessError):
                sub.with_user(user).read(['external_lead_id'])
        self.assertTrue(deal.exists())
        self.assertEqual(self.env['sale.order'].search_count([]),orders)
        self.enqueue()
        self.assertEqual(self.run_queue(),0)
        with self.mock_http([response(item()),response(batch(lead('486')))]):
            self.assertEqual(sync.run(self.page,'retrieve',self.form,scheduled=True).duplicate_count,1)
        with self.assertRaises(UserError):
            event.with_user(self.manager).action_retry()
        sub._process_local(retry=True)
        self.assertFalse(sub.answer_ids)
        self.assertEqual(sub.crm_lead_id,deal)

    def test_atomic_erase(self):
        with patch.object(type(self.sub), 'write', side_effect=UserError('rollback')), self.assertRaises(UserError):
            self.sub._erase('request')
        self.assertTrue(self.sub.answer_ids)
        self.assertFalse(self.sub.personal_data_erased_at)

    def test_retention(self):
        policy = self.env['gt.ad.retention'].with_user(self.admin).create(dict(enabled=True))
        event = self.enqueue()
        self.run_queue(response(item()),response(lead('486')))
        old = sync.now()-timedelta(days=100)
        event.completed_at = old
        waiting = self.enqueue('777','88')
        log = self.env['gt.ad.sync.log'].create(dict(connection_id=self.page.id,operation='retrieve',
                                                    trigger_source='manual',status='success',completed_at=old))
        self.form._system_update(last_successful_sync=old)
        sub = event.submission_id
        policy.sudo()._cron_cleanup()
        self.assertFalse(event.exists() or log.exists())
        self.assertTrue(waiting.exists() and sub.answer_ids)
        self.assertEqual(self.form.last_successful_sync,old)
        policy.answer_days = 10
        with patch('odoo.addons.gt_ad_lead_forms_crm.models.privacy.now',return_value=sync.now()+timedelta(days=12)):
            policy.sudo()._cron_cleanup()
        self.assertEqual(sub.processing_state,'erased')
        self.assertEqual(self.enqueue().state,'suppressed')


    def test_cross_form_delivery(self):
        self.second._system_update(discovered_at=sync.now(), questions={'email': {}})
        self.second.sync_enabled = True
        self.mapping.sudo().create(dict(form_id=self.second.id, source_field_key='email', target_field='email_from'))
        first = self.enqueue()
        second = self.enqueue('487', '32')
        stamp = '2025-01-04T12:00:00+0000'
        self.run_queue(response(item()), response(lead('486', platform='fb', created_time=stamp)), response(item('32')),
                       response(lead('487', form_id='32', platform='ig', created_time=stamp)))
        a, b = first.submission_id, second.submission_id
        self.assertEqual((a.platform, b.platform, b.processing_state), ('facebook','instagram','duplicate_review'))
        report = self.env['gt.ad.intelligence'].with_user(self.owner)
        keys = ('submissions', 'deals', 'pending', 'linked')
        scope = dict(page='00123', period='custom', start='2025-01-04', end='2025-01-04')
        before = report.report(scope)['metrics']
        self.assertEqual([before[k] for k in keys], [2, 1, 1, 0])
        wizard = self.env['gt.ad.review'].with_user(self.owner).browse(b.with_user(self.owner).action_review()['res_id'])
        wizard.write(dict(choice='link', target_id=a.crm_lead_id.id, reason='same'))
        wizard.action_apply()
        self.assertEqual(b.crm_lead_id,a.crm_lead_id)
        self.assertEqual((a.attribution_role,b.attribution_role),('primary','assisted'))
        after = report.report(scope)['metrics']
        self.assertEqual([after[k] for k in keys], [2, 1, 0, 1])
        self.assertEqual(len(a.crm_lead_id.gt_ad_submission_ids),2)
        self.assertEqual(self.run_queue(),0)

    def test_two_companies(self):
        app = self.app.create(dict(name='B',company_id=self.b.id,external_app_id='487',enabled=True))
        secret, token = webhook.keys(app)
        page = self.page.create(dict(name='B',company_id=self.b.id,external_page_id='48',webhook_id=app.id))
        os.environ.update({secret:SECRET+'2',token:TOKEN+'2',page.credential_reference:'TEST_PAGE_B'})
        app._verify(webhook.credentials(app)[2])
        page._system_update(signature=credential(page)[1],page_ok=True,leads_ok=True,connection_state='connected')
        form = self.form.create(dict(connection_id=page.id,name='B',external_form_id='81',sync_enabled=True))
        form._system_update(discovered_at=sync.now())
        self.app._accept([('48','81','482')])
        self.assertFalse(self.events.search([('external_lead_id','=','482')]))
        app._accept([('48','81','482')])
        b = self.events.search([('external_lead_id','=','482')])
        a = self.enqueue()
        self.assertEqual((a.company_id,b.company_id),(self.a,self.b))
        restricted = b.with_user(self.manager)
        domain = [('id','=',b.id)]
        self.assertFalse(restricted.search(domain))
        self.assertFalse(restricted.search_count(domain))
        self.assertEqual(restricted._read_group(domain,[],['__count']),[(0,)])
        for action in (lambda: restricted.read(['state']), restricted.action_cancel):
            with self.assertRaises(AccessError):
                action()
        self.run_queue(response({},503),response(item()),response(lead('486')))
        self.assertEqual((b.state,a.state),('retry','completed'))
        with self.assertRaises(AccessError):
            self.env['gt.ad.submission'].create(dict(form_id=form.id,external_lead_id='777')).with_user(
                self.admin).action_erasure()

    def test_configuration_recovery(self):
        event = self.enqueue(form='32')
        self.assertEqual(event.state,'waiting')
        self.second._system_update(discovered_at=sync.now())
        self.second.sync_enabled=True
        event.with_user(self.manager).action_retry()
        self.run_queue(response(item('32')),response(lead('486',form_id='32')))
        self.assertEqual((event.state,event.submission_id.last_error_code),('completed','mapping_invalid'))
        self.assertEqual(self.run_queue(),0)
        self.assertEqual(event.attempts,1)

    def test_inactive_and_rotation(self):
        event = self.enqueue()
        self.page.active=False
        self.assertEqual(self.run_queue(),0)
        self.assertEqual(event.state,'waiting')
        self.assertFalse(self.page.subscription_checked)
        with self.assertRaises(AccessError):
            self.app.with_user(self.admin).write({'endpoint_key':'0'*48})
        with self.assertRaises(AccessError):
            self.app.with_user(self.admin).write({'verified_at':sync.now()})
        self.assertTrue(self.app.with_user(self.admin).health)

    def test_ineligible_erasure_and_policy(self):
        self.assertFalse(self.env['gt.ad.retention'].search([]))
        self.assertTrue(self.sub.answer_ids)
        self.env['gt.ad.retention'].create(dict(company_id=self.b.id,enabled=True,answer_days=1))
        self.env['gt.ad.retention']._cron_cleanup()
        self.assertTrue(self.sub.answer_ids)
        self.sub._erase('request')
        with self.assertRaises(Failure), self.mock_http([]):
            sync.single(self.form,self.sub.external_lead_id)



    def test_solar_order_journey(self):
        """Follow two mocked channel deliveries through native Sales and review."""
        self.a.name = 'Solar Solutions Ltd.'
        self.owner.write(dict(group_ids=[Command.link(self.env.ref(g).id)
                                         for g in (PREFIX+'finance', 'sales_team.group_sale_manager')]))
        report = self.env['gt.ad.intelligence'].with_user(self.owner)
        filters = dict(page='00123', campaign='501', group='ad')
        rows = [lead(str(10001+i), ad_id=ad, ad_name=name, platform=channel, campaign_id='501',
                     field_data=[dict(name='email', values=[email])])
                for i, (ad, name, channel, email) in enumerate([
                    ('101', 'A101', 'fb', 'demo.customer@example.com'),
                    ('205', 'B205', 'ig', 'Demo.Customer@EXAMPLE.COM'),
                    ('205', 'B205', 'ig', 'demo.customer@example.com')])]

        def acquire(row):
            event = self.enqueue(row['id'])
            self.assertEqual(self.run_queue(response(item()), response(row)), 2)
            return event.submission_id

        def check(**expected):
            metrics = report.report(filters)['metrics']
            self.assertEqual({k: metrics[k] for k in expected}, expected)

        def decide(sub, **values):
            wizard = self.env['gt.ad.review'].with_user(self.owner).browse(
                sub.with_user(self.owner).action_review()['res_id'])
            wizard.write(values)
            wizard.action_apply()

        first = acquire(rows[0])
        deal = first.crm_lead_id
        self.assertEqual((deal.type, deal.email_from, first.ad_name),
                         ('opportunity', 'demo.customer@example.com', 'A101'))
        check(submissions=1, deals=1)
        second = acquire(rows[1])
        check(submissions=2, deals=1, pending=1)
        decide(second, choice='link', reason='same', target_id=deal.id)
        check(submissions=2, deals=1, pending=0, linked=1, assisted=1)
        product = self.env['product.product'].create(dict(name='Solar service', type='service'))
        orders = self.env['sale.order'].create([
            dict(partner_id=self.owner.partner_id.id, opportunity_id=deal.id,
                 order_line=[Command.create(dict(product_id=product.id, price_unit=price,
                                                 tax_ids=[Command.clear()]))]) for price in (3000, 2000)])
        check(orders=0, value=0)
        orders.action_confirm()
        self.assertEqual(orders.currency_id, self.env.ref('base.USD'))
        check(orders=2, value=5000)
        self.assertEqual({r['key']: (r['deals'], r['assisted'], r['value'])
                          for r in report.report(filters)['rows']}, {'101': (1, 0, 5000), '205': (0, 1, 0)})
        for scheduled in (False, True):
            for row in rows[:2]:
                self.enqueue(row['id'], count=3)
            self.assertEqual(self.run_queue(), 0)
            with self.mock_http([response(item()), response(batch(*rows[:2]))]):
                log = sync.run(self.page, 'retrieve', self.form, scheduled=scheduled)
            self.assertEqual((log.duplicate_count, log.created_count), (2, 0))
        check(submissions=2, deals=1, orders=2, value=5000)
        orders[1]._action_cancel()
        check(orders=1, value=3000)
        third = acquire(rows[2])
        decide(third, choice='separate', reason='different')
        check(submissions=3, deals=2, pending=0, orders=1, value=3000)
        self.assertNotEqual(third.crm_lead_id, deal)
        for key, records in [('orders', orders[0]), ('value', orders[0]), ('deals', deal | third.crm_lead_id),
                             ('assisted', deal), ('linked', second), ('submissions', first | second | third)]:
            self.assertCountEqual(report.report(filters, key)['domain'][0][2], records.ids)
        self.assertEqual(report.report(dict(filters, ad='205'))['metrics']['value'], 0)
