import time
from datetime import timedelta
from hashlib import sha256

from psycopg2.errors import UniqueViolation
from odoo import Command, fields
from odoo.exceptions import AccessError, UserError, ValidationError

from .meta_client import Graph, Failure, identity
from .parser import parse, question_set, string
from .mapping import evaluate
from ..models.policy import ADMIN, MANAGER, sanitized

now = fields.Datetime.now
RETRY = {'timeout', 'network', 'provider', 'rate', 'race', 'cursor'}
STOP = {'missing', 'auth', 'expired', 'changed', 'version', 'permission', 'ownership'}


def authorized(record, role=MANAGER):
    record.ensure_one()
    if not record.env.su and not record.env.user.has_group(role):
        raise AccessError('Integration role required.')
    record.check_access('read')
    company = record.company_id
    if not record.env.su and (company not in record.env.companies or company not in record.env.user.company_ids):
        raise AccessError('Company access required.')
    return record.with_context({}, allowed_company_ids=[company.id])


def notice(message, warning=False):
    return dict(type='ir.actions.client', tag='display_notification', params=dict(
        message=message, type='warning' if warning else 'success', sticky=warning,
        next={'type': 'ir.actions.client', 'tag': 'reload'}))


def revalidate(sub):
    if sub.processing_state == 'erased':
        raise UserError('Erased submission.')
    answers = {a.source_field_key: a.answer_value for a in sub.answer_ids}
    ready, rows = evaluate(sub.form_id, answers)
    states = {r['source']: r['status'] for r in rows}
    for answer in sub.answer_ids:
        status = states[answer.source_field_key]
        answer.mapping_status = {'valid': 'mapped', 'unmapped': 'unmapped'}.get(status, 'invalid')
    sub.mapping_state = 'ready' if ready else 'issues'
    return ready, rows


def persist(form, vals, answers):
    # The caller has authenticated the source. Never return a foreign record.
    model = form.env['gt.ad.submission'].sudo()
    prior = model.search([('provider', '=', 'meta'),
                          ('external_lead_id', '=', vals['external_lead_id'])], limit=1)
    if prior:
        if prior.form_id != form:
            raise Failure('ownership')
        return 'duplicate'
    questions = form.questions or {}
    commands = [Command.create(dict(source_field_key=k, answer_value=v, sequence=i,
                                    source_field_label=questions.get(k, {}).get('label')))
                for i, (k, v) in enumerate(answers.items())]
    try:
        with model.env.cr.savepoint():
            sub = model.create(dict(vals, answer_ids=commands))
            ready, _ = revalidate(sub)
    except UniqueViolation as exc:
        if exc.diag.constraint_name != 'gt_ad_submission_unique':
            raise
        # Repeatable read may not expose a concurrent winner until a new transaction.
        raise Failure('race') from None
    except ValidationError:
        raise Failure('storage') from None
    return 'ready' if ready else 'issues'


def source(page, item, expected=None):
    if not isinstance(item, dict):
        raise Failure()
    key = identity(item.get('id'))
    if item.get('page_id') != page.external_page_id or expected and expected != key:
        raise Failure('ownership')
    return key


def discover(page, item):
    key = source(page, item)
    name = string(item.get('name'))
    if not name.strip():
        raise Failure()
    questions = question_set(item.get('questions'))
    status = string(item.get('status', ''))
    forms = page.env['gt.ad.form'].with_context(active_test=False)
    form = forms.search([('connection_id', '=', page.id), ('external_form_id', '=', key)], limit=1)
    if not form:
        form = forms.create(dict(connection_id=page.id, name=name, external_form_id=key))
    else:
        form.name = name
    old = form.questions or {}
    review = set(form.review_keys or [])
    for rule in form.mapping_ids.filtered('active'):
        k = rule.source_field_key
        if k not in questions or k in old and old[k]['type'] != questions[k]['type']:
            review.add(k)
    form._system_update(external_form_name=name, provider_status=status, questions=questions,
                        discovered_at=now(), review_keys=sorted(review))


