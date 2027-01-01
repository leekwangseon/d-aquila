// The page around the 3D racks: it loads what /api/hardware knows, shows the chosen server, and lets an
// administrator move servers and name them. hardware3d.js draws. Loaded before app.js, like jobs.js.

const EMPTY_RACK = "#41527a";
const RACK_HELP = t("서버를 끌어 옮기세요. 더블클릭하면 이름을 바꿀 수 있습니다.");

let rackData = null; // the last answer of the server
let rackDraft = null; // what the edit mode changed: { version, before, racks, places, labels, past, racksChanged, clashes }
let rackPicked = null; // name of the chosen server
let rackChosen = null; // id of the chosen rack
let rackBay = null; // the chosen disk of the chosen server: { box, slot }
let rackSaving = false;

const inRacks = () => document.querySelector('[data-view-panel="hardware"]').classList.contains("active");

// The 3D picture takes a second place on the graphics card and has much to prepare, so it comes when somebody opens the racks for the first time.
let rackScene = null;

function bringRackScene() {
  rackScene ||= import("./hardware3d.js").catch(() => { rackScene = null; }); // The line was cut. The next opening asks again.
}

// --- data ------------------------------------------------------------------------

let rackTurn = 0; // goes up when this page saves: an answer from before that is old

async function loadRacks() {
  if (!can("racks.view")) return;
  const turn = rackTurn;
  try {
    const data = await apiGet("/api/hardware", 30000);
    if (!rackSaving && turn === rackTurn) rackData = data;
  } catch (error) {
    if (!rackData) setText("#rackSummary", t`서버 정보를 불러오지 못했습니다: ${error.message}`);
    return;
  }
  if (rackDraft) adoptNewServers();
  drawRacks();
}

const spotOf = ({ rack, start_u, units, pinned }) => ({ rack, start_u, units, pinned: !!pinned });

const shownRacks = () => (rackDraft ? rackDraft.racks : rackData?.racks || []);

function shownServers() {
  if (!rackDraft) return rackData?.servers || [];
  return rackData.servers.map((server) => {
    const place = rackDraft.places.get(server.name);
    const units_from = place.units === server.auto.units ? server.auto.units_from : "saved";
    return { ...server, ...place, units_from, label: rackDraft.labels[server.name] || plainName(server) };
  });
}

// A server that appeared while somebody is editing takes the first free place.
function adoptNewServers() {
  rackData.servers.filter((server) => !rackDraft.places.has(server.name)).forEach((server) => {
    let place = spotOf(server);
    rackDraft.before.servers.push({ name: server.name, ...place });
    if (!rackDraft.racks.some((rack) => rack.id === place.rack) || whoIsAt(place.rack, place.start_u, place.units, []).length) {
      place = rackDraft.racks.map((rack) => ({ ...place, rack: rack.id, start_u: freeUnit(rack, place.units) })).find((spot) => spot.start_u);
      if (!place) {
        const rack = newRack();
        rackDraft.racks.push(rack);
        rackDraft.racksChanged = true;
        place = { ...spotOf(server), rack: rack.id, start_u: 1 };
      }
    }
    rackDraft.places.set(server.name, place);
  });
}

const rackNamed = (id) => shownRacks().find((rack) => rack.id === id);
// D-aquila names racks "랙 1" by itself, or "랙 A01" after its servers. Those follow the language.
const rackTitle = (rack) => (rack?.name || "").replace(/^랙 (\S+(?: \(\d+\))?)$/, (_, name) => t`랙 ${name}`);
const labelOf = (name) => rackDraft?.labels[name] || rackData?.servers.find((server) => server.name === name)?.label || name;
// What something is called as long as nobody gave it a name. A box with disks is known by a long number, which says nothing.
const plainName = (server) => server.called || server.name;
const plainNameOf = (name) => plainName(rackData?.servers.find((server) => server.name === name) || { name });

function whoIsAt(rack, start, units, except) {
  const here = new Set(rackData.servers.map((server) => server.name));
  return [...rackDraft.places].filter(([name, place]) => here.has(name) && !except.includes(name) && place.rack === rack && place.start_u < start + units && start < place.start_u + place.units).map(([name]) => name);
}

function freeUnit(rack, units, except = []) {
  for (let start = 1; start + units - 1 <= rack.units; start += 1) if (!whoIsAt(rack.id, start, units, except).length) return start;
  return 0;
}

const unitsText = (start, units) => (units > 1 ? `${start}~${start + units - 1}U` : `${start}U`);

// --- disks --------------------------------------------------------------------------
// The bays in the front of a server belong to it. A shelf or an array stands in the racks like a server of its own.

const isBox = (server) => server.kind === "box";
// A switch, a UPS or another device that is asked over the network. gear.js has the words and the flat pictures for them.
const isGear = (server) => server.kind === "gear";
const PORT_LETTERS = { u: ["up", "ok"], f: ["down", "free"], o: ["off", "off"], b: ["down", "bad"], w: ["up", "warn"], c: ["down", "warn"], "?": ["unknown", "unknown"] };
const gearOf = ({ gear }) => ({
  ...gear, parts: Object.entries(gear.inputs).map(([name, level]) => ({ kind: "input", name, level })),
  ports: [...gear.ports].map((letter) => ({ state: PORT_LETTERS[letter][0], level: PORT_LETTERS[letter][1], type: gear.wide ? "fibre" : "ethernet" }))
});
const baysOf = (server) => (server.boxes || []).flatMap((box) => box.slots);

// What somebody has to know about the disks, in a few words.
function diskWord(server) {
  const [failed, warn, rebuild] = ["failed", "warn", "rebuild"].map((state) => baysOf(server).filter((bay) => bay.state === state).length);
  if (failed) return [t`고장 난 디스크 ${failed}개`, TONE.failed];
  if (warn) return [t`확인할 디스크 ${warn}개`, TONE.warn];
  return rebuild ? [t`복구 중인 디스크 ${rebuild}개`, TONE.busy] : null;
}

// All bays that are seen from the front. Where a server has several groups of them, these lie one below the other.
function frontOf(server) {
  if (isGear(server)) return gearLights(gearOf(server));
  const boxes = server.boxes || [];
  if (!boxes.length) return null;
  const part = 1 / boxes.length;
  const tall = boxes.length > 1 ? part * 0.92 : 1;
  return {
    places: boxes.flatMap(({ shape, slots }, index) => bayPlaces(shape, slots.length).map(([left, top, wide, high]) => [left, index * part + top * tall, wide, high * tall])),
    states: boxes.flatMap(({ slots }) => slots.map(({ state }) => state)),
    upright: boxes[0].shape.upright, whole: isBox(server)
  };
}

// The sockets of a switch lie in its front as on the device itself: the first above the second. A UPS shows how full its battery is, and a
// transfer switch which of its two cords it uses.
function gearLights({ ports, charge, source, using, parts }) {
  const cells = (states, rows, more) => {
    const columns = Math.ceil(states.length / rows);
    return { states, upright: false, whole: false, places: states.map((_, index) => [Math.floor(index / rows) / columns, (index % rows) / rows, 0.88 / columns, rows > 1 ? 0.84 / rows : 1]), ...more };
  };
  if (ports.length) return cells(ports.map((port) => ({ up: "link", free: "socket", off: "socket", bad: "failed", warn: "warn" })[portTone(port)] || "unknown"), ports.length <= 4 ? 1 : ports.length <= 72 ? 2 : Math.ceil(ports.length / 36), { whole: true });
  if (typeof charge === "number") return cells(Array.from({ length: 10 }, (_, index) => (index >= Math.max(Math.round(charge / 10), 1) ? "socket" : source === "battery" || charge <= 20 ? "warn" : "lit")), 1);
  if (using) return cells((["1", "2"].includes(using) ? ["1", "2"] : ["A", "B"]).map((side) => (parts.some((one) => one.level === "bad" && one.name.endsWith(` ${side}`)) ? "failed" : using === side ? "lit" : "socket")), 1);
  return null;
}

// --- picture ------------------------------------------------------------------------

const knownShare = (value) => (typeof value === "number" && Number.isFinite(value) ? value / 100 : null);

