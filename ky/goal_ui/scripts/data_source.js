(function (global) {
  "use strict";
  var NS = (global.GoalUI = global.GoalUI || {});

  function parseJsonError(res, fallback) {
    return res.json().then(function (data) {
      var err = data && data.error ? data.error : null;
      return new Error(err && err.message ? err.message : fallback);
    }).catch(function () {
      return new Error(fallback);
    });
  }

  function HttpDataSource() {
    this.mode = "online";
  }

  HttpDataSource.prototype.getContext = function () {
    return fetch("/api/v1/context").then(function (res) {
      if (!res.ok) return parseJsonError(res, "无法读取服务上下文").then(Promise.reject.bind(Promise));
      return res.json();
    });
  };

  HttpDataSource.prototype.listDays = function () {
    return fetch("/api/v1/days").then(function (res) {
      if (!res.ok) return parseJsonError(res, "无法读取日期列表").then(Promise.reject.bind(Promise));
      return res.json();
    });
  };

  HttpDataSource.prototype.getDay = function (day) {
    return fetch("/api/v1/days/" + encodeURIComponent(day)).then(function (res) {
      if (!res.ok) return parseJsonError(res, "无法读取该日冻结计划").then(Promise.reject.bind(Promise));
      return res.json();
    });
  };

  function EmbeddedDataSource(embedded) {
    this.mode = embedded.mode || "offline";
    this._embedded = embedded;
  }

  EmbeddedDataSource.prototype.getContext = function () {
    return Promise.resolve(this._embedded.context);
  };

  EmbeddedDataSource.prototype.listDays = function () {
    return Promise.resolve(this._embedded.days);
  };

  EmbeddedDataSource.prototype.getDay = function (day) {
    var payloads = this._embedded.day_payloads;
    if (payloads && Object.prototype.hasOwnProperty.call(payloads, day)) {
      return Promise.resolve(payloads[day]);
    }
    var payload = this._embedded.day_payload;
    if (payload && payload.day === day) {
      return Promise.resolve(payload);
    }
    return Promise.reject(new Error("离线快照仅包含 " + (payload ? payload.day : "单日") + " 的计划。"));
  };

  NS.createDataSource = function () {
    if (global.__GOAL_EMBEDDED__) {
      return new EmbeddedDataSource(global.__GOAL_EMBEDDED__);
    }
    return new HttpDataSource();
  };
})(window);
