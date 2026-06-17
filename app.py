"""
Крым Лес — Flask приложение для управления продажами стройматериалов
"""
from flask import Flask, render_template, request, redirect, url_for, flash, jsonify, session, Response
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
from datetime import datetime, timedelta, date
from functools import wraps
import sqlite3, os, json, secrets, csv, io
import requests as req_lib

app = Flask(__name__)

# Постоянный ключ сессии
_key_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'instance', '.secret_key')
os.makedirs(os.path.dirname(_key_file), exist_ok=True)
if os.path.exists(_key_file):
    with open(_key_file) as _f: _secret = _f.read().strip()
else:
    _secret = secrets.token_hex(32)
    with open(_key_file, 'w') as _f: _f.write(_secret)

app.config['SECRET_KEY'] = _secret
app.config['DB_PATH'] = os.path.join(app.root_path, 'instance', 'crimea_les.db')
app.config['UPLOAD_FOLDER'] = os.path.join(app.root_path, 'instance', 'uploads')
app.config['MAX_CONTENT_LENGTH'] = 16 * 1024 * 1024
ALLOWED_EXT = {'png', 'jpg', 'jpeg', 'gif', 'webp'}
ANTHROPIC_API_KEY = os.environ.get('ANTHROPIC_API_KEY', '')

os.makedirs(os.path.dirname(app.config['DB_PATH']), exist_ok=True)
os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)

STATUS_LABELS = {
    'new':        ('Новый',        '#f59e0b'),
    'confirmed':  ('Подтверждён',  '#3b82f6'),
    'processing': ('В обработке',  '#8b5cf6'),
    'delivering': ('Доставляется', '#06b6d4'),
    'completed':  ('Выполнен',     '#10b981'),
    'cancelled':  ('Отменён',      '#ef4444'),
}
app.jinja_env.globals['STATUS_LABELS'] = STATUS_LABELS

# ─── БД ────────────────────────────────────────────────────────────────────────

def get_db():
    conn = sqlite3.connect(app.config['DB_PATH'])
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn

def q(sql, args=(), one=False, commit=False):
    conn = get_db()
    cur = conn.execute(sql, args)
    if commit:
        conn.commit()
        rv = cur.lastrowid
        conn.close()
        return rv
    rv = cur.fetchone() if one else cur.fetchall()
    conn.close()
    return rv

# ─── AUTH ──────────────────────────────────────────────────────────────────────

def login_user(user_id):
    session['user_id'] = user_id
    session.permanent = True
    app.permanent_session_lifetime = timedelta(days=30)

def logout_user():
    session.pop('user_id', None)

def get_current_user():
    uid = session.get('user_id')
    if not uid:
        return None
    return q("SELECT * FROM users WHERE id=?", (uid,), one=True)

def login_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not get_current_user():
            session['next_url'] = request.url
            flash('Пожалуйста, войдите для доступа к этой странице.', 'error')
            return redirect(url_for('login'))
        return f(*args, **kwargs)
    return decorated

def admin_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        u = get_current_user()
        if not u or not u['is_admin']:
            flash('Доступ запрещён.', 'error')
            return redirect(url_for('index'))
        return f(*args, **kwargs)
    return login_required(decorated)

def manager_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        u = get_current_user()
        if not u or (not u['is_admin'] and not u['is_manager']):
            flash('Доступ только для менеджеров.', 'error')
            return redirect(url_for('index'))
        return f(*args, **kwargs)
    return login_required(decorated)

# ─── ШАБЛОННЫЕ ХЕЛПЕРЫ ─────────────────────────────────────────────────────────

def product_img_url(filename):
    if not filename or filename == 'default.jpg':
        return ''
    path = os.path.join(app.config['UPLOAD_FOLDER'], filename)
    if os.path.exists(path):
        return url_for('uploaded_file', filename=filename)
    return ''

app.jinja_env.globals['product_img_url'] = product_img_url

@app.context_processor
def inject_globals():
    cart = session.get('cart', {})
    cart_count = sum(int(v['qty']) for v in cart.values()) if cart else 0
    cart_total = sum(v['qty'] * v['price'] for v in cart.values()) if cart else 0
    return dict(
        current_user=get_current_user(),
        cart_count=cart_count,
        cart_total=cart_total,
        now=datetime.utcnow(),
    )

def allowed_file(fn):
    return '.' in fn and fn.rsplit('.', 1)[1].lower() in ALLOWED_EXT

def _get_next_redirect():
    next_param = request.args.get('next') or request.form.get('next', '')
    if next_param == 'checkout':
        return url_for('checkout')
    next_url = session.pop('next_url', None)
    if next_url and next_url.startswith(request.host_url):
        return next_url
    return url_for('cabinet')

def add_stock_movement(product_id, mv_type, qty, ref_id=None, ref_type=None, note='', user_id=None):
    p = q("SELECT stock FROM products WHERE id=?", (product_id,), one=True)
    if not p:
        return
    q("""INSERT INTO stock_movements
        (product_id,type,quantity,balance_after,reference_id,reference_type,note,created_by,created_at)
        VALUES (?,?,?,?,?,?,?,?,?)""",
      (product_id, mv_type, qty, p['stock'], ref_id, ref_type, note, user_id,
       datetime.utcnow().isoformat()), commit=True)

def make_csv_response(rows, headers, filename):
    output = io.StringIO()
    output.write('\ufeff')
    writer = csv.writer(output, dialect='excel', delimiter=';')
    writer.writerow(headers)
    for row in rows:
        writer.writerow(row)
    return Response(
        output.getvalue(),
        mimetype='text/csv; charset=utf-8-sig',
        headers={'Content-Disposition': f'attachment; filename="{filename}"'}
    )

# ─── СТАТИКА / ЗАГРУЗКИ ────────────────────────────────────────────────────────

from flask import send_from_directory

@app.route('/uploads/<path:filename>')
def uploaded_file(filename):
    return send_from_directory(app.config['UPLOAD_FOLDER'], filename)

