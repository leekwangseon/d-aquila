// The field at the top: finds servers, jobs, users and screens from the first letters on, and leads there.
// Loaded before app.js. It only looks through what the page already has, so it offers nothing that somebody may not see.

const FIND_MOST = { servers: 6, devices: 4, jobs: 5, users: 4, screens: 3 };
const FIND_NAMES = { servers: t("서버", "count"), devices: t("스위치·전원"), jobs: t("작업"), users: t("사용자", "many"), screens: t("화면") };
// What people call a screen that has another name here.
const FIND_WORDS = {
  overview: t("처음 화면 요약 알림"), troubles: t("문제 고장 알림 멈추기 점검"), resources: t("CPU 메모리 디스크 네트워크"), graphs: t("추이 기록 사용률"), hardware: t("랙 부품 디스크 전원 일련번호"), power: t("전력 온도 발열 센서"),
  logs: t("오류 기록 사건 변경"), report: t("보고서 월간 인쇄"), settings: t("설정 관리 점검 알림 메일 보증 권한 이름")
};

let findHits = []; // the lines of the list as they can be chosen, in their order
let findPicked = 0;
let findWaits = false; // The list was drawn before the first answers came.
let findSoon = 0;
let findSerials = { of: null, by: new Map() };

const findField = element("searchInput");
const findList = element("findList");
const findWord = () => findField.value.trim().toLowerCase();
const isFindOpen = () => !findList.hidden;

// --- what fits ---------------------------------------------------------------------------------

// The serial numbers are only here once somebody opened the list of all parts.
function serialsOf(name) {
  if (findSerials.of !== partStore) {
    findSerials = { of: partStore, by: new Map((partStore?.servers || []).map((server) => [server.name, [server.serial, server.tag, ...(server.numbered || []).map((part) => part.serial)].filter(Boolean)])) };
  }
  return findSerials.by.get(name) || [];
}

const serverTexts = (server) => [server.name, shownName(server.name), server.hostname, server.addr, ...serialsOf(server.name)].filter(Boolean).map((text) => String(text).toLowerCase());
const fitsServer = (server, word = findWord()) => !word || serverTexts(server).some((text) => text.includes(word));

// 0: this is it, 1: begins with it, 2: one of its words does, 3: it is somewhere inside, 9: not at all
function findRank(word, texts) {
  return texts.reduce((best, value) => {
    const text = String(value ?? "").toLowerCase();
    const place = text.indexOf(word);
    return Math.min(best, place < 0 ? 9 : text === word ? 0 : place === 0 ? 1 : /[\s._/@-]/.test(text[place - 1]) ? 2 : 3);
  }, 9);
}

const findBest = (rows) => rows.filter((row) => row.rank < 9).sort((a, b) => a.rank - b.rank);

function findServers(word) {
  return findBest(sortedNodes(allServers()).map((server) => ({ rank: findRank(word, serverTexts(server)), server }))).map(({ rank, server }) => {
    const serial = serialsOf(server.name).find((text) => String(text).toLowerCase().includes(word));
    return {
      rank, icon: "nodes", title: shownName(server.name), note: [shownName(server.name) !== server.name && server.name, server.addr !== server.name && server.addr, serial, stateText(server)],
      go: () => { clearFind(); showNode(server.name); }
    };
  });
}

// The switches and power devices, which have a screen of their own.
function findDevices(word) {
  const numbers = (device) => [device.address, device.serial, ...(device.serials || [])].filter(Boolean);
  return findBest((latestGear.devices || []).map((device) => ({ rank: Math.min(findRank(word, [device.label, device.name, gearModel(device), device.model, ...numbers(device)]), findRank(word, [gearKindName(device)]) + 4), device }))).map(({ rank, device }) => ({
    rank, icon: "hardware", title: device.label, note: [device.label !== device.name && device.name, gearKindName(device), device.model, numbers(device).find((text) => text.toLowerCase().includes(word))], go: () => { clearFind(); openGear(device.name); }
  }));
}

// Whoever types the name of a user or of a server finds their jobs as well, but below what is called so itself.
function findJobs(word) {
  return findBest(jobs.map((job) => ({ rank: Math.min(findRank(word, [job.id, job.name]), matchesSearch(job, word) ? 4 : 9), job }))).map(({ rank, job }) => ({
    rank, icon: "jobs", title: `${job.id} ${job.name || t("(이름 없음)")}`, note: [job.user, JOB_STATES[job.status] || job.status, job.nodelist], go: () => showJobLine(job)
  }));
}

