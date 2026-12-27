// The screen "클러스터": every connected cluster at a glance. And the page "여러 클러스터" in 관리/설정, which connects them.
// Names, problems and addresses in here come from other servers and can be anything. Loaded before app.js, like logs.js.

// What needs somebody comes first.
const CLUSTER_STATES = {
  silent: ["bad", "away", t("소식 끊김")], trouble: ["bad", "alarm", t("장애", "one")], watch: ["warn", "eye", t("확인 필요")],
  waiting: ["todo", "wait", t("소식을 기다리는 중")], fine: ["ok", "check", t("정상")]
};
const CLUSTER_ORDER = Object.keys(CLUSTER_STATES);
const CLUSTER_SPANS = { 24: [t("24시간"), t("24시간 전")], 168: [t("7일"), t("7일 전")] };
// Until somebody chooses, so many of them are cards. More are easier to compare in a table.
const MOST_CLUSTER_CARDS = 8;
const FIRST_PROBLEMS = 3;

let clusterData = null;
let clusterTrouble = "";
let clusterTurn = 0;
let clusterHours = 24;
let clusterWay = localStorage.getItem("clusterWay");
let clusterWords = "";
let clusterPlaces = []; // the ids in the order of the screen
const clusterCurves = {}; // the last curves, by the hours that they cover
const clusterOpened = new Set(); // rows of the table, and lists of problems, that somebody opened

const inClusters = () => currentView === "clusters";
const clusterNow = () => serverSeconds(); // The clock of this computer may be wrong.
const clusterTone = (row) => CLUSTER_STATES[row.state][0];
const clusterWord = (row) => CLUSTER_STATES[row.state][2];

// In the menu only when there is something to see: one cluster has the overview.
function showClusterMenu(there) {
  installed.clusters = there;
  document.querySelector('.nav-item[data-view="clusters"]').hidden = !there;
}

function resetClusters() {
  clusterTurn += 1;
  clusterData = null;
  clusterTrouble = "";
  clusterWords = "";
  clusterPlaces = [];
  clusterChosen = "";
  clusterCode = null;
  clusterOpened.clear();
  Object.keys(clusterCurves).forEach((hours) => { delete clusterCurves[hours]; });
  element("clusterSearch").value = "";
}

// --- loading ----------------------------------------------------------------------------------

function openClusters() {
  clusterPlaces = [];
  drawClusters();
  loadClusters();
}

async function loadClusters() {
  if (document.hidden || !can("ops.view")) return;
  const turn = ++clusterTurn;
  const answer = await apiGet("/api/clusters", 20000).catch((error) => ({ failed: error.message }));
  if (turn !== clusterTurn) return;
  clusterTrouble = answer.failed || "";
  if (!answer.failed) clusterData = answer;
  drawClusters();
  loadClusterCurves();
}

// A point stands for 15 minutes or two hours, so these are not asked for every time. A week of many clusters takes the server
// a moment, and only comes when somebody chose it.
async function loadClusterCurves() {
  const [hours, known] = [clusterHours, clusterCurves[clusterHours]];
  const ids = clusterData?.clusters.filter((row) => row.heard !== null).map((row) => row.id).join() || "";
  if (!ids || known?.asked || (known?.ids === ids && Date.now() - known.at < hours * 12500)) return;
  clusterCurves[hours] = { ...known, asked: true };
  const answer = await apiGet(`/api/clusters/curves?hours=${hours}`, 30000).catch(() => null);
  if (!clusterData) return;
  // Without an answer the old ones stay, and the next try comes with the next news.
  clusterCurves[hours] = answer ? { ...answer, ids, at: Date.now() } : { ...known, asked: false };
  drawClusters();
}

// --- the top: how it is, in one sentence ------------------------------------------------------

function clusterVerdict() {
  if (!clusterData && clusterTrouble) return { tone: "warn", icon: "alarm", title: t("클러스터의 소식을 불러오지 못했습니다"), detail: clusterTrouble };
  if (!clusterData) return { tone: "todo", icon: "wait", title: t("클러스터의 소식을 모으고 있습니다"), detail: t("잠시만 기다리세요.") };
  const { all, silent, trouble, watch, waiting, fine } = clusterData.counts;
  const wrong = silent + trouble + watch;
  if (wrong) return { tone: silent || trouble ? "bad" : "warn", icon: silent || trouble ? "alarm" : "eye", title: all === 1 ? t("클러스터를 확인하세요") : t`클러스터 ${all}곳 가운데 ${wrong}곳을 확인하세요`, wrong: true };
  if (!all) return { tone: "todo", icon: "note", title: t("연결된 클러스터가 없습니다"), detail: t("'관리/설정'의 '여러 클러스터'에서 클러스터를 추가하세요.") };
  if (waiting === all) return { tone: "todo", icon: "wait", title: t("소식을 기다리는 중입니다"), detail: t("클러스터는 1분에 한 번 소식을 보냅니다.") };
  if (waiting) return { tone: "ok", icon: "check", title: t`클러스터 ${fine}곳이 정상입니다`, detail: t`${waiting}곳은 아직 소식을 기다리고 있습니다.` };
  return { tone: "ok", icon: "check", title: all === 1 ? t("클러스터가 정상입니다") : t`클러스터 ${all}곳이 모두 정상입니다`, detail: t("장애도 없고, 소식이 끊긴 곳도 없습니다.") };
}

// The worst of what is wrong with a cluster, in a few words.
function clusterReason(row) {
  if (row.state === "silent") return clusterWord(row);
  const [first] = row.problems;
  if (!first && row.problems_all) return t`장애 ${row.problems_all}건`;
  // It has just broken, and D-aquila still waits before it calls it a problem.
  const { nodes, disks, parts } = row.values;
  if (!first) return nodes?.down ? t`꺼진 노드 ${nodes.down}대` : disks?.failed ? t`고장 난 디스크 ${disks.failed}개` : t`고장 난 부품 ${parts?.failed || 0}개`;
  const title = fromServer(first.title);
  return row.problems_all > 1 ? t`${title} 외 ${row.problems_all - 1}건` : title;
}

