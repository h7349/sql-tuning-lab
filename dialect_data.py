"""
Dialect adaptation layer for Oracle, Dameng DM8, and MySQL 8.0 modes.
Adapts challenges, Hint challenges, Hint cheatsheet, and execution plan rendering
so the entire web UI seamlessly switches between Oracle / DM8 / MySQL modes.
"""
import copy
import re
from typing import Any, Dict, List

from content_data import CHALLENGES, HINT_CHALLENGES, HINT_CHEATSHEET

VALID_DIALECTS = ("oracle", "dm8", "mysql")

DIALECT_META = {
    "oracle": {
        "id": "oracle",
        "name": "Oracle 模式",
        "icon": "🔴",
        "plan_label": "🔴 Oracle DBMS_XPLAN 执行计划",
        "monitor_label": "📡 Oracle 监控",
        "tagline": "Oracle DBMS_XPLAN · CBO 成本优化 · 标准 Oracle Hint",
    },
    "dm8": {
        "id": "dm8",
        "name": "达梦 DM8 模式",
        "icon": "🐉",
        "plan_label": "🐉 达梦 DM8 EXPLAIN 执行计划",
        "monitor_label": "📡 DM8 监控",
        "tagline": "达梦 DM8 算子 (CSCN2/SSEK2/BLKUP2) · V$SQL_HISTORY · DM8 Hint",
    },
    "mysql": {
        "id": "mysql",
        "name": "MySQL 8.0 模式",
        "icon": "🐬",
        "plan_label": "🐬 MySQL 8.0 EXPLAIN 执行计划",
        "monitor_label": "📡 MySQL 监控",
        "tagline": "InnoDB 聚簇索引/回表 · EXPLAIN FORMAT=TREE · MySQL 8.0 Optimizer Hint",
    },
}

# MySQL 8.0 Optimizer Hint Cheatsheet
MYSQL_HINT_CHEATSHEET = [
    {
        "category": "访问路径 (Index / Full Scan)",
        "hint": "/*+ NO_INDEX(t idx_name) */",
        "alias_rule": "写表别名，可指定多个索引名",
        "effect": "禁用指定索引，强制 InnoDB 走全表扫描（高占比返回行避免回表）",
        "when": "返回行占比 > 15%~20%，走二级索引回表比全表扫描慢时",
    },
    {
        "category": "访问路径 (Index / Full Scan)",
        "hint": "/*+ INDEX(t idx_name) */",
        "alias_rule": "必须写别名（如有别名）",
        "effect": "引导优化器优先选择指定二级索引（或用 FORCE INDEX）",
        "when": "数据倾斜导致统计信息失真、MySQL 误选全表扫描时",
    },
    {
        "category": "连接方式 (Join Method)",
        "hint": "/*+ HASH_JOIN(t1, t2) */ / /*+ BNL(t1, t2) */",
        "alias_rule": "括号内写参与连接的表别名",
        "effect": "启用 MySQL 8.0 Hash Join（8.0.18+ 默认替代 BNL），适合两大表等值连接",
        "when": "两个大结果集等值关联且无高选择性索引时",
    },
    {
        "category": "连接方式 (Join Method)",
        "hint": "/*+ NO_HASH_JOIN(t1, t2) */ / /*+ NO_BNL(t1, t2) */",
        "alias_rule": "括号内写表别名",
        "effect": "禁用 Hash Join，强制走 Index Nested-Loop Join（索引嵌套循环）",
        "when": "小结果集驱动大表且被驱动表连接列有高效索引时",
    },
    {
        "category": "连接顺序 (Join Order)",
        "hint": "/*+ JOIN_ORDER(t1, t2, t3, t4) */",
        "alias_rule": "按期望驱动顺序依次列出别名",
        "effect": "固定多表星型关联的连接顺序，让过滤后最小的维表作为驱动表",
        "when": "3 表以上关联，MySQL 选错驱动表导致中间结果集膨胀时",
    },
    {
        "category": "查询控制与超时",
        "hint": "/*+ MAX_EXECUTION_TIME(3000) */",
        "alias_rule": "单位毫秒，全局生效",
        "effect": "限制单条 SELECT 最大执行时间，防止慢查询拖垮实例",
        "when": "报表/后台查询兜底保护，防止雪崩",
    },
]

