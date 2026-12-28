// Switches, UPS and the power units of the racks: the tab "스위치·전원" on the screen "하드웨어", and the card in the settings where they are
// added. The answers come from /api/gear (backend/gear.py). Loaded after settings.js and parts.js, whose look it shares, and before app.js.

// What one is called, its picture, and what several are called.
const GEAR_KINDS = {
  switch: [t("스위치"), "M2 7h20v10H2zM5.500 11v2.500M8.500 11v2.500M11.500 11v2.500M14.500 11v2.500M18.500 12h.01", t("스위치", "many")],
  ups: ["UPS", "M5 3h14v18H5zM9 7h6v4H9zM12.500 13l-2 3h3l-2 3", "UPS"],
  pdu: [t("랙 전원 장치"), "M8 2h8v20H8zM11 6.500v1.500M13 6.500v1.500M11 11.500v1.500M13 11.500v1.500M11 16.500v1.500M13 16.500v1.500", t("랙 전원 장치", "many")],
  ats: [t("전원 전환 장치"), "M3 6h6l6 12h6M3 18h6l1.500-3M13.500 9L15 6h6M18.500 3.500L21 6l-2.500 2.500", t("전원 전환 장치", "many")],
  other: [t("네트워크 장비"), "M4 4h16v6H4zM4 14h16v6H4zM8 7h.01M8 17h.01", t("네트워크 장비", "many")]
};
const gearKind = ({ kind }) => (GEAR_KINDS[kind] ? kind : "other");
const gearKindName = (device) => GEAR_KINDS[gearKind(device)][0];
const gearIcon = (device) => `<svg class="icon" viewBox="0 0 24 24" aria-hidden="true"><path d="${GEAR_KINDS[gearKind(device)][1]}"/></svg>`;
const gearModel = ({ maker, model }) => [maker, model].filter(Boolean).join(" ");

let latestGear = {}; // for the overview and the tab: how many devices there are, and which of them somebody has to look at
let gearData = null; // all devices in short
let gearOne = null; // the device that is open: { name, data }
let gearPorts = "used"; // which of its ports are listed
let gearPort = ""; // the port that somebody pressed in the picture

const inGear = () => inRacks() && hardTab === "gear";

// --- how a device is, in one word --------------------------------------------------------------------

const GEAR_REACH = {
  silent: ["bad", t("응답 없음")], refused: ["warn", t("계정을 거절함")], new: ["unknown", t("읽는 중")]
};
const gearLevel = (device) => (GEAR_REACH[device.reach] || [partLevel(device.level)])[0];
// The power supplies and fans that were not well when D-aquila looked for the first time, and are not to this day. The racks do not bring them.
const gearNoted = (device) => (device.reach === "ok" && device.noted) || [];
// A UPS during a power cut is not broken itself.
const gearWord = (device) => (GEAR_REACH[device.reach] || ["", { bad: t("문제 있음"), warn: t("확인 필요"), unknown: t("알 수 없음") }[device.level] || (gearNoted(device).length ? partWord("note") : t("정상"))])[1];
const gearSince = (device) => (device.since ? t`${roughSpan(Math.max(serverSeconds() - device.since, 60))} 전부터` : "");

// What somebody has to know about it at once.
function gearTroubles(device) {
  if (device.reach === "silent") return [{ level: "bad", called: t("응답 없음"), text: [gearSince(device), t("관리 주소에서 답이 없습니다. 전원과 네트워크 연결을 확인하세요.")].filter(Boolean).join(" · ") }];
  if (device.reach === "refused") return [{ level: "warn", called: t("계정을 거절함"), text: t("관리/설정의 '연결'에서 이 장비의 계정을 다시 적으세요.") }];
  return (device.troubles || []).map((one) => ({
    level: one.level, called: gearTroubleName(one), meant: gearMeant(one),
    text: [one.peer?.name && t`연결된 장비: ${shownName(one.peer.name)}`, fromServer(one.why)].filter(Boolean).join(" · ")
  }));
}

// Some of it may be just what somebody wants. The button says what they did, and the alarm ends.
function gearMeant(one) {
  const kind = one.state ? "port" : one.kind;
  const word = kind === "port" ? { cut: t("일부러 뺐음"), speed: t("지금 속도가 맞음") }[one.meant] : ["supply", "fan"].includes(kind) && (one.gone ? t("일부러 뺐음") : kind === "supply" && t("일부러 꺼 둠"));
  return word ? { kind, part: one.name, word } : null;
}

// A port has a state, and a part does not.
function gearTroubleName(one) {
  if (one.state) return t`포트 ${one.name}: ${fromServer(one.what)}`;
  const name = fromServer(one.name);
  return one.what ? `${name}: ${fromServer(one.what)}` : `${name}: ${partWord(one.level)}`;
}

// --- all devices ------------------------------------------------------------------------------------

function drawGear() {
  element("gearAll").hidden = !!gearOne;
  element("gearOne").hidden = !gearOne;
  if (gearOne) drawGearOne();
  else drawGearAll();
}

const gearCounts = (devices) => Object.keys(GEAR_KINDS).map((kind) => [GEAR_KINDS[kind][2], devices.filter((device) => gearKind(device) === kind).length]).filter(([, count]) => count).map(([name, count]) => t`${name} ${count}대`).join(", ");

