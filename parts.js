// The tabs beside the 3D racks on the screen "하드웨어": how every part of every server is, what the servers wrote into their
// own hardware logs, and which firmware they have. The answers come from /api/parts (backend/parts.py). Loaded before app.js.

// Every kind of part: its name, and its picture.
const PART_KINDS = {
  fan: [t("팬"), "M12 12m-1.500 0a1.500 1.500 0 1 0 3 0a1.500 1.500 0 1 0-3 0M12 10.500C10 7 10.500 3 13.500 3s3.500 4-1.500 7.500M13.500 12c3.500-2 7.500-1.500 7.500 1.500s-4 3.500-7.500-1.500M12 13.500c2 3.500 1.500 7.500-1.500 7.500s-3.500-4 1.500-7.500M10.500 12C7 14 3 13.500 3 10.500S7 7 10.500 12"],
  power: [t("전원 장치"), "M13 2L4 14h7l-1 8 9-12h-7z"],
  temperature: [t("온도"), "M10 4.500a2 2 0 0 1 4 0V14a4 4 0 1 1-4 0zM12 9v8"],
  processor: ["CPU", "M7 7h10v10H7zM10 3v4M14 3v4M10 17v4M14 17v4M3 10h4M3 14h4M17 10h4M17 14h4"],
  memory: [t("메모리"), "M3 7h18v9H3zM7 10v3M10.300 10v3M13.700 10v3M17 10v3M6 16v2.500M10 16v2.500M14 16v2.500M18 16v2.500"],
  card: [t("GPU·카드"), "M3 6h18v10H3zM7 16v3M11 16v3M9 11a2.500 2.500 0 1 0 5 0a2.500 2.500 0 1 0-5 0"],
  network: [t("네트워크"), "M4 4h16v13h-5v3H9v-3H4zM8 8v3M12 8v3M16 8v3"],
  battery: [t("배터리"), "M3 8h15v9H3zM18 11h3v3h-3M7 10.500v4M11 10.500v4"],
  voltage: [t("전압"), "M3 12h4l2.500-7 5 14L17 12h4"],
  intrusion: [t("덮개"), "M6 11h12v9H6zM8.500 11V8a3.500 3.500 0 0 1 7 0v3"],
  other: [t("그 밖"), "M4 4h16v6H4zM4 14h16v6H4zM8 7h.01M8 17h.01"],
  disk: [t("디스크"), "M4 6c0-1.700 3.600-3 8-3s8 1.300 8 3-3.600 3-8 3-8-1.300-8-3zM4 6v12c0 1.700 3.600 3 8 3s8-1.300 8-3V6M4 12c0 1.700 3.600 3 8 3s8-1.300 8-3"]
};
const partIcon = (kind) => `<svg class="icon" viewBox="0 0 24 24" aria-hidden="true"><path d="${(PART_KINDS[kind] || PART_KINDS.other)[1]}"/></svg>`;
const partKindName = (kind) => (PART_KINDS[kind] || PART_KINDS.other)[0];
// "FAN5" and "DIMM A7" say in English what they are. In Korean the kind stands before them.
const partCalled = ({ kind, name }) => (LANGUAGE === "en" || KOREAN.test(name) ? fromServer(name) : `${partKindName(kind)} ${name}`);
const diskCalled = (name) => (/^\d+$/.test(name) ? t`슬롯 ${name}` : name);

// How a part can be, worst first: the word, the tone of the panel around it, and the round sign.
const PART_LEVELS = {
  bad: [t("고장"), "bad", '<circle cx="12" cy="12" r="11"/><path d="M8 8l8 8M16 8l-8 8"/>'],
  warn: [t("확인 필요"), "warn", '<path class="shape" d="M12 2L23 21.500H1z"/><path d="M12 9v5.500M12 18v.01"/>'],
  note: [t("참고"), "todo", '<circle cx="12" cy="12" r="11"/><path d="M12 11v6M12 7v.01"/>'],
  ok: [t("정상"), "ok", '<circle cx="12" cy="12" r="11"/><path d="M7 12.500l3.500 3.500L17 8.500"/>'],
  unknown: [t("알 수 없음"), "off", '<path d="M5 12h14"/>'],
  empty: [t("비어 있음"), "off", '<path d="M5 12h14"/>']
};
const partLevel = (level) => (PART_LEVELS[level] ? level : "unknown");
const partMark = (level) => `<svg class="part-mark ${partLevel(level)}" viewBox="0 0 24 24" aria-hidden="true">${PART_LEVELS[partLevel(level)][2]}</svg>`;
const partWord = (level) => PART_LEVELS[partLevel(level)][0];

const HARD_TABS = ["racks", "parts", "gear", "links", "log", "stock"];
const PART_LOG_LEVELS = { bad: ["bad", t("심각")], warn: ["warn", t("주의")], info: ["todo", t("정보")] };
const PART_LOG_SPANS = { 7: t("7일"), 30: t("30일"), 90: t("90일"), 400: t("모두") };
const BMC_LIST = "/etc/d-aquila/bmc.conf";

let hardTab = "racks";
let latestParts = {}; // for the overview: how many parts there are, and which of them somebody has to look at
let partData = null; // all servers in short
let partStore = null; // the same with every version and serial number
let partServer = null; // the server that is open: { name, data }
let partKind = null; // the kind of part that is chosen there, "" for all of them
let partLog = null;
let partQuestion = null; // the one that is on its way
let partTrouble = ""; // why the last one had no answer
let partSoon = 0;
let storeAsked = 0;
const partChoice = { box: "", words: "" };
const partLogChoice = { level: "trouble", kind: "", server: "", days: 30, words: "", most: 60 };
let storeWords = "";
const partOpened = new Set();

const inParts = () => inRacks() && hardTab !== "racks";

// --- answers -----------------------------------------------------------------------------------

function openHardware() {
  tellAddress();
  if (hardTab !== "racks" && !can("ops.view")) hardTab = "racks";
  document.querySelectorAll("[data-hard-tab]").forEach((button) => {
    const chosen = button.dataset.hardTab === hardTab;
    button.classList.toggle("active", chosen);
    button.setAttribute("aria-selected", String(chosen));
    if (chosen) button.scrollIntoView({ block: "nearest", inline: "nearest" }); // On a phone the last tab is half outside.
  });
  document.querySelectorAll("[data-hard-panel]").forEach((panel) => { panel.hidden = panel.dataset.hardPanel !== hardTab; });
  if (hardTab === "racks") {
    bringRackScene();
    loadRacks();
  } else {
    drawParts();
    loadParts();
  }
}

function chooseHardTab(tab) {
  if (!HARD_TABS.includes(tab)) return;
  // Pressed again, the tab leads back from one server to all of them.
  if (tab === hardTab && tab === "parts") [partServer, partKind] = [null, null];
  if (tab === hardTab && tab === "gear") gearOne = null;
  hardTab = tab;
  partTrouble = "";
  openHardware();
}