# Oracle -> DM8 operator display mapping
_ORACLE_TO_DM8 = [
    ("TABLE ACCESS FULL", "CSCN2  [TABLE ACCESS FULL]"),
    ("TABLE ACCESS BY INDEX ROWID", "BLKUP2  [TABLE ACCESS BY INDEX ROWID]"),
    ("INDEX FAST FULL SCAN", "SSCN  [INDEX FAST FULL SCAN]"),
    ("INDEX RANGE SCAN", "SSEK2  [INDEX RANGE SCAN]"),
    ("INDEX UNIQUE SCAN", "CSEK2  [INDEX UNIQUE SCAN]"),
    ("NESTED LOOPS ANTI", "NEST LOOP ANTI JOIN2  [NESTED LOOPS ANTI]"),
    ("NESTED LOOPS SEMI", "NEST LOOP SEMI JOIN2  [NESTED LOOPS SEMI]"),
    ("NESTED LOOPS OUTER", "NEST LOOP LEFT JOIN2  [NESTED LOOPS OUTER]"),
    ("NESTED LOOPS", "NEST LOOP INNER JOIN2  [NESTED LOOPS]"),
    ("HASH JOIN ANTI", "HASH2 LEFT ANTI JOIN  [HASH JOIN ANTI]"),
    ("HASH JOIN SEMI", "HASH2 RIGHT SEMI JOIN  [HASH JOIN SEMI]"),
    ("HASH JOIN OUTER", "HASH2 LEFT JOIN  [HASH JOIN OUTER]"),
    ("HASH JOIN", "HASH2 INNER JOIN  [HASH JOIN]"),
    ("COUNT STOPKEY", "TOP2  [COUNT STOPKEY]"),
    ("WINDOW SORT", "AFUN  [WINDOW SORT]"),
    ("SORT ORDER BY", "SORT3  [SORT ORDER BY]"),
    ("SORT GROUP BY", "SAGR2  [SORT GROUP BY]"),
    ("HASH GROUP BY", "HAGR2  [HASH GROUP BY]"),
    ("FILTER", "SLCT2  [FILTER]"),
    ("UNION-ALL", "UNI  [UNION-ALL]"),
    ("SELECT STATEMENT", "NSET2  [SELECT STATEMENT]"),
]

# Oracle -> MySQL 8.0 operator display mapping
_ORACLE_TO_MYSQL = [
    ("TABLE ACCESS FULL", "Full Table Scan  [type=ALL]"),
    ("TABLE ACCESS BY INDEX ROWID", "InnoDB Table Lookup  [回表取行]"),
    ("INDEX FAST FULL SCAN", "Covering Index Scan  [Using index]"),
    ("INDEX RANGE SCAN", "Index Range Scan  [type=range]"),
    ("INDEX UNIQUE SCAN", "Index PK/Unique Lookup  [type=const/eq_ref]"),
    ("NESTED LOOPS ANTI", "Nested Loop Anti-Join  [Not exists]"),
    ("NESTED LOOPS SEMI", "Nested Loop Semi-Join  [FirstMatch]"),
    ("NESTED LOOPS OUTER", "Nested Loop Left Join  [NLJ]"),
    ("NESTED LOOPS", "Index Nested-Loop Join  [NLJ]"),
    ("HASH JOIN ANTI", "Hash Anti-Join  [MySQL 8.0]"),
    ("HASH JOIN SEMI", "Hash Semi-Join  [MySQL 8.0]"),
    ("HASH JOIN OUTER", "Hash Left Join  [MySQL 8.0]"),
    ("HASH JOIN", "Hash Join  [Using join buffer (hash join)]"),
    ("COUNT STOPKEY", "Limit / Offset  [LIMIT截断]"),
    ("WINDOW SORT", "Window Aggregate  [MySQL 8.0 Window]"),
    ("SORT ORDER BY", "Filesort  [Using filesort]"),
    ("SORT GROUP BY", "Stream Group Aggregate  [Index有序分组]"),
    ("HASH GROUP BY", "Temp Table Group By  [Using temporary]"),
    ("FILTER", "Filter / Dependent Subquery  [DEPENDENT SUBQUERY]"),
    ("UNION-ALL", "Union All  [UNION]"),
    ("SELECT STATEMENT", "Query Root  [MySQL 8.0 EXPLAIN]"),
]


