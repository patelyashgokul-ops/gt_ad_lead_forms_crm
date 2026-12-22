from psycopg2.errors import UniqueViolation
from odoo.tests import tagged
from odoo.exceptions import ValidationError
from .common import AdCase
from ..models.ad_form_mapping import convert, STANDARD


@tagged('post_install', '-at_install')
class TestMapping(AdCase):
    def test_008_allowed(self):
        self.assertEqual(set(dict(self.mapping._targets())), STANDARD)
        self.assertEqual(self.form.configuration_state, 'ready')
        self.assertEqual(self.mapping._convert_answer('a@example.invalid'), {'value': 'a@example.invalid'})

    def test_009_foreign(self):
        with self.assertRaises(ValidationError):
            self.mapping.create({'form_id': self.second.id, 'source_field_key': 'k',
                                 'target_field': 'res.partner.email'})

    def test_010_sensitive(self):
        for name in 'id active user_id stage_id team_id type probability partner_id expected_revenue company_id access_token gt_ad_primary_ad_id x_secret'.split():
            with self.assertRaises(ValidationError):
                self.mapping.write({'target_field': name})

    def test_011_conflict(self):
        for key, field in [('name', 'email_from'), ('email', 'city')]:
            with self.assertRaises(UniqueViolation):
                self.mapping.create({'form_id': self.form.id, 'source_field_key': key, 'target_field': field})

    def test_012_conversions(self):
        for kind, good, bad in [('boolean', 'false', 'maybe'), ('integer', '-1', '1.5'),
                                ('float', '0.5', 'NaN'), ('date', '2026-01-01', '01/02/03'),
                                ('datetime', '2026-01-01T12:00:00Z', 'noon'),
                                ('selection', 'key', 'Label'), ('text', 'text', []), ('char', 'a', None)]:
            self.assertIn('value', convert(kind, good, ['key']))
            self.assertEqual(convert(kind, bad, ['key'])['error'], 'invalid_value')