// What one person looked for is not for the next one who signs in here.
function resetParts() {
  [partData, partStore, partServer, partKind, partLog, partQuestion, partTrouble] = [null, null, null, null, null, null, ""];
  [hardTab, latestParts, storeWords, storeAsked] = ["racks", {}, "", 0];
  Object.assign(partChoice, { box: "", words: "" });
  Object.assign(partLogChoice, { level: "trouble", kind: "", server: "", days: 30, words: "", most: 60 });
  ["partSearch", "partLogSearch", "storeSearch"].forEach((id) => { element(id).value = ""; });
  partOpened.clear();
  resetGear();
  resetLinks();
}

function partAddress() {
  if (hardTab === "log") return `/api/parts-log?days=${partLogChoice.days}&server=${encodeURIComponent(partLogChoice.server)}`;
  if (hardTab === "stock") return "/api/parts?inventory=true";
  if (hardTab === "gear") return gearOne ? `/api/gear/${encodeURIComponent(gearOne.name)}` : "/api/gear";
  if (hardTab === "links") return "/api/links";
  return partServer ? `/api/parts/${encodeURIComponent(partServer.name)}` : "/api/parts";
}

async function loadParts() {
  if (document.hidden || !inParts() || !can("ops.view")) return;
  const address = partAddress();
  if (partQuestion?.address === address) return;
  // Versions change once in a month, and all of them together are a long answer.
  if (hardTab === "stock" && partStore?.ready && Date.now() - storeAsked < 120000) return;
  clearTimeout(partSoon);
  const question = { address, tab: hardTab, server: hardTab === "links" ? null : hardTab === "gear" ? gearOne : partServer };
  partQuestion = question;
  try {
    const answer = await apiGet(address, 20000);
    if (question !== partQuestion) return;
    if (question.tab === "log") partLog = { ...answer, address };
    else if (question.tab === "stock") [partStore, storeAsked] = [answer, Date.now()];
    else if (question.server) question.server.data = answer;
    else if (question.tab === "gear") gearData = answer;
    else if (question.tab === "links") linkData = answer;
    else partData = answer;
    partTrouble = "";
  } catch (error) {
    if (question !== partQuestion) return;
    partTrouble = error.message;
  }
  partQuestion = null;
  drawParts();
  const waits = question.tab === "stock" ? partStore : question.tab === "parts" && !question.server ? partData : null;
  if (waits && !waits.ready && !partTrouble) partSoon = setTimeout(loadParts, 3000);
}

document.addEventListener("visibilitychange", () => {
  if (!document.hidden && inParts()) loadParts();
});

function drawParts() {
  if (!inParts()) return;
  if (hardTab === "gear") drawGear();
  else if (hardTab === "links") drawConnections();
  else if (hardTab === "log") drawPartLog();
  else if (hardTab === "stock") drawStore();
  else {
    element("partAll").hidden = !!partServer;
    element("partOne").hidden = !partServer;
    if (partServer) drawPartServer();
    else drawPartTable();
  }
}

// --- the overview --------------------------------------------------------------------------------

// One line for every server, however many of its parts fail together.
function partTroubles() {
  return (latestParts.troubles || []).map(({ label, parts, bad = 0, warn = 0 }) => {
    const count = bad + warn || parts.length; // Of many that failed together only some are named.
    const level = parts.some((part) => part.level === "bad") ? "bad" : "warn";
    const [first] = parts;
    const what = partCalled(first);
    return {
      level,
      title: count > 1 ? t`${label}: 확인할 부품 ${count}개` : level === "bad" ? t`${label} 부품 고장: ${what}` : t`${label} 부품 확인 필요: ${what}`,
      detail: [...parts.slice(0, 3).map((part) => [parts.length > 1 ? partCalled(part) : "", fromServer(part.why)].filter(Boolean).join(": ")), t("하드웨어 화면의 부품 상태에 자세히 나옵니다.")].filter(Boolean).join(". ")
    };
  });
}

// --- one sentence on top, for all servers and for a single one -------------------------------------

function partVerdict({ level, title, detail, after = "", trouble = partTrouble }) {
  return `<div class="part-verdict" data-tone="${PART_LEVELS[partLevel(level)][1]}">${partMark(level)}<div><h2>${escapeHtml(title)}</h2>${detail ? `<p>${escapeHtml(detail)}</p>` : ""}${trouble ? `<small>${escapeHtml(t`새로 불러오지 못했습니다: ${trouble}`)}</small>` : ""}</div>${after}</div>`;
}

const partWaiting = () => partVerdict(partTrouble
  ? { level: "warn", title: t("부품 상태를 불러오지 못했습니다"), after: `<button class="ghost-action" type="button" data-part-again>${t("다시 시도")}</button>` }
  : { level: "unknown", title: t("부품 상태를 읽고 있습니다"), detail: t("서버의 관리 보드는 답이 느립니다. 처음에는 몇 분 걸릴 수 있습니다.") });

// No alarm speaks of these parts, as they were never different. So a page that says how many are fine has to name them. first: the names of the first ones.
const notedSays = (count, first) => (count ? t`고장은 아니지만 알아 둘 부품이 ${count}개 있습니다: ${first.slice(0, 5).join(", ") + (count > 5 ? t` 외 ${count - 5}개` : "")}` : "");
const notedParts = ({ count, first } = { count: 0, first: [] }) => notedSays(count, first.map(([server, name]) => `${server} ${fromServer(name)}`));

// Two parts of a server can have the same trouble in two rows: a broken fan, and that there is no spare one any more.
const loudParts = (server, level) => server[level] - server.troubles.filter((part) => part.quiet && part.level === level).length;
const isKnownServer = (server) => server.source !== "" && !server.old;
// Only the disks are known of some servers. That they are fine says nothing about the rest.
const serverLevel = (server) => (server.level === "bad" || server.level === "warn" || isKnownServer(server) ? partLevel(server.level) : "unknown");
const partBox = (server) => ({ bad: "bad", warn: "warn", unknown: "unknown", empty: "unknown" }[serverLevel(server)] || "ok");
const numberOf = (value) => (typeof value === "number" && Number.isFinite(value) ? value : null);

// --- all servers -----------------------------------------------------------------------------------

function drawPartTable() {
  const some = !!partData?.servers.length;
  element("partChoices").hidden = !some;
  element("partTablePanel").hidden = !some;
  if (!partData?.ready) {
    put("partTop", partWaiting());
    ["partTroubles", "partNotes"].forEach((id) => put(id, ""));
    return;
  }
  const { servers, hidden, noted } = partData;
  const known = servers.filter(isKnownServer);
  const [bad, warn] = ["bad", "warn"].map((level) => servers.reduce((sum, server) => sum + loudParts(server, level), 0));
  const count = servers.reduce((sum, server) => sum + Object.values(server.kinds).reduce((all, cell) => all + cell.count, 0), 0);
  const detail = [t`서버 ${servers.length}대에서 부품 ${Charts.format(count, "count")}개를 살펴보고 있습니다.`, known.length < servers.length ? t`${servers.length - known.length}대는 부품 상태를 알 수 없습니다.` : "", notedParts(noted)].filter(Boolean).join(" ");
  put("partTop", partVerdict(
    !some ? { level: "unknown", title: t("살펴볼 서버가 없습니다") }
      : bad ? { level: "bad", title: warn ? t`고장 난 부품 ${bad}개, 확인할 부품 ${warn}개` : t`고장 난 부품 ${bad}개`, detail }
        : warn ? { level: "warn", title: t`확인할 부품 ${warn}개`, detail }
          : known.length ? { level: "ok", title: known.length < servers.length || hidden.length ? (noted?.count ? t("상태를 아는 부품 가운데 고장은 없습니다") : t("상태를 아는 부품은 모두 정상입니다")) : noted?.count ? t("고장 난 부품이 없습니다") : t("모든 부품이 정상입니다"), detail }
            : { level: "unknown", title: t("아직 부품 상태를 알 수 없습니다"), detail }
  ));
  drawPartTroubles(servers);
  put("partNotes", partNotes(partData).map(careRow).join(""));
  drawPartChoices(servers);
  drawPartRows(servers);
}