function drawClusterTop() {
  const { tone, icon, title, detail, wrong } = clusterVerdict();
  element("clusterTop").dataset.tone = tone;
  const rows = wrong ? clusterData.clusters.filter((row) => ["silent", "trouble", "watch"].includes(row.state)).sort(byClusterState) : [];
  put("clusterVerdict", `
    <span class="log-badge ${icon}">${logIcon(icon)}</span>
    <div>
      <h2>${escapeHtml(title)}</h2>
      ${wrong ? `<div class="cluster-wrong">${rows.slice(0, 4).map((row) => `<button type="button" id="clusterWrong-${escapeHtml(row.id)}" data-cluster-show="${escapeHtml(row.id)}" data-tone="${clusterTone(row)}"><strong>${escapeHtml(row.name)}</strong><span>${escapeHtml(clusterReason(row))}</span></button>`).join("")}${rows.length > 4 ? `<small>${t`외 ${rows.length - 4}곳`}</small>` : ""}</div>` : `<p>${escapeHtml(detail)}</p>`}
      ${clusterData && clusterTrouble ? `<small class="log-doubt">${escapeHtml(t`${Charts.clock(clusterData.now)}에 불러온 내용입니다. 새로 불러오지 못했습니다: ${clusterTrouble}`)}</small>` : ""}
    </div>`);
  put("clusterSums", clusterSums().map(([name, value, note]) => `<div><span>${name}</span><strong>${value}</strong><small>${escapeHtml(note)}</small></div>`).join(""));
  const left = clusterData?.clusters.some((row) => row.old && row.heard !== null);
  element("clusterLeft").hidden = !left;
}

const ofAll = (part, all) => `${Charts.format(part, "count")}<small>/${Charts.format(all, "count")}</small>`;
const nodesUp = (nodes) => Math.max(nodes.all - (nodes.down || 0), 0);

// What all of them have together. A cluster that is silent does not count, because nobody knows what it does now.
function clusterSums() {
  if (!clusterData) return [];
  const { nodes, servers, gpu, jobs, watts } = clusterData.sums;
  const withGpus = clusterData.clusters.filter((row) => !row.old && row.values.gpu?.all && row.values.gpu.percent !== undefined);
  const cards = withGpus.reduce((sum, row) => sum + row.values.gpu.all, 0);
  const busy = withGpus.reduce((sum, row) => sum + row.values.gpu.all * row.values.gpu.percent, 0) / cards;
  return [
    nodes?.all ? [t("켜진 노드"), ofAll(nodesUp(nodes), nodes.all), nodes.busy === undefined ? "" : t`사용 중 ${Charts.format(nodes.busy, "count")}대`]
      : servers?.all && [t("켜진 서버"), ofAll(servers.up || 0, servers.all), ""],
    gpu?.all && ["GPU", Charts.format(gpu.all, "count"), cards ? t`평균 사용률 ${Charts.share(busy)}` : ""],
    jobs && [t("실행 중인 작업"), Charts.format(jobs.running || 0, "count"), t`대기 ${Charts.format(jobs.waiting || 0, "count")}개`],
    watts && [t("전력"), escapeHtml(Charts.format(watts, "W")), t("지금 쓰는 전기")]
  ].filter(Boolean);
}

// --- the list ---------------------------------------------------------------------------------

const byClusterName = new Intl.Collator(LOCALE, { numeric: true });
const byClusterState = (a, b) => CLUSTER_ORDER.indexOf(a.state) - CLUSTER_ORDER.indexOf(b.state) || b.here - a.here || byClusterName.compare(a.name, b.name);

// Whoever has scrolled down reads something there, so nothing changes its place until the top is in sight again.
function clustersInOrder() {
  const rows = clusterData.clusters.slice().sort(byClusterState);
  const reading = clusterPlaces.length && element("clusterList").getBoundingClientRect().top < 0;
  if (reading) {
    const place = (row) => (clusterPlaces.includes(row.id) ? clusterPlaces.indexOf(row.id) : clusterPlaces.length);
    rows.sort((a, b) => place(a) - place(b));
  }
  clusterPlaces = rows.map((row) => row.id);
  const words = clusterWords.toLowerCase();
  return rows.filter((row) => `${row.name} ${row.own_name}`.toLowerCase().includes(words));
}

const clustersAsTable = () => (clusterWay ? clusterWay === "table" : clusterData.clusters.length > MOST_CLUSTER_CARDS);

function drawClusters() {
  if (!inClusters()) return;
  drawClusterTop();
  const some = Boolean(clusterData?.clusters.length);
  element("clusterChoices").hidden = !some;
  element("clusterList").hidden = !some;
  if (!some) return;
  const [table, many] = [clustersAsTable(), clusterData.clusters.length];
  document.querySelectorAll("[data-cluster-way]").forEach((button) => button.setAttribute("aria-pressed", String((button.dataset.clusterWay === "table") === table)));
  document.querySelectorAll("[data-cluster-hours]").forEach((button) => button.setAttribute("aria-pressed", String(Number(button.dataset.clusterHours) === clusterHours)));
  element("clusterFind").hidden = many <= MOST_CLUSTER_CARDS && !clusterWords;
  const rows = clustersInOrder();
  const [cards, lines] = [element("clusterCards"), element("clusterTable")];
  cards.hidden = table || !rows.length;
  lines.hidden = !table || !rows.length;
  element("clusterNothing").hidden = rows.length > 0;
  // Four in one row at most, and no row with a single one where that can be avoided.
  cards.style.setProperty("--most", { 1: 1, 2: 2, 3: 3, 4: 2, 5: 3, 6: 3 }[rows.length] || 4);
  arrangeLog(cards, table ? [] : rows.map((row) => ({ key: row.id, draw: (item) => drawClusterCard(item, row) })), "article");
  arrangeLog(element("clusterRows"), !table ? [] : rows.flatMap((row) => [
    { key: row.id, draw: (item) => drawClusterLine(item, row) },
    ...(clusterOpened.has(row.id) ? [{ key: `more ${row.id}`, draw: (item) => drawClusterMore(item, row) }] : [])
  ]), "tr");
  showClusterTimes();
}

// These change with every minute, while what stands around them does not.
function showClusterTimes() {
  const say = (name, words) => document.querySelectorAll(`[data-${name}]`).forEach((item) => Charts.write(item, words(Math.max(clusterNow() - Number(item.getAttribute(`data-${name}`)), 0))));
  say("cluster-heard", clusterAgo);
  say("cluster-since", (seconds) => (seconds < 60 ? t("방금 시작") : t`${roughSpan(seconds, 1)}째`));
}

function clusterAgo(seconds) {
  if (seconds < 120) return t("방금");
  if (seconds < 3600) return t`${Math.floor(seconds / 60)}분 전`;
  if (seconds < 86400) return t`${Math.floor(seconds / 3600)}시간 전`;
  return t`${Math.floor(seconds / 86400)}일 전`;
}

const heardText = (row) => (row.heard === null ? "" : `<span data-cluster-heard="${Number(row.heard)}"></span>`);

