# -*- coding: utf-8 -*-
"""
Генерация тестовой базы SQLite «онлайн-магазин утюгов» (ironstore.db).

Создаётся автоматически при первом запуске SQLAI, если файла ещё нет.
Данные детерминированы (фиксированное зерно), в них заложены интересные
закономерности: сезонный рост заказов в ноябре-декабре, связь рейтинга
и цены, разбивка по городам и брендам.
"""
import datetime
import os
import random
import sqlite3

SEED = 20261222

CATEGORIES = [
    ("Классические утюги", "Базовые модели с паром для домашнего использования"),
    ("Паровые станции", "Мощные парогенераторы с бойлером для интенсивной глажки"),
    ("Отпариватели", "Вертикальное отпаривание одежды без гладильной доски"),
    ("Дорожные утюги", "Компактные складные модели для поездок"),
    ("Утюги с генератором пара", "Утюги с отдельным резервуаром и высоким давлением пара"),
    ("Гладильные системы", "Профессиональные комплексы: утюг, станция и доска"),
]

SUPPLIERS = [
    ("ТехноПарт", "Россия"), ("ЕС-Логистик", "Германия"), ("GlobalHome Ltd", "Китай"),
    ("АзиаТрейд", "Китай"), ("Euro Appliances BV", "Нидерланды"), ("Свободный Дом", "Россия"),
    ("KoreaTech Co", "Южная Корея"), ("AlpineTrade", "Австрия"),
]

BRANDS = {
    "Philips": ["5000 Series", "PerfectCare Elite", "IronSpeed 7000", "Azur GC4567", "Dynamiq"],
    "Braun": ["TexStyle 9", "TexStyle 7", "CareStyle 5", "Silk-derm 3", "MultiQuick Steam"],
    "Tefal": ["Ultimate Anti-Calc", "Express Easy", "Turbo Pro", "Protect Smart", "Easycord"],
    "Bosch": ["Serie 8", "Serie 6", "Serie 4", "EasyComfort", "PowerSteam"],
    "Redmond": ["RI-C2xx", "SteamLine", "IronOne", "HomeGlide", "RapidSteam"],
    "Polaris": ["PIR Series", "Titan Glide", "EasyTrack", "SteamBoost", "Ceramic Pro"],
    "Scarlett": ["SC-SI Series", "SteamExpert", "RapidGlide", "EcoSteam", "NeoLift"],
    "VITEK": ["VT-12xx", "SteamPulse", "GlissCare", "IronMaster", "PureSteam"],
    "Braun2": ["IronGlide", "FastSteam", "AutoCare", "GlideMax", "SteamFlex"],
    "Philips2": ["PerfectCare Compact", "SteamGlide Plus", "PowerLife", "Essential Care", "VivaSteam"],
}

SOLES = ["керамика", "нерж. сталь", "тефлон", "титан", "керамика", "нерж. сталь", "сапфир"]
STATUSES = ["доставлен", "доставлен", "доставлен", "доставлен", "в пути", "обрабатывается", "отменён"]
PAYMENTS = ["карта", "карта", "карта", "СБП", "наличные при получении"]

MALE = ["Иван", "Сергей", "Дмитрий", "Алексей", "Андрей", "Михаил", "Николай", "Владимир", "Павел", "Егор",
        "Артём", "Максим", "Кирилл", "Роман", "Олег"]
FEMALE = ["Анна", "Елена", "Мария", "Ольга", "Ирина", "Наталья", "Юлия", "Екатерина", "Светлана", "Дарья",
          "Татьяна", "Александра", "Виктория", "Ксения", "Полина"]
SURNAMES = ["Иванов", "Смирнов", "Кузнецов", "Попов", "Васильев", "Петров", "Соколов", "Михайлов",
            "Новиков", "Фёдоров", "Морозов", "Волков", "Алексеев", "Лебедев", "Семёнов", "Егоров",
            "Павлов", "Козлов", "Степанов", "Николаев"]
CITIES = ["Москва", "Санкт-Петербург", "Новосибирск", "Екатеринбург", "Казань", "Нижний Новгород",
          "Челябинск", "Самара", "Ростов-на-Дону", "Краснодар", "Воронеж", "Пермь", "Волгоград",
          "Саратов", "Тюмень", "Иркутск", "Уфа", "Омск"]