// The names of the worst disks come first. Those inside a server are bare numbers, those of a shelf have its name with them.
function diskPlaces({ bad, warn, names }, level = "") {
  const found = level === "warn" ? names.slice(bad, bad + warn) : names.slice(0, bad + (level ? 0 : warn));
  return found.length ? (found.every((name) => /^\d+$/.test(name)) ? t`슬롯 ${someOf(found)}` : someOf(found)) : "";
}

// What somebody has to look at, by its name.
function drawPartTroubles(servers) {
  const rows = ["bad", "warn"].flatMap((level) => servers.flatMap((server) => [
    ...server.troubles.filter((part) => part.level === level && !part.quiet).map((part) => ({ server, ...part, called: partCalled(part), text: [fromServer(part.why), part.said].filter(Boolean).join(" · ") })),
    ...(server.kinds.disk?.[level] ? [{ server, kind: "disk", level, called: t`디스크 ${server.kinds.disk[level]}개`, text: diskPlaces(server.kinds.disk, level) }] : [])
  ]));
  const shown = partOpened.has("troubles") ? rows : rows.slice(0, 6);
  put("partTroubles", shown.map(({ server, kind, level, called, text }) => `
    <button class="part-trouble" id="partTrouble-${escapeHtml(`${server.name}-${called}`)}" type="button" data-part-server="${escapeHtml(server.name)}" data-part-kind="${kind}">
      ${partMark(level)}<strong>${escapeHtml(server.label)}</strong><b>${escapeHtml(called)}</b><small>${escapeHtml(text || partWord(level))}</small>
    </button>`).join("") + (rows.length > 6 ? `<button class="log-link" id="partTroubleFold" type="button" data-part-fold="troubles">${partOpened.has("troubles") ? t("접기") : t`${rows.length - 6}개 더 보기`}</button>` : ""));
}

// Whom nobody can ask, and what to do about it.
function partNotes({ boards, servers, hidden }) {
  const labels = new Map(servers.map((server) => [server.name, server.label]));
  const reach = (...ways) => servers.filter((server) => ways.includes(server.reach));
  const names = (found) => manyNames(found.map((server) => labels.get(server.name)));
  const [without, refused, silent, cannot, first] = [reach("none"), reach("refused"), reach("silent"), reach("without"), reach("first")];
  const sensors = without.some((server) => server.source === "sensors") ? ` ${t("그때까지는 센서로 알 수 있는 것만 보여 드립니다.")}` : "";
  return [
    boards.state === "open" && { tone: "bad", title: t`다른 사람도 읽을 수 있어서 D-aquila가 쓰지 않는 파일: ${boards.file}`, detail: t`비밀번호가 들어 있습니다. 서버에서 chmod 600 ${boards.file} 명령을 실행하면 바로 읽습니다.` },
    boards.state === "lost" && { tone: "bad", title: t`찾을 수 없는 파일: ${boards.file}`, detail: t`${BMC_LIST}의 accounts 줄에 적은 파일입니다. 위치를 확인하세요.` },
    boards.wrong?.length && { tone: "warn", title: t`이해할 수 없는 줄이 있는 파일: ${BMC_LIST}`, detail: t`${boards.wrong.join(", ")}번째 줄을 확인하세요.` },
    // First, because one of them may say what has to be done before the board of its server is read.
    ...hidden.map(hiddenDisks),
    without.length && { tone: "todo", title: t`관리 보드(BMC: iDRAC, iLO 등) 계정이 없는 서버 ${without.length}대`, detail: t`${names(without)}. 주소와 읽기 전용 계정을 이 서버의 ${BMC_LIST} 파일에 적으면 모든 부품이 보입니다.${sensors} 적는 방법은 설명서(README)의 '전력'에 있습니다.` },
    refused.length && { tone: "warn", title: t`관리 보드가 로그인을 거절한 서버 ${refused.length}대`, detail: t`${names(refused)}. ${BMC_LIST} 파일의 계정과 비밀번호가 맞는지, 그 계정에 웹 로그인 권한이 있는지 확인하세요.` },
    silent.length && { tone: "warn", title: t`관리 보드가 답하지 않는 서버 ${silent.length}대`, detail: t`${names(silent)}. 관리 보드의 주소와 네트워크를 확인하세요.` },
    cannot.length && { tone: "todo", title: t`관리 보드가 부품을 알려 주지 않는 서버 ${cannot.length}대`, detail: t`${names(cannot)}. 오래된 관리 보드에는 이 기능(Redfish)이 없습니다.` },
    first.length && { tone: "todo", title: t`처음 읽는 중인 서버 ${first.length}대`, detail: t`${names(first)}. 몇 분 뒤에 저절로 나옵니다.` }
  ].filter(Boolean);
}

const PART_BOXES = { "": t("전체"), bad: partWord("bad"), warn: partWord("warn"), ok: partWord("ok"), unknown: partWord("unknown") };
const hasPartWords = (words, ...texts) => words.toLowerCase().split(/\s+/).every((word) => texts.join("\n").toLowerCase().includes(word));
const fitsPartWords = (server, words) => hasPartWords(words, server.label, server.name, server.model, server.vendor, server.tag, server.serial);

function drawPartChoices(servers) {
  const fits = servers.filter((server) => fitsPartWords(server, partChoice.words));
  put("partBoxes", Object.entries(PART_BOXES).map(([box, name]) => {
    const count = fits.filter((server) => !box || partBox(server) === box).length;
    return `<button class="log-chip" id="partBox-${box}" type="button" data-part-box="${box}" aria-pressed="${partChoice.box === box}" ${count || partChoice.box === box ? "" : "disabled"}>${box ? partMark(box) : ""}${name}<small>${count}</small></button>`;
  }).join(""));
}

const PART_ROWS = 100; // More of them hold a slow PC too long. What is broken stands on top.
const PART_ORDER = ["bad", "warn", "note", "ok", "unknown", "empty"];

