(function (global) {
  "use strict";
  var NS = (global.GoalUI = global.GoalUI || {});
  var memoryFallback = {};
  var storageBroken = false;

  function storageKey(subjectId, day) {
    return "goal_ui_marks:v1:" + subjectId + ":" + day;
  }

  NS.isStorageAvailable = function () {
    return !storageBroken;
  };

  NS.loadMarks = function (subjectId, day) {
    var key = storageKey(subjectId, day);
    try {
      var raw = global.localStorage.getItem(key);
      if (!raw) return {};
      var parsed = JSON.parse(raw);
      return parsed && typeof parsed === "object" ? parsed : {};
    } catch (_err) {
      storageBroken = true;
      return memoryFallback[key] ? JSON.parse(JSON.stringify(memoryFallback[key])) : {};
    }
  };

  NS.saveMark = function (subjectId, day, reqId, outcome, hintsUsed) {
    var key = storageKey(subjectId, day);
    var marks = NS.loadMarks(subjectId, day);
    var nextOutcome = outcome || "";
    var nextHints = Boolean(hintsUsed);
    if (!nextOutcome && !nextHints) {
      delete marks[reqId];
    } else {
      marks[reqId] = { outcome: nextOutcome, hints_used: nextHints };
    }
    memoryFallback[key] = marks;
    try {
      global.localStorage.setItem(key, JSON.stringify(marks));
    } catch (_err) {
      storageBroken = true;
    }
    return marks;
  };
})(window);