function cpuShare(server) {
  return knownShare(server.cpu_usage_percent) ?? (server.cpu_total ? server.cpu_alloc / server.cpu_total : null);
}

function serverHeat(server) {
  const hottest = Math.max(...server.gpus.map((gpu) => gpu.temp ?? 0), 0);
  return hottest ? (hottest - 30) / 60 : (cpuShare(server) ?? 0) * 0.55;
}

function gpuShares(server) {
  const measured = new Map(server.gpus.map((gpu) => [Number(gpu.index), knownShare(gpu.usage)]));
  return Array.from({ length: server.gpu_total }, (_, index) => measured.get(index) ?? (!measured.size && index < server.gpu_alloc ? -2 : -1));
}

const modelText = (server) => {
  // Many model names repeat the maker.
  const maker = server.vendor.replace(/,? (inc|corp|corporation|co|ltd|computer|electronics)\b\.?,?/gi, "").trim();
  return !server.model ? "" : server.model.toLowerCase().startsWith(maker.toLowerCase()) ? server.model : `${maker} ${server.model}`;
};

const wattsText = (server) => (server.watts ? `${Charts.format(server.watts, "W")}${server.watts_from === "gpu" ? t(" (GPU만)") : ""}` : "");

// The words for its state, and the colour of its lights. One state that nobody knows must not empty all the racks.
function rackState(server) {
  const [state, color] = SERVER_STATES[server.condition] || SERVER_STATES.unknown;
  if (isGear(server)) return [gearWord(server.gear), { bad: TONE.down, warn: TONE.warn }[gearLevel(server.gear)] || color];
  if (isBox(server)) return diskWord(server) || (server.condition === "unknown" ? [state, color] : [t("디스크 모두 정상"), TONE.idle]);
  return [server.kind === "storage" ? stateText(server) : state, color];
}

// What the front of a device shows, in words.
function gearFacts(server) {
  const { gear } = server;
  const up = [...gear.ports].filter((letter) => "uw".includes(letter)).length;
  return [
    ...(gear.troubles || []).slice(0, 3).map((one) => ({ name: t("문제"), value: gearTroubleName(one), color: one.level === "bad" ? TONE.down : TONE.warn })),
    ...(gear.source ? [{ name: t("전원"), value: UPS_SOURCES[gear.source]?.[1] || "" }] : []),
    ...(typeof gear.charge === "number" ? [{ name: t("배터리"), value: [`${Math.round(gear.charge)}%`, minutesText(gear.minutes)].filter(Boolean).join(" · ") }] : []),
    ...(gear.using ? [{ name: t("사용 중인 전원"), value: t`전원 ${gear.using}` }] : []),
    ...(typeof gear.load === "number" ? [{ name: t("부하"), value: `${Math.round(gear.load)}%` }] : []),
    ...(gear.watts ? [{ name: t("전력"), value: Charts.format(gear.watts, "W"), color: TONE.power }] : []),
    ...(gear.ports ? [{ name: t("포트"), value: t`${gear.ports.length}개 중 ${up}개 연결됨` }] : [])
  ].filter(({ value }) => value);
}

function rackTip(server) {
  const [state, color] = rackState(server);
  if (isGear(server)) {
    return [
      { name: t("상태"), value: state, color }, ...gearFacts(server), ...(server.label !== plainName(server) ? [{ name: t("실제 이름"), value: plainName(server) }] : []), ...(server.model ? [{ name: t("모델"), value: modelText(server) }] : []),
      { name: t("위치"), value: `${rackTitle(rackNamed(server.rack))} ${unitsText(server.start_u, server.units)}` }
    ];
  }
  const cpu = cpuShare(server);
  const full = fullestDisk(server);
  const disks = isBox(server) ? null : diskWord(server);
  const broken = baysOf(server).filter((bay) => bay.state === "failed").map(({ slot }) => slot);
  return [
    { name: t("상태"), value: state, color },
    ...(disks ? [{ name: t("디스크"), value: disks[0], color: disks[1] }] : []),
    ...(broken.length ? [{ name: t("디스크가 고장 난 슬롯"), value: broken.length > 8 ? `${broken.slice(0, 8).join(", ")} …` : broken.join(", ") }] : []),
    ...(isBox(server) && server.host ? [{ name: t("연결된 서버"), value: labelOf(server.host) }] : []),
    ...(server.storage ? [{ name: t("저장소에서 맡은 일"), value: rolesOf(server) }] : []),
    ...(server.disks_hidden.length ? [{ name: t("RAID 컨트롤러 뒤의 디스크"), value: t("볼 수 없음") }] : []),
    ...(full >= 0 ? [{ name: t("가장 많이 찬 디스크"), value: Charts.format(full, "%"), color: TONE.disk }] : []),
    ...(server.label !== plainName(server) ? [{ name: t("실제 이름"), value: plainName(server) }] : []),
    ...(server.model ? [{ name: t("모델"), value: modelText(server) }] : []),
    ...(cpu === null ? [] : [{ name: knownShare(server.cpu_usage_percent) === null ? t("CPU 할당") : t("CPU 사용률"), value: Charts.format(cpu * 100, "%"), color: TONE.cpu }]),
    ...(knownShare(server.memory_usage_percent) === null ? [] : [{ name: t("메모리 사용률"), value: Charts.format(server.memory_usage_percent, "%"), color: TONE.memory }]),
    ...(server.gpu_total ? [{ name: t("GPU 할당"), value: t`${server.gpu_alloc} / ${server.gpu_total}장`, color: TONE.gpu }] : []),
    ...(server.watts ? [{ name: t("전력"), value: wattsText(server), color: TONE.power }] : []),
    { name: t("위치"), value: `${rackTitle(rackNamed(server.rack))} ${unitsText(server.start_u, server.units)}` }
  ];
}

function drawRacks() {
  if (!rackData) return;
  const servers = shownServers();
  const inside = new Map(shownRacks().map((rack) => [rack.id, servers.filter((server) => server.rack === rack.id)]));
  const mean = (values) => (values.length ? values.reduce((sum, value) => sum + value, 0) / values.length : 0);
  const racks = shownRacks().map((rack) => {
    const own = inside.get(rack.id);
    const worst = ["down", "warn", "busy", "idle", "linked", "watched", "unknown"].find((state) => own.some((server) => server.condition === state));
    const watts = own.reduce((sum, server) => sum + (server.watts || 0), 0);
    // Where some have no meter, or only their GPUs have one, the rack takes more than this sum. Its strip then only shows that it is close to the limit already.
    const whole = own.every((server) => isGear(server) || (server.watts && server.watts_from === "server"));
    return {
      ...rack, watts, whole, broken: own.flatMap(baysOf).filter((bay) => bay.state === "failed").length, used: own.reduce((sum, server) => sum + server.units, 0), color: worst ? atNight(SERVER_STATES[worst][1]) : EMPTY_RACK,
      load: mean(own.map((server) => Math.max(cpuShare(server) ?? 0, mean(gpuShares(server).map((value) => Math.max(value, 0)))))),
      heat: Math.max(...own.map(serverHeat), 0), power: rack.watts_max && watts > (whole ? 0 : 0.8 * rack.watts_max) ? watts / rack.watts_max : null
    };
  });
  if (rackPicked && !servers.some((server) => server.name === rackPicked)) [rackPicked, rackBay] = [null, null];
  if (!racks.some((rack) => rack.id === rackChosen)) rackChosen = null;
  drawRackSigns(racks);
  drawRackPanel(servers, racks);
  window.RackScene?.update({
    editing: !!rackDraft && !rackSaving, picked: rackPicked, rack: rackChosen, racks,
    servers: servers.map((server) => nightly({
      name: server.name, label: server.label, rack: server.rack, start_u: server.start_u, units: server.units, pinned: server.pinned,
      // Only the disk itself turns red, not the box around it.
      color: (isBox(server) ? SERVER_STATES[server.condition] : rackState(server))[1], off: server.condition === "down", alarm: ["warn", "down"].includes(server.condition),
      cpu: cpuShare(server), memory: knownShare(server.memory_usage_percent), heat: serverHeat(server), gpus: gpuShares(server), disks: server.disks, bays: frontOf(server), rows: rackTip(server)
    })),
    plan: planMove, move: moveServer, pick: (name) => pickServer(name), twice: nameServer
  });
}

