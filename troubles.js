// What is wrong now: the list on the overview, the state of the whole, and the small sign beside the title. All three are made of the same rows, and
// these come from the alarms (GET /api/problems), so that no screen says "fine" while a mail says something else. What only the page knows is added.
// Below that: what the words of Slurm mean. Loaded after the other screens and before app.js.

let troubleAnswer = null; // The last one that came. One that got lost is no reason to forget it: it gets old by itself, see troubleLook.
let troubleTurn = 0;
let troubleAsked = 0;
let troubleSum = null; // { level, count, title, detail } of the rows that were drawn last
let troublesOpen = false; // whether the whole list is shown
let troubleSaid = ""; // why somebody could not take one
let troubleBusy = "";
let troubleIgnores = ""; // the row at which somebody is choosing where a service or folder is not watched any more
let troubleRowsNow = new Map();
let serverAhead = 0; // Seconds. The clock of a phone or PC may be wrong, and all times of the problems are those of the server.

const TROUBLES_SHOWN = 6;
const TROUBLES_OLD = 300;

// --- asking -------------------------------------------------------------------------------------

async function askForTroubles() {
  const turn = ++troubleTurn;
  troubleAsked = Date.now();
  const answer = await loadOptional("/api/problems", {});
  if (turn === troubleTurn) keepTroubles(answer);
}

function keepTroubles(answer) {
  if (Array.isArray(answer?.problems)) troubleAnswer = answer;
}

function learnServerClock(time) {
  const there = Date.parse(time);
  if (Number.isFinite(there)) serverAhead = (there - Date.now()) / 1000;
}

const serverSeconds = () => Date.now() / 1000 + serverAhead;
const storageLimit = () => Number(troubleAnswer?.limits?.storage) || 90;
// Everything on the page that judges how full a storage is asks this. 0: nobody wants to hear of it. The settings of it are in limits.js.
const ownLimit = (place) => troubleAnswer?.limits?.places?.[place];
const limitAt = (place) => ownLimit(place) ?? storageLimit();

function resetTroubles() {
  troubleTurn += 1;
  [troubleAnswer, troubleSum, troublesOpen, troubleSaid, troubleBusy, troubleIgnores] = [null, null, false, "", "", ""];
  troubleRowsNow = new Map();
  [togetherOpen, togetherNow].forEach((rows) => rows.clear());
  put("alerts", "");
  drawTroubleSign();
}

// A phone stops the page while it is in the pocket. Whoever opens it again must not read "fine" from an hour ago.
document.addEventListener("visibilitychange", () => {
  if (!document.hidden && refreshTimer && Date.now() - troubleAsked > 20000) refreshData();
});

// How far the last look at the cluster can be trusted.
function troubleLook() {
  if (!arrived) return "asking";
  if (!serverAnswers) return "away";
  if (!troubleAnswer) return "unasked";
  if (!troubleAnswer.looked) return "first";
  return serverSeconds() - troubleAnswer.looked > TROUBLES_OLD ? "old" : "fresh";
}

function lookRow(look) {
  return {
    fresh: () => null,
    asking: () => ({ level: "unknown", title: t("확인하는 중"), detail: "" }),
    away: () => ({ level: "unknown", sign: t("연결 안 됨"), title: t("서버에 연결하지 못했습니다"), detail: inSentences([t("D-aquila가 실행 중인지 확인하세요."), oldValue("nodes") && t`지금 보이는 것은 ${oldValue("nodes").text}입니다.`].filter(Boolean)) }),
    unasked: () => ({ level: "unknown", title: t("지금 있는 문제를 불러오지 못했습니다"), detail: t("자동으로 다시 시도합니다. 그때까지는 이 화면이 아는 것만 보여 드립니다.") }),
    first: () => ({ level: "unknown", title: t("서버들을 처음 살펴보는 중입니다"), detail: t("D-aquila가 방금 시작했습니다. 1~2분 안에 결과가 나옵니다.") }),
    old: () => ({
      level: "warn", title: t`${roughSpan(serverSeconds() - troubleAnswer.looked, 1)} 전에 마지막으로 살펴봤습니다`,
      detail: t("그 뒤에 생긴 문제는 여기에 없습니다. D-aquila가 설치된 서버가 너무 바쁘거나 멈춰 있지 않은지 확인하세요.")
    })
  }[look]();
}

// --- where one sees more ------------------------------------------------------------------------

// Whoever may not see a screen has no menu for it, and is not led there.
const canOpen = (view) => !!document.querySelector(`.nav-item[data-view="${view}"]:not([hidden])`);

function serverCalled(name) {
  const wanted = shortName(name).toLowerCase();
  const isIt = (server) => [server.name, server.hostname, server.addr, server.address].some((other) => other && shortName(other).toLowerCase() === wanted);
  // Two servers may differ only after the first dot.
  return wanted ? allServers().find((server) => server.name === name) || allServers().find(isIt) : undefined;
}

const toView = (view, text, after = () => {}) => (canOpen(view) ? [text, () => { openView(view); after(); }] : null);
const toSettings = (page) => toView("settings", t("설정에서 보기"), () => openCare(page));
// Those without that screen have the storage on the overview.
const toStorage = () => toView("resources", t("저장 공간 보기"), () => pointAt(element("filesystemList").closest(".panel")))
  || (element("storagePanel").hidden ? null : [t("저장 공간 보기"), () => pointAt(element("storagePanel"), "start")]);

const SERVER_WAY = t("서버 보기");

// Its own page has all about it, see server.js.
function toServer(name) {
  const server = serverCalled(name);
  return canOpen("nodes") ? [server ? SERVER_WAY : t("노드에서 보기"), () => (server ? showNode(server.name) : openView("nodes"))] : null;
}

