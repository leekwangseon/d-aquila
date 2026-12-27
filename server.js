// Everything about one server on one page: how it is, what it is made of, its problems, how it was, and what happened to it.
// It leads to the parts, the rack and the log, and draws none of them again. The answers come from /api/servers/NAME (backend/one_server.py).
// Which server it is stands in nodeShown (app.js). Loaded before app.js.

const SERVER_SPANS = [["1h", t("1시간"), 3600], ["24h", t("24시간"), 86400], ["7d", t("7일"), 7 * 86400], ["30d", t("30일"), 30 * 86400]];
const SERVER_LINES = {
  cpu: [t("CPU 사용률"), TONE.cpu], memory: [t("메모리 사용률"), TONE.memory], gpu: [t("GPU 사용률"), TONE.gpu], gpu_temp: [t("GPU 온도"), TONE.heat], power: [t("서버 전력"), TONE.power], gpu_power: [t("GPU 전력"), TONE.gpu],
  network: [t("네트워크 사용량"), TONE.receive]
};
const SERVER_GRAPHS = [["use", t("사용률"), "%", ["cpu", "memory", "gpu"]], ["heat", t("온도"), "°C", ["gpu_temp"]], ["power", t("전력"), "W", ["power", "gpu_power"]], ["network", t("네트워크"), "B/s", ["network"]]];
const SERVER_EVENTS = 200;

let serverPage = null; // { name, data, trouble, past, pastTrouble, lines, asked, most }
let serverSpan = "24h";
const serverNotes = new Map(); // What is being typed about each server: name -> { before, text, clash, says, busy }. It waits while somebody looks at another one.

const onServerPage = () => currentView === "server" && !!serverPage;
const serverNoteOpen = () => serverNotes.get(serverPage.name);

// --- asking ---------------------------------------------------------------------------------------

function openServerPage(name) {
  if (serverPage?.name !== name) {
    serverPage = { name, data: null, trouble: "", past: null, pastTrouble: "", lines: null, asked: 0, most: SERVER_EVENTS };
    element("serverNoteText").value = serverNoteOpen()?.text ?? "";
    document.querySelectorAll("#serverGraphs .chart").forEach((chart) => chart.classList.add("waits"));
  }
  drawServerPage();
  loadServerPage();
}

function resetServerPage() {
  serverPage = null;
  serverNotes.clear();
  element("serverNoteText").value = "";
}

const serverPath = (name) => `/api/servers/${encodeURIComponent(name)}`;

// How it is now, every time when the other numbers come. What was before changes slowly.
async function loadServerPage() {
  if (document.hidden || !onServerPage()) return;
  const page = serverPage;
  if (Date.now() - page.asked > (["7d", "30d"].includes(serverSpan) ? 300000 : 60000)) loadServerPast();
  try {
    page.data = await apiGet(serverPath(page.name), 12000);
    page.trouble = "";
  } catch (error) {
    page.trouble = error.message;
  }
  if (page === serverPage) drawServerPage();
}

function loadServerPast() {
  serverPage.asked = Date.now();
  loadServerEvents();
  loadServerLines();
}

async function loadServerEvents() {
  const page = serverPage;
  try {
    page.past = await apiGet(`${serverPath(page.name)}/past?most=${page.most}`, 20000);
    page.pastTrouble = page.past.unread ? t`빠진 기록이 있을 수 있습니다. ${fromServer(page.past.unread)}` : "";
  } catch (error) {
    page.pastTrouble = error.message;
  }
  if (page === serverPage) drawServerPage();
}

async function loadServerLines() {
  const [page, span] = [serverPage, serverSpan];
  const names = Object.keys(SERVER_LINES).filter((name) => !name.startsWith("gpu") || Number(serverNode()?.gpu_total ?? page.data?.gpu_total ?? 1));
  const answers = await Promise.allSettled(names.map((name) => apiGet(`/api/history/nodes?metric=${name}&range=${span}&server=${encodeURIComponent(page.name)}`, 20000)));
  if (page !== serverPage || span !== serverSpan) return;
  const said = answers.map((answer) => answer.value).filter(Boolean);
  page.lines = said.length ? { ...linesTogether(said.map((data) => [data.metric, data, data.nodes[page.name]])), span } : null;
  page.linesTrouble = said.length < answers.length ? t`기록을 불러오지 못했습니다. ${answers.find((answer) => answer.reason).reason.message}` : said.map(lackOf).find(Boolean) || "";
  drawServerPage();
}