function findUsers(word) {
  const counts = new Map();
  jobs.forEach(({ user }) => { if (user) counts.set(user, (counts.get(user) || 0) + 1); });
  return findBest([...counts].map(([user, count]) => ({ rank: findRank(word, [user]), user, count }))).map(({ rank, user, count }) => ({ rank, icon: "", title: user, note: [t`작업 ${count}개`], go: () => showJobsOf(user) }));
}

function findScreens(word) {
  const buttons = [...document.querySelectorAll(".nav-item[data-view]")].filter((button) => button.getClientRects().length);
  const nameOf = (button) => button.querySelector("span").textContent; // Without the number beside it.
  const rank = (button) => {
    const { view } = button.dataset;
    const byName = findRank(word, [nameOf(button), viewTitles[view]]);
    return byName < 9 ? byName : findRank(word, [FIND_WORDS[view], view]) < 9 ? 5 : 9;
  };
  return findBest(buttons.map((button) => ({ rank: rank(button), button }))).map(({ rank: found, button }) => ({
    rank: found, icon: button.dataset.view, title: nameOf(button), note: [], go: () => { clearFind(); openView(button.dataset.view); }
  }));
}

function findGroups(word) {
  const groups = [["servers", findServers(word)], ["devices", findDevices(word)], ["jobs", findJobs(word)], ["users", findUsers(word)], ["screens", findScreens(word)]].filter(([, rows]) => rows.length);
  groups.sort(([, a], [, b]) => a[0].rank - b[0].rank);
  const all = { servers: [(count) => t`서버 ${count}대 모두 보기`, () => showFound("nodes")], jobs: [(count) => t`작업 ${count}개 모두 보기`, () => showFound("jobs")] };
  return groups.map(([kind, rows]) => {
    const shown = rows.slice(0, FIND_MOST[kind]);
    if (rows.length > shown.length && all[kind]) shown.push({ all: true, icon: "", title: all[kind][0](rows.length), note: [], go: all[kind][1] });
    return [kind, shown];
  });
}

// --- the list ----------------------------------------------------------------------------------

function markFound(text, word) {
  const place = text.toLowerCase().indexOf(word);
  return place < 0 ? escapeHtml(text) : `${escapeHtml(text.slice(0, place))}<mark>${escapeHtml(text.slice(place, place + word.length))}</mark>${escapeHtml(text.slice(place + word.length))}`;
}

function drawFind() {
  const word = findWord();
  if (!word) {
    closeFind();
    return;
  }
  const short = (text) => String(text).slice(0, 120);
  const groups = findGroups(word);
  findWaits = !arrived;
  findHits = groups.flatMap(([, rows]) => rows);
  findPicked = 0;
  let place = 0;
  const line = (hit) => {
    const icon = document.querySelector(`.nav-item[data-view="${hit.icon}"] .icon`)?.outerHTML || (hit.all ? "" : logIcon("person"));
    const note = hit.note.filter(Boolean).map((text) => markFound(short(text), word)).join(" · ");
    return `<div class="find-row${hit.all ? " all" : ""}" id="find-${place}" role="option" aria-selected="false" data-find="${place++}">${icon}<span><strong>${hit.all ? escapeHtml(hit.title) : markFound(short(hit.title), word)}</strong>${note ? `<small>${note}</small>` : ""}</span></div>`;
  };
  const isCutOff = latestNodeError && !allServers().length;
  const say = findWaits ? (usesSlurm() ? t("서버와 작업을 불러오고 있습니다.") : t("서버를 불러오고 있습니다.")) : isCutOff ? t("서버 목록을 받지 못했습니다. 잠시 뒤 다시 찾아보세요.") : latestJobError && usesSlurm() ? t("작업 목록을 받지 못해 작업과 사용자는 찾을 수 없습니다.") : "";
  const none = groups.length || findWaits || isCutOff ? "" : `<strong>${t("찾은 것이 없습니다")}</strong> ${usesSlurm() ? t("서버의 이름과 주소, 작업의 번호와 이름, 사용자, 화면의 이름으로 찾습니다.") : t("서버의 이름과 주소, 화면의 이름으로 찾습니다.")}`;
  findList.innerHTML = groups.map(([kind, rows]) => `<div role="group" aria-label="${FIND_NAMES[kind]}"><h3 aria-hidden="true">${FIND_NAMES[kind]}</h3>${rows.map(line).join("")}</div>`).join("");
  element("findSay").innerHTML = [none, say].filter(Boolean).map((text) => `<p>${text}</p>`).join("");
  element("findBox").hidden = findList.hidden = false;
  findField.setAttribute("aria-expanded", "true");
  findList.scrollTop = 0;
  pickFound(0);
}

