"""Self-contained live dashboard page served at GET /dashboard."""

PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Meterkeep dashboard</title>
<style>
:root {
  color-scheme: light dark;
  --bg: #f5f6f8; --fg: #16181d; --muted: #5b6270; --card: #ffffff;
  --border: #d8dce3; --accent: #2563eb; --sim: #d97706; --warn: #b91c1c;
  --req: #374151;
}
@media (prefers-color-scheme: dark) {
  :root {
    --bg: #111318; --fg: #e8eaf0; --muted: #9aa2b1; --card: #1a1d24;
    --border: #2c313c; --accent: #60a5fa; --sim: #fbbf24; --warn: #f87171;
    --req: #d1d5db;
  }
}
* { box-sizing: border-box; }
body {
  margin: 0; padding: 16px; background: var(--bg); color: var(--fg);
  font: 14px/1.45 -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
}
header {
  display: flex; flex-wrap: wrap; gap: 12px; align-items: center;
  justify-content: space-between; margin-bottom: 16px;
}
h1 { font-size: 18px; margin: 0; }
h2 { font-size: 14px; margin: 0 0 8px; color: var(--muted); font-weight: 600; }
main { display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap: 12px; }
.card {
  background: var(--card); border: 1px solid var(--border); border-radius: 8px;
  padding: 12px; min-width: 0;
}
.wide { grid-column: 1 / -1; }
.muted { color: var(--muted); font-size: 12px; }
form { display: flex; gap: 6px; align-items: center; }
input[type="password"] {
  background: var(--bg); color: var(--fg); border: 1px solid var(--border);
  border-radius: 6px; padding: 4px 8px; width: 180px;
}
button {
  background: var(--accent); color: #ffffff; border: 0; border-radius: 6px;
  padding: 5px 10px; cursor: pointer; font: inherit;
}
.badge {
  display: inline-block; padding: 2px 8px; border-radius: 999px;
  border: 1px solid var(--border); font-weight: 600;
}
.badge.enforce { border-color: var(--warn); color: var(--warn); }
#status { min-height: 18px; color: var(--warn); font-size: 12px; }
svg { width: 100%; height: 140px; display: block; }
.legend { display: flex; gap: 12px; font-size: 12px; margin-bottom: 4px; }
.key::before {
  content: ""; display: inline-block; width: 14px; height: 3px;
  margin-right: 4px; vertical-align: middle; background: currentColor;
}
.key.requests { color: var(--req); }
.key.real { color: var(--accent); }
.key.simulated { color: var(--sim); }
.chart-title { font-size: 12px; color: var(--muted); margin: 6px 0 2px; }
#requests-chart polyline { stroke: var(--req); }
#spend-chart polyline.real { stroke: var(--accent); }
#spend-chart polyline.simulated { stroke: var(--sim); stroke-dasharray: 5 3; }
.bar {
  height: 10px; background: var(--bg); border: 1px solid var(--border);
  border-radius: 999px; overflow: hidden; margin: 8px 0 4px;
}
.bar-fill { height: 100%; width: 0; background: var(--accent); }
ul { list-style: none; margin: 0; padding: 0; }
li { display: flex; justify-content: space-between; padding: 2px 0; }
table { width: 100%; border-collapse: collapse; font-size: 13px; }
th, td { text-align: left; padding: 4px 6px; border-bottom: 1px solid var(--border); }
th { color: var(--muted); font-weight: 600; }
</style>
</head>
<body>
<header>
  <h1>Meterkeep</h1>
  <form id="token-form">
    <label for="token" class="muted">Admin token</label>
    <input id="token" type="password" autocomplete="off">
    <button type="submit">Save</button>
  </form>
  <div>
    <span id="mode-label" class="badge">-</span>
    <button id="mode-toggle" type="button">Toggle mode</button>
  </div>