// What the servers of a rack take, against what somebody gave to it. Where some of them have no meter, the sum is only the least that it can be.
function rackPower({ watts, whole, watts_max: given }) {
  const share = given && watts ? watts / given : null;
  const [used, most, percent] = [Charts.format(watts, "W"), Charts.format(given, "W"), share === null ? "" : `${Math.floor(share * 100)}%`];
  const left = Charts.format(Math.abs(given - watts), "W");
  return {
    share, percent: share === null ? "" : whole ? percent : t`${percent} 이상`, level: share === null ? "" : share >= 1 ? "bad" : share >= 0.8 ? "warn" : "ok",
    used: !watts ? t("사용량 모름") : whole ? used : t`${used} 이상`, given: given ? most : "",
    left: share === null ? "" : share > 1 ? (whole ? t`${left} 넘음` : t`${left} 이상 넘음`) : whole ? t`${left} 남음` : t`많아야 ${left} 남음`
  };
}

function drawRackPower(racks, servers) {
  const known = racks.filter((rack) => rack.watts || rack.watts_max), editor = can("racks.arrange");
  const given = known.some((rack) => rack.watts_max);
  element("rackPower").hidden = !known.length || (!given && !editor);
  if (element("rackPower").hidden) return;
  const rows = known.map((rack) => ({ rack, ...rackPower(rack) })).sort((a, b) => (b.share ?? -1) - (a.share ?? -1));
  put("rackPowerList", !given ? "" : rows.map(({ rack, share, percent, level, used, given: most, left }) => `<button type="button" class="${level}" data-power="${escapeHtml(rack.id)}" aria-pressed="${rack.id === rackChosen}">
    <strong>${escapeHtml(rackTitle(rack))}</strong><b>${escapeHtml(percent)}</b>${share === null ? "" : `<i style="--part: ${Math.min(share * 100, 100).toFixed(1)}%"></i>`}
    <small>${escapeHtml(most ? `${used} / ${most}` : used)}</small><small>${escapeHtml(left || (most ? "" : t("배정한 전력을 적지 않음")))}</small></button>`).join(""));
  const partly = given && rows.some(({ rack }) => rack.watts_max && !rack.whole), devices = given && servers.some(isGear);
  put("rackPowerNote", [
    !given && t("랙마다 배정한 전력을 적으면 지금 쓰는 전력과 비교해 보여 줍니다."), partly && t("이상이라고 나온 랙에는 전력을 읽지 못하는 서버나 저장 장치가 있습니다. 실제로는 더 많이 씁니다."), devices && t("스위치와 전원 장치가 쓰는 전력은 넣지 않았습니다.")
  ].filter(Boolean).join(" "));
  element("rackPowerEdit").hidden = !editor || !!rackDraft;
}

document.querySelector("#rackPowerList").addEventListener("click", ({ target }) => {
  const id = target.closest("[data-power]")?.dataset.power;
  if (id) chooseRack(id);
});

// Straight to the field, for the rack that is chosen or the first one without a number.
document.querySelector("#rackPowerEdit").addEventListener("click", () => {
  if (!rackDraft) startRackEdit();
  if (!rackDraft) return;
  chooseRack(rackChosen || (shownRacks().find((rack) => !rack.watts_max) || shownRacks()[0]).id);
  const field = document.querySelector("#rackForm").elements.watts;
  field.scrollIntoView({ block: "center" });
  field.focus({ preventScroll: true });
});

function drawRackSigns(racks) {
  const host = document.querySelector("#rackSigns");
  const text = (rack) => `${rack.used} / ${rack.units}U${rack.watts ? ` · ${rackPower(rack).used}` : ""}`;
  const same = host.children.length === racks.length && racks.every((rack, index) => host.children[index].dataset.rack === rack.id);
  if (!same) {
    host.replaceChildren(...racks.map((rack) => {
      const sign = document.createElement("button");
      sign.type = "button";
      sign.dataset.rack = rack.id;
      sign.append(document.createElement("strong"), document.createElement("span"), document.createElement("small"), document.createElement("em"));
      return sign;
    }));
  }
  racks.forEach((rack, index) => {
    const sign = host.children[index];
    sign.children[0].textContent = rackTitle(rack);
    sign.children[1].textContent = text(rack);
    // A line of its own: wider signs would touch each other, and then the picture hides some of them.
    const { share, level } = rackPower(rack);
    sign.children[2].textContent = share === null ? "" : t`전력 ${Math.floor(share * 100)}%`;
    sign.children[2].className = level;
    sign.children[3].textContent = rack.broken ? t`고장 난 디스크 ${rack.broken}개` : "";
    sign.style.setProperty("--tone", rack.color);
    sign.setAttribute("aria-pressed", String(rack.id === rackChosen));
  });
}

document.querySelector("#rackSigns").addEventListener("click", (event) => {
  const id = event.target.closest("[data-rack]")?.dataset.rack;
  if (id) chooseRack(id === rackChosen ? null : id);
});

function chooseRack(id) {
  if (!applyForm("rackForm")) return fillRackForm(false);
  rackChosen = id;
  fillRackForm();
  drawRacks();
  return window.RackScene?.look(id);
}

function pickServer(name, bay = null) {
  if (name !== rackPicked) {
    closeName();
    if (!applyForm("rackServerForm")) return drawRacks();
  }
  if (name !== rackPicked || bay) rackBay = bay;
  rackPicked = name;
  fillServerForm();
  return drawRacks();
}

// --- panel ------------------------------------------------------------------------------

function drawRackPanel(servers, racks) {
  document.querySelectorAll(".rack-legend [data-if]").forEach((key) => { key.hidden = !servers.some((server) => server.condition === key.dataset.if); });
  const guessed = servers.filter((server) => server.units_from === "guess").length;
  const boxes = servers.filter(isBox).length;
  const devices = servers.filter(isGear);
  const own = servers.length - boxes - devices.length;
  setText("#rackSummary", t`서버 ${own}대를 랙 ${racks.length}개에 그렸습니다.${boxes ? t` 저장 장치 ${boxes}대도 함께 보입니다.` : ""}${devices.length ? t` 스위치와 전원 장치 ${devices.length}대도 함께 보입니다.` : ""}${guessed ? t` ${guessed}대는 모델을 몰라 높이를 추정했습니다.` : ""}`);
  setText("#rackCount", t`${racks.length}개`);
  setText("#rackServerCount", t`${own}대`);
  setText("#rackGpuCount", t`${servers.reduce((sum, server) => sum + server.gpu_total, 0)}장`);
  const troubled = (some) => some.filter((server) => ["warn", "down"].includes(server.condition)).length;
  const inWords = (count) => (count ? t`${count}대` : t("없음"));
  setText("#rackTroubleCount", inWords(troubled(servers.filter((server) => !isGear(server)))));
  document.querySelectorAll(".rack-numbers [data-devices]").forEach((cell) => { cell.hidden = !devices.length; });
  setText("#rackDeviceCount", t`${devices.length}대`);
  setText("#rackDeviceTroubles", inWords(troubled(devices)));
  document.querySelector("#rackDeviceTroubles").classList.toggle("bad", troubled(devices) > 0);
  drawDiskList(servers);
  drawRackPower(racks, servers);

  const picker = document.querySelector("#rackServerPick");
  if (document.activeElement !== picker) {
    const option = (server) => `<option value="${escapeHtml(server.name)}">${escapeHtml(server.label === plainName(server) ? server.label : `${server.label} (${plainName(server)})`)}</option>`;
    put(picker, `<option value="">${t("서버를 고르세요")}</option>${racks.map((rack) => {
      const own = servers.filter((server) => server.rack === rack.id).map(option).join("");
      return own && `<optgroup label="${escapeHtml(rackTitle(rack))}">${own}</optgroup>`;
    }).join("")}`);
  }
  picker.value = rackPicked || "";

  const server = servers.find((item) => item.name === rackPicked);
  put("rackDetail", server ? rackDetail(server) : `<p>${t("그림에서 서버를 누르거나 목록에서 고르면 사양과 상태가 나옵니다.")}</p>`);
  drawFronts(server);
  document.querySelector("#rackServerForm").hidden = !rackDraft || !server;
  document.querySelector("#rackForm").hidden = !rackDraft;
  document.querySelector("#rackEditBar").hidden = !rackDraft;
  document.querySelectorAll("#rackMode button").forEach((button) => button.setAttribute("aria-pressed", String((button.dataset.mode === "edit") === !!rackDraft)));
  ["#rackServerForm", "#rackForm"].forEach((id) => { document.querySelector(id).inert = rackSaving; });
  if (!rackDraft) return;
  drawRackButtons();
  document.querySelector("#rackCancel").disabled = rackSaving;
  markRackClashes();
  document.querySelector("#rackAutoAll").disabled = rackSaving || !servers.some((item) => item.pinned);
  if (server) document.querySelector("#rackServerAuto").disabled = !server.pinned;
}