// --- one cluster ------------------------------------------------------------------------------

const clusterBar = (name, percent, tone, about = "") => `
  <div class="cluster-bar" ${about ? `title="${escapeHtml(about)}"` : ""}><span>${escapeHtml(name)}</span><i style="--part:${Number(percent)}%;--tone:${tone}"></i><b>${Charts.share(percent)}</b></div>`;

// limit: from where on it is too full there, when that cluster tells it. Of a place with 0 nobody wants to hear, so it comes last.
const fullestFirst = (storage = []) => storage.slice().sort((a, b) => (a.limit === 0) - (b.limit === 0) || b.percent - a.percent);
const storageText = ({ name, percent, total_bytes: size, limit }) => [name, Charts.share(percent), size && t`전체 ${formatBytes(size)}`, limit === 0 && t("가득 차도 알리지 않습니다")].filter(Boolean).join(" · ");
const storageBar = (disk, storage) => clusterBar(disk.name, disk.percent, fullTone(disk.percent, TONE.plain, disk.limit), storage.map(storageText).join("\n"));

function clusterBars({ cpu, gpu, memory, storage }, most = 2) {
  const used = (group, text) => (group.used === undefined || !group.all ? "" : text(Charts.format(group.used, "count"), Charts.format(group.all, "count")));
  const known = (group) => group?.percent !== undefined;
  const disks = fullestFirst(storage);
  return [
    known(cpu) && clusterBar("CPU", cpu.percent, TONE.cpu, used(cpu, (part, all) => t`코어 ${all}개 중 ${part}개를 작업에 할당`)),
    known(gpu) && clusterBar("GPU", gpu.percent, TONE.gpu, used(gpu, (part, all) => t`GPU ${all}장 중 ${part}장을 작업에 할당`)),
    known(memory) && clusterBar(t("메모리"), memory.percent, TONE.memory, memory.total_bytes ? t`전체 ${formatBytes(memory.total_bytes)}` : ""),
    ...disks.slice(0, most).map((disk) => storageBar(disk, disks))
  ].filter(Boolean).join("");
}

function clusterFacts({ nodes, servers, jobs, watts, gpu, hottest }) {
  return [
    nodes?.all ? [t("노드"), ofAll(nodesUp(nodes), nodes.all), nodes.busy === undefined ? "" : t`사용 중 ${nodes.busy}대`, nodes.down ? "bad" : ""]
      : servers?.all && [t("서버"), ofAll(servers.up || 0, servers.all), servers.unknown ? t`모름 ${servers.unknown}대` : "", (servers.up || 0) + (servers.unknown || 0) < servers.all ? "bad" : ""],
    jobs && [t("작업"), Charts.format(jobs.running || 0, "count"), t`대기 ${jobs.waiting || 0}개`],
    gpu?.all && !nodes?.all && ["GPU", Charts.format(gpu.all, "count"), ""],
    watts !== undefined && [t("전력"), escapeHtml(Charts.format(watts, "W")), ""],
    hottest && [t("GPU 온도", "short"), Charts.format(hottest.celsius, "°C"), hottest.server]
  ].filter(Boolean).map(([name, value, note, tone = ""]) => `<div class="${tone}"><span>${name}</span><strong>${value}</strong><small title="${escapeHtml(note)}">${escapeHtml(note)}</small></div>`).join("");
}

// The use of the last day. A gap is a time without news.
function clusterCurve(row) {
  const { clusters, count, step } = clusterCurves[clusterHours] || {};
  const lines = clusters?.[row.id] || {};
  const drawn = [["gpu", "GPU"], ["cpu", "CPU"]].filter(([name]) => lines[name]?.some((value) => value !== null));
  if (!drawn.length) return `<p class="cluster-no-curve">${clusters || row.heard === null ? t("아직 그릴 만큼 모이지 않았습니다.") : t("추이를 불러오는 중입니다.")}</p>`;
  const spot = (value, index) => `${index} ${(100 - Math.min(Math.max(value, 0), 100)).toFixed(1)}`;
  const pathOf = (line) => line.map((value, index) => (value === null ? "" : `${index && line[index - 1] !== null ? "L" : "M"}${spot(value, index)}${line[index + 1] === undefined || line[index + 1] === null ? "h.01" : ""}`)).join("");
  const [longAgo] = [CLUSTER_SPANS[clusterHours][1]];
  return `
    <div class="cluster-key">${drawn.slice().reverse().map(([name, text]) => `<span style="--tone:${TONE[name]}">${text}</span>`).join("")}</div>
    <div class="cluster-drawing"><svg viewBox="-0.5 -4 ${count} 108" preserveAspectRatio="none" role="img" aria-label="${escapeHtml(t`${row.name} 사용률 추이`)}" data-curve="${escapeHtml(row.id)}" data-step="${Number(step)}">
      <path class="base" d="M0 0H${count - 1}M0 50H${count - 1}M0 100H${count - 1}"/>
      ${drawn.map(([name]) => `<path style="stroke:${TONE[name]}" d="${pathOf(lines[name])}"/>`).join("")}
    </svg></div>
    <div class="cluster-ticks" aria-hidden="true"><span>${longAgo}</span><span>${t("지금")}</span></div>`;
}

function clusterProblems(row) {
  const all = clusterOpened.has(`all ${row.id}`);
  const shown = all ? row.problems : row.problems.slice(0, FIRST_PROBLEMS);
  const more = row.problems.length - FIRST_PROBLEMS;
  const unsent = row.problems_all - row.problems.length;
  return `
    ${clusterNote(row)}
    ${shown.map((problem) => `
      <div class="cluster-problem" data-tone="${problem.level === "bad" ? "bad" : "warn"}"><i></i><div><strong>${escapeHtml(fromServer(problem.title))}</strong><small>${escapeHtml(fromServer(problem.detail))}</small></div><time data-cluster-since="${Number(problem.since)}"></time></div>`).join("")}
    ${more > 0 ? `<button class="log-link" type="button" data-cluster-all="${escapeHtml(row.id)}" aria-expanded="${all}">${all ? t("접기") : t`${more}건 더 보기`}</button>` : ""}
    ${(all || more <= 0) && unsent > 0 ? `<p class="care-hint">${t`${unsent}건이 더 있습니다. 그 클러스터의 화면에서 볼 수 있습니다.`}</p>` : ""}`;
}

