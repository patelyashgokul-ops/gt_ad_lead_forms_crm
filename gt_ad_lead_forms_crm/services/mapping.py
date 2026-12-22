from odoo.exceptions import ValidationError


def evaluate(form, answers):
    rows = []
    mapped = set()
    for rule in form.mapping_ids.filtered('active'):
        key = rule.source_field_key
        mapped.add(key)
        values = answers.get(key)
        row = dict(source=key, original=values, destination=rule.target_field,
                   status='valid', message='', converted=None)
        if (rule.target_field not in dict(rule._targets()) or key in (form.review_keys or [])
                or form.discovered_at and key not in (form.questions or {})):
            row.update(status='unsupported', message='Review source or destination configuration.')
        elif values is None:
            row.update(status='missing', message='Required answer absent.' if rule.required else '')
        elif len(values) > 1 and not rule.join_values:
            row.update(status='unsupported', message='Choose a multi-value conversion.')
        else:
            try:
                result = rule._convert_answer('\n'.join(values))
            except ValidationError:
                result = {'error': 'unsupported'}
            if 'error' in result:
                row.update(status='invalid', message=result['error'])
            else:
                row['converted'] = result['value']
        rows.append(row)
    for key, values in answers.items():
        if key not in mapped:
            rows.append(dict(source=key, original=values, destination=None, converted=None,
                             status='unmapped', message='No active rule.'))
    return bool(mapped) and not any(r['message'] for r in rows if r['status'] != 'unmapped'), rows
