const API_BASE = location.origin;

let jobs = [];
let latestNodes = [];
let latestTargets = [];
let latestSummary = null;
let latestSystem = null;
let latestDiscovery = null;
let latestLogs = null;
let latestIpmi = null;
let latestAudit = null;
let latestJobError = "";
let latestJobPolicy = null;
let latestPrometheusConfig = null;
let latestAccessModel = null;
let latestTemplates = [];
let latestApprovals = [];
let latestAlertChannels = null;
let latestAdminConsole = null;
let refreshTimer = null;
let stopSky = null;
let currentUser = { username: "", role: "", permissions: [] };
// What this installation is: "monitor" only watches, "full" has jobs, files and Jupyter as well.
let installed = { mode: "full", collects: true, admins_only: false, ondemand_url: "" };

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
  resources: t("리소스 사용량"),
  graphs: t("그래프"),
  hardware: t("하드웨어 랙"),
  jobs: t("작업"),
  files: t("파일"),
  nodes: t("클러스터 노드"),
  power: t("전력/온도"),
  logs: t("로그 관제"),
  settings: t("설정 / 연결 진단")
};

function showLogin(message = "") {
  loginScreen?.classList.remove("hidden");
  stopSky ||= Charts.sky(document.querySelector("#loginSky"));
  appShell?.classList.add("locked");
  if (loginMessage && message) loginMessage.textContent = message;
  if (refreshTimer) clearInterval(refreshTimer);
  refreshTimer = null;
}

function can(permission) {
  return currentUser.permissions.includes(permission);
}

function onlyWatches() {
  return installed.mode === "monitor";
}

