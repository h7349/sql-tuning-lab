"""
Unified Multi-Dialect SQL Tuning Lab Web Server (Oracle / Dameng DM8 / MySQL).
Cloud Run ready, stateless per-user DB config, serves both / and /web.
"""
import base64
import json
import os
import threading

from flask import Flask, jsonify, request, send_from_directory

from content_data import CURSOR_METHOD_PLAN, KNOWLEDGE_MODULES, QUIZ_QUESTIONS
from db_adapters import (
    execute_index_ddl,
    get_monitor_data,
    get_schema_and_stats,
    init_lab_schema,
    normalize_db_config,
    run_benchmark,
    test_connection,
)
from db_setup import init_database
from dialect_data import (
    adapt_challenges,
    adapt_hint_challenges,
    adapt_hint_cheatsheet,
    get_dialect_meta,
    normalize_dialect,
)
from plan_engine import audit_sql

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")

app = Flask(__name__, static_folder=STATIC_DIR, static_url_path="/static")

# Ensure built-in offline SQLite database exists on startup
init_database(force_rebuild=False)

# Cache offline baseline benchmarks keyed by (dialect, challenge_id)
OFFLINE_BASELINE_CACHE = {}
CACHE_LOCK = threading.Lock()


def _extract_req_context():
    """Extract dialect and per-user db_config from JSON body, query string, or X-DB-Config header."""
    body = request.get_json(silent=True) or {}
    dialect = normalize_dialect(body.get("dialect") or request.args.get("dialect") or request.headers.get("X-SQL-Dialect", "oracle"))
    raw_cfg = body.get("db_config")
    if not raw_cfg and request.headers.get("X-DB-Config"):
        try:
            raw_cfg = json.loads(base64.b64decode(request.headers["X-DB-Config"]).decode("utf-8"))
        except Exception:
            raw_cfg = {}
    db_cfg = normalize_db_config(raw_cfg)
    return dialect, db_cfg, body


def _get_baseline(ch: dict, db_cfg: dict, dialect: str):
    is_offline = db_cfg["mode"] == "sqlite"
    cache_key = (dialect, ch["id"])
    if is_offline:
        with CACHE_LOCK:
            if cache_key in OFFLINE_BASELINE_CACHE:
                return OFFLINE_BASELINE_CACHE[cache_key]
    res = run_benchmark(
        ch["bad_sql"],
        db_cfg=db_cfg,
        dialect=dialect,
        order_sensitive=ch.get("order_sensitive", False),
        max_preview_rows=20,
    )
    if is_offline and res.get("ok"):
        with CACHE_LOCK:
            OFFLINE_BASELINE_CACHE[cache_key] = res
    return res


def _engine_label(db_cfg: dict, dialect: str) -> str:
    meta = get_dialect_meta(dialect)
    mode = db_cfg["mode"]
    if mode == "sqlite":
        return f"内置离线模拟库 · {meta['name']} (8表/10.2万行)"
    if mode == "oracle":
        return f"Oracle 实库 ({db_cfg['host']}:{db_cfg['port']}/{db_cfg['service_name'] or 'ORCL'} · {db_cfg['schema']})"
    if mode == "dm8":
        return f"达梦 DM8 实库 ({db_cfg['host']}:{db_cfg['port']} · {db_cfg['schema']})"
    if mode == "mysql":
        return f"MySQL 实库 ({db_cfg['host']}:{db_cfg['port']}/{db_cfg['database']})"
    return meta["name"]


@app.route("/healthz")
def healthz():
    return jsonify({"ok": True})


@app.route("/")
@app.route("/web")
@app.route("/web/")
def index():
    return send_from_directory(STATIC_DIR, "index.html")


@app.route("/web/static/<path:filename>")
def web_static(filename):
    return send_from_directory(STATIC_DIR, filename)


