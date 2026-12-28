"""
SQL Execution, Real Benchmark, Oracle DBMS_XPLAN Simulator,
and 20-Rule SQL Audit Engine (based on 《基于Oracle的SQL优化》 & 《SQL优化核心思想》).
"""
import hashlib
import json
import re
import sqlite3
import time
from typing import Any, Dict, List, Optional, Tuple

from db_setup import DB_PATH

# Forbidden write keywords in query sandbox
FORBIDDEN_PATTERNS = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP\s+TABLE|ALTER|ATTACH|DETACH|PRAGMA|VACUUM|REPLACE\s+INTO|TRUNCATE|CREATE\s+TABLE)\b",
    re.IGNORECASE,
)


def _get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def get_schema_and_stats() -> Dict[str, Any]:
    conn = _get_conn()
    cur = conn.cursor()

    tables = {}
    cur.execute("SELECT * FROM _meta_table_stats ORDER BY num_rows DESC")
    for row in cur.fetchall():
        tname = row["table_name"]
        tables[tname] = {
            "table_name": tname,
            "num_rows": row["num_rows"],
            "blocks": row["blocks"],
            "avg_row_len": row["avg_row_len"],
            "description": row["description"],
            "columns": [],
            "indexes": [],
        }

    cur.execute("SELECT * FROM _meta_col_stats")
    for row in cur.fetchall():
        tname = row["table_name"]
        if tname in tables:
            tables[tname]["columns"].append({
                "column_name": row["column_name"],
                "num_distinct": row["num_distinct"],
                "selectivity": row["selectivity"],
                "null_count": row["null_count"],
                "histogram_type": row["histogram_type"],
                "top_values": json.loads(row["top_values"] or "[]"),
            })

    cur.execute("SELECT name, tbl_name, sql FROM sqlite_master WHERE type='index' AND sql IS NOT NULL ORDER BY tbl_name, name")
    indexes = []
    for row in cur.fetchall():
        idx_info = {
            "name": row["name"],
            "table": row["tbl_name"],
            "sql": row["sql"],
        }
        indexes.append(idx_info)
        if row["tbl_name"] in tables:
            tables[row["tbl_name"]]["indexes"].append(idx_info)

    conn.close()
    return {"tables": list(tables.values()), "indexes": indexes}


def _load_table_stats_map(conn: sqlite3.Connection) -> Dict[str, Dict[str, Any]]:
    cur = conn.cursor()
    cur.execute("SELECT table_name, num_rows, blocks FROM _meta_table_stats")
    return {r[0].lower(): {"num_rows": r[1], "blocks": r[2]} for r in cur.fetchall()}


def _strip_oracle_hints(sql: str) -> Tuple[str, List[str]]:
    """Extract /*+ ... */ hints for analysis while keeping valid SQLite syntax."""
    hints = re.findall(r"/\*\+(.*?)\*/", sql, flags=re.DOTALL)
    parsed_hints = [h.strip() for h in hints if h.strip()]
    return sql, parsed_hints


