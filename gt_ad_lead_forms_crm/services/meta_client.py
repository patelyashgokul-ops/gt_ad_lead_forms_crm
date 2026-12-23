import hashlib
import json
import os
import re
import time
from urllib.parse import urlsplit, parse_qs

import requests

VERSION = 'v26.0'
BASE = 'id,created_time,form_id,field_data'
FULL = BASE + ',platform,is_organic,ad_id,adset_id,campaign_id,ad_name,adset_name,campaign_name'
OPERATIONS = {
    'page': ('', 'id,name'),
    'subscriptions': ('/subscribed_apps', 'id,subscribed_fields'),
    'forms': ('/leadgen_forms', 'id,name,status,page_id,questions'),
    'form': ('', 'id,name,status,page_id,questions'),
    'leads': ('/leads', FULL), 'lead': ('', FULL),
    'basic': ('/leads', BASE), 'one': ('', BASE),
}


class Failure(Exception):
    def __init__(self, code='invalid', delay=0):
        super().__init__(code)
        self.code = code
        self.delay = delay


def identity(value):
    if not isinstance(value, str) or not re.fullmatch('[0-9]{1,128}', value):
        raise Failure()
    return value


def credential(connection):
    key = f'GT_META_C{connection.company_id.id}_P{identity(connection.external_page_id)}'
    token = os.environ.get(key, '')
    if not re.fullmatch(r'[A-Za-z0-9._~+/=-]{1,4096}', token):
        raise Failure('missing')
    return token, hashlib.sha256((key + ':' + token).encode()).hexdigest()


def classify(status, error, retry):
    code = error.get('code')
    delay = int(retry) if re.fullmatch('[0-9]{1,8}', retry) else 0
    if status == 429 or code in (4, 17, 32, 613, 80001, 80004, 80005, 80006) or (delay and status >= 400 and status != 401 and code not in (190, 102)):
        return Failure('rate', max(900, delay))
    if code in (190, 102) or status == 401:
        return Failure('expired' if error.get('error_subcode') == 463 else 'auth')
    if code in (10, 200, 294) or status == 403:
        return Failure('permission')
    if status >= 500 or error.get('is_transient') is True:
        return Failure('provider', delay)
    return Failure('request')


class Graph:
    def __init__(self, connection, deadline):
        self.calls = self.pages = 0
        self.deadline = deadline
        if connection.graph_api_version != VERSION:
            raise Failure('version')
        self.token, self.signature = credential(connection)
        self.timeout = (connection.connect_seconds, connection.read_seconds)

    def get(self, operation, key, after=None):
        suffix, fields = OPERATIONS[operation]
        node = 'me' if operation == 'page' else identity(key)
        path = f'/{VERSION}/{node}{suffix}'
        params = {'fields': fields}
        if suffix:
            params['limit'] = 25
        if after:
            if not re.fullmatch('[A-Za-z0-9._~+/=-]{1,1024}', after) or self.token in after:
                raise Failure('cursor')
            params['after'] = after
        if time.monotonic() >= self.deadline or self.calls >= 12:
            raise Failure('limit')
        self.calls += 1
        try:
            with requests.Session() as session:
                session.trust_env = False
                with session.get('https://graph.facebook.com' + path, params=params,
                                 headers={'Authorization': 'Bearer ' + self.token,
                                          'Accept-Encoding': 'identity'},
                                 timeout=self.timeout, verify=True, stream=True,
                                 allow_redirects=False) as response:
                    status = response.status_code
                    if 300 <= status < 400:
                        raise Failure('redirect')
                    if response.headers.get('Content-Encoding', 'identity') != 'identity':
                        raise Failure('size')
                    raw = bytearray()
                    for chunk in response.iter_content(16384):
                        if time.monotonic() >= self.deadline:
                            raise Failure('timeout')
                        raw.extend(chunk)
                        if len(raw) > 2097152:
                            raise Failure('size')
                    retry = response.headers.get('Retry-After', '')
                    try:
                        body = json.loads(raw.decode('utf8'))
                    except ValueError:
                        if status >= 400:
                            raise classify(status, {}, retry) from None
                        raise Failure('json') from None
        except requests.Timeout:
            raise Failure('timeout') from None
        except requests.RequestException:
            raise Failure('network') from None
        except RecursionError:
            raise Failure('json') from None
        if not isinstance(body, dict):
            if status >= 400:
                raise classify(status, {}, retry)
            raise Failure()
        if status != 200 or 'error' in body:
            error = body.get('error')
            raise classify(status, error if isinstance(error, dict) else {}, retry)
        # Discard paging URLs before checking any data destined for storage.
        try:
            if self.token in json.dumps({k: v for k, v in body.items() if k != 'paging'}):
                raise Failure()
        except RecursionError:
            raise Failure('json') from None
        if not suffix:
            if operation != 'page' and body.get('id') != key:
                raise Failure('ownership')
            return body
        data = body.get('data')
        if not isinstance(data, list) or len(data) > 25:
            raise Failure()
        self.pages += 1
        return data, self._next(path, body.get('paging', {}))

    def _next(self, path, paging):
        if not isinstance(paging, dict):
            raise Failure('cursor')
        if 'next' not in paging:
            return None
        try:
            url = urlsplit(paging['next'])
            query = parse_qs(url.query, strict_parsing=True, max_num_fields=16)
            cursor = paging['cursors']['after']
            if (url.scheme == 'https' and url.netloc == 'graph.facebook.com'
                    and url.path == path and not url.fragment
                    and not query.keys() - {'after', 'limit', 'fields', 'access_token', '__paging_token'}
                    and query.get('after') == [cursor] and isinstance(cursor, str)
                    and re.fullmatch('[A-Za-z0-9._~+/=-]{1,1024}', cursor)
                    and self.token not in cursor):
                return cursor
        except (KeyError, TypeError, ValueError, AttributeError):
            pass
        raise Failure('cursor')

    def leads(self, key, after=None, single=False):
        try:
            return self.get('lead' if single else 'leads', key, after)
        except Failure as exc:
            if exc.code not in ('permission', 'request'):
                raise
        return self.get('one' if single else 'basic', key, after)
