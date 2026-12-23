"""Run via odoo-bin shell on a seeded disposable Phase 2 or upgraded Phase 3 database only."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

from odoo import api, SUPERUSER_ID
from odoo.exceptions import UserError
from odoo.addons.gt_ad_lead_forms_crm.services import synchronization as sync


def exercise(env):
    assert env.cr.dbname.startswith(('gt169_p2_', 'gt169_p3_'))
    form = env['gt.ad.form'].search([('external_form_id', '=', '878')])
    form.ensure_one()
    registry = env.registry
    key = str(uuid4().int)
    barrier = Barrier(2, timeout=20)

    def insert(_):
        with registry.cursor() as cr:
            local = api.Environment(cr, SUPERUSER_ID, {})['gt.ad.form'].browse(form.id)
            vals, answers = sync.parse(local, dict(id=key, form_id='878',
                                      field_data=[dict(name='region', values=['Test'])]))
            barrier.wait()
            try:
                return sync.persist(local, vals, answers)
            except sync.Failure as exc:
                return exc.code

    with ThreadPoolExecutor(2) as pool:
        outcomes = sorted(pool.map(insert, range(2)))
    assert outcomes in (['race', 'ready'], ['duplicate', 'ready']), outcomes
    with registry.cursor() as cr:
        local = api.Environment(cr, SUPERUSER_ID, {})
        rows = local['gt.ad.submission'].search([('external_lead_id', '=', key)])
        assert len(rows) == len(rows.answer_ids) == 1
        f = local['gt.ad.form'].browse(form.id)
        assert sync.persist(f, *sync.parse(f, dict(id=key, form_id='878',field_data=[]))) == 'duplicate'
    print('P2-052 PASS', outcomes)
    with registry.cursor() as cr:
        page = api.Environment(cr, SUPERUSER_ID, {})['gt.ad.connection'].browse(form.connection_id.id)
        sync.guard(page, 'validate', None)
        with registry.cursor() as other:
            other_form = api.Environment(other, SUPERUSER_ID, {})['gt.ad.form'].browse(form.id)
            try:
                sync.run(other_form.connection_id, 'retrieve', other_form, scheduled=True)
            except UserError as exc:
                assert 'busy' in str(exc)
            else:
                raise AssertionError('Overlapping worker entered')
        print('P2-066 PASS')
        cr.rollback()
    sync.guard(form.connection_id, 'validate', None)
    print('P2-064 PASS')


if 'env' in globals():
    exercise(env)