// Every question had its own "now", so one line may begin a step later than another.
function linesTogether(rows) {
  const [, { start, step, count }] = rows[0];
  const moved = (data, cells) => Array.from({ length: count }, (_, index) => cells[index - Math.round((data.start - start) / step)] ?? null);
  return { start, step, count, series: Object.fromEntries(rows.filter(([, data, cells]) => cells && data.step === step).map(([name, data, cells]) => [name, moved(data, cells)])) };
}

// --- drawing --------------------------------------------------------------------------------------

const serverNode = () => allServers().find((server) => server.name === serverPage.name);
const isThisServer = (name) => !!name && (name === serverPage.name || serverCalled(name)?.name === serverPage.name);
const serverRows = () => [...troubleRowsNow.values()].filter((row) => [row.server, ...(row.servers || [])].some(isThisServer));

function drawServerPage() {
  if (!onServerPage()) return;
  const { name, data, trouble } = serverPage;
  const [node, rows] = [serverNode(), serverRows()];
  setText("#serverName", shownName(name));
  setText("#serverModel", [data && modelText(data), shownName(name) !== name && name].filter(Boolean).join(" · "));
  put("serverTop", partVerdict({ ...serverSays(node, rows), after: `<div class="part-ways screen-only">${serverWays()}</div>`, trouble }));
  put("serverTroubles", rows.map((row) => troubleLine(isThisServer(row.server) && row.way?.[0] === SERVER_WAY ? { ...row, way: null } : row, "server ")).join(""));
  put("serverTroubleSaid", troubleSaid ? `<p class="form-error" role="alert">${escapeHtml(troubleSaid)}</p>` : "");
  Charts.stats(element("serverNow"), serverTilesNow(node, data));
  drawServerSpaces(node?.spaces || []);
  put("serverAbout", data ? serverFacts(node, data).map(([key, value]) => `<div><dt>${escapeHtml(key)}</dt><dd>${escapeHtml(value)}</dd></div>`).join("") : "");
  element("serverAbout").hidden = !data;
  drawServerGraphs();
  drawServerEvents();
  drawServerNote();
}

// One sentence. Whoever looks at a server wants to know whether there is something to do.
function serverSays(node, rows) {
  const open = rows.filter(isOpen);
  const how = [node && stateText(node), node && uptimeText(node), node?.storage && rolesOf(node)].filter(Boolean).join(" · ");
  if (open.length) return { level: open.some((row) => row.level === "bad") ? "bad" : "warn", title: t`확인할 것이 ${open.length}개 있습니다`, detail: how };
  if (!node || conditionOf(node) === "unknown" || troubleLook() !== "fresh") return { level: "unknown", title: t("지금 상태를 알 수 없습니다"), detail: lookRow(troubleLook())?.title || how };
  if (rows.length) return { level: "note", title: t("알림을 멈춘 문제만 있습니다"), detail: how };
  if (isTroubled(node)) return { level: conditionOf(node) === "down" ? "bad" : "warn", title: stateText(node), detail: [node.kind ? "" : slurmMeans(node), uptimeText(node)].filter(Boolean).join(" · ") };
  return { level: "ok", title: node.on === false ? t("꺼져 있고, 확인할 것은 없습니다") : t("확인할 것이 없습니다"), detail: how };
}

function serverWays() {
  const way = (name, text) => `<button class="ghost-action" id="serverTo-${name}" type="button" data-server-way="${name}">${text}</button>`;
  return [
    canOpen("hardware") && way("parts", t("부품 상태 보기")), canOpen("hardware") && can("racks.view") && way("rack", t("랙에서 보기")), canOpen("logs") && way("log", t("로그 보기")), way("print", t("인쇄 · PDF"))
  ].filter(Boolean).join("");
}

function serverTilesNow(node, data) {
  if (!node) return [];
  const old = oldValue("nodes", "slurm");
  const share = (key, label, value, color) => ({ key, label, value: Number.isFinite(value) ? value : null, text: t("모름"), unit: "%", color, old });
  const cards = data?.gpus || [];
  const heat = Math.max(...cards.map((card) => measured(card.temp)).filter(Number.isFinite));
  const full = (node.spaces || []).filter((space) => !space.shared).map((space) => ({ key: `space ${space.folder}`, label: t`디스크 ${space.folder}`, value: space.percent, unit: "%", color: fullTone(space.percent, TONE.disk, limitAt(space.place)), note: t`${formatBytes(space.free_bytes)} 남음`, old }));
  return [
    share("cpu", t("CPU 사용률"), measured(node.cpu_usage_percent), TONE.cpu), share("memory", t("메모리 사용률"), measured(node.memory_usage_percent), TONE.memory),
    ...(Number(node.gpu_total || data?.gpu_total || 0) ? [share("gpu", t("GPU 사용률"), measured(node.gpu_usage_percent), TONE.gpu)] : []),
    ...(Number.isFinite(heat) ? [{ key: "heat", label: t("GPU 온도"), value: heat, unit: "°C", color: TONE.heat, note: cards.length > 1 ? t("가장 뜨거운 GPU") : "" }] : []),
    ...(data?.watts ? [{ key: "watts", label: t("전력"), value: data.watts, unit: "W", color: TONE.power, note: data.watts_from === "gpu" ? t("GPU만") : "" }] : []),
    ...full.slice(0, 3)
  ];
}