# ─── ПУБЛИЧНЫЕ СТРАНИЦЫ ────────────────────────────────────────────────────────

@app.route('/')
def index():
    categories = q("SELECT c.*, (SELECT COUNT(*) FROM products WHERE category_id=c.id AND is_active=1) as cnt FROM categories c")
    featured = q("SELECT p.*, c.name as cat_name, c.icon as cat_icon FROM products p JOIN categories c ON p.category_id=c.id WHERE p.is_active=1 LIMIT 8")
    return render_template('index.html', categories=categories, featured=featured)

@app.route('/catalog')
@app.route('/catalog/<slug>')
def catalog(slug=None):
    categories = q("SELECT c.*, (SELECT COUNT(*) FROM products WHERE category_id=c.id AND is_active=1) as cnt FROM categories c")
    current_cat = None
    search = request.args.get('q', '').strip()
    if slug:
        current_cat = q("SELECT * FROM categories WHERE slug=?", (slug,), one=True)
        if not current_cat:
            flash('Категория не найдена.', 'error')
            return redirect(url_for('catalog'))
        products = q("SELECT p.*,c.name as cat_name,c.icon as cat_icon FROM products p JOIN categories c ON p.category_id=c.id WHERE p.is_active=1 AND p.category_id=?" + (" AND p.name LIKE ?" if search else ""),
                     (current_cat['id'], f'%{search}%') if search else (current_cat['id'],))
    else:
        products = q("SELECT p.*,c.name as cat_name,c.icon as cat_icon FROM products p JOIN categories c ON p.category_id=c.id WHERE p.is_active=1" + (" AND p.name LIKE ?" if search else ""),
                     (f'%{search}%',) if search else ())
    return render_template('catalog.html', products=products, categories=categories, current_cat=current_cat, search=search)

@app.route('/product/<int:pid>')
def product(pid):
    p = q("SELECT p.*,c.name as cat_name,c.icon as cat_icon,c.slug as cat_slug FROM products p JOIN categories c ON p.category_id=c.id WHERE p.id=?", (pid,), one=True)
    if not p:
        flash('Товар не найден.', 'error')
        return redirect(url_for('catalog'))
    related = q("SELECT p.*,c.name as cat_name,c.icon as cat_icon FROM products p JOIN categories c ON p.category_id=c.id WHERE p.is_active=1 AND p.category_id=? AND p.id!=? LIMIT 4", (p['category_id'], pid))
    specs = {}
    try:
        if p['specifications']:
            specs = json.loads(p['specifications'])
    except Exception:
        pass
    return render_template('product.html', product=p, related=related, specs=specs)

# ─── АВТОРИЗАЦИЯ ───────────────────────────────────────────────────────────────

@app.route('/login', methods=['GET', 'POST'])
def login():
    if get_current_user():
        return redirect(_get_next_redirect())
    if request.method == 'POST':
        email = request.form.get('email', '').strip()
        password = request.form.get('password', '')
        user = q("SELECT * FROM users WHERE email=?", (email,), one=True)
        if user and check_password_hash(user['password_hash'], password):
            login_user(user['id'])
            return redirect(_get_next_redirect())
        flash('Неверный email или пароль.', 'error')
    return render_template('login.html')

@app.route('/register', methods=['GET', 'POST'])
def register():
    if get_current_user():
        return redirect(_get_next_redirect())
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        email = request.form.get('email', '').strip()
        phone = request.form.get('phone', '').strip()
        password = request.form.get('password', '')
        if q("SELECT id FROM users WHERE email=?", (email,), one=True):
            flash('Этот email уже зарегистрирован.', 'error')
        elif len(password) < 6:
            flash('Пароль должен быть не менее 6 символов.', 'error')
        else:
            uid = q("INSERT INTO users (name,email,phone,password_hash,is_admin,is_manager,created_at) VALUES (?,?,?,?,0,0,?)",
                    (name, email, phone, generate_password_hash(password), datetime.utcnow().isoformat()), commit=True)
            login_user(uid)
            flash('Регистрация успешна! Добро пожаловать.', 'success')
            return redirect(_get_next_redirect())
    return render_template('register.html')

@app.route('/logout')
def logout():
    logout_user()
    return redirect(url_for('index'))

# ─── ЛИЧНЫЙ КАБИНЕТ ────────────────────────────────────────────────────────────

@app.route('/cabinet')
@login_required
def cabinet():
    u = get_current_user()
    orders = q("SELECT * FROM orders WHERE user_id=? ORDER BY created_at DESC", (u['id'],))
    orders_with_items = []
    for o in orders:
        items = q("SELECT oi.*,p.name as pname,p.unit FROM order_items oi JOIN products p ON oi.product_id=p.id WHERE oi.order_id=?", (o['id'],))
        orders_with_items.append({'order': dict(o), 'items': [dict(i) for i in items]})
    return render_template('cabinet.html', orders_data=orders_with_items)

@app.route('/cabinet/profile', methods=['GET', 'POST'])
@login_required
def profile():
    u = get_current_user()
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        phone = request.form.get('phone', '').strip()
        new_pass = request.form.get('new_password', '')
        if new_pass and len(new_pass) < 6:
            flash('Пароль должен быть не менее 6 символов.', 'error')
            return redirect(url_for('profile'))
        if new_pass:
            q("UPDATE users SET name=?,phone=?,password_hash=? WHERE id=?",
              (name, phone, generate_password_hash(new_pass), u['id']), commit=True)
        else:
            q("UPDATE users SET name=?,phone=? WHERE id=?", (name, phone, u['id']), commit=True)
        flash('Профиль обновлён.', 'success')
        return redirect(url_for('profile'))
    return render_template('profile.html', user=u)

