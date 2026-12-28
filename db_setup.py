"""
Database setup script for Multi-Dialect SQL Tuning Lab (Oracle / Dameng DM8 / MySQL).
Generates a realistic ~102,000-row built-in SQLite database with all 8 enterprise tables
matching dm8_init.sql so all 10 core labs and 6 Hint labs work out-of-the-box.
"""
import json
import os
import random
import sqlite3
from datetime import datetime, timedelta

DB_PATH = os.environ.get(
    "SQLITE_DB_PATH",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "tuning_lab.db"),
)

DEFAULT_INDEXES = [
    ("idx_orders_date", "orders", "order_date"),
    ("idx_orders_cust", "orders", "cust_id"),
    ("idx_orders_status_date", "orders", "status, order_date"),
    ("idx_oitems_order", "order_items", "order_id"),
    ("idx_oitems_prod", "order_items", "prod_id"),
    ("idx_products_supp", "products", "supplier_id"),
    ("idx_customers_tier", "customers", "tier"),
    ("idx_emp_dept", "emp", "deptno"),
    ("idx_tobj_owner", "t_objects", "owner"),
    ("idx_tobj_name", "t_objects", "object_name"),
]


def _is_schema_complete(db_path: str) -> bool:
    if not os.path.exists(db_path):
        return False
    try:
        conn = sqlite3.connect(db_path)
        cur = conn.cursor()
        cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
        tables = {r[0].lower() for r in cur.fetchall()}
        required = {
            "dept",
            "emp",
            "suppliers",
            "customers",
            "products",
            "orders",
            "order_items",
            "t_objects",
            "_meta_table_stats",
            "_meta_col_stats",
        }
        if not required.issubset(tables):
            conn.close()
            return False
        cur.execute("PRAGMA table_info(orders)")
        ord_cols = {r[1].lower() for r in cur.fetchall()}
        conn.close()
        return "pay_type" in ord_cols
    except Exception:
        return False


