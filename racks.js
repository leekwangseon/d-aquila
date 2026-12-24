// The page around the 3D racks: it loads what /api/hardware knows, shows the chosen server, and lets an
// administrator move servers and name them. hardware3d.js draws. Loaded before app.js, like jobs.js.

const EMPTY_RACK = "#41527a";
const RACK_HELP = t("서버를 끌어 옮기세요. 더블클릭하면 이름을 바꿀 수 있습니다.");

let rackData = null; // the last answer of the server
let rackDraft = null; // what the edit mode changed: { version, racks, places, labels, past, racksChanged }
let rackPicked = null; // name of the chosen server
let rackChosen = null; // id of the chosen rack
let rackSaving = false;

const inRacks = () => document.querySelector('[data-view-panel="hardware"]').classList.contains("active");

// --- data ------------------------------------------------------------------------

async function loadRacks() {
  if (!can("racks.view")) return;
  try {
    const data = await apiGet("/api/hardware", 30000);
    if (!rackSaving) rackData = data;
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
    return { ...server, ...place, units_from, label: rackDraft.labels[server.name] || server.name };
  });
}

// A server that appeared while somebody is editing takes the first free place.
function adoptNewServers() {
  rackData.servers.filter((server) => !rackDraft.places.has(server.name)).forEach((server) => {
    let place = spotOf(server);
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

function whoIsAt(rack, start, units, except) {
  const here = new Set(rackData.servers.map((server) => server.name));
  return [...rackDraft.places].filter(([name, place]) => here.has(name) && !except.includes(name) && place.rack === rack && place.start_u < start + units && start < place.start_u + place.units).map(([name]) => name);
}

function freeUnit(rack, units, except = []) {
  for (let start = 1; start + units - 1 <= rack.units; start += 1) if (!whoIsAt(rack.id, start, units, except).length) return start;
  return 0;
}

const unitsText = (start, units) => (units > 1 ? `${start}~${start + units - 1}U` : `${start}U`);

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
  return [server.kind === "storage" ? stateText(server) : state, color];
}

function rackTip(server) {
  const [state, color] = rackState(server);
  const cpu = cpuShare(server);
  const full = fullestDisk(server);
  return [
    { name: t("상태"), value: state, color },
    ...(server.storage ? [{ name: t("저장소에서 맡은 일"), value: rolesOf(server) }] : []),
    ...(full >= 0 ? [{ name: t("가장 찬 디스크"), value: Charts.format(full, "%"), color: TONE.disk }] : []),
    ...(server.label !== server.name ? [{ name: t("실제 이름"), value: server.name }] : []),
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
    return {
      ...rack, watts, used: own.reduce((sum, server) => sum + server.units, 0), color: worst ? SERVER_STATES[worst][1] : EMPTY_RACK,
      load: mean(own.map((server) => Math.max(cpuShare(server) ?? 0, mean(gpuShares(server).map((value) => Math.max(value, 0)))))),
      heat: Math.max(...own.map(serverHeat), 0), power: rack.watts_max && watts ? watts / rack.watts_max : null
    };
  });
  if (rackPicked && !servers.some((server) => server.name === rackPicked)) rackPicked = null;
  if (!racks.some((rack) => rack.id === rackChosen)) rackChosen = null;
  drawRackSigns(racks);
  drawRackPanel(servers, racks);
  window.RackScene?.update({
    editing: !!rackDraft, picked: rackPicked, rack: rackChosen, racks,
    servers: servers.map((server) => ({
      name: server.name, label: server.label, rack: server.rack, start_u: server.start_u, units: server.units, pinned: server.pinned,
      color: rackState(server)[1], off: server.condition === "down", alarm: ["warn", "down"].includes(server.condition),
      cpu: cpuShare(server), memory: knownShare(server.memory_usage_percent), heat: serverHeat(server), gpus: gpuShares(server), disks: server.disks, rows: rackTip(server)
    })),
    plan: planMove, move: moveServer, pick: pickServer, twice: nameServer
  });
}

function drawRackSigns(racks) {
  const host = document.querySelector("#rackSigns");
  const text = (rack) => `${rack.used} / ${rack.units}U${rack.watts ? ` · ${Charts.format(rack.watts, "W")}` : ""}`;
  const same = host.children.length === racks.length && racks.every((rack, index) => host.children[index].dataset.rack === rack.id);
  if (!same) {
    host.replaceChildren(...racks.map((rack) => {
      const sign = document.createElement("button");
      sign.type = "button";
      sign.dataset.rack = rack.id;
      sign.append(document.createElement("strong"), document.createElement("span"));
      return sign;
    }));
  }
  racks.forEach((rack, index) => {
    const sign = host.children[index];
    sign.children[0].textContent = rackTitle(rack);
    sign.children[1].textContent = text(rack);
    sign.style.setProperty("--tone", rack.color);
    sign.setAttribute("aria-pressed", String(rack.id === rackChosen));
  });
}

document.querySelector("#rackSigns").addEventListener("click", (event) => {
  const id = event.target.closest("[data-rack]")?.dataset.rack;
  if (id) chooseRack(id === rackChosen ? null : id);
});

function chooseRack(id) {
  rackChosen = id;
  fillRackForm();
  drawRacks();
  window.RackScene?.look(id);
}

function pickServer(name) {
  if (name !== rackPicked) closeName();
  rackPicked = name;
  fillServerForm();
  drawRacks();
}

// --- panel ------------------------------------------------------------------------------

function drawRackPanel(servers, racks) {
  document.querySelectorAll(".rack-legend [data-if]").forEach((key) => { key.hidden = !servers.some((server) => server.condition === key.dataset.if); });
  const guessed = servers.filter((server) => server.units_from === "guess").length;
  setText("#rackSummary", t`서버 ${servers.length}대를 랙 ${racks.length}개에 그렸습니다.${guessed ? t` ${guessed}대는 모델을 몰라 높이를 추정했습니다.` : ""}`);
  setText("#rackCount", t`${racks.length}개`);
  setText("#rackServerCount", t`${servers.length}대`);
  setText("#rackGpuCount", t`${servers.reduce((sum, server) => sum + server.gpu_total, 0)}장`);
  const troubled = servers.filter((server) => ["warn", "down"].includes(server.condition)).length;
  setText("#rackTroubleCount", troubled ? t`${troubled}대` : t("없음"));

  const picker = document.querySelector("#rackServerPick");
  if (document.activeElement !== picker) {
    const option = (server) => new Option(server.label === server.name ? server.name : `${server.label} (${server.name})`, server.name);
    picker.replaceChildren(new Option(t("서버를 고르세요"), ""), ...racks.map((rack) => {
      const group = document.createElement("optgroup");
      group.label = rackTitle(rack);
      group.append(...servers.filter((server) => server.rack === rack.id).map(option));
      return group;
    }).filter((group) => group.children.length));
  }
  picker.value = rackPicked || "";

  const server = servers.find((item) => item.name === rackPicked);
  document.querySelector("#rackDetail").innerHTML = server ? rackDetail(server) : `<p>${t("그림에서 서버를 누르거나 목록에서 고르면 사양과 상태가 나옵니다.")}</p>`;
  document.querySelector("#rackServerForm").hidden = !rackDraft || !server;
  document.querySelector("#rackForm").hidden = !rackDraft;
  document.querySelector("#rackEditBar").hidden = !rackDraft;
  document.querySelectorAll("#rackMode button").forEach((button) => button.setAttribute("aria-pressed", String((button.dataset.mode === "edit") === !!rackDraft)));
  if (!rackDraft) return;
  document.querySelector("#rackUndo").disabled = !rackDraft.past.length || rackSaving;
  document.querySelector("#rackSave").disabled = !rackDraft.past.length || rackSaving;
  document.querySelector("#rackAutoAll").disabled = rackSaving || !servers.some((item) => item.pinned);
  if (server) document.querySelector("#rackServerAuto").disabled = !server.pinned;
}

function rackDetail(server) {
  const [state, color] = rackState(server);
  const rack = rackNamed(server.rack);
  const cpu = knownShare(server.cpu_usage_percent);
  const usage = (value) => (knownShare(value) === null ? "" : t`사용률 ${Charts.format(value, "%")}`);
  const both = (...texts) => texts.filter(Boolean).join(" · ");
  const height = { model: t("모델로 확인"), guess: t("추정"), saved: t("직접 정함") }[server.units_from];
  const rows = [
    [t("실제 이름"), server.label === server.name ? "" : server.name],
    [t("모델"), server.virtual ? t`${modelText(server)} (가상 서버)` : modelText(server) || t("알 수 없음")],
    [t("높이"), `${server.units}U (${height})`],
    [t("위치"), `${rackTitle(rack) || "-"} · ${unitsText(server.start_u, server.units)} (${server.pinned ? t("직접 정함") : t("자동")})`],
    ["CPU", both(server.kind === "slurm" && server.cpu_total ? t`${server.cpu_alloc} / ${server.cpu_total} 코어 할당` : server.cpu_total ? t`${server.cpu_total} 코어` : "", cpu === null ? "" : usage(server.cpu_usage_percent))],
    [t("메모리"), both(server.mem_total_mb ? formatBytes(server.mem_total_mb * 1048576) : "", usage(server.memory_usage_percent))],
    ["GPU", server.gpu_total ? both(`${server.gpu_model || "GPU"} × ${server.gpu_total}`, server.kind === "slurm" ? t`${server.gpu_alloc}장 할당` : "") : t("없음")],
    [t("디스크"), server.disks === null || server.disks === undefined ? "" : t`${server.disks}개`],
    [t("전력"), wattsText(server)],
    [t("저장소에서 맡은 일"), rolesOf(server)],
    [t("저장소 디스크"), (server.storage?.disks || []).map((disk) => [disk.name, disk.usage_percent === undefined ? "" : Charts.format(disk.usage_percent, "%")].filter(Boolean).join(" ")).join(", ")],
    ["Lustre", server.storage?.version],
    [t("파티션"), server.partitions],
    [t("서버"), uptimeText({ ...server, kind: server.kind === "slurm" ? "" : server.kind })],
    [t("마지막 부팅"), server.boot_time && server.on !== false ? formatWhen(server.boot_time) : ""],
    [t("사유"), server.reason.replaceAll("_", " ")]
  ].filter(([, value]) => value);
  const bars = server.gpus.filter((gpu) => gpu.usage !== null).map((gpu) => `
    <li><span>GPU ${escapeHtml(gpu.index)}</span><i style="--part:${Math.min(Math.max(gpu.usage, 0), 100)}%"></i><b>${escapeHtml([Charts.format(gpu.usage, "%"), gpu.temp === null ? "" : `${Math.round(gpu.temp)}°C`, gpu.watts === null ? "" : Charts.format(Math.round(gpu.watts), "W")].filter(Boolean).join(" · "))}</b></li>`).join("");
  const origin = { self: t("D-aquila가 설치된 서버"), watched: t("Slurm 밖의 서버"), storage: t("여러 서버가 함께 쓰는 저장소의 서버") }[server.kind];
  return `
    <div class="rack-detail-head"><strong>${escapeHtml(server.label)}</strong>${can("racks.arrange") && !rackDraft ? `<button class="ghost-action" type="button" data-rename>${t("이름 바꾸기")}</button>` : ""}<span class="rack-state" style="--tone:${color}">${escapeHtml(state)}</span></div>
    ${origin ? `<p>${origin}</p>` : ""}
    <dl>${rows.map(([key, value]) => `<dt>${key}</dt><dd>${escapeHtml(value)}</dd>`).join("")}</dl>
    ${bars ? `<ul class="rack-gpus">${bars}</ul>` : ""}`;
}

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

function changeCount() {
  return rackDraft?.past.length || 0;
}

function remember() {
  rackDraft.past.push({ racks: rackDraft.racks, places: new Map(rackDraft.places), labels: { ...rackDraft.labels }, racksChanged: rackDraft.racksChanged });
  if (rackDraft.past.length > 200) rackDraft.past.shift();
}

function afterChange(text) {
  rackNote(t`${text} 저장해야 다른 사람에게도 보입니다.`);
  fillServerForm();
  fillRackForm();
  drawRacks();
}

function startRackEdit() {
  if (!rackData || rackDraft || !can("racks.arrange")) return;
  closeName();
  const labels = Object.fromEntries(rackData.servers.filter((server) => server.label !== server.name).map((server) => [server.name, server.label]));
  rackDraft = { version: rackData.version, racks: rackData.racks, places: new Map(rackData.servers.map((server) => [server.name, spotOf(server)])), labels, past: [], racksChanged: false };
  rackNote(RACK_HELP);
  fillServerForm();
  fillRackForm();
  drawRacks();
}

function stopRackEdit() {
  if (changeCount() && !window.confirm(t("저장하지 않은 변경이 있습니다. 버리고 보기로 돌아갈까요?"))) return;
  closeNameEditor();
  rackDraft = null;
  drawRacks();
  loadRacks(); // Somebody else may have moved servers in the meantime.
}

// Another person signs in: nothing of the one before stays.
function resetRacks() {
  closeNameEditor();
  [rackData, rackDraft, rackPicked, rackChosen] = [null, null, null, null];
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
  const before = rackDraft?.past.pop();
  if (!before) return;
  Object.assign(rackDraft, before);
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
  const answer = (plan, text, color) => ({ rack: rackId, swaps: [], text, ...plan, rows: [{ name: rackTitle(rack), value: unitsText(plan.start_u, own.units), color }, { name: "", value: text }] });
  if (highest < 1) return answer({ ok: false, start_u: 1 }, t("이 랙보다 높은 서버입니다."), TONE.down);
  const wanted = Math.min(Math.max(wantedUnit, 1), highest);
  const half = Math.floor(own.units / 2);
  for (let away = 0; away <= Math.max(half, 2); away += 1) {
    for (const start of away ? [wanted + away, wanted - away] : [wanted]) {
      const others = start >= 1 && start <= highest ? whoIsAt(rackId, start, own.units, [name]) : null;
      if (others && !others.length) return answer({ ok: true, start_u: start }, t("여기에 놓기"), TONE.idle);
      const swaps = others && away <= half ? swapsFor(own, rackId, start, others) : null;
      if (swaps) return answer({ ok: true, start_u: start, swaps }, t`${namesOf(others)} 서버와 자리 바꾸기`, TONE.busy);
    }
  }
  return answer({ ok: false, start_u: wanted }, t`${namesOf(whoIsAt(rackId, wanted, own.units, [name]))} 서버가 있습니다.`, TONE.down);
}

function moveServer(name, plan) {
  const own = rackDraft.places.get(name);
  rackPicked = name;
  if (!plan.ok || (own.rack === plan.rack && own.start_u === plan.start_u)) {
    if (!plan.ok) rackNote(t`옮기지 않았습니다. ${rackTitle(rackNamed(plan.rack))} ${unitsText(plan.start_u, own.units)}에는 놓을 수 없습니다. ${plan.text}`, true);
    pickServer(name);
    return;
  }
  remember();
  rackDraft.places.set(name, { ...own, rack: plan.rack, start_u: plan.start_u, pinned: true });
  plan.swaps.forEach((other) => rackDraft.places.set(other.name, { rack: other.rack, start_u: other.start_u, units: other.units, pinned: true }));
  afterChange(plan.swaps.length
    ? t`${labelOf(name)} 서버와 ${namesOf(plan.swaps.map((other) => other.name))} 서버의 자리를 바꿨습니다.`
    : t`${labelOf(name)} 서버를 ${rackTitle(rackNamed(plan.rack))}의 ${unitsText(plan.start_u, own.units)} 자리로 옮겼습니다.`);
}

function fillServerForm() {
  const form = document.querySelector("#rackServerForm");
  const place = rackDraft?.places.get(rackPicked);
  if (!place) return;
  form.elements.label.value = rackDraft.labels[rackPicked] || "";
  form.elements.label.placeholder = rackPicked;
  form.elements.rack.replaceChildren(...rackDraft.racks.map((rack) => new Option(rackTitle(rack), rack.id)));
  form.elements.rack.value = place.rack;
  form.elements.start.value = place.start_u;
  form.elements.units.value = place.units;
}

document.querySelector("#rackServerForm").addEventListener("submit", (event) => {
  event.preventDefault();
  const { label, rack, start, units } = event.target.elements;
  const place = rackDraft.places.get(rackPicked);
  const next = { rack: rack.value, start_u: Number(start.value), units: Number(units.value) };
  const others = whoIsAt(next.rack, next.start_u, next.units, [rackPicked]);
  const problem = nameProblem(rackPicked, label.value)
    || (next.start_u + next.units - 1 > rackNamed(next.rack).units ? t("서버가 랙 위로 벗어납니다.") : "")
    || (others.length ? t`${namesOf(others)} 서버가 그 자리에 있습니다.` : "");
  if (problem) return rackNote(problem, true);
  const moved = next.rack !== place.rack || next.start_u !== place.start_u || next.units !== place.units;
  const renamed = cleanName(label.value, rackPicked) !== (rackDraft.labels[rackPicked] || "");
  if (!moved && !renamed) return rackNote(t("바뀐 것이 없습니다."));
  remember();
  if (moved) rackDraft.places.set(rackPicked, { ...next, pinned: true });
  setLabel(rackPicked, label.value);
  return afterChange(t`${labelOf(rackPicked)} 서버를 바꿨습니다.`);
});

document.querySelector("#rackServerAuto").addEventListener("click", () => {
  const { auto } = rackData.servers.find((server) => server.name === rackPicked);
  const others = rackNamed(auto.rack) ? whoIsAt(auto.rack, auto.start_u, auto.units, [rackPicked]) : [rackPicked];
  if (others.length) {
    rackNote(rackNamed(auto.rack) ? t`자동 위치에 ${namesOf(others)} 서버가 있습니다. 먼저 그 서버를 옮기세요.` : t("자동으로 정했던 랙이 없습니다."), true);
    return;
  }
  remember();
  rackDraft.places.set(rackPicked, { rack: auto.rack, start_u: auto.start_u, units: auto.units, pinned: false });
  afterChange(t`${labelOf(rackPicked)} 서버를 자동 위치로 돌렸습니다.`);
});

document.querySelector("#rackAutoAll").addEventListener("click", () => {
  remember();
  const missing = rackData.servers.map((server) => server.auto.rack).filter((id) => !rackNamed(id));
  if (missing.length) {
    rackDraft.racks = [...rackDraft.racks, ...rackData.racks.filter((rack) => missing.includes(rack.id))];
    rackDraft.racksChanged = true;
  }
  rackData.servers.forEach(({ name, auto }) => rackDraft.places.set(name, { rack: auto.rack, start_u: auto.start_u, units: auto.units, pinned: false }));
  afterChange(t("모든 서버를 자동 위치로 돌렸습니다. 이름은 그대로입니다."));
});

// --- racks in the edit mode ----------------------------------------------------------------------

function newRack() {
  const names = new Set(shownRacks().map(rackTitle));
  let number = 1;
  while (names.has(t`랙 ${number}`)) number += 1;
  return { id: `rack-${Date.now().toString(36)}${Math.random().toString(36).slice(2, 5)}`, name: `랙 ${number}`, units: 42, watts_max: 0, from: "saved" };
}

function fillRackForm() {
  if (!rackDraft) return;
  const form = document.querySelector("#rackForm");
  const rack = rackNamed(rackChosen) || rackDraft.racks[0];
  form.elements.rack.replaceChildren(...rackDraft.racks.map((item) => new Option(rackTitle(item), item.id)));
  form.elements.rack.value = rack.id;
  form.elements.name.value = rackTitle(rack);
  form.elements.units.value = rack.units;
  form.elements.watts.value = rack.watts_max || "";
  document.querySelector("#rackRemove").disabled = rackDraft.racks.length < 2 || shownServers().some((server) => server.rack === rack.id);
}

document.querySelector("#rackForm").elements.rack.addEventListener("change", (event) => chooseRack(event.target.value));

document.querySelector("#rackForm").addEventListener("submit", (event) => {
  event.preventDefault();
  const { rack, name, units, watts } = event.target.elements;
  const text = name.value.trim().replace(/\s+/g, " ");
  const top = Math.max(...shownServers().filter((server) => server.rack === rack.value).map((server) => server.start_u + server.units - 1), 0);
  if (!text) return rackNote(t("랙 이름을 적으세요."), true);
  if (rackDraft.racks.some((item) => item.id !== rack.value && rackTitle(item).toLowerCase() === text.toLowerCase())) return rackNote(t`${text}: 이미 있는 랙 이름입니다.`, true);
  if (Number(units.value) < top) return rackNote(t`${top}U까지 서버가 있어 그보다 낮출 수 없습니다.`, true);
  remember();
  rackDraft.racksChanged = true;
  rackDraft.racks = rackDraft.racks.map((item) => (item.id === rack.value ? { ...item, name: text === rackTitle(item) ? item.name : text, units: Number(units.value), watts_max: Number(watts.value) || 0 } : item));
  return afterChange(t`${text}: 랙 설정을 바꿨습니다.`);
});

document.querySelector("#rackAdd").addEventListener("click", () => {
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
  return label === name ? "" : label;
}

function nameProblem(name, text) {
  const label = cleanName(text, name).toLowerCase();
  if (!label) return "";
  const other = rackData.servers.find((server) => server.name !== name && [server.name, rackDraft.labels[server.name] || ""].some((used) => used.toLowerCase() === label));
  return other ? t`${text.trim()}: 이미 다른 서버(${other.name})가 쓰는 이름입니다.` : "";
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
  if (!rackDraft) {
    if (can("racks.arrange")) setText("#rackSummary", t("이름이나 위치를 바꾸려면 위에서 편집을 누르세요."));
    return false;
  }
  const input = nameForm.elements.label;
  nameForm.dataset.server = name;
  nameForm.hidden = false;
  input.value = rackDraft.labels[name] || name;
  input.placeholder = name;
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
  if (cleanName(text, name) === (rackDraft.labels[name] || "")) return;
  remember();
  setLabel(name, text);
  rackPicked = name;
  afterChange(rackDraft.labels[name] ? t`${name} 서버에 새 이름을 붙였습니다: ${rackDraft.labels[name]}.` : t`${name} 서버를 원래 이름으로 돌렸습니다.`);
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

document.querySelector("#rackSave").addEventListener("click", async () => {
  if (!rackDraft || rackSaving) return;
  rackSaving = true;
  rackNote(t("저장하는 중입니다."));
  drawRacks();
  const draft = rackDraft;
  try {
    const servers = shownServers();
    const data = await apiPost("/api/hardware/layout", {
      version: draft.version,
      racks: draft.racksChanged ? draft.racks.map((rack) => ({ id: rack.id, name: rack.name, units: rack.units, pdu_watts: rack.watts_max || 0 })) : null,
      servers: servers.map(({ name, rack, start_u, units, pinned }) => ({ name, rack, start_u, units, pinned })),
      labels: Object.fromEntries(servers.filter((server) => server.label !== server.name).map((server) => [server.name, server.label]))
    });
    if (rackDraft !== draft) return;
    rackData = data;
    rackDraft = null;
    drawRacks();
    setText("#rackSummary", t("저장했습니다. 다른 사람에게도 이 배치와 이름으로 보입니다."));
  } catch (error) {
    if (rackDraft === draft) rackNote(t`저장하지 못했습니다: ${error.message}`, true);
  } finally {
    rackSaving = false;
    if (rackDraft) drawRacks();
  }
});

window.addEventListener("rack-scene-ready", () => {
  document.querySelector("#rackNo3d").hidden = true;
  drawRacks();
});
