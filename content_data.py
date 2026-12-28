# -*- coding: utf-8 -*-
from __future__ import unicode_literals
"""
Structured knowledge distilled from:
1. 《基于Oracle的SQL优化》（崔华 著）
2. 《SQL优化核心思想》（罗炳森、黄超、钟侥 著）

Includes:
- 10 Hands-On SQL Tuning Challenges (with real baseline & verified equivalent solutions)
- 6 Knowledge Modules covering every core chapter of both books
- Interactive "光标移动大法" (Cursor Method) Execution Plan Walkthrough
"""

CHALLENGES = [
    {
        "id": "lab-01",
        "num": 1,
        "title": "索引列套函数失效：拯救被废掉的日期索引",
        "difficulty": "入门",
        "category": "访问路径与索引",
        "book_ref": "《SQL优化核心思想》8.10 &《基于Oracle的SQL优化》1.2",
        "order_sensitive": False,
        "scenario": (
            "业务需要统计 2025 年 6 月份的所有订单数量与总金额。开发在 WHERE 条件中对已有索引的 "
            "`order_date` 列使用了 `REPLACE(order_date, '-', '')` 函数格式化后再比较，导致 5 万行订单表无法走索引范围定位，只能全量扫描！"
        ),
        "bad_sql": (
            "SELECT COUNT(*) AS order_cnt, ROUND(SUM(amount), 2) AS total_amt\n"
            "FROM orders\n"
            "WHERE REPLACE(order_date, '-', '') >= '20250601'\n"
            "  AND REPLACE(order_date, '-', '') < '20250701';"
        ),
        "hints": [
            "观察执行计划：`orders` 表上有 `order_date` 索引，为什么没有走 `SSEK2` 精准范围扫描？",
            "在索引列左侧套用函数（如 `REPLACE`、`TO_CHAR`、`SUBSTR`）会破坏 B-Tree 索引有序性，导致无法范围定位。",
            "等价改写思路：直接对原始列做半开区间范围查询 `order_date >= '2025-06-01' AND order_date < '2025-07-01'`。",
        ],
        "solution_sql": (
            "SELECT COUNT(*) AS order_cnt, ROUND(SUM(amount), 2) AS total_amt\n"
            "FROM orders\n"
            "WHERE order_date >= '2025-06-01'\n"
            "  AND order_date < '2025-07-01';"
        ),
        "takeaway": (
            "**核心原理**：B-Tree 索引存储的是原始列值而非函数运算后的结果。SQL 三段分拆法第三段铁律："
            "绝对不要在 WHERE 过滤列上使用函数！改写为范围查询后，访问路径立即从 `TABLE ACCESS FULL`（全表扫描 680 块）"
            "跃升为 `INDEX RANGE SCAN`。"
        ),
    },
    {
        "id": "lab-02",
        "num": 2,
        "title": "消除标量子查询：告别 SELECT 段的隐形杀手",
        "difficulty": "入门",
        "category": "表连接与子查询",
        "book_ref": "《SQL优化核心思想》5.5 & 8.10 & 9.14",
        "order_sensitive": False,
        "scenario": (
            "报表需要查询所有 VIP 客户的订单编号、订单金额及客户所在城市。开发在 SELECT 列表里写了标量子查询去查 "
            "`customers` 表，且主表还扫描了全部订单。每返回一行就触发一次子查询，效率极低！"
        ),
        "bad_sql": (
            "SELECT o.order_id,\n"
            "       o.amount,\n"
            "       (SELECT c.city FROM customers c WHERE c.cust_id = o.cust_id) AS city\n"
            "FROM orders o\n"
            "WHERE o.cust_id IN (SELECT cust_id FROM customers WHERE tier = 'VIP')\n"
            "  AND o.status = 'SHIPPED';"
        ),
        "hints": [
            "用《SQL优化核心思想》8.10 的「SQL 三段分拆法」看第一段：`SELECT ... FROM` 之间出现了标量子查询！",
            "表 `customers` 被扫描了两次（一次在 SELECT 段，一次在 WHERE 段）。",
            "把标量子查询和 IN 子查询合并为一次 `INNER JOIN customers c ON o.cust_id = c.cust_id`，并带上 `c.tier = 'VIP'`。",
        ],
        "solution_sql": (
            "SELECT o.order_id,\n"
            "       o.amount,\n"
            "       c.city\n"
            "FROM customers c\n"
            "JOIN orders o ON o.cust_id = c.cust_id\n"
            "WHERE c.tier = 'VIP'\n"
            "  AND o.status = 'SHIPPED';"
        ),
        "takeaway": (
            "**核心原理**：标量子查询相当于强制走 Nested Loops，且无法灵活切换驱动表或走 Hash Join。"
            "VIP 客户仅占 `customers` 表的 3%（约 150 人），改写为显式 JOIN 后，可以以小结果集 `customers(tier='VIP')` "
            "驱动 `orders(idx_orders_cust)`，同时彻底消除对 `customers` 表的二次扫描！"
        ),
    },
    {
        "id": "lab-03",
        "num": 3,
        "title": "用 UNION 代替 OR：彻底消灭 FILTER 算子灾难",
        "difficulty": "进阶",
        "category": "查询转换与 FILTER",
        "book_ref": "《SQL优化核心思想》8.2 & 7.1 & 10.8",
        "order_sensitive": False,
        "scenario": (
            "风控系统需要筛查满足以下任一条件的订单：① 状态为 `CANCELLED` 且日期在 `2026-10-01` 之后；"
            "② 或者下单客户属于 `VIP` 等级且金额大于 `24000`。原 SQL 使用 `OR + IN 子查询`，触发了最危险的 `FILTER` 算子！"
        ),
        "bad_sql": (
            "SELECT o.order_id, o.cust_id, o.status, o.amount\n"
            "FROM orders o\n"
            "WHERE (o.status = 'CANCELLED' AND o.order_date >= '2026-10-01')\n"
            "   OR EXISTS (\n"
            "         SELECT 1 FROM customers c\n"
            "         WHERE c.cust_id = o.cust_id AND c.tier = 'VIP' AND o.amount > 24000\n"
            "      );"
        ),
        "hints": [
            "当 WHERE 中同时出现 `OR` 和子查询时，CBO 无法对子查询做非嵌套展开（Unnest），只能全表扫描主表并逐行 FILTER。",
            "参考《SQL优化核心思想》8.2：将 `OR` 拆分成两个独立查询，用 `UNION`（去重）连接！",
            "拆分后：分支一走 `idx_orders_status_date(status, order_date)`；分支二由 `customers(tier='VIP')` 驱动 `idx_orders_cust`！",
        ],
        "solution_sql": (
            "SELECT o.order_id, o.cust_id, o.status, o.amount\n"
            "FROM orders o\n"
            "WHERE o.status = 'CANCELLED'\n"
            "  AND o.order_date >= '2026-10-01'\n"
            "UNION\n"
            "SELECT o.order_id, o.cust_id, o.status, o.amount\n"
            "FROM customers c\n"
            "JOIN orders o ON o.cust_id = c.cust_id\n"
            "WHERE c.tier = 'VIP'\n"
            "  AND o.amount > 24000;"
        ),
        "takeaway": (
            "**核心原理**：《SQL优化核心思想》第 7.1 节与 8.2 节重点强调：`OR` 叠加子查询是导致子查询无法展开（Unnest）"
            "的头号元凶，必然退化为 `FILTER`。用 `UNION` 拆分后，每个分支都能精准命中各自的最优索引，逻辑读断崖式下降！"
        ),
    },
    {
        "id": "lab-04",
        "num": 4,
        "title": "分析函数消自连接：单次扫描求各部门最高薪",
        "difficulty": "进阶",
        "category": "SQL 等价改写",
        "book_ref": "《SQL优化核心思想》8.4 使用分析函数优化自连接",
        "order_sensitive": False,
        "scenario": (
            "人事系统要查询每个部门薪资最高的员工（ename, deptno, sal）。原 SQL 使用关联子查询反复扫描 `emp` 表，"
            "如果员工表扩大到百万级，自连接和关联子查询的 I/O 开销将成倍暴涨！"
        ),
        "bad_sql": (
            "SELECT e.ename, e.deptno, e.sal\n"
            "FROM emp e\n"
            "WHERE e.sal = (\n"
            "    SELECT MAX(e2.sal)\n"
            "    FROM emp e2\n"
            "    WHERE e2.deptno = e.deptno\n"
            ");"
        ),
        "hints": [
            "原 SQL 对 `emp` 表做了关联子查询（每行或每个分组都要再次访问 `emp` 表）。",
            "利用窗口分析函数 `MAX(sal) OVER (PARTITION BY deptno)` 或 `RANK() OVER (PARTITION BY deptno ORDER BY sal DESC)`。",
            "外层套一层子查询筛选 `sal = max_sal`（或 `rk = 1`），整张表只需扫描 1 次！",
        ],
        "solution_sql": (
            "SELECT ename, deptno, sal\n"
            "FROM (\n"
            "    SELECT ename,\n"
            "           deptno,\n"
            "           sal,\n"
            "           MAX(sal) OVER (PARTITION BY deptno) AS max_sal\n"
            "    FROM emp\n"
            ") t\n"
            "WHERE sal = max_sal;"
        ),
        "takeaway": (
            "**核心原理**：《SQL优化核心思想》第 8.4 节经典技巧！凡是看到同一张表被多次引用（自连接 / 关联聚合子查询），"
            "第一时间思考能否用分析函数（`MAX/MIN/SUM/ROW_NUMBER/LAG/LEAD OVER(...)`）改写，把 N 次表扫描降为 1 次！"
        ),
    },
    {
        "id": "lab-05",
        "num": 5,
        "title": "深分页优化：避免全表排序与无效回表",
        "difficulty": "进阶",
        "category": "分页优化",
        "book_ref": "《SQL优化核心思想》8.3 分页语句优化思路 & 9.6",
        "order_sensitive": True,
        "scenario": (
            "运营后台按 `order_id` 排序翻到第 2001 页（每页 20 条，即跳过前 40000 条），同时按 `status = 'COMPLETED'` 过滤。"
            "原 SQL 先把大量字段全部捞出并做 `ORDER BY order_date DESC, order_id DESC` 全排序，耗时极长！"
        ),
        "bad_sql": (
            "SELECT order_id, cust_id, prod_id, status, order_date, amount, remark\n"
            "FROM orders\n"
            "WHERE status = 'PENDING'\n"
            "ORDER BY order_date DESC, order_id DESC\n"
            "LIMIT 20 OFFSET 1500;"
        ),
        "hints": [
            "表 `orders` 上已有组合索引 `idx_orders_status_date(status, order_date)`！",
            "直接 `LIMIT 20 OFFSET 1500` 会先回表读取 1520 行完整记录（含 remark 等大字段），再丢弃前 1500 行！",
            "采用「延迟关联（覆盖索引先定位主键，再回表 20 次）」：子查询仅查 `order_id`（索引叶子节点天然含主键），外层再用 `JOIN orders` 取全部列！",
        ],
        "solution_sql": (
            "SELECT o.order_id, o.cust_id, o.prod_id, o.status, o.order_date, o.amount, o.remark\n"
            "FROM (\n"
            "    SELECT order_id\n"
            "    FROM orders\n"
            "    WHERE status = 'PENDING'\n"
            "    ORDER BY order_date DESC, order_id DESC\n"
            "    LIMIT 20 OFFSET 1500\n"
            ") p\n"
            "JOIN orders o ON o.order_id = p.order_id\n"
            "ORDER BY o.order_date DESC, o.order_id DESC;"
        ),
        "takeaway": (
            "**核心原理**：《SQL优化核心思想》8.3 节说：“分页语句最能考察一个人究竟会不会 SQL 优化。”"
            "核心秘诀是两点：① 利用索引有序性消除 `SORT ORDER BY`；② 先在索引层完成 `OFFSET` 定位主键，只对最终展示的 20 行回表，回表次数从 1520 次直降为 20 次！"
        ),
    },
    {
        "id": "lab-06",
        "num": 6,
        "title": "LIKE 前导通配符陷阱：改写前缀匹配与覆盖索引",
        "difficulty": "入门",
        "category": "访问路径与索引",
        "book_ref": "《SQL优化核心思想》8.7 LIKE 语句优化方法",
        "order_sensitive": False,
        "scenario": (
            "DBA 需要从 `t_objects`（2万行）中找出所有序列命名规范对象（名称以 `SEQ_` 开头）。"
            "但原脚本写成了 `LIKE '%SEQ_%'` 且查了 `SELECT *`，导致索引 `idx_tobj_name` 彻底失效，走了全表扫描！"
            "（注意：本表数据中含 `SEQ_` 的记录均以 `SEQ_` 开头）"
        ),
        "bad_sql": (
            "SELECT object_id, object_name\n"
            "FROM t_objects\n"
            "WHERE object_name LIKE '%SEQ_%';"
        ),
        "hints": [
            "索引根块和分支块只存储前缀信息，`LIKE '%SEQ_%'` 的前导 `%` 会导致 B-Tree 无法定位起始范围。",
            "既然对象名本身就是以 `SEQ_` 开头，去掉前导 `%`，改为 `object_name LIKE 'SEQ_%'`（注意 SQLite 下 `_` 是单字符通配符，可用 `object_name >= 'SEQ_' AND object_name < 'SEQ`'` 或直接利用范围前缀）。",
            "而且你只查 `object_id, object_name`，命中 `idx_tobj_name` 后还能直接走**覆盖索引**，连回表都省了！",
        ],
        "solution_sql": (
            "SELECT object_id, object_name\n"
            "FROM t_objects\n"
            "WHERE object_name >= 'SEQ_'\n"
            "  AND object_name < 'SEQ`';"
        ),
        "takeaway": (
            "**核心原理**：《SQL优化核心思想》8.7 节指出：B-Tree 索引只能加速前缀匹配（`LIKE 'ABC%'` 或等价区间）。"
            "同时因为只查询了 `object_id` 和 `object_name`，索引叶子节点已包含所需全部字段，直接走覆盖索引扫描，实现 0 回表！"
        ),
    },
    {
        "id": "lab-07",
        "num": 7,
        "title": "组合覆盖索引实战：亲手建索引消除回表",
        "difficulty": "进阶",
        "category": "索引设计与回表",
        "book_ref": "《SQL优化核心思想》1.4 回表 & 9.1 组合索引优化案例 & 10.20",
        "order_sensitive": False,
        "scenario": (
            "核心大屏高频查询某渠道（`channel = 'API'`）下某商品类别的高额订单汇总。当前 `orders` 表上没有任何包含 "
            "`channel` 和 `amount` 的索引，导致每次刷新都要全表扫描 5 万行！\n"
            "💡 **提示**：本题你可以直接在右侧「索引管理」面板创建组合覆盖索引，然后点击运行查看性能飞跃！"
        ),
        "bad_sql": (
            "SELECT channel, status, COUNT(*) AS cnt, ROUND(SUM(amount), 2) AS sum_amt\n"
            "FROM orders\n"
            "WHERE channel = 'API'\n"
            "  AND status = 'CANCELLED'\n"
            "GROUP BY channel, status;"
        ),
        "hints": [
            "看看 WHERE 和 SELECT/GROUP BY 用到了哪些列：`channel`、`status`、`amount`。",
            "对比选择性：`status='CANCELLED'` 仅占 2%，`channel='API'` 占 25%，将高选择性等值列放前，并把 `amount` 放进索引尾列组成**覆盖索引**！",
            "在右侧索引面板创建索引：`idx_orders_cov_csa` 在表 `orders` 的列 `status, channel, amount` 上，然后直接重新运行原 SQL（无需改写 SQL）！",
        ],
        "solution_sql": (
            "SELECT channel, status, COUNT(*) AS cnt, ROUND(SUM(amount), 2) AS sum_amt\n"
            "FROM orders\n"
            "WHERE channel = 'API'\n"
            "  AND status = 'CANCELLED'\n"
            "GROUP BY channel, status;"
        ),
        "recommended_index": {
            "name": "idx_orders_cov_csa",
            "table": "orders",
            "columns": "status, channel, amount",
        },
        "takeaway": (
            "**核心原理**：《SQL优化核心思想》10.20 节与 9.1 节黄金法则：当查询只访问少数字段时，将过滤列（高选择性放前）+ 聚合列"
            "建为组合覆盖索引，执行计划中 `TABLE ACCESS BY INDEX ROWID`（回表）直接消失，逻辑读降低一个数量级！"
        ),
    },
    {
        "id": "lab-08",
        "num": 8,
        "title": "NOT IN 陷阱与反连接（Anti Join）优化",
        "difficulty": "进阶",
        "category": "表连接与反连接",
        "book_ref": "《SQL优化核心思想》5.7 反连接（ANTI JOIN）",
        "order_sensitive": False,
        "scenario": (
            "运营要找出「从未下过 `CANCELLED` 取消订单的 VIP 客户」。原 SQL 在 WHERE 里写了相关标量计数子查询 "
            "`(SELECT COUNT(*) FROM orders ...) = 0`，导致每个 VIP 客户都触发一次 `SPL2` 循环探测！请改写为高效反连接（`LEFT JOIN ... IS NULL`）。"
        ),
        "bad_sql": (
            "SELECT c.cust_id, c.cust_name, c.region\n"
            "FROM customers c\n"
            "WHERE c.tier = 'VIP'\n"
            "  AND (\n"
            "      SELECT COUNT(*)\n"
            "      FROM orders o\n"
            "      WHERE o.cust_id = c.cust_id\n"
            "        AND o.status = 'CANCELLED'\n"
            "  ) = 0;"
        ),
        "hints": [
            "《SQL优化核心思想》5.7 节：反连接（Anti Join）应避免在 WHERE 中写 `(SELECT COUNT(*) ...) = 0` 这类相关聚合子查询！",
            "改写为 `LEFT JOIN (SELECT DISTINCT cust_id FROM orders WHERE status = 'CANCELLED') o ON o.cust_id = c.cust_id WHERE o.cust_id IS NULL`。",
            "这样优化器就能把反连接转为一次高效的 `HASH LEFT JOIN` / 反连接，彻底消除 `SPL2` 逐行循环！",
        ],
        "solution_sql": (
            "SELECT c.cust_id, c.cust_name, c.region\n"
            "FROM customers c\n"
            "LEFT JOIN (\n"
            "    SELECT DISTINCT cust_id\n"
            "    FROM orders\n"
            "    WHERE status = 'CANCELLED'\n"
            ") o ON o.cust_id = c.cust_id\n"
            "WHERE c.tier = 'VIP'\n"
            "  AND o.cust_id IS NULL;"
        ),
        "takeaway": (
            "**核心原理**：`NOT IN` 一旦子查询出现任何 `NULL` 值，整个查询会返回 0 行（三值逻辑陷阱），"
            "且在 Oracle 中若列未声明 `NOT NULL` 会退化为低效的 `ANTI NA` 或 `FILTER`。用 `NOT EXISTS` 既安全又能短路退出！"
        ),
    },
    {
        "id": "lab-09",
        "num": 9,
        "title": "子查询非嵌套与避免重复聚合扫描",
        "difficulty": "专家",
        "category": "查询转换",
        "book_ref": "《基于Oracle的SQL优化》4.2 子查询展开 &《SQL优化核心思想》7.1",
        "order_sensitive": False,
        "scenario": (
            "财务系统查询每个 VIP 客户的订单总数与消费总额，原 SQL 在 SELECT 中写了两个独立的关联标量子查询，"
            "导致对 5 万行 `orders` 表反复探测两次！请改写为单次扫描关联聚合。"
        ),
        "bad_sql": (
            "SELECT c.cust_id,\n"
            "       c.cust_name,\n"
            "       (SELECT COUNT(*) FROM orders o WHERE o.cust_id = c.cust_id) AS order_cnt,\n"
            "       (SELECT ROUND(COALESCE(SUM(o.amount), 0), 2) FROM orders o WHERE o.cust_id = c.cust_id) AS total_amt\n"
            "FROM customers c\n"
            "WHERE c.tier = 'VIP';"
        ),
        "hints": [
            "两个标量子查询访问的是同一张 `orders` 表、同一个关联键 `o.cust_id`！",
            "把 `customers(tier='VIP')` 与 `orders` 做一次 `LEFT JOIN`，然后按 `c.cust_id, c.cust_name` 做 `GROUP BY`。",
            "注意使用 `COUNT(o.order_id)` 而不是 `COUNT(*)`，防止没有订单的 VIP 客户被算成 1 单！",
        ],
        "solution_sql": (
            "SELECT c.cust_id,\n"
            "       c.cust_name,\n"
            "       COUNT(o.order_id) AS order_cnt,\n"
            "       ROUND(COALESCE(SUM(o.amount), 0), 2) AS total_amt\n"
            "FROM customers c\n"
            "LEFT JOIN orders o ON o.cust_id = c.cust_id\n"
            "WHERE c.tier = 'VIP'\n"
            "GROUP BY c.cust_id, c.cust_name;"
        ),
        "takeaway": (
            "**核心原理**：将多个关联标量子查询合并为一次 `LEFT JOIN + GROUP BY`（或先聚合再连接），"
            "直接把表扫描次数砍半，同时允许优化器自由选择 `NESTED LOOPS` 或 `HASH JOIN`，是生产环境最立竿见影的改写手段之一！"
        ),
    },
    {
        "id": "lab-10",
        "num": 10,
        "title": "终极综合实战：多病并发慢 SQL 全面重构",
        "difficulty": "专家",
        "category": "SQL优化方法论综合",
        "book_ref": "《基于Oracle的SQL优化》4.10 & 第8章方法论 &《SQL优化核心思想》8.10",
        "order_sensitive": True,
        "scenario": (
            "这是一条典型的「祖传慢 SQL」，同时踩中 4 个大坑：① SELECT 段标量子查询；② WHERE 索引列套函数 `substr`；"
            "③ `OR` 叠加子查询触发 `FILTER`；④ 重复访问 `customers` 表。请综合运用两书方法论将其彻底重构，"
            "按 `order_id` 升序返回前 30 条！"
        ),
        "bad_sql": (
            "SELECT o.order_id,\n"
            "       o.order_date,\n"
            "       o.amount,\n"
            "       (SELECT c.cust_name FROM customers c WHERE c.cust_id = o.cust_id) AS cust_name,\n"
            "       (SELECT p.category FROM products p WHERE p.prod_id = o.prod_id) AS category\n"
            "FROM orders o\n"
            "WHERE substr(o.order_date, 1, 4) = '2025'\n"
            "  AND o.status = 'SHIPPED'\n"
            "  AND o.cust_id IN (SELECT c2.cust_id FROM customers c2 WHERE c2.tier = 'VIP')\n"
            "ORDER BY o.order_id\n"
            "LIMIT 30;"
        ),
        "hints": [
            "第一步（治 WHERE 函数）：把 `substr(o.order_date, 1, 4) = '2025'` 改写为 `o.order_date >= '2025-01-01' AND o.order_date < '2026-01-01'`，激活日期索引！",
            "第二步（治标量子查询 + 重复扫表）：把两个标量子查询和 `IN (SELECT ... customers)` 全部改写为标准的 `JOIN customers c` 和 `JOIN products p`。",
            "第三步：检查 `ORDER BY o.order_id LIMIT 30`，确认过滤后结果集小且彻底消除了 `SPL2` 循环！",
        ],
        "solution_sql": (
            "SELECT o.order_id,\n"
            "       o.order_date,\n"
            "       o.amount,\n"
            "       c.cust_name,\n"
            "       p.category\n"
            "FROM orders o\n"
            "JOIN customers c ON c.cust_id = o.cust_id\n"
            "JOIN products p ON p.prod_id = o.prod_id\n"
            "WHERE o.status = 'SHIPPED'\n"
            "  AND o.order_date >= '2025-01-01'\n"
            "  AND o.order_date < '2026-01-01'\n"
            "  AND c.tier = 'VIP'\n"
            "ORDER BY o.order_id\n"
            "LIMIT 30;"
        ),
        "takeaway": (
            "**核心原理**：面对复杂慢 SQL，严格遵循两书方法论：① 先用「三段分拆法」定位每段病灶；"
            "② 消除索引列函数，让高选择性复合索引 `idx_orders_status_date` 发挥威力；③ 消除标量子查询与重复表扫描；"
            "④ 对比优化前后逻辑读（Buffers）与耗时，确认结果集 100% 等价！"
        ),
    },
]