function learnInstallation(auth) {
  installed = { mode: auth.mode, collects: auth.collects, admins_only: auth.admins_only, ondemand_url: auth.ondemand_url };
  document.body.classList.toggle("monitor-mode", onlyWatches());
  document.body.classList.toggle("reads-prometheus", !installed.collects);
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
  stopSky?.();
  stopSky = null;
  Charts.spread();
  appShell?.classList.remove("locked");
  setText("#userBadge", currentUser.username);
  document.querySelectorAll("[data-permission]").forEach((element) => {
    element.hidden = !can(element.dataset.permission);
  });
  showSubmitButtons(can("jobs.submit"));
  // Settings that a person may see but not change.
  document.querySelectorAll("fieldset[data-manage]").forEach((fields) => { fields.disabled = !can(fields.dataset.manage); });
  // Do not show one person's folder to the next one who logs in here.
  if (isNewUser) filesData = null;
  if (isNewUser) resetRacks();
  if (isNewUser) document.querySelectorAll(SETTINGS_FORMS).forEach((form) => { form.reset(); delete form.dataset.changed; });
  if (isNewUser) selectJobTab(onlyWatches() ? "queue" : "mine");
  if (isNewUser) openView(startView());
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

async function apiGet(path, timeoutMs = 5000) {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const response = await fetch(`${API_BASE}${path}`, { cache: "no-store", credentials: "same-origin", signal: controller.signal });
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
  if (state.includes("down") || state.includes("not_responding")) return "down";
  if (state.includes("drain") || state.includes("fail")) return "warn";
  if (state.includes("alloc") || state.includes("mix") || state.includes("completing")) return "busy";
  return "idle";
}

function nodeFarmType(node) {
  if (/^(login|head|master|mgmt)/i.test(node.name || "")) return "login";
  return Number(node.gpu_total || 0) > 0 || String(node.gres || "").includes("gpu") ? "gpu" : "cpu";
}

function renderNodeCards(nodes) {
  const list = document.querySelector("#nodeCardList");
  if (!nodes.length) {
    renderEmptyInline("#nodeCardList", latestNodes.length ? t("해당하는 노드가 없습니다") : t("노드 데이터 없음"), latestNodes.length ? t("위에서 다른 조건을 고르세요.") : t("Slurm이 연결되면 노드가 표시됩니다."));
    return;
  }
  const bar = (name, note, percent, tone) => `
    <div class="node-bar"><span>${name}<em>${note}</em></span><i style="--part: ${Math.max(0, Math.min(100, percent))}%; --tone: ${tone}"></i></div>`;
  const titles = { login: t("로그인·관리 노드"), cpu: t("CPU 노드"), gpu: t("GPU 노드") };
  list.innerHTML = Object.keys(titles).map((type) => {
    const group = sortedNodes(nodes).filter((node) => nodeFarmType(node) === type);
    if (!group.length) return "";
    const gpus = sumOf(group, "gpu_total");
    return `
      <section class="node-group">
        <h3>${titles[type]} <span>${t`${group.length}대 · CPU ${sumOf(group, "cpu_alloc")}/${sumOf(group, "cpu_total")}${gpus ? ` · GPU ${sumOf(group, "gpu_alloc")}/${gpus}` : ""}`}</span></h3>
        <div class="node-cards">
          ${group.map((node) => {
            const health = nodeHealthType(node);
            const used = nodeUsagePercent(node.cpu_alloc, node.cpu_total);
            const load = measured(node.cpu_usage_percent);
            const memory = measured(node.memory_usage_percent);
            const partitions = String(node.partitions || "").split(",").filter(Boolean);
            return `
              <article class="node-card ${health}" data-node="${escapeHtml(node.name)}">
                <header><strong title="${escapeHtml(node.name)}">${escapeHtml(node.name)}</strong><b>${escapeHtml(node.state || "-")}</b></header>
                ${bar(t("CPU 할당"), `${node.cpu_alloc || 0} / ${node.cpu_total || 0}`, used, TONE.cpu)}
                ${Number.isFinite(load) ? bar(t("CPU 사용률"), `${Math.round(load)}%`, load, TONE.receive) : ""}
                ${Number.isFinite(memory) ? bar(t("메모리"), `${Math.round(memory)}%`, memory, TONE.memory) : ""}
                ${Number(node.gpu_total || 0) ? bar(t("GPU 할당"), `${node.gpu_alloc || 0} / ${node.gpu_total}`, nodeUsagePercent(node.gpu_alloc, node.gpu_total), TONE.gpu) : ""}
                ${["warn", "down"].includes(health) && node.reason ? `<p>${escapeHtml(node.reason)}</p>` : ""}
                <footer>${partitions.slice(0, 3).map((name) => `<span>${escapeHtml(name)}</span>`).join("")}${partitions.length > 3 ? `<span>+${partitions.length - 3}</span>` : ""}</footer>
              </article>`;
          }).join("")}
        </div>
      </section>`;
  }).join("");
}

// What needs attention now, most important first.
function renderAlerts() {
  const events = [
    ...latestNodes.filter((node) => nodeHealthType(node) === "down").map((node) => ({ level: "bad", title: t`${node.name} 꺼짐`, detail: node.reason || node.state })),
    ...latestNodes.filter((node) => nodeHealthType(node) === "warn").map((node) => ({ level: "warn", title: `${node.name} ${node.state}`, detail: node.reason || t("Slurm 상태를 확인하세요") })),
    ...latestTargets.filter((target) => target.health !== "up").map((target) => ({
      level: "warn",
      title: t`${target.job || "prometheus"} 수집 대상이 응답하지 않음`,
      detail: `${target.instance || target.scrapeUrl || "-"} ${String(target.lastError || "").replace(/^.*(dial tcp|lookup) /, "$1 ")}`.trim(),
      raw: `${target.instance || ""} ${target.lastError || ""}`.trim()
    }))
  ];
  const now = currentNumbers();
  [[t("디스크"), now.disk], [t("메모리"), now.memory]].forEach(([name, value]) => {
    if (value >= 80) events.push({ level: value >= 90 ? "bad" : "warn", title: t`${name} 사용률 ${Math.round(value)}%`, detail: t("공간을 비우거나 늘려야 할 수 있습니다.") });
  });
  if (now.pending) events.push({ level: "info", title: t`작업 ${now.pending}개가 기다리는 중`, detail: t("자원이 비면 순서대로 시작합니다.") });
  if (!latestNodes.length && !jobs.length && latestSystem?.edition !== "windows") events.push({ level: "info", title: t("Slurm이 연결되지 않음"), detail: t("이 서버의 상태만 표시합니다.") });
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

function logLevelLabel(level) {
  if (level === "error") return t("오류");
  if (level === "warn") return t("경고");
  return t("정보");
}

function logCategoryLabel(category) {
  const labels = {
    system: t("시스템"),
    security: t("보안"),
    hardware: t("하드웨어"),
    service: t("서비스")
  };
  return labels[category] || category || t("기타");
}

function formatLogTime(value) {
  if (!value) return "-";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString(LOCALE, {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit"
  });
}

function renderLogItem(log, compact = false) {
  const level = log.level || "info";
  const category = log.category || "system";
  const source = [log.source, log.unit].filter(Boolean).join(" / ") || "-";
  return `
    <div class="log-item ${level} ${category}">
      <span class="log-dot"></span>
      <div class="log-body">
        <div class="log-meta">
          <strong>${escapeHtml(logCategoryLabel(category))}</strong>
          <span>${escapeHtml(logLevelLabel(level))}</span>
          <time>${escapeHtml(formatLogTime(log.time))}</time>
        </div>
        <p>${escapeHtml(log.message || "-")}</p>
        ${compact ? "" : `<small>${escapeHtml(source)}</small>`}
      </div>
    </div>
  `;
}

function renderLogFocus(selector, logs, emptyText) {
  const target = document.querySelector(selector);
  if (!target) return;
  const visible = logs.slice(0, 5);
  target.innerHTML = visible.length
    ? visible.map((log) => renderLogItem(log, true)).join("")
    : `<div class="empty-inline"><strong>${t("표시할 로그 없음")}</strong><span>${escapeHtml(emptyText)}</span></div>`;
}

function renderLogSources(sources = []) {
  const target = document.querySelector("#logSourceList");
  if (!target) return;
  target.innerHTML = sources.length
    ? sources.map((source) => `
        <div class="log-source ${source.status}">
          <span></span>
          <div>
            <strong>${escapeHtml(source.name || "-")}</strong>
            <small>${escapeHtml(source.type || "-")} · ${escapeHtml(fromServer(source.detail) || source.status || "-")}</small>
          </div>
        </div>
      `).join("")
    : `<div class="empty-inline"><strong>${t("로그 소스 없음")}</strong><span>${t("journalctl 또는 /var/log 접근 권한을 확인하세요.")}</span></div>`;
}

function renderLogs() {
  const data = latestLogs || {};
  const summary = data.summary || {};
  const logs = data.logs || [];
  const categoryFilter = document.querySelector("#logCategoryFilter")?.value || "all";
  const levelFilter = document.querySelector("#logLevelFilter")?.value || "all";
  const visible = logs.filter((log) => {
    const categoryOk = categoryFilter === "all" || log.category === categoryFilter;
    const levelOk = levelFilter === "all" || log.level === levelFilter;
    return categoryOk && levelOk;
  });

  setText("#logTotalMetric", String(summary.total ?? logs.length ?? 0));
  setText("#logErrorMetric", String(summary.error ?? 0));
  setText("#logWarnMetric", String(summary.warn ?? 0));
  setText("#logSecurityMetric", String(summary.security ?? logs.filter((log) => log.category === "security").length));
  setText("#logHardwareMetric", String(summary.hardware ?? logs.filter((log) => log.category === "hardware").length));
  setText("#logSourceMetric", `${summary.sources_ok ?? 0}/${(summary.sources_ok ?? 0) + (summary.sources_limited ?? 0)}`);
  setText("#logSourceDetail", t`제한됨 ${summary.sources_limited ?? 0}개 · ${formatDateShort(data.generated_at)}`);
  setText("#logHostMetric", data.host || t("마스터 서버"));

  const timeline = document.querySelector("#logTimeline");
  if (timeline) {
    timeline.innerHTML = visible.length
      ? visible.slice(0, 160).map((log) => renderLogItem(log)).join("")
      : `<div class="empty-state"><strong>${t("조건에 맞는 로그 없음")}</strong><span>${t("필터를 바꾸거나 새로고침을 눌러 다시 확인하세요.")}</span></div>`;
  }

  renderLogFocus("#securityLogList", logs.filter((log) => log.category === "security"), t("SSH, sudo, PAM 이벤트가 감지되면 표시됩니다."));
  renderLogFocus("#hardwareLogList", logs.filter((log) => log.category === "hardware"), t("커널, 디스크, GPU, 센서 이벤트가 감지되면 표시됩니다."));
  renderLogSources(data.sources || []);
}

function okText(ok) {
  return ok ? "OK" : t("확인 필요");
}

function checkRow(level, title, detail) {
  return `
    <div class="check-row ${level}">
      <span></span>
      <div>
        <strong>${escapeHtml(title)}</strong>
        <small>${escapeHtml(detail)}</small>
      </div>
    </div>
  `;
}

function renderSettings(discovery) {
  const commands = discovery?.commands || {};
  const commandValues = Object.values(commands);
  const slurmClientOk = ["sinfo", "squeue", "scontrol"].every((name) => !!commands[name]);
  const slurmConfigOk = (discovery?.slurm_config_paths || []).length > 0;
  const mungeOk = (discovery?.munge_sockets || []).length > 0;
  const promReady = !!discovery?.prometheus?.ready;
  const auth = discovery?.auth || {};
  const pamOk = auth.mode !== "pam" || !!auth.pam_available || !!auth.shadow_fallback_available;
  const submitEnabled = !!discovery?.submit_enabled;
  const targetCounts = discovery?.prometheus?.targets_by_job || {};

  setText("#settingsSlurmMetric", slurmClientOk && slurmConfigOk ? "OK" : t("주의"));
  setText("#settingsSlurmDetail", t`명령 ${commandValues.filter(Boolean).length}/${commandValues.length} · 설정 ${(discovery?.slurm_config_paths || []).length}개`);
  setText("#settingsMungeMetric", okText(mungeOk));
  setText("#settingsMungeDetail", mungeOk ? t`소켓 ${discovery.munge_sockets.length}개` : t("소켓 없음"));
  setText("#settingsPromMetric", promReady ? "OK" : t("미연결"));
  setText("#settingsPromDetail", discovery?.prometheus?.url || t("Prometheus 주소 없음"));
  setText("#settingsAuthMetric", auth.mode === "disabled" ? t("사용 안 함") : okText(pamOk));
  setText("#settingsAuthDetail", `${auth.mode || "-"} · ${auth.pam_service || (auth.shadow_fallback_available ? "shadow" : "off")} · ${auth.session_seconds || "-"}s`);
  setText("#settingsSubmitMetric", submitEnabled ? t("사용") : t("사용 안 함"));

  const checks = [
    [slurmClientOk ? "ok" : "warn", t("Slurm 클라이언트"), slurmClientOk ? t("sinfo, squeue, scontrol 명령을 사용할 수 있습니다.") : t("필수 Slurm 명령 일부가 감지되지 않았습니다.")],
    [slurmConfigOk ? "ok" : "warn", t("Slurm 설정"), slurmConfigOk ? discovery.slurm_config_paths.join(", ") : t("서버에 /etc/slurm이나 /etc/slurm-llnl이 없습니다. Slurm 명령이 되면 괜찮습니다.")],
    [mungeOk ? "ok" : "warn", t("Munge 소켓"), mungeOk ? discovery.munge_sockets.join(", ") : t("서버에 Munge 소켓이 없습니다. munge 서비스가 켜져 있는지 확인하세요.")],
    [promReady ? "ok" : "warn", "Prometheus", promReady ? t`${discovery.prometheus.url} 응답 확인` : t`${discovery?.prometheus?.url || "Prometheus"} 연결 실패`],
    [pamOk ? "ok" : "warn", t("OS 계정 로그인"), auth.mode === "disabled" ? t("개발 모드: 인증이 비활성화되어 있습니다.") : auth.pam_available ? t`서버의 PAM 설정(${auth.pam_service})으로 확인합니다. 서버에 연결된 LDAP, AD 계정도 로그인할 수 있습니다.` : auth.shadow_fallback_available ? t("서버의 PAM을 쓸 수 없어 로컬 계정만 로그인할 수 있습니다. 서버에 python3가 있는지 확인하세요.") : t("서버의 PAM을 쓸 수 없습니다. 서버에 python3가 있는지, 컨테이너에 /host가 연결됐는지 확인하세요.")],
    onlyWatches() ? ["ok", t("관제 전용"), t("작업 제출, 파일, Jupyter 없이 설치되었습니다. 서버와 Slurm을 바꾸지 않습니다.")]
      : [submitEnabled ? "warn" : "ok", t("작업 제출", "feature"), submitEnabled ? t("작업 제출이 켜져 있습니다. 정책 제한을 확인하세요.") : t("작업 제출은 비활성화되어 있습니다.")]
  ];
  const checkList = document.querySelector("#connectionChecks");
  if (checkList) checkList.innerHTML = checks.map(([level, title, detail]) => checkRow(level, title, detail)).join("");

  const commandList = document.querySelector("#settingsCommands");
  if (commandList) {
    commandList.innerHTML = Object.entries(commands).map(([name, path]) => `
      <div class="config-row">
        <span>${escapeHtml(name)}</span>
        <strong>${escapeHtml(path || t("없음"))}</strong>
      </div>
    `).join("");
  }

  const targetList = document.querySelector("#settingsTargets");
  if (targetList) {
    const entries = Object.entries(targetCounts).sort((a, b) => b[1] - a[1]);
    targetList.innerHTML = entries.length
      ? entries.map(([job, count]) => `
          <div class="target-row">
            <strong>${escapeHtml(job)}</strong>
            <span>${t`${count}개`}</span>
          </div>
        `).join("")
      : `<div class="empty-inline"><strong>${t("수집 대상 없음")}</strong><span>${t("Prometheus 수집 대상이 감지되면 여기에 표시됩니다.")}</span></div>`;
  }

  const runtime = document.querySelector("#settingsRuntime");
  if (runtime) {
    const rows = [
      [t("설치 방식"), onlyWatches() ? t("관제 전용") : t("전체", "mode")],
      [t("들어올 수 있는 사람"), auth.mode === "disabled" ? t("닿을 수 있는 모두 (로그인 없음)") : installed.admins_only ? t("관리자만") : t("서버 계정이 있는 모두")],
      [t("인증 방식"), auth.mode || "-"],
      [t("PAM 사용"), auth.pam_available ? t("가능") : t("불가능")],
      [t("로그인 유지 시간"), auth.session_seconds ? t`${auth.session_seconds}초` : "-"],
      [t("디스크 기준 경로"), discovery?.runtime?.disk_path || "-"],
      [t("명령 제한 시간"), discovery?.runtime?.command_timeout ? t`${discovery.runtime.command_timeout}초` : "-"],
      [t("Prometheus 주소"), discovery?.prometheus?.url || "-"]
    ];
    runtime.innerHTML = rows.map(([key, value]) => `
      <div class="config-row">
        <span>${escapeHtml(key)}</span>
        <strong>${escapeHtml(value)}</strong>
      </div>
    `).join("");
  }

  const actions = [];
  if (!slurmClientOk) actions.push({ level: "warn", title: t("Slurm 클라이언트 확인"), detail: t("서버에 Slurm 명령이 설치됐는지 확인하세요. 클러스터와 버전이 맞아야 합니다.") });
  if (!slurmConfigOk) actions.push({ level: "warn", title: t("Slurm 설정 확인"), detail: t("서버에 /etc/slurm이나 /etc/slurm-llnl이 없습니다. Slurm 명령이 되면 괜찮습니다.") });
  if (!mungeOk) actions.push({ level: "warn", title: t("Munge 확인"), detail: t("서버에 Munge 소켓이 없습니다. munge 서비스가 켜져 있는지 확인하세요.") });
  if (!promReady) actions.push({ level: "warn", title: t("Prometheus 주소 확인"), detail: t("D_AQUILA_PROMETHEUS_URL 또는 localhost:9090 접근성을 확인하세요.") });
  if (!pamOk) actions.push({ level: "warn", title: t("PAM 인증 확인"), detail: t("서버의 PAM을 쓸 수 없습니다. 서버에 python3가 있는지, 컨테이너에 /host가 연결됐는지 확인하세요.") });
  if (submitEnabled) actions.push({ level: "busy", title: t("작업 제출 정책 확인"), detail: t("허용 파티션, 최대 CPU/GPU/메모리/시간 제한을 정하세요.") });
  if (!actions.length) actions.push({ level: "ok", title: t("주요 조치 없음"), detail: t("핵심 연결 진단이 안정적으로 보입니다.") });
  const actionList = document.querySelector("#settingsActions");
  if (actionList) {
    actionList.innerHTML = actions.map((event) => `
      <div class="event ${event.level}">
        <span></span>
        <div>
          <strong>${escapeHtml(event.title)}</strong>
          <small>${escapeHtml(event.detail)}</small>
        </div>
      </div>
    `).join("");
  }
}

function renderJobPolicy(policy = {}) {
  latestJobPolicy = policy;
  const enabled = !!policy.enabled;
  const allowed = Array.isArray(policy.allowed_partitions) ? policy.allowed_partitions : [];
  const setValue = (selector, value) => {
    const element = document.querySelector(selector);
    if (mayFill(element)) element.value = value ?? "";
  };
  const setChecked = (selector, value) => {
    const element = document.querySelector(selector);
    if (mayFill(element)) element.checked = !!value;
  };
  setChecked("#policyEnabled", enabled);
  setValue("#policyPartitions", allowed.join(","));
  setValue("#policyMaxCpu", policy.max_cpu ?? 64);
  setValue("#policyMaxGpu", policy.max_gpu ?? 8);
  setValue("#policyMaxMemory", policy.max_memory_gb ?? 256);
  setValue("#policyMaxTime", policy.max_time_hours ?? 24);
  setChecked("#policyCustomScript", policy.allow_custom_script !== false);
  setChecked("#policyAutoSubmitApproved", !!policy.auto_submit_approved);
  setText("#policyStatusBadge", enabled ? t("제출 허용") : t("제출 차단"));
}

function renderPrometheusWizard(config = {}) {
  latestPrometheusConfig = config;
  const setValue = (selector, value) => {
    const element = document.querySelector(selector);
    if (mayFill(element)) element.value = value ?? "";
  };
  setValue("#prometheusUrlInput", config.url || latestDiscovery?.prometheus?.url || "http://localhost:9090");
  setValue("#prometheusNodeTargets", (config.node_targets || []).join("\n"));
  setValue("#prometheusDcgmTargets", (config.dcgm_targets || []).join("\n"));
  setValue("#prometheusIpmiTargets", (config.ipmi_targets || []).join("\n"));
  setText("#promWizardStatus", latestDiscovery?.prometheus?.ready ? t("연결됨") : t("확인 필요"));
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

function renderAuditLogs(data = {}) {
  const target = document.querySelector("#auditLogList");
  if (!target) return;
  const rows = data.audit || [];
  target.innerHTML = rows.length
    ? rows.slice(0, 12).map((item) => `
        <div class="audit-row ${item.status === "ok" ? "ok" : "warn"}">
          <span></span>
          <div>
            <strong>${escapeHtml(item.action || "-")}</strong>
            <small>${escapeHtml(item.user || "system")} · ${escapeHtml(formatDateShort(item.time))}</small>
          </div>
        </div>
      `).join("")
    : `<div class="empty-inline"><strong>${t("감사 로그 없음")}</strong><span>${t("로그인, 제출, 취소, 정책 변경 시 기록됩니다.")}</span></div>`;
}

// The screens refresh every 15 seconds. What someone is typing into a settings form has to survive that.
const SETTINGS_FORMS = "#policyForm, #ondemandForm, #prometheusWizardForm, #accessModelForm, #facilityForm, #adminLifecycleForm, #alertChannelForm";

document.addEventListener("input", (event) => {
  const form = event.target.closest?.(SETTINGS_FORMS);
  if (form) form.dataset.changed = "yes";
});

function mayFill(element) {
  return !!element && document.activeElement !== element && !element.closest("form")?.dataset.changed;
}

function formSaved(selector) {
  delete document.querySelector(selector)?.dataset.changed;
}

function csvValue(selector) {
  return String(document.querySelector(selector)?.value || "").split(",").map((item) => item.trim()).filter(Boolean);
}

function setCsv(selector, items = []) {
  const element = document.querySelector(selector);
  if (mayFill(element)) element.value = (items || []).join(",");
}

function renderAccessModel(data = {}) {
  const model = data.access_model || {};
  latestAccessModel = model;
  setText("#currentRoleBadge", data.current_role ? t`현재 ${data.current_role}` : t("역할"));
  setCsv("#accessAdminUsers", model.admin_users);
  setCsv("#accessOperatorUsers", model.operator_users);
  setCsv("#accessViewerUsers", model.viewer_users);
  setCsv("#accessAdminGroups", model.admin_groups);
  setCsv("#accessOperatorGroups", model.operator_groups);
  setCsv("#accessViewerGroups", model.viewer_groups);
  const { users = [], groups = [] } = model.installed_admins || {};
  const names = [...users, ...groups.map((name) => t`${name} 그룹`)].join(", ");
  setText("#installedAdmins", names && t`설치할 때 정한 관리자: ${names}. 여기서 지울 수 없고, 바꾸려면 설치 폴더의 .env를 고친 뒤 install.sh를 다시 실행하세요.`);
  const permissions = document.querySelector("#accessPermissions");
  if (mayFill(permissions)) {
    permissions.value = JSON.stringify(model.permissions || {}, null, 2);
  }
}

function renderTemplates(data = {}) {
  latestTemplates = data.templates || [];
  const target = document.querySelector("#templateList");
  if (!target) return;
  target.innerHTML = latestTemplates.length
    ? latestTemplates.map((item) => `
        <div class="ops-row">
          <div>
            <strong>${escapeHtml(ownName(item.name))}</strong>
            <small>${escapeHtml(item.partition)} · CPU ${escapeHtml(item.cpu)} · GPU ${escapeHtml(item.gpu)} · ${escapeHtml(item.time)}</small>
          </div>
          <button class="ghost-action request-template" type="button" data-template-id="${escapeHtml(item.id)}">${t("승인 요청")}</button>
        </div>
      `).join("")
    : `<div class="empty-inline"><strong>${t("템플릿 없음")}</strong><span>${t("반복 작업 템플릿을 저장하면 표시됩니다.")}</span></div>`;
}

const APPROVAL_LABELS = { pending: t("대기"), approved: t("승인됨"), rejected: t("반려됨"), submitted: t("제출됨") };

function renderApprovals(data = {}) {
  latestApprovals = data.approvals || [];
  const target = document.querySelector("#approvalList");
  if (!target) return;
  const pending = latestApprovals.slice(0, 10);
  target.innerHTML = pending.length
    ? pending.map((item) => `
        <div class="ops-row ${item.status}">
          <div>
            <strong>${escapeHtml(ownName(item.template_name) || item.template_id)}</strong>
            <small>${escapeHtml(item.requester || "-")} · ${escapeHtml(APPROVAL_LABELS[item.status] || item.status)} · ${escapeHtml(formatDateShort(item.created_at))}${item.job_id ? t` · 작업 ${escapeHtml(item.job_id)}` : ""}</small>
            ${approvalRequestSummary(item)}
          </div>
          ${item.status === "pending" && can("approvals.decide") ? `
            <button class="ghost-action approval-decision" type="button" data-approval-id="${escapeHtml(item.id)}" data-action="reject">${t("반려")}</button>
            <button class="primary-action approval-decision" type="button" data-approval-id="${escapeHtml(item.id)}" data-action="approve">${t("승인")}</button>
          ` : ""}
        </div>
      `).join("")
    : `<div class="empty-inline"><strong>${t("승인 요청 없음")}</strong><span>${t("템플릿 승인 요청이 들어오면 표시됩니다.")}</span></div>`;
}

function approvalRequestSummary(item) {
  const request = item.parameters || {};
  if (!request.partition) return "";
  const size = `${request.partition} · CPU ${request.cpu} · GPU ${request.gpu} · ${request.memory} · ${request.time}${request.nodes > 1 ? t` · 노드 ${request.nodes}` : ""}${request.array ? t` · 배열 ${request.array}` : ""}`;
  return `<details class="approval-request"><summary>${escapeHtml(size)}</summary><pre>${escapeHtml(request.script || "")}</pre></details>`;
}

function renderFacilityLayout(data = {}) {
  const layout = data.facility_layout || {};
  const roomsInput = document.querySelector("#facilityRooms");
  const racksInput = document.querySelector("#facilityRacks");
  const devicesInput = document.querySelector("#facilityDevices");
  const pduInput = document.querySelector("#facilityPdu");
  if (mayFill(roomsInput)) roomsInput.value = JSON.stringify(layout.rooms || [], null, 2);
  if (mayFill(racksInput)) racksInput.value = JSON.stringify(layout.racks || [], null, 2);
  if (mayFill(devicesInput)) devicesInput.value = JSON.stringify(layout.devices || [], null, 2);
  if (mayFill(pduInput)) pduInput.value = JSON.stringify(layout.pdu || {}, null, 2);
  const target = document.querySelector("#facilitySummary");
  if (target) {
    target.innerHTML = `
      <div class="ops-row">
        <div><strong>${t`전산실 ${(layout.rooms || []).length}곳`}</strong><small>${t`랙 ${(layout.racks || []).length}개, 장비 ${(layout.devices || []).length}대를 등록했습니다`}</small></div>
      </div>
    `;
  }
}

function renderChoices(selector, names, labels, chosen) {
  const box = document.querySelector(selector);
  if (!box || !mayFill(box)) return;
  box.innerHTML = names.map((name) => `<label class="toggle-row"><input type="checkbox" value="${escapeHtml(name)}" ${chosen.includes(name) ? "checked" : ""} /> ${escapeHtml(fromServer(labels[name]))}</label>`).join("");
}

function resultRow(tone, title, detail) {
  return `<div class="check-row ${tone}"><span></span><div><strong>${escapeHtml(title)}</strong><small>${escapeHtml(detail)}</small></div></div>`;
}

const CHANNEL_NAMES = { mail: t("이메일"), webhook: "Webhook", slack: "Slack", teams: "Teams" };

function renderAlertChannels(data = {}) {
  const channels = data.alert_channels || {};
  const events = data.events || {};
  latestAlertChannels = channels;
  const fill = (selector, value) => {
    const element = document.querySelector(selector);
    if (!mayFill(element)) return;
    if (element.type === "checkbox") element.checked = value;
    else element.value = value;
  };
  fill("#alertWebhookUrl", channels.webhook_url || "");
  fill("#alertSlackWebhookUrl", channels.slack_webhook_url || "");
  fill("#alertTeamsWebhookUrl", channels.teams_webhook_url || "");
  fill("#alertSmtpHost", channels.smtp_host || "");
  fill("#alertSmtpPort", channels.smtp_port || 587);
  fill("#alertSmtpUsername", channels.smtp_username || "");
  fill("#alertSmtpPassword", "");
  fill("#alertSmtpFrom", channels.smtp_from || "");
  fill("#alertSmtpTls", channels.smtp_tls !== false);
  fill("#alertSmtpVerify", channels.smtp_verify !== false);
  fill("#alertEmails", (channels.email_recipients || []).join(", "));
  fill("#alertLanguage", channels.language || "ko");
  document.querySelector("#alertSmtpPassword").placeholder = channels.smtp_password_set ? t("저장되어 있음. 바꿀 때만 입력") : "";
  const problems = data.problem_events || [];
  const chosen = channels.enabled_events || [];
  renderChoices("#alertProblems", problems, events, chosen);
  renderChoices("#alertEvents", Object.keys(events).filter((name) => !problems.includes(name)), events, chosen);
  const status = data.status || { problems: [], last: {} };
  const rows = status.problems.map((item) => resultRow("bad", fromServer(item.title), t`${formatWhen(item.since * 1000)}부터. ${fromServer(item.detail)}`));
  Object.entries(status.last).forEach(([name, item]) => {
    rows.push(resultRow(item.ok ? "ok" : "bad", `${CHANNEL_NAMES[name] || name} ${item.ok ? t("보냄") : t("보내지 못함")}`, `${formatWhen(item.time * 1000)}${item.detail ? `. ${fromServer(item.detail)}` : ""}`));
  });
  document.querySelector("#alertStatus").innerHTML = rows.length ? `<h3>${t("지금 상태")}</h3>${rows.join("")}` : "";
}

function alertPayload() {
  const value = (selector) => document.querySelector(selector).value.trim();
  const boxes = [...document.querySelectorAll("#alertProblems input, #alertEvents input")];
  const shown = boxes.map((box) => box.value);
  return {
    webhook_url: value("#alertWebhookUrl"),
    slack_webhook_url: value("#alertSlackWebhookUrl"),
    teams_webhook_url: value("#alertTeamsWebhookUrl"),
    smtp_host: value("#alertSmtpHost"),
    smtp_port: Number(value("#alertSmtpPort") || 587),
    smtp_username: value("#alertSmtpUsername"),
    smtp_password: document.querySelector("#alertSmtpPassword").value,
    smtp_from: value("#alertSmtpFrom"),
    smtp_tls: document.querySelector("#alertSmtpTls").checked,
    smtp_verify: document.querySelector("#alertSmtpVerify").checked,
    email_recipients: csvValue("#alertEmails"),
    language: value("#alertLanguage"),
    // Kinds that this screen does not list stay as they were.
    enabled_events: [...boxes.filter((box) => box.checked).map((box) => box.value), ...(latestAlertChannels.enabled_events || []).filter((name) => !shown.includes(name))]
  };
}

function setJsonInput(selector, value) {
  const element = document.querySelector(selector);
  if (mayFill(element)) element.value = JSON.stringify(value ?? {}, (_, item) => (typeof item === "string" ? ownName(item) : item), 2);
}

function adminStatusClass(status = "") {
  const lowered = String(status).toLowerCase();
  if (["ok", "healthy", "pass"].includes(lowered)) return "ok";
  if (["warn", "warning", "observe"].includes(lowered)) return "warn";
  if (["disabled"].includes(lowered)) return "muted";
  return "info";
}

function renderAdminRows(selector, rows = [], emptyText = t("표시할 데이터가 없습니다.")) {
  const target = document.querySelector(selector);
  if (!target) return;
  target.innerHTML = rows.length
    ? rows.map((row) => `
        <div class="admin-row ${adminStatusClass(row.status)}">
          <span class="admin-row-dot"></span>
          <div>
            <strong>${escapeHtml(row.title || row.name || row.id || "-")}</strong>
            <small>${escapeHtml(row.detail || row.description || row.source || "")}</small>
          </div>
          <b>${escapeHtml(row.value || row.desired || row.status || "")}</b>
        </div>
      `).join("")
    : `<div class="empty-inline"><strong>${escapeHtml(emptyText)}</strong><span>${t("관리 데이터가 연결되면 자동으로 표시됩니다.")}</span></div>`;
}

function renderAdminConsole(data = {}) {
  latestAdminConsole = data || {};
  const summary = data.summary || {};
  const lifecycle = data.lifecycle || {};
  const managed = Number(summary.managed_nodes || 0);
  const gpuNodes = Number(summary.gpu_nodes || 0);
  const risk = Number(summary.down_nodes || 0) + Number(summary.drained_nodes || 0);
  setText("#adminManagedNodes", managed ? `${managed}` : "-");
  setText("#adminManagedDetail", t`GPU 노드 ${gpuNodes}대 · IPMI ${summary.ipmi_targets_up || 0}대 응답`);
  setText("#adminNodeMetric", managed ? `${managed}` : "-");
  setText("#adminNodeDetail", t`GPU ${gpuNodes}대 · CPU와 로그인 ${Math.max(managed - gpuNodes, 0)}대`);
  setText("#adminRiskMetric", String(risk));
  setText("#adminRiskDetail", t`꺼짐 ${summary.down_nodes || 0} · 점검 ${summary.drained_nodes || 0}`);
  setText("#adminTargetMetric", String(summary.target_down || 0));
  setText("#adminWarrantyMetric", String(summary.warranty_expiring_90d || 0));
  setText("#adminIpmiMetric", String(summary.ipmi_targets_up || 0));

  renderAdminRows("#adminComplianceList", (data.compliance || []).map((item) => ({
    title: ownName(item.name) || item.id,
    detail: fromServer(item.detail),
    value: { ok: t("정상"), warn: t("주의"), observe: t("관찰"), disabled: t("사용 안 함") }[item.status] || item.status,
    status: item.status
  })), t("준수 규칙 없음"));

  renderAdminRows("#adminFirmwareList", (data.firmware || []).map((item) => ({
    title: item.name,
    detail: fromServer(item.source),
    value: item.desired || t("정하지 않음"),
    status: item.desired ? "ok" : "observe"
  })), t("펌웨어 기준 없음"));

  renderAdminRows("#adminWarrantyList", (data.warranty_inventory || []).map((item) => ({
    title: item.node || item.service_tag || item.asset || "asset",
    detail: [item.service_tag, item.vendor, item.model].filter(Boolean).join(" · "),
    value: item.expires || "-",
    status: item.expires ? "ok" : "observe"
  })), t("보증 정보 없음"));

  renderAdminRows("#adminPowerProfiles", (data.power_profiles || []).map((item) => ({
    title: ownName(item.name),
    detail: ownName(item.description),
    value: Number(item.cap_watts || 0) > 0 ? `${item.cap_watts} W` : t("제한 없음"),
    status: "info"
  })), t("전원 프로파일 없음"));

  renderAdminRows("#adminAutomationList", (data.automation_actions || []).map((item) => ({
    title: ownName(item.name),
    detail: item.trigger,
    value: item.action,
    status: "ok"
  })), t("자동화 액션 없음"));

  renderAdminRows("#adminSensorPreview", (data.sensor_preview || []).map((item) => ({
    title: item.name || item.sensor || item.instance || "sensor",
    detail: item.instance || item.job || "",
    value: item.value !== undefined ? String(item.value) : "",
    status: "info"
  })), t("센서 데이터 없음"));

  setJsonInput("#adminFirmwareBaseline", lifecycle.firmware_baseline || {});
  setJsonInput("#adminWarrantyInventory", lifecycle.warranty_inventory || []);
  setJsonInput("#adminPowerProfileInput", lifecycle.power_profiles || []);
  setJsonInput("#adminComplianceRules", lifecycle.compliance_rules || []);
  setJsonInput("#adminAutomationActions", lifecycle.automation_actions || []);
}

let arrived = 0;

async function refreshData() {
  let drawn = false;
  const history = fetchGraphs().then((fresh) => (fresh && drawn ? drawInPieces() : null));
  const [summary, system, nodeData, jobData, targetData, discoveryData, logData, ipmiData, auditData, policyData, promConfigData, accessData, templateData, approvalData, facilityData, alertData, adminData] = await Promise.all([
    loadOptional("/api/summary", {}),
    loadOptional("/api/system", {}),
    loadOptional("/api/nodes", { nodes: [] }),
    loadOptional("/api/jobs", { jobs: [] }),
    loadOps("/api/targets", { targets: [] }),
    loadOps("/api/discovery", {}),
    loadOps("/api/logs?limit=220", { logs: [], summary: {}, sources: [] }),
    loadOps("/api/ipmi", { targets: [], sensors: [], inlet_temperatures: [], power_readings: [], summary: {} }),
    loadOps("/api/audit?limit=120", { audit: [], summary: {} }),
    loadWhere(!onlyWatches(), "/api/job-policy", { policy: {} }),
    loadWhere(installed.collects && can("ops.view"), "/api/prometheus/config", { prometheus: {} }),
    loadOps("/api/access-model", { access_model: {}, current_role: "" }),
    loadWhere(!onlyWatches(), "/api/job-templates", { templates: [] }),
    loadWhere(!onlyWatches(), "/api/approvals", { approvals: [] }),
    loadOptional("/api/facility-layout", { facility_layout: {} }),
    loadOps("/api/alert-channels", { alert_channels: {} }),
    loadOps("/api/admin", { summary: {}, lifecycle: {}, firmware: [], compliance: [], automation_actions: [], power_profiles: [], warranty_inventory: [], sensor_preview: [] })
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
  latestDiscovery = discoveryData.unavailable ? null : discoveryData;
  latestLogs = logData.unavailable ? { logs: [], summary: {}, sources: [], error: logData.error } : logData;
  latestIpmi = ipmiData.unavailable ? { targets: [], sensors: [], inlet_temperatures: [], power_readings: [], summary: {} } : ipmiData;
  latestAudit = auditData.unavailable ? { audit: [], summary: {} } : auditData;
  latestNodes = nodeData.nodes || [];
  latestTargets = targetData.targets || [];
  latestJobError = jobData.unavailable ? (jobData.error || t("Slurm이 응답하지 않습니다.")) : "";
  jobs = jobData.jobs || [];
  const turn = ++arrived;

  const connected = !summary.unavailable || !system.unavailable || !nodeData.unavailable || !jobData.unavailable || !targetData.unavailable || !discoveryData.unavailable || !logData.unavailable || !ipmiData.unavailable;
  setApiState(connected ? t("실시간 연결") : t("연결 끊김"), connected);

  // One piece after the other, so that the live picture does not stop every 15 seconds. The history is there by now in
  // most cases. When it takes longer the screen is drawn without it first.
  await Promise.race([history, new Promise((done) => setTimeout(done, 500))]);
  drawn = true;
  await drawInPieces();
  if (inRacks()) loadRacks();
  const pieces = [
    () => BIG_LISTS[currentView]?.(),
    renderAlerts,
    () => renderSettings(latestDiscovery),
    fillOndemandForm,
    () => renderIpmiDetails(latestIpmi),
    () => {
      renderJobPolicy(policyData.policy || latestDiscovery?.job_policy || {});
      // Without an answer the lists would look empty, and saving them would remove all nodes.
      if (!promConfigData.unavailable) renderPrometheusWizard(promConfigData.prometheus);
      renderAccessModel(accessData);
      renderTemplates(templateData);
      renderApprovals(approvalData);
      renderMyApprovals();
    },
    () => renderFacilityLayout(facilityData),
    () => renderAlertChannels(alertData),
    () => renderAdminConsole(adminData)
  ];
  for (const piece of pieces) {
    await breath();
    if (turn !== arrived) return;
    piece();
  }
}

// Long lists are only written for the screen that shows them.
const BIG_LISTS = {
  jobs: () => renderJobs(searchInput.value),
  logs: () => {
    renderLogs();
    renderAuditLogs(latestAudit || {});
  }
};

function switchView(view) {
  document.querySelectorAll(".view").forEach((panel) => {
    panel.classList.toggle("active", panel.dataset.viewPanel === view);
  });
  viewTitle.textContent = view === "admin" ? t("관리자 콘솔") : viewTitles[view] || "D-aquila";
  document.querySelector(".main").scrollTop = 0;
  if (view === "hardware") loadRacks();
  if (view === "files") openFilesView();
  openDashboard(view);
  // There is nothing to list before the first answers.
  if (latestLogs) BIG_LISTS[view]?.();
}

document.querySelector("#policyForm")?.addEventListener("submit", async (event) => {
  event.preventDefault();
  const payload = {
    enabled: !!document.querySelector("#policyEnabled")?.checked,
    allowed_partitions: String(document.querySelector("#policyPartitions")?.value || "").split(",").map((item) => item.trim()).filter(Boolean),
    max_cpu: Number(document.querySelector("#policyMaxCpu")?.value || 64),
    max_gpu: Number(document.querySelector("#policyMaxGpu")?.value || 8),
    max_memory_gb: Number(document.querySelector("#policyMaxMemory")?.value || 256),
    max_time_hours: Number(document.querySelector("#policyMaxTime")?.value || 24),
    allow_custom_script: !!document.querySelector("#policyCustomScript")?.checked,
    auto_submit_approved: !!document.querySelector("#policyAutoSubmitApproved")?.checked
  };
  try {
    const data = await apiPost("/api/job-policy", payload);
    formSaved("#policyForm");
    renderJobPolicy(data.policy || payload);
    await refreshData();
  } catch (error) {
    alert(t`정책 저장 실패: ${error.message}`);
  }
});

function prometheusWizardPayload() {
  return {
    url: document.querySelector("#prometheusUrlInput")?.value || "http://localhost:9090",
    node_targets: String(document.querySelector("#prometheusNodeTargets")?.value || "").split(/\n|,/).map((item) => item.trim()).filter(Boolean),
    dcgm_targets: String(document.querySelector("#prometheusDcgmTargets")?.value || "").split(/\n|,/).map((item) => item.trim()).filter(Boolean),
    ipmi_targets: String(document.querySelector("#prometheusIpmiTargets")?.value || "").split(/\n|,/).map((item) => item.trim()).filter(Boolean)
  };
}

function showPrometheusWizardResult(result) {
  const target = document.querySelector("#prometheusWizardResult");
  if (!target) return;
  const ok = !!result?.test?.ok;
  target.innerHTML = `
    <div class="check-row ${ok ? "ok" : "warn"}">
      <span></span>
      <div>
        <strong>${ok ? t("Prometheus 연결 성공") : t("Prometheus 연결 확인 필요")}</strong>
        <small>${escapeHtml(result?.test?.detail || "-")}</small>
      </div>
    </div>
  `;
}

function fillOndemandForm() {
  const input = document.querySelector("#ondemandUrl");
  if (mayFill(input)) input.value = installed.ondemand_url;
}

document.querySelector("#ondemandForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const target = document.querySelector("#ondemandResult");
  try {
    const { ondemand_url: address } = await apiPost("/api/ondemand", { url: document.querySelector("#ondemandUrl").value });
    installed.ondemand_url = address;
    formSaved("#ondemandForm");
    fillOndemandForm();
    showSubmitButtons(!document.querySelector("#openSubmit").hidden);
    target.innerHTML = resultRow("ok", t("저장했습니다"), address ? t("위쪽의 '작업 제출' 버튼이 이 주소를 엽니다.") : t("위쪽의 '작업 제출' 버튼을 없앴습니다."));
  } catch (error) {
    target.innerHTML = resultRow("bad", t("저장하지 못했습니다"), error.message);
  }
});

document.querySelector("#testPrometheusWizard")?.addEventListener("click", async () => {
  try {
    const result = await apiPost("/api/prometheus/test", prometheusWizardPayload());
    showPrometheusWizardResult(result);
  } catch (error) {
    alert(t`Prometheus 테스트 실패: ${error.message}`);
  }
});

document.querySelector("#applyPrometheusWizard")?.addEventListener("click", async () => {
  try {
    const result = await apiPost("/api/prometheus/apply", {});
    showPrometheusWizardResult({ test: result.reload || {} });
    await refreshData();
  } catch (error) {
    alert(t`Prometheus 반영 실패: ${error.message}`);
  }
});

document.querySelector("#prometheusWizardForm")?.addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    const result = await apiPost("/api/prometheus/config", prometheusWizardPayload());
    formSaved("#prometheusWizardForm");
    showPrometheusWizardResult(result);
    await refreshData();
  } catch (error) {
    alert(t`Prometheus 설정 저장 실패: ${error.message}`);
  }
});

document.querySelector("#accessModelForm")?.addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    const payload = {
      admin_users: csvValue("#accessAdminUsers"),
      operator_users: csvValue("#accessOperatorUsers"),
      viewer_users: csvValue("#accessViewerUsers"),
      admin_groups: csvValue("#accessAdminGroups"),
      operator_groups: csvValue("#accessOperatorGroups"),
      viewer_groups: csvValue("#accessViewerGroups"),
      permissions: JSON.parse(document.querySelector("#accessPermissions")?.value || "{}")
    };
    const result = await apiPost("/api/access-model", payload);
    formSaved("#accessModelForm");
    renderAccessModel(result);
  } catch (error) {
    alert(t`권한 저장 실패: ${error.message}`);
  }
});

