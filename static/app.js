/* Oracle SQL Tuning Lab — Frontend Application */

const _resetPrefRaw = localStorage.getItem("sql_lab_reset_on_refresh");
const _resetOnRefresh = _resetPrefRaw === null ? true : _resetPrefRaw === "true";
if (_resetOnRefresh) {
  localStorage.removeItem("sql_lab_solved");
  localStorage.removeItem("sql_lab_hint_solved");
}

const _savedDialect = localStorage.getItem("sql_lab_dialect") || "oracle";
let _savedDbConfig = { mode: "sqlite", host: "", port: 1521, user: "", password: "", service_name: "ORCL", schema: "SQL_LAB", database: "sql_lab" };
try {
  const rawCfg = localStorage.getItem("sql_lab_db_config");
  if (rawCfg) _savedDbConfig = { ..._savedDbConfig, ...JSON.parse(rawCfg) };
} catch (_) {}

const STATE = {
  dialect: ["oracle", "dm8", "mysql"].includes(_savedDialect) ? _savedDialect : "oracle",
  dbConfig: _savedDbConfig,
  schema: { tables: [], indexes: [] },
  challenges: [],
  hintChallenges: [],
  hintCheatsheet: [],
  knowledge: [],
  quizQuestions: [],
  quizAnswers: {},
  cursorMethod: null,
  currentChallengeId: null,
  currentHintId: null,
  hintLevel: 0,
  hTipLevel: 0,
  resetOnRefresh: _resetOnRefresh,
  solvedIds: new Set(JSON.parse(localStorage.getItem("sql_lab_solved") || "[]")),
  hintSolvedIds: new Set(JSON.parse(localStorage.getItem("sql_lab_hint_solved") || "[]")),
  cursorStep: 0,
  cursorTimer: null,
  monitorLoaded: false,
};

