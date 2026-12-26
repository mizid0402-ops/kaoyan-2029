(function (global) {
  "use strict";
  var NS = (global.GoalUI = global.GoalUI || {});
  var VIEWS = [
    { id: "overview", label: "今日概览" },
    { id: "study", label: "学习内容" },
    { id: "history", label: "历史计划" },
    { id: "receipt", label: "回执与自测" },
  ];

  var state = {
    source: null,
    context: null,
    days: [],
    activeDay: null,
    dayPayload: null,
    activeView: "overview",
    studyIndex: 0,
    error: null,
  };

  function esc(val) {
    return String(val == null ? "" : val)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;")
      .replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }

  function parseRoute() {
    var hash = (global.location.hash || "").replace(/^#\/?/, "");
    var parts = hash.split("/");
    var view = parts[0] || "overview";
    var valid = VIEWS.some(function (v) { return v.id === view; });
    state.activeView = valid ? view : "overview";
    if (state.activeView === "study" && parts[1] !== undefined) {
      var parsed = parseInt(parts[1], 10);
      if (!isNaN(parsed) && parsed >= 0) state.studyIndex = parsed;
    }
  }

  function dayFromPathname() {
    var match = /^\/day\/(\d{4}-\d{2}-\d{2})\/?$/.exec(global.location.pathname || "");
    return match ? match[1] : null;
  }

  function scrollTopSmooth() {
    if (typeof global.scrollTo === "function") {
      global.scrollTo({ top: 0, behavior: "smooth" });
    }
  }

  function setHash(view, sub) {
    var target = "#/" + view + (sub !== undefined ? "/" + sub : "");
    if (global.location.hash !== target) {
      global.location.hash = target;
    } else {
      render();
    }
    scrollTopSmooth();
  }

  function loadDay(day) {
    state.activeDay = day;
    state.error = null;
    state.studyIndex = 0;
    if (!day) {
      state.dayPayload = null;
      render();
      return;
    }
    state.source.getDay(day).then(function (payload) {
      state.dayPayload = payload;
      render();
    }).catch(function (err) {
      state.dayPayload = null;
      state.error = err && err.message ? err.message : "加载该日计划失败";
      render();
    });
  }

  function renderMain() {
    if (state.error) {
      return "<section class='card'><h2>加载提示</h2><div class='notice'>" +
        esc(state.error) + "</div></section>";
    }
    if (!state.activeDay || !state.dayPayload) {
      return "<section class='card'><h2>暂无冻结计划</h2>" +
        "<p class='muted'>当前科目目录下还没有已交付的每日计划。</p></section>";
    }
    var marks = NS.loadMarks(state.dayPayload.subject_id, state.dayPayload.day);
    if (state.activeView === "study") {
      return NS.renderStudy(state.dayPayload, marks, state.studyIndex);
    }
    if (state.activeView === "history") {
      return NS.renderHistory(
        state.days, state.activeDay, state.context.latest_day, state.source.mode === "offline"
      );
    }
    if (state.activeView === "receipt") {
      return NS.renderReceipt(state.dayPayload, marks);
    }
    return NS.renderOverview(state.dayPayload, marks);
  }

  function render() {
    var root = document.getElementById("app");
    if (!root || !state.context) return;
    var isOffline = state.source.mode === "offline";
    var isDemo = state.source.mode === "demo";
    var itemsCount = state.dayPayload && state.dayPayload.training_items
      ? state.dayPayload.training_items.length : 0;

    var daySelectHtml = "";
    if (!isOffline && state.days.length > 0) {
      var opts = state.days.slice().reverse().map(function (d) {
        var sel = d === state.activeDay ? " selected" : "";
        return "<option value='" + esc(d) + "'" + sel + ">" + esc(d) + "</option>";
      }).join("");
      daySelectHtml = "<select id='day-picker' class='day-select' aria-label='选择日期'>" +
        opts + "</select>";
    }

    var navHtml = VIEWS.map(function (v) {
      if (isOffline && v.id === "history") return "";
      var cur = v.id === state.activeView ? " aria-current='page'" : "";
      var badge = v.id === "study" && itemsCount ? "<span class='nav-badge'>" + itemsCount + "</span>" : "";
      return "<a class='navbtn' href='#/" + v.id + "'" + cur + ">" +
        "<span>" + v.label + "</span>" + badge + "</a>";
    }).join("");

    var modeLabel = isOffline ? "离线快照" : (isDemo ? "在线合成演示" : "本机只读");
    var brandLabel = isDemo ? "TELOS" : "学习记录";

    root.innerHTML =
      "<div class='app'><div class='frame'>" +
      "<header class='top'>" +
      "<div class='top-left'>" +
      "<a class='brand' href='#/overview'>" + brandLabel + "</a>" +
      "<span class='tag tag-sub'>" + esc(state.context.subject_id) + "</span>" +
      "</div>" +
      "<div class='top-right'>" +
      daySelectHtml +
      "<span class='tag'>" + modeLabel + "</span>" +
      "</div></header>" +
      "<div class='layout'>" +
      "<aside class='side'><nav class='nav' aria-label='页面导航'>" + navHtml + "</nav></aside>" +
      "<main class='main'>" + renderMain() + "</main>" +
      "</div></div></div>";
  }

  function bindEvents() {
    var root = document.getElementById("app");
    if (!root) return;
    root.addEventListener("change", function (ev) {
      var t = ev.target;
      if (t && t.id === "day-picker") {
        loadDay(t.value);
      } else if (t && t.dataset && t.dataset.markHints && state.dayPayload) {
        var reqId = t.dataset.markHints;
        var marks = NS.loadMarks(state.dayPayload.subject_id, state.dayPayload.day);
        var cur = marks[reqId] || {};
        NS.saveMark(state.dayPayload.subject_id, state.dayPayload.day, reqId,
          cur.outcome || "", t.checked);
        render();
      }
    });
    root.addEventListener("click", function (ev) {
      var btn = ev.target.closest ? ev.target.closest("button") : null;
      if (!btn || !btn.dataset) return;
      if (btn.dataset.openStudy !== undefined) {
        state.studyIndex = parseInt(btn.dataset.openStudy, 10) || 0;
        setHash("study", state.studyIndex);
      } else if (btn.dataset.selectItem !== undefined) {
        state.studyIndex = parseInt(btn.dataset.selectItem, 10) || 0;
        setHash("study", state.studyIndex);
      } else if (btn.dataset.toggleAnswer) {
        var box = document.getElementById("study-answer");
        if (box) box.classList.toggle("hidden");
      } else if (btn.dataset.markReq && state.dayPayload) {
        var reqId = btn.dataset.markReq;
        var outcome = btn.dataset.markOutcome;
        var marks = NS.loadMarks(state.dayPayload.subject_id, state.dayPayload.day);
        var cur = marks[reqId] || {};
        NS.saveMark(state.dayPayload.subject_id, state.dayPayload.day, reqId,
          outcome, outcome ? Boolean(cur.hints_used) : false);
        render();
      } else if (btn.dataset.switchDay) {
        var targetView = btn.dataset.switchView || "overview";
        state.activeView = targetView;
        loadDay(btn.dataset.switchDay);
        setHash(targetView);
      } else if (btn.dataset.copyYaml) {
        var area = document.getElementById("receipt-yaml");
        var fb = document.getElementById("copy-feedback");
        if (!area) return;
        var okMsg = "已复制回执 YAML，可直接粘贴发给助手录入或运行 ky goal-delivery respond。";
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(area.value).then(function () {
            if (fb) fb.textContent = okMsg;
          }).catch(function () {
            area.select();
            if (fb) fb.textContent = "剪贴板权限受限，已为你全选下方文本，请按 Ctrl+C 复制。";
          });
        } else {
          area.select();
          if (fb) fb.textContent = "已为你全选下方文本，请按 Ctrl+C 复制。";
        }
      }
    });
  }

  function boot() {
    state.source = NS.createDataSource();
    parseRoute();
    bindEvents();
    global.addEventListener("hashchange", function () {
      parseRoute();
      render();
      scrollTopSmooth();
    });
    Promise.all([state.source.getContext(), state.source.listDays()]).then(function (pair) {
      state.context = pair[0];
      state.days = (pair[1] && pair[1].days) || [];
      var requested = state.source.mode === "online" ? dayFromPathname() : null;
      var initialDay = requested || state.context.default_day;
      loadDay(initialDay);
    }).catch(function (err) {
      state.context = { subject_id: "未知", latest_day: null };
      state.error = err && err.message ? err.message : "初始化前端失败";
      render();
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", boot);
  } else {
    boot();
  }
})(window);