document.querySelector("#templateForm")?.addEventListener("submit", async (event) => {
  event.preventDefault();
  const payload = {
    name: document.querySelector("#templateName")?.value || "",
    partition: document.querySelector("#templatePartition")?.value || "",
    cpu: Number(document.querySelector("#templateCpu")?.value || 1),
    gpu: Number(document.querySelector("#templateGpu")?.value || 0),
    memory: document.querySelector("#templateMemory")?.value || "16G",
    time: document.querySelector("#templateTime")?.value || "01:00:00",
    script: document.querySelector("#templateScript")?.value || "#!/bin/bash\nhostname\n",
    requires_approval: !!document.querySelector("#templateRequiresApproval")?.checked
  };
  try {
    const result = await apiPost("/api/job-templates", payload);
    renderTemplates(result);
  } catch (error) {
    alert(t`템플릿 저장 실패: ${error.message}`);
  }
});

document.querySelector("#templateList")?.addEventListener("click", async (event) => {
  const button = event.target.closest(".request-template");
  if (!button) return;
  try {
    await apiPost("/api/approvals", { template_id: button.dataset.templateId, parameters: {} });
    await refreshData();
  } catch (error) {
    alert(t`승인 요청 실패: ${error.message}`);
  }
});

document.querySelector("#approvalList")?.addEventListener("click", async (event) => {
  const button = event.target.closest(".approval-decision");
  if (!button) return;
  try {
    await apiPost(`/api/approvals/${encodeURIComponent(button.dataset.approvalId)}/decision`, {
      action: button.dataset.action,
      comment: ""
    });
    await refreshData();
  } catch (error) {
    alert(t`승인 처리 실패: ${error.message}`);
  }
});

