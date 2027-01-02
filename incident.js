// The kind of report about one trouble: first the list of them, then the paper about one, with a few fields to fill in.
// /api/incidents sends codes, names and numbers, the sentences are all here. It borrows the pieces of the paper from report.js,
// and the words for troubles and logs from logs.js. What somebody types is saved by itself.

const INCIDENT_SPANS = { 31: t("1개월"), 92: t("3개월"), 366: t("1년"), 1098: t("3년") };
const INCIDENT_ROWS = 40; // More of the list stay behind a button.
const INCIDENT_TOGETHER = 120; // Seconds within which the same thing at several servers is one line on the paper.
const INCIDENT_STEPS = 60;
const INCIDENT_ID = /^[0-9a-f]{12}$/;
// name: [heading, what belongs there, a longer text]
const INCIDENT_FIELDS = {
  cause: [t("원인"), t("예: 건물 정전으로 랙 3의 전원이 끊김. 아직 모르면 모른다고 적어도 됩니다."), true],
  done: [t("한 일"), t("예: 전원이 돌아온 뒤 서버를 켜고 저장소 연결을 확인함"), true],
  prevent: [t("다시 생기지 않게 할 일"), t("예: 무정전 전원 장치(UPS) 점검, 전원 장치 교체 일정 잡기"), true],
  confirmed: [t("확인한 사람"), t("결과를 확인한 사람의 이름"), false]
};
const INCIDENT_METRICS = { cpu: t("CPU 사용률"), memory: t("메모리 사용률"), gpu: t("GPU 사용률"), gpu_temp: t("GPU 온도"), power: t("전력"), network: t("네트워크"), air: t("서버로 들어가는 공기의 온도"), storage: t("저장 공간 사용률"), charge: t("UPS 배터리"), load: t("UPS 부하"), traffic: t("스위치로 들어온 양") };
const INCIDENT_LINES = [[TONE.plain, ""], [TONE.heat, "6 3"], [TONE.cpu, "2 2"], [TONE.memory, "9 3 2 3"]];
const INCIDENT_DISKS = { "disk-replaced": t("디스크 교체됨"), "disk-taken-out": t("디스크를 빼냄"), "disk-well": t("디스크가 다시 정상") };

let incidentList = null; // the last answer with the list
let incidentTrouble = ""; // why there is none
let incidentDays = 92;
let incidentWords = "";
let [incidentKind, incidentServer, incidentUrgent, incidentOpen] = ["", "", false, ""];
let incidentAll = false;
let incidentAway = false; // whether what was put out of sight is shown all the same
let incidentClearing = ""; // why that did not work
const incidentWordsOf = new WeakMap(); // the row of a list -> everything in it in which somebody may look for a word
let incidentDrawn = []; // from what the list on the screen was made
let incidentName = ""; // the report that is open, or is being opened
let incidentBack = "report"; // the screen whose list leads back
let incidentData = null;
let incidentFacts = null;
let incidentFactsTrouble = "";
let incidentTurn = 0; // an answer about a report that was left comes too late
let incidentWide = true;
let incidentDrafts = {}; // what somebody typed and is not saved yet: {field: {text, rev}}
let incidentClash = {}; // what somebody else wrote meanwhile
let incidentChoice = {}; // which other troubles were switched and are not saved yet
let incidentSaving = null;
let incidentTimer = 0;
let incidentSaid = ["", ""]; // how the last saving went

// --- words ------------------------------------------------------------------------------------------

// By the clock of the servers, wherever the reader sits.
function incidentClock(seconds, how) {
  const date = new Date(seconds * 1000);
  if (!Number.isFinite(seconds) || Number.isNaN(date.getTime())) return "–";
  try {
    return date.toLocaleString(how.locale || LOCALE, { hourCycle: "h23", ...how, timeZone: (incidentData || incidentList)?.zone || undefined });
  } catch (error) {
    return date.toLocaleString(how.locale || LOCALE, { hourCycle: "h23", ...how }); // A zone that this browser does not know.
  }
}