def single(form, lead_id):
    form = authorized(form)
    page = authorized(form.connection_id)
    guard(page, 'retrieve', form)
    prior = form.env['gt.ad.submission'].sudo().search([('external_lead_id', '=', identity(lead_id))], limit=1)
    if prior and (prior.form_id != form or prior.processing_state == 'erased'):
        raise Failure('ownership')
    graph = verified(page, time.monotonic() + 15)
    source(page, graph.get('form', form.external_form_id), form.external_form_id)
    return parse(form, graph.leads(identity(lead_id), single=True))


def verified(page, deadline):
    graph = Graph(page, deadline)
    if page.sudo().signature != graph.signature:
        raise Failure('changed')
    return graph


def guard(page, operation, form):
    if not page.active or not page.try_lock_for_update():
        raise UserError('Page inactive or busy.')
    if page.retry_at and page.retry_at > now():
        raise UserError('Wait for the Page cooldown.')
    if operation != 'validate' and page.connection_state != 'connected':
        raise UserError('Test the Page connection first.')
    if form:
        if (form.connection_id != page or not form.active or not form.try_lock_for_update()
                or operation == 'retrieve' and not (form.sync_enabled and form.discovered_at)):
            raise UserError('Verify and enable the form or wait for the current operation.')


def validate(page, graph):
    result = graph.get('page', 'me')
    if result.get('id') != page.external_page_id:
        raise Failure('ownership')
    page._system_update(page_ok=True, page_verified_at=now(), external_page_name=string(result.get('name')))
    after = None
    seen = set()
    while True:
        items, after = graph.get('forms', page.external_page_id, after)
        page._system_update(forms_ok=True)
        if items:
            key = source(page, items[0])
            rows, _ = graph.get('basic', key)
            for row in rows:
                if not isinstance(row, dict) or row.get('form_id') != key or row.get('page_id', page.external_page_id) != page.external_page_id:
                    raise Failure('ownership')
            page._system_update(leads_ok=True, signature=graph.signature, connection_state='connected')
            return
        if not after:
            raise Failure('empty')
        if after in seen:
            raise Failure('cursor')
        seen.add(after)


def retrieve(page, form, graph, stats):
    key = form.external_form_id
    source(page, graph.get('form', key), key)
    start = form.window_start or (
        form.last_successful_sync - timedelta(minutes=form.overlap_minutes)
        if form.last_successful_sync else now() - timedelta(days=form.history_days))
    end = form.window_end or now()
    if start < now() - timedelta(days=90):
        form._system_update(coverage_gap=start)
    stats.update(window_start=start, window_end=end)
    form._system_update(window_start=start, window_end=end)
    after = form.resume_cursor
    seen = set(form.cursor_history or [])
    while True:
        try:
            rows, after = graph.leads(key, after)
        except Failure as exc:
            if after and exc.code in ('request', 'cursor'):
                form._system_update(resume_cursor=False, cursor_history=False)
                raise Failure('cursor') from None
            raise
        stats['received_count'] += len(rows)
        bad = None
        for row in rows:
            try:
                vals, answers = parse(form, row)
                when = vals.get('submitted_at')
                if when and not start <= when <= end:
                    stats['excluded_count'] += 1
                    continue
                outcome = persist(form, vals, answers)
                if outcome == 'duplicate':
                    stats['duplicate_count'] += 1
                else:
                    stats['created_count'] += 1
                    stats['issue_count'] += int(outcome == 'issues')
                if vals['metadata_state'] in ('partial', 'available') and not page.ads_ok:
                    page._system_update(ads_ok=True)
            except Failure as exc:
                stats['failed_count'] += 1
                if not bad or exc.code == 'ownership':
                    bad = exc
        if bad:
            raise bad
        marker = sha256(after.encode()).hexdigest() if after else None
        if marker in seen or len(seen) >= 4096:
            form._system_update(resume_cursor=False, cursor_history=False)
            raise Failure('cursor')
        seen.add(marker)
        form._system_update(resume_cursor=after or False, cursor_history=list(seen) if after else False)
        if not after:
            form._system_update(window_start=False, window_end=False, last_successful_sync=end)
            page._system_update(last_successful_sync=now())
            stats['window_complete'] = True
            return
        if graph.pages >= form.page_limit:
            raise Failure('limit')