// Every disk of it, and what it shares with others. The numbers above have only the fullest ones.
function drawServerSpaces(several) {
  element("serverSpaces").hidden = !several.length;
  Charts.bars(element("serverSpaceBars"), several.map(({ folder, place, percent, free_bytes: free, total_bytes: total, shared }) => {
    const name = shared ? t`함께 쓰는 저장소 ${folder}` : folder;
    return { name, note: `${formatBytes(total - free)} / ${formatBytes(total)}`, value: percent, ...limitLook(place, name, percent) };
  }));
}

function serverFacts(node, data) {
  const { versions = {}, warranty } = data;
  const ends = warranty && (warranty.days < 0 ? t`${warranty.until} (${-warranty.days}일 지남)` : t`${warranty.until} (${warranty.days}일 남음)`);
  return [
    [t("모델"), data.virtual ? t`${modelText(data)} (가상 서버)` : modelText(data)], [warranty?.tag && warranty.tag !== data.serial ? t("서비스 태그") : t("일련번호"), warranty?.tag || data.serial], [t("보증 끝"), ends], [t("랙과 자리"), data.place],
    [t("운영체제"), versions.os], [t("커널"), versions.kernel], ["CPU", data.cores ? t`${data.cores} 코어` : ""], [t("메모리"), data.memory_mb ? formatBytes(data.memory_mb * 1048576) : ""], ["GPU", data.gpu_total ? `${data.gpu_model || "GPU"} × ${data.gpu_total}` : ""],
    [t("디스크"), data.disks_hidden?.length ? t`RAID 컨트롤러(${data.disks_hidden.join(", ")}) 뒤의 디스크는 볼 수 없습니다.` : data.disks ? t`${data.disks}개` : ""],
    ["BIOS", versions.bios], ["BMC", versions.bmc], [t("GPU 드라이버"), versions.nvidia_driver], ["Slurm", versions.slurm], [t("파티션"), data.partitions],
    [t("저장소에서 맡은 일"), node ? rolesOf(node) : ""], [t("마지막 부팅"), data.boot_time && node?.on !== false ? formatWhen(data.boot_time) : ""], ...insideRows(data)
  ].filter(([, value]) => value);
}

function drawServerGraphs() {
  const { lines, linesTrouble, past } = serverPage;
  put("serverSpans", SERVER_SPANS.map(([name, label]) => `<button type="button" id="serverSpan-${name}" data-server-span="${name}" aria-pressed="${name === serverSpan}">${label}</button>`).join(""));
  const some = lines ? Object.keys(lines.series).filter((name) => lines.series[name].some((value) => value !== null)) : [];
  const long = ["7d", "30d"].includes(serverSpan);
  setText("#serverGraphNote", linesTrouble || (!lines ? t("기록을 불러오는 중입니다.") : !some.length ? t("이 구간에는 기록이 없습니다.") : long && some.includes("gpu_temp") ? t("한 시간씩 묶은 값입니다. 온도는 그 시간의 가장 높은 값입니다. 색칠한 자리는 문제가 있던 때입니다.") : t("색칠한 자리는 문제가 있던 때입니다.")));
  if (!lines) {
    // Until something comes their place stays, so that the list below does not jump.
    if (linesTrouble) SERVER_GRAPHS.forEach(([id]) => { element(`serverGraph-${id}`).parentElement.hidden = true; });
    return;
  }
  const bands = (past?.events || []).filter((event) => event.what === "trouble").map((event) => ({ from: event.time, to: event.ended ?? serverSeconds(), title: fromServer(event.title), urgent: event.urgent }));
  // The next look at the same time draws what came meanwhile, the marks of a trouble as well.
  const source = { ...lines };
  SERVER_GRAPHS.forEach(([id, label, unit, names]) => {
    const [there, host] = [names.filter((name) => some.includes(name)), element(`serverGraph-${id}`)];
    host.parentElement.hidden = !there.length;
    if (there.length) drawLines(`#serverGraph-${id}`, { unit, min: 0, label, bands, still: true, ...(unit === "%" ? { max: 100 } : {}) }, there.map((name) => ({ key: name, name: SERVER_LINES[name][0], color: SERVER_LINES[name][1] })), undefined, source);
  });
}