const $ = (id) => document.getElementById(id);

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function formatMdLite(text) {
  return escapeHtml(text)
    .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
    .replace(/`([^`]+)`/g, "<code>$1</code>");
}

function showToast(msg, isError = false) {
  const el = $("toast");
  el.textContent = msg;
  el.style.borderColor = isError ? "#f43f5e" : "#38bdf8";
  el.classList.remove("hidden");
  clearTimeout(el._t);
  el._t = setTimeout(() => el.classList.add("hidden"), 3200);
}

async function apiPost(url, payload = {}) {
  const body = {
    dialect: STATE.dialect,
    db_config: STATE.dbConfig,
    ...payload,
  };
  const res = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  return res.json();
}

/* ==================== RENDER HELPERS ==================== */
function renderOraclePlanHtml(plan) {
  if (!plan || !plan.steps) return "<div class='muted'>暂无执行计划</div>";
  let rowsHtml = plan.steps
    .map((s) => {
      const cls = `xplan-row-${s.health || "good"}`;
      const star = s.has_predicate ? "<span style='color:#f59e0b;font-weight:900'>*</span>" : "&nbsp;";
      const indent = "&nbsp;".repeat((s.indent || 0) * 2);
      return `
        <tr class="${cls}">
          <td>${star}${s.id}</td>
          <td>
            ${indent}${escapeHtml(s.operation)}
            ${s.note ? `<span class="xplan-note">${escapeHtml(s.note)}</span>` : ""}
          </td>
          <td>${escapeHtml(s.object_name || "-")}</td>
          <td>${s.a_rows}</td>
          <td><strong>${s.buffers}</strong></td>
          <td>${s.cost}</td>
        </tr>
      `;
    })
    .join("");

  let predHtml = "";
  if (plan.predicates && plan.predicates.length) {
    predHtml =
      `<div class="xplan-preds"><strong>Predicate Information (谓词信息):</strong><br/>` +
      plan.predicates
        .map((p) => {
          const pCls = p.type === "access" ? "pred-access" : "pred-filter";
          return `<div>${p.id} - <span class="${pCls}">${escapeHtml(p.type)}</span>(${escapeHtml(p.text)})</div>`;
        })
        .join("") +
      `</div>`;
  }

  return `
    <table class="xplan-table">
      <thead>
        <tr>
          <th style="width:42px;">Id</th>
          <th>Operation (算子与诊断)</th>
          <th>Name</th>
          <th>A-Rows</th>
          <th>Buffers</th>
          <th>Cost</th>
        </tr>
      </thead>
      <tbody>${rowsHtml}</tbody>
    </table>
    ${predHtml}
  `;
}

function renderDataTableHtml(columns, rows, totalCount) {
  if (!columns || !columns.length) return "<div class='muted'>无返回列</div>";
  if (!rows || !rows.length) return "<div class='muted'>查询返回 0 行</div>";
  const ths = columns.map((c) => `<th>${escapeHtml(c)}</th>`).join("");
  const trs = rows
    .map(
      (r) =>
        "<tr>" +
        columns.map((c) => `<td>${escapeHtml(r[c] === null || r[c] === undefined ? "NULL" : r[c])}</td>`).join("") +
        "</tr>"
    )
    .join("");
  return `
    <div class="muted" style="font-size:12px;margin-bottom:6px;">
      共返回 <strong>${totalCount}</strong> 行（预览前 ${rows.length} 行）
    </div>
    <div class="data-table-wrap">
      <table class="data-table"><thead><tr>${ths}</tr></thead><tbody>${trs}</tbody></table>
    </div>
  `;
}

/* ==================== TAB 1: ARENA ==================== */
function updateProgressUI() {
  const solved = STATE.solvedIds.size;
  const total = STATE.challenges.length || 10;
  $("navProgress").textContent = `${solved}/${total}`;
  $("arenaProgressText").textContent = `已完成 ${solved} / ${total}`;
  $("arenaProgressFill").style.width = `${Math.round((solved / total) * 100)}%`;
}

function renderChallengeList() {
  const wrap = $("challengeList");
  wrap.innerHTML = STATE.challenges
    .map((c) => {
      const isActive = c.id === STATE.currentChallengeId;
      const isSolved = STATE.solvedIds.has(c.id);
      return `
        <button class="ch-item ${isActive ? "active" : ""}" data-cid="${c.id}">
          <div class="ch-item-top">
            <span>关卡 ${c.num} · ${escapeHtml(c.difficulty)}</span>
            ${isSolved ? `<span class="ch-solved">✓ 已通关</span>` : `<span>${c.baseline.total_buffers} Buf</span>`}
          </div>
          <div class="ch-item-title">${escapeHtml(c.title)}</div>
        </button>
      `;
    })
    .join("");

  wrap.querySelectorAll(".ch-item").forEach((btn) => {
    btn.addEventListener("click", () => selectChallenge(btn.dataset.cid));
  });
}

function selectChallenge(cid) {
  const ch = STATE.challenges.find((c) => c.id === cid);
  if (!ch) return;
  STATE.currentChallengeId = cid;
  STATE.hintLevel = 0;

  $("chCategory").textContent = ch.category;
  $("chDifficulty").textContent = ch.difficulty;
  $("chBookRef").textContent = ch.book_ref;
  $("chTitle").textContent = `关卡 ${ch.num}：${ch.title}`;
  $("chScenario").innerHTML = formatMdLite(ch.scenario);
  $("arenaSqlEditor").value = ch.bad_sql;

  $("hintsBox").classList.add("hidden");
  $("hintsBox").innerHTML = "";
  $("hintCounter").textContent = `0/${ch.hints.length}`;

  // Recommended index helper (e.g. Lab 7)
  const recEl = $("labRecommendedIdxTip");
  if (ch.recommended_index) {
    const r = ch.recommended_index;
    recEl.classList.remove("hidden");
    recEl.innerHTML = `
      <span>💡 本关推荐组合覆盖索引：<code>CREATE INDEX ${r.name} ON ${r.table}(${r.columns})</code></span>
      <button class="btn btn-primary btn-xs" id="btnApplyRecIdx">一键填入索引表单</button>
    `;
    $("btnApplyRecIdx").onclick = () => {
      $("labIdxName").value = r.name;
      $("labIdxTable").value = r.table;
      $("labIdxCols").value = r.columns;
    };
    $("labIndexDrawer").classList.remove("hidden");
  } else {
    recEl.classList.add("hidden");
  }

  // Show initial baseline plan, hide eval result
  $("evalResultArea").classList.add("hidden");
  $("initialBaselineCard").classList.remove("hidden");
  $("initBaseSummary").textContent = `耗时 ${ch.baseline.elapsed_ms} ms · 逻辑读 ${ch.baseline.total_buffers}`;
  $("initBasePlanTable").innerHTML = renderOraclePlanHtml(ch.baseline.oracle_plan);

  renderChallengeList();
}

async function runChallengeEval() {
  const ch = STATE.challenges.find((c) => c.id === STATE.currentChallengeId);
  if (!ch) return;
  const sql = $("arenaSqlEditor").value;
  const btn = $("btnRunEval");
  btn.disabled = true;
  btn.textContent = "⏳ 正在执行与评测...";

  try {
    const res = await apiPost("/api/challenge/evaluate", { challenge_id: ch.id, sql });
    if (!res.ok) {
      showToast(res.error || "执行失败", true);
      return;
    }

    $("initialBaselineCard").classList.add("hidden");
    $("evalResultArea").classList.remove("hidden");

    const hero = $("perfHeroCard");
    const gradeEl = $("evalGrade");
    hero.classList.toggle("fail-state", !res.passed);
    gradeEl.textContent = res.grade;
    gradeEl.className = "grade-badge " + (res.grade === "FAIL" ? "grade-fail" : res.passed ? "" : "grade-warn");

    const eqBadge = $("evalEquivBadge");
    eqBadge.textContent = res.is_equivalent ? "✅ 结果集 100% 等价" : "❌ 结果集不一致";
    eqBadge.className = "pill " + (res.is_equivalent ? "pill-good" : "pill-danger");

    $("evalVerdictTitle").textContent = res.passed ? "调优通关成功！" : "仍可继续优化";
    $("evalVerdictText").textContent = res.verdict;

    const cmp = res.comparison;
    $("mOldMs").textContent = `${cmp.baseline_ms} ms`;
    $("mNewMs").textContent = `${cmp.user_ms} ms`;
    $("mTimeDelta").innerHTML =
      cmp.time_speedup >= 1
        ? `<span class="good-text">⚡ 提速 ${cmp.time_speedup}x（耗时减少 ${cmp.time_pct_saved}%）</span>`
        : `<span class="danger-text">🐢 变慢了（耗时增加 ${Math.abs(cmp.time_pct_saved)}%）</span>`;

    $("mOldBuf").textContent = `${cmp.baseline_buffers}`;
    $("mNewBuf").textContent = `${cmp.user_buffers}`;
    $("mBufDelta").innerHTML =
      cmp.buf_pct_saved >= 0
        ? `<span class="good-text">📉 逻辑读下降 ${cmp.buf_pct_saved}%（减少 ${cmp.buf_speedup}x）</span>`
        : `<span class="danger-text">📈 逻辑读增加 ${Math.abs(cmp.buf_pct_saved)}%</span>`;

    $("mOldRows").textContent = `${cmp.baseline_rows} 行`;
    $("mNewRows").textContent = `${cmp.user_rows} 行`;
    $("mRowEquiv").innerHTML = res.is_equivalent
      ? `<span class="good-text">业务逻辑完全一致</span>`
      : `<span class="danger-text">请核对查询逻辑！</span>`;

    $("evalTakeaway").innerHTML = formatMdLite(ch.takeaway);

    // Side-by-side Plans
    $("basePlanSummary").textContent = `${cmp.baseline_ms} ms · ${cmp.baseline_buffers} Buffers`;
    $("userPlanSummary").textContent = `${cmp.user_ms} ms · ${cmp.user_buffers} Buffers`;
    $("basePlanTable").innerHTML = renderOraclePlanHtml(res.baseline_plan);
    $("userPlanTable").innerHTML = renderOraclePlanHtml(res.user_result.oracle_plan);

    // Sub-tabs
    $("sub-preview").innerHTML = renderDataTableHtml(
      res.user_result.columns,
      res.user_result.preview_rows,
      res.user_result.row_count
    );
    $("evalTextPlan").textContent = res.user_result.oracle_plan.text_plan;
    $("evalSqlitePlan").textContent = res.user_result.sqlite_plan
      .map((r) => `[id=${r.id}, parent=${r.parent}] ${r.detail}`)
      .join("\n");

    const nextBtn = $("btnNextChallenge");
    const curIdx = STATE.challenges.findIndex((c) => c.id === ch.id);
    if (res.passed && curIdx >= 0 && curIdx < STATE.challenges.length - 1) {
      nextBtn.classList.remove("hidden");
      nextBtn.onclick = () => selectChallenge(STATE.challenges[curIdx + 1].id);
    } else {
      nextBtn.classList.add("hidden");
    }

    if (res.passed) {
      STATE.solvedIds.add(ch.id);
      if (!STATE.resetOnRefresh) {
        localStorage.setItem("sql_lab_solved", JSON.stringify([...STATE.solvedIds]));
      }
      updateProgressUI();
      renderChallengeList();
      showToast(`🎉 关卡 ${ch.num} 调优成功（评级 ${res.grade}）！`);
    }
  } finally {
    btn.disabled = false;
    btn.textContent = "▶ 运行并对比性能";
  }
}

/* ==================== TAB 1.5: HINT SPECIALIZED LAB ==================== */
function updateHintProgressUI() {
  const solved = STATE.hintSolvedIds.size;
  const total = STATE.hintChallenges.length || 6;
  const navB = $("navHintProgress");
  if (navB) navB.textContent = `${solved}/${total}`;
  const txt = $("hintProgressText");
  if (txt) txt.textContent = `已完成 ${solved} / ${total}`;
  const fill = $("hintProgressFill");
  if (fill) fill.style.width = `${Math.round((solved / total) * 100)}%`;
}

function renderHintCheatsheet() {
  const wrap = $("hintCheatGrid");
  if (!wrap) return;
  wrap.innerHTML = (STATE.hintCheatsheet || [])
    .map(
      (h) => `
      <button class="hint-cheat-card" data-insert-hint="${escapeHtml(h.syntax)}" title="点击插入到下方 SQL 编辑器">
        <div class="hint-syntax">${escapeHtml(h.syntax)}</div>
        <div class="hint-cheat-title">${escapeHtml(h.title)}</div>
        <div class="hint-cheat-desc">${escapeHtml(h.desc)}</div>
      </button>
    `
    )
    .join("");

  wrap.querySelectorAll("[data-insert-hint]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const ed = $("hintSqlEditor");
      const syn = btn.dataset.insertHint;
      let val = ed.value;
      if (/\/\*\+[\s\S]*?\*\//.test(val)) {
        val = val.replace(/\/\*\+[\s\S]*?\*\//, syn);
      } else {
        val = val.replace(/\bSELECT\b/i, "SELECT " + syn);
      }
      ed.value = val;
      showToast(`已替换 Hint：${syn}（注意核对表别名与索引名）`);
    });
  });
}

function renderHintChallengeList() {
  const wrap = $("hintChallengeList");
  if (!wrap) return;
  wrap.innerHTML = STATE.hintChallenges
    .map((c) => {
      const isActive = c.id === STATE.currentHintId;
      const isSolved = STATE.hintSolvedIds.has(c.id);
      return `
        <button class="ch-item ${isActive ? "active" : ""}" data-hid="${c.id}">
          <div class="ch-item-top">
            <span>Hint ${c.num} · ${escapeHtml(c.difficulty)}</span>
            ${isSolved ? `<span class="ch-solved">✓ 已通关</span>` : `<span>${c.baseline.total_buffers} Buf</span>`}
          </div>
          <div class="ch-item-title">${escapeHtml(c.title)}</div>
        </button>
      `;
    })
    .join("");

  wrap.querySelectorAll(".ch-item").forEach((btn) => {
    btn.addEventListener("click", () => selectHintChallenge(btn.dataset.hid));
  });
}

function selectHintChallenge(hid) {
  const ch = STATE.hintChallenges.find((c) => c.id === hid);
  if (!ch) return;
  STATE.currentHintId = hid;
  STATE.hTipLevel = 0;

  $("hCategory").textContent = ch.category;
  $("hDifficulty").textContent = ch.difficulty;
  $("hBookRef").textContent = ch.book_ref;
  $("hTitle").textContent = `Hint 关卡 ${ch.num}：${ch.title}`;
  $("hScenario").innerHTML = formatMdLite(ch.scenario);
  $("hintSqlEditor").value = ch.bad_sql;

  $("hTipsBox").classList.add("hidden");
  $("hTipsBox").innerHTML = "";
  $("hTipCounter").textContent = `0/${ch.hints.length}`;

  $("hintEvalArea").classList.add("hidden");
  $("hInitBaseCard").classList.remove("hidden");
  $("hInitBaseSummary").textContent = `耗时 ${ch.baseline.elapsed_ms} ms · 逻辑读 ${ch.baseline.total_buffers}`;
  $("hInitBasePlanTable").innerHTML = renderOraclePlanHtml(ch.baseline.oracle_plan);

  renderHintChallengeList();
}

async function runHintEval() {
  const ch = STATE.hintChallenges.find((c) => c.id === STATE.currentHintId);
  if (!ch) return;
  const sql = $("hintSqlEditor").value;
  const btn = $("btnRunHintEval");
  btn.disabled = true;
  btn.textContent = "⏳ 正在验证 Hint 与计划切换...";
  try {
    const res = await apiPost("/api/hint/evaluate", { challenge_id: ch.id, sql });
    if (!res.ok) {
      showToast(res.error || "执行失败", true);
      return;
    }

    $("hInitBaseCard").classList.add("hidden");
    $("hintEvalArea").classList.remove("hidden");

    const hero = $("hintPerfHero");
    const gradeEl = $("hEvalGrade");
    hero.classList.toggle("fail-state", !res.passed);
    gradeEl.textContent = res.grade;
    gradeEl.className = "grade-badge " + (res.grade === "FAIL" ? "grade-fail" : res.passed ? "" : "grade-warn");

    const eqB = $("hEquivBadge");
    eqB.textContent = res.is_equivalent ? "✅ 结果集 100% 等价" : "❌ 结果集不一致";
    eqB.className = "pill " + (res.is_equivalent ? "pill-good" : "pill-danger");

    const shB = $("hShiftBadge");
    shB.textContent = res.plan_shifted ? "🎯 目标计划已生效" : "⚠️ 计划未按预期切换";
    shB.className = "pill " + (res.plan_shifted ? "pill-good" : "pill-warn");

    $("hVerdictTitle").textContent = res.passed ? "Hint 干预成功！" : "请继续调整 Hint";
    $("hVerdictText").textContent = res.verdict;

    const cmp = res.comparison;
    $("hmOldMs").textContent = `${cmp.baseline_ms} ms`;
    $("hmNewMs").textContent = `${cmp.user_ms} ms`;
    $("hmTimeDelta").innerHTML =
      cmp.time_speedup >= 1
        ? `<span class="good-text">⚡ 提速 ${cmp.time_speedup}x（耗时减少 ${cmp.time_pct_saved}%）</span>`
        : `<span class="danger-text">🐢 变慢（+${Math.abs(cmp.time_pct_saved)}%）</span>`;

    $("hmOldBuf").textContent = `${cmp.baseline_buffers}`;
    $("hmNewBuf").textContent = `${cmp.user_buffers}`;
    $("hmBufDelta").innerHTML =
      cmp.buf_pct_saved >= 0
        ? `<span class="good-text">📉 逻辑读下降 ${cmp.buf_pct_saved}%</span>`
        : `<span class="danger-text">📈 逻辑读增加 ${Math.abs(cmp.buf_pct_saved)}%</span>`;

    const det = res.detected_hints || [];
    $("hmDetectedHints").textContent = det.length ? det.map((x) => `/*+ ${x} */`).join(" ") : "（未写 Hint）";
    $("hmShiftDelta").innerHTML = res.plan_shifted
      ? `<span class="good-text">达梦真实执行计划已成功切换</span>`
      : `<span class="danger-text">检查别名或 Hint 语法是否被忽略</span>`;

    $("hEvalTakeaway").innerHTML = formatMdLite(ch.takeaway);
    $("hBaseSummary").textContent = `${cmp.baseline_ms} ms · ${cmp.baseline_buffers} Buffers`;
    $("hUserSummary").textContent = `${cmp.user_ms} ms · ${cmp.user_buffers} Buffers`;
    $("hBasePlanTable").innerHTML = renderOraclePlanHtml(res.baseline_plan);
    $("hUserPlanTable").innerHTML = renderOraclePlanHtml(res.user_result.oracle_plan);

    const nextBtn = $("btnNextHintLab");
    const curIdx = STATE.hintChallenges.findIndex((c) => c.id === ch.id);
    if (res.passed && curIdx >= 0 && curIdx < STATE.hintChallenges.length - 1) {
      nextBtn.classList.remove("hidden");
      nextBtn.onclick = () => selectHintChallenge(STATE.hintChallenges[curIdx + 1].id);
    } else {
      nextBtn.classList.add("hidden");
    }

    if (res.passed) {
      STATE.hintSolvedIds.add(ch.id);
      if (!STATE.resetOnRefresh) {
        localStorage.setItem("sql_lab_hint_solved", JSON.stringify([...STATE.hintSolvedIds]));
      }
      updateHintProgressUI();
      renderHintChallengeList();
      showToast(`🎯 Hint 关卡 ${ch.num} 通关（评级 ${res.grade}）！`);
    }
  } finally {
    btn.disabled = false;
    btn.textContent = "▶ 运行并验证 Hint 生效";
  }
}

/* ==================== INDEX MANAGEMENT ==================== */
function renderIndexChips() {
  const wrap = $("labIndexChips");
  wrap.innerHTML = STATE.schema.indexes
    .map(
      (idx) => `
      <span class="idx-chip" title="${escapeHtml(idx.sql)}">
        <span><strong>${escapeHtml(idx.name)}</strong> <span style="color:#38bdf8">${escapeHtml(idx.table)}</span>(<span style="color:#6ee7b7">${escapeHtml(idx.columns || "")}</span>)</span>
        <button data-drop="${escapeHtml(idx.name)}" title="删除索引">×</button>
      </span>
    `
    )
    .join("");

  wrap.querySelectorAll("button[data-drop]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const res = await apiPost("/api/index", { action: "drop", index_name: btn.dataset.drop });
      if (res.ok) {
        STATE.schema = res.schema;
        renderIndexChips();
        renderSchemaExplorer();
        showToast(res.message);
      } else {
        showToast(res.error, true);
      }
    });
  });
}

/* ==================== TAB 2: SANDBOX ==================== */
function renderSchemaExplorer() {
  const wrap = $("schemaExplorer");
  wrap.innerHTML = STATE.schema.tables
    .map((t) => {
      const colsHtml = t.columns
        .map(
          (c) => `
        <div class="schema-col-row">
          <span class="schema-col-name">${escapeHtml(c.column_name)}</span>
          <span class="schema-col-stat">NDV:${c.num_distinct} · ${c.selectivity}%</span>
        </div>
      `
        )
        .join("");
      const idxsHtml = t.indexes.length
        ? `<div style="margin-top:8px;padding-top:6px;border-top:1px dashed var(--border);font-size:11px;color:#34d399;">
             <div style="color:var(--muted);margin-bottom:3px;">已有索引：</div>
             ${t.indexes
               .map(
                 (i) =>
                   `<div style="font-family:var(--mono);margin-bottom:2px;">• ${escapeHtml(i.name)} <span style="color:#93c5fd">(${escapeHtml(i.columns || "")})</span></div>`
               )
               .join("")}
           </div>`
        : `<div style="margin-top:6px;font-size:11px;color:#94a3b8;">已有索引：仅主键</div>`;
      return `
        <div class="schema-table-card">
          <div class="schema-tbl-head">
            <span class="schema-tbl-name">${escapeHtml(t.table_name)}</span>
            <span class="schema-tbl-meta">${t.num_rows.toLocaleString()} 行 · ${t.blocks} 块</span>
          </div>
          <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;margin-top:4px;">
            <span class="muted" style="font-size:11.5px;">${escapeHtml(t.description)}</span>
            <button class="btn btn-ghost btn-xs" data-quick-tbl="${escapeHtml(t.table_name)}" title="在演练场查看前20行">查表</button>
          </div>
          <div class="schema-col-list">${colsHtml}${idxsHtml}</div>
        </div>
      `;
    })
    .join("");

  wrap.querySelectorAll("button[data-quick-tbl]").forEach((btn) => {
    btn.addEventListener("click", () => {
      $("btnModeSingle").click();
      $("sandboxSql").value = `SELECT *\nFROM ${btn.dataset.quickTbl}\nLIMIT 20;`;
      runSandboxSingle();
    });
  });
}

async function runSandboxSingle() {
  const sql = $("sandboxSql").value;
  const out = $("sandboxOutput");
  out.innerHTML = `<div class="card muted">⏳ 正在执行...</div>`;
  const res = await apiPost("/api/sandbox/run", { sql });
  if (!res.ok) {
    out.innerHTML = `<div class="card" style="border-color:#f43f5e;color:#fda4af;">❌ ${escapeHtml(res.error)}</div>`;
    return;
  }

  out.innerHTML = `
    <div class="card">
      <div class="plan-card-header">
        <h4>🐉 达梦 DM8 真实执行计划（含 Oracle 算子对照）</h4>
        <div>
          <span class="pill pill-cat">⏱️ ${res.elapsed_ms} ms</span>
          <span class="pill pill-diff">💾 ${res.oracle_plan.total_buffers} Buffers</span>
          <span class="pill pill-good">📋 ${res.row_count} 行</span>
        </div>
      </div>
      ${renderOraclePlanHtml(res.oracle_plan)}
    </div>
    <div class="card">
      <h4>📋 查询结果预览</h4>
      ${renderDataTableHtml(res.columns, res.preview_rows, res.row_count)}
    </div>
    <div class="card">
      <h4>🖥️ 达梦 DM8 原始 EXPLAIN 输出</h4>
      <pre class="code-pre">${escapeHtml(res.oracle_plan.text_plan || "")}</pre>
    </div>
  `;
}

async function runSandboxCompare() {
  const sql_a = $("sandboxSqlA").value;
  const sql_b = $("sandboxSqlB").value;
  const out = $("sandboxOutput");
  out.innerHTML = `<div class="card muted">⏳ 正在运行 A/B 性能对比...</div>`;
  const res = await apiPost("/api/sandbox/compare", { sql_a, sql_b });
  if (!res.ok) {
    out.innerHTML = `<div class="card" style="border-color:#f43f5e;color:#fda4af;">❌ ${escapeHtml(res.error)}</div>`;
    return;
  }
  const c = res.comparison;
  out.innerHTML = `
    <div class="card perf-hero ${res.is_equivalent ? "" : "fail-state"}">
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px;flex-wrap:wrap;gap:8px;">
        <h3 style="margin:0;">⚖️ A/B 性能对比报告</h3>
        <span class="pill ${res.is_equivalent ? "pill-good" : "pill-danger"}">
          ${res.is_equivalent ? "✅ 结果集 100% 等价" : "⚠️ 结果集不一致"}
        </span>
      </div>
      <div class="metrics-grid">
        <div class="metric-box">
          <div class="metric-label">⏱️ 耗时对比</div>
          <div class="metric-compare"><span class="old-val">${c.a_ms} ms</span><span class="arrow">→</span><span class="new-val">${c.b_ms} ms</span></div>
          <div class="metric-delta ${c.time_speedup >= 1 ? "good-text" : "danger-text"}">
            ${c.time_speedup >= 1 ? `提速 ${c.time_speedup}x (减少 ${c.time_pct_saved}%)` : `变慢 (${Math.abs(c.time_pct_saved)}%)`}
          </div>
        </div>
        <div class="metric-box">
          <div class="metric-label">💾 逻辑读 (Buffers)</div>
          <div class="metric-compare"><span class="old-val">${c.a_buffers}</span><span class="arrow">→</span><span class="new-val">${c.b_buffers}</span></div>
          <div class="metric-delta ${c.buf_pct_saved >= 0 ? "good-text" : "danger-text"}">
            ${c.buf_pct_saved >= 0 ? `逻辑读减少 ${c.buf_pct_saved}% (${c.buf_speedup}x)` : `逻辑读增加 ${Math.abs(c.buf_pct_saved)}%`}
          </div>
        </div>
        <div class="metric-box">
          <div class="metric-label">📋 返回行数</div>
          <div class="metric-compare"><span class="old-val">${res.result_a.row_count}</span><span class="arrow">vs</span><span class="new-val">${res.result_b.row_count}</span></div>
          <div class="metric-delta muted">等价校验完成</div>
        </div>
      </div>
    </div>
    <div class="plan-diff-grid">
      <div class="card">
        <div class="plan-card-header"><h4>🔴 SQL A 执行计划</h4><span class="pill pill-danger">${c.a_buffers} Buffers</span></div>
        ${renderOraclePlanHtml(res.result_a.oracle_plan)}
      </div>
      <div class="card">
        <div class="plan-card-header"><h4>🟢 SQL B 执行计划</h4><span class="pill pill-good">${c.b_buffers} Buffers</span></div>
        ${renderOraclePlanHtml(res.result_b.oracle_plan)}
      </div>
    </div>
  `;
}

/* ==================== TAB 3: KNOWLEDGE HUB ==================== */
function renderKnowledge(filterText = "") {
  const q = filterText.trim().toLowerCase();
  const wrap = $("knowledgeContainer");
  wrap.innerHTML = STATE.knowledge
    .map((mod) => {
      const matchedCards = mod.cards.filter(
        (c) => !q || (c.title + c.content + c.tag + mod.title).toLowerCase().includes(q)
      );
      if (!matchedCards.length) return "";
      const cardsHtml = matchedCards
        .map(
          (c) => `
        <div class="k-card">
          <div class="k-card-top">
            <span class="k-card-title">${escapeHtml(c.title)}</span>
            <span class="pill pill-cat">${escapeHtml(c.tag)}</span>
          </div>
          <div class="k-card-body">${formatMdLite(c.content)}</div>
          ${
            c.sql_demo
              ? `<pre class="code-pre" style="font-size:11.5px;">${escapeHtml(c.sql_demo)}</pre>
                 <div><button class="btn btn-ghost btn-xs" data-try-sql="${escapeHtml(c.sql_demo)}">▶ 去演练场运行</button></div>`
              : ""
          }
        </div>
      `
        )
        .join("");

      return `
        <div class="knowledge-module">
          <div class="mod-header">
            <h3>${escapeHtml(mod.title)}</h3>
            <span class="pill pill-diff">${escapeHtml(mod.book)}</span>
            <span class="muted" style="font-size:12px;">${escapeHtml(mod.chapters)}</span>
          </div>
          <div class="cards-grid">${cardsHtml}</div>
        </div>
      `;
    })
    .join("");

  wrap.querySelectorAll("button[data-try-sql]").forEach((btn) => {
    btn.addEventListener("click", () => {
      switchTab("sandbox");
      $("btnModeSingle").click();
      $("sandboxSql").value = btn.dataset.trySql;
      runSandboxSingle();
    });
  });
}

/* ==================== TAB 4: VISUAL LABS ==================== */
function renderCursorMethod() {
  const cm = STATE.cursorMethod;
  if (!cm) return;
  $("cursorSqlBox").textContent = cm.sql;

  const wrap = $("cursorPlanTable");
  wrap.innerHTML = cm.rows
    .map((r) => {
      const isActive = r.exec_order === STATE.cursorStep;
      const isDone = STATE.cursorStep > 0 && r.exec_order < STATE.cursorStep;
      const cls = isActive ? "active-step" : isDone ? "done-step" : "";
      const indent = "&nbsp;".repeat(r.indent * 2);
      const star = r.star ? "<span style='color:#f59e0b'>*</span>" : "&nbsp;";
      const badge = isActive || isDone ? r.exec_order : "·";
      return `
        <div class="cursor-row ${cls}">
          <span>${star}${r.id}</span>
          <span>${indent}${escapeHtml(r.op)}</span>
          <span class="muted">${escapeHtml(r.name || "-")}</span>
          <span>${r.rows}</span>
          <span class="order-pill">${badge}</span>
        </div>
      `;
    })
    .join("");

  const curRow = cm.rows.find((r) => r.exec_order === STATE.cursorStep);
  if (curRow) {
    $("cursorExplainBox").innerHTML = `<strong>[步骤 ${STATE.cursorStep} / ${cm.rows.length}] Id=${curRow.id} ${escapeHtml(curRow.op)}</strong><br/>${escapeHtml(curRow.explain)}`;
  } else {
    $("cursorExplainBox").textContent =
      "点击「下一步 ▶」或「自动演示」，观察光标如何按照「最右最上先执行，同级谁上谁先跑」定位执行顺序！";
  }
}

function renderCostSimulator() {
  const numRows = Number($("simRows").value);
  const selPct = Number($("simSel").value);
  const cfFactor = Number($("simCf").value); // 1..10
  const mbr = Number($("simMbr").value); // 4..16

  $("valRows").textContent = numRows.toLocaleString();
  $("valSel").textContent = `${selPct.toFixed(1)}%`;
  $("valCf").textContent = `${cfFactor}`;
  $("valMbr").textContent = `${mbr}x`;

  const blocks = Math.round(numRows / 75); // ~75 rows per 8KB block
  const ftsCost = Math.max(2, Math.round(blocks / (mbr * 0.45)));

  const calcIdxCost = (pct) => {
    const returnedRows = numRows * (pct / 100);
    const blevel = 2;
    const leafScan = Math.max(1, (numRows / 350) * (pct / 100));
    // Clustering factor controls how many table blocks each returned row touches
    const tableBlocksVisited = Math.min(returnedRows, blocks * (cfFactor / 10) * (pct / 100) * 14);
    return Math.round(blevel + leafScan + tableBlocksVisited);
  };

  const curIdxCost = calcIdxCost(selPct);

  // Find crossover %
  let crossover = 30;
  for (let p = 0.5; p <= 30; p += 0.25) {
    if (calcIdxCost(p) >= ftsCost) {
      crossover = p;
      break;
    }
  }

  const verdict = $("simVerdict");
  if (curIdxCost < ftsCost) {
    verdict.style.background = "rgba(16, 185, 129, 0.14)";
    verdict.style.color = "#6ee7b7";
    verdict.innerHTML = `✅ 当前过滤比例 ${selPct.toFixed(1)}%：<strong>索引回表更优！</strong>（索引成本 ${curIdxCost} vs 全表扫描成本 ${ftsCost}，临界交叉点约 <strong>${crossover.toFixed(1)}%</strong>）`;
  } else {
    verdict.style.background = "rgba(244, 63, 94, 0.14)";
    verdict.style.color = "#fda4af";
    verdict.innerHTML = `⚠️ 当前过滤比例 ${selPct.toFixed(1)}%：<strong>全表扫描更优！</strong>（索引回表成本 ${curIdxCost} 已超过全表扫描 ${ftsCost}，临界交叉点约 <strong>${crossover.toFixed(1)}%</strong>，回表单块读代价过高！）`;
  }

  // Draw crisp SVG chart (0% to 25%)
  const W = 540, H = 220, padL = 48, padR = 16, padT = 18, padB = 30;
  const maxPct = 25;
  const maxY = Math.max(ftsCost * 2.2, calcIdxCost(18), 50);

  const sx = (p) => padL + (p / maxPct) * (W - padL - padR);
  const sy = (v) => H - padB - (Math.min(v, maxY) / maxY) * (H - padT - padB);

  let idxPts = [];
  for (let p = 0.5; p <= maxPct; p += 0.5) {
    idxPts.push(`${sx(p).toFixed(1)},${sy(calcIdxCost(p)).toFixed(1)}`);
  }

  const ftsY = sy(ftsCost).toFixed(1);
  const curX = sx(Math.min(selPct, maxPct)).toFixed(1);
  const crossX = sx(Math.min(crossover, maxPct)).toFixed(1);

  $("simChartWrap").innerHTML = `
    <svg viewBox="0 0 ${W} ${H}" style="width:100%;height:auto;display:block;">
      <line x1="${padL}" y1="${padT}" x2="${padL}" y2="${H - padB}" stroke="#334155" />
      <line x1="${padL}" y1="${H - padB}" x2="${W - padR}" y2="${H - padB}" stroke="#334155" />

      <!-- Full Table Scan flat line -->
      <line x1="${padL}" y1="${ftsY}" x2="${W - padR}" y2="${ftsY}" stroke="#38bdf8" stroke-width="2.5" stroke-dasharray="6,4" />
      <text x="${W - padR - 4}" y="${Number(ftsY) - 6}" text-anchor="end" fill="#38bdf8" font-size="11">全表扫描 FTS (Cost=${ftsCost})</text>

      <!-- Index + Rowid Lookup curve -->
      <polyline fill="none" stroke="#f43f5e" stroke-width="2.5" points="${idxPts.join(" ")}" />
      <text x="${padL + 8}" y="${padT + 14}" fill="#fda4af" font-size="11">索引范围扫描 + 回表 (随比例线性暴涨)</text>

      <!-- Crossover vertical marker -->
      ${
        crossover <= maxPct
          ? `<line x1="${crossX}" y1="${padT}" x2="${crossX}" y2="${H - padB}" stroke="#f59e0b" stroke-dasharray="3,3" />
             <circle cx="${crossX}" cy="${ftsY}" r="5" fill="#f59e0b" />
             <text x="${Number(crossX) + 6}" y="${Number(ftsY) + 14}" fill="#fcd34d" font-size="11">临界点 ~${crossover.toFixed(1)}%</text>`
          : ""
      }

      <!-- Current selection indicator -->
      <circle cx="${curX}" cy="${sy(curIdxCost).toFixed(1)}" r="5" fill="#10b981" stroke="#fff" stroke-width="1.5" />

      <!-- X axis labels -->
      ${[0, 5, 10, 15, 20, 25]
        .map((p) => `<text x="${sx(p).toFixed(1)}" y="${H - 10}" text-anchor="middle" fill="#94a3b8" font-size="11">${p}%</text>`)
        .join("")}
      <text x="12" y="${(H / 2).toFixed(0)}" fill="#94a3b8" font-size="11" transform="rotate(-90, 12, ${(H / 2).toFixed(0)})">CBO Cost</text>
    </svg>
  `;
}

/* ==================== TAB 5: AUDIT CLINIC ==================== */
async function runAuditClinic() {
  const sql = $("clinicSqlInput").value;
  const res = await apiPost("/api/audit", { sql });
  if (!res.ok) {
    showToast(res.error || "体检失败", true);
    return;
  }
  const a = res.audit;
  $("clinicResultArea").classList.remove("hidden");
  const scoreEl = $("clinicScore");
  scoreEl.textContent = a.score;
  scoreEl.style.color = a.score >= 85 ? "#10b981" : a.score >= 60 ? "#f59e0b" : "#f43f5e";
  $("clinicIssueSummary").textContent = a.issue_count === 0 ? "🎉 未发现明显红线问题！" : `共发现 ${a.issue_count} 处性能隐患`;

  $("seg1Code").textContent = a.segments.seg1_select || "(空)";
  $("seg2Code").textContent = a.segments.seg2_from || "(空)";
  $("seg3Code").textContent = a.segments.seg3_where || "(空)";

  const list = $("clinicIssuesList");
  if (!a.issues.length) {
    list.innerHTML = `<div class="good-text" style="padding:12px;">✅ 该 SQL 通过了所有三段分拆与静态红线检查！</div>`;
  } else {
    list.innerHTML = a.issues
      .map(
        (i) => `
      <div class="issue-card sev-${i.severity}">
        <div class="issue-top">
          <span class="pill ${i.severity === "high" ? "pill-danger" : i.severity === "medium" ? "pill-warn" : "pill-cat"}">
            ${i.severity === "high" ? "高危" : i.severity === "medium" ? "中危" : "提示"}
          </span>
          <span class="pill pill-diff">${escapeHtml(i.segment)}</span>
          <strong>${escapeHtml(i.rule)}</strong>
          <span class="muted" style="font-size:11.5px;">${escapeHtml(i.book_ref)}</span>
        </div>
        <div style="font-size:13px;color:#cbd5e1;">${escapeHtml(i.detail)}</div>
        <div class="issue-sugg">💊 改写处方：${escapeHtml(i.suggestion)}</div>
      </div>
    `
      )
      .join("");
  }
}

/* ==================== NEW: DM8 LIVE MONITOR & QUIZ & SQL FORMATTER ==================== */
function formatSqlSimple(sql) {
  let s = sql.replace(/\s+/g, " ").trim();
  const breaks = [
    "SELECT", "FROM", "WHERE", "INNER JOIN", "LEFT JOIN", "RIGHT JOIN", "JOIN",
    "GROUP BY", "ORDER BY", "HAVING", "UNION ALL", "UNION", "LIMIT", "AND", "OR"
  ];
  breaks.forEach((kw) => {
    const re = new RegExp(`\\b${kw}\\b`, "gi");
    s = s.replace(re, (m) => {
      const up = m.toUpperCase();
      if (up === "AND" || up === "OR") return "\n  " + up;
      if (up === "SELECT") return up;
      return "\n" + up;
    });
  });
  return s.trim();
}

async function loadDm8Monitor() {
  const btn = $("btnRefreshMonitor");
  if (btn) {
    btn.disabled = true;
    btn.textContent = "⏳ 查询监控数据中...";
  }
  try {
    const data = await apiPost("/api/monitor", {});
    STATE.monitorLoaded = true;

    // 1. Skew distributions
    $("monitorSkewGrid").innerHTML = (data.skew_distributions || [])
      .map(
        (d) => `
      <div class="skew-card">
        <h4>📊 ${escapeHtml(d.title)}</h4>
        ${d.items
          .map(
            (it) => `
          <div class="skew-row">
            <div class="skew-row-head">
              <span>${escapeHtml(it.value)}</span>
              <span>${it.count.toLocaleString()} 行 (${it.pct}%)</span>
            </div>
            <div class="skew-bar-bg">
              <div class="skew-bar-fill ${it.pct >= 35 ? "hot" : ""}" style="width:${Math.max(2, it.pct)}%"></div>
            </div>
          </div>
        `
          )
          .join("")}
      </div>
    `
      )
      .join("");

    // 2. Slow SQL history
    const hist = data.sql_history || [];
    $("monitorSqlHistory").innerHTML = hist.length
      ? `<div class="hist-list">` +
        hist
          .map(
            (h) => `
          <div class="hist-item">
            <div class="hist-top">
              <span class="pill ${h.time_ms >= 50 ? "pill-danger" : h.time_ms >= 5 ? "pill-warn" : "pill-good"}">⏱️ ${h.time_ms} ms</span>
              <span class="muted">完成于 ${escapeHtml(h.finish_time)}</span>
            </div>
            <div class="hist-sql">${escapeHtml(h.sql_text)}</div>
            <div class="hist-actions">
              <button class="btn btn-ghost btn-xs" data-mon-sandbox="${escapeHtml(h.sql_text)}">🧪 去演练场</button>
              <button class="btn btn-ghost btn-xs" data-mon-clinic="${escapeHtml(h.sql_text)}">🩺 去诊所体检</button>
            </div>
          </div>
        `
          )
          .join("") +
        `</div>`
      : `<div class="muted">暂无历史 SQL 记录，请先在演练场或闯关中执行几条 SQL 后刷新。</div>`;

    $("monitorSqlHistory").querySelectorAll("[data-mon-sandbox]").forEach((b) => {
      b.onclick = () => {
        switchTab("sandbox");
        $("btnModeSingle").click();
        $("sandboxSql").value = b.dataset.monSandbox;
        runSandboxSingle();
      };
    });
    $("monitorSqlHistory").querySelectorAll("[data-mon-clinic]").forEach((b) => {
      b.onclick = () => {
        switchTab("clinic");
        $("clinicSqlInput").value = b.dataset.monClinic;
        runAuditClinic();
      };
    });

    // 3. Plan cache
    const plns = data.plan_cache || [];
    $("monitorPlanCache").innerHTML = plns.length
      ? `<div class="hist-list">` +
        plns
          .map(
            (p) => `
          <div class="hist-item">
            <div class="hist-top"><span class="pill pill-cat">CACHE_ITEM: ${escapeHtml(p.cache_item)}</span></div>
            <div class="hist-sql">${escapeHtml(p.sql_text)}</div>
          </div>
        `
          )
          .join("") +
        `</div>`
      : `<div class="muted">暂无计划缓存记录</div>`;
  } catch (e) {
    showToast("拉取 DM8 监控数据失败", true);
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = "🔄 刷新实时数据";
    }
  }
}

function renderQuiz() {
  const qs = STATE.quizQuestions || [];
  let correctCnt = 0;
  qs.forEach((q) => {
    if (STATE.quizAnswers[q.id] === q.answer) correctCnt++;
  });
  const scoreEl = $("quizScoreText");
  if (scoreEl) scoreEl.textContent = `${correctCnt} / ${qs.length}`;

  const wrap = $("quizContainer");
  if (!wrap) return;
  wrap.innerHTML = qs
    .map((q, idx) => {
      const picked = STATE.quizAnswers[q.id];
      const answered = picked !== undefined;
      const optsHtml = q.options
        .map((opt, oi) => {
          let cls = "";
          if (answered) {
            if (oi === q.answer) cls = "opt-correct";
            else if (oi === picked) cls = "opt-wrong";
          }
          return `<button class="quiz-opt ${cls}" data-qid="${q.id}" data-oi="${oi}" ${answered ? "disabled" : ""}>${String.fromCharCode(65 + oi)}. ${escapeHtml(opt)}</button>`;
        })
        .join("");

      const expHtml = answered
        ? `<div class="quiz-explain"><strong>${picked === q.answer ? "✅ 回答正确！" : "❌ 回答有误"}</strong>（${escapeHtml(q.book_ref)}）<br/>${escapeHtml(q.explain)}</div>`
        : "";

      return `
        <div class="quiz-card">
          <div class="quiz-q">${idx + 1}. ${escapeHtml(q.question)}</div>
          <div class="quiz-opts">${optsHtml}</div>
          ${expHtml}
        </div>
      `;
    })
    .join("");

  wrap.querySelectorAll(".quiz-opt").forEach((btn) => {
    btn.addEventListener("click", () => {
      STATE.quizAnswers[btn.dataset.qid] = Number(btn.dataset.oi);
      renderQuiz();
    });
  });
}

function enableTabIndent(textarea) {
  if (!textarea) return;
  textarea.addEventListener("keydown", (e) => {
    if (e.key === "Tab") {
      e.preventDefault();
      const start = textarea.selectionStart;
      const end = textarea.selectionEnd;
      textarea.value = textarea.value.substring(0, start) + "  " + textarea.value.substring(end);
      textarea.selectionStart = textarea.selectionEnd = start + 2;
    }
  });
}

/* ==================== NAVIGATION & INIT ==================== */
function switchTab(tabName) {
  document.querySelectorAll(".nav-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === tabName));
  document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${tabName}`));
  if (tabName === "monitor" && !STATE.monitorLoaded) {
    loadDm8Monitor();
  }
}