const incidentDay = (seconds) => incidentClock(seconds, { year: "numeric", month: "long", day: "numeric" });
const incidentHour = (seconds) => incidentClock(seconds, { hour: "2-digit", minute: "2-digit" });
const incidentWhen = (seconds) => incidentClock(seconds, { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" });
const incidentFull = (seconds) => incidentClock(seconds, { year: "numeric", month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" });
// The way a field for a time wants it: 2026-12-25T14:20
const incidentField = (seconds) => incidentClock(seconds, { locale: "sv-SE", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" }).replace(" ", "T");
const incidentLasted = (seconds) => (Number.isFinite(seconds) ? formatSpan(seconds < 86400 ? seconds : Math.round(seconds / 3600) * 3600) || t("1분 미만") : "–");
const incidentFor = (seconds) => (seconds < 60 ? t("방금 시작됨") : t`${incidentLasted(seconds)}째 이어짐`);

const incidentTitle = (row) => fromServer(troubleTitle({ title: String(row.title || row.kind), server: row.server }));
const incidentPlace = (row) => (row.server ? shownName(row.server) : "");
const incidentEnd = (rows) => (rows.every(({ ended }) => ended) ? Math.max(...rows.map(({ ended }) => ended)) : null);
const incidentBegin = (rows) => Math.min(...rows.map(({ since }) => since));
// The last of it was over when D-aquila came back. Between "ended", when it was last seen, and "latest" nobody looked.
const incidentUnseen = (rows) => {
  const [ended, latest] = [incidentEnd(rows), Math.max(...rows.map((row) => row.latest || 0))];
  return ended && latest > ended ? { ended, latest } : null;
};

// Many troubles of one kind are "서버 꺼짐: gpu01–12", single ones keep their own words.
function incidentTogether(rows, most = 3) {
  const kinds = Map.groupBy ? Map.groupBy(rows, ({ kind }) => kind) : rows.reduce((map, row) => map.set(row.kind, [...(map.get(row.kind) || []), row]), new Map());
  const words = [...kinds].sort((a, b) => b[1].length - a[1].length).flatMap(([kind, same]) => {
    const names = [...new Set(same.map(({ server }) => server).filter(Boolean))];
    if (same.length < 2 || !names.length) return [...new Set(same.map(incidentTitle))];
    return [`${REPORT_TROUBLES[kind] || incidentTitle(same[0])}: ${incidentNames(names)}`];
  });
  return words.length > most ? t`${words.slice(0, most).join(", ")} 외 ${words.length - most}건` : words.join(", ");
}

function incidentNames(names) {
  const runs = reportNames(names).split(", ");
  return runs.length > 6 ? t`${runs.slice(0, 6).join(", ")} 등 ${names.length}대` : runs.join(", ");
}

const incidentText = (field) => String(incidentDrafts[field]?.text ?? incidentData.written?.texts[field]?.text ?? "");
const incidentOwnTitle = () => incidentTogether(incidentData.rows, 2);
const incidentWriter = () => incidentText("writer") || incidentData.cover.person || incidentData.written?.first.by || incidentData.reader;
const incidentEmpty = () => ["cause", "done", "prevent"].filter((field) => !incidentText(field).trim());

// --- the list ---------------------------------------------------------------------------------------

function buildIncidents(host) {
  if (host.firstChild) return;
  host.innerHTML = `
    <div id="incidentList">
      <div class="report-bar">
        <input type="search" id="incidentSearch" class="incident-search" placeholder="${t("서버나 장애 이름으로 찾기")}" aria-label="${t("장애 찾기")}" />
        <select id="incidentKind" class="incident-kind" aria-label="${t("장애의 종류")}"></select>
        <select id="incidentServer" class="incident-kind" aria-label="${t("서버")}"></select>
        <select id="incidentOpen" class="incident-kind" aria-label="${t("지금 있는지, 끝났는지")}">
          <option value="">${t("지금 있는 것과 끝난 것")}</option><option value="now">${t("지금 있는 것만")}</option><option value="over">${t("끝난 것만")}</option>
        </select>
        <label class="incident-urgent"><input type="checkbox" id="incidentUrgent" />${t("급한 장애만")}</label>
        <div class="segmented" id="incidentSpans" role="group" aria-label="${t("얼마나 전까지 볼지")}"></div>
      </div>
      <div class="incident-rows" id="troublesNow"></div>
      <div class="incident-rows" id="incidentRows" aria-live="polite"></div>
    </div>
    <div id="incidentSheet" hidden>
      <div class="report-bar">
        <button class="ghost-action" type="button" id="incidentBack">${t("‹ 장애 목록")}</button>
        <span class="incident-saved" id="incidentSaved" role="status"></span>
        <div class="report-doings">
          <button class="ghost-action" type="button" id="incidentNext" hidden></button>
          <span class="incident-link" id="incidentLink"></span><button class="ghost-action" type="button" id="incidentCopy" title="${t("이 보고서를 여는 주소입니다. D-aquila에 로그인할 수 있는 사람만 볼 수 있습니다.")}">${t("링크 복사")}</button>
          <button class="primary-action" type="button" id="incidentPrint" title="${t("인쇄 창에서 'PDF로 저장'을 고르면 파일이 됩니다.")}">${t("인쇄 · PDF")}</button>
        </div>
      </div>
      <div class="incident-care screen-only" id="incidentCare" role="status"></div>
      <div class="incident-desk">
        <article class="report-paper incident-paper" id="incidentPaper"></article>
        <aside class="incident-side" id="incidentNear"></aside>
      </div>
    </div>`;
  incidentDrawn = [];
  element("incidentSearch").addEventListener("input", ({ target }) => { incidentWords = target.value.trim().toLowerCase(); drawIncidentRows(); });
  element("incidentKind").addEventListener("change", ({ target }) => { incidentKind = target.value; drawIncidentRows(); });
  element("incidentServer").addEventListener("change", ({ target }) => { incidentServer = target.value; drawIncidentRows(); });
  element("incidentOpen").addEventListener("change", ({ target }) => { incidentOpen = target.value; drawIncidentRows(); });
  element("incidentUrgent").addEventListener("change", ({ target }) => { incidentUrgent = target.checked; drawIncidentRows(); });
  element("incidentSpans").addEventListener("click", ({ target }) => {
    if (!target.dataset.days) return;
    incidentDays = Number(target.dataset.days);
    loadIncidents();
  });
  element("incidentRows").addEventListener("click", ({ target }) => {
    const button = target.closest("button");
    if (button?.dataset.incident) openIncident(button.dataset.incident);
    if (button?.id === "incidentMore") { incidentAll = true; drawIncidentRows(); }
    if (button?.id === "incidentRetry") loadIncidents();
    if (button?.id === "incidentAway") { incidentAway = !incidentAway; drawIncidentRows(); }
    if (button?.id === "incidentClear") clearIncidents(incidentList.now);
    if (button?.id === "incidentUnclear") clearIncidents(0);
  });
  element("incidentBack").addEventListener("click", closeIncident);
  element("incidentPrint").addEventListener("click", printIncident);
  element("incidentCopy").addEventListener("click", copyIncidentLink);
  element("incidentNext").addEventListener("click", () => {
    const field = incidentFieldOf(incidentEmpty()[0]);
    field?.scrollIntoView({ block: "center" });
    field?.focus({ preventScroll: true });
  });
  followIncidentPaper(element("incidentPaper"));
  element("incidentCare").addEventListener("click", pressIncidentCare);
  element("incidentNear").addEventListener("change", ({ target }) => {
    incidentChoice[target.value] = target.checked;
    saveIncident();
  });
}

async function loadIncidents() {
  const days = incidentDays;
  drawIncidentSpans();
  try {
    const answer = await apiGet(`/api/incidents?days=${days}`, 20000);
    if (days !== incidentDays) return;
    [incidentList, incidentTrouble] = [answer, ""];
  } catch (error) {
    if (days !== incidentDays) return;
    incidentTrouble = error.message;
  }
  drawIncidentRows();
}

// Out of sight is what was over when this list came. What ended since then nobody has seen yet.
async function clearIncidents(until) {
  const buttons = ["incidentClear", "incidentUnclear"].map(element).filter(Boolean);
  buttons.forEach((button) => { button.disabled = true; });
  try {
    const { cleared } = await apiPost("/api/problems/clear", { until });
    [incidentList, incidentAway, incidentClearing] = [{ ...incidentList, cleared }, false, ""];
  } catch (error) {
    incidentClearing = error.message;
    buttons.forEach((button) => { button.disabled = false; });
  }
  drawIncidentRows();
}

function drawIncidentSpans() {
  put("incidentSpans", Object.entries(INCIDENT_SPANS).map(([days, name]) => `<button type="button" data-days="${days}" aria-pressed="${Number(days) === incidentDays}">${name}</button>`).join(""));
}

// What began at the same time is one line, and so is what stands in one report.
function incidentGroups(rows) {
  const groups = new Map();
  rows.slice().sort((a, b) => a.since - b.since).forEach((row) => {
    const name = row.report?.id || row.event || row.id;
    if (groups.has(name)) groups.get(name).rows.push(row);
    else groups.set(name, { id: name, report: row.report, rows: [row] });
  });
  return [...groups.values()].map((group) => ({ ...group, begin: group.rows[0].since, ended: incidentEnd(group.rows) }));
}

// What of it goes on, or is over: 11 of 12 servers that went off together may be back. The report is still the one about all of them.
function incidentPart(group, over) {
  const rows = group.rows.filter(({ ended }) => !!ended === over);
  return { ...group, rows, begin: rows[0]?.since, ended: over ? incidentEnd(rows) : null, left: over ? group.rows.length - rows.length : 0 };
}

function incidentRow({ id, rows, report, begin, ended, left }) {
  const seconds = (ended || incidentList.now) - begin;
  const about = [report ? t`${report.by} 님이 보고서를 씀` : "", rows.length > 1 ? t`함께 시작된 장애 ${rows.length}건` : fromServer(rows[0].detail), left ? t`함께 시작된 장애 ${left}건은 아직 이어짐` : ""].filter(Boolean).join(" · ");
  return `
    <button class="incident-row ${ended ? "ok" : rows.some(({ urgent }) => urgent) ? "bad" : "warn"}" type="button" data-incident="${escapeHtml(id)}">
      <i></i>
      <span class="incident-what"><strong>${escapeHtml(incidentTogether(rows))}</strong><small>${escapeHtml(about)}</small></span>
      <span class="incident-since">${escapeHtml(incidentFull(begin))}<small>${ended ? escapeHtml(incidentUnseen(rows) ? t`${incidentLasted(seconds)} 이상` : t`${incidentLasted(seconds)} 동안`) : `<b>${escapeHtml(incidentFor(seconds))}</b>`}</small></span>
      <span class="incident-go">${report ? t("보고서 열기") : can("alerts.care") ? t("보고서 쓰기") : t("보고서 보기")} ›</span>
    </button>`;
}

// What the bar above the list asks for. textsOf gives everything in which somebody may look for a word. To translate thousands of rows takes long, so
// it is asked only when there is a word.
function isSought({ kind, server, urgent }, textsOf) {
  if ((incidentKind && kind !== incidentKind) || (incidentServer && !(server && oneName(server) === incidentServer)) || (incidentUrgent && !urgent)) return false;
  if (!incidentWords) return true;
  const all = textsOf().filter(Boolean).join("\n").toLowerCase();
  return incidentWords.split(/\s+/).every((word) => all.includes(word));
}

function isSoughtIncident(row) {
  return isSought(row, () => {
    if (!incidentWordsOf.has(row)) incidentWordsOf.set(row, [incidentTitle(row), row.title, row.place, row.server, incidentPlace(row), row.detail, fromServer(row.detail), REPORT_TROUBLES[row.kind], row.report?.by]);
    return incidentWordsOf.get(row);
  });
}
const incidentIsSearched = () => !!(incidentKind || incidentServer || incidentUrgent || incidentWords);

function fillChoice(id, value, all, names) {
  const known = names.has(value) ? value : "";
  const options = [...names].sort((a, b) => a[1].localeCompare(b[1], LOCALE, { numeric: true })).map(([key, name]) => `<option value="${escapeHtml(key)}">${escapeHtml(name)}</option>`);
  put(id, `<option value="">${all}</option>${options.join("")}`);
  element(id).value = known;
  return known;
}

function drawIncidentChoices() {
  const rows = [...(incidentList?.rows || []), ...(onTroublesPage() ? presentTroubles() : [])];
  incidentKind = fillChoice("incidentKind", incidentKind, t("모든 종류"), new Map(rows.filter(({ kind }) => kind).map(({ kind }) => [kind, REPORT_TROUBLES[kind] || kind])));
  incidentServer = fillChoice("incidentServer", incidentServer, t("모든 서버와 장비"), new Map(rows.filter(({ server }) => server).map(({ server }) => [oneName(server), shownName(server)])));
}

function drawIncidentRows() {
  const here = onTroublesPage();
  drawIncidentChoices();
  put("troublesNow", here && incidentOpen !== "over" ? troublesNow() : "");
  // The page of the troubles is drawn every 15 seconds, and thousands of rows would hold a slow PC each time.
  const from = [incidentList, incidentTrouble, incidentAll, here, incidentOpen, incidentKind, incidentServer, incidentUrgent, incidentWords, incidentAway, incidentClearing];
  if (from.every((one, index) => one === incidentDrawn[index])) return;
  incidentDrawn = from;
  if (here && incidentOpen === "now") {
    put("incidentRows", "");
    return;
  }
  if (!incidentList) {
    put("incidentRows", incidentTrouble
      ? careRow({ tone: "bad", title: t("장애 목록을 불러오지 못했습니다"), detail: incidentTrouble, after: `<button class="ghost-action" type="button" id="incidentRetry">${t("다시 시도")}</button>` })
      : careRow({ tone: "off", title: t("확인하는 중"), detail: t("잠시만 기다리세요.") }));
    return;
  }
  // What goes on stands above already on the page of the troubles.
  const all = incidentGroups(incidentList.rows);
  const asked = here || incidentOpen ? all.map((group) => incidentPart(group, here || incidentOpen === "over")) : all;
  const groups = asked.filter(({ rows }) => rows.some(isSoughtIncident));
  const open = groups.filter(({ ended }) => !ended).reverse();
  const past = groups.filter(({ ended }) => ended).reverse();
  // Only the page of the troubles can be cleared. In the reports stands everything.
  const cleared = here ? incidentList.cleared : null;
  const left = cleared ? past.filter(({ ended, rows }) => ended > cleared.until || rows.some(({ id }) => cleared.kept?.includes(id))) : past;
  const over = incidentAway ? past : left;
  const shown = incidentAll ? over : over.slice(0, INCIDENT_ROWS);
  const part = (title, rows) => (rows.length ? `<h2>${title} <span>${rows.length}</span></h2>${rows.map(incidentRow).join("")}` : "");
  put("incidentRows", [
    incidentTrouble && careRow({ tone: "warn", title: t("새 목록을 불러오지 못해 전에 불러온 목록을 보여 드립니다"), detail: incidentTrouble }),
    part(t("이어지고 있는 장애"), open), over.length ? `<div class="incident-over"><h2>${t("끝난 장애")} <span>${over.length}</span></h2>${here && left.length && !incidentIsSearched() && can("admin.manage") ? `<button class="ghost-action" type="button" id="incidentClear" title="${t("끝난 장애를 모든 사람의 이 목록에서 치웁니다. 기록은 지우지 않으므로 리포트에는 그대로 나오고, 언제든지 다시 볼 수 있습니다.")}">${t("목록 비우기")}</button>` : ""}</div>${shown.map(incidentRow).join("")}` : "",
    over.length > shown.length && `<button class="more-events" type="button" id="incidentMore">${t`나머지 ${over.length - shown.length}건 보기`}</button>`,
    !groups.length && past.length === left.length && (incidentIsSearched() || (incidentOpen && !here)
      ? careRow({ tone: "off", title: t("찾는 장애가 없습니다"), detail: t("다른 말로 찾거나 기간을 늘려 보세요.") })
      : careRow({ tone: "ok", title: here ? t("이 기간에 끝난 장애가 없습니다") : t("이 기간에는 장애가 없었습니다"), detail: t("장애가 생기면 여기에 나오고, 누르면 보고서가 거의 다 쓰인 채로 열립니다.") })),
    here && incidentClearing && `<p class="form-error" role="alert">${escapeHtml(incidentClearing)}</p>`,
    past.length > left.length && incidentClearedRow(past.length - left.length, cleared),
    incidentList.more > 0 && `<p class="report-note">${t`장애가 너무 많아서 오래된 ${incidentList.more}건은 빠졌습니다. 기간을 줄이면 빠짐없이 나옵니다.`}</p>`
  ].filter(Boolean).join(""));
}

// Nothing is lost, and everybody can see that and how to get it back.
function incidentClearedRow(count, { by, at }) {
  return careRow({
    tone: "off", title: t`치워 둔 장애 ${count}건`, detail: t`${by || "D-aquila"} 님이 ${incidentWhen(at)}에 목록을 비웠습니다. 기록과 리포트에는 그대로 있습니다.`,
    after: `<button class="ghost-action" type="button" id="incidentAway">${incidentAway ? t("치운 장애 숨기기") : t("치운 장애 보기")}</button>${can("admin.manage") ? `<button class="ghost-action" type="button" id="incidentUnclear">${t("목록에 다시 넣기")}</button>` : ""}`
  });
}

// --- opening and leaving a report -------------------------------------------------------------------

// Also from the lists of troubles and from the logs. The address shows it, so that it can be sent to others and the way back works.
function openIncident(name) {
  if (!can("ops.view")) return;
  if (name !== incidentName) {
    if (incidentHasDrafts() && !window.confirm(t("저장하지 못한 내용이 있습니다. 이 보고서를 닫으면 사라집니다. 닫을까요?"))) return;
    // From one report to the next the list stays the one from which the first was opened. The way back through the browser has closed the first already.
    if (!incidentName && !(currentView === "report" && element("incidentSheet")?.hidden === false)) incidentBack = currentView === "report" ? "report" : "troubles";
    forgetIncident();
    incidentName = name;
  }
  reportKind = "incident";
  openView("report");
  window.scrollTo(0, 0);
}

function forgetIncident() {
  clearTimeout(incidentTimer);
  incidentTurn += 1;
  [incidentName, incidentData, incidentFacts, incidentFactsTrouble, incidentSaid] = ["", null, null, "", ["", ""]];
  [incidentDrafts, incidentClash, incidentChoice] = [{}, {}, {}];
}

// What was typed is saved first. Only what could not be saved is asked about.
async function mayLeaveIncident() {
  if (incidentHasDrafts()) await saveIncident();
  return !incidentHasDrafts() || window.confirm(t("저장하지 못한 내용이 있습니다. 이 보고서를 닫으면 사라집니다. 닫을까요?"));
}

async function closeIncident() {
  if (!(await mayLeaveIncident())) return;
  tellAddress();
  forgetIncident();
  if (incidentBack === "report") showIncidents(REPORT_KINDS.get("incident").host);
  else openView("troubles");
}

function showIncidents(host) {
  buildIncidents(host);
  if (element("incidentList").parentElement !== host) host.prepend(element("incidentList")); // It was on the page of the troubles.
  element("incidentList").hidden = !!incidentName;
  element("incidentSheet").hidden = !incidentName;
  if (!incidentName) {
    drawIncidentRows();
    loadIncidents();
    return;
  }
  drawIncident();
  loadIncident();
}

async function loadIncident() {
  const [turn, before] = [++incidentTurn, incidentData];
  try {
    const answer = await apiGet(`/api/incidents/${incidentName}`, 20000);
    if (turn !== incidentTurn) return;
    if (incidentData === before) takeIncident(answer); // Otherwise something was saved meanwhile, which this answer does not know yet.
  } catch (error) {
    if (turn !== incidentTurn) return;
    if (incidentData) sayIncident("bad", error.message);
    else put("incidentPaper", `<div class="care-rows">${careRow({ tone: "bad", title: t("보고서를 불러오지 못했습니다"), detail: error.message })}</div>`);
    return;
  }
  await loadIncidentFacts(turn);
}

// The logs, the graphs and Slurm take a moment. The paper can be read and written meanwhile.
async function loadIncidentFacts(turn = incidentTurn) {
  const name = incidentName;
  incidentFactsTrouble = "";
  try {
    const answer = await apiGet(`/api/incidents/${name}/facts`, 90000);
    if (turn !== incidentTurn || name !== incidentName) return;
    incidentFacts = answer;
  } catch (error) {
    if (turn !== incidentTurn || name !== incidentName) return;
    incidentFactsTrouble = error.message;
  }
  drawIncident();
}

// A trouble that stands in the report about another one leads to that one.
function takeIncident(answer) {
  const other = answer.id !== incidentName;
  incidentData = answer;
  incidentName = answer.id;
  if (other && currentView === "report" && reportKind === "incident") tellAddress(true);
  drawIncident();
}

// Others write as well, and a trouble that goes on has news.
async function renewIncident() {
  if (document.hidden || currentView !== "report" || reportKind !== "incident" || !incidentData || incidentSaving || incidentHasDrafts()) return;
  const [name, turn, before] = [incidentName, incidentTurn, incidentData];
  try {
    const answer = await apiGet(`/api/incidents/${name}`, 20000);
    // What was saved meanwhile is not in this answer yet.
    if (turn !== incidentTurn || incidentData !== before || incidentSaving || incidentHasDrafts()) return;
    const more = answer.rows.map(({ id, ended }) => `${id}${ended}`).join() !== incidentData.rows.map(({ id, ended }) => `${id}${ended}`).join();
    takeIncident(answer);
    if (more) loadIncidentFacts(turn);
  } catch (error) { /* The next time. What stands there is still right. */ }
}
setInterval(renewIncident, 30000);

// --- saving -----------------------------------------------------------------------------------------

const incidentHasDrafts = () => Object.keys(incidentDrafts).length + Object.keys(incidentChoice).length > 0;

function sayIncident(tone, text) {
  incidentSaid = [tone, text];
  const box = element("incidentSaved");
  if (!box) return;
  box.className = `incident-saved ${tone}`;
  box.textContent = text;
}

const incidentPay = () => ({
  texts: Object.fromEntries(Object.entries(incidentDrafts).filter(([field]) => !incidentClash[field])),
  together: { ...incidentChoice }
});

// One after the other: what is typed while an answer is on its way goes with the next one. more: lines to add or to take away.
async function saveIncident(more = {}) {
  clearTimeout(incidentTimer);
  while (incidentSaving) await incidentSaving;
  const sent = incidentPay();
  if (!incidentData?.may || !(Object.keys(sent.texts).length + Object.keys(sent.together).length + Object.keys(more).length)) return true;
  const name = incidentName;
  sayIncident("", t("저장하는 중"));
  let done = false;
  const work = (async () => {
    try {
      const { clash, report } = await apiPost(`/api/incidents/${name}`, { ...sent, ...more });
      if (name !== incidentName) return;
      Object.entries(sent.texts).forEach(([field, { text }]) => {
        if (clash[field]) incidentClash[field] = clash[field];
        else if (incidentDrafts[field]?.text === text) delete incidentDrafts[field];
        else if (incidentDrafts[field]) incidentDrafts[field].rev = report.written?.texts[field]?.rev ?? 0;
      });
      Object.entries(sent.together).forEach(([id, on]) => { if (incidentChoice[id] === on) delete incidentChoice[id]; });
      const others = report.rows.map(({ id }) => id).join() !== incidentData.rows.map(({ id }) => id).join();
      done = true;
      takeIncident(report);
      sayIncident(Object.keys(clash).length ? "bad" : "ok", Object.keys(clash).length ? t("다른 사람이 같은 칸을 고쳤습니다. 아래에서 고르세요.") : t`${incidentHour(Date.now() / 1000)}에 저장했습니다`);
      if (others) loadIncidentFacts();
    } catch (error) {
      if (name !== incidentName) return;
      sayIncident("bad", t`저장하지 못했습니다: ${error.message}`);
      incidentTimer = setTimeout(saveIncident, 15000);
    }
  })();
  incidentSaving = work;
  await work;
  incidentSaving = null;
  return done;
}

window.addEventListener("beforeunload", (event) => {
  if (incidentHasDrafts()) event.preventDefault();
});

const incidentFieldOf = (name) => (name ? element("incidentPaper").querySelector(`[data-field="${name}"]`) : null);

function followIncidentPaper(paper) {
  paper.addEventListener("input", ({ target }) => {
    const field = target.dataset.field;
    if (!field) return;
    incidentDrafts[field] = { text: target.value, rev: incidentDrafts[field]?.rev ?? incidentData.written?.texts[field]?.rev ?? 0 };
    drawIncidentNext();
    sayIncident("", t("적는 중"));
    clearTimeout(incidentTimer);
    incidentTimer = setTimeout(saveIncident, 1500);
  });
  paper.addEventListener("keydown", (event) => { if (event.key === "Enter" && event.target.dataset.field === "title") event.preventDefault(); });
  paper.addEventListener("change", ({ target }) => { if (target.dataset.field) saveIncident(); });
  paper.addEventListener("submit", (event) => {
    event.preventDefault();
    addIncidentLine(event.target);
  });
  paper.addEventListener("click", ({ target }) => {
    const button = target.closest("button");
    if (!button) return;
    const { line, clash, field, incident, incidentThen } = button.dataset;
    if (line) saveIncident({ remove: [line] });
    if (clash) settleIncident(clash, field);
    if (incident) openIncident(incident);
    if (incidentThen) showMoment(Number(incidentThen), incidentTogether(incidentData.rows, 1), "cpu");
  });
}

// Two people wrote into the same field. Nothing is thrown away before somebody says so.
function settleIncident(how, field) {
  const [theirs, mine] = [incidentClash[field], incidentDrafts[field]];
  delete incidentClash[field];
  if (theirs && mine && how !== "theirs") incidentDrafts[field] = { text: how === "both" ? `${theirs.text}\n${mine.text}` : mine.text, rev: theirs.rev };
  else delete incidentDrafts[field];
  incidentFieldOf(field).value = incidentText(field); // Not only when the cursor has left it.
  drawIncident();
  saveIncident();
}

// The name is made here, so that a line whose answer got lost is not added twice.
async function addIncidentLine(form) {
  const text = form.elements.text.value.trim();
  if (!text || !form.elements.when.value) return;
  form.dataset.line ||= Array.from(crypto.getRandomValues(new Uint8Array(12)), (number) => (number % 36).toString(36)).join("");
  const button = form.querySelector("button");
  button.disabled = true;
  const done = await saveIncident({ add: [{ id: form.dataset.line, when: form.elements.when.value.slice(0, 16), text }] });
  button.disabled = false;
  if (!done) return;
  delete form.dataset.line;
  form.elements.text.value = "";
  form.elements.text.focus();
}

// Without https a page may not use the clipboard by itself. What is selected can always be copied.
function copyIncidentLink({ currentTarget: button }) {
  const link = element("incidentLink");
  link.textContent = window.location.href;
  window.getSelection().selectAllChildren(link);
  button.textContent = document.execCommand("copy") ? t("복사했습니다") : t("Ctrl+C를 누르세요");
  setTimeout(() => { button.textContent = t("링크 복사"); }, 3000);
}

async function printIncident() {
  if (!incidentData) return;
  await saveIncident();
  if (!incidentFacts && !incidentFactsTrouble) {
    sayIncident("", t("로그와 그래프를 기다리는 중입니다. 곧 인쇄 창이 열립니다."));
    const until = Date.now() + 60000;
    while (!incidentFacts && !incidentFactsTrouble && Date.now() < until) await new Promise((done) => { setTimeout(done, 300); });
    sayIncident("", "");
  }
  window.print();
}

// --- the paper --------------------------------------------------------------------------------------

// Each part is drawn by itself, so that a field in which somebody types is never touched.
const INCIDENT_PARTS = {
  head: incidentHead, short: incidentShort, did: incidentDid, course: incidentCourse, words: null, around: incidentAround, before: incidentBefore, servers: incidentServers, foot: incidentFoot
};

function drawIncident(wide) {
  const paper = element("incidentPaper");
  if (!paper || !incidentName) return;
  if (!incidentData) {
    put("incidentPaper", `<div class="report-wait"><span role="status">${t("보고서를 여는 중입니다")}</span></div>`);
    return;
  }
  incidentWide = wide ?? paper.clientWidth >= 600;
  if (!paper.querySelector("[data-part]")) {
    const { may } = incidentData;
    put("incidentPaper", `
      ${may ? `<div class="incident-title screen-only"><textarea data-field="title" rows="1" maxlength="200" aria-label="${t("보고서의 제목")}"></textarea></div>` : ""}
      ${Object.keys(INCIDENT_PARTS).map((name) => `<div data-part="${name}"></div>${name === "course" && may ? incidentLineForm() : ""}`).join("")}`);
    paper.querySelector('[data-part="words"]').innerHTML = incidentWordsForm(may);
  }
  Object.entries(INCIDENT_PARTS).forEach(([name, draw]) => {
    if (!draw) return;
    const box = paper.querySelector(`[data-part="${name}"]`);
    let html = "";
    try {
      html = draw(incidentData, incidentFacts);
    } catch (error) {
      console.error(error); // One strange value must not take the rest of the paper with it.
    }
    if (written.get(box) !== html) box.innerHTML = html;
    written.set(box, html);
  });
  fillIncidentWords(paper);
  drawIncidentNear();
  drawIncidentNext();
  drawIncidentCare();
  showReportPages(currentView === "report");
}

const incidentChapter = (title, body) => (body ? `<section class="report-chapter"><h2>${title}</h2>${body}</section>` : "");

function incidentHead({ rows, cluster, cover, now, may }) {
  const open = !incidentEnd(rows);
  const about = [[t("클러스터", "one"), cover.customer ? cluster : ""], [t("작성"), [cover.company, incidentWriter()].filter(Boolean).join(" · ")], [t("연락처"), cover.phone], [t("작성한 날"), incidentDay(now)]];
  return `
    <header class="incident-head">
      <p>${escapeHtml([cover.customer || cluster, open ? t("장애 보고서 (중간 보고)") : t("장애 보고서")].filter(Boolean).join(" · "))}</p>
      <h1 class="${may ? "print-only" : ""}">${escapeHtml(incidentText("title") || incidentOwnTitle())}</h1>
      <dl>${about.filter(([, value]) => value).map(([name, value]) => `<div><dt>${name}</dt><dd>${escapeHtml(value)}</dd></div>`).join("")}</dl>
    </header>`;
}

function incidentShort({ rows, now }) {
  const [begin, end] = [incidentBegin(rows), incidentEnd(rows)];
  const places = [...new Set(rows.map(({ server }) => server).filter(Boolean))];
  const left = rows.filter(({ ended }) => !ended).length;
  const kinds = [...new Set(rows.map(({ kind }) => kind))].map((kind) => rows.find((row) => row.kind === kind));
  const means = kinds.map(({ title, detail }) => aboutProblem({ title, detail }).means).filter(Boolean);
  const behind = [...new Set(rows.map((row) => row.behind).filter(Boolean))]; // Who lost the connection.
  const unseen = incidentUnseen(rows);
  const lines = [
    [t("무엇"), incidentTogether(rows, 4)], [t("어디"), places.length ? incidentNames(places) : ""], [t("연결된 장비"), behind.length ? incidentNames(behind) : ""], [t("언제"), `${incidentFull(begin)} ~ ${!end ? t("지금도 이어짐") : incidentDay(begin) === incidentDay(end) ? incidentHour(end) : incidentFull(end)}`],
    [t("얼마나"), end ? incidentLasted(end - begin) : t`${incidentLasted(now - begin)} (${incidentFull(now)}까지)`]
  ];
  return incidentChapter(t("요약"), `
    <div class="report-verdict ${end ? "ok" : "bad"}">${careMark(end ? "ok" : "bad")}<div><strong>${end ? t("해결되었습니다.") : t("아직 이어지고 있습니다.")}</strong>
      ${end ? "" : `<p>${left < rows.length ? t`장애 ${rows.length}건 가운데 ${left}건이 남아 있습니다.` : ""} ${t`${incidentFull(now)}까지 알게 된 것을 적은 중간 보고입니다.`}</p>`}</div></div>
    <dl class="report-words incident-short">${lines.filter(([, value]) => value).map(([name, value]) => `<div><dt>${name}</dt><dd>${escapeHtml(value)}</dd></div>`).join("")}</dl>
    ${unseen ? `<p class="report-note">${escapeHtml(t`D-aquila가 꺼져 있는 동안 끝나서 언제 끝났는지 정확히 알 수 없습니다. ${incidentFull(unseen.ended)}에는 이어지고 있었고 ${incidentFull(unseen.latest)}에는 끝나 있었습니다. 길이는 앞의 시각까지만 셉니다.`)}</p>` : ""}
    ${reportSay(...means.slice(0, 2).map(escapeHtml))}`);
}

const incidentAtOnce = (one, other) => one === other || (one && other && Math.abs(one - other) <= INCIDENT_TOGETHER);

// Rows with the same kind, begin and end are one line: a power failure takes a whole rack with it.
function incidentLikes(rows) {
  const lines = [];
  rows.forEach((row) => {
    const line = row.server && lines.find(([first]) => first.server && first.kind === row.kind && incidentAtOnce(first.since, row.since) && incidentAtOnce(first.ended, row.ended));
    if (line) line.push(row);
    else lines.push([row]);
  });
  return lines;
}

function incidentDid({ rows, now }, facts) {
  const lines = incidentLikes(rows);
  const away = rows.filter(({ kind }) => ["node.down", "server.down"].includes(kind));
  const names = [...new Set(away.map(({ server }) => server).filter(Boolean))];
  const longest = Math.max(...away.map(({ since, ended }) => (ended || now) - since));
  const storage = rows.filter(({ kind }) => kind === "storage.down").length;
  const jobs = facts?.jobs;
  const many = facts?.server_count > 0;
  const words = [
    names.length > 1 && t`서버 ${names.length}대가 멈췄고, 가장 길게는 ${incidentLasted(longest)} 동안 멈췄습니다.`,
    storage > 0 && t("저장소가 답하지 않는 동안 그곳의 파일을 쓰던 프로그램은 기다리거나 실패했을 수 있습니다."),
    jobs && jobs.bad_count > 0 && t`그동안 돌던 작업 ${jobs.ran}개 가운데 ${jobs.bad_count}개가 실패로 끝났습니다.`,
    jobs && !jobs.bad_count && (jobs.ran ? t`그동안 돌던 작업 ${jobs.ran}개 가운데 실패로 끝난 것은 없습니다.` : many ? t("그동안 이 서버에서 돌던 작업은 없습니다.") : t("그동안 돌던 작업은 없습니다.")),
    jobs?.waited > 0 && t`차례를 기다린 작업은 ${jobs.waited}개이고 가장 길게는 ${incidentLasted(jobs.waited_longest)} 동안 기다렸습니다. 장애가 없었어도 기다렸을 수 있습니다.`,
    jobs?.cut && t("작업은 처음 3일만 셌습니다.")
  ].filter(Boolean);
  const table = lines.length < 2 ? "" : reportTable([
    [t("무엇"), (same) => escapeHtml(REPORT_TROUBLES[same[0].kind] || same[0].kind)],
    [t("어디"), (same) => (same[0].server ? `${escapeHtml(incidentNames(same.map(({ server }) => server)))}${same.length > 1 ? ` <small>${t`${new Set(same.map(({ server }) => server)).size}대`}</small>` : ""}` : escapeHtml(incidentTitle(same[0]))), "wide"],
    [t("언제부터"), (same) => incidentWhen(incidentBegin(same))], [t("언제까지"), (same) => (same[0].ended ? incidentWhen(incidentEnd(same)) + (incidentUnseen(same) ? ` ~<br>${incidentWhen(incidentUnseen(same).latest)}` : "") : reportSign(["bad", t("이어짐")]))],
    [t("얼마나"), (same) => incidentLasted((incidentEnd(same) || now) - incidentBegin(same)), "number"]
  ], lines.slice(0, 24), { most: Infinity }) + (lines.length > 24 ? `<p class="report-note">${t`모두 ${lines.length}가지 가운데 24가지만 적었습니다.`}</p>` : "");
  const bad = !jobs?.bad.length ? "" : reportPart(t("실패로 끝난 작업"), reportTable([
    [t("작업", "one"), ({ id }) => escapeHtml(id)], [t("계정"), ({ user }) => escapeHtml(user)], [t("파티션"), ({ partition }) => escapeHtml(partition)],
    [t("결과"), ({ state }) => escapeHtml(JOB_STATES[state] || state)], [t("끝난 시각"), ({ ended }) => incidentWhen(ended)], [t("서버"), ({ nodes }) => escapeHtml(nodes), "wide"]
  ], jobs.bad.slice(0, 8), { most: Infinity }), jobs.bad_count > 8 ? t`모두 ${jobs.bad_count}개 가운데 서버 때문에 멈춘 것부터 8개를 적었습니다.` : "");
  return incidentChapter(t("장애의 영향"), words.length || table ? `${words.length ? reportSay(...words.map(escapeHtml)) : ""}${table}${bad}` : "");
}

// --- the course -------------------------------------------------------------------------------------

function incidentStepWords(what, steps, rows) {
  const [{ who, until, plan }] = steps;
  const troubles = [...new Set(steps.map(({ row }) => row))].map((row) => rows[row]);
  const whose = rows.length > troubles.length ? ` (${incidentTogether(troubles, 2)})` : "";
  const ways = [...new Set(steps.map((step) => INCIDENT_WAYS[step.who] || step.who))].join(", ");
  if (INCIDENT_DISKS[what]) return `${INCIDENT_DISKS[what]}: ${who}`;
  return {
    began: () => (rows.length > 1 ? t`시작: ${incidentTogether(troubles)}` : t("시작됨")),
    over: () => (rows.length > 1 && troubles.length < rows.length ? t`해결: ${incidentTogether(troubles)}` : t("모두 해결됨")),
    noticed: () => t("일시적인 문제가 아니라 장애라고 D-aquila가 판단함") + whose,
    told: () => t`알림을 보냄: ${ways}` + whose,
    again: () => t`맡은 사람이 없어 한 번 더 알림: ${ways}` + whose, next: () => t`맡은 사람이 없어 ${who} 님께도 알림` + whose,
    "told-over": () => t`해결되었다는 알림을 보냄: ${ways}` + whose,
    taken: () => t`${who} 님이 맡음` + whose, released: () => t`${who} 님이 맡기를 취소함` + whose,
    paused: () => (plan ? t`계획한 작업 '${plan}' 동안 알림을 멈춤 (${incidentWhen(until)}까지)` : t`${who} 님이 알림을 멈춤 (${incidentWhen(until)}까지)`) + whose
  }[what]?.() || what;
}

const INCIDENT_WAYS = { mail: t("메일", "way"), teams: "Teams", telegram: t("텔레그램"), slack: "Slack", webhook: t("다른 프로그램") };
const INCIDENT_BY_WAY = new Set(["told", "again", "told-over"]);

function incidentCourse({ rows, steps, written: words, may }) {
  const lines = [];
  steps.forEach((step) => {
    // Everybody is told at nearly the same time, through each way. That is one line, and so is a rack that went out.
    const line = lines.find(([first]) => first.what === step.what && first.plan === step.plan && (first.who === step.who || INCIDENT_BY_WAY.has(step.what)) && incidentAtOnce(first.time, step.time));
    if (line) line.push(step);
    else lines.push([step]);
  });
  const own = (words?.lines || []).map((line) => ({ time: line.time, text: line.text, by: line.by, id: line.id }));
  const all = [...lines.map((same) => ({ time: same[0].time, what: same[0].what, text: incidentStepWords(same[0].what, same, rows) })), ...own].sort((a, b) => a.time - b.time);
  // The beginning and the end matter most, and what people wrote is never left out.
  const shown = all.length > INCIDENT_STEPS ? all.filter((line, index) => line.id || index < INCIDENT_STEPS / 2 || index >= all.length - INCIDENT_STEPS / 2) : all;
  let day = "";
  const body = shown.map(({ time, what, text, by, id }) => {
    const today = incidentDay(time);
    const head = today !== day ? `<li class="incident-day">${escapeHtml(today)}</li>` : "";
    day = today;
    return `${head}<li class="${id ? "own" : what}"><time>${incidentHour(time)}</time><span>${escapeHtml(text)}${id ? ` <small>${escapeHtml(by)}</small>` : ""}</span>${id && may ? `<button class="incident-drop screen-only" type="button" data-line="${escapeHtml(id)}" aria-label="${t("이 줄 지우기")}">×</button>` : ""}</li>`;
  }).join("");
  return incidentChapter(t("경과"), `<ol class="incident-course">${body}</ol>${shown.length < all.length ? `<p class="report-note">${t`중간의 ${all.length - shown.length}줄은 뺐습니다.`}</p>` : ""}`);
}

const incidentLineForm = () => `
  <form class="incident-line screen-only">
    <input type="datetime-local" name="when" required aria-label="${t("언제")}" value="${escapeHtml(incidentField(incidentEnd(incidentData.rows) || incidentData.now))}" />
    <input name="text" required maxlength="300" autocomplete="off" aria-label="${t("한 일")}" placeholder="${t("직접 한 일도 적어 두세요. 예: 전원 장치 교체")}" />
    <button class="ghost-action" type="submit">${t("경과에 더하기")}</button>
  </form>`;

// --- what people write ------------------------------------------------------------------------------

const incidentWordsForm = (may) => `
  <section class="report-chapter"><h2>${t("원인과 조치")}</h2>
    ${Object.entries(INCIDENT_FIELDS).map(([name, [title, hint, long]]) => `
      <div class="incident-field${long ? "" : " short"}" data-of="${name}"><h3 id="incident-${name}">${title}</h3>
        <div class="incident-says report-opinion ${may ? "print-only" : ""}"></div>
        ${!may ? "" : long ? `<textarea class="screen-only" data-field="${name}" rows="2" maxlength="4000" aria-labelledby="incident-${name}" placeholder="${escapeHtml(hint)}"></textarea>`
      : `<input class="screen-only" data-field="${name}" maxlength="100" autocomplete="off" aria-labelledby="incident-${name}" placeholder="${escapeHtml(hint)}" />`}
        <div class="incident-clash screen-only"></div><small class="incident-by screen-only"></small>
      </div>`).join("")}
    ${may ? `<div class="incident-field short screen-only" data-of="writer"><h3 id="incident-writer">${t("작성한 사람")}</h3>
        <input data-field="writer" maxlength="100" autocomplete="off" aria-labelledby="incident-writer" /><div class="incident-clash"></div></div>` : ""}
  </section>`;

function fillIncidentWords(paper) {
  const fields = { title: null, writer: null, ...INCIDENT_FIELDS };
  Object.keys(fields).forEach((name) => {
    const field = paper.querySelector(`[data-field="${name}"]`);
    const text = incidentText(name);
    if (field && field.value !== text && !(document.activeElement === field && incidentDrafts[name])) field.value = text;
    const box = paper.querySelector(`[data-of="${name}"]`);
    if (!box) return;
    const said = box.querySelector(".incident-says");
    if (said) said.textContent = text.trim();
    box.classList.toggle("empty", !text.trim());
    const own = incidentData.written?.texts[name];
    const by = box.querySelector(".incident-by");
    if (by) by.textContent = own?.text ? `${own.by} · ${incidentFull(own.time)}` : "";
    const clash = incidentClash[name];
    const choose = (how, words) => `<button class="ghost-action" type="button" data-clash="${how}" data-field="${name}">${words}</button>`;
    box.querySelector(".incident-clash").innerHTML = clash ? `
      <p>${escapeHtml(t`${clash.by} 님이 그사이에 이 칸을 고쳤습니다. 지금 저장된 글:`)}</p><blockquote>${escapeHtml(clash.text) || t("(비어 있음)")}</blockquote>
      <div>${INCIDENT_FIELDS[name]?.[2] && clash.text ? choose("both", t("둘 다 남기기")) : ""}${choose("mine", t("내 글로 바꾸기"))}${choose("theirs", t("저장된 글 그대로 두기"))}</div>` : "";
  });
  const title = paper.querySelector('[data-field="title"]');
  if (title) title.placeholder = incidentOwnTitle();
  const writer = paper.querySelector('[data-field="writer"]');
  if (writer) writer.placeholder = incidentData.cover.person || incidentData.written?.first.by || incidentData.reader;
  const nothing = Object.keys(INCIDENT_FIELDS).every((name) => !incidentText(name).trim());
  const chapter = paper.querySelector('[data-part="words"] > .report-chapter');
  chapter.classList.toggle("screen-only", nothing);
  chapter.hidden = nothing && !incidentData.may;
}

function drawIncidentNext() {
  const empty = incidentData.may ? incidentEmpty() : [];
  element("incidentNext").hidden = !empty.length;
  element("incidentNext").textContent = t`적을 것 ${empty.length}가지`;
}

function drawIncidentNear() {
  const { near, may } = incidentData;
  const side = element("incidentNear");
  side.hidden = !near.length;
  if (!near.length) return;
  const on = near.filter((row) => incidentChoice[row.id] ?? row.on).length;
  const isNew = !side.querySelector("details");
  put("incidentNear", `
    <details><summary>${t`비슷한 때 생긴 장애 ${near.length}건`} <small>${t`${on}건 함께 적음`}</small></summary>
      ${may ? `<p>${t("같은 일로 생긴 장애만 켜 두세요. 켠 것은 이 보고서에 함께 적힙니다.")}</p>` : ""}
      ${near.map((row) => `<label class="report-choice"><input type="checkbox" value="${escapeHtml(row.id)}" ${(incidentChoice[row.id] ?? row.on) ? "checked" : ""} ${may ? "" : "disabled"} />
        <span>${escapeHtml(incidentTitle(row))}<small>${escapeHtml(incidentWhen(row.since))}${row.ended ? "" : ` · ${t("이어짐")}`}</small></span></label>`).join("")}
    </details>`);
  if (isNew) side.querySelector("details").open = near.length <= 15 && window.innerWidth > 1240;
}

// --- what others know about that time ----------------------------------------------------------------

function incidentAround({ rows }, facts) {
  if (!facts) {
    const text = incidentFactsTrouble ? t`로그와 그래프를 불러오지 못했습니다: ${incidentFactsTrouble}` : t("로그, 그래프, 작업 기록을 모으는 중입니다. 그동안 먼저 적어도 됩니다.");
    return `<p class="report-gap ${incidentFactsTrouble ? "" : "screen-only"}">${escapeHtml(text)}</p>`;
  }
  const graphs = facts.graphs.map((graph) => incidentGraph(graph, rows)).filter(Boolean);
  const begin = incidentBegin(rows);
  const then = hasGraphsOf(begin) ? `<button class="report-then screen-only" type="button" data-incident-then="${begin}">${t("그래프 화면에서 자세히 보기")}</button>` : "";
  const parts = [graphs.length ? `<div class="report-pair">${graphs.join("")}</div>${then}` : "", incidentLogs(facts.logs, rows)];
  return incidentChapter(t("그때의 기록"), parts.filter(Boolean).join(""));
}

function incidentLogs(logs, rows) {
  if (!logs) return "";
  const many = new Set(logs.events.map(({ host }) => host)).size > 1 || rows.length > 1;
  const says = (event, part) => {
    try {
      return logSay({ lines: [], ...event }, part);
    } catch (error) {
      return part === "title" ? String(event.kind) : "";
    }
  };
  // The same at several servers is one line.
  const same = new Map();
  logs.events.forEach((event) => {
    const key = [event.kind, says(event, "title"), says(event, "note")].join("\n");
    same.set(key, [...(same.get(key) || []), event]);
  });
  const lines = [...same.values()].map((events) => ({
    title: says(events[0], "title"), note: says(events[0], "note"), hosts: [...new Set(events.map(({ host }) => host))],
    first: Math.min(...events.map(({ first }) => first)), last: Math.max(...events.map(({ last }) => last)), count: events.reduce((sum, { count }) => sum + count, 0)
  }));
  const until = (first, last) => (incidentDay(first) === incidentDay(last) ? incidentHour(last) : incidentWhen(last));
  const table = reportTable([
    [t("언제"), ({ first, last }) => (last - first < 60 ? incidentWhen(first) : `${incidentWhen(first)} ~ ${until(first, last)}`)], ...(many ? [[t("서버"), ({ hosts }) => escapeHtml(incidentNames(hosts))]] : []),
    [t("있었던 일"), ({ title, note }) => `${escapeHtml(title)}${note ? ` <small>${escapeHtml(note)}</small>` : ""}`, "wide"], [t("횟수"), ({ count }) => reportNumber(count), "number"]
  ], lines.slice(0, 12), { most: Infinity });
  const left = (logs.more || 0) + Math.max(0, lines.length - 12);
  const notes = [
    !logs.whole && t("그때의 로그가 모두 남아 있지는 않습니다."), left > 0 && t`덜 중요한 일 ${left}가지는 뺐습니다.`,
    logs.silent.length > 0 && t`로그를 보내지 않는 서버: ${incidentNames(logs.silent)}`
  ].filter(Boolean).join(" ");
  return reportPart(t("서버의 로그에 남은 일"), table || reportSay(t("그 무렵의 로그에 눈에 띄는 일은 없습니다.")), escapeHtml(notes));
}

const incidentValue = (value, unit) => (!Number.isFinite(value) ? "–" : unit === "B/s" ? `${formatBytes(value)}/s` : `${reportNumber(value, value < 10 ? 1 : 0)}${unit}`);

// A few hours around the trouble, which is the grey field behind the lines.
function incidentGraph({ metric, unit, first, step, lines, left_out: left }, rows) {
  const count = Math.max(...lines.map(({ values }) => values.length));
  const known = lines.flatMap(({ values }) => values.filter(Number.isFinite));
  if (count < 2 || !known.length) return "";
  const [wide, tall] = [incidentWide ? 334 : 320, 150];
  const scale = unit === "%" ? { step: 25, top: 100 } : reportScale(Math.max(...known));
  const frame = { left: unit === "B/s" ? 62 : 40, right: 6, top: 8, bottom: 18 };
  const across = wide - frame.left - frame.right;
  const x = (time) => at(frame.left + across * Math.min(1, Math.max(0, (time - first) / ((count - 1) * step))));
  const y = (value) => at(frame.top + (tall - frame.top - frame.bottom) * (1 - Math.max(0, value) / scale.top));
  const ticks = Array.from({ length: Math.round(scale.top / scale.step) + 1 }, (_, index) => index * scale.step);
  const back = ticks.map((value) => `<path class="${value ? "grid" : "axis"}" d="M${frame.left} ${y(value)}H${wide - frame.right}"/><text x="${frame.left - 5}" y="${y(value) + 3.5}" text-anchor="end">${escapeHtml(incidentValue(value, unit))}</text>`).join("");
  const [from, until] = [x(incidentBegin(rows)), x(incidentEnd(rows) || first + count * step)];
  const span = (count - 1) * step;
  const marks = [0.08, 0.36, 0.64, 0.92].map((part) => first + span * part)
    .map((time) => `<text x="${x(time)}" y="${tall - 4}" text-anchor="middle">${escapeHtml(span > 172800 ? incidentClock(time, { month: "numeric", day: "numeric" }) : incidentHour(time))}</text>`).join("");
  const paths = lines.map(({ values }, index) => {
    const [tone, dash] = INCIDENT_LINES[index % INCIDENT_LINES.length];
    let line = "";
    let dots = "";
    values.forEach((value, place) => {
      if (!Number.isFinite(value)) return;
      const before = Number.isFinite(values[place - 1]);
      if (!before && !Number.isFinite(values[place + 1])) dots += `<circle cx="${x(first + place * step)}" cy="${y(value)}" r="1.800" fill="${tone}"/>`;
      else line += `${before ? "L" : "M"}${x(first + place * step)} ${y(value)}`;
    });
    return `<path d="${line}" fill="none" stroke="${tone}" stroke-width="1.800" stroke-linejoin="round" ${dash ? `stroke-dasharray="${dash}"` : ""}/>${dots}`;
  }).join("");
  const names = lines.map(({ name }, index) => ({ name: name ? (metric === "storage" ? name : shownName(name)) : t("모든 서버의 평균"), tone: INCIDENT_LINES[index % INCIDENT_LINES.length][0], dash: INCIDENT_LINES[index % INCIDENT_LINES.length][1] }));
  const title = INCIDENT_METRICS[metric] || metric;
  const note = [names.length === 1 && names[0].name, left > 0 && t`나머지 서버 ${left}대는 뺐습니다.`, step >= 3600 && step < 86400 && t("한 시간마다의 값입니다.")].filter(Boolean).join(" · ");
  const box = `<rect class="incident-span" x="${from}" y="${frame.top}" width="${Math.max(1.5, at(until - from))}" height="${tall - frame.top - frame.bottom}"/>`;
  return reportPart(title, reportLegend(names) + reportDrawing(wide, tall, box + back + marks + paths, title), escapeHtml(note));
}

function incidentBefore({ rows, now }, facts) {
  if (!facts) return "";
  const { before, before_count: count, known_since: since } = facts;
  const young = since && now / 1 - Date.parse(`${since}T00:00:00Z`) / 1000 < 360 * 86400;
  const span = young ? t`기록이 있는 ${reportDate(since)}부터` : t("지난 1년 동안");
  if (!count) return since || incidentFacts.known_since ? incidentChapter(t("전에도 있었는지"), reportSay(escapeHtml(`${span}: ${t("같은 곳에서 같은 장애는 없었습니다.")}`))) : "";
  const total = before.reduce((sum, { since: from, ended }) => sum + ((ended || from) - from), 0);
  return incidentChapter(t("전에도 있었는지"), reportSay(escapeHtml(`${span}: ${t`같은 곳에서 같은 장애가 ${count}번 더 있었습니다.`}`), before.length === count && count > 1 ? escapeHtml(t`모두 더해 ${incidentLasted(total)}입니다.`) : "")
    + reportTable([
      [t("시작"), (row) => (row.id ? `<button class="report-then" type="button" data-incident="${escapeHtml(row.id)}">${incidentFull(row.since)}</button>` : incidentFull(row.since))],
      [t("무엇"), (row) => escapeHtml(incidentTitle(row)), "wide"], [t("얼마나"), (row) => (row.ended ? incidentLasted(row.ended - row.since) : "–"), "number"]
    ], before.slice(0, 5), { most: Infinity }) + (count > 5 ? `<p class="report-note">${t("가장 최근의 5번만 적었습니다.")}</p>` : ""));
}

function incidentServers(_, facts) {
  if (!facts?.servers.length) return "";
  const today = incidentField(Date.now() / 1000).slice(0, 10); // By the clock of the server. The last day still counts.
  const until = ({ until: day }) => (day ? `${reportDate(day)}${day < today ? ` (${t("끝남")})` : ""}` : "");
  const versions = (row) => Object.entries(row.versions || {}).filter(([, value]) => value).map(([name, value]) => `${VERSION_NAMES[name] || name} ${value}`).join(", ");
  const gone = (row) => (row.gone ? ` <small>${t("지금은 이 클러스터에 없음")}</small>` : "");
  const known = facts.servers.filter((row) => row.model || row.serial || row.until || versions(row) || row.gone);
  if (!known.length) return "";
  const title = facts.servers.every(({ name }) => isGearName(name)) ? t("장비 정보") : t("서버 정보");
  if (facts.servers.length === 1) {
    const [row] = known;
    const lines = [[t("이름"), reportServer(row.name) + gone(row)], [t("모델"), escapeHtml(row.model)], [t("일련번호"), escapeHtml(row.serial)], [t("보증"), until(row)], [t("버전"), escapeHtml(versions(row))]];
    return incidentChapter(title, `<dl class="report-words">${lines.filter(([, value]) => value).map(([name, value]) => `<div><dt>${name}</dt><dd>${value}</dd></div>`).join("")}</dl>`);
  }
  const columns = [[t("이름"), (row) => reportServer(row.name) + gone(row)], [t("모델"), (row) => escapeHtml(row.model)], [t("일련번호"), (row) => escapeHtml(row.serial)], [t("보증"), until]];
  const used = columns.filter(([, cell]) => known.some((row) => cell(row)));
  // Servers bought together mostly run the same. Whichever differ are worth a line of their own.
  const same = new Map();
  facts.servers.slice(0, 16).forEach((row) => { if (versions(row)) same.set(versions(row), [...(same.get(versions(row)) || []), row.name]); });
  const running = [...same].slice(0, 6).map(([text, names]) => `<div><dt>${escapeHtml(incidentNames(names))}</dt><dd>${escapeHtml(text)}</dd></div>`).join("");
  return incidentChapter(title, reportTable(used.map(([title, cell]) => [title, (row) => cell(row) || "–"]), facts.servers.slice(0, 16), { most: Infinity })
    + (running ? reportPart(t("버전"), `<dl class="report-words">${running}</dl>`) : "") + (facts.server_count > 16 ? `<p class="report-note">${t`모두 ${facts.server_count}대 가운데 16대만 적었습니다.`}</p>` : ""));
}

function incidentFoot({ rows, version }, facts) {
  if (!facts) return "";
  const missing = [
    !facts.logs && !rows.every(({ server }) => isGearName(server)) && t("로그"), !facts.graphs.length && t("그래프"), !facts.jobs && rows.some(({ kind }) => /^(node|slurm|server|storage|gpu)\./.test(kind)) && t("작업 기록")
  ].filter(Boolean);
  const settled = incidentEnd(rows) && facts.made - incidentEnd(rows) > 60;
  return `<p class="report-note incident-foot">${missing.length ? `${escapeHtml(t`그때의 기록이 없어 적지 못한 것: ${missing.join(", ")}.`)} ` : ""}${escapeHtml(settled ? t`${incidentFull(facts.made)}에 모은 기록입니다.` : "")} ${escapeHtml(["D-aquila", version].filter(Boolean).join(" "))}</p>`;
}

// --- one of the kinds -------------------------------------------------------------------------------

addReportKind("incident", {
  name: t("장애 보고서"), about: t("장애 하나를 한두 장으로"),
  icon: '<path d="M6 3h9l4 4v14H6zM15 3v4h4M12.500 10v5M12.500 17.700v.010"/>',
  open: showIncidents,
  reset: () => {
    forgetIncident();
    [incidentList, incidentTrouble, incidentWords, incidentAll, troublesAll, incidentAway, incidentClearing] = [null, "", "", false, false, false, ""];
    [incidentKind, incidentServer, incidentUrgent, incidentOpen] = ["", "", false, ""];
    element("troublesHost").replaceChildren();
    const { host } = REPORT_KINDS.get("incident") || {};
    if (host) host.replaceChildren();
  },
  coverless: true,
  file: () => (incidentData && incidentName ? reportFile(t("장애 보고서"), incidentField(incidentBegin(incidentData.rows)).slice(0, 10), (incidentText("title") || incidentOwnTitle()).slice(0, 80)) : ""),
  foot: () => (incidentData && incidentName ? [incidentData.cover.customer || incidentData.cluster, t("장애 보고서"), [...(incidentText("title") || incidentOwnTitle())].slice(0, 60).join("")].filter(Boolean).join(" · ") : ""),
  draw: (wide) => { if (incidentData && incidentName) drawIncident(wide); }
});
