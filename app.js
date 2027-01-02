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
let installed = { mode: "full", collects: true, admins_only: false, ondemand_url: "", clusters: false, kubernetes: false, slurm: true, asRoot: false };

const loginScreen = document.querySelector("#loginScreen");
const appShell = document.querySelector("#appShell");
const loginForm = document.querySelector("#loginForm");
const loginMessage = document.querySelector("#loginMessage");
const searchInput = document.querySelector("#searchInput");
const apiState = document.querySelector("#apiState");
const viewTitle = document.querySelector("#viewTitle");

const viewTitles = {
  overview: t("운영 개요"),
  troubles: t("장애"),
  clusters: t("클러스터"),
  kubernetes: t("쿠버네티스"),
  resources: t("리소스 사용량"),
  graphs: t("그래프"),
  hardware: t("하드웨어"),
  jobs: t("작업"),
  files: t("파일"),
  nodes: t("클러스터 노드"),
  server: t("서버"),
  power: t("전력/온도"),
  logs: t("로그 관제"),
  report: t("리포트"),
  settings: t("관리/설정")
};

// Whoever only lost the session for a moment comes back without signing in again: the account server did not answer, or
// D-aquila itself did not. A screen on the wall has nobody who presses a button.
let returnTimer = null;

function lookAgainSoon() {
  clearTimeout(returnTimer);
  returnTimer = setTimeout(async () => {
    const auth = await apiGet("/api/auth/me").catch(() => null);
    if (!isLocked()) return;
    if (auth?.authenticated) startSession(auth);
    else lookAgainSoon();
  }, 20000);
}

function isLocked() {
  return appShell.classList.contains("locked");
}

// An open window lies on top of the login page, with what somebody wrote or read in it. It comes back for the same person.
let coveredWindows = [];

function coverWindows() {
  const open = [...document.querySelectorAll("dialog[open]")];
  open.forEach((dialog) => {
    dialog.dataset.covered = "";
    dialog.close();
  });
  coveredWindows.push(...open);
}

function uncoverWindows(samePerson) {
  coveredWindows.splice(0).forEach((dialog) => {
    delete dialog.dataset.covered;
    if (samePerson && dialog.id !== "jobDialog" && !dialog.open) dialog.showModal();
  });
}

// Lists are written again while somebody is in them with the keyboard, and what was pressed can be gone. Without this the next Tab would begin at the
// top of the page. The same button has the keyboard then, or what stands in its place.
let keyboardAt = null; // { item, around: the ids of the parts it is in, the nearest first, index: among its like, alone: no other one there says the same }
const cameFrom = new WeakMap(); // window -> where the keyboard was before it opened
// What shows something and changes nothing.
const ONLY_OPENS = 'a[href]:not([download]), summary, .job-link, .log-head, [data-server], [data-part-server], [data-gear], [data-incident], [data-task-id], [data-file-action="open"]';

const aboutWhat = (item) => JSON.stringify({ ...item.dataset });
const isLike = (item) => (other) => Object.keys(other.dataset).join() === Object.keys(item.dataset).join() && (Object.keys(item.dataset).length > 0 || other.className === item.className);

function likeIn(host, item) {
  return [...host.querySelectorAll(item.localName)].filter(isLike(item));
}

function placeOf(item) {
  const around = [];
  for (let part = item.parentElement; part; part = part.parentElement) if (part.id) around.push(part.id);
  const all = around.length ? likeIn(element(around[0]), item) : [];
  return { item, around, index: all.indexOf(item), alone: all.filter((other) => aboutWhat(other) === aboutWhat(item)).length === 1 };
}

// The list itself has the keyboard then: Tab goes on from there, and Enter does nothing.
function standAt(list) {
  if (!list.hasAttribute("tabindex")) list.tabIndex = -1;
  list.focus({ preventScroll: true });
}

function returnKeyboard({ item, around, index, alone }) {
  if (item.isConnected) return item.focus({ preventScroll: true });
  const host = around.map(element).find(Boolean);
  const near = host?.id === around[0];
  const all = host ? likeIn(host, item) : [];
  const same = all.filter((other) => aboutWhat(other) === aboutWhat(item));
  // Of a line that was taken away the one behind it, but only where Enter opens something. "Approve" and "delete" would be about another thing there, which
  // nobody chose.
  const opens = item.matches(ONLY_OPENS);
  const found = (item.id && element(item.id)) || (same.length === 1 && alone && (near || opens) ? same[0] : near && opens ? all[Math.min(index, all.length - 1)] : null);
  if (found) found.focus({ preventScroll: true });
  else if (near) standAt(host);
}

const nobodyIsAnywhere = () => !document.activeElement || document.activeElement === document.body;

document.addEventListener("focusin", ({ target }) => {
  const dialog = target.closest("dialog");
  if (dialog && keyboardAt && !dialog.contains(keyboardAt.item)) cameFrom.set(dialog, keyboardAt);
  keyboardAt = placeOf(target);
});
document.addEventListener("focusout", ({ target }) => queueMicrotask(() => {
  if (keyboardAt?.item === target && target.isConnected && document.activeElement !== target) keyboardAt = null; // Somebody left it.
}));
new MutationObserver(() => {
  if (!keyboardAt || document.activeElement === keyboardAt.item) return;
  const place = keyboardAt;
  keyboardAt = null;
  if (nobodyIsAnywhere()) returnKeyboard(place);
}).observe(document.body, { childList: true, subtree: true });
// The browser goes back to the button that opened a window, but not when its list was written again meanwhile.
document.addEventListener("close", ({ target }) => {
  if (cameFrom.has(target) && nobodyIsAnywhere()) returnKeyboard(cameFrom.get(target));
}, true);