function drawPartRows(servers) {
  const kinds = partData.kinds.filter((kind) => PART_KINDS[kind] && servers.some((server) => server.kinds[kind]));
  const shown = servers.filter((server) => (!partChoice.box || partBox(server) === partChoice.box) && fitsPartWords(server, partChoice.words));
  // What is broken stands on top. All others keep the order of their names.
  const place = (server) => Math.min(PART_ORDER.indexOf(serverLevel(server)), 2);
  const rows = [...shown].sort((a, b) => place(a) - place(b));
  const cells = (server) => [
    `<td class="part-who"><button id="partRow-${escapeHtml(server.name)}" type="button" data-part-server="${escapeHtml(server.name)}">${partMark(serverLevel(server))}<span><strong>${escapeHtml(server.label)}</strong><small>${escapeHtml(modelText(server) || (server.reach === "virtual" ? t("가상 서버") : ""))}</small></span></button></td>`,
    ...kinds.map((kind) => partCell(server, kind)),
    `<td class="part-number" data-name="${t("전력")}">${escapeHtml(server.power === "off" ? t("꺼져 있음") : Charts.format(numberOf(server.watts), "W"))}</td>`,
    `<td class="part-number" data-name="${t("최고 온도")}" title="${escapeHtml(server.hottest?.name || "")}">${server.hottest ? `${Math.round(server.hottest.celsius)}°C` : "–"}</td>`
  ];
  const all = partOpened.has("servers");
  const more = all ? t("접기") : t`${rows.length}대 중 ${PART_ROWS}대만 보입니다. 모두 보기`;
  const wide = kinds.length + 3;
  put("partRows", `
    <table class="part-table">
      <thead><tr><th scope="col">${t("서버")}</th>${kinds.map((kind) => `<th scope="col" class="part-kind">${partIcon(kind)}<span>${partKindName(kind)}</span></th>`).join("")}<th scope="col" class="part-number">${t("전력")}</th><th scope="col" class="part-number">${t("최고 온도")}</th></tr></thead>
      <tbody></tbody>
    </table>`);
  putRows(element("partRows").querySelector("tbody"), (all ? rows : rows.slice(0, PART_ROWS)).map((server) => [server.name, cells(server), serverLevel(server)]),
    !rows.length ? `<tr><td class="table-empty" colspan="${wide}">${t("고른 조건에 맞는 서버가 없습니다.")}</td></tr>`
      : rows.length > PART_ROWS ? `<tr><td class="table-empty" colspan="${wide}"><button class="log-link" id="partRowsFold" type="button" data-part-fold="servers">${more}</button></td></tr>` : "");
}

// How the parts of one kind are, in words.
function partSum(cell) {
  if (!cell) return t("알 수 없음");
  const wrong = cell.bad || cell.warn ? [cell.bad && t`${cell.bad}개 고장`, cell.warn && t`${cell.warn}개 확인 필요`].filter(Boolean).join(", ") : "";
  if (wrong) return wrong;
  if (cell.level === "note") return t`${cell.count}개, 참고할 것 있음`;
  if (cell.level === "ok") return cell.count > 1 ? t`${cell.count}개 모두 정상` : t("정상");
  return cell.level === "empty" ? t("비어 있음") : t("상태를 알 수 없음");
}

function partCell(server, kind) {
  const cell = server.kinds[kind];
  const wrong = cell ? cell.bad || cell.warn : 0;
  const said = `${server.label} ${partKindName(kind)}: ${partSum(cell)}${cell?.names.length ? ` (${cell.names.map(fromServer).join(", ")})` : ""}`;
  return `<td class="part-cell ${cell ? partLevel(cell.level) : "unknown"}" title="${escapeHtml(said)}">${partIcon(kind)}${partMark(cell?.level)}${cell ? `<span>${wrong && cell.count > 1 ? `${wrong}<small>/${cell.count}</small>` : cell.count}</span>` : ""}<em class="unseen">${escapeHtml(said)}</em></td>`;
}

// --- one server ---------------------------------------------------------------------------------------

function openPartServer(name, kind = null) {
  partServer = { name, data: null };
  partKind = kind;
  hardTab = "parts";
  openHardware();
  window.scrollTo(0, 0);
}

function drawPartServer() {
  const { name, data } = partServer;
  const server = data || partData?.servers.find((one) => one.name === name);
  setText("#partName", server?.label || name);
  setText("#partModel", server ? [modelText(server), server.label === server.name ? "" : server.name].filter(Boolean).join(" · ") : "");
  if (!data) {
    put("partServerTop", partWaiting());
    ["partWho", "partTiles", "partLists", "partLast", "partFirmware"].forEach((id) => put(id, ""));
    element("partBody").hidden = true;
    return;
  }
  element("partBody").hidden = false;
  drawPartHead(data);
  const kinds = Object.keys(PART_KINDS).filter((kind) => data.kinds[kind]);
  if (partKind === null || (partKind && !kinds.includes(partKind))) partKind = [...kinds].sort((a, b) => PART_ORDER.indexOf(data.kinds[a].level) - PART_ORDER.indexOf(data.kinds[b].level))[0] || "";
  ["partTiles", "partLists"].forEach((id) => { element(id).hidden = !kinds.length; });
  put("partTiles", kinds.map((kind) => {
    const { level } = data.kinds[kind];
    return `<button class="part-tile ${partLevel(level)}" id="partTile-${kind}" type="button" data-part-tile="${kind}" aria-pressed="${partKind === kind}">${partIcon(kind)}<span><strong>${partKindName(kind)}</strong><small>${partSum(data.kinds[kind])}</small></span>${partMark(level)}</button>`;
  }).join("") + (kinds.length > 1 ? `<button class="part-tile all" id="partTile-" type="button" data-part-tile="" aria-pressed="${partKind === ""}"><span><strong>${t("모두 펼치기")}</strong></span></button>` : ""));
  put("partLists", (partKind ? [partKind] : kinds).map((kind) => partList(data, kind)).join(""));
  put("partLast", data.log.length ? data.log.slice(0, 8).map((entry, index) => partLogRow({ ...entry, label: "" }, `one ${index}`)).join("") : `<p class="part-quiet">${data.log_since ? t("남은 기록이 없습니다.") : data.reach !== "none" ? t("이 서버의 하드웨어 기록은 아직 읽지 못했습니다.") : t("이 서버의 하드웨어 기록은 관리 보드의 계정이 있어야 읽을 수 있습니다.")}</p>`);
  element("partLogAll").hidden = !data.log.length;
  element("partFirmwarePanel").hidden = !data.firmware.length;
  put("partFirmware", `<table><tbody>${data.firmware.map((item) => `<tr><td>${escapeHtml(item.name)}</td><td>${escapeHtml(item.version)}</td></tr>`).join("")}</tbody></table>`);
  showLogTimes();
}

