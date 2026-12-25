import json
import os
import time
from datetime import timedelta
from unittest.mock import patch, MagicMock

import requests
from odoo.tests import tagged
from odoo.exceptions import AccessError, UserError
from .common import AdCase
from ..services import synchronization as sync
from ..services.meta_client import Graph, Failure
from ..models.ad_form_mapping import convert


def response(body, status=200):
    result = MagicMock()
    result.__enter__.return_value = result
    result.status_code = status
    result.headers = {}
    result.iter_content.return_value = [body if isinstance(body, bytes) else json.dumps(body).encode()]
    return result


def item(key='31', label='Email'):
    return dict(id=key, page_id='00123', name='Form ' + key,
                questions=[dict(key='email', label=label, type='EMAIL')])


def lead(key='12345', **values):
    return dict(dict(id=key, form_id='31', field_data=[dict(name='email', values=['sample@example.invalid']),
                                                       dict(name='extra', values=['<script>', 'b'])]), **values)


def batch(*rows, after=None, path='31/leads'):
    result = dict(data=list(rows))
    if after:
        result.update(paging=dict(next=f'https://graph.facebook.com/v26.0/{path}?after={after}',
                                  cursors=dict(after=after)))
    return result


def error(code):
    return response(dict(error=dict(code=code, error_subcode=463, message='SYNTHETIC_SECRET')), 400)