// Of a server that is silent nobody knows which bays are empty. Only one with a model or a number surely has a disk.
const hasDisk = (bay) => (bay.state === "unknown" ? !!(bay.model || bay.serial) : bay.state !== "empty");

// Without any disk there may still be bays that nobody could look into. Then 0 would be a lie.
const diskSum = (bays, text) => (bays.some(hasDisk) || !bays.some((bay) => bay.state === "unknown") ? text(bays.filter(hasDisk).length) : t("알 수 없음"));

// How many disks there are, and which of them somebody has to look at, the broken ones first.
function drawDiskList(servers) {
  const bays = servers.flatMap((server) => (server.boxes || []).flatMap((box) => box.slots.map((bay) => ({ server, box, bay }))));
  const wrong = ["failed", "warn"].flatMap((state) => bays.filter(({ bay }) => bay.state === state));
  const broken = wrong.filter(({ bay }) => bay.state === "failed").length;
  document.querySelectorAll(".rack-numbers [data-disks]").forEach((cell) => { cell.hidden = !bays.length; });
  setText("#rackDiskCount", diskSum(bays.map(({ bay }) => bay), (count) => t`${count}개`));
  setText("#rackBrokenCount", broken ? t`${broken}개` : bays.some(({ bay }) => !["empty", "unknown"].includes(bay.state)) ? t("없음") : t("확인 안 됨"));
  document.querySelector("#rackBrokenCount").classList.toggle("bad", broken > 0);
  document.querySelector("#rackDisks").hidden = !wrong.length;
  const rows = wrong.slice(0, 8).map(({ server, box, bay }) => {
    const where = server.name === rackPicked && box.id === rackBay?.box && bay.slot === rackBay.slot;
    return `<button type="button" class="${bay.state}" aria-pressed="${where}" data-server="${escapeHtml(server.name)}" data-box="${escapeHtml(box.id)}" data-slot="${bay.slot}">
      <i></i><strong>${escapeHtml(server.label)} · ${escapeHtml(bayName(bay))}</strong><small>${escapeHtml([BAY_STATES[bay.state][0], fromServer(bay.why), diskSize(bay.size)].filter(Boolean).join(" · "))}</small></button>`;
  }).join("") + (wrong.length > 8 ? `<p>${t`외 ${wrong.length - 8}건`}</p>` : "");
  put("rackDiskList", rows);
}

document.querySelector("#rackDiskList").addEventListener("click", (event) => {
  const { server: name, box, slot } = event.target.closest("[data-slot]")?.dataset || {};
  if (!name) return;
  const { rack } = shownServers().find((server) => server.name === name);
  if (rackChosen !== rack && shownRacks().length > 1) {
    rackChosen = rack;
    window.RackScene?.look(rack);
  }
  pickServer(name, { box, slot: Number(slot) });
});

// The disks of the chosen server or box, every one as a small button where it lies in the front.
function drawFronts(server) {
  const host = document.querySelector("#rackFronts");
  const boxes = server?.boxes || [];
  put("rackGear", server && isGear(server) ? `${server.gear.reach === "ok" ? gearFace(gearOf(server), false) : ""}${can("ops.view") ? `<button class="ghost-action" type="button" data-gear="${escapeHtml(server.name.slice(5))}">${t("장비 자세히 보기")}</button>` : ""}` : "");
  const wanted = boxes.map((box) => box.id).join(" ");
  if (host.dataset.boxes !== wanted) {
    host.dataset.boxes = wanted;
    host.replaceChildren(...boxes.map(() => {
      const part = document.createElement("section");
      part.innerHTML = '<h3></h3><div></div><div class="rack-detail" aria-live="polite"></div>';
      return part;
    }));
  }
  boxes.forEach((box, index) => {
    const [title, front, about] = host.children[index].children;
    title.textContent = isBox(server) || boxes.length === 1 ? t("앞에서 본 디스크") : box.called;
    const picked = rackBay?.box === box.id ? box.slots.find(({ slot }) => slot === rackBay.slot) : null;
    // Without a choice the broken disk explains itself.
    const shown = picked || box.slots.find(({ state }) => state === "failed") || box.slots.find(({ state }) => state === "warn");
    drawBays(front, { ...box, name: box.called }, {
      picked: picked?.slot ?? null,
      onPick: (slot) => {
        rackBay = picked?.slot === slot ? null : { box: box.id, slot };
        drawRacks();
      }
    });
    put(about, shown ? aboutDisk(shown) + leaveEmpty(box, shown) : `<p>${t("디스크를 누르면 자세히 나옵니다.")}</p>`);
  });
}

// A disk that is not listed any more counts as broken until its bay gets another one. Whoever took it out for good says so here.
function leaveEmpty(box, bay) {
  if (!bay.gone || !can("alerts.care")) return "";
  const all = box.slots.filter(({ gone }) => gone).map(({ slot }) => slot);
  const button = (slots, text) => `<button class="ghost-action" type="button" data-empty="${slots.join(" ")}" data-box="${escapeHtml(box.id)}">${text}</button>`;
  return `<div class="rack-empty"><p>${t("일부러 뺐고 다시 채우지 않을 슬롯이라면 비워 두기를 누르세요. 그러면 이 알림이 끝납니다.")}</p>
    ${button([bay.slot], t("이 슬롯은 비워 두기"))}${all.length > 1 ? button(all, t`사라진 디스크 ${all.length}개의 슬롯을 모두 비워 두기`) : ""}</div>`;
}

document.querySelector("#rackFronts").addEventListener("click", async ({ target }) => {
  const { empty, box } = target.dataset;
  if (!empty || !window.confirm(t("디스크를 일부러 뺐나요? 고장 나서 보이지 않는 디스크라면 취소를 누르고 새것으로 바꾸세요."))) return;
  target.disabled = true;
  try {
    await apiPost("/api/storage/empty", { box, slots: empty.split(" ").map(Number) });
  } catch (error) {
    alert(t`비워 두지 못했습니다: ${error.message}`);
  }
  await loadRacks();
  target.disabled = false; // The same words are not written again, and so this can still be the same button.
});

function aboutDisk(bay) {
  const [state, ...rows] = bayRows(bay);
  return `
    <div class="rack-detail-head"><strong>${escapeHtml(bayName(bay))}</strong><span class="rack-state" style="--tone:${state.color}">${escapeHtml(state.value)}</span></div>
    ${rows.filter(({ value }) => !value).map(({ name }) => `<p>${escapeHtml(name)}</p>`).join("")}
    <dl>${rows.filter(({ value }) => value).map(({ name, value }) => `<dt>${name}</dt><dd>${escapeHtml(value)}</dd>`).join("")}</dl>`;
}