@app.route('/cabinet/order/<int:oid>')
@login_required
def order_detail(oid):
    u = get_current_user()
    order = q("SELECT * FROM orders WHERE id=?", (oid,), one=True)
    if not order or (order['user_id'] != u['id'] and not u['is_admin']):
        flash('Нет доступа.', 'error')
        return redirect(url_for('cabinet'))
    items = q("SELECT oi.*,p.name as pname,p.unit,p.id as pid FROM order_items oi JOIN products p ON oi.product_id=p.id WHERE oi.order_id=?", (oid,))
    customer = q("SELECT * FROM users WHERE id=?", (order['user_id'],), one=True)
    return render_template('order_detail.html', order=order, items=items, customer=customer)

# ─── КОРЗИНА ───────────────────────────────────────────────────────────────────

@app.route('/cart')
def cart():
    cart_data = session.get('cart', {})
    items = []
    for pid, item in cart_data.items():
        p = q("SELECT * FROM products WHERE id=?", (int(pid),), one=True)
        if p:
            items.append({'product': dict(p), 'qty': item['qty'], 'subtotal': item['qty'] * item['price']})
    return render_template('cart.html', items=items)

@app.route('/cart/add/<int:pid>', methods=['POST'])
def cart_add(pid):
    p = q("SELECT * FROM products WHERE id=?", (pid,), one=True)
    if not p:
        flash('Товар не найден.', 'error')
        return redirect(request.referrer or url_for('catalog'))
    qty = float(request.form.get('qty', 1))
    cart = session.get('cart', {})
    key = str(pid)
    if key in cart:
        cart[key]['qty'] += qty
    else:
        cart[key] = {'name': p['name'], 'price': p['price'], 'qty': qty, 'unit': p['unit']}
    session['cart'] = cart
    flash(f'«{p["name"]}» добавлен в корзину.', 'success')
    return redirect(request.referrer or url_for('catalog'))

@app.route('/cart/remove/<int:pid>')
def cart_remove(pid):
    cart = session.get('cart', {})
    cart.pop(str(pid), None)
    session['cart'] = cart
    return redirect(url_for('cart'))

@app.route('/cart/checkout', methods=['GET', 'POST'])
@login_required
def checkout():
    cart_data = session.get('cart', {})
    if not cart_data:
        flash('Корзина пуста.', 'error')
        return redirect(url_for('cart'))
    if request.method == 'POST':
        u = get_current_user()
        address = request.form.get('address', '').strip()
        comment = request.form.get('comment', '').strip()
        total = sum(v['qty'] * v['price'] for v in cart_data.values())
        oid = q("INSERT INTO orders (user_id,status,total,address,comment,created_at) VALUES (?,?,?,?,?,?)",
                (u['id'], 'new', total, address, comment, datetime.utcnow().isoformat()), commit=True)
        for pid, item in cart_data.items():
            q("INSERT INTO order_items (order_id,product_id,quantity,price) VALUES (?,?,?,?)",
              (oid, int(pid), item['qty'], item['price']), commit=True)
        session['cart'] = {}
        flash(f'Заказ №{oid} оформлен! Мы свяжемся с вами.', 'success')
        return redirect(url_for('order_detail', oid=oid))
    return render_template('checkout.html', cart_data=cart_data)

# ─── ADMIN: ОСНОВНОЕ ───────────────────────────────────────────────────────────

@app.route('/admin')
@admin_required
def admin():
    stats = {
        'users':            q("SELECT COUNT(*) as c FROM users WHERE is_admin=0", one=True)['c'],
        'products':         q("SELECT COUNT(*) as c FROM products", one=True)['c'],
        'orders':           q("SELECT COUNT(*) as c FROM orders", one=True)['c'],
        'revenue':          q("SELECT COALESCE(SUM(total),0) as s FROM orders WHERE status='completed'", one=True)['s'],
        'new_orders':       q("SELECT COUNT(*) as c FROM orders WHERE status='new'", one=True)['c'],
        'low_stock':        q("SELECT COUNT(*) as c FROM products WHERE stock < 10 AND is_active=1", one=True)['c'],
        'total_stock_value':q("SELECT COALESCE(SUM(price*stock),0) as s FROM products", one=True)['s'],
    }
    recent = q("""SELECT o.*,u.name as uname,u.phone as uphone,
        (SELECT COUNT(*) FROM order_items WHERE order_id=o.id) as item_count
        FROM orders o JOIN users u ON o.user_id=u.id ORDER BY o.created_at DESC LIMIT 5""")
    return render_template('admin/dashboard.html', stats=stats, recent_orders=recent)

@app.route('/admin/products')
@admin_required
def admin_products():
    products = q("SELECT p.*,c.name as cat_name,c.icon as cat_icon FROM products p JOIN categories c ON p.category_id=c.id ORDER BY p.id DESC")
    categories = q("SELECT * FROM categories")
    return render_template('admin/products.html', products=products, categories=categories)

@app.route('/admin/products/add', methods=['GET', 'POST'])
@admin_required
def admin_product_add():
    categories = q("SELECT * FROM categories")
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        desc = request.form.get('description', '').strip()
        price = float(request.form.get('price', 0) or 0)
        unit = request.form.get('unit', 'м³')
        stock = float(request.form.get('stock', 0) or 0)
        cat_id = int(request.form.get('category_id', 1))
        specs = request.form.get('specifications', '{}')
        img = 'default.jpg'
        if 'image' in request.files:
            f = request.files['image']
            if f and f.filename and allowed_file(f.filename):
                fn = secure_filename(f.filename)
                f.save(os.path.join(app.config['UPLOAD_FOLDER'], fn))
                img = fn
        q("INSERT INTO products (name,description,price,unit,stock,image,category_id,is_active,specifications,created_at) VALUES (?,?,?,?,?,?,?,1,?,?)",
          (name, desc, price, unit, stock, img, cat_id, specs, datetime.utcnow().isoformat()), commit=True)
        flash('Товар добавлен.', 'success')
        return redirect(url_for('admin_products'))
    return render_template('admin/product_form.html', product=None, categories=categories)