// Why there are no numbers, or only old ones.
function clusterNote(row) {
  const note = (title, detail, after = "") => `<div class="cluster-note" data-tone="${clusterTone(row)}"><strong>${title}</strong><p>${detail}</p>${after}</div>`;
  if (row.state === "silent") return note(t`마지막 소식: ${heardText(row)}`, t("그 서버의 D-aquila가 꺼졌거나, 두 서버 사이의 네트워크가 끊겼을 수 있습니다. 아래 값은 그때의 것입니다."));
  if (row.heard === null) return note(t("아직 첫 소식이 오지 않았습니다"), t("그 클러스터의 D-aquila에 연결 코드를 넣으면 1분 안에 여기에 나옵니다."), can("admin.manage") ? `<button class="log-link" type="button" data-go="care:clusters">${t("연결 설정 보기")}</button>` : "");
  if (row.old) return note(t`마지막 소식: ${heardText(row)}`, t("이 D-aquila가 방금 다시 켜졌습니다. 1분 안에 새 소식이 옵니다."));
  return "";
}

const EXTERNAL = '<svg class="icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M14 4h6v6M20 4l-9 9M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5"/></svg>';

// Its own D-aquila. The address came from there.
function clusterPage(row) {
  if (row.here) return `<button class="ghost-action" type="button" data-go="view:overview">${t("개요 보기")}</button>`;
  return /^https?:\/\//.test(row.page) ? `<a class="ghost-action" href="${escapeHtml(row.page)}" target="_blank" rel="noopener noreferrer" title="${escapeHtml(t`${row.name}의 D-aquila를 새 탭에서 엽니다.`)}">${t("화면 열기")}${EXTERNAL}</a>` : "";
}

function otherBuild(row) {
  if (row.same_build || row.heard === null) return "";
  const mark = (word, title) => `<span class="cluster-build" title="${escapeHtml(title)}">${escapeHtml(word)}</span>`;
  if (row.age === "older") return mark(t`예전 버전: ${row.version}`, t("이 D-aquila보다 예전 버전입니다. 그 클러스터의 서버에서 업데이트하세요."));
  if (row.age === "newer") return mark(t`더 새로운 버전: ${row.version}`, t("이 D-aquila보다 새 버전입니다. 여기의 D-aquila를 업데이트하세요."));
  return mark(row.version ? t`다른 버전: ${row.version}` : t("다른 버전"), t("이 D-aquila와 버전이 다릅니다. 되도록 모두 새 버전으로 업데이트하세요."));
}

function clusterFoot(row) {
  const left = row.here ? t("지금 이 D-aquila가 보는 클러스터입니다.") : row.heard === null ? "" : t`마지막 소식: ${heardText(row)}`;
  return `<span>${left}</span>${otherBuild(row)}${clusterPage(row)}`;
}

function drawClusterCard(item, row) {
  if (!item.firstChild) item.innerHTML = '<header></header><div class="cluster-problems"></div><div class="cluster-body"><div class="cluster-use"><div class="cluster-bars"></div><div class="cluster-facts"></div></div><div class="cluster-curve"></div></div><footer></footer>';
  item.className = `cluster-card${row.old ? " old" : ""}`;
  item.dataset.tone = clusterTone(row);
  drawClusterParts(item, row);
}

function drawClusterParts(item, row) {
  const [head, problems, body, foot] = item.children;
  const [use, curve] = body.children;
  const other = row.here ? t("이 클러스터") : row.own_name !== row.name ? row.own_name : "";
  writeLog(head, `
    <span class="log-badge">${logIcon(CLUSTER_STATES[row.state][1])}</span>
    <div><h3 title="${escapeHtml(row.name)}">${escapeHtml(row.name)}</h3>${other ? `<small>${escapeHtml(other)}</small>` : ""}</div>
    <b>${clusterWord(row)}</b>`);
  writeLog(problems, clusterProblems(row).trim());
  writeLog(use.firstElementChild, clusterBars(row.values));
  writeLog(use.lastElementChild, clusterFacts(row.values));
  body.hidden = row.heard === null;
  if (!body.hidden) writeLog(curve, clusterCurve(row));
  writeLog(foot, clusterFoot(row));
  foot.hidden = row.heard === null;
}

// --- one cluster as a line of the table -------------------------------------------------------

function drawClusterLine(item, row) {
  const open = clusterOpened.has(row.id);
  const { nodes, servers, cpu, gpu, memory, storage, jobs, watts } = row.values;
  const [fullest] = fullestFirst(storage);
  const cell = (name, html) => `<td data-name="${name}">${html || '<span class="none">–</span>'}</td>`;
  const bar = (group, tone) => group?.percent !== undefined && clusterBar("", group.percent, tone);
  item.className = `cluster-line${row.old ? " old" : ""}${open ? " open" : ""}`;
  item.dataset.tone = clusterTone(row);
  item.dataset.clusterLine = row.id;
  writeLog(item, `
    <th scope="row"><button type="button" aria-expanded="${open}"><span class="log-badge">${logIcon(CLUSTER_STATES[row.state][1])}</span><span><strong>${escapeHtml(row.name)}</strong><small>${["trouble", "watch"].includes(row.state) ? escapeHtml(clusterReason(row)) : row.here ? t("이 클러스터") : clusterWord(row)}</small></span></button></th>
    ${cell(t("노드"), nodes?.all ? ofAll(nodesUp(nodes), nodes.all) : servers?.all && ofAll(servers.up || 0, servers.all))}
    ${cell("CPU", bar(cpu, TONE.cpu))}
    ${cell("GPU", bar(gpu, TONE.gpu))}
    ${cell(t("메모리"), bar(memory, TONE.memory))}
    ${cell(t("저장소"), fullest && storageBar(fullest, fullestFirst(storage)))}
    ${cell(t("작업"), jobs && `${Charts.format(jobs.running || 0, "count")}${jobs.waiting ? `<small> +${Charts.format(jobs.waiting, "count")}</small>` : ""}`)}
    ${cell(t("전력"), watts !== undefined && escapeHtml(Charts.format(watts, "W")))}
    ${cell(t("마지막 소식"), row.here ? t("방금") : heardText(row))}
    <td class="cluster-link">${clusterPage(row)}</td>`);
}

function drawClusterMore(item, row) {
  if (!item.firstChild) item.innerHTML = '<td colspan="10"><article></article></td>';
  item.className = "cluster-more";
  drawClusterCard(item.firstElementChild.firstElementChild, row);
}

// --- what somebody does here ------------------------------------------------------------------