def _compute_result_signature(columns: List[str], rows: List[Tuple[Any, ...]], order_sensitive: bool = False) -> str:
    norm_rows = []
    for r in rows:
        norm_r = tuple(
            round(v, 4) if isinstance(v, float) else ("" if v is None else str(v))
            for v in r
        )
        norm_rows.append(norm_r)
    if not order_sensitive:
        norm_rows.sort()
    payload = json.dumps({"cols": len(columns), "rows": norm_rows}, ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _parse_sqlite_plan_to_oracle(
    sql: str,
    eqp_rows: List[Tuple[int, int, int, str]],
    actual_rows: int,
    stats_map: Dict[str, Dict[str, Any]],
    hints: List[str],
) -> Dict[str, Any]:
    """
    Convert real SQLite EXPLAIN QUERY PLAN into an authentic Oracle DBMS_XPLAN
    representation with realistic Consistent Gets (Buffers), Cost, E-Rows/A-Rows,
    and Predicate Information (access vs filter).
    """
    sql_clean = re.sub(r"/\*.*?\*/", " ", sql, flags=re.DOTALL)
    sql_upper = sql_clean.upper()

    plan_steps: List[Dict[str, Any]] = []
    predicates: List[Dict[str, Any]] = []
    total_buffers = 0
    total_cost = 0

    # Root node: SELECT STATEMENT
    plan_steps.append({
        "id": 0,
        "indent": 0,
        "has_predicate": False,
        "operation": "SELECT STATEMENT",
        "object_name": "",
        "e_rows": max(1, actual_rows),
        "a_rows": actual_rows,
        "buffers": 0,
        "cost": 0,
        "health": "good",
        "note": "语句入口",
    })

    # Detect Oracle-specific structural patterns
    has_or_subquery = bool(re.search(r"\bOR\b[^;]*\b(IN|EXISTS)\s*\(", sql_upper))
    has_window = bool(re.search(r"\bOVER\s*\(", sql_upper))
    has_limit = bool(re.search(r"\bLIMIT\b", sql_upper))
    has_agg = bool(re.search(r"\b(GROUP\s+BY|COUNT\s*\(|SUM\s*\(|AVG\s*\(|MAX\s*\(|MIN\s*\()", sql_upper))
    has_not_exists = bool(re.search(r"\bNOT\s+EXISTS\s*\(", sql_upper))
    has_not_in = bool(re.search(r"\bNOT\s+IN\s*\(\s*SELECT\b", sql_upper))
    m_offset = re.search(r"\bOFFSET\s+(\d+)", sql_upper)
    offset_val = int(m_offset.group(1)) if m_offset else 0

    # Build parent depth map from eqp_rows (id, parent, notused, detail)
    depth_map = {0: 0}
    step_id = 1

    # Track outer rows for correlated/filter cost multiplier
    outer_rows_estimate = 1
    in_correlated = False
    in_anti_exists = False

    if has_limit:
        plan_steps.append({
            "id": step_id,
            "indent": 1,
            "has_predicate": True,
            "operation": "COUNT STOPKEY",
            "object_name": "",
            "e_rows": actual_rows,
            "a_rows": actual_rows,
            "buffers": 1,
            "cost": 1,
            "health": "good",
            "note": "分页/LIMIT 截断算子（若下方无全排序则极快）",
        })
        predicates.append({"id": step_id, "type": "filter", "text": "ROWNUM / LIMIT 截断"})
        step_id += 1

    if has_window:
        plan_steps.append({
            "id": step_id,
            "indent": 1,
            "has_predicate": False,
            "operation": "WINDOW SORT",
            "object_name": "",
            "e_rows": max(1, actual_rows),
            "a_rows": actual_rows,
            "buffers": max(4, int(actual_rows * 0.08)),
            "cost": max(3, int(actual_rows * 0.05)),
            "health": "good",
            "note": "分析函数一次扫描完成分组/排序，消除自连接！",
        })
        step_id += 1

    if has_or_subquery:
        plan_steps.append({
            "id": step_id,
            "indent": 1,
            "has_predicate": True,
            "operation": "FILTER",
            "object_name": "",
            "e_rows": max(1, actual_rows),
            "a_rows": actual_rows,
            "buffers": 0,
            "cost": 0,
            "health": "danger",
            "note": "⚠️ OR + 子查询导致子查询无法展开(Unnest)，退化为 FILTER 嵌套执行！",
        })
        predicates.append({"id": step_id, "type": "filter", "text": "OR + SUBQUERY (无法展开，逐行触发子查询)"})
        step_id += 1

    for row_id, parent_id, _, detail in eqp_rows:
        parent_depth = depth_map.get(parent_id, 0)
        cur_depth = min(parent_depth + 1, 5)
        depth_map[row_id] = cur_depth
        d_upper = detail.upper()

        # 1. CORRELATED SCALAR SUBQUERY / LIST SUBQUERY
        if "CORRELATED SCALAR SUBQUERY" in d_upper or "CORRELATED LIST SUBQUERY" in d_upper:
            if has_not_exists:
                in_anti_exists = True
                plan_steps.append({
                    "id": step_id,
                    "indent": cur_depth,
                    "has_predicate": True,
                    "operation": "NESTED LOOPS ANTI",
                    "object_name": "",
                    "e_rows": max(1, actual_rows),
                    "a_rows": actual_rows,
                    "buffers": 2,
                    "cost": 2,
                    "health": "good",
                    "note": "✅ 反连接（NOT EXISTS）：短路探测索引，无 NULL 陷阱！",
                })
                predicates.append({"id": step_id, "type": "access", "text": "ANTI JOIN (NOT EXISTS 短路探测)"})
                step_id += 1
                continue
            in_correlated = True
            plan_steps.append({
                "id": step_id,
                "indent": cur_depth,
                "has_predicate": True,
                "operation": "FILTER / SCALAR SUBQUERY",
                "object_name": "",
                "e_rows": outer_rows_estimate,
                "a_rows": outer_rows_estimate,
                "buffers": 0,
                "cost": 0,
                "health": "danger",
                "note": "⚠️ 关联子查询/标量子查询：主表每返回一行就会反复驱动一次子查询！",
            })
            predicates.append({"id": step_id, "type": "filter", "text": detail})
            step_id += 1
            continue

        if "LIST SUBQUERY" in d_upper and has_not_in:
            plan_steps.append({
                "id": step_id,
                "indent": cur_depth,
                "has_predicate": True,
                "operation": "FILTER (NOT IN / ANTI NA)",
                "object_name": "",
                "e_rows": max(1, actual_rows),
                "a_rows": actual_rows,
                "buffers": 280,
                "cost": 120,
                "health": "danger",
                "note": "⚠️ NOT IN 子查询：存在 NULL 陷阱且易退化为低效反连接，建议改写为 NOT EXISTS！",
            })
            total_buffers += 280
            total_cost += 120
            predicates.append({"id": step_id, "type": "filter", "text": "NOT IN SUBQUERY (NULL-Aware Anti Join)"})
            step_id += 1
            continue

        # 2. COMPOUND SUBQUERIES (UNION / UNION ALL)
        if "COMPOUND SUBQUERIES" in d_upper or "COMPOUND QUERY" in d_upper:
            op = "UNION-ALL" if "UNION ALL" in sql_upper else "SORT UNIQUE (UNION)"
            plan_steps.append({
                "id": step_id,
                "indent": cur_depth,
                "has_predicate": False,
                "operation": op,
                "object_name": "",
                "e_rows": actual_rows,
                "a_rows": actual_rows,
                "buffers": 2,
                "cost": 2,
                "health": "good",
                "note": "集合合并（常用 UNION 改写 OR 消除 FILTER）",
            })
            step_id += 1
            continue

        # 3. TEMP B-TREE FOR ORDER BY / GROUP BY / DISTINCT
        if "USE TEMP B-TREE" in d_upper:
            if "ORDER BY" in d_upper:
                op = "SORT ORDER BY"
                buf = max(12, int(max(actual_rows, outer_rows_estimate) * 0.15))
                health = "warn" if outer_rows_estimate > 2000 else "good"
                note = "需要额外内存/磁盘排序（若数据量大或分页查询，可利用索引有序性消除）"
            elif "GROUP BY" in d_upper:
                op = "HASH GROUP BY"
                buf = max(8, int(max(actual_rows, outer_rows_estimate) * 0.1))
                health = "good"
                note = "分组聚合算子"
            else:
                op = "SORT UNIQUE"
                buf = max(6, int(max(actual_rows, outer_rows_estimate) * 0.08))
                health = "good"
                note = "去重排序"
            total_buffers += buf
            total_cost += max(2, buf // 3)
            plan_steps.append({
                "id": step_id,
                "indent": cur_depth,
                "has_predicate": False,
                "operation": op,
                "object_name": "",
                "e_rows": actual_rows,
                "a_rows": actual_rows,
                "buffers": buf,
                "cost": max(2, buf // 3),
                "health": health,
                "note": note,
            })
            step_id += 1
            continue

        # 4. MATERIALIZE / CO-ROUTINE (CTE or Subquery)
        if "MATERIALIZE" in d_upper or "CO-ROUTINE" in d_upper:
            m = re.search(r"(?:MATERIALIZE|CO-ROUTINE)\s+(\w+)", detail, re.IGNORECASE)
            vname = m.group(1).upper() if m else "VW_SQ_1"
            plan_steps.append({
                "id": step_id,
                "indent": cur_depth,
                "has_predicate": False,
                "operation": "VIEW",
                "object_name": vname,
                "e_rows": max(1, actual_rows),
                "a_rows": actual_rows,
                "buffers": 4,
                "cost": 3,
                "health": "good",
                "note": "内联视图/CTE 物化结果集",
            })
            step_id += 1
            continue

        # 5. SCAN / SEARCH on a table
        m_scan = re.match(r"^(SCAN|SEARCH)\s+(\w+)(?:\s+AS\s+(\w+))?(.*)$", detail, re.IGNORECASE)
        if m_scan:
            mode = m_scan.group(1).upper()
            tbl = m_scan.group(2).lower()
            alias = m_scan.group(3)
            rest = m_scan.group(4) or ""
            tbl_stats = stats_map.get(tbl, {"num_rows": 1000, "blocks": 20})
            tbl_rows = tbl_stats["num_rows"]
            tbl_blocks = tbl_stats["blocks"]

            # Loop multiplier if inside correlated subquery or OR-subquery FILTER
            loop_mult = 1
            if in_correlated:
                loop_mult = max(1, min(outer_rows_estimate, 2500))
            elif in_anti_exists:
                loop_mult = 1
            elif has_or_subquery and step_id > 2:
                loop_mult = max(1, min(outer_rows_estimate, 1500))

            # Check Covering Index
            m_cov = re.search(r"USING\s+COVERING\s+INDEX\s+(\w+)\s*(\([^)]*\))?", rest, re.IGNORECASE)
            m_idx = re.search(r"USING\s+(?:AUTOMATIC\s+COVERING\s+)?INDEX\s+(\w+)?\s*(\([^)]*\))?", rest, re.IGNORECASE)
            m_pk = re.search(r"USING\s+INTEGER\s+PRIMARY\s+KEY\s*(\([^)]*\))?", rest, re.IGNORECASE)

            if m_cov:
                idx_name = m_cov.group(1).upper()
                pred = m_cov.group(2) or ""
                if mode == "SCAN":
                    op = "INDEX FAST FULL SCAN"
                    base_buf = max(2, int(tbl_blocks * 0.22))
                    note = "✅ 覆盖索引快速全扫描（多块读，完全无需回表！）"
                else:
                    op = "INDEX RANGE SCAN"
                    base_buf = max(2, int(2 + min(tbl_blocks * 0.12, max(1, actual_rows) * 0.02)))
                    note = "✅ 覆盖索引范围扫描（无需回表 TABLE ACCESS BY INDEX ROWID！）"
                buf = base_buf * loop_mult
                cost = max(1, int(buf * 0.6))
                total_buffers += buf
                total_cost += cost
                plan_steps.append({
                    "id": step_id,
                    "indent": cur_depth,
                    "has_predicate": bool(pred),
                    "operation": op,
                    "object_name": idx_name,
                    "e_rows": max(1, actual_rows),
                    "a_rows": actual_rows,
                    "buffers": buf,
                    "cost": cost,
                    "health": "good" if loop_mult == 1 else "warn",
                    "note": note,
                })
                if pred:
                    predicates.append({"id": step_id, "type": "access", "text": f"{tbl.upper()}: {pred}"})
                step_id += 1
                outer_rows_estimate = max(outer_rows_estimate, min(tbl_rows, max(actual_rows, 50)))

            elif m_pk:
                pred = m_pk.group(1) or "(rowid=?)"
                pk_lookups = max(1, min(actual_rows, 50)) if (offset_val > 0 and not in_correlated) else 1
                base_buf = max(2, pk_lookups)
                buf = base_buf * loop_mult
                cost = max(1, int(buf * 0.5))
                total_buffers += buf
                total_cost += cost
                plan_steps.append({
                    "id": step_id,
                    "indent": cur_depth,
                    "has_predicate": False,
                    "operation": "TABLE ACCESS BY INDEX ROWID",
                    "object_name": tbl.upper(),
                    "e_rows": pk_lookups if loop_mult == 1 else 1,
                    "a_rows": pk_lookups if loop_mult == 1 else 1,
                    "buffers": buf,
                    "cost": cost,
                    "health": "good" if loop_mult < 200 else "warn",
                    "note": "✅ 主键精准回表（仅回表最终展示行）" if offset_val > 0 else "主键定位回表",
                })
                step_id += 1
                plan_steps.append({
                    "id": step_id,
                    "indent": cur_depth + 1,
                    "has_predicate": True,
                    "operation": "INDEX UNIQUE SCAN",
                    "object_name": f"PK_{tbl.upper()}",
                    "e_rows": 1,
                    "a_rows": 1,
                    "buffers": max(1, loop_mult),
                    "cost": max(1, loop_mult // 2),
                    "health": "good",
                    "note": "✅ 主键唯一索引扫描（最优单行定位）",
                })
                predicates.append({"id": step_id, "type": "access", "text": f"{tbl.upper()}: {pred}"})
                step_id += 1

            elif m_idx:
                idx_name = (m_idx.group(1) or f"AUTO_IDX_{tbl.upper()}").upper()
                pred = m_idx.group(2) or ""
                if in_anti_exists:
                    est_hits = max(1, min(actual_rows, 20))
                elif has_agg and actual_rows <= 20:
                    est_hits = max(actual_rows, int(tbl_rows * 0.025))
                else:
                    est_hits = max(1, min(tbl_rows, (actual_rows + offset_val) if actual_rows > 0 else int(tbl_rows * 0.03)))
                # Index scan buffers + table回表 buffers (clustered factor effect)
                idx_buf = max(2, int(2 + est_hits * 0.015))
                rowid_buf = max(1, min(tbl_blocks, int(est_hits * 0.35)))
                buf = (idx_buf + rowid_buf) * loop_mult
                cost = max(2, int(buf * 0.7))
                total_buffers += buf
                total_cost += cost
                is_heavy_lookup = (rowid_buf > tbl_blocks * 0.45 and tbl_rows >= 5000) or offset_val >= 500
                plan_steps.append({
                    "id": step_id,
                    "indent": cur_depth,
                    "has_predicate": False,
                    "operation": "TABLE ACCESS BY INDEX ROWID",
                    "object_name": tbl.upper(),
                    "e_rows": est_hits,
                    "a_rows": est_hits,
                    "buffers": rowid_buf * loop_mult,
                    "cost": max(1, int(rowid_buf * 0.7 * loop_mult)),
                    "health": "warn" if is_heavy_lookup else "good",
                    "note": "⚠️ 回表次数过多（含 OFFSET 丢弃行或大范围回表），可用覆盖索引/延迟关联消除！" if is_heavy_lookup else "通过索引 ROWID 精准回表取数",
                })
                step_id += 1
                plan_steps.append({
                    "id": step_id,
                    "indent": cur_depth + 1,
                    "has_predicate": True,
                    "operation": "INDEX RANGE SCAN" if mode == "SEARCH" else "INDEX FULL SCAN",
                    "object_name": idx_name,
                    "e_rows": est_hits,
                    "a_rows": est_hits,
                    "buffers": idx_buf * loop_mult,
                    "cost": max(1, int(idx_buf * 0.6 * loop_mult)),
                    "health": "good" if mode == "SEARCH" else "warn",
                    "note": "✅ 索引范围扫描（先过滤再回表）" if mode == "SEARCH" else "索引全扫描（单块读，有序）",
                })
                if pred:
                    predicates.append({"id": step_id, "type": "access", "text": f"{tbl.upper()}: {pred}"})
                step_id += 1
                outer_rows_estimate = max(outer_rows_estimate, est_hits)

            else:
                # FULL TABLE SCAN!
                buf = tbl_blocks * loop_mult
                cost = max(2, int(buf * 0.38))
                total_buffers += buf
                total_cost += cost
                is_big_fts = tbl_rows >= 5000 or loop_mult > 1
                plan_steps.append({
                    "id": step_id,
                    "indent": cur_depth,
                    "has_predicate": "WHERE" in sql_upper,
                    "operation": "TABLE ACCESS FULL",
                    "object_name": tbl.upper(),
                    "e_rows": tbl_rows,
                    "a_rows": tbl_rows,
                    "buffers": buf,
                    "cost": cost,
                    "health": "danger" if is_big_fts else "good",
                    "note": (
                        f"⚠️ 大表全表扫描 ({tbl_rows:,} 行" + (f" × 循环 {loop_mult} 次！" if loop_mult > 1 else "") + ")，检查索引是否失效或缺失！"
                        if is_big_fts
                        else f"小表全表扫描 ({tbl_rows} 行)，多块读成本极低，正常"
                    ),
                })
                if "WHERE" in sql_upper:
                    predicates.append({"id": step_id, "type": "filter", "text": f"{tbl.upper()}: 全表扫描后逐行 FILTER 过滤"})
                step_id += 1
                if not in_correlated:
                    outer_rows_estimate = max(outer_rows_estimate, tbl_rows)

    # Update root totals
    plan_steps[0]["buffers"] = max(1, total_buffers)
    plan_steps[0]["cost"] = max(1, total_cost)

    # Build classic text-format DBMS_XPLAN for nostalgic DBA copy/view
    lines = [
        "------------------------------------------------------------------------------------------",
        "| Id  | Operation                     | Name                  | A-Rows | Buffers | Cost  |",
        "------------------------------------------------------------------------------------------",
    ]
    for s in plan_steps:
        star = "*" if s["has_predicate"] else " "
        op_str = (" " * s["indent"]) + s["operation"]
        lines.append(
            f"|{star}{s['id']:>3} | {op_str:<29.29} | {s['object_name']:<21.21} | {s['a_rows']:>6} | {s['buffers']:>7} | {s['cost']:>5} |"
        )
    lines.append("------------------------------------------------------------------------------------------")
    if predicates:
        lines.append("")
        lines.append("Predicate Information (identified by operation id):")
        lines.append("---------------------------------------------------")
        for p in predicates:
            lines.append(f"  {p['id']:>3} - {p['type']}({p['text']})")
    if hints:
        lines.append("")
        lines.append(f"Detected Oracle Hints: {', '.join(hints)}")

    return {
        "steps": plan_steps,
        "predicates": predicates,
        "total_buffers": max(1, total_buffers),
        "total_cost": max(1, total_cost),
        "text_plan": "\n".join(lines),
        "hints": hints,
    }


def run_sql_benchmark(
    sql: str,
    order_sensitive: bool = False,
    max_preview_rows: int = 50,
    timeout_seconds: float = 5.0,
) -> Dict[str, Any]:
    """Execute a SELECT/WITH query on the real SQLite DB, measure timing & plans."""
    sql_stripped = sql.strip().rstrip(";").strip()
    if not sql_stripped:
        return {"ok": False, "error": "SQL 不能为空"}

    if FORBIDDEN_PATTERNS.search(sql_stripped):
        return {"ok": False, "error": "安全限制：演练场仅支持 SELECT / WITH 查询语句（创建或删除索引请使用上方索引管理面板）"}

    sql_clean, hints = _strip_oracle_hints(sql_stripped)
    if not re.match(r"^(SELECT|WITH)\b", re.sub(r"/\*.*?\*/", "", sql_clean, flags=re.DOTALL).strip(), re.IGNORECASE):
        return {"ok": False, "error": "仅支持 SELECT 或 WITH (CTE) 查询语句"}

    conn = _get_conn()
    try:
        stats_map = _load_table_stats_map(conn)
        cur = conn.cursor()

        # 1. Real SQLite EXPLAIN QUERY PLAN
        cur.execute(f"EXPLAIN QUERY PLAN {sql_clean}")
        eqp_raw = cur.fetchall()
        eqp_list = [{"id": r[0], "parent": r[1], "detail": r[3]} for r in eqp_raw]
        eqp_tuples = [(r[0], r[1], r[2], r[3]) for r in eqp_raw]

        # 2. Timed execution with 5-second safety watchdog
        deadline = time.perf_counter() + timeout_seconds

        def watchdog():
            return 1 if time.perf_counter() > deadline else 0

        conn.set_progress_handler(watchdog, 20000)

        t0 = time.perf_counter()
        cur.execute(sql_clean)
        all_rows = cur.fetchall()
        t1 = time.perf_counter()
        first_ms = (t1 - t0) * 1000.0

        # If fast (< 40ms), run 2 more times and average for stable millisecond precision
        if first_ms < 40.0:
            times = [first_ms]
            for _ in range(2):
                ts = time.perf_counter()
                cur.execute(sql_clean)
                cur.fetchall()
                times.append((time.perf_counter() - ts) * 1000.0)
            elapsed_ms = round(sum(times) / len(times), 3)
        else:
            elapsed_ms = round(first_ms, 3)

        conn.set_progress_handler(None, 0)

        columns = [desc[0] for desc in cur.description] if cur.description else []
        raw_tuples = [tuple(r) for r in all_rows]
        preview = [dict(zip(columns, r)) for r in raw_tuples[:max_preview_rows]]
        row_count = len(raw_tuples)
        result_sig = _compute_result_signature(columns, raw_tuples, order_sensitive=order_sensitive)

        oracle_plan = _parse_sqlite_plan_to_oracle(
            sql=sql_stripped,
            eqp_rows=eqp_tuples,
            actual_rows=row_count,
            stats_map=stats_map,
            hints=hints,
        )

        audit = audit_sql(sql_stripped)

        return {
            "ok": True,
            "elapsed_ms": elapsed_ms,
            "row_count": row_count,
            "columns": columns,
            "preview_rows": preview,
            "result_signature": result_sig,
            "sqlite_plan": eqp_list,
            "oracle_plan": oracle_plan,
            "audit": audit,
        }
    except sqlite3.OperationalError as exc:
        msg = str(exc)
        if "interrupted" in msg.lower():
            msg = f"查询超时（超过 {timeout_seconds} 秒），可能存在笛卡尔积或严重低效嵌套扫描！"
        return {"ok": False, "error": f"SQL 执行错误：{msg}"}
    except Exception as exc:
        return {"ok": False, "error": f"执行异常：{str(exc)}"}
    finally:
        conn.close()


def execute_index_ddl(action: str, index_name: str, table_name: str = "", columns: str = "") -> Dict[str, Any]:
    """Controlled CREATE INDEX / DROP INDEX for hands-on index tuning labs."""
    if not re.match(r"^[a-zA-Z_][a-zA-Z0-9_]{0,60}$", index_name or ""):
        return {"ok": False, "error": "索引名只能包含字母、数字和下划线"}

    conn = _get_conn()
    try:
        cur = conn.cursor()
        if action == "drop":
            cur.execute(f"DROP INDEX IF EXISTS {index_name}")
            cur.execute("ANALYZE")
            conn.commit()
            return {"ok": True, "message": f"已删除索引 {index_name}"}
        elif action == "create":
            allowed_tables = {"orders", "customers", "products", "emp", "dept", "t_objects"}
            if table_name.lower() not in allowed_tables:
                return {"ok": False, "error": f"不支持的表名：{table_name}"}
            cols_clean = [c.strip() for c in columns.split(",") if c.strip()]
            if not cols_clean or not all(re.match(r"^[a-zA-Z_][a-zA-Z0-9_]*(\s+(ASC|DESC))?$", c, re.I) for c in cols_clean):
                return {"ok": False, "error": "列名格式无效，例如：status, order_date, amount"}
            col_expr = ", ".join(cols_clean)
            cur.execute(f"CREATE INDEX IF NOT EXISTS {index_name} ON {table_name} ({col_expr})")
            cur.execute("ANALYZE")
            conn.commit()
            return {"ok": True, "message": f"已创建索引 {index_name} ON {table_name}({col_expr}) 并更新统计信息"}
        else:
            return {"ok": False, "error": "不支持的操作类型"}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    finally:
        conn.close()


def audit_sql(sql: str) -> Dict[str, Any]:
    """
    SQL 三段分拆法 (《SQL优化核心思想》8.10) + 全自动 SQL 审核规则 (第10章 20条红线).
    """
    cleaned = re.sub(r"--.*?$", "", sql, flags=re.MULTILINE)
    cleaned = re.sub(r"/\*.*?\*/", "", cleaned, flags=re.DOTALL).strip()

    # Split into 3 segments: SELECT..FROM, FROM..WHERE, WHERE..END
    m_from = re.search(r"\bFROM\b", cleaned, re.IGNORECASE)
    m_where = re.search(r"\bWHERE\b", cleaned, re.IGNORECASE)

    seg1 = cleaned[:m_from.start()].strip() if m_from else cleaned
    if m_from and m_where and m_where.start() > m_from.start():
        seg2 = cleaned[m_from.start():m_where.start()].strip()
        seg3 = cleaned[m_where.start():].strip()
    elif m_from:
        seg2 = cleaned[m_from.start():].strip()
        seg3 = ""
    else:
        seg2 = ""
        seg3 = ""

    issues: List[Dict[str, Any]] = []

    def add_issue(segment: str, severity: str, rule: str, book_ref: str, detail: str, suggestion: str):
        issues.append({
            "segment": segment,
            "severity": severity,  # high / medium / low
            "rule": rule,
            "book_ref": book_ref,
            "detail": detail,
            "suggestion": suggestion,
        })

    # --- 第一段检查 (SELECT ... FROM) ---
    if re.search(r"\bSELECT\s+(DISTINCT\s+)?(\w+\.)?\*", seg1, re.IGNORECASE):
        add_issue(
            "第一段 (SELECT...FROM)", "medium", "10.4 禁止滥用 SELECT *",
            "《SQL优化核心思想》10.4 & 1.4 回表",
            "查询所有列会导致无法利用覆盖索引（INDEX FAST FULL SCAN / INDEX RANGE SCAN），被迫大量回表读取数据块。",
            "只列出业务真正需要的字段；若字段较少，可通过组合覆盖索引彻底消除回表。",
        )

    if re.search(r"\(\s*SELECT\b", seg1, re.IGNORECASE):
        add_issue(
            "第一段 (SELECT...FROM)", "high", "10.5 存在标量子查询 (Scalar Subquery)",
            "《SQL优化核心思想》5.5 & 8.10 & 10.5",
            "SELECT 与 FROM 之间存在标量子查询，主表每返回一行就会反复扫描子查询表，等效于强制 Nested Loops！",
            "将其等价改写为 LEFT OUTER JOIN（若有聚合则先 GROUP BY 再关联）。",
        )

    # --- 第二段检查 (FROM ... WHERE) ---
    # Check repeated table reference (self-join)
    table_mentions = re.findall(r"\b(?:FROM|JOIN)\s+([a-zA-Z_][a-zA-Z0-9_]*)", cleaned, re.IGNORECASE)
    table_counts: Dict[str, int] = {}
    for t in table_mentions:
        tl = t.lower()
        if tl not in {"select", "where"}:
            table_counts[tl] = table_counts.get(tl, 0) + 1
    for t, cnt in table_counts.items():
        if cnt >= 2:
            add_issue(
                "第二段 (FROM...WHERE)", "medium", "10.7 同一张表被多次反复扫描",
                "《SQL优化核心思想》8.4 & 10.7",
                f"表 {t.upper()} 在语句中被扫描了 {cnt} 次，容易产生多余 I/O。",
                "若用于取每组极值/排名/累计值，改用窗口分析函数（ROW_NUMBER / MAX() OVER）只需扫描一次！",
            )

    if re.search(r"\bLEFT\s+(OUTER\s+)?JOIN\b", seg2, re.IGNORECASE) and re.search(r"\bOR\b", seg2, re.IGNORECASE):
        add_issue(
            "第二段 (FROM...WHERE)", "high", "9.16 外连接 ON 条件含 OR",
            "《SQL优化核心思想》9.16",
            "外连接中带 OR 关联条件在 Oracle 中往往只能走低效的 Nested Loops，无法走 Hash Join。",
            "将 OR 拆分为 UNION / UNION ALL 或改写关联逻辑。",
        )

    # --- 第三段检查 (WHERE ...) ---
    if re.search(r"\b(SUBSTR|SUBSTRING|TO_CHAR|UPPER|LOWER|TRIM|LTRIM|RTRIM|DATE|STRFTIME|ABS|ROUND)\s*\([^)]*[a-zA-Z_]", seg3, re.IGNORECASE):
        add_issue(
            "第三段 (WHERE...)", "high", "10.3 / 8.10 过滤列上使用函数导致索引失效",
            "《SQL优化核心思想》8.10 &《基于Oracle的SQL优化》1.2",
            "在 WHERE 条件的索引列上包裹函数，会导致 CBO 无法使用普通 B-Tree 索引，被迫走全表扫描。",
            "将函数移到等号右侧，或改写为范围查询（如 order_date >= '2025-06-01' AND order_date < '2025-07-01'），或建函数索引。",
        )

    if re.search(r"\bLIKE\s+['\"]%", seg3, re.IGNORECASE):
        add_issue(
            "第三段 (WHERE...)", "high", "8.7 LIKE 前导通配符 '%xxx' 导致索引失效",
            "《SQL优化核心思想》8.7",
            "B-Tree 索引按前缀有序存储，LIKE '%xxx%' 无法走 INDEX RANGE SCAN。",
            "若业务允许改为前缀匹配 'xxx%'；否则尽量只查索引列以走 INDEX FAST FULL SCAN，或使用全文索引。",
        )

    if re.search(r"\bOR\b[^;]*\b(IN|EXISTS)\s*\(", seg3, re.IGNORECASE):
        add_issue(
            "第三段 (WHERE...)", "high", "8.2 / 10.8 OR + 子查询触发 FILTER 陷阱",
            "《SQL优化核心思想》8.2 & 7.1 & 10.8",
            "WHERE 中同时出现 OR 和子查询时，Oracle 无法对子查询做非嵌套展开（Unnest），只能退化为 FILTER 逐行循环。",
            "使用 UNION 代替 OR，拆成两个独立分支以彻底消除 FILTER。",
        )

    if re.search(r"\bNOT\s+IN\s*\(\s*SELECT\b", seg3, re.IGNORECASE):
        add_issue(
            "第三段 (WHERE...)", "high", "5.7 NOT IN 子查询隐患",
            "《SQL优化核心思想》5.7 反连接",
            "NOT IN 遇到子查询返回 NULL 时会导致整个结果集为空，且容易退化为 FILTER 或低效反连接。",
            "改写为 NOT EXISTS 或 LEFT JOIN ... WHERE b.key IS NULL（并确保关联列有索引）。",
        )

    if re.search(r"\bOFFSET\s+[1-9]\d{2,}\b", cleaned, re.IGNORECASE):
        add_issue(
            "第三段 (WHERE...)", "medium", "8.3 深分页扫描过多无用行",
            "《SQL优化核心思想》8.3 分页语句优化思路",
            "大 OFFSET 深分页会先扫描并丢弃前面大量行，如果叠加回表和全排序，性能会断崖式下降。",
            "利用索引有序性消除 SORT ORDER BY，并采用“延迟关联”（先查主键再回表）或游标分页（WHERE id > last_id）。",
        )

    if re.search(r"\b(OWNER\s*=\s*'SYS'|STATUS\s*=\s*'COMPLETED'|TIER\s*=\s*'STANDARD')", seg3, re.IGNORECASE):
        add_issue(
            "第三段 (WHERE...)", "low", "10.18 命中低选择性倾斜值",
            "《SQL优化核心思想》1.2-1.3 & 10.18",
            "过滤条件命中了数据分布高度倾斜的大众值（占比 > 40%），走普通索引回表反而比全表扫描更慢！",
            "检查直方图统计信息是否准确，让 CBO 对高占比值走全表扫描或覆盖索引，仅对低占比值（如 SCOTT / VIP）走索引。",
        )

    # Calculate score
    penalty = sum(25 if i["severity"] == "high" else (12 if i["severity"] == "medium" else 5) for i in issues)
    score = max(10, 100 - penalty)

    return {
        "score": score,
        "segments": {
            "seg1_select": seg1,
            "seg2_from": seg2,
            "seg3_where": seg3,
        },
        "issues": issues,
        "issue_count": len(issues),
    }