@app.route('/admin/products/edit/<int:pid>', methods=['GET', 'POST'])
@admin_required
def admin_product_edit(pid):
    p = q("SELECT * FROM products WHERE id=?", (pid,), one=True)
    if not p:
        flash('Товар не найден.', 'error')
        return redirect(url_for('admin_products'))
    categories = q("SELECT * FROM categories")
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        desc = request.form.get('description', '').strip()
        price = float(request.form.get('price', 0) or 0)
        unit = request.form.get('unit', 'м³')
        stock = float(request.form.get('stock', 0) or 0)
        cat_id = int(request.form.get('category_id', 1))
        specs = request.form.get('specifications', '{}')
        is_active = 1 if 'is_active' in request.form else 0
        img = p['image']
        if 'image' in request.files:
            f = request.files['image']
            if f and f.filename and allowed_file(f.filename):
                fn = secure_filename(f.filename)
                f.save(os.path.join(app.config['UPLOAD_FOLDER'], fn))
                img = fn
        q("UPDATE products SET name=?,description=?,price=?,unit=?,stock=?,image=?,category_id=?,is_active=?,specifications=? WHERE id=?",
          (name, desc, price, unit, stock, img, cat_id, is_active, specs, pid), commit=True)
        flash('Товар обновлён.', 'success')
        return redirect(url_for('admin_products'))
    return render_template('admin/product_form.html', product=p, categories=categories)

@app.route('/admin/products/delete/<int:pid>', methods=['POST'])
@admin_required
def admin_product_delete(pid):
    q("DELETE FROM products WHERE id=?", (pid,), commit=True)
    flash('Товар удалён.', 'success')
    return redirect(url_for('admin_products'))

@app.route('/admin/orders')
@admin_required
def admin_orders():
    status = request.args.get('status', '')
    if status:
        orders = q("""SELECT o.*,u.name as uname,u.phone as uphone,
            (SELECT COUNT(*) FROM order_items WHERE order_id=o.id) as item_count
            FROM orders o JOIN users u ON o.user_id=u.id WHERE o.status=? ORDER BY o.created_at DESC""", (status,))
    else:
        orders = q("""SELECT o.*,u.name as uname,u.phone as uphone,
            (SELECT COUNT(*) FROM order_items WHERE order_id=o.id) as item_count
            FROM orders o JOIN users u ON o.user_id=u.id ORDER BY o.created_at DESC""")
    return render_template('admin/orders.html', orders=orders, current_status=status)

@app.route('/admin/orders/<int:oid>/status', methods=['POST'])
@admin_required
def admin_order_status(oid):
    status = request.form.get('status', 'new')
    q("UPDATE orders SET status=? WHERE id=?", (status, oid), commit=True)
    flash('Статус обновлён.', 'success')
    return redirect(url_for('admin_orders'))

@app.route('/admin/users')
@admin_required
def admin_users():
    users = q("SELECT u.*, (SELECT COUNT(*) FROM orders WHERE user_id=u.id) as order_count FROM users u ORDER BY u.created_at DESC")
    return render_template('admin/users.html', users=users)

@app.route('/admin/categories', methods=['GET', 'POST'])
@admin_required
def admin_categories():
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        slug = request.form.get('slug', '').strip()
        icon = request.form.get('icon', '📦')
        if name and slug:
            q("INSERT INTO categories (name,slug,icon) VALUES (?,?,?)", (name, slug, icon), commit=True)
            flash('Категория добавлена.', 'success')
    categories = q("SELECT c.*, (SELECT COUNT(*) FROM products WHERE category_id=c.id) as cnt FROM categories c")
    return render_template('admin/categories.html', categories=categories)

@app.route('/admin/categories/delete/<int:cid>', methods=['POST'])
@admin_required
def admin_category_delete(cid):
    q("DELETE FROM categories WHERE id=?", (cid,), commit=True)
    flash('Категория удалена.', 'success')
    return redirect(url_for('admin_categories'))

# ─── ADMIN: СКЛАД ──────────────────────────────────────────────────────────────

@app.route('/admin/warehouse')
@admin_required
def admin_warehouse():
    products = q("""SELECT p.*,c.name as cat_name,c.icon as cat_icon,
        COALESCE((SELECT SUM(quantity) FROM purchases WHERE product_id=p.id),0) as total_purchased,
        COALESCE((SELECT SUM(oi.quantity) FROM order_items oi
            JOIN orders o ON oi.order_id=o.id
            WHERE oi.product_id=p.id AND o.status IN ('completed','delivering')),0) as total_sold
        FROM products p JOIN categories c ON p.category_id=c.id ORDER BY p.stock ASC""")
    low_stock = [p for p in products if p['stock'] < 10]
    total_value = sum(p['price'] * p['stock'] for p in products)
    return render_template('admin/warehouse.html', products=products, low_stock=low_stock, total_value=total_value)

@app.route('/admin/warehouse/purchase', methods=['GET', 'POST'])
@admin_required
def admin_purchase():
    products = q("SELECT p.*,c.name as cat_name FROM products p JOIN categories c ON p.category_id=c.id ORDER BY p.name")
    if request.method == 'POST':
        pid = int(request.form.get('product_id'))
        qty = float(request.form.get('quantity', 0))
        cost = float(request.form.get('cost_per_unit', 0))
        supplier = request.form.get('supplier', '').strip()
        invoice = request.form.get('invoice_number', '').strip()
        note = request.form.get('note', '').strip()
        u = get_current_user()
        q("INSERT INTO purchases (product_id,quantity,cost_per_unit,total_cost,supplier,invoice_number,created_by,created_at,note) VALUES (?,?,?,?,?,?,?,?,?)",
          (pid, qty, cost, qty * cost, supplier, invoice, u['id'], datetime.utcnow().isoformat(), note), commit=True)
        q("UPDATE products SET stock = stock + ? WHERE id=?", (qty, pid), commit=True)
        add_stock_movement(pid, 'purchase', qty, ref_type='purchase', note=f'Закупка: {supplier}', user_id=u['id'])
        flash(f'Поступление оформлено. Добавлено {qty} ед.', 'success')
        return redirect(url_for('admin_warehouse'))
    return render_template('admin/purchase_form.html', products=products)