@app.route("/api/bootstrap", methods=["GET", "POST"])
def api_bootstrap():
    dialect, db_cfg, _ = _extract_req_context()
    schema = get_schema_and_stats(db_cfg)
    challenges = adapt_challenges(dialect)
    hint_challenges = adapt_hint_challenges(dialect)

    challenges_out = []
    for c in challenges:
        base = _get_baseline(c, db_cfg, dialect)
        item = dict(c)
        item["baseline"] = {
            "elapsed_ms": base.get("elapsed_ms", 0),
            "row_count": base.get("row_count", 0),
            "total_buffers": base.get("oracle_plan", {}).get("total_buffers", 0),
            "total_cost": base.get("oracle_plan", {}).get("total_cost", 0),
            "oracle_plan": base.get("oracle_plan", {}),
            "sqlite_plan": base.get("sqlite_plan", []),
            "audit": base.get("audit", {}),
        }
        challenges_out.append(item)

    hint_out = []
    for hc in hint_challenges:
        base = _get_baseline(hc, db_cfg, dialect)
        item = dict(hc)
        item["baseline"] = {
            "elapsed_ms": base.get("elapsed_ms", 0),
            "row_count": base.get("row_count", 0),
            "total_buffers": base.get("oracle_plan", {}).get("total_buffers", 0),
            "total_cost": base.get("oracle_plan", {}).get("total_cost", 0),
            "oracle_plan": base.get("oracle_plan", {}),
            "sqlite_plan": base.get("sqlite_plan", []),
        }
        hint_out.append(item)

    return jsonify({
        "dialect": dialect,
        "dialect_meta": get_dialect_meta(dialect),
        "engine": _engine_label(db_cfg, dialect),
        "db_mode": db_cfg["mode"],
        "schema": schema,
        "challenges": challenges_out,
        "hint_challenges": hint_out,
        "hint_cheatsheet": adapt_hint_cheatsheet(dialect),
        "knowledge_modules": KNOWLEDGE_MODULES,
        "cursor_method": CURSOR_METHOD_PLAN,
        "quiz_questions": QUIZ_QUESTIONS,
    })


@app.route("/api/schema", methods=["GET", "POST"])
def api_schema():
    _, db_cfg, _ = _extract_req_context()
    return jsonify(get_schema_and_stats(db_cfg))


@app.route("/api/monitor", methods=["GET", "POST"])
@app.route("/api/dm8/monitor", methods=["GET", "POST"])
def api_monitor():
    dialect, db_cfg, _ = _extract_req_context()
    return jsonify(get_monitor_data(db_cfg, dialect))


@app.route("/api/config/test", methods=["POST"])
def api_config_test():
    data = request.get_json(silent=True) or {}
    return jsonify(test_connection(data))


@app.route("/api/config/init", methods=["POST"])
def api_config_init():
    data = request.get_json(silent=True) or {}
    return jsonify(init_lab_schema(data))


@app.route("/api/challenge/evaluate", methods=["POST"])
def api_challenge_evaluate():
    dialect, db_cfg, data = _extract_req_context()
    cid = data.get("challenge_id", "")
    user_sql = data.get("sql", "")

    ch = next((c for c in adapt_challenges(dialect) if c["id"] == cid), None)
    if not ch:
        return jsonify({"ok": False, "error": "未找到对应的实操关卡"}), 404

    baseline = _get_baseline(ch, db_cfg, dialect)
    if not baseline.get("ok"):
        return jsonify({"ok": False, "error": f"基线执行失败：{baseline.get('error', '请检查数据库连接或先初始化实操库')}"})

    user_res = run_benchmark(user_sql, db_cfg=db_cfg, dialect=dialect, order_sensitive=ch.get("order_sensitive", False), max_preview_rows=40)
    if not user_res.get("ok"):
        return jsonify(user_res)

    is_eq = (
        user_res["result_signature"] == baseline["result_signature"]
        and user_res["row_count"] == baseline["row_count"]
    )
    base_ms = max(0.05, baseline["elapsed_ms"])
    user_ms = max(0.05, user_res["elapsed_ms"])
    time_speedup = round(base_ms / user_ms, 2)
    time_pct_saved = round((1.0 - user_ms / base_ms) * 100.0, 1)

    base_buf = max(1, baseline["oracle_plan"]["total_buffers"])
    user_buf = max(1, user_res["oracle_plan"]["total_buffers"])
    buf_speedup = round(base_buf / user_buf, 2)
    buf_pct_saved = round((1.0 - user_buf / base_buf) * 100.0, 1)

    if not is_eq:
        passed, grade = False, "FAIL"
        verdict = "结果集与原 SQL 不一致！SQL 优化的第一原则是「等价改写」，请检查过滤条件或聚合逻辑。"
    elif buf_pct_saved >= 50 or time_speedup >= 2.5:
        passed, grade = True, "S"
        verdict = f"卓越优化！{get_dialect_meta(dialect)['name']}执行计划发生质的飞跃，耗时与逻辑读大幅下降！"
    elif buf_pct_saved >= 20 or time_speedup >= 1.4:
        passed, grade = True, "A"
        verdict = "优化成功！性能显著提升，还可以看看是否能进一步消除回表或排序。"
    elif buf_pct_saved > 0 or time_speedup > 1.05:
        passed, grade = False, "B"
        verdict = "略有提升，但核心瓶颈尚未彻底消除，试试查看提示或分析红色算子！"
    else:
        passed, grade = False, "C"
        verdict = "尚未带来性能提升，请检查执行计划是否仍存在全表扫描或回表瓶颈。"

    return jsonify({
        "ok": True,
        "passed": passed,
        "grade": grade,
        "verdict": verdict,
        "is_equivalent": is_eq,
        "comparison": {
            "baseline_ms": baseline["elapsed_ms"],
            "user_ms": user_res["elapsed_ms"],
            "time_speedup": time_speedup,
            "time_pct_saved": time_pct_saved,
            "baseline_buffers": base_buf,
            "user_buffers": user_buf,
            "buf_speedup": buf_speedup,
            "buf_pct_saved": buf_pct_saved,
            "baseline_rows": baseline["row_count"],
            "user_rows": user_res["row_count"],
        },
        "baseline_plan": baseline["oracle_plan"],
        "user_result": user_res,
    })


