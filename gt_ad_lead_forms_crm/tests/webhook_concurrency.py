"""Independent PostgreSQL and loopback checks. Use a disposable, seeded database only."""
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

import requests
from psycopg2.errors import SerializationFailure
from odoo import api, SUPERUSER_ID
from .test_webhook import HOST, SECRET, TOKEN, change, payload, signature
from ..services import synchronization as sync, webhook
from ..services.meta_client import credential


def exercise(env):
    assert env.cr.dbname == 'gt169_p4_cf8172'
    model = env['gt.ad.webhook.event']
    mapping = env['gt.ad.form.mapping'].browse(16)
    form = mapping.form_id
    page = form.connection_id
    assert (page.id, form.id, page.external_page_id, mapping.target_field) == (13, 18, '45678', 'city')
    print('AFTER', page.id, form.id, mapping.id, page.external_page_id, mapping.target_field)
    app = env['gt.ad.webhook.config'].search([('external_app_id', '=', '36101')])
    if not app:
        assert not page.webhook_id
        app = app.create(dict(name='Synthetic callback', external_app_id='36101', enabled=True))
    secret, token = webhook.keys(app)
    os.environ.update({secret: SECRET, token: TOKEN, page.credential_reference: 'PAGE_TEST_ONLY'})
    user = env.ref('base.user_admin')
    team = env['crm.team'].create(dict(name='Webhook smoke', company_id=env.company.id, user_id=user.id))
    page.write(dict(webhook_id=app.id, default_user_id=user.id, default_team_id=team.id,
                    default_crm_record_type='opportunity'))
    page._system_update(page_ok=True, leads_ok=True, signature=credential(page)[1], connection_state='connected')
    if not form.mapping_ids.filtered(lambda m: m.target_field == 'email_from'):
        mapping.create(dict(form_id=form.id, source_field_key='email', target_field='email_from'))
    form._system_update(discovered_at=sync.now(), questions={'email':{},'region':{}})
    form.sync_enabled = True
    key = str(uuid4().int)
    url = 'http://127.0.0.1:18258' + webhook.PATH + app.endpoint_key
    env.cr.commit()
    headers = {'Host': HOST, 'Content-Type': 'application/json'}
    raw = payload(change(key, '45678', '878')).replace(b'00123', b'45678')
    with requests.Session() as session:
        session.trust_env = False
        res = session.get(url, headers=headers, timeout=30,
                          params={'hub.mode':'subscribe','hub.verify_token':TOKEN,'hub.challenge':'7001'})
        assert res.text == '7001', res.status_code
        assert session.post(url, data=raw, headers=headers, timeout=15).status_code == 403
    assert not model.search([('external_lead_id','=',key)])
    env.cr.rollback()
    print('GET verified, unsigned POST rejected, zero events')
    from http.client import HTTPConnection
    for oversized in (False, True):
        client = HTTPConnection('127.0.0.1', 18258, timeout=10)
        client.putrequest('POST', url.split('18258')[1], skip_host=True)
        client.putheader('Host', HOST)
        client.putheader('Content-Type', 'application/json')
        client.putheader('Content-Length', str(webhook.MAX_BODY + 1 if oversized else len(raw)))
        for _ in range(2):
            client.putheader('X-Hub-Signature-256', signature(raw))
        client.endheaders(None if oversized else raw)
        assert client.getresponse().status == (413 if oversized else 403)
        client.close()
    print('Duplicate header 403, oversized Content-Length 413')
    headers['X-Hub-Signature-256'] = signature(raw)

    def deliver(_):
        with requests.Session() as session:
            session.trust_env = False
            return session.post(url, data=raw, headers=headers, timeout=45).status_code

    with ThreadPoolExecutor(2) as pool:
        codes = list(pool.map(deliver, range(10)))
    assert codes == [200]*10, codes
    env.cr.rollback()  # Observe commits in a fresh repeatable-read snapshot.
    event = model.search([('external_lead_id','=',key)])
    assert len(event) == 1 and event.deliveries == 10 and not event.submission_id
    print('10 concurrent HTTP deliveries, 1 committed event, no synchronous submission')
    event_id = event.id
    env.cr.rollback()
    registry = env.registry

    def scoped(cr):
        return api.Environment(cr, SUPERUSER_ID, {})[model._name].browse(event_id)

    with registry.cursor() as first, registry.cursor() as other:
        assert scoped(first).try_lock_for_update()
        assert not scoped(other).try_lock_for_update()
        first.rollback()
        assert scoped(other).try_lock_for_update()
        other.rollback()
    print('Claim skipped by competitor, reacquired after interruption')
    gate = Barrier(2, timeout=15)

    def worker(_):
        try:
            with registry.cursor() as cr:
                row = scoped(cr)
                assert row.state == 'pending'
                gate.wait()
                row._work()
                cr.commit()
        except SerializationFailure:
            with registry.cursor() as cr:
                scoped(cr)._work()
                cr.commit()

    def provider(operation, node, after=None):
        if operation == 'form':
            return dict(page_id='45678', id='878')
        assert operation == 'lead' and node == key
        return dict(id=key, form_id='878', field_data=[dict(name='email', values=[key+'@example.org'])])

    with patch.object(sync.Graph, 'get', side_effect=provider) as graph, ThreadPoolExecutor(2) as pool:
        list(pool.map(worker, range(2)))
        assert graph.call_count == 2
    env.cr.rollback()
    event = model.browse(event_id)
    sub = event.submission_id
    assert sub.processing_state == 'imported' and sub.attribution_role == 'primary', sub.last_error_code
    assert len(sub.answer_ids) == 1 and len(sub.crm_lead_id.gt_ad_submission_ids) == 1
    print('Two workers, 1 form request, 1 lead request, 1 submission, 1 answer, 1 CRM deal, 1 primary')
    with registry.cursor() as stale:
        row = scoped(stale)
        assert row.submission_id.answer_ids
        sub._erase('request')
        env.cr.commit()
        try:
            row.submission_id._lock_processing()
        except SerializationFailure:
            stale.rollback()
        else:
            raise AssertionError('Stale snapshot allowed')
    assert deliver(0) == 200
    env.cr.rollback()
    env.invalidate_all()
    event._work()
    assert event.state == 'suppressed' and not event.submission_id.answer_ids
    print('Stale writer rejected, signed replay suppressed, zero restored answers')