@app.route('/admin/warehouse/adjust', methods=['POST'])
@admin_required
def admin_stock_adjust():
    pid = int(request.form.get('product_id'))
    new_stock = float(request.form.get('new_stock', 0))
    note = request.form.get('note', 'Ручная корректировка').strip()
    p = q("SELECT stock FROM products WHERE id=?", (pid,), one=True)
    old = p['stock'] if p else 0
    q("UPDATE products SET stock=? WHERE id=?", (new_stock, pid), commit=True)
    add_stock_movement(pid, 'adjustment', new_stock - old, note=note, user_id=get_current_user()['id'])
    flash(f'Остаток скорректирован: {old} → {new_stock}', 'success')
    return redirect(url_for('admin_warehouse'))

@app.route('/admin/warehouse/movements')
@admin_required
def admin_stock_movements():
    pid = request.args.get('product_id', '')
    if pid:
        movements = q("""SELECT sm.*,p.name as pname,u.name as uname
            FROM stock_movements sm JOIN products p ON sm.product_id=p.id
            LEFT JOIN users u ON sm.created_by=u.id
            WHERE sm.product_id=? ORDER BY sm.created_at DESC LIMIT 200""", (pid,))
    else:
        movements = q("""SELECT sm.*,p.name as pname,u.name as uname
            FROM stock_movements sm JOIN products p ON sm.product_id=p.id
            LEFT JOIN users u ON sm.created_by=u.id
            ORDER BY sm.created_at DESC LIMIT 200""")
    products = q("SELECT id,name FROM products ORDER BY name")
    return render_template('admin/stock_movements.html', movements=movements, products=products, selected_pid=pid)

@app.route('/admin/purchases')
@admin_required
def admin_purchases_list():
    purchases = q("""SELECT pu.*,p.name as pname,p.unit,u.name as uname
        FROM purchases pu JOIN products p ON pu.product_id=p.id
        LEFT JOIN users u ON pu.created_by=u.id ORDER BY pu.created_at DESC""")
    total = sum(p['total_cost'] for p in purchases)
    return render_template('admin/purchases_list.html', purchases=purchases, total=total)

# ─── ADMIN: ЗАЯВКИ ─────────────────────────────────────────────────────────────

@app.route('/admin/requests')
@manager_required
def admin_requests():
    u = get_current_user()
    status = request.args.get('status', '')
    manager_filter = request.args.get('manager', '')
    sql = """SELECT o.*,u.name as uname,u.email as uemail,u.phone as uphone,
        (SELECT COUNT(*) FROM order_items WHERE order_id=o.id) as item_count,
        (SELECT name FROM users WHERE id=o.manager_id) as mname
        FROM orders o JOIN users u ON o.user_id=u.id WHERE 1=1"""
    args = []
    if status:
        sql += " AND o.status=?"
        args.append(status)
    if manager_filter == 'mine':
        sql += " AND o.manager_id=?"
        args.append(u['id'])
    elif manager_filter == 'unassigned':
        sql += " AND o.manager_id IS NULL"
    sql += " ORDER BY o.created_at DESC"
    orders = q(sql, args)
    managers = q("SELECT id,name FROM users WHERE is_admin=1 OR is_manager=1")
    return render_template('admin/requests.html', orders=orders, current_status=status,
                           manager_filter=manager_filter, managers=managers)

@app.route('/admin/requests/<int:oid>', methods=['GET', 'POST'])
@manager_required
def admin_request_detail(oid):
    u = get_current_user()
    order = q("""SELECT o.*,u.name as uname,u.email as uemail,u.phone as uphone
        FROM orders o JOIN users u ON o.user_id=u.id WHERE o.id=?""", (oid,), one=True)
    if not order:
        flash('Заявка не найдена', 'error')
        return redirect(url_for('admin_requests'))
    items = q("""SELECT oi.*,p.name as pname,p.unit,p.price as cur_price
        FROM order_items oi JOIN products p ON oi.product_id=p.id WHERE oi.order_id=?""", (oid,))
    managers = q("SELECT id,name FROM users WHERE is_admin=1 OR is_manager=1")
    if request.method == 'POST':
        action = request.form.get('action')
        if action == 'assign':
            mid = request.form.get('manager_id') or u['id']
            q("UPDATE orders SET manager_id=?,updated_at=? WHERE id=?",
              (mid, datetime.utcnow().isoformat(), oid), commit=True)
            flash('Менеджер назначен.', 'success')
        elif action == 'note':
            q("UPDATE orders SET manager_note=?,updated_at=? WHERE id=?",
              (request.form.get('manager_note', ''), datetime.utcnow().isoformat(), oid), commit=True)
            flash('Примечание сохранено.', 'success')
        elif action == 'status':
            new_status = request.form.get('status')
            discount = float(request.form.get('discount', 0) or 0)
            if new_status == 'completed' and order['status'] != 'completed':
                for item in items:
                    q("UPDATE products SET stock = MAX(0, stock - ?) WHERE id=?",
                      (item['quantity'], item['product_id']), commit=True)
                    add_stock_movement(item['product_id'], 'sale', -item['quantity'],
                        ref_id=oid, ref_type='order',
                        note=f'Продажа по заказу #{oid}', user_id=u['id'])
            q("UPDATE orders SET status=?,discount=?,updated_at=? WHERE id=?",
              (new_status, discount, datetime.utcnow().isoformat(), oid), commit=True)
            flash('Статус обновлён.', 'success')
        return redirect(url_for('admin_request_detail', oid=oid))
    order = q("""SELECT o.*,u.name as uname,u.email as uemail,u.phone as uphone
        FROM orders o JOIN users u ON o.user_id=u.id WHERE o.id=?""", (oid,), one=True)
    return render_template('admin/request_detail.html', order=order, items=items, managers=managers)