document.querySelector('[data-view-panel="clusters"]').addEventListener("click", ({ target }) => {
  const { clusterWay: way, clusterHours: hours, clusterShow: show, clusterAll: all } = target.closest("button")?.dataset || {};
  if (way) {
    clusterWay = way;
    localStorage.setItem("clusterWay", way);
  }
  if (hours) {
    clusterHours = Number(hours);
    loadClusterCurves();
  }
  if (all) turnCluster(`all ${all}`);
  if (show) return showCluster(show);
  const line = target.closest("[data-cluster-line]")?.dataset.clusterLine;
  if (line && !target.closest("a, .cluster-link") && getSelection().isCollapsed) turnCluster(line);
  if (way || hours || all || line) drawClusters();
  // The button was written again with another text. Whoever uses the keyboard goes on from there.
  if (all) [...document.querySelectorAll("[data-cluster-all]")].find((button) => button.dataset.clusterAll === all)?.focus({ preventScroll: true });
  if (line) [...element("clusterRows").children].find((item) => item.dataset.clusterLine === line)?.querySelector("button").focus({ preventScroll: true });
  return undefined;
});

const turnCluster = (key) => { if (!clusterOpened.delete(key)) clusterOpened.add(key); };

// From the sentence at the top to the cluster that it names.
function showCluster(id) {
  if (clusterWords) {
    clusterWords = "";
    element("clusterSearch").value = "";
  }
  if (clustersAsTable()) clusterOpened.add(id);
  drawClusters();
  pointAt([...element("clusterCards").children, ...element("clusterRows").children].find((item) => item.dataset.key === id), "start");
}

element("clusterSearch").addEventListener("input", ({ target }) => {
  clusterWords = target.value.trim();
  drawClusters();
});

element("clusterList").addEventListener("pointermove", ({ target, clientX, clientY }) => {
  const picture = target.closest("[data-curve]");
  const { start, step, count, clusters } = clusterCurves[clusterHours] || {};
  const lines = picture && clusters?.[picture.dataset.curve];
  if (!lines) return Charts.hideTip();
  const { left, width } = picture.getBoundingClientRect();
  const index = Math.min(Math.max(Math.floor(((clientX - left) / width) * count), 0), count - 1);
  const from = start + index * step;
  const rows = [
    ["cpu", "CPU", "%", TONE.cpu], ["gpu", "GPU", "%", TONE.gpu], ["memory", t("메모리"), "%", TONE.memory],
    ["running", t("실행 중인 작업"), "count", ""], ["waiting", t("기다리는 작업"), "count", ""], ["watts", t("전력"), "W", ""]
  ].filter(([name]) => Number.isFinite(lines[name]?.[index])).map(([name, text, unit, color]) => ({ name: text, value: Charts.format(unit === "count" ? Math.round(lines[name][index]) : lines[name][index], unit), color }));
  return Charts.showTip(clientX, clientY, `${Charts.clock(from, 2 * 86400)} – ${Charts.clock(from + step)}`, rows.length ? rows : [{ name: t("이때는 소식이 없었습니다."), value: "" }]);
});
element("clusterList").addEventListener("pointerleave", () => Charts.hideTip());

// --- settings: the clusters that send their news here -----------------------------------------

let clusterChosen = ""; // the row that is open, of either list
let clusterCode = null; // { id, name, code } right after it was made. No answer has it again.
let clusterSoon = 0;

const clusterDay = (seconds) => new Date(seconds * 1000).toLocaleDateString(LOCALE, { year: "numeric", month: "short", day: "numeric" });
const isLocalPage = () => /^(localhost|.*\.localhost|127\.[\d.]+|\[::1\])$/.test(location.hostname);
// The address in the browser is the best guess, unless it only works on this computer.
const ownAddress = () => (isLocalPage() ? careData.clusterSetup?.suggestion || "" : location.origin);
// Where news arrives. No other cluster knows an authority that this D-aquila made itself, so its news goes on coming to the usual port.
const newsAddress = () => {
  const { news_port: port, suggestion } = careData.clusterSetup || {};
  return port ? (isLocalPage() ? suggestion : `http://${location.hostname}:${port}`) || "" : ownAddress();
};
// Whatever somebody is typing stays when the next answer comes.
const isTypingIn = (id) => [...element(id).querySelectorAll("input:not([type=checkbox]), textarea")].some((field) => field.value !== field.defaultValue);

const OPEN_WAY = () => careRow({ tone: "warn", title: t("인터넷에서 암호화되지 않습니다"), detail: t("http 주소라서 중간에서 다른 사람이 소식을 엿볼 수 있습니다. 내용을 지어내거나 바꿀 수는 없습니다. 막으려면 VPN을 쓰거나, 받아 둔 인증서 또는 HTTPS 프록시를 쓰는 https 주소로 바꾸세요.") });

function clusterSetRow(row) {
  const [open, manages] = [clusterChosen === row.id, can("admin.manage")];
  const tone = clusterTone(row);
  const about = [
    row.waiting ? clusterWord(row) : `${row.state === "fine" ? "" : `${clusterWord(row)} · `}${t`마지막 소식: ${heardText(row)}`}`,
    row.added && t`${escapeHtml(clusterDay(row.added))}에 추가`, row.tell && t("장애도 여기서 알림"), row.in_the_open && t("암호화 안 됨")
  ].filter(Boolean).join(" · ");
  return `
    <div class="cluster-set${open ? " open" : ""}" data-cluster-row="${escapeHtml(row.id)}">
      <div class="care-row ${tone}">${careMark(tone)}<div><strong>${escapeHtml(row.name)}</strong><small>${about}</small></div>
        ${manages ? `<button class="ghost-action" type="button" id="clusterSet-${escapeHtml(row.id)}" data-cluster-turn aria-expanded="${open}">${open ? t("닫기") : t("바꾸기")}</button>` : ""}</div>
      ${open && manages ? clusterSetForm(row) : ""}
    </div>`;
}

const clusterSetForm = (row) => `
  <div class="cluster-form">
    ${row.in_the_open ? OPEN_WAY() : ""}
    <label class="switch-row"><input class="switch" type="checkbox" role="switch" id="clusterTell" ${row.tell ? "checked" : ""} /><span><strong>${t("이 클러스터의 장애도 여기서 알리기")}</strong><small>${t("인터넷에 연결되지 않아 스스로 메일을 보낼 수 없는 클러스터라면 켜세요. 끄면 소식이 끊길 때만 알립니다.")}</small></span></label>
    <label class="care-field">${t("클러스터 이름")}<span class="add-row"><input id="clusterRename" maxlength="80" value="${escapeHtml(row.name)}" /><button class="ghost-action" type="button" data-cluster-do="rename">${t("이름 바꾸기")}</button></span></label>
    <label class="care-field">${t("그 클러스터에서 이 D-aquila를 여는 주소")}<span class="add-row"><input id="clusterReach" maxlength="300" spellcheck="false" value="${escapeHtml(row.address)}" /><button class="ghost-action" type="button" data-cluster-do="code">${t("새 코드 만들기")}</button></span></label>
    <p class="care-hint">${t("코드를 잃어버렸거나, 그 서버를 새로 설치했거나, 주소가 바뀌었을 때 만듭니다. 이전 코드는 바로 쓸 수 없게 됩니다.")}</p>
    <button class="danger-action" type="button" data-cluster-do="remove">${t("목록에서 지우기")}</button>
    <p class="care-hint bad" id="clusterSetSay" role="status"></p>
  </div>`;