@tagged('post_install', '-at_install')
class TestAcquisition(AdCase):
    def setUp(self):
        super().setUp()
        env = patch.dict(os.environ, {self.page.credential_reference: 'SYNTHETIC_SECRET'})
        env.start()
        self.addCleanup(env.stop)
        self.responses = []
        mock = self.mock_http(self.responses_iterator)
        self.http = mock.start()
        self.addCleanup(mock.stop)
        self.page = self.page.with_user(self.admin)
        self.form = self.form.with_user(self.manager)

    def responses_iterator(self, *args, **kwargs):
        value = self.responses.pop(0)
        if isinstance(value, Exception):
            raise value
        return response(value) if isinstance(value, (dict, bytes)) else value

    def fetch(self, *data):
        self.responses.extend(data)
        return Graph(self.page, time.monotonic() + 15).get('forms', '00123')

    def rejected(self, code, *data):
        with self.assertRaises(Failure) as caught:
            self.fetch(*data)
        self.assertEqual(caught.exception.code, code)

    def verify(self, *data):
        self.responses.extend(data or [dict(id='00123', name='Page'), batch(item()), batch()])
        self.page.action_test()
        return self.page.problem

    def enable(self):
        self.assertFalse(self.verify())
        sync.discover(self.page.sudo(), item())
        self.form.sync_enabled = True

    def acquire(self, *pages):
        self.responses.extend([item(), *pages])
        self.form.action_sync()
        return self.env['gt.ad.sync.log'].search([], order='id desc', limit=1)

    def stored(self, key='12345'):
        return self.sub.search([('external_lead_id', '=', key)])

    def test_001_https(self):
        self.fetch(batch())
        self.assertEqual(self.http.call_args.args[2], 'https://graph.facebook.com/v26.0/00123/leadgen_forms')
        self.assertEqual(self.http.call_args.kwargs['headers']['Authorization'], 'Bearer SYNTHETIC_SECRET')

    def test_002_version(self):
        self.page.graph_api_version = 'v1.0'
        self.rejected('version')

    def test_003_host(self):
        with self.assertRaises(KeyError):
            Graph(self.page, 1).get('http://example.invalid', '1')
        self.http.assert_not_called()

    def test_004_path(self):
        with self.assertRaises(Failure):
            Graph(self.page, 1).get('lead', '../1')
        self.http.assert_not_called()

    def test_005_redirect(self):
        self.rejected('redirect', response({}, 302))
        self.assertFalse(self.http.call_args.kwargs['allow_redirects'])

    def test_006_tls(self):
        self.fetch(batch())
        self.assertTrue(self.http.call_args.kwargs['verify'])

    def test_007_timeout(self):
        self.rejected('timeout', requests.Timeout())

    def test_008_json(self):
        self.rejected('json', b'<html>')

    def test_009_size(self):
        self.rejected('size', b' ' * 2097153)

    def test_010_secret(self):
        self.rejected('expired', error(190))
        self.assertNotIn('SYNTHETIC_SECRET', str(self.http.call_args.kwargs['params']))

    def test_011_page(self):
        self.assertFalse(self.verify())
        self.assertTrue(self.page.leads_ok)

    def test_012_identity(self):
        self.assertEqual(self.verify(dict(id='999')), 'ownership')

    def test_013_missing(self):
        os.environ.pop(self.page.credential_reference)
        self.assertEqual(self.verify(), 'missing')
        self.http.assert_not_called()

    def test_014_expired(self):
        self.assertEqual(self.verify(error(190)), 'expired')

    def test_015_permission(self):
        self.assertEqual(self.verify(dict(id='00123', name='Page'), batch(item()), error(10)), 'permission')

    def test_016_no_forms(self):
        self.assertEqual(self.verify(dict(id='00123', name='Page'), batch()), 'empty')
        self.assertTrue(self.page.page_ok and not self.page.leads_ok)

    def test_017_rotation(self):
        self.enable()
        os.environ[self.page.credential_reference] = 'Rotated'
        self.assertEqual(self.acquire().error_code, 'changed')
        self.assertFalse(self.page.leads_ok)

    def test_018_role(self):
        with self.assertRaises(AccessError):
            self.page.with_user(self.manager).action_test()

    def discovery(self, *pages):
        self.verify()
        self.responses.extend(pages)
        self.page.action_discover()

    def test_019_multiple(self):
        self.discovery(batch(item('45'), after='a', path='00123/leadgen_forms'), batch(item('46')))
        self.assertEqual(self.form.search_count([('external_form_id','in',['45','46'])]), 2)

    def test_020_refresh(self):
        self.discovery(batch(item(), item()))
        self.assertEqual(self.form.search_count([('external_form_id','=','31')]), 1)

    def test_021_preserve(self):
        self.discovery(batch(item()))
        self.assertEqual(self.form.mapping_ids, self.mapping)

    def test_022_partial(self):
        self.discovery(batch(item(), after='a', path='00123/leadgen_forms'), requests.Timeout())
        self.assertTrue(self.second.active and self.form.discovered_at)

    def test_023_ownership(self):
        self.discovery(batch(dict(item(), page_id='9')))
        self.assertEqual(self.page.problem, 'ownership')

    def test_024_label(self):
        self.discovery(batch(item(), item(label='New')))
        self.assertEqual(self.form.questions['email']['label'], 'New')
        self.assertFalse(self.form.review_keys)

    def test_025_missing_key(self):
        self.discovery(batch(dict(item(), questions=[])))
        self.assertEqual(self.form.review_keys, ['email'])

    def test_026_contact(self):
        self.assertEqual(sync.evaluate(self.form, {'email':[' abc ']})[1][0]['converted'], 'abc')

    def test_027_custom(self):
        from copy import copy
        field = copy(self.env['crm.lead']._fields['city'])
        field.compute = None
        with patch.object(type(self.lead), '_fields', dict(self.lead._fields, x_fixture=field)), patch.object(
                type(self.mapping), '_approved_custom_fields', return_value={'x_fixture'}):
            self.mapping.target_field = 'x_fixture'
            self.assertTrue(sync.evaluate(self.form, {'email':['abc']})[0])

    def test_028_sensitive(self):
        self.assertNotIn('stage_id', dict(self.mapping._targets()))

    def test_029_required(self):
        self.mapping.required = True
        self.assertFalse(sync.evaluate(self.form, {})[0])

    def test_030_selection(self):
        self.assertIn('error', convert('selection','bad',['good']))

    def test_031_date(self):
        self.assertIn('error', convert('date','01/02/03'))

    def test_032_many(self):
        self.assertFalse(sync.evaluate(self.form, {'email':['a','b']})[0])

    def test_033_removed(self):
        with patch.object(type(self.mapping), '_targets', return_value=[]):
            self.assertEqual(sync.evaluate(self.form, {})[1][0]['status'], 'unsupported')

    def test_034_preview(self):
        before = self.lead.search_count([])
        self.assertEqual(self.form.action_preview({'email':['a']})['target'], 'new')
        self.assertEqual(before, self.lead.search_count([]))

    def test_035_text(self):
        html = self.sub.with_user(self.manager).action_preview()['context']['default_result']
        self.assertNotIn('<script>', html)
        self.assertIn('&lt;script&gt;', html)

    def test_036_facebook(self):
        self.enable()
        self.acquire(batch(lead(platform='fb', campaign_id='1', adset_id='2', ad_id='3')))
        self.assertEqual(self.stored().platform, 'facebook')
        row = self.stored()
        self.assertEqual((row.external_campaign_id, row.external_adset_id, row.external_ad_id), ('1', '2', '3'))
        self.assertEqual(self.stored().metadata_state, 'available')

    def test_037_instagram(self):
        self.enable()
        self.acquire(batch(lead(platform='ig')))
        self.assertEqual(self.stored().platform, 'instagram')

    def test_038_unknown(self):
        self.assertNotIn('platform', sync.parse(self.form, lead(platform='new'))[0])

    def test_039_fallback(self):
        self.enable()
        self.acquire(error(100), batch(lead()))
        self.assertEqual(self.stored().metadata_state, 'unknown')

    def test_040_id(self):
        with self.assertRaises(Failure):
            sync.parse(self.form, lead(None))

    def test_041_form(self):
        with self.assertRaises(Failure):
            sync.parse(self.form, lead(form_id='32'))

    def test_042_time(self):
        with self.assertRaises(Failure):
            sync.parse(self.form, lead(created_time='yesterday'))
        self.assertNotIn('submitted_at', sync.parse(self.form, lead())[0])

    def test_043_atomic(self):
        self.enable()
        original = sync.revalidate

        def interrupt(sub):
            self.assertEqual(len(sub.answer_ids), 2)
            original(sub)
            sub.env.flush_all()
            raise UserError('Simulated failure after storing answers')

        with patch.object(sync, 'revalidate', side_effect=interrupt), self.assertRaises(UserError):
            sync.persist(self.form, *sync.parse(self.form, lead()))
        self.assertFalse(self.stored())
        self.assertFalse(self.answer.search([('submission_id.external_lead_id', '=', '12345')]))
        self.acquire(batch(lead()))
        self.assertEqual(len(self.stored().answer_ids), 2)


    def test_044_pages(self):
        self.enable()
        self.assertEqual(self.acquire(batch(lead(), after='a'), batch(lead('234'))).created_count, 2)

    def test_045_empty(self):
        self.enable()
        self.assertEqual(self.acquire(batch(after='a'), batch(lead())).created_count, 1)

    def test_046_repeat(self):
        self.enable()
        self.assertEqual(self.acquire(batch(after='a'), batch(after='a')).error_code, 'cursor')

    def test_047_url(self):
        self.rejected('cursor', batch(after='a', path='../bad'))

    def test_048_resume(self):
        self.enable()
        self.acquire(batch(lead(), after='a'), requests.Timeout())
        self.assertEqual(self.form.sudo().resume_cursor, 'a')
        self.assertTrue(self.acquire(batch()).window_complete)

    def test_049_watermark(self):
        self.enable()
        self.form.page_limit = 1
        self.assertEqual(self.acquire(batch(after='a')).status, 'incomplete')
        self.assertFalse(self.form.last_successful_sync)
        self.acquire(batch())
        self.assertTrue(self.form.last_successful_sync)

    def test_050_overlap(self):
        self.enable()
        self.acquire(batch(lead()))
        self.assertEqual(self.acquire(batch(lead())).duplicate_count, 1)

    def test_051_identity(self):
        self.enable()
        self.acquire(batch(lead(), lead()))
        self.assertEqual(len(self.stored()), 1)

    def test_053_answers(self):
        self.enable()
        self.acquire(batch(lead(), lead()))
        self.assertEqual(len(self.stored().answer_ids), 2)

    def test_054_imported(self):
        self.enable()
        self.sub.processing_state = 'imported'
        self.acquire(batch(lead('900')))
        self.assertEqual(self.sub.processing_state, 'imported')

    def test_055_company(self):
        self.enable()
        page = self.env['gt.ad.connection'].create(dict(name='B',company_id=self.b.id,external_page_id='897'))
        form = self.env['gt.ad.form'].create(dict(name='B', connection_id=page.id,external_form_id='222'))
        self.sub.create(dict(form_id=form.id,external_lead_id='444'))
        self.assertEqual(self.acquire(batch(lead('444'))).error_code, 'ownership')
        self.assertFalse(self.stored('444').with_user(self.manager).has_access('read'))

    def test_056_erased(self):
        self.enable()
        sub = self.sub.create(dict(form_id=self.form.id,external_lead_id='987'))
        sub.write(dict(processing_state='erased',personal_data_erased_at=sync.now()))
        self.acquire(batch(lead('987')))
        self.assertFalse(sub.answer_ids)

    def test_057_isolation(self):
        self.enable()
        self.acquire(batch(lead('bad'), lead()))
        self.assertTrue(self.stored())

    def test_058_retry(self):
        self.enable()
        log = self.acquire(requests.Timeout())
        self.assertTrue(log.retry_at and not self.form.paused)

    def test_059_invalid(self):
        self.enable()
        self.acquire(error(190))
        self.assertTrue(self.form.paused)
        self.assertEqual(self.page.connection_state,'attention_required')

    def test_060_rate(self):
        self.enable()
        self.acquire(error(4))
        self.assertGreater(self.page.retry_at, sync.now())

    def test_061_bound(self):
        self.enable()
        self.form._system_update(attempts=4)
        self.responses.extend([item(), requests.Timeout()])
        sync.run(self.page,'retrieve',self.form,scheduled=True)
        self.assertTrue(self.form.paused)

    def test_062_cooldown(self):
        self.enable()
        self.acquire(error(4))
        with self.assertRaises(UserError):
            self.page.action_test()

    def test_063_disabled(self):
        self.enable()
        self.form.sync_enabled = False
        with self.assertRaises(UserError):
            self.form.action_sync()

    def test_065_companies(self):
        self.enable()
        page = self.env['gt.ad.connection'].create(dict(name='B',company_id=self.b.id,external_page_id='897'))
        os.environ[page.credential_reference] = 'SecondSecret'
        page._system_update(connection_state='connected',signature=Graph(page,1).signature)
        form = self.env['gt.ad.form'].create(dict(name='B',connection_id=page.id,external_form_id='222',sync_enabled=True))
        form._system_update(discovered_at=sync.now())
        self.responses.extend([requests.Timeout(),dict(item('222'),page_id='897'),batch(lead(form_id='222'))])
        self.env['gt.ad.form']._cron_sync()
        self.assertEqual(self.stored().company_id,self.b)

    def test_067_counts(self):
        self.enable()
        log = self.acquire(batch(lead(),lead()))
        self.assertEqual((log.created_count,log.duplicate_count,log.pending_count,log.received_count),(1,1,1,2))

    def test_068_failure(self):
        self.enable()
        self.assertEqual(self.acquire(batch(lead(), lead(None))).status,'partial_failure')

    def test_069_zero(self):
        self.enable()
        self.assertEqual(self.acquire(batch()).status,'success')

    def test_070_revalidate(self):
        self.enable()
        self.mapping.required = True
        self.assertEqual(self.acquire(batch(lead(field_data=[]))).status,'issues')
        self.mapping.required = False
        self.stored().with_user(self.manager).action_revalidate()
        self.assertEqual(self.stored().mapping_state,'ready')

    def test_071_logs(self):
        self.enable()
        data = str(self.acquire(batch(lead(),lead(None))).read())
        self.assertNotIn('SYNTHETIC_SECRET',data)
        self.assertNotIn('sample@example.invalid',data)

    def test_072_rpc(self):
        with self.assertRaises(AccessError):
            self.form.with_user(self.owner).action_sync()

    def test_073_company(self):
        with self.assertRaises(AccessError):
            self.sub.with_user(self.foreign).read(['external_lead_id'])

    def test_074_preview(self):
        with self.assertRaises(AccessError):
            self.sub.with_user(self.owner).action_preview()

    def test_075_pending(self):
        self.enable()
        self.acquire(batch(lead()))
        self.assertEqual(self.stored().processing_state,'pending')
        self.assertFalse(self.stored().crm_lead_id)

    def test_single(self):
        self.enable()
        self.responses.extend([item(),lead()])
        self.assertEqual(sync.single(self.form,'12345')[0]['external_lead_id'],'12345')


    def test_cursor_across_batches(self):
        self.enable()
        self.form.page_limit = 1
        self.acquire(batch(after='A'))
        self.acquire(batch(after='B'))
        self.assertEqual(self.acquire(batch(after='A')).error_code, 'cursor')
        self.assertFalse(self.form.last_successful_sync)

    def test_cannot_save_preview(self):
        with self.assertRaises(UserError):
            self.env['gt.ad.preview'].with_user(self.manager).create({'result':'discard'})

    def test_guard_defaults(self):
        form = self.form.with_context(default_discovered_at=sync.now()).create(
            dict(name='Unverified', external_form_id='333',connection_id=self.page.id))
        self.assertFalse(form.discovered_at)
        with self.assertRaises(AccessError):
            form.write({'discovered_at':sync.now()})