document.querySelector("#facilityForm")?.addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    const payload = {
      rooms: JSON.parse(document.querySelector("#facilityRooms")?.value || "[]"),
      racks: JSON.parse(document.querySelector("#facilityRacks")?.value || "[]"),
      devices: JSON.parse(document.querySelector("#facilityDevices")?.value || "[]"),
      pdu: JSON.parse(document.querySelector("#facilityPdu")?.value || "{}")
    };
    const result = await apiPost("/api/facility-layout", payload);
    formSaved("#facilityForm");
    renderFacilityLayout(result);
  } catch (error) {
    alert(t`배치 저장 실패: ${error.message}`);
  }
});

document.querySelector("#alertChannelForm")?.addEventListener("submit", async (event) => {
  event.preventDefault();
  const target = document.querySelector("#alertChannelResult");
  try {
    const result = await apiPost("/api/alert-channels", alertPayload());
    formSaved("#alertChannelForm");
    renderAlertChannels(result);
    target.innerHTML = resultRow("ok", t("저장했습니다"), t("시험 알림을 보내 잘 도착하는지 확인하세요."));
  } catch (error) {
    target.innerHTML = resultRow("bad", t("저장하지 못했습니다"), error.message);
  }
});

document.querySelector("#adminLifecycleForm")?.addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    const payload = {
      firmware_baseline: JSON.parse(document.querySelector("#adminFirmwareBaseline")?.value || "{}"),
      warranty_inventory: JSON.parse(document.querySelector("#adminWarrantyInventory")?.value || "[]"),
      power_profiles: JSON.parse(document.querySelector("#adminPowerProfileInput")?.value || "[]"),
      compliance_rules: JSON.parse(document.querySelector("#adminComplianceRules")?.value || "[]"),
      automation_actions: JSON.parse(document.querySelector("#adminAutomationActions")?.value || "[]")
    };
    const result = await apiPost("/api/admin", payload);
    formSaved("#adminLifecycleForm");
    renderAdminConsole(result);
    setText("#adminSaveStatus", t("저장됨"));
  } catch (error) {
    setText("#adminSaveStatus", t("오류"));
    alert(t`관리자 설정 저장 실패: ${error.message}`);
  }
});