def normalize_dialect(dialect: str) -> str:
    d = (dialect or "oracle").strip().lower()
    return d if d in VALID_DIALECTS else "oracle"


def get_dialect_meta(dialect: str) -> Dict[str, str]:
    return DIALECT_META[normalize_dialect(dialect)]


def adapt_challenges(dialect: str) -> List[Dict[str, Any]]:
    d = normalize_dialect(dialect)
    out = []
    for ch in CHALLENGES:
        c = copy.deepcopy(ch)
        if c["id"] == "lab-06":
            c["solution_sql"] = (
                "SELECT object_id, object_name\n"
                "FROM t_objects\n"
                "WHERE object_name >= 'SEQ_' AND object_name < 'SEQ`';"
            )
        if d == "mysql":
            c["bad_sql"] = c["bad_sql"].replace("substr(", "SUBSTRING(")
            if c["id"] == "lab-01":
                c["hints"][0] = "在 MySQL 中对索引列使用 `SUBSTRING(order_date, 1, 7)` 或 `DATE_FORMAT()` 同样会导致 InnoDB 无法走 `idx_orders_date` 索引。"
        out.append(c)
    return out


def adapt_hint_challenges(dialect: str) -> List[Dict[str, Any]]:
    d = normalize_dialect(dialect)
    out = []
    for hc in HINT_CHALLENGES:
        h = copy.deepcopy(hc)
        hid = h["id"]
        if d == "oracle":
            if hid == "hint-01":
                h["required_ops"] = ["TABLE ACCESS FULL"]
                h["forbidden_ops"] = ["TABLE ACCESS BY INDEX ROWID"]
            elif hid == "hint-02":
                h["required_ops"] = ["NESTED LOOPS"]
                h["forbidden_ops"] = ["HASH JOIN"]
            elif hid == "hint-03":
                h["required_ops"] = ["HASH JOIN"]
                h["forbidden_ops"] = ["NESTED LOOPS"]
            elif hid == "hint-04":
                h["required_ops"] = ["INDEX RANGE SCAN"]
                h["forbidden_ops"] = ["TABLE ACCESS FULL"]
            elif hid == "hint-05":
                h["title"] = "四表星型关联：/*+ LEADING(s p oi o) USE_NL(...) */ 精准锁定驱动链"
                h["solution_sql"] = h["solution_sql"].replace(
                    "/*+ ORDER USE_NL(s p) USE_NL(p oi) USE_NL(oi o) */",
                    "/*+ LEADING(s p oi o) USE_NL(p oi o) */",
                )
                h["required_ops"] = ["NESTED LOOPS"]
                h["forbidden_ops"] = ["TABLE ACCESS FULL"]
            elif hid == "hint-06":
                h["required_ops"] = ["TABLE ACCESS FULL"]
                h["forbidden_ops"] = ["TABLE ACCESS BY INDEX ROWID"]
        elif d == "mysql":
            if hid == "hint-01":
                h["title"] = "纠正错误的索引 Hint：/*+ NO_INDEX(t IDX_TOBJ_OWNER) */ 避免大量 InnoDB 回表"
                h["bad_sql"] = h["bad_sql"].replace("/*+ INDEX(t IDX_TOBJ_OWNER) */", "/*+ INDEX(t IDX_TOBJ_OWNER) */")
                h["solution_sql"] = h["solution_sql"].replace("/*+ FULL(t) */", "/*+ NO_INDEX(t IDX_TOBJ_OWNER) */")
                h["hints"] = [
                    "在 MySQL 8.0 中，对 `owner = 'SYS'`（占 42%）强制走二级索引会导致海量随机回表。",
                    "使用 MySQL 8.0 优化器 Hint `/*+ NO_INDEX(t IDX_TOBJ_OWNER) */` 禁用该索引，改走全表扫描。",
                    "参考改写：`SELECT /*+ NO_INDEX(t IDX_TOBJ_OWNER) */ t.object_type, COUNT(*) AS cnt FROM t_objects t ...`",
                ]
                h["required_ops"] = ["FULL TABLE SCAN"]
                h["forbidden_ops"] = ["TABLE LOOKUP"]
            elif hid == "hint-02":
                h["title"] = "小表驱动大表：/*+ NO_HASH_JOIN(c, o) JOIN_ORDER(c, o) */ 走索引嵌套循环"
                h["bad_sql"] = h["bad_sql"].replace("/*+ USE_HASH(c o) */", "/*+ HASH_JOIN(c, o) */")
                h["solution_sql"] = h["solution_sql"].replace("/*+ USE_NL(c o) */", "/*+ NO_HASH_JOIN(c, o) JOIN_ORDER(c, o) */")
                h["hints"] = [
                    "`customers` 过滤 `tier='VIP' AND city='SHANGHAI'` 后仅几十行，用 Hash Join 需要全扫 `orders`。",
                    "MySQL 8.0 可使用 `/*+ NO_HASH_JOIN(c, o) JOIN_ORDER(c, o) */` 强制走 Index Nested-Loop Join。",
                    "参考改写：`SELECT /*+ NO_HASH_JOIN(c, o) JOIN_ORDER(c, o) */ c.cust_name, ...`",
                ]
                h["required_ops"] = ["NESTED-LOOP"]
                h["forbidden_ops"] = ["HASH JOIN"]
            elif hid == "hint-03":
                h["title"] = "两大表等值关联：/*+ HASH_JOIN(o, oi) */ 消灭嵌套循环风暴"
                h["bad_sql"] = h["bad_sql"].replace("/*+ USE_NL(o oi) */", "/*+ NO_HASH_JOIN(o, oi) */")
                h["solution_sql"] = h["solution_sql"].replace("/*+ USE_HASH(o oi) */", "/*+ HASH_JOIN(o, oi) */")
                h["hints"] = [
                    "`orders` 一年数据量很大，与 `order_items` 关联时走嵌套循环会反复探测索引。",
                    "使用 MySQL 8.0 的 `/*+ HASH_JOIN(o, oi) */`（或 `/*+ BNL(o, oi) */`）切换为哈希连接。",
                    "参考改写：`SELECT /*+ HASH_JOIN(o, oi) */ oi.warehouse_code, ...`",
                ]
                h["required_ops"] = ["HASH JOIN"]
                h["forbidden_ops"] = ["NESTED-LOOP"]
            elif hid == "hint-04":
                h["title"] = "抓出失效 Hint 陷阱：表别名写错导致 MySQL Hint 被静默忽略"
                h["bad_sql"] = h["bad_sql"].replace(
                    "/*+ FULL(t) INDEX(t_objects IDX_TOBJ_OWNER) */",
                    "/*+ NO_INDEX(t IDX_TOBJ_OWNER) INDEX(t_objects IDX_TOBJ_OWNER) */",
                )
                h["hints"] = [
                    "表 `t_objects` 已起别名 `t`，MySQL 8.0 优化器 Hint 同样必须写别名 `t` 而不是原表名 `t_objects`！",
                    "删掉 `NO_INDEX(t ...)` 并将 `INDEX(t_objects ...)` 改为 `INDEX(t IDX_TOBJ_OWNER)`。",
                    "参考改写：`SELECT /*+ INDEX(t IDX_TOBJ_OWNER) */ t.object_id, ...`",
                ]
                h["required_ops"] = ["INDEX RANGE SCAN"]
                h["forbidden_ops"] = ["FULL TABLE SCAN"]
            elif hid == "hint-05":
                h["title"] = "四表星型关联：/*+ JOIN_ORDER(s, p, oi, o) */ 精准锁定驱动链"
                h["bad_sql"] = h["bad_sql"].replace(
                    "/*+ USE_HASH(s p) USE_HASH(p oi) USE_HASH(oi o) */",
                    "/*+ HASH_JOIN(s, p) HASH_JOIN(p, oi) HASH_JOIN(oi, o) */",
                )
                h["solution_sql"] = h["solution_sql"].replace(
                    "/*+ ORDER USE_NL(s p) USE_NL(p oi) USE_NL(oi o) */",
                    "/*+ JOIN_ORDER(s, p, oi, o) NO_HASH_JOIN(s, p, oi, o) */",
                )
                h["hints"] = [
                    "`suppliers` 经多重过滤后仅剩极少行，应作为最外层驱动表依次探测 `p -> oi -> o`。",
                    "使用 MySQL 8.0 的 `/*+ JOIN_ORDER(s, p, oi, o) NO_HASH_JOIN(s, p, oi, o) */` 锁定驱动链。",
                    "参考改写：`SELECT /*+ JOIN_ORDER(s, p, oi, o) NO_HASH_JOIN(s, p, oi, o) */ s.supplier_name, ...`",
                ]
                h["required_ops"] = ["NESTED-LOOP"]
                h["forbidden_ops"] = ["FULL TABLE SCAN"]
            elif hid == "hint-06":
                h["title"] = "大表报表聚合：/*+ NO_INDEX(o IDX_ORDERS_STATUS_DATE) */ 改走全表扫描"
                h["solution_sql"] = h["solution_sql"].replace("/*+ FULL(o) */", "/*+ NO_INDEX(o IDX_ORDERS_STATUS_DATE) */")
                h["hints"] = [
                    "`orders.status = 'COMPLETED'` 占比高达 82%，强制走二级索引会产生海量随机回表 I/O。",
                    "在 MySQL 8.0 中用 `/*+ NO_INDEX(o IDX_ORDERS_STATUS_DATE) */` 放行顺序全表扫描。",
                    "参考改写：`SELECT /*+ NO_INDEX(o IDX_ORDERS_STATUS_DATE) */ o.pay_type, o.channel, ...`",
                ]
                h["required_ops"] = ["FULL TABLE SCAN"]
                h["forbidden_ops"] = ["TABLE LOOKUP"]
        out.append(h)
    return out


