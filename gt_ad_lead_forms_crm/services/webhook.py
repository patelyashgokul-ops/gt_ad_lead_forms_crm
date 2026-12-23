import hashlib
import hmac
import json
import os
import re

from .meta_client import Failure, identity

MAX_BODY = 1048576
PATH = '/gt_ad_lead_forms_crm/webhook/'


def hostname(db):
    host = os.getenv('GT_META_HOST_' + db, '')
    if len(host) <= 253 and re.fullmatch(
            r'(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}', host):
        return host
    return ''


def keys(config):
    prefix = f'GT_META_C{config.company_id.id}_A{identity(config.external_app_id)}'
    return prefix + '_SECRET', prefix + '_VERIFY'


def credentials(config):
    secret, token = (os.getenv(key, '') for key in keys(config))
    if secret == token or not all(re.fullmatch(r'[!-~]{16,256}', v) for v in (secret, token)):
        raise Failure('missing')
    return secret.encode(), token.encode(), hmac.digest(secret.encode(), token.encode(), 'sha256').hex()


def signed(secret, raw, header):
    return bool(re.fullmatch(r'sha256=[a-fA-F0-9]{64}', header) and
                hmac.compare_digest(hmac.digest(secret, raw, hashlib.sha256), bytes.fromhex(header[7:])))


def _pairs(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def _invalid(value):
    raise ValueError


def _identifier(value):
    return identity(str(value) if type(value) is int else value)


def parse(raw):
    if len(raw) > MAX_BODY:
        raise ValueError
    body = json.loads(raw.decode(), object_pairs_hook=_pairs, parse_constant=_invalid)
    stack = [(body, 0)]
    while stack:
        obj, depth = stack.pop()
        if depth > 12:
            raise ValueError
        if isinstance(obj, (dict, list)):
            stack.extend((v, depth + 1) for v in (obj.values() if isinstance(obj, dict) else obj))
    if not isinstance(body, dict) or body.get('object') != 'page':
        raise ValueError
    entries = body.get('entry')
    if not isinstance(entries, list) or not 1 <= len(entries) <= 1000:
        raise ValueError
    total = 0
    events = []
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get('changes'), list):
            continue
        total += len(entry['changes'])
        if total > 1000:
            raise ValueError
        for change in entry['changes']:
            if not isinstance(change, dict) or change.get('field') != 'leadgen':
                continue
            value = change.get('value')
            if not isinstance(value, dict):
                continue
            try:
                page = _identifier(entry.get('id'))
                if page == _identifier(value.get('page_id')):
                    events.append((page, _identifier(value.get('form_id')), _identifier(value.get('leadgen_id'))))
            except Failure:
                continue
    return events
