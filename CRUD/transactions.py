from flask import g, request, render_template, session, redirect, url_for, jsonify
from app import app
from datetime import date, datetime, timedelta
from calendar import monthrange
from store import entries as store
from utils.categories import category_name, income_category_name
from utils.money import to_euros
from utils.validation import parse_transaction_form


def date_args(source, need_day=True, need_month=True):
    """Read year/month/day from a request dict; returns None if missing or invalid."""
    today = datetime.now()
    year = source.get('year', default=today.year, type=int)
    month = source.get('month', default=today.month, type=int)
    day = source.get('day', default=1, type=int)
    if year is None or not 1900 <= year <= 2200:
        return None
    if need_month and (month is None or not 1 <= month <= 12):
        return None
    if need_day and (day is None or not 1 <= day <= monthrange(year, month)[1]):
        return None
    return year, month, day

def viewed_date():
    """The date in the URL. Junk or missing parts fall back to today."""
    today = date.today()
    year = request.args.get('year', default=today.year, type=int)
    month = request.args.get('month', default=today.month, type=int)
    day = request.args.get('day', default=today.day, type=int)
    if not 1900 <= year <= 2200:
        year = today.year
    if not 1 <= month <= 12:
        month = today.month
    return date(year, month, min(max(day, 1), monthrange(year, month)[1]))


def total(entries, tx_type):
    return sum(e['cents'] for e in entries if e['type'] == tx_type)


def category_cards(entries, tx_type):
    """Group entries by category, biggest total first."""
    groups = {}
    for entry in entries:
        if entry['type'] == tx_type:
            groups.setdefault(entry['category'], []).append(entry)
    cards = [{'category': category, 'type': tx_type, 'entries': items, 'total': total(items, tx_type)}
             for category, items in groups.items()]
    return sorted(cards, key=lambda card: card['total'], reverse=True)


def month_page(user_id, viewed):
    first = viewed.replace(day=1)
    last = first.replace(day=monthrange(first.year, first.month)[1])
    entries = store.between(user_id, first, last)
    return render_template('month.html', first=first, previous=first - timedelta(days=1), next=last + timedelta(days=1),
                           spent=total(entries, 'expense'), income=total(entries, 'income'),
                           cards=category_cards(entries, 'expense') + category_cards(entries, 'income'))


@app.route('/', methods=['GET', 'POST'])
def index():
    if 'email' in session:
        email = session["email"]
        user_id = g.user_id

        today = datetime.now()
        if request.method == 'GET' and 'day' not in request.args:
            return month_page(user_id, viewed_date())

        # type=int falls back to the default instead of crashing on junk input
        current_year = request.args.get('year', default=today.year, type=int)
        current_month = request.args.get('month', default=today.month, type=int)
        current_day = request.args.get('day', default=today.day, type=int)
        if not 1900 <= current_year <= 2200:
            current_year = today.year

        if 'month' in request.args:
            if current_month < 1:
                current_month = 12
                current_year -= 1
            elif current_month > 12:
                current_month = 1
                current_year += 1
        
        if not 1 <= current_month <= 12:
            current_month = today.month

        if 'day' in request.args:
            days_in_month = monthrange(current_year, current_month)[1]
            if current_day < 1:
                current_month -= 1
                if current_month < 1:
                    current_month = 12
                    current_year -= 1
                current_day = monthrange(current_year, current_month)[1]
            elif current_day > days_in_month:
                current_month += 1
                if current_month > 12:
                    current_month = 1
                    current_year += 1
                current_day = 1

        # e.g. ?month=2 on the 31st: keep the day inside the month
        current_day = min(max(current_day, 1), monthrange(current_year, current_month)[1])

        if request.method == 'POST':
            tx, error = parse_transaction_form(request.form, current_year, current_month, current_day)
            if error:
                return {'error': error}, 400
            store.add(user_id, tx)

            app.logger.info(f'{email} -- Added transaction')

            return redirect(url_for("index", month=current_month, day=current_day, year=current_year))
        viewed = date(current_year, current_month, current_day)
        entries = store.between(user_id, viewed, viewed)
        return render_template('day.html', viewed=viewed, previous=viewed - timedelta(days=1), next=viewed + timedelta(days=1),
                               entries=entries, spent=total(entries, 'expense'), income=total(entries, 'income'))
    else:
        return redirect(url_for('login'))