KNOWLEDGE_MODULES = [
    {
        "id": "mod-core",
        "title": "01. SQL 优化基石概念",
        "book": "双书核心",
        "chapters": "《SQL优化核心思想》Ch1 &《基于Oracle的SQL优化》Ch5",
        "summary": "理解 CBO 做决策的底层数学语言：基数、选择性、直方图、回表与集群因子。",
        "cards": [
            {
                "title": "基数 (Cardinality) 与选择性 (Selectivity)",
                "tag": "必懂公式",
                "content": (
                    "• **基数**：某列唯一值（Distinct Keys）的数量。例如性别列基数为 2，主键基数等于总行数。\n"
                    "• **选择性** = `基数 / 总行数 × 100%`。单独看基数没有意义，必须结合总行数看选择性。\n"
                    "• **黄金法则**：选择性越接近 100%（高选择性），越适合走索引；低选择性列（如只有 2~3 个值且分布均匀）建普通 B-Tree 索引往往弊大于利。"
                ),
                "sql_demo": "SELECT COUNT(DISTINCT owner) AS cardinality,\n       ROUND(COUNT(DISTINCT owner)*100.0/COUNT(*), 2) AS selectivity_pct\nFROM t_objects;",
            },
            {
                "title": "直方图 (Histogram) 与数据倾斜",
                "tag": "数据倾斜救星",
                "content": (
                    "• 没有直方图时，CBO 默认列数据是**均匀分布**的（每值行数 = 总行数 / NDV）。\n"
                    "• 当列数据严重倾斜（例如 `t_objects.owner` 中 `SYS` 占 42%，`SCOTT` 仅占 0.8%）时，必须收集直方图（Frequency / Height Balanced）。\n"
                    "• 有了直方图，CBO 才能做到：查 `owner='SCOTT'` 走索引，查 `owner='SYS'` 走全表扫描！"
                ),
                "sql_demo": "SELECT owner, COUNT(*) AS cnt,\n       ROUND(COUNT(*)*100.0/(SELECT COUNT(*) FROM t_objects), 2) AS pct\nFROM t_objects\nGROUP BY owner ORDER BY cnt DESC;",
            },
            {
                "title": "回表 (TABLE ACCESS BY INDEX ROWID) 与 5% 临界点",
                "tag": "性能杀手",
                "content": (
                    "• 索引叶子节点只存「索引列值 + ROWID」，如果 SELECT 了索引之外的列，就必须根据 ROWID 去表数据块里捞数据，这就是**回表**。\n"
                    "• **为什么返回超过 ~5% 数据时走全表扫描更快？** 因为回表是随机**单块读**，而全表扫描是顺序**多块读**！返回行数太多时，回表产生的海量单块 I/O 会远超全表扫描。\n"
                    "• **解法**：通过组合覆盖索引把 SELECT 列也放进索引，彻底消灭回表！"
                ),
                "sql_demo": "",
            },
            {
                "title": "集群因子 (Clustering Factor)",
                "tag": "索引隐形杀手",
                "content": (
                    "• 衡量**索引叶子节点的排序**与**表中数据物理存放顺序**的吻合程度。\n"
                    "• 最好值 ≈ 表的总块数（`BLOCKS`，顺序存放，回表极快）；最坏值 ≈ 表的总行数（`NUM_ROWS`，极度零散，每次回表都换块）。\n"
                    "• 注意：重建索引（REBUILD）**无法**降低集群因子，只有按索引列重新排序重建表才能改变它。"
                ),
                "sql_demo": "",
            },
        ],
    },
    {
        "id": "mod-xplan",
        "title": "02. 读懂执行计划与光标移动大法",
        "book": "双书核心",
        "chapters": "《基于Oracle的SQL优化》Ch2 &《SQL优化核心思想》Ch3",
        "summary": "不看 Cost，只盯真实基数（A-Rows vs E-Rows）、谓词星号（*）与精确执行顺序。",
        "cards": [
            {
                "title": "为什么优化 SQL 时千万别盲信 Cost？",
                "tag": "颠覆认知",
                "content": (
                    "• 《SQL优化核心思想》Ch 3.4 & 6.1 强调：如果一条 SQL 都慢到需要你优化了，说明 CBO 选错了计划——而 CBO 选错计划的根本原因，往往就是 **Cost 算错了（Rows 估算失真）**！\n"
                    "• 真正要看的是：`Id`（有没有 `*` 号）、`Operation`、`Name`、**E-Rows（估算行数）与 A-Rows（真实行数）的偏差**，以及 **Buffers（逻辑读）**！"
                ),
                "sql_demo": "",
            },
            {
                "title": "获取真实执行计划的黄金方式",
                "tag": "实战必备",
                "content": (
                    "• `EXPLAIN PLAN FOR` 看到的只是**预估计划**，遇到绑定变量窥探或统计信息变更时可能与真实执行计划完全不同！\n"
                    "• 黄金方法：在 SQL 中加入 `/*+ GATHER_PLAN_STATISTICS */`，执行后立即调用：\n"
                    "`SELECT * FROM TABLE(DBMS_XPLAN.DISPLAY_CURSOR(NULL, NULL, 'ALLSTATS LAST'));`\n"
                    "即可看到真实的 `Starts`（执行次数）、`E-Rows`、`A-Rows`、`A-Time` 与 `Buffers`！"
                ),
                "sql_demo": "",
            },
            {
                "title": "光标移动大法：一眼看穿执行顺序",
                "tag": "绝招",
                "content": (
                    "• **口诀**：**最右最上先执行，同级谁上谁先跑**。\n"
                    "• 实操：把光标停在执行计划最顶行，一路向右缩进找到最深的叶子节点（最右）；若同一父节点下有多个同级子节点，上面的先执行（如 Nested Loops 的驱动表、Hash Join 的 Build 表）。\n"
                    "• 👉 可直接前往顶部「可视化实验室 → 光标移动大法」交互演练！"
                ),
                "sql_demo": "",
            },
            {
                "title": "读懂谓词信息：access() vs filter()",
                "tag": "建索引指南",
                "content": (
                    "• Id 前面带 `*` 号，说明该步骤在底部的 `Predicate Information` 中有过滤或定位条件。\n"
                    "• **`access(...)`**：直接通过索引定位数据范围，决定了扫描多少索引叶子块（高效！）。\n"
                    "• **`filter(...)`**：先把数据全捞出来再逐行过滤丢弃（低效！若出现在 `TABLE ACCESS BY INDEX ROWID` 上，说明回表后才过滤，应把该列加入组合索引！）。"
                ),
                "sql_demo": "",
            },
        ],
    },
    {
        "id": "mod-access",
        "title": "03. 访问路径与索引进阶",
        "book": "双书核心",
        "chapters": "《SQL优化核心思想》Ch4 &《基于Oracle的SQL优化》Ch1.2",
        "summary": "掌握 6 大索引扫描方式的区别，明白单块读与多块读的 I/O 哲学。",
        "cards": [
            {
                "title": "6 种常见索引扫描路径速查",
                "tag": "核心图谱",
                "content": (
                    "1. **INDEX UNIQUE SCAN**：主键/唯一索引等值查询，最多返回 1 行，最快。\n"
                    "2. **INDEX RANGE SCAN**：非唯一索引等值或范围查询（`>`, `<`, `BETWEEN`, `LIKE 'A%'`），有序返回。\n"
                    "3. **INDEX FAST FULL SCAN (IFFS)**：多块读扫描整个索引叶子块，**无需回表**，无序，适合 `COUNT(*)` 或覆盖索引聚合！\n"
                    "4. **INDEX FULL SCAN**：单块读按顺序扫描整个索引，常用于消除 `ORDER BY` 排序。\n"
                    "5. **INDEX SKIP SCAN**：联合索引缺少前导列，且前导列基数极低（如性别）时触发；若出现在 NL 被驱动表则是大坑！\n"
                    "6. **INDEX FULL SCAN (MIN/MAX)**：直接取索引最左/最右叶子块，毫秒级返回极值。"
                ),
                "sql_demo": "",
            },
            {
                "title": "组合索引列顺序黄金法则",
                "tag": "架构规范",
                "content": (
                    "• **等值列放前面，范围列（`>`, `<`, `BETWEEN`）放后面**：范围列之后的列无法做 `access` 定位，只能做索引内 `filter`。\n"
                    "• **都是等值列时**：高选择性列放前，或者能同时服务更多高频查询的公共前缀列放前。\n"
                    "• **包含列放最后**：把 SELECT / SUM 中的少量字段追加到索引末尾，形成覆盖索引，彻底干掉回表！"
                ),
                "sql_demo": "",
            },
        ],
    },
    {
        "id": "mod-join",
        "title": "04. 表连接方式与子查询真相",
        "book": "双书核心",
        "chapters": "《SQL优化核心思想》Ch5 &《基于Oracle的SQL优化》Ch1.2 / Ch4",
        "summary": "彻底搞懂 NL / Hash Join / Sort Merge / Semi / Anti / Filter 的适用场景。",
        "cards": [
            {
                "title": "三大表连接方式对比",
                "tag": "核心选型",
                "content": (
                    "• **Nested Loops (嵌套循环)**：驱动表结果集**小**（几行到几千行），且被驱动表**连接列必须有索引**！OLTP 首选，响应最快。\n"
                    "• **Hash Join (哈希连接)**：两张**大表等值连接**的首选！把较小表在 PGA 内存构建 Hash 表，大表扫一次探测；不支持非等值连接（`>`, `<`, `!=`）。\n"
                    "• **Sort Merge Join (排序合并)**：两表先排序再归并，适合**非等值连接**（如 `BETWEEN`）或数据本身已按连接列有序的场景。"
                ),
                "sql_demo": "",
            },
            {
                "title": "IN 与 EXISTS 到底谁快谁慢？",
                "tag": "终结误区",
                "content": (
                    "• 《SQL优化核心思想》5.9 节一针见血：**别死记“外表大用 IN、外表小用 EXISTS”的过时口诀！**\n"
                    "• 现代 CBO 会把 `IN` 和 `EXISTS` 统一转换为**半连接（SEMI JOIN）**，只要没有退化为 `FILTER`，两者本质完全一样——真正决定快慢的是：**谁当驱动表，以及走 Hash Semi Join 还是 NL Semi Join**！"
                ),
                "sql_demo": "",
            },
            {
                "title": "高危算子：FILTER 与 笛卡尔积 (MERGE JOIN CARTESIAN)",
                "tag": "红线预警",
                "content": (
                    "• **多子节点的 FILTER**：类似强制 NL，外层每行都触发一次内层子查询，常由 `OR + 子查询` 或复杂相关子查询引发。\n"
                    "• **笛卡尔积**：漏写连接条件，或者 CBO 误把某表统计信息估算成 `Rows = 1`（过期统计信息导致），结果实际有几万行，瞬间打爆 CPU 和 TEMP 表空间！"
                ),
                "sql_demo": "",
            },
        ],
    },
    {
        "id": "mod-transform",
        "title": "05. 查询转换、绑定变量与执行计划稳定",
        "book": "《基于Oracle的SQL优化》核心",
        "chapters": "《基于Oracle的SQL优化》Ch2.6 / Ch3 / Ch4 &《SQL优化核心思想》Ch7",
        "summary": "看穿 CBO 在背后偷偷改写 SQL 的魔法，掌控绑定变量与 SPM。",
        "cards": [
            {
                "title": "三大必懂查询转换 (Query Transformation)",
                "tag": "CBO 黑魔法",
                "content": (
                    "1. **子查询展开 (Subquery Unnesting)**：把 WHERE 中的子查询改写为表连接，消除 FILTER。\n"
                    "2. **视图合并 (View Merging)**：把内联视图/普通视图拆开与主查询合并，让优化器自由调整表连接顺序（注意：视图内写 `ROWNUM`、`UNION ALL`、`DISTINCT` 会阻止合并！）。\n"
                    "3. **谓词推入 (Join Predicate Pushdown / JPPD)**：无法视图合并时，把外层的过滤/连接条件推入视图内部，大幅缩小视图结果集！"
                ),
                "sql_demo": "",
            },
            {
                "title": "绑定变量、窥探 (Bind Peeking) 与 ACS",
                "tag": "OLTP 命脉",
                "content": (
                    "• **绑定变量**：把硬解析（Hard Parse，争用 Library Cache Latch）变为软解析（Soft Parse），OLTP 高并发系统必备。\n"
                    "• **绑定变量窥探陷阱**：首次硬解析时传入 `owner='SCOTT'` 生成了索引计划，后续传入 `owner='SYS'` 却复用了这个索引计划，导致灾难性回表！\n"
                    "• **Oracle 11g 自适应游标共享 (ACS)**：识别到绑定变量敏感（Bind Sensitive）后自动分裂出多条子游标，按值选用不同执行计划。"
                ),
                "sql_demo": "",
            },
            {
                "title": "Hint 实战与执行计划稳定 (SQL Profile / SPM)",
                "tag": "生产护航",
                "content": (
                    "• **常用 Hint**：`/*+ LEADING(a b) USE_NL(b) */`、`/*+ USE_HASH(a b) */`、`/*+ INDEX(t idx_name) */`、`/*+ FULL(t) */`、`/*+ UNNEST */`、`/*+ PUSH_PRED(v) */`、`/*+ PARALLEL(t 8) */`。\n"
                    "• **Hint 失效常见原因**：表起了别名却在 Hint 里写原表名（必须写别名！）、语法拼错、忽略了 Query Block 名称。\n"
                    "• **稳定计划**：生产环境不改代码即可通过 **SQL Plan Management (SPM)** 或 **SQL Profile** 锁定最优执行计划。"
                ),
                "sql_demo": "",
            },
        ],
    },
    {
        "id": "mod-method",
        "title": "06. 实战方法论与 20 条全自动 SQL 审核红线",
        "book": "双书精华收官",
        "chapters": "《SQL优化核心思想》Ch8 & Ch10 &《基于Oracle的SQL优化》Ch8",
        "summary": "拿到一条 500 行慢 SQL 如何 3 分钟定位病灶？记住三段分拆法与审核清单。",
        "cards": [
            {
                "title": "SQL 三段分拆法（快速诊断长 SQL）",
                "tag": "3分钟排障",
                "content": (
                    "把任意复杂 SQL 拆成三段逐段体检：\n"
                    "• **第一段 (`SELECT ... FROM`)**：严查有没有**标量子查询**、有没有**自定义函数**、有没有滥用 `SELECT *`。\n"
                    "• **第二段 (`FROM ... WHERE`)**：找出**大表**；检查内联视图/子查询能否单独跑通、能否视图合并或谓词推入；检查外连接是否锁死了驱动表顺序；检查同一表是否被反复扫描。\n"
                    "• **第三段 (`WHERE ...`)**：严查过滤列有没有**套函数 / 隐式类型转换 / `LIKE '%xx'`**；检查子查询能否 Unnest；检查有没有 `OR + 子查询`。"
                ),
                "sql_demo": "",
            },
            {
                "title": "全自动 SQL 审核高频 10 大红线",
                "tag": "上线必检",
                "content": (
                    "1. 外键未建索引（主表删除/更新引发子表全表锁与全表扫描）\n"
                    "2. 数据倾斜列未收集直方图\n"
                    "3. `SELECT *` 导致无法走覆盖索引\n"
                    "4. `SELECT` 段包含标量子查询或自定义函数\n"
                    "5. 同一张表被多次反复调用（可用分析函数消除）\n"
                    "6. 执行计划出现多子节点 `FILTER` 或 `MERGE JOIN CARTESIAN`\n"
                    "7. Nested Loops 驱动表返回行数过多，或被驱动表走了 `TABLE ACCESS FULL` / `INDEX SKIP SCAN`\n"
                    "8. 大表出现无索引 `TABLE ACCESS FULL`\n"
                    "9. 走了低选择性索引（大量回表）\n"
                    "10. 回表后再过滤高选择性列（应扩充为组合索引）"
                ),
                "sql_demo": "",
            },
        ],
    },
]