# ─── ADMIN: РАСХОДЫ ────────────────────────────────────────────────────────────

@app.route('/admin/expenses', methods=['GET', 'POST'])
@admin_required
def admin_expenses():
    if request.method == 'POST':
        u = get_current_user()
        q("INSERT INTO expenses (category,amount,description,period_year,period_month,created_by,created_at) VALUES (?,?,?,?,?,?,?)",
          (request.form.get('category', ''),
           float(request.form.get('amount', 0) or 0),
           request.form.get('description', ''),
           int(request.form.get('period_year', date.today().year)),
           int(request.form.get('period_month', date.today().month)),
           u['id'], datetime.utcnow().isoformat()), commit=True)
        flash('Расход добавлен.', 'success')
        return redirect(url_for('admin_expenses'))
    year_filter = request.args.get('year', str(date.today().year))
    expenses = q("SELECT * FROM expenses WHERE period_year=? ORDER BY period_month DESC,created_at DESC", (year_filter,))
    by_cat = {}
    for e in expenses:
        by_cat.setdefault(e['category'], 0)
        by_cat[e['category']] += e['amount']
    years = q("SELECT DISTINCT period_year FROM expenses ORDER BY period_year DESC")
    return render_template('admin/expenses.html', expenses=expenses, by_cat=by_cat,
                           years=[y['period_year'] for y in years], year_filter=year_filter)

# ─── ADMIN: АНАЛИТИКА ──────────────────────────────────────────────────────────

@app.route('/admin/analytics')
@admin_required
def admin_analytics():
    period = request.args.get('period', '30')
    days = int(period)
    since = (datetime.utcnow() - timedelta(days=days)).isoformat()
    revenue_daily = q("""SELECT DATE(created_at) as day, SUM(total) as rev, COUNT(*) as cnt
        FROM orders WHERE created_at >= ? AND status NOT IN ('cancelled')
        GROUP BY DATE(created_at) ORDER BY day""", (since,))
    top_products = q("""SELECT p.name,p.unit,SUM(oi.quantity) as qty_sold,SUM(oi.quantity*oi.price) as revenue
        FROM order_items oi JOIN orders o ON oi.order_id=o.id JOIN products p ON oi.product_id=p.id
        WHERE o.created_at >= ? AND o.status NOT IN ('cancelled')
        GROUP BY p.id ORDER BY revenue DESC LIMIT 10""", (since,))
    by_category = q("""SELECT c.name,c.icon,SUM(oi.quantity*oi.price) as revenue,SUM(oi.quantity) as qty
        FROM order_items oi JOIN orders o ON oi.order_id=o.id
        JOIN products p ON oi.product_id=p.id JOIN categories c ON p.category_id=c.id
        WHERE o.created_at >= ? AND o.status NOT IN ('cancelled')
        GROUP BY c.id ORDER BY revenue DESC""", (since,))
    summary = q("""SELECT COUNT(*) as total_orders,
        SUM(CASE WHEN status='completed' THEN 1 ELSE 0 END) as completed,
        SUM(CASE WHEN status='cancelled' THEN 1 ELSE 0 END) as cancelled,
        SUM(CASE WHEN status NOT IN ('cancelled') THEN total ELSE 0 END) as gross_revenue,
        SUM(CASE WHEN status='completed' THEN total ELSE 0 END) as net_revenue,
        AVG(CASE WHEN status NOT IN ('cancelled') THEN total END) as avg_order
        FROM orders WHERE created_at >= ?""", (since,), one=True)
    total_expenses = q("SELECT COALESCE(SUM(amount),0) as s FROM expenses WHERE period_year=?",
                       (datetime.utcnow().year,), one=True)['s']
    total_purchases = q("SELECT COALESCE(SUM(total_cost),0) as s FROM purchases WHERE created_at >= ?",
                        (since,), one=True)['s']
    return render_template('admin/analytics.html',
        summary=summary, top_products=top_products, by_category=by_category,
        period=period, total_expenses=total_expenses, total_purchases=total_purchases,
        chart_days=json.dumps([r['day'] for r in revenue_daily], ensure_ascii=False),
        chart_rev=json.dumps([round(r['rev'], 2) for r in revenue_daily]),
        chart_cnt=json.dumps([r['cnt'] for r in revenue_daily]),
        cat_names=json.dumps([r['name'] for r in by_category], ensure_ascii=False),
        cat_revs=json.dumps([round(r['revenue'], 2) for r in by_category]))

# ─── ADMIN: ЭКСПОРТ CSV ────────────────────────────────────────────────────────

@app.route('/admin/export/orders')
@admin_required
def export_orders():
    period = request.args.get('period', '30')
    since = (datetime.utcnow() - timedelta(days=int(period))).isoformat()
    orders = q("""SELECT o.id,u.name,u.phone,u.email,o.status,o.total,o.discount,o.address,o.created_at,
        (SELECT name FROM users WHERE id=o.manager_id) as manager
        FROM orders o JOIN users u ON o.user_id=u.id WHERE o.created_at >= ? ORDER BY o.created_at DESC""", (since,))
    return make_csv_response(
        [[o['id'],o['name'],o['phone'],o['email'],o['status'],o['total'],
          o['discount'] or 0,o['address'],
          o['created_at'][:16] if o['created_at'] else '',o['manager'] or ''] for o in orders],
        ['№','Клиент','Телефон','Email','Статус','Сумма','Скидка','Адрес','Дата','Менеджер'],
        f'orders_{period}days.csv')