function clusterCodeBox() {
  if (!clusterCode) return "";
  const { name, code, id } = clusterCode;
  const arrived = careData.clusterSetup.clusters.some((row) => row.id === id && !row.waiting);
  if (arrived) return `<div class="cluster-code" data-tone="ok">${careRow({ tone: "ok", title: t`연결되었습니다: ${name}`, detail: t("첫 소식이 왔습니다. 이제 1분마다 새로 들어옵니다."), go: ["view:clusters", t("클러스터 보기")], after: `<button class="ghost-action" type="button" data-cluster-code="close">${t("닫기")}</button>` })}</div>`;
  return `
    <div class="cluster-code" data-tone="todo">
      <h4>${escapeHtml(t`연결 코드: ${name}`)}</h4>
      <div class="command"><code>${escapeHtml(code)}</code><button class="primary-action" type="button" data-copy>${t("복사")}</button></div>
      <p class="care-hint">${t("이 코드는 지금 한 번만 보입니다. 비밀번호처럼 다루고, 이 클러스터에만 쓰세요.")}</p>
      <ol>
        <li>${t("코드를 복사합니다.")}</li>
        <li>${t("그 클러스터의 D-aquila에 관리자로 로그인합니다.")}</li>
        <li>${t("'관리/설정'의 '여러 클러스터'를 열고, '중앙에 알리기'에 코드를 붙여 넣은 뒤 '연결'을 누릅니다.")}</li>
      </ol>
      <div class="cluster-wait">${logIcon("wait")}<span>${t("소식을 기다리는 중입니다. 연결되면 여기에 바로 나옵니다.")}</span><button class="ghost-action" type="button" data-cluster-code="close">${t("닫기")}</button></div>
    </div>`;
}

const clusterHints = ({ clusters, local_only: local }) => [
  local && careRow({ tone: "warn", title: t("다른 서버에서 이 D-aquila를 열 수 없습니다"), detail: t("SSH 터널로만 열리게 설치되어 있어 다른 클러스터의 소식을 받을 수 없습니다. 이 서버에 HTTPS 프록시가 있으면 그 주소를 쓰고, 없으면 설치 명령 앞에 D_AQUILA_BIND=all을 붙여 한 번 더 실행하세요.") }),
  clusters.length && careData.alarms?.in_use && !careData.alarms.in_use.length && careRow({ tone: "todo", title: t("소식이 끊겨도 아직 아무에게도 알리지 않습니다"), detail: t("메일, Teams, 텔레그램, Slack 가운데 하나를 설정해 두면, 5분 동안 소식이 없는 클러스터가 있을 때 알려 줍니다."), go: ["care:alarms", t("알림 설정")] })
].filter(Boolean).join("");

function drawClusterSetup(again = false) {
  const setup = careData.clusterSetup;
  if (!setup?.clusters) {
    put("clusterHints", careVerdict("off", setup?.failed ? t("연결을 확인하지 못했습니다") : t("확인하는 중"), setup?.failed || t("잠시만 기다리세요.")));
    return;
  }
  const { clusters, centers, most_clusters: most, most_centers: mostCenters } = setup;
  put("clusterHints", clusterHints(setup));
  if (again || !isTypingIn("clusterSetList")) put("clusterSetList", clusters.map(clusterSetRow).join("") || `<p class="care-hint">${t("아직 연결된 클러스터가 없습니다.")}</p>`);
  put("clusterCodeBox", clusterCodeBox());
  element("clusterAdd").hidden = !can("admin.manage") || !element("clusterAddForm").hidden || clusters.length >= most;
  if (again || !isTypingIn("centerList")) put("centerList", centers.map(centerRow).join(""));
  element("centerForm").hidden = !can("admin.manage") || centers.length >= mostCenters;
  setText("#centerMore", centers.length ? t("중앙 한 곳 더 연결하기") : t("중앙에 연결하기"));
  if (!element("centerPage").value && !element("centerPage").touched) element("centerPage").value = ownAddress();
  showClusterTimes();
  waitForCluster();
}

// While somebody has the code before the eyes, the first news should show at once.
function waitForCluster() {
  clearTimeout(clusterSoon);
  const waits = clusterCode && careData.clusterSetup.clusters.some((row) => row.id === clusterCode.id && row.waiting);
  if (!waits || currentView !== "settings" || carePage !== "clusters") return;
  clusterSoon = setTimeout(async () => {
    const turn = careTurn;
    const answer = await apiGet("/api/clusters/settings", 10000).catch(() => null);
    if (answer && turn === careTurn) takeClusterSetup(answer);
    else waitForCluster();
  }, 4000);
}

// The answer after a change has no address to suggest.
function takeClusterSetup(setup, again = false) {
  careData.clusterSetup = { ...careData.clusterSetup, ...setup };
  drawCare();
  if (again && carePage === "clusters") drawClusterSetup(true);
}

// The row is drawn anew after its name is saved. What stands in its other field was not saved with it, and stays.
function takeClusterFields(settings) {
  const typed = element("clusterReach")?.value;
  takeClusterSetup(settings, true);
  if (typed !== undefined && element("clusterReach")) element("clusterReach").value = typed;
}

// The code would be gone with the page.
window.addEventListener("beforeunload", (event) => {
  if (clusterCode && careData.clusterSetup?.clusters.some((row) => row.id === clusterCode.id && row.waiting)) event.preventDefault();
});