function drawGearAll() {
  if (!gearData) {
    put("gearTop", partVerdict(partTrouble
      ? { level: "warn", title: t("장비의 상태를 불러오지 못했습니다"), after: `<button class="ghost-action" type="button" data-part-again>${t("다시 시도")}</button>` }
      : { level: "unknown", title: t("장비의 상태를 읽고 있습니다") }));
    ["gearTroubles", "gearCards"].forEach((id) => put(id, ""));
    return;
  }
  const { devices } = gearData;
  const at = (level) => devices.filter((device) => gearLevel(device) === level).length;
  const [bad, warn, unknown] = ["bad", "warn", "unknown"].map(at);
  const noted = devices.flatMap((device) => gearNoted(device).map((one) => `${device.label} ${fromServer(one.name)}`));
  const detail = [t`장비 ${devices.length}대를 지켜보고 있습니다. (${gearCounts(devices)})`, notedSays(noted.length, noted)].filter(Boolean).join(" ");
  const add = can("admin.manage") ? `<button class="ghost-action" type="button" data-go="care:links">${devices.length ? t("장비 더하기·바꾸기") : t("설정에서 더하기")}</button>` : "";
  put("gearTop", partVerdict(
    !devices.length ? { level: "note", title: t("아직 더한 장비가 없습니다"), detail: t("스위치, UPS, 랙 전원 장치의 관리 주소를 더하면 고장과 정전을 바로 알려 드립니다."), after: add }
      : bad ? { level: "bad", title: warn ? t`문제가 있는 장비 ${bad}대, 확인할 장비 ${warn}대` : t`문제가 있는 장비 ${bad}대`, detail, after: add }
        : warn ? { level: "warn", title: t`확인할 장비 ${warn}대`, detail, after: add }
          : unknown === devices.length ? { level: "unknown", title: t("장비의 상태를 읽고 있습니다"), detail, after: add }
            : { level: "ok", title: unknown ? (noted.length ? t("상태를 아는 장비 가운데 고장은 없습니다") : t("상태를 아는 장비는 모두 정상입니다")) : noted.length ? t("고장 난 장비가 없습니다") : t("모든 장비가 정상입니다"), detail, after: add }
  ));
  const rows = ["bad", "warn"].flatMap((level) => devices.flatMap((device) => gearTroubles(device).filter((one) => one.level === level).map((one) => ({ device, ...one }))));
  const shown = partOpened.has("gear") ? rows : rows.slice(0, 6);
  put("gearTroubles", shown.map(({ device, level, called, text }, index) => `
    <button class="part-trouble" id="gearTrouble-${index}" type="button" data-gear="${escapeHtml(device.name)}">
      ${partMark(level)}<strong>${escapeHtml(device.label)}</strong><b>${escapeHtml(called)}</b><small>${escapeHtml(text || gearKindName(device))}</small>
    </button>`).join("") + (rows.length > 6 ? `<button class="log-link" id="gearTroubleFold" type="button" data-part-fold="gear">${partOpened.has("gear") ? t("접기") : t`${rows.length - 6}개 더 보기`}</button>` : ""));
  put("gearCards", Object.keys(GEAR_KINDS).map((kind) => {
    const some = devices.filter((device) => gearKind(device) === kind);
    return some.length ? `<section class="gear-group ${kind}"><h2>${gearIcon({ kind })}${GEAR_KINDS[kind][2]}<small>${t`${some.length}대`}</small></h2><div>${some.map(gearCard).join("")}</div></section>` : "";
  }).join(""));
}

function gearCard(device) {
  const level = gearLevel(device);
  return `
    <article class="panel gear-card ${level}">
      <button class="gear-head" id="gearCard-${escapeHtml(device.name)}" type="button" data-gear="${escapeHtml(device.name)}">
        ${partMark(level)}<span><strong>${escapeHtml(device.label)}</strong><small>${escapeHtml(gearModel(device) || device.address)}</small></span><em>${escapeHtml(gearWord(device))}</em>
      </button>
      ${device.reach === "ok" ? gearFace(device, false) : `<p class="part-quiet">${escapeHtml(gearTroubles(device)[0]?.text || t("장비가 답하면 여기에 상태가 나옵니다."))}</p>`}
    </article>`;
}

// Whether there is more to know than that it answers.
const gearTells = (device) => device.parts.length + device.ports.length > 0 || ["source", "charge", "battery", "using", "watts", "load", "heat"].some((name) => (device[name] ?? null) !== null) || device.loads?.length > 0;

// One sentence for a device without anything to draw. Its own page has a list of what is wrong, and so has the page with all of them above the cards.
function gearPlain(device, whole) {
  const [wrong] = gearTroubles(device);
  // The racks bring only the parts that they draw, and say with "watched" whether there are more.
  const watched = device.watched ?? (device.parts?.length ?? device.parts) > 0;
  const text = wrong ? (whole ? "" : [wrong.called, wrong.text].filter(Boolean).join(" · ")) : watched ? t("고장 난 부품이 없습니다.") : t("이 장비는 응답하는지만 지켜봅니다.");
  return text && `<p class="part-quiet">${escapeHtml(text)}</p>`;
}

