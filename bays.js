// The bays for the disks of a box: where each of them lies in its front, and a flat picture of them for the panel beside
// the racks. hardware3d.js draws the same places in 3D. Loaded before racks.js.

// How a disk can be, worst first, and its colour in the key below the picture.
const BAY_STATES = {
  failed: [t("고장"), TONE.failed], rebuild: [t("복구 중"), TONE.busy], warn: [t("주의"), TONE.warn], spare: [t("예비"), "#4a5f8d"],
  ok: [t("정상"), TONE.idle], unknown: [t("확인 안 됨"), TONE.other], empty: [t("빈 슬롯"), "#1a2235"]
};

// Whether a shape has a place for every bay.
const shapeFits = ({ groups }, count) => groups.flat().reduce((sum, length) => sum + length, 0) >= count;

// One rectangle [left, top, width, height] for every bay in the order of the slots, in shares of the field that all of
// them fill. All bays have the same size, so a row with fewer of them stands in the middle.
function bayPlaces(shape, count) {
  // A shape that is too small for all bays must not hide one of them. Then they lie in rows of twelve.
  const groups = shapeFits(shape, count) ? shape.groups : [Array(Math.ceil(count / 12)).fill(12)];
  const rows = groups.flat();
  const most = Math.max(...rows);
  const gap = Math.min(0.1 / most, 0.01);
  const wide = (1 - (most - 1) * gap) / most;
  // Between two rows is a tenth of a row, between two drawers half of one.
  const tall = 1 / (rows.length + 0.1 * (rows.length - groups.length) + 0.5 * (groups.length - 1));
  let top = 0;
  const places = groups.flatMap((group) => {
    const cells = group.map((length, row) => {
      const left = (1 - length * wide - (length - 1) * gap) / 2;
      return Array.from({ length }, (_, column) => [left + column * (wide + gap), top + row * 1.1 * tall, wide, tall]);
    });
    top += (group.length * 1.1 + 0.4) * tall;
    return shape.order === "column" ? cells[0].flatMap((_, column) => cells.map((row) => row[column])) : cells.flat();
  });
  return places.slice(0, count);
}

// Some disks hang straight on the mainboard. Then nobody knows their bays, and "called" is what they are found by.
const bayName = (bay) => (bay.called ? t`디스크 ${bay.called}` : t`슬롯 ${bay.slot}`);
const bayState = (bay) => (BAY_STATES[bay.state] ? bay.state : "unknown");

// What the label of a disk calls 16 TB has 16 000 000 000 000 bytes.
const diskSize = (bytes) => (bytes >= 1e12 ? `${(bytes / 1e12).toLocaleString(LOCALE, { maximumFractionDigits: 2 })} TB` : bytes ? `${Math.round(bytes / 1e9)} GB` : "");

function bayRows(bay) {
  const [state, color] = BAY_STATES[bayState(bay)];
  const facts = [
    { name: t("모델"), value: bay.model },
    { name: t("크기"), value: diskSize(bay.size) },
    { name: t("일련번호"), value: bay.serial },
    { name: t("수명"), value: Number.isFinite(bay.worn) ? t`${bay.worn}% 씀` : "" },
    { name: t("디스크 그룹"), value: bay.group },
    { name: t("장치"), value: bay.device },
    { name: t("온도"), value: Number.isFinite(bay.heat) ? `${Math.round(bay.heat)}°C` : "" }
  ];
  return [
    { name: t("상태"), value: Number.isFinite(bay.percent) ? `${state} ${Charts.format(bay.percent, "%")}` : state, color },
    ...(bay.why ? [{ name: fromServer(bay.why), value: "" }] : []),
    ...facts.filter(({ value }) => value)
  ];
}

// Draws the bays of a box as buttons. They stay between the calls, so new values change only what is new.
// onPick(slot) gets the number of the bay that was pressed, and "picked" is the number of the one to mark.
function drawBays(host, box, { onPick, picked = null } = {}) {
  const { shape, slots } = box;
  const form = JSON.stringify([shape, slots.map(({ slot }) => slot)]);
  if (host.bays?.form !== form || !host.contains(host.bays.field)) layBays(host, box, form);
  const { field, buttons, key } = host.bays;
  Object.assign(host.bays, { slots, onPick });
  slots.forEach((bay, index) => {
    markBay(buttons[index], "class", `bay ${bayState(bay)}`);
    markBay(buttons[index], "aria-label", [bayName(bay), ...bayRows(bay).map(({ name, value }) => `${name} ${value}`.trim())].join(", "));
    if (onPick) markBay(buttons[index], "aria-pressed", String(bay.slot === picked));
  });
  host.bays.tellAgain();
  const counts = Object.keys(BAY_STATES).map((state) => [state, slots.filter((bay) => bayState(bay) === state).length]).filter(([, count]) => count);
  // The tab key leads to the picked bay or to the worst one, and the arrow keys from there to all others.
  if (!field.contains(document.activeElement)) {
    stopAtBay(buttons, slots.indexOf(slots.find((bay) => bay.slot === picked) || slots.find((bay) => bayState(bay) === counts[0][0])));
  }
  const summary = counts.map(([state, count]) => `${BAY_STATES[state][0]} ${count}`).join(", ");
  markBay(field, "aria-label", `${box.name || box.model}: ${summary}`);
  if (key.dataset.summary === summary) return;
  key.dataset.summary = summary;
  key.innerHTML = counts.map(([state, count]) => `<span><i style="--tone: ${BAY_STATES[state][1]}"></i>${BAY_STATES[state][0]} <b>${count}</b></span>`).join("");
}