// A form that opens inside the page and is no window: the browser would leave the keyboard nowhere when it closes.
const openedFrom = new WeakMap();
const rememberOpener = (form) => { if (!form.contains(document.activeElement)) openedFrom.set(form, placeOf(document.activeElement)); };

function closeForm(form) {
  if (form.hidden) return;
  const back = form.contains(document.activeElement) || nobodyIsAnywhere();
  form.hidden = true;
  if (back && openedFrom.has(form)) returnKeyboard(openedFrom.get(form));
}

function showLogin(message = "", comesBack = false) {
  clearTimeout(returnTimer);
  returnTimer = null;
  if (comesBack) lookAgainSoon();
  coverWindows();
  loginScreen?.classList.remove("hidden");
  appShell?.classList.add("locked");
  drawTroubleSign();
  if (loginMessage && message) loginMessage.textContent = message;
  hideLogs();
  closeFind();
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
  installed = { mode: auth.mode, collects: auth.collects, admins_only: auth.admins_only, ondemand_url: auth.ondemand_url, clusters: Boolean(auth.clusters), kubernetes: Boolean(auth.kubernetes), slurm: auth.slurm !== false, asRoot: auth.as_root === true };
  document.body.classList.toggle("monitor-mode", onlyWatches());
  document.body.classList.toggle("reads-prometheus", !installed.collects);
  document.body.classList.toggle("no-login", auth.auth_mode === "disabled");
  const link = document.querySelector("#loginOndemand");
  link.hidden = !onlyWatches() || !installed.ondemand_url;
  link.href = installed.ondemand_url;
}

// Many clusters have no Slurm. There no page speaks of jobs and of servers that are given away.
function showSlurm() {
  document.body.classList.toggle("without-slurm", !onWindows() && !usesSlurm());
  document.body.classList.toggle("one-server", !onWindows() && Boolean(lastGood("nodes")) && allServers().length < 2);
  if (currentView === "jobs" && document.body.classList.contains("without-slurm")) openView("overview");
}

// Nobody opens files as root, so nothing on the page offers it there.
const opensFiles = () => can("jobs.submit") && !installed.asRoot;

// Jobs are submitted here, or there where the administrator says, or not at all.
function showSubmitButtons(submitsHere) {
  document.querySelector("#openSubmit").hidden = !submitsHere;
  const link = document.querySelector("#openOndemand");
  link.hidden = submitsHere || !installed.ondemand_url;
  link.href = installed.ondemand_url;
}

function showApp(auth) {
  const isNewUser = auth.username !== currentUser.username || (auth.role === "screen") !== isScreen(); // A television may have the name of a person.
  learnInstallation(auth);
  currentUser = { username: auth.username || "", role: auth.role || "", permissions: auth.permissions || [] };
  leaveNumber();
  nameWallButton();
  loginScreen?.classList.add("hidden");
  appShell?.classList.remove("locked");
  loginForm?.reset();
  setText("#userBadge", currentUser.username);
  document.querySelectorAll("[data-permission]").forEach((element) => {
    element.hidden = !can(element.dataset.permission);
  });
  document.querySelectorAll(".own-files").forEach((element) => { element.hidden = !opensFiles(); });
  showSubmitButtons(can("jobs.submit"));
  showClusterMenu(installed.clusters);
  showKubeMenu(installed.kubernetes);
  showSlurm();
  // Settings that a person may see but not change.
  document.querySelectorAll("fieldset[data-manage]").forEach((fields) => { fields.disabled = !fields.dataset.manage.split(" ").some(can); });
  // Do not show one person's folder to the next one who logs in here.
  if (isNewUser) resetFiles();
  if (isNewUser) resetJobs();
  if (isNewUser) forgetAnswers();
  if (isNewUser) resetFind();
  if (isNewUser) resetRacks();
  if (isNewUser) resetParts();
  if (isNewUser) resetServerPage();
  if (isNewUser) resetCare();
  if (isNewUser) resetNews();
  if (isNewUser) resetTroubles();
  if (isNewUser) resetPlans();
  if (isNewUser) resetLogs();
  if (isNewUser) resetReportKinds();
  if (isNewUser) resetClusters();
  if (isNewUser) resetKube();
  if (isNewUser) selectJobTab(onlyWatches() ? "queue" : "mine");
  if (isNewUser) {
    followAddress(true);
  } else {
    if (inLogs()) openLogs(); // They were taken off the page when the session ended.
    followAddress(); // Somebody may have gone back while the page to sign in was there.
  }
  uncoverWindows(!isNewUser);
}

const startView = () => (can("ops.view") || onlyWatches() ? "overview" : "jobs");

document.querySelectorAll(".language").forEach((button) => button.addEventListener("click", () => switchLanguage(button.dataset.language)));

