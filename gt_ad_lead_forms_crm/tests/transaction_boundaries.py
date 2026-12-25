"""Run exercise(env) from an Odoo shell on a disposable release database only."""
from unittest.mock import patch
from uuid import uuid4

from odoo import SUPERUSER_ID, api
from odoo.exceptions import UserError

from ..services.synchronization import persist


def exercise(env):
    assert env.cr.dbname.startswith('gt169_release_')
    token = str(uuid4().int)
    user = env.ref('base.user_admin')
    team = env['crm.team'].create(dict(name='Isolation', company_id=env.company.id, user_id=user.id))
    page = env['gt.ad.connection'].create(dict(
        name='Isolation', external_page_id=token, default_team_id=team.id,
        default_user_id=user.id, default_crm_record_type='opportunity'))
    form = env['gt.ad.form'].create(dict(
        name='Isolation', external_form_id=token, connection_id=page.id))
    env['gt.ad.form.mapping'].create(dict(
        form_id=form.id, source_field_key='email', target_field='email_from'))
    submissions = env['gt.ad.submission']
    for i in range(3):
        key = token + str(i)
        assert persist(form, dict(form_id=form.id, external_lead_id=key),
                       {'email': [key + '@example.invalid']}) == 'ready'
        submissions |= submissions.search([('external_lead_id', '=', key)])
    pair, pending = submissions[:2], submissions[2]
    for row in pair:
        row._process_local()
    deals = pair.crm_lead_id
    assert len(deals) == 2 and pair.mapped('attribution_role') == ['primary', 'primary']
    app = env['gt.ad.webhook.config'].create(dict(name='Isolation', external_app_id=token))
    event = env['gt.ad.webhook.event'].create(dict(
        company_id=env.company.id, config_id=app.id, connection_id=page.id,
        external_form_id=token, external_lead_id=pending.external_lead_id))
    env.cr.commit()

    def observe(cr, records):
        return api.Environment(cr, SUPERUSER_ID, {})[records._name].browse(records.ids)

    class Interrupted(Exception):
        pass

    def interrupt_merge(*args, **kwargs):
        env.flush_all()
        assert len(pair.crm_lead_id) == 1
        assert set(pair.mapped('attribution_role')) == {'primary', 'assisted'}
        with env.registry.cursor() as cr:
            before = observe(cr, pair)
            assert before.crm_lead_id.ids == deals.ids
            assert before.mapped('attribution_role') == ['primary', 'primary']
            assert not before.try_lock_for_update()
        raise Interrupted

    with patch.object(type(deals), 'unlink', side_effect=interrupt_merge):
        try:
            deals.merge_opportunity()
        except Interrupted:
            pass
        else:
            raise AssertionError('Expected to interrupt the native merge')
    env.cr.commit()
    with env.registry.cursor() as cr:
        after = observe(cr, pair)
        assert after.crm_lead_id.ids == deals.ids and len(after.try_lock_for_update()) == 2
        assert after.mapped('attribution_role') == ['primary', 'primary']
        assert not after.decision_ids.filtered('correlation')
    print('PASS merge failure after reconciliation, isolated reader and rollback')

    with env.registry.cursor() as worker:
        assert observe(worker, event).try_lock_for_update()
        try:
            pending._erase('request')
        except UserError as exc:
            assert 'Acquisition in progress' in str(exc)
        else:
            raise AssertionError('Erasure did not respect acquisition lock')
        assert pending.answer_ids and pending.processing_state == 'pending'
        worker.rollback()
    print('PASS erasure deferred during acquisition, answers intact')

    created = []

    def interrupt_import(action, target, *args, **kwargs):
        env.flush_all()
        assert action == 'new_deal' and target.exists()
        created.append(target.id)
        with env.registry.cursor() as cr:
            assert not observe(cr, target).exists()
            assert observe(cr, pending).processing_state == 'pending'
        raise Interrupted

    with patch.object(type(pending), '_record_decision', side_effect=interrupt_import):
        pending._process_local()
    assert len(created) == 1 and pending.processing_state == 'failed'
    env.cr.commit()
    with env.registry.cursor() as cr:
        assert not observe(cr, deals.browse(created)).exists()
        assert not observe(cr, pending).crm_lead_id
    pending._process_local(retry=True)
    env.cr.commit()
    with env.registry.cursor() as cr:
        retried = observe(cr, pending)
        assert retried.attribution_role == 'primary' and retried.crm_lead_id
        assert len(retried.decision_ids) == 1 and retried.processing_attempt_count == 2
    print('PASS interrupted CRM insert rolled back, one primary on retry')
