from odoo import fields, models

from ..services.identity import email_key, phone_key


class IdentityIndex(models.Model):
    """Service only. No ACL grants. One row per lead or accepted submission."""
    _name = 'gt.ad.identity'
    _description = 'Private enquiry matching index'
    _log_access = False

    lead_id = fields.Many2one('crm.lead', ondelete='cascade', index=True)
    submission_id = fields.Many2one('gt.ad.submission', ondelete='cascade', index=True)
    email = fields.Char(index='btree_not_null')
    phone = fields.Char(index='btree_not_null')
    _lead = models.Constraint('UNIQUE(lead_id)')
    _submission = models.Constraint('UNIQUE(submission_id)')
    _source = models.Constraint('CHECK (num_nonnulls(lead_id, submission_id) = 1)')

    def _refresh(self, leads):
        # Stable lock order and one statement per batch, including CRM imports.
        leads = leads.sudo().browse(sorted(set(leads.ids)))
        for start in range(0, len(leads), 500):
            batch = leads[start:start + 500]
            self.env.cr.execute("""
                INSERT INTO gt_ad_identity (lead_id, email, phone)
                SELECT * FROM unnest(%s::int[], %s::text[], %s::text[])
                ON CONFLICT (lead_id) DO UPDATE SET email=excluded.email, phone=excluded.phone
            """, (batch.ids, [email_key(lead.email_from)[0] or None for lead in batch],
                  [phone_key(lead.phone, lead.country_id)[0] or None for lead in batch]), log_exceptions=False)
        self.invalidate_model(['email', 'phone'])

    def _backfill(self, limit=250):
        if self.env.cr.cache.get('gt_ad_identity_complete'):
            return True
        self.env.cr.execute("""
            SELECT l.id FROM crm_lead l
            WHERE NOT EXISTS (SELECT FROM gt_ad_identity i WHERE i.lead_id=l.id)
            ORDER BY l.id LIMIT %s FOR UPDATE OF l
        """, (limit + 1,))
        ids = [row[0] for row in self.env.cr.fetchall()]
        self._refresh(self.env['crm.lead'].browse(ids[:limit]))
        if not ids:
            self.env.cr.cache['gt_ad_identity_complete'] = True
        return len(ids) <= limit


class Coordination(models.Model):
    _name = 'gt.ad.coordination'
    _description = 'CRM processing transaction fence'
    _log_access = False

    company_id = fields.Many2one('res.company', ondelete='cascade', required=True)
    _company = models.Constraint('UNIQUE(company_id)')

    def _acquire(self, company):
        # A real row version change forces stale repeatable-read writers to retry.
        self.env.cr.execute("""
            INSERT INTO gt_ad_coordination (company_id) VALUES (%s)
            ON CONFLICT (company_id) DO UPDATE SET company_id=excluded.company_id
        """, (company.id,), log_exceptions=False)