function toDisk(place) {
  const cut = place.lastIndexOf(":");
  const [box, bay] = [place.slice(0, cut), Number.parseInt(place.slice(cut + 1), 10)];
  return toView("hardware", t("랙에서 보기"), async () => {
    hardTab = "racks";
    openHardware();
    const holder = () => rackData?.servers.find((server) => server.name === box || (server.boxes || []).some((item) => item.id === box));
    if (!holder()) await loadRacks();
    const server = holder();
    if (!server || !inRacks() || inParts()) return;
    if (shownRacks().length > 1) chooseRack(shownServers().find((item) => item.name === server.name)?.rack);
    pickServer(server.name, Number.isNaN(bay) ? null : { box, slot: bay });
    element("rackFronts").scrollIntoView({ block: "center" });
  });
}

// The way to more about a problem: the words for it, and what a click does. Null where this person can see no more.
function troubleWay({ kind, place, server }) {
  const [first, second = ""] = place.split(":");
  if (kind === "cluster.silent" || kind === "cluster.problem") return toView("clusters", t("클러스터 보기"), async () => {
    if (!clusterData) await loadClusters();
    if (clusterData) showCluster(first);
  });
  if (kind === "link.down" && place.startsWith("fabric ")) return can("ops.view") ? toView("hardware", t("연결 구조에서 보기"), () => { linkNet = "infiniband"; chooseHardTab("links"); }) : toServer(server);
  if (kind === "disk.failed") return toDisk(place) || toServer(server);
  if (kind === "part.failed" && /^memory (errors|size)/.test(second)) return toServer(server); // The server tells this itself. No list of parts has it.
  if (kind === "part.failed" && !can("ops.view")) return null;
  if (kind === "part.failed") return toView("hardware", t("부품 상태 보기"), () => openPartServer(first, second || null));
  if (isGearName(server)) return toView("hardware", t("장비 보기"), () => openGear(server.slice(5)));
  if (kind === "target.down") return toSettings("links");
  if (kind.startsWith("kube.")) return toView("kubernetes", t("쿠버네티스 보기"), () => {
    [kubeShown, kubeWhich, kubeFind] = [first.split("/")[0], null, ""];
    loadKube();
  });
  if (/^(service\.(down|certificate)|task\.)/.test(kind)) return toSettings("services"); // What stopped inside a server (service.failed) belongs to that server.
  if (kind === "aquila.trouble" && place.startsWith("sight ")) return toSettings("links");
  if (kind === "aquila.trouble") return toSettings({ certificate: "checks", copy: "backup" }[mildestKey(place)] || "alarms");
  if (kind === "slurm.down") return toSettings("checks") || toView("nodes", t("노드에서 보기"));
  if (kind === "rack.power") return toView("hardware", t("랙에서 보기"), () => { chooseHardTab("racks"); chooseRack(place.replace(/ severe$/, "")); });
  if (kind === "room.hot") return toView("power", t("전력/온도 보기"));
  if (server) return toServer(server);
  if (place.startsWith("*")) return toView("nodes", t("노드에서 보기")); // Several servers have the same.
  if (kind === "disk.full" || kind === "storage.down") return toStorage();
  return kind.startsWith("gpu.") ? toView("power", t("전력/온도 보기")) : null;
}

// What to do next, for people who look after the servers. Left out where the problem itself says it.
function troubleNext({ kind, title, place, detail, server }) {
  const cooler = t("냉방 장치와 서버의 팬이 잘 도는지, 바람길이 막히지 않았는지 확인하세요.");
  return {
    "node.down": /Slurm에서만/.test(title) ? t("그 서버에서 slurmd 서비스가 돌고 있는지 확인하세요.") : t("서버의 전원과 네트워크부터 확인하세요."),
    "server.down": t("서버의 전원과 네트워크부터 확인하세요."),
    "service.failed": t("이유를 고친 뒤 서비스를 다시 켜세요."),
    "server.restarted": t("전원과 온도를 확인하고, 되풀이되면 서버 제조사에 점검을 문의하세요."),
    "memory.out": t("어느 작업이나 프로그램이 메모리를 많이 쓰는지 확인하세요."),
    "storage.down": /읽기 전용으로 바뀜$/.test(title) ? t("이 서버에 새 작업을 보내지 말고, 디스크 상태와 로그를 확인하세요.") : /연결 안 됨$/.test(title) ? t("디스크나 저장소 서버가 켜져 있는지 확인하고, 이 서버에 다시 연결(마운트)하세요.") : t("저장소 서버의 전원과 네트워크부터 확인하세요."),
    "node.drain": t("점검이 끝났으면 Slurm에서 다시 작업을 받게 하세요."),
    "slurm.down": t("Slurm을 관리하는 서버에서 slurmctld 서비스가 돌고 있는지 확인하세요."),
    "disk.full": place === "?" ? t("저장소 서버의 전원과 네트워크부터 확인하세요.") : /파일 수/.test(title) ? t("작은 파일이 아주 많은 폴더를 찾아 묶거나 정리하세요.") : t("오래된 큰 파일을 옮기거나 저장 공간을 늘리세요."),
    "disk.failed": /( pool| damaged| mended weak|:together( weak)?)$/.test(place) ? "" : /부터 보이지 않음/.test(detail) ? t("디스크를 다시 꽂거나 새것으로 바꾸세요. 일부러 뺐다면 랙 그림에서 그 슬롯을 누르세요. '이 슬롯은 비워 두기'가 나오면 그것을 누르세요.") : place.endsWith(" weak") ? t("고장 나기 전에 새 디스크를 준비하세요.") : t("디스크를 새것으로 바꾸세요."),
    "part.failed": /^[^:]*:power/.test(place) ? t("전원 케이블과 콘센트부터 확인하세요.") : /^[^:]*:temperature/.test(place) ? cooler : t("서버 제조사에 점검이나 교체를 문의하세요."),
    "gpu.hot": cooler,
    "room.hot": cooler,
    "rack.power": t("이 랙에 서버를 더 넣지 말고, 서버를 다른 랙으로 옮기거나 전력을 더 배정받으세요."),
    "gpu.failed": place.endsWith(" driver weak") ? "" : t("서버 제조사에 점검이나 교체를 문의하세요."),
    "link.down": place.startsWith("fabric ") ? "" : isGearName(server) ? t("케이블 양쪽이 잘 꽂혀 있는지, 맞은편 장비가 켜져 있는지 확인하세요.") : t("케이블과 스위치 쪽 연결을 확인하세요."),
    "ups.power": /배터리로 동작 중$/.test(title) ? t("정전인지, 차단기가 내려갔는지 바로 확인하세요. 전기가 곧 돌아오지 않으면 서버를 안전하게 끄세요.") : /과부하$|부하가 높음$|한계에 가까움$/.test(title) ? t("서버 몇 대의 전원선을 여유가 있는 다른 전원으로 옮기세요.") : t("UPS 화면에서 이유를 확인하고, 그대로면 제조사에 문의하세요."),
    "gear.failed": /온도/.test(title) ? cooler : t("장비를 확인하고, 그대로면 제조사에 점검이나 교체를 문의하세요."),
    "target.down": place === "prometheus" ? "" : t("서버가 켜져 있는지, 그 서버의 측정 프로그램이 돌고 있는지 확인하세요."),
    "service.down": place.startsWith("every") ? "" : t("그 서비스가 돌고 있는지, 이 서버에서 그 주소로 갈 수 있는지 확인하세요."),
    "service.certificate": t("그 서비스의 인증서를 새것으로 바꾸세요. 자동으로 바뀌게 해 두었다면 그 프로그램이 돌고 있는지 확인하세요."),
    "task.late": t("작업이 도는 서버와 작업 일정(cron 등)을 확인하세요. 작업은 끝났는데 신호만 못 왔을 수도 있습니다."),
    "task.failed": t("그 작업의 로그에서 실패한 이유를 확인하세요."),
    "cluster.problem": t("그 클러스터의 D-aquila에서 자세히 확인하세요.")
  }[kind] || "";
}

