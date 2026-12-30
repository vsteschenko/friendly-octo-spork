from flask import request, render_template, session, redirect, url_for, jsonify
from app import app
from utils.utils import get_user_id
from datetime import date, datetime, timedelta
from calendar import monthrange
from db import get_db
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


def as_entries(rows):
    """Rows of (id, type, category, amount_cents, timestamp, place, comment) as dicts for the templates."""
    return [{
        'id': row[0], 'type': row[1], 'category': row[2], 'cents': abs(row[3]),
        'when': datetime.fromisoformat(row[4]),
        'place': row[5] or '', 'comment': row[6] or '',
    } for row in rows]


def load_entries(user_id, first, last):
    cur = get_db().cursor()
    cur.execute("""
        SELECT id, type, category, amount_cents, timestamp, place, comment
        FROM transactions
        WHERE user_id = ? AND timestamp BETWEEN ? AND ?
        ORDER BY timestamp DESC, id DESC
        """, (user_id, f"{first} 00:00:00", f"{last} 23:59:59"))
    rows = cur.fetchall()
    cur.close()
    return as_entries(rows)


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
    entries = load_entries(user_id, first, last)
    return render_template('month.html', first=first, previous=first - timedelta(days=1), next=last + timedelta(days=1),
                           spent=total(entries, 'expense'), income=total(entries, 'income'),
                           cards=category_cards(entries, 'expense') + category_cards(entries, 'income'))


@app.route('/', methods=['GET', 'POST'])
def index():
    if 'email' in session:
        email = session["email"]
        user_id = get_user_id(email)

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
            cur = get_db().cursor()
            cur.execute("INSERT INTO transactions(type,amount_cents,user_id,timestamp,category,place,comment) VALUES(?,?,?,?,?,?,?)",
                        (tx['type'], tx['amount_cents'], user_id, tx['timestamp'], tx['category'], tx['place'], tx['comment']))
            get_db().commit()
            cur.close()

            app.logger.info(f'{email} -- Added transaction')

            return redirect(url_for("index", month=current_month, day=current_day, year=current_year))
        viewed = date(current_year, current_month, current_day)
        entries = load_entries(user_id, viewed, viewed)
        return render_template('day.html', viewed=viewed, previous=viewed - timedelta(days=1), next=viewed + timedelta(days=1),
                               entries=entries, spent=total(entries, 'expense'), income=total(entries, 'income'))
    else:
        return redirect(url_for('login'))

@app.route('/expenses_by_category')
def expenses_by_category():
    if 'email' not in session:
        return {"error": "Not logged in"}, 401

    email = session["email"]
    user_id = get_user_id(email)

    parsed = date_args(request.args)
    if parsed is None:
        return {"error": "Invalid date"}, 400
    current_year, current_month, current_day = parsed

    start_of_day = datetime(current_year, current_month, current_day).strftime('%Y-%m-%d %H:%M:%S')
    end_of_day = datetime(current_year, current_month, current_day, 23, 59, 59).strftime('%Y-%m-%d %H:%M:%S')

    cur = get_db().cursor()
    cur.execute("""
        SELECT category, SUM(amount_cents)
        FROM transactions
        WHERE user_id=? AND type='expense' AND timestamp BETWEEN ? AND ?
        GROUP BY category
        """, (
            user_id,
            start_of_day,
            end_of_day
        ))
    data = cur.fetchall()
    cur.close()
    categories = [row[0] for row in data]
    amounts = [abs(row[1]) for row in data]
    real_amounts = [to_euros(cents) for cents in amounts]
    total = sum(amounts)
    if total > 0:
        amounts = [round(amount * 100 / total, 1) for amount in amounts]
    else:
        amounts = [0 for _ in amounts]
    return jsonify({"categories": categories, "amounts": amounts, "real_amounts": real_amounts})

@app.route('/report', methods=['GET', 'POST'])
def report():
    if 'email' not in session:
        return redirect(url_for('login'))
    return month_page(get_user_id(session['email']), viewed_date())


@app.route('/annual_report', methods=["GET", "POST"])
def annual_report():
    if 'email' not in session:
        return redirect(url_for('login'))
    year = viewed_date().year
    entries = load_entries(get_user_id(session['email']), date(year, 1, 1), date(year, 12, 31))
    months = []
    for number in range(1, 13):
        in_month = [e for e in entries if e['when'].month == number]
        months.append({'first': date(year, number, 1), 'spent': total(in_month, 'expense'),
                       'income': total(in_month, 'income')})
    return render_template('year.html', year=year, months=months, peak=max(m['spent'] for m in months),
                           spent=total(entries, 'expense'), income=total(entries, 'income'),
                           cards=category_cards(entries, 'expense') + category_cards(entries, 'income'))

@app.route('/report_chart', methods=['GET'])
def report_chart():
    if 'email' in session:
        year = request.args.get('year', type=int, default=datetime.now().year)
        month = request.args.get('month', type=int, default=datetime.now().month)
        email = session["email"]
        user_id = get_user_id(email)
        timestamp_pattern = f"{year:04d}-{month:02d}-%"

        cur = get_db().cursor()
        cur.execute("SELECT category, SUM(amount_cents) FROM transactions WHERE user_id=? AND type='expense' AND timestamp LIKE ? GROUP BY category ", (user_id, timestamp_pattern))
        data = cur.fetchall()
        get_db().commit()
        cur.close()

        categories = [row[0] for row in data]
        amounts = [to_euros(-row[1]) for row in data]

        return jsonify({"categories": categories,"amounts": amounts})
    return jsonify({"error": "Unauthorized"}), 401