@app.route('/report', methods=['GET', 'POST'])
def report():
    if 'email' not in session:
        return redirect(url_for('login'))
    return month_page(g.user_id, viewed_date())


@app.route('/annual_report', methods=["GET", "POST"])
def annual_report():
    if 'email' not in session:
        return redirect(url_for('login'))
    year = viewed_date().year
    totals, categories = store.year_totals(g.user_id, year)
    months = [{'first': date(year, number, 1), 'spent': totals.get((number, 'expense'), 0),
               'income': totals.get((number, 'income'), 0)} for number in range(1, 13)]
    return render_template('year.html', year=year, months=months, peak=max(m['spent'] for m in months),
                           spent=sum(m['spent'] for m in months), income=sum(m['income'] for m in months),
                           cards=sorted(categories, key=lambda card: card['type'] == 'income'))

def entry_id_from_form():
    """None if it can't be an id."""
    entry_id = request.form.get('tx_id', type=int)
    return entry_id if entry_id is not None and 0 < entry_id < 2**63 else None


@app.route('/delete_tx', methods=['POST'])
def delete_tx():
    if 'email' not in session:
        return redirect(url_for('login'))
    email = session["email"]
    entry_id = entry_id_from_form()
    if entry_id is None:
        return {'error': 'Invalid request'}, 400
    if store.remove(g.user_id, entry_id):
        app.logger.info(f"{email} -- deleted transaction {entry_id}")
    else:
        app.logger.warning(f"{email} -- tried to delete transaction {entry_id}, but it doesn't exist.")
    return redirect(url_for('index', year=request.form.get('year'), month=request.form.get('month'), day=request.form.get('day')))


@app.route('/update_tx', methods=['POST'])
def update_tx():
    if 'email' not in session:
        return redirect(url_for('login'))
    email = session['email']
    entry_id = entry_id_from_form()
    parsed = date_args(request.form)
    if entry_id is None or parsed is None:
        return {'error': 'Invalid request'}, 400
    year, month, day = parsed

    tx, error = parse_transaction_form(request.form, year, month, day)
    if error:
        return {'error': error}, 400
    if not store.change(g.user_id, entry_id, tx):
        return {'error': 'Transaction not found or access denied'}, 404

    app.logger.info(f'{email} -- updated transaction {entry_id}')
    return redirect(url_for('index', year=year, month=month, day=day))

@app.route("/ledger", methods=['GET'])
def ledger():
    return render_template('ledger.html')

@app.route("/transactions_by_categories_year", methods=['GET'])
def transactions_by_categories_year():
    if "email" not in session:
        return redirect(url_for("index"))
    type = request.args.get("type", "expense")
    if type not in ("expense", "income"):
        return jsonify({"error": "invalid type"}), 400
    
    category = request.args.get("category")
    parsed = date_args(request.args, need_day=False, need_month=False)
    if parsed is None:
        return jsonify({"error": "invalid year"}), 400
    year = parsed[0]
    if not category:
        return jsonify({"error": "category is required"}), 400

    transactions = [
        {
            "amount": to_euros(row["amount_cents"]),
            "timestamp": row["occurred_at"].isoformat(' ', 'seconds'),
            "category": row["category"],
            "place": row["place"],
        }
        for row in store.in_category(g.user_id, year, type, category)
    ]
    return jsonify(transactions)

@app.route('/search', methods=['GET'])
def search_transactions():
    if 'email' not in session:
        return redirect(url_for('login'))

    email = session["email"]
    query = request.args.get('q', '', type=str).strip()
    transactions = []
    error = None

    if len(query) > 80:
        error = "Search is too long"
    elif query and len(query) < 2:
        error = "Please enter at least 2 characters"
    elif query:
        transactions = store.search(g.user_id, query)
        app.logger.info(f'{email} -- searched transactions')

    return render_template(
        'search.html',
        entries=transactions,
        query=query,
        error=error
    )