// --- the rows -----------------------------------------------------------------------------------

const plainText = (value) => String(value ?? "").trim().slice(0, 400);
const mildestKey = (key) => key.replace(/( files| OST)?( weak| severe)?$/, "");

function readTrouble(row) {
  const key = String(row?.key ?? "");
  const cut = key.indexOf(":");
  const since = Number(row?.since);
  const by = plainText(row?.taken?.by);
  return {
    key, report: plainText(row?.report), kind: key.slice(0, cut), place: key.slice(cut + 1), server: plainText(row?.server), servers: Array.isArray(row?.servers) ? row.servers.map(plainText) : [], title: plainText(row?.title) || key, detail: plainText(row?.detail),
    since: Number.isFinite(since) && since > 0 ? since : null, bad: row?.urgent === true, sure: row?.sure !== false, paused: row?.paused === true, takenBy: by, thing: plainText(row?.thing)
  };
}

// More than one trouble of a kind on one server, or in one box with disks, is one line.
function whoseTrouble({ key, kind, place, server }) {
  if (kind === "disk.failed") return `${kind}:${place.slice(0, place.lastIndexOf(":"))}`;
  if (kind === "cluster.problem") return `${kind}:${place.split(":")[0]}`;
  return server ? `${kind}:${server}` : mildestKey(key);
}

// The server writes the name that a machine has by itself. People know it by the one that they gave it.
function troubleTitle({ title, server }) {
  const [own, shown] = server ? [isGearName(server) ? server.slice(5) : server, shownName(server)] : ["", ""];
  return fromServer(shown && shown !== own && title.startsWith(`${own} `) ? shown + title.slice(own.length) : title);
}

// One after the other. What people typed often ends without a full stop.
const inSentences = (parts) => parts.map((part, index) => (index < parts.length - 1 && !/[.!?]$/.test(part) ? `${part}.` : part)).join(" ");

// "Slurm 상태 IDLE+DRAIN, 사유: disk check" says little to most people. Whatever else stands there stays as it is.
function troubleDetail(detail) {
  const found = /^(.*?)Slurm 상태 ([^\s,]+)(?:, 사유: (.*?))?((?:관리 보드에 따르면|전원은 켜져 있는데).*)?$/s.exec(detail);
  if (!found) return fromServer(detail);
  const [, before, state, reason = "", board = ""] = found;
  const why = slurmReason(reason.replace(/[\s·.]+$/, ""));
  return inSentences([
    /^서버는 켜져 있습니다/.test(before) ? t("서버는 켜져 있습니다.") : fromServer(before.replace(/[\s·]+$/, "")), slurmWord(state.replace(/\.$/, ""))[1],
    why && t`사유: ${why}`, board && fromServer(board)
  ].filter(Boolean));
}

const fillsUp = ({ kind, place }) => (kind === "disk.full" ? whenFull(storagePlaces().find(({ folder }) => folder === mildestKey(place))?.days_left) : "");