@app.route('/delete_tx', methods=['POST'])
def delete_tx():
    if 'email' in session:
        email = session["email"]
        tx_id = request.form['tx_id']
        user_id = get_user_id(email)
        if user_id is None:
            app.logger.warning(f"User with email {email} not found.")
            return redirect(url_for('login'))
        
        cur = get_db().cursor()
        cur.execute("DELETE FROM transactions WHERE id = ? AND user_id = ?", (tx_id, user_id))
        get_db().commit()
        if cur.rowcount == 0:
            app.logger.warning(f"{email} -- tried to delete transaction {tx_id}, but it doesn't exist.")
        else:
            app.logger.info(f"{email} -- deleted transaction {tx_id}")
        cur.close()

        current_year = request.form.get('year')
        current_month = request.form.get('month')
        current_day = request.form.get('day')
        return redirect(url_for('index', year=current_year, month=current_month, day=current_day))
    return redirect(url_for('login'))

@app.route('/update_tx', methods=['POST'])
def update_tx():
    if 'email' in session:
        email = session['email']
        user_id = get_user_id(email)
        tx_id = request.form.get('tx_id', type=int)
        if tx_id is not None and not 0 < tx_id < 2**63:
            tx_id = None
        parsed = date_args(request.form)
        if tx_id is None or parsed is None:
            return {'error': 'Invalid request'}, 400
        current_year, current_month, current_day = parsed

        tx, error = parse_transaction_form(request.form, current_year, current_month, current_day)
        if error:
            return {'error': error}, 400

        cur = get_db().cursor()

        cur.execute("SELECT id FROM transactions WHERE id = ? AND user_id = ?", (tx_id, user_id))
        if not cur.fetchone():
            return {'error': 'Transaction not found or access denied'}, 404

        cur.execute("""
            UPDATE transactions
            SET type = ?, place = ?, amount_cents = ?, category = ?, timestamp = ?, comment = ?
            WHERE id = ? AND user_id = ?
        """, (tx['type'], tx['place'], tx['amount_cents'], tx['category'], tx['timestamp'], tx['comment'], tx_id, user_id))
        get_db().commit()
        cur.close()

        app.logger.info(f'{email} -- updated transaction {tx_id}')

        return redirect(url_for('index', year=current_year, month=current_month, day=current_day))
    return redirect(url_for('login'))

@app.route("/ledger", methods=['GET'])
def ledger():
    return render_template('ledger.html')

@app.route("/transactions_by_categories", methods=['GET'])
def transactions_by_categories():
    if "email" not in session:
        return redirect(url_for("index"))
    email = session['email']
    user_id = get_user_id(email)
    category = request.args.get("category")
    parsed = date_args(request.args, need_day=False)
    if parsed is None:
        return jsonify({"error": "invalid date"}), 400
    year, month, _ = parsed

    if not category:
        return jsonify({"error": "category is required"}), 400

    first_day = datetime(year, month, 1, 0, 0, 0).strftime('%Y-%m-%d %H:%M:%S')
    last_day_num = monthrange(year, month)[1]
    last_day = datetime(year, month, last_day_num, 23, 59, 59).strftime('%Y-%m-%d %H:%M:%S')

    cur = get_db().cursor()
    cur.execute("SELECT amount_cents, timestamp, category, place FROM transactions WHERE user_id=? AND type='expense' AND category=? AND timestamp BETWEEN ? AND ? ORDER BY timestamp ASC", (user_id, category, first_day, last_day))
    rows = cur.fetchall()
    cur.close()

    transactions = [
        {
            "amount": to_euros(cents),
            "timestamp": timestamp,
            "category": category,
            "place": place,
        }
        for cents, timestamp, category, place in rows
    ]
    return jsonify(transactions)

@app.route("/transactions_by_categories_year", methods=['GET'])
def transactions_by_categories_year():
    if "email" not in session:
        return redirect(url_for("index"))
    email = session['email']
    user_id = get_user_id(email)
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

    start_of_year = datetime(year, 1, 1, 0, 0, 0).strftime('%Y-%m-%d %H:%M:%S')
    end_of_year = datetime(year, 12, 31, 23, 59, 59).strftime('%Y-%m-%d %H:%M:%S')

    cur = get_db().cursor()
    cur.execute(
        """
        SELECT amount_cents, timestamp, category, place
        FROM transactions
        WHERE user_id=?
          AND type=?
          AND category=?
          AND timestamp BETWEEN ? AND ?
        ORDER BY timestamp ASC
        """,
        (user_id, type, category, start_of_year, end_of_year),
    )
    rows = cur.fetchall()
    cur.close()

    transactions = [
        {
            "amount": to_euros(cents),
            "timestamp": timestamp,
            "category": category,
            "place": place,
        }
        for cents, timestamp, category, place in rows
    ]
    return jsonify(transactions)

@app.route('/search', methods=['GET'])
def search_transactions():
    if 'email' not in session:
        return redirect(url_for('login'))

    email = session["email"]
    user_id = get_user_id(email)

    if user_id is None:
        return redirect(url_for('login'))

    query = request.args.get('q', '', type=str).strip()
    transactions = []
    error = None

    if len(query) > 80:
        error = "Search is too long"
    elif query and len(query) < 2:
        error = "Please enter at least 2 characters"
    elif query:
        cur = get_db().cursor()
        cur.execute("""
            SELECT id, type, category, amount_cents, timestamp, place, comment
            FROM transactions
            WHERE user_id = ?
              AND place IS NOT NULL
              AND place != ''
              AND place LIKE ? COLLATE NOCASE
            ORDER BY timestamp DESC, id DESC
            LIMIT 100
        """, (user_id, f"{query}%"))
        transactions = as_entries(cur.fetchall())
        cur.close()

        app.logger.info(f'{email} -- searched transactions')

    return render_template(
        'search.html',
        entries=transactions,
        query=query,
        error=error
    )