def adapt_hint_cheatsheet(dialect: str) -> List[Dict[str, str]]:
    d = normalize_dialect(dialect)
    if d == "mysql":
        return MYSQL_HINT_CHEATSHEET
    return HINT_CHEATSHEET


def _detect_hint_directives(sql_text: str) -> Dict[str, Any]:
    """Parse Oracle / DM8 / MySQL hints from SQL comment /*+ ... */ for accurate offline simulation."""
    hints_raw = " ".join(re.findall(r"/\*\+(.*?)\*/", sql_text or "", flags=re.DOTALL))
    h_up = hints_raw.upper()
    # Extract aliases defined in FROM/JOIN clauses so we can detect wrong-alias hints (like hint-04!)
    aliases = set()
    for m in re.finditer(r"\b(?:FROM|JOIN)\s+([a-zA-Z_][a-zA-Z0-9_]*)(?:\s+(?:AS\s+)?([a-zA-Z_][a-zA-Z0-9_]*))?", sql_text or "", re.I):
        tbl = m.group(1).upper()
        al = (m.group(2) or "").upper()
        if al and al not in ("WHERE", "ON", "JOIN", "INNER", "LEFT", "RIGHT", "GROUP", "ORDER", "LIMIT"):
            aliases.add(al)
        else:
            aliases.add(tbl)

    def _has_valid_hint(pattern):
        for m in re.finditer(pattern, h_up):
            target = m.group(1).strip().split()[0].rstrip(",")
            if not aliases or target in aliases:
                return True
        return False

    force_full = _has_valid_hint(r"\bFULL\s*\(\s*([A-Z0-9_]+)") or _has_valid_hint(r"\bNO_INDEX\s*\(\s*([A-Z0-9_]+)")
    force_index = _has_valid_hint(r"(?<!NO_)\bINDEX\s*\(\s*([A-Z0-9_]+)")
    force_hash = bool(re.search(r"(?<!NO_)\b(USE_HASH|HASH_JOIN|BNL)\s*\(", h_up))
    force_nl = bool(re.search(r"\b(USE_NL|NO_HASH_JOIN|NO_BNL)\s*\(", h_up))
    force_order = bool(re.search(r"\b(LEADING|ORDER|ORDERED|JOIN_ORDER|STRAIGHT_JOIN)\b", h_up))
    return {
        "raw": hints_raw.strip(),
        "force_full": force_full,
        "force_index": force_index,
        "force_hash": force_hash,
        "force_nl": force_nl,
        "force_order": force_order,
    }