</header>
<div id="status"></div>
<main>
  <section class="card wide">
    <h2>Requests and spend per minute</h2>
    <div class="legend">
      <span class="key requests">requests</span>
      <span class="key real">real spend</span>
      <span class="key simulated">simulated spend</span>
    </div>
    <div class="chart-title">Requests per minute</div>
    <svg id="requests-chart" viewBox="0 0 600 140" preserveAspectRatio="none"></svg>
    <div class="chart-title">Spend per minute (USD)</div>
    <svg id="spend-chart" viewBox="0 0 600 140" preserveAspectRatio="none"></svg>
    <div id="series-note" class="muted"></div>
  </section>
  <section class="card">
    <h2>Spend today against the cap</h2>
    <div id="spend-today"></div>
    <div class="bar"><div id="spend-bar" class="bar-fill"></div></div>
    <div id="spend-cap" class="muted"></div>
  </section>
  <section class="card">
    <h2>Decisions</h2>
    <ul id="decisions"></ul>
  </section>
  <section class="card">
    <h2>Savings</h2>
    <div id="saved"></div>
  </section>
  <section class="card">
    <h2>Silently contained</h2>
    <div id="containment"></div>
  </section>
  <section class="card wide">
    <h2>Top risky accounts</h2>
    <table>
      <thead><tr><th>Account</th><th>Max score</th><th>Last decision</th><th>Max decision</th><th>Signals</th></tr></thead>
      <tbody id="top-accounts"></tbody>
    </table>
  </section>
  <section class="card wide">
    <h2>Canary tripwires</h2>
    <table>
      <thead><tr><th>Key</th><th>Label</th><th>Trips</th><th>Last network</th><th>Country</th><th>Client</th><th>Armed until</th><th>Real keys hit</th></tr></thead>
      <tbody id="canaries"></tbody>
    </table>
  </section>
  <section class="card wide">
    <h2>Linked groups</h2>
    <table>
      <thead><tr><th>Group</th><th>Verdict</th><th>Size</th><th>Shared identifiers</th></tr></thead>
      <tbody id="groups"></tbody>
    </table>
  </section>
