import re

from odoo.addons.phone_validation.tools.phone_validation import phone_format
from odoo.exceptions import UserError
from odoo.tools import email_normalize


def email_key(value):
    value = (value or '').strip()
    if not value:
        return False, 'missing'
    try:
        local, domain = value.rsplit('@', 1)
        domain = domain.lower().encode('idna').decode()
        address = local + '@' + domain
        if (len(address) > 254 or len(local.encode()) > 64 or '..' in local
                or local.startswith('.') or local.endswith('.')
                or not re.fullmatch(r"[\w.!#$%&'*+/=?^_\x60{|}~-]+", local)
                or not re.fullmatch(r'(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z](?:[a-z0-9-]*[a-z0-9])', domain)):
            raise ValueError
        key = email_normalize(address)
        if key:
            return key, 'valid'
    except ValueError:
        pass
    return False, 'invalid'


def phone_key(value, country=None):
    value = (value or '').strip()
    if not value:
        return False, 'missing'
    if len(value) > 64 or not re.fullmatch(r'\+?[0-9()\s.-]+', value):
        return False, 'invalid'
    if value.startswith('00'):
        value = '+' + value[2:]
    if not country and not value.startswith('+'):
        return False, 'uncertain'
    try:
        key = phone_format(value, country.code if country else None,
                       country.phone_code if country else None, 'E164', raise_exception=True)
    except UserError:
        return False, "invalid"
    if key and re.fullmatch(r'\+[1-9][0-9]{6,14}', key):
        return key, 'valid'
    return False, 'invalid'
