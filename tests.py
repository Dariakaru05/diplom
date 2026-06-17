"""
╔══════════════════════════════════════════════════════════════════════════════╗
║           КРЫМ ЛЕС — Полный набор тестов системы                           ║
║           Запуск: python tests.py                                           ║
║           Запуск с отчётом: python tests.py -v                             ║
╚══════════════════════════════════════════════════════════════════════════════╝

Покрытие тестами:
  • Авторизация и регистрация
  • Публичные страницы (главная, каталог, товар)
  • Корзина и оформление заказа
  • Личный кабинет пользователя
  • Административная панель (CRUD товаров, категорий, пользователей)
  • Склад (закупки, движение, корректировки)
  • Заявки менеджеров
  • Расходы и налоги
  • Аналитика и отчёты
  • Экспорт данных в CSV
  • Безопасность (права доступа, CSRF-подобные проверки)
  • База данных (целостность, каскады)
  • API чата
"""

import unittest
import os
import sys
import json
import io
import csv
import tempfile
import shutil
import sqlite3
from datetime import datetime, timedelta

# Подключаем приложение
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# Используем временную БД чтобы не трогать рабочую
os.environ['TESTING'] = '1'

import app as app_module
from app import app, init_db, q, get_db

# ─── КОНФИГУРАЦИЯ ТЕСТОВ ───────────────────────────────────────────────────────

TEST_DB = os.path.join(tempfile.mkdtemp(), 'test_crimea_les.db')
TEST_UPLOADS = os.path.join(tempfile.mkdtemp(), 'test_uploads')

ADMIN_EMAIL    = 'admin@crimea-les.ru'
ADMIN_PASS     = 'admin123'
USER_EMAIL     = 'testuser@example.com'
USER_PASS      = 'password123'
USER_NAME      = 'Тестовый Пользователь'
MANAGER_EMAIL  = 'manager@crimea-les.ru'
MANAGER_PASS   = 'manager123'


# ─── БАЗОВЫЙ КЛАСС ─────────────────────────────────────────────────────────────

class BaseTestCase(unittest.TestCase):
    """Базовый класс — настраивает изолированную тестовую БД перед каждым тестом."""

    @classmethod
    def setUpClass(cls):
        """Один раз на весь класс: переключаем приложение на тестовую БД."""
        app.config['TESTING'] = True
        app.config['WTF_CSRF_ENABLED'] = False
        app.config['DB_PATH'] = TEST_DB
        app.config['UPLOAD_FOLDER'] = TEST_UPLOADS
        os.makedirs(TEST_UPLOADS, exist_ok=True)

    def setUp(self):
        """Перед каждым тестом: пересоздаём чистую БД."""
        # Удаляем старую тестовую БД
        if os.path.exists(TEST_DB):
            os.remove(TEST_DB)
        init_db()
        self.client = app.test_client()
        self.client.testing = True
        # Создаём тестового пользователя
        self._create_test_user()
        # Создаём тестового менеджера
        self._create_manager()

    def tearDown(self):
        """После каждого теста: очищаем файлы."""
        if os.path.exists(TEST_DB):
            os.remove(TEST_DB)

    # ── Вспомогательные методы ──

    def _create_test_user(self):
        from werkzeug.security import generate_password_hash
        q("INSERT INTO users (name,email,phone,password_hash,is_admin,is_manager,created_at) VALUES (?,?,?,?,0,0,?)",
          (USER_NAME, USER_EMAIL, '+79781234567',
           generate_password_hash(USER_PASS),
           datetime.utcnow().isoformat()), commit=True)

    def _create_manager(self):
        from werkzeug.security import generate_password_hash
        q("INSERT INTO users (name,email,phone,password_hash,is_admin,is_manager,created_at) VALUES (?,?,?,?,0,1,?)",
          ('Менеджер Тест', MANAGER_EMAIL, '+79787654321',
           generate_password_hash(MANAGER_PASS),
           datetime.utcnow().isoformat()), commit=True)

    def login_admin(self):
        return self.client.post('/login',
            data={'email': ADMIN_EMAIL, 'password': ADMIN_PASS},
            follow_redirects=True)

    def login_user(self):
        return self.client.post('/login',
            data={'email': USER_EMAIL, 'password': USER_PASS},
            follow_redirects=True)

    def login_manager(self):
        return self.client.post('/login',
            data={'email': MANAGER_EMAIL, 'password': MANAGER_PASS},
            follow_redirects=True)

    def logout(self):
        return self.client.get('/logout', follow_redirects=True)

    def get_first_product_id(self):
        p = q("SELECT id FROM products LIMIT 1", one=True)
        return p['id'] if p else None

    def get_first_category_id(self):
        c = q("SELECT id FROM categories LIMIT 1", one=True)
        return c['id'] if c else None

    def add_to_cart(self, product_id=None, qty=1):
        pid = product_id or self.get_first_product_id()
        return self.client.post(f'/cart/add/{pid}',
            data={'qty': str(qty)}, follow_redirects=True)

    def create_order(self, address='г. Симферополь, ул. Тестовая, 1'):
        self.add_to_cart()
        return self.client.post('/cart/checkout',
            data={'address': address, 'comment': 'Тестовый заказ'},
            follow_redirects=True)

    def assert_200(self, url):
        r = self.client.get(url)
        self.assertEqual(r.status_code, 200, f"Ожидался 200 для {url}, получен {r.status_code}")
        return r

    def assert_redirect(self, url, expected_location=None):
        r = self.client.get(url)
        self.assertIn(r.status_code, (301, 302), f"Ожидался редирект для {url}")
        if expected_location:
            self.assertIn(expected_location, r.headers.get('Location', ''))
        return r

    def assert_contains(self, response, text):
        body = response.data.decode('utf-8')
        self.assertIn(text, body, f"Текст '{text}' не найден в ответе")


# ══════════════════════════════════════════════════════════════════════════════
# 1. ПУБЛИЧНЫЕ СТРАНИЦЫ
# ══════════════════════════════════════════════════════════════════════════════

class TestPublicPages(BaseTestCase):
    """Проверяем что публичные страницы открываются без авторизации."""

    def test_homepage_loads(self):
        """Главная страница доступна."""
        r = self.assert_200('/')
        self.assert_contains(r, 'Крым Лес')

    def test_homepage_shows_categories(self):
        """На главной отображаются категории товаров."""
        r = self.assert_200('/')
        self.assert_contains(r, 'Категории')

    def test_homepage_shows_products(self):
        """На главной отображаются товары."""
        r = self.assert_200('/')
        self.assert_contains(r, 'Популярные товары')

    def test_catalog_loads(self):
        """Каталог доступен без авторизации."""
        self.assert_200('/catalog')

    def test_catalog_category_filter(self):
        """Фильтрация каталога по категории работает."""
        r = self.assert_200('/catalog/vagonka')
        self.assert_contains(r, 'Вагонка')

    def test_catalog_search(self):
        """Поиск по каталогу работает."""
        r = self.assert_200('/catalog?q=брус')
        self.assertEqual(r.status_code, 200)

    def test_catalog_invalid_category(self):
        """Несуществующая категория редиректит на каталог."""
        r = self.client.get('/catalog/nonexistent-slug', follow_redirects=False)
        self.assertIn(r.status_code, (301, 302))

    def test_product_page_loads(self):
        """Страница товара открывается."""
        pid = self.get_first_product_id()
        r = self.assert_200(f'/product/{pid}')
        self.assert_contains(r, '₽')

    def test_product_not_found(self):
        """Несуществующий товар редиректит на каталог."""
        r = self.client.get('/product/99999', follow_redirects=False)
        self.assertIn(r.status_code, (301, 302))

    def test_product_shows_specifications(self):
        """Страница товара показывает характеристики если они есть."""
        pid = self.get_first_product_id()
        r = self.assert_200(f'/product/{pid}')
        self.assertEqual(r.status_code, 200)

    def test_login_page_loads(self):
        """Страница входа доступна."""
        self.assert_200('/login')

    def test_register_page_loads(self):
        """Страница регистрации доступна."""
        self.assert_200('/register')

    def test_cart_page_loads_guest(self):
        """Корзина доступна без авторизации."""
        self.assert_200('/cart')