// What the front of the device shows, for a card and, with more in it, for its own page.
function gearFace(device, whole) {
  const parts = [];
  if (device.source || device.charge !== undefined || device.battery) parts.push(gearBattery(device));
  if (device.using) parts.push(gearSources(device));
  if (device.loads?.length || device.watts || device.load !== undefined) parts.push(gearLoads(device));
  if (device.ports.length) parts.push(gearFront(device, whole));
  if (!parts.length) parts.push(gearPlain(device, whole));
  return parts.join("");
}

// --- a switch ------------------------------------------------------------------------------------------

const PORT_WORDS = { up: t("연결됨"), down: t("연결 안 됨"), empty: t("비어 있음"), off: t("꺼 둠"), unknown: t("알 수 없음") };
const portTone = (port) => (["bad", "warn"].includes(port.level) ? port.level : port.state === "up" ? "up" : port.state === "off" ? "off" : port.state === "unknown" ? "unknown" : "free");
const peerOf = (port) => (typeof port.peer === "string" ? port.peer : port.peer?.name || "");
const portPeer = (port) => (peerOf(port) ? shownName(peerOf(port)) : port.peer?.count ? t`서버 ${port.peer.count}대` : "");
const portSpeed = (bits) => (bits ? (bits >= 1e9 ? `${Math.round(bits / 1e8) / 10}G` : `${Math.round(bits / 1e6)}M`) : "");

function portSays(port) {
  return [[t("포트"), port.name].filter(Boolean).join(" "), port.what ? fromServer(port.what) : PORT_WORDS[port.state], portSpeed(port.speed), portPeer(port)].filter(Boolean).join(" · ");
}

// Two rows of sockets as on the device itself: the first above the second. Those for the management stand by themselves.
function gearFront({ ports }, whole) {
  const [own, others] = [ports.filter((port) => port.management), ports.filter((port) => !port.management)];
  const socket = (port) => {
    const look = `gear-port ${portTone(port)}${port.type === "ethernet" ? "" : " wide"}`;
    return whole ? `<button class="${look}" type="button" data-gear-port="${escapeHtml(port.name)}" aria-pressed="${gearPort === port.name}" title="${escapeHtml(portSays(port))}"><em class="unseen">${escapeHtml(portSays(port))}</em></button>`
      : `<i class="${look}" title="${escapeHtml(portSays(port))}"></i>`;
  };
  const blocks = [];
  for (let index = 0; index < others.length; index += 12) blocks.push(others.slice(index, index + 12));
  const [up, cut] = [others.filter((port) => port.state === "up").length, ports.filter((port) => port.level === "bad").length];
  const said = [t`포트 ${others.length}개 중 ${up}개 연결됨`, cut ? t`${cut}개 끊김` : ""].filter(Boolean).join(" · ");
  return `
    <div class="gear-front" ${whole ? "" : `role="img" aria-label="${escapeHtml(said)}"`}>
      ${blocks.map((block) => `<div>${block.map(socket).join("")}</div>`).join("")}${own.length ? `<div class="own">${own.map(socket).join("")}</div>` : ""}
    </div>
    <p class="gear-says"><span>${escapeHtml(said)}</span>${whole ? `<span class="gear-legend">${[["up", t("연결됨")], ["free", t("비어 있음")], ["bad", t("끊김")], ["warn", t("확인 필요")], ["off", t("꺼 둠")]].map(([look, word]) => `<span><i class="gear-port ${look}"></i>${word}</span>`).join("")}</span>` : ""}</p>`;
}

// --- power ------------------------------------------------------------------------------------------------

const UPS_SOURCES = {
  mains: ["ok", t("전원 정상")], battery: ["bad", t("정전, 배터리로 동작 중")], bypass: ["warn", t("바이패스로 동작 중")], none: ["bad", t("출력이 꺼져 있음")], test: ["note", t("배터리 시험 중")]
};
const minutesText = (minutes) => (numberOf(minutes) === null ? "" : minutes < 1 ? t("1분 미만") : formatSpan(Math.round(minutes) * 60));

function gearBattery(device) {
  const charge = numberOf(device.charge);
  const [tone, word] = UPS_SOURCES[device.source] || ["unknown", t("전원 상태를 알 수 없음")];
  const low = charge !== null && charge <= 20;
  const facts = [
    [t("남은 시간"), minutesText(device.minutes)], [t("배터리 온도"), numberOf(device.heat) === null ? "" : `${Math.round(device.heat)}°C`], [t("배터리"), device.replace ? t("교체할 때가 됨") : device.battery === "fault" ? t("고장") : ""]
  ].filter(([, value]) => value);
  return `
    <div class="gear-battery ${tone}">
      <span class="cell ${low || device.source === "battery" ? "low" : ""}" role="img" aria-label="${escapeHtml(charge === null ? t("배터리 충전량을 알 수 없음") : t`배터리 ${Math.round(charge)}%`)}"><i style="width:${charge ?? 0}%"></i><b>${charge === null ? "–" : `${Math.round(charge)}%`}</b></span>
      <div><strong>${escapeHtml(word)}</strong><dl>${facts.map(([name, value]) => `<div><dt>${name}</dt><dd>${escapeHtml(value)}</dd></div>`).join("")}</dl></div>
    </div>`;
}

