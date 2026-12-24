const API_BASE = location.origin;

let jobs = [];
let latestNodes = [];
let latestOthers = []; // servers that are no nodes of Slurm
let latestStorage = {};
let latestDisks = {};
let latestTargets = [];
let latestSummary = null;
let latestSystem = null;
let latestNodeError = "";
let latestIpmi = null;
let latestJobError = "";
let latestApprovals = [];
let approvalTrouble = "";
let refreshTimer = null;
let currentUser = { username: "", role: "", permissions: [] };
// What this installation is: "monitor" only watches, "full" has jobs, files and Jupyter as well.
let installed = { mode: "full", collects: true, admins_only: false, ondemand_url: "", clusters: false };

const loginScreen = document.querySelector("#loginScreen");
const appShell = document.querySelector("#appShell");
const loginForm = document.querySelector("#loginForm");
const loginMessage = document.querySelector("#loginMessage");
const alertList = document.querySelector("#alerts");
const searchInput = document.querySelector("#searchInput");
const apiState = document.querySelector("#apiState");
const viewTitle = document.querySelector("#viewTitle");

const viewTitles = {
  overview: t("운영 개요"),
  clusters: t("클러스터"),
  resources: t("리소스 사용량"),
  graphs: t("그래프"),
  hardware: t("하드웨어"),
  jobs: t("작업"),
  files: t("파일"),
  nodes: t("클러스터 노드"),
  power: t("전력/온도"),
  logs: t("로그 관제"),
  report: t("리포트"),
  settings: t("관리/설정")
};

function showLogin(message = "") {
  loginScreen?.classList.remove("hidden");
  appShell?.classList.add("locked");
  if (loginMessage && message) loginMessage.textContent = message;
  hideLogs();
  if (refreshTimer) clearInterval(refreshTimer);
  refreshTimer = null;
  stopFollowing();
  setNaming(false);
}

function can(permission) {
  return currentUser.permissions.includes(permission);
}

function onlyWatches() {
  return installed.mode === "monitor";
}

function learnInstallation(auth) {
  installed = { mode: auth.mode, collects: auth.collects, admins_only: auth.admins_only, ondemand_url: auth.ondemand_url, clusters: Boolean(auth.clusters) };
  document.body.classList.toggle("monitor-mode", onlyWatches());
  document.body.classList.toggle("reads-prometheus", !installed.collects);
  document.body.classList.toggle("no-login", auth.auth_mode === "disabled");
  const link = document.querySelector("#loginOndemand");
  link.hidden = !onlyWatches() || !installed.ondemand_url;
  link.href = installed.ondemand_url;
}

// Jobs are submitted here, or there where the administrator says, or not at all.
function showSubmitButtons(submitsHere) {
  document.querySelector("#openSubmit").hidden = !submitsHere;
  const link = document.querySelector("#openOndemand");
  link.hidden = submitsHere || !installed.ondemand_url;
  link.href = installed.ondemand_url;
}

function showApp(auth) {
  const isNewUser = auth.username !== currentUser.username;
  learnInstallation(auth);
  currentUser = { username: auth.username || "", role: auth.role || "", permissions: auth.permissions || [] };
  loginScreen?.classList.add("hidden");
  appShell?.classList.remove("locked");
  setText("#userBadge", currentUser.username);
  document.querySelectorAll("[data-permission]").forEach((element) => {
    element.hidden = !can(element.dataset.permission);
  });
  showSubmitButtons(can("jobs.submit"));
  showClusterMenu(installed.clusters);
  // Settings that a person may see but not change.
  document.querySelectorAll("fieldset[data-manage]").forEach((fields) => { fields.disabled = !fields.dataset.manage.split(" ").some(can); });
  // Do not show one person's folder to the next one who logs in here.
  if (isNewUser) filesData = null;
  if (isNewUser) resetRacks();
  if (isNewUser) resetParts();
  if (isNewUser) resetCare();
  if (isNewUser) resetLogs();
  if (isNewUser) resetReport();
  if (isNewUser) resetClusters();
  if (isNewUser) selectJobTab(onlyWatches() ? "queue" : "mine");
  if (isNewUser) openView(startView());
  else if (inLogs()) openLogs(); // They were taken off the page when the session ended.
}

