"""
Multi-Database Connection & Execution Adapters for SQL Tuning Lab.
Supports:
  - Built-in Offline SQLite (zero-config, works immediately on Cloud Run in Oracle / DM8 / MySQL modes)
  - User-supplied Oracle (via python-oracledb thin mode)
  - User-supplied Dameng DM8 (via dmPython)
  - User-supplied MySQL 8.0+ (via PyMySQL)
"""
import hashlib
import json
import random
import re
import sqlite3
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Tuple

from db_setup import DB_PATH, DEFAULT_INDEXES, init_database, reset_indexes
from dialect_data import (
    adapt_plan_for_dialect,
    apply_offline_hint_simulation,
    normalize_dialect,
)
from plan_engine import (
    audit_sql,
    execute_index_ddl as sqlite_execute_index_ddl,
    get_schema_and_stats as sqlite_get_schema,
    run_sql_benchmark as sqlite_run_benchmark,
)

FORBIDDEN_SQL = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP\s+TABLE|DROP\s+SCHEMA|DROP\s+DATABASE|ALTER|TRUNCATE|GRANT|REVOKE|CREATE\s+TABLE|CREATE\s+USER|SHUTDOWN|ATTACH|DETACH|PRAGMA|VACUUM)\b",
    re.IGNORECASE,
)

ALLOWED_TABLES = {
    "ORDERS",
    "ORDER_ITEMS",
    "CUSTOMERS",
    "PRODUCTS",
    "SUPPLIERS",
    "EMP",
    "DEPT",
    "T_OBJECTS",
}

TABLE_DESCS = {
    "ORDERS": "核心订单大表，STATUS 高度倾斜（COMPLETED 82% / CANCELLED 2%）",
    "ORDER_ITEMS": "订单明细大表，用于多表 Hash/NL 与星型关联演练",
    "T_OBJECTS": "经典 DBA_OBJECTS 模拟表，OWNER 严重倾斜（SYS 42% / SCOTT 0.8%）",
    "CUSTOMERS": "客户维表，TIER 倾斜（STANDARD 88% / VIP 3%）",
    "EMP": "经典 SCOTT.EMP 扩展员工表，用于自连接与分析函数演练",
    "PRODUCTS": "商品维表（含 SUPPLIER_ID 外键）",
    "SUPPLIERS": "供应商小维表（4表星型关联驱动表）",
    "DEPT": "部门小表（12行）",
}

DM_OP_MAP = {
    "CSCN2": ("TABLE ACCESS FULL", "danger", "全表扫描（顺序读取整表数据页；大表需检查索引）"),
    "SSEK2": ("INDEX RANGE / UNIQUE SCAN", "good", "✅ 二级索引精准定位扫描（高效！）"),
    "CSEK2": ("INDEX UNIQUE / CLUSTER SCAN", "good", "✅ 聚簇索引/主键精准定位（极快！）"),
    "SSCN": ("INDEX FAST FULL SCAN", "good", "✅ 索引全扫描/覆盖索引扫描（无需回表！）"),
    "BLKUP2": ("TABLE ACCESS BY INDEX ROWID", "warn", "二次回表（可用覆盖索引消除）"),
    "NEST LOOP INNER JOIN2": ("NESTED LOOPS", "good", "嵌套循环连接"),
    "NEST LOOP LEFT JOIN2": ("NESTED LOOPS OUTER", "good", "嵌套循环外连接"),
    "NEST LOOP ANTI JOIN2": ("NESTED LOOPS ANTI", "good", "✅ 嵌套循环反连接"),
    "NEST LOOP INDEX JOIN2": ("NESTED LOOPS (INDEX)", "good", "✅ 索引嵌套循环连接"),
    "HASH2 INNER JOIN": ("HASH JOIN", "good", "哈希连接"),
    "HASH2 LEFT JOIN": ("HASH JOIN OUTER", "good", "哈希外连接"),
    "HASH2 LEFT ANTI JOIN": ("HASH JOIN ANTI", "good", "哈希反连接"),
    "HASH2 RIGHT ANTI JOIN": ("HASH JOIN ANTI", "good", "哈希反连接"),
    "SLCT2": ("FILTER", "warn", "过滤算子"),
    "SORT3": ("SORT ORDER BY", "warn", "排序算子"),
    "TOP2": ("COUNT STOPKEY", "good", "分页/LIMIT 截断算子"),
    "HAGR2": ("HASH GROUP BY", "good", "哈希分组聚合"),
    "SAGR2": ("SORT GROUP BY", "good", "流式分组聚合"),
    "AFUN": ("WINDOW SORT", "good", "✅ 窗口分析函数算子"),
    "SPL2": ("SUBQUERY / FILTER LOOP", "danger", "⚠️ 关联/标量子查询循环算子"),
    "NSET2": ("SELECT STATEMENT", "good", "结果集输出根节点"),
}

# In-memory ring buffer for recent offline SQL runs (for the Monitor tab in offline mode)
RECENT_OFFLINE_HISTORY: List[Dict[str, Any]] = []


def _record_offline_history(sql: str, elapsed_ms: float):
    RECENT_OFFLINE_HISTORY.insert(0, {
        "finish_time": datetime.now().strftime("%H:%M:%S"),
        "time_ms": round(float(elapsed_ms), 2),
        "sql_text": re.sub(r"\s+", " ", sql).strip()[:180],
    })
    del RECENT_OFFLINE_HISTORY[25:]