// Which of its two cords it takes the power from.
function gearSources(device) {
  const inputs = (Array.isArray(device.parts) ? device.parts : device.troubles || []).filter((one) => one.kind === "input");
  const wrong = (side) => inputs.some((one) => one.level === "bad" && one.name.endsWith(` ${side}`));
  return `<div class="gear-sources">${(["1", "2"].includes(device.using) ? ["1", "2"] : ["A", "B"]).map((side) => `<span class="${wrong(side) ? "bad" : device.using === side ? "using" : ""}"><b>${t`전원 ${side}`}</b><small>${wrong(side) ? t("끊김", "power") : device.using === side ? t("사용 중", "source") : t("대기")}</small></span>`).join("")}</div>`;
}

function gearLoads(device) {
  const watts = numberOf(device.watts);
  const bars = (device.loads || []).map((load) => {
    const part = load.limit ? Math.min((load.amps / load.limit) * 100, 100) : null;
    return `
      <div class="gear-load ${["bad", "warn"].includes(load.level) ? load.level : ""}"><span title="${escapeHtml(fromServer(load.name))}">${escapeHtml(fromServer(load.name))}</span>${part === null ? "<i></i>" : `<i><b style="width:${part.toFixed(1)}%"></b></i>`}<strong>${escapeHtml(`${load.amps.toLocaleString(LOCALE, { maximumFractionDigits: 1 })} A`)}${load.limit ? `<small> / ${load.limit} A</small>` : ""}</strong></div>`;
  });
  const share = !device.loads?.length && numberOf(device.load) !== null ? `
      <div class="gear-load ${device.load >= 100 ? "bad" : device.load >= 80 ? "warn" : ""}"><span>${t("부하")}</span><i><b style="width:${Math.min(device.load, 100).toFixed(1)}%"></b></i><strong>${Math.round(device.load)}%</strong></div>` : "";
  const outlets = device.outlets ? t`콘센트 ${device.outlets.on + device.outlets.off}개 중 ${device.outlets.on}개 켜짐` : "";
  return `<div class="gear-loads">${watts === null ? "" : `<p class="gear-watts"><strong>${escapeHtml(Charts.format(watts, "W"))}</strong><small>${t("지금 전력")}</small></p>`}<div>${bars.join("")}${share}${outlets ? `<small class="part-quiet">${outlets}</small>` : ""}</div></div>`;
}

// --- one device --------------------------------------------------------------------------------------------

function openGear(name) {
  [gearOne, gearPorts, gearPort] = [name ? { name, data: null } : null, "used", ""];
  hardTab = "gear";
  openHardware();
  window.scrollTo(0, 0);
}

function drawGearOne() {
  const { name, data } = gearOne;
  const known = data || gearData?.devices.find((one) => one.name === name);
  setText("#gearName", known?.label || name);
  setText("#gearModel", known ? [gearKindName(known), gearModel(known)].filter(Boolean).join(" · ") : "");
  element("gearBody").hidden = !data;
  if (!data) {
    put("gearOneTop", partVerdict(partTrouble
      ? { level: "warn", title: t("장비의 상태를 불러오지 못했습니다"), after: `<button class="ghost-action" type="button" data-part-again>${t("다시 시도")}</button>` }
      : { level: "unknown", title: t("장비의 상태를 읽고 있습니다") }));
    return;
  }
  const troubles = gearTroubles(data);
  const level = gearLevel(data);
  const buttons = can("racks.view") && data.kind !== "pdu" ? `<button class="ghost-action" type="button" data-part-rack="${escapeHtml(data.id)}">${t("랙에서 보기")}</button>` : "";
  const fine = data.reach === "ok" && !troubles.length;
  const meant = (one) => (one?.meant && can("admin.manage") ? `<button class="ghost-action" type="button" data-gear-meant="${escapeHtml(one.meant.kind)}" data-gear-part="${escapeHtml(one.meant.part)}" title="${t("일부러 그렇게 했다면 누르세요. 알림이 바로 끝나고, 지금 상태를 정상으로 봅니다.")}">${one.meant.word}</button>` : "");
  put("gearOneTop", partVerdict({
    level, title: troubles.length > 1 ? t`확인할 곳 ${troubles.length}군데` : troubles.length ? troubles[0].called : gearWord(data),
    detail: troubles.length === 1 ? troubles[0].text : fine ? notedSays(gearNoted(data).length, gearNoted(data).map((one) => fromServer(one.name))) || (gearTells(data) ? t("장비가 알려 준 값이 모두 정상입니다.") : t("장비가 제때 답하고 있습니다.")) : "", after: (troubles.length === 1 ? meant(troubles[0]) : "") + buttons
  }) + (troubles.length > 1 ? troubles.slice(0, 12).map((one) => careRow({ tone: one.level, title: one.called, detail: one.text, after: meant(one) })).join("") : ""));
  drawGearFacts(data);
  const face = data.reach === "ok" ? gearFace(data, true) : "";
  element("gearFace").hidden = !face;
  put("gearFace", face);
  drawGearPorts(data);
  drawGearParts(data);
  drawGearGraph(data);
}

