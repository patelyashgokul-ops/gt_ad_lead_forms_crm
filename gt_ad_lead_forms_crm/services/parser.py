import re
from datetime import datetime, timezone

from .meta_client import Failure, identity


def utc(value):
    if not isinstance(value, str) or not re.fullmatch(
            r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:Z|[+-](?:[01][0-9]|2[0-3]):?[0-5][0-9])', value):
        raise ValueError
    return datetime.fromisoformat(value).astimezone(timezone.utc).replace(tzinfo=None, microsecond=0)


def string(value, size=256):
    if (not isinstance(value, str) or len(value) > size
            or re.search(r'[\x00\ud800-\udfff]', value)):
        raise Failure()
    return value


def question_set(data):
    if not isinstance(data, list) or len(data) > 100:
        raise Failure()
    result = {}
    for item in data:
        if not isinstance(item, dict):
            raise Failure()
        key = string(item.get('key'))
        if not key.strip() or key in result:
            raise Failure()
        options = item.get('options', [])
        if not isinstance(options, list) or len(options) > 100:
            raise Failure()
        choices = []
        for option in options:
            if not isinstance(option, dict):
                raise Failure()
            choices.append({k: string(option[k]) for k in ('key', 'value', 'label') if k in option})
        result[key] = dict(label=string(item.get('label', key)), type=string(item.get('type', '')),
                           choices=choices, required=item.get('required') if type(item.get('required')) is bool else None)
    return result


def parse(form, row):
    if not isinstance(row, dict):
        raise Failure()
    page = form.connection_id.external_page_id
    if row.get('form_id') != form.external_form_id or row.get('page_id', page) != page:
        raise Failure('ownership')
    vals = dict(form_id=form.id, provider='meta', external_lead_id=identity(row.get('id')),
                form_snapshot=form.external_form_name or form.name)
    if row.get('created_time') is not None:
        try:
            vals['submitted_at'] = utc(row['created_time'])
        except (ValueError, OverflowError):
            raise Failure('timestamp') from None
    platform = row.get('platform')
    if platform in ('fb', 'facebook'):
        vals['platform'] = 'facebook'
    elif platform in ('ig', 'instagram'):
        vals['platform'] = 'instagram'
    for kind in ('campaign', 'adset', 'ad'):
        key = kind + '_id'
        if row.get(key) is not None:
            try:
                vals['external_' + key] = identity(row[key])
            except Failure:
                continue
        try:
            vals[kind + '_name'] = string(row.get(kind + '_name'))
        except Failure:
            pass
    ids = sum(bool(vals.get('external_' + k + '_id')) for k in ('campaign', 'adset', 'ad'))
    vals['metadata_state'] = ('organic' if row.get('is_organic') is True else
                              'available' if ids == 3 else 'partial' if ids else 'unknown')
    if type(row.get('is_organic')) is bool:
        vals['traffic'] = 'organic' if row['is_organic'] else 'paid'
    answers = {}
    data = row.get('field_data')
    if not isinstance(data, list) or len(data) > 100:
        raise Failure()
    for item in data:
        if not isinstance(item, dict):
            raise Failure()
        key = string(item.get('name'))
        values = item.get('values')
        if (not key.strip() or key in answers or not isinstance(values, list)
                or not 1 <= len(values) <= 32 or sum(len(string(v, 4096)) for v in values) > 16384):
            raise Failure()
        answers[key] = values
    return vals, answers