@app.route("/api/hint/evaluate", methods=["POST"])
def api_hint_evaluate():
    dialect, db_cfg, data = _extract_req_context()
    cid = data.get("challenge_id", "")
    user_sql = data.get("sql", "")

    hc = next((c for c in adapt_hint_challenges(dialect) if c["id"] == cid), None)
    if not hc:
        return jsonify({"ok": False, "error": "未找到对应的 Hint 关卡"}), 404

    baseline = _get_baseline(hc, db_cfg, dialect)
    if not baseline.get("ok"):
        return jsonify({"ok": False, "error": f"基线执行失败：{baseline.get('error', '')}"})

    user_res = run_benchmark(user_sql, db_cfg=db_cfg, dialect=dialect, order_sensitive=hc.get("order_sensitive", False), max_preview_rows=40)
    if not user_res.get("ok"):
        return jsonify(user_res)

    is_eq = (
        user_res["result_signature"] == baseline["result_signature"]
        and user_res["row_count"] == baseline["row_count"]
    )
    base_ms = max(0.05, baseline["elapsed_ms"])
    user_ms = max(0.05, user_res["elapsed_ms"])
    time_speedup = round(base_ms / user_ms, 2)
    time_pct_saved = round((1.0 - user_ms / base_ms) * 100.0, 1)

    base_buf = max(1, baseline["oracle_plan"]["total_buffers"])
    user_buf = max(1, user_res["oracle_plan"]["total_buffers"])
    buf_speedup = round(base_buf / user_buf, 2)
    buf_pct_saved = round((1.0 - user_buf / base_buf) * 100.0, 1)

    plan_ops_text = " ".join(s["operation"].upper() for s in user_res["oracle_plan"]["steps"])
    req_ops = hc.get("required_ops", [])
    forb_ops = hc.get("forbidden_ops", [])
    missing_req = [op for op in req_ops if op.upper() not in plan_ops_text]
    hit_forb = [op for op in forb_ops if op.upper() in plan_ops_text]

    # Ignore small-table full scan when checking forbidden full scan
    for full_kw in ("CSCN2", "TABLE ACCESS FULL", "FULL TABLE SCAN"):
        if full_kw in hit_forb:
            big_full = any(
                full_kw in s["operation"].upper() and s.get("health") == "danger"
                for s in user_res["oracle_plan"]["steps"]
            )
            if not big_full:
                hit_forb = [x for x in hit_forb if x != full_kw]

    plan_shifted = len(missing_req) == 0 and len(hit_forb) == 0

    if not is_eq:
        passed, grade = False, "FAIL"
        verdict = "结果集与原 SQL 不一致！使用 Hint 只能改变执行计划，绝不能改变业务逻辑结果。"
    elif not plan_shifted:
        passed, grade = False, "B"
        reasons = []
        if missing_req:
            reasons.append("未出现目标算子 [%s]" % ", ".join(missing_req))
        if hit_forb:
            reasons.append("仍存在低效算子 [%s]" % ", ".join(hit_forb))
        verdict = "⚠️ Hint 未按预期生效（%s）！请检查表别名或当前模式 Hint 语法是否正确。" % "；".join(reasons)
    elif buf_pct_saved >= 30 or time_speedup >= 1.8:
        passed, grade = True, "S"
        verdict = "🎯 Hint 精准命中！执行计划成功切换，耗时与逻辑读大幅优化！"
    else:
        passed, grade = True, "A"
        verdict = "✅ Hint 已成功改变执行计划并消除目标瓶颈！"

    return jsonify({
        "ok": True,
        "passed": passed,
        "grade": grade,
        "verdict": verdict,
        "is_equivalent": is_eq,
        "plan_shifted": plan_shifted,
        "detected_hints": user_res["oracle_plan"].get("hints", []),
        "comparison": {
            "baseline_ms": baseline["elapsed_ms"],
            "user_ms": user_res["elapsed_ms"],
            "time_speedup": time_speedup,
            "time_pct_saved": time_pct_saved,
            "baseline_buffers": base_buf,
            "user_buffers": user_buf,
            "buf_speedup": buf_speedup,
            "buf_pct_saved": buf_pct_saved,
            "baseline_rows": baseline["row_count"],
            "user_rows": user_res["row_count"],
        },
        "baseline_plan": baseline["oracle_plan"],
        "user_result": user_res,
    })