function drawGearFacts(device) {
  const last = device.restarts?.[device.restarts.length - 1];
  const cut = device.cuts?.[device.cuts.length - 1]; // From when to when a UPS ran on its battery.
  put("gearFacts", [
    [t("모델"), gearModel(device)], [t("일련번호"), [device.serial, ...(device.serials || [])].filter(Boolean).join(", ")], [t("펌웨어"), device.firmware], [t("관리 주소"), device.address], [t("장비에 적힌 이름"), device.called !== device.name ? device.called : ""], [t("위치"), device.place],
    [t("켜진 지"), device.reach === "ok" && device.started ? roughSpan(Math.max(serverSeconds() - device.started, 60)) : ""], [t("마지막으로 다시 시작한 시각"), last ? formatWhen(last * 1000) : ""], [t("마지막 정전"), cut ? [formatWhen(cut[0] * 1000), cut[1] ? (cut[1] - cut[0] < 90 ? t`${Math.max(Math.round(cut[1] - cut[0]), 1)}초` : formatSpan(cut[1] - cut[0])) : ""].filter(Boolean).join(" · ") : ""], [t("확인한 시각"), device.looked ? formatWhen(device.looked * 1000) : ""]
  ].filter(([, value]) => value).map(([key, value]) => `<div><dt>${escapeHtml(key)}</dt><dd>${escapeHtml(value)}</dd></div>`).join(""));
}

const GEAR_PORTS = {
  used: [t("연결됨"), (port) => port.state === "up" || ["bad", "warn"].includes(port.level)], trouble: [t("문제만"), (port) => ["bad", "warn"].includes(port.level)],
  free: [t("비어 있음"), (port) => portTone(port) === "free" || port.state === "off"], all: [t("전체"), () => true]
};

function drawGearPorts(device) {
  element("gearPortsPanel").hidden = !device.ports.length;
  if (!device.ports.length) return;
  const chosen = gearPort && device.ports.find((port) => port.name === gearPort);
  put("gearPortChoices", Object.entries(GEAR_PORTS).map(([way, [name, wanted]]) => {
    const count = device.ports.filter(wanted).length;
    return `<button class="log-chip" id="gearPorts-${way}" type="button" data-gear-ports="${way}" aria-pressed="${!chosen && gearPorts === way}" ${count || gearPorts === way ? "" : "disabled"}>${name}<small>${count}</small></button>`;
  }).join(""));
  const tone = (port) => ["bad", "warn", "up", "free", "off", "unknown"].indexOf(portTone(port));
  const rows = chosen ? [chosen] : device.ports.filter(GEAR_PORTS[gearPorts][1]).sort((a, b) => Math.min(tone(a), 2) - Math.min(tone(b), 2));
  const flow = (port, value) => (numberOf(value) === null ? "" : `${Charts.format(value, "B/s")}${port.speed ? `<small> (${Charts.share((value * 800) / port.speed)})</small>` : ""}`);
  const columns = [
    [t("상태"), (port) => escapeHtml(port.what ? fromServer(port.what) : PORT_WORDS[port.state])], [t("속도"), (port) => portSpeed(port.speed)], [t("연결된 장비"), (port) => escapeHtml([portPeer(port), port.peer?.port].filter(Boolean).join(" · "))],
    [t("받는 양"), (port) => flow(port, port.in)], [t("보내는 양"), (port) => flow(port, port.out)], [t("오류 (15분)"), (port) => (port.errors ? Charts.format(port.errors, "count") : "")], [t("메모"), (port) => escapeHtml(port.note)],
    [t("바뀐 시각"), (port) => (port.cut || port.since ? formatWhen((port.cut || port.since) * 1000) : "")]
  ].map(([name, say]) => [name, rows.map((port) => say(port) || "")]).filter(([, texts]) => texts.some(Boolean));
  put("gearPortRows", `
    <table class="gear-ports"><thead><tr><th scope="col">${t("포트")}</th>${columns.map(([name]) => `<th scope="col">${name}</th>`).join("")}</tr></thead>
    <tbody>${rows.map((port, index) => `<tr class="${["bad", "warn"].includes(port.level) ? port.level : ""}"><td><i class="gear-port ${portTone(port)}"></i>${escapeHtml(port.name)}${port.management ? `<small> ${t("관리용")}</small>` : ""}</td>${columns.map(([name, texts]) => `<td data-name="${name}">${texts[index]}</td>`).join("")}</tr>`).join("") || `<tr><td class="table-empty" colspan="${columns.length + 1}">${t("해당하는 포트가 없습니다.")}</td></tr>`}</tbody></table>`);
}

const GEAR_PARTS = {
  output: t("전원 공급"), battery: t("배터리"), load: t("부하"), input: t("입력 전원"), supply: t("전원 장치"), fan: t("팬"), temperature: t("온도"), humidity: t("습도"), power: t("전력"), charger: t("배터리 충전기"), bypass: t("바이패스"), fuse: t("퓨즈"),
  breaker: t("차단기"), test: t("자가 진단"), sensor: t("센서"), other: t("그 밖")
};
const GEAR_UNITS = { celsius: "°C", rpm: "rpm", watts: "W", percent: "%", amps: "A" };
const gearValue = (one) => (numberOf(one.value) === null ? "" : inUnit(one.value, GEAR_UNITS[one.unit] || "", one.unit === "amps" || one.unit === "celsius" ? 1 : 0));