// Sends a change, and says below what was pressed why it did not work.
async function changeClusters(button, say, path, payload) {
  careTurn += 1; // An answer that is on its way was asked before this change.
  button.disabled = true;
  say("");
  try {
    const answer = await apiPost(path, payload);
    careTurn += 1; // So was one that was asked while this was on its way.
    return answer;
  } catch (error) {
    if (!error.answer?.clash) say(error.message, "bad");
    else {
      // What was typed stays in the field. Pressing again is a choice.
      const [field, theirs] = Object.entries(error.answer.clash[0].now)[0];
      say(t`그사이에 다른 사람이 바꿨습니다: ${typeof theirs === "boolean" ? (theirs ? t("켜짐") : t("꺼짐")) : theirs || t("(비어 있음)")}. 저장을 다시 누르면 지금 입력한 값으로 바꿉니다.`, "bad");
      const input = element({ name: "clusterRename", page: "centerReach" }[field]);
      if (input) input.defaultValue = theirs;
    }
    return null;
  } finally {
    button.disabled = false;
  }
}

const sayIn = (id) => (text, tone = "") => { if (element(id)) Object.assign(element(id), { textContent: text, className: `care-hint ${tone}` }); };

function showClusterCode({ id, code, settings }) {
  clusterCode = { id, code, name: settings.clusters.find((row) => row.id === id)?.name || "" };
  clusterChosen = "";
  takeClusterSetup(settings, true);
  element("clusterCodeBox").scrollIntoView({ behavior: logScroll().behavior, block: "nearest" });
}

function openClusterAdd(open) {
  if (open) rememberOpener(element("clusterAddForm"));
  element("clusterAdd").hidden = open;
  if (!open) return closeForm(element("clusterAddForm"));
  element("clusterAddForm").hidden = false;
  sayIn("clusterAddSay")("");
  element("clusterNewName").value = "";
  element("clusterNewAddress").value = newsAddress();
  element("clusterNewWay").hidden = !careData.clusterSetup?.news_port;
  element("clusterNewName").focus();
}

element("clusterAdd").addEventListener("click", () => openClusterAdd(true));
element("clusterAddCancel").addEventListener("click", () => openClusterAdd(false));
element("clusterAddForm").addEventListener("keydown", (event) => { if (event.key === "Escape") openClusterAdd(false); });

element("clusterAddForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const [name, address] = [element("clusterNewName"), element("clusterNewAddress")];
  const empty = [name, address].find((field) => !field.value.trim());
  if (empty) {
    sayIn("clusterAddSay")(t("이름과 주소를 모두 적으세요."), "bad");
    return empty.focus();
  }
  const answer = await changeClusters(event.submitter || element("clusterAddForm").querySelector("[type=submit]"), sayIn("clusterAddSay"), "/api/clusters/add", { name: name.value.trim(), address: address.value.trim() });
  if (!answer) return undefined;
  openClusterAdd(false);
  showClusterCode(answer);
  return showClusterMenu(true);
});

element("clusterCodeBox").addEventListener("click", ({ target }) => {
  if ("copy" in target.dataset) copyBeside(target);
  if (target.dataset.clusterCode !== "close") return;
  const waits = careData.clusterSetup.clusters.some((row) => row.id === clusterCode.id && row.waiting);
  if (waits && !window.confirm(t("이 코드는 다시 볼 수 없습니다. 복사해 두었나요?"))) return;
  clusterCode = null;
  drawClusterSetup();
});

element("clusterSetList").addEventListener("click", async ({ target }) => {
  const id = target.closest("[data-cluster-row]")?.dataset.clusterRow;
  const row = careData.clusterSetup?.clusters.find((item) => item.id === id);
  if (!row) return;
  if ("clusterTurn" in target.dataset) {
    clusterChosen = clusterChosen === id ? "" : id;
    drawClusterSetup(true);
    return;
  }
  const say = sayIn("clusterSetSay");
  const what = target.dataset.clusterDo;
  if (what === "rename") {
    const settings = await changeClusters(target, say, "/api/clusters/change", { id, name: element("clusterRename").value.trim(), before: { name: element("clusterRename").defaultValue } });
    if (settings) takeClusterFields(settings);
  }
  if (what === "code" && window.confirm(t`${row.name}: 새 코드를 만들까요? 이전 코드로는 더 이상 소식이 오지 않습니다.`)) {
    const answer = await changeClusters(target, say, "/api/clusters/code", { id, address: element("clusterReach").value.trim() });
    if (answer) showClusterCode(answer);
  }
  if (what === "remove" && window.confirm(t`${row.name}: 목록에서 지울까요? 지난 일주일의 추이도 함께 지워집니다.`)) {
    const settings = await changeClusters(target, say, "/api/clusters/remove", { id });
    if (!settings) return;
    if (clusterCode?.id === id) clusterCode = null;
    clusterChosen = "";
    takeClusterSetup(settings, true);
    showClusterMenu(settings.clusters.length > 0);
  }
});

element("clusterSetList").addEventListener("change", async ({ target }) => {
  if (target.id !== "clusterTell") return;
  const settings = await changeClusters(target, sayIn("clusterSetSay"), "/api/clusters/change", { id: target.closest("[data-cluster-row]").dataset.clusterRow, tell: target.checked, before: { tell: !target.checked } });
  if (settings) takeClusterSetup(settings);
  else target.checked = !target.checked;
});

// --- settings: the centers that hear from this cluster ----------------------------------------

function centerRow(row) {
  const [open, manages, { last }] = [clusterChosen === row.id, can("admin.manage"), row];
  const tone = !last ? "todo" : last.ok ? "ok" : "bad";
  const about = !last ? t("1분 안에 처음으로 보냅니다.") : last.ok ? [t`마지막으로 보낸 시각: ${clusterAgo(last.ago)}`, row.name && t`중앙에서 부르는 이름: ${row.name}`].filter(Boolean).join(" · ")
    : [fromServer(last.detail), last.good_ago === null ? "" : t`마지막으로 보낸 시각: ${clusterAgo(last.good_ago)}`, t("1분마다 자동으로 다시 시도합니다.")].filter(Boolean).join(" ");
  const id = escapeHtml(row.id);
  return `
    <div class="cluster-set${open ? " open" : ""}" data-center-row="${id}">
      <div class="care-row ${tone}">${careMark(tone)}<div><strong>${escapeHtml(row.address)}</strong><small>${escapeHtml(about)}</small></div>
        ${manages && last && !last.ok ? `<button class="ghost-action" type="button" id="centerTry-${id}" data-center-do="again">${t("다시 시도")}</button>` : ""}
        ${manages ? `<button class="ghost-action" type="button" id="centerSet-${id}" data-center-do="turn" aria-expanded="${open}">${open ? t("닫기") : t("바꾸기")}</button>` : ""}</div>
      ${row.in_the_open ? OPEN_WAY() : ""}
      ${open && manages ? `
        <div class="cluster-form">
          <label class="care-field">${t("이 클러스터의 D-aquila를 여는 주소")}<span class="add-row"><input id="centerReach" maxlength="300" spellcheck="false" value="${escapeHtml(row.page)}" placeholder="http://192.0.2.20:8000" /><button class="ghost-action" type="button" data-center-do="page">${t("저장")}</button></span></label>
          <p class="care-hint">${t("중앙의 '화면 열기' 버튼이 이 주소를 엽니다. 비워 두면 버튼이 없습니다.")}</p>
          <button class="danger-action" type="button" data-center-do="leave">${t("연결 끊기")}</button>
          <p class="care-hint bad" id="centerSetSay" role="status"></p>
        </div>` : ""}
    </div>`;
}