def _compute_sig(columns: List[str], rows: List[Tuple[Any, ...]], order_sensitive: bool = False) -> str:
    norm_rows = []
    for r in rows:
        norm_r = tuple(
            round(float(v), 4) if isinstance(v, float) else ("" if v is None else str(v).strip())
            for v in r
        )
        norm_rows.append(norm_r)
    if not order_sensitive:
        norm_rows.sort()
    payload = json.dumps({"cols": len(columns), "rows": norm_rows}, ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _validate_read_sql(sql: str) -> Tuple[bool, str]:
    s = (sql or "").strip().rstrip(";").strip()
    if not s:
        return False, "SQL 不能为空"
    if FORBIDDEN_SQL.search(s):
        return False, "安全限制：仅支持 SELECT / WITH 查询（索引请通过上方索引面板管理）"
    clean_head = re.sub(r"/\*.*?\*/", "", s, flags=re.DOTALL).strip()
    if not re.match(r"^(SELECT|WITH)\b", clean_head, re.IGNORECASE):
        return False, "仅支持 SELECT 或 WITH (CTE) 查询语句"
    return True, s


def normalize_db_config(db_cfg: Dict[str, Any] = None) -> Dict[str, Any]:
    cfg = db_cfg if isinstance(db_cfg, dict) else {}
    mode = str(cfg.get("mode", "sqlite")).strip().lower()
    if mode not in ("sqlite", "oracle", "dm8", "mysql"):
        mode = "sqlite"
    return {
        "mode": mode,
        "host": str(cfg.get("host", "")).strip(),
        "port": int(cfg.get("port") or (1521 if mode == "oracle" else 5236 if mode == "dm8" else 3306)),
        "user": str(cfg.get("user", "")).strip(),
        "password": str(cfg.get("password", "")),
        "database": str(cfg.get("database", "")).strip(),       # MySQL database
        "service_name": str(cfg.get("service_name", "")).strip(),  # Oracle service_name / SID
        "schema": str(cfg.get("schema", "SQL_LAB")).strip().upper() or "SQL_LAB",  # Oracle/DM8 schema
    }


def _safe_ident(name: str) -> str:
    if not re.match(r"^[A-Za-z_][A-Za-z0-9_$#]{0,60}$", name or ""):
        raise ValueError(f"非法标识符: {name}")
    return name


# ==================== CONNECTORS ====================

def _connect_oracle(cfg: Dict[str, Any]):
    try:
        import oracledb
    except ImportError:
        raise RuntimeError("服务端未安装 python-oracledb 驱动")
    dsn = f"{cfg['host']}:{cfg['port']}/{cfg['service_name'] or 'ORCL'}"
    conn = oracledb.connect(user=cfg["user"], password=cfg["password"], dsn=dsn)
    if cfg.get("schema") and cfg["schema"].upper() != cfg["user"].upper():
        cur = conn.cursor()
        try:
            cur.execute(f"ALTER SESSION SET CURRENT_SCHEMA = {_safe_ident(cfg['schema'])}")
        finally:
            cur.close()
    return conn


def _connect_dm8(cfg: Dict[str, Any]):
    try:
        import dmPython
    except ImportError:
        raise RuntimeError("当前运行环境未安装 dmPython 驱动（Cloud Run 容器版请确认已打包 dmPython 或改用内置达梦模拟模式）")
    conn = dmPython.connect(
        user=cfg["user"],
        password=cfg["password"],
        server=cfg["host"],
        port=int(cfg["port"]),
        autoCommit=True,
    )
    if cfg.get("schema"):
        cur = conn.cursor()
        try:
            cur.execute(f"SET SCHEMA {_safe_ident(cfg['schema'])}")
        except Exception:
            pass
        finally:
            cur.close()
    return conn


def _connect_mysql(cfg: Dict[str, Any]):
    try:
        import pymysql
    except ImportError:
        raise RuntimeError("服务端未安装 PyMySQL 驱动")
    return pymysql.connect(
        host=cfg["host"],
        port=int(cfg["port"]),
        user=cfg["user"],
        password=cfg["password"],
        database=cfg["database"] or None,
        charset="utf8mb4",
        connect_timeout=8,
        read_timeout=20,
        write_timeout=20,
        autocommit=True,
    )


# ==================== TEST CONNECTION ====================

def test_connection(db_cfg: Dict[str, Any]) -> Dict[str, Any]:
    cfg = normalize_db_config(db_cfg)
    mode = cfg["mode"]
    if mode == "sqlite":
        init_database(False)
        return {"ok": True, "schema_ready": True, "message": "内置离线模拟库已就绪（8张表 · 10.2万行）"}

    if not cfg["host"] or not cfg["user"]:
        return {"ok": False, "error": "请填写完整的服务器地址和用户名"}

    try:
        if mode == "oracle":
            conn = _connect_oracle(cfg)
            cur = conn.cursor()
            cur.execute("SELECT banner FROM v$version WHERE ROWNUM = 1")
            ver_row = cur.fetchone()
            ver = ver_row[0] if ver_row else "Oracle Database"
            owner = (cfg["schema"] or cfg["user"]).upper()
            cur.execute("SELECT COUNT(*) FROM all_tables WHERE owner = :1 AND table_name IN ('ORDERS','T_OBJECTS','CUSTOMERS','ORDER_ITEMS')", [owner])
            cnt = cur.fetchone()[0]
            cur.close()
            conn.close()
            return {"ok": True, "schema_ready": cnt >= 4, "message": f"Oracle 连接成功：{ver[:60]} (Schema={owner})"}

        if mode == "dm8":
            conn = _connect_dm8(cfg)
            cur = conn.cursor()
            cur.execute("SELECT ID_CODE FROM DUAL")
            ver = str(cur.fetchone()[0])
            owner = cfg["schema"].upper()
            cur.execute(f"SELECT COUNT(*) FROM ALL_TABLES WHERE OWNER = '{_safe_ident(owner)}' AND TABLE_NAME IN ('ORDERS','T_OBJECTS','CUSTOMERS','ORDER_ITEMS')")
            cnt = cur.fetchone()[0]
            cur.close()
            conn.close()
            return {"ok": True, "schema_ready": cnt >= 4, "message": f"达梦 DM8 连接成功：{ver[:60]} (Schema={owner})"}

        if mode == "mysql":
            conn = _connect_mysql(cfg)
            cur = conn.cursor()
            cur.execute("SELECT VERSION()")
            ver = cur.fetchone()[0]
            db_name = cfg["database"]
            cnt = 0
            if db_name:
                cur.execute(
                    "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = %s AND UPPER(table_name) IN ('ORDERS','T_OBJECTS','CUSTOMERS','ORDER_ITEMS')",
                    (db_name,),
                )
                cnt = cur.fetchone()[0]
            cur.close()
            conn.close()
            return {"ok": True, "schema_ready": cnt >= 4, "message": f"MySQL 连接成功：v{ver} (DB={db_name or '未指定'})"}
    except Exception as e:
        return {"ok": False, "error": f"{mode.upper()} 连接失败：{e}"}

    return {"ok": False, "error": "不支持的数据源类型"}


# ==================== AUTO-INIT LAB TABLES FOR USER'S DB ====================

def _generate_seed_data(scale: str = "medium") -> Dict[str, List[Tuple]]:
    """Generate deterministic seed rows for initializing user's Oracle / DM8 / MySQL lab."""
    rng = random.Random(20260101)
    n_ord = 20000 if scale == "medium" else 10000
    n_oi = 10000 if scale == "medium" else 5000
    n_obj = 10000 if scale == "medium" else 5000
    n_cust = 3000
    n_emp = 1000
    n_prod = 500
    n_supp = 200

    dept = [
        (10, "ACCOUNTING", "BEIJING"), (20, "RESEARCH", "SHANGHAI"), (30, "SALES", "SHENZHEN"),
        (40, "OPERATIONS", "HANGZHOU"), (50, "DBA_CORE", "HANGZHOU"), (60, "CLOUD_INFRA", "BEIJING"),
        (70, "DATA_PLATFORM", "SHANGHAI"), (80, "SECURITY", "SHENZHEN"), (90, "FINTECH", "SHANGHAI"),
        (100, "AI_LAB", "BEIJING"), (110, "SUPPORT", "CHENGDU"), (120, "MARKETING", "GUANGZHOU"),
    ]
    countries = ["CHINA", "USA", "GERMANY", "JAPAN", "SINGAPORE"]
    suppliers = [(i, f"SUPPLIER_{i:04d}", countries[i % 5], (i % 5) + 1, ((i * 3) % 21) + 2) for i in range(1, n_supp + 1)]

    jobs = ["CLERK", "SALESMAN", "MANAGER", "ANALYST", "DBA", "ARCHITECT", "ENGINEER"]
    names = ["ZHANG", "LI", "WANG", "ZHAO", "CHEN", "LIU"]
    base_d = datetime(2018, 1, 1)
    emp = []
    for i in range(1, n_emp + 1):
        job = rng.choice(jobs)
        emp.append((
            1000 + i, f"{rng.choice(names)}_{i:04d}", job,
            rng.randint(1, 50) if i > 50 else None,
            (base_d + timedelta(days=rng.randint(0, 2600))).strftime("%Y-%m-%d"),
            round(rng.uniform(4500, 42000), 2),
            round(rng.uniform(500, 5000), 2) if job == "SALESMAN" else None,
            dept[rng.randrange(len(dept))][0],
        ))

    regions = ["EAST", "NORTH", "SOUTH", "WEST", "CENTRAL"]
    cities = ["SHANGHAI", "BEIJING", "SHENZHEN", "HANGZHOU", "CHENGDU", "WUHAN", "NANJING", "GUANGZHOU"]
    customers = []
    for i in range(1, n_cust + 1):
        r = rng.random()
        tier = "VIP" if r < 0.03 else ("GOLD" if r < 0.12 else "STANDARD")
        customers.append((
            i, f"CUST_{tier}_{i:05d}", tier, rng.choice(regions), rng.choice(cities),
            500 + ((i * 13) % 350), 1001 + (i % 200),
            (datetime(2021, 1, 1) + timedelta(days=rng.randint(0, 1800))).strftime("%Y-%m-%d"),
        ))

    cats = ["DATABASE", "SERVER", "STORAGE", "NETWORK", "SECURITY", "ANALYTICS", "CLOUD", "LICENSE"]
    products = []
    for i in range(1, n_prod + 1):
        cat = rng.choice(cats)
        price = round(rng.uniform(99, 19999), 2)
        products.append((i, f"{cat}_PROD_{i:04d}", cat, ((i * 7) % n_supp) + 1, round(price * 0.65, 2), price))

    channels = ["WEB", "APP", "API", "PARTNER"]
    pays = ["ALIPAY", "WECHAT", "BANK_CARD", "WIRE", "CREDIT"]
    orders = []
    for i in range(1, n_ord + 1):
        cid = rng.randint(1, n_cust)
        r = rng.random()
        st = "COMPLETED" if r < 0.82 else ("SHIPPED" if r < 0.94 else ("PENDING" if r < 0.98 else "CANCELLED"))
        orders.append((
            i, cid, rng.randint(1, n_prod), st,
            (datetime(2023, 1, 1) + timedelta(days=rng.randint(0, 1400))).strftime("%Y-%m-%d"),
            round(rng.uniform(50, 25000), 2), rng.choice(channels), pays[i % 5],
            (i % 12) + 1, round(0.80 + (i % 21) / 100.0, 2),
            "VIP_EXPRESS_ORDER" if cid % 97 == 0 else f"ORD_NOTE_{i % 500}",
        ))

    whs = ["WH_EAST", "WH_NORTH", "WH_SOUTH", "WH_WEST", "WH_CENTRAL", "WH_OVERSEAS"]
    order_items = [
        (i, ((i * 41) % n_ord) + 1, ((i * 23) % n_prod) + 1, (i % 10) + 1,
         round(100 + ((i * 313) % 5000), 2), round(((i % 10) + 1) * (100 + ((i * 313) % 5000)), 2), whs[i % 6])
        for i in range(1, n_oi + 1)
    ]

    otypes = ["TABLE", "INDEX", "VIEW", "SYNONYM", "PACKAGE", "PROCEDURE", "TRIGGER", "SEQUENCE"]
    t_objects = []
    for i in range(1, n_obj + 1):
        r = rng.random()
        owner = "SYS" if r < 0.42 else ("PUBLIC" if r < 0.80 else ("APP_CORE" if r < 0.92 else ("SYSMAN" if r < 0.97 else ("SYSTEM" if r < 0.992 else "SCOTT"))))
        ot = rng.choice(otypes)
        prefix = "SEQ_" if (i % 130 == 0) else f"{ot[:3]}_"
        t_objects.append((
            i, owner, f"{prefix}{owner}_{i:06d}", ot,
            "VALID" if rng.random() < 0.97 else "INVALID",
            (datetime(2020, 1, 1) + timedelta(days=rng.randint(0, 2000))).strftime("%Y-%m-%d"),
        ))

    return {
        "dept": dept, "suppliers": suppliers, "emp": emp, "customers": customers,
        "products": products, "orders": orders, "order_items": order_items, "t_objects": t_objects,
    }


def init_lab_schema(db_cfg: Dict[str, Any]) -> Dict[str, Any]:
    cfg = normalize_db_config(db_cfg)
    mode = cfg["mode"]
    if mode == "sqlite":
        init_database(force_rebuild=True)
        return {"ok": True, "message": "内置离线模拟库已重新初始化（8张表 · 10.2万行）"}

    seed = _generate_seed_data("medium")
    ddls = [
        ("dept", "CREATE TABLE dept (deptno INT PRIMARY KEY, dname VARCHAR(50) NOT NULL, loc VARCHAR(50) NOT NULL)"),
        ("suppliers", "CREATE TABLE suppliers (supplier_id INT PRIMARY KEY, supplier_name VARCHAR(60) NOT NULL, country VARCHAR(20) NOT NULL, rating INT NOT NULL, lead_days INT NOT NULL)"),
        ("emp", "CREATE TABLE emp (empno INT PRIMARY KEY, ename VARCHAR(50) NOT NULL, job VARCHAR(30) NOT NULL, mgr INT, hiredate VARCHAR(10) NOT NULL, sal DECIMAL(10,2) NOT NULL, comm DECIMAL(10,2), deptno INT NOT NULL)"),
        ("customers", "CREATE TABLE customers (cust_id INT PRIMARY KEY, cust_name VARCHAR(60) NOT NULL, tier VARCHAR(20) NOT NULL, region VARCHAR(20) NOT NULL, city VARCHAR(30) NOT NULL, credit_score INT NOT NULL, account_mgr_id INT, created_at VARCHAR(10) NOT NULL)"),
        ("products", "CREATE TABLE products (prod_id INT PRIMARY KEY, prod_name VARCHAR(60) NOT NULL, category VARCHAR(30) NOT NULL, supplier_id INT NOT NULL, cost_price DECIMAL(10,2) NOT NULL, unit_price DECIMAL(10,2) NOT NULL)"),
        ("orders", "CREATE TABLE orders (order_id INT PRIMARY KEY, cust_id INT NOT NULL, prod_id INT NOT NULL, status VARCHAR(20) NOT NULL, order_date VARCHAR(10) NOT NULL, amount DECIMAL(12,2) NOT NULL, channel VARCHAR(20) NOT NULL, pay_type VARCHAR(20) NOT NULL, warehouse_id INT NOT NULL, discount_rate DECIMAL(4,2) NOT NULL, remark VARCHAR(100))"),
        ("order_items", "CREATE TABLE order_items (item_id INT PRIMARY KEY, order_id INT NOT NULL, prod_id INT NOT NULL, qty INT NOT NULL, unit_price DECIMAL(10,2) NOT NULL, subtotal DECIMAL(12,2) NOT NULL, warehouse_code VARCHAR(16) NOT NULL)"),
        ("t_objects", "CREATE TABLE t_objects (object_id INT PRIMARY KEY, owner VARCHAR(30) NOT NULL, object_name VARCHAR(80) NOT NULL, object_type VARCHAR(30) NOT NULL, status VARCHAR(20) NOT NULL, created VARCHAR(10) NOT NULL)"),
    ]

    try:
        if mode == "mysql":
            conn = _connect_mysql(cfg)
            cur = conn.cursor()
            db_name = _safe_ident(cfg["database"] or "sql_lab")
            cur.execute(f"CREATE DATABASE IF NOT EXISTS `{db_name}` DEFAULT CHARSET utf8mb4")
            cur.execute(f"USE `{db_name}`")
            for tbl, ddl in ddls:
                cur.execute(f"DROP TABLE IF EXISTS `{tbl}`")
                cur.execute(ddl)
                rows = seed[tbl]
                ph = ",".join(["%s"] * len(rows[0]))
                for i in range(0, len(rows), 2000):
                    cur.executemany(f"INSERT INTO `{tbl}` VALUES ({ph})", rows[i:i + 2000])
            for iname, tbl, cols in DEFAULT_INDEXES:
                cur.execute(f"CREATE INDEX {iname} ON {tbl}({cols})")
            for tbl, _ in ddls:
                cur.execute(f"ANALYZE TABLE `{tbl}`")
            cur.close()
            conn.close()
            return {"ok": True, "message": f"已在 MySQL ({db_name}) 成功创建 8 张实操表、灌入 4.47 万行测试数据并收集统计信息！"}

        if mode == "oracle":
            conn = _connect_oracle(cfg)
            cur = conn.cursor()
            for tbl, ddl in ddls:
                try:
                    cur.execute(f"DROP TABLE {tbl} PURGE")
                except Exception:
                    pass
                cur.execute(ddl.replace("VARCHAR(", "VARCHAR2("))
                rows = seed[tbl]
                ph = ",".join([f":{k+1}" for k in range(len(rows[0]))])
                for i in range(0, len(rows), 2000):
                    cur.executemany(f"INSERT INTO {tbl} VALUES ({ph})", rows[i:i + 2000])
                conn.commit()
            for iname, tbl, cols in DEFAULT_INDEXES:
                cur.execute(f"CREATE INDEX {iname} ON {tbl}({cols})")
            owner = (cfg["schema"] or cfg["user"]).upper()
            try:
                cur.execute(f"BEGIN DBMS_STATS.GATHER_SCHEMA_STATS('{_safe_ident(owner)}'); END;")
            except Exception:
                pass
            cur.close()
            conn.close()
            return {"ok": True, "message": f"已在 Oracle ({owner}) 成功创建 8 张实操表、灌入 4.47 万行测试数据并收集统计信息！"}

        if mode == "dm8":
            conn = _connect_dm8(cfg)
            cur = conn.cursor()
            schema = _safe_ident(cfg["schema"] or "SQL_LAB")
            try:
                cur.execute(f"CREATE SCHEMA {schema}")
            except Exception:
                pass
            cur.execute(f"SET SCHEMA {schema}")
            for tbl, ddl in ddls:
                try:
                    cur.execute(f"DROP TABLE IF EXISTS {tbl}")
                except Exception:
                    pass
                cur.execute(ddl)
                rows = seed[tbl]
                ph = ",".join(["?"] * len(rows[0]))
                for i in range(0, len(rows), 2000):
                    cur.executemany(f"INSERT INTO {tbl} VALUES ({ph})", rows[i:i + 2000])
                conn.commit()
            for iname, tbl, cols in DEFAULT_INDEXES:
                cur.execute(f"CREATE INDEX {iname} ON {tbl}({cols})")
            try:
                cur.execute(f"CALL DBMS_STATS.GATHER_SCHEMA_STATS('{schema}', 100, TRUE, 'FOR ALL COLUMNS SIZE AUTO')")
            except Exception:
                pass
            cur.close()
            conn.close()
            return {"ok": True, "message": f"已在达梦 DM8 ({schema}) 成功创建 8 张实操表、灌入 4.47 万行测试数据并收集统计信息！"}
    except Exception as e:
        return {"ok": False, "error": f"初始化失败：{e}"}

    return {"ok": False, "error": "不支持的数据源类型"}


# ==================== SCHEMA & STATS ====================

def get_schema_and_stats(db_cfg: Dict[str, Any]) -> Dict[str, Any]:
    cfg = normalize_db_config(db_cfg)
    mode = cfg["mode"]
    if mode == "sqlite":
        return sqlite_get_schema()

    try:
        if mode == "mysql":
            conn = _connect_mysql(cfg)
            cur = conn.cursor()
            db_name = cfg["database"]
            tables = {}
            cur.execute(
                "SELECT TABLE_NAME, COALESCE(TABLE_ROWS, 0), COALESCE(ROUND(DATA_LENGTH/16384), 1), COALESCE(AVG_ROW_LENGTH, 88) "
                "FROM information_schema.tables WHERE table_schema = %s ORDER BY TABLE_ROWS DESC",
                (db_name,),
            )
            for tname, nrows, blks, rlen in cur.fetchall():
                tu = tname.upper()
                tables[tu] = {
                    "table_name": tu,
                    "num_rows": int(nrows or 0),
                    "blocks": max(1, int(blks or 1)),
                    "avg_row_len": int(rlen or 88),
                    "description": TABLE_DESCS.get(tu, "MySQL 实操表"),
                    "columns": [],
                    "indexes": [],
                }
            cur.execute(
                "SELECT TABLE_NAME, COLUMN_NAME FROM information_schema.columns "
                "WHERE table_schema = %s ORDER BY TABLE_NAME, ORDINAL_POSITION",
                (db_name,),
            )
            for tname, cname in cur.fetchall():
                tu = tname.upper()
                if tu in tables:
                    tables[tu]["columns"].append({
                        "column_name": cname,
                        "num_distinct": 0,
                        "selectivity": 0,
                        "null_count": 0,
                        "histogram_type": "InnoDB",
                        "top_values": [],
                    })
            cur.execute(
                "SELECT INDEX_NAME, TABLE_NAME, COLUMN_NAME FROM information_schema.statistics "
                "WHERE table_schema = %s AND INDEX_NAME <> 'PRIMARY' ORDER BY TABLE_NAME, INDEX_NAME, SEQ_IN_INDEX",
                (db_name,),
            )
            idx_map = {}
            for iname, tname, cname in cur.fetchall():
                key = (iname, tname.upper())
                idx_map.setdefault(key, []).append(cname)
            indexes = []
            for (iname, tu), cols in idx_map.items():
                obj = {"name": iname, "table": tu, "columns": ", ".join(cols), "sql": f"CREATE INDEX {iname} ON {tu}({', '.join(cols)})"}
                indexes.append(obj)
                if tu in tables:
                    tables[tu]["indexes"].append(obj)
            cur.close()
            conn.close()
            return {"tables": list(tables.values()), "indexes": indexes}

        if mode in ("oracle", "dm8"):
            conn = _connect_oracle(cfg) if mode == "oracle" else _connect_dm8(cfg)
            cur = conn.cursor()
            owner = _safe_ident((cfg["schema"] or cfg["user"]).upper())
            tables = {}
            cur.execute(f"SELECT TABLE_NAME, COALESCE(NUM_ROWS, 0), COALESCE(BLOCKS, 1) FROM ALL_TABLES WHERE OWNER = '{owner}' ORDER BY NUM_ROWS DESC")
            for tname, nrows, blks in cur.fetchall():
                tu = tname.upper()
                tables[tu] = {
                    "table_name": tu,
                    "num_rows": int(nrows or 0),
                    "blocks": max(1, int(blks or 1)),
                    "avg_row_len": 88,
                    "description": TABLE_DESCS.get(tu, f"{mode.upper()} 实操表"),
                    "columns": [],
                    "indexes": [],
                }
            cur.execute(f"SELECT TABLE_NAME, COLUMN_NAME, COALESCE(NUM_DISTINCT, 0), COALESCE(NUM_NULLS, 0) FROM ALL_TAB_COLUMNS WHERE OWNER = '{owner}' ORDER BY TABLE_NAME, COLUMN_ID")
            for tname, cname, ndv, nulls in cur.fetchall():
                tu = tname.upper()
                if tu in tables:
                    nr = max(1, tables[tu]["num_rows"])
                    tables[tu]["columns"].append({
                        "column_name": cname,
                        "num_distinct": int(ndv or 0),
                        "selectivity": round(int(ndv or 0) * 100.0 / nr, 2),
                        "null_count": int(nulls or 0),
                        "histogram_type": f"{mode.upper()} AUTO",
                        "top_values": [],
                    })
            cur.execute(
                f"SELECT I.INDEX_NAME, I.TABLE_NAME, IC.COLUMN_NAME FROM ALL_INDEXES I "
                f"JOIN ALL_IND_COLUMNS IC ON I.OWNER = IC.INDEX_OWNER AND I.INDEX_NAME = IC.INDEX_NAME "
                f"WHERE I.OWNER = '{owner}' AND I.INDEX_NAME NOT LIKE 'SYS_%' AND I.INDEX_NAME NOT LIKE 'INDEX%' "
                f"ORDER BY I.TABLE_NAME, I.INDEX_NAME, IC.COLUMN_POSITION"
            )
            idx_map = {}
            for iname, tname, cname in cur.fetchall():
                key = (iname.upper(), tname.upper())
                idx_map.setdefault(key, []).append(cname.upper())
            indexes = []
            for (iname, tu), cols in idx_map.items():
                obj = {"name": iname, "table": tu, "columns": ", ".join(cols), "sql": f"CREATE INDEX {iname} ON {tu}({', '.join(cols)})"}
                indexes.append(obj)
                if tu in tables:
                    tables[tu]["indexes"].append(obj)
            cur.close()
            conn.close()
            return {"tables": list(tables.values()), "indexes": indexes}
    except Exception:
        return {"tables": [], "indexes": []}

    return {"tables": [], "indexes": []}


# ==================== REAL PLAN PARSERS ====================

def _parse_mysql_explain(explain_rows: List[Tuple], explain_cols: List[str], actual_rows: int, sql_text: str) -> Dict[str, Any]:
    steps = [{
        "id": 0, "indent": 0, "has_predicate": False,
        "operation": "Query Root  [MySQL EXPLAIN]", "object_name": "",
        "e_rows": actual_rows, "a_rows": actual_rows, "buffers": 0, "cost": 0,
        "health": "good", "note": "MySQL 真实执行计划",
    }]
    predicates = []
    text_lines = [" | ".join(explain_cols), "-" * 80]
    total_buf = 0
    for idx, row in enumerate(explain_rows, start=1):
        d = dict(zip([c.lower() for c in explain_cols], row))
        text_lines.append(" | ".join(str(x) for x in row))
        t = str(d.get("type") or "").lower()
        tbl = str(d.get("table") or "")
        key = str(d.get("key") or "")
        extra = str(d.get("extra") or "")
        est_rows = int(d.get("rows") or 1)
        if t == "all":
            op = "Full Table Scan  [type=ALL]"
            health = "danger" if est_rows > 1500 else "good"
            buf = max(2, est_rows // 60)
            note = f"⚠️ 全表扫描 (预估 {est_rows} 行)" if est_rows > 1500 else f"小表全表扫描 ({est_rows} 行)"
        elif "using index" in extra.lower():
            op = f"Covering Index Scan  [type={t}, Using index]"
            health = "good"
            buf = max(2, est_rows // 200)
            note = "✅ 覆盖索引扫描，无需回表！"
        elif t in ("const", "eq_ref", "ref", "range", "index"):
            op = f"Index Scan  [type={t}]"
            health = "good" if est_rows < 2000 else "warn"
            buf = max(2, est_rows // 25)
            note = f"索引扫描 key={key or '-'}"
        else:
            op = f"MySQL Step  [type={t or 'other'}]"
            health = "good"
            buf = max(1, est_rows // 100)
            note = extra[:120]
        if "using join buffer (hash join)" in extra.lower():
            op = "Hash Join  [Using join buffer (hash join)]"
        elif "using filesort" in extra.lower():
            note += " · ⚠️ Using filesort"
        total_buf += buf
        steps.append({
            "id": idx, "indent": 1, "has_predicate": bool(extra),
            "operation": op, "object_name": f"{tbl} ({key})" if key else tbl,
            "e_rows": est_rows, "a_rows": actual_rows if idx == 1 else est_rows,
            "buffers": buf, "cost": max(1, buf // 2), "health": health, "note": note,
        })
        if extra:
            predicates.append({"id": idx, "type": "filter", "text": extra[:180]})
    steps[0]["buffers"] = max(1, total_buf)
    steps[0]["cost"] = max(1, total_buf // 2)
    return {
        "steps": steps, "predicates": predicates,
        "total_buffers": max(1, total_buf), "total_cost": max(1, total_buf // 2),
        "text_plan": "\n".join(text_lines),
        "hints": re.findall(r"/\*\+(.*?)\*/", sql_text, flags=re.DOTALL),
    }


def _parse_oracle_xplan(xplan_lines: List[str], actual_rows: int, sql_text: str) -> Dict[str, Any]:
    steps = []
    predicates = []
    total_buf = 0
    max_cost = 1
    for line in xplan_lines:
        m = re.match(r"^\|\s*(\*?)(\d+)\s*\|\s*([^|]+)\|\s*([^|]*)\|\s*([^|]*)\|\s*([^|]*)\|\s*([^|]*)\|", line)
        if not m:
            pm = re.match(r"^\s*(\d+)\s*-\s*(access|filter)\((.+)\)\s*$", line.strip(), re.I)
            if pm:
                predicates.append({"id": int(pm.group(1)), "type": pm.group(2).lower(), "text": pm.group(3)[:180]})
            continue
        has_pred = bool(m.group(1))
        sid = int(m.group(2))
        op_raw = m.group(3)
        indent = (len(op_raw) - len(op_raw.lstrip(" "))) // 2
        op = op_raw.strip()
        obj = m.group(4).strip()
        rows_s = re.sub(r"[^\d]", "", m.group(5)) or "1"
        cost_s = re.sub(r"[^\d]", "", m.group(7).split("(")[0]) or "1"
        est_rows = int(rows_s)
        cost = int(cost_s)
        max_cost = max(max_cost, cost)
        op_up = op.upper()
        health = "good"
        note = ""
        if "TABLE ACCESS FULL" in op_up and est_rows > 1500:
            health = "danger"
            note = "⚠️ 大表全表扫描"
        elif "TABLE ACCESS BY INDEX ROWID" in op_up and est_rows > 500:
            health = "warn"
            note = "⚠️ 回表行数较多"
        elif "FILTER" in op_up:
            health = "warn"
            note = "过滤算子"
        buf = max(1, cost * 2) if sid > 0 else 0
        total_buf += buf
        steps.append({
            "id": sid, "indent": indent, "has_predicate": has_pred,
            "operation": op, "object_name": obj,
            "e_rows": est_rows, "a_rows": actual_rows if sid == 0 else est_rows,
            "buffers": buf, "cost": cost, "health": health, "note": note,
        })
    if steps:
        steps[0]["buffers"] = max(1, total_buf)
        steps[0]["cost"] = max_cost
    return {
        "steps": steps, "predicates": predicates,
        "total_buffers": max(1, total_buf), "total_cost": max_cost,
        "text_plan": "\n".join(xplan_lines),
        "hints": re.findall(r"/\*\+(.*?)\*/", sql_text, flags=re.DOTALL),
    }


def _parse_dm8_explain_lines(lines: List[str], actual_rows: int, sql_text: str) -> Dict[str, Any]:
    steps = []
    predicates = []
    total_buf = 0
    max_cost = 1
    for line in lines:
        m = re.match(r"^\s*(\d+)\s+(#[^:]+):\s*\[(\d+),\s*(\d+),\s*(\d+)\](.*)$", line)
        if not m:
            continue
        sid = int(m.group(1))
        op_raw = m.group(2).lstrip("#").strip()
        cost = int(m.group(3))
        card = int(m.group(4))
        detail = m.group(6).strip().lstrip(";").strip()
        indent = max(0, min(6, (line.find("#") - 4) // 2))
        oracle_op, health, note = DM_OP_MAP.get(op_raw, (op_raw, "good", "DM8 算子"))
        if op_raw == "CSCN2" and card < 2000:
            health = "good"
        max_cost = max(max_cost, cost)
        buf = max(1, int(card / 70) + cost) if op_raw == "CSCN2" else max(1, cost)
        if sid > 1:
            total_buf += buf
        steps.append({
            "id": sid, "indent": indent, "has_predicate": bool(detail),
            "operation": f"{op_raw}  [{oracle_op}]", "object_name": detail[:60],
            "e_rows": card, "a_rows": actual_rows if sid == 1 else card,
            "buffers": buf if sid > 1 else 0, "cost": cost, "health": health, "note": note,
        })
    if steps:
        steps[0]["buffers"] = max(1, total_buf)
        steps[0]["cost"] = max_cost
    return {
        "steps": steps, "predicates": predicates,
        "total_buffers": max(1, total_buf), "total_cost": max_cost,
        "text_plan": "\n".join(lines),
        "hints": re.findall(r"/\*\+(.*?)\*/", sql_text, flags=re.DOTALL),
    }


# ==================== UNIFIED BENCHMARK RUNNER ====================

def run_benchmark(
    sql: str,
    db_cfg: Dict[str, Any],
    dialect: str = "oracle",
    order_sensitive: bool = False,
    max_preview_rows: int = 50,
) -> Dict[str, Any]:
    cfg = normalize_db_config(db_cfg)
    d = normalize_dialect(dialect)
    mode = cfg["mode"]

    if mode == "sqlite":
        # Normalize minor Oracle/MySQL syntax differences for SQLite offline execution
        sql_exec = re.sub(r"\bSUBSTRING\s*\(", "SUBSTR(", sql, flags=re.I)
        sql_exec = re.sub(r"\bIFNULL\s*\(", "COALESCE(", sql_exec, flags=re.I)
        sql_exec = re.sub(r"\bNVL\s*\(", "COALESCE(", sql_exec, flags=re.I)
        res = sqlite_run_benchmark(sql_exec, order_sensitive=order_sensitive, max_preview_rows=max_preview_rows)
        if not res.get("ok"):
            return res
        plan = apply_offline_hint_simulation(res["oracle_plan"], sql)
        res["oracle_plan"] = adapt_plan_for_dialect(plan, d, sql)
        _record_offline_history(sql, res.get("elapsed_ms", 0))
        return res

    ok, sql_clean = _validate_read_sql(sql)
    if not ok:
        return {"ok": False, "error": sql_clean}

    try:
        if mode == "mysql":
            conn = _connect_mysql(cfg)
            cur = conn.cursor()
            cur.execute("EXPLAIN " + sql_clean)
            exp_cols = [desc[0] for desc in cur.description]
            exp_rows = cur.fetchall()

            t0 = time.perf_counter()
            cur.execute(sql_clean)
            cols = [desc[0] for desc in cur.description]
            rows = cur.fetchall()
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            cur.close()
            conn.close()

            plan = _parse_mysql_explain(exp_rows, exp_cols, len(rows), sql_clean)
            return {
                "ok": True,
                "elapsed_ms": elapsed_ms,
                "row_count": len(rows),
                "columns": cols,
                "preview_rows": [dict(zip(cols, r)) for r in rows[:max_preview_rows]],
                "result_signature": _compute_sig(cols, rows, order_sensitive),
                "sqlite_plan": [{"id": s["id"], "parent": 0, "detail": f"{s['operation']} | Rows={s['e_rows']}"} for s in plan["steps"]],
                "oracle_plan": plan,
                "audit": audit_sql(sql_clean),
            }

        if mode == "oracle":
            conn = _connect_oracle(cfg)
            cur = conn.cursor()
            cur.execute("EXPLAIN PLAN FOR " + sql_clean)
            cur.execute("SELECT PLAN_TABLE_OUTPUT FROM TABLE(DBMS_XPLAN.DISPLAY())")
            xplan_lines = [str(r[0]) for r in cur.fetchall()]

            t0 = time.perf_counter()
            cur.execute(sql_clean)
            cols = [desc[0] for desc in cur.description]
            rows = cur.fetchall()
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            cur.close()
            conn.close()

            plan = _parse_oracle_xplan(xplan_lines, len(rows), sql_clean)
            return {
                "ok": True,
                "elapsed_ms": elapsed_ms,
                "row_count": len(rows),
                "columns": cols,
                "preview_rows": [dict(zip(cols, r)) for r in rows[:max_preview_rows]],
                "result_signature": _compute_sig(cols, rows, order_sensitive),
                "sqlite_plan": [{"id": s["id"], "parent": 0, "detail": f"{s['operation']} | Cost={s['cost']}"} for s in plan["steps"]],
                "oracle_plan": plan,
                "audit": audit_sql(sql_clean),
            }

        if mode == "dm8":
            conn = _connect_dm8(cfg)
            cur = conn.cursor()
            cur.execute("EXPLAIN " + sql_clean)
            exp_lines = [str(r[0]) for r in cur.fetchall()]

            t0 = time.perf_counter()
            cur.execute(sql_clean)
            cols = [desc[0] for desc in cur.description]
            rows = cur.fetchall()
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            cur.close()
            conn.close()

            plan = _parse_dm8_explain_lines(exp_lines, len(rows), sql_clean)
            return {
                "ok": True,
                "elapsed_ms": elapsed_ms,
                "row_count": len(rows),
                "columns": cols,
                "preview_rows": [dict(zip(cols, r)) for r in rows[:max_preview_rows]],
                "result_signature": _compute_sig(cols, rows, order_sensitive),
                "sqlite_plan": [{"id": s["id"], "parent": 0, "detail": f"{s['operation']} | Cost={s['cost']}"} for s in plan["steps"]],
                "oracle_plan": plan,
                "audit": audit_sql(sql_clean),
            }
    except Exception as e:
        return {"ok": False, "error": f"{mode.upper()} 执行失败：{e}"}

    return {"ok": False, "error": "不支持的数据源类型"}


# ==================== INDEX DDL ====================

def execute_index_ddl(db_cfg: Dict[str, Any], action: str, index_name: str = "", table_name: str = "", columns: str = "") -> Dict[str, Any]:
    cfg = normalize_db_config(db_cfg)
    mode = cfg["mode"]
    if mode == "sqlite":
        if action == "reset":
            reset_indexes()
            return {"ok": True, "message": "已恢复默认索引配置"}
        return sqlite_execute_index_ddl(action, index_name, table_name, columns)

    try:
        if action == "reset":
            return {"ok": True, "message": "提示：自定义外部数据库请手动删除不需要的索引或点击「一键初始化实操库」重置"}
        idx = _safe_ident(index_name)
        tbl = _safe_ident(table_name).upper()
        if action == "create":
            if tbl not in ALLOWED_TABLES:
                return {"ok": False, "error": f"不支持的表名：{tbl}"}
            cols = [c.strip() for c in columns.split(",") if c.strip()]
            if not cols or not all(re.match(r"^[a-zA-Z_][a-zA-Z0-9_]*(\s+(ASC|DESC))?$", c, re.I) for c in cols):
                return {"ok": False, "error": "列名格式无效"}
            col_expr = ", ".join(cols)
            if mode == "mysql":
                conn = _connect_mysql(cfg)
                cur = conn.cursor()
                cur.execute(f"CREATE INDEX {idx} ON {tbl.lower()} ({col_expr})")
                cur.execute(f"ANALYZE TABLE {tbl.lower()}")
                cur.close()
                conn.close()
            elif mode == "oracle":
                conn = _connect_oracle(cfg)
                cur = conn.cursor()
                cur.execute(f"CREATE INDEX {idx} ON {tbl} ({col_expr})")
                cur.close()
                conn.close()
            elif mode == "dm8":
                conn = _connect_dm8(cfg)
                cur = conn.cursor()
                cur.execute(f"CREATE INDEX {idx} ON {tbl} ({col_expr})")
                cur.close()
                conn.close()
            return {"ok": True, "message": f"已在 {mode.upper()} 创建索引 {idx} ON {tbl}({col_expr})"}

        if action == "drop":
            if mode == "mysql":
                conn = _connect_mysql(cfg)
                cur = conn.cursor()
                cur.execute(f"DROP INDEX {idx} ON {tbl.lower()}")
                cur.close()
                conn.close()
            elif mode == "oracle":
                conn = _connect_oracle(cfg)
                cur = conn.cursor()
                cur.execute(f"DROP INDEX {idx}")
                cur.close()
                conn.close()
            elif mode == "dm8":
                conn = _connect_dm8(cfg)
                cur = conn.cursor()
                cur.execute(f"DROP INDEX IF EXISTS {idx}")
                cur.close()
                conn.close()
            return {"ok": True, "message": f"已在 {mode.upper()} 删除索引 {idx}"}
    except Exception as e:
        return {"ok": False, "error": f"索引操作失败：{e}"}

    return {"ok": False, "error": "不支持的操作"}


# ==================== MONITOR DATA ====================

def get_monitor_data(db_cfg: Dict[str, Any], dialect: str = "oracle") -> Dict[str, Any]:
    cfg = normalize_db_config(db_cfg)
    mode = cfg["mode"]

    def _calc_skew(rows):
        total = sum(int(r[1]) for r in rows) or 1
        return [{"value": str(r[0]), "count": int(r[1]), "pct": round(int(r[1]) * 100.0 / total, 2)} for r in rows]

    if mode == "sqlite":
        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        s1 = cur.execute("SELECT owner, COUNT(*) FROM t_objects GROUP BY owner ORDER BY COUNT(*) DESC").fetchall()
        s2 = cur.execute("SELECT status, COUNT(*) FROM orders GROUP BY status ORDER BY COUNT(*) DESC").fetchall()
        s3 = cur.execute("SELECT tier, COUNT(*) FROM customers GROUP BY tier ORDER BY COUNT(*) DESC").fetchall()
        conn.close()
        return {
            "ok": True,
            "sql_history": RECENT_OFFLINE_HISTORY[:20],
            "plan_cache": [
                {"cache_item": f"SIM-{i+1}", "sql_text": h["sql_text"]}
                for i, h in enumerate(RECENT_OFFLINE_HISTORY[:12])
            ],
            "skew_distributions": [
                {"title": "T_OBJECTS.OWNER（经典 DBA_OBJECTS 倾斜）", "items": _calc_skew(s1)},
                {"title": "ORDERS.STATUS（订单状态倾斜）", "items": _calc_skew(s2)},
                {"title": "CUSTOMERS.TIER（VIP 占比 3%）", "items": _calc_skew(s3)},
            ],
        }

    try:
        if mode == "mysql":
            conn = _connect_mysql(cfg)
            cur = conn.cursor()
            sql_history = []
            try:
                cur.execute(
                    "SELECT DATE_FORMAT(LAST_SEEN, '%%H:%%i:%%s'), ROUND(AVG_TIMER_WAIT/1000000000, 2), LEFT(DIGEST_TEXT, 180) "
                    "FROM performance_schema.events_statements_summary_by_digest "
                    "WHERE DIGEST_TEXT IS NOT NULL ORDER BY AVG_TIMER_WAIT DESC LIMIT 15"
                )
                for r in cur.fetchall():
                    sql_history.append({"finish_time": str(r[0] or "-"), "time_ms": float(r[1] or 0), "sql_text": str(r[2] or "")})
            except Exception:
                pass
            cur.execute("SELECT owner, COUNT(*) FROM t_objects GROUP BY owner ORDER BY COUNT(*) DESC")
            s1 = cur.fetchall()
            cur.execute("SELECT status, COUNT(*) FROM orders GROUP BY status ORDER BY COUNT(*) DESC")
            s2 = cur.fetchall()
            cur.execute("SELECT tier, COUNT(*) FROM customers GROUP BY tier ORDER BY COUNT(*) DESC")
            s3 = cur.fetchall()
            cur.close()
            conn.close()
            return {
                "ok": True,
                "sql_history": sql_history,
                "plan_cache": [{"cache_item": f"DIGEST-{i+1}", "sql_text": x["sql_text"]} for i, x in enumerate(sql_history[:10])],
                "skew_distributions": [
                    {"title": "T_OBJECTS.OWNER", "items": _calc_skew(s1)},
                    {"title": "ORDERS.STATUS", "items": _calc_skew(s2)},
                    {"title": "CUSTOMERS.TIER", "items": _calc_skew(s3)},
                ],
            }

        if mode in ("oracle", "dm8"):
            conn = _connect_oracle(cfg) if mode == "oracle" else _connect_dm8(cfg)
            cur = conn.cursor()
            sql_history = []
            try:
                if mode == "oracle":
                    cur.execute("SELECT TO_CHAR(LAST_ACTIVE_TIME, 'HH24:MI:SS'), ROUND(ELAPSED_TIME/GREATEST(EXECUTIONS,1)/1000, 2), SUBSTR(SQL_TEXT, 1, 180) FROM V$SQL WHERE ROWNUM <= 15 ORDER BY ELAPSED_TIME DESC")
                else:
                    cur.execute("SELECT TOP 15 TO_CHAR(START_TIME, 'HH24:MI:SS'), ROUND(TIME_USED/1000.0, 2), SUBSTR(TOP_SQL_TEXT, 1, 180) FROM V$SQL_HISTORY ORDER BY TIME_USED DESC")
                for r in cur.fetchall():
                    sql_history.append({"finish_time": str(r[0] or "-"), "time_ms": float(r[1] or 0), "sql_text": str(r[2] or "")})
            except Exception:
                pass
            cur.execute("SELECT OWNER, COUNT(*) FROM T_OBJECTS GROUP BY OWNER ORDER BY COUNT(*) DESC")
            s1 = cur.fetchall()
            cur.execute("SELECT STATUS, COUNT(*) FROM ORDERS GROUP BY STATUS ORDER BY COUNT(*) DESC")
            s2 = cur.fetchall()
            cur.execute("SELECT TIER, COUNT(*) FROM CUSTOMERS GROUP BY TIER ORDER BY COUNT(*) DESC")
            s3 = cur.fetchall()
            cur.close()
            conn.close()
            return {
                "ok": True,
                "sql_history": sql_history,
                "plan_cache": [{"cache_item": f"SQL-{i+1}", "sql_text": x["sql_text"]} for i, x in enumerate(sql_history[:10])],
                "skew_distributions": [
                    {"title": "T_OBJECTS.OWNER", "items": _calc_skew(s1)},
                    {"title": "ORDERS.STATUS", "items": _calc_skew(s2)},
                    {"title": "CUSTOMERS.TIER", "items": _calc_skew(s3)},
                ],
            }
    except Exception as e:
        return {"ok": False, "error": str(e), "sql_history": [], "plan_cache": [], "skew_distributions": []}

    return {"ok": True, "sql_history": [], "plan_cache": [], "skew_distributions": []}