function drawGearParts(device) {
  const parts = device.reach === "ok" || device.parts.length ? device.parts : [];
  element("gearPartsPanel").hidden = !parts.length;
  const groups = Object.keys(GEAR_PARTS).map((kind) => [GEAR_PARTS[kind], parts.filter((one) => (GEAR_PARTS[one.kind] ? one.kind : "other") === kind)]).filter(([, several]) => several.length);
  // A UPS has one of each. A headline above every single one of them would only say its name again.
  const single = groups.filter(([, several]) => several.length === 1);
  const lists = single.length < 3 ? groups : [[t("상태"), single.flatMap(([, several]) => several)], ...groups.filter((group) => !single.includes(group))];
  put("gearParts", lists.map(([name, several]) => `<section class="part-list"><h3>${name}</h3><ul class="gear-parts">${several.map((one) => `
      <li class="${partLevel(one.level)}">${partMark(one.level)}<span><strong>${escapeHtml(fromServer(one.name))}</strong>${one.what || one.why ? `<small>${escapeHtml([fromServer(one.what), fromServer(one.why)].filter(Boolean).join(" · "))}</small>` : ""}</span><b>${escapeHtml(gearValue(one) || (one.level === "ok" || one.what ? "" : partWord(one.level)))}</b></li>`).join("")}</ul></section>`).join(""));
}

// --- how it was: the last day ----------------------------------------------------------------------------------

const GEAR_LINES = {
  watts: [t("전력"), "W", TONE.power], load: [t("부하"), "%", TONE.gpu], charge: [t("배터리"), "%", TONE.idle], amps: [t("전류"), "A", TONE.disk], in: [t("받는 양"), "B/s", TONE.receive], out: [t("보내는 양"), "B/s", TONE.send]
};
const GEAR_GRAPHS = [["watts"], ["load", "charge"], ["amps"], ["in", "out"]];

function drawGearGraph(device) {
  const { history } = device;
  const groups = history ? GEAR_GRAPHS.map((names) => names.filter((name) => history.series[name])).filter((names) => names.length) : [];
  element("gearGraphPanel").hidden = !groups.length;
  const host = element("gearGraphs");
  const wanted = [device.name, ...groups.map((names) => names.join(" "))].join("|");
  if (host.dataset.lines !== wanted) {
    host.dataset.lines = wanted;
    host.replaceChildren(...groups.map((names) => Object.assign(document.createElement("div"), { id: `gearGraph-${names[0]}`, className: "chart" })));
  }
  groups.forEach((names) => {
    const [label, unit] = GEAR_LINES[names[0]];
    drawLines(`#gearGraph-${names[0]}`, { unit, min: 0, label, ...(unit === "%" ? { max: 100 } : {}) }, names.map((name) => ({ key: name, name: GEAR_LINES[name][0], color: GEAR_LINES[name][2] })), undefined, history);
  });
}

// --- clicks ----------------------------------------------------------------------------------------------------

document.querySelector('[data-hard-panel="gear"]').addEventListener("click", ({ target }) => {
  const button = target.closest("button");
  const card = !button && target.closest(".gear-card")?.querySelector("[data-gear]");
  if (card && getSelection().isCollapsed) return openGear(card.dataset.gear);
  if (!button) return undefined;
  const { gear: name, gearPorts: way, gearPort: port, gearMeant: kind, gearPart: part } = button.dataset;
  if (name) return openGear(name);
  if (kind) return gearIsMeant(button, kind, part);
  if (way) [gearPorts, gearPort] = [way, ""];
  if (port) gearPort = gearPort === port ? "" : port;
  if (way || port) drawGear();
  return undefined;
});
element("gearBack").addEventListener("click", () => openGear(null));

async function gearIsMeant(button, kind, part) {
  const { name } = gearOne;
  button.disabled = true;
  try {
    const data = await apiPost("/api/gear/accept", { name, kind, part });
    if (gearOne?.name === name) gearOne.data = data;
    drawGear();
  } catch (error) {
    alert(t`바꾸지 못했습니다: ${error.message}`);
    button.disabled = false;
  }
}

function resetGear() {
  [latestGear, gearData, gearOne, gearPorts, gearPort] = [{}, null, null, "used", ""];
  ["gearTop", "gearTroubles", "gearCards", "gearOneTop", "gearFacts", "gearFace", "gearPortChoices", "gearPortRows", "gearParts", "gearLink", "gearFound"].forEach((id) => put(id, ""));
  setText("#gearResult", "");
  element("gearForm").reset();
  gearSearch = null;
  gearEdited = "";
}

// --- the card in the settings: which devices are watched, and adding more of them -----------------------------------

let gearSearch = null; // What the last search found, and the account it was made with.
let gearEdited = ""; // The name of the device that somebody changes.

const typedGear = () => careData.links?.gear || [];

function gearLink() {
  const devices = typedGear();
  const state = { title: t("스위치와 전원 장치") };
  if (!devices.length) return { ...state, tone: "todo", detail: t("스위치, UPS, 랙 전원 장치를 더하면 고장과 정전을 바로 알려 드립니다. 장비의 SNMP만 켜져 있으면 됩니다.") };
  const [silent, refused] = ["silent", "refused"].map((reach) => devices.filter((device) => device.reach === reach).map((device) => shownName(`gear:${device.name}`)));
  if (refused.length) return { ...state, tone: "warn", detail: t`계정을 거절하는 장비가 있습니다: ${manyNames(refused)}` };
  if (silent.length) return { ...state, tone: "warn", detail: t`답하지 않는 장비가 있습니다: ${manyNames(silent)}` };
  return { ...state, tone: "ok", detail: t`장비 ${devices.length}대의 상태를 받고 있습니다. (${gearCounts(devices.map((device) => ({ kind: device.kind || "other" })))})` };
}