function toldTroubles() {
  const groups = new Map();
  (troubleAnswer?.problems || []).map(readTrouble).filter(({ kind }) => kind).forEach((one) => {
    const whose = whoseTrouble(one);
    groups.set(whose, [...(groups.get(whose) || []), one]);
  });
  return [...groups].map(([id, all]) => {
    // The worst one speaks for the others, and what is still told for what is paused.
    const [first, ...others] = all.sort((a, b) => a.paused - b.paused || b.bad - a.bad || (b.since || 0) - (a.since || 0));
    const title = troubleTitle(first);
    // Whose they are stands in front already.
    const whose = first.kind === "cluster.problem" ? title.slice(0, title.indexOf(" · ") + 3) : `${shownName(first.server)} `;
    const also = [...new Set(others.map(troubleTitle))].filter((other) => other !== title).map((other) => (other.startsWith(whose) ? other.slice(whose.length) : other));
    const together = also.length ? t`함께: ${also.slice(0, 3).join(", ") + (also.length > 3 ? " …" : "")}` : "";
    const next = !can("ops.view") || /세요\.?$/.test(first.detail) ? "" : troubleNext(first);
    return {
      id, kind: first.kind, level: first.bad ? "bad" : "warn", title: others.length ? t`${title} 외 ${others.length}건` : title,
      short: title, detail: inSentences([troubleDetail(first.detail), fillsUp(first), together].filter(Boolean)),
      next, raw: `${first.title}\n${first.detail}`, since: first.since, sure: first.sure, paused: all.every(({ paused }) => paused), server: first.server, servers: all.flatMap(({ servers = [] }) => servers),
      hurry: all.some(({ key, kind, bad }) => bad && kind === "ups.power" && /:output:| severe$/.test(key)), names: all.map(({ title: name }) => name),
      takenBy: all.every(({ takenBy }) => takenBy) ? first.takenBy : "", keys: all.map(({ key }) => key), things: all.filter(({ thing }) => thing), report: first.sure ? first.report : "", way: troubleWay(first)
    };
  });
}

// Every storage that this server sees, with Lustre among it.
function storagePlaces() {
  const lustre = (latestStorage.filesystems || []).map((item) => ({ ...item, folder: folderOf(item), shared: true }));
  const known = new Set(lustre.map(({ folder }) => folder));
  const disks = (latestSystem?.filesystems || []).map((disk) => ({ ...disk, folder: disk.mountpoint, ...(disk.silent ? { usage_percent: undefined } : {}) }));
  const left = new Map(disks.map((disk) => [disk.folder, disk.days_left]));
  const others = disks.filter(({ folder }) => folder && !known.has(folder)).map((disk) => ({ ...disk, name: disk.folder, connected: true }));
  return [...lustre.map((item) => ({ ...item, days_left: left.get(item.folder) })), ...others];
}
const sharedPlaces = () => storagePlaces().filter(({ shared }) => shared);

// By how fast it filled in the last weeks. "" when it does not, or when nobody can tell yet.
function whenFull(days) {
  if (typeof days !== "number" || !Number.isFinite(days) || days < 0) return "";
  return days < 1 ? t("이 속도면 하루 안에 가득 찹니다") : t`이 속도면 약 ${Math.round(days)}일 뒤에 가득 찹니다`;
}

// The kinds under which the alarms would have them.
const OWN_KINDS = { cut: "storage.down", silent: "storage.down", storage: "storage.down", full: "disk.full", ost: "disk.full", files: "disk.full", disk: "disk.failed", part: "part.failed", target: "target.down", slurm: "slurm.down" };

// What the page sees by itself. The alarms look only every half minute, and sometimes nobody knows what they saw: then these stand in for them.
function ownTroubles(fresh) {
  const told = new Set((troubleAnswer?.problems || []).map((row) => String(row?.key ?? "")));
  const isTold = (...keys) => keys.some((key) => [key, `${key} weak`, `${key} severe`].some((one) => told.has(one)));
  const kindIsTold = (kind) => [...told].some((key) => key.startsWith(`${kind}:`));
  const rows = [];
  const add = (id, level, title, detail, way = null, more = {}) => rows.push({ id: `own ${id}`, kind: OWN_KINDS[id.split(" ")[0]], level, title, detail, way, ...more });
  troubleNodes(add, isTold);
  troubleStorage(add, isTold);
  troubleSpace(add, isTold);
  // Of these the alarms know more, but they do not tell everybody.
  if (!(fresh && can("ops.view")) && !kindIsTold("disk.failed")) {
    diskTroubles().forEach((one, index) => add(`disk ${index}`, one.level, one.title, one.detail, toView("hardware", t("랙에서 보기"))));
  }
  if (!fresh) {
    if (!kindIsTold("part.failed")) {
      const way = toView("hardware", t("부품 상태 보기"), () => chooseHardTab("parts"));
      partTroubles().forEach((one, index) => add(`part ${index}`, one.level, one.title, one.detail, way));
    }
    troubleSilent(add, isTold);
  }
  troubleLate(add, isTold);
  troubleHints(add, expectsSlurm());
  return rows;
}

// Answers that did not come. The screens go on with the last ones for a while, and here stands why.
function troubleLate(add, isTold) {
  const old = oldValue("nodes");
  if (isUnknown("nodes")) add("late", "unknown", t("서버들이 지금 어떤지 알 수 없습니다"), inSentences([whyLate("nodes"), t("자동으로 다시 시도합니다.")]));
  else if (isAway("nodes")) add("late", "info", t("서버 목록을 새로 받지 못했습니다"), inSentences([old.why, t`지금 보이는 것은 ${old.text}입니다.`]));
  // Until the alarms have it, which takes up to half a minute.
  if (isLate("slurm") && expectsSlurm() && !isTold("slurm.down:slurm")) add("slurm silent", isAway("slurm") ? "bad" : "warn", t("Slurm 응답 없음"), whyLate("slurm"), toSettings("checks"), { since: serverSeconds() - ageOf("slurm") });
}

function troubleNodes(add, isTold) {
  const isPlanned = (node) => /MAINT|REBOOT/i.test(node.slurm_state || node.state);
  const troubled = latestNodes.filter((node) => isTroubled(node) && !isTold(...["node.down", "node.drain", "server.down"].map((kind) => `${kind}:${node.name}`)));
  const planned = troubled.filter(isPlanned);
  if (planned.length) {
    const names = manyNames(planned.map((node) => shownName(node.name)));
    add("planned", "info", t`계획된 점검 중인 노드 ${planned.length}대`, names, toView("nodes", t("노드에서 보기")));
  }
  troubled.filter((node) => !isPlanned(node)).forEach((node) => {
    const [name, isDown] = [shownName(node.name), conditionOf(node) === "down"];
    const title = isDown && !downInSlurmOnly(node) ? t`${name} 꺼짐` : `${name} ${slurmWord(node.state, node.on)[0]}`;
    add(`node ${node.name}`, isDown ? "bad" : "warn", title, slurmMeans(node), toServer(node.name), { raw: node.state, server: node.name, kind: isDown ? "node.down" : "node.drain" });
  });
}