function drawPartHead(server) {
  const level = serverLevel(server);
  const [bad, warn] = [loudParts(server, "bad"), loudParts(server, "warn")];
  const title = bad ? (warn ? t`고장 난 부품 ${bad}개, 확인할 부품 ${warn}개` : t`고장 난 부품 ${bad}개`) : warn ? t`확인할 부품 ${warn}개` : level === "unknown" ? t("부품 상태를 알 수 없습니다") : server.power === "off" ? t("서버가 꺼져 있습니다") : t("정상");
  const first = [...server.troubles.filter((part) => !part.quiet).slice(0, 3).map((part) => [partCalled(part), fromServer(part.why)].filter(Boolean).join(": ")), server.kinds.disk?.bad || server.kinds.disk?.warn ? `${partKindName("disk")} ${diskPlaces(server.kinds.disk)}` : ""].filter(Boolean).join(" · ");
  const address = /^https?:\/\//.test(server.bmc_url) ? server.bmc_url : "";
  const buttons = [
    canOpen("nodes") ? `<button class="ghost-action" id="partToServer" type="button" data-part-whole="${escapeHtml(server.name)}">${SERVER_WAY}</button>` : "",
    can("racks.view") ? `<button class="ghost-action" id="partToRack" type="button" data-part-rack="${escapeHtml(server.name)}">${t("랙에서 보기")}</button>` : "",
    address ? `<a class="ghost-action" id="partToBoard" href="${escapeHtml(address)}" target="_blank" rel="noopener noreferrer" title="${t("서버를 켜고 끄거나 화면을 보는 일은 관리 보드의 페이지에서 합니다.")}">${t`${escapeHtml(server.board || "BMC")} 열기`}</a>` : ""
  ].join("");
  const sensors = server.source === "sensors" ? t("아래 값은 센서(IPMI)가 알려 준 것이라 일부만 보입니다.") : "";
  put("partServerTop", partVerdict({ level: server.power === "off" && level === "ok" ? "note" : level, title, detail: first || (level === "note" ? t("고장은 아니지만 알아 둘 것이 있습니다.") : level !== "ok" || server.power === "off" ? "" : server.source === "bmc" ? (server.hidden.length ? t("상태를 아는 부품은 모두 정상입니다.") : t("모든 부품이 정상입니다.")) : t("센서로 상태를 아는 부품은 모두 정상입니다.")), after: buttons && `<div class="part-ways">${buttons}</div>` })
    + [server.why && careRow({ tone: server.reach === "refused" || server.reach === "silent" ? "warn" : "todo", title: fromServer(server.why), detail: [sensors, server.old && server.looked ? t`아래는 ${formatWhen(server.looked * 1000)}에 읽은 내용입니다.` : ""].filter(Boolean).join(" ") }),
      numberOf(server.clock) !== null && careRow({ tone: "warn", title: t("관리 보드의 시계가 틀립니다"), detail: Math.abs(server.clock) > 366 * 86400 ? t`그 시계로는 지금이 ${new Date((server.looked + server.clock) * 1000).getUTCFullYear()}년입니다. 관리 보드의 설정에서 시계(NTP)를 맞추세요.` : t`실제보다 ${roughSpan(Math.abs(server.clock)) || t("몇 초")} ${server.clock > 0 ? t("빠릅니다") : t("느립니다")}. 하드웨어 기록의 시각도 그만큼 다를 수 있습니다. 관리 보드의 설정에서 시계(NTP)를 맞추세요.` }),
      ...server.hidden.map((row) => careRow({ tone: "todo", title: t("디스크를 볼 수 없습니다"), detail: `${fromServer(row.why)} ${fromServer(row.todo)}` }))].filter(Boolean).join(""));
  const dell = /dell/i.test(server.vendor);
  put("partWho", [
    [t("모델"), modelText(server)], [dell ? t("서비스 태그") : t("일련번호"), server.tag], [t("전원"), { on: t("켜짐"), off: t("꺼져 있음") }[server.power]], [t("마지막 부팅"), server.started ? formatWhen(server.started * 1000) : ""],
    ["BIOS", server.bios], [server.board || t("관리 보드(BMC)"), server.bmc], [t("지금 전력"), server.watts ? Charts.format(server.watts, "W") : ""],
    [t("들어오는 공기"), numberOf(server.inlet) === null ? "" : `${Math.round(server.inlet)}°C`], [t("가장 뜨거운 곳"), server.hottest ? `${Math.round(server.hottest.celsius)}°C (${server.hottest.name})` : ""],
    [t("확인한 시각"), server.looked ? formatWhen(server.looked * 1000) : ""], [t("기록 수"), numberOf(server.entries) === null ? "" : t`${server.entries}개`]
  ].filter(([, value]) => value).map(([key, value]) => `<div><dt>${escapeHtml(key)}</dt><dd>${escapeHtml(value)}</dd></div>`).join(""));
}

// A value between its limits: green where it may be, yellow and red beyond them.
function partScale(part, value, from = null, most = null) {
  const limits = ["low_bad", "low", "high", "high_bad"].map((name) => numberOf(part[name]));
  const known = [...limits, value].filter((one) => one !== null);
  if (value === null || (limits.every((limit) => limit === null) && most === null)) return "";
  const [lowest, highest] = [from ?? Math.min(...known), Math.max(...known, most ?? -Infinity)];
  const room = (highest - lowest || 1) * 0.12;
  const [left, right] = [from ?? lowest - room, most !== null && highest === most ? highest : highest + room];
  const at = (one) => `${Math.min(Math.max(((one - left) / (right - left)) * 100, 0), 100).toFixed(1)}%`;
  const [lowBad, low, high, highBad] = limits;
  const bands = [
    ...(lowBad === null ? [] : [["bad", left, lowBad]]), ...(low === null ? [] : [["warn", lowBad ?? left, low]]),
    ...(high === null ? [] : [["warn", high, highBad ?? right]]), ...(highBad === null ? [] : [["bad", highBad, right]])
  ];
  return `<span class="part-scale ${partLevel(part.level)}" aria-hidden="true">${bands.map(([tone, begin, end]) => `<i class="${tone}" style="left:${at(begin)};right:calc(100% - ${at(end)})"></i>`).join("")}<b style="left:${at(value)}"></b></span>`;
}

const inUnit = (value, unit, digits = 0) => (numberOf(value) === null ? "" : `${value.toLocaleString(LOCALE, { maximumFractionDigits: digits })}${unit.startsWith("°") || unit.startsWith("%") ? "" : " "}${unit}`);
const linkSpeed = (mbps) => (numberOf(mbps) ? (mbps >= 1000 ? inUnit(mbps / 1000, "Gb/s", 1) : inUnit(mbps, "Mb/s")) : "");
const withScale = (scale, text) => (text ? `<span class="part-value"><strong>${escapeHtml(text)}</strong>${scale}</span>` : "");