function drawGearLink() {
  const row = (device) => {
    const [level, word] = GEAR_REACH[device.reach] || ["ok", ""];
    const buttons = can("admin.manage") ? `<span class="gear-buttons"><button class="ghost-action" type="button" data-gear-edit="${escapeHtml(device.name)}">${t("바꾸기")}</button><button class="ghost-action" type="button" data-gear-out="${escapeHtml(device.name)}">${t("빼기")}</button></span>` : "";
    return careRow({ tone: level === "unknown" ? "off" : level, title: device.name, detail: [word, device.reach === "refused" ? t("'바꾸기'를 눌러 계정을 다시 적으세요.") : "", device.kind && device.kind !== "other" ? gearKindName(device) : "", gearModel(device), device.address].filter(Boolean).join(" · "), after: buttons });
  };
  const devices = typedGear();
  const wrong = devices.filter((device) => GEAR_REACH[device.reach] && device.reach !== "new");
  const fine = devices.filter((device) => !wrong.includes(device));
  put("gearLink", careRow(gearLink()) + wrong.map(row).join("") + (fine.length > 6 ? `<details class="advanced-fields"><summary>${t`장비 ${fine.length}대 보기`}</summary>${fine.map(row).join("")}</details>` : fine.map(row).join("")));
}

const gearSay = (text, tone = "") => Object.assign(element("gearResult"), { textContent: text, className: `care-hint ${tone}` });
const isGearRange = () => /[/,\s~–]|^[\d.]+-[\d.]+$/.test(element("gearAddress").value.trim()); // "pdu-12-1" is a name.
const gearAccount = () => ({ community: element("gearCommunity").value.trim(), username: element("gearUser").value.trim(), password: element("gearPassword").value, secret: element("gearSecret").value });

// The button says what it will do.
function showGearForm() {
  const chosen = gearSearch?.found.filter((one) => one.chosen).length || 0;
  const range = !gearEdited && isGearRange();
  element("gearSubmit").textContent = gearEdited ? t("저장", "action") : gearSearch ? t`고른 장비 ${chosen}대 더하기` : range ? t("장비 찾기") : t("연결해서 더하기");
  element("gearSubmit").disabled = !!gearSearch && !chosen;
  element("gearCancel").hidden = !gearEdited && !gearSearch;
  element("gearNameField").hidden = range || !!gearSearch;
  element("gearEdits").hidden = !gearEdited;
}

function drawGearFound() {
  const { found, asked } = gearSearch || { found: [] };
  put("gearFound", !gearSearch ? "" : `<div class="gear-found">${found.map((one, index) => (one.why || one.known
    ? careRow({ tone: one.known ? "ok" : "warn", title: one.known || one.address, detail: one.known ? [t("이미 있습니다."), one.address].join(" ") : [one.name === one.address ? "" : one.address, fromServer(one.why)].filter(Boolean).join(" · ") })
    : `<label class="care-row"><input type="checkbox" id="gearPick-${index}" data-gear-pick="${index}" ${one.chosen ? "checked" : ""} /><div><strong>${escapeHtml(one.called || one.model || one.address)}</strong><small>${escapeHtml([gearKindName(one), gearModel(one), one.address].filter(Boolean).join(" · "))}</small></div></label>`)).join("")}</div>`);
  if (gearSearch && !found.length) gearSay(t`주소 ${asked}개에서 답하는 장비를 찾지 못했습니다. 커뮤니티 이름이 맞는지, 장비에서 SNMP를 켜고 이 서버의 접속을 허용했는지 확인하세요.`, "bad");
}

function clearGearForm() {
  [gearSearch, gearEdited] = [null, ""];
  element("gearForm").reset();
  drawGearFound();
  showGearForm();
}

function editGear(name) {
  const device = typedGear().find((one) => one.name === name);
  if (!device) return;
  clearGearForm();
  gearEdited = name;
  gearSay("");
  [element("gearAddress").value, element("gearNameInput").value, element("gearUser").value] = [device.address, device.name, ""];
  setText("#gearEdits", t`${name}의 이름, 주소, 계정을 바꿉니다. 계정을 비워 두면 지금 쓰는 것을 그대로 씁니다. 주소를 바꿀 때는 계정도 다시 적으세요.`);
  element("gearMore").open = true;
  if (device.username) element("gearUsers").open = true;
  showGearForm();
  element("gearForm").scrollIntoView({ block: "center" });
  (device.reach === "refused" ? element(device.username ? "gearUser" : "gearCommunity") : element("gearNameInput")).focus({ preventScroll: true });
}

function takeGear(answer) {
  careTurn += 1; // An answer that is on its way was asked before this change.
  careData.links.gear = answer.gear;
  drawCare();
}