# Interactive "光标移动大法" Execution Plan (Book 2 Ch 3.4)
CURSOR_METHOD_PLAN = {
    "title": "经典多表关联执行计划 — 光标移动大法实战",
    "sql": (
        "SELECT o.order_id, c.cust_name, p.prod_name, o.amount\n"
        "FROM customers c\n"
        "JOIN orders o ON o.cust_id = c.cust_id\n"
        "JOIN products p ON p.prod_id = o.prod_id\n"
        "WHERE c.tier = 'VIP'\n"
        "  AND o.status = 'PENDING'\n"
        "ORDER BY o.amount DESC;"
    ),
    "rows": [
        {"id": 0, "indent": 0, "star": False, "op": "SELECT STATEMENT", "name": "", "rows": 45, "exec_order": 9,
         "explain": "第 9 步（最终输出）：把排好序的最终结果集返回给客户端。"},
        {"id": 1, "indent": 1, "star": False, "op": "SORT ORDER BY", "name": "", "rows": 45, "exec_order": 8,
         "explain": "第 8 步：对连接完成的 45 行结果按 o.amount DESC 排序（因为只有 45 行，内存排序极快）。"},
        {"id": 2, "indent": 2, "star": True, "op": "HASH JOIN", "name": "", "rows": 45, "exec_order": 7,
         "explain": "第 7 步：拿到上方（Id=3）的结果作为 Build 表建哈希表，用下方（Id=8）扫描到的 PRODUCTS 作为 Probe 表完成哈希连接！"},
        {"id": 3, "indent": 3, "star": False, "op": "NESTED LOOPS", "name": "", "rows": 45, "exec_order": 5,
         "explain": "第 5 步：嵌套循环连接！把上方驱动表（CUSTOMERS）的每一行传入下方被驱动表（ORDERS），组装出 45 行中间结果。"},
        {"id": 4, "indent": 4, "star": False, "op": "TABLE ACCESS BY INDEX ROWID", "name": "CUSTOMERS", "rows": 150, "exec_order": 2,
         "explain": "第 2 步：根据 Id=5 返回的 150 个 ROWID 回表读取 CUSTOMERS 表的 cust_name。"},
        {"id": 5, "indent": 5, "star": True, "op": "INDEX RANGE SCAN", "name": "IDX_CUSTOMERS_TIER", "rows": 150, "exec_order": 1,
         "explain": "第 1 步（最右最上！）：光标一路向右下探，Id=5 是最深且最靠上的叶子节点，先通过索引找出 150 个 VIP 客户！"},
        {"id": 6, "indent": 4, "star": True, "op": "TABLE ACCESS BY INDEX ROWID", "name": "ORDERS", "rows": 45, "exec_order": 4,
         "explain": "第 4 步：拿到 Id=7 索引定位的 ROWID 回表，并执行 filter(status='PENDING') 过滤出待处理订单。"},
        {"id": 7, "indent": 5, "star": True, "op": "INDEX RANGE SCAN", "name": "IDX_ORDERS_CUST", "rows": 1500, "exec_order": 3,
         "explain": "第 3 步：在 NESTED LOOPS 下，驱动表每吐出 1 个 cust_id，就通过 IDX_ORDERS_CUST 精准查找该客户的订单。"},
        {"id": 8, "indent": 3, "star": False, "op": "TABLE ACCESS FULL", "name": "PRODUCTS", "rows": 800, "exec_order": 6,
         "explain": "第 6 步：HASH JOIN 的第二个子节点（与 Id=3 同级但在下方），对 800 行商品小表做多块全表扫描以探测哈希表。"},
    ],
}