document.querySelector("#testAlertChannel")?.addEventListener("click", async (event) => {
  const button = event.currentTarget;
  const target = document.querySelector("#alertChannelResult");
  button.disabled = true;
  button.textContent = t("보내는 중");
  target.innerHTML = "";
  try {
    const { results } = await apiPost("/api/alert-channels/test", alertPayload());
    target.innerHTML = results.map((item) => resultRow(item.ok ? "ok" : "bad", `${CHANNEL_NAMES[item.channel] || item.label} ${item.ok ? t("보냄") : t("보내지 못함")}`,
      item.ok ? `${item.detail ? `${item.detail}: ` : ""}${t("도착했는지 확인하세요. 안 보이면 스팸함도 보세요.")}` : fromServer(item.detail))).join("");
  } catch (error) {
    target.innerHTML = resultRow("bad", t("시험 알림을 보내지 못했습니다"), error.message);
  } finally {
    button.disabled = false;
    button.textContent = t("시험 알림 보내기");
  }
});

document.querySelector("#refreshSettings")?.addEventListener("click", async () => {
  await refreshData();
});

document.querySelector("#refreshLogs")?.addEventListener("click", async () => {
  await refreshData();
});

document.querySelector("#logCategoryFilter")?.addEventListener("change", renderLogs);
document.querySelector("#logLevelFilter")?.addEventListener("change", renderLogs);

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
  }
});

checkAuth();
