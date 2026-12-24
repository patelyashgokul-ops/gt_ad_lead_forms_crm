from collections import defaultdict
from datetime import date, datetime, timedelta

import pytz
from dateutil.relativedelta import relativedelta

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError

from .policy import MANAGER, PREFIX, SALES
from .sale_order import FINANCE

SUB = 'gt.ad.submission'
CRM = 'crm.lead'
SO = 'sale.order'
SOURCES = ('platform', 'page', 'form', 'campaign', 'adset', 'ad')
DIMENSIONS = (*SOURCES, 'team', 'seller', 'quality', 'outcome')
ACQUISITION = ('submissions', 'imported', 'linked', 'pending', 'fallback', 'erased', 'incomplete')
DEALS = ('deals', 'lead', 'opportunities', 'open', 'won', 'lost', 'archived', 'known', 'assisted', 'existing')
MONEY = ('orders', 'value', 'missing', 'review')
HEALTH = {
    'connections': ('gt.ad.connection', [('active', '=', True), ('connection_state', '=', 'connected')]),
    'enabled': ('gt.ad.form', [('active', '=', True), ('sync_enabled', '=', True)]),
    'paused': ('gt.ad.form', [('active', '=', True), ('paused', '=', True)]),
    'mapping': (SUB, [('mapping_state', '=', 'issues'), ('processing_state', '!=', 'erased')]),
    'duplicates': (SUB, [('processing_state', '=', 'duplicate_review')]),
    'webhooks': ('gt.ad.webhook.event', [('state', 'in', ('pending', 'waiting', 'retry'))]),
    'failures': ('gt.ad.webhook.event', [('state', '=', 'failed')]),
}
BATCH = 1000