function pickFound(place) {
  findPicked = findHits.length ? (place + findHits.length) % findHits.length : 0;
  findList.querySelectorAll("[data-find]").forEach((row) => row.setAttribute("aria-selected", String(Number(row.dataset.find) === findPicked)));
  const row = findList.querySelector(`[data-find="${findPicked}"]`);
  if (row) findField.setAttribute("aria-activedescendant", row.id);
  else findField.removeAttribute("aria-activedescendant");
  row?.scrollIntoView({ block: "nearest" });
}

function closeFind() {
  element("findBox").hidden = findList.hidden = true;
  findHits = [];
  findWaits = false;
  findField.setAttribute("aria-expanded", "false");
  findField.removeAttribute("aria-activedescendant");
}

function takeFound(place) {
  const hit = findHits[place];
  if (!hit) return;
  closeFind();
  clearTimeout(findSoon);
  hit.go();
  // On a phone the keyboard would hide what was found.
  findField.blur();
}

// --- where it leads ----------------------------------------------------------------------------

function clearFind() {
  findField.value = "";
  closeFind();
  drawFindNote();
}

function openQueue(user = "all") {
  renderJobFilters();
  element("jobUserFilter").value = user;
  if (!element("jobUserFilter").value) element("jobUserFilter").value = "all";
  element("jobStateFilter").value = "all";
  selectJobTab("queue");
  openView("jobs");
}

// The list of jobs only has the first 300 lines, so it gets narrower around this one.
function showJobLine(job) {
  findField.value = job.id;
  openQueue();
  pointAt(document.querySelector(`#jobTable [data-job-id="${CSS.escape(job.id)}"]`)?.closest("tr"));
}

function showJobsOf(user) {
  clearFind();
  openQueue(user);
}

function showFound(view) {
  nodeFilter = "all";
  if (view === "jobs") openQueue();
  else openView(view);
}

// --- the lists of "노드" and "작업" ----------------------------------------------------------------

// Whoever comes back to a list that is narrow has to see why, and how it gets whole again.
function drawFindNote() {
  const word = findField.value.trim();
  const isNarrow = !!word && ["nodes", "jobs"].includes(currentView);
  element("findNote").hidden = !isNarrow;
  if (isNarrow) setText("#findNoteText", t`목록에는 '${word.slice(0, 60)}' 검색에 맞는 것만 나옵니다.`);
}

function narrowScreen() {
  clearTimeout(findSoon);
  drawFindNote();
  if (!arrived) return;
  if (currentView === "jobs") renderJobs(findField.value);
  if (currentView === "nodes") drawDashboard();
}

// The first answers are there, and somebody typed before them.
function findAgain() {
  if (findWaits && isFindOpen()) drawFind();
}

function resetFind() {
  clearFind();
  [jobs, latestNodes, latestOthers, latestJobError, arrived] = [[], [], [], "", 0];
}

findField.addEventListener("input", () => {
  drawFind();
  // Three hundred cards take a moment, and the next letter should not wait for them.
  clearTimeout(findSoon);
  findSoon = setTimeout(narrowScreen, 150);
});
findField.addEventListener("focus", () => { if (findWord()) drawFind(); });
findField.addEventListener("blur", closeFind);
findField.addEventListener("keydown", (event) => {
  if (event.isComposing || event.keyCode === 229) return; // This Enter only ends a letter of Hangul.
  const move = { ArrowDown: 1, ArrowUp: -1 }[event.key];
  if (move) {
    event.preventDefault();
    if (isFindOpen()) pickFound(findPicked + move);
    else drawFind();
  }
  if (event.key === "Enter") {
    event.preventDefault();
    if (isFindOpen()) takeFound(findPicked);
    else drawFind();
  }
  if (event.key === "Escape") {
    event.preventDefault();
    if (isFindOpen()) closeFind();
    else if (findField.value) {
      clearFind();
      narrowScreen();
    }
  }
});
// The field keeps the keyboard while somebody presses a line or scrolls the list.
element("findBox").addEventListener("pointerdown", (event) => event.preventDefault());
element("findBox").addEventListener("mousedown", (event) => event.preventDefault());
findList.addEventListener("click", ({ target }) => {
  const row = target.closest("[data-find]");
  if (row) takeFound(Number(row.dataset.find));
});
findList.addEventListener("pointermove", ({ target, movementX, movementY }) => {
  const row = target.closest("[data-find]");
  if (row && (movementX || movementY) && Number(row.dataset.find) !== findPicked) pickFound(Number(row.dataset.find));
});
element("findNoteAll").addEventListener("click", () => {
  clearFind();
  narrowScreen();
});