// Writes only what is new.
function markBay(element, name, value) {
  if (element.getAttribute(name) !== value) element.setAttribute(name, value);
}

const stopAtBay = (buttons, stop) => buttons.forEach((button, index) => markBay(button, "tabindex", index === stop ? "0" : "-1"));

function layBays(host, { shape, slots }, form) {
  const make = (tag, className, text = "") => Object.assign(document.createElement(tag), { className, textContent: text });
  const places = bayPlaces(shape, slots.length);
  const buttons = places.map((place, index) => {
    const button = make("button", "bay");
    button.type = "button";
    ["left", "top", "width", "height"].forEach((side, part) => { button.style[side] = `${(place[part] * 100).toFixed(3)}%`; });
    button.append(make("span", "", slots[index].called ? "" : slots[index].slot));
    return button;
  });
  const [, , wide, tall] = places[0] || [0, 0, 1, 1];
  const [front, field, key] = [make("div", `bay-front${shape.upright ? " upright" : wide > 0.15 ? " lying" : ""}`), make("div", "bay-field"), make("div", "bay-key")];
  front.style.setProperty("--wide", wide.toFixed(4));
  front.style.setProperty("--rows", (1 / tall).toFixed(3));
  front.style.setProperty("--digits", Math.max(...slots.map(({ slot }) => String(slot).length)));
  field.setAttribute("role", "toolbar");
  field.append(...buttons);
  front.append(field);
  host.replaceChildren(front, key);
  if (slots.some(({ called }) => called)) host.append(make("p", "bay-note", t("이 디스크들이 어느 슬롯에 꽂혀 있는지는 알 수 없습니다. 빼기 전에 디스크에 적힌 일련번호를 확인하세요.")));
  else if (!shape.sure || !shapeFits(shape, slots.length)) host.append(make("p", "bay-note", t("번호의 위치는 추정입니다. 디스크를 빼기 전에 장비에 적힌 번호나 일련번호를 확인하세요.")));
  host.bays = { form, field, places, buttons, key };
  Charts.hideTip();
  bindBays(host.bays);
}

function bindBays(bays) {
  const { field, places, buttons } = bays;
  const at = (event) => buttons.indexOf(event.target.closest(".bay"));
  let told = null;
  const show = (index, x, y) => {
    Charts.showTip(x, y, bayName(bays.slots[index]), bayRows(bays.slots[index]));
    told = { index, x, y, title: document.querySelector(".chart-tip-title") };
  };
  const showBeside = (index) => {
    const { right, top, height } = buttons[index].getBoundingClientRect();
    show(index, right, top + height / 2);
  };
  // An open tooltip gets the new values too, unless something else on the page has put its own words into it.
  bays.tellAgain = () => {
    if (told && document.querySelector(".chart-tip.shown .chart-tip-title") === told.title) show(told.index, told.x, told.y);
  };
  let touch = false;
  field.addEventListener("pointerdown", (event) => { touch = event.pointerType === "touch"; });
  field.addEventListener("pointermove", (event) => {
    if (event.pointerType === "touch") return;
    if (at(event) < 0) Charts.hideTip();
    else show(at(event), event.clientX, event.clientY);
  });
  field.addEventListener("pointerleave", Charts.hideTip);
  field.addEventListener("click", (event) => {
    const index = at(event);
    if (index < 0) return;
    bays.onPick?.(bays.slots[index].slot);
    if (!touch) return;
    // A finger cannot point without touching. What it touched stays explained until it touches the page again.
    showBeside(index);
    document.addEventListener("pointerdown", Charts.hideTip, { once: true });
  });
  field.addEventListener("focusin", (event) => {
    stopAtBay(buttons, at(event));
    if (event.target.matches(":focus-visible")) showBeside(at(event));
  });
  field.addEventListener("focusout", Charts.hideTip);
  field.addEventListener("keydown", (event) => {
    if (event.key === "Escape") Charts.hideTip();
    const way = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[event.key];
    if (!way) return;
    event.preventDefault();
    buttons[bayBeside(places, at(event), way)].focus();
  });
}

// The next bay in the direction of an arrow key: in the same row, or the closest one in the row above or below.
function bayBeside(places, from, [right, down]) {
  const [x, y] = places[from];
  let [next, least] = [from, Infinity];
  places.forEach(([left, top], index) => {
    const [ahead, aside] = right ? [(left - x) * right, Math.abs(top - y)] : [(top - y) * down, Math.abs(left - x)];
    if (ahead < 1e-6 || (right && aside > 1e-6)) return;
    const away = ahead * 100 + aside;
    if (away < least) [next, least] = [index, away];
  });
  return next;
}