# 10 High-Frequency DBA Interview & Practical Quiz Questions (from BOTH books)
QUIZ_QUESTIONS = [
    {
        "id": "q1",
        "question": "对一张表上的 B-Tree 索引执行 ALTER INDEX ... REBUILD（重建索引），能否有效降低该索引的集群因子（Clustering Factor）？",
        "options": [
            "可以，重建索引会把索引叶子块和表块重新对齐",
            "不可以，集群因子由表数据的物理存放顺序决定，重建索引无法改变它",
            "只有在线重建（ONLINE）才能降低集群因子",
            "取决于表是否有直方图统计信息",
        ],
        "answer": 1,
        "book_ref": "《SQL优化核心思想》1.5 集群因子 &《基于Oracle的SQL优化》5.4",
        "explain": "集群因子衡量的是索引键值顺序与表数据块物理顺序的吻合度。重建索引只会整理索引自身碎片，不会移动表里的数据行，所以无法降低集群因子；只有按索引列重新排序重建表才能改变它。",
    },
    {
        "id": "q2",
        "question": "在无法避免回表的情况下，为什么当查询返回表中超过约 5% 的数据时，全表扫描往往比走索引更快？",
        "options": [
            "因为索引树太深，读取根块和分支块很慢",
            "因为全表扫描支持并行，而索引不支持",
            "因为回表是随机单块读，而全表扫描是顺序多块读，返回行数过多时回表单块 I/O 代价远超全表扫描",
            "因为超过 5% 时 Oracle 会自动禁用索引",
        ],
        "answer": 2,
        "book_ref": "《SQL优化核心思想》1.4 回表 & 4.2 单块读与多块读",
        "explain": "性能损失的罪魁祸首是「回表」产生的海量随机单块读（db file sequential read），而全表扫描通过多块读（db file scattered read）一次 I/O 可读入多个数据块。",
    },
    {
        "id": "q3",
        "question": "关于 IN 和 EXISTS 谁更快，《SQL优化核心思想》给出的核心结论是什么？",
        "options": [
            "外表大用 IN，外表小用 EXISTS，这是绝对铁律",
            "EXISTS 永远比 IN 快",
            "现代 CBO 会把两者都转为半连接（Semi Join），只要不退化为 FILTER，两者本质一样，关键在于控制驱动表与连接方式",
            "IN 只能走 Hash Join，EXISTS 只能走 Nested Loops",
        ],
        "answer": 2,
        "book_ref": "《SQL优化核心思想》5.9 IN与EXISTS谁快谁慢",
        "explain": "不要死记过时的“外表大用 IN、外表小用 EXISTS”口诀。只要子查询成功展开（Unnest）为半连接，两者等价；真正决定性能的是谁当驱动表以及走 Hash Semi Join 还是 NL Semi Join。",
    },
    {
        "id": "q4",
        "question": "为什么在 WHERE 条件中同时出现 OR 和子查询（例如 WHERE a=1 OR id IN (SELECT ...)）极易引发严重性能问题？",
        "options": [
            "因为 OR 会强制锁表",
            "因为 OR 叠加子查询会导致 CBO 无法做子查询非嵌套展开（Unnest），退化为多子节点 FILTER 逐行循环",
            "因为 OR 会清空 Buffer Cache",
            "因为 OR 不支持绑定变量",
        ],
        "answer": 1,
        "book_ref": "《SQL优化核心思想》7.1 & 8.2 使用UNION代替OR",
        "explain": "当 OR 与子查询同时出现时，子查询无法展开，执行计划会出现带两个以上子节点的 FILTER（主表每吐一行就驱动一次子查询）。经典解法是改写为 UNION 拆成两个独立分支！",
    },
    {
        "id": "q5",
        "question": "运用「光标移动大法」阅读 Oracle 执行计划时，执行顺序的核心口诀是什么？",
        "options": [
            "从 Id=0 开始依次往下执行",
            "Cost 最小的步骤最先执行",
            "最右最上先执行，同级谁上谁先跑",
            "最左最下先执行，同级谁下谁先跑",
        ],
        "answer": 2,
        "book_ref": "《SQL优化核心思想》3.4 运用光标移动大法阅读执行计划",
        "explain": "执行计划是一棵缩进树：缩进最深（最右）的叶子节点最先执行；同一父节点下的多个同级子节点，排在上面的先执行（如 NL 的驱动表、Hash Join 的 Build 表）。",
    },
    {
        "id": "q6",
        "question": "在 Oracle 中查看 SQL 真实执行计划（含真实执行行数 A-Rows、真实耗时 A-Time 和逻辑读 Buffers），最推荐的方式是？",
        "options": [
            "EXPLAIN PLAN FOR + DBMS_XPLAN.DISPLAY",
            "加 /*+ GATHER_PLAN_STATISTICS */ 执行后调用 DBMS_XPLAN.DISPLAY_CURSOR(NULL, NULL, 'ALLSTATS LAST')",
            "只看执行计划里的 Cost 值",
            "查看 USER_TABLES.NUM_ROWS",
        ],
        "answer": 1,
        "book_ref": "《基于Oracle的SQL优化》2.3 &《SQL优化核心思想》3.1.3",
        "explain": "EXPLAIN PLAN FOR 只是预估计划，遇到绑定变量窥探时可能与真实计划完全不符；只有加上 GATHER_PLAN_STATISTICS 并调用 DISPLAY_CURSOR('ALLSTATS LAST') 才能看到真实的 A-Rows、Starts 和 Buffers。",
    },
    {
        "id": "q7",
        "question": "在执行计划底部的 Predicate Information 中，看到某行 `TABLE ACCESS BY INDEX ROWID` 上出现 `filter(...)`，说明什么？",
        "options": [
            "说明该条件已经通过索引精准定位了",
            "说明先回表读出了大量数据，再在表块层面做过滤丢弃，通常可将该过滤列加入组合索引",
            "说明发生了笛卡尔积",
            "说明走了覆盖索引",
        ],
        "answer": 1,
        "book_ref": "《SQL优化核心思想》3.3 怎么通过查看执行计划建立索引 & 10.19",
        "explain": "access() 表示索引精准定位，filter() 出现在回表步骤（TABLE ACCESS BY INDEX ROWID）上说明索引没过滤干净、白白回表后才丢弃，把高选择性的 filter 列加入组合索引能大幅减少回表！",
    },
    {
        "id": "q8",
        "question": "使用「SQL 三段分拆法」快速诊断长 SQL 时，第一段（SELECT ... FROM 之间）最应该警惕哪两类写法？",
        "options": [
            "ORDER BY 和 GROUP BY",
            "标量子查询和自定义函数",
            "INNER JOIN 和 LEFT JOIN",
            "BETWEEN 和 LIKE",
        ],
        "answer": 1,
        "book_ref": "《SQL优化核心思想》8.10 SQL三段分拆法",
        "explain": "SELECT 与 FROM 之间一旦出现标量子查询或自定义函数，主表每返回一行就会反复调用一次，等效于强制走 Nested Loops，是长 SQL 最常见的隐形性能杀手！",
    },
    {
        "id": "q9",
        "question": "写 Oracle Hint 时，下面哪种情况最容易导致 Hint 被优化器默默忽略？",
        "options": [
            "在 SELECT 关键字后紧跟 /*+ ... */",
            "SQL 中给表起了别名（如 FROM orders o），但 Hint 里写的却是原表名 /*+ INDEX(orders idx1) */",
            "使用小写字母写 Hint",
            "同时写了 LEADING 和 USE_NL",
        ],
        "answer": 1,
        "book_ref": "《基于Oracle的SQL优化》6.3 Hint被Oracle忽略的常见情形",
        "explain": "只要表在 FROM 子句中起了别名，Hint 中就必须写别名（如 /*+ INDEX(o idx1) */），写原表名会被 Oracle 直接当成无效 Hint 静默忽略！",
    },
    {
        "id": "q10",
        "question": "当 SQL 需要查「每个部门薪资最高的员工」时，原 SQL 用关联子查询自连接扫描了两次 EMP 表，最优等价改写方式是？",
        "options": [
            "给 EMP 表加一个全字段索引",
            "用窗口分析函数 MAX(sal) OVER (PARTITION BY deptno) 或 RANK() OVER(...) 一次扫描完成",
            "把 WHERE 里的子查询改成 IN",
            "加 /*+ PARALLEL(emp 8) */",
        ],
        "answer": 1,
        "book_ref": "《SQL优化核心思想》8.4 使用分析函数优化自连接",
        "explain": "分析函数（Window Function）可以在单次表扫描内完成分组求极值/排名，彻底消除自连接和关联子查询循环（在我们的 DM8 实操关卡 4 中实测提速超 120 倍！）。",
    },
]