def period(filters, zone):
    today = datetime.now(zone).date()
    month = today.replace(day=1)
    quarter = month.replace(month=1 + 3 * ((month.month - 1) // 3))
    preset = filters.get('period', '30')
    if preset == 'custom':
        try:
            start, end = (date.fromisoformat(filters[key]) for key in ('start', 'end'))
        except (TypeError, ValueError, KeyError):
            raise ValidationError('Choose both dates.')
    else:
        ranges = {
            'today': (today, today), '7': (today - timedelta(days=6), today),
            '30': (today - timedelta(days=29), today), 'month': (month, today),
            'last': (month - relativedelta(months=1), month - timedelta(days=1)),
            'quarter': (quarter, today),
        }
        if preset not in ranges:
            raise ValidationError('Invalid reporting period.')
        start, end = ranges[preset]
    if not (1900 <= start.year <= end.year <= 2200 and 0 <= (end-start).days < 366):
        raise ValidationError('Select 1 to 366 consecutive days between 1900 and 2200.')

    def utc(day):
        return zone.localize(datetime.combine(day, datetime.min.time())).astimezone(pytz.UTC).replace(tzinfo=None)

    return str(start), str(end), utc(start), utc(end + timedelta(days=1))


def outcome(lead):
    if not lead:
        return 'unlinked'
    if lead.type == 'lead':
        return 'lead'
    if lead.won_status != 'pending':
        return lead.won_status
    return 'open' if lead.active else 'archived'


def quality(sub):
    if sub.processing_state == 'erased' and not sub.external_ad_id:
        return 'Erased · limited'
    if sub.traffic == 'organic':
        return 'Organic' if not sub.external_ad_id else 'Review'
    if sub.external_ad_id:
        return 'Paid' if sub.traffic == 'paid' else 'Ad identified'
    return 'Partial' if sub.external_campaign_id or sub.external_adset_id or sub.traffic else 'Unknown'


def percentage(n, d):
    return round(n * 100 / d, 2) if d else None


class Bucket:
    """Each primary is unique by database index. Only assists can repeat per deal."""
    def __init__(self, metrics, drill=None):
        self.counts = dict.fromkeys(metrics, 0)
        self.seen = defaultdict(set)
        self.drill = drill
        self.ids = []

    def add(self, key, record, amount=1):
        if key in ('assisted', 'existing'):
            if record.id in self.seen[key]:
                return
            self.seen[key].add(record.id)
        self.counts[key] += amount
        if self.drill == key:
            self.ids.append(record.id)

    def result(self, currency):
        data = self.counts.copy()
        if 'deals' in data:
            data.update(rate=percentage(data['won'], data['opportunities']),
                        closed=percentage(data['won'], data['won'] + data['lost']),
                        coverage=percentage(data['known'], data['deals']))
        if 'value' in data:
            data['value'] = currency.round(data['value'])
        return data


def converted(order, company, cache):
    source, target = order.currency_id, company.currency_id
    if source == target:
        return order.amount_untaxed
    day = order.date_order.date()
    key = (source.id, day)
    if key not in cache:
        rates = (source | target)._get_rates(company, day)
        source_date, target_date = rates[source.id][1], rates[target.id][1]
        # A company base with no rate uses the native unit. Reject future fallbacks.
        cache[key] = bool(source_date and source_date <= day and (not target_date or target_date <= day))
    if cache[key]:
        return source._convert(order.amount_untaxed, target, company, day)


class Intelligence(models.AbstractModel):
    _name = 'gt.ad.intelligence'
    _description = 'Ad Lead Intelligence'

    @api.model
    def report(self, filters, drill=None):
        user = self.env.user
        manager = user.has_group(MANAGER)
        analyst = user.has_group(PREFIX + 'analyst')
        sales = user.has_group(SALES)
        if not (manager or analyst or sales) or not user.has_group('base.group_user'):
            raise AccessError('Ad reporting access required.')
        allowed = {*DIMENSIONS, 'company', 'period', 'start', 'end', 'group', 'sort', 'offset', 'mode'}
        if (type(filters) is not dict or filters.keys() - allowed or
                any(type(v) is not str or len(v) > 128 for v in filters.values()) or
                drill is not None and type(drill) is not str):
            raise ValidationError('Invalid report parameters.')
        company = self.env.company
        if filters.get('company', str(company.id)) != str(company.id):
            raise AccessError('Switch active company in Odoo first.')
        tz = user.tz or 'UTC'
        env = self.with_context(dict(allowed_company_ids=[company.id], active_test=False,
                                     tz=tz, lang=user.lang)).env
        company = env.company
        scope = [('company_id', '=', company.id)]
        if manager and drill in HEALTH:
            model, domain = HEALTH[drill]
            env[model].check_access('read')
            return self._action(model, scope + domain, drill)
        native = (sales or manager) and env[CRM].has_access('read')
        aggregate = analyst and not native
        finance = native and user.has_group(FINANCE) and env[SO].has_access('read')
        mode = filters.get('mode', 'cohort')
        if mode not in ('activity', 'cohort') or mode == 'activity' and not finance:
            raise AccessError('Invalid reporting scope.')
        activity = mode == 'activity'
        metrics = [] if activity else list(ACQUISITION)
        if not activity and (native or aggregate):
            metrics.extend(DEALS)
        if finance:
            metrics.extend(MONEY)
        group = filters.get('group', 'campaign')
        sort = filters.get('sort', metrics[0])
        offset = filters.get('offset', '0')
        if (group not in DIMENSIONS or sort not in metrics or not offset.isdecimal() or
                int(offset) > 1000000 or not native and any(k in filters or group == k for k in ('seller', 'team'))):
            raise ValidationError('Unsupported breakdown.')
        if drill is not None and (aggregate or drill not in metrics):
            raise AccessError('This detail is unavailable.')
        start, end, lo, hi = period(filters, pytz.timezone(tz))
        total = Bucket(metrics, drill)
        groups = defaultdict(lambda: Bucket(metrics))
        platforms = defaultdict(int)
        options = defaultdict(dict)
        rates = {}
        selected = {k: filters[k] for k in DIMENSIONS if k in filters}
        for key, value in selected.items():
            if not value or (key in ('page', 'form', 'campaign', 'adset', 'ad', 'seller', 'team')
                             and value != 'unknown' and not (value.isascii() and value.isdecimal())):
                raise ValidationError('Invalid source or assignment identifier.')
        if 'platform' in selected and selected['platform'] not in ('facebook', 'instagram', 'unknown'):
            raise ValidationError('Invalid platform.')
        domain = scope.copy()
        if native:
            domain += ['|', ('crm_lead_id', '=', False), ('crm_lead_id', 'access', 'read')]
        if activity:
            domain += [('attribution_role', '=', 'primary'),
                       ('crm_lead_id.order_ids', 'any', scope + [('state', '=', 'sale'),
                         ('date_order', '>=', lo), ('date_order', '<', hi)])]
        else:
            domain += ['|', '&', ('submitted_at', '>=', lo), ('submitted_at', '<', hi),
                       '&', ('submitted_at', '=', False), '&', ('received_at', '>=', lo), ('received_at', '<', hi)]
        last = 0
        while True:
            # Apply submission ACLs before any aggregate-only projection.
            batch = env[SUB].search(domain + [('id', '>', last)], order='id', limit=BATCH)
            if not batch:
                break
            last = batch[-1].id
            if aggregate:
                batch = batch.sudo()
            batch.fetch(['external_' + k + '_id' for k in SOURCES[1:]] + [
                'platform', 'submitted_at', 'processing_state', 'duplicate_resolution', 'traffic',
                'crm_lead_id', 'attribution_role', 'primary_assigned_at', 'ad_name', 'campaign_name', 'adset_name'])
            leads = batch.crm_lead_id
            if native or aggregate:
                leads.fetch(['type', 'won_status', 'active'] + (['user_id', 'team_id'] if native else []))
            origins = set()
            if leads and (native or aggregate):
                # Only test origin for already visible deals, including a retained erased primary.
                origins = set(env[SUB].sudo().search_fetch(scope + [
                    ('crm_lead_id', 'in', leads.ids), ('attribution_role', '=', 'primary')],
                    ['crm_lead_id']).crm_lead_id.ids)
            primaries = {}
            for sub in batch:
                lead = sub.crm_lead_id
                status = outcome(lead) if native or aggregate else 'restricted'
                q = quality(sub)
                dims = {k: sub['external_' + k + '_id'] or 'unknown' for k in SOURCES[1:]}
                dims.update(platform=sub.platform, outcome=status, quality=q)
                if native:
                    dims.update(team=str(lead.team_id.id or 'unknown'), seller=str(lead.user_id.id or 'unknown'))
                mismatch = {k for k in selected if dims[k] != selected[k]}
                for key, value in dims.items():
                    if mismatch - {key} or value in options[key]:
                        continue
                    if len(options[key]) >= 200 and value != selected.get(key):
                        continue
                    name = sub[key + '_name'] if key in ('ad', 'campaign', 'adset') else None
                    options[key][value] = f'{name[:80]} · {value}' if name else value
                if mismatch:
                    continue
                row = groups[dims[group]]
                buckets = (total, row)
                primary = (lead and sub.attribution_role == 'primary' and sub.primary_assigned_at
                           and sub.processing_state in ('imported', 'erased') and q != 'Review')
                if primary and finance and lead.type == 'opportunity':
                    primaries[lead.id] = row
                if activity:
                    continue
                platforms[sub.platform] += 1
                for bucket in buckets:
                    bucket.add('submissions', sub)
                    if not sub.submitted_at:
                        bucket.add('fallback', sub)
                    if sub.processing_state == 'erased':
                        bucket.add('erased', sub)
                    if q not in ('Paid', 'Organic', 'Ad identified'):
                        bucket.add('incomplete', sub)
                    if sub.processing_state == 'duplicate_review':
                        bucket.add('pending', sub)
                    if not lead or sub.processing_state not in ('imported', 'erased'):
                        continue
                    bucket.add('imported', sub)
                    if sub.duplicate_resolution == 'linked_existing':
                        bucket.add('linked', sub)
                    if not (native or aggregate):
                        continue
                    if primary:
                        bucket.add('deals', lead)
                        bucket.add(status, lead)
                        if status != 'lead':
                            bucket.add('opportunities', lead)
                        if sub.external_ad_id:
                            bucket.add('known', lead)
                    elif sub.attribution_role == 'assisted':
                        bucket.add('assisted', lead)
                        if lead.id not in origins:
                            bucket.add('existing', lead)
            if primaries:
                orders = scope + [('opportunity_id', 'in', list(primaries)), ('state', '=', 'sale')]
                if activity:
                    orders += [('date_order', '>=', lo), ('date_order', '<', hi)]
                for order in env[SO].search_fetch(orders, [
                        'opportunity_id', 'gt_ad_review', 'amount_untaxed', 'currency_id', 'date_order']):
                    buckets = (total, primaries[order.opportunity_id.id])
                    if order.gt_ad_review:
                        for bucket in buckets:
                            bucket.add('review', order)
                        continue
                    amount = converted(order, company, rates)
                    for bucket in buckets:
                        bucket.add('orders', order)
                        if amount is None:
                            bucket.add('missing', order)
                        else:
                            bucket.add('value', order, amount)
            if len(batch) < BATCH:
                break
        if drill:
            model = SUB if drill in ACQUISITION else CRM if drill in DEALS else SO
            return self._action(model, [('id', 'in', total.ids)], drill)
        keys = sorted(groups, key=lambda k: (-groups[k].counts[sort], k))
        currency = company.currency_id
        rows = [dict(key=k, label=options[group].get(k, k), **groups[k].result(currency))
                for k in keys[int(offset):int(offset)+15]]
        health = {k: env[m].search_count(scope + d) for k, (m, d) in HEALTH.items()} if manager else {}
        if manager:
            for k, model, field in [('received', SUB, 'received_at'), ('sync', 'gt.ad.form', 'last_successful_sync')]:
                health[k] = env[model]._read_group(scope, [], [field + ':max'])[0][0]
        return dict(company=company.name, company_id=company.id, currency=currency.name,
                    precision=currency.decimal_places, start=start, end=end, timezone=tz,
                    generated=fields.Datetime.now(), metrics=total.result(currency), health=health,
                    options=dict(options), rows=rows, size=len(keys), platforms=dict(platforms),
                    sort=list(metrics), aggregate=aggregate, native=native, finance=finance,
                    drill=[] if aggregate else metrics)

    def _action(self, model, domain, title):
        views = [(False, 'list'), (False, 'form')]
        if model == SUB:
            views.extend([(self.env.ref('gt_ad_lead_forms_crm.submission_' + v).id, v)
                          for v in ('pivot', 'graph')])
        return dict(type='ir.actions.act_window', name=title.title(), res_model=model,
                    views=views, domain=domain, context={'active_test': False, 'create': False})


