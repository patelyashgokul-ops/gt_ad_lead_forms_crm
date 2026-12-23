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


ERRORS.update({
    'mapping_invalid': 'Check required answers and active mappings, then retry.',
    'routing_invalid': 'Choose an active team and an eligible team member.',
    'crm_type': 'Review the team pipeline and salesperson Leads setting.',
    'crm_failed': 'CRM import rolled back. Review CRM configuration and retry.',
    'missing': 'Configure the Page secret and restart workers.',
    'changed': 'Page credential changed. Test the connection again.',
    'auth': 'Replace the revoked or invalid Page token and retest.',
    'expired': 'Replace the expired Page token and retest.',
    'version': 'Configure Graph API v26.0.',
    'ownership': 'Investigate a Page, form or lead identity mismatch.',
    'rate': 'Meta rate limit reached. Wait until the retry time.',
    'timeout': 'Request timed out. Check connectivity.',
    'provider': 'Meta temporarily unavailable.',
    'request': 'Check endpoint fields, API version and permissions.',
    'redirect': 'Unexpected redirect rejected.',
    'cursor': 'Invalid continuation. Restart the scan.',
    'limit': 'Batch incomplete. Resume synchronization.',
    'size': 'Provider response exceeded limits or used unexpected encoding.',
    'json': 'Malformed JSON response.',
    'empty': 'No accessible forms. Lead access untested. Add a form and retest.',
    'timestamp': 'Invalid submission timestamp.',
    'race': 'Concurrent ingestion. Rescan to confirm ownership.',
    'storage': 'Submission validation failed. Review source configuration.',
    'permission': 'Permission denied',
})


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
    __slots__ = ()
    _fixed = ()
    _managed = ()

    def _system_update(self, **values):
        if set(values) - set(self._managed):
            raise AccessError('Invalid service fields.')
        return super(Identity, self.sudo()).write(values)

    def _prepare_create_values(self, vals_list):
        values = super()._prepare_create_values(vals_list)
        for vals in values:
            validate_ids(vals)
            for key in self._managed:
                if key != 'connection_state':
                    vals.pop(key, None)
        return values

    def write(self, vals):
        validate_ids(vals)
        if set(vals).intersection(self._fixed + self._managed):
            raise AccessError('Source identity is permanent. Archive and configure a new source.')
        return super().write(vals)


class RestrictedExport:
    __slots__ = ()
    def export_data(self, fields_to_export):
        raise AccessError('Export of enquiry data is disabled.')

    def _export_rows(self, fields, *, _is_toplevel_call=True):
        raise AccessError('Export of enquiry data is disabled.')