function troubleStorage(add, isTold) {
  cutOff().filter((item) => !isTold(`storage.down:${folderOf(item)}`)).forEach((item) => {
    add(`cut ${item.name}`, "bad", t`${folderOf(item)} 연결 끊김`, t("저장소가 이 서버에 연결(마운트)되어 있지 않습니다."), toStorage());
  });
  storagePlaces().filter(({ silent, folder }) => silent && !isTold(`storage.down:${folder}`, "disk.full:?")).forEach((item) => {
    add(`silent ${item.folder}`, "bad", t`${calledOf(item)} 저장소 응답 없음`, t("이 서버에서 응답하지 않습니다. 이 저장소의 파일을 사용하는 작업은 멈춥니다."), toStorage());
  });
  (latestStorage.servers || []).filter((server) => !isTold(`storage.down:${server.name}`)).forEach((server) => {
    const name = shownName(server.name);
    const say = {
      away: ["bad", t`${name} 저장소 서버 응답 없음`, t("여기에 있는 파일을 쓰는 작업은 다시 답할 때까지 멈춥니다.")],
      part: ["bad", t`${name} 저장소 서버의 일부만 응답`, rolesOf({ storage: server })],
      back: ["warn", t`${name} 저장소 서버에 다시 연결하는 중`, t("끝나면 멈춰 있던 작업이 이어집니다.")]
    }[server.state];
    if (say) add(`storage ${server.name}`, ...say, toServer(server.name), { server: server.name });
  });
}

// Storage that comes near the limit of the alarms.
function troubleSpace(add, isTold) {
  storagePlaces().forEach((item) => {
    const { folder, files_percent: files } = item;
    const [full, limit] = [measured(item.usage_percent), limitAt(folder)];
    if (!limit) return;
    const osts = (item.disks || []).filter((disk) => String(disk.name).startsWith("OST") && disk.usage_percent >= limit);
    const disks = osts.sort((a, b) => b.usage_percent - a.usage_percent);
    if (full >= limit - 10 && !isTold(`disk.full:${folder}`)) {
      add(`full ${folder}`, "warn", t`${calledOf(item)} 저장 공간 ${Math.round(full)}%`, inSentences([spaceLeft(item), whenFull(item.days_left)].filter(Boolean)), toStorage());
    }
    // A file lies on one of the disks, or on a few. It cannot grow where that one is full.
    if (disks.length && full < limit && !isTold(`disk.full:${folder} OST`)) {
      const why = t`${someOf(disks.map((disk) => disk.name))}. 다른 디스크는 비어 있어도 여기에 있는 파일은 더 커질 수 없습니다.`;
      add(`ost ${folder}`, "warn", t`${calledOf(item)} 일부 디스크(OST) ${Math.round(disks[0].usage_percent)}%`, why, toStorage());
    }
    if (files >= limit - 10 && !isTold(`disk.full:${folder} files`)) {
      add(`files ${folder}`, "warn", t`${calledOf(item)} 파일 수 ${Math.round(files)}%`, t("만들 수 있는 파일 수가 얼마 남지 않았습니다."), toStorage());
    }
  });
}

function troubleSilent(add, isTold) {
  const silent = new Map();
  silentTargets().forEach((target) => {
    const host = serverPart(target.instance || "");
    const isDown = conditionOf(serverCalled(host) || { kind: "other" }) === "down";
    if (!isDown && !isTold(`target.down:${host}`)) silent.set(host, [...(silent.get(host) || []), target.job || "exporter"]);
  });
  silent.forEach((programs, host) => {
    add(`target ${host}`, "warn", t`${shownName(host) || "Prometheus"} 측정 프로그램 응답 없음`, [...new Set(programs)].join(", "), toSettings("links"), { server: host });
  });
}

// Nothing of this is broken, but it is good to know.
function troubleHints(add, hasSlurm) {
  const { memory, pending } = currentNumbers();
  const missing = serversToEquip();
  if (memory >= 80) {
    const way = toView(allServers().length > 1 ? "graphs" : "resources", t("그래프에서 보기"));
    add("memory", memory >= 90 ? "warn" : "info", t`메모리 사용률 ${Math.round(memory)}%`, t("모자라면 작업이 느려지거나 중간에 끊길 수 있습니다."), way);
  }
  if (missing.length) {
    const how = t`${manyNames(missing)}. 설치하는 방법은 관리/설정의 '연결'에 있습니다.`;
    add("missing", "info", t`측정 프로그램이 아직 없는 서버 ${missing.length}대`, how, toSettings("links"));
  }
  if (pending) add("pending", "info", t`작업 ${pending}개가 기다리는 중`, t("자원이 비면 순서대로 시작합니다."), toView("jobs", t("작업 목록 보기")));
  if (!latestNodes.length && !jobs.length && usesSlurm() && !hasSlurm) {
    const left = latestOthers.length > 1 ? t("작업과 노드 할당은 보이지 않습니다.") : t("이 서버의 상태만 표시합니다.");
    add("slurm", "info", t("Slurm이 연결되지 않음"), left, toSettings("checks"));
  }
}