element("centerList").addEventListener("click", async ({ target }) => {
  const id = target.closest("[data-center-row]")?.dataset.centerRow;
  const row = careData.clusterSetup?.centers.find((item) => item.id === id);
  const what = target.dataset.centerDo;
  if (!row || !what) return;
  if (what === "turn") {
    clusterChosen = clusterChosen === id ? "" : id;
    drawClusterSetup(true);
    return;
  }
  if (what === "leave" && !window.confirm(t`${row.address}: 연결을 끊을까요? 중앙은 곧 이 클러스터의 소식이 끊겼다고 알립니다. 중앙의 목록에서도 지우세요.`)) return;
  const page = element("centerReach");
  const [path, payload] = what === "leave" ? ["disconnect", { id }] : ["page", what === "page" ? { id, page: page.value.trim(), before: { page: page.defaultValue } } : { id, page: row.page, before: { page: row.page } }];
  const answer = await changeClusters(target, sayIn(element("centerSetSay") ? "centerSetSay" : "centerSay"), `/api/clusters/${path}`, payload);
  if (!answer) return;
  if (what !== "again") clusterChosen = "";
  takeClusterSetup(answer.settings || answer, true);
});

element("centerForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const [code, page, say] = [element("centerCode"), element("centerPage"), sayIn("centerSay")];
  if (!code.value.trim()) {
    say(t("중앙에서 만든 연결 코드를 붙여 넣으세요."), "bad");
    return code.focus();
  }
  const button = element("centerForm").querySelector("[type=submit]");
  button.textContent = t("연결하는 중");
  const answer = await changeClusters(button, say, "/api/clusters/connect", { code: code.value.trim(), page: page.value.trim() });
  button.textContent = t("연결", "button");
  if (!answer) return undefined;
  code.value = "";
  takeClusterSetup(answer.settings, true);
  return answer.ok
    ? say(answer.name ? t`연결했습니다. 중앙에서 부르는 이름: ${answer.name}` : t("연결했습니다."), "ok")
    : say(t("코드는 맞지만 아직 중앙에 연결하지 못했습니다. 이유는 위에 있습니다. 1분마다 다시 시도합니다."), "bad");
});
element("centerPage").addEventListener("input", ({ target }) => { target.touched = true; });

// What is sent, in words.
element("clusterSent").addEventListener("toggle", async ({ target }) => {
  if (!target.open) return;
  const summary = await apiGet("/api/clusters/summary", 30000).catch((error) => ({ failed: error.message }));
  if (summary.failed) return put("clusterSentRows", `<p class="care-hint bad">${escapeHtml(summary.failed)}</p>`);
  const { nodes, servers, cpu, gpu, memory, jobs, disks, parts, hottest, watts, storage = [] } = summary.values;
  const count = (value) => Charts.format(value || 0, "count");
  const busy = (group) => (group.percent === undefined ? "" : t`사용률 ${Charts.share(group.percent)}`);
  const full = (group) => (group.percent === undefined ? "" : t`${Charts.share(group.percent)} 사용`);
  const line = (...parts) => parts.filter(Boolean).join(", ");
  const rows = [
    [t("클러스터 이름"), summary.name],
    nodes && [t("노드"), line(t`모두 ${count(nodes.all)}대`, t`사용 중 ${count(nodes.busy)}대`, t`비어 있음 ${count(nodes.idle)}대`, t`점검 중 ${count(nodes.drained)}대`, t`꺼짐 ${count(nodes.down)}대`)],
    servers && [t("서버", "count"), t`${count(servers.all)}대 중 ${count(servers.up)}대가 켜져 있음`],
    cpu && ["CPU", line(cpu.all && t`${count(cpu.all)}코어`, busy(cpu))],
    gpu?.all && ["GPU", line(t`${count(gpu.all)}장`, busy(gpu))],
    memory && [t("메모리"), line(memory.total_bytes && formatBytes(memory.total_bytes), full(memory))],
    jobs && [t("작업"), line(t`실행 중 ${count(jobs.running)}개`, t`대기 ${count(jobs.waiting)}개`)],
    ...storage.map((disk) => [t`저장소 ${disk.name}`, line(disk.total_bytes && formatBytes(disk.total_bytes), full(disk))]),
    ...[[t("디스크", "count"), disks], [t("서버 부품"), parts]].map(([name, group]) => group?.all && [name, line(t`모두 ${count(group.all)}개`, t`고장 ${count(group.failed)}개`, t`이상 징후 ${count(group.warn)}개`)]),
    watts !== undefined && [t("전력"), Charts.format(watts, "W")],
    hottest && [t("가장 뜨거운 GPU"), line(Charts.format(hottest.celsius, "°C"), hottest.server)],
    [t("지금 있는 장애"), summary.problems_all ? t`${count(summary.problems_all)}건` : t("없음")],
    ...summary.problems.map((problem) => [fromServer(problem.title), fromServer(problem.detail)])
  ].filter(Boolean);
  return put("clusterSentRows", rows.map(([name, value]) => `<div class="config-row"><span>${escapeHtml(name)}</span><strong>${escapeHtml(value)}</strong></div>`).join(""));
});

// For the list on the left.
function clusterCareState({ clusters, centers }) {
  const [silent, waiting] = [clusters.filter((row) => row.state === "silent").length, clusters.filter((row) => row.waiting).length];
  if (centers.some((row) => row.last && !row.last.ok)) return ["bad", t("중앙에 알리지 못함")];
  if (silent) return ["bad", t`소식 끊김 ${silent}곳`];
  if (waiting) return ["todo", t`소식을 기다리는 클러스터 ${waiting}곳`];
  if (clusters.length) return ["ok", t`${clusters.length}곳 연결됨`];
  return centers.length ? ["ok", t`중앙 ${centers.length}곳에 알림`] : ["off", t("쓰지 않음")];
}