REVIEW_TEXTS = [
    "Отличный утюг, скользит как по маслу, пар держит уверенно.",
    "За свою цену — лучшее приобретение, глажу быстрее вдвое.",
    "Хорошая модель, но подошва быстро покрывается накипью, нужен фильтр.",
    "Мощный пар, даже плотный лён разглаживает с первого прохода.",
    "Лёгкий и удобный, рука не устаёт при долгой глажке.",
    "Ожидал большего: пар слабый, швы приходится допаривать вручную.",
    "Дорожный вариант оправдал себя в командировках, компактный и быстрый.",
    "Паровая станция дорогая, но время глажки сократилось заметно.",
    "Кнопка пара удобная, но кабель коротковат, розетку приходится передвигать.",
    "После полугода использования — никаких нареканий, рекомендую.",
    "Довольна покупкой: подошва царапается мало, чистится легко.",
    "Не понравился дизайн носика, рубашки приходится отпаривать дополнительно.",
]


def _rand_date():
    start = datetime.date(2025, 6, 1)
    end = datetime.date(2026, 12, 21)
    while True:
        d = start + datetime.timedelta(days=random.randint(0, (end - start).days))
        w = {11: 2.2, 12: 2.6}.get(d.month, 1.0)
        if random.random() < w / 2.6:
            return d


def _price_by_category(cat_name):
    if cat_name == "Паровые станции":
        return random.randint(18000, 34000)
    if cat_name == "Гладильные системы":
        return random.randint(24000, 49000)
    if cat_name == "Утюги с генератором пара":
        return random.randint(14000, 26000)
    if cat_name == "Отпариватели":
        return random.randint(5000, 15000)
    if cat_name == "Дорожные утюги":
        return random.randint(1900, 5000)
    return random.randint(2200, 9000)