function troubleRows() {
  const look = troubleLook();
  const honest = lookRow(look);
  const first = honest ? [{ id: "look", ...honest }] : [];
  if (look === "asking" || (look === "away" && isUnknown("nodes"))) return first;
  // Nobody has time while a UPS runs on its battery.
  const place = (row) => (row.paused ? 2 : row.hurry ? -1 : { unknown: 0, bad: 0, warn: 1 }[row.level] ?? 3);
  // Who pauses the alarms of a server or of all means these, too.
  const own = ownTroubles(look === "fresh").map((row) => (isOpen(row) && pausesOf(row).length ? { ...row, paused: true } : row));
  const rows = [...toldTroubles(), ...own].sort((a, b) => place(a) - place(b) || (b.since || 0) - (a.since || 0));
  return [...first, ...rows];
}

// --- the state of the whole ----------------------------------------------------------------------

const isOpen = (row) => !row.paused && ["bad", "warn"].includes(row.level);

function sumTroubles(rows) {
  const open = rows.filter(isOpen);
  const unknown = rows.find((row) => row.level === "unknown");
  const level = open.some((row) => row.level === "bad") ? "bad" : open.length ? "warn" : unknown ? "unknown" : rows.some((row) => row.paused) ? "quiet" : "ok";
  const looksAfter = can("ops.view"); // The others are not told of everything, so the page must not promise them that all is well.
  const titles = [...(unknown ? [unknown] : []), ...open].map((row) => row.short || row.title);
  const missing = serversToEquip().length;
  const paused = rows.filter((row) => row.paused).map((row) => row.title).slice(0, 3).join(", ");
  return {
    level, count: open.length,
    sign: { ok: looksAfter ? t("모두 정상") : t("문제 없음"), quiet: t("알림 멈춤"), unknown: unknown?.sign || t("확인 중") }[level] || t`확인할 것 ${open.length}`,
    title: {
      ok: looksAfter ? t("모두 정상입니다") : t("작업하는 데 문제가 없습니다"), warn: t("살펴볼 것이 있습니다"), bad: t("지금 확인해야 할 것이 있습니다"), quiet: t("알림을 멈춘 문제만 있습니다"),
      unknown: unknown?.title
    }[level],
    detail: level === "ok" ? [
      looksAfter ? t("D-aquila가 지켜보는 모든 것에 문제가 없습니다.") : t("작업과 파일에 지장을 주는 문제가 없습니다."),
      missing ? t`측정 프로그램이 없는 서버 ${missing}대는 자세히 알 수 없습니다.` : "", looksAfter && latestDisks.hidden ? t`서버 ${latestDisks.hidden}대는 디스크가 고장 나도 알 수 없습니다.` : "", t`${formatClock(troubleAnswer.looked * 1000)}에 살펴봤습니다.`
    ].filter(Boolean).join(" ") : level === "unknown" ? unknown.detail : level === "quiet" ? paused
      : titles.slice(0, 3).join(", ") + (titles.length > 3 ? ` ${t`외 ${titles.length - 3}건`}` : "")
  };
}

const TROUBLE_BADGES = { ok: t("정상"), warn: t("주의"), bad: t("확인 필요"), quiet: t("알림 멈춤"), unknown: t("확인 중") };

function drawTroubleSign() {
  const sign = element("overviewSign");
  drawTab();
  sign.hidden = !signedIn() || !troubleSum || currentView === "troubles"; // This page has the numbers itself.
  if (sign.hidden) return;
  sign.className = `health-badge ${troubleSum.level}`;
  setText("#overviewSign", troubleSum.sign);
  sign.title = troubleSum.title;
}

element("overviewSign").addEventListener("click", () => {
  if (currentView !== "overview" && canOpen("troubles")) {
    openView("troubles");
    return;
  }
  if (currentView !== "overview") openView("overview");
  const panel = element("alerts").closest(".panel");
  // At once: on a phone it is a long way, and what is drawn meanwhile would stop a slow one.
  panel.scrollIntoView({ block: "start" });
  element("alerts").querySelector("button")?.focus({ preventScroll: true });
});

// --- the list -------------------------------------------------------------------------------------

function whenTrouble({ since, sure }) {
  if (sure === false) return t("방금 시작, 계속되는지 보는 중");
  const seconds = since ? serverSeconds() - since : Number.NaN;
  return Number.isFinite(seconds) ? (seconds < 60 ? t("방금 시작") : t`${roughSpan(seconds)} 전부터`) : "";
}

const pausesOf = ({ server }) => (Array.isArray(troubleAnswer?.pauses) ? troubleAnswer.pauses : []).filter((pause) => pause && (!pause.server || (pause.servers || [pause.server]).some((name) => oneName(name) === oneName(server || ""))));

function pausedUntil(row) {
  const ends = pausesOf(row).map((pause) => Number(pause.until)).filter((until) => until > 0);
  return ends.length ? t`${formatWhen(Math.max(...ends) * 1000)}까지 알림 멈춤` : t("Slurm의 점검 예약 동안에는 알리지 않습니다");
}

// A unit of systemd is called sssd.service there, and sssd by everybody.
const thingCalled = (thing) => (thing.startsWith("/") ? thing : thing.replace(/\.service$/, ""));

// Somebody stopped a service on purpose, or took a folder away. Where shall nobody hear of it any more?
function ignoreChoice(row) {
  const lines = row.things.map(({ key, thing, server }) => `
    <p>${escapeHtml(t`${thingCalled(thing)}: 어디에서 지켜보지 않을까요?`)}</p>
    <div>${server ? `<button type="button" class="ghost-action" data-ignore-here="${escapeHtml(key)}">${escapeHtml(t`${shownName(server)}에서만`)}</button>` : ""}
      <button type="button" class="ghost-action" data-ignore-all="${escapeHtml(key)}">${t("모든 서버에서")}</button></div>`);
  return `<div class="event-ignore">${lines.join("")}<small>${t("나중에 관리/설정의 '장애 알림'에서 다시 지켜보게 할 수 있습니다.")}</small></div>`;
}