// --- what happened -------------------------------------------------------------------------------

const partInSlot = ({ model, serial }) => (model && serial ? `${model} (${serial})` : model || serial);
const fromTo = (before, after) => (before ? t`${before} → ${after || t("모름")}` : after);

// What stands in one line: the sign, what it was, more about it, and what people wrote.
function serverEvent(event) {
  if (event.what === "trouble") {
    const lasted = event.ended === null ? t("아직 이어지고 있습니다") : reportLasted(event.ended - event.time);
    const seen = event.latest ? t("D-aquila가 꺼져 있는 동안 끝나서 언제 끝났는지는 모릅니다") : "";
    const said = [[t("원인"), event.cause], [t("한 일"), event.done]].filter(([, text]) => text).map(([name, text]) => `${name}: ${text}`);
    return { tone: event.urgent ? "bad" : "warn", title: fromServer(event.title), detail: [lasted, seen, event.planned && t("계획된 작업 중에 생김"), troubleDetail(plainText(event.detail))].filter(Boolean).join(" · "), said };
  }
  if (event.what === "work") return { tone: "todo", title: event.name ? t`계획된 작업: ${event.name}` : t("알림 멈춤"), detail: [event.ended === null ? t("아직 이어지고 있습니다") : reportLasted(event.ended - event.time), event.why, event.by].filter(Boolean).join(" · ") };
  if (event.what === "started") return { tone: "todo", title: t("서버가 켜졌습니다"), detail: event.clean === "yes" ? t("정상으로 껐다 켬") : event.clean === "no" ? t("정상으로 끈 기록 없음") : "" };
  if (event.what === "changed") {
    const say = ({ what }, value) => (what === "memory_mb" && Number(value) ? formatBytes(value * 1048576) : value);
    return { tone: "todo", title: t`바뀐 것: ${event.changes.map(({ what }) => REPORT_CHANGED[what] || what).join(", ")}`, detail: event.changes.map((one) => fromTo(say(one, one.before), say(one, one.after))).join(", ") };
  }
  if (event.what === "disk") return { tone: "ok", title: event.way === "replaced" ? t`디스크 교체: 슬롯 ${event.slot}` : t`디스크 빼냄: 슬롯 ${event.slot}`, detail: [event.name, fromTo(event.way === "replaced" ? event.before : "", partInSlot(event))].filter(Boolean).join(" · ") };
  return { tone: "ok", title: t`${REPORT_PARTS[event.kind] || REPORT_PARTS.other} 교체: ${event.name}`, detail: fromTo(partInSlot({ model: event.before_model, serial: event.before }), partInSlot(event)) };
}

function drawServerEvents() {
  const { past, pastTrouble } = serverPage;
  setText("#serverPastNote", pastTrouble || (past?.since ? t`${new Date(past.since * 1000).toLocaleDateString(LOCALE, { dateStyle: "long" })}부터 지켜본 기록입니다.` : ""));
  put("serverEvents", !past ? `<li class="none">${pastTrouble ? "" : t("기록을 불러오는 중입니다.")}</li>` : past.events.map((event) => {
    const { tone, title, detail, said = [] } = serverEvent(event);
    const more = [detail, ...said].filter(Boolean).map((line) => `<small>${escapeHtml(line)}</small>`).join("");
    return `<li data-tone="${tone}"><time>${escapeHtml(formatWhen(event.time * 1000))}</time><div><strong>${escapeHtml(title)}</strong>${more}</div>${event.report ? `<button type="button" class="event-report screen-only" id="serverReport-${escapeHtml(event.report)}" data-server-report="${escapeHtml(event.report)}">${t("보고서 보기")} ›</button>` : ""}</li>`;
  }).join("") || `<li class="none">${t("아직 적어 둔 일이 없습니다.")}</li>`);
  element("serverMore").hidden = !past?.more;
  if (past?.more) setText("#serverMore", t`${past.more}개 더 보기`);
}

// --- the note of the people ------------------------------------------------------------------------