// What the server says about itself: the services that stand still, the folders that are missing, and how it came to its last start.
function insideRows({ inside }) {
  if (!inside) return [];
  // The server may not be able to say it: then nobody knows, and that is not none.
  const listOf = (rows, name, long) => (rows ? someOf(rows.map((one) => [one[name], one.ignored ? t("지켜보지 않음") : one.before ? long : ""].filter(Boolean).join(": "))) : t("모름"));
  const how = { yes: t("정상으로 껐다 켬"), no: { crash: t("운영체제가 오류로 멈춘 뒤 켜짐"), heat: t("너무 뜨거워진 뒤 켜짐") }[inside.start?.why] || t("정상으로 끈 기록 없음") }[inside.start?.clean];
  return [
    [t("멈춘 서비스"), listOf(inside.stopped, "unit", t("설치 전부터 멈춰 있음"))],
    [t("빠진 폴더"), listOf(inside.missing, "folder", t("처음 볼 때부터 빠져 있음"))],
    [t("마지막에 켜진 방식"), how]
  ];
}

function rackDetail(server) {
  const [state, color] = rackState(server);
  const rack = rackNamed(server.rack);
  const cpu = knownShare(server.cpu_usage_percent);
  const usage = (value) => (knownShare(value) === null ? "" : t`사용률 ${Charts.format(value, "%")}`);
  const both = (...texts) => texts.filter(Boolean).join(" · ");
  const height = { model: t("모델로 확인"), guess: t("추정"), saved: t("직접 정함") }[server.units_from];
  const bays = baysOf(server);
  const there = bays.filter(hasDisk);
  const rows = isGear(server) ? [
    [t("실제 이름"), server.label === plainName(server) ? "" : plainName(server)],
    [t("모델"), modelText(server) || t("알 수 없음")],
    [t("높이"), `${server.units}U (${height})`],
    [t("위치"), `${rackTitle(rack) || "-"} · ${unitsText(server.start_u, server.units)} (${server.pinned ? t("직접 정함") : t("자동")})`],
    [t("문제"), (server.gear.troubles || []).map(gearTroubleName).join(", ")]
  ].filter(([, value]) => value) : isBox(server) ? [
    [t("실제 이름"), server.label === plainName(server) ? "" : plainName(server)],
    [t("모델"), modelText(server) || t("알 수 없음")],
    [t("높이"), `${server.units}U (${height})`],
    [t("위치"), `${rackTitle(rack) || "-"} · ${unitsText(server.start_u, server.units)} (${server.pinned ? t("직접 정함") : t("자동")})`],
    [t("연결된 서버"), server.host ? labelOf(server.host) : ""],
    [t("디스크"), diskSum(bays, (count) => t`${count}개 (전체 ${bays.length}칸)`)],
    [t("디스크 크기의 합"), diskSize(there.reduce((sum, bay) => sum + (bay.size || 0), 0))],
    [t("확인한 시각"), server.boxes[0].looked ? formatWhen(server.boxes[0].looked * 1000) : ""]
  ].filter(([, value]) => value) : [
    [t("실제 이름"), server.label === server.name ? "" : server.name],
    [t("모델"), server.virtual ? t`${modelText(server)} (가상 서버)` : modelText(server) || t("알 수 없음")],
    [t("높이"), `${server.units}U (${height})`],
    [t("위치"), `${rackTitle(rack) || "-"} · ${unitsText(server.start_u, server.units)} (${server.pinned ? t("직접 정함") : t("자동")})`],
    ["CPU", both(server.kind === "slurm" && server.cpu_total ? t`${server.cpu_alloc} / ${server.cpu_total} 코어 할당` : server.cpu_total ? t`${server.cpu_total} 코어` : "", cpu === null ? "" : usage(server.cpu_usage_percent))],
    [t("메모리"), both(server.mem_total_mb ? formatBytes(server.mem_total_mb * 1048576) : "", usage(server.memory_usage_percent))],
    ["GPU", server.gpu_total ? both(`${server.gpu_model || "GPU"} × ${server.gpu_total}`, server.kind === "slurm" ? t`${server.gpu_alloc}장 할당` : "") : t("없음")],
    // Linux takes a volume of a RAID card for one disk, so its number says nothing where disks are hidden.
    [t("디스크"), there.length ? [t`${there.length}개`, diskWord(server)?.[0]].filter(Boolean).join(" · ") : server.disks_hidden.length || server.disks === null || server.disks === undefined ? "" : t`${server.disks}개`],
    [t("볼 수 없는 디스크"), server.disks_hidden.length ? t`RAID 컨트롤러(${server.disks_hidden.join(", ")}) 뒤의 디스크. 고장 나도 알 수 없습니다.` : ""],
    [t("전력"), wattsText(server)],
    [t("저장소에서 맡은 일"), rolesOf(server)],
    [t("저장소 디스크"), (server.storage?.disks || []).map((disk) => [disk.name, disk.usage_percent === undefined ? "" : Charts.format(disk.usage_percent, "%")].filter(Boolean).join(" ")).join(", ")],
    ["Lustre", server.storage?.version],
    [t("파티션"), server.partitions],
    [t("서버"), uptimeText({ ...server, kind: server.kind === "slurm" ? "" : server.kind })],
    [t("마지막 부팅"), server.boot_time && server.on !== false ? formatWhen(server.boot_time) : ""],
    ...insideRows(server),
    [t("사유"), server.reason.replaceAll("_", " ")]
  ].filter(([, value]) => value);
  const bars = server.gpus.filter((gpu) => gpu.usage !== null).map((gpu) => `
    <li><span>GPU ${escapeHtml(gpu.index)}</span><i style="--part:${Math.min(Math.max(gpu.usage, 0), 100)}%"></i><b>${escapeHtml([Charts.format(gpu.usage, "%"), gpu.temp === null ? "" : `${Math.round(gpu.temp)}°C`, gpu.watts === null ? "" : Charts.format(Math.round(gpu.watts), "W")].filter(Boolean).join(" · "))}</b></li>`).join("");
  const origin = { self: t("D-aquila가 설치된 서버"), watched: t("Slurm 밖의 서버"), storage: t("여러 서버가 함께 쓰는 저장소의 서버"), box: server.host ? t("서버에 연결된 디스크 상자") : t("저장소 장비"), gear: server.gear && gearKindName(server.gear) }[server.kind];
  return `
    <div class="rack-detail-head"><strong>${escapeHtml(server.label)}</strong>${can("racks.arrange") && !rackDraft ? `<button class="ghost-action" type="button" data-rename>${t("이름 바꾸기")}</button>` : ""}${!rackDraft && !isGear(server) && !isBox(server) && can("ops.view") && canOpen("nodes") ? `<button class="ghost-action" type="button" data-whole-server>${SERVER_WAY}</button>` : ""}<span class="rack-state" style="--tone:${color}">${escapeHtml(state)}</span></div>
    ${origin ? `<p>${origin}</p>` : ""}
    <dl>${rows.map(([key, value]) => `<dt>${key}</dt><dd>${escapeHtml(value)}</dd>`).join("")}</dl>
    ${bars ? `<ul class="rack-gpus">${bars}</ul>` : ""}`;
}

document.querySelector("#rackGear").addEventListener("click", ({ target }) => {
  if (target.dataset.gear) openGear(target.dataset.gear);
});

document.querySelector("#rackServerPick").addEventListener("change", (event) => {
  const name = event.target.value || null;
  const server = shownServers().find((item) => item.name === name);
  if (server && rackChosen !== server.rack && shownRacks().length > 1) {
    rackChosen = server.rack;
    window.RackScene?.look(server.rack);
  }
  pickServer(name);
});

document.querySelector("#rackWhole").addEventListener("click", () => chooseRack(null));
document.querySelector("#rackFlip").addEventListener("click", () => window.RackScene?.flip());

// --- editing ----------------------------------------------------------------------------------

function rackNote(text, bad = false) {
  const note = document.querySelector("#rackEditNote");
  note.textContent = text;
  note.classList.toggle("bad", bad);
}

const rackForms = ["rackServerForm", "rackForm"];
// Which rack the second form is about is no change yet.
const formText = (id) => [...document.getElementById(id).elements].filter((field) => field.name && (id !== "rackForm" || field.name !== "rack")).map((field) => field.value).join("\n");
const formFilled = {}; // what stood in the two forms when they were filled, by their id