function bindEvents() {
  // Top Nav
  document.querySelectorAll(".nav-btn[data-tab]").forEach((b) => {
    b.addEventListener("click", () => switchTab(b.dataset.tab));
  });

  // Arena actions
  $("btnRunEval").addEventListener("click", runChallengeEval);
  $("arenaSqlEditor").addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
      e.preventDefault();
      runChallengeEval();
    }
  });

  $("btnShowHint").addEventListener("click", () => {
    const ch = STATE.challenges.find((c) => c.id === STATE.currentChallengeId);
    if (!ch) return;
    if (STATE.hintLevel < ch.hints.length) STATE.hintLevel++;
    $("hintCounter").textContent = `${STATE.hintLevel}/${ch.hints.length}`;
    const box = $("hintsBox");
    box.classList.remove("hidden");
    box.innerHTML = ch.hints
      .slice(0, STATE.hintLevel)
      .map((h, i) => `<div class="hint-item"><strong>提示 ${i + 1}：</strong>${formatMdLite(h)}</div>`)
      .join("");
  });

  $("btnResetSql").addEventListener("click", () => {
    const ch = STATE.challenges.find((c) => c.id === STATE.currentChallengeId);
    if (ch) $("arenaSqlEditor").value = ch.bad_sql;
  });

  $("btnShowSolution").addEventListener("click", () => {
    const ch = STATE.challenges.find((c) => c.id === STATE.currentChallengeId);
    if (ch) {
      $("arenaSqlEditor").value = ch.solution_sql;
      showToast("已载入参考优化 SQL，点击「运行并对比性能」查看加速效果！");
    }
  });

  $("btnToggleIndexDrawer").addEventListener("click", () => {
    $("labIndexDrawer").classList.toggle("hidden");
  });

  $("btnCreateIndexLab").addEventListener("click", async () => {
    const res = await apiPost("/api/index", {
      action: "create",
      index_name: $("labIdxName").value.trim(),
      table_name: $("labIdxTable").value,
      columns: $("labIdxCols").value.trim(),
    });
    if (res.ok) {
      STATE.schema = res.schema;
      renderIndexChips();
      renderSchemaExplorer();
      showToast(res.message);
    } else {
      showToast(res.error, true);
    }
  });

  $("btnResetIndexesLab").addEventListener("click", async () => {
    const res = await apiPost("/api/index", { action: "reset" });
    if (res.ok) {
      STATE.schema = res.schema;
      renderIndexChips();
      renderSchemaExplorer();
      showToast(res.message);
    }
  });

  // Sub-tabs in Eval Result
  document.querySelectorAll(".sub-tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".sub-tab").forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".sub-panel").forEach((p) => p.classList.remove("active"));
      btn.classList.add("active");
      $(`sub-${btn.dataset.sub}`).classList.add("active");
    });
  });

  // Sandbox mode switch
  $("btnModeSingle").addEventListener("click", () => {
    $("btnModeSingle").classList.add("btn-primary");
    $("btnModeSingle").classList.remove("btn-ghost");
    $("btnModeCompare").classList.remove("btn-primary");
    $("btnModeCompare").classList.add("btn-ghost");
    $("sandboxSinglePane").classList.remove("hidden");
    $("sandboxComparePane").classList.add("hidden");
  });
  $("btnModeCompare").addEventListener("click", () => {
    $("btnModeCompare").classList.add("btn-primary");
    $("btnModeCompare").classList.remove("btn-ghost");
    $("btnModeSingle").classList.remove("btn-primary");
    $("btnModeSingle").classList.add("btn-ghost");
    $("sandboxComparePane").classList.remove("hidden");
    $("sandboxSinglePane").classList.add("hidden");
  });

  $("btnSandboxRun").addEventListener("click", runSandboxSingle);
  $("sandboxSql").addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
      e.preventDefault();
      runSandboxSingle();
    }
  });
  $("btnSandboxCompare").addEventListener("click", runSandboxCompare);

  const SAMPLES = {
    skew: "SELECT owner, COUNT(*) AS cnt,\n       ROUND(COUNT(*)*100.0/(SELECT COUNT(*) FROM t_objects), 2) AS pct\nFROM t_objects\nGROUP BY owner\nORDER BY cnt DESC;",
    fts_vs_idx: "SELECT /*+ GATHER_PLAN_STATISTICS */\n       order_id, order_date, amount\nFROM orders\nWHERE substr(order_date, 1, 7) = '2026-05'\nLIMIT 20;",
    window: "SELECT ename, deptno, sal,\n       RANK() OVER (PARTITION BY deptno ORDER BY sal DESC) AS dept_rk\nFROM emp\nLIMIT 25;",
  };
  document.querySelectorAll("[data-sample]").forEach((btn) => {
    btn.addEventListener("click", () => {
      $("btnModeSingle").click();
      $("sandboxSql").value = SAMPLES[btn.dataset.sample];
      runSandboxSingle();
    });
  });

  // Knowledge search
  $("knowledgeSearch").addEventListener("input", (e) => renderKnowledge(e.target.value));

  // Cursor method controls
  $("btnCursorNext").addEventListener("click", () => {
    if (!STATE.cursorMethod) return;
    STATE.cursorStep = Math.min(STATE.cursorMethod.rows.length, STATE.cursorStep + 1);
    renderCursorMethod();
  });
  $("btnCursorPrev").addEventListener("click", () => {
    STATE.cursorStep = Math.max(0, STATE.cursorStep - 1);
    renderCursorMethod();
  });
  $("btnCursorReset").addEventListener("click", () => {
    clearInterval(STATE.cursorTimer);
    STATE.cursorStep = 0;
    renderCursorMethod();
  });
  $("btnCursorPlay").addEventListener("click", () => {
    clearInterval(STATE.cursorTimer);
    if (!STATE.cursorMethod) return;
    if (STATE.cursorStep >= STATE.cursorMethod.rows.length) STATE.cursorStep = 0;
    STATE.cursorTimer = setInterval(() => {
      STATE.cursorStep++;
      renderCursorMethod();
      if (STATE.cursorStep >= STATE.cursorMethod.rows.length) clearInterval(STATE.cursorTimer);
    }, 1100);
  });

  // Cost simulator sliders
  ["simRows", "simSel", "simCf", "simMbr"].forEach((id) => {
    $(id).addEventListener("input", renderCostSimulator);
  });

  // Audit clinic
  $("btnRunAudit").addEventListener("click", runAuditClinic);
  $("btnLoadDirtySql").addEventListener("click", () => {
    $("clinicSqlInput").value =
      "SELECT *,\n" +
      "       (SELECT c.city FROM customers c WHERE c.cust_id = o.cust_id) AS city\n" +
      "FROM orders o\n" +
      "WHERE substr(o.order_date, 1, 7) = '2025-06'\n" +
      "   OR o.cust_id IN (SELECT cust_id FROM customers WHERE cust_name LIKE '%VIP%')\n" +
      "   AND o.cust_id NOT IN (SELECT cust_id FROM customers WHERE tier = 'STANDARD')\n" +
      "ORDER BY o.amount DESC\n" +
      "LIMIT 20 OFFSET 5000;";
    runAuditClinic();
  });

  // Reset-on-refresh setting & instant clear
  const chkReset = $("chkResetOnRefresh");
  if (chkReset) {
    chkReset.checked = STATE.resetOnRefresh;
    chkReset.addEventListener("change", () => {
      STATE.resetOnRefresh = chkReset.checked;
      localStorage.setItem("sql_lab_reset_on_refresh", String(STATE.resetOnRefresh));
      if (STATE.resetOnRefresh) {
        localStorage.removeItem("sql_lab_solved");
        showToast("已开启：每次刷新页面将自动重置已通关进度");
      } else {
        localStorage.setItem("sql_lab_solved", JSON.stringify([...STATE.solvedIds]));
        showToast("已关闭：刷新页面将保留当前已通关进度");
      }
    });
  }
  const btnClear = $("btnClearProgress");
  if (btnClear) {
    btnClear.addEventListener("click", () => {
      STATE.solvedIds.clear();
      localStorage.removeItem("sql_lab_solved");
      updateProgressUI();
      renderChallengeList();
      showToast("已清空所有关卡进度");
    });
  }

  // Format & Copy SQL + Tab indent for all editors
  $("btnFormatArenaSql").addEventListener("click", () => {
    $("arenaSqlEditor").value = formatSqlSimple($("arenaSqlEditor").value);
    showToast("已格式化 SQL");
  });
  $("btnCopyArenaSql").addEventListener("click", () => {
    navigator.clipboard?.writeText($("arenaSqlEditor").value);
    showToast("已复制 SQL 到剪贴板");
  });
  ["arenaSqlEditor", "hintSqlEditor", "sandboxSql", "sandboxSqlA", "sandboxSqlB", "clinicSqlInput"].forEach((id) =>
    enableTabIndent($(id))
  );

  // Hint Lab controls
  if ($("btnRunHintEval")) {
    $("btnRunHintEval").addEventListener("click", runHintEval);
    $("hintSqlEditor").addEventListener("keydown", (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
        e.preventDefault();
        runHintEval();
      }
    });
    $("btnShowHintTip").addEventListener("click", () => {
      const ch = STATE.hintChallenges.find((c) => c.id === STATE.currentHintId);
      if (!ch) return;
      if (STATE.hTipLevel < ch.hints.length) STATE.hTipLevel++;
      $("hTipCounter").textContent = `${STATE.hTipLevel}/${ch.hints.length}`;
      const box = $("hTipsBox");
      box.classList.remove("hidden");
      box.innerHTML = ch.hints
        .slice(0, STATE.hTipLevel)
        .map((h, i) => `<div class="hint-item"><strong>提示 ${i + 1}：</strong>${formatMdLite(h)}</div>`)
        .join("");
    });
    $("btnResetHintSql").addEventListener("click", () => {
      const ch = STATE.hintChallenges.find((c) => c.id === STATE.currentHintId);
      if (ch) $("hintSqlEditor").value = ch.bad_sql;
    });
    $("btnShowHintSol").addEventListener("click", () => {
      const ch = STATE.hintChallenges.find((c) => c.id === STATE.currentHintId);
      if (ch) {
        $("hintSqlEditor").value = ch.solution_sql;
        showToast("已载入参考 Hint SQL，点击运行观察计划切换！");
      }
    });
  }

  // DM8 Monitor & Quiz buttons
  $("btnRefreshMonitor").addEventListener("click", loadDm8Monitor);
  $("btnResetQuiz").addEventListener("click", () => {
    STATE.quizAnswers = {};
    renderQuiz();
    showToast("已重置随堂测验");
  });

  // Global Dialect Switcher (Oracle / DM8 / MySQL)
  const syncDialectButtons = () => {
    document.querySelectorAll(".dialect-btn").forEach((b) => {
      b.classList.toggle("active", b.dataset.dialect === STATE.dialect);
    });
  };
  syncDialectButtons();
  document.querySelectorAll(".dialect-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const target = btn.dataset.dialect;
      if (!target || target === STATE.dialect) return;
      STATE.dialect = target;
      localStorage.setItem("sql_lab_dialect", target);
      STATE.monitorLoaded = false;
      syncDialectButtons();
      showToast(`已切换为 ${btn.textContent.trim()} 模式，正在加载对应方言关卡与执行计划...`);
      await reloadAppData();
    });
  });

  // DB Config Modal (Built-in SQLite / Oracle / DM8 / MySQL)
  const modal = $("dbConfigModal");
  const statusBox = $("cfgStatusBox");
  const showCfgStatus = (msg, ok) => {
    statusBox.textContent = msg;
    statusBox.className = "cfg-status " + (ok ? "ok" : "err");
    statusBox.classList.remove("hidden");
  };

  const getSelectedMode = () => {
    const checked = document.querySelector('input[name="dbMode"]:checked');
    return checked ? checked.value : "sqlite";
  };

  const syncModeUI = (updatePortDefault = false) => {
    const mode = getSelectedMode();
    const isExt = mode !== "sqlite";
    $("dm8FormFields").style.opacity = isExt ? "1" : "0.4";
    $("dm8FormFields").style.pointerEvents = isExt ? "auto" : "none";
    $("btnTestDm8").disabled = !isExt;
    $("btnInitDm8").disabled = !isExt;

    $("cfgServiceWrap").classList.toggle("hidden", mode !== "oracle");
    $("cfgSchemaWrap").classList.toggle("hidden", mode === "mysql");
    $("cfgDatabaseWrap").classList.toggle("hidden", mode !== "mysql");

    if (updatePortDefault) {
      if (mode === "oracle") {
        $("cfgPort").value = 1521;
        if (!$("cfgUser").value || $("cfgUser").value === "SYSDBA" || $("cfgUser").value === "root") $("cfgUser").value = "SYSTEM";
      } else if (mode === "dm8") {
        $("cfgPort").value = 5236;
        if (!$("cfgUser").value || $("cfgUser").value === "SYSTEM" || $("cfgUser").value === "root") $("cfgUser").value = "SYSDBA";
      } else if (mode === "mysql") {
        $("cfgPort").value = 3306;
        if (!$("cfgUser").value || $("cfgUser").value === "SYSTEM" || $("cfgUser").value === "SYSDBA") $("cfgUser").value = "root";
      }
    }
  };

  document.querySelectorAll('input[name="dbMode"]').forEach((r) => {
    r.addEventListener("change", () => syncModeUI(true));
  });

  const readDbForm = () => {
    const mode = getSelectedMode();
    return {
      mode,
      host: $("cfgHost").value.trim(),
      port: Number($("cfgPort").value) || (mode === "oracle" ? 1521 : mode === "dm8" ? 5236 : 3306),
      user: $("cfgUser").value.trim(),
      password: $("cfgPass").value,
      service_name: $("cfgServiceName").value.trim() || "ORCL",
      schema: ($("cfgSchema").value.trim() || "SQL_LAB").toUpperCase(),
      database: $("cfgDatabase").value.trim() || "sql_lab",
    };
  };

  $("btnOpenDbConfig").addEventListener("click", () => {
    statusBox.classList.add("hidden");
    const cfg = STATE.dbConfig || { mode: "sqlite" };
    const radio = document.querySelector(`input[name="dbMode"][value="${cfg.mode || "sqlite"}"]`);
    if (radio) radio.checked = true;
    $("cfgHost").value = cfg.host || "";
    $("cfgPort").value = cfg.port || (cfg.mode === "oracle" ? 1521 : cfg.mode === "dm8" ? 5236 : 3306);
    $("cfgUser").value = cfg.user || "";
    $("cfgPass").value = cfg.password || "";
    $("cfgServiceName").value = cfg.service_name || "ORCL";
    $("cfgSchema").value = cfg.schema || "SQL_LAB";
    $("cfgDatabase").value = cfg.database || "sql_lab";
    syncModeUI(false);
    modal.classList.remove("hidden");
  });

  const closeModal = () => modal.classList.add("hidden");
  $("btnCloseDbConfig").addEventListener("click", closeModal);
  $("btnCancelDbConfig").addEventListener("click", closeModal);
  modal.addEventListener("click", (e) => {
    if (e.target === modal) closeModal();
  });

  $("btnTestDm8").addEventListener("click", async () => {
    const form = readDbForm();
    showCfgStatus(`⏳ 正在测试连接 ${form.mode.toUpperCase()}...`, true);
    const res = await fetch("/api/config/test", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(form),
    }).then((r) => r.json());
    if (res.ok) {
      const extra = res.schema_ready
        ? " ✅ 实操表已就绪，可直接保存并切换！"
        : " ⚠️ 未检测到实操表，可点击「一键初始化实操库」自动建表灌数据！";
      showCfgStatus(res.message + extra, true);
    } else {
      showCfgStatus("❌ " + (res.error || "连接失败"), false);
    }
  });

  $("btnInitDm8").addEventListener("click", async () => {
    const form = readDbForm();
    const btn = $("btnInitDm8");
    btn.disabled = true;
    showCfgStatus(`⏳ 正在 ${form.mode.toUpperCase()} 中创建 8 张实操表并灌入测试数据（约 5~15 秒）...`, true);
    try {
      const res = await fetch("/api/config/init", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(form),
      }).then((r) => r.json());
      if (res.ok) {
        showCfgStatus("✅ " + res.message, true);
      } else {
        showCfgStatus("❌ " + (res.error || "初始化失败"), false);
      }
    } finally {
      btn.disabled = false;
    }
  });

  $("btnSaveDbConfig").addEventListener("click", async () => {
    const form = readDbForm();
    const btn = $("btnSaveDbConfig");
    btn.disabled = true;
    showCfgStatus("⏳ 正在校验并切换数据源...", true);
    try {
      if (form.mode !== "sqlite") {
        const testRes = await fetch("/api/config/test", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(form),
        }).then((r) => r.json());
        if (!testRes.ok) {
          showCfgStatus("❌ " + (testRes.error || "连接校验失败"), false);
          return;
        }
        // Sync global dialect to the chosen live DB engine
        STATE.dialect = form.mode;
        localStorage.setItem("sql_lab_dialect", STATE.dialect);
        syncDialectButtons();
      }
      STATE.dbConfig = form;
      localStorage.setItem("sql_lab_db_config", JSON.stringify(form));
      STATE.monitorLoaded = false;
      closeModal();
      showToast(form.mode === "sqlite" ? "✅ 已切换回内置离线模拟库" : `✅ 已连接到自定义 ${form.mode.toUpperCase()} 数据库`);
      await reloadAppData();
    } finally {
      btn.disabled = false;
    }
  });
}