# ==================== NEW MODULE: HINT SPECIALIZED TRAINING ====================
HINT_CHEATSHEET = [
    {
        "syntax": "/*+ FULL(t) */",
        "title": "强制全表扫描",
        "desc": "当过滤命中大比例数据（>5%），强行走索引回表极慢时，强制走多块全表扫描（CSCN2 / TABLE ACCESS FULL）。",
    },
    {
        "syntax": "/*+ INDEX(t IDX_NAME) */",
        "title": "强制走指定索引",
        "desc": "当统计信息过期或直方图缺失导致 CBO 误走全表扫描时，强制指定表别名 t 走某索引（SSEK2 / INDEX RANGE SCAN）。",
    },
    {
        "syntax": "/*+ USE_NL(a b) */",
        "title": "强制嵌套循环 (NL)",
        "desc": "驱动表结果集极小且被驱动表连接列有索引时，强制走 NESTED LOOPS，避免对大表全扫建哈希表。",
    },
    {
        "syntax": "/*+ USE_HASH(a b) */",
        "title": "强制哈希连接 (HJ)",
        "desc": "两张较大结果集做等值关联时，强制走 HASH JOIN，避免灾难性的数万次嵌套循环回表！",
    },
    {
        "syntax": "/*+ ORDER */",
        "title": "锁定连接顺序",
        "desc": "强制优化器严格按照 FROM 子句从左到右的顺序连接表（对应 Oracle 的 /*+ ORDERED */ / /*+ LEADING(...) */）。",
    },
    {
        "syntax": "/*+ STAT(t, 100) */",
        "title": "修正估算行数",
        "desc": "达梦版 /*+ CARDINALITY(t 100) */：当统计信息严重失真时，手动告诉 CBO 表 t 的真实基数以纠正计划。",
    },
]