async function addGear() {
  const address = element("gearAddress").value.trim();
  const account = gearAccount();
  const typed = Object.values(account).some(Boolean);
  if (!address) return gearSay(t("관리 주소를 적으세요."), "bad");
  if (!gearEdited && !account.community && !account.username) return gearSay(t("커뮤니티 이름이나 사용자 이름을 적으세요. 장비의 SNMP 설정에 있습니다."), "bad");
  const same = typedGear().some((one) => one.name === gearEdited && one.address === address);
  if (gearEdited && !typed && !same) return gearSay(t("주소를 바꿀 때는 계정을 다시 적으세요. 저장된 계정은 다른 주소로 보내지 않습니다."), "bad");
  gearSay(gearEdited && !typed ? t("저장하고 있습니다.") : t("장비에 연결하고 있습니다. 보통 10초쯤, 포트가 많은 스위치는 1분 넘게 걸립니다."));
  const answer = await apiPost("/api/gear", { was: gearEdited, name: element("gearNameInput").value.trim(), address, ...account });
  const { added, plain } = answer;
  const changed = gearEdited;
  clearGearForm();
  takeGear(answer);
  gearSay([
    changed ? t`바꿨습니다: ${added.name}.` : t`더했습니다: ${added.name} (${[gearKindName(added), gearModel(added)].filter(Boolean).join(", ")}).`, plain ? t("암호화하지 않고 읽습니다. 암호화 비밀번호가 틀렸거나 장비의 암호화 방식이 오래된 것(DES)입니다. 비밀번호를 확인하고, 장비에서는 AES를 고르세요.") : "", changed ? "" : t("하드웨어 화면의 '스위치·전원'에서 볼 수 있습니다.")
  ].filter(Boolean).join(" "), plain ? "warn" : "ok");
  return undefined;
}

async function searchGear() {
  const account = gearAccount();
  if (!account.community && !account.username) return gearSay(t("커뮤니티 이름이나 사용자 이름을 적으세요. 장비의 SNMP 설정에 있습니다."), "bad");
  gearSay(t("장비를 찾고 있습니다. 1분쯤 걸릴 수 있습니다."));
  const { asked, found } = await apiPost("/api/gear/search", { addresses: element("gearAddress").value.trim(), ...account });
  const fresh = found.filter((one) => !one.known && !one.why).length;
  const later = (one) => (one.why ? 1 : one.known ? 2 : 0); // First those that somebody can choose.
  gearSearch = { asked, account, found: found.map((one) => ({ ...one, chosen: !later(one) })).sort((one, other) => later(one) - later(other)) };
  gearSay(found.length ? (fresh ? t`장비 ${found.length}대를 찾았습니다. 더할 장비를 고르세요.` : t`장비 ${found.length}대를 찾았지만 새로 더할 장비는 없습니다.`) : "", found.length ? "ok" : "");
  drawGearFound();
  return undefined;
}

// Four at a time: every one is asked for all of its parts first.
async function addFoundGear() {
  const { account, found } = gearSearch;
  const [waiting, failed, open] = [found.filter((one) => one.chosen), [], []];
  const count = waiting.length;
  let [done, last] = [0, null];
  const work = async () => {
    for (let one = waiting.shift(); one; one = waiting.shift()) {
      try {
        last = await apiPost("/api/gear", { address: one.address, ...account });
        [one.known, one.chosen] = [last.added.name, false];
        if (last.plain) open.push(last.added.name);
      } catch (error) {
        failed.push(one.address);
        [one.why, one.chosen] = [error.message, false];
      }
      done += 1;
      gearSay(t`${count}대 중 ${done}대를 처리했습니다.`);
    }
  };
  await Promise.all([work(), work(), work(), work()]);
  if (failed.length) drawGearFound();
  else clearGearForm();
  if (last) {
    careTurn += 1; // An answer that is on its way was asked before this change.
    careData.links = { ...careData.links, ...(await apiGet("/api/discovery")) };
    drawCare();
  }
  gearSay([done > failed.length ? t`장비 ${done - failed.length}대를 더했습니다. 하드웨어 화면의 '스위치·전원'에서 볼 수 있습니다.` : "", failed.length ? t`더하지 못한 장비 ${failed.length}대는 위에 이유가 있습니다.` : "", open.length ? t`암호화하지 않고 읽는 장비: ${open.join(", ")}. 암호화 비밀번호를 확인하세요.` : ""].filter(Boolean).join(" "), failed.length || open.length ? "warn" : "ok");
}

element("gearForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = element("gearSubmit");
  if (button.disabled) return;
  button.disabled = true;
  try {
    await (gearEdited ? addGear() : gearSearch ? addFoundGear() : isGearRange() ? searchGear() : addGear());
  } catch (error) {
    gearSay(error.message, "bad");
  }
  showGearForm();
  if (inGear()) loadParts();
});
element("gearForm").addEventListener("input", ({ target }) => {
  if (target.dataset.gearPick) gearSearch.found[Number(target.dataset.gearPick)].chosen = target.checked;
  else if (gearSearch) { // What was found belongs to what was typed before.
    gearSearch = null;
    gearSay("");
    drawGearFound();
  }
  showGearForm();
});
element("gearCancel").addEventListener("click", () => {
  clearGearForm();
  gearSay("");
});
element("gearLink").addEventListener("click", async ({ target }) => {
  const { gearEdit: edited, gearOut: name } = target.dataset;
  if (edited) return editGear(edited);
  if (!name || !window.confirm(t`이 장비를 목록에서 뺄까요? ${name}. 더는 지켜보지 않고, 알림도 오지 않습니다.`)) return undefined;
  target.disabled = true;
  try {
    const answer = await apiPost("/api/gear/remove", { name });
    if (gearEdited === name) clearGearForm();
    takeGear(answer);
  } catch (error) {
    alert(t`빼지 못했습니다: ${error.message}`);
    target.disabled = false;
  }
  return undefined;
});