// Changing the language loads the page again. It opens where the reader was.
function startView() {
  const view = sessionStorage.getItem("openAgain");
  sessionStorage.removeItem("openAgain");
  if (view && document.querySelector(`.nav-item[data-view="${CSS.escape(view)}"]:not([hidden])`)) return view;
  return can("ops.view") || onlyWatches() ? "overview" : "jobs";
}

document.querySelectorAll(".language").forEach((button) => button.addEventListener("click", () => {
  if (currentUser.username) sessionStorage.setItem("openAgain", currentView);
  switchLanguage(button.dataset.language);
}));

async function startSession(auth) {
  showApp(auth);
  follow();
  await refreshData();
  if (refreshTimer) clearInterval(refreshTimer);
  refreshTimer = setInterval(refreshData, 15000);
}

function errorDetail(data, fallback = t("서버가 요청을 처리하지 못했습니다.")) {
  if (Array.isArray(data?.detail)) return t`입력한 값을 확인하세요: ${data.detail.map((item) => `${(item.loc || []).slice(-1)[0] || ""} (${item.msg || ""})`.trim()).join(", ")}`;
  return fromServer(data?.detail) || fallback;
}

// What the browser says about a failed request is always in English.
function connectionError(error) {
  if (error.name === "AbortError") return new Error(t("서버의 응답이 늦습니다."));
  if (error instanceof TypeError) return new Error(t("서버에 연결하지 못했습니다."));
  if (error instanceof SyntaxError) return new Error(t("서버가 보낸 답을 읽을 수 없습니다."));
  return error;
}

function setApiState(text, ok = true) {
  apiState.textContent = text;
  apiState.classList.toggle("offline", !ok);
}

// After an update the server has another page, and names it with every answer. One that stayed open does not understand
// the new answers: once its racks stayed empty. So it loads itself again, unless somebody is in the middle of something.
let leaving = false;

function isBusy() {
  const field = document.activeElement;
  const typing = field?.matches("textarea, input:not([type=checkbox], [type=radio])") && field.value && !loginForm.contains(field);
  // Whoever would lose something says so when the page is closed (beforeunload).
  return Boolean(typing || rackDraft || document.querySelector("dialog[open]") || !window.dispatchEvent(new Event("beforeunload", { cancelable: true })));
}

function loadAgain() {
  if (currentUser.username) sessionStorage.setItem("openAgain", currentView);
  window.location.reload();
}

function checkPage(response) {
  const own = document.documentElement.dataset.page; // Empty in a page that no server sent.
  if (!own || leaving) return;
  const there = response.headers.get("X-Aquila-Page");
  const notice = document.querySelector("#updateNotice");
  if (!there || there === own) {
    notice.hidden = true;
    return;
  }
  // It was loaded for this one already and is still the old one: something on the way keeps old files. Once is enough.
  const stuck = sessionStorage.getItem("pageLoadedFor") === there;
  if (stuck || isBusy()) {
    notice.querySelector("p").textContent = stuck
      ? t("D-aquila가 업데이트되었지만 브라우저가 예전 화면을 열었습니다. Ctrl+F5를 누르세요.")
      : t("D-aquila가 업데이트되었습니다. 하던 일을 마치면 새 화면이 열립니다.");
    notice.hidden = false;
    return;
  }
  sessionStorage.setItem("pageLoadedFor", there);
  leaving = true; // Not in loadAgain: after a click the browser may ask, and the answer can be to stay.
  loadAgain();
}

document.querySelector("#updateNotice button").addEventListener("click", loadAgain);

async function apiGet(path, timeoutMs = 5000) {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const response = await fetch(`${API_BASE}${path}`, { cache: "no-store", credentials: "same-origin", signal: controller.signal });
    checkPage(response);
    if (response.status === 401) {
      showLogin(t("세션이 만료되었습니다. 다시 로그인하세요."));
      throw new Error(t("로그인이 필요합니다."));
    }
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      throw new Error(errorDetail(data));
    }
    return await response.json();
  } catch (error) {
    throw connectionError(error);
  } finally {
    clearTimeout(timeout);
  }
}

