(function (global) {
  "use strict";
  var NS = (global.GoalUI = global.GoalUI || {});

  var BLOCK_TITLES = {
    concept: "1. 概念与直觉",
    principle: "2. 核心原理与步骤",
    worked_example: "3. 示范例题",
    transfer_and_pitfalls: "4. 延伸视角与易错点",
  };
  var CHANNEL_LABELS = {
    review: "复习",
    remediation: "补枝",
    mainline: "主线",
    cards: "卡片",
  };
  var KIND_LABELS = {
    new: "推进",
    review: "复习",
    remediation: "补枝",
    diagnostic_split: "诊断拆分",
  };
  var PACE_LABELS = {
    on_track: ["按期推进", "ok"],
    tight: ["压缩缓冲", "warn"],
    over_budget: ["进度偏紧", "bad"],
  };
  var OUTCOME_LABELS = {
    correct: ["做对", "ok"],
    incorrect: ["做错", "bad"],
    stuck: ["卡住", "warn"],
  };

  function esc(val) {
    return String(val == null ? "" : val)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function formatInline(escapedText) {
    var codeTokens = [];
    var withPlaceholders = escapedText.replace(/`([^`]+)`/g, function (_m, code) {
      var idx = codeTokens.length;
      codeTokens.push("<code class='inline-code'>" + code + "</code>");
      return "\u0000CODE" + idx + "\u0000";
    });
    var bolded = withPlaceholders.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
    return bolded.replace(/\u0000CODE(\d+)\u0000/g, function (_m, idx) {
      return codeTokens[Number(idx)] || "";
    });
  }

  NS.renderMarkdown = function (raw) {
    var text = String(raw == null ? "" : raw).replace(/\r\n/g, "\n");
    var fenceRe = /```[a-zA-Z0-9_-]*\n([\s\S]*?)```/g;
    var chunks = [];
    var last = 0;
    var m;
    while ((m = fenceRe.exec(text)) !== null) {
      if (m.index > last) chunks.push({ kind: "text", value: text.slice(last, m.index) });
      chunks.push({ kind: "code", value: m[1].replace(/\n$/, "") });
      last = fenceRe.lastIndex;
    }
    if (last < text.length) chunks.push({ kind: "text", value: text.slice(last) });

    var html = [];
    chunks.forEach(function (chunk) {
      if (chunk.kind === "code") {
        html.push("<pre class='code-block'><code>" + esc(chunk.value) + "</code></pre>");
        return;
      }
      var lines = chunk.value.split("\n");
      var listTag = null;
      function closeList() {
        if (listTag) {
          html.push("</" + listTag + ">");
          listTag = null;
        }
      }
      lines.forEach(function (line) {
        var trimmed = line.trim();
        if (!trimmed) {
          closeList();
          return;
        }
        var ul = /^[-•]\s+(.*)$/.exec(trimmed);
        var ol = /^\d+\.\s+(.*)$/.exec(trimmed);
        if (ul) {
          if (listTag !== "ul") { closeList(); html.push("<ul>"); listTag = "ul"; }
          html.push("<li>" + formatInline(esc(ul[1])) + "</li>");
        } else if (ol) {
          if (listTag !== "ol") { closeList(); html.push("<ol>"); listTag = "ol"; }
          html.push("<li>" + formatInline(esc(ol[1])) + "</li>");
        } else {
          closeList();
          html.push("<p>" + formatInline(esc(trimmed)) + "</p>");
        }
      });
      closeList();
    });
    return html.join("");
  };

  function yamlScalar(val) {
    if (val === null || val === undefined) return "null";
    if (typeof val === "boolean") return val ? "true" : "false";
    if (typeof val === "number") return String(val);
    var text = String(val);
    if (/^\d{4}-\d{2}-\d{2}$/.test(text) || /[:#\[\]{}&*!|>'"%@`<]/.test(text) || text === "") {
      return "'" + text.replace(/'/g, "''") + "'";
    }
    return text;
  }

  NS.buildReceiptYaml = function (dayPayload, marks) {
    var receipt = dayPayload.receipt || {};
    if (!receipt.available) return null;
    if (!receipt.structured) return receipt.template_text || null;
    var s = receipt.structured;
    var topKeys = [
      "schema_version", "kind", "response_id", "plan_id",
      "subject_id", "day", "graph_id", "graph_revision",
    ];
    var lines = [];
    topKeys.forEach(function (key) {
      if (Object.prototype.hasOwnProperty.call(s, key)) {
        lines.push(key + ": " + yamlScalar(s[key]));
      }
    });
    lines.push("attempts:");
    var attempts = Array.isArray(s.attempts) ? s.attempts : [];
    var attemptKeys = [
      "id", "requirement_id", "date", "evidence_source", "outcome",
      "hints_used", "variant_id", "variant_relation", "in_target_context", "target_id",
    ];
    attempts.forEach(function (att) {
      var mark = marks && marks[att.requirement_id];
      var merged = Object.assign({}, att);
      if (mark && mark.outcome) {
        merged.outcome = mark.outcome;
        merged.hints_used = Boolean(mark.hints_used);
      }
      var keys = attemptKeys.filter(function (k) {
        return Object.prototype.hasOwnProperty.call(merged, k);
      });
      Object.keys(merged).forEach(function (k) {
        if (keys.indexOf(k) === -1) keys.push(k);
      });
      keys.forEach(function (k, idx) {
        var prefix = idx === 0 ? "- " : "  ";
        lines.push(prefix + k + ": " + yamlScalar(merged[k]));
      });
    });
    return lines.join("\n") + "\n";
  };

  function markBadge(mark) {
    if (!mark || !mark.outcome) return "<span class='muted small'>未标记</span>";
    var info = OUTCOME_LABELS[mark.outcome] || [mark.outcome, "ok"];
    var hint = mark.hints_used ? " · 含提示" : "";
    return "<span class='badge badge-" + info[1] + "'>" + esc(info[0] + hint) + "</span>";
  }

  function todayIso() {
    var now = new Date();
    var y = now.getFullYear();
    var m = String(now.getMonth() + 1).padStart(2, "0");
    var d = String(now.getDate()).padStart(2, "0");
    return y + "-" + m + "-" + d;
  }

  function daysBetween(fromIso, toIso) {
    var a = String(fromIso || "").split("-").map(Number);
    var b = String(toIso || "").split("-").map(Number);
    if (a.length !== 3 || b.length !== 3) return null;
    var utcA = Date.UTC(a[0], a[1] - 1, a[2]);
    var utcB = Date.UTC(b[0], b[1] - 1, b[2]);
    return Math.round((utcB - utcA) / 86400000);
  }

  function renderPacing(pacing, availableMinutes, planDay) {
    if (!pacing) return "";
    var info = PACE_LABELS[pacing.pace_status] || [pacing.pace_status || "", "ok"];
    var modeText = pacing.mode === "hard" ? "硬截止" : "软截止";
    var gap = Number(pacing.gap_minutes || 0);
    var gapLabel = gap >= 0 ? "盈余 +" + gap + "m" : "缺口 " + gap + "m";
    var today = todayIso();
    var diffFromToday = daysBetween(today, pacing.deadline);
    var elapsed = daysBetween(planDay, today);
    var daysVal;
    var daysSub;
    if (diffFromToday !== null && elapsed !== null && elapsed > 0) {
      daysVal = diffFromToday >= 0 ? "距截止 " + diffFromToday + " 天" : "已超截止 " + (-diffFromToday) + " 天";
      var leftBuf = Math.max(0, Number(pacing.buffer_days || 0) - elapsed);
      var bufNote = leftBuf > 0 ? "余缓冲约 " + leftBuf + " 天" : "原缓冲已用完";
      daysSub = "按今日(" + today + ")算含今天共 " + Math.max(0, diffFromToday + 1) +
        " 天 · " + bufNote + "（计划日 " + planDay + " 冻结为 " + pacing.remaining_total_days + " 天）";
    } else {
      var diffFromPlan = daysBetween(planDay, pacing.deadline);
      daysVal = diffFromPlan !== null && diffFromPlan >= 0
        ? "距截止 " + diffFromPlan + " 天"
        : pacing.remaining_total_days + " 天";
      daysSub = pacing.mode === "hard"
        ? "含本日共 " + pacing.remaining_total_days + " 天（推进 " +
          pacing.remaining_plan_days + " + 缓冲 " + pacing.buffer_days + "）"
        : "含本日共 " + pacing.remaining_total_days + " 天（窗外缓冲 " + pacing.buffer_days + " 天）";
    }
    return (
      "<section class='card'>" +
      "<div class='row-between'>" +
      "<h2>截止日与进度控速 · " + esc(pacing.deadline) + "（" + modeText + "）</h2>" +
      "<span class='badge badge-" + info[1] + "'>" + esc(info[0]) + "</span>" +
      "</div>" +
      "<div class='stats'>" +
      "<div class='stat'><div class='stat-label'>实时剩余天数</div>" +
      "<div class='stat-val'>" + esc(daysVal) + "</div>" +
      "<div class='stat-sub'>" + esc(daysSub) + "</div></div>" +
      "<div class='stat'><div class='stat-label'>今日建议时长</div>" +
      "<div class='stat-val'>" + esc(pacing.recommended_daily_minutes) + " 分钟</div>" +
      "<div class='stat-sub'>底线 " + esc(pacing.min_daily_minutes) + " 分钟</div></div>" +
      "<div class='stat'><div class='stat-label'>剩余未过关</div>" +
      "<div class='stat-val'>" + esc(pacing.remaining_requirement_count) + " 条</div>" +
      "<div class='stat-sub'>共 " + esc(pacing.remaining_requirement_minutes) + " 分钟</div></div>" +
      "<div class='stat'><div class='stat-label'>预算对比</div>" +
      "<div class='stat-val'>" + esc(availableMinutes) + " 分钟</div>" +
      "<div class='stat-sub'>" + esc(gapLabel) + "</div></div>" +
      "</div></section>"
    );
  }

  NS.renderOverview = function (dayPayload, marks) {
    var b = dayPayload.budget || {};
    var items = dayPayload.training_items || [];
    var channels = dayPayload.channels || [];
    var chipsHtml = channels.map(function (ch) {
      var name = CHANNEL_LABELS[ch.id] || ch.id;
      var sel = (ch.selected_ids || []).length;
      var def = (ch.deferred_ids || []).length;
      return "<span class='chip'>" + esc(name) + " " + esc(ch.allocated_minutes) +
        "m · 入选 " + sel + " / 延期 " + def + "</span>";
    }).join("");

    var listHtml = items.length === 0
      ? "<p class='muted'>本日暂无主线训练任务。</p>"
      : "<div class='task-list'>" + items.map(function (item, idx) {
          var chName = CHANNEL_LABELS[item.channel] || item.channel;
          var kindName = KIND_LABELS[item.kind] || item.kind;
          var focus = (item.practice && item.practice.focus_action) || item.knowledge_point_id;
          var draftTag = item.lesson ? "" : "<span class='badge badge-warn'>待起草</span>";
          return (
            "<button type='button' class='task-row' data-open-study='" + idx + "'>" +
            "<div><strong>" + (idx + 1) + ". " + esc(item.requirement_id) + "</strong>" +
            "<div class='muted small'>" + esc(focus) + "</div></div>" +
            "<div class='task-meta'>" +
            "<span class='chip'>" + esc(chName) + " · " + esc(kindName) + " · " +
            esc(item.estimated_minutes) + "m</span>" +
            draftTag + markBadge(marks[item.requirement_id]) +
            "</div></button>"
          );
        }).join("") + "</div>";

    var extras = [];
    if ((dayPayload.review_items || []).length > 0) {
      extras.push("复习通道已选 " + dayPayload.review_items.length + " 项");
    }
    if ((dayPayload.card_items || []).length > 0) {
      extras.push("卡片通道已选 " + dayPayload.card_items.length + " 项");
    }
    var extraHtml = extras.length
      ? "<div class='notice'>" + esc(extras.join("；")) + "</div>" : "";

    return (
      "<section class='hero'>" +
      "<div class='row-between'>" +
      "<div><h1>计划日期 · " + esc(dayPayload.day) + "</h1>" +
      "<p class='muted'>科目：" + esc(dayPayload.subject_id) +
      "　·　当前台阶：<span class='mono'>" + esc(dayPayload.stage_id) + "</span></p></div>" +
      (items.length ? "<button type='button' class='btn btn-primary' data-open-study='0'>开始学习</button>" : "") +
      "</div>" +
      "<div class='stats'>" +
      "<div class='stat'><div class='stat-label'>今日总预算</div><div class='stat-val'>" +
      esc(b.available_minutes) + " 分钟</div></div>" +
      "<div class='stat'><div class='stat-label'>已分配</div><div class='stat-val'>" +
      esc(b.allocated_minutes) + " 分钟</div></div>" +
      "<div class='stat'><div class='stat-label'>未使用</div><div class='stat-val'>" +
      esc(b.unused_minutes) + " 分钟</div></div>" +
      "</div></section>" +
      renderPacing(dayPayload.pacing, b.available_minutes, dayPayload.day) +
      "<section class='card'><h2>四通道预算</h2><div class='chips'>" + chipsHtml + "</div>" +
      extraHtml + "</section>" +
      "<section class='card'><h2>本日训练安排（" + items.length + " 项）</h2>" + listHtml + "</section>"
    );
  };

  NS.renderStudy = function (dayPayload, marks, activeIndex) {
    var items = dayPayload.training_items || [];
    if (!items.length) {
      return "<section class='card'><h2>学习内容</h2><p class='muted'>本日暂无训练项。</p></section>";
    }
    var idx = Math.max(0, Math.min(activeIndex, items.length - 1));
    var item = items[idx];
    var mark = marks[item.requirement_id] || {};
    var chName = CHANNEL_LABELS[item.channel] || item.channel;
    var kindName = KIND_LABELS[item.kind] || item.kind;
    var practice = item.practice || {};

    var tocHtml = items.map(function (row, i) {
      var m = marks[row.requirement_id];
      var dot = m && m.outcome ? (m.outcome === "correct" ? "✓" : m.outcome === "stuck" ? "?" : "✗") : "";
      return (
        "<button type='button' class='toc-item' data-select-item='" + i + "'" +
        (i === idx ? " aria-current='true'" : "") + ">" +
        "<span>" + (i + 1) + ". " + esc(row.requirement_id) + "</span>" +
        "<span class='small muted'>" + esc(dot || row.estimated_minutes + "m") + "</span></button>"
      );
    }).join("");

    var lessonHtml = "";
    if (!item.lesson) {
      lessonHtml = "<div class='notice'>本项尚未附带 4 块零基础讲义草稿（待起草 / 手填）。</div>";
    } else {
      var blocks = (item.lesson.lesson_blocks || []).map(function (blk, bIdx) {
        var title = BLOCK_TITLES[blk.id] || blk.id;
        var openAttr = bIdx < 2 ? " open" : "";
        return (
          "<details class='block'" + openAttr + ">" +
          "<summary>" + esc(title) + "</summary>" +
          "<div class='prose'>" + NS.renderMarkdown(blk.content) + "</div></details>"
        );
      }).join("");
      lessonHtml = blocks +
        "<div class='quiz-box'>" +
        "<div class='row-between'>" +
        "<h3>自测题 <span class='mono muted'>" + esc(item.lesson.variant_id) + "</span></h3>" +
        "<button type='button' class='btn btn-sm' data-toggle-answer='1'>查看 / 收起参考答案</button>" +
        "</div>" +
        "<div class='prose'>" + NS.renderMarkdown(item.lesson.prompt) + "</div>" +
        "<div id='study-answer' class='answer-box hidden'>" +
        "<div class='small muted' style='margin-bottom:6px'>参考答案与核对标准</div>" +
        "<div class='prose'>" + NS.renderMarkdown(item.lesson.pass_criterion) + "</div></div></div>";
    }

    var outcomeBtns = ["correct", "incorrect", "stuck"].map(function (code) {
      var label = OUTCOME_LABELS[code][0];
      var active = mark.outcome === code ? " btn-active" : "";
      return "<button type='button' class='btn btn-sm" + active + "' data-mark-req='" +
        esc(item.requirement_id) + "' data-mark-outcome='" + code + "'>" + label + "</button>";
    }).join("");

    var hintsChecked = mark.hints_used ? " checked" : "";
    var storageNote = NS.isStorageAvailable()
      ? "自测标记仅保存在本机浏览器，尚未写入正式学习记录。"
      : "当前浏览器环境禁用了本地存储，自测标记仅在本次页面打开期间有效。";

    return (
      "<div class='study-grid'>" +
      "<aside class='study-toc' aria-label='本日训练目录'>" +
      "<div class='small muted' style='padding:4px 8px'>本日训练（" + items.length + " 项）</div>" +
      tocHtml + "</aside>" +
      "<article class='study-sheet'>" +
      "<div class='row-between'>" +
      "<div><h2>" + (idx + 1) + ". " + esc(item.requirement_id) + "</h2>" +
      "<p class='muted small'>" + esc(chName) + " · " + esc(kindName) + " · 预计 " +
      esc(item.estimated_minutes) + " 分钟 · 知识点 <span class='mono'>" +
      esc(item.knowledge_point_id) + "</span></p></div>" +
      markBadge(mark) + "</div>" +
      (practice.focus_action ? "<div class='notice'><strong>学习目标：</strong>" +
        esc(practice.focus_action) +
        (practice.focus_pass_anchor ? "<br><strong>过关锚点：</strong>" +
          esc(practice.focus_pass_anchor) : "") + "</div>" : "") +
      lessonHtml +
      "<div class='mark-bar'>" +
      "<span class='small muted'>自测标记：</span>" + outcomeBtns +
      "<label class='small' style='display:inline-flex;align-items:center;gap:4px;margin-left:6px'>" +
      "<input type='checkbox' data-mark-hints='" + esc(item.requirement_id) + "'" + hintsChecked + "> 用了提示</label>" +
      (mark.outcome ? "<button type='button' class='btn btn-sm' data-mark-req='" +
        esc(item.requirement_id) + "' data-mark-outcome=''>清除</button>" : "") +
      "</div>" +
      "<p class='muted small' style='margin-top:8px'>" + esc(storageNote) + "</p>" +
      "<div class='pager'>" +
      "<button type='button' class='btn' data-select-item='" + (idx - 1) + "'" +
      (idx === 0 ? " disabled" : "") + ">← 上一项</button>" +
      "<span class='muted small'>" + (idx + 1) + " / " + items.length + "</span>" +
      "<button type='button' class='btn btn-primary' data-select-item='" + (idx + 1) + "'" +
      (idx === items.length - 1 ? " disabled" : "") + ">下一项 →</button>" +
      "</div></article></div>"
    );
  };

  NS.renderHistory = function (daysList, activeDay, latestDay, isOffline) {
    if (isOffline) {
      return (
        "<section class='card'><h2>历史计划</h2>" +
        "<div class='notice'>当前为单日离线 HTML 快照（" + esc(activeDay) +
        "），不包含其他日期。启动本机服务 <code>ky goal-web serve</code> 可切换全部历史计划。</div>" +
        "</section>"
      );
    }
    var rows = (daysList || []).slice().reverse().map(function (dayStr) {
      var tags = [];
      if (dayStr === latestDay) tags.push("<span class='badge badge-ok'>最新</span>");
      if (dayStr === activeDay) tags.push("<span class='tag'>当前查看</span>");
      return (
        "<tr><td class='mono'>" + esc(dayStr) + "</td>" +
        "<td>" + tags.join(" ") + "</td>" +
        "<td><button type='button' class='btn btn-sm' data-switch-day='" + esc(dayStr) +
        "'>查看概览</button> " +
        "<button type='button' class='btn btn-sm' data-switch-day='" + esc(dayStr) +
        "' data-switch-view='study'>直接学习</button></td></tr>"
      );
    }).join("");
    return (
      "<section class='card'>" +
      "<div class='row-between'><h2>历史冻结计划（" + (daysList || []).length + " 天）</h2>" +
      (latestDay && activeDay !== latestDay
        ? "<button type='button' class='btn btn-sm btn-primary' data-switch-day='" +
          esc(latestDay) + "'>回到最新计划</button>" : "") +
      "</div>" +
      "<p class='muted small'>这里展示的是已冻结落盘的每日计划，不代表正式学习过关记录。</p>" +
      (rows ? "<table class='simple'><thead><tr><th>计划日期</th><th>状态</th><th>操作</th></tr></thead><tbody>" +
        rows + "</tbody></table>" : "<p class='muted'>暂无历史冻结计划。</p>") +
      "</section>"
    );
  };

  NS.renderReceipt = function (dayPayload, marks) {
    var items = dayPayload.training_items || [];
    var receipt = dayPayload.receipt || {};
    var markedCount = items.filter(function (it) {
      return marks[it.requirement_id] && marks[it.requirement_id].outcome;
    }).length;
    var rowsHtml = items.map(function (item, i) {
      var m = marks[item.requirement_id] || {};
      var btns = ["correct", "incorrect", "stuck"].map(function (code) {
        var active = m.outcome === code ? " btn-active" : "";
        return "<button type='button' class='btn btn-sm" + active + "' data-mark-req='" +
          esc(item.requirement_id) + "' data-mark-outcome='" + code + "'>" +
          OUTCOME_LABELS[code][0] + "</button>";
      }).join(" ");
      return (
        "<tr><td>" + (i + 1) + ". <span class='mono'>" + esc(item.requirement_id) + "</span></td>" +
        "<td>" + markBadge(m) + "</td>" +
        "<td>" + btns + "</td></tr>"
      );
    }).join("");

    var yamlText = NS.buildReceiptYaml(dayPayload, marks);
    var yamlSection = !receipt.available
      ? "<div class='notice'>本日尚未生成回执模板（response_template.yaml 缺失），暂不可复制。</div>"
      : "<div class='row-between' style='margin:14px 0 8px'>" +
        "<h3>结构化回执 YAML（已随你的自测标记自动预填）</h3>" +
        "<button type='button' class='btn btn-primary' data-copy-yaml='1'>复制回执 YAML</button>" +
        "</div>" +
        "<div id='copy-feedback' class='small muted' style='margin-bottom:8px'></div>" +
        "<textarea id='receipt-yaml' class='yaml-box' readonly>" + esc(yamlText) + "</textarea>" +
        "<p class='muted small' style='margin-top:8px'>复制后可直接粘贴发给助手录入，或保存为 YAML 后运行 <code>ky goal-delivery respond</code> 正式提交。</p>";

    return (
      "<section class='card'>" +
      "<h2>回执与自测 · " + esc(dayPayload.day) + "</h2>" +
      "<div class='notice'>自测标记仅保存在当前浏览器，尚未写入正式学习记录。当前已标记 " +
      markedCount + " / " + items.length + " 项。</div>" +
      (items.length
        ? "<table class='simple'><thead><tr><th>训练项</th><th>当前标记</th><th>快速标记</th></tr></thead><tbody>" +
          rowsHtml + "</tbody></table>"
        : "<p class='muted'>本日无训练项。</p>") +
      yamlSection + "</section>"
    );
  };
})(window);