@app.route("/api/sandbox/run", methods=["POST"])
def api_sandbox_run():
    dialect, db_cfg, data = _extract_req_context()
    return jsonify(run_benchmark(data.get("sql", ""), db_cfg=db_cfg, dialect=dialect, order_sensitive=False, max_preview_rows=50))


@app.route("/api/sandbox/compare", methods=["POST"])
def api_sandbox_compare():
    dialect, db_cfg, data = _extract_req_context()
    res_a = run_benchmark(data.get("sql_a", ""), db_cfg=db_cfg, dialect=dialect, order_sensitive=False, max_preview_rows=30)
    if not res_a.get("ok"):
        return jsonify({"ok": False, "error": "优化前 SQL 错误：" + res_a.get("error", "")})
    res_b = run_benchmark(data.get("sql_b", ""), db_cfg=db_cfg, dialect=dialect, order_sensitive=False, max_preview_rows=30)
    if not res_b.get("ok"):
        return jsonify({"ok": False, "error": "优化后 SQL 错误：" + res_b.get("error", "")})

    is_eq = res_a["result_signature"] == res_b["result_signature"]
    a_ms = max(0.05, res_a["elapsed_ms"])
    b_ms = max(0.05, res_b["elapsed_ms"])
    a_buf = max(1, res_a["oracle_plan"]["total_buffers"])
    b_buf = max(1, res_b["oracle_plan"]["total_buffers"])

    return jsonify({
        "ok": True,
        "is_equivalent": is_eq,
        "comparison": {
            "a_ms": res_a["elapsed_ms"],
            "b_ms": res_b["elapsed_ms"],
            "time_speedup": round(a_ms / b_ms, 2),
            "time_pct_saved": round((1.0 - b_ms / a_ms) * 100.0, 1),
            "a_buffers": a_buf,
            "b_buffers": b_buf,
            "buf_speedup": round(a_buf / b_buf, 2),
            "buf_pct_saved": round((1.0 - b_buf / a_buf) * 100.0, 1),
        },
        "result_a": res_a,
        "result_b": res_b,
    })


@app.route("/api/index", methods=["POST"])
def api_index():
    _, db_cfg, data = _extract_req_context()
    res = execute_index_ddl(
        db_cfg=db_cfg,
        action=data.get("action", ""),
        index_name=data.get("index_name", ""),
        table_name=data.get("table_name", ""),
        columns=data.get("columns", ""),
    )
    if db_cfg["mode"] == "sqlite":
        with CACHE_LOCK:
            OFFLINE_BASELINE_CACHE.clear()
    res["schema"] = get_schema_and_stats(db_cfg)
    return jsonify(res)


@app.route("/api/audit", methods=["POST"])
def api_audit():
    data = request.get_json(silent=True) or {}
    sql = data.get("sql", "")
    if not sql.strip():
        return jsonify({"ok": False, "error": "请输入需要体检的 SQL 语句"})
    return jsonify({"ok": True, "audit": audit_sql(sql)})


if __name__ == "__main__":
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8080"))
    print(f"Multi-Dialect SQL Tuning Lab listening on http://{host}:{port} (also /web)")
    app.run(host=host, port=port, debug=False)