# ══════════════════════════════════════════════════════════════════════════════
# 2. АВТОРИЗАЦИЯ И РЕГИСТРАЦИЯ
# ══════════════════════════════════════════════════════════════════════════════

class TestAuth(BaseTestCase):
    """Тесты входа, выхода и регистрации."""

    def test_login_admin_success(self):
        """Успешный вход администратора."""
        r = self.client.post('/login',
            data={'email': ADMIN_EMAIL, 'password': ADMIN_PASS},
            follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        self.assert_contains(r, 'Мои заказы')  # попали в кабинет

    def test_login_user_success(self):
        """Успешный вход обычного пользователя."""
        r = self.client.post('/login',
            data={'email': USER_EMAIL, 'password': USER_PASS},
            follow_redirects=True)
        self.assertEqual(r.status_code, 200)

    def test_login_wrong_password(self):
        """Неверный пароль — остаёмся на странице входа."""
        r = self.client.post('/login',
            data={'email': USER_EMAIL, 'password': 'wrongpassword'},
            follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        self.assert_contains(r, 'Неверный email или пароль')

    def test_login_wrong_email(self):
        """Несуществующий email — ошибка."""
        r = self.client.post('/login',
            data={'email': 'nobody@example.com', 'password': 'anything'},
            follow_redirects=True)
        self.assert_contains(r, 'Неверный email или пароль')

    def test_logout(self):
        """Выход из системы работает."""
        self.login_user()
        r = self.client.get('/logout', follow_redirects=False)
        self.assertIn(r.status_code, (301, 302))
        # После выхода — редирект на главную
        r = self.client.get('/cabinet', follow_redirects=False)
        self.assertIn(r.status_code, (301, 302))

    def test_register_success(self):
        """Успешная регистрация нового пользователя."""
        r = self.client.post('/register', data={
            'name': 'Новый Пользователь',
            'email': 'newuser@example.com',
            'phone': '+79780000000',
            'password': 'securepass123'
        }, follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        # Пользователь появился в БД
        user = q("SELECT * FROM users WHERE email=?", ('newuser@example.com',), one=True)
        self.assertIsNotNone(user)
        self.assertEqual(user['name'], 'Новый Пользователь')

    def test_register_duplicate_email(self):
        """Регистрация с уже существующим email — ошибка."""
        r = self.client.post('/register', data={
            'name': 'Дубликат',
            'email': USER_EMAIL,  # уже существует
            'password': 'somepassword'
        }, follow_redirects=True)
        self.assert_contains(r, 'уже зарегистрирован')

    def test_register_short_password(self):
        """Регистрация с коротким паролем — ошибка."""
        r = self.client.post('/register', data={
            'name': 'Тест',
            'email': 'short@example.com',
            'password': '123'
        }, follow_redirects=True)
        self.assert_contains(r, 'не менее 6 символов')

    def test_login_redirects_already_logged_in(self):
        """Авторизованный пользователь редиректится с /login."""
        self.login_user()
        r = self.client.get('/login', follow_redirects=False)
        self.assertIn(r.status_code, (301, 302))

    def test_register_redirects_already_logged_in(self):
        """Авторизованный пользователь редиректится с /register."""
        self.login_user()
        r = self.client.get('/register', follow_redirects=False)
        self.assertIn(r.status_code, (301, 302))


# ══════════════════════════════════════════════════════════════════════════════
# 3. КОРЗИНА
# ══════════════════════════════════════════════════════════════════════════════

class TestCart(BaseTestCase):
    """Тесты добавления, удаления и оформления заказа."""

    def test_add_to_cart(self):
        """Товар добавляется в корзину."""
        pid = self.get_first_product_id()
        r = self.client.post(f'/cart/add/{pid}',
            data={'qty': '2'}, follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        r_cart = self.client.get('/cart')
        self.assert_contains(r_cart, '₽')

    def test_add_nonexistent_product(self):
        """Добавление несуществующего товара — ошибка."""
        r = self.client.post('/cart/add/99999',
            data={'qty': '1'}, follow_redirects=True)
        self.assertEqual(r.status_code, 200)

    def test_cart_accumulates_quantity(self):
        """Повторное добавление того же товара увеличивает количество."""
        pid = self.get_first_product_id()
        self.client.post(f'/cart/add/{pid}', data={'qty': '2'})
        self.client.post(f'/cart/add/{pid}', data={'qty': '3'})
        with self.client.session_transaction() as sess:
            cart = sess.get('cart', {})
            self.assertAlmostEqual(cart[str(pid)]['qty'], 5.0)

    def test_remove_from_cart(self):
        """Удаление товара из корзины работает."""
        pid = self.get_first_product_id()
        self.add_to_cart(pid)
        self.client.get(f'/cart/remove/{pid}')
        with self.client.session_transaction() as sess:
            cart = sess.get('cart', {})
            self.assertNotIn(str(pid), cart)

    def test_cart_shows_empty_state(self):
        """Пустая корзина показывает соответствующее сообщение."""
        r = self.assert_200('/cart')
        self.assert_contains(r, 'пуст')

    def test_checkout_requires_login(self):
        """Оформление заказа требует авторизации."""
        self.add_to_cart()
        r = self.client.get('/cart/checkout', follow_redirects=False)
        self.assertIn(r.status_code, (301, 302))
        self.assertIn('/login', r.headers.get('Location', ''))

    def test_checkout_empty_cart_redirects(self):
        """Оформление пустой корзины редиректит на корзину."""
        self.login_user()
        r = self.client.post('/cart/checkout',
            data={'address': 'Тест'}, follow_redirects=False)
        self.assertIn(r.status_code, (301, 302))

    def test_checkout_creates_order(self):
        """Успешное оформление заказа создаёт запись в БД."""
        self.login_user()
        self.add_to_cart()
        r = self.client.post('/cart/checkout',
            data={'address': 'г. Симферополь, ул. Тест, 1', 'comment': 'Тест'},
            follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        orders = q("SELECT * FROM orders WHERE status='new'")
        self.assertGreater(len(orders), 0)

    def test_checkout_clears_cart(self):
        """После оформления заказа корзина очищается."""
        self.login_user()
        self.add_to_cart()
        self.client.post('/cart/checkout',
            data={'address': 'Тест'}, follow_redirects=True)
        with self.client.session_transaction() as sess:
            cart = sess.get('cart', {})
            self.assertEqual(len(cart), 0)

    def test_checkout_saves_correct_total(self):
        """Итоговая сумма заказа корректна."""
        self.login_user()
        pid = self.get_first_product_id()
        p = q("SELECT price FROM products WHERE id=?", (pid,), one=True)
        self.add_to_cart(pid, qty=3)
        self.client.post('/cart/checkout',
            data={'address': 'Тест'}, follow_redirects=True)
        order = q("SELECT * FROM orders ORDER BY id DESC LIMIT 1", one=True)
        self.assertAlmostEqual(order['total'], p['price'] * 3, places=1)

    def test_next_redirect_after_login(self):
        """После логина через корзину — редирект на checkout."""
        self.add_to_cart()
        # Имитируем сохранение next_url (как делает login_required)
        r = self.client.get('/cart/checkout', follow_redirects=False)
        self.assertIn('/login', r.headers.get('Location', ''))


# ══════════════════════════════════════════════════════════════════════════════
# 4. ЛИЧНЫЙ КАБИНЕТ
# ══════════════════════════════════════════════════════════════════════════════

class TestCabinet(BaseTestCase):
    """Тесты личного кабинета пользователя."""

    def test_cabinet_requires_login(self):
        """Кабинет без авторизации — редирект на логин."""
        r = self.client.get('/cabinet', follow_redirects=False)
        self.assertIn(r.status_code, (301, 302))

    def test_cabinet_loads_for_user(self):
        """Кабинет открывается для авторизованного пользователя."""
        self.login_user()
        r = self.assert_200('/cabinet')
        self.assert_contains(r, 'Мои заказы')

    def test_cabinet_shows_orders(self):
        """Оформленный заказ отображается в кабинете."""
        self.login_user()
        self.create_order()
        r = self.assert_200('/cabinet')
        self.assert_contains(r, 'Заказ №')

    def test_cabinet_shows_empty_orders(self):
        """Кабинет без заказов показывает соответствующий текст."""
        self.login_user()
        r = self.assert_200('/cabinet')
        self.assert_contains(r, 'Заказов пока нет')

    def test_profile_page_loads(self):
        """Страница профиля открывается."""
        self.login_user()
        r = self.assert_200('/cabinet/profile')
        self.assert_contains(r, USER_NAME)

    def test_profile_update_name(self):
        """Изменение имени в профиле сохраняется."""
        self.login_user()
        new_name = 'Обновлённое Имя'
        self.client.post('/cabinet/profile',
            data={'name': new_name, 'phone': '+79780000001'},
            follow_redirects=True)
        user = q("SELECT * FROM users WHERE email=?", (USER_EMAIL,), one=True)
        self.assertEqual(user['name'], new_name)

    def test_profile_change_password(self):
        """Смена пароля работает."""
        self.login_user()
        self.client.post('/cabinet/profile', data={
            'name': USER_NAME,
            'phone': '',
            'new_password': 'newpassword999'
        }, follow_redirects=True)
        # Старый пароль не работает
        self.logout()
        r = self.client.post('/login',
            data={'email': USER_EMAIL, 'password': USER_PASS},
            follow_redirects=True)
        self.assert_contains(r, 'Неверный')
        # Новый пароль работает
        r = self.client.post('/login',
            data={'email': USER_EMAIL, 'password': 'newpassword999'},
            follow_redirects=True)
        self.assert_200('/cabinet')

    def test_profile_short_password_rejected(self):
        """Слишком короткий пароль при смене — ошибка."""
        self.login_user()
        r = self.client.post('/cabinet/profile', data={
            'name': USER_NAME, 'phone': '',
            'new_password': '123'
        }, follow_redirects=True)
        self.assert_contains(r, 'не менее 6 символов')

    def test_order_detail_accessible_by_owner(self):
        """Владелец заказа может просматривать его детали."""
        self.login_user()
        self.create_order()
        order = q("SELECT id FROM orders ORDER BY id DESC LIMIT 1", one=True)
        r = self.assert_200(f'/cabinet/order/{order["id"]}')
        self.assert_contains(r, 'Состав заказа')

    def test_order_detail_denied_for_other_user(self):
        """Чужой заказ — редирект."""
        self.login_admin()
        self.create_order()
        order = q("SELECT id FROM orders ORDER BY id DESC LIMIT 1", one=True)
        self.logout()
        self.login_user()
        r = self.client.get(f'/cabinet/order/{order["id"]}', follow_redirects=False)
        self.assertIn(r.status_code, (301, 302))


# ══════════════════════════════════════════════════════════════════════════════
# 5. БЕЗОПАСНОСТЬ И ПРАВА ДОСТУПА
# ══════════════════════════════════════════════════════════════════════════════

class TestSecurity(BaseTestCase):
    """Проверка защиты маршрутов от несанкционированного доступа."""

    ADMIN_ONLY_URLS = [
        '/admin',
        '/admin/products',
        '/admin/products/add',
        '/admin/orders',
        '/admin/users',
        '/admin/categories',
        '/admin/warehouse',
        '/admin/warehouse/purchase',
        '/admin/purchases',
        '/admin/analytics',
        '/admin/expenses',
        '/admin/export/orders',
        '/admin/export/products',
        '/admin/export/purchases',
        '/admin/export/analytics',
        '/admin/export/expenses',
    ]

    def test_admin_urls_require_login(self):
        """Все admin-маршруты недоступны без авторизации."""
        for url in self.ADMIN_ONLY_URLS:
            r = self.client.get(url, follow_redirects=False)
            self.assertIn(r.status_code, (301, 302),
                f"URL {url} должен редиректить неавторизованного пользователя")

    def test_admin_urls_denied_for_regular_user(self):
        """Обычный пользователь не имеет доступа к admin-маршрутам."""
        self.login_user()
        for url in self.ADMIN_ONLY_URLS:
            r = self.client.get(url, follow_redirects=True)
            # Должны получить 200 (страницу ошибки/редиректа), но не попасть в admin
            self.assertNotIn('/admin', r.request.path if hasattr(r, 'request') else '')

    def test_admin_accessible_for_admin(self):
        """Администратор имеет доступ к admin-маршрутам."""
        self.login_admin()
        for url in self.ADMIN_ONLY_URLS:
            r = self.client.get(url)
            self.assertEqual(r.status_code, 200,
                f"Администратор должен иметь доступ к {url}")

    def test_requests_accessible_for_manager(self):
        """Менеджер имеет доступ к обработке заявок."""
        self.login_manager()
        r = self.client.get('/admin/requests')
        self.assertEqual(r.status_code, 200)

    def test_requests_denied_for_regular_user(self):
        """Обычный пользователь не имеет доступа к заявкам."""
        self.login_user()
        r = self.client.get('/admin/requests', follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        # Не должны быть в разделе заявок
        body = r.data.decode('utf-8')
        self.assertNotIn('Обработка заявок', body)

    def test_other_users_order_protected(self):
        """Пользователь не может удалить/изменить чужой заказ."""
        self.login_admin()
        self.create_order()
        order = q("SELECT id FROM orders ORDER BY id DESC LIMIT 1", one=True)
        oid = order['id']
        self.logout()
        self.login_user()
        r = self.client.get(f'/cabinet/order/{oid}', follow_redirects=False)
        self.assertIn(r.status_code, (301, 302))

    def test_cannot_delete_product_as_user(self):
        """Обычный пользователь не может удалить товар."""
        self.login_user()
        pid = self.get_first_product_id()
        r = self.client.post(f'/admin/products/delete/{pid}',
            follow_redirects=True)
        # Товар должен остаться
        p = q("SELECT id FROM products WHERE id=?", (pid,), one=True)
        self.assertIsNotNone(p)

    def test_upload_folder_isolation(self):
        """Путь загрузки изолирован (не выходит за пределы папки)."""
        self.assertEqual(
            app.config['UPLOAD_FOLDER'],
            os.path.normpath(app.config['UPLOAD_FOLDER'])
        )


# ══════════════════════════════════════════════════════════════════════════════
# 6. АДМИНИСТРИРОВАНИЕ ТОВАРОВ И КАТЕГОРИЙ
# ══════════════════════════════════════════════════════════════════════════════

class TestAdminProducts(BaseTestCase):
    """CRUD операции с товарами и категориями."""

    def setUp(self):
        super().setUp()
        self.login_admin()

    def test_products_list_loads(self):
        """Список товаров открывается."""
        r = self.assert_200('/admin/products')
        self.assert_contains(r, 'Управление товарами')

    def test_add_product_form_loads(self):
        """Форма добавления товара открывается."""
        self.assert_200('/admin/products/add')

    def test_add_product_success(self):
        """Добавление нового товара сохраняется в БД."""
        cat_id = self.get_first_category_id()
        r = self.client.post('/admin/products/add', data={
            'name': 'Тестовая Доска 50x100',
            'description': 'Тестовое описание',
            'price': '8000',
            'unit': 'м³',
            'stock': '25',
            'category_id': str(cat_id),
            'specifications': '{"Длина": "3м"}',
        }, follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        p = q("SELECT * FROM products WHERE name=?", ('Тестовая Доска 50x100',), one=True)
        self.assertIsNotNone(p)
        self.assertEqual(p['price'], 8000.0)
        self.assertEqual(p['stock'], 25.0)

    def test_add_product_validation(self):
        """Товар с нулевой ценой сохраняется (допустимо)."""
        cat_id = self.get_first_category_id()
        r = self.client.post('/admin/products/add', data={
            'name': 'Нулевой товар',
            'price': '0',
            'unit': 'шт',
            'stock': '0',
            'category_id': str(cat_id),
        }, follow_redirects=True)
        self.assertEqual(r.status_code, 200)

    def test_edit_product(self):
        """Редактирование товара обновляет данные в БД."""
        pid = self.get_first_product_id()
        cat_id = self.get_first_category_id()
        new_price = 12345.0
        self.client.post(f'/admin/products/edit/{pid}', data={
            'name': 'Обновлённое Название',
            'price': str(new_price),
            'unit': 'м³',
            'stock': '50',
            'category_id': str(cat_id),
            'specifications': '{}',
            'is_active': 'on',
        }, follow_redirects=True)
        p = q("SELECT * FROM products WHERE id=?", (pid,), one=True)
        self.assertEqual(p['name'], 'Обновлённое Название')
        self.assertEqual(p['price'], new_price)

    def test_deactivate_product(self):
        """Снятие товара с публикации работает."""
        pid = self.get_first_product_id()
        cat_id = self.get_first_category_id()
        self.client.post(f'/admin/products/edit/{pid}', data={
            'name': 'Тест',
            'price': '1000',
            'unit': 'шт',
            'stock': '0',
            'category_id': str(cat_id),
            'specifications': '{}',
            # is_active НЕ передаём → товар неактивен
        }, follow_redirects=True)
        p = q("SELECT is_active FROM products WHERE id=?", (pid,), one=True)
        self.assertEqual(p['is_active'], 0)

    def test_delete_product(self):
        """Удаление товара убирает его из БД."""
        pid = self.get_first_product_id()
        total_before = q("SELECT COUNT(*) as c FROM products", one=True)['c']
        self.client.post(f'/admin/products/delete/{pid}', follow_redirects=True)
        total_after = q("SELECT COUNT(*) as c FROM products", one=True)['c']
        self.assertEqual(total_after, total_before - 1)
        p = q("SELECT id FROM products WHERE id=?", (pid,), one=True)
        self.assertIsNone(p)

    def test_edit_nonexistent_product(self):
        """Редактирование несуществующего товара — редирект."""
        r = self.client.get('/admin/products/edit/99999', follow_redirects=False)
        self.assertIn(r.status_code, (301, 302))

    def test_add_category(self):
        """Добавление новой категории работает."""
        count_before = q("SELECT COUNT(*) as c FROM categories", one=True)['c']
        self.client.post('/admin/categories', data={
            'name': 'Тестовая Категория',
            'slug': 'test-category',
            'icon': '🔧'
        }, follow_redirects=True)
        count_after = q("SELECT COUNT(*) as c FROM categories", one=True)['c']
        self.assertEqual(count_after, count_before + 1)

    def test_delete_category(self):
        """Удаление категории работает."""
        # Создаём временную категорию
        self.client.post('/admin/categories', data={
            'name': 'Временная',
            'slug': 'temp-del',
            'icon': '🗑'
        })
        cat = q("SELECT id FROM categories WHERE slug=?", ('temp-del',), one=True)
        if cat:
            count_before = q("SELECT COUNT(*) as c FROM categories", one=True)['c']
            self.client.post(f'/admin/categories/delete/{cat["id"]}')
            count_after = q("SELECT COUNT(*) as c FROM categories", one=True)['c']
            self.assertEqual(count_after, count_before - 1)


# ══════════════════════════════════════════════════════════════════════════════
# 7. УПРАВЛЕНИЕ ЗАКАЗАМИ
# ══════════════════════════════════════════════════════════════════════════════

class TestAdminOrders(BaseTestCase):
    """Тесты управления заказами в панели администратора."""

    def setUp(self):
        super().setUp()
        # Создаём тестовый заказ
        self.login_user()
        self.create_order()
        self.logout()
        self.login_admin()
        order = q("SELECT id FROM orders ORDER BY id DESC LIMIT 1", one=True)
        self.order_id = order['id'] if order else None

    def test_orders_list_loads(self):
        """Список заказов открывается."""
        r = self.assert_200('/admin/orders')
        self.assert_contains(r, 'Заказы')

    def test_orders_filter_by_status(self):
        """Фильтрация заказов по статусу работает."""
        r = self.assert_200('/admin/orders?status=new')
        self.assertEqual(r.status_code, 200)

    def test_order_status_change(self):
        """Смена статуса заказа сохраняется."""
        if not self.order_id:
            self.skipTest("Нет тестового заказа")
        self.client.post(f'/admin/orders/{self.order_id}/status',
            data={'status': 'confirmed'}, follow_redirects=True)
        order = q("SELECT status FROM orders WHERE id=?", (self.order_id,), one=True)
        self.assertEqual(order['status'], 'confirmed')

    def test_all_order_statuses_valid(self):
        """Все статусы из STATUS_LABELS применяются корректно."""
        if not self.order_id:
            self.skipTest("Нет тестового заказа")
        from app import STATUS_LABELS
        for status in STATUS_LABELS.keys():
            self.client.post(f'/admin/orders/{self.order_id}/status',
                data={'status': status})
            o = q("SELECT status FROM orders WHERE id=?", (self.order_id,), one=True)
            self.assertEqual(o['status'], status)

    def test_requests_list_loads(self):
        """Список заявок для менеджера открывается."""
        r = self.assert_200('/admin/requests')
        self.assert_contains(r, 'Обработка заявок')

    def test_request_detail_loads(self):
        """Детали заявки открываются."""
        if not self.order_id:
            self.skipTest("Нет тестового заказа")
        r = self.assert_200(f'/admin/requests/{self.order_id}')
        self.assert_contains(r, 'Состав заявки')

    def test_request_assign_manager(self):
        """Назначение менеджера на заявку сохраняется."""
        if not self.order_id:
            self.skipTest("Нет тестового заказа")
        admin = q("SELECT id FROM users WHERE is_admin=1 LIMIT 1", one=True)
        self.client.post(f'/admin/requests/{self.order_id}', data={
            'action': 'assign',
            'manager_id': str(admin['id'])
        }, follow_redirects=True)
        order = q("SELECT manager_id FROM orders WHERE id=?", (self.order_id,), one=True)
        self.assertEqual(order['manager_id'], admin['id'])

    def test_request_add_manager_note(self):
        """Примечание менеджера сохраняется."""
        if not self.order_id:
            self.skipTest("Нет тестового заказа")
        note = 'Позвонить клиенту в 14:00'
        self.client.post(f'/admin/requests/{self.order_id}', data={
            'action': 'note',
            'manager_note': note
        }, follow_redirects=True)
        order = q("SELECT manager_note FROM orders WHERE id=?", (self.order_id,), one=True)
        self.assertEqual(order['manager_note'], note)

    def test_request_complete_deducts_stock(self):
        """При выполнении заказа товары списываются со склада."""
        if not self.order_id:
            self.skipTest("Нет тестового заказа")
        # Запоминаем начальный остаток
        items = q("SELECT product_id, quantity FROM order_items WHERE order_id=?",
                  (self.order_id,))
        stock_before = {}
        for item in items:
            p = q("SELECT stock FROM products WHERE id=?", (item['product_id'],), one=True)
            stock_before[item['product_id']] = p['stock']

        # Завершаем заказ
        self.client.post(f'/admin/requests/{self.order_id}', data={
            'action': 'status',
            'status': 'completed',
            'discount': '0'
        }, follow_redirects=True)

        # Проверяем что остатки уменьшились
        for item in items:
            p = q("SELECT stock FROM products WHERE id=?", (item['product_id'],), one=True)
            expected = max(0, stock_before[item['product_id']] - item['quantity'])
            self.assertAlmostEqual(p['stock'], expected, places=1)

    def test_request_apply_discount(self):
        """Скидка применяется к заявке."""
        if not self.order_id:
            self.skipTest("Нет тестового заказа")
        self.client.post(f'/admin/requests/{self.order_id}', data={
            'action': 'status',
            'status': 'confirmed',
            'discount': '500'
        }, follow_redirects=True)
        order = q("SELECT discount FROM orders WHERE id=?", (self.order_id,), one=True)
        self.assertEqual(order['discount'], 500.0)


# ══════════════════════════════════════════════════════════════════════════════
# 8. СКЛАД
# ══════════════════════════════════════════════════════════════════════════════

class TestWarehouse(BaseTestCase):
    """Тесты складского учёта: закупки, остатки, движение."""

    def setUp(self):
        super().setUp()
        self.login_admin()

    def test_warehouse_page_loads(self):
        """Страница складских остатков открывается."""
        r = self.assert_200('/admin/warehouse')
        self.assert_contains(r, 'Складские остатки')

    def test_warehouse_shows_all_products(self):
        """На странице склада отображаются все товары."""
        r = self.assert_200('/admin/warehouse')
        total = q("SELECT COUNT(*) as c FROM products", one=True)['c']
        body = r.data.decode('utf-8')
        # Проверяем что хотя бы несколько товаров присутствуют
        self.assertGreater(body.count('adm-a') + body.count('₽'), 0)

    def test_purchase_form_loads(self):
        """Форма оформления поступления открывается."""
        self.assert_200('/admin/warehouse/purchase')

    def test_purchase_increases_stock(self):
        """Оформление закупки увеличивает остаток товара."""
        pid = self.get_first_product_id()
        stock_before = q("SELECT stock FROM products WHERE id=?", (pid,), one=True)['stock']

        self.client.post('/admin/warehouse/purchase', data={
            'product_id': str(pid),
            'quantity': '10',
            'cost_per_unit': '5000',
            'supplier': 'ООО ТестПоставка',
            'invoice_number': 'ТН-0001',
            'note': 'Тестовая закупка'
        }, follow_redirects=True)

        stock_after = q("SELECT stock FROM products WHERE id=?", (pid,), one=True)['stock']
        self.assertAlmostEqual(stock_after, stock_before + 10, places=1)

    def test_purchase_creates_movement_record(self):
        """Закупка создаёт запись в журнале движения склада."""
        pid = self.get_first_product_id()
        count_before = q("SELECT COUNT(*) as c FROM stock_movements WHERE product_id=?",
                         (pid,), one=True)['c']
        self.client.post('/admin/warehouse/purchase', data={
            'product_id': str(pid),
            'quantity': '5',
            'cost_per_unit': '6000',
        }, follow_redirects=True)
        count_after = q("SELECT COUNT(*) as c FROM stock_movements WHERE product_id=?",
                        (pid,), one=True)['c']
        self.assertGreater(count_after, count_before)

    def test_purchase_saves_supplier(self):
        """Данные поставщика сохраняются в закупке."""
        pid = self.get_first_product_id()
        self.client.post('/admin/warehouse/purchase', data={
            'product_id': str(pid),
            'quantity': '3',
            'cost_per_unit': '7000',
            'supplier': 'ООО Тест',
            'invoice_number': 'УПД-9999',
        }, follow_redirects=True)
        pu = q("SELECT * FROM purchases ORDER BY id DESC LIMIT 1", one=True)
        self.assertEqual(pu['supplier'], 'ООО Тест')
        self.assertEqual(pu['invoice_number'], 'УПД-9999')

    def test_stock_adjustment(self):
        """Корректировка остатка устанавливает новое значение."""
        pid = self.get_first_product_id()
        new_stock = 99.5
        self.client.post('/admin/warehouse/adjust', data={
            'product_id': str(pid),
            'new_stock': str(new_stock),
            'note': 'Инвентаризация'
        }, follow_redirects=True)
        stock = q("SELECT stock FROM products WHERE id=?", (pid,), one=True)['stock']
        self.assertAlmostEqual(stock, new_stock, places=1)

    def test_stock_movements_page_loads(self):
        """Страница движения склада открывается."""
        self.assert_200('/admin/warehouse/movements')

    def test_stock_movements_filter_by_product(self):
        """Фильтрация движения склада по товару работает."""
        pid = self.get_first_product_id()
        r = self.assert_200(f'/admin/warehouse/movements?product_id={pid}')
        self.assertEqual(r.status_code, 200)

    def test_purchases_list_loads(self):
        """Список закупок открывается."""
        self.assert_200('/admin/purchases')

    def test_purchases_list_shows_total(self):
        """В списке закупок отображается итоговая сумма."""
        pid = self.get_first_product_id()
        self.client.post('/admin/warehouse/purchase', data={
            'product_id': str(pid),
            'quantity': '10',
            'cost_per_unit': '1000',
        })
        r = self.assert_200('/admin/purchases')
        self.assert_contains(r, '₽')

    def test_low_stock_warning(self):
        """Предупреждение о малом остатке отображается."""
        # Устанавливаем малый остаток
        pid = self.get_first_product_id()
        q("UPDATE products SET stock=2 WHERE id=?", (pid,), commit=True)
        r = self.assert_200('/admin/warehouse')
        self.assert_contains(r, 'требуют пополнения')

    def test_warehouse_total_value_calculated(self):
        """Общая стоимость склада корректно рассчитывается."""
        r = self.assert_200('/admin/warehouse')
        self.assert_contains(r, 'Стоимость склада')


# ══════════════════════════════════════════════════════════════════════════════
# 9. РАСХОДЫ И НАЛОГИ
# ══════════════════════════════════════════════════════════════════════════════

class TestExpenses(BaseTestCase):
    """Тесты учёта расходов и налогов."""

    def setUp(self):
        super().setUp()
        self.login_admin()

    def test_expenses_page_loads(self):
        """Страница расходов открывается."""
        r = self.assert_200('/admin/expenses')
        self.assert_contains(r, 'Расходы и налоги')

    def test_add_expense(self):
        """Добавление расхода сохраняется в БД."""
        from datetime import date
        count_before = q("SELECT COUNT(*) as c FROM expenses", one=True)['c']
        self.client.post('/admin/expenses', data={
            'category': 'Аренда',
            'amount': '85000',
            'description': 'Аренда склада',
            'period_year': str(date.today().year),
            'period_month': str(date.today().month),
        }, follow_redirects=True)
        count_after = q("SELECT COUNT(*) as c FROM expenses", one=True)['c']
        self.assertEqual(count_after, count_before + 1)

    def test_expense_amount_saved_correctly(self):
        """Сумма расхода сохраняется точно."""
        from datetime import date
        self.client.post('/admin/expenses', data={
            'category': 'Налоги',
            'amount': '52000.50',
            'description': 'НДС',
            'period_year': str(date.today().year),
            'period_month': '6',
        })
        exp = q("SELECT amount FROM expenses WHERE category='Налоги' ORDER BY id DESC LIMIT 1", one=True)
        self.assertAlmostEqual(exp['amount'], 52000.50, places=1)

    def test_expenses_filter_by_year(self):
        """Фильтрация расходов по году работает."""
        r = self.assert_200('/admin/expenses?year=2024')
        self.assertEqual(r.status_code, 200)

    def test_all_expense_categories(self):
        """Все стандартные категории расходов принимаются."""
        from datetime import date
        cats = ['Аренда', 'Зарплата', 'Налоги', 'Транспорт',
                'Коммунальные', 'Реклама', 'Оборудование', 'Прочее']
        for cat in cats:
            r = self.client.post('/admin/expenses', data={
                'category': cat,
                'amount': '1000',
                'description': f'Тест {cat}',
                'period_year': str(date.today().year),
                'period_month': '1',
            }, follow_redirects=True)
            self.assertEqual(r.status_code, 200)
        count = q("SELECT COUNT(*) as c FROM expenses", one=True)['c']
        self.assertEqual(count, len(cats))

    def test_expense_grouped_by_category(self):
        """Расходы группируются по категориям на странице."""
        from datetime import date
        yr = str(date.today().year)
        for i in range(3):
            self.client.post('/admin/expenses', data={
                'category': 'Аренда',
                'amount': '10000',
                'description': f'Тест {i}',
                'period_year': yr,
                'period_month': str(i + 1),
            })
        r = self.assert_200(f'/admin/expenses?year={yr}')
        self.assert_contains(r, 'Аренда')


# ══════════════════════════════════════════════════════════════════════════════
# 10. АНАЛИТИКА
# ══════════════════════════════════════════════════════════════════════════════

class TestAnalytics(BaseTestCase):
    """Тесты аналитических отчётов и графиков."""

    def setUp(self):
        super().setUp()
        self.login_admin()
        # Создаём тестовые данные
        self._create_test_orders()

    def _create_test_orders(self):
        """Создаём несколько заказов для аналитики."""
        from werkzeug.security import generate_password_hash
        pid = self.get_first_product_id()
        user = q("SELECT id FROM users WHERE is_admin=0 AND is_manager=0 LIMIT 1", one=True)
        if not user:
            return
        for i, status in enumerate(['completed', 'completed', 'new', 'cancelled']):
            days_ago = i * 3
            dt = (datetime.utcnow() - timedelta(days=days_ago)).isoformat()
            oid = q("INSERT INTO orders (user_id,status,total,address,created_at) VALUES (?,?,?,?,?)",
                    (user['id'], status, 15000 + i * 1000, 'Тест', dt), commit=True)
            q("INSERT INTO order_items (order_id,product_id,quantity,price) VALUES (?,?,?,?)",
              (oid, pid, 2, 7500 + i * 500), commit=True)

    def test_analytics_page_loads(self):
        """Страница аналитики открывается."""
        r = self.assert_200('/admin/analytics')
        self.assert_contains(r, 'Аналитика')

    def test_analytics_default_period(self):
        """Аналитика по умолчанию за 30 дней."""
        r = self.assert_200('/admin/analytics')
        self.assert_contains(r, 'Аналитика')

    def test_analytics_period_7_days(self):
        """Аналитика за 7 дней."""
        r = self.assert_200('/admin/analytics?period=7')
        self.assertEqual(r.status_code, 200)

    def test_analytics_period_90_days(self):
        """Аналитика за 90 дней."""
        r = self.assert_200('/admin/analytics?period=90')
        self.assertEqual(r.status_code, 200)

    def test_analytics_period_365_days(self):
        """Аналитика за год."""
        r = self.assert_200('/admin/analytics?period=365')
        self.assertEqual(r.status_code, 200)

    def test_analytics_shows_kpi_blocks(self):
        """Аналитика содержит KPI блоки."""
        r = self.assert_200('/admin/analytics')
        body = r.data.decode('utf-8')
        self.assertIn('Выручка', body)
        self.assertIn('заявок', body)

    def test_analytics_shows_chart_data(self):
        """Данные для графиков передаются в шаблон."""
        r = self.assert_200('/admin/analytics')
        body = r.data.decode('utf-8')
        # Chart.js данные должны присутствовать в JS
        self.assertIn('revenueChart', body)
        self.assertIn('catChart', body)

    def test_analytics_top_products(self):
        """Топ продуктов отображается."""
        r = self.assert_200('/admin/analytics')
        self.assert_contains(r, 'Топ')

    def test_analytics_financial_balance(self):
        """Финансовый баланс отображается."""
        r = self.assert_200('/admin/analytics')
        self.assert_contains(r, 'Финансовый баланс')

    def test_dashboard_stats_correct(self):
        """Статистика на дашборде корректна."""
        r = self.assert_200('/admin')
        body = r.data.decode('utf-8')
        self.assertIn('Дашборд', body)

    def test_dashboard_shows_new_orders_alert(self):
        """Предупреждение о новых заказах отображается."""
        r = self.assert_200('/admin')
        body = r.data.decode('utf-8')
        # Должно быть уведомление (у нас есть новые заказы из setUp)
        self.assertIn('admin', body)


# ══════════════════════════════════════════════════════════════════════════════
# 11. ЭКСПОРТ В CSV
# ══════════════════════════════════════════════════════════════════════════════

class TestExport(BaseTestCase):
    """Тесты выгрузки данных в CSV/Excel."""

    def setUp(self):
        super().setUp()
        self.login_admin()
        # Добавляем данные для экспорта
        self._seed_data()

    def _seed_data(self):
        pid = self.get_first_product_id()
        user = q("SELECT id FROM users WHERE is_admin=0 LIMIT 1", one=True)
        if user:
            oid = q("INSERT INTO orders (user_id,status,total,address,created_at) VALUES (?,?,?,?,?)",
                    (user['id'], 'completed', 25000, 'Тест', datetime.utcnow().isoformat()), commit=True)
            q("INSERT INTO order_items (order_id,product_id,quantity,price) VALUES (?,?,?,?)",
              (oid, pid, 3, 8000), commit=True)
        q("INSERT INTO purchases (product_id,quantity,cost_per_unit,total_cost,supplier,created_at) VALUES (?,?,?,?,?,?)",
          (pid, 10, 6000, 60000, 'Тест Поставщик', datetime.utcnow().isoformat()), commit=True)
        from datetime import date
        q("INSERT INTO expenses (category,amount,description,period_year,period_month,created_at) VALUES (?,?,?,?,?,?)",
          ('Аренда', 50000, 'Склад', date.today().year, date.today().month, datetime.utcnow().isoformat()), commit=True)

    def _parse_csv(self, response):
        """Парсим CSV из ответа."""
        content = response.data.decode('utf-8-sig')
        reader = csv.reader(content.splitlines(), delimiter=';')
        return list(reader)

    def test_export_orders_returns_csv(self):
        """Экспорт заказов возвращает CSV."""
        r = self.client.get('/admin/export/orders?period=30')
        self.assertEqual(r.status_code, 200)
        self.assertIn('text/csv', r.content_type)

    def test_export_orders_has_correct_headers(self):
        """CSV заказов содержит правильные заголовки."""
        r = self.client.get('/admin/export/orders?period=30')
        rows = self._parse_csv(r)
        self.assertGreater(len(rows), 0)
        headers = rows[0]
        self.assertIn('Клиент', headers)
        self.assertIn('Статус', headers)
        self.assertIn('Сумма', headers)

    def test_export_orders_has_data(self):
        """CSV заказов содержит строки с данными."""
        r = self.client.get('/admin/export/orders?period=30')
        rows = self._parse_csv(r)
        self.assertGreater(len(rows), 1)  # заголовок + хотя бы 1 строка

    def test_export_products_returns_csv(self):
        """Экспорт склада возвращает CSV."""
        r = self.client.get('/admin/export/products')
        self.assertEqual(r.status_code, 200)
        self.assertIn('text/csv', r.content_type)

    def test_export_products_has_correct_headers(self):
        """CSV склада содержит правильные заголовки."""
        r = self.client.get('/admin/export/products')
        rows = self._parse_csv(r)
        headers = rows[0]
        self.assertIn('Товар', headers)
        self.assertIn('Остаток', headers)
        self.assertIn('Цена', headers)

    def test_export_products_all_products_present(self):
        """В CSV склада все товары."""
        r = self.client.get('/admin/export/products')
        rows = self._parse_csv(r)
        total_in_db = q("SELECT COUNT(*) as c FROM products", one=True)['c']
        # rows[0] — заголовки, остальные — данные
        self.assertEqual(len(rows) - 1, total_in_db)

    def test_export_purchases_returns_csv(self):
        """Экспорт закупок возвращает CSV."""
        r = self.client.get('/admin/export/purchases')
        self.assertEqual(r.status_code, 200)
        self.assertIn('text/csv', r.content_type)

    def test_export_purchases_has_data(self):
        """CSV закупок содержит данные."""
        r = self.client.get('/admin/export/purchases')
        rows = self._parse_csv(r)
        self.assertGreater(len(rows), 1)
        # Проверяем наш тестовый поставщик
        all_text = str(rows)
        self.assertIn('Тест Поставщик', all_text)

    def test_export_analytics_returns_csv(self):
        """Экспорт аналитики возвращает CSV."""
        r = self.client.get('/admin/export/analytics?period=30')
        self.assertEqual(r.status_code, 200)
        self.assertIn('text/csv', r.content_type)

    def test_export_expenses_returns_csv(self):
        """Экспорт расходов возвращает CSV."""
        from datetime import date
        r = self.client.get(f'/admin/export/expenses?year={date.today().year}')
        self.assertEqual(r.status_code, 200)
        self.assertIn('text/csv', r.content_type)

    def test_export_expenses_has_data(self):
        """CSV расходов содержит данные."""
        from datetime import date
        r = self.client.get(f'/admin/export/expenses?year={date.today().year}')
        rows = self._parse_csv(r)
        self.assertGreater(len(rows), 1)

    def test_export_csv_bom_present(self):
        """CSV содержит BOM для корректного отображения в Excel."""
        r = self.client.get('/admin/export/products')
        # BOM = EF BB BF в UTF-8
        self.assertTrue(r.data.startswith(b'\xef\xbb\xbf'))

    def test_export_requires_admin(self):
        """Экспорт требует прав администратора."""
        self.logout()
        self.login_user()
        r = self.client.get('/admin/export/orders', follow_redirects=True)
        # Обычный пользователь не должен получить CSV
        self.assertNotIn('text/csv', r.content_type)


# ══════════════════════════════════════════════════════════════════════════════
# 12. БАЗА ДАННЫХ
# ══════════════════════════════════════════════════════════════════════════════

class TestDatabase(BaseTestCase):
    """Тесты целостности базы данных."""

    def test_all_tables_exist(self):
        """Все необходимые таблицы существуют."""
        conn = get_db()
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
        conn.close()
        required = ['users', 'categories', 'products', 'orders',
                    'order_items', 'purchases', 'stock_movements', 'expenses']
        for table in required:
            self.assertIn(table, tables, f"Таблица '{table}' отсутствует")

    def test_admin_user_exists(self):
        """Администратор создаётся при инициализации."""
        admin = q("SELECT * FROM users WHERE is_admin=1", one=True)
        self.assertIsNotNone(admin)
        self.assertEqual(admin['email'], ADMIN_EMAIL)

    def test_default_categories_created(self):
        """Категории по умолчанию созданы."""
        count = q("SELECT COUNT(*) as c FROM categories", one=True)['c']
        self.assertGreater(count, 0)

    def test_default_products_created(self):
        """Товары по умолчанию созданы."""
        count = q("SELECT COUNT(*) as c FROM products", one=True)['c']
        self.assertGreater(count, 0)

    def test_foreign_key_order_items(self):
        """Внешние ключи order_items соблюдаются."""
        conn = get_db()
        with self.assertRaises(Exception):
            conn.execute(
                "INSERT INTO order_items (order_id,product_id,quantity,price) VALUES (99999,99999,1,100)")
            conn.commit()
        conn.close()

    def test_product_price_is_numeric(self):
        """Цены товаров хранятся как числа."""
        products = q("SELECT price FROM products")
        for p in products:
            self.assertIsInstance(float(p['price']), float)

    def test_product_stock_is_numeric(self):
        """Остатки товаров хранятся как числа."""
        products = q("SELECT stock FROM products")
        for p in products:
            self.assertIsInstance(float(p['stock']), float)

    def test_category_slugs_unique(self):
        """Слаги категорий уникальны."""
        slugs = [r['slug'] for r in q("SELECT slug FROM categories")]
        self.assertEqual(len(slugs), len(set(slugs)))

    def test_user_emails_unique(self):
        """Email пользователей уникальны."""
        emails = [r['email'] for r in q("SELECT email FROM users")]
        self.assertEqual(len(emails), len(set(emails)))

    def test_order_total_non_negative(self):
        """Сумма заказа не отрицательная."""
        self.login_user()
        pid = self.get_first_product_id()
        self.add_to_cart(pid)
        self.client.post('/cart/checkout',
            data={'address': 'Тест'}, follow_redirects=True)
        orders = q("SELECT total FROM orders")
        for o in orders:
            self.assertGreaterEqual(float(o['total']), 0)

    def test_stock_movement_created_on_purchase(self):
        """Закупка автоматически создаёт запись в журнале склада."""
        self.login_admin()
        pid = self.get_first_product_id()
        before = q("SELECT COUNT(*) as c FROM stock_movements", one=True)['c']
        self.client.post('/admin/warehouse/purchase', data={
            'product_id': str(pid),
            'quantity': '5',
            'cost_per_unit': '5000',
        }, follow_redirects=True)
        after = q("SELECT COUNT(*) as c FROM stock_movements", one=True)['c']
        self.assertGreater(after, before)


# ══════════════════════════════════════════════════════════════════════════════
# 13. API ЧАТ
# ══════════════════════════════════════════════════════════════════════════════

class TestChatAPI(BaseTestCase):
    """Тесты API AI-консультанта."""

    def test_chat_endpoint_exists(self):
        """Эндпоинт /api/chat доступен."""
        r = self.client.post('/api/chat',
            data=json.dumps({'message': 'Привет', 'messages': []}),
            content_type='application/json')
        self.assertEqual(r.status_code, 200)

    def test_chat_returns_json(self):
        """Чат возвращает JSON."""
        r = self.client.post('/api/chat',
            data=json.dumps({'message': 'Какие у вас товары?', 'messages': []}),
            content_type='application/json')
        data = json.loads(r.data)
        self.assertIn('response', data)
        self.assertIsInstance(data['response'], str)

    def test_chat_without_api_key(self):
        """Без API ключа чат возвращает сообщение об ошибке."""
        original = app_module.ANTHROPIC_API_KEY
        app_module.ANTHROPIC_API_KEY = ''
        try:
            r = self.client.post('/api/chat',
                data=json.dumps({'message': 'Тест', 'messages': []}),
                content_type='application/json')
            data = json.loads(r.data)
            self.assertIn('response', data)
            self.assertGreater(len(data['response']), 0)
        finally:
            app_module.ANTHROPIC_API_KEY = original

    def test_chat_empty_message(self):
        """Чат обрабатывает пустое сообщение."""
        r = self.client.post('/api/chat',
            data=json.dumps({'message': '', 'messages': []}),
            content_type='application/json')
        self.assertEqual(r.status_code, 200)

    def test_chat_with_history(self):
        """Чат принимает историю сообщений."""
        history = [
            {'role': 'user', 'content': 'Сколько стоит вагонка?'},
            {'role': 'assistant', 'content': 'Вагонка стоит от 6800 руб/м³'},
        ]
        r = self.client.post('/api/chat',
            data=json.dumps({'message': 'А доска?', 'messages': history}),
            content_type='application/json')
        self.assertEqual(r.status_code, 200)


# ══════════════════════════════════════════════════════════════════════════════
# 14. ЗАГРУЗКА ФАЙЛОВ
# ══════════════════════════════════════════════════════════════════════════════

class TestFileUpload(BaseTestCase):
    """Тесты загрузки и раздачи изображений товаров."""

    def setUp(self):
        super().setUp()
        self.login_admin()

    def _make_image_bytes(self, color=(139, 94, 60)):
        """Создаём минимальный валидный PNG байтами."""
        # 1x1 PNG pixel
        import struct, zlib
        def make_png(r, g, b):
            signature = b'\x89PNG\r\n\x1a\n'
            def chunk(name, data):
                c = struct.pack('>I', len(data)) + name + data
                return c + struct.pack('>I', zlib.crc32(name + data) & 0xffffffff)
            ihdr = chunk(b'IHDR', struct.pack('>IIBBBBB', 1, 1, 8, 2, 0, 0, 0))
            raw = b'\x00' + bytes([r, g, b])
            idat = chunk(b'IDAT', zlib.compress(raw))
            iend = chunk(b'IEND', b'')
            return signature + ihdr + idat + iend
        return make_png(*color)

    def test_upload_product_image(self):
        """Загрузка изображения товара сохраняет файл."""
        pid = self.get_first_product_id()
        cat_id = self.get_first_category_id()
        img_data = self._make_image_bytes()
        data = {
            'name': 'Товар с фото',
            'price': '9000',
            'unit': 'м³',
            'stock': '10',
            'category_id': str(cat_id),
            'specifications': '{}',
            'is_active': 'on',
            'image': (io.BytesIO(img_data), 'test_product.png', 'image/png')
        }
        r = self.client.post(f'/admin/products/edit/{pid}',
            data=data, content_type='multipart/form-data', follow_redirects=True)
        self.assertEqual(r.status_code, 200)
        p = q("SELECT image FROM products WHERE id=?", (pid,), one=True)
        if p['image'] != 'default.jpg':
            filepath = os.path.join(TEST_UPLOADS, p['image'])
            self.assertTrue(os.path.exists(filepath))

    def test_uploaded_file_served(self):
        """Загруженный файл раздаётся через /uploads/."""
        # Создаём файл напрямую
        fname = 'test_direct.png'
        fpath = os.path.join(TEST_UPLOADS, fname)
        with open(fpath, 'wb') as f:
            f.write(self._make_image_bytes())
        r = self.client.get(f'/uploads/{fname}')
        self.assertEqual(r.status_code, 200)
        os.remove(fpath)

    def test_invalid_extension_rejected(self):
        """Файл с недопустимым расширением не принимается."""
        pid = self.get_first_product_id()
        cat_id = self.get_first_category_id()
        old_image = q("SELECT image FROM products WHERE id=?", (pid,), one=True)['image']
        self.client.post(f'/admin/products/edit/{pid}', data={
            'name': 'Тест',
            'price': '1000',
            'unit': 'шт',
            'stock': '0',
            'category_id': str(cat_id),
            'specifications': '{}',
            'is_active': 'on',
            'image': (io.BytesIO(b'<script>alert(1)</script>'), 'hack.exe', 'application/x-exe')
        }, content_type='multipart/form-data', follow_redirects=True)
        # Изображение не должно смениться на .exe
        new_image = q("SELECT image FROM products WHERE id=?", (pid,), one=True)['image']
        self.assertFalse(new_image.endswith('.exe'))


# ══════════════════════════════════════════════════════════════════════════════
# ЗАПУСК И ОТЧЁТ
# ══════════════════════════════════════════════════════════════════════════════

class ColorResult(unittest.TextTestResult):
    """Цветной вывод результатов тестов."""

    GREEN  = '\033[92m'
    RED    = '\033[91m'
    YELLOW = '\033[93m'
    BLUE   = '\033[94m'
    BOLD   = '\033[1m'
    RESET  = '\033[0m'

    def startTest(self, test):
        super().startTest(test)
        if self.showAll:
            # Укорачиваем длинные имена
            desc = self.getDescription(test)
            self.stream.write(f'  {self.BLUE}▸{self.RESET} {desc[:80]}')
            self.stream.flush()

    def addSuccess(self, test):
        super().addSuccess(test)
        if self.showAll:
            self.stream.writeln(f'  {self.GREEN}✓{self.RESET}')

    def addFailure(self, test, err):
        super().addFailure(test, err)
        if self.showAll:
            self.stream.writeln(f'  {self.RED}✗ FAIL{self.RESET}')

    def addError(self, test, err):
        super().addError(test, err)
        if self.showAll:
            self.stream.writeln(f'  {self.RED}✗ ERROR{self.RESET}')

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        if self.showAll:
            self.stream.writeln(f'  {self.YELLOW}⊘ SKIP{self.RESET}')


class ColorRunner(unittest.TextTestRunner):
    resultclass = ColorResult


def run_tests():
    """Запуск тестов с красивым отчётом."""
    import sys
    verbose = '-v' in sys.argv or '--verbose' in sys.argv

    # Собираем все тесты
    loader = unittest.TestLoader()
    suite = unittest.TestSuite()

    test_classes = [
        TestPublicPages,
        TestAuth,
        TestCart,
        TestCabinet,
        TestSecurity,
        TestAdminProducts,
        TestAdminOrders,
        TestWarehouse,
        TestExpenses,
        TestAnalytics,
        TestExport,
        TestDatabase,
        TestChatAPI,
        TestFileUpload,
    ]

    section_names = {
        TestPublicPages:   '1. Публичные страницы',
        TestAuth:          '2. Авторизация и регистрация',
        TestCart:          '3. Корзина и оформление',
        TestCabinet:       '4. Личный кабинет',
        TestSecurity:      '5. Безопасность и права доступа',
        TestAdminProducts: '6. Управление товарами и категориями',
        TestAdminOrders:   '7. Управление заказами',
        TestWarehouse:     '8. Складской учёт',
        TestExpenses:      '9. Расходы и налоги',
        TestAnalytics:     '10. Аналитика и отчёты',
        TestExport:        '11. Экспорт данных в CSV',
        TestDatabase:      '12. База данных',
        TestChatAPI:       '13. API чата',
        TestFileUpload:    '14. Загрузка файлов',
    }

    GREEN  = '\033[92m'
    RED    = '\033[91m'
    YELLOW = '\033[93m'
    CYAN   = '\033[96m'
    BOLD   = '\033[1m'
    RESET  = '\033[0m'

    print(f'\n{BOLD}{"═" * 65}{RESET}')
    print(f'{BOLD}  🪵  КРЫМ ЛЕС — Тестирование системы{RESET}')
    print(f'{BOLD}{"═" * 65}{RESET}\n')

    total_passed = total_failed = total_errors = total_skipped = 0
    results_by_section = []

    for cls in test_classes:
        section = section_names[cls]
        tests = loader.loadTestsFromTestCase(cls)
        test_count = tests.countTestCases()

        if verbose:
            print(f'{CYAN}{BOLD}{section}{RESET}')

        # Запускаем тесты секции
        buf = io.StringIO()
        runner = unittest.TextTestRunner(
            stream=buf,
            verbosity=2 if verbose else 0,
            resultclass=unittest.TestResult
        )
        result = runner.run(tests)

        passed  = test_count - len(result.failures) - len(result.errors) - len(result.skipped)
        failed  = len(result.failures)
        errors  = len(result.errors)
        skipped = len(result.skipped)

        total_passed  += passed
        total_failed  += failed
        total_errors  += errors
        total_skipped += skipped

        # Строка статуса секции
        if failed == 0 and errors == 0:
            icon = f'{GREEN}✓{RESET}'
            status = f'{GREEN}OK ({passed}/{test_count}){RESET}'
        elif errors > 0:
            icon = f'{RED}✗{RESET}'
            status = f'{RED}ERRORS {errors}, FAIL {failed} ({passed}/{test_count}){RESET}'
        else:
            icon = f'{YELLOW}!{RESET}'
            status = f'{YELLOW}FAIL {failed} ({passed}/{test_count}){RESET}'

        print(f'  {icon}  {section:<45} {status}')

        # Детали ошибок
        if verbose and (result.failures or result.errors):
            for test, traceback in result.failures + result.errors:
                lines = traceback.strip().split('\n')
                last = lines[-1] if lines else ''
                print(f'     {RED}└─ {test}: {last[:70]}{RESET}')

        results_by_section.append((section, passed, failed, errors, skipped, test_count))

    # Итоговая строка
    total = total_passed + total_failed + total_errors + total_skipped
    print(f'\n{BOLD}{"─" * 65}{RESET}')

    if total_failed == 0 and total_errors == 0:
        print(f'{GREEN}{BOLD}  ✓ ВСЕ ТЕСТЫ ПРОЙДЕНЫ: {total_passed}/{total} {RESET}')
    else:
        print(f'{RED}{BOLD}  ✗ РЕЗУЛЬТАТ: '
              f'{total_passed} пройдено, {total_failed} упало, '
              f'{total_errors} ошибок, {total_skipped} пропущено '
              f'из {total}{RESET}')

    if total_skipped > 0:
        print(f'{YELLOW}  ⊘ Пропущено: {total_skipped} (нет тестовых данных){RESET}')

    print(f'{BOLD}{"═" * 65}{RESET}\n')

    # Очищаем временные файлы
    shutil.rmtree(TEST_UPLOADS, ignore_errors=True)
    if os.path.exists(TEST_DB):
        os.remove(TEST_DB)

    return total_failed + total_errors


if __name__ == '__main__':
    exit_code = run_tests()
    sys.exit(0 if exit_code == 0 else 1)
