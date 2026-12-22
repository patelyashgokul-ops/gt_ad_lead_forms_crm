import json

from odoo import api, fields, models
from odoo.exceptions import ValidationError
from .policy import Identity, RestrictedExport


class Answer(Identity, RestrictedExport, models.Model):
    _name = 'gt.ad.submission.answer'
    _description = 'Restricted Submission Answer'
    _rec_name = 'source_field_key'
    _order = 'sequence, id'
    _check_company_auto = True
    _fixed = ('submission_id', 'company_id')

    submission_id = fields.Many2one('gt.ad.submission', required=True, check_company=True,
                                    ondelete='restrict', index=True)
    company_id = fields.Many2one(related='submission_id.company_id', store=True, precompute=True, required=True)
    lead_id = fields.Many2one(related='submission_id.crm_lead_id', store=True)
    sequence = fields.Integer(default=10)
    source_field_key = fields.Char(required=True, size=256)
    source_field_label = fields.Char(size=256)
    answer_value = fields.Json(required=True)
    answer_text = fields.Text(compute='_text')
    mapping_status = fields.Selection([('unmapped', 'Unmapped'), ('mapped', 'Mapped'),
                                       ('invalid', 'Invalid')], default='unmapped', required=True)

    @api.depends('answer_value')
    def _text(self):
        for rec in self:
            rec.answer_text = json.dumps(rec.answer_value, ensure_ascii=False)

    @api.constrains('answer_value', 'submission_id')
    def _bounded(self):
        for rec in self:
            values = rec.answer_value
            if (rec.submission_id.processing_state == 'erased' or not isinstance(values, list)
                    or not 1 <= len(values) <= 32
                    or any(not isinstance(v, str) or len(v) > 4096 for v in values)
                    or sum(map(len, values)) > 16384):
                raise ValidationError('Invalid answer or erased submission.')