def run(page, operation, form=None, scheduled=False, deadline=None):
    page = authorized(page, ADMIN if operation == 'validate' else MANAGER)
    form = authorized(form) if form else None
    guard(page, operation, form)
    page = page.sudo()
    form = form.sudo() if form else None
    stats = dict(connection_id=page.id, form_id=form.id if form else False, operation=operation,
                 trigger_source='scheduled' if scheduled else 'manual', started_at=now(),
                 received_count=0, created_count=0, duplicate_count=0, issue_count=0,
                 excluded_count=0, failed_count=0)
    graph = None
    code = False
    retry = False
    deadline = deadline or time.monotonic() + 18
    try:
        if operation == 'validate':
            page._system_update(subscription_checked=False, subscription_result=False, last_connection_check=now(), page_ok=False, forms_ok=False,
                                leads_ok=False, ads_ok=False, signature=False)
            graph = Graph(page, deadline)
            validate(page, graph)
        else:
            graph = verified(page, deadline)
            if operation == 'discover':
                after = page.discovery_cursor
                seen = {after}
                while True:
                    items, after = graph.get('forms', page.external_page_id, after)
                    for item in items:
                        discover(page, item)
                    if not after:
                        page._system_update(discovery_cursor=False)
                        break
                    if after in seen:
                        raise Failure('cursor')
                    seen.add(after)
                    page._system_update(discovery_cursor=after)
            elif operation == 'refresh':
                discover(page, graph.get('form', form.external_form_id))
            else:
                retrieve(page, form, graph, stats)
    except Failure as exc:
        code = exc.code
        if operation == 'discover' and code in ('cursor', 'request'):
            page._system_update(discovery_cursor=False)
        if code in ('changed', 'auth', 'expired', 'missing', 'version'):
            page._system_update(page_ok=False, forms_ok=False, ads_ok=False, discovery_cursor=False)
        if operation == 'validate' or code in STOP:
            page._system_update(connection_state='attention_required', signature=False, leads_ok=False)
        if code == 'rate' or exc.delay:
            retry = now() + timedelta(seconds=exc.delay)
            page._system_update(retry_at=retry)
    if not code and page.retry_at:
        page._system_update(retry_at=False)
    if operation == 'retrieve':
        attempts = (form.attempts + 1 if scheduled else 1) if code and code != 'limit' else 0
        paused = bool(code and code != 'limit' and (code not in RETRY or attempts >= 5))
        if not paused:
            retry = retry or now() + timedelta(minutes=1 if code == 'limit' else
                                                2 ** attempts if code else form.interval_minutes)
        form._system_update(attempts=attempts, paused=paused, due_at=retry or False)
    page._system_update(problem=code)
    status = ('incomplete' if code == 'limit' else
              'partial_failure' if code and stats['created_count'] + stats['duplicate_count'] else
              'failed' if code else 'issues' if stats['issue_count'] else 'success')
    stats.update(request_count=graph.calls if graph else 0, page_count=graph.pages if graph else 0,
                 completed_at=now(), status=status, error_code=code, pending_count=stats['created_count'],
                 retry_at=retry if code else False)
    return page.env['gt.ad.sync.log'].create(stats)


def summary(logs):
    totals = [sum(logs.mapped(k + '_count')) for k in ('created', 'duplicate', 'issue', 'failed')]
    errors = [sanitized(log.error_code) for log in logs if log.error_code]
    return notice('New pending %s • Existing %s • Mapping issues %s • Invalid items %s. ' %
                  tuple(totals) + (' '.join(errors) or 'Completed.'), bool(errors or totals[2]))