async function reloadAppData() {
  const data = await apiPost("/api/bootstrap", {});
  const meta = data.dialect_meta || {};
  if (data.engine) {
    const subEl = document.querySelector(".brand-sub");
    if (subEl) subEl.textContent = `当前引擎：${data.engine}`;
  }
  if (meta.monitor_label && $("navMonitorBtn")) {
    $("navMonitorBtn").textContent = meta.monitor_label;
  }
  const xplanBtn = document.querySelector('.sub-tab[data-sub="xplan"]');
  if (xplanBtn && meta.plan_label) {
    xplanBtn.textContent = meta.plan_label;
  }

  STATE.schema = data.schema || { tables: [], indexes: [] };
  STATE.challenges = data.challenges || [];
  STATE.hintChallenges = data.hint_challenges || [];
  STATE.hintCheatsheet = data.hint_cheatsheet || [];
  STATE.knowledge = data.knowledge_modules || [];
  STATE.cursorMethod = data.cursor_method;
  STATE.quizQuestions = data.quiz_questions || [];

  updateProgressUI();
  updateHintProgressUI();
  renderHintCheatsheet();
  renderIndexChips();
  renderSchemaExplorer();
  renderKnowledge();
  renderCursorMethod();
  renderCostSimulator();
  renderQuiz();

  if (STATE.challenges.length) {
    selectChallenge(STATE.challenges[0].id);
  }
  if (STATE.hintChallenges.length) {
    selectHintChallenge(STATE.hintChallenges[0].id);
  }
}

async function bootstrap() {
  bindEvents();
  try {
    await reloadAppData();
  } catch (err) {
    showToast("初始化加载失败，请确认后台服务已启动", true);
    console.error(err);
  }
}

document.addEventListener("DOMContentLoaded", bootstrap);