// place: in front of the names of the buttons, because the same row stands on two screens.
function troubleLine(row, place = "") {
  const mine = row.takenBy && row.takenBy === currentUser.username;
  const tags = [row.paused && pausedUntil(row), row.takenBy && (mine ? t("내가 보는 중") : t`${row.takenBy} 님이 보는 중`)].filter(Boolean);
  const takes = troubleAnswer?.may === true && row.keys && !row.paused && (!row.takenBy || mine);
  const way = [whenTrouble(row), row.way && `${row.way[0]} ›`].filter(Boolean).join(" · ");
  const about = [row.since && t`${formatWhen(row.since * 1000)}부터`, row.raw || row.detail].filter(Boolean).join("\n");
  const inside = `
      <strong>${escapeHtml(row.title)}</strong>
      ${tags.map((tag) => `<b>${escapeHtml(tag)}</b>`).join("")}
      <small>${escapeHtml(row.detail)}</small>
      ${row.next ? `<small class="event-next">${escapeHtml(row.next)}</small>` : ""}
      ${way ? `<em>${escapeHtml(way)}</em>` : ""}`;
  const id = escapeHtml(row.id);
  const text = row.way ? `button type="button" id="${place}trouble ${id}" data-trouble="${id}"` : "div";
  const why = mine ? "" : t("맡으면 이름이 함께 보이고, 같은 장애를 다시 알리지 않습니다.");
  const chooses = row.things?.length && troubleAnswer?.may === true, choosing = chooses && troubleIgnores === row.id;
  const links = [
    // The graphs are those of this cluster.
    row.since && hasGraphsOf(row.since) && canOpen("graphs") && !row.kind?.startsWith("cluster.") && `<button type="button" class="event-report" data-then="${id}">${t("그때의 그래프")} ›</button>`,
    row.report && can("ops.view") && `<button type="button" class="event-report" data-incident="${escapeHtml(row.report)}">${can("alerts.care") ? t("보고서 쓰기") : t("보고서 보기")} ›</button>`,
    place && mayCare() && row.server && !row.paused && `<button type="button" class="event-report" data-pause="${escapeHtml(row.server)}">${t("알림 멈추기")} ›</button>`,
    chooses && `<button type="button" class="event-report" data-ignore="${id}" aria-expanded="${choosing}">${choosing ? t("취소") : `${t("지켜보지 않기")} ›`}</button>`
  ].filter(Boolean).join("");
  return `
    <div class="event ${row.level} ${row.paused ? "paused" : ""} ${row.inside ? "inside" : ""}">
      <span></span>
      <${text} class="event-text" title="${escapeHtml(about)}">${inside}</${row.way ? "button" : "div"}>
      ${takes ? `<button type="button" class="ghost-action" id="${place}take ${id}" data-take="${id}" title="${why}" ${troubleBusy === row.id ? "disabled" : ""}>
        ${mine ? t("맡기 취소") : t("제가 볼게요")}</button>` : ""}
      ${links ? `<div class="event-links">${links}</div>` : ""}
      ${choosing ? ignoreChoice(row) : ""}
    </div>`;
}

function drawTroubles() {
  const rows = troubleRows();
  troubleRowsNow = new Map(rows.map((row) => [row.id, row]));
  troubleSum = sumTroubles(rows);
  drawTroubleSign();
  const all = foldTroubles(rows);
  const lines = troubleLines(unfolded(troublesOpen ? all : all.slice(0, TROUBLES_SHOWN)));
  const more = troublesOpen ? t("접기") : t`외 ${howMany(unfolded(all.slice(TROUBLES_SHOWN)))}건 모두 보기`;
  put("alerts", (lines || eventRows([{ level: "ok", title: t("확인할 것 없음"), detail: troubleSum.detail }]))
    + (all.length > TROUBLES_SHOWN ? `<button class="more-events" id="troublesMore" type="button" aria-expanded="${troublesOpen}">${more}</button>` : "")
    + (troubleSaid ? `<p class="form-error" role="alert">${escapeHtml(troubleSaid)}</p>` : ""));
  drawTroublesPage();
  drawPlans();
  drawIncidentCare();
  drawServerPage();
  drawWall();
}

// Somebody looks after it, or not any more. Everybody sees the name, and nobody is reminded of it again.
async function takeTrouble(row) {
  if (troubleBusy) return;
  const on = !row.takenBy;
  [troubleBusy, troubleSaid] = [row.id, ""];
  drawTroubles();
  try {
    for (const key of row.keys) {
      const answer = await apiPost("/api/problems/take", { key, on });
      troubleTurn += 1; // A question from before knows nothing of this.
      keepTroubles(answer);
    }
  } catch (error) {
    troubleSaid = t`바꾸지 못했습니다: ${error.message}`;
  }
  troubleBusy = "";
  drawTroubles();
}

async function ignoreTrouble(key, everywhere) {
  if (troubleBusy) return;
  [troubleBusy, troubleSaid] = [key, ""];
  try {
    const answer = await apiPost("/api/problems/ignore", { key, everywhere });
    troubleTurn += 1; // A question from before knows nothing of this.
    keepTroubles(answer);
    troubleIgnores = "";
  } catch (error) {
    troubleSaid = t`바꾸지 못했습니다: ${error.message}`;
  }
  troubleBusy = "";
  drawTroubles();
}

function pressTrouble({ target }) {
  const button = target.closest("button");
  if (!button) return;
  if (button.id === "troublesMore") {
    troublesOpen = !troublesOpen;
    drawTroubles();
    if (!troublesOpen) element("troublesMore")?.scrollIntoView({ block: "nearest" });
    return;
  }
  if (button.dataset.together) {
    pressTogether(button.dataset.together);
    return;
  }
  if (button.dataset.incident) openIncident(button.dataset.incident);
  const { ignore, ignoreHere, ignoreAll } = button.dataset;
  if (ignoreHere || ignoreAll) ignoreTrouble(ignoreHere || ignoreAll, !!ignoreAll);
  if (ignore) {
    troubleIgnores = troubleIgnores === ignore ? "" : ignore;
    drawTroubles();
  }
  const row = troubleRowsNow.get(button.dataset.trouble ?? button.dataset.take ?? button.dataset.then);
  if (!row) return;
  if (button.dataset.then !== undefined) showMoment(row.since, row.title, row.id.startsWith("gpu.hot:") ? "gpu_temp" : "");
  else if (button.dataset.take !== undefined) takeTrouble(row);
  else row.way?.[1]();
}
element("alerts").addEventListener("click", pressTrouble);