def init_database(force_rebuild: bool = False) -> str:
    if not force_rebuild and _is_schema_complete(DB_PATH):
        return DB_PATH

    if os.path.exists(DB_PATH):
        try:
            os.remove(DB_PATH)
        except OSError:
            pass

    os.makedirs(os.path.dirname(os.path.abspath(DB_PATH)), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("PRAGMA journal_mode = WAL;")
    cur.execute("PRAGMA synchronous = NORMAL;")

    cur.executescript("""
    CREATE TABLE dept (
        deptno INTEGER PRIMARY KEY,
        dname  TEXT NOT NULL,
        loc    TEXT NOT NULL
    );

    CREATE TABLE emp (
        empno    INTEGER PRIMARY KEY,
        ename    TEXT NOT NULL,
        job      TEXT NOT NULL,
        mgr      INTEGER,
        hiredate TEXT NOT NULL,
        sal      REAL NOT NULL,
        comm     REAL,
        deptno   INTEGER NOT NULL
    );

    CREATE TABLE suppliers (
        supplier_id   INTEGER PRIMARY KEY,
        supplier_name TEXT NOT NULL,
        country       TEXT NOT NULL,
        rating        INTEGER NOT NULL,
        lead_days     INTEGER NOT NULL
    );

    CREATE TABLE customers (
        cust_id        INTEGER PRIMARY KEY,
        cust_name      TEXT NOT NULL,
        tier           TEXT NOT NULL,
        region         TEXT NOT NULL,
        city           TEXT NOT NULL,
        credit_score   INTEGER NOT NULL,
        account_mgr_id INTEGER,
        created_at     TEXT NOT NULL
    );

    CREATE TABLE products (
        prod_id     INTEGER PRIMARY KEY,
        prod_name   TEXT NOT NULL,
        category    TEXT NOT NULL,
        supplier_id INTEGER NOT NULL,
        cost_price  REAL NOT NULL,
        unit_price  REAL NOT NULL
    );

    CREATE TABLE orders (
        order_id      INTEGER PRIMARY KEY,
        cust_id       INTEGER NOT NULL,
        prod_id       INTEGER NOT NULL,
        status        TEXT NOT NULL,
        order_date    TEXT NOT NULL,
        amount        REAL NOT NULL,
        channel       TEXT NOT NULL,
        pay_type      TEXT NOT NULL,
        warehouse_id  INTEGER NOT NULL,
        discount_rate REAL NOT NULL,
        remark        TEXT
    );

    CREATE TABLE order_items (
        item_id        INTEGER PRIMARY KEY,
        order_id       INTEGER NOT NULL,
        prod_id        INTEGER NOT NULL,
        qty            INTEGER NOT NULL,
        unit_price     REAL NOT NULL,
        subtotal       REAL NOT NULL,
        warehouse_code TEXT NOT NULL
    );

    CREATE TABLE t_objects (
        object_id   INTEGER PRIMARY KEY,
        owner       TEXT NOT NULL,
        object_name TEXT NOT NULL,
        object_type TEXT NOT NULL,
        status      TEXT NOT NULL,
        created     TEXT NOT NULL
    );

    CREATE TABLE _meta_table_stats (
        table_name  TEXT PRIMARY KEY,
        num_rows    INTEGER,
        blocks      INTEGER,
        avg_row_len INTEGER,
        description TEXT
    );

    CREATE TABLE _meta_col_stats (
        table_name     TEXT,
        column_name    TEXT,
        num_distinct   INTEGER,
        selectivity    REAL,
        null_count     INTEGER,
        histogram_type TEXT,
        top_values     TEXT,
        PRIMARY KEY (table_name, column_name)
    );
    """)

    rng = random.Random(20260101)

    # 1. DEPT (12 rows)
    depts = [
        (10, "ACCOUNTING", "BEIJING"),
        (20, "RESEARCH", "SHANGHAI"),
        (30, "SALES", "SHENZHEN"),
        (40, "OPERATIONS", "HANGZHOU"),
        (50, "DBA_CORE", "HANGZHOU"),
        (60, "CLOUD_INFRA", "BEIJING"),
        (70, "DATA_PLATFORM", "SHANGHAI"),
        (80, "SECURITY", "SHENZHEN"),
        (90, "FINTECH", "SHANGHAI"),
        (100, "AI_LAB", "BEIJING"),
        (110, "SUPPORT", "CHENGDU"),
        (120, "MARKETING", "GUANGZHOU"),
    ]
    cur.executemany("INSERT INTO dept VALUES (?, ?, ?)", depts)

    # 2. SUPPLIERS (200 rows)
    countries = ["CHINA", "USA", "GERMANY", "JAPAN", "SINGAPORE"]
    supp_rows = []
    for i in range(1, 201):
        supp_rows.append((
            i,
            f"SUPPLIER_{i:04d}",
            countries[i % 5],
            (i % 5) + 1,
            ((i * 3) % 21) + 2,
        ))
    cur.executemany("INSERT INTO suppliers VALUES (?, ?, ?, ?, ?)", supp_rows)

    # 3. EMP (1,500 rows)
    jobs = ["CLERK", "SALESMAN", "MANAGER", "ANALYST", "DBA", "ARCHITECT", "ENGINEER"]
    first_names = ["ZHANG", "LI", "WANG", "ZHAO", "CHEN", "LIU", "YANG", "HUANG", "ZHOU", "WU", "LIN", "XU"]
    emp_rows = []
    base_date = datetime(2018, 1, 1)
    for i in range(1, 1501):
        deptno = depts[rng.randrange(len(depts))][0]
        job = rng.choice(jobs)
        sal = round(rng.uniform(4500, 42000), 2)
        comm = round(rng.uniform(500, 5000), 2) if job == "SALESMAN" else None
        hdate = (base_date + timedelta(days=rng.randint(0, 2800))).strftime("%Y-%m-%d")
        mgr = rng.randint(1, 50) if i > 50 else None
        ename = f"{rng.choice(first_names)}_{i:04d}"
        emp_rows.append((1000 + i, ename, job, mgr, hdate, sal, comm, deptno))
    cur.executemany("INSERT INTO emp VALUES (?, ?, ?, ?, ?, ?, ?, ?)", emp_rows)

    # 4. CUSTOMERS (5,000 rows, skewed tier: 88% STANDARD, 9% GOLD, 3% VIP)
    regions = ["EAST", "NORTH", "SOUTH", "WEST", "CENTRAL"]
    cities = ["SHANGHAI", "BEIJING", "SHENZHEN", "HANGZHOU", "CHENGDU", "WUHAN", "NANJING", "GUANGZHOU"]
    cust_rows = []
    for i in range(1, 5001):
        r = rng.random()
        if r < 0.03:
            tier = "VIP"
        elif r < 0.12:
            tier = "GOLD"
        else:
            tier = "STANDARD"
        region = rng.choice(regions)
        city = rng.choice(cities)
        credit_score = 500 + ((i * 13) % 350)
        mgr_id = 1001 + (i % 200)
        cdate = (datetime(2021, 1, 1) + timedelta(days=rng.randint(0, 1800))).strftime("%Y-%m-%d")
        cust_rows.append((i, f"CUST_{tier}_{i:05d}", tier, region, city, credit_score, mgr_id, cdate))
    cur.executemany("INSERT INTO customers VALUES (?, ?, ?, ?, ?, ?, ?, ?)", cust_rows)

    # 5. PRODUCTS (800 rows)
    categories = ["DATABASE", "SERVER", "STORAGE", "NETWORK", "SECURITY", "ANALYTICS", "CLOUD", "LICENSE"]
    prod_rows = []
    for i in range(1, 801):
        cat = rng.choice(categories)
        supp_id = ((i * 7) % 200) + 1
        price = round(rng.uniform(99, 19999), 2)
        cost = round(price * rng.uniform(0.45, 0.8), 2)
        prod_rows.append((i, f"{cat}_PROD_{i:04d}", cat, supp_id, cost, price))
    cur.executemany("INSERT INTO products VALUES (?, ?, ?, ?, ?, ?)", prod_rows)

    # 6. ORDERS (50,000 rows, skewed status: 82% COMPLETED, 12% SHIPPED, 4% PENDING, 2% CANCELLED)
    channels = ["WEB", "APP", "API", "PARTNER"]
    pay_types = ["ALIPAY", "WECHAT", "BANK_CARD", "WIRE", "CREDIT"]
    order_rows = []
    start_ord = datetime(2023, 1, 1)
    for i in range(1, 50001):
        cust_id = rng.randint(1, 5000)
        prod_id = rng.randint(1, 800)
        r = rng.random()
        if r < 0.82:
            status = "COMPLETED"
        elif r < 0.94:
            status = "SHIPPED"
        elif r < 0.98:
            status = "PENDING"
        else:
            status = "CANCELLED"
        odate = (start_ord + timedelta(days=rng.randint(0, 1400))).strftime("%Y-%m-%d")
        amount = round(rng.uniform(50, 25000), 2)
        channel = rng.choice(channels)
        pay_type = pay_types[i % 5]
        wh_id = (i % 12) + 1
        disc = round(0.80 + (i % 21) / 100.0, 2)
        remark = "VIP_EXPRESS_ORDER" if (cust_id % 97 == 0) else f"ORD_NOTE_{i % 500}"
        order_rows.append((i, cust_id, prod_id, status, odate, amount, channel, pay_type, wh_id, disc, remark))
    cur.executemany("INSERT INTO orders VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", order_rows)

    # 7. ORDER_ITEMS (25,000 rows)
    wh_codes = ["WH_EAST", "WH_NORTH", "WH_SOUTH", "WH_WEST", "WH_CENTRAL", "WH_OVERSEAS"]
    oitem_rows = []
    for i in range(1, 25001):
        ord_id = ((i * 41) % 50000) + 1
        prod_id = ((i * 23) % 800) + 1
        qty = (i % 10) + 1
        uprice = round(100 + ((i * 313) % 5000), 2)
        sub = round(qty * uprice, 2)
        wh = wh_codes[i % 6]
        oitem_rows.append((i, ord_id, prod_id, qty, uprice, sub, wh))
    cur.executemany("INSERT INTO order_items VALUES (?, ?, ?, ?, ?, ?, ?)", oitem_rows)

    # 8. T_OBJECTS (20,000 rows, classic skewed DBA_OBJECTS distribution)
    obj_types = ["TABLE", "INDEX", "VIEW", "SYNONYM", "PACKAGE", "PROCEDURE", "TRIGGER", "SEQUENCE"]
    tobj_rows = []
    for i in range(1, 20001):
        r = rng.random()
        if r < 0.42:
            owner = "SYS"
        elif r < 0.80:
            owner = "PUBLIC"
        elif r < 0.92:
            owner = "APP_CORE"
        elif r < 0.97:
            owner = "SYSMAN"
        elif r < 0.992:
            owner = "SYSTEM"
        else:
            owner = "SCOTT"
        otype = rng.choice(obj_types)
        status = "VALID" if rng.random() < 0.97 else "INVALID"
        cdate = (datetime(2020, 1, 1) + timedelta(days=rng.randint(0, 2000))).strftime("%Y-%m-%d")
        prefix = "SEQ_" if (i % 130 == 0) else f"{otype[:3]}_"
        oname = f"{prefix}{owner}_{i:06d}"
        tobj_rows.append((i, owner, oname, otype, status, cdate))
    cur.executemany("INSERT INTO t_objects VALUES (?, ?, ?, ?, ?, ?)", tobj_rows)

    for idx_name, tbl, cols in DEFAULT_INDEXES:
        cur.execute(f"CREATE INDEX {idx_name} ON {tbl}({cols});")

    table_meta = [
        ("orders", 50000, 680, 112, "核心订单大表（5万行），status 高度倾斜（COMPLETED 82% / CANCELLED 2%）"),
        ("order_items", 25000, 340, 74, "订单明细大表（2.5万行），用于大表 Hash/NL 与四表星型关联演练"),
        ("t_objects", 20000, 290, 108, "经典 DBA_OBJECTS 模拟表（2万行），owner 严重倾斜（SYS 42% / SCOTT 0.8%）"),
        ("customers", 5000, 72, 96, "客户维表（5千行），tier 倾斜（STANDARD 88% / VIP 3%）"),
        ("emp", 1500, 24, 76, "经典 SCOTT.EMP 扩展员工表（1500行），用于自连接与分析函数演练"),
        ("products", 800, 14, 78, "商品维表（800行，含 supplier_id 关联 suppliers）"),
        ("suppliers", 200, 5, 64, "供应商小维表（200行，4表星型关联驱动表）"),
        ("dept", 12, 2, 42, "部门小表（12行）"),
    ]
    cur.executemany("INSERT INTO _meta_table_stats VALUES (?, ?, ?, ?, ?)", table_meta)

    for tbl, num_rows, _, _, _ in table_meta:
        cur.execute(f"PRAGMA table_info({tbl})")
        cols = [row[1] for row in cur.fetchall()]
        for col in cols:
            cur.execute(f"SELECT COUNT(DISTINCT {col}), SUM(CASE WHEN {col} IS NULL THEN 1 ELSE 0 END) FROM {tbl}")
            ndv, nulls = cur.fetchone()
            ndv = ndv or 0
            nulls = nulls or 0
            sel = round((ndv / num_rows) * 100, 4) if num_rows > 0 else 0.0
            cur.execute(f"SELECT {col}, COUNT(*) c FROM {tbl} GROUP BY {col} ORDER BY c DESC LIMIT 5")
            top_vals = [{"value": str(v), "count": c, "pct": round(c * 100.0 / num_rows, 2)} for v, c in cur.fetchall()]
            if ndv <= 15 and top_vals and top_vals[0]["pct"] > 35:
                hist = "FREQUENCY (数据倾斜)"
            elif ndv < num_rows * 0.2:
                hist = "HEIGHT BALANCED"
            else:
                hist = "NONE (均匀/高基数)"
            cur.execute(
                "INSERT INTO _meta_col_stats VALUES (?, ?, ?, ?, ?, ?, ?)",
                (tbl, col, ndv, sel, nulls, hist, json.dumps(top_vals, ensure_ascii=False)),
            )

    cur.execute("ANALYZE;")
    conn.commit()
    conn.close()
    return DB_PATH


def reset_indexes() -> None:
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT name FROM sqlite_master WHERE type='index' AND sql IS NOT NULL;")
    for (idx_name,) in cur.fetchall():
        cur.execute(f"DROP INDEX IF EXISTS {idx_name};")
    for idx_name, tbl, cols in DEFAULT_INDEXES:
        cur.execute(f"CREATE INDEX IF NOT EXISTS {idx_name} ON {tbl}({cols});")
    cur.execute("ANALYZE;")
    conn.commit()
    conn.close()


if __name__ == "__main__":
    path = init_database(force_rebuild=True)
    print(f"Database initialized at: {path}")
