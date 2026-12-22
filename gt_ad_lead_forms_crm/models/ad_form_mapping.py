import json
import math
import re
from datetime import date

from odoo import api, fields, models
from odoo.exceptions import ValidationError
from .policy import Identity
from ..services.parser import utc

STANDARD = frozenset('contact_name email_from phone partner_name function city street zip'.split())
TYPES = {'char', 'text', 'boolean', 'integer', 'float', 'selection', 'date', 'datetime'}


def convert(kind, value, choices=()):
    """Return an ORM scalar or a non-personal, machine-readable error."""
    try:
        if not isinstance(value, str) or len(value) > 4096 or '\x00' in value:
            raise ValueError
        if kind in ('text', 'char'):
            result = value.strip() if kind == 'char' else value
        elif kind == 'boolean':
            result = {'true': True, 'false': False, '1': True, '0': False}[value.lower()]
        elif kind == 'integer' and re.fullmatch(r'-?[0-9]{1,10}', value):
            result = int(value)
            if not -2**31 <= result < 2**31:
                raise ValueError
        elif kind == 'float' and re.fullmatch(r'-?[0-9]+(?:\.[0-9]+)?', value):
            result = float(value)
            if not math.isfinite(result):
                raise ValueError
        elif kind == 'selection' and value in choices:
            result = value
        elif kind == 'date' and re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', value):
            result = date.fromisoformat(value)
        elif kind == 'datetime':
            result = utc(value)
        else:
            raise ValueError
    except (ValueError, KeyError, OverflowError):
        return {'error': 'invalid_value', 'type': kind}
    return {'value': result}


class Mapping(Identity, models.Model):
    _name = 'gt.ad.form.mapping'
    _description = 'Lead Answer Mapping'
    _order = 'sequence, id'
    _rec_name = 'source_field_key'
    _check_company_auto = True
    _fixed = ('form_id', 'company_id')

    @api.model
    def _approved_custom_fields(self):
        # Reviewed deployment extensions may supply non-sensitive x_ names here.
        return frozenset()

    @api.model
    def _targets(self):
        approved = {n for n in self._approved_custom_fields() if n.startswith('x_')
                    and not re.search('token|secret|pass|auth|key|access|security|revenue|attribution|probability|stage_id|company_id|team_id|user_id', n)}
        result = []
        for name in sorted(STANDARD | approved):
            field = self.env['crm.lead']._fields.get(name)
            if (field and field.type in TYPES and field.store and not field.readonly
                    and not field.groups and not field.related and not field.company_dependent
                    and (name in STANDARD or not field.compute)):
                result.append((name, field.string))
        return result

    form_id = fields.Many2one('gt.ad.form', required=True, ondelete='restrict', check_company=True)
    company_id = fields.Many2one(related='form_id.company_id', store=True, precompute=True, required=True)
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    source_field_key = fields.Char(required=True)
    source_field_label = fields.Char()
    target_field = fields.Selection(selection='_targets', required=True)
    required = fields.Boolean()
    join_values = fields.Boolean(string='Join multiline text')
    choice_map = fields.Char(string='Selection aliases (JSON)', size=2048)

    @api.constrains('choice_map', 'join_values', 'target_field')
    def _policies(self):
        for rule in self:
            field = self.env['crm.lead']._fields.get(rule.target_field)
            if rule.join_values and (not field or field.type != 'text'):
                raise ValidationError('Joining requires a text destination.')
            if rule.choice_map:
                try:
                    choices = json.loads(rule.choice_map)
                    if (not field or field.type != 'selection' or not isinstance(choices, dict)
                            or any(not isinstance(v, str) or v not in dict(field._description_selection(self.env))
                                   for v in choices.values())):
                        raise ValueError
                except (ValueError, RecursionError):
                    raise ValidationError('Use a JSON object with valid selection keys.') from None

    _target = models.UniqueIndex('(form_id, target_field) WHERE active', 'Target already mapped.')
    _source = models.UniqueIndex('(form_id, source_field_key) WHERE active', 'Source already mapped.')

    @api.constrains('target_field', 'form_id', 'source_field_key', 'active')
    def _validate_targets(self):
        targets = dict(self._targets())
        for rec in self:
            rec.form_id.check_access('read')
            if rec.target_field not in targets or not rec.source_field_key.strip():
                raise ValidationError('Invalid CRM field mapping.')

    def _convert_answer(self, value):
        self.ensure_one()
        self._validate_targets()
        field = self.env['crm.lead']._fields[self.target_field]
        if self.required and (not isinstance(value, str) or not value.strip()):
            return {'error': 'required', 'type': field.type}
        choices = dict(field._description_selection(self.env)) if field.type == 'selection' else ()
        self._policies()
        if self.choice_map and isinstance(value, str):
            value = json.loads(self.choice_map).get(value, value)
        result = convert(field.type, value, choices)
        if field.type == 'char' and field.size and len(result.get('value', '')) > field.size:
            return {'error': 'too_long'}
        return result
