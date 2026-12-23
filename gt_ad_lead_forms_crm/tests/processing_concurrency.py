"""Run exercise(env) in odoo-bin shell on a disposable Phase 3 database."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

from psycopg2.errors import SerializationFailure
from odoo import api, SUPERUSER_ID
from odoo.exceptions import UserError
from odoo.addons.gt_ad_lead_forms_crm.services.synchronization import persist


def exercise(env):
    assert env.cr.dbname.startswith('gt169_p3_')
    registry = env.registry
    user = env.ref('base.user_admin')
    token = str(uuid4().int)
    team = env['crm.team'].create(dict(name='Race', company_id=env.company.id, user_id=user.id))
    page = env['gt.ad.connection'].create(dict(name='Race', external_page_id=token,
        default_team_id=team.id, default_user_id=user.id, default_crm_record_type='opportunity'))
    forms = env['gt.ad.form'].create([dict(name='Race', external_form_id=token+n,
        connection_id=page.id) for n in ('1','2')])
    for form in forms:
        for k,v in [('email','email_from'),('phone','phone')]:
            env['gt.ad.form.mapping'].create(dict(form_id=form.id,source_field_key=k,target_field=v))

    def add(n, email, phone=False):
        form = forms[n % 2]
        key = token+str(n)
        answers = {'email':[email+'@example.org']}
        if phone:
            answers['phone'] = [phone]
        assert persist(form, dict(form_id=form.id, external_lead_id=key), answers) == 'ready'
        return env['gt.ad.submission'].search([('external_lead_id','=',key)]).id

    def race(ids, review=False):
        env.cr.commit()
        gate = Barrier(2, timeout=30)

        def worker(item):
            for attempt in range(2):
                try:
                    with registry.cursor() as cr:
                        local = api.Environment(cr, SUPERUSER_ID, {})
                        cr.execute('SELECT txid_current_snapshot()')
                        if attempt == 0:
                            gate.wait()
                        if review:
                            local['gt.ad.review'].browse(item).action_apply()
                        else:
                            local['gt.ad.submission'].browse(item)._process_local()
                        return 'retried' if attempt else 'first'
                except SerializationFailure:
                    if attempt:
                        raise
                except UserError as exc:
                    if review and attempt and 'no longer' in str(exc):
                        return 'stale'
                    raise
        with ThreadPoolExecutor(2) as pool:
            outcomes = sorted(pool.map(worker, ids))
        print('race', outcomes)
        assert outcomes == ['first','stale' if review else 'retried']
        env.cr.rollback()
        env.invalidate_all()

    one = add(1, token+'a')
    race([one,one])
    first = env['gt.ad.submission'].browse(one)
    print(first.processing_state, first.last_error_code, first.decision_ids.ids)
    assert first.processing_state == 'imported' and len(first.decision_ids) == 1, first.last_error_code
    print('P3-063 PASS')
    a,b = add(2,token+'b'),add(3,token+'b')
    race([a,b])
    pair = first.browse([a,b])
    assert sorted(pair.mapped('processing_state')) == ['duplicate_review','imported']
    assert len(pair.crm_lead_id) == 1 and pair.mapped('attribution_role').count('primary') == 1
    print('P3-049/064/069 D PASS submissions=2 deals=1 primary=1 assisted=0 review=1')
    sub = pair.filtered(lambda s:s.processing_state == 'duplicate_review')
    wizards = [sub.action_review()['res_id'] for _ in range(2)]
    env['gt.ad.review'].browse(wizards).write(dict(choice='link', reason='same', target_id=pair.crm_lead_id.id))
    race(wizards, True)
    assert sub.attribution_role == 'assisted' and len(sub.decision_ids)==1
    print('P3-066 PASS')
    phone = '+1650253' + token[-4:]
    c,d = add(4,token+'c',phone),add(5,token+'d',phone)
    race([c,d])
    assert sorted(first.browse([c,d]).mapped('processing_state')) == ['duplicate_review','imported']
    print('P3-065 PASS')

