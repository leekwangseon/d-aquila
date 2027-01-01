// What the monitoring screens show: numbers, gauges, graphs and the node map.
// Loaded after charts.js and before app.js, which fetches the current state of the cluster.

// The colours of lines, bars and signs on the white cards. Neighbours in one graph can be told apart by everybody.
const TONE = {
  cpu: "#0a9e8c", gpu: "#e8641b", memory: "#7a55d6", disk: "#cf8a00", storage: "#7a55d6",
  receive: "#0672cb", send: "#cf3f80",
  heat: "#e8641b", power: "#0672cb", plain: "#0672cb",
  idle: "#2e9e44", busy: "#0672cb", warn: "#f0a30a", down: "#d6293a",
  running: "#0672cb", pending: "#f0a30a", failed: "#d6293a", completed: "#2e9e44", other: "#8a96a3"
};
// The same colours as light, for the two pictures of the night: the live one and the racks.
const LIGHTS = {
  [TONE.cpu]: "#12b5a5", [TONE.gpu]: "#f0713a", [TONE.memory]: "#9a86f5", [TONE.disk]: "#cb8f08", [TONE.plain]: "#3b93f7",
  [TONE.send]: "#e2559a", [TONE.idle]: "#2fb95d", [TONE.warn]: "#f5b01b", [TONE.down]: "#f0504f", [TONE.other]: "#7c89a3"
};
const atNight = (tone) => LIGHTS[tone] || tone;
// Something that one of these pictures shows, with the rows of its small box.
const nightly = (thing) => ({
  ...thing, color: atNight(thing.color),
  ...(thing.rows ? { rows: () => (typeof thing.rows === "function" ? thing.rows() : thing.rows).map(nightly) } : {})
});
// How a server is doing: a node of Slurm, a server of the storage, or another one that is watched.
const SERVER_STATES = {
  busy: [t("사용 중"), TONE.busy], idle: [t("비어 있음"), TONE.idle], linked: [t("연결됨"), TONE.storage], watched: [t("감시 중"), TONE.cpu],
  warn: [t("점검/오류"), TONE.warn], down: [t("꺼짐"), TONE.down], unknown: [t("확인 안 됨"), TONE.other]
};
const NODE_STATES = ["busy", "idle", "warn", "down"].map((name) => [name, SERVER_STATES[name][0]]);
// The connection to a server of the storage, and which of the states above that is.
const STORAGE_STATES = {
  ok: ["linked", t("연결됨")], spare: ["linked", t("예비 서버")], back: ["warn", t("다시 연결하는 중")], part: ["warn", t("일부만 응답")], away: ["down", t("응답 없음")],
  rest: ["unknown", t("쉬는 중")], off: ["unknown", t("사용 안 함")], unknown: ["unknown", t("확인 안 됨")]
};
// Red begins where the alarms do, and yellow 10 below. An administrator can choose the limits, and learnLimits puts them in here.
const HEAT_LEVELS = [[0, TONE.idle], [75, TONE.warn], [85, TONE.down]];
function learnLimits({ gpu } = {}) {
  const [, warn, bad] = HEAT_LEVELS;
  if (Number.isFinite(gpu)) [warn[0], bad[0]] = [gpu - 10, gpu];
}
// The same for storage, where one place can have a limit of its own (limitAt in troubles.js). 0: nobody wants to hear how full it is, so it is grey.
const fullLevels = (limit) => (limit ? [[0, TONE.idle], [limit - 10, TONE.warn], [limit, TONE.down]] : [[0, TONE.other]]);
const fullTone = (percent, tone = TONE.idle, limit = storageLimit()) => fullLevels(limit).slice(1).reduce((found, [from, color]) => (percent >= from ? color : found), tone);
// The buttons at the top: how often a new number comes, and how long the graphs look back then. The last one stands still.
const RANGES = [
  ["1s", t("1초"), t("최근 2분"), t("1초마다 새 값이 들어옵니다.")], ["5s", t("5초"), t("최근 10분"), t("5초마다 새 값이 들어옵니다.")],
  ["10s", t("10초"), t("최근 20분"), t("10초마다 새 값이 들어옵니다.")],
  ["1h", t("1시간"), t("최근 1시간"), t("그래프를 끌어서 고르면 그 구간이 확대되고, 두 번 누르면 돌아옵니다.")]
];
const PACES = { "1s": 1, "5s": 5, "10s": 10 };
const RANGE_VIEWS = new Set(["overview", "resources", "graphs", "nodes", "power"]);
const NODE_METRICS = {
  cpu: { most: t("CPU 사용률이"), unit: "%", max: 100, ramp: "cool", tone: TONE.cpu },
  memory: { most: t("메모리 사용률이"), unit: "%", max: 100, ramp: "cool", tone: TONE.memory },
  gpu: { most: t("GPU 사용률이"), unit: "%", max: 100, ramp: "cool", tone: TONE.gpu },
  gpu_temp: { most: t("GPU 온도가"), unit: "°C", min: 25, max: 90, ramp: "heat", tone: TONE.heat },
  gpu_power: { most: t("GPU 전력이"), unit: "W", ramp: "power", tone: TONE.power },
  network: { most: t("네트워크 사용량이"), unit: "B/s", ramp: "power", tone: TONE.receive },
  power: { most: t("서버 전력이"), unit: "W", ramp: "power", tone: TONE.power }
};

let currentView = "overview";
let graphRange = { name: RANGES.some(([name]) => name === localStorage.getItem("graphRange")) ? localStorage.getItem("graphRange") : "5s", start: null, end: null };
let graphData = null; // what the graphs show: the last minutes (liveData) or an hour of the past
let pastData = null;
let storageData = null;
let graphRequest = 0;
let nodeMetric = "cpu";
let nodeMapMode = "state";
let sceneMode = localStorage.getItem("sceneMode"); // "nodes" or "resources"; until one is picked the number of nodes decides
let nodeFilter = "all";
const nodeGraphs = new Map();
let busiestNetwork = 1e6; // the most bytes per second seen, for cards that do not tell their speed

// --- history --------------------------------------------------------------

const graphsAreLive = () => graphRange.name in PACES;
// The graphs show a time that somebody chose. The big numbers and the lists beside them go on being those of now.
const looksBack = () => graphRange.start !== null;

// The numbers of single servers that the open screen needs.
function nodeMetrics() {
  return can("ops.view") ? { graphs: [nodeMetric], power: ["power", ...(withoutGpus() ? [] : ["gpu_temp"])] }[currentView] || [] : [];
}

// The question whose answer cannot change any more, because its time is over. Three months of many servers need not be read again every 15 seconds.
let graphsSettled = "";

// What was written down, for a screen that does not follow the time. True when it is new.
async function fetchGraphs() {
  const request = ++graphRequest;
  const asked = moment;
  if (moment?.troubles?.failed || moment?.troubles?.unread) askTroublesThen(moment);
  if (currentView !== "jobs" && (!RANGE_VIEWS.has(currentView) || graphsAreLive())) return false;
  const past = currentView !== "jobs" && looksBack();
  const query = past ? `start=${graphRange.start}&end=${graphRange.end}` : "range=1h";
  const metrics = nodeMetrics();
  const question = `${query} ${metrics}`;
  if (question === graphsSettled) {
    document.querySelector(".main").classList.remove("loading-graphs");
    return false;
  }
  const [cluster, ...nodes] = await Promise.allSettled([
    apiGet(`/api/history?${query}`, 15000), ...metrics.map((metric) => apiGet(`/api/history/nodes?metric=${metric}&${query}`, 20000))
  ]);
  if (request !== graphRequest) return false;
  sayGraphTrouble(cluster.status === "rejected" ? cluster.reason.message : "");
  if (cluster.status === "fulfilled") [graphData, pastData, recordsSince] = [cluster.value, cluster.value, cluster.value.since];
  nodes.forEach((answer, index) => { if (answer.status === "fulfilled") nodeGraphs.set(metrics[index], answer.value); });
  const failed = [cluster, ...nodes].find((answer) => answer.status === "rejected");
  // Prometheus or the ledger may be away for a moment. The answer comes all the same then, with what the other one knows.
  const lacks = nodes.map((answer) => answer.value).filter((data) => data?.error || data?.unread);
  graphsSettled = past && !failed && !lacks.length && graphRange.end < serverSeconds() - 60 ? question : "";
  if (asked && asked === moment) {
    moment.trouble = failed ? t`기록을 불러오지 못했습니다. ${failed.reason.message}` : lacks.map(lackOf).find(Boolean) || "";
    drawMoment();
  }
  document.querySelector(".main").classList.remove("loading-graphs");
  return true;
}

// What may be missing in the lines of single servers. Where nobody ever had a Prometheus, nothing is.
function lackOf({ unread, away }) {
  return unread ? t`빠진 기록이 있을 수 있습니다. ${fromServer(unread)}` : away ? t("Prometheus가 답하지 않아 빠진 기록이 있을 수 있습니다. 답하면 저절로 채워집니다.") : "";
}

function whyEmpty({ unread, error }, otherwise) {
  return unread ? t`기록을 불러오지 못했습니다. ${fromServer(unread)}` : error ? t("Prometheus에 연결하지 못했습니다. 관리/설정의 '연결'에서 이유를 볼 수 있습니다.") : otherwise;
}

async function loadGraphs() {
  follow();
  if (await fetchGraphs()) await drawInPieces();
}

// A shared storage fills slowly, so this one looks back a month. Where D-aquila is younger than that, it takes the time there is.
const LONG_AGO = [["30d", t("최근 30일")], ["7d", t("최근 7일")], ["24h", t("최근 24시간")], ["1h", t("최근 1시간")]];
let storageDue = 0;

async function fetchStorageHistory() {
  if (!["overview", "graphs"].includes(currentView) || !sharedPlaces().length || performance.now() < storageDue) return;
  storageDue = performance.now() + 300000;
  try {
    for (const [range, span] of LONG_AGO) {
      const data = await apiGet(`/api/history?range=${range}`, 15000);
      const lines = Object.entries(data.series).filter(([name]) => name.startsWith("storage:"));
      storageData = { ...data, span, series: Object.fromEntries(lines) };
      if (lines.some(([, line]) => line.filter((value) => value !== null).length > 20)) break;
    }
  } catch {
    storageDue = performance.now() + 60000;
  }
  if (currentView === "graphs") drawStorageHistory();
}

function setRange(name, start = null, end = null) {
  graphRange = { name, start, end };
  const back = start === null && !!moment;
  if (back) dropMoment();
  // Whoever looks at a moment of the past gets the graphs as they were before when they come back.
  if (!moment) localStorage.setItem("graphRange", name);
  if (back) return openDashboard(currentView);
  if (moment) {
    moment.troubles = null;
    askTroublesThen(moment);
  }
  drawMoment();
  drawRangePicker();
  document.querySelector(".main").classList.add("loading-graphs");
  loadGraphs();
}

function drawRangePicker() {
  const [, , span, about] = RANGES.find(([name]) => name === graphRange.name);
  document.querySelector("#range").hidden = !RANGE_VIEWS.has(currentView);
  const buttons = RANGES.map(([name, label, , title]) => {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = label;
    button.title = title;
    button.setAttribute("aria-pressed", String(!looksBack() && graphRange.name === name));
    button.addEventListener("click", () => setRange(name));
    return button;
  });
  if (looksBack() && !isWholeMoment()) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "picked";
    const { start, end } = graphRange;
    const sameDay = new Date(start * 1000).toDateString() === new Date(end * 1000).toDateString();
    button.textContent = `${Charts.clock(start, 90000)} – ${Charts.clock(end, sameDay ? 0 : 90000)} ×`;
    button.setAttribute("aria-label", t("확대한 구간 해제"));
    button.addEventListener("click", () => zoom(null, null));
    buttons.unshift(button);
  }
  document.querySelector("#rangePicker").replaceChildren(...buttons);
  setText("#rangeSpan", graphTrouble ? t("새 값이 오지 않습니다") : looksBack() ? "" : span);
  element("rangeSpan").title = graphTrouble;
  setText("#usageHint", about);
  Charts.onZoom(graphsAreLive() ? null : zoom);
}

// Why the graphs do not go on. Without it they would just stand still.
let graphTrouble = "";

function sayGraphTrouble(why) {
  if (graphTrouble === why) return;
  graphTrouble = why;
  drawRangePicker();
}

function zoom(start, end) {
  if (start === null) {
    if (moment && !isWholeMoment()) setRange("1h", moment.begin, moment.end);
    else if (!moment && looksBack()) setRange(graphRange.name);
  } else setRange(graphRange.name, Math.round(start), Math.round(Math.max(end, start + 300)));
}

// --- a moment of the past ----------------------------------------------------

// Somebody wants to see the graphs of another time: from begin to end. time and title: something that happened, and the hour before and after it.
// days: which button was pressed. from and top: where it was asked for. before: how the graphs go on afterwards. troubles: what was wrong then.
let moment = null;
const MOMENT_SPAN = 3600; // before and after it
const MOMENT_DAYS = 90; // The graphs reach back a little further.

const isInReach = (time) => Number.isFinite(time) && time > 0 && time > Date.now() / 1000 - MOMENT_DAYS * 86400;
const hasGraphsOf = (time) => can("ops.view") && isInReach(time);
const isWholeMoment = () => !!moment && moment.begin === graphRange.start && moment.end === graphRange.end;

function lookBack(then) {
  moment = { time: null, title: "", days: 0, from: "", top: 0, ...then, before: moment ? moment.before : graphRange, trouble: "", troubles: null };
  graphRange = { name: "1h", start: moment.begin, end: moment.end };
  Charts.mark(moment.time);
  forgetGraphs();
  askTroublesThen(moment);
}

const around = (time) => ({ time, begin: Math.round(time - MOMENT_SPAN), end: Math.round(time + MOMENT_SPAN) });

function showMoment(time, title, metric) {
  if (!hasGraphsOf(time)) return;
  lookBack({ ...around(time), title, from: currentView, server: nodeShown, top: window.scrollY });
  if (NODE_METRICS[metric]) nodeMetric = metric;
  openView("graphs");
}

// Another time on the same screen. The way back to the log or report stays.
function moveMoment(then) {
  lookBack({ from: moment?.from, server: moment?.server, top: moment?.top, ...then });
  openDashboard(currentView);
}

// Lines of another time must not stand there as if they were of this one, not even for a second.
function forgetGraphs() {
  [graphData, pastData, graphsSettled] = [null, null, ""];
  nodeGraphs.clear();
  RANGE_VIEWS.forEach((view) => document.querySelectorAll(`[data-view-panel="${view}"] .chart`).forEach((chart) => chart.classList.add("waits")));
  document.querySelector(".main").classList.add("loading-graphs");
}

// The bar goes away. Where the graphs go on from is up to the caller.
function dropMoment() {
  if (!moment) return;
  moment = null;
  Charts.mark(null);
  forgetGraphs();
  drawMoment();
}