// The columns of each kind. One that has nothing in it for any part is left out. What these give back is HTML.
const PART_COLUMNS = {
  fan: (parts) => [[t("속도"), (part) => (numberOf(part.rpm) === null ? withScale(partScale({ level: part.level }, numberOf(part.percent), 0, 100), inUnit(part.percent, "%")) : withScale(partScale(part, part.rpm, 0, Math.max(...parts.map((one) => numberOf(one.rpm) || 0)) * 1.1 || 1), inUnit(part.rpm, "rpm")))], [t("허용되는 최저 속도"), (part) => inUnit(part.low ?? part.low_bad, "rpm")]],
  power: () => [[t("지금 전력"), (part) => withScale(numberOf(part.most) ? partScale({ level: part.level }, numberOf(part.watts), 0, part.most) : "", inUnit(part.watts, "W"))], [t("최대 전력"), (part) => inUnit(part.most, "W")], [t("들어오는 전력"), (part) => inUnit(part.watts_in, "W")], [t("들어오는 전압"), (part) => inUnit(part.volts, "V")]],
  temperature: () => [[t("온도"), (part) => withScale(partScale(part, numberOf(part.celsius), 0), inUnit(part.celsius, "°C"))], [t("주의"), (part) => inUnit(part.high, "°C")], [t("위험"), (part) => inUnit(part.high_bad, "°C")]],
  voltage: () => [[t("전압"), (part) => withScale(partScale(part, numberOf(part.volts)), inUnit(part.volts, "V", 2))], [t("정상 범위"), (part) => [part.low ?? part.low_bad, part.high ?? part.high_bad].map((limit) => inUnit(limit, "V", 2) || "…").join(" – ").replace("… – …", "")]],
  battery: () => [[t("충전"), (part) => inUnit(part.percent, "%")], [t("전압"), (part) => withScale(partScale(part, numberOf(part.volts)), inUnit(part.volts, "V", 2))]],
  processor: () => [[t("코어 수"), (part) => (part.cores ? t`${part.cores}개` : "")], [t("스레드"), (part) => (part.threads ? t`${part.threads}개` : "")], [t("최고 속도"), (part) => (numberOf(part.mhz) ? inUnit(part.mhz / 1000, "GHz", 2) : "")]],
  memory: () => [[t("크기"), (part) => (part.size ? formatBytes(part.size) : "")], [t("종류"), (part) => escapeHtml([part.type, numberOf(part.mhz) ? `${part.mhz} MHz` : ""].filter(Boolean).join(" "))], [t("고친 오류"), (part) => (numberOf(part.corrected) === null ? "" : Charts.format(part.corrected, "count"))], [t("못 고친 오류"), (part) => (numberOf(part.uncorrected) === null ? "" : Charts.format(part.uncorrected, "count"))]],
  card: () => [[t("슬롯"), (part) => escapeHtml(part.slot)], [t("종류"), (part) => (part.gpu ? "GPU" : part.raid ? t("디스크 컨트롤러") : "")]],
  network: () => [[t("연결 상태"), (part) => (part.link === true ? t("연결됨") : part.link === false ? t("선이 꽂히지 않음") : "")], [t("속도"), (part) => linkSpeed(part.mbps)], ["MAC", (part) => escapeHtml(part.mac)]]
};
const PART_LABELS = [[t("모델"), "model"], [t("제조사"), "maker"], [t("일련번호"), "serial"], [t("펌웨어"), "firmware"]];

function partList(server, kind) {
  const title = `<h3>${partIcon(kind)}${partKindName(kind)}<small>${partSum(server.kinds[kind])}</small></h3>`;
  if (kind === "disk") {
    const { count, empty } = server.kinds.disk;
    const places = diskPlaces(server.kinds.disk);
    const wrong = places ? t`확인할 곳: ${places}.` : "";
    return `<section class="part-list">${title}<p class="part-quiet">${escapeHtml([t`디스크 ${count}개`, empty ? t`빈 슬롯 ${empty}개` : ""].filter(Boolean).join(", "))}. ${escapeHtml(wrong)} ${t("어느 슬롯의 디스크인지는 3D 랙에서 그림으로 볼 수 있습니다.")}</p>${can("racks.view") ? `<button class="ghost-action" id="partDisksToRack" type="button" data-part-rack="${escapeHtml(server.name)}">${t("랙에서 보기")}</button>` : ""}</section>`;
  }
  const all = server.parts[kind] || [];
  const parts = all.filter((part) => part.level !== "empty");
  const empty = all.filter((part) => part.level === "empty");
  const columns = [...(PART_COLUMNS[kind]?.(parts) || []), ...PART_LABELS.map(([name, key]) => [name, (part) => escapeHtml(part[key])])]
    .map(([name, say]) => [name, parts.map((part) => say(part) || "")]).filter(([, texts]) => texts.some(Boolean));
  const rows = parts.map((part, index) => `
    <tr class="${partLevel(part.level)}">
      <td class="part-what"><div>${partMark(part.level)}<span><strong>${escapeHtml(fromServer(part.name))}</strong>${part.why || partLevel(part.level) !== "ok" ? `<b>${escapeHtml(fromServer(part.why) || partWord(part.level))}</b>` : ""}${part.said ? `<q>${escapeHtml(part.said)}</q>` : ""}</span></div></td>
      ${columns.map(([name, texts]) => `<td data-name="${name}">${texts[index]}</td>`).join("")}
    </tr>`).join("");
  return `<section class="part-list">${title}
    <div class="table-wrap"><table><thead><tr><th scope="col">${t("이름")}</th>${columns.map(([name]) => `<th scope="col">${name}</th>`).join("")}</tr></thead><tbody>${rows}</tbody></table></div>
    ${empty.length ? `<p class="part-quiet">${escapeHtml(t`빈 슬롯 ${empty.length}개: ${empty.map((part) => fromServer(part.name)).slice(0, 24).join(", ")}`)}</p>` : ""}</section>`;
}

async function showInRacks(name) {
  hardTab = "racks";
  openHardware();
  await loadRacks();
  const server = shownServers().find((item) => item.name === name);
  if (!server || !inRacks()) return;
  if (rackChosen !== server.rack && shownRacks().length > 1) {
    rackChosen = server.rack;
    window.RackScene?.look(server.rack);
  }
  pickServer(name);
}

// --- the hardware log -----------------------------------------------------------------------------------

const PART_DOUBTS = {
  zone: t("관리 보드가 시간대를 적지 않아 이 서버의 시간대로 읽었습니다."), clock: t("관리 보드의 시계가 틀려서 실제 시각과 다를 수 있습니다."),
  none: t("관리 보드가 시각을 적지 않았습니다."), seen: t("관리 보드가 시각을 적지 않아 D-aquila가 찾은 시각을 적었습니다.")
};
const partLogKey = (entry) => [entry.server, entry.log, entry.id, entry.time ?? entry.seen].join(" ");

function partLogRow(entry, key) {
  const [tone, word] = PART_LOG_LEVELS[entry.level] || PART_LOG_LEVELS.info;
  const open = partOpened.has(key);
  const facts = [
    [t("서버"), entry.label], [t("부품"), partKindName(entry.part)], [t("언제"), entry.time ? Charts.clock(entry.time, "full") : t("알 수 없음")], [t("D-aquila가 찾은 시각"), Charts.clock(entry.seen, "full")],
    [t("기록 이름"), entry.log], [t("번호"), entry.id], [t("코드"), entry.code]
  ].filter(([, value]) => value);
  return `
    <div class="log-item${open ? " open" : ""}" data-tone="${tone}">
      <button class="log-head" id="partLog-${escapeHtml(key)}" type="button" data-part-entry="${escapeHtml(key)}" aria-expanded="${open}">
        <span class="log-badge">${partIcon(entry.part)}</span>
        <span class="log-what"><strong>${escapeHtml(entry.text)}</strong><small>${escapeHtml([word, partKindName(entry.part)].join(" · "))}</small></span>
        <span class="log-tags">${entry.fixed ? `<span class="log-over">${logIcon("check")}${t("해결됨")}</span>` : ""}${entry.label ? `<span class="log-where">${escapeHtml(entry.label)}</span>` : ""}</span>
        ${entry.time ? logTime(entry.time) : `<span class="part-no-time">${t("시각 모름")}</span>`}
      </button>
      ${open ? `<div class="log-more">${entry.todo ? `<div class="part-todo"><h4>${logIcon("tool")}${t("제조사가 알려 준 할 일")}</h4><p>${escapeHtml(entry.todo)}</p></div>` : ""}
        <dl class="log-facts">${facts.map(([name, value]) => `<div><dt>${escapeHtml(name)}</dt><dd>${escapeHtml(value)}</dd></div>`).join("")}</dl>
        ${PART_DOUBTS[entry.doubt] ? `<p class="part-quiet">${PART_DOUBTS[entry.doubt]}</p>` : ""}</div>` : ""}
    </div>`;
}

