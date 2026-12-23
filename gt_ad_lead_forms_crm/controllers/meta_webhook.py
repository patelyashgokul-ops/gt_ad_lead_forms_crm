import hmac
import logging
import re

from psycopg2 import OperationalError
from werkzeug.exceptions import RequestEntityTooLarge

from odoo import http
from odoo.http import request
from odoo.http.router import db_list
from ..services import webhook
from ..services.meta_client import Failure


def _safe_access(record):
    # Exclude callback URLs and headers from Odoo and Werkzeug access logs.
    return 'hub.verify_token' not in record.getMessage().lower() and webhook.PATH not in record.getMessage()


for logger in ('odoo.http.server', 'odoo.http.server.headers', 'werkzeug'):
    logging.getLogger(logger).addFilter(_safe_access)


def reply(status, text=''):
    return request.make_response(text, status=status, headers=[
        ('Content-Type', 'text/plain; charset=utf-8'), ('Cache-Control', 'no-store'),
        ('X-Content-Type-Options', 'nosniff')])


class Callback(http.Controller):
    @http.route(webhook.PATH + '<string:key>', type='http', auth='public',
                methods=['GET', 'POST'], csrf=False, save_session=False,
                max_content_length=webhook.MAX_BODY, readonly=False)
    def receive(self, key, **unused):
        req = request.httprequest
        host = webhook.hostname(request.db)
        if (not host or req.host != host or req.cookies.get('session_id')
                or 'X-Odoo-Database' in req.headers or 'db' in req.args
                or not re.fullmatch('[0-9a-f]{48}', key)
                or db_list(force=True, host=host) != [request.db]):
            return reply(403)
        try:
            with request.env.cr.savepoint():
                config = request.env['gt.ad.webhook.config'].with_context({}).sudo().search(
                    [('endpoint_key', '=', key), ('enabled', '=', True)], limit=1)
                if not config:
                    return reply(403)
                secret, token, fingerprint = webhook.credentials(config)
                if req.method == 'GET':
                    args = req.args
                    challenge = args.get('hub.challenge', '')
                    if (set(args) != {'hub.mode', 'hub.challenge', 'hub.verify_token'}
                            or any(len(args.getlist(k)) != 1 for k in args)
                            or args['hub.mode'] != 'subscribe'
                            or not re.fullmatch('[0-9]{1,64}', challenge)
                            or not hmac.compare_digest(args['hub.verify_token'].encode(), token)):
                        return reply(403)
                    config._verify(fingerprint)
                    return reply(200, challenge)
                if req.method != 'POST':
                    return reply(405)
                if req.content_length is None or req.content_length > webhook.MAX_BODY:
                    return reply(413)
                raw = req.get_data()
                if req.args or req.mimetype != 'application/json' or req.content_encoding:
                    return reply(415)
                if not webhook.signed(secret, raw, req.headers.get('X-Hub-Signature-256', '')):
                    return reply(403)
                if not config._verified(fingerprint):
                    return reply(503)
                try:
                    events = webhook.parse(raw)
                except (ValueError, RecursionError):
                    return reply(400)
                config._accept(events)
            return reply(200)
        except RequestEntityTooLarge:
            return reply(413)
        except OperationalError:
            raise  # Odoo retries serialization failures with a new snapshot.
        except Failure:
            return reply(503)
        except Exception:
            return reply(503)