async function startSession(auth) {
  showApp(auth);
  follow();
  await refreshData();
  if (isLocked()) return; // The session ended again meanwhile.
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
  if (error instanceof TypeError) return Object.assign(new Error(t("서버에 연결하지 못했습니다.")), { unreached: true });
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

// It opens where the reader was, because the address says it.
function loadAgain() {
  window.location.reload();
}

function checkPage(response) {
  const own = document.documentElement.dataset.page; // Empty in a page that no server sent.
  if (!own || leaving) return;
  const there = response.headers.get("X-Aquila-Page");
  const notice = document.querySelector("#updateNotice");
  if (!there || there === own) {
    if (!missedSince || !signedIn()) notice.hidden = true;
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

// Where D-aquila made its certificate itself, a browser lets people go on for a week, and only with that certificate. Then every request of an open
// page fails without a word, as if the server were off. The browser asks again only when the page is loaded again. checkPage takes the words away.
let missedSince = 0; // Since when no round of questions came through whole. One old connection may go on answering while all new ones are refused.

function tellUnreached() {
  if (window.location.protocol !== "https:" || leaving) return;
  const notice = document.querySelector("#updateNotice");
  notice.querySelector("p").textContent = t("서버에 연결되지 않습니다. 서버가 켜져 있다면 페이지를 새로 여세요. 브라우저가 인증서를 다시 묻는 것일 수 있습니다.");
  notice.hidden = false;
}

// timeoutMs: until the server begins to answer. A long list on a slow line gets some seconds more to arrive.
async function apiGet(path, timeoutMs = 5000) {
  const controller = new AbortController();
  let timeout = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const response = await fetch(`${API_BASE}${path}`, { cache: "no-store", credentials: "same-origin", signal: controller.signal });
    clearTimeout(timeout);
    timeout = setTimeout(() => controller.abort(), Math.max(timeoutMs, 10000));
    checkPage(response);
    if (response.status === 401) {
      showLogin(isScreen() ? t("이 TV의 연결이 끊겼습니다. 다시 걸려면 번호를 새로 받으세요.") : t("로그인 시간이 끝났습니다. 다시 로그인하세요."), true);
      throw new Error(t("로그인이 필요합니다."));
    }
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      // told: D-aquila itself has a reason. refused: this person may not see it. Both are answers, not silence.
      throw Object.assign(new Error(errorDetail(data)), { told: Boolean(data?.detail), refused: [403, 404].includes(response.status) });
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
  if (response.status === 401 && path !== "/api/auth/login") showLogin(t("로그인이 필요합니다."), true);
  // Whoever saves a form wants to know what else the server said.
  if (!response.ok) throw Object.assign(new Error(errorDetail(data)), { status: response.status, answer: data });
  return data;
}

async function checkAuth() {
  try {
    const auth = await apiGet("/api/auth/me");
    // A program in front of D-aquila passed the page on without encryption. Nobody can sign in there, so it goes on where that is possible.
    if (auth.https_port && window.location.protocol === "http:" && !LOCAL_ONLY) {
      window.location.replace(`https://${window.location.hostname}:${auth.https_port}/${window.location.hash}`);
      return;
    }
    if (auth.authenticated) {
      await startSession(auth);
    } else {
      learnInstallation(auth);
      const signedOut = sessionStorage.getItem("signedOut");
      sessionStorage.removeItem("signedOut");
      showLogin(signedOut ? t("로그아웃되었습니다.") : auth.auth_mode !== "pam" ? t("로그인이 필요합니다.") : installed.admins_only ? t("관리자 계정으로 로그인하세요.") : t("이 서버의 계정으로 로그인하세요."));
    }
  } catch (error) {
    showLogin(t("인증 상태를 확인할 수 없습니다."), true);
    if (error.unreached) tellUnreached();
  }
}

async function loadOptional(path, fallback, timeoutMs = 5000) {
  try {
    return await apiGet(path, timeoutMs);
  } catch (error) {
    return { ...fallback, unavailable: true, error: error.message, told: error.told, refused: error.refused, unreached: error.unreached };
  }
}

async function loadWhere(there, path, fallback, timeoutMs) {
  return there ? loadOptional(path, fallback, timeoutMs) : { ...fallback, unavailable: true, absent: true };
}

// Not for a television, which gets only what the wall shows.
async function loadOps(path, fallback) {
  return loadWhere(can("ops.view") && !isScreen(), path, fallback);
}

function nodeHealthType(node) {
  // A node that Slurm switched off to save power is resting, not broken.
  const state = String(node.state || "").toLowerCase().replace(/power(ed|ing)?_down/g, "");
  // Slurm before 21.08 marks a node that does not answer with a star. One that it wakes up does not answer until it has started.
  const waking = /power(ing)?_up/.test(state);
  if (state.includes("down") || (!waking && (state.includes("not_responding") || state.endsWith("*")))) return "down";
  if (/drain|fail|inval|error/.test(state)) return "warn";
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
    list.drawn = null;
    const some = allServers().length > 0;
    renderEmptyInline("#nodeCardList", some ? t("해당하는 노드가 없습니다") : t("노드 정보 없음"), some ? (searchInput.value.trim() ? t("검색어를 바꾸거나 '모두 보기'를 누르세요.") : t("위에서 다른 조건을 고르세요.")) : whyLate("nodes", "slurm") || t("Slurm이 연결되면 노드가 표시됩니다."));
    return;
  }
  const bar = (name, note, percent, tone) => `
    <div class="node-bar"><span>${name}<em>${note}</em></span><i style="--part: ${Math.max(0, Math.min(100, percent))}%; --tone: ${tone}"></i></div>`;
  // These two change by the second. What they say is written by renderNodeUse, so that the cards stay.
  const usage = (name, node, key, tone) => (Number.isFinite(measured(node[key])) ? bar(name, "", 0, tone).replace('class="node-bar"', `class="node-bar" data-use="${key}"`) : "");
  const titles = { login: t("로그인·관리 노드"), cpu: t("CPU 노드"), gpu: t("GPU 노드"), storage: t("저장소 서버"), other: usesSlurm() ? t("Slurm 밖의 서버") : t("서버", "count") };
  // The fullest disks of a storage server. One can hold dozens of them.
  const disks = ({ storage }) => {
    const known = (storage?.disks || []).slice().sort((a, b) => (b.usage_percent ?? -1) - (a.usage_percent ?? -1));
    // "scratch-OST0000" counts by the limit of the file system that it is a part of.
    const whole = (disk) => (latestStorage.filesystems || []).find(({ name }) => name === disk.name.replace(/-[^-]*$/, ""));
    const tone = (disk) => fullTone(disk.usage_percent, TONE.disk, limitAt(folderOf(whole(disk) || {})));
    return known.slice(0, 3).map((disk) => (disk.usage_percent === undefined ? "" : bar(escapeHtml(disk.name), Charts.format(disk.usage_percent, "%"), disk.usage_percent, tone(disk)))).join("")
      + (known.length > 3 ? `<small>${t`디스크 ${known.length - 3}개 더`}</small>` : "");
  };
  // The disks in every other server. What it only shares with others stands behind the name.
  const spaces = ({ spaces: several = [] }) => {
    const own = several.filter((space) => !space.shared);
    if (!own.length) return "";
    const line = (space) => t`${space.folder} ${Math.round(space.percent)}% 사용, ${formatBytes(space.free_bytes)} 남음`;
    const title = [...own.map(line), ...several.filter((space) => space.shared).map((space) => t`함께 쓰는 저장소 ${line(space)}`)].join("\n");
    return bar(t`디스크 ${escapeHtml(own[0].folder)}`, Charts.format(own[0].percent, "%"), own[0].percent, fullTone(own[0].percent, TONE.disk, limitAt(own[0].place))).replace("<div ", () => `<div title="${escapeHtml(title)}" `);
  };
  const footer = (node) => {
    const partitions = String(node.partitions || "").split(",").filter(Boolean);
    const labels = [...(node.storage?.roles || []), ...(node.storage?.version ? [`Lustre ${node.storage.version}`] : []), ...partitions.slice(0, 3), ...(partitions.length > 3 ? [`+${partitions.length - 3}`] : []), ...(node.kind === "self" ? [t("D-aquila가 설치된 서버")] : [])];
    return labels.map((label) => `<span>${escapeHtml(label)}</span>`).join("");
  };
  // Every heading and every card by itself, in the order of the page.
  const [order, pieces] = [[], []];
  const piece = (key, html) => {
    order.push(key);
    pieces.push(html);
    return html;
  };
  // A node of Slurm can hold a part of the storage as well.
  const reason = (node) => (node.kind || node.unsure ? "" : [isTroubled(node) && slurmMeans(node), node.storage && isTroubled({ kind: "storage", ...node.storage }) && t`저장소: ${STORAGE_STATES[node.storage.state][1]}`].filter(Boolean).join(" · "));
  const cards = Object.keys(titles).map((type) => {
    const group = sortedNodes(nodes).filter((node) => nodeFarmType(node) === type);
    if (!group.length) return "";
    const gpus = sumOf(group, "gpu_total");
    return `
      <section class="node-group">
        ${piece(type, `<h3>${titles[type]} <span>${group[0].kind || group[0].unsure ? t`${group.length}대` : t`${group.length}대 · CPU ${sumOf(group, "cpu_alloc")}/${sumOf(group, "cpu_total")}${gpus ? ` · GPU ${sumOf(group, "gpu_alloc")}/${gpus}` : ""}`}</span></h3>`)}
        <div class="node-cards">
          ${group.map((node) => piece(node.name, `<article class="node-card ${conditionOf(node)}" data-node="${escapeHtml(node.name)}">
                <header><strong title="${escapeHtml(node.name)}">${can("ops.view") ? `<button type="button" data-server="${escapeHtml(node.name)}">${escapeHtml(shownName(node.name))}</button>` : escapeHtml(shownName(node.name))}${shownName(node.name) === node.name ? "" : `<small>${escapeHtml(node.name)}</small>`}</strong><b title="${node.kind ? "" : escapeHtml(t`Slurm이 알려 준 상태: ${node.state || "-"}`)}">${escapeHtml(stateText(node))}</b></header>
                ${uptimeText(node) ? `<small class="node-up ${node.on === false && conditionOf(node) === "down" ? "off" : node.on ? "on" : ""}" data-up></small>` : ""}
                ${node.kind || node.unsure ? "" : bar(t("CPU 할당"), `${node.cpu_alloc || 0} / ${node.cpu_total || 0}`, nodeUsagePercent(node.cpu_alloc, node.cpu_total), TONE.cpu)}
                ${usage(t("CPU 사용률"), node, "cpu_usage_percent", TONE.receive)}
                ${usage(t("메모리"), node, "memory_usage_percent", TONE.memory)}
                ${Number(node.gpu_total || 0) && !node.kind && !node.unsure ? bar(t("GPU 할당"), `${node.gpu_alloc || 0} / ${node.gpu_total}`, nodeUsagePercent(node.gpu_alloc, node.gpu_total), TONE.gpu) : ""}
                ${usage(t("GPU 사용률"), node, "gpu_usage_percent", TONE.gpu)}
                ${disks(node)}
                ${spaces(node)}
                ${reason(node) ? `<p>${escapeHtml(reason(node))}</p>` : ""}
                ${node.kind === "storage" && node.state === "rest" ? `<small>${t("아무도 쓰지 않아 연결을 풀어 두었습니다. 누가 쓰면 저절로 다시 연결됩니다.")}</small>` : ""}
                <footer>${footer(node)}</footer>
              </article>`)).join("")}
        </div>
      </section>`;
  }).join("");
  // New cards for the same numbers would end the light around the one that somebody looks for. And with some hundred servers there is always one
  // with another number: all cards for it would hold the page up every 15 seconds.
  const kept = list.drawn && list.order === order.join("\n") ? list.querySelectorAll("h3, [data-node]") : [];
  if (kept.length === pieces.length) kept.forEach((item, index) => { if (pieces[index] !== list.drawn[index]) item.outerHTML = pieces[index]; });
  else list.innerHTML = cards;
  [list.order, list.drawn] = [order.join("\n"), pieces];
  list.classList.toggle("many", nodes.length > 60);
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

// The whole card leads to the page of its server, and its name does for the keyboard.
document.querySelector("#nodeCardList").addEventListener("click", ({ target }) => {
  const card = target.closest("[data-node]");
  if (card && can("ops.view") && getSelection().isCollapsed) showNode(card.dataset.node);
});

function nodeUsagePercent(alloc, total) {
  const value = Number(total) ? (Number(alloc || 0) / Number(total)) * 100 : 0;
  return Math.max(0, Math.min(100, Math.round(value)));
}

function statusLabel(status) {
  const normalized = String(status || "").toLowerCase();
  const cls = normalized.includes("run") || normalized === "r" ? "running" : normalized.includes("pend") || normalized === "pd" ? "pending" : normalized.includes("fail") ? "failed" : "completed";
  return `<span class="status-pill ${cls}">${String(status || "UNKNOWN").toUpperCase()}</span>`;
}

// The tasks of an array that wait stand in the queue as one line, but each of them is a job that waits. The graphs count them, too.
const countJobs = (rows) => rows.reduce((sum, job) => sum + Number(job.array_tasks || 1), 0);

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

const SENSOR_ROWS = 12;

function sensorRow(item, unit = "") {
  const value = Number(item?.value);
  const display = Number.isFinite(value) ? `${Math.round(value * 10) / 10}${unit}` : "N/A";
  return `
    <div class="sensor-row">
      <div>
        <strong>${escapeHtml(item?.name || "-")}</strong>
        <span>${escapeHtml(shownName(item?.server || item?.instance || item?.type || "-"))}</span>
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
      <div><span>${t("전력 합계")}</span><strong>${summary.power_sum ? Charts.format(Math.round(summary.power_sum), "W") : "N/A"}</strong></div>
    `;
  }
  const inlet = data.inlet_temperatures || [];
  const power = data.power_readings || [];
  const cut = (all) => (all > SENSOR_ROWS ? `<p class="chart-cut">${t`모두 ${all}개입니다. 값이 큰 ${SENSOR_ROWS}개만 보여 줍니다.`}</p>` : "");
  const inletTarget = document.querySelector("#ipmiInletList");
  const powerTarget = document.querySelector("#ipmiPowerList");
  if (inletTarget) {
    inletTarget.innerHTML = inlet.length
      ? inlet.slice(0, SENSOR_ROWS).map((item) => sensorRow(item, "°C")).join("") + cut(summary.inlets)
      : `<div class="empty-inline"><strong>${t("흡기 온도 없음")}</strong><span>${t("IPMI exporter의 inlet/intake/ambient 센서가 감지되면 표시됩니다.")}</span></div>`;
  }
  if (powerTarget) {
    powerTarget.innerHTML = power.length
      ? power.slice(0, SENSOR_ROWS).map((item) => sensorRow(item, " W")).join("") + cut(summary.meters)
      : `<div class="empty-inline"><strong>${t("전력 센서 없음")}</strong><span>${t("IPMI power/watt 센서가 감지되면 표시됩니다.")}</span></div>`;
  }
}

let arrived = 0;
let serverAnswers = false; // whether anything came the last time
let [askedData, newestData] = [0, 0];

async function refreshData() {
  let drawn = false;
  const asker = currentUser.username;
  const turnOfData = ++askedData;
  const history = fetchGraphs().then((fresh) => (fresh && drawn ? drawInPieces() : null));
  const answers = await Promise.all([
    loadOptional("/api/summary", {}, 11000),
    loadOptional("/api/system", {}),
    // Slurm may take ten seconds for hundreds of nodes and thousands of jobs, and is asked again after fifteen.
    loadOptional("/api/nodes", { nodes: [] }, 11000),
    loadWhere(usesSlurm(), "/api/jobs", { jobs: [] }, 11000),
    loadOps("/api/targets", { targets: [] }),
    loadOps("/api/ipmi", { targets: [], sensors: [], inlet_temperatures: [], power_readings: [], servers: [], boards: {}, summary: {} }),
    loadWhere(!onlyWatches() && !isScreen(), "/api/job-policy", { policy: {} }),
    loadWhere(!onlyWatches() && !isScreen(), "/api/approvals", { approvals: [] }),
    loadOps("/api/parts?short=true", {}),
    loadOps("/api/services", {}),
    askForTroubles()
  ]);

  // Somebody else may sit here by now, and what was asked later may have come earlier.
  if (!signedIn() || currentUser.username !== asker || turnOfData < newestData) return;
  newestData = turnOfData;
  if (!answers.some((answer) => answer?.unreached)) missedSince = 0;
  else if (Date.now() - (missedSince ||= Date.now()) > 60000) tellUnreached();
  const [summary, system, nodeData, jobData, targetData, ipmiData, policyData, approvalData, partsData, servicesData] = answers;
  serverAnswers = [summary, system, nodeData, jobData, targetData, ipmiData].some((answer) => !answer.unavailable);
  // One that did not come this time is no reason to show nothing: see answers.js.
  const [summaryNow, systemNow, serversNow] = [keepSummary(summary), keepAnswer("system", system), keepServers(nodeData)];
  const [jobsNow, policyNow] = [keepAnswer("jobs", jobData, Array.isArray(jobData.jobs)), keepAnswer("policy", policyData)];
  latestSummary = summaryNow.unavailable ? null : summaryNow;
  latestSystem = systemNow.unavailable ? null : systemNow;
  if (!system.unavailable) learnServerClock(system.time);
  const isWindowsEdition = latestSystem?.edition === "windows" || latestSummary?.edition === "windows";
  document.body.classList.toggle("windows-edition", isWindowsEdition);
  const sentElsewhere = installed.ondemand_url && policyNow.policy?.enabled === false;
  showSubmitButtons(!isWindowsEdition && can("jobs.submit") && !sentElsewhere);
  document.querySelector('[data-view="files"]').hidden = isWindowsEdition || !opensFiles();
  document.querySelectorAll(".brand small").forEach((item) => {
    item.textContent = isWindowsEdition ? "DASAN DATA Windows Server" : "DASAN DATA HPC";
  });
  latestIpmi = keepAnswer("ipmi", ipmiData);
  latestNodes = serversNow.nodes || [];
  latestOthers = serversNow.others || [];
  latestStorage = serversNow.storage || {};
  latestDisks = serversNow.disks || {};
  latestParts = keepAnswer("parts", partsData);
  latestGear = latestParts.gear || {};
  latestServices = keepAnswer("services", servicesData);
  element("gearTab").hidden = !latestGear.count && !can("admin.manage"); // Whoever cannot add any has nothing to see there.
  element("linkTab").hidden = !latestParts.links;
  latestNodeError = nodeData.error || "";
  learnNames(serversNow.labels);
  learnLimits(troubleAnswer?.limits);
  latestTargets = keepAnswer("targets", targetData).targets || [];
  latestJobError = jobsNow.jobs && !jobsNow.unavailable ? "" : jobsNow.error || t("Slurm이 응답하지 않습니다.");
  jobs = jobsNow.jobs || [];
  latestApprovals = approvalData.approvals || [];
  approvalTrouble = approvalData.error || "";
  showSlurm();
  showNow();
  fetchStorageHistory();
  const turn = ++arrived;
  findAgain();

  const connected = serverAnswers;
  const old = oldValue("nodes", "slurm", "jobs", "summary", "system", "targets", "ipmi", "parts");
  const unknown = ["nodes", "summary", "system", ...(expectsSlurm() ? ["slurm", "jobs"] : [])].find(isUnknown);
  setApiState(!connected ? t("연결 끊김") : unknown ? t("일부는 알 수 없음") : old ? t`일부는 ${old.text}` : t("실시간 연결"), connected);
  apiState.title = whyLate(unknown) || old?.why || "";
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
  loadServerPage();
  if (currentView === "settings") loadCare();
  if (inLogs()) loadLogs();
  if (inClusters()) loadClusters();
  if (inKube()) loadKube();
  const pieces = [
    () => BIG_LISTS[currentView]?.(),
    drawTroubles,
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
  tellAddress();
  nodeShown = "";
  element("addressNote").hidden = true;
  if (view !== "logs") leaveLogs();
  if (view !== "overview") closeWall();
  document.querySelectorAll(".view").forEach((panel) => {
    panel.classList.toggle("active", panel.dataset.viewPanel === view);
  });
  viewTitle.textContent = viewTitles[view] || "D-aquila";
  window.scrollTo(0, 0);
  if (view === "hardware") openHardware();
  if (view === "files") openFilesView();
  openDashboard(view);
  drawTroubleSign();
  if (view === "settings") showCareList();
  if (view === "logs") openLogs();
  if (view === "report") openReportKind();
  else showReportPages(false);
  drawFindNote();
  if (view === "clusters") openClusters();
  if (view === "kubernetes") openKube();
  if (view === "troubles") openTroublesPage();
  // There is nothing to list before the first answers.
  if (arrived) BIG_LISTS[view]?.();
}

function openView(view) {
  if (isScreen() && view !== "overview") return; // A television stays on the wall.
  document.querySelectorAll(".nav-item").forEach((item) => {
    const chosen = item.dataset.view === (view === "server" ? "nodes" : view);
    item.classList.toggle("active", chosen);
    if (!chosen) return;
    // On a phone the menu is one row that scrolls sideways: bring the chosen item to its middle.
    const row = item.parentElement;
    row.scrollLeft += item.getBoundingClientRect().left - row.getBoundingClientRect().left - (row.clientWidth - item.offsetWidth) / 2;
  });
  switchView(view);
}

// The menu has up to thirteen entries, and the words are longer in one language than in the other. It does without more and more of its trimmings until
// the last entry is in sight as well. styles.css has the steps. On a phone it stays a row to push aside.
const menuBar = document.querySelector(".menu");
const menuList = menuBar.querySelector(".nav-list");

function fitMenu() {
  for (let less = 0; less <= 4; less += 1) {
    menuBar.dataset.less = less;
    if (menuList.scrollWidth <= menuList.clientWidth) return;
  }
}

new ResizeObserver(fitMenu).observe(menuBar);
// Entries come and go with the rights of a person and with what the cluster has, the number of problems grows, and the sign beside them changes its words.
const menuWatch = new MutationObserver(fitMenu);
menuWatch.observe(menuList, { subtree: true, childList: true, attributeFilter: ["hidden"] });
menuWatch.observe(menuBar.querySelector(".cluster-health"), { subtree: true, childList: true });
menuWatch.observe(document.body, { attributeFilter: ["class"] });

// --- addresses ---------------------------------------------------------------------------------

// Every screen has an address behind the "#", so that back, forward, loading the page again and a link that somebody sent lead to it:
//   #overview, #troubles, #nodes, ...   the screens of the menu, by their names in viewTitles
//   #server/NAME                        one server (server.js). For whoever may not look after servers it is its card among the nodes
//   #hardware/TAB                       a tab of HARD_TABS. #hardware/parts/NAME is one server there, #hardware/gear/NAME one device
//   #report/KIND                        a kind of REPORT_KINDS. #report/incident/ID is the report about one trouble
//   #settings/PAGE                      one page of the settings. On a phone #settings is the list of them, elsewhere the first one
//   #wall                               the live picture on the whole screen (wall.js)
// Nothing behind the "#" is the first screen. What stands there is only compared with names that the page knows, and never written into it.

let nodeShown = ""; // the server whose page is open, or to whose card somebody was led
let historyAt = 0; // Which entry of the browser is on the screen. Every entry keeps its number, so that a step back can be undone.
let addressTurn = 0; // Goes up when somebody goes on, so that nobody is led away later by an address that still waits for names.
let addressDue = null; // the new entry that is about to be written: { instead, top }
let addressQuiet = false; // The screens are opened by an address, which stands there already.

function addressNow() {
  const more = {
    nodes: () => nodeShown && ["server", nodeShown],
    server: () => ["server", nodeShown],
    hardware: () => ["hardware", hardTab, (hardTab === "parts" && partServer?.name) || (hardTab === "gear" && gearOne?.name)],
    report: () => ["report", reportKind !== "whole" && reportKind, reportKind === "incident" && incidentName],
    // Where the list stands beside the page there is no button back to it.
    settings: () => ["settings", (!isShown(element("careBack")) || element("care").classList.contains("open")) && carePage]
  };
  const parts = wall.open ? ["wall"] : more[currentView]?.() || [currentView];
  return `#${parts.filter(Boolean).map((part) => encodeURIComponent(part)).join("/")}`;
}

// What this person or this installation does not have is hidden by an attribute or by styles.css. The menu around it may be hidden for other reasons.
const isShown = (item) => getComputedStyle(item).display !== "none";

const addressThere = () => window.location.hash || `#${startView()}`;

// Another screen, or another part of it. One press often opens several things, and only the last one gets an address.
// instead: it takes the place of the one before, to which nobody wants to go back.
function tellAddress(instead = false) {
  if (addressQuiet || !signedIn()) return;
  addressTurn += 1;
  if (!addressDue) {
    addressDue = { instead: true, top: window.scrollY };
    queueMicrotask(writeAddress);
  }
  addressDue.instead &&= instead;
}

function writeAddress() {
  const { instead, top } = addressDue;
  addressDue = null;
  const address = addressNow();
  if (address === addressThere()) return;
  if (instead) return window.history.replaceState({ at: historyAt }, "", address);
  window.history.replaceState({ at: historyAt, top }, "");
  historyAt += 1;
  return window.history.pushState({ at: historyAt }, "", address);
}

function sayAddress(text) {
  setText("#addressNoteText", text);
  element("addressNote").hidden = false;
}

// Back, forward, a link, or something that was typed. first: a person has just signed in, and no screen is open yet.
async function followAddress(first = false) {
  if (!signedIn()) return;
  const [wanted, { at = historyAt + (first ? 0 : 1), top = 0 }] = [isScreen() ? "#wall" : addressThere(), window.history.state || {}];
  window.history.replaceState({ at, top }, ""); // One that was typed has no number yet.
  if (!first && wanted === addressNow()) {
    historyAt = at;
    return;
  }
  const turn = ++addressTurn;
  const stay = () => (at === historyAt ? window.history.replaceState({ at }, "", addressNow()) : window.history.go(historyAt - at));
  // Back closes an open window first, as Escape does it: one with something unsaved in it asks before.
  const dialog = [...document.querySelectorAll("dialog[open]")].pop();
  if (dialog) {
    stay();
    if (dialog.dispatchEvent(new Event("cancel", { cancelable: true }))) dialog.close();
    return;
  }
  // The report about a trouble stays open while somebody looks at another screen, but not when the way leads out of it.
  if (incidentName && !wanted.endsWith(`/${incidentName}`) && ((currentView === "report" && reportKind === "incident") || wanted.startsWith("#report/incident"))) {
    if (!(await mayLeaveIncident())) {
      stay();
      return;
    }
    if (turn !== addressTurn) return;
    forgetIncident();
  }
  historyAt = at;
  if (wanted !== "#wall") quietly(closeWall);
  const found = await openAddress(wanted, turn);
  if (turn !== addressTurn) return;
  if (!found) {
    quietly(() => openView(startView()));
    sayAddress(t("이 주소의 화면은 여기에 없거나 볼 권한이 없습니다. 그래서 첫 화면을 열었습니다."));
  }
  if (wanted === addressThere() && wanted !== addressNow()) window.history.replaceState({ at, top }, "", addressNow()); // Somebody may be on the way to another one already.
  if (top) requestAnimationFrame(() => window.scrollTo({ top, behavior: "instant" }));
}
window.history.scrollRestoration = "manual"; // The browser would move the page before the other screen is there.
window.addEventListener("hashchange", () => followAddress());

function quietly(open) {
  addressQuiet = true;
  try {
    open();
  } finally {
    addressQuiet = false;
  }
}

function readAddress(address) {
  try {
    return address.slice(1).split("/").map(decodeURIComponent);
  } catch (error) {
    return [""];
  }
}

// The lists with the names have to come first. False when somebody went on meanwhile.
async function untilThere(isThere, turn) {
  while (turn === addressTurn && signedIn() && !isThere()) await wait(0.2);
  return turn === addressTurn && signedIn();
}

// False: there is no such screen here, or not for this person.
async function openAddress(address, turn) {
  const [first, place = "", name = ""] = readAddress(address);
  const view = { server: "nodes", wall: "overview" }[first] || first;
  if (!Object.hasOwn(viewTitles, view) || !canOpen(view) || (view === "jobs" && document.body.classList.contains("without-slurm"))) return false;
  if (first === "wall") quietly(() => { openView("overview"); openWall(false); });
  else if (view === "hardware") {
    if (place && (!HARD_TABS.includes(place) || (place !== "racks" && !can("ops.view")))) return false;
    quietly(() => {
      [hardTab, partServer, partKind, gearOne, partTrouble] = [place || "racks", null, null, null, ""];
      openView("hardware");
    });
    // Whether there are switches comes with the first answers.
    if (place === "gear" || place === "links") {
      if (!(await untilThere(() => arrived, turn))) return true;
      if (!latestParts.unavailable && !isShown(element(place === "gear" ? "gearTab" : "linkTab"))) return false;
    }
    const [rows, open] = { parts: [() => partData?.servers, openPartServer], gear: [() => gearData?.devices, openGear] }[place] || [];
    const isKnown = () => rows()?.some((row) => row.name === name);
    if (!name || !open || !(await untilThere(() => isKnown() || partTrouble || (rows() && partData?.ready !== false), turn))) return true;
    if (isKnown()) quietly(() => open(name));
    else if (!partTrouble) sayAddress(t("이 주소의 서버나 장비를 지금은 찾을 수 없습니다."));
  } else if (view === "report") {
    if ((place && !REPORT_KINDS.has(place)) || (name && !(place === "incident" && INCIDENT_ID.test(name)))) return false;
    quietly(() => {
      reportKind = place || "whole";
      if (name) openIncident(name);
      else openView("report");
    });
  } else if (view === "settings") {
    const item = [...document.querySelectorAll("[data-care]")].find(({ dataset }) => dataset.care === place);
    if (place && !(item && isShown(item))) return false;
    quietly(() => {
      if (!place) carePage = "checks";
      openView("settings");
      if (place) openCare(place);
    });
    // Whether it is the Windows Edition comes with the first answers, too.
    if (item?.classList.contains("slurm-only") && (await untilThere(() => arrived, turn))) return isShown(item);
  } else {
    quietly(() => openView(view));
    if (first !== "server" || !(await untilThere(() => lastGood("nodes"), turn))) return true;
    const server = serverCalled(place);
    if (server) quietly(() => showNode(server.name));
    else sayAddress(t("이 주소의 서버나 장비를 지금은 찾을 수 없습니다."));
  }
  return true;
}

document.querySelectorAll(".nav-item").forEach((button) => {
  button.addEventListener("click", () => openView(button.dataset.view));
});

document.querySelectorAll("[data-to-view]").forEach((button) => {
  button.addEventListener("click", () => openView(button.dataset.toView));
});

loginForm?.addEventListener("submit", async (event) => {
  event.preventDefault();
  const data = new FormData(loginForm);
  loginMessage.textContent = t("로그인 확인 중입니다.");
  const comesBack = returnTimer !== null;
  clearTimeout(returnTimer);
  const button = loginForm.querySelector("[type=submit]");
  button.disabled = true; // Refusing a wrong password takes seconds. Whoever presses again meanwhile would lose two of the five attempts.
  try {
    await apiPost("/api/auth/login", {
      username: data.get("username"),
      password: data.get("password")
    }).finally(() => { button.disabled = false; });
    loginForm.reset();
    await startSession(await apiGet("/api/auth/me"));
  } catch (error) {
    loginMessage.textContent = t`로그인 실패: ${error.message}`;
    if (error.unreached) tellUnreached();
    if (comesBack && isLocked()) lookAgainSoon(); // Somebody tried it at a screen on the wall, and went away again.
  }
});
// Only from here on is the password sent as it should be. The page may be there without this file.
loginForm.querySelector("[type=submit]").disabled = false;

document.querySelector("#logoutButton")?.addEventListener("click", async () => {
  try {
    await apiPost("/api/auth/logout", {});
  } catch (error) {
    // Only the server can end the session. Whoever sits down here next would be inside after loading the page again.
    alert(t`로그아웃하지 못했습니다. 아직 로그인되어 있습니다. ${error.message}`);
    return;
  }
  showLogin(t("로그아웃되었습니다."));
  resetLogs();
  window.history.replaceState({ at: historyAt }, "", window.location.pathname + window.location.search); // The next person does not begin where this one was.
  // What this person saw is only covered so far. Loaded again, the page has nothing of it any more. Where something was not saved it stays, for the case that they come back.
  if (isBusy()) return;
  sessionStorage.setItem("signedOut", "yes");
  loadAgain();
});

checkAuth();