function drawPartLog() {
  const { level, kind, server, days, words, most } = partLogChoice;
  put("partLogDays", Object.entries(PART_LOG_SPANS).map(([span, text]) => `<button id="partLogDays-${span}" type="button" data-part-days="${span}" aria-pressed="${Number(span) === days}">${text}</button>`).join(""));
  const waiting = !partLog || partLog.address !== partAddress();
  element("partLogList").classList.toggle("waiting", !!partLog && waiting);
  element("partLogChoices").hidden = !partLog;
  if (!partLog) {
    put("partLogList", `<div class="empty-state"><strong>${partTrouble ? t("기록을 불러오지 못했습니다") : t("기록을 읽고 있습니다")}</strong><span>${escapeHtml(partTrouble || t("잠시만 기다리세요."))}</span></div>`);
    return;
  }
  const { entries, servers, more } = partLog;
  const fits = entries.filter((entry) => (!kind || entry.part === kind) && (!words || hasPartWords(words, entry.text, entry.label, entry.server, entry.code || "", partKindName(entry.part))));
  const isTrouble = (entry) => entry.level === "bad" || entry.level === "warn";
  const ways = { trouble: [t("문제만"), isTrouble], bad: [PART_LOG_LEVELS.bad[1], (entry) => entry.level === "bad"], all: [t("모두"), () => true] };
  put("partLogLevels", Object.entries(ways).map(([way, [name, wanted]]) => `<button class="log-chip" id="partLogLevel-${way}" type="button" data-part-level="${way}" aria-pressed="${level === way}">${name}<small>${fits.filter(wanted).length}</small></button>`).join(""));
  const choose = (id, first, options, chosen) => {
    put(id, `<option value="">${first}</option>${options.map(([value, name]) => `<option value="${escapeHtml(value)}">${escapeHtml(name)}</option>`).join("")}`);
    element(id).value = chosen;
  };
  choose("partLogServer", t("모든 서버"), servers.map((one) => [one.name, one.label]), server);
  choose("partLogKind", t("모든 부품"), Object.keys(PART_KINDS).filter((one) => one === kind || entries.some((entry) => entry.part === one)).map((one) => [one, partKindName(one)]), kind);
  const shown = fits.filter(ways[level][1]);
  const day = (entry) => (entry.time ? logDay(entry.time) : t("시각을 모르는 기록"));
  let last = "";
  const rows = shown.slice(0, most).map((entry) => {
    const title = day(entry) === last ? "" : `<div class="log-day"><h3>${escapeHtml(day(entry))}</h3></div>`;
    last = day(entry);
    return title + partLogRow(entry, partLogKey(entry));
  });
  const nothing = !servers.length ? [t("읽을 수 있는 하드웨어 기록이 없습니다"), t`서버마다 있는 관리 보드(BMC: iDRAC, iLO 등)의 계정을 ${BMC_LIST} 파일에 적으면 여기에 나옵니다. 적는 방법은 설명서(README)의 '전력'에 있습니다.`]
    : entries.length && level === "trouble" && !words && !kind ? [t("이 기간에는 문제가 없었습니다"), t("'모두'를 누르면 평소 기록도 볼 수 있습니다.")] : [t("고른 조건에 맞는 기록이 없습니다"), t("기간을 늘리거나 다른 조건을 고르세요.")];
  put("partLogList", (partTrouble ? careRow({ tone: "warn", title: t("새로 불러오지 못했습니다"), detail: partTrouble }) : "") + (rows.join("") || `<div class="empty-state"><strong>${nothing[0]}</strong><span>${escapeHtml(nothing[1])}</span></div>`)
    + (shown.length > most ? `<div class="log-fold"><button class="log-link" id="partLogMore" type="button" data-part-more>${t`기록 ${shown.length - most}개 더 보기`}</button></div>` : "")
    + (more ? `<p class="part-quiet">${t`오래된 기록 ${more}개는 빠졌습니다. 기간을 줄이거나 서버를 고르면 볼 수 있습니다.`}</p>` : ""));
  showLogTimes();
}

// --- parts and firmware -----------------------------------------------------------------------------------

function drawStore() {
  if (!partStore?.ready) {
    put("storeBody", partWaiting());
    element("storeChoices").hidden = true;
    return;
  }
  element("storeChoices").hidden = !partStore.servers.length;
  put("storeBody", !partStore.servers.length ? `<div class="empty-state"><strong>${t("살펴볼 서버가 없습니다")}</strong></div>` : storeWords ? storeFound() : storeModels() + storeServers(partStore.servers));
}

const whoButton = (server, id = "") => `<button class="part-link"${id && ` id="${escapeHtml(id)}"`} type="button" data-part-server="${escapeHtml(server.name)}">${escapeHtml(server.label)}</button>`;

// A service tag, a serial number, a model: whatever somebody reads from a label or a letter of the maker.
function storeFound() {
  const servers = partStore.servers.filter((server) => fitsPartWords(server, storeWords));
  const parts = partStore.servers.flatMap((server) => server.numbered.filter((part) => hasPartWords(storeWords, part.serial, part.model, part.maker, part.name, part.firmware, partKindName(part.kind))).map((part) => ({ server, ...part })));
  const table = parts.slice(0, 200).map((part) => `<tr><td>${whoButton(part.server)}</td><td>${escapeHtml(part.kind === "disk" ? `${partKindName("disk")} ${diskCalled(part.name)}` : partCalled(part))}</td><td>${escapeHtml(part.model)}</td><td>${escapeHtml(part.maker)}</td><td><code>${escapeHtml(part.serial)}</code></td><td>${escapeHtml(part.firmware)}</td></tr>`).join("");
  if (!servers.length && !parts.length) return `<div class="empty-state"><strong>${t("찾지 못했습니다")}</strong><span>${t("서버 이름, 서비스 태그, 부품의 모델이나 일련번호의 일부를 적어 보세요.")}</span></div>`;
  return (servers.length ? storeServers(servers) : "") + (parts.length ? `
    <section class="panel"><div class="panel-header"><div><h2>${t`부품 ${parts.length}개`}</h2></div></div>
      <div class="table-wrap"><table><thead><tr>${[t("서버"), t("부품"), t("모델"), t("제조사"), t("일련번호"), t("펌웨어")].map((name) => `<th scope="col">${name}</th>`).join("")}</tr></thead><tbody>${table}</tbody></table></div>
      ${parts.length > 200 ? `<p class="part-quiet">${t("200개까지만 보입니다. 더 자세히 적어 보세요.")}</p>` : ""}</section>` : "");
}