HINT_CHALLENGES = [
    {
        "id": "hint-01",
        "num": 1,
        "title": "纠正错误的索引 Hint：/*+ FULL(t) */ 拯救 5 万次回表",
        "difficulty": "入门",
        "category": "访问路径 Hint",
        "book_ref": "《基于Oracle的SQL优化》6.4 &《SQL优化核心思想》1.4 回表",
        "order_sensitive": False,
        "required_ops": ["CSCN2"],
        "forbidden_ops": ["BLKUP2"],
        "scenario": (
            "12 万行 `t_objects` 表中 `owner = 'SYS'` 占比高达 **42%（约 5 万行）**，且需要查询非索引列 `object_type, status`。"
            "开发误加了 `/*+ INDEX(t IDX_TOBJ_OWNER) */`，导致 5 万次随机单块回表（`BLKUP2`）！\n"
            "🎯 **任务**：用 `/*+ FULL(t) */` 替换错误的索引 Hint，让优化器改走多块全表扫描（`CSCN2`），消除 `BLKUP2` 回表！"
        ),
        "bad_sql": (
            "SELECT /*+ INDEX(t IDX_TOBJ_OWNER) */\n"
            "       t.object_type, COUNT(*) AS cnt\n"
            "FROM t_objects t\n"
            "WHERE t.owner = 'SYS'\n"
            "  AND t.status = 'VALID'\n"
            "GROUP BY t.object_type;"
        ),
        "hints": [
            "观察当前执行计划：因为强行走了 `IDX_TOBJ_OWNER`，出现了 `BLKUP2`（二次回表 50,400 行）！",
            "把 `/*+ INDEX(t IDX_TOBJ_OWNER) */` 改为 `/*+ FULL(t) */`（注意必须写表别名 `t`）。",
            "改完后检查执行计划：`BLKUP2` 彻底消失，变成顺序多块读 `CSCN2`！",
        ],
        "solution_sql": (
            "SELECT /*+ FULL(t) */\n"
            "       t.object_type, COUNT(*) AS cnt\n"
            "FROM t_objects t\n"
            "WHERE t.owner = 'SYS'\n"
            "  AND t.status = 'VALID'\n"
            "GROUP BY t.object_type;"
        ),
        "takeaway": (
            "**核心原理**：索引不是银弹！当返回数据占比远超 5% 且必须回表时，硬加 `INDEX` Hint 会造成灾难性随机 I/O。"
            "用 `/*+ FULL(t) */` 改走顺序多块全表扫描，逻辑读与耗时双双大幅下降！"
        ),
    },
    {
        "id": "hint-02",
        "num": 2,
        "title": "小表驱动大表：/*+ USE_NL(c o) */ 替代低效 Hash Join",
        "difficulty": "入门",
        "category": "连接方式 Hint",
        "book_ref": "《基于Oracle的SQL优化》6.4 与表连接方法相关的 Hint",
        "order_sensitive": False,
        "required_ops": ["NEST LOOP"],
        "forbidden_ops": ["HASH2"],
        "scenario": (
            "查询 `CUSTOMERS`（3 万行）中某个高信用 VIP 客户群（`tier = 'VIP' AND city = 'SHANGHAI'`，仅约 110 人）的 30 万行 `ORDERS` 订单汇总。"
            "原 SQL 被硬塞了 `/*+ USE_HASH(c o) */`，迫使数据库扫描整个 30 万行大表 `ORDERS` 去探测哈希表！\n"
            "🎯 **任务**：改用 `/*+ USE_NL(c o) */`，让小结果集 `c` 直接走索引嵌套循环探测 `IDX_ORDERS_CUST`！"
        ),
        "bad_sql": (
            "SELECT /*+ USE_HASH(c o) */\n"
            "       c.cust_name, COUNT(o.order_id) AS ord_cnt, ROUND(SUM(o.amount), 2) AS total_amt\n"
            "FROM customers c\n"
            "JOIN orders o ON o.cust_id = c.cust_id\n"
            "WHERE c.tier = 'VIP'\n"
            "  AND c.city = 'SHANGHAI'\n"
            "GROUP BY c.cust_name;"
        ),
        "hints": [
            "看优化前计划：`HASH2 INNER JOIN` 对 30 万行 `ORDERS` 做了全表扫描（`CSCN2`）！",
            "`ORDERS(CUST_ID)` 上已有索引 `IDX_ORDERS_CUST`，而驱动表 `customers` 过滤后只有约 110 行。",
            "将 `/*+ USE_HASH(c o) */` 改为 `/*+ USE_NL(c o) */`，立即激活 `NEST LOOP INDEX JOIN2`！",
        ],
        "solution_sql": (
            "SELECT /*+ USE_NL(c o) */\n"
            "       c.cust_name, COUNT(o.order_id) AS ord_cnt, ROUND(SUM(o.amount), 2) AS total_amt\n"
            "FROM customers c\n"
            "JOIN orders o ON o.cust_id = c.cust_id\n"
            "WHERE c.tier = 'VIP'\n"
            "  AND c.city = 'SHANGHAI'\n"
            "GROUP BY c.cust_name;"
        ),
        "takeaway": (
            "**核心原理**：OLTP 场景“小结果集驱动大表索引”是 `NESTED LOOPS` 的绝对主场！"
            "用 `/*+ USE_NL(c o) */` 消除 30 万行大表全扫，耗时与逻辑读瞬间暴降！"
        ),
    },
    {
        "id": "hint-03",
        "num": 3,
        "title": "两大表等值关联：/*+ USE_HASH(o oi) */ 消灭嵌套循环风暴",
        "difficulty": "进阶",
        "category": "连接方式 Hint",
        "book_ref": "《基于Oracle的SQL优化》1.2 & 6.4 Hash 连接 Hint",
        "order_sensitive": False,
        "required_ops": ["HASH2"],
        "forbidden_ops": ["NEST LOOP"],
        "scenario": (
            "财务统计 2025 年全年订单（约 7.8 万行）关联 12 万行订单明细 `ORDER_ITEMS` 的各仓库销售总额。"
            "原 SQL 误写了 `/*+ USE_NL(o oi) */`，导致 7.8 万行驱动表循环探测 12 万行明细表数万次！\n"
            "🎯 **任务**：改用 `/*+ USE_HASH(o oi) */`，让两张大表走一次高效的 `HASH2 INNER JOIN`！"
        ),
        "bad_sql": (
            "SELECT /*+ USE_NL(o oi) */\n"
            "       oi.warehouse_code, COUNT(*) AS item_cnt, ROUND(SUM(oi.subtotal), 2) AS sum_sub\n"
            "FROM orders o\n"
            "JOIN order_items oi ON oi.order_id = o.order_id\n"
            "WHERE o.order_date >= '2025-01-01'\n"
            "  AND o.order_date < '2026-01-01'\n"
            "GROUP BY oi.warehouse_code;"
        ),
        "hints": [
            "驱动表 `orders` 过滤 2025 全年后仍有近 7.8 万行，绝不适合走 Nested Loops！",
            "两表是等值连接（`oi.order_id = o.order_id`），且参与关联的数据量都很大。",
            "把 `/*+ USE_NL(o oi) */` 改为 `/*+ USE_HASH(o oi) */`！",
        ],
        "solution_sql": (
            "SELECT /*+ USE_HASH(o oi) */\n"
            "       oi.warehouse_code, COUNT(*) AS item_cnt, ROUND(SUM(oi.subtotal), 2) AS sum_sub\n"
            "FROM orders o\n"
            "JOIN order_items oi ON oi.order_id = o.order_id\n"
            "WHERE o.order_date >= '2025-01-01'\n"
            "  AND o.order_date < '2026-01-01'\n"
            "GROUP BY oi.warehouse_code;"
        ),
        "takeaway": (
            "**核心原理**：《SQL优化核心思想》10.9 节红线——严禁让返回数万行的结果集去走 Nested Loops！"
            "大结果集等值关联必须使用 `HASH JOIN`，一次构建哈希表 + 一次探测，I/O 和 CPU 开销远低于 NL！"
        ),
    },
    {
        "id": "hint-04",
        "num": 4,
        "title": "抓出失效 Hint 陷阱：表别名写错导致 Hint 被静默忽略",
        "difficulty": "进阶",
        "category": "Hint 失效排查",
        "book_ref": "《基于Oracle的SQL优化》6.3 Hint 被 Oracle 忽略的常见情形",
        "order_sensitive": False,
        "required_ops": ["SSEK2"],
        "forbidden_ops": ["CSCN2"],
        "scenario": (
            "开发想强制让 `t_objects`（12 万行）在查询 `owner = 'SCOTT'`（仅 0.8%，约 960 行）时走索引 `IDX_TOBJ_OWNER`，"
            "但却同时在前面留了个 `FULL(t)` 且把索引 Hint 写成了原表名 `INDEX(t_objects IDX_TOBJ_OWNER)`（表已起别名 `t`）导致索引 Hint 彻底失效！\n"
            "🎯 **任务**：修正 Hint，使用正确的表别名 `/*+ INDEX(t IDX_TOBJ_OWNER) */`，让计划真正切换到 `SSEK2`！"
        ),
        "bad_sql": (
            "SELECT /*+ FULL(t) INDEX(t_objects IDX_TOBJ_OWNER) */\n"
            "       t.object_id, t.object_name, t.object_type\n"
            "FROM t_objects t\n"
            "WHERE t.owner = 'SCOTT'\n"
            "  AND t.status = 'INVALID';"
        ),
        "hints": [
            "《基于Oracle的SQL优化》6.3 铁律：只要表起了别名（`FROM t_objects t`），Hint 里写原表名 `t_objects` 会被优化器静默忽略！",
            "同时删掉冲突的 `FULL(t)`，只保留正确别名的 `/*+ INDEX(t IDX_TOBJ_OWNER) */`。",
            "运行后观察执行计划：`CSCN2`（12 万行全扫）立即变为 `SSEK2`（仅扫 960 行）！",
        ],
        "solution_sql": (
            "SELECT /*+ INDEX(t IDX_TOBJ_OWNER) */\n"
            "       t.object_id, t.object_name, t.object_type\n"
            "FROM t_objects t\n"
            "WHERE t.owner = 'SCOTT'\n"
            "  AND t.status = 'INVALID';"
        ),
        "takeaway": (
            "**核心原理**：生产环境中 80% 的“Hint 没生效”都是因为表起了别名但 Hint 里写了原表名，或者多个 Hint 互相冲突！"
            "写完 Hint 后务必看 `EXPLAIN` 验证目标算子是否真的出现！"
        ),
    },
    {
        "id": "hint-05",
        "num": 5,
        "title": "四表星型关联：/*+ ORDER USE_NL(...) */ 精准锁定驱动链",
        "difficulty": "专家",
        "category": "多表连接顺序 Hint",
        "book_ref": "《基于Oracle的SQL优化》6.4 LEADING / ORDERED + USE_NL",
        "order_sensitive": False,
        "required_ops": ["NEST LOOP"],
        "forbidden_ops": ["CSCN2"],
        "scenario": (
            "四表复杂关联：`SUPPLIERS(200行) → PRODUCTS(3千行) → ORDER_ITEMS(12万行) → ORDERS(30万行)`，"
            "查询日本四星级供应商（`s.country = 'JAPAN' AND s.rating = 4`，共 40 家，进一步限 `s.lead_days <= 5` 仅约 **8 家**！）的商品在 `2026-06` 月之后的订单明细总额。\n"
            "原 SQL 误用了 `/*+ USE_HASH(s p) USE_HASH(p oi) USE_HASH(oi o) */`，把 12 万行明细表和 30 万行订单大表全部全表扫描了！\n"
            "🎯 **任务**：按从最小结果集出发的顺序，改用 `/*+ ORDER USE_NL(s p) USE_NL(p oi) USE_NL(oi o) */` 精准走索引链，彻底消灭大表 `CSCN2`！"
        ),
        "bad_sql": (
            "SELECT /*+ USE_HASH(s p) USE_HASH(p oi) USE_HASH(oi o) */\n"
            "       s.supplier_name, COUNT(*) AS item_cnt, ROUND(SUM(oi.subtotal), 2) AS total_sales\n"
            "FROM suppliers s\n"
            "JOIN products p ON p.supplier_id = s.supplier_id\n"
            "JOIN order_items oi ON oi.prod_id = p.prod_id\n"
            "JOIN orders o ON o.order_id = oi.order_id\n"
            "WHERE s.country = 'JAPAN'\n"
            "  AND s.rating = 4\n"
            "  AND s.lead_days <= 5\n"
            "  AND o.order_date >= '2026-06-01'\n"
            "GROUP BY s.supplier_name;"
        ),
        "hints": [
            "计算每步基数：`suppliers` 过滤后只有 ~8 行 → 关联 `products(IDX_PRODUCTS_SUPP)` 仅 ~120 行 → 关联 `order_items(IDX_OITEMS_PROD)` 仅 ~4800 行 → 主键关联 `orders`！",
            "原 SQL 用 `USE_HASH` 强行对 12 万行 `ORDER_ITEMS` 和 30 万行 `ORDERS` 做了全表扫描（`CSCN2`）。",
            "将 Hint 改为 `/*+ ORDER USE_NL(s p) USE_NL(p oi) USE_NL(oi o) */`，整条链路一路精准走索引！",
        ],
        "solution_sql": (
            "SELECT /*+ ORDER USE_NL(s p) USE_NL(p oi) USE_NL(oi o) */\n"
            "       s.supplier_name, COUNT(*) AS item_cnt, ROUND(SUM(oi.subtotal), 2) AS total_sales\n"
            "FROM suppliers s\n"
            "JOIN products p ON p.supplier_id = s.supplier_id\n"
            "JOIN order_items oi ON oi.prod_id = p.prod_id\n"
            "JOIN orders o ON o.order_id = oi.order_id\n"
            "WHERE s.country = 'JAPAN'\n"
            "  AND s.rating = 4\n"
            "  AND s.lead_days <= 5\n"
            "  AND o.order_date >= '2026-06-01'\n"
            "GROUP BY s.supplier_name;"
        ),
        "takeaway": (
            "**核心原理**：多表关联调优的灵魂是「把过滤性最强、结果集最小的表放最前面当驱动表，沿着外键索引一路 NL 穿针引线」！"
            "用 `ORDER`（Oracle 中为 `LEADING`）锁死驱动顺序 + `USE_NL` 锁死连接方式，四表关联从几百毫秒降到几毫秒！"
        ),
    },
    {
        "id": "hint-06",
        "num": 6,
        "title": "大表报表聚合与索引覆盖 vs 全表扫描：/*+ FULL(o) */",
        "difficulty": "专家",
        "category": "统计与聚合 Hint",
        "book_ref": "《基于Oracle的SQL优化》6.4 & 第7章大表统计优化",
        "order_sensitive": False,
        "required_ops": ["CSCN2"],
        "forbidden_ops": ["BLKUP2"],
        "scenario": (
            "管理层月底报表：统计 30 万行 `ORDERS` 中所有已完成订单（`status = 'COMPLETED'`，占 **82% / 24.6 万行**）按支付方式 `pay_type` 和渠道 `channel` 分组的金额汇总。\n"
            "原 SQL 被人误加了 `/*+ INDEX(o IDX_ORDERS_STATUS_DATE) */`，强制对 24.6 万行做二次回表（`BLKUP2`），慢到令人发指！\n"
            "🎯 **任务**：改用 `/*+ FULL(o) */`（可配合 `USE_HASH_AGG`），直接顺序全表扫描 + 哈希聚合，体验 24.6 万行无回表的极速统计！"
        ),
        "bad_sql": (
            "SELECT /*+ INDEX(o IDX_ORDERS_STATUS_DATE) */\n"
            "       o.pay_type, o.channel, COUNT(*) AS cnt, ROUND(SUM(o.amount), 2) AS sum_amt\n"
            "FROM orders o\n"
            "WHERE o.status = 'COMPLETED'\n"
            "GROUP BY o.pay_type, o.channel;"
        ),
        "hints": [
            "`status = 'COMPLETED'` 占了 30 万行订单表的 82%（24.6 万行）！",
            "强制走 `IDX_ORDERS_STATUS_DATE` 会先扫 24.6 万个索引项，再随机回表 24.6 万次取 `pay_type, channel, amount`！",
            "把 Hint 改为 `/*+ FULL(o) */`，直接多块顺序扫表，彻底消灭 24.6 万次 `BLKUP2` 回表！",
        ],
        "solution_sql": (
            "SELECT /*+ FULL(o) */\n"
            "       o.pay_type, o.channel, COUNT(*) AS cnt, ROUND(SUM(o.amount), 2) AS sum_amt\n"
            "FROM orders o\n"
            "WHERE o.status = 'COMPLETED'\n"
            "GROUP BY o.pay_type, o.channel;"
        ),
        "takeaway": (
            "**核心原理**：面对 OLAP 大比例全量报表聚合（82% 数据），顺序多块全表扫描（`CSCN2`）+ 哈希聚合（`HAGR2`）远远快于海量随机回表！"
            "记住：盲目加 `INDEX` Hint 往往比不加更慢！"
        ),
    },
]