def apply_offline_hint_simulation(plan: Dict[str, Any], sql_text: str) -> Dict[str, Any]:
    """
    SQLite ignores /*+ ... */ comments, so in built-in offline mode we faithfully simulate
    the optimizer plan shift & buffer cost impact of Oracle/DM8/MySQL Hints.
    """
    hd = _detect_hint_directives(sql_text)
    if not hd["raw"]:
        return plan

    plan = copy.deepcopy(plan)
    steps = plan.get("steps", [])
    sql_up = (sql_text or "").upper()
    has_join = "JOIN" in sql_up
    is_high_skew_full_better = ("OWNER = 'SYS'" in sql_up) or ("STATUS = 'COMPLETED'" in sql_up)
    is_large_join = ("ORDER_ITEMS" in sql_up and "ORDERS" in sql_up and "SUPPLIERS" not in sql_up)

    # 1. FULL / NO_INDEX vs INDEX simulation
    if hd["force_full"] and not (hd["force_index"] and not hd["force_full"]):
        # Replace index scan + rowid lookup with TABLE ACCESS FULL
        new_steps = []
        removed_lookup = False
        for s in steps:
            op = s["operation"].upper()
            if "TABLE ACCESS BY INDEX ROWID" in op or "INDEX RANGE SCAN" in op or "INDEX" in op:
                if not removed_lookup:
                    removed_lookup = True
                    s["operation"] = "TABLE ACCESS FULL"
                    s["buffers"] = 290 if "T_OBJECTS" in sql_up else 680
                    s["cost"] = max(45, s["buffers"] // 4)
                    if is_high_skew_full_better:
                        s["health"] = "good"
                        s["note"] = "✅ Hint 强制顺序全表扫描，避免高占比回表随机 I/O！"
                    else:
                        s["health"] = "danger"
                        s["note"] = "⚠️ Hint 强制全表扫描，未利用高选择性索引！"
                    new_steps.append(s)
                continue
            new_steps.append(s)
        steps = new_steps
    elif hd["force_index"] and not hd["force_full"]:
        has_idx_step = any("INDEX" in s["operation"].upper() for s in steps)
        if not has_idx_step:
            # Replace TABLE ACCESS FULL with INDEX RANGE SCAN (+ ROWID lookup if high skew)
            new_steps = []
            for s in steps:
                if "TABLE ACCESS FULL" in s["operation"].upper():
                    if is_high_skew_full_better:
                        new_steps.append({
                            "id": s["id"],
                            "indent": s["indent"],
                            "has_predicate": True,
                            "operation": "TABLE ACCESS BY INDEX ROWID",
                            "object_name": s["object_name"],
                            "e_rows": s["e_rows"],
                            "a_rows": s["a_rows"],
                            "buffers": 4200 if "T_OBJECTS" in sql_up else 9500,
                            "cost": 1800,
                            "health": "danger",
                            "note": "⚠️ 误用索引 Hint 导致高占比数据海量随机回表！",
                        })
                    new_steps.append({
                        "id": s["id"] + (1 if is_high_skew_full_better else 0),
                        "indent": s["indent"] + (1 if is_high_skew_full_better else 0),
                        "has_predicate": True,
                        "operation": "INDEX RANGE SCAN",
                        "object_name": "IDX_HINT_FORCED",
                        "e_rows": s["e_rows"],
                        "a_rows": s["a_rows"],
                        "buffers": 18 if not is_high_skew_full_better else 420,
                        "cost": 12 if not is_high_skew_full_better else 180,
                        "health": "good" if not is_high_skew_full_better else "warn",
                        "note": "✅ Hint 精准走二级索引扫描！" if not is_high_skew_full_better else "索引扫描命中大量行，引发回表",
                    })
                else:
                    new_steps.append(s)
            steps = new_steps

    # 2. HASH JOIN vs NESTED LOOPS simulation
    if has_join and (hd["force_hash"] or hd["force_nl"]):
        # Remove existing join step if present
        steps = [s for s in steps if "NESTED LOOPS" not in s["operation"].upper() and "HASH JOIN" not in s["operation"].upper()]
        if hd["force_hash"] and not hd["force_nl"]:
            join_buf = 920 if is_large_join else 3800
            join_health = "good" if is_large_join else "warn"
            join_note = "✅ 两大表等值关联走 Hash Join，单次顺序扫描高效完成！" if is_large_join else "⚠️ 小结果集强走 Hash Join，被迫全扫大表！"
            steps.insert(1, {
                "id": 1,
                "indent": 1,
                "has_predicate": True,
                "operation": "HASH JOIN",
                "object_name": "",
                "e_rows": steps[0]["e_rows"] if steps else 100,
                "a_rows": steps[0]["a_rows"] if steps else 100,
                "buffers": join_buf,
                "cost": join_buf // 3,
                "health": join_health,
                "note": join_note,
            })
            if not is_large_join:
                for s in steps[2:]:
                    if "INDEX" in s["operation"].upper():
                        s["operation"] = "TABLE ACCESS FULL"
                        s["buffers"] = max(s["buffers"], 680)
                        s["health"] = "danger"
        elif hd["force_nl"]:
            join_buf = 6500 if is_large_join else (85 if hd["force_order"] or "SUPPLIERS" not in sql_up else 220)
            join_health = "danger" if is_large_join else "good"
            join_note = "⚠️ 两大表强走 Nested Loops，引发海量循环索引探测！" if is_large_join else "✅ 小结果集驱动大表走 Nested Loops 索引探测，极速命中！"
            steps.insert(1, {
                "id": 1,
                "indent": 1,
                "has_predicate": True,
                "operation": "NESTED LOOPS",
                "object_name": "",
                "e_rows": steps[0]["e_rows"] if steps else 100,
                "a_rows": steps[0]["a_rows"] if steps else 100,
                "buffers": join_buf,
                "cost": join_buf // 3,
                "health": join_health,
                "note": join_note,
            })
            if not is_large_join:
                for s in steps[2:]:
                    if "TABLE ACCESS FULL" in s["operation"].upper() and s.get("buffers", 0) > 100:
                        s["operation"] = "INDEX RANGE SCAN"
                        s["buffers"] = max(4, s["buffers"] // 20)
                        s["health"] = "good"
                        s["note"] = "✅ 驱动链命中索引探测"

    # Re-number IDs & totals
    total_buf = 0
    total_cost = 0
    for idx, s in enumerate(steps):
        s["id"] = idx
        if idx > 0:
            total_buf += int(s.get("buffers", 0))
            total_cost += int(s.get("cost", 0))
    if steps:
        steps[0]["buffers"] = max(1, total_buf)
        steps[0]["cost"] = max(1, total_cost)
    plan["steps"] = steps
    plan["total_buffers"] = max(1, total_buf)
    plan["total_cost"] = max(1, total_cost)
    return plan


def adapt_plan_for_dialect(plan: Dict[str, Any], dialect: str, sql_text: str = "", already_native: bool = False) -> Dict[str, Any]:
    """Translate a normalized Oracle-style plan into Oracle / DM8 / MySQL presentation."""
    d = normalize_dialect(dialect)
    plan = copy.deepcopy(plan)
    if already_native:
        return plan

    mapping = _ORACLE_TO_DM8 if d == "dm8" else (_ORACLE_TO_MYSQL if d == "mysql" else None)
    if mapping:
        for s in plan.get("steps", []):
            op = s.get("operation", "")
            op_up = op.upper()
            for src, dst in mapping:
                if src in op_up:
                    s["operation"] = dst
                    break

    # Regenerate formatted text plan in chosen dialect style
    lines = []
    if d == "dm8":
        lines.append("1   #NSET2: [cost=%s, rows=%s]" % (plan.get("total_cost", 1), plan.get("steps", [{}])[0].get("a_rows", 0)))
        for s in plan.get("steps", [])[1:]:
            ind = "  " * min(6, s.get("indent", 1))
            op_code = s["operation"].split()[0]
            obj = (" %s" % s["object_name"]) if s.get("object_name") else ""
            lines.append("%d   %s#%s: [%s, %s, 96]%s" % (s["id"] + 1, ind, op_code, s.get("cost", 1), s.get("a_rows", 0), obj))
        plan["text_plan"] = "\n".join(lines)
    elif d == "mysql":
        lines.append("-> MySQL 8.0 EXPLAIN FORMAT=TREE (Total Cost=%.2f, Est Buffers=%s)" % (plan.get("total_cost", 1), plan.get("total_buffers", 1)))
        for s in plan.get("steps", [])[1:]:
            ind = "    " * min(6, s.get("indent", 1))
            obj = (" on %s" % s["object_name"]) if s.get("object_name") else ""
            lines.append("%s-> %s%s  (cost=%s rows=%s)" % (ind, s["operation"], obj, s.get("cost", 1), s.get("a_rows", 0)))
        plan["text_plan"] = "\n".join(lines)
    return plan