const storeServers = (servers) => `
  <section class="panel"><div class="panel-header"><div><h2>${t`서버 ${servers.length}대`}</h2><p>${t("제조사에 문의할 때 필요한 번호입니다.")}</p></div></div>
    <div class="table-wrap"><table><thead><tr><th scope="col">${t("서버")}</th><th scope="col">${t("모델")}</th><th scope="col">${t("서비스 태그 / 일련번호")}</th><th scope="col">BIOS</th><th scope="col">${t("관리 보드(BMC)")}</th></tr></thead>
    <tbody>${servers.map((server) => `<tr><td>${whoButton(server, `storeRow-${server.name}`)}</td><td>${escapeHtml(modelText(server) || "–")}</td><td><code>${escapeHtml(server.tag || "–")}</code></td><td>${escapeHtml(server.bios || "–")}</td><td>${escapeHtml([server.board, server.bmc].filter(Boolean).join(" · ") || "–")}</td></tr>`).join("")}</tbody></table></div></section>`;

// The versions of one server by the names of what has them. The same card twice, or a port with its address in the name, is one thing.
function versionsOf(server) {
  const found = new Map();
  const add = (name, version) => { if (version) found.set(name, new Set([...(found.get(name) || []), version])); };
  add("BIOS", server.bios);
  // The sensors know only the beginning of this version, which would look like another one.
  if (server.source === "bmc") add(t("관리 보드(BMC)"), server.bmc);
  server.firmware.filter(({ name, version }) => !(version === server.bios && /bios|rom/i.test(name)) && !(version === server.bmc && /bmc|i?drac|remote access|ilo/i.test(name)))
    .forEach(({ name, version }) => add(name.replace(/\s*-?\s*(?:[0-9A-F]{2}[:-]){5,}[0-9A-F]{2}/i, ""), version));
  return new Map([...found].map(([name, versions]) => [name, [...versions].sort().join(", ")]));
}

function storeModels() {
  const groups = groupLog(partStore.servers.filter((server) => server.model && server.reach !== "virtual"), (server) => modelText(server));
  const cards = [...groups].map(([model, servers]) => {
    const versions = servers.map((server) => [server, versionsOf(server)]);
    const items = [...new Set(versions.flatMap(([, own]) => [...own.keys()]))].map((name) => {
      const have = versions.filter(([, own]) => own.has(name)).map(([server, own]) => [server, own.get(name)]);
      const kinds = [...groupLog(have, ([, version]) => version)].map(([version, group]) => [version, group.map(([server]) => server)]).sort((a, b) => b[1].length - a[1].length);
      return { name, kinds };
    });
    return { model, servers, different: items.filter(({ kinds }) => kinds.length > 1), same: items.filter(({ kinds }) => kinds.length === 1) };
  }).sort((a, b) => (b.different.length > 0) - (a.different.length > 0) || b.servers.length - a.servers.length);
  // What most servers have is the usual version. The others stand out, with their names.
  const usual = ({ kinds: [[version, servers], ...others] }) => `<td><strong>${escapeHtml(version)}</strong> <small>${t`${servers.length}대`}</small>${others.map(([other, few]) => `<div class="part-differs">${partMark("warn")}<strong>${escapeHtml(other)}</strong> <span>${few.slice(0, 12).map(whoButton).join(" ")}${few.length > 12 ? ` ${t`외 ${few.length - 12}대`}` : ""}</span></div>`).join("")}</td>`;
  const table = (items) => `<table class="part-versions"><tbody>${items.map((item) => `<tr><td>${escapeHtml(item.name)}</td>${usual(item)}</tr>`).join("")}</tbody></table>`;
  return cards.map(({ model, servers, different, same }) => `
    <section class="panel part-model">
      <div class="panel-header"><div><h2>${escapeHtml(model)}</h2><p>${t`서버 ${servers.length}대`}</p></div>
        ${servers.length > 1 && (different.length || same.length) ? `<span class="health-badge ${different.length ? "warn" : "ok"}">${different.length ? t`버전이 다른 항목 ${different.length}개` : t("모두 같은 버전")}</span>` : ""}</div>
      ${different.length ? table(different) : ""}
      ${same.length ? `<details><summary>${servers.length > 1 ? t`모든 서버가 같은 항목 ${same.length}개` : t`버전 ${same.length}개 보기`}</summary>${table(same)}</details>` : ""}
      ${different.length || same.length ? "" : `<p class="part-quiet">${t("버전을 알 수 없습니다.")}</p>`}
    </section>`).join("");
}

// --- clicks ---------------------------------------------------------------------------------------------------

document.querySelector('[data-view-panel="hardware"]').addEventListener("click", ({ target }) => {
  const button = target.closest("button");
  // In the table of all servers the whole row leads to the server, not only its name.
  const row = !button && target.closest(".part-table tbody tr")?.querySelector("[data-part-server]");
  if (row && getSelection().isCollapsed) openPartServer(row.dataset.partServer);
  if (!button) return;
  const { hardTab: tab, partServer: server, partKind: kind, partBox: box, partTile: tile, partRack: rack, partWhole: whole, partFold: fold, partEntry: entry, partDays: days, partLevel: level } = button.dataset;
  if (tab) chooseHardTab(tab);
  if (server) openPartServer(server, kind || null);
  if (box !== undefined) partChoice.box = box;
  if (tile !== undefined) partKind = tile;
  if (rack) showInRacks(rack);
  if (whole) showNode(whole);
  if (fold && !partOpened.delete(fold)) partOpened.add(fold);
  if (entry && !partOpened.delete(entry)) partOpened.add(entry);
  if (days) Object.assign(partLogChoice, { days: Number(days), most: 60 });
  if (level) Object.assign(partLogChoice, { level, most: 60 });
  if (button.matches("[data-part-more]")) partLogChoice.most += 200;
  if (button.matches("[data-part-again]") || days) loadParts();
  if (box !== undefined || tile !== undefined || fold || entry || days || level || button.matches("[data-part-more]")) drawParts();
});

element("partBack").addEventListener("click", () => chooseHardTab("parts"));
element("partLogAll").addEventListener("click", () => {
  Object.assign(partLogChoice, { server: partServer.data.log[0].server, level: "all", kind: "", words: "", days: 400, most: 60 });
  element("partLogSearch").value = "";
  chooseHardTab("log");
});
element("partSearch").addEventListener("input", ({ target }) => {
  partChoice.words = target.value.trim();
  drawParts();
});
element("partLogSearch").addEventListener("input", ({ target }) => {
  Object.assign(partLogChoice, { words: target.value.trim(), most: 60 });
  drawParts();
});
element("storeSearch").addEventListener("input", ({ target }) => {
  storeWords = target.value.trim();
  drawParts();
});
[["partLogServer", "server"], ["partLogKind", "kind"]].forEach(([id, name]) => element(id).addEventListener("change", ({ target }) => {
  Object.assign(partLogChoice, { [name]: target.value, most: 60 });
  drawParts();
  loadParts();
}));