function drawServerNote() {
  const { data } = serverPage;
  const note = data?.note;
  element("serverNote").hidden = !data || (!note && !data.may);
  if (!data) return;
  const open = serverNoteOpen();
  element("serverNoteForm").hidden = !open;
  put("serverNoteShown", open ? "" : (note ? `<p class="server-note">${escapeHtml(note.text)}</p><small>${escapeHtml([note.by, formatWhen(note.time * 1000)].filter(Boolean).join(" · "))}</small>` : `<p class="care-hint">${t("이 서버를 맡은 사람, 연락처, 알아 둘 것을 적어 두세요.")}</p>`)
    + (data.may ? `<button type="button" class="ghost-action screen-only" id="serverNoteWrite" data-server-note>${note ? t("고치기") : t("메모 쓰기")}</button>` : ""));
  if (!open) return;
  put("serverNoteClash", open.clash ? clashRows("serverNote", open.clash, { names: { text: t("메모") } }) : "");
  setText("#serverNoteSays", open.says);
  element("serverNoteSave").disabled = open.busy;
}

function writeServerNote() {
  const text = serverPage.data.note?.text || "";
  serverNotes.set(serverPage.name, { before: text, text, clash: null, says: "", busy: false });
  element("serverNoteText").value = text;
  drawServerNote();
  element("serverNoteText").focus();
}

async function saveServerNote() {
  const [page, form] = [serverPage, serverNoteOpen()];
  Object.assign(form, { busy: true, says: t("저장하는 중") });
  drawServerNote();
  try {
    const { note } = await apiPost("/api/servers/note", { name: page.name, text: form.text, before: { text: form.before } });
    if (page.data) page.data.note = note;
    if (serverNotes.get(page.name) === form) serverNotes.delete(page.name);
  } catch (error) {
    const { clash, now, detail } = error.answer || {};
    Object.assign(form, { busy: false, says: clash ? fromServer(detail) : error.message });
    // Saving it once more is a choice between the two.
    if (clash) Object.assign(form, { clash, before: now.note?.text || "", mine: form.text });
  }
  if (page === serverPage) drawServerPage();
}

// --- clicks ---------------------------------------------------------------------------------------------------

const SERVER_WAYS = {
  parts: (name) => {
    openView("hardware");
    openPartServer(name);
  },
  rack: (name) => {
    openView("hardware");
    showInRacks(name);
  },
  log: (name) => {
    forgetLogChoice({ host: shortName(name) }); // As the logs write it.
    openView("logs");
  },
  print: () => window.print()
};

element("serverPage").addEventListener("click", (event) => {
  const button = event.target.closest("button");
  if (!button) return;
  if (button.closest("#serverTroubles")) {
    if (button.dataset.pause) {
      openView("troubles");
      openPause(button.dataset.pause);
    } else pressTrouble(event);
    return;
  }
  const { serverWay, serverSpan: span, serverReport } = button.dataset;
  if (serverWay) SERVER_WAYS[serverWay](serverPage.name);
  if (serverReport) openIncident(serverReport);
  if (span && span !== serverSpan) {
    serverSpan = span;
    Object.assign(serverPage, { lines: null, linesTrouble: "" });
    document.querySelectorAll("#serverGraphs .chart").forEach((chart) => chart.classList.add("waits"));
    drawServerGraphs();
    loadServerLines();
  }
  if (button.matches("[data-server-note]")) writeServerNote();
});
element("serverBack").addEventListener("click", () => openView("nodes"));
element("serverMore").addEventListener("click", () => {
  serverPage.most += SERVER_EVENTS;
  loadServerEvents();
});
element("serverNoteForm").addEventListener("submit", (event) => {
  event.preventDefault();
  saveServerNote();
});
element("serverNoteForm").addEventListener("change", ({ target }) => {
  if (target.dataset.clash === undefined) return;
  const form = serverNoteOpen();
  element("serverNoteText").value = form.text = target.value === "now" ? form.before : form.mine;
});
element("serverNoteForm").addEventListener("input", () => {
  serverNoteOpen().text = element("serverNoteText").value;
});
element("serverNoteCancel").addEventListener("click", () => {
  serverNotes.delete(serverPage.name);
  drawServerNote();
});
window.addEventListener("beforeunload", (event) => {
  if ([...serverNotes.values()].some(({ before, text }) => text !== before)) event.preventDefault();
});

// On paper it is the history of this server, with a name of its own for the file.
let serverTitle = "";
window.addEventListener("beforeprint", () => {
  if (!onServerPage()) return;
  serverTitle = document.title;
  document.title = reportFile(t("서버 이력서"), shownName(serverPage.name), new Date(serverSeconds() * 1000).toLocaleDateString("sv"));
  setText("#serverPrinted", [latestSummary?.site?.name, t`${formatWhen(serverSeconds() * 1000)}에 인쇄`].filter(Boolean).join(" · "));
});
window.addEventListener("afterprint", () => {
  if (serverTitle) document.title = serverTitle;
  serverTitle = "";
});