async function apiPost(path, payload) {
  const response = await fetch(`${API_BASE}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    credentials: "same-origin",
    body: JSON.stringify(payload)
  }).catch((error) => { throw connectionError(error); });
  const data = await response.json().catch(() => ({}));
  if (response.status === 401) showLogin(t("로그인이 필요합니다."));
  if (!response.ok) throw new Error(errorDetail(data));
  return data;
}

async function checkAuth() {
  try {
    const auth = await apiGet("/api/auth/me");
    if (auth.authenticated) {
      await startSession(auth);
    } else {
      learnInstallation(auth);
      showLogin(auth.auth_mode !== "pam" ? t("로그인이 필요합니다.") : installed.admins_only ? t("관리자 계정으로 로그인하세요.") : t("운영 노드 OS 계정으로 로그인하세요."));
    }
  } catch (error) {
    showLogin(t("인증 상태를 확인할 수 없습니다."));
  }
}

async function loadOptional(path, fallback) {
  try {
    return await apiGet(path);
  } catch (error) {
    return { ...fallback, unavailable: true, error: error.message };
  }
}

async function loadWhere(there, path, fallback) {
  return there ? loadOptional(path, fallback) : { ...fallback, unavailable: true };
}

async function loadOps(path, fallback) {
  return loadWhere(can("ops.view"), path, fallback);
}

function nodeHealthType(node) {
  // A node that Slurm switched off to save power is resting, not broken.
  const state = String(node.state || "").toLowerCase().replace(/power(ed|ing)?_down/g, "");
  // Slurm before 21.08 marks a node that does not answer with a star.
  if (state.includes("down") || state.includes("not_responding") || state.endsWith("*")) return "down";
  if (state.includes("drain") || state.includes("fail")) return "warn";
  if (state.includes("alloc") || state.includes("mix") || state.includes("completing")) return "busy";
  return "idle";
}

function nodeFarmType(node) {
  if (node.kind) return node.kind === "storage" ? "storage" : "other";
  if (/^(login|head|master|mgmt)/i.test(node.name || "")) return "login";
  return Number(node.gpu_total || 0) > 0 || String(node.gres || "").includes("gpu") ? "gpu" : "cpu";
}

function renderNodeCards(nodes) {
  const list = document.querySelector("#nodeCardList");
  if (!nodes.length) {
    list.drawn = "";
    const some = allServers().length > 0;
    renderEmptyInline("#nodeCardList", some ? t("해당하는 노드가 없습니다") : t("노드 데이터 없음"), some ? t("위에서 다른 조건을 고르세요.") : t("Slurm이 연결되면 노드가 표시됩니다."));
    return;
  }
  const bar = (name, note, percent, tone) => `
    <div class="node-bar"><span>${name}<em>${note}</em></span><i style="--part: ${Math.max(0, Math.min(100, percent))}%; --tone: ${tone}"></i></div>`;
  // These two change by the second. What they say is written by renderNodeUse, so that the cards stay.
  const usage = (name, node, key, tone) => (Number.isFinite(measured(node[key])) ? bar(name, "", 0, tone).replace('class="node-bar"', `class="node-bar" data-use="${key}"`) : "");
  const titles = { login: t("로그인·관리 노드"), cpu: t("CPU 노드"), gpu: t("GPU 노드"), storage: t("저장소 서버"), other: t("Slurm 밖의 서버") };
  // The fullest disks of a storage server. One can hold dozens of them.
  const disks = ({ storage }) => {
    const known = (storage?.disks || []).slice().sort((a, b) => (b.usage_percent ?? -1) - (a.usage_percent ?? -1));
    return known.slice(0, 3).map((disk) => (disk.usage_percent === undefined ? "" : bar(escapeHtml(disk.name), Charts.format(disk.usage_percent, "%"), disk.usage_percent, fullTone(disk.usage_percent, TONE.disk)))).join("")
      + (known.length > 3 ? `<small>${t`디스크 ${known.length - 3}개 더`}</small>` : "");
  };
  const footer = (node) => {
    const partitions = String(node.partitions || "").split(",").filter(Boolean);
    const labels = [...(node.storage?.roles || []), ...(node.storage?.version ? [`Lustre ${node.storage.version}`] : []), ...partitions.slice(0, 3), ...(partitions.length > 3 ? [`+${partitions.length - 3}`] : []), ...(node.kind === "self" ? [t("D-aquila가 설치된 서버")] : [])];
    return labels.map((label) => `<span>${escapeHtml(label)}</span>`).join("");
  };
  // A node of Slurm can hold a part of the storage as well.
  const reason = (node) => (node.kind ? "" : [isTroubled(node) && node.reason, node.storage && isTroubled({ kind: "storage", ...node.storage }) && t`저장소: ${STORAGE_STATES[node.storage.state][1]}`].filter(Boolean).join(", "));
  const cards = Object.keys(titles).map((type) => {
    const group = sortedNodes(nodes).filter((node) => nodeFarmType(node) === type);
    if (!group.length) return "";
    const gpus = sumOf(group, "gpu_total");
    return `
      <section class="node-group">
        <h3>${titles[type]} <span>${group[0].kind ? t`${group.length}대` : t`${group.length}대 · CPU ${sumOf(group, "cpu_alloc")}/${sumOf(group, "cpu_total")}${gpus ? ` · GPU ${sumOf(group, "gpu_alloc")}/${gpus}` : ""}`}</span></h3>
        <div class="node-cards">
          ${group.map((node) => `
              <article class="node-card ${conditionOf(node)}" data-node="${escapeHtml(node.name)}">
                <header><strong title="${escapeHtml(node.name)}">${escapeHtml(shownName(node.name))}${shownName(node.name) === node.name ? "" : `<small>${escapeHtml(node.name)}</small>`}</strong><b title="${node.kind ? "" : t("Slurm이 알려 준 상태입니다.")}">${escapeHtml(stateText(node))}</b></header>
                ${uptimeText(node) ? `<small class="node-up ${node.on === false && conditionOf(node) === "down" ? "off" : node.on ? "on" : ""}" data-up></small>` : ""}
                ${node.kind ? "" : bar(t("CPU 할당"), `${node.cpu_alloc || 0} / ${node.cpu_total || 0}`, nodeUsagePercent(node.cpu_alloc, node.cpu_total), TONE.cpu)}
                ${usage(t("CPU 사용률"), node, "cpu_usage_percent", TONE.receive)}
                ${usage(t("메모리"), node, "memory_usage_percent", TONE.memory)}
                ${Number(node.gpu_total || 0) ? bar(t("GPU 할당"), `${node.gpu_alloc || 0} / ${node.gpu_total}`, nodeUsagePercent(node.gpu_alloc, node.gpu_total), TONE.gpu) : ""}
                ${disks(node)}
                ${reason(node) ? `<p>${escapeHtml(reason(node))}</p>` : ""}
                ${node.kind === "storage" && node.state === "rest" ? `<small>${t("아무도 쓰지 않아 연결을 풀어 두었습니다. 누가 쓰면 저절로 다시 연결됩니다.")}</small>` : ""}
                <footer>${footer(node)}</footer>
              </article>`).join("")}
        </div>
      </section>`;
  }).join("");
  // New cards for the same numbers would end the light around the one that somebody looks for.
  if (list.drawn === cards) return;
  list.innerHTML = cards;
  list.drawn = cards;
}

// How busy the servers on the cards are now.
function renderNodeUse(nodes) {
  const cards = new Map([...document.querySelectorAll("#nodeCardList [data-node]")].map((card) => [card.dataset.node, card]));
  nodes.forEach((node) => Charts.write(cards.get(node.name)?.querySelector("[data-up]") || document.createElement("i"), uptimeText(node) || ""));
  nodes.forEach((node) => cards.get(node.name)?.querySelectorAll("[data-use]").forEach((bar) => {
    const value = measured(node[bar.dataset.use]);
    if (!Number.isFinite(value)) return;
    Charts.write(bar.querySelector("em"), Charts.format(value, "%"));
    bar.querySelector("i").style.setProperty("--part", `${Math.min(Math.max(value, 0), 100).toFixed(1)}%`);
  }));
}

// What needs attention now, most important first.
function renderAlerts() {
  const events = [
    ...latestNodes.filter((node) => nodeHealthType(node) === "down").map((node) => (downInSlurmOnly(node)
      ? { level: "bad", title: t`${shownName(node.name)} Slurm에서만 꺼짐`, detail: t`서버는 켜져 있습니다. ${node.reason || node.state}` }
      : { level: "bad", title: t`${shownName(node.name)} 꺼짐`, detail: node.reason || node.state })),
    ...latestNodes.filter((node) => nodeHealthType(node) === "warn").map((node) => ({ level: "warn", title: `${shownName(node.name)} ${node.state}`, detail: node.reason || t("Slurm 상태를 확인하세요") })),
    ...storageTroubles(),
    ...silentTargets().map((target) => ({
      level: "warn",
      title: t`${target.job || "prometheus"} 수집 대상이 응답하지 않음`,
      detail: `${target.instance || target.scrapeUrl || "-"} ${String(target.lastError || "").replace(/^.*(dial tcp|lookup) /, "$1 ")}`.trim(),
      raw: `${target.instance || ""} ${target.lastError || ""}`.trim()
    }))
  ];
  const missing = serversToEquip();
  if (missing.length) events.push({ level: "info", title: t`측정 프로그램이 아직 없는 서버 ${missing.length}대`, detail: t`${manyNames(missing)}. 관리/설정의 '연결'에 설치하는 방법이 있습니다.` });
  const now = currentNumbers();
  [[t("디스크"), now.disk], [t("메모리"), now.memory]].forEach(([name, value]) => {
    if (value >= 80) events.push({ level: value >= 90 ? "bad" : "warn", title: t`${name} 사용률 ${Math.round(value)}%`, detail: t("공간을 비우거나 늘려야 할 수 있습니다.") });
  });
  if (now.pending) events.push({ level: "info", title: t`작업 ${now.pending}개가 기다리는 중`, detail: t("자원이 비면 순서대로 시작합니다.") });
  if (!latestNodes.length && !jobs.length && latestSystem?.edition !== "windows") events.push({ level: "info", title: t("Slurm이 연결되지 않음"), detail: latestOthers.length > 1 ? t("작업과 노드 할당은 보이지 않습니다.") : t("이 서버의 상태만 표시합니다.") });
  if (!events.length) events.push({ level: "ok", title: t("확인할 것 없음"), detail: t("노드와 저장 공간이 모두 정상입니다.") });
  const order = { bad: 0, warn: 1, info: 2, ok: 3 };
  events.sort((a, b) => order[a.level] - order[b.level]);
  alertList.innerHTML = eventRows(events.slice(0, 6)) + (events.length > 6 ? `<p class="more-events">${t`외 ${events.length - 6}건`}</p>` : "");
}

function nodeUsagePercent(alloc, total) {
  const value = Number(total) ? (Number(alloc || 0) / Number(total)) * 100 : 0;
  return Math.max(0, Math.min(100, Math.round(value)));
}

function statusLabel(status) {
  const normalized = String(status || "").toLowerCase();
  const cls = normalized.includes("run") || normalized === "r" ? "running" : normalized.includes("pend") || normalized === "pd" ? "pending" : normalized.includes("fail") ? "failed" : "completed";
  return `<span class="status-pill ${cls}">${String(status || "UNKNOWN").toUpperCase()}</span>`;
}

function jobStatusType(status) {
  const normalized = String(status || "").toLowerCase();
  if (normalized.includes("run") || normalized === "r") return "running";
  if (normalized.includes("pend") || normalized === "pd") return "pending";
  if (normalized.includes("fail") || normalized === "f" || normalized.includes("cancel")) return "failed";
  if (normalized.includes("complet") || normalized === "cd") return "completed";
  return "other";
}

function renderEmptyInline(selector, title, detail) {
  const element = document.querySelector(selector);
  if (!element) return;
  element.innerHTML = `
    <div class="empty-inline">
      <strong>${escapeHtml(title)}</strong>
      <span>${escapeHtml(detail)}</span>
    </div>
  `;
}

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function setText(selector, value) {
  const element = document.querySelector(selector);
  if (element) element.textContent = value;
}

function formatBytes(bytes) {
  const value = Number(bytes || 0);
  const units = ["B", "KB", "MB", "GB", "TB", "PB"];
  let scaled = value;
  let unit = 0;
  while (scaled >= 1024 && unit < units.length - 1) {
    scaled /= 1024;
    unit += 1;
  }
  return `${scaled >= 10 ? Math.round(scaled) : scaled.toFixed(1)} ${units[unit]}`;
}

function formatClock(value) {
  if (!value) return "-";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "-";
  return date.toLocaleTimeString(LOCALE, { hour: "2-digit", minute: "2-digit" });
}

function formatDateShort(value) {
  const date = new Date(value || NaN);
  return Number.isNaN(date.getTime()) ? "-" : date.toLocaleString(LOCALE, { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" });
}

function formatOs(osInfo) {
  if (!osInfo) return "-";
  const distro = osInfo.pretty_name || [osInfo.name, osInfo.version_id || osInfo.version].filter(Boolean).join(" ");
  const codename = osInfo.version_codename ? ` (${osInfo.version_codename})` : "";
  const kernel = osInfo.kernel_release ? `kernel ${osInfo.kernel_release}` : "";
  if (distro && kernel) return `${distro}${codename} · ${kernel}`;
  return distro || [osInfo.system, osInfo.kernel_release].filter(Boolean).join(" ") || "-";
}

function sensorRow(item, unit = "") {
  const value = Number(item?.value);
  const display = Number.isFinite(value) ? `${Math.round(value * 10) / 10}${unit}` : "N/A";
  return `
    <div class="sensor-row">
      <div>
        <strong>${escapeHtml(item?.name || "-")}</strong>
        <span>${escapeHtml(item?.instance || item?.type || "-")}</span>
      </div>
      <b>${escapeHtml(display)}</b>
    </div>
  `;
}

function renderIpmiDetails(data = {}) {
  const summary = data.summary || {};
  setText("#ipmiDetailBadge", summary.targets ? t`${summary.targets}개 중 ${summary.up || 0}개 응답` : t("IPMI 없음"));
  const summaryTarget = document.querySelector("#ipmiSummary");
  if (summaryTarget) {
    summaryTarget.innerHTML = `
      <div><span>${t("수집 대상")}</span><strong>${summary.targets ?? 0}</strong></div>
      <div><span>${t("흡기 최고")}</span><strong>${summary.inlet_max == null ? "N/A" : `${Math.round(summary.inlet_max)}°C`}</strong></div>
      <div><span>${t("전력 합계")}</span><strong>${summary.power_sum ? `${Math.round(summary.power_sum)} W` : "N/A"}</strong></div>
    `;
  }
  const inlet = data.inlet_temperatures || [];
  const power = data.power_readings || [];
  const inletTarget = document.querySelector("#ipmiInletList");
  const powerTarget = document.querySelector("#ipmiPowerList");
  if (inletTarget) {
    inletTarget.innerHTML = inlet.length
      ? inlet.slice(0, 12).map((item) => sensorRow(item, "°C")).join("")
      : `<div class="empty-inline"><strong>${t("흡기 온도 없음")}</strong><span>${t("IPMI exporter의 inlet/intake/ambient 센서가 감지되면 표시됩니다.")}</span></div>`;
  }
  if (powerTarget) {
    powerTarget.innerHTML = power.length
      ? power.slice(0, 12).map((item) => sensorRow(item, " W")).join("")
      : `<div class="empty-inline"><strong>${t("전력 센서 없음")}</strong><span>${t("IPMI power/watt 센서가 감지되면 표시됩니다.")}</span></div>`;
  }
}

let arrived = 0;

async function refreshData() {
  let drawn = false;
  const history = fetchGraphs().then((fresh) => (fresh && drawn ? drawInPieces() : null));
  const [summary, system, nodeData, jobData, targetData, ipmiData, policyData, approvalData, partsData] = await Promise.all([
    loadOptional("/api/summary", {}),
    loadOptional("/api/system", {}),
    loadOptional("/api/nodes", { nodes: [] }),
    loadOptional("/api/jobs", { jobs: [] }),
    loadOps("/api/targets", { targets: [] }),
    loadOps("/api/ipmi", { targets: [], sensors: [], inlet_temperatures: [], power_readings: [], servers: [], boards: {}, summary: {} }),
    loadWhere(!onlyWatches(), "/api/job-policy", { policy: {} }),
    loadWhere(!onlyWatches(), "/api/approvals", { approvals: [] }),
    loadOps("/api/parts?short=true", {})
  ]);

  latestSummary = summary.unavailable ? null : summary;
  latestSystem = system.unavailable ? null : system;
  const isWindowsEdition = latestSystem?.edition === "windows" || latestSummary?.edition === "windows";
  document.body.classList.toggle("windows-edition", isWindowsEdition);
  const sentElsewhere = installed.ondemand_url && policyData.policy?.enabled === false;
  showSubmitButtons(!isWindowsEdition && can("jobs.submit") && !sentElsewhere);
  document.querySelector('[data-view="files"]').hidden = isWindowsEdition || !can("jobs.submit");
  document.querySelectorAll(".brand small").forEach((item) => {
    item.textContent = isWindowsEdition ? "DASAN DATA Windows Server" : "DASAN DATA HPC";
  });
  latestIpmi = ipmiData;
  latestNodes = nodeData.nodes || [];
  latestOthers = nodeData.others || [];
  latestStorage = nodeData.storage || {};
  latestDisks = nodeData.disks || {};
  latestParts = partsData;
  latestNodeError = nodeData.error || "";
  learnNames(nodeData.labels);
  latestTargets = targetData.targets || [];
  latestJobError = jobData.unavailable ? (jobData.error || t("Slurm이 응답하지 않습니다.")) : "";
  jobs = jobData.jobs || [];
  latestApprovals = approvalData.approvals || [];
  approvalTrouble = approvalData.error || "";
  showNow();
  fetchStorageHistory();
  const turn = ++arrived;

  const connected = !summary.unavailable || !system.unavailable || !nodeData.unavailable || !jobData.unavailable || !targetData.unavailable || !ipmiData.unavailable;
  setApiState(connected ? t("실시간 연결") : t("연결 끊김"), connected);
  // What answers right now. Whether Prometheus does is only known to people who may see its page.
  const answering = isWindowsEdition ? { Windows: connected } : { System: !system.unavailable, Slurm: !nodeData.unavailable && !nodeData.error, Prometheus: can("ops.view") && !targetData.unavailable };
  setText("#apiSources", Object.keys(answering).filter((name) => answering[name]).join(" / "));

  // One piece after the other, so that the live picture does not stop every 15 seconds. The history is there by now in
  // most cases. When it takes longer the screen is drawn without it first.
  await Promise.race([history, new Promise((done) => setTimeout(done, 500))]);
  drawn = true;
  await drawInPieces();
  if (inRacks() && !inParts()) loadRacks();
  if (inParts()) loadParts();
  if (currentView === "settings") loadCare();
  if (inLogs()) loadLogs();
  if (inClusters()) loadClusters();
  const pieces = [
    () => BIG_LISTS[currentView]?.(),
    renderAlerts,
    () => renderIpmiDetails(latestIpmi),
    renderMyApprovals
  ];
  for (const piece of pieces) {
    await breath();
    if (turn !== arrived) return;
    piece();
  }
}

// Long lists are only written for the screen that shows them.
const BIG_LISTS = {
  jobs: () => renderJobs(searchInput.value)
};

function switchView(view) {
  if (view !== "logs") leaveLogs();
  document.querySelectorAll(".view").forEach((panel) => {
    panel.classList.toggle("active", panel.dataset.viewPanel === view);
  });
  viewTitle.textContent = viewTitles[view] || "D-aquila";
  window.scrollTo(0, 0);
  if (view === "hardware") openHardware();
  if (view === "files") openFilesView();
  openDashboard(view);
  if (view === "settings") showCareList();
  if (view === "logs") openLogs();
  if (view === "report") openReport();
  showReportPages(view === "report");
  if (view === "clusters") openClusters();
  // There is nothing to list before the first answers.
  if (arrived) BIG_LISTS[view]?.();
}

function openView(view) {
  document.querySelectorAll(".nav-item").forEach((item) => {
    const chosen = item.dataset.view === view;
    item.classList.toggle("active", chosen);
    if (!chosen) return;
    // On a phone the menu is one row that scrolls sideways: bring the chosen item to its middle.
    const row = item.parentElement;
    row.scrollLeft += item.getBoundingClientRect().left - row.getBoundingClientRect().left - (row.clientWidth - item.offsetWidth) / 2;
  });
  switchView(view);
}

document.querySelectorAll(".nav-item").forEach((button) => {
  button.addEventListener("click", () => openView(button.dataset.view));
});

document.querySelectorAll("[data-to-view]").forEach((button) => {
  button.addEventListener("click", () => openView(button.dataset.toView));
});

searchInput.addEventListener("input", () => {
  if (currentView === "jobs") renderJobs(searchInput.value);
});

loginForm?.addEventListener("submit", async (event) => {
  event.preventDefault();
  const data = new FormData(loginForm);
  loginMessage.textContent = t("로그인 확인 중입니다.");
  try {
    await apiPost("/api/auth/login", {
      username: data.get("username"),
      password: data.get("password")
    });
    loginForm.reset();
    await startSession(await apiGet("/api/auth/me"));
  } catch (error) {
    loginMessage.textContent = t`로그인 실패: ${error.message}`;
  }
});

document.querySelector("#logoutButton")?.addEventListener("click", async () => {
  try {
    await apiPost("/api/auth/logout", {});
  } finally {
    showLogin(t("로그아웃되었습니다."));
    resetLogs();
  }
});

checkAuth();