@app.route('/admin/export/products')
@admin_required
def export_products():
    products = q("""SELECT p.id,p.name,c.name as cat,p.price,p.unit,p.stock,p.stock*p.price as value,
        COALESCE((SELECT SUM(quantity) FROM purchases WHERE product_id=p.id),0) as purchased,
        COALESCE((SELECT SUM(oi.quantity) FROM order_items oi JOIN orders o ON oi.order_id=o.id
            WHERE oi.product_id=p.id AND o.status='completed'),0) as sold
        FROM products p JOIN categories c ON p.category_id=c.id ORDER BY p.name""")
    return make_csv_response(
        [[p['id'],p['name'],p['cat'],p['price'],p['unit'],p['stock'],
          round(p['value'],2),p['purchased'],p['sold']] for p in products],
        ['ID','Товар','Категория','Цена','Ед.','Остаток','Стоимость остатка','Закуплено','Продано'],
        'warehouse_balances.csv')

@app.route('/admin/export/purchases')
@admin_required
def export_purchases():
    purch = q("""SELECT pu.id,p.name,pu.quantity,p.unit,pu.cost_per_unit,pu.total_cost,
        pu.supplier,pu.invoice_number,u.name as uname,pu.created_at,pu.note
        FROM purchases pu JOIN products p ON pu.product_id=p.id
        LEFT JOIN users u ON pu.created_by=u.id ORDER BY pu.created_at DESC""")
    return make_csv_response(
        [[p['id'],p['name'],p['quantity'],p['unit'],p['cost_per_unit'],p['total_cost'],
          p['supplier'],p['invoice_number'],p['uname'],
          p['created_at'][:16] if p['created_at'] else '',p['note']] for p in purch],
        ['ID','Товар','Кол-во','Ед.','Цена закупки','Итого','Поставщик','Накладная','Оформил','Дата','Примечание'],
        'purchases.csv')

@app.route('/admin/export/analytics')
@admin_required
def export_analytics():
    period = request.args.get('period', '30')
    since = (datetime.utcnow() - timedelta(days=int(period))).isoformat()
    top = q("""SELECT p.name,p.unit,SUM(oi.quantity) as qty,SUM(oi.quantity*oi.price) as rev
        FROM order_items oi JOIN orders o ON oi.order_id=o.id JOIN products p ON oi.product_id=p.id
        WHERE o.created_at >= ? AND o.status NOT IN ('cancelled')
        GROUP BY p.id ORDER BY rev DESC""", (since,))
    return make_csv_response(
        [[t['name'],t['unit'],round(t['qty'],2),round(t['rev'],2)] for t in top],
        ['Товар','Ед.','Продано (кол-во)','Выручка (руб)'],
        f'analytics_{period}days.csv')

@app.route('/admin/export/expenses')
@admin_required
def export_expenses():
    year = request.args.get('year', str(date.today().year))
    exps = q("SELECT * FROM expenses WHERE period_year=? ORDER BY period_month,created_at", (year,))
    return make_csv_response(
        [[e['id'],e['category'],e['amount'],e['description'],e['period_year'],e['period_month'],
          e['created_at'][:16] if e['created_at'] else ''] for e in exps],
        ['ID','Категория','Сумма','Описание','Год','Месяц','Дата'],
        f'expenses_{year}.csv')

# ─── AI ЧАТ ────────────────────────────────────────────────────────────────────

@app.route('/api/chat', methods=['POST'])
def api_chat():
    data = request.get_json()
    messages = data.get('messages', [])
    user_msg = data.get('message', '')
    products = q("SELECT p.name,p.price,p.unit,p.stock FROM products p WHERE p.is_active=1 LIMIT 30")
    product_list = '\n'.join([f'- {p["name"]}: {p["price"]} руб/{p["unit"]}, остаток: {p["stock"]} {p["unit"]}' for p in products])
    system_prompt = f"""Ты — консультант магазина «Крым Лес» в Симферополе. Помогаешь выбрать и рассчитать стройматериалы.
Товары: {product_list}
Расчёт: пол = площадь/0.9; стены = периметр×высоту/0.85; кровля = площадь×1.15.
Отвечай кратко, по делу, на русском. Контакты: +7(978)722-20-87, ул.Данилова,55."""
    if not ANTHROPIC_API_KEY:
        return jsonify({'response': 'AI недоступен. Позвоните: +7 (978) 722-20-87'})
    try:
        resp = req_lib.post('https://api.anthropic.com/v1/messages',
            headers={'x-api-key': ANTHROPIC_API_KEY, 'anthropic-version': '2023-06-01', 'content-type': 'application/json'},
            json={'model': 'claude-sonnet-4-20250514', 'max_tokens': 1000, 'system': system_prompt,
                  'messages': messages[-10:] + [{'role': 'user', 'content': user_msg}]}, timeout=30)
        resp.raise_for_status()
        return jsonify({'response': resp.json()['content'][0]['text']})
    except Exception:
        return jsonify({'response': 'Ошибка связи с AI. Позвоните: +7 (978) 722-20-87'})

# ─── ИНИЦИАЛИЗАЦИЯ БД ──────────────────────────────────────────────────────────