// --- the words of Slurm --------------------------------------------------------------------------

// A state is made of words with "+" between them, and older versions add a sign. The first line that fits counts.
// [words, what people read, what it means for jobs]
const SLURM_WORDS = [
  [["MONITORED"], t("감시 중"), ""],
  [["MAINT", "MAINTENANCE"], t("계획된 점검 중"), t("미리 정해 둔 점검 시간이라 작업을 받지 않습니다.")],
  [["REBOOT_ISSUED", "BOOT"], t("다시 켜는 중"), t("다 켜지면 다시 작업을 받습니다.")],
  [["DOWN"], t("꺼짐"), t("이 서버에서는 작업이 돌지 않습니다.")],
  [["NOT_RESPONDING", "NO_RESPOND"], t("답하지 않음"), t("Slurm이 이 서버와 연락하지 못해 새 작업을 보내지 않습니다.")],
  [["FAIL", "FAILING", "ERROR", "INVAL", "INVALID_REG"], t("오류"), t("Slurm이 이 서버에서 문제를 찾아 새 작업을 보내지 않습니다.")],
  [["DRAINING", "DRNG"], t("새 작업을 받지 않음"), t("실행 중인 작업은 끝까지 돌고, 새 작업은 받지 않습니다.")],
  [["DRAIN", "DRAINED"], t("새 작업을 받지 않음"), t("다시 작업을 받게 할 때까지 쉽니다.")],
  [["POWERING_UP", "POWER_UP"], t("켜지는 중"), t("다 켜지면 작업을 시작합니다.")],
  [["POWERED_DOWN", "POWERING_DOWN", "POWER_DOWN", "POWER_SAVING"], t("절전으로 꺼 둠"), t("작업이 오면 저절로 켜집니다.")],
  [["COMPLETING", "COMP"], t("작업 마무리 중"), t("끝난 작업을 정리하고 있습니다.")],
  [["ALLOCATED", "ALLOC"], t("모두 사용 중"), t("CPU가 모두 쓰이고 있어 새 작업은 기다립니다.")],
  [["MIXED", "MIX"], t("일부 사용 중"), t("남은 자리에 작업을 더 받을 수 있습니다.")],
  [["RESERVED", "RESV"], t("예약됨"), t("예약한 사람의 작업만 받습니다.")],
  [["PLANNED"], t("작업 예정"), t("곧 시작할 작업을 위해 비워 두었습니다.")],
  [["IDLE"], t("비어 있음"), t("바로 작업을 받을 수 있습니다.")],
  [["UNKNOWN", "FUTURE"], t("확인 안 됨"), t("Slurm이 아직 이 서버의 상태를 모릅니다.")]
];
const SLURM_BUSY = ["ALLOCATED", "ALLOC", "MIXED", "MIX", "COMPLETING", "COMP"];

// What a state is called, and what it means for jobs. on: whether the server itself runs, where somebody knows that.
function slurmWord(state, on = null) {
  const raw = String(state ?? "");
  let words = raw.toUpperCase().split(/[+*~#!%$@\s-]+/).filter(Boolean);
  if (raw.includes("*")) words.push("NOT_RESPONDING");
  // While it is woken up it cannot answer yet.
  if (words.some((word) => ["POWERING_UP", "POWER_UP"].includes(word))) words = words.filter((word) => word !== "NOT_RESPONDING");
  // It still has jobs, which go on to their end.
  if (words.includes("DRAIN") && words.some((word) => SLURM_BUSY.includes(word))) words.push("DRAINING");
  const [, word, means] = SLURM_WORDS.find(([names]) => names.some((name) => words.includes(name))) || [[], raw || "-", ""];
  return words.includes("DOWN") && on === true && word === t("꺼짐") ? [t("Slurm에서만 꺼짐"), t("서버는 켜져 있지만 Slurm이 쓸 수 없어 작업이 돌지 않습니다.")] : [word, means];
}

// Slurm writes some reasons by itself. What an administrator typed stays as it is.
const SLURM_REASONS = [
  [/^not responding\b/i, t("Slurm이 이 서버와 연락하지 못함")], [/^node unexpectedly rebooted/i, t("서버가 예고 없이 다시 켜짐")], [/^kill task failed/i, t("끝난 작업의 프로그램이 멈추지 않음")],
  [/^(prolog|epilog) error/i, t("작업 앞뒤로 도는 스크립트가 실패함")], [/^low realmemory/i, t("메모리가 Slurm 설정보다 적음")], [/^low tmpdisk/i, t("임시 디스크가 Slurm 설정보다 작음")],
  [/^gres\/gpu count/i, t("보이는 GPU가 Slurm 설정보다 적음")], [/^(low (socket|core|cpu)|cpu count)/i, t("CPU가 Slurm 설정과 다름")]
];

function slurmReason(text) {
  const words = plainText(text).replaceAll("_", " ");
  if (!words || ["(null)", "none"].includes(words.toLowerCase())) return "";
  return SLURM_REASONS.find(([pattern]) => pattern.test(words))?.[1] || plainText(text);
}

// What the state of a node means for jobs, and why it is so.
function slurmMeans(node) {
  const why = slurmReason(node.reason);
  return inSentences([slurmWord(node.state, node.on)[1], why && t`사유: ${why}`].filter(Boolean));
}