// Somebody typed something there and did not press "적용" yet.
const isTyped = (id) => !!rackDraft && id in formFilled && !document.getElementById(id).hidden && formText(id) !== formFilled[id];

function changeCount() {
  return rackDraft ? rackDraft.past.length + rackForms.filter(isTyped).length : 0;
}

// Takes what stands in a form. Says no when that is not possible, and the note says why.
function applyForm(id) {
  return !isTyped(id) || (id === "rackForm" ? applyRack() : applyServer());
}

function drawRackButtons() {
  ["#rackUndo", "#rackSave"].forEach((id) => { document.querySelector(id).disabled = !changeCount() || rackSaving; });
}

rackForms.forEach((id) => {
  document.getElementById(id).addEventListener("input", drawRackButtons);
  document.getElementById(id).addEventListener("submit", (event) => {
    event.preventDefault();
    if (!isTyped(id)) rackNote(t("바뀐 것이 없습니다."));
    else applyForm(id);
  });
});

function remember() {
  rackDraft.past.push({ racks: rackDraft.racks, places: new Map(rackDraft.places), labels: { ...rackDraft.labels }, racksChanged: rackDraft.racksChanged });
  if (rackDraft.past.length > 200) rackDraft.past.shift();
}

// form: the one that was taken. What somebody typed into the other one stays.
function afterChange(text, form = "") {
  rackNote(t`${text} 저장해야 다른 사람에게도 보입니다.`);
  if (form !== "rackForm" || !isTyped("rackServerForm")) fillServerForm();
  if (form !== "rackServerForm" || !isTyped("rackForm")) fillRackForm();
  drawRacks();
}

function startRackEdit() {
  if (!rackData || rackDraft || !can("racks.arrange")) return;
  closeName();
  const labels = Object.fromEntries(rackData.servers.filter((server) => server.label !== plainName(server)).map((server) => [server.name, server.label]));
  rackDraft = { version: rackData.version, racks: rackData.racks, places: new Map(rackData.servers.map((server) => [server.name, spotOf(server)])), labels, past: [], racksChanged: false, clashes: [] };
  rackDraft.before = layoutOf(rackDraft);
  rackNote(RACK_HELP);
  fillServerForm();
  fillRackForm();
  drawRacks();
}

function stopRackEdit() {
  if (rackSaving || (changeCount() && !window.confirm(t("저장하지 않은 변경이 있습니다. 버리고 '보기'로 돌아갈까요?")))) return;
  closeNameEditor();
  showRackClashes([]);
  rackDraft = null;
  drawRacks();
  loadRacks(); // Somebody else may have moved servers in the meantime.
}

// Another person signs in: nothing of the one before stays.
function resetRacks() {
  closeNameEditor();
  [rackData, rackDraft, rackPicked, rackChosen, rackBay] = [null, null, null, null, null];
}

window.addEventListener("beforeunload", (event) => {
  if (changeCount()) event.preventDefault();
});

document.querySelector("#rackMode").addEventListener("click", (event) => {
  const mode = event.target.closest("button")?.dataset.mode;
  if (mode === "edit") startRackEdit();
  if (mode === "view" && rackDraft) stopRackEdit();
});
document.querySelector("#rackCancel").addEventListener("click", stopRackEdit);

document.querySelector("#rackUndo").addEventListener("click", () => {
  if (!changeCount() || rackSaving) return;
  if (!rackForms.some(isTyped)) Object.assign(rackDraft, rackDraft.past.pop());
  if (rackData.servers.some((server) => !rackDraft.places.has(server.name))) adoptNewServers();
  rackNote(changeCount() ? t("마지막 변경을 되돌렸습니다.") : RACK_HELP);
  fillServerForm();
  fillRackForm();
  drawRacks();
});

const namesOf = (names) => names.map(labelOf).join(", ");

// The servers that lie completely under the one in the hand take the place that it leaves.
function swapsFor(own, rackId, start, others) {
  const under = others.map((name) => ({ ...rackDraft.places.get(name), name }));
  if (!under.every((other) => other.start_u >= start && other.start_u + other.units <= start + own.units)) return null;
  const step = own.start_u - start;
  const shift = own.rack === rackId && Math.abs(step) < own.units ? Math.sign(step) * own.units : step;
  return under.map((other) => ({ name: other.name, rack: own.rack, start_u: other.start_u + shift, units: other.units }));
}

// Where a server would go when it is let go here, and whether that works. The closest place that is possible wins.
function planMove(name, rackId, wantedUnit) {
  const rack = rackNamed(rackId);
  const own = rackDraft.places.get(name);
  const highest = rack.units - own.units + 1;
  const answer = (plan, text, color) => ({ rack: rackId, swaps: [], text, ...plan, rows: [{ name: rackTitle(rack), value: unitsText(plan.start_u, own.units), color: atNight(color) }, { name: "", value: text }] });
  if (highest < 1) return answer({ ok: false, start_u: 1 }, t("이 랙보다 높은 장비입니다."), TONE.down);
  const wanted = Math.min(Math.max(wantedUnit, 1), highest);
  const half = Math.floor(own.units / 2);
  for (let away = 0; away <= Math.max(half, 2); away += 1) {
    for (const start of away ? [wanted + away, wanted - away] : [wanted]) {
      const others = start >= 1 && start <= highest ? whoIsAt(rackId, start, own.units, [name]) : null;
      if (others && !others.length) return answer({ ok: true, start_u: start }, t("여기에 놓기"), TONE.idle);
      const swaps = others && away <= half ? swapsFor(own, rackId, start, others) : null;
      if (swaps) return answer({ ok: true, start_u: start, swaps }, t`자리 바꾸기: ${namesOf(others)}`, TONE.busy);
    }
  }
  return answer({ ok: false, start_u: wanted }, t`이 자리에 있음: ${namesOf(whoIsAt(rackId, wanted, own.units, [name]))}`, TONE.down);
}

function moveServer(name, plan) {
  if (rackForms.some(isTyped)) {
    if (!rackForms.every(applyForm)) return drawRacks();
    plan = planMove(name, plan.rack, plan.start_u);
  }
  const own = rackDraft.places.get(name);
  rackPicked = name;
  if (!plan.ok || (own.rack === plan.rack && own.start_u === plan.start_u)) {
    if (!plan.ok) rackNote(t`옮기지 않았습니다. ${rackTitle(rackNamed(plan.rack))} ${unitsText(plan.start_u, own.units)}에는 놓을 수 없습니다. ${plan.text}`, true);
    return pickServer(name);
  }
  remember();
  rackDraft.places.set(name, { ...own, rack: plan.rack, start_u: plan.start_u, pinned: true });
  plan.swaps.forEach((other) => rackDraft.places.set(other.name, { rack: other.rack, start_u: other.start_u, units: other.units, pinned: true }));
  return afterChange(plan.swaps.length
    ? t`자리를 바꿨습니다: ${labelOf(name)}, ${namesOf(plan.swaps.map((other) => other.name))}.`
    : t`${labelOf(name)}: ${rackTitle(rackNamed(plan.rack))}의 ${unitsText(plan.start_u, own.units)} 자리로 옮겼습니다.`);
}

function fillServerForm() {
  const form = document.querySelector("#rackServerForm");
  const place = rackDraft?.places.get(rackPicked);
  if (!place) return;
  form.elements.label.value = rackDraft.labels[rackPicked] || "";
  form.elements.label.placeholder = plainNameOf(rackPicked);
  form.elements.rack.replaceChildren(...rackDraft.racks.map((rack) => new Option(rackTitle(rack), rack.id)));
  form.elements.rack.value = place.rack;
  form.elements.start.value = place.start_u;
  form.elements.units.value = place.units;
  formFilled.rackServerForm = formText("rackServerForm");
}