def init_db():
    conn = get_db()
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL, email TEXT UNIQUE NOT NULL, phone TEXT,
        password_hash TEXT NOT NULL, is_admin INTEGER DEFAULT 0,
        is_manager INTEGER DEFAULT 0, created_at TEXT
    );
    CREATE TABLE IF NOT EXISTS categories (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL, slug TEXT UNIQUE NOT NULL, icon TEXT DEFAULT '🪵'
    );
    CREATE TABLE IF NOT EXISTS products (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        name TEXT NOT NULL, description TEXT, price REAL NOT NULL,
        unit TEXT DEFAULT 'м³', stock REAL DEFAULT 0, image TEXT DEFAULT 'default.jpg',
        category_id INTEGER NOT NULL, is_active INTEGER DEFAULT 1,
        specifications TEXT, created_at TEXT,
        FOREIGN KEY(category_id) REFERENCES categories(id)
    );
    CREATE TABLE IF NOT EXISTS orders (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL, status TEXT DEFAULT 'new',
        total REAL DEFAULT 0, address TEXT, comment TEXT,
        manager_id INTEGER, manager_note TEXT, discount REAL DEFAULT 0,
        created_at TEXT, updated_at TEXT,
        FOREIGN KEY(user_id) REFERENCES users(id)
    );
    CREATE TABLE IF NOT EXISTS order_items (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        order_id INTEGER NOT NULL, product_id INTEGER NOT NULL,
        quantity REAL NOT NULL, price REAL NOT NULL,
        FOREIGN KEY(order_id) REFERENCES orders(id),
        FOREIGN KEY(product_id) REFERENCES products(id)
    );
    CREATE TABLE IF NOT EXISTS purchases (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        product_id INTEGER NOT NULL, quantity REAL NOT NULL,
        cost_per_unit REAL NOT NULL, total_cost REAL NOT NULL,
        supplier TEXT, invoice_number TEXT, created_by INTEGER,
        created_at TEXT, note TEXT,
        FOREIGN KEY(product_id) REFERENCES products(id)
    );
    CREATE TABLE IF NOT EXISTS stock_movements (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        product_id INTEGER NOT NULL, type TEXT NOT NULL,
        quantity REAL NOT NULL, balance_after REAL NOT NULL,
        reference_id INTEGER, reference_type TEXT,
        note TEXT, created_by INTEGER, created_at TEXT,
        FOREIGN KEY(product_id) REFERENCES products(id)
    );
    CREATE TABLE IF NOT EXISTS expenses (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        category TEXT NOT NULL, amount REAL NOT NULL,
        description TEXT, period_year INTEGER, period_month INTEGER,
        created_by INTEGER, created_at TEXT
    );
    """)
    conn.commit()

    # Добавить колонки если их нет (для обновления существующей БД)
    for col_sql in [
        "ALTER TABLE users ADD COLUMN is_manager INTEGER DEFAULT 0",
        "ALTER TABLE orders ADD COLUMN manager_id INTEGER",
        "ALTER TABLE orders ADD COLUMN manager_note TEXT",
        "ALTER TABLE orders ADD COLUMN discount REAL DEFAULT 0",
        "ALTER TABLE orders ADD COLUMN updated_at TEXT",
    ]:
        try:
            conn.execute(col_sql)
            conn.commit()
        except Exception:
            pass  # колонка уже существует

    if not conn.execute("SELECT id FROM categories LIMIT 1").fetchone():
        cats = [
            ('Вагонка','vagonka','🪵'),('Брус','brus','🏗️'),('Доска обрезная','doska','📦'),
            ('Блок хаус','blok-haus','🏠'),('Базальтовая вата','vata','🧱'),
            ('OSB плиты','osb','🟫'),('Фальш-брус','falsh-brus','🔲'),('Сухие смеси','smesi','🪣'),
        ]
        conn.executemany("INSERT INTO categories (name,slug,icon) VALUES (?,?,?)", cats)
        conn.commit()
        c = {r[0]: r[1] for r in conn.execute("SELECT slug,id FROM categories").fetchall()}
        products = [
            ('Вагонка сосна 96x14мм сорт А','Камерная сушка, сорт А.',8500,'м³',45,'default.jpg',c['vagonka'],1,'{"Ширина":"96 мм","Толщина":"14 мм"}'),
            ('Вагонка сосна 96x14мм сорт В','Сорт В, отличное соотношение цены.',6800,'м³',80,'default.jpg',c['vagonka'],1,'{}'),
            ('Брус 100x100мм','Строительный брус, камерная сушка.',9200,'м³',30,'default.jpg',c['brus'],1,'{"Сечение":"100×100 мм"}'),
            ('Брус 150x150мм','Брус для домов и бань.',10500,'м³',20,'default.jpg',c['brus'],1,'{}'),
            ('Доска обрезная 25x150мм','Хвойных пород, естественная влажность.',7500,'м³',100,'default.jpg',c['doska'],1,'{}'),
            ('Доска обрезная 50x150мм','Сосна/ель.',7800,'м³',75,'default.jpg',c['doska'],1,'{}'),
            ('Блок хаус 96x22мм сосна','Имитация бревна.',11000,'м³',25,'default.jpg',c['blok-haus'],1,'{}'),
            ('Базальтовая вата 50мм Rockwool','Плотность 50 кг/м³.',3200,'м³',200,'default.jpg',c['vata'],1,'{"Толщина":"50 мм"}'),
            ('OSB-3 плита 9мм 2440x1220','Влагостойкая.',1850,'шт',500,'default.jpg',c['osb'],1,'{}'),
            ('OSB-3 плита 12мм 2440x1220','Повышенная жёсткость.',2350,'шт',300,'default.jpg',c['osb'],1,'{}'),
            ('Фальш-брус 140x22мм','Для фасадов и интерьеров.',9800,'м³',35,'default.jpg',c['falsh-brus'],1,'{}'),
            ('Смесь цементная М200','Мешок 50кг.',380,'мешок',1000,'default.jpg',c['smesi'],1,'{"Вес":"50 кг"}'),
        ]
        conn.executemany(
            "INSERT INTO products (name,description,price,unit,stock,image,category_id,is_active,specifications,created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            [(p[0],p[1],p[2],p[3],p[4],p[5],p[6],p[7],p[8],datetime.utcnow().isoformat()) for p in products])
        conn.commit()

    if not conn.execute("SELECT id FROM users WHERE is_admin=1 LIMIT 1").fetchone():
        conn.execute("INSERT INTO users (name,email,password_hash,is_admin,is_manager,created_at) VALUES (?,?,?,1,1,?)",
                     ('Администратор','admin@crimea-les.ru',generate_password_hash('admin123'),datetime.utcnow().isoformat()))
        conn.commit()
        print('✅ Создан admin: admin@crimea-les.ru / admin123')
    conn.close()

if __name__ == '__main__':
    init_db()
    print("🪵 Крым Лес запущен: http://localhost:5000")
    print("🔑 Admin: admin@crimea-les.ru / admin123")
    app.run(debug=True, port=5000)