function leaveMoment() {
  if (!moment) return;
  graphRange = moment.before;
  dropMoment();
}

function drawMoment() {
  element("moment").hidden = !moment;
  document.querySelector(".main").classList.toggle("looking-back", !!moment);
  drawPastPicker();
  drawTroublesThen();
  if (!moment) return;
  const { time, title, from, trouble } = moment;
  const day = (seconds) => new Date(seconds * 1000).toLocaleString(LOCALE, { year: "numeric", month: "long", day: "numeric", weekday: "short", hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
  const fresh = time > Date.now() / 1000 - MOMENT_SPAN;
  setText("#momentTime", time === null || !isWholeMoment() ? t`지난 기록: ${day(graphRange.start)} ~ ${day(Math.min(graphRange.end, serverSeconds()))}`
    : fresh ? t`그때의 그래프: ${day(time)}, 한 시간 전부터 지금까지` : t`그때의 그래프: ${day(time)}, 앞뒤로 한 시간씩`);
  setText("#momentTitle", trouble || title);
  setText("#momentNote", [recordsBegin(graphRange.start), t("'지금' 표시가 있는 곳은 지금의 값입니다.")].filter(Boolean).join(" "));
  element("moment").classList.toggle("wrong", !!trouble);
  element("momentBack").hidden = !from;
  setText("#momentBack", { logs: t("로그로 돌아가기"), report: t("리포트로 돌아가기") }[from] || t("돌아가기"));
  element("momentEarlier").disabled = !isInReach(graphRange.start - 600);
  element("momentLater").disabled = graphRange.end > serverSeconds() - 600;
}

// Whatever only makes sense for now begins with this.
function backToNow() {
  if (!moment) return;
  leaveMoment();
  openDashboard(currentView);
}

document.querySelector("#momentNow").addEventListener("click", backToNow);
document.querySelector("#momentBack").addEventListener("click", () => {
  const { from, server, top } = moment;
  leaveMoment();
  if (from === "server") showNode(server);
  else openView(from);
  requestAnimationFrame(() => window.scrollTo({ top, behavior: "instant" }));
});

// The same length of time, right before or after this one. It ends where the records do.
function stepMoment(way) {
  const [size, now] = [graphRange.end - graphRange.start, serverSeconds()];
  const begin = Math.round(Math.min(Math.max(graphRange.start + way * size, now - MOMENT_DAYS * 86400), now - size));
  moveMoment({ begin, end: begin + size });
}

document.querySelector("#momentEarlier").addEventListener("click", () => stepMoment(-1));
document.querySelector("#momentLater").addEventListener("click", () => stepMoment(1));

// --- choosing a time ---------------------------------------------------------

document.documentElement.style.setProperty("--now-sign", JSON.stringify(t("지금"))); // What styles.css writes beside a heading.

let pastOpen = false;
let recordsSince = null; // when the oldest number was written down that is still there

// "" where the records reach back to this time, or nobody knows yet.
const recordsBegin = (time) => (recordsSince && recordsSince > time + 3600 ? t`기록은 ${formatWhen(recordsSince * 1000)}부터 있습니다.` : "");

// As a field for a day and an hour has it, by the clock of this PC like the times below the graphs.
const typedTime = (seconds) => new Date((seconds - new Date(seconds * 1000).getTimezoneOffset() * 60) * 1000).toISOString().slice(0, 16);

function drawPastPicker() {
  const field = element("pastWhen");
  const [first, now] = [serverSeconds() - MOMENT_DAYS * 86400, serverSeconds()];
  element("pastPicker").hidden = !pastOpen || !RANGE_VIEWS.has(currentView);
  element("pastButton").setAttribute("aria-expanded", String(pastOpen));
  element("pastButton").classList.toggle("on", !!moment);
  element("pastSpans").querySelectorAll("button").forEach((button) => button.setAttribute("aria-pressed", String(Number(button.dataset.days) === moment?.days)));
  [field.min, field.max] = [typedTime(Math.max(first, recordsSince || 0)), typedTime(now)];
  setText("#pastSince", recordsBegin(first));
}

document.querySelector("#pastButton").addEventListener("click", async () => {
  pastOpen = !pastOpen;
  element("pastWhen").value ||= typedTime(serverSeconds() - 86400);
  drawPastPicker();
  if (!pastOpen || recordsSince) return;
  try {
    recordsSince = (await apiGet("/api/history?range=15m")).since;
    drawPastPicker();
  } catch (error) {
    console.warn(error); // The graphs say it as well, and a time can be chosen all the same.
  }
});

document.querySelector("#pastSpans").addEventListener("click", ({ target }) => {
  const days = Number(target.closest("button")?.dataset.days);
  const end = Math.round(serverSeconds());
  if (!days) return;
  makeRoom();
  moveMoment({ begin: end - days * 86400, end, days });
});

// On a phone the choice would push away what was chosen. The bar says which time it is.
function makeRoom() {
  if (window.innerWidth <= 860) pastOpen = false;
}

document.querySelector("#pastPicker").addEventListener("submit", (event) => {
  event.preventDefault();
  const time = new Date(element("pastWhen").value).getTime() / 1000;
  if (!isInReach(time)) return;
  makeRoom();
  moveMoment(around(time));
});

// --- what was wrong then -----------------------------------------------------

async function askTroublesThen(asked) {
  if (!can("ops.view")) return;
  const range = graphRange;
  let troubles;
  try {
    troubles = await apiGet(`/api/history/troubles?start=${range.start}&end=${range.end}`, 15000);
  } catch (error) {
    troubles = { failed: error.message };
  }
  if (asked !== moment || range !== graphRange) return;
  moment.troubles = troubles;
  drawTroublesThen();
}

// One bar for each trouble, from its begin to its end. Those that began at nearly the same place are one bar, or nobody could press them.
// lead: the one whose graphs come with a press. There is none when all of them began before the oldest graphs.
function barsThen({ start, end, troubles }) {
  const places = new Map();
  const at = (time) => Math.min(Math.max((100 * (time - start)) / (end - start), 0), 100);
  troubles.forEach((row) => {
    const place = Math.min(Math.floor(at(row.since)), 99);
    places.set(place, [...(places.get(place) || []), { ...row, title: fromServer(row.title), until: at(row.ended ?? end) }]);
  });
  return [...places].map(([place, rows]) => {
    const there = rows.filter((row) => isInReach(row.since));
    return { place, rows, lead: there.find((row) => row.since >= start) || there[0], wide: Math.max(...rows.map((row) => row.until)) - place, urgent: rows.some((row) => row.urgent) };
  }).sort((a, b) => b.wide - a.wide);
}

function drawTroublesThen() {
  const box = element("troublesThen");
  const { troubles, unread, number } = moment?.troubles || {};
  const why = unread && fromServer(unread);
  const failed = moment?.troubles?.failed || (!number && why);
  box.hidden = !moment || !(troubles || failed);
  if (box.hidden) return;
  const bars = number ? barsThen(moment.troubles) : [];
  setText("#troublesThenText", failed ? t`이 기간의 장애를 불러오지 못했습니다. ${failed}` : !number ? t("이 기간에 기록된 장애가 없습니다.") : [
    number > troubles.length ? t`이 기간의 장애 ${number}건 가운데 최근 ${troubles.length}건입니다.` : t`이 기간의 장애 ${number}건입니다.`,
    bars.some(({ lead }) => lead) && t("막대를 누르면 그때의 그래프가 나옵니다."), why && t`빠진 기록이 있을 수 있습니다. ${why}`
  ].filter(Boolean).join(" "));
  const say = ({ title, since, ended }) => (ended ? `${formatWhen(since * 1000)} ~ ${formatWhen(ended * 1000)} ${title}` : t`${formatWhen(since * 1000)}부터 계속 ${title}`);
  element("troublesThenBars").hidden = !number;
  put("troublesThenBars", bars.map(({ place, rows, lead, wide, urgent }) => {
    const about = [...rows.slice(0, 5).map(say), ...(rows.length > 5 ? [t`외 ${rows.length - 5}건`] : []), ...(lead ? [] : [t`시작한 지 ${MOMENT_DAYS}일이 넘어서 그때의 그래프는 없습니다.`])].join("\n");
    const look = `class="${urgent ? "bad" : "warn"}" style="left:${place}%;width:${Math.max(wide, 1).toFixed(2)}%" title="${escapeHtml(about)}" aria-label="${escapeHtml(about)}"`;
    if (!lead) return `<span role="img" ${look}></span>`;
    const title = rows.length > 1 ? t`${lead.title} 외 ${rows.length - 1}건` : lead.title;
    return `<button type="button" ${look} data-since="${lead.since}" data-title="${escapeHtml(title)}"></button>`;
  }).join(""));
}

document.querySelector("#troublesThenBars").addEventListener("click", ({ target }) => {
  const { since, title } = target.closest("button")?.dataset || {};
  if (since) moveMoment({ ...around(Number(since)), title });
});

// --- right now --------------------------------------------------------------

// The big numbers, the live picture and the map of the servers show this moment, whatever the graphs show.
let liveData = null;
let liveCame = Number.NEGATIVE_INFINITY;
let liveDrawn = Number.NEGATIVE_INFINITY;
let liveTurn = 0;
let nodesDue = 0;

const wait = (seconds) => new Promise((done) => setTimeout(done, seconds * 1000));
const signedIn = () => !document.querySelector("#appShell").classList.contains("locked");
const liveIsFresh = () => performance.now() - liveCame < 20000;

function stopFollowing() {
  liveTurn += 1;
}

// Asks for new numbers as often as the button at the top says, while somebody looks at them.
async function follow() {
  const turn = ++liveTurn;
  let misses = 0;
  nodesDue = 0;
  while (turn === liveTurn && !document.hidden && signedIn() && RANGE_VIEWS.has(currentView)) {
    let rest;
    try {
      rest = await takeLive(turn);
      misses = 0;
      if (turn === liveTurn && graphsAreLive()) sayGraphTrouble("");
    } catch (error) {
      console.warn(error);
      misses += 1;
      rest = Math.min(2 ** misses, 15);
      if (turn === liveTurn && graphsAreLive() && misses > 1) sayGraphTrouble(error.message);
      document.querySelector(".main").classList.remove("loading-graphs");
    }
    await wait(rest);
  }
}

// Returns the seconds until the next number is there.
async function takeLive(turn) {
  const every = PACES[graphRange.name] || 5;
  const nodes = graphsAreLive() && performance.now() >= nodesDue ? takeNodeLines(turn, every) : null;
  const data = await apiGet(`/api/live?every=${every}`);
  const came = performance.now();
  if (nodes) await Promise.race([nodes, wait(0.3)]);
  if (turn !== liveTurn) return 0;
  [liveData, liveCame] = [data, came];
  showNow();
  if (graphsAreLive()) {
    graphData = data;
    document.querySelector(".main").classList.remove("loading-graphs");
  }
  briefly = Charts.motion.quiet && currentView === "overview" && came - liveDrawn < 4900;
  if (!briefly) liveDrawn = came;
  await drawInPieces(true);
  return Math.max(data.next - (performance.now() - came) / 1000, 0.05);
}

// Hundreds of servers with all their moments are a lot to send and to draw, so these come less often.
async function takeNodeLines(turn, every) {
  const metrics = nodeMetrics();
  if (!metrics.length) return;
  const begun = performance.now();
  nodesDue = Number.POSITIVE_INFINITY;
  const answers = await Promise.allSettled(metrics.map((metric) => apiGet(`/api/live/nodes?metric=${metric}&every=${every}`, 9000)));
  if (turn !== liveTurn) return;
  answers.forEach((answer, index) => { if (answer.status === "fulfilled") nodeGraphs.set(metrics[index], answer.value); });
  const most = Math.max(...answers.map((answer) => Object.keys(answer.value?.nodes || {}).length));
  nodesDue = begun + Math.max(every, most / 100) * 1000 - 200;
}

// Puts the newest numbers where the screens look for them. What comes every 15 seconds is an average of the last minutes.
function showNow() {
  if (!liveData || !liveIsFresh()) return;
  const { series, servers, count } = liveData;
  const put = (place, names) => {
    if (place) Object.entries(names).forEach(([key, name]) => { if (Number.isFinite(series[name]?.[count - 1])) place[key] = series[name][count - 1]; });
  };
  const system = latestSystem;
  const measuredTogether = Number(latestSummary?.cluster_memory_measured_bytes || 0) > 0 && Number.isFinite(series.cpu?.[count - 1]);
  if (measuredTogether) {
    put(latestSummary, { cluster_cpu_usage_percent: "cpu", cluster_memory_usage_percent: "memory" });
    latestSummary.cluster_memory_used_bytes = (latestSummary.cluster_memory_measured_bytes * latestSummary.cluster_memory_usage_percent) / 100;
    put(latestSummary.network, { rx_bytes_per_sec: "net_rx", tx_bytes_per_sec: "net_tx" });
  }
  if (Number(latestSummary?.gpu_total || 0) > 0) put(latestSummary, { gpu_usage_percent: "gpu", max_gpu_temp_celsius: "gpu_temp", gpu_power_watts: "gpu_power" });
  else if (system?.gpu?.summary?.count) put(system.gpu.summary, { avg_utilization_percent: "gpu", max_temperature_celsius: "gpu_temp", total_power_watts: "gpu_power" });
  if (system) {
    put(system.cpu, { usage_percent: "server_cpu", load1: "server_load1", load5: "server_load5", load15: "server_load15" });
    put(system.network, { rx_bytes_per_sec: "server_net_rx", tx_bytes_per_sec: "server_net_tx" });
    put(system.memory, { usage_percent: "server_memory" });
    if (system.memory) system.memory.available_bytes = system.memory.total_bytes * (1 - system.memory.usage_percent / 100);
  }
  allServers().forEach((server) => {
    const now = servers[server.measured_as || shortName(server.name)];
    if (now) Object.assign(server, { cpu_usage_percent: now.cpu, memory_usage_percent: now.memory });
  });
}

// The cluster's own numbers, or those of this server when there is no cluster. The numbers of a cluster that is watched
// since a minute ago would be a single dot, so they have to fill a part of the time first.
function track(name) {
  const series = graphData?.series || {};
  const known = (line = []) => line.reduce((count, value) => count + (value !== null), 0);
  return known(series[name]) * 5 > known(series[`server_${name}`]) ? series[name] : series[`server_${name}`] || [];
}

// Whoever has a cluster has to know when a line is only about the server of D-aquila.
function trackName(name, text) {
  return allServers().length > 1 && !onWindows() && track(name).length && track(name) === graphData?.series?.[`server_${name}`] ? t`${text} (이 서버)` : text;
}

function serverTrack(name) {
  return graphData?.series?.[`server_${name}`] || [];
}

const hasTrack = (name) => !!graphData?.series?.[name]?.some((value) => value !== null);

function drawLines(selector, options, series, tracks, source = graphData) {
  const host = document.querySelector(selector);
  if (host && !source && !host.chart && graphTrouble) host.innerHTML = `<p class="chart-note">${escapeHtml(t`기록을 불러오지 못했습니다. ${graphTrouble}`)}</p>`;
  if (!host || !source) return;
  if (!host.chart) host.replaceChildren();
  const chart = host.chart || new Charts.LineChart(host, { ...options, series });
  if (onlyNew && chart.source === source) return;
  chart.source = source;
  const lines = series.map((item) => [item.key, tracks?.[item.key] ?? source.series[item.key] ?? []]);
  // The highest values belong to a line, whatever it is called in this graph.
  const peaks = new Map(Object.entries(source.peaks || {}).map(([key, line]) => [source.series[key], line]));
  const data = { ...source, series: Object.fromEntries(lines), peaks: Object.fromEntries(lines.map(([key, line]) => [key, peaks.get(line)])), past: looksBack() };
  chart.set(data, series, options);
}

// The big numbers are those of now. A line of another time must not stand below them.
const tiles = (selector, items, gliding) => Charts.stats(document.querySelector(selector), looksBack() ? items.map((item) => ({ ...item, points: [] })) : items, gliding);

function facts(selector, items) {
  const host = document.querySelector(selector);
  if (!host) return;
  host.classList.add("facts");
  host.replaceChildren(...items.map(([name, value, wide]) => {
    const box = document.createElement("div");
    if (wide) box.className = "wide";
    const label = document.createElement("span");
    label.textContent = name;
    const text = document.createElement("strong");
    text.textContent = value || "–";
    text.title = value || "";
    box.append(label, text);
    return box;
  }));
}

// --- numbers shared by several screens ------------------------------------

// Between two drawings of a whole screen only that is drawn again what changes by the second.
let onlyNew = false;
// A computer that has just enough time for the live picture gets the rest of the overview every five seconds.
let briefly = false;

// Rounded, because of cards that are cut into slices a node can have given away 0.71.
const sumOf = (rows, name) => Math.round(rows.reduce((sum, row) => sum + (Number(row[name]) || 0), 0) * 100) / 100;
const share = (part, whole) => (whole > 0 ? (part / whole) * 100 : Number.NaN);
// What the percentage counts: all that is not free for programs. "used" of the system leaves some of it out.
const memoryInUse = (memory) => (memory ? memory.total_bytes - memory.available_bytes : undefined);
const measured = (value) => (value !== null && value !== undefined && Number.isFinite(Number(value)) ? Number(value) : Number.NaN);

// The nodes of Slurm come first. The others are the servers of the storage, whatever else is watched, and this server.
const allServers = () => [...latestNodes, ...latestOthers];
const isUnsure = (server) => server.unsure === true || (server.kind && server.kind !== "storage" && server.state === "UNKNOWN");
const conditionOf = (server) => (isUnsure(server) ? "unknown" : server.kind === "storage" ? (STORAGE_STATES[server.state] || STORAGE_STATES.unknown)[0] : !server.kind ? nodeHealthType(server) : { DOWN: "down", SILENT: "warn" }[server.state] || "watched");
const stateText = (server) => (isUnsure(server) ? SERVER_STATES.unknown[0] : server.kind === "storage" ? (STORAGE_STATES[server.state] || STORAGE_STATES.unknown)[1] : server.kind ? { DOWN: t("응답 없음"), SILENT: t("측정 중단") }[server.state] || SERVER_STATES[conditionOf(server)][0] : slurmWord(server.state, server.on)[0]);
// Slurm knows a node by its own program there. When only that one stops, it calls the node down, and the server runs on all the same.
const downInSlurmOnly = (server) => !server.kind && server.on === true && conditionOf(server) === "down";
// null: nobody can tell.
function uptimeText(server) {
  if (isUnsure(server)) return null;
  if (server.on === false) return conditionOf(server) === "down" || server.kind ? t("서버가 답하지 않음") : t("절전으로 꺼 둠");
  if (!server.on) return null;
  const seconds = server.uptime_seconds;
  return seconds === null || seconds === undefined ? t("켜져 있음") : seconds < 60 ? t("방금 켜짐") : t`켜진 지 ${roughSpan(seconds)}`;
}
const isTroubled = (server) => ["warn", "down"].includes(conditionOf(server));
const rolesOf = (server) => (server.storage?.roles || []).join(" · ");
// How full the fullest disk of a storage server is.
const fullestDisk = (server) => Math.max(...(server.storage?.disks || []).map((disk) => disk.usage_percent ?? Number.NEGATIVE_INFINITY), Number.NEGATIVE_INFINITY);
const isRunning = (job) => ["running", "completing"].includes(job.status);
// The words of the program itself are too long for a tile. They are in its tooltip.
const brief = (why) => why.replace(/ \((?:Slurm: |<).*\)$/, "");
// What stands below a number that nobody can tell.
const whyNoNumber = (...names) => brief(whyLate(...names)) || t("측정값이 들어오지 않습니다.");
// Only once the numbers are there. Before that nobody can tell.
const withoutGpus = () => !!latestSummary && !currentNumbers().gpuTotal;
const folderOf = (storage) => storage.folder || storage.name;
// Folders that fill up together are one place with several names.
const calledOf = (storage) => (storage.names?.length > 1 ? someOf(storage.names) : folderOf(storage));
// A file system that should be there. One that autofs connects when somebody needs it may be away.
const cutOff = () => (latestStorage.filesystems || []).filter((item) => item.connected === false && !item.waiting);
// A program that never answered was never started. That is something to do, not something that broke.
const silentTargets = () => latestTargets.filter((target) => target.health !== "up" && target.answered !== false);
const missingTargets = () => latestTargets.filter((target) => target.health !== "up" && target.answered === false);

function currentNumbers() {
  const system = latestSystem;
  const summary = latestSummary;
  const states = Object.fromEntries(NODE_STATES.map(([name]) => [name, latestNodes.filter((node) => conditionOf(node) === name).length]));
  // The numbers of this server are those of the cluster only where there is no other one.
  const alone = allServers().length < 2;
  const live = (name) => (liveIsFresh() ? measured(liveData?.series?.[name]?.[liveData.count - 1]) : Number.NaN);
  const whole = (known, value, name, own) => [known ? measured(value) : Number.NaN, live(name), alone ? own : Number.NaN].find(Number.isFinite) ?? Number.NaN;
  const own = { cpu: measured(system?.cpu?.usage_percent), memory: measured(system?.memory?.usage_percent) };
  const clusterMemory = Number(summary?.cluster_memory_measured_bytes || 0); // Of the servers that answer. 0: no exporter does.
  const local = (alone && system?.gpu?.summary) || {};
  const gpuKnown = Number(summary?.gpu_total || 0) > 0;
  const serverTemp = Number(system?.temperature?.max_celsius || 0);
  const gpuTemp = Number(summary?.max_gpu_temp_celsius || local.max_temperature_celsius || 0);
  return {
    states, own,
    nodes: latestNodes.length,
    nodesKnown: latestNodes.some((node) => !isUnsure(node)), jobsKnown: !latestJobError,
    cpuAlloc: sumOf(latestNodes, "cpu_alloc"), cpuTotal: sumOf(latestNodes, "cpu_total"),
    // The cards are still there when nobody measures them for a while.
    gpuAlloc: sumOf(latestNodes, "gpu_alloc"),
    gpuTotal: sumOf(latestNodes, "gpu_total") || Number(summary?.cluster_gpu_total || summary?.gpu_total || 0) || sumOf(latestOthers, "gpu_total") || Number(local.count || (isLate("summary") && lastGood("summary")?.cluster_gpu_total) || 0),
    gpuMeasured: gpuKnown ? Number(summary.gpu_total) : Number(local.count || 0),
    cpu: whole(clusterMemory > 0, summary?.cluster_cpu_usage_percent, "cpu", own.cpu),
    gpu: whole(gpuKnown, summary?.gpu_usage_percent, "gpu", local.count ? measured(local.avg_utilization_percent) : Number.NaN),
    memory: whole(clusterMemory > 0, summary?.cluster_memory_usage_percent, "memory", own.memory),
    memoryUsed: clusterMemory ? summary.cluster_memory_used_bytes : alone ? memoryInUse(system?.memory) : undefined,
    memoryTotal: clusterMemory || (alone ? system?.memory?.total_bytes : undefined),
    memoryWhole: Math.max(Number(summary?.cluster_memory_total_bytes || 0), alone ? Number(system?.memory?.total_bytes || 0) : 0), // Those that are off included.
    disk: measured(system?.disk?.usage_percent),
    wire: summary?.network || system?.network,
    running: jobs.filter(isRunning).length,
    pending: countJobs(jobs.filter((job) => jobStatusType(job.status) === "pending")),
    gpuWhole: Number(summary?.cluster_gpu_total || 0) || sumOf(allServers(), "gpu_total") || Number(local.count || 0),
    cores: Number(summary?.cluster_core_total || summary?.cpu_total || (alone ? system?.cpu?.logical_count : sumOf(latestNodes, "cpu_total")) || 0),
    serverTemp, gpuTemp, hottest: Math.max(serverTemp, gpuTemp),
    gpuPower: Number(summary?.gpu_power_watts || local.total_power_watts || 0)
  };
}

function totalsNow(...names) {
  const lines = names.map((name) => graphData?.series?.[name] || []);
  return (lines[0] || []).map((_, index) => {
    const values = lines.map((line) => line[index]).filter((value) => value !== null && value !== undefined);
    return values.length ? values.reduce((sum, value) => sum + value, 0) : null;
  });
}

// --- node map ---------------------------------------------------------------

function nodeCell(node, mode) {
  const type = conditionOf(node);
  const tone = SERVER_STATES[type][1];
  // Only what was measured. What Slurm gave to jobs is another number.
  const cpu = measured(node.cpu_usage_percent);
  const gpus = Number(node.gpu_total || 0);
  const rows = () => {
    const full = fullestDisk(node);
    const used = measured(node.cpu_usage_percent);
    const memory = measured(node.memory_usage_percent);
    return [
      { name: node.kind ? t("상태") : t("Slurm 상태"), value: stateText(node), color: tone },
      ...(uptimeText(node) ? [{ name: t("서버"), value: uptimeText(node) }] : []),
      ...(shownName(node.name) !== node.name ? [{ name: t("실제 이름"), value: node.name }] : []),
      ...(node.storage ? [{ name: t("저장소에서 맡은 일"), value: rolesOf(node) }] : []),
      ...(full >= 0 ? [{ name: t("가장 많이 찬 디스크"), value: Charts.format(full, "%"), color: TONE.disk }] : []),
      ...(Number.isFinite(used) ? [{ name: t("CPU 사용률"), value: Charts.format(used, "%"), color: TONE.cpu }] : []),
      ...(node.kind || isUnsure(node) ? [] : [{ name: t("CPU 할당"), value: `${node.cpu_alloc || 0} / ${node.cpu_total || 0}` }]),
      ...(Number.isFinite(memory) ? [{ name: t("메모리"), value: Charts.format(memory, "%"), color: TONE.memory }] : []),
      ...(!gpus ? [] : node.kind || isUnsure(node) ? [{ name: "GPU", value: t`${gpus}장`, color: TONE.gpu }] : [{ name: t("GPU 할당"), value: `${node.gpu_alloc || 0} / ${gpus}`, color: TONE.gpu }]),
      ...(Number.isFinite(measured(node.gpu_usage_percent)) ? [{ name: t("GPU 사용률"), value: Charts.format(node.gpu_usage_percent, "%"), color: TONE.gpu }] : []),
      ...(node.reason && isTroubled(node) ? [{ name: t("이유"), value: slurmReason(node.reason).slice(0, 60) }] : [])
    ];
  };
  const name = String(node.name || "-");
  const cell = { name, title: shownName(name), short: cellName(name), rows, node };
  // What was given to jobs says little where nothing hands out the cards.
  const cards = !usesSlurm() ? measured(node.gpu_usage_percent) : gpus && !node.kind && !isUnsure(node) ? nodeUsagePercent(node.gpu_alloc, gpus) : Number.NaN;
  const values = { cpu, memory: measured(node.memory_usage_percent), gpu: cards };
  if (mode === "state") {
    const label = node.kind === "storage" ? (node.storage?.roles || []).filter((role) => role !== "MGS").join("·") || "MGS" : Number.isFinite(cpu) && type !== "down" ? Charts.share(cpu) : "";
    return { ...cell, label, color: Charts.fade(tone, type === "idle" ? 0.2 : node.kind ? 0.26 : 0.36), edge: tone };
  }
  const value = values[mode];
  if (!Number.isFinite(value) || type === "down") return { ...cell, label: "", color: "rgba(96, 116, 140, 0.1)", edge: "rgba(96, 116, 140, 0.4)", ink: "#5d6b7a" };
  return { ...cell, label: Charts.share(value), color: Charts.ramp("cool", value / 100), edge: Charts.ramp("cool", Math.min(value / 100 + 0.18, 1)), ink: value > 65 ? "#ffffff" : undefined };
}

function sortedNodes(nodes) {
  const order = { login: 0, cpu: 1, gpu: 2, storage: 3, other: 4 };
  return nodes.slice().sort((a, b) => order[nodeFarmType(a)] - order[nodeFarmType(b)] || Charts.byName.compare(a.name, b.name));
}

// Goes there, and marks it for a moment: it may have been on the screen all the time.
function pointAt(item, block = "center") {
  if (!item) return;
  // In a long list nobody knows yet how tall the cards on the way are.
  item.scrollIntoView({ block, behavior: Charts.motion.paused || item.closest(".many") ? "auto" : "smooth" });
  item.classList.remove("found");
  requestAnimationFrame(() => item.classList.add("found"));
}

// Whoever looks after the servers gets the page of this one (server.js), everybody else its card in the list.
function showNode(name) {
  if (isScreen()) return undefined;
  if (can("ops.view")) {
    openView("server");
    nodeShown = name;
    return openServerPage(name);
  }
  const server = allServers().find((item) => item.name === name);
  if (server && !fitsServer(server)) clearFind();
  nodeFilter = "all";
  openView("nodes");
  nodeShown = name;
  drawDashboard();
  return pointAt(document.querySelector(`#nodeCardList [data-node="${CSS.escape(name)}"]`));
}

function drawNodeMap(selector, nodes, mode, options) {
  const host = document.querySelector(selector);
  if (!host) return;
  if (!nodes.length) {
    Charts.honeycomb(host, []);
    const some = allServers().length > 0;
    renderEmptyInline(selector, some ? t("해당하는 노드가 없습니다") : t("노드 정보 없음"), some ? "" : whyLate("nodes", "slurm") || t("Slurm이 연결되면 노드마다 한 칸씩 표시됩니다."));
    return;
  }
  Charts.honeycomb(host, sortedNodes(nodes).map((node) => nodeCell(node, mode)), { onSelect: (cell) => showNode(cell.name), moving: onlyNew, ...options });
}

function drawNodeKey(selector, nodes, mode) {
  const host = document.querySelector(selector);
  if (!host) return;
  if (mode !== "state") {
    const colors = [0, 0.2, 0.4, 0.6, 0.8, 1].map((part) => Charts.ramp("cool", part)).join(", ");
    host.innerHTML = `<span>0%</span><i class="ramp" style="background: linear-gradient(90deg, ${colors})"></i><span>100%</span>`;
    return;
  }
  const count = (type) => nodes.filter((node) => conditionOf(node) === type).length;
  // The states of a node are always there when Slurm tells them, all others only where there are such servers.
  const slurm = latestNodes.some((node) => !isUnsure(node));
  const states = Object.keys(SERVER_STATES).filter((type) => (slurm && NODE_STATES.some(([name]) => name === type)) || count(type));
  host.replaceChildren(...states.map((type) => {
    const item = document.createElement("span");
    const key = document.createElement("i");
    key.style.background = SERVER_STATES[type][1];
    const number = document.createElement("b");
    number.textContent = count(type);
    item.append(key, SERVER_STATES[type][0], " ", number);
    return item;
  }));
}

// --- screens ----------------------------------------------------------------

// The Windows Edition watches one PC, without Slurm.
function onWindows() {
  return document.body.classList.contains("windows-edition");
}

// "gpu[01-03,07],login1" means five nodes.
function expandHosts(text) {
  const names = [];
  (String(text || "").match(/[^,[]+(?:\[[^\]]*\][^,[]*)*/g) || []).forEach((part) => {
    const range = part.match(/^(.*?)\[([^\]]*)\](.*)$/);
    if (!range) names.push(part.trim());
    else range[2].split(",").forEach((piece) => {
      const [from, to = from] = piece.split("-");
      for (let number = Number(from); number <= Number(to) && names.length < 5000; number += 1) names.push(`${range[1]}${String(number).padStart(from.length, "0")}${range[3]}`);
    });
  });
  return names;
}

// How much of the network is in use. Cards carry as much in both directions at once, so the busier direction counts.
function networkUse(wire) {
  const [received, sent, link] = ["rx", "tx", "link"].map((way) => Number(wire?.[`${way}_bytes_per_sec`] || 0));
  const before = !link && !looksBack() && wire === latestSystem?.network ? [...(graphData?.series?.server_net_rx || []), ...(graphData?.series?.server_net_tx || [])] : [];
  busiestNetwork = Math.max(busiestNetwork, received, sent, ...before);
  const [receivedPercent, sentPercent] = [received, sent].map((bytes) => (100 * bytes) / (link || busiestNetwork));
  const percent = Math.max(receivedPercent, sentPercent);
  return {
    percent, receivedPercent, sentPercent,
    rows: [
      { name: t("받는 속도"), value: Charts.format(received, "B/s"), color: TONE.receive },
      { name: t("보내는 속도"), value: Charts.format(sent, "B/s"), color: TONE.send },
      link ? { name: wire === latestSystem?.network ? t("회선 속도") : t("회선 속도 합계"), value: linkText(link) } : { name: t("최근 최고치"), value: Charts.format(busiestNetwork, "B/s") },
      { name: link ? t("사용률") : t("최고치 대비"), value: Charts.format(percent, "%") }
    ]
  };
}

// Network cards are sold by bits, not by bytes: 1.25 GB/s is 10 Gbps.
function linkText(bytes) {
  const [size, unit] = [[1e12, "Tbps"], [1e9, "Gbps"], [1e6, "Mbps"]].find(([least]) => bytes * 8 >= least) || [1e6, "Mbps"];
  return `${Charts.format((bytes * 8) / size)} ${unit}`;
}

// More than those that are "busy": one that takes no new jobs still has its old ones.
const nodesWithJobs = () => new Set(jobs.filter(isRunning).flatMap((job) => expandHosts(job.nodelist))).size;

// The moving picture: the servers of the cluster, or the resources in use.
function drawScene(now) {
  const hero = document.querySelector("#clusterHero");
  const beside = onWindows() ? [] : latestOthers;
  hero.hidden = !window.ClusterScene || (!latestSystem && !now.nodes && !beside.length);
  if (hero.hidden) return;
  const slurm = now.nodesKnown && !onWindows();
  const many = !onWindows() && now.nodes + beside.length > 1;
  // Without exporters on the other servers only this one is measured.
  const whole = Number(latestSummary?.cluster_memory_measured_bytes || 0) > 0 ? allServers().filter((server) => Number.isFinite(measured(server.cpu_usage_percent))).length : 0;
  const { cpu, memory } = many && whole < 2 ? now.own : now;
  const anyMeasured = latestNodes.some((node) => Number.isFinite(measured(node.cpu_usage_percent)));
  const cluster = (slurm || many) && (sceneMode ? sceneMode === "nodes" : many);
  const picker = document.querySelector("#sceneMode");
  picker.hidden = !slurm && !many;
  picker.querySelectorAll("button").forEach((button) => button.setAttribute("aria-pressed", String((button.dataset.scene === "nodes") === cluster)));
  let items;
  let rings;
  const streams = [];
  const storage = beside.filter((server) => server.kind === "storage").length;
  if (cluster) {
    rings = slurm ? [{ value: share(now.cpuAlloc, now.cpuTotal) / 100, color: TONE.cpu }, ...(now.gpuTotal ? [{ value: share(now.gpuAlloc, now.gpuTotal) / 100, color: TONE.gpu }] : [])]
      : [{ value: (now.cpu || 0) / 100, color: TONE.cpu }, { value: (now.memory || 0) / 100, color: TONE.memory }];
    items = sortedNodes(allServers()).map((node) => {
      const type = conditionOf(node);
      const { name, title, short, rows } = nodeCell(node, "state");
      const cpu = measured(node.cpu_usage_percent);
      return {
        name, title, short: title === name ? short : squeeze(title, 18), rows, type, color: SERVER_STATES[type][1], alarm: isTroubled(node), off: type === "down",
        value: (node.kind === "storage" ? Math.max(fullestDisk(node), 0) : Number.isFinite(cpu) ? cpu : node.kind ? 0 : nodeUsagePercent(node.cpu_alloc, node.cpu_total)) / 100,
        lights: node.kind && usesSlurm() ? 0 : Number(node.gpu_total || 0), lit: Number((node.kind ? node.gpu_busy : node.gpu_alloc) || 0), open: (place) => (naming ? askServerName(name, place) : showNode(name))
      };
    });
    const place = new Map(items.map((item, index) => [item.name, index]));
    jobs.filter(isRunning).forEach((job) => expandHosts(job.nodelist).forEach((name, part) => {
      if (place.has(name)) streams.push({ to: place.get(name), color: Number(job.gpus) > 0 ? TONE.gpu : TONE.cpu, seed: ((Number.parseInt(job.id, 10) || 0) * 0.618 + part * 0.37) % 1 });
    }));
    // A server of the storage is connected all the time, also when nobody reads or writes.
    items.forEach((item, to) => { if (item.type === "linked") streams.push({ to, color: TONE.storage, seed: (0.31 + to * 0.618) % 1, out: 0.12, back: 0.2 }); });
  } else {
    const gpus = latestSystem?.gpu?.gpus || [];
    const inUse = slurm && many ? now.gpuAlloc : gpus.length ? gpus.filter((gpu) => Number(gpu.utilization_percent) > 5).length : Number(latestSummary?.gpu_used || 0);
    const network = networkUse(now.wire);
    items = [
      { name: "CPU", value: cpu, color: TONE.cpu },
      { name: t("메모리"), value: memory, color: TONE.memory },
      { name: many ? t("서버 디스크") : t("디스크"), value: now.disk, color: fullTone(now.disk, TONE.disk, limitAt(latestSystem?.disk?.path)) },
      ...(now.gpuTotal ? [{ name: "GPU", value: now.gpu, color: TONE.gpu, lights: now.gpuTotal, lit: inUse }] : []),
      ...(now.wire ? [{ name: t("네트워크"), value: network.percent, color: TONE.receive, rows: network.rows, out: network.sentPercent / 100, back: network.receivedPercent / 100 }] : [])
    ].map((item) => ({ rows: [{ name: t("사용률"), value: Charts.format(item.value, "%"), color: item.color }], ...item, value: (item.value || 0) / 100 }));
    items.forEach((item, to) => streams.push({ to, color: item.color, seed: 0.2 + to * 0.23, out: item.out, back: item.back }));
    rings = items.map(({ value, color }) => ({ value, color }));
  }
  window.ClusterScene.update({ items: items.map(nightly), streams: streams.map(nightly), rings: rings.map(nightly), waiting: now.pending, load: ((cluster && slurm ? share(now.cpuAlloc, now.cpuTotal) : cpu) || 0) / 100 });
  setText("#heroTitle", cluster || (many && whole > 1) ? t("라이브 클러스터") : t("라이브 서버"));
  const names = document.querySelector("#sceneNames");
  names.hidden = !cluster || !can("racks.arrange");
  if (names.hidden) setNaming(false);
  names.setAttribute("aria-pressed", String(naming));
  setText("#heroText", naming ? t("이름을 바꿀 서버를 누르세요. 이름은 D-aquila 화면에서만 바뀝니다. 다 했으면 위의 버튼을 다시 누르세요.") : !cluster ? (many && whole > 1 ? t`서버 ${whole}대가 지금 쓰는 자원입니다.` : t("이 서버가 지금 쓰는 자원입니다.")) : [
    ...(slurm && now.jobsKnown ? [now.running ? t`노드 ${nodesWithJobs() || now.states.busy}대에서 작업 ${now.running.toLocaleString(LOCALE)}개가 실행 중입니다.` : t("지금 실행 중인 작업이 없습니다."), now.pending ? t`${now.pending.toLocaleString(LOCALE)}개가 차례를 기다립니다.` : ""]
      : isUnknown("nodes") ? [t("서버들이 지금 어떤지 알 수 없습니다."), whyLate("nodes")] : [t`서버 ${now.nodes + beside.length}대를 지켜보고 있습니다.`]),
    storage && !isUnknown("nodes") ? t`저장소 서버 ${storage}대가 함께 보입니다.` : "",
    oldValue("nodes", "slurm", "jobs") ? `(${oldValue("nodes", "slurm", "jobs").text})` : ""
  ].filter(Boolean).join(" "));
  const waiting = ["dot", TONE.pending, t("가운데에 모인 점: 대기 중인 작업")];
  const keys = cluster ? [
    ["bar", TONE.busy, slurm && !anyMeasured ? t("기둥 높이: CPU 할당") : t("기둥 높이: CPU 사용률")], ...(storage ? [["bar", TONE.storage, t("저장소 서버: 디스크 사용률")]] : []),
    ...(slurm ? [["stream", TONE.cpu, t("빛줄기: 실행 중인 작업")]] : []), ...(slurm && now.gpuTotal ? [["stream", TONE.gpu, t("GPU 작업")], ["dot", TONE.gpu, t("기둥 위 불빛: 할당된 GPU")]] : now.gpuTotal && !usesSlurm() ? [["dot", TONE.gpu, t`기둥 위 불빛: ${t("사용 중인")} GPU`]] : []), ...(storage ? [["stream", TONE.storage, t("저장소 연결")]] : []),
    ["ring", TONE.cpu, !slurm ? t("가운데 고리: CPU와 메모리 사용률") : now.gpuTotal ? t("가운데 고리: 할당된 CPU와 GPU") : t("가운데 고리: 할당된 CPU")], ...(slurm ? [waiting] : [])
  ] : [
    ["bar", TONE.plain, t("기둥 높이와 가운데 고리: 사용률")], ...(now.gpuTotal ? [["dot", TONE.gpu, t`기둥 위 불빛: ${slurm && many ? t("할당된") : t("사용 중인")} GPU`]] : []), ...(now.pending ? [waiting] : [])
  ];
  const key = document.querySelector("#heroKey");
  if (key.shown === String(keys)) return;
  key.shown = String(keys);
  key.replaceChildren(...keys.map(([kind, color, text]) => {
    const item = document.createElement("span");
    const mark = document.createElement("i");
    mark.className = kind;
    mark.style.setProperty("--tone", atNight(color));
    item.append(mark, text);
    return item;
  }));
}

window.addEventListener("cluster-scene-ready", () => drawDashboard());

// The shared file system that is filled the most. One of unknown size is still better than none.
const fullestStorage = () => sharedPlaces().sort((a, b) => (b.usage_percent ?? -1) - (a.usage_percent ?? -1))[0];
const spaceLeft = (item) => (Number.isFinite(measured(item.usage_percent)) ? t`${formatBytes(item.free_bytes)} 남음` : "");
const whyUnknown = (item) => (item.silent ? t("응답 없음") : item.connected ? t("크기를 모름") : item.waiting ? t("쉬는 중") : item.connected === null ? t("확인하는 중") : t("연결 끊김"));

// Buttons for GPUs only lead to empty pictures where there are none.
function showGpuButtons() {
  document.querySelectorAll('[data-node-map] [data-mode="gpu"], #nodeFilter [data-filter="gpu"]').forEach((button) => { button.hidden = withoutGpus(); });
  document.querySelectorAll('[data-node-map] [data-mode="gpu"]').forEach((button) => { button.textContent = usesSlurm() ? t("GPU 할당") : "GPU"; });
}

function* drawOverview() {
  const now = currentNumbers();
  const slurm = now.nodesKnown && !onWindows();
  const [old, oldJobs] = [liveIsFresh() ? null : oldValue("summary"), oldValue("jobs")];
  const gpuUnknown = !now.gpuTotal && isLate("targets");
  // A cluster without GPUs has something better to show in their place.
  const storage = withoutGpus() ? fullestStorage() : null;
  drawScene(now);
  yield;
  const upNodes = now.states.busy + now.states.idle;
  const line = (name) => (Number.isFinite(now[name]) ? track(name) : []);
  const wire = latestSummary?.network; // Of all servers.
  // On the wall only the picture and these numbers are seen.
  tiles(wall.open ? "#wallNumbers" : "#overviewStats", [
    { key: "cpu", label: t("CPU 사용률"), value: now.cpu, unit: "%", color: TONE.cpu, points: line("cpu"), old, note: slurm ? t`${now.cpuAlloc.toLocaleString(LOCALE)} / ${now.cpuTotal.toLocaleString(LOCALE)} 코어 할당` : now.cores ? t`${now.cores.toLocaleString(LOCALE)} 코어` : Number.isFinite(now.cpu) ? "" : whyNoNumber("summary") },
    storage ? { key: "storage", label: t("저장소 사용률"), value: measured(storage.usage_percent), text: whyUnknown(storage), unit: "%", color: TONE.storage, points: storageData?.series[`storage:${storage.name}`] || [], note: [calledOf(storage), spaceLeft(storage)].filter(Boolean).join(", ") }
      : { key: "gpu", label: t("GPU 사용률"), value: now.gpu, text: now.gpuTotal || gpuUnknown ? "–" : t("없음"), unit: "%", color: TONE.gpu, points: track("gpu"), old, note: !now.gpuTotal ? (gpuUnknown ? whyNoNumber("targets") : t("GPU가 감지되지 않음")) : slurm ? t`${now.gpuAlloc} / ${now.gpuTotal}장 할당` : t`${now.gpuTotal}장` },
    { key: "memory", label: t("메모리 사용률"), value: now.memory, unit: "%", color: TONE.memory, points: line("memory"), old, note: now.memoryTotal ? `${formatBytes(now.memoryUsed)} / ${formatBytes(now.memoryTotal)}${now.memoryTotal < 0.95 * now.memoryWhole ? ` (${t("답하는 서버만")})` : ""}` : Number.isFinite(now.memory) ? "" : whyNoNumber("summary") },
    ...(slurm || jobs.length || expectsSlurm() ? [
      { key: "running", label: t("실행 중인 작업"), value: now.jobsKnown ? now.running : null, unit: "count", color: TONE.running, points: graphData?.series?.jobs_running || [], old: oldJobs, note: now.jobsKnown ? "Slurm" : brief(latestJobError), why: latestJobError },
      { key: "pending", label: t("대기 중인 작업"), value: now.jobsKnown ? now.pending : null, unit: "count", color: TONE.pending, points: graphData?.series?.jobs_pending || [], old: oldJobs, note: !now.jobsKnown ? brief(latestJobError) : now.pending ? t("자원을 기다리는 중") : t("기다리는 작업 없음"), why: latestJobError },
      { key: "nodes", label: t("가동 중인 노드"), value: now.nodesKnown ? upNodes : null, unit: "count", of: now.nodes, color: !now.nodesKnown ? TONE.other : now.states.down ? TONE.down : now.states.warn ? TONE.warn : TONE.idle, points: totalsNow("nodes_busy", "nodes_idle"), lines: nodeAnswers(now) }
    ] : allServers().length > 1 ? [
      ...serverTiles(now, {}).filter(({ key }) => key === "on"),
      { key: "network", label: t("네트워크"), value: wire ? Number(wire.rx_bytes_per_sec || 0) + Number(wire.tx_bytes_per_sec || 0) : null, unit: "B/s", color: TONE.receive, points: wire ? totalsNow("net_rx", "net_tx") : [], old, note: t("받기 + 보내기") }
    ] : [
      { key: "disk", label: t("디스크 사용률"), value: now.disk, unit: "%", color: TONE.disk, points: serverTrack("disk"), note: latestSystem?.disk ? t`${formatBytes(latestSystem.disk.free_bytes)} 남음` : "" },
      ...(noLoadHere(latestSystem) ? [] : [{ key: "load", label: t("시스템 부하"), value: measured(latestSystem?.cpu?.load1), unit: "load", color: TONE.plain, points: serverTrack("load1"), note: latestSystem?.cpu ? t`${latestSystem.cpu.logical_count || "-"} 코어` : whyLate("system") }])
    ])
  ], onlyNew);
  if (wall.open) return;
  yield;
  drawLines("#usageChart", { unit: "%", min: 0, max: 100, label: t("사용률 추이") }, [
    { key: "cpu", name: trackName("cpu", "CPU"), color: TONE.cpu }, ...(withoutGpus() ? [] : [{ key: "gpu", name: trackName("gpu", "GPU"), color: TONE.gpu }]), { key: "memory", name: trackName("memory", t("메모리")), color: TONE.memory }
  ], { cpu: track("cpu"), gpu: track("gpu"), memory: track("memory") });
  if (onlyNew && briefly) return;
  yield;
  const gauges = document.querySelector("#overviewGauges");
  const shown = [
    ...(slurm ? [{ key: "cpu", label: t("CPU 할당"), value: share(now.cpuAlloc, now.cpuTotal), note: `${now.cpuAlloc.toLocaleString(LOCALE)} / ${now.cpuTotal.toLocaleString(LOCALE)}`, color: TONE.cpu }] : [{ key: "cpu", label: "CPU", value: now.cpu, note: now.cores ? t`${now.cores.toLocaleString(LOCALE)} 코어` : "", color: TONE.cpu }]),
    storage ? { key: "storage", label: calledOf(storage), value: measured(storage.usage_percent), note: spaceLeft(storage) || whyUnknown(storage), color: TONE.idle, levels: fullLevels(limitAt(storage.folder)) }
      : { key: "gpu", label: slurm ? t("GPU 할당") : "GPU", value: slurm ? share(now.gpuAlloc, now.gpuTotal) : now.gpu, note: now.gpuTotal ? t`${slurm ? `${now.gpuAlloc} / ` : ""}${now.gpuTotal}장` : gpuUnknown ? "" : t("없음"), color: TONE.gpu },
    { key: "memory", label: t("메모리"), value: now.memory, note: now.memoryWhole ? formatBytes(now.memoryWhole) : "", color: TONE.memory },
    { key: "disk", label: t("서버 디스크"), value: now.disk, note: latestSystem?.disk ? t`${formatBytes(latestSystem.disk.free_bytes)} 남음` : "", color: TONE.idle, levels: fullLevels(limitAt(latestSystem?.disk?.path)) }
  ];
  shown.forEach((item, index) => {
    const host = gauges.children[index] || gauges.appendChild(document.createElement("div"));
    Charts.gauge(host, item);
  });
  yield;
  drawNodeMap("#overviewNodes", allServers(), nodeMapMode, { height: 280, maxSize: 34 });
  yield;
  drawLines("#jobFlowChart", { unit: "count", min: 0, stacked: true, label: t("작업 수 추이"), empty: t("Slurm 작업 기록이 아직 없습니다.") }, [
    { key: "jobs_running", name: t("실행 중"), color: TONE.running }, { key: "jobs_pending", name: t("대기 중"), color: TONE.pending }
  ]);
  if (onlyNew) return;
  yield;
  showGpuButtons();
  drawNodeKey("#overviewNodeKey", allServers(), nodeMapMode);
  drawStorage();
  drawServicesPanel();
  yield;
  drawHealth(now);
  const site = latestSummary?.site || {};
  facts("#serverProfile", [
    [t("서버"), latestSystem?.hostname], ["IP", latestSystem?.ip_address], [t("운영체제"), formatOs(latestSystem?.os), true],
    [t("전체 CPU"), now.cores ? t`${Math.round(now.cores).toLocaleString(LOCALE)} 코어` : ""], [t("전체 GPU"), now.gpuWhole ? t`${now.gpuWhole}장` : gpuUnknown ? "" : t("없음")],
    [t("켜진 시간"), formatSpan(latestSystem?.uptime_seconds)], [t("서버 시각"), formatClock(latestSystem?.time)],
    [t("위치"), [site.name, site.facility].filter(Boolean).join(" · ") || (latestSummary ? t("설정 안 함") : ""), true]
  ]);
}

// The Lustre client of this server gives no answer any more. What it said last is not how it is now.
const storageUnseen = () => t`${formatWhen(latestStorage.last_answer * 1000)}에 마지막으로 확인했습니다. 지금 저장소 서버가 어떤지는 알 수 없습니다. D-aquila가 설치된 서버에서 lctl 명령이 답하는지 확인하세요.`;

// The file systems that many servers share, and the servers behind them.
function drawStorage() {
  const { servers = [] } = latestStorage;
  const places = sharedPlaces();
  document.querySelector("#storagePanel").hidden = !places.length && !servers.length;
  document.querySelector("#storagePanel .storage-view").classList.toggle("alone", !servers.length);
  Charts.bars(document.querySelector("#storageSpace"), places.map((item) => {
    const full = measured(item.usage_percent);
    return { name: calledOf(item), note: spaceLeft(item), value: full || 0, text: Number.isFinite(full) ? Charts.format(full, "%") : whyUnknown(item), ...limitLook(item.folder, calledOf(item), full, Number.isFinite(full) ? item.days_left : null) };
  }), t("연결된 저장소가 없습니다."));
  put("storageServers", (latestStorage.last_answer ? `<p class="care-hint">${escapeHtml(storageUnseen())}</p>` : "") + servers.map((server) => {
    const [condition, state] = STORAGE_STATES[server.state] || STORAGE_STATES.unknown;
    return `<button type="button" data-server="${escapeHtml(server.name)}" title="${escapeHtml([server.name, server.address].filter(Boolean).join(" · "))}" style="--tone:${SERVER_STATES[condition][1]}"><i></i><span>${escapeHtml(shownName(server.name))}<small>${escapeHtml(server.roles.join(" · "))}</small></span><strong>${escapeHtml(state)}</strong></button>`;
  }).join(""));
}

document.querySelector("#storageServers").addEventListener("click", ({ target }) => {
  const name = target.closest("[data-server]")?.dataset.server;
  if (name) showNode(name);
});

// One line for every box, however many of its disks fail together.
function diskTroubles() {
  // "named": the slots are names of disks, because nobody knows their bays.
  const title = (name, broken, named, which) => (named
    ? (broken ? t`${name} 디스크 고장 (${which})` : t`${name} 디스크 이상 징후 (${which})`)
    : (broken ? t`${name} 디스크 고장 (슬롯 ${which})` : t`${name} 디스크 이상 징후 (슬롯 ${which})`));
  const level = (state) => (state === "failed" ? "bad" : "warn");
  // "more": what concerns no single disk, such as a shelf that is gone. The server has the words for it.
  return [...(latestDisks.more || []).map((one) => ({ level: level(one.state), title: fromServer(one.title), detail: fromServer(one.detail) })), ...(latestDisks.troubles || []).map(({ name, state, slots, named, why }) => ({
    level: level(state),
    title: title(name, state === "failed", named, someOf(slots)),
    detail: [fromServer(why), t("하드웨어 화면의 랙에서 어느 디스크인지 볼 수 있습니다.")].filter(Boolean).join(". ")
  }))];
}

const someOf = (slots) => slots.slice(0, 5).join(", ") + (slots.length > 5 ? t` 외 ${slots.length - 5}개` : "");

// Two questions about the nodes with two answers: what Slurm thinks of them, and whether the servers are on.
function nodeAnswers(now) {
  const troubled = now.states.warn + now.states.down;
  const off = latestNodes.filter((node) => node.on === false && conditionOf(node) === "down").length;
  const old = oldValue("nodes", "slurm");
  if (!now.nodesKnown) {
    // Slurm is silent. Whether the servers are on may still be known.
    const others = latestOthers.filter((server) => !isUnsure(server) && typeof server.on === "boolean");
    const on = others.filter((server) => server.on).length;
    const unsure = allServers().length - others.length;
    return [
      { name: "Slurm", text: isLate("slurm") ? t("응답 없음") : t("확인 안 됨"), color: isLate("slurm") ? TONE.down : TONE.other, title: whyLate("slurm", "nodes") },
      { name: t("서버"), text: !others.length ? t("확인 안 됨") : unsure > 0 ? t`${on}대 켜짐, ${unsure}대는 모름` : t`${others.length}대 중 ${on}대 켜짐`, color: !others.length ? TONE.other : on < others.length ? TONE.down : TONE.idle, title: whyLate("nodes") }
    ];
  }
  const running = latestNodes.filter((node) => node.on && Number.isFinite(measured(node.uptime_seconds))).sort((a, b) => a.uptime_seconds - b.uptime_seconds);
  const [newest] = running;
  const since = !newest ? t("켜진 시간을 모름") : latestNodes.length === 1 || newest.uptime_seconds < 60 ? uptimeText(newest) : t`켜진 지 ${roughSpan(newest.uptime_seconds, 1)} 이상`;
  return [
    {
      name: "Slurm", text: [old?.text, troubled ? t`확인할 노드 ${troubled}대` : old ? "" : t("모두 정상")].filter(Boolean).join(" · "), color: now.states.down ? TONE.down : troubled ? TONE.warn : old ? TONE.other : TONE.idle,
      title: old?.why
    },
    {
      name: t("서버"), text: off ? t`${off}대가 답하지 않음` : since, color: off ? TONE.down : newest ? TONE.idle : TONE.other,
      title: newest && !off && latestNodes.length > 1 ? t`가장 최근에 켜진 서버는 ${shownName(newest.name)}, ${roughSpan(newest.uptime_seconds) || t("방금", "ago")} 전` : ""
    }
  ];
}

function drawHealth(now) {
  const connected = serverAnswers;
  const { level, title, detail } = sumTroubles(troubleRows());
  const badge = document.querySelector("#healthBadge");
  badge.textContent = connected ? TROUBLE_BADGES[level] : t("연결 안 됨");
  badge.className = `health-badge ${level}`;
  setText("#healthTitle", title);
  setText("#healthDetail", detail);
  const slurm = (now.nodesKnown || jobs.length > 0) && !isLate("slurm") && !isAway("nodes");
  const slurmInstead = isLate("slurm") && expectsSlurm() ? [t("응답 없음"), "bad"] : isLate("nodes") ? [t("확인 안 됨")] : [];
  const prometheus = latestTargets.length > 0 && !isAway("targets");
  const { filesystems = [], servers = [] } = latestStorage;
  const away = servers.filter((server) => server.state === "away").length;
  const broken = (latestDisks.troubles || []).filter((trouble) => trouble.state === "failed").reduce((sum, { slots }) => sum + slots.length, 0);
  // Nobody knows how any of them is now. That is not "fine".
  const unseen = filesystems.length > 0 && servers.length > 0 && servers.every((server) => server.state === "unknown");
  const strange = (latestDisks.more || []).length;
  // Those that somebody can see are fine. Of the others nobody knows it, so the light is not green.
  const { count: quiet = 0 } = latestDisks.silent || {};
  const blind = [latestDisks.hidden ? t`서버 ${latestDisks.hidden}대는 볼 수 없음` : "", quiet ? t`${quiet}개는 소식 없음` : ""].filter(Boolean).join(" · ");
  const seen = (latestDisks.troubles || []).length ? t("고장 없음") : t("정상");
  const partsThat = (level) => sumOf(latestParts.troubles || [], level);
  const signals = [
    ["D-aquila", connected], ...(usesSlurm() ? [["Slurm", slurm, ...slurmInstead]] : []), ...(can("ops.view") ? [["Prometheus", prometheus, isLate("targets") && !lateAnswers.get("targets").told ? t("확인 안 됨") : ""]] : []),
    ...(filesystems.length ? [[t("저장소 (Lustre)"), !cutOff().length && !away && !unseen, unseen && !cutOff().length ? t("확인 안 됨") : away && !cutOff().length ? t`서버 ${away}대 응답 없음` : "", unseen && !cutOff().length ? "" : "bad"]] : []),
    ...(latestDisks.count ? [[t`디스크 ${latestDisks.count}개`, !broken && !strange && !latestDisks.unseen && !blind, broken ? t`${broken}개 고장` : strange ? t("확인 필요") : latestDisks.unseen ? t("확인 안 됨") : `${seen} · ${blind}`, broken || strange ? "bad" : "", seen]] : blind ? [[t("디스크"), false, blind]] : []),
    ...(latestGear.count ? [[t`스위치·전원 장치 ${latestGear.count}대`, !latestGear.bad && !latestGear.unknown, latestGear.bad ? t`문제 ${latestGear.bad}대` : t("확인 안 됨"), latestGear.bad ? "bad" : "", latestGear.warn || latestGear.noted ? t("고장 없음") : t("정상")]] : []),
    ...(latestParts.count ? [[t`서버 부품 ${latestParts.count}개`, !partsThat("bad") && !latestParts.unseen, partsThat("bad") ? t`${partsThat("bad")}개 고장` : t("확인 안 됨"), partsThat("bad") ? "bad" : "", partsThat("warn") || latestParts.noted ? t("고장 없음") : t("정상")]] : [])
  ];
  put("healthSignals", signals.map(([name, on, instead, tone = "", fine = t("연결됨")]) => `<div class="${on ? "on" : tone}"><i></i><span>${name}</span><strong>${on ? fine : instead || t("연결 안 됨")}</strong></div>`).join(""));
}

// Everything on this screen is about one server, and there may be many others.
function drawWhichServer(system) {
  const name = system?.hostname ? shownName(shortName(system.hostname)) : "–";
  setText("#resourceServer", name);
  setText("#resourceServerNote", system ? [t("D-aquila가 설치된 서버"), formatOs(system.os), system.ip_address, uptimeText({ on: true, uptime_seconds: system.uptime_seconds })].filter(Boolean).join(" · ") : "");
  document.querySelector("#resourceOthers").hidden = allServers().length < 2;
}

// Windows does not count how much work waits.
const noLoadHere = (system) => system?.cpu?.load1 === null;

function* drawResources() {
  const system = latestSystem;
  drawWhichServer(system);
  const network = system?.network ? Number(system.network.rx_bytes_per_sec || 0) + Number(system.network.tx_bytes_per_sec || 0) : null;
  const old = liveIsFresh() ? null : oldValue("system");
  const why = system ? "" : whyLate("system");
  const load = measured(system?.cpu?.load1);
  const cores = Number(system?.cpu?.logical_count || 0);
  const temperature = Number(system?.temperature?.max_celsius || 0);
  tiles("#resourceStats", [
    { key: "cpu", label: t("CPU 사용률"), value: measured(system?.cpu?.usage_percent), unit: "%", color: TONE.cpu, points: serverTrack("cpu"), note: system?.cpu ? t`${cores} 스레드 / ${system.cpu.physical_count || "-"} 코어` : why, old },
    ...(noLoadHere(system) ? [] : [{ key: "load", label: t("부하 (1분)"), value: load, unit: "load", color: TONE.plain, points: serverTrack("load1"), note: cores && Number.isFinite(load) ? t`코어당 ${(load / cores).toFixed(2)}` : "" }]),
    { key: "memory", label: t("메모리"), value: measured(system?.memory?.usage_percent), unit: "%", color: TONE.memory, points: serverTrack("memory"), note: system?.memory ? t`${formatBytes(system.memory.available_bytes)} 남음` : "" },
    { key: "network", label: t("네트워크"), value: network, unit: "B/s", color: TONE.receive, points: totalsNow("server_net_rx", "server_net_tx"), note: t("받기 + 보내기") },
    { key: "disk", label: t("디스크 사용률"), value: measured(system?.disk?.usage_percent), unit: "%", color: TONE.disk, points: serverTrack("disk"), note: system?.disk ? t`${formatBytes(system.disk.free_bytes)} 남음` : "" },
    { key: "temp", label: t("서버 온도"), value: temperature || null, text: system ? t("센서 없음") : "–", unit: "°C", color: TONE.heat, points: serverTrack("temp"), old: oldValue("system"), note: temperature ? t("가장 뜨거운 센서") : "" }
  ], onlyNew);
  yield;
  drawLines("#serverCpuChart", { unit: "%", min: 0, max: 100, label: t("CPU 사용률") }, [{ key: "server_cpu", name: "CPU", color: TONE.cpu }]);
  yield;
  element("serverLoadPanel").hidden = noLoadHere(system);
  drawLines("#serverLoadChart", { unit: "load", min: 0, label: t("시스템 부하"), limits: cores ? [{ value: cores, name: t("코어 수"), color: TONE.other }] : [] }, [
    { key: "server_load1", name: t("1분"), color: "#6aabf1" }, { key: "server_load5", name: t("5분"), color: "#2a7fd0" }, { key: "server_load15", name: t("15분"), color: "#0c437f" }
  ]);
  yield;
  drawLines("#serverMemoryChart", { unit: "%", min: 0, max: 100, label: t("메모리 사용률") }, [{ key: "server_memory", name: t("메모리"), color: TONE.memory }]);
  yield;
  drawLines("#serverNetworkChart", { unit: "B/s", label: t("네트워크") }, [
    { key: "server_net_rx", name: t("받기"), color: TONE.receive }, { key: "server_net_tx", name: t("보내기 (아래쪽)"), color: TONE.send, below: true }
  ]);
  yield;
  drawLines("#serverDiskChart", { unit: "B/s", label: t("디스크 입출력") }, [
    { key: "server_disk_read", name: t("읽기"), color: TONE.receive }, { key: "server_disk_write", name: t("쓰기 (아래쪽)"), color: TONE.send, below: true }
  ]);
  if (onlyNew) return;
  yield;
  Charts.bars(document.querySelector("#filesystemList"), (system?.filesystems || []).map((disk) => {
    const name = disk.label ? `${disk.label} (${disk.mountpoint || "-"})` : calledOf({ ...disk, folder: disk.mountpoint || "-" });
    return {
      name, note: disk.silent ? "" : `${formatBytes(disk.used_bytes)} / ${formatBytes(disk.total_bytes)}`, ...(disk.silent ? { text: t("응답 없음") } : {}),
      value: Number(disk.usage_percent || 0), ...limitLook(disk.mountpoint, name, Number(disk.usage_percent || 0), disk.days_left)
    };
  }), why || t("마운트 정보를 읽을 수 없습니다."));
  const size = (bytes) => (Number.isFinite(measured(bytes)) ? formatBytes(bytes) : "");
  const count = (times) => (Number.isFinite(measured(times)) ? Number(times).toLocaleString(LOCALE) : "");
  facts("#serverFacts", [
    [t("메모리 사용"), system?.memory ? `${formatBytes(memoryInUse(system.memory))} / ${formatBytes(system.memory.total_bytes)}` : ""],
    [t("부하 1 / 5 / 15분"), system?.cpu && !noLoadHere(system) ? `${system.cpu.load1} / ${system.cpu.load5} / ${system.cpu.load15}` : ""],
    [t("받은 양 (부팅 후)"), size(system?.network?.bytes_recv)], [t("보낸 양 (부팅 후)"), size(system?.network?.bytes_sent)],
    [t("읽은 양 (부팅 후)"), size(system?.disk_io?.read_bytes)], [t("쓴 양 (부팅 후)"), size(system?.disk_io?.write_bytes)],
    [t("읽기 횟수"), count(system?.disk_io?.read_count)], [t("쓰기 횟수"), count(system?.disk_io?.write_count)],
    [t("부팅한 시각"), system?.boot_time ? new Date(system.boot_time).toLocaleString(LOCALE) : ""], [t("켜진 시간"), system ? formatSpan(system.uptime_seconds) : ""]
  ]);
}

function* drawGraphs() {
  const now = currentNumbers();
  // Buttons for numbers that this cluster cannot have would only lead to empty graphs.
  // Before the graphs are there nobody can tell whether power is measured. What was chosen stays chosen.
  const useless = { gpu: withoutGpus(), gpu_temp: withoutGpus(), gpu_power: withoutGpus(), power: !!graphData && !hasTrack("power") };
  if (useless[nodeMetric]) [nodeMetric] = Object.keys(NODE_METRICS);
  const metric = NODE_METRICS[nodeMetric];
  const data = nodeGraphs.get(nodeMetric);
  document.querySelectorAll("#nodeMetricPicker button").forEach((button) => {
    button.setAttribute("aria-pressed", String(button.dataset.metric === nodeMetric));
    button.hidden = !!useless[button.dataset.metric];
  });
  const host = document.querySelector("#nodeHeatMap");
  document.querySelector('[data-view-panel="graphs"]').classList.toggle("no-lines", !graphData);
  document.querySelector('[data-view-panel="graphs"]').classList.toggle("no-nodes", !nodeGraphs.size);
  if (data && !(onlyNew && host.chart?.source === data)) {
    const chart = host.chart || new Charts.HeatMap(host, { label: t("노드별 추이") });
    chart.source = data;
    chart.set(withNames(data), { unit: metric.unit, min: metric.min ?? 0, max: metric.max, ramp: metric.ramp, empty: whyEmpty(data, t("이 구간에는 기록이 없습니다.")) });
    if (!onlyNew) drawAbsent(data);
    yield;
    const rows = Object.entries(data.nodes);
    const at = (index, pick) => {
      const values = rows.map(([, line]) => line[index]).filter((value) => value !== null);
      return values.length ? pick(values) : null;
    };
    const columns = Array.from({ length: data.count }, (_, index) => index);
    const spread = {
      ...data, series: {
        high: columns.map((index) => at(index, (values) => Math.max(...values))),
        mean: columns.map((index) => at(index, (values) => values.reduce((sum, value) => sum + value, 0) / values.length)),
        low: columns.map((index) => at(index, (values) => Math.min(...values)))
      }, past: looksBack()
    };
    const lines = document.querySelector("#nodeSpreadChart");
    const options = { unit: metric.unit, min: metric.min === undefined ? 0 : undefined, max: metric.unit === "%" ? 100 : undefined, label: t("노드 사이의 차이") };
    const series = [{ key: "high", name: t("가장 높은 노드"), color: "#3f4d5c" }, { key: "mean", name: t("평균"), color: metric.tone }, { key: "low", name: t("가장 낮은 노드"), color: "#9aa6b2" }];
    (lines.chart || new Charts.LineChart(lines, { series })).set(spread, series, options);
    yield;
    const then = moment?.time >= data.start ? Math.round((moment.time - data.start) / data.step) : data.count;
    // A long time has no one moment that counts.
    const whole = looksBack() && then >= data.count;
    const place = whole ? null : Math.min(then, data.count - 1);
    const highest = nodeMetric === "gpu_temp";
    const overall = (values) => (highest ? Math.max(...values) : values.reduce((sum, value) => sum + value, 0) / values.length);
    const latest = rows.map(([name, line]) => ({ name, value: whole ? overall(line.filter((value) => value !== null)) : line[place] ?? line[place - 1] })).filter((row) => Number.isFinite(row.value)).sort((a, b) => b.value - a.value).slice(0, 10);
    const top = metric.max || Math.max(...latest.map((row) => row.value), 1);
    Charts.bars(document.querySelector("#busiestNodes"), latest.map((row) => ({ name: shownName(row.name), value: (row.value / top) * 100, text: Charts.format(row.value, metric.unit), color: metric.tone })), t("표시할 노드가 없습니다."));
    setText("#busiestTitle", t`${metric.most} 가장 높은 노드`);
    setText("#busiestWhen", !looksBack() ? t("가장 최근 값으로 정렬했습니다.") : !whole ? t("그때의 값으로 정렬했습니다.") : highest ? t("이 기간에 가장 높았던 값으로 정렬했습니다.") : t("이 기간의 평균으로 정렬했습니다."));
    setText("#nodeGraphCells", aboutCells(data, highest));
  }
  yield;
  drawLines("#clusterUsageChart", { unit: "%", min: 0, max: 100, label: t("실제 사용률") }, [
    { key: "cpu", name: trackName("cpu", "CPU"), color: TONE.cpu }, { key: "gpu", name: trackName("gpu", "GPU"), color: TONE.gpu }, { key: "memory", name: trackName("memory", t("메모리")), color: TONE.memory }, { key: "gpu_memory", name: t("GPU 메모리"), color: TONE.power }
  ].filter(({ key }) => !key.startsWith("gpu") || !withoutGpus()), { cpu: track("cpu"), gpu: track("gpu"), memory: track("memory"), gpu_memory: graphData?.series?.gpu_memory || [] });
  yield;
  drawLines("#allocationChart", { unit: "%", min: 0, max: 100, label: t("Slurm 할당률"), empty: t("Slurm 기록이 아직 없습니다.") }, [
    { key: "cpu_alloc", name: t("CPU 할당"), color: TONE.cpu }, ...(withoutGpus() ? [] : [{ key: "gpu_alloc", name: t("GPU 할당"), color: TONE.gpu }])
  ]);
  yield;
  drawNodeStates("#nodeStateChart");
  yield;
  drawLines("#jobCountChart", { unit: "count", min: 0, stacked: true, label: t("작업 수"), empty: t("Slurm 작업 기록이 아직 없습니다.") }, [
    { key: "jobs_running", name: t("실행 중"), color: TONE.running }, { key: "jobs_pending", name: t("대기 중"), color: TONE.pending }
  ]);
  yield;
  drawWatts("#wattsChart", t("전력 기록이 없습니다. 모으는 방법은 전력/온도 화면에 있습니다."));
  if (onlyNew) return;
  yield;
  drawStorageHistory();
  Charts.donut(document.querySelector("#nodeStateDonut"), NODE_STATES.map(([type, name]) => ({ name, value: now.nodesKnown ? now.states[type] : Number.NaN, color: TONE[type] })), now.nodes === 1 ? t("노드", "one") : t("노드", "total"));
}

// What one cell in the picture of all servers stands for, where that is not plain to see, and since when there are any.
function aboutCells(data, highest) {
  const begins = Array.from({ length: data.count }, (_, index) => index).find((index) => Object.values(data.nodes || {}).some((line) => line[index] !== null)) ?? 0;
  return !looksBack() ? "" : [
    data.step >= 3600 && (highest ? t`한 칸은 ${roughSpan(data.step)} 가운데 가장 높은 값입니다.` : t`한 칸은 ${roughSpan(data.step)}의 평균입니다.`),
    data.hourly && t`${formatWhen(data.hourly * 1000)}까지는 한 시간에 값이 하나씩이고, 그 바로 뒤는 한 시간까지 비어 있을 수 있습니다.`,
    begins > 1 && t`여기에는 ${formatWhen((data.start + begins * data.step) * 1000)}부터의 값이 있습니다.`
  ].filter(Boolean).join(" ");
}

const withNames = (data) => ({ ...data, nodes: Object.fromEntries(Object.entries(data.nodes || {}).map(([name, line]) => [shownName(name), line])) });
const shortName = (name) => (/^[\d.]+$/.test(name) ? name : String(name || "").split(".")[0]);

// D-aquila keeps the power of so many single servers and no more. of: how many there are.
const cutText = ({ of, nodes }) => (of ? t`서버 ${of}대 가운데 ${Object.keys(nodes).length}대의 전력만 기록에 남깁니다.` : "");

// Which servers have no line in the graph of single servers, and what brings them there.
function drawAbsent(data) {
  const gpu = nodeMetric.startsWith("gpu");
  const there = new Set(Object.entries(data.nodes).filter(([, line]) => line.some((value) => value !== null)).map(([name]) => shortName(name)));
  const servers = gpu ? latestNodes.filter((node) => Number(node.gpu_total) > 0) : allServers();
  const absent = servers.filter((server) => ![server.name, server.hostname, server.addr].some((name) => name && there.has(shortName(name)))).map((server) => shownName(server.name));
  const note = document.querySelector("#nodeGraphNote");
  const cut = cutText(data);
  note.hidden = (!absent.length && !cut) || looksBack(); // What to do about it is a question of now.
  if (note.hidden) return;
  if (cut) {
    note.innerHTML = careRow({ tone: "todo", title: cut, detail: t("그 밖의 서버는 지금 값만 전력/온도 화면에서 볼 수 있습니다.") });
    return;
  }
  const program = gpu ? t("NVIDIA는 dcgm-exporter") : "node_exporter";
  const how = nodeMetric === "power" ? "view:power" : installed.collects || data.error ? "care:links" : "";
  note.innerHTML = careRow({
    tone: data.error ? "warn" : "todo", title: t`값이 들어오지 않아 여기에 없는 서버 ${absent.length}대`, go: how ? [how, t("방법 보기")] : null,
    detail: data.error ? t("Prometheus가 답하지 않아 이 서버의 기록만 보여 줍니다.") : nodeMetric === "power" ? manyNames(absent, 8) : t`${manyNames(absent, 8)}. 측정 프로그램(${program})을 설치하면 한 줄씩 늘어납니다.`
  });
}

// What the whole servers draw, and what is known of their parts. All of it is watts, so one scale is enough.
function drawWatts(selector, empty) {
  const most = (name) => Math.max(...(graphData?.series?.[name] || []).map(Number), 0);
  // Under the power of a big cluster, the processors of one server are only a flat line at the bottom.
  const small = most("server_cpu_power") * 20 < Math.max(most("power"), most("gpu_power"));
  // Where only some servers tell what they draw, the cards of all of them together can draw more.
  const told = latestIpmi?.servers?.length || 0;
  drawLines(selector, { unit: "W", min: 0, label: t("전력 추이"), empty: onWindows() ? t("이 구간에는 기록이 없습니다.") : empty }, [
    { key: "power", name: told && told < allServers().length ? t`서버 전체 (${told}대)` : t("서버 전체"), color: TONE.power }, { key: "gpu_power", name: t("GPU 합계"), color: TONE.gpu }, ...(small ? [] : [{ key: "server_cpu_power", name: t("이 서버의 CPU"), color: TONE.cpu }])
  ]);
}

// How full the shared file systems were.
function drawStorageHistory() {
  if (moment && !graphData) return; // Its time is on the way.
  const source = moment ? graphData : storageData;
  const colors = [TONE.receive, TONE.gpu, TONE.cpu, TONE.disk, TONE.send, TONE.storage];
  const names = Object.entries(source?.series || {}).filter(([name, line]) => name.startsWith("storage:") && line.some((value) => value !== null)).map(([name]) => name).sort().slice(0, colors.length);
  document.querySelector("#storageHistoryPanel").hidden = !names.length;
  document.querySelector("#wattsPanel").classList.toggle("wide-12", !names.length);
  document.querySelector("#wattsPanel").hidden = onWindows() && withoutGpus();
  if (!names.length) return;
  const folder = (key) => folderOf(latestStorage.filesystems?.find((item) => item.name === key.slice(8)) || { name: key.slice(8) });
  setText("#storageSpan", source.span || "");
  drawLines("#storageHistory", { unit: "%", min: 0, max: 100, label: t("저장소 사용률 추이") }, names.map((key, index) => ({ key, name: folder(key), color: colors[index] })), null, source);
}

function drawNodeStates(selector) {
  drawLines(selector, { unit: "count", min: 0, stacked: true, label: t("노드 상태"), empty: t("Slurm 노드 기록이 아직 없습니다.") }, NODE_STATES.map(([type, name]) => ({ key: `nodes_${type}`, name, color: TONE[type] })));
}

function* drawNodes() {
  const now = currentNumbers();
  const series = graphData?.series || {};
  const storage = latestOthers.filter((server) => server.kind === "storage");
  const troubled = storage.filter(isTroubled).length;
  const unsure = storage.filter((server) => conditionOf(server) === "unknown").length;
  const known = now.nodesKnown;
  const old = oldValue("nodes", "slurm");
  const why = whyLate("slurm", "nodes");
  const storageTile = { key: "storage", label: t("저장소 서버"), value: storage.length - troubled - unsure, unit: "count", of: storage.length, color: troubled ? TONE.down : unsure ? TONE.other : TONE.storage, note: troubled ? t`확인할 서버 ${troubled}대` : unsure ? t("확인 안 됨") : t("모두 정상") };
  tiles("#nodeStats", known || expectsSlurm() ? [
    { key: "all", label: t("전체 노드"), value: known ? now.nodes : null, unit: "count", color: TONE.plain, old, why, note: !known ? brief(why) : latestOthers.length ? t`Slurm에 등록됨, 그 밖에 ${latestOthers.length}대` : t("Slurm에 등록됨") },
    { key: "busy", label: t("사용 중"), value: known ? now.states.busy : null, unit: "count", color: TONE.busy, points: series.nodes_busy || [], old, note: t("작업이 실행 중") },
    { key: "idle", label: t("비어 있음"), value: known ? now.states.idle : null, unit: "count", color: TONE.idle, points: series.nodes_idle || [], old, note: t("바로 쓸 수 있음") },
    { key: "bad", label: t("확인할 노드"), value: known ? now.states.warn + now.states.down : null, unit: "count", color: now.states.warn + now.states.down ? TONE.down : TONE.other, points: totalsNow("nodes_warn", "nodes_down"), old, note: known ? t`점검/오류 ${now.states.warn} · 꺼짐 ${now.states.down}` : "" },
    { key: "cpu", label: t("CPU 할당률"), value: known ? share(now.cpuAlloc, now.cpuTotal) : null, unit: "%", color: TONE.cpu, points: series.cpu_alloc || [], old, note: known ? t`${now.cpuAlloc.toLocaleString(LOCALE)} / ${now.cpuTotal.toLocaleString(LOCALE)} 코어` : "" },
    withoutGpus() && storage.length ? storageTile
      : { key: "gpu", label: t("GPU 할당률"), value: known ? share(now.gpuAlloc, now.gpuTotal) : null, text: known || withoutGpus() ? t("없음") : "–", unit: "%", color: TONE.gpu, points: series.gpu_alloc || [], old, note: !now.gpuTotal ? "" : known ? t`${now.gpuAlloc} / ${now.gpuTotal}장` : t`${now.gpuTotal}장` }
  ] : serverTiles(now, storageTile), onlyNew);
  yield;
  if (!onlyNew) showGpuButtons();
  const word = findWord();
  const visible = allServers().filter((node) => (nodeFilter === "all" || (nodeFilter === "gpu" ? Number(node.gpu_total || 0) > 0 : isTroubled(node))) && fitsServer(node, word));
  document.querySelectorAll("#nodeFilter button").forEach((button) => button.setAttribute("aria-pressed", String(button.dataset.filter === nodeFilter)));
  drawNodeMap("#nodeMap", visible, nodeMapMode, { height: 420, maxSize: 44 });
  if (!onlyNew) drawNodeKey("#nodeMapKey", visible, nodeMapMode);
  yield;
  drawNodeStates("#nodeHistoryChart");
  yield;
  if (!onlyNew) renderNodeCards(visible);
  renderNodeUse(visible);
}

// Where nothing hands out the servers to jobs, the question is only which of them are on and how busy they are.
function serverTiles(now, storageTile) {
  const servers = allServers();
  const [on, off] = [true, false].map((state) => servers.filter((server) => server.on === state).length);
  const troubled = servers.filter(isTroubled).length;
  const old = oldValue("nodes");
  return [
    { key: "all", label: t("전체 서버"), value: isUnknown("nodes") ? null : servers.length, unit: "count", color: TONE.plain, old, note: isUnknown("nodes") ? whyLate("nodes") : t("지켜보는 서버") },
    { key: "on", label: t("켜진 서버"), value: on || off ? on : null, unit: "count", of: servers.length, color: off ? TONE.down : on ? TONE.idle : TONE.other, old, note: off ? t`${off}대가 답하지 않음` : on < servers.length ? t`${servers.length - on}대는 모름` : "" },
    { key: "bad", label: t("확인할 서버"), value: on || off || troubled ? troubled : null, unit: "count", color: troubled ? TONE.down : TONE.other, old, note: "" },
    { key: "cpuNow", label: t("CPU 사용률"), value: now.cpu, unit: "%", color: TONE.cpu, points: Number.isFinite(now.cpu) ? track("cpu") : [], note: now.cores ? t`${now.cores.toLocaleString(LOCALE)} 코어` : Number.isFinite(now.cpu) ? "" : whyNoNumber("summary") },
    { key: "memoryNow", label: t("메모리 사용률"), value: now.memory, unit: "%", color: TONE.memory, points: Number.isFinite(now.memory) ? track("memory") : [], note: now.memoryTotal ? `${formatBytes(now.memoryUsed)} / ${formatBytes(now.memoryTotal)}` : Number.isFinite(now.memory) ? "" : whyNoNumber("summary") },
    ...(now.gpuTotal ? [{ key: "gpuNow", label: t("GPU 사용률"), value: now.gpu, unit: "%", color: TONE.gpu, points: track("gpu"), note: t`${now.gpuTotal}장` }] : storageTile.of ? [storageTile] : [])
  ];
}

// The servers whose graphics cards are this hot now, the hottest first, each with its temperature.
function hotServers(from) {
  if (looksBack()) return []; // The lines are those of another time.
  const newest = (line) => line.filter((value) => value !== null).pop();
  return Object.entries(nodeGraphs.get("gpu_temp")?.nodes || {}).map(([name, line]) => [shownName(name), newest(line)])
    .filter(([, heat]) => heat >= from).sort((a, b) => b[1] - a[1]).map(([name, heat]) => `${name} (${Math.round(heat)}°C)`);
}

function* drawPower() {
  const now = currentNumbers();
  const series = graphData?.series || {};
  const { servers = [], boards = {}, inlet_temperatures: inlets = [], power_readings: meters = [], summary = {} } = latestIpmi || {};
  const gpus = !withoutGpus();
  const exporters = (name) => {
    const found = latestTargets.filter((target) => name.test(target.job || ""));
    const silent = new Set(found.filter((target) => target.health !== "up").map((target) => shownName(serverPart(target.instance))));
    return { total: found.length, up: found.filter((target) => target.health === "up").length, silent: manyNames([...silent].sort((a, b) => a.localeCompare(b, undefined, { numeric: true }))) };
  };
  const dcgm = exporters(/dcgm|gpu|nvidia|amd|xpu/i);
  const ipmi = exporters(/ipmi/i);
  const sensors = latestSystem?.temperature?.readings || [];
  const [, [warm], [hot]] = HEAT_LEVELS;
  const level = now.hottest >= hot ? "bad" : now.hottest >= warm ? "warn" : now.hottest > 0 ? "ok" : "unknown";
  const processors = ((looksBack() ? liveData?.series : series)?.server_cpu_power || []).filter((value) => value !== null).pop();
  const wholePower = Number(summary.power_sum) || null; // Not the sum of the list: a server may be in it twice, with its own meter and with its board.
  const [old, why] = [oldValue("ipmi"), isUnknown("ipmi") ? whyLate("ipmi") : ""];
  const heatUnknown = !latestSummary || (isLate("targets") && !now.gpuTemp);
  tiles("#powerStats", [
    ...(onWindows() ? [] : [{ key: "servers", label: t("서버 전력 합계"), value: wholePower, text: why ? "–" : t("기록 없음"), unit: "W", color: TONE.power, points: series.power || [], old, note: why || (servers.length ? t`서버 ${servers.length}대` : "") }]),
    ...(gpus ? [
      { key: "gpuTemp", label: t("GPU 최고 온도"), value: now.gpuTemp || null, text: heatUnknown ? "–" : t("기록 없음"), unit: "°C", color: TONE.heat, points: series.gpu_temp || [], old: liveIsFresh() ? null : oldValue("summary"), note: !now.gpuTemp ? whyNoNumber("summary", "targets") : allServers().length > 1 ? t("모든 노드에서 가장 높은 값") : "" },
      { key: "power", label: t("GPU 전력 합계"), value: now.gpuPower || null, text: heatUnknown ? "–" : t("기록 없음"), unit: "W", color: TONE.gpu, points: series.gpu_power || [], old: liveIsFresh() ? null : oldValue("summary"), note: now.gpuMeasured && now.gpuPower ? t`GPU당 평균 ${Math.round(now.gpuPower / now.gpuMeasured)} W` : now.gpuPower ? "" : now.gpuTemp && !isLate("summary") ? t("이 GPU는 전력을 알려 주지 않습니다.") : whyNoNumber("summary", "targets") }
    ] : processors ? [{ key: "processors", label: t("이 서버의 CPU 전력"), value: Math.round(processors), unit: "W", color: TONE.cpu, points: series.server_cpu_power, note: t("프로세서가 스스로 잰 값") }] : []),
    { key: "server", label: t("이 서버 온도"), value: now.serverTemp || null, text: latestSystem ? t("센서 없음") : "–", unit: "°C", color: TONE.send, points: series.server_temp || [], note: sensors.length ? t`센서 ${sensors.length}개 중 최고` : "" },
    { key: "room", label: t`${hot}°C까지 여유`, value: now.hottest ? Math.max(0, hot - now.hottest) : null, unit: "°C", color: { ok: TONE.idle, warn: TONE.warn, bad: TONE.down, unknown: TONE.other }[level], note: t("가장 뜨거운 곳 기준") }
  ], onlyNew);
  yield;
  Charts.gauge(document.querySelector("#thermalGauge"), { value: now.hottest || Number.NaN, max: 100, unit: "°C", label: { ok: t("정상"), warn: t("주의"), bad: t("위험"), unknown: latestSystem ? t("센서 없음") : t("확인 안 됨") }[level], note: t`${warm}°C부터 주의, ${hot}°C부터 위험`, color: TONE.idle, levels: HEAT_LEVELS });
  yield;
  drawLines("#thermalChart", { unit: "°C", min: 20, label: t("온도 추이"), empty: t("온도 기록이 없습니다."), limits: [{ value: warm, name: t("주의"), color: TONE.warn }, { value: hot, name: t("위험"), color: TONE.down }] }, [
    { key: "gpu_temp", name: t("GPU 최고"), color: TONE.heat }, { key: "server_temp", name: t("이 서버"), color: TONE.send }
  ]);
  yield;
  drawWatts("#powerChart", t("전력 기록이 없습니다. 모으는 방법은 아래 알림에 있습니다."));
  yield;
  const strongest = servers.slice().sort((a, b) => b.watts - a.watts).slice(0, 10);
  Charts.bars(document.querySelector("#serverWatts"), strongest.map((server) => ({ name: shownName(server.name), value: (server.watts / strongest[0].watts) * 100, text: Charts.format(Math.round(server.watts), "W"), color: TONE.power })), why || t("서버 전체가 쓰는 전력을 아직 모으지 않습니다. 아래 알림에 방법이 있습니다."));
  const watts = nodeGraphs.get("power");
  const heat = nodeGraphs.get("gpu_temp");
  const map = (selector, name, data, label, empty) => {
    const host = document.querySelector(selector);
    const chart = host.chart || new Charts.HeatMap(host, { label });
    if (onlyNew && chart.source === data) return;
    chart.source = data;
    chart.set(data ? withNames(data) : data, { ...NODE_METRICS[name], empty });
  };
  const noWatts = !Object.values(watts?.nodes || {}).some((line) => line.some((value) => value !== null));
  // One server alone has nobody to be hotter than. The chart above shows it.
  const noHeat = !gpus || (allServers().length < 2 && !Object.keys(heat?.nodes || {}).length);
  document.querySelector("#serverWattsPanel").hidden = noWatts;
  document.querySelector("#thermalMapPanel").hidden = noHeat;
  // Whatever has no neighbour gets the whole row.
  document.querySelector("#serverWattsPanel").classList.toggle("wide-12", noHeat);
  document.querySelector("#thermalMapPanel").classList.toggle("wide-12", noWatts && !onWindows());
  // Windows tells what a GPU draws, and nothing else.
  document.querySelector("#powerPanel").hidden = onWindows() && !gpus;
  if (watts) map("#serverWattsMap", "power", watts, t("서버별 전력 추이"), "");
  setText("#serverWattsCut", watts ? [cutText(watts), aboutCells(watts, false)].filter(Boolean).join(" ") : "");
  setText("#thermalMapCells", heat && gpus ? aboutCells(heat, true) : "");
  if (heat && gpus) map("#thermalMap", "gpu_temp", heat, t("노드별 GPU 온도"), whyEmpty(heat, t("GPU 온도 기록이 없습니다. GPU 서버에 GPU 측정 프로그램이 있어야 합니다.")));
  if (onlyNew) return;
  yield;
  const programs = isUnknown("targets") ? t("확인 안 됨") : t("없음");
  const source = (name, found, none = t("없음")) => `<div class="${found.up ? "on" : ""}"><i></i><span>${name}</span><strong>${found.total ? `${found.up} / ${found.total}` : none}</strong></div>`;
  // One way to ask the management ports is enough.
  const ports = ipmi.total ? source("ipmi_exporter", ipmi) : "";
  put("powerSources", (gpus ? source(t("GPU 측정 프로그램"), dcgm, programs) : "") + ports + (boards.count || (!ports && !onWindows()) ? source(t("관리 보드 (BMC)"), { total: boards.count || 0, up: boards.answered || 0 }, isUnknown("ipmi") ? t("확인 안 됨") : t("없음")) : "")
    + source(t("이 서버의 센서"), { total: sensors.length, up: sensors.length }, latestSystem ? t("없음") : t("확인 안 됨")));
  Charts.bars(document.querySelector("#sensorList"), sensors.slice().sort((a, b) => b.current_celsius - a.current_celsius).slice(0, 10).map((sensor) => ({
    name: sensor.label || sensor.chip || "-", note: sensor.chip === sensor.label ? "" : sensor.chip, value: sensor.current_celsius, text: `${Math.round(sensor.current_celsius)}°C`,
    color: HEAT_LEVELS.reduce((tone, [from, color]) => (sensor.current_celsius >= from ? color : tone), TONE.idle)
  })), latestSystem ? t("이 서버에서 온도 센서를 읽을 수 없습니다.") : whyLate("system"));
  const events = boardEvents(boards, servers, ipmi.total > 0);
  if (level === "warn" || level === "bad") {
    const hottest = now.gpuTemp >= now.serverTemp ? hotServers(warm) : [shownName(shortName(latestSystem?.hostname || ""))].filter(Boolean);
    events.push({ level, title: now.gpuTemp >= now.serverTemp ? t`GPU가 뜨겁습니다 (${Math.round(now.hottest)}°C)` : t`서버가 뜨겁습니다 (${Math.round(now.hottest)}°C)`, detail: manyNames(hottest) || t("냉각과 먼지를 확인하세요.") });
  }
  if (dcgm.silent) events.push({ level: "warn", title: t("GPU 측정 프로그램이 답하지 않는 서버"), detail: dcgm.silent });
  if (ipmi.silent) events.push({ level: "warn", title: t("전력과 온도를 측정하는 프로그램이 답하지 않는 서버"), detail: ipmi.silent });
  if (gpus && !dcgm.total && !isLate("targets")) events.push({ level: "info", title: t("GPU 온도와 전력을 모으려면"), detail: installed.collects ? t("GPU 서버에 GPU 측정 프로그램(NVIDIA는 dcgm-exporter)을 설치하고 관리/설정의 '연결'에 서버를 넣으세요.") : t("GPU 서버에 GPU 측정 프로그램(NVIDIA는 dcgm-exporter)을 설치하고 쓰고 있는 Prometheus에 넣으세요.") });
  // Nothing was measured: that is not the same as nothing is wrong.
  if (!events.length && level === "unknown" && !wholePower) events.push({ level: "info", title: t("온도와 전력을 알 수 없습니다"), detail: why || t("측정값이 들어오지 않습니다.") });
  if (!events.length) events.push({ level: "ok", title: t("확인할 것 없음"), detail: t("온도와 전력이 안정적입니다.") });
  const order = { bad: 0, warn: 1, info: 2, ok: 3 };
  put("powerEventList", eventRows(events.sort((a, b) => order[a.level] - order[b.level])));
  // Only ipmi_exporter tells single sensors, and not on every server. Without them this part would be empty.
  document.querySelector("#ipmiPanel").hidden = !inlets.length && !meters.length;
}

// What an administrator can do so that the management ports (BMC) of the servers tell how much power these draw.
function boardEvents({ state, count, file, wrong = [], silent = [], refused = [], without = [] }, servers, otherWay) {
  const list = "/etc/d-aquila/bmc.conf";
  const lacking = allServers().length - servers.length;
  return [
    state === "open" && { level: "bad", title: t`다른 사람도 읽을 수 있어서 D-aquila가 쓰지 않는 파일: ${file}`, detail: t`비밀번호가 들어 있습니다. 서버에서 chmod 600 ${file} 명령을 실행하면 바로 읽습니다.` },
    state === "lost" && { level: "bad", title: t`찾을 수 없는 파일: ${file}`, detail: t`${list}의 accounts 줄에 적은 파일입니다. 위치를 확인하세요.` },
    state === "tool" && count && { level: "bad", title: t("서버에 ipmitool이 없습니다"), detail: t`${list}에 적은 서버의 전력을 읽으려면 이 서버에 ipmitool을 설치하세요.` },
    wrong.length && { level: "warn", title: t`이해할 수 없는 줄이 있는 파일: ${list}`, detail: t`${wrong.join(", ")}번째 줄을 확인하세요.` },
    refused.length && { level: "bad", title: t`관리 보드가 로그인을 거절한 서버 ${refused.length}대`, detail: t`${manyNames(refused)}. 계정과 비밀번호를 확인하세요. 계정이 잠기지 않도록 15분에 한 번만 다시 시도합니다.` },
    silent.length && { level: "warn", title: t`관리 보드가 답하지 않는 서버 ${silent.length}대`, detail: t`${manyNames(silent)}. 주소와 네트워크, 관리 보드의 'IPMI over LAN' 설정을 확인하세요.` },
    without.length && { level: "info", title: t`관리 보드가 전력을 알려 주지 않는 서버 ${without.length}대`, detail: manyNames(without) },
    state === "none" && !onWindows() && !otherWay && lacking > 0 && { level: "info", title: servers.length ? t("다른 서버의 전력도 보려면") : t("서버의 전력을 보려면"), detail: t`서버마다 있는 관리 보드(BMC: iDRAC, iLO 등)의 주소와 계정을 이 서버의 ${list} 파일에 적으세요. 적는 방법은 설명서(README)의 '전력'에 있습니다.` }
  ].filter(Boolean);
}

function* drawJobQueue() {
  const now = currentNumbers();
  const series = graphData?.series || {};
  const running = jobs.filter(isRunning);
  const old = oldValue("jobs");
  const known = (number) => (now.jobsKnown ? number : null);
  const note = (text) => (now.jobsKnown ? text : brief(latestJobError));
  Charts.stats(document.querySelector("#jobStats"), [
    { key: "running", label: t("실행 중"), value: known(now.running), unit: "count", color: TONE.running, points: series.jobs_running || [], old, why: latestJobError, note: note(old ? "" : t("지금")) },
    { key: "pending", label: t("대기 중"), value: known(now.pending), unit: "count", color: TONE.pending, points: series.jobs_pending || [], old, why: latestJobError, note: note(old ? "" : t("지금")) },
    { key: "cpu", label: t("쓰는 CPU"), value: known(sumOf(running, "cpus")), unit: "count", color: TONE.cpu, points: series.cpu_alloc || [], old, why: latestJobError, note: note(t("실행 중인 작업의 코어")) },
    // Jobs count slices of cards (MIG) as Slurm does. Here it is the number of the overview, which counts cards, and half of a card can be in use.
    { key: "gpu", label: t("쓰는 GPU"), value: now.nodesKnown ? now.gpuAlloc : null, unit: "load", color: TONE.gpu, points: series.gpu_alloc || [], old: oldValue("nodes", "slurm"), why: whyLate("slurm", "nodes"), note: now.nodesKnown ? t("실행 중인 작업의 GPU") : brief(whyLate("slurm", "nodes")) }
  ]);
  yield;
  const kinds = [["running", t("실행 중")], ["pending", t("대기 중")], ["failed", t("실패")], ["completed", t("완료")]].map(([type, name]) => ({ name, value: known(countJobs(jobs.filter((job) => jobStatusType(job.status) === type))) ?? Number.NaN, color: TONE[type] }));
  Charts.donut(document.querySelector("#jobStateDonut"), kinds.filter((item, index) => index < 2 || item.value), countJobs(jobs) === 1 ? t("작업", "single") : t("작업", "total"));
  const ranking = (name) => {
    const groups = new Map();
    jobs.forEach((job) => {
      const row = groups.get(job[name]) || { name: job[name] || "-", total: 0, running: 0 };
      row.total += countJobs([job]);
      row.running += Number(["running", "completing"].includes(job.status));
      groups.set(job[name], row);
    });
    const rows = [...groups.values()].sort((a, b) => b.total - a.total).slice(0, 6);
    return rows.map((row) => ({ name: row.name, note: t`실행 ${row.running} · 대기 ${row.total - row.running}`, text: t`${row.total}개`, value: (row.total / rows[0].total) * 100, color: name === "user" ? TONE.memory : TONE.receive }));
  };
  Charts.bars(document.querySelector("#jobUserList"), ranking("user"), note(t("작업이 없습니다.")));
  Charts.bars(document.querySelector("#jobPartitionList"), ranking("partition"), note(t("작업이 없습니다.")));
}

function eventRows(events) {
  return events.map((event) => `
    <div class="event ${event.level}">
      <span></span>
      <div title="${escapeHtml(event.raw || event.detail)}">
        <strong>${escapeHtml(event.title)}</strong>
        <small>${escapeHtml(event.detail)}</small>
      </div>
    </div>
  `).join("");
}

const DASHBOARDS = { overview: drawOverview, resources: drawResources, graphs: drawGraphs, nodes: drawNodes, power: drawPower, jobs: drawJobQueue };

// Every screen is drawn in pieces (yield). After a click they all come at once.
let drawing = 0;
let everything = false; // A whole screen is on its way, not only what is new.
let waiting = false;

function drawDashboard() {
  drawing += 1;
  everything = onlyNew = false;
  const pieces = DASHBOARDS[currentView]?.();
  while (pieces && !pieces.next().done);
}

// New numbers come by themselves, and nobody waits for them. The live picture and the mouse go first.
// The numbers of a second never stop the drawing of a whole screen: with one every second it would not come to its end.
async function drawInPieces(numbersOnly = false) {
  if (numbersOnly && everything) {
    waiting = true;
    return;
  }
  const turn = ++drawing;
  everything = !numbersOnly;
  waiting = false;
  try {
    const pieces = DASHBOARDS[currentView]?.();
    for (let done = !pieces; !done;) {
      await breath();
      if (turn !== drawing) return;
      onlyNew = numbersOnly;
      ({ done } = pieces.next());
    }
  } finally {
    if (turn === drawing) everything = onlyNew = false;
  }
  if (waiting && turn === drawing) await drawInPieces(true);
}

// Lets the browser show a picture in between. A page that nobody sees has no pictures to wait for.
function breath() {
  return new Promise((done) => {
    if (document.hidden) done();
    else {
      requestAnimationFrame(() => setTimeout(done));
      setTimeout(done, 200);
    }
  });
}

document.addEventListener("visibilitychange", () => {
  if (!document.hidden) follow();
});

function openDashboard(view) {
  currentView = view;
  if (!RANGE_VIEWS.has(view)) leaveMoment();
  drawMoment();
  graphData = RANGE_VIEWS.has(view) && graphsAreLive() && liveIsFresh() ? liveData : pastData;
  drawRangePicker();
  drawDashboard();
  loadGraphs();
}

document.querySelectorAll("[data-node-map] button").forEach((button) => {
  button.addEventListener("click", () => {
    nodeMapMode = button.dataset.mode;
    document.querySelectorAll("[data-node-map] button").forEach((item) => item.setAttribute("aria-pressed", String(item.dataset.mode === nodeMapMode)));
    drawDashboard();
  });
});

document.querySelectorAll("#sceneMode button").forEach((button) => {
  button.addEventListener("click", () => {
    sceneMode = button.dataset.scene;
    localStorage.setItem("sceneMode", sceneMode);
    drawScene(currentNumbers());
  });
});

document.querySelectorAll("#nodeFilter button").forEach((button) => {
  button.addEventListener("click", () => {
    nodeFilter = button.dataset.filter;
    drawDashboard();
  });
});

document.querySelectorAll("#nodeMetricPicker button").forEach((button) => {
  button.addEventListener("click", () => {
    nodeMetric = button.dataset.metric;
    drawDashboard();
    document.querySelector(".main").classList.add("loading-graphs");
    loadGraphs();
  });
});