function applyServer() {
  const form = document.querySelector("#rackServerForm");
  const { label, rack, start, units } = form.elements;
  if (!form.reportValidity()) return false;
  const place = rackDraft.places.get(rackPicked);
  const next = { rack: rack.value, start_u: Number(start.value), units: Number(units.value) };
  const others = whoIsAt(next.rack, next.start_u, next.units, [rackPicked]);
  const problem = nameProblem(rackPicked, label.value)
    || (next.start_u + next.units - 1 > rackNamed(next.rack).units ? t("랙 높이를 벗어납니다.") : "")
    || (others.length ? t`그 자리에 이미 있습니다: ${namesOf(others)}.` : "");
  if (problem) {
    rackNote(problem, true);
    return false;
  }
  const moved = next.rack !== place.rack || next.start_u !== place.start_u || next.units !== place.units;
  const renamed = cleanName(label.value, rackPicked) !== (rackDraft.labels[rackPicked] || "");
  if (!moved && !renamed) {
    fillServerForm();
    return true;
  }
  remember();
  if (moved) rackDraft.places.set(rackPicked, { ...next, pinned: true });
  setLabel(rackPicked, label.value);
  afterChange(t`${labelOf(rackPicked)}: 바꿨습니다.`, "rackServerForm");
  return true;
}

document.querySelector("#rackServerAuto").addEventListener("click", () => {
  if (!rackForms.every(applyForm)) return;
  const { auto } = rackData.servers.find((server) => server.name === rackPicked);
  const others = rackNamed(auto.rack) ? whoIsAt(auto.rack, auto.start_u, auto.units, [rackPicked]) : [rackPicked];
  if (others.length) {
    rackNote(rackNamed(auto.rack) ? t`자동 위치에 이미 있습니다: ${namesOf(others)}. 먼저 그 장비를 옮기세요.` : t("자동으로 정했던 랙이 없습니다."), true);
    return;
  }
  remember();
  rackDraft.places.set(rackPicked, { rack: auto.rack, start_u: auto.start_u, units: auto.units, pinned: false });
  afterChange(t`${labelOf(rackPicked)}: 자동 위치로 되돌렸습니다.`);
});

document.querySelector("#rackAutoAll").addEventListener("click", () => {
  if (!rackForms.every(applyForm)) return;
  remember();
  const missing = rackData.servers.map((server) => server.auto.rack).filter((id) => !rackNamed(id));
  if (missing.length) {
    rackDraft.racks = [...rackDraft.racks, ...rackData.racks.filter((rack) => missing.includes(rack.id))];
    rackDraft.racksChanged = true;
  }
  rackData.servers.forEach(({ name, auto }) => rackDraft.places.set(name, { rack: auto.rack, start_u: auto.start_u, units: auto.units, pinned: false }));
  afterChange(t("모두 자동 위치로 되돌렸습니다. 이름은 그대로입니다."));
});

// --- racks in the edit mode ----------------------------------------------------------------------

function newRack() {
  const names = new Set(shownRacks().map(rackTitle));
  let number = 1;
  while (names.has(t`랙 ${number}`)) number += 1;
  return { id: `rack-${Date.now().toString(36)}${Math.random().toString(36).slice(2, 5)}`, name: `랙 ${number}`, units: 42, watts_max: 0, from: "saved" };
}

// typed: whether the fields are filled as well, or only the rack is shown that they are about.
function fillRackForm(typed = true) {
  if (!rackDraft) return;
  const form = document.querySelector("#rackForm");
  const rack = rackNamed(rackChosen) || rackDraft.racks[0];
  form.elements.rack.replaceChildren(...rackDraft.racks.map((item) => new Option(rackTitle(item), item.id)));
  form.elements.rack.value = rack.id;
  if (!typed) return;
  form.dataset.rack = rack.id;
  form.elements.name.value = rackTitle(rack);
  form.elements.units.value = rack.units;
  form.elements.watts.value = rack.watts_max || "";
  formFilled.rackForm = formText("rackForm");
  document.querySelector("#rackRemove").disabled = rackDraft.racks.length < 2 || shownServers().some((server) => server.rack === rack.id);
}

document.querySelector("#rackForm").elements.rack.addEventListener("change", (event) => chooseRack(event.target.value));

function applyRack() {
  const form = document.querySelector("#rackForm");
  const { name, units, watts } = form.elements;
  const { rack } = form.dataset;
  const no = (text) => {
    rackNote(text, true);
    return false;
  };
  if (!form.reportValidity()) return false;
  const text = name.value.trim().replace(/\s+/g, " ");
  const top = Math.max(...shownServers().filter((server) => server.rack === rack).map((server) => server.start_u + server.units - 1), 0);
  if (!text) return no(t("랙 이름을 적으세요."));
  if (rackDraft.racks.some((item) => item.id !== rack && rackTitle(item).toLowerCase() === text.toLowerCase())) return no(t`${text}: 이미 있는 랙 이름입니다.`);
  if (Number(units.value) < top) return no(t`${top}U까지 서버가 있어 그보다 낮출 수 없습니다.`);
  remember();
  rackDraft.racksChanged = true;
  rackDraft.racks = rackDraft.racks.map((item) => (item.id === rack ? { ...item, name: text === rackTitle(item) ? item.name : text, units: Number(units.value), watts_max: Number(watts.value) || 0 } : item));
  afterChange(t`${text}: 랙 설정을 바꿨습니다.`, "rackForm");
  return true;
}

document.querySelector("#rackAdd").addEventListener("click", () => {
  if (!rackForms.every(applyForm)) return;
  const rack = newRack();
  remember();
  rackDraft.racksChanged = true;
  rackDraft.racks = [...rackDraft.racks, rack];
  rackChosen = null;
  afterChange(t`${rackTitle(rack)}: 빈 랙을 더했습니다.`);
  window.RackScene?.look(null);
});

document.querySelector("#rackRemove").addEventListener("click", () => {
  const { value } = document.querySelector("#rackForm").elements.rack;
  const name = rackTitle(rackNamed(value));
  if (!applyForm("rackServerForm")) return;
  const problem = rackProblem(value); // A server may have come in since the button was drawn.
  if (problem) return rackNote(problem, true);
  remember();
  rackDraft.racksChanged = true;
  rackDraft.racks = rackDraft.racks.filter((rack) => rack.id !== value);
  rackChosen = null;
  afterChange(t`${name}: 빈 랙을 지웠습니다.`);
  window.RackScene?.look(null);
});

// --- names ------------------------------------------------------------------------------------------

function cleanName(text, name) {
  const label = text.trim().replace(/\s+/g, " ");
  return [name, plainNameOf(name)].includes(label) ? "" : label;
}

function nameProblem(name, text) {
  const label = cleanName(text, name).toLowerCase();
  if (!label) return "";
  const other = rackData.servers.find((server) => server.name !== name && [server.name, plainName(server), rackDraft.labels[server.name] || ""].some((used) => used.toLowerCase() === label));
  return other ? t`${text.trim()}: 이미 다른 장비(${plainName(other)})가 쓰는 이름입니다.` : "";
}

function setLabel(name, text) {
  const label = cleanName(text, name);
  rackDraft.labels = { ...rackDraft.labels };
  if (label) rackDraft.labels[name] = label;
  else delete rackDraft.labels[name];
}

const nameForm = document.querySelector("#rackNameForm");

function closeNameEditor() {
  nameForm.hidden = true;
  delete nameForm.dataset.server;
}

// Double click on a server. Returns whether it was taken care of here.
function nameServer(name, box) {
  if (rackSaving) return false;
  if (!rackDraft) {
    if (can("racks.arrange")) setText("#rackSummary", t("이름이나 위치를 바꾸려면 위에서 편집을 누르세요."));
    return false;
  }
  const input = nameForm.elements.label;
  nameForm.dataset.server = name;
  nameForm.hidden = false;
  input.value = rackDraft.labels[name] || plainNameOf(name);
  input.placeholder = plainNameOf(name);
  const stage = document.querySelector("#rackStage");
  const half = nameForm.offsetWidth / 2 + 8;
  nameForm.style.left = `${Math.min(Math.max(box.x, half), stage.clientWidth - half)}px`;
  nameForm.style.top = `${Math.min(Math.max(box.y, 30), stage.clientHeight - nameForm.offsetHeight - 8)}px`;
  input.focus({ preventScroll: true });
  input.select();
  return true;
}

