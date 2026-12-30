from datetime import datetime
from utils.categories import category_name, income_category_name
from utils.money import parse_cents

MAX_CENTS = 1_000_000_000 * 100


def parse_transaction_form(form, year, month, day):
    """Validate the add/edit transaction form.

    Returns (data, None) on success or (None, error message) on failure.
    `data` has: type, category, amount_cents (negative for expenses), place, comment, timestamp.
    """
    tx_type = form.get('type')
    if tx_type == 'expense':
        category = form.get('expense-category')
        allowed = category_name
    elif tx_type == 'income':
        category = form.get('income-category')
        allowed = income_category_name
    else:
        return None, 'Invalid transaction type'

    if category not in allowed:
        return None, 'Select category'

    cents = parse_cents(form.get('amount', ''))
    if cents is None:
        return None, 'Invalid amount'
    if not 0 < cents <= MAX_CENTS:
        return None, 'Amount must be more than 0 and at most 1 000 000 000'

    place = form.get('place', '') or ''
    comment = form.get('comment', '') or ''
    if len(place) > 100:
        return None, 'Name of the place is too long'
    if len(comment) > 250:
        return None, 'Comment is too long'

    try:
        hour, minute = map(int, form.get('tx_time', '').split(':'))
        timestamp = datetime(year, month, day, hour, minute).strftime('%Y-%m-%d %H:%M:%S')
    except (ValueError, TypeError):
        return None, 'Invalid date or time'

    return {
        'type': tx_type,
        'category': category,
        'amount_cents': -cents if tx_type == 'expense' else cents,
        'place': place,
        'comment': comment,
        'timestamp': timestamp,
    }, None