def ensure_test_db(data_dir, filename="ironstore.db"):
    os.makedirs(data_dir, exist_ok=True)
    path = os.path.join(data_dir, filename)
    if os.path.exists(path):
        return path
    random.seed(SEED)
    conn = sqlite3.connect(path)
    cur = conn.cursor()
    cur.executescript("""
    CREATE TABLE categories (
        id INTEGER PRIMARY KEY,
        name TEXT NOT NULL UNIQUE,
        description TEXT
    );
    CREATE TABLE suppliers (
        id INTEGER PRIMARY KEY,
        name TEXT NOT NULL,
        country TEXT NOT NULL,
        contact_email TEXT
    );
    CREATE TABLE products (
        id INTEGER PRIMARY KEY,
        name TEXT NOT NULL,
        category_id INTEGER NOT NULL REFERENCES categories(id),
        brand TEXT NOT NULL,
        model TEXT NOT NULL,
        price REAL NOT NULL,
        cost REAL NOT NULL,
        stock INTEGER NOT NULL DEFAULT 0,
        power_watt INTEGER,
        steam_power INTEGER,
        sole_type TEXT,
        weight_kg REAL,
        cord_length_m REAL,
        rating REAL,
        supplier_id INTEGER REFERENCES suppliers(id),
        created_at TEXT NOT NULL
    );
    CREATE TABLE customers (
        id INTEGER PRIMARY KEY,
        full_name TEXT NOT NULL,
        email TEXT NOT NULL UNIQUE,
        city TEXT NOT NULL,
        registered_at TEXT NOT NULL
    );
    CREATE TABLE orders (
        id INTEGER PRIMARY KEY,
        customer_id INTEGER NOT NULL REFERENCES customers(id),
        created_at TEXT NOT NULL,
        status TEXT NOT NULL,
        payment_method TEXT NOT NULL,
        total REAL NOT NULL
    );
    CREATE TABLE order_items (
        id INTEGER PRIMARY KEY,
        order_id INTEGER NOT NULL REFERENCES orders(id),
        product_id INTEGER NOT NULL REFERENCES products(id),
        quantity INTEGER NOT NULL,
        unit_price REAL NOT NULL
    );
    CREATE TABLE reviews (
        id INTEGER PRIMARY KEY,
        product_id INTEGER NOT NULL REFERENCES products(id),
        customer_id INTEGER NOT NULL REFERENCES customers(id),
        rating INTEGER NOT NULL,
        text TEXT,
        created_at TEXT NOT NULL
    );
    CREATE INDEX idx_orders_customer ON orders(customer_id);
    CREATE INDEX idx_items_order ON order_items(order_id);
    CREATE INDEX idx_items_product ON order_items(product_id);
    CREATE INDEX idx_reviews_product ON reviews(product_id);
    """)

    cat_ids = {}
    for i, (name, desc) in enumerate(CATEGORIES, 1):
        cur.execute("INSERT INTO categories(id, name, description) VALUES (?,?,?)", (i, name, desc))
        cat_ids[name] = i

    sup_ids = []
    for i, (name, country) in enumerate(SUPPLIERS, 1):
        cur.execute("INSERT INTO suppliers(id, name, country, contact_email) VALUES (?,?,?,?)",
                    (i, name, country, "sales%d@supplier.example.com" % i))
        sup_ids.append(i)

    # Продукты: 60 позиций, цены зависят от категории
    product_ids = []
    cat_names = [c[0] for c in CATEGORIES]
    for pid in range(1, 61):
        brand = random.choice(list(BRANDS.keys()))
        model = random.choice(BRANDS[brand])
        cat_name = random.choice(cat_names)
        price = float(_price_by_category(cat_name))
        cost = round(price * random.uniform(0.52, 0.68), 2)
        rating = round(random.uniform(3.2, 5.0), 1)
        created = _rand_date().isoformat()
        cur.execute(
            "INSERT INTO products(id, name, category_id, brand, model, price, cost, stock, "
            "power_watt, steam_power, sole_type, weight_kg, cord_length_m, rating, supplier_id, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (pid, "%s %s" % (brand.replace("2", ""), model), cat_ids[cat_name],
             brand.replace("2", ""), model, price, cost, random.randint(0, 250),
             random.randint(1400, 3100), random.randint(0, 260), random.choice(SOLES),
             round(random.uniform(0.8, 5.5), 1), round(random.uniform(1.6, 3.0), 1),
             rating, random.choice(sup_ids), created))
        product_ids.append(pid)

    # Клиенты: 150
    customer_ids = []
    for cid_ in range(1, 151):
        female = random.random() < 0.55
        first = random.choice(FEMALE if female else MALE)
        last = random.choice(SURNAMES) + ("а" if female else "")
        cur.execute("INSERT INTO customers(id, full_name, email, city, registered_at) VALUES (?,?,?,?,?)",
                    (cid_, "%s %s" % (first, last), "user%d@mail.example.ru" % cid_,
                     random.choice(CITIES), _rand_date().isoformat()))
        customer_ids.append(cid_)

    # Заказы: 520, сезонный пик в ноябре-декабре
    order_rows = []
    for oid in range(1, 521):
        d = _rand_date()
        status = random.choice(STATUSES)
        cur.execute(
            "INSERT INTO orders(id, customer_id, created_at, status, payment_method, total) "
            "VALUES (?,?,?,?,?,0)",
            (oid, random.choice(customer_ids), d.isoformat(), status, random.choice(PAYMENTS)))
        order_rows.append((oid, status))

    # Позиции заказов: 1–4 товара, скидка 0–15%
    item_id = 0
    for oid, _status in order_rows:
        total = 0.0
        for _ in range(random.randint(1, 4)):
            pid = random.choice(product_ids)
            qty = random.choice([1, 1, 1, 2])
            cur.execute("SELECT price FROM products WHERE id=?", (pid,))
            price = cur.fetchone()[0]
            unit_price = round(price * random.uniform(0.85, 1.0), 2)
            item_id += 1
            cur.execute("INSERT INTO order_items(id, order_id, product_id, quantity, unit_price) "
                        "VALUES (?,?,?,?,?)", (item_id, oid, pid, qty, unit_price))
            total += unit_price * qty
        cur.execute("UPDATE orders SET total=? WHERE id=?", (round(total, 2), oid))

    # Отзывы: 400, склонны к 4–5
    review_id = 0
    for _ in range(400):
        pid = random.choice(product_ids)
        cid_ = random.choice(customer_ids)
        rating = random.choice([5, 5, 5, 4, 4, 4, 4, 3, 3, 2, 1])
        review_id += 1
        cur.execute("INSERT INTO reviews(id, product_id, customer_id, rating, text, created_at) "
                    "VALUES (?,?,?,?,?,?)",
                    (review_id, pid, cid_, rating, random.choice(REVIEW_TEXTS),
                     _rand_date().isoformat()))

    conn.commit()
    conn.close()
    return path


if __name__ == "__main__":
    base = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
    os.makedirs(base, exist_ok=True)
    print("Создана база:", ensure_test_db(base))