</main>
<script>
(function () {
  "use strict";
  var TOKEN_KEY = "meterkeep_admin_token";
  var lastData = null;

  function byId(id) { return document.getElementById(id); }
  function clear(node) { while (node.firstChild) { node.removeChild(node.firstChild); } }
  function make(tag, text, cls) {
    var node = document.createElement(tag);
    if (text !== undefined && text !== null) { node.textContent = String(text); }
    if (cls) { node.className = cls; }
    return node;
  }
  function money(value) { return "$" + Number(value || 0).toFixed(4); }
  function setStatus(message) { byId("status").textContent = message; }
  function getToken() { return sessionStorage.getItem(TOKEN_KEY) || ""; }
  function authHeaders() {
    var headers = {};
    var token = getToken();
    if (token) { headers["Authorization"] = "Bearer " + token; }
    return headers;
  }

  function drawLines(svg, series, lines) {
    var NS = "http://www.w3.org/2000/svg";
    clear(svg);
    var width = 600, height = 140, pad = 6;
    var max = 0;
    lines.forEach(function (line) {
      series.forEach(function (point) {
        max = Math.max(max, Number(point[line.field]) || 0);
      });
    });
    if (max <= 0) { max = 1; }
    var baseline = document.createElementNS(NS, "line");
    baseline.setAttribute("x1", pad);
    baseline.setAttribute("x2", width - pad);
    baseline.setAttribute("y1", height - pad);
    baseline.setAttribute("y2", height - pad);
    baseline.setAttribute("stroke", "var(--border)");
    baseline.setAttribute("stroke-width", "1");
    svg.appendChild(baseline);
    var step = series.length > 1 ? (width - 2 * pad) / (series.length - 1) : 0;
    lines.forEach(function (line) {
      var points = [];
      series.forEach(function (point, index) {
        var x = pad + index * step;
        var value = Number(point[line.field]) || 0;
        var y = height - pad - (value / max) * (height - 2 * pad);
        points.push(x.toFixed(1) + "," + y.toFixed(1));
      });
      var poly = document.createElementNS(NS, "polyline");
      poly.setAttribute("fill", "none");
      poly.setAttribute("stroke-width", "2");
      poly.setAttribute("class", line.cls);
      poly.setAttribute("points", points.join(" "));
      svg.appendChild(poly);
    });
    return max;
  }

  function renderSeries(series) {
    var requestMax = drawLines(byId("requests-chart"), series, [
      { field: "requests", cls: "requests" }
    ]);
    var spendMax = drawLines(byId("spend-chart"), series, [
      { field: "spend_usd", cls: "real" },
      { field: "simulated_usd", cls: "simulated" }
    ]);
    byId("series-note").textContent =
      "Last 30 minutes. Peak requests/min: " + requestMax +
      "; peak spend/min: " + money(spendMax) + " (simulated shown separately).";
  }

  function renderSpend(spend) {
    byId("spend-today").textContent =
      "Real " + money(spend.real_usd) + " | simulated " + money(spend.simulated_usd);
    var ratio = spend.cap_usd > 0 ? spend.real_usd / spend.cap_usd : 0;
    var percent = Math.max(0, Math.min(100, ratio * 100));
    byId("spend-bar").style.width = percent.toFixed(1) + "%";
    byId("spend-cap").textContent =
      "Cap " + money(spend.cap_usd) + " (" + percent.toFixed(1) + "% used)";
  }

  function renderDecisions(decisions) {
    var list = byId("decisions");
    clear(list);
    ["allow", "throttle", "challenge", "block"].forEach(function (name) {
      var row = make("li");
      row.appendChild(make("span", name));
      row.appendChild(make("strong", decisions[name] || 0));
      list.appendChild(row);
    });
  }

  function renderSaved(mode, saved) {
    var box = byId("saved");
    clear(box);
    var source = mode === "shadow" ? saved.would_save_usd : saved.avoided_usd;
    var real = Number((source && source.real) || 0);
    var simulated = Number((source && source.simulated) || 0);
    var total = real + simulated;
    var prefix = mode === "shadow" ? "Enforce would have saved " : "Enforce avoided ";
    box.appendChild(make("div", prefix + money(total)));
    box.appendChild(make("div", "simulated " + money(simulated) + ", real " + money(real), "muted"));
  }

  function renderContainment(containment) {
    var box = byId("containment");
    clear(box);
    box.appendChild(make("div", "Containment: " + (containment.mode || "-")));
    box.appendChild(make("div", "Decoy answers: " + (containment.decoys || 0)));
    box.appendChild(
      make("div", "Spend avoided: " + money(containment.avoided_usd))
    );
    box.appendChild(
      make(
        "div",
        "Attacker accounts still sending: " + (containment.accounts || 0)
      )
    );
  }

  function renderTopAccounts(accounts) {
    var body = byId("top-accounts");
    clear(body);
    accounts.forEach(function (entry) {
      var row = make("tr");
      row.appendChild(make("td", entry.account_id));
      row.appendChild(make("td", Number(entry.max_score || 0).toFixed(3)));
      row.appendChild(make("td", entry.decision));
      row.appendChild(make("td", entry.max_decision));
      row.appendChild(make("td", (entry.signals || []).join(", ")));
      body.appendChild(row);
    });
  }

  function renderCanaries(canaries) {
    var body = byId("canaries");
    clear(body);
    canaries.forEach(function (entry) {
      var row = make("tr");
      row.appendChild(make("td", entry.key_id));
      row.appendChild(make("td", entry.label || "-"));
      row.appendChild(make("td", entry.trips || 0));
      row.appendChild(make("td", entry.network || "-"));
      row.appendChild(make("td", entry.country || "-"));
      row.appendChild(make("td", entry.ua_family || "-"));
      row.appendChild(make("td", entry.armed_until || "-"));
      row.appendChild(make("td", entry.real_keys_hit || 0));
      body.appendChild(row);
    });
  }

  function renderGroups(groups) {
    var body = byId("groups");
    clear(body);
    groups.forEach(function (group) {
      var row = make("tr");
      row.appendChild(make("td", group.group_id));
      row.appendChild(make("td", group.verdict || "-"));
      row.appendChild(make("td", group.size));
      row.appendChild(make("td", (group.shared || []).join(", ")));
      body.appendChild(row);
    });
  }

  function render(data) {
    lastData = data;
    var label = byId("mode-label");
    label.textContent = data.mode;
    label.className = "badge " + data.mode;
    byId("mode-toggle").textContent =
      data.mode === "enforce" ? "Switch to shadow" : "Switch to enforce";
    renderSeries(data.series || []);
    renderSpend(data.spend_today);
    renderDecisions(data.decisions || {});
    renderSaved(data.mode, data.saved || {});
    renderContainment(data.containment || {});
    renderTopAccounts(data.top_accounts || []);
    renderCanaries(data.canaries || []);
    renderGroups(data.groups || []);
  }

  function refresh() {
    fetch("/dashboard/data.json", { headers: authHeaders(), cache: "no-store" })
      .then(function (response) {
        if (response.status === 401) {
          setStatus("Enter the admin token to load dashboard data.");
          return null;
        }
        if (!response.ok) {
          setStatus("Dashboard data unavailable (" + response.status + ").");
          return null;
        }
        setStatus("");
        return response.json();
      })
      .then(function (data) { if (data) { render(data); } })
      .catch(function () { setStatus("Cannot reach the gateway."); });
  }

  byId("token-form").addEventListener("submit", function (event) {
    event.preventDefault();
    sessionStorage.setItem(TOKEN_KEY, byId("token").value.trim());
    byId("token").value = "";
    refresh();
  });

  byId("mode-toggle").addEventListener("click", function () {
    if (!lastData) { return; }
    var token = getToken();
    if (!token) {
      setStatus("The mode toggle needs the admin token.");
      return;
    }
    var target = lastData.mode === "enforce" ? "shadow" : "enforce";
    fetch("/admin/mode", {
      method: "POST",
      headers: {
        "Authorization": "Bearer " + token,
        "Content-Type": "application/json"
      },
      body: JSON.stringify({ mode: target })
    }).then(function (response) {
      if (!response.ok) {
        setStatus("Mode change failed (" + response.status + ").");
        return;
      }
      setStatus("");
      refresh();
    }).catch(function () { setStatus("Cannot reach the gateway."); });
  });

  refresh();
  setInterval(refresh, 2000);
})();
</script>
</body>
</html>
"""


def page():
    return PAGE
