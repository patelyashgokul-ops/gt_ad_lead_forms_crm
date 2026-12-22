import re

from odoo.exceptions import AccessError, ValidationError

PREFIX = 'gt_ad_lead_forms_crm.group_'
MANAGER = PREFIX + 'manager'
ADMIN = PREFIX + 'admin'
SALES = PREFIX + 'sales'
PERSONAL = SALES + ',' + MANAGER
PLATFORM = [('unknown', 'Unknown'), ('facebook', 'Facebook'), ('instagram', 'Instagram')]
RECORD_TYPES = [('lead', 'Lead'), ('opportunity', 'Opportunity')]
ERRORS = {'permission': 'Permission denied', 'network': 'Network unavailable',
          'invalid': 'Invalid provider data', 'other': 'Integration error'}


def sanitized(code):
    return ERRORS.get(code, ERRORS['other']) if code else False


def validate_ids(values):
    for key, value in values.items():
        if key.startswith('external_') and key.endswith('_id') and value is not False:
            if not isinstance(value, str) or not re.fullmatch(r'[0-9]{1,128}', value):
                raise ValidationError('Provider IDs must be strings of decimal digits.')


def routing(company, team, user):
    if team:
        team.check_access('read')
        if not team.active or team.company_id and team.company_id != company:
            raise ValidationError('Choose an active sales team for this company.')
    if user:
        user.check_access('read')
        if (not user.active or company not in user.company_ids or
                not user.has_group('sales_team.group_sale_salesman') or
                not user.env['crm.lead'].with_user(user).with_company(company).has_access('create')):
            raise ValidationError('Choose a salesperson with CRM access in this company.')


class Identity:
    _fixed = ()

    def _prepare_create_values(self, vals_list):
        values = super()._prepare_create_values(vals_list)
        for vals in values:
            validate_ids(vals)
        return values

    def write(self, vals):
        validate_ids(vals)
        if set(vals).intersection(self._fixed):
            raise AccessError('Source identity is permanent. Archive and configure a new source.')
        return super().write(vals)


class RestrictedExport:
    def export_data(self, fields_to_export):
        raise AccessError('Export of enquiry data is disabled.')

    def _export_rows(self, fields, *, _is_toplevel_call=True):
        raise AccessError('Export of enquiry data is disabled.')