function applyName() {
  const name = nameForm.dataset.server;
  if (!name || !rackDraft) return;
  const text = nameForm.elements.label.value;
  const problem = nameProblem(name, text);
  if (problem) {
    rackNote(problem, true);
    nameForm.elements.label.focus({ preventScroll: true });
    return;
  }
  closeNameEditor();
  if (cleanName(text, name) === (rackDraft.labels[name] || "") || !rackForms.every(applyForm)) return;
  remember();
  setLabel(name, text);
  rackPicked = name;
  afterChange(rackDraft.labels[name] ? t`${plainNameOf(name)}의 이름을 바꿨습니다: ${rackDraft.labels[name]}` : t`${plainNameOf(name)}: 원래 이름으로 되돌렸습니다.`);
}

nameForm.addEventListener("submit", (event) => {
  event.preventDefault();
  applyName();
});
nameForm.addEventListener("keydown", (event) => {
  if (event.key === "Escape") closeNameEditor();
});
nameForm.addEventListener("focusout", (event) => {
  if (!nameForm.contains(event.relatedTarget)) applyName();
});

// --- saving ----------------------------------------------------------------------------------------------

// The racks, the places and the names, as they are sent.
function layoutOf({ racks, places, labels }) {
  return {
    racks: racks.map((rack) => ({ id: rack.id, name: rack.name, units: rack.units, pdu_watts: rack.watts_max || 0 })),
    servers: rackData.servers.filter((server) => places.has(server.name)).map(({ name }) => ({ name, ...places.get(name) })),
    labels: { ...labels }
  };
}

document.querySelector("#rackSave").addEventListener("click", async () => {
  if (!rackDraft || rackSaving) return;
  // Whoever typed into a form and saves means that as well.
  if (!nameForm.hidden) applyName();
  if (!nameForm.hidden || !rackForms.every(applyForm) || !changeCount()) return;
  rackSaving = true;
  rackNote(t("저장하는 중입니다."));
  drawRacks();
  const draft = rackDraft;
  try {
    const layout = layoutOf(draft);
    const data = await apiPost("/api/hardware/layout", { ...layout, version: draft.version, racks: draft.racksChanged ? layout.racks : null, before: draft.before });
    if (rackDraft !== draft) return;
    showRackClashes([]);
    rackTurn += 1;
    rackData = data;
    rackDraft = null;
    drawRacks();
    setText("#rackSummary", t("저장했습니다. 다른 사람에게도 이 배치와 이름으로 보입니다."));
  } catch (error) {
    if (rackDraft !== draft) return;
    if (error.answer?.clash) takeRackClash(error.answer);
    else rackNote(t`저장하지 못했습니다: ${error.message}`, true);
  } finally {
    rackSaving = false;
    if (rackDraft) drawRacks();
  }
});

// Somebody else moved the same server, or something into its place. The edit mode goes on with what both did, and one of them decides about the rest.
function takeRackClash({ clash, mine, now, detail }) {
  rackTurn += 1;
  rackData = now;
  rackDraft = null;
  startRackEdit();
  remember();
  putRackPlan(mine);
  showRackClashes(clash);
  rackNote(fromServer(detail), true);
  fillServerForm();
  fillRackForm();
}

function putRackPlan({ racks, servers, labels }) {
  if (racks) {
    rackDraft.racksChanged = true;
    rackDraft.racks = racks.map((rack) => ({ ...rackNamed(rack.id), id: rack.id, name: rack.name, units: rack.units, watts_max: rack.pdu_watts }));
  }
  rackDraft.places = new Map(rackData.servers.map((server) => [server.name, spotOf(servers.find((row) => row.name === server.name) || server)]));
  rackDraft.labels = { ...labels };
}

const RACK_CLASH = {
  names: { "": "", called: t("랙 이름"), units: t("높이 (U)"), pdu_watts: t("배정한 전력 (W)") }, words: { called: (name) => rackTitle({ name }) },
  where: ([kind, name]) => (kind === "racks" ? rackTitle(rackNamed(name) || rackData.racks.find((rack) => rack.id === name)) || name : kind === "labels" ? t`${plainNameOf(name)}의 이름` : labelOf(name))
};

function showRackClashes(clashes) {
  const box = document.querySelector("#rackClashes");
  if (rackDraft) rackDraft.clashes = clashes;
  box.hidden = !clashes.length;
  // A place is one thing, said as people say it.
  const spot = (place) => place && { "": t`${rackTitle(rackNamed(place.rack) || rackData.racks.find((rack) => rack.id === place.rack)) || place.rack}의 ${unitsText(place.start_u, place.units)}` };
  const said = clashes.map((clash) => (clash.at[0] === "servers" ? { ...clash, now: spot(clash.now), mine: spot(clash.mine) } : clash.at[0] === "labels" ? { ...clash, now: { "": clash.now?.label || "" }, mine: { "": clash.mine?.label || "" } } : clash));
  box.innerHTML = clashRows("racks", said, RACK_CLASH);
  markRackClashes();
}

const rackShape = (rack) => rack && { called: rack.name, units: rack.units, pdu_watts: rack.watts_max || 0 };

// Which side of each clash the plan has right now. It may have been moved again since, or taken back.
function markRackClashes() {
  rackDraft?.clashes.forEach(({ at: [kind, name], now }, index) => {
    const here = kind === "servers" ? rackDraft.places.get(name) : kind === "racks" ? rackShape(rackNamed(name)) : { label: rackDraft.labels[name] || "" };
    const theirs = now ? !!here && Object.entries(now).every(([field, value]) => here[field] === value) : kind === "labels" ? !here.label : !here;
    const choice = document.querySelector(`#rackClashes [data-clash="${index}"][value="${theirs ? "now" : "mine"}"]`);
    if (choice) choice.checked = true;
  });
}

document.querySelector("#rackClashes").addEventListener("change", ({ target }) => {
  const clash = rackDraft?.clashes[target.dataset.clash];
  if (!clash || rackSaving || !rackForms.every(applyForm)) return markRackClashes();
  const [[kind, name], chosen] = [clash.at, clash[target.value]];
  const problem = kind === "servers" ? spotProblem(name, chosen) : kind === "racks" ? rackProblem(name, chosen) : nameProblem(name, chosen?.label || "");
  if (problem) {
    markRackClashes();
    return rackNote(problem, true);
  }
  remember();
  if (kind === "servers") rackDraft.places.set(name, { ...chosen });
  if (kind === "labels") setLabel(name, chosen?.label || "");
  if (kind === "racks") {
    const { called, units, pdu_watts: watts } = { ...rackShape(rackNamed(name)), ...chosen };
    const rack = chosen && { ...rackNamed(name), id: name, name: called, units, watts_max: watts, from: "saved" };
    rackDraft.racksChanged = true;
    rackDraft.racks = !rack ? rackDraft.racks.filter((item) => item.id !== name) : rackNamed(name) ? rackDraft.racks.map((item) => (item.id === name ? rack : item)) : [...rackDraft.racks, rack];
  }
  return afterChange(t("고른 대로 바꿨습니다."));
});

// Why a server cannot stand there right now, or nothing.
function spotProblem(name, { rack, start_u, units }) {
  if (!rackNamed(rack)) return t("그 랙은 지금 편집하는 배치에 없습니다.");
  if (start_u + units - 1 > rackNamed(rack).units) return t("랙 높이를 벗어납니다.");
  const others = whoIsAt(rack, start_u, units, [name]);
  return others.length ? t`그 자리에 이미 있습니다: ${namesOf(others)}. 먼저 그 장비를 옮기세요.` : "";
}

function rackProblem(id, chosen) {
  const top = Math.max(...shownServers().filter((server) => server.rack === id).map((server) => server.start_u + server.units - 1), 0);
  return !chosen && top ? t("그 랙에 아직 서버가 있습니다.") : chosen && chosen.units < top ? t`${top}U까지 서버가 있어 그보다 낮출 수 없습니다.` : "";
}

window.addEventListener("rack-scene-ready", () => {
  document.querySelector("#rackNo3d").hidden = true;
  drawRacks();
  if (rackChosen) window.RackScene.look(rackChosen); // Somebody came here for one of them.
});
