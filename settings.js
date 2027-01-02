// The screen "관리/설정": what needs attention, and every setting, without any code to type. The list on the left says how
// each part is doing, and the chosen part is on the right. Loaded before app.js, like racks.js.

const careData = {}; // the last answers of the server, by name
const careForms = {};
let carePage = "checks";
let careTurn = 0; // goes up with every change that is saved here
const careAsked = {}; // the questions that are on their way, by name
const careCame = {}; // when each answer came
const careLate = {}; // why the one after it did not come, while the old one stays on the screen

// --- pieces that every part uses --------------------------------------------------------------

const CARE_MARKS = { ok: "M6 12.500l4 4L18.500 8", warn: "M12 6v7.500M12 17.500v.01", bad: "M7.500 7.500l9 9M16.500 7.500l-9 9", todo: "M6.500 12h11M12 6.500v11", off: "M7 12h10" };
const careMark = (tone) => `<span class="care-mark ${tone}"><svg class="icon" viewBox="0 0 24 24" aria-hidden="true"><path d="${CARE_MARKS[tone]}"/></svg></span>`;
const manyNames = (names, most = 5) => (names.length > most ? t`${names.slice(0, most).join(", ")} 외 ${names.length - most}대` : names.join(", "));
const element = (id) => document.getElementById(id);

// Disks behind a RAID card that nobody can see through: at which servers, why that matters, and what to do.
const hiddenDisks = ({ servers, why, todo }) => ({
  tone: "todo", title: t`디스크를 볼 수 없는 서버 ${servers.length}대`, detail: `${manyNames(servers, 8)}. ${fromServer(why)} ${fromServer(todo)}`
});

// One line: how something is doing, in words, and a button that leads there.
function careRow({ tone, title, detail, go, after = "" }) {
  const [target, text] = go || [];
  return `
    <div class="care-row ${tone}">
      ${careMark(tone)}
      <div><strong>${escapeHtml(title)}</strong><small>${escapeHtml(detail)}</small></div>
      ${target ? `<button class="ghost-action" type="button" data-go="${target}">${text}</button>` : ""}
      ${after}
    </div>`;
}

function careVerdict(tone, title, detail, mark = careMark(tone)) {
  return `<div class="care-verdict ${tone}">${mark}<div><strong>${escapeHtml(title)}</strong><p>${escapeHtml(detail)}</p></div></div>`;
}

function careRing(part, whole) {
  const around = 2 * Math.PI * 34;
  return `<span class="care-ring"><svg viewBox="0 0 80 80" aria-hidden="true"><circle cx="40" cy="40" r="34"/>${part ? `<circle class="part" cx="40" cy="40" r="34" stroke-dasharray="${(around * part) / whole} ${around}"/>` : ""}</svg><b>${part}<small>/${whole}</small></b></span>`;
}

const written = new WeakMap();

// Writes only what is different, so that nothing closes or loses the keyboard while somebody looks at it. place: the element or its id
function put(place, html) {
  const box = typeof place === "string" ? element(place) : place;
  if (written.get(box) === html) return;
  const focused = box.contains(document.activeElement) ? document.activeElement.id : "";
  const open = [...box.querySelectorAll("details")].map((item) => item.open);
  written.set(box, html);
  box.innerHTML = html;
  box.querySelectorAll("details").forEach((item, index) => { item.open = !!open[index]; });
  if (focused) element(focused)?.focus({ preventScroll: true });
}

// The rows of a long table: [key, cells, class]. A row stays as long as that is there which it is about, and only cells that say something else are
// written. All of them again held a slow PC for a second. end: a last line about the rest.
const tableRows = new WeakMap(); // row -> { key, cells }

function putRows(table, rows, end = "") {
  const there = new Map();
  [...table.rows].forEach((line) => {
    const { key } = tableRows.get(line) || {};
    if (key === undefined || there.has(key)) line.remove();
    else there.set(key, line);
  });
  const lines = rows.map(([key, cells]) => {
    const line = there.get(key);
    if (!line || tableRows.get(line).cells.length !== cells.length) return null;
    there.delete(key);
    return line;
  });
  there.forEach((line) => line.remove());
  const fresh = document.createElement("tbody");
  fresh.innerHTML = rows.filter((_, index) => !lines[index]).map(([, cells]) => `<tr>${cells.join("")}</tr>`).join("");
  let next = fresh.firstElementChild;
  lines.forEach((line, index) => {
    if (line) return;
    lines[index] = next;
    next = next.nextElementSibling;
  });
  next = table.firstElementChild;
  rows.forEach(([key, cells, tone = ""], index) => {
    const line = lines[index];
    const before = tableRows.get(line)?.cells;
    if (before) cells.forEach((html, place) => { if (html !== before[place]) line.cells[place].outerHTML = html; });
    tableRows.set(line, { key, cells });
    if (line.className !== tone) line.className = tone;
    if (line === next) next = next.nextElementSibling;
    else table.insertBefore(line, next);
  });
  table.insertAdjacentHTML("beforeend", end);
}

// --- forms: what stands in them, and what the server has --------------------------------------

// What a form is made of:
//   data()        what the server says, as it is filled in with fill(data). read() is what stands in the form, as it is sent.
//   path, take    where it is saved, and what becomes of the answer. The server answers the same when two people changed the same thing.
//   after(answer, was)   what else happens when it is saved. was: the data from before.
// Only where the usual is not right:
//   from          the name of the answer (careData) that says why there is nothing to fill in
//   check()       what is wrong with it, in words, before anything is sent
//   pay, before   what is sent instead of read(), and what the form was filled with, in the same shape
//   onto          the data with other values of read() in it. refill(values): what fill does not show, such as a password that was just typed.
//   about, settle how a clash is said and settled (clash.js)
//   refused(error)   something else was in the way than a clash
function careForm(id, page, parts) {
  const form = element(id);
  const bar = document.createElement("div");
  bar.className = "save-bar";
  bar.hidden = true;
  bar.innerHTML = `<p role="status"></p><div class="clashes" hidden></div><button class="ghost-action" type="button"></button><button class="primary-action" type="submit">${t("저장")}</button>`;
  const end = form.querySelector(".dialog-actions");
  if (end) end.before(bar);
  else (form.querySelector("fieldset[data-manage]") || form).append(bar);
  const entry = {
    onto: (data, values) => ({ ...data, ...values }), pay: (values) => values, before: (values) => values, about: {}, settle: settleClash, ...parts,
    form, page, bar, id, source: "", saved: null, filled: null, clashes: [], busy: false, timer: 0
  };
  careForms[id] = entry;
  form.addEventListener("input", () => showChange(entry));
  form.addEventListener("change", () => showChange(entry));
  bar.querySelector(".clashes").addEventListener("change", ({ target }) => {
    const [clash, values] = [entry.clashes[target.dataset.clash], entry.read()];
    entry.settle(values, clash, clash[target.value]);
    showValues(entry, values);
  });
  bar.querySelector(".ghost-action").addEventListener("click", () => fillForm(entry, true));
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    if (isChanged(entry) && !entry.busy) saveForm(entry);
  });
}

function isChanged(entry) {
  if (entry.dialog && !entry.dialog.open) return false; // It was closed, and whoever closed it was asked.
  return entry.saved !== null && JSON.stringify(entry.read()) !== entry.saved;
}

// The answers come again every 15 seconds. What somebody is typing survives that.
function fillForm(entry, again = false) {
  const data = entry.data();
  const empty = data === undefined || data === null;
  entry.form.inert = empty; // What is typed now would be gone as soon as the answer is there.
  if (empty) {
    const failed = careData[entry.from]?.failed;
    if (failed) showChange(entry, t`설정을 불러오지 못했습니다: ${failed}`, "bad");
    return;
  }
  const source = JSON.stringify(data);
  if (!again && (source === entry.source || isChanged(entry))) return;
  Object.assign(entry, { source, filled: data });
  entry.fill(data);
  entry.saved = JSON.stringify(entry.read());
  setClashes(entry, []);
  if (again || !entry.timer) showChange(entry); // The answer after a save does not take "saved" away.
}

// Puts these values into the form. They count as typed.
function showValues(entry, values) {
  entry.fill(entry.onto(entry.data(), values));
  entry.refill?.(values);
}

function setClashes(entry, clashes) {
  entry.clashes = clashes;
  const box = entry.bar.querySelector(".clashes");
  box.hidden = !clashes.length;
  box.innerHTML = clashRows(entry.id, clashes, entry.about);
}

async function saveForm(entry) {
  const wrong = entry.check?.();
  if (wrong) return showChange(entry, wrong, "bad");
  const values = entry.read();
  const [sent, was, shown] = [JSON.stringify(values), entry.filled, JSON.parse(entry.saved)];
  entry.busy = true;
  showChange(entry, t("저장하는 중"));
  careTurn += 1; // An answer that is on its way was asked before this change.
  let answer;
  try {
    answer = await apiPost(entry.path, { ...entry.pay(values, shown, was), before: entry.before(shown, was) });
  } catch (error) {
    entry.busy = false;
    if (!error.answer?.clash) {
      entry.refused?.(error);
      return showChange(entry, error.message, "bad");
    }
    if (JSON.stringify(entry.read()) !== sent) return saveForm(entry); // Somebody typed on. The question is about what stands there now.
    return showClash(entry, values, error.answer);
  }
  careTurn += 1; // So was one that was asked while this was on its way.
  entry.busy = false;
  entry.take(answer);
  if (JSON.stringify(entry.read()) === sent) {
    fillForm(entry, true);
    showChange(entry, t("저장했습니다."), "ok");
    clearTimeout(entry.timer);
    entry.timer = setTimeout(() => { entry.timer = 0; showChange(entry); }, 4000);
  } else { // Somebody typed on while it was saved.
    Object.assign(entry, { saved: sent, filled: entry.data(), source: "" });
    setClashes(entry, []);
    showChange(entry, t("저장했습니다. 그 뒤에 적은 내용은 아직 저장하지 않았습니다."));
  }
  Promise.resolve(entry.after?.(answer, was)).catch(console.error); // It is saved, whatever else happens.
  return loadCare();
}

// The form is filled with what the other one saved, and then with everything that was typed here. Saving it again is a choice.
function showClash(entry, values, { clash, mine, now, detail }) {
  careTurn += 1;
  entry.take(now);
  fillForm(entry, true);
  showValues(entry, { ...values, ...mine });
  // A password does not come back from the server, only that one was "typed".
  const typed = (fields) => Object.fromEntries(Object.entries(fields).map(([field, value]) => [field, value === "typed" ? values[field] : value]));
  setClashes(entry, clash.map((item) => (item.at.length || !item.mine ? item : { ...item, mine: typed(item.mine) })));
  showChange(entry, fromServer(detail), "clash");
  entry.bar.scrollIntoView({ block: "nearest" });
}

// A form in a window of its own. What was typed there is not thrown away by one press beside it.
function careDialog(id, entry) {
  const dialog = entry.dialog = element(id);
  const stays = () => entry.busy || (isChanged(entry) && !window.confirm(t("저장하지 않은 내용이 있습니다. 버리고 닫을까요?")));
  dialog.addEventListener("cancel", (event) => { if (event.target === dialog && stays()) event.preventDefault(); });
  dialog.addEventListener("click", (event) => { if (event.target.closest("[data-close-dialog]") && stays()) event.stopPropagation(); }, true);
}

function showChange(entry, note = "", tone = "") {
  const [changed, clashes] = [isChanged(entry), entry.clashes.length > 0];
  entry.bar.hidden = !changed && !note && !clashes;
  entry.bar.className = `save-bar ${tone || (clashes ? "clash" : "")}`;
  entry.bar.querySelector("p").textContent = note || (!clashes ? t("저장하지 않은 내용이 있습니다.") : changed ? t("고른 뒤에 저장을 누르세요.") : t("다른 사람이 저장한 내용 그대로입니다. 더 할 일이 없습니다."));
  const [back, save] = entry.bar.querySelectorAll("button");
  back.textContent = changed ? t("되돌리기") : t("닫기");
  back.hidden = !changed && !clashes;
  save.hidden = !changed;
  [back, save].forEach((button) => { button.disabled = entry.busy; });
  const pages = new Set(Object.values(careForms).filter(isChanged).map((form) => form.page));
  document.querySelectorAll("[data-care]").forEach((item) => {
    item.classList.toggle("changed", pages.has(item.dataset.care));
    item.title = pages.has(item.dataset.care) ? t("저장하지 않은 내용이 있습니다.") : "";
  });
}

// A field with a button next to it, for a list. Enter adds as well, and does not save yet.
function addField(input, button, add) {
  const field = element(input);
  const addWhatIsThere = () => {
    if (field.value.trim()) return add();
    // The browser shows this at the field itself. It must not be in the way when the form is saved.
    field.setCustomValidity(t("먼저 이 칸에 적으세요."));
    return field.reportValidity();
  };
  ["input", "blur"].forEach((event) => field.addEventListener(event, () => field.setCustomValidity("")));
  element(button).addEventListener("click", addWhatIsThere);
  field.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" || event.isComposing) return;
    event.preventDefault();
    addWhatIsThere();
  });
}

const chip = (text, note = "") => `<span class="chip">${escapeHtml(text)}${note ? `<small>${escapeHtml(note)}</small>` : ""}<button type="button" data-remove="${escapeHtml(text)}" aria-label="${escapeHtml(t`${text} 빼기`)}">×</button></span>`;

window.addEventListener("beforeunload", (event) => {
  if (Object.values(careForms).some(isChanged)) event.preventDefault();
});

// --- what needs attention ---------------------------------------------------------------------

const CHECKS = {
  "nodes-up": {
    name: t("노드 상태"), go: ["view:nodes", t("노드 보기")],
    // of: "servers" where there is no Slurm that could say more about them.
    ok: ({ count, of, planned }) => (of && planned ? t`서버 ${count}대에 문제가 없습니다. 그중 ${planned}대는 계획된 작업 때문에 꺼져 있습니다.` : of ? t`서버 ${count}대가 모두 켜져 있습니다.` : planned ? t`노드 ${count}대에 문제가 없습니다. 그중 ${planned}대는 계획된 점검 중입니다.` : t`노드 ${count}대가 모두 정상입니다.`),
    warn: ({ wrong, of }) => (of ? t`꺼졌거나 답하지 않는 서버가 ${wrong.length}대 있습니다: ${manyNames(wrong)}` : t`꺼졌거나 점검 중인 노드가 ${wrong.length}대 있습니다: ${manyNames(wrong)}`),
    todo: () => t("Slurm에서 받은 노드 정보가 없습니다. Slurm을 쓰지 않으면 이 점검을 끄세요.")
  },
  "storage-up": {
    name: t("저장소 (Lustre)"), go: ["care:links", t("연결 보기")],
    ok: ({ count }) => t`저장소 서버 ${count}대에 문제가 없습니다.`,
    warn: ({ wrong }) => t`연결이 끊겼거나 제대로 답하지 않습니다: ${manyNames(wrong)}`
  },
  "services-fine": {
    name: t("서비스와 정기 작업"), go: ["care:services", t("서비스 보기")],
    ok: ({ count }) => t`서비스와 정기 작업 ${count}개에 문제가 없습니다.`,
    warn: ({ wrong }) => t`답하지 않거나 제때 끝나지 않은 것이 ${wrong.length}개 있습니다: ${someOf(wrong)}`,
    todo: () => t("확인하는 중입니다.")
  },
  "disks-fine": {
    name: t("디스크"), go: ({ state, missing }) => (state === "todo" && missing.length ? ["care:links", t("연결 보기")] : ["view:hardware:racks", t("랙에서 보기")]),
    ok: ({ count }) => t`디스크 ${count}개에 이상이 없습니다.`,
    warn: ({ wrong }) => t`고장 났거나 곧 고장 날 수 있는 디스크가 ${wrong.length}개 있습니다: ${someOf(wrong)}`,
    todo: ({ missing }) => (missing.length ? t`디스크가 고장 나도 알 수 없는 서버나 저장소 장비가 ${missing.length}대 있습니다: ${manyNames(missing)}` : t("연결된 저장소 장비와 서버에 디스크가 없습니다."))
  },
  "parts-fine": {
    name: t("서버 부품"), go: ["view:hardware:parts", t("부품 상태 보기")],
    ok: ({ count, noted }) => [t`서버 부품 ${count}개에 이상이 없습니다.`, notedParts(noted)].filter(Boolean).join(" "),
    warn: ({ wrong }) => t`고장 났거나 살펴볼 부품이 ${wrong.length}개 있습니다: ${someOf(wrong.map(fromServer))}`,
    todo: () => t("상태를 알려 주는 부품이 아직 없습니다.")
  },
  "prometheus-targets-up": {
    name: t("측정 프로그램"), go: ["care:links", t("연결 보기")],
    ok: ({ count, resting }) => (resting ? t`서버의 값을 보내 주는 프로그램 ${count}개에 문제가 없습니다. 그중 ${resting}개는 점검 중이거나 절전으로 꺼 둔 노드에 있어 지금은 답하지 않습니다.` : t`서버의 값을 보내 주는 프로그램 ${count}개가 모두 답합니다.`),
    warn: ({ wrong }) => t`값을 보내지 않는 서버가 ${wrong.length}대 있습니다: ${manyNames(wrong)}`,
    todo: ({ missing }) => (missing.length ? t`측정 프로그램이 아직 없는 서버가 ${missing.length}대 있습니다: ${manyNames(missing)}` : t("Prometheus에서 받은 값이 없습니다."))
  },
  "ipmi-visible": {
    name: t("전원과 온도 센서"), go: ["view:power", t("전력/온도 보기")],
    ok: ({ count, resting }) => (resting ? t`서버 ${count}대의 센서(IPMI)에 문제가 없습니다. 그중 ${resting}대는 점검 중이거나 절전으로 꺼 두어 지금은 답하지 않습니다.` : t`서버 ${count}대의 센서(IPMI)가 모두 답합니다.`),
    warn: ({ wrong, mend }) => (mend ? t("서버의 전력을 읽는 데 고칠 것이 있습니다. 전력/온도 화면의 알림에 자세히 나옵니다.") : t`센서(IPMI)가 답하지 않는 서버가 ${wrong.length}대 있습니다: ${manyNames(wrong)}`),
    todo: () => t("서버의 전력을 읽는 방법을 아직 정하지 않았습니다. 필요 없으면 이 점검을 끄세요.")
  },
  "versions-match": {
    name: t("서버 버전"), go: ["care:versions", t("버전 비교")],
    ok: ({ count }) => t`서버 ${count}대의 버전이 서로 맞습니다.`,
    warn: ({ wrong }) => t`버전이 다른 서버가 ${wrong.length}대 있습니다: ${manyNames(wrong)}`,
    todo: () => t("버전을 비교할 서버가 아직 없습니다.")
  },
  "warranty-valid": {
    name: t("장비 보증"), go: ["care:warranty", t("보증 보기")],
    ok: ({ next }) => t`가장 먼저 끝나는 보증은 ${next}까지입니다.`,
    warn: ({ wrong }) => t`보증이 끝났거나 곧 끝나는 장비가 ${wrong.length}대 있습니다: ${manyNames(wrong)}`,
    todo: () => t("보증이 끝나는 날을 아직 적지 않았습니다.")
  },
  "alerts-ready": {
    name: t("장애 알림"), go: ["care:alarms", t("알림 설정")], needs: "alerts.manage",
    ok: ({ people }) => (people ? t`장애가 나면 ${people}명에게 메일을 보냅니다.` : t("장애가 나면 알려 줍니다.")),
    warn: ({ partly, cut, lost, wrong }) => (lost.length && wrong[0] === lost[0] ? t`급한 장애인데 아무에게도 알리지 않는 종류가 있습니다: ${lost.map(fromServer).join(", ")}` : cut ? t("알림이 나가지 않는 상태입니다. 연결 확인이 두 번 실패했습니다.") : partly ? t("마지막 알림이 일부에게만 갔습니다.") : t("마지막 알림을 보내지 못했습니다.")),
    todo: () => t("장애가 나도 아직 아무에게도 알리지 않습니다.")
  },
  "login-private": {
    name: t("접속 암호화"), go: ["care:private", t("암호화 보기")],
    ok: ({ by }) => (by === "tunnel" ? t("SSH 터널로만 열리고, 터널이 비밀번호를 암호화합니다.") : by === "proxy" ? t("앞에 둔 프록시가 비밀번호를 암호화합니다.") : t("로그인 비밀번호가 암호화되어 오갑니다.")),
    warn: () => t("암호화를 켜지 못해 로그인 비밀번호가 암호화되지 않은 채 오갑니다."),
    todo: () => t("로그인 비밀번호가 암호화되지 않은 채 오갑니다.")
  },
  "audit-enabled": {
    name: t("변경 기록"), go: ["view:logs:changes", t("로그 보기")],
    ok: ({ last }) => (last ? t`누가 언제 무엇을 바꿨는지 적고 있습니다. 마지막 기록은 ${formatWhen(last)}입니다.` : t("아직 기록이 없습니다. 로그인하거나 설정을 바꾸면 적힙니다.")),
    warn: () => t("기록을 적을 수 없습니다. D-aquila가 설치된 디스크가 읽기 전용으로 바뀌었는지 확인하세요.")
  }
};
// What used to answer and is silent now.
const AWAY = { slurm: t("Slurm이 답하지 않습니다."), prometheus: t("Prometheus가 답하지 않습니다.") };
const CHECK_ORDER = ["warn", "todo", "unknown", "ok", "off"];
const checksIn = (state) => careData.admin.checks.filter((check) => check.state === state).length;

function drawChecks() {
  const { checks, failed } = careData.admin || {};
  if (!checks) {
    put("checkVerdict", careVerdict("off", failed ? t("점검하지 못했습니다") : t("점검하는 중"), failed || t("잠시만 기다리세요.")));
    return;
  }
  const [good, wrong, missing, unknown] = ["ok", "warn", "todo", "unknown"].map(checksIn);
  const all = good + wrong + missing + unknown;
  const [tone, title] = wrong ? ["warn", t`확인할 것이 ${wrong}가지 있습니다`] : missing ? ["todo", t`설정할 것이 ${missing}가지 남았습니다`]
    : unknown ? ["off", t`지금은 ${unknown}가지를 확인할 수 없습니다`] : ["ok", t("모두 정상입니다")];
  put("checkVerdict", careVerdict(tone, title, t`점검 ${all}가지 중 ${good}가지를 통과했습니다.`, careRing(good, all)));
  const rows = checks.slice().sort((a, b) => CHECK_ORDER.indexOf(a.state) - CHECK_ORDER.indexOf(b.state));
  put("checkRows", rows.map((check) => {
    const { name, go, needs, [check.state]: words } = CHECKS[check.id];
    const away = check.on && check.away;
    const detail = !check.on ? t("점검하지 않습니다.") : !away ? words(check) : check.state === "warn" ? AWAY[away] : `${AWAY[away]} ${t("그래서 지금은 확인할 수 없습니다.")}`;
    return careRow({
      tone: check.state === "unknown" ? "off" : check.state, title: name, detail, go: !check.on || (needs && !can(needs)) ? null : away ? ["care:links", t("연결 보기")] : typeof go === "function" ? go(check) : go,
      after: `<input class="switch" type="checkbox" role="switch" id="check-${check.id}" data-check="${check.id}" aria-label="${escapeHtml(t`${name} 점검하기`)}" ${check.on ? "checked" : ""} ${can("admin.manage") ? "" : "disabled"} />`
    });
  }).join("") + newKernels(careData.admin.kernels || []));
}

// Not one of the checks: many stay on their kernel on purpose, so it is only good to know.
const newKernels = (rows) => (rows.length ? careRow({
  tone: "off", title: t("새 커널"), detail: t`지금보다 새로운 커널이 설치된 서버가 ${rows.length}대 있습니다: ${manyNames(rows.map(({ label }) => label))}. 서버를 다시 켜면 바뀔 수 있습니다. 일부러 지금 커널을 쓰고 있으면 그대로 두어도 됩니다.`, go: ["care:versions", t("버전 비교")]
}) : "");

// Several may be pressed quickly. They are sent one after the other: of two at once, the older answer could come last and put back on the screen
// what was just changed. It is drawn when the last one is through, so that the ones that still wait stay as they were chosen.
let lastChange = Promise.resolve();
let changesWaiting = 0;

function changeAtOnce(control, before, path, payload) {
  control.disabled = true;
  careTurn += 1; // An answer that is on its way was asked before this change.
  changesWaiting += 1;
  lastChange = lastChange.then(async () => {
    let [answer, failed] = [null, null];
    try {
      answer = await apiPost(path, payload);
    } catch (error) {
      failed = error;
      Object.assign(control, before);
    }
    careTurn += 1; // So was one that was asked while this was on its way.
    careData.admin = answer || failed.answer?.now || careData.admin; // Where somebody else changed the same, the server says what stands there now.
    changesWaiting -= 1;
    control.disabled = false;
    if (!changesWaiting) drawCare();
    if (failed) alert(t`바꾸지 못했습니다: ${failed.answer?.clash ? t("그사이에 다른 사람이 바꿨습니다. 이제 바뀐 내용이 보입니다. 확인하고 다시 고르세요.") : failed.message}`);
  }).catch(console.error);
  return lastChange;
}

element("checkRows").addEventListener("change", ({ target }) => {
  if (target.dataset.check) changeAtOnce(target, { checked: !target.checked }, "/api/admin/check", { id: target.dataset.check, on: target.checked });
});

element("checkAgain").addEventListener("click", async ({ currentTarget: button }) => {
  button.disabled = true;
  await Promise.all([refreshData(), loadCare(true)]);
  button.disabled = false;
});

// --- versions ---------------------------------------------------------------------------------

const VERSION_NAMES = { kernel: t("Linux 커널"), os: t("운영체제"), nvidia_driver: t("GPU 드라이버"), slurm: "Slurm", bios: "BIOS", bmc: t("관리 보드(BMC) 펌웨어"), firmware: t("펌웨어") };
const othersOf = (row) => row.versions.flatMap((found) => found.wrong);
const groupOf = (row) => (row.kind === "kernel" || row.kind === "os" ? (row.model ? t("저장소 서버") : "") : row.model);

function versionCard(row, index) {
  const total = row.versions.reduce((sum, found) => sum + found.servers.length, 0);
  const others = othersOf(row).length;
  const known = row.versions.map((found) => found.version);
  const note = [groupOf(row), others ? t`${others}대가 다릅니다` : known.length > 1 ? t`서버 ${total}대, 버전 ${known.length}가지. 하는 일이 다른 서버라서 괜찮습니다.` : total > 1 ? t`${total}대가 모두 같습니다` : t`서버 ${total}대`].filter(Boolean).join(" · ");
  const here = row.kind === "kernel" ? (careData.admin.kernels || []).filter(({ label }) => row.versions.some(({ servers }) => servers.includes(label))) : [];
  const waits = [...new Set(here.map(({ version }) => version))].map((version) => `<p class="care-hint">${escapeHtml(t`새 커널 ${version} 설치됨. 다시 켜면 바뀔 수 있습니다: ${manyNames(here.filter((one) => one.version === version).map(({ label }) => label))}`)}</p>`).join("");
  const name = `${careMark(others ? "warn" : "ok")}<div><strong>${escapeHtml(VERSION_NAMES[row.kind])}</strong><small>${escapeHtml(note)}</small></div>`;
  if (known.length === 1 && !row.chosen) return `<section class="version-card"><header>${name}<b>${escapeHtml(known[0])}</b></header>${waits}</section>`;
  const options = [["", t("가장 많은 버전 (자동)")], ...(known.includes(row.chosen) || !row.chosen ? known : [row.chosen, ...known]).map((version) => [version, version])];
  const lines = row.versions.map(({ version, servers, wrong }) => {
    const right = !wrong.length;
    const named = right ? servers : wrong;
    const names = version === row.right && right ? "" : named.length > 6
      ? `<details><summary>${t`서버 ${named.length}대 보기`}</summary>${escapeHtml(named.join(", "))}</details>`
      : `<small>${escapeHtml(named.join(", "))}</small>`;
    return `<li class="${right ? "right" : "other"}"><span>${escapeHtml(version)}</span><i style="--part:${(servers.length / total) * 100}%"></i><b>${t`${servers.length}대`}</b>${names}</li>`;
  }).join("");
  return `
    <section class="version-card">
      <header>
        ${name}
        <label>${t("맞는 버전")}<select id="version-${index}" data-version="${index}" ${can("admin.manage") ? "" : "disabled"}>${options.map(([value, text]) => `<option value="${escapeHtml(value)}" ${value === row.chosen ? "selected" : ""}>${escapeHtml(text)}</option>`).join("")}</select></label>
      </header>
      <ul>${lines}</ul>
      ${known.includes(row.right) ? "" : `<p class="care-hint">${escapeHtml(t`아직 ${row.right} 버전인 서버가 없습니다.`)}</p>`}
      ${waits}
    </section>`;
}

function drawVersions() {
  const { versions, failed } = careData.admin || {};
  if (!versions) return put("versionList", careVerdict("off", failed ? t("확인할 수 없음") : t("확인하는 중"), failed || t("잠시만 기다리세요.")));
  // Where servers differ comes first.
  const cards = versions.map((row, index) => [othersOf(row).length ? 0 : 1, versionCard(row, index)]).sort((a, b) => a[0] - b[0]).map(([, card]) => card);
  return put("versionList", cards.join("") || careRow({
    tone: "todo", title: t("아직 버전 정보가 없습니다"), detail: t("측정 프로그램이 켜진 서버의 버전이 여기에 나옵니다."), go: ["care:links", t("연결 보기")]
  }));
}

element("versionList").addEventListener("change", ({ target }) => {
  const row = careData.admin.versions[target.dataset.version];
  changeAtOnce(target, { value: row.chosen }, "/api/admin/version", { kind: row.kind, model: row.model, version: target.value, before: { version: row.chosen } });
});

// --- warranties -------------------------------------------------------------------------------

function timeLeft(until) {
  if (!until) return ["off", t("날짜 없음")];
  const days = Math.round((new Date(`${until}T00:00`) - new Date().setHours(0, 0, 0, 0)) / 86400000);
  if (days < 0) return ["bad", t`${-days}일 지남`];
  if (days <= (careData.admin?.warranty?.soon ?? 90)) return ["warn", days ? t`${days}일 남음` : t("오늘까지")];
  const months = Math.floor(days / 30.44);
  return ["ok", months < 24 ? t`${months}개월 남음` : months % 12 ? t`${Math.floor(months / 12)}년 ${months % 12}개월 남음` : t`${months / 12}년 남음`];
}

const assetRow = (row, name, placeholder, last = "") => `
  <div class="asset-row" ${name}
    <input data-tag maxlength="80" spellcheck="false" value="${escapeHtml(row.tag)}" placeholder="${escapeHtml(placeholder)}" aria-label="${escapeHtml(t`${row.label} 서비스 태그`)}" />
    <input data-until type="date" value="${escapeHtml(row.until)}" aria-label="${escapeHtml(t`${row.label} 보증이 끝나는 날`)}" />
    <span class="time-left"></span>${last}
  </div>`;
const otherAsset = (row) => assetRow(row, `><input data-name maxlength="120" value="${escapeHtml(row.name)}" aria-label="${t("장비 이름")}" />`, t("관리 번호"),
  `<button class="icon-button" type="button" data-remove aria-label="${escapeHtml(t`${row.label} 빼기`)}">×</button>`);

// What was bought together usually ends together, so there is one date for all of a model.
function warrantyGroups(rows, open) {
  const models = new Map();
  rows.forEach((row) => {
    const key = `${row.gear ? "gear" : row.box ? "box" : row.storage ? "storage" : "server"} ${row.model}`;
    models.set(key, [...(models.get(key) || []), row]);
  });
  return [...models].map(([key, same]) => {
    const [{ model, label, box, storage, gear }] = same;
    const count = gear ? t`장비 ${same.length}대` : box ? t`저장소 장비 ${same.length}대` : storage ? t`저장소 서버 ${same.length}대` : t`서버 ${same.length}대`;
    return `
    <section class="asset-group">
      <div class="asset-head">
        <div><strong>${escapeHtml(model || (box || gear ? t("모델을 모르는 장비") : t("모델을 모르는 서버")))}</strong><small>${escapeHtml(same.length > 1 ? count : label)}</small></div>
        <label>${t("보증이 끝나는 날")}<input data-all type="date" /></label>
        <span class="time-left"></span>
      </div>
      <details data-model="${escapeHtml(key)}" ${open.has(key) ? "open" : ""}>
        <summary>${t("한 대씩 따로 적기")}</summary>
        <p class="asset-row asset-names" aria-hidden="true"><span>${t("장비")}</span><span>${t("서비스 태그")}</span><span>${t("보증이 끝나는 날")}</span></p>
        ${same.map((row) => assetRow(row, `data-asset="${escapeHtml(row.name)}"><strong>${escapeHtml(row.label)}</strong>`, row.serial || t("서비스 태그"))).join("")}
      </details>
    </section>`;
  }).join("");
}

// Whether somebody hears of it before a warranty ends.
function drawWarrantyNews() {
  const { alert_channels: channels, in_use: used, warranty_ways: ways } = careData.alarms || {};
  if (!channels) return put("warrantyNews", "");
  const names = (list) => list.map((name) => wayName(name)).join(", ");
  const on = channels.enabled_events.includes("warranty.ends");

  const broken = brokenAlarms(careData.alarms);
  const fine = ways.filter((name) => !broken.includes(name));
  const mine = can("alerts.manage"), go = mine && ["care:alarms", t("장애 알림 열기")];
  put("warrantyNews", careRow(
    fine.length ? { tone: "ok", title: t`끝나기 전에 미리 알립니다: ${names(fine)}`, detail: t("끝나기 90일, 30일, 7일 전과 끝나는 날 아침 9시에 한 번씩 보냅니다.") }
    : ways.length ? { tone: "bad", title: t`알림을 보내지 못하고 있습니다: ${names(ways)}`, detail: t("그래서 보증이 끝나기 전에도 알려 드릴 수 없습니다. 이유는 '장애 알림'에 나옵니다."), go }
    : {
      tone: "todo", title: t("끝나기 전에 알림을 받을 곳이 없습니다"), go,
      detail: !mine ? t("관리자가 '장애 알림'에서 켤 수 있습니다.")
        : !on ? t("'장애 알림'의 '무엇을 알릴까요?'에서 장비 보증 알림을 켜세요.")
        : used.length ? t("지금 켜진 알림은 급한 장애만 받습니다. '장애 알림'에서 메일을 켜거나 '모든 장애'로 바꾸세요.")
        : t("'장애 알림'에서 메일을 켜면 끝나기 90일, 30일, 7일 전과 끝나는 날에 미리 알려 드립니다.")
    }));
}

function fillWarranty({ servers, others }) {
  const open = new Set([...document.querySelectorAll("#warrantyServers details[open]")].map((box) => box.dataset.model));
  const [storage, devices, rest] = [(row) => row.storage, (row) => row.gear, (row) => !row.storage && !row.gear].map((wanted) => servers.filter(wanted));
  const part = (title, rows) => (rows.length ? `<h3>${title}</h3>${warrantyGroups(rows, open)}` : "");
  element("warrantyServers").innerHTML = warrantyGroups(rest, open) + part(t("저장소"), storage) + part(t("스위치와 전원 장치"), devices);
  element("warrantyOthers").innerHTML = others.map(otherAsset).join("");
  element("warrantyNew").value = "";
  showTimeLeft();
}

function showTimeLeft() {
  const show = (tag, [tone, text]) => {
    tag.className = `time-left ${tone}`;
    tag.textContent = text;
  };
  document.querySelectorAll("#warrantyForm .asset-row:not(.asset-names)").forEach((row) => show(row.querySelector(".time-left"), timeLeft(row.querySelector("[data-until]").value)));
  document.querySelectorAll("#warrantyForm .asset-group").forEach((group) => {
    const dates = new Set([...group.querySelectorAll("[data-until]")].map((input) => input.value));
    const all = group.querySelector("[data-all]");
    if (all !== document.activeElement) all.value = dates.size === 1 ? [...dates][0] : "";
    show(group.querySelector(".asset-head .time-left"), dates.size === 1 ? timeLeft([...dates][0]) : ["todo", t("장비마다 다름")]);
  });
}

function readWarranty() {
  const value = (row, field) => row.querySelector(`[data-${field}]`).value.trim();
  const typed = element("warrantyNew").value.trim();
  return {
    servers: [...document.querySelectorAll("#warrantyServers [data-asset]")].map((row) => ({ name: row.dataset.asset, tag: value(row, "tag"), until: value(row, "until") })),
    others: [...document.querySelectorAll("#warrantyOthers .asset-row")].map((row) => ({ name: value(row, "name"), tag: value(row, "tag"), until: value(row, "until") }))
      .concat(typed ? { name: typed, tag: "", until: "" } : []).filter((row) => row.name)
  };
}

element("warrantyForm").addEventListener("input", ({ target }) => {
  if ("all" in target.dataset) target.closest(".asset-group").querySelectorAll("[data-until]").forEach((input) => { input.value = target.value; });
  showTimeLeft();
}, true);

element("warrantyOthers").addEventListener("click", ({ target }) => {
  if (!("remove" in target.dataset)) return;
  target.closest(".asset-row").remove();
  showChange(careForms.warrantyForm);
});

addField("warrantyNew", "warrantyAdd", () => {
  const input = element("warrantyNew");
  const name = input.value.trim();
  if (!name) return input.focus();
  element("warrantyOthers").insertAdjacentHTML("beforeend", otherAsset({ name, label: name, tag: "", until: "" }));
  input.value = "";
  showTimeLeft();
  showChange(careForms.warrantyForm);
  return element("warrantyOthers").lastElementChild.querySelector("[data-until]").focus();
});

careForm("warrantyForm", "warranty", {
  from: "admin", data: () => careData.admin?.warranty, fill: fillWarranty, read: readWarranty,
  path: "/api/admin/warranty", take: (answer) => { careData.admin = answer; },
  onto: (data, { servers, others }) => {
    const typed = new Map(servers.map((row) => [row.name, row]));
    return { servers: data.servers.map((row) => ({ ...row, ...typed.get(row.name) })), others: others.map((row) => ({ label: row.name, ...row })) };
  },
  about: { names: { tag: t("서비스 태그"), until: t("보증이 끝나는 날") }, where: ([name]) => careData.admin.warranty.servers.find((row) => row.name === name)?.label || name },
  settle: (values, { at: [name] }, fields) => {
    const row = [...values.servers, ...values.others].find((item) => item.name === name);
    if (!fields) values.others = values.others.filter((item) => item.name !== name);
    else if (row) Object.assign(row, fields);
    else values.others.push({ name, tag: "", until: "", ...fields });
  }
});

// --- connections ------------------------------------------------------------------------------

function slurmLink() {
  const { commands, munge_sockets: munge = [] } = careData.links;
  const state = { title: "Slurm" };
  if (latestNodes.length) return { ...state, tone: "ok", detail: t`노드 ${latestNodes.length}대의 상태와 작업 목록을 받고 있습니다.` };
  if (!Object.values(commands).some(Boolean)) {
    const gone = careData.admin?.checks?.some((check) => check.on && check.away === "slurm");
    if (gone) return { ...state, tone: "bad", detail: t("전에 쓰던 Slurm 명령을 찾을 수 없습니다. Slurm을 지웠다면 하루 뒤에 저절로 목록에서 빠집니다. 바로 빼려면 아래 버튼을 누르세요.") };
    return { ...state, tone: "off", detail: t("이 서버에는 Slurm이 없습니다. 서버 상태와 그래프만 볼 수 있습니다.") };
  }
  const advice = munge.length ? t("서버에서 slurmctld가 켜져 있는지 확인하세요.") : t("서버에서 munge 서비스가 켜져 있는지 확인하세요.");
  return { ...state, tone: "bad", detail: `${latestNodeError || t("노드 정보가 오지 않습니다.")} ${advice}` };
}

// The file systems that many servers share. Nothing where there are none.
function storageLink() {
  const { filesystems = [], servers = [] } = latestStorage;
  if (!filesystems.length && !servers.length) return null;
  const state = { title: t("저장소 (Lustre)") };
  const cut = cutOff();
  if (latestStorage.last_answer) return { ...state, tone: "warn", detail: storageUnseen() };
  if (cut.length) return { ...state, tone: "bad", detail: t`이 서버에 연결(마운트)되어 있지 않은 저장소가 있습니다: ${manyNames(cut.map(folderOf))}` };
  const wrong = servers.filter((server) => isTroubled({ ...server, kind: "storage" }));
  if (wrong.length) return { ...state, tone: wrong.some((server) => server.state === "away") ? "bad" : "warn", detail: t`연결이 끊겼거나 제대로 답하지 않습니다: ${manyNames(wrong.map((server) => server.name))}` };
  if (servers.length && servers.every((server) => server.state === "unknown")) return { ...state, tone: "warn", detail: t("저장소 서버의 상태를 아직 읽지 못했습니다.") };
  return { ...state, tone: "ok", detail: t`저장소 서버 ${servers.length}대의 상태와 남은 공간을 받고 있습니다.` };
}

// Something that was taken away for good would be missed forever. Only what does not answer now can be let go.
const letGo = (name, title) => ((troubleAnswer?.problems || []).some((row) => row?.key === { slurm: "slurm.down:slurm", prometheus: "target.down:prometheus" }[name]) && can("admin.manage")
  ? careRow({ tone: "off", title: t`${title}, 이제 쓰지 않나요?`, detail: t("서버에서 지웠다면 목록에서 빼세요. 장애 알림이 끝나고, 다시 답하면 저절로 돌아옵니다."), after: `<button class="ghost-action" type="button" data-let-go="${name}">${t("목록에서 빼기")}</button>` }) : "");

function prometheusLink() {
  const { ready, problem } = careData.links.prometheus;
  const state = { title: "Prometheus" };
  if (!ready) return { ...state, tone: "bad", detail: fromServer(problem) || t("Prometheus가 답하지 않습니다.") };
  if (!latestTargets.length) return { ...state, tone: "warn", detail: t("Prometheus는 켜져 있지만 어느 서버의 값도 모으지 않습니다.") };
  const [silent, missing] = [silentTargets().length, missingTargets().length];
  if (silent) return { ...state, tone: "warn", detail: [t`값을 보내 주는 프로그램 ${latestTargets.length}개 중 ${silent}개가 답하지 않습니다.`, missing ? t`${missing}개는 아직 설치하지 않았습니다.` : ""].filter(Boolean).join(" ") };
  if (missing === latestTargets.length) return { ...state, tone: "todo", detail: t("서버의 값을 보내 주는 프로그램을 아직 설치하지 않았습니다. 아래 '지켜볼 서버'에 방법이 있습니다.") };
  if (missing) return { ...state, tone: "todo", detail: t`서버의 값을 보내 주는 프로그램 ${latestTargets.length - missing}개가 답합니다. ${missing}개는 아직 설치하지 않았습니다.` };
  return { ...state, tone: "ok", detail: t`서버의 값을 보내 주는 프로그램 ${latestTargets.length}개가 모두 답합니다.` };
}

function loginLink() {
  const auth = careData.links.auth;
  const state = { title: t("로그인", "name") };
  if (auth.mode === "disabled") return { ...state, tone: "off", detail: t("로그인 없이 쓰도록 설치했습니다. 이 주소에 접속할 수 있는 사람은 누구나 볼 수 있습니다.") };
  if (auth.pam_available) return { ...state, tone: "ok", detail: installed.admins_only ? t("서버의 계정으로 로그인합니다. 역할을 받은 사람만 들어올 수 있습니다.") : t("서버의 계정으로 로그인합니다. 서버에 연결된 LDAP, AD 계정도 됩니다.") };
  if (auth.shadow_fallback_available) return { ...state, tone: "warn", detail: t("서버의 PAM을 쓸 수 없어 로컬 계정만 로그인할 수 있습니다. 서버에 python3가 있는지 확인하세요.") };
  return { ...state, tone: "bad", detail: t("서버의 PAM을 쓸 수 없습니다. 서버에 python3가 있는지, 컨테이너에 /host가 연결됐는지 확인하세요.") };
}

// The disks: how many somebody tells about, and which of the storage arrays do not.
function diskLink() {
  const { arrays, found, hidden } = careData.links.disks;
  const { count: quiet = 0, at = [] } = latestDisks.silent || {};
  const state = { title: t("디스크") };
  const wrong = arraysInTrouble();
  if (wrong.length) return { ...state, tone: "warn", detail: t`상태를 알려 주지 않는 저장소 장비가 있습니다: ${manyNames(wrong)}` };
  if (!latestDisks.count && hidden.length) return { ...state, tone: "todo", detail: t("아직 상태를 볼 수 있는 디스크가 없습니다. 이유와 할 일은 아래에 있습니다.") };
  if (!latestDisks.count) return { ...state, tone: "todo", detail: t("디스크가 고장 나면 랙 그림에서 그 디스크만 붉게 보여 줄 수 있습니다. 저장소 장비는 아래에서 더하고, 서버의 디스크는 서버에 측정 프로그램을 설치하면 나옵니다.") };
  const servers = new Set([...found.bmc, ...found.server]).size;
  const parts = [found.array.length && t`저장소 장비 ${found.array.length}대`, servers && t`서버 ${servers}대`].filter(Boolean);
  if (latestDisks.unseen) return { ...state, tone: "warn", detail: t`디스크 ${latestDisks.count}개의 상태를 지금은 알 수 없습니다. D-aquila가 설치된 서버가 너무 바쁘지 않은지, 멈춘 디스크가 없는지 확인하세요.` };
  if (quiet) return { ...state, tone: "warn", detail: t`디스크 ${latestDisks.count}개 가운데 ${quiet}개는 지금 어떤지 알 수 없습니다. 소식이 끊긴 곳: ${manyNames(at)}` };
  return { ...state, tone: hidden.length ? "todo" : "ok", detail: t`디스크 ${latestDisks.count}개의 상태를 받고 있습니다. (${parts.join(", ")})` };
}

const arraysInTrouble = () => ["refused", "silent", "without"].flatMap((state) => careData.links.disks.arrays[state]);

function drawDiskLink() {
  const { arrays, boards, typed, hidden, unread, old } = careData.links.disks;
  const words = (name) => (arrays.refused.includes(name) ? ["bad", t("로그인을 거절합니다. 계정과 비밀번호를 확인하세요.")]
    : arrays.silent.includes(name) ? ["bad", t("답하지 않습니다. 장비가 켜져 있는지, 관리 주소가 맞는지 확인하세요.")]
    : arrays.without.includes(name) ? ["warn", t("이 장비는 디스크 상태를 알려 주지 않습니다.")] : ["ok", ""]);
  const names = [...typed.map((row) => row.name), ...arraysInTrouble().filter((name) => !typed.some((row) => row.name === name))];
  const rows = names.map((name) => {
    const [[tone, problem], row] = [words(name), typed.find((item) => item.name === name)];
    return careRow({
      tone, title: name, detail: problem || row.address,
      after: row && can("admin.manage") ? `<button class="ghost-action" type="button" data-array="${escapeHtml(name)}">${t("빼기")}</button>` : ""
    });
  });
  rows.push(...hidden.map((row) => careRow(hiddenDisks(row))));
  // The same accounts read the power. Some of them may do that and nothing else.
  if (boards.refused.length) rows.push(careRow({ tone: "off", title: t("서버의 관리 보드 (iDRAC, iLO 등)"), detail: t`디스크를 읽으려면 계정에 웹 로그인 권한이 더 필요합니다: ${manyNames(boards.refused)}` }));
  if (boards.silent.length) rows.push(careRow({ tone: "off", title: t("서버의 관리 보드 (iDRAC, iLO 등)"), detail: t`답하지 않습니다. 관리 보드의 주소와 네트워크를 확인하세요: ${manyNames(boards.silent)}` }));
  rows.push(...[arrays, boards].filter((asked) => asked.state === "open").map(({ file }) => careRow({ tone: "bad", title: file, detail: t("다른 사람도 읽을 수 있는 파일이라 비밀번호를 읽지 않았습니다. 파일 권한을 600으로 바꾸세요.") })));
  // An exporter from before D-aquila looked at disks. Those that have none at all stand below, at the servers that are watched.
  const without = new Set(serversToEquip());
  const bare = unread.filter((name) => !without.has(name) && !old.includes(name));
  if (bare.length) rows.push(careRow({
    tone: "todo", title: t`디스크와 서비스를 읽는 프로그램을 새로 설치할 서버 ${bare.length}대`,
    detail: t`${manyNames(bare, 8)}. 이 프로그램이 없으면 고장 난 디스크, RAID 컨트롤러 뒤에 가려진 디스크, 멈춘 서비스를 알려 드리지 못합니다. D-aquila가 설치된 서버에서 다음 명령을 한 번 더 실행하세요.`
  }) + deployCommand(bare));
  if (old.length) rows.push(careRow({
    tone: "todo", title: t`디스크와 서비스를 읽는 프로그램이 예전 것인 서버 ${old.length}대`,
    detail: t`${manyNames(old, 8)}. 전처럼 지켜보고 있지만, 새로 알아보게 된 고장과 이상 징후는 이 서버에서는 알려 드리지 못합니다. D-aquila가 설치된 서버에서 다음 명령을 실행하면 새것으로 바뀝니다.`
  }) + deployCommand(old) + deployNote());
  put("diskLink", careRow(diskLink()) + rows.join(""));
}

const allLinks = () => [slurmLink(), storageLink(), diskLink(), gearLink(), prometheusLink(), loginLink()].filter(Boolean);

const TARGET_KINDS = [[/dcgm|gpu|nvidia|amd|xpu/i, "GPU"], [/ipmi|bmc|redfish/i, t("전원과 온도")], [/node/i, t("서버 상태")], [/^prometheus$/i, "Prometheus"]];

const SILENT_REASONS = [
  [/deadline|time(?:d )?out/i, t("시간 안에 답하지 않습니다")], [/refused/i, t("꺼져 있거나 막혀 있습니다")],
  [/no such host|server misbehaving/i, t("서버 이름을 찾을 수 없습니다")], [/no route|unreachable/i, t("서버에 연결할 수 없습니다")]
];
const wordFor = (list, text) => list.find(([pattern]) => pattern.test(text || ""))?.[1];
const kindOf = (target) => wordFor(TARGET_KINDS, target.job) || target.job;

// The programs by what they tell, because their own names say little.
function targetTiles() {
  const kinds = new Map();
  latestTargets.forEach((target) => kinds.set(kindOf(target), [...(kinds.get(kindOf(target)) || []), target]));
  const tiles = [...kinds].map(([name, targets]) => {
    const quiet = targets.filter((target) => target.health !== "up");
    const tone = !quiet.length ? "ok" : quiet.some((target) => target.answered !== false) ? "warn" : "todo";
    return `<div class="link-tile ${tone}"><span>${escapeHtml(name)}</span><strong>${targets.length - quiet.length}<small>/${targets.length}</small></strong></div>`;
  });
  const silent = [...silentTargets(), ...missingTargets()];
  const why = (target) => (target.answered === false ? t("아직 설치하지 않았습니다") : wordFor(SILENT_REASONS, target.lastError) || target.lastError);
  return `
    ${tiles.length ? `<div class="link-tiles">${tiles.join("")}</div>` : ""}
    ${silent.length ? `<details class="advanced-fields"><summary>${t`값을 보내지 않는 프로그램 ${silent.length}개 보기`}</summary>${silent.map((target) => `<div class="config-row" title="${escapeHtml(target.lastError)}"><strong>${escapeHtml(target.instance)}</strong><span>${escapeHtml([kindOf(target), why(target)].filter(Boolean).join(": "))}</span></div>`).join("")}</details>` : ""}`;
}

function drawLinks() {
  if (!careData.links?.auth) {
    const { failed } = careData.links || {};
    put("linkVerdict", careVerdict("off", failed ? t("연결을 확인하지 못했습니다") : t("확인하는 중"), failed || t("잠시만 기다리세요.")));
    return;
  }
  const [links, storage] = [allLinks(), storageLink()];
  const wrong = links.filter((link) => ["warn", "bad"].includes(link.tone));
  put("linkVerdict", wrong.length
    ? careVerdict(wrong.some((link) => link.tone === "bad") ? "bad" : "warn", t`${wrong.map((link) => link.title).join(", ")}: 확인이 필요합니다`, t("아래에 이유와 할 일이 적혀 있습니다."))
    : careData.links.disks.hidden.length ? careVerdict("todo", t("볼 수 없는 디스크가 있습니다"), t("연결은 모두 정상입니다. 아래 '디스크'에 이유와 할 일이 적혀 있습니다."))
    : careVerdict("ok", t("모두 잘 연결되어 있습니다"), t("값이 15초마다 새로 들어옵니다.")));
  put("slurmLink", careRow(slurmLink()) + letGo("slurm", "Slurm"));
  element("storageLink").hidden = !storage;
  // One that is gone for good would be missed forever.
  put("storageLink", storage ? careRow(storage) + cutOff().map((item) => careRow({
    tone: "off", title: folderOf(item), detail: t("이제 쓰지 않는 저장소라면 목록에서 지우세요. 저장소에 있는 파일은 그대로입니다."),
    after: can("admin.manage") ? `<button class="ghost-action" type="button" data-forget="${escapeHtml(item.name)}">${t("목록에서 지우기")}</button>` : ""
  })).join("") : "");
  drawDiskLink();
  drawGearLink();
  // The one of D-aquila itself is not taken away, it has to be mended.
  put("prometheusLink", careRow(prometheusLink()) + (careData.watched?.read === false ? letGo("prometheus", "Prometheus") : "") + targetTiles()
    + keptRow(careData.links.prometheus.kept, installed.collects && careData.watched?.read === true && can("admin.manage")));
  put("loginLink", careRow(loginLink()));
  put("ondemandLink", careRow({ title: "Open OnDemand", ...(installed.ondemand_url
    ? { tone: "ok", detail: t("위쪽의 '작업 제출' 버튼이 이 주소를 엽니다.") }
    : { tone: "todo", detail: t("작업 제출, 파일, Jupyter는 Open OnDemand에 맡깁니다. 주소를 적으면 위쪽에 '작업 제출' 버튼이 생깁니다.") }) }));
  const { commands, auth, runtime, prometheus } = careData.links;
  const facts = [
    [t("설치 방식"), onlyWatches() ? t("관제 전용") : t("전체", "mode")],
    [t("로그인 유지 시간"), t`${Math.round(auth.session_seconds / 360) / 10}시간`],
    ...(auth.pam_service ? [[t("로그인을 확인하는 PAM 설정"), `/etc/pam.d/${auth.pam_service}`]] : []),
    [t("Prometheus 주소"), prometheus.url],
    [t("디스크 사용량을 재는 폴더"), runtime.disk_path],
    [t("명령의 답을 기다리는 시간"), t`${runtime.command_timeout}초`],
    ...Object.entries(commands).map(([name, path]) => [t`${name} 명령`, path || t("없음")])
  ];
  put("techFacts", facts.map(([name, value]) => `<div class="config-row"><span>${escapeHtml(name)}</span><strong>${escapeHtml(value)}</strong></div>`).join(""));
  // Another Prometheus than the one of D-aquila does not know these lists, and changing them would do nothing.
  const elsewhere = careData.watched?.read === false;
  put("watchedNote", elsewhere ? careRow({ tone: "off", title: t("다른 Prometheus가 지켜보고 있습니다"), detail: t("D-aquila는 이 서버에서 원래 쓰던 Prometheus의 값을 읽고 있습니다. 지켜볼 서버는 그 Prometheus의 설정 파일에서 더하고 뺍니다.") }) : "");
  element("watchedNote").hidden = !elsewhere;
  element("watchedForm").hidden = elsewhere;
  const missing = elsewhere ? [] : serversToEquip();
  element("watchedMissing").hidden = !missing.length;
  put("watchedMissing", missing.length ? howToEquip(missing) : "");
  if (watched.node_targets) drawWatched(); // Slurm may have found a node since.
  ["addressForm", "ondemandForm", "watchedForm"].forEach((id) => fillForm(careForms[id]));
}

// The servers whose graphs only need a program there. For the sensors (IPMI) every site has its own way.
const serversToEquip = () => [...new Set(missingTargets().filter((target) => !/ipmi/i.test(target.job)).map((target) => serverPart(target.instance)))];

// This takes a login to each of the servers, which a page must not have. So it is one line for the terminal.
const deployCommand = (names) => `
  <div class="command"><code>cd /opt/d-aquila && sudo bash scripts/setup-exporters.sh deploy ${escapeHtml(foldServers(names))}</code><button class="ghost-action" type="button" data-copy>${t("복사")}</button></div>`;
const deployNote = () => `
  <p class="care-hint">${t("이 서버에서 그 서버들로 비밀번호 없이 SSH 접속이 되어야 합니다. 디스크 없이 이미지로 부팅하는 노드는 이미지에도 넣어야 다시 켠 뒤에 남아 있습니다.")}</p>`;
const howToEquip = (names) => careRow({
  tone: "todo", title: t`측정 프로그램이 아직 없는 서버 ${names.length}대`,
  detail: t`${manyNames(names, 8)}. D-aquila가 설치된 서버에서 다음 명령을 실행하면 설치되고, 1분 안에 그래프에 나옵니다.`
}) + deployCommand(names) + deployNote();

// Without https a page may not use the clipboard by itself. What is selected can always be copied.
function copyBeside(button) {
  getSelection().selectAllChildren(button.previousElementSibling);
  button.textContent = document.execCommand("copy") ? t("복사했습니다") : t("Ctrl+C를 누르세요");
  setTimeout(() => { button.textContent = t("복사"); }, 3000);
}
element("watchedMissing").addEventListener("click", ({ target }) => {
  if ("copy" in target.dataset) copyBeside(target);
});

element("storageLink").addEventListener("click", async ({ target }) => {
  const name = target.dataset.forget;
  if (!name || !window.confirm(t`${name} 저장소를 목록에서 지울까요? 다시 연결하면 저절로 돌아옵니다.`)) return;
  target.disabled = true;
  try {
    latestStorage = await apiPost("/api/storage/forget", { name });
    // Its servers leave with it, except those that hold a part of another file system.
    latestOthers = latestOthers.filter((server) => server.kind !== "storage" || latestStorage.servers.some((other) => other.name === server.name));
    drawCare();
  } catch (error) {
    alert(t`지우지 못했습니다: ${error.message}`);
  }
  target.disabled = false;
});

["slurmLink", "prometheusLink"].forEach((id) => element(id).addEventListener("click", async ({ target }) => {
  const name = target.dataset.letGo;
  if (!name || !window.confirm(t("정말 이제 쓰지 않나요? 잠깐 멈춘 것이라면 그대로 두세요."))) return;
  target.disabled = true;
  try {
    await apiPost("/api/programs/forget", { name });
    target.textContent = t("뺐습니다. 1분 안에 바뀝니다");
  } catch (error) {
    alert(t`빼지 못했습니다: ${error.message}`);
    target.disabled = false;
  }
}));

element("diskLink").addEventListener("click", async ({ target }) => {
  if ("copy" in target.dataset) return copyBeside(target);
  const name = target.dataset.array;
  if (!name || !window.confirm(t`저장소 장비를 목록에서 뺄까요? ${name}`)) return;
  target.disabled = true;
  try {
    const disks = await apiPost("/api/storage/arrays/remove", { name });
    careTurn += 1; // An answer that is on its way was asked before this change.
    careData.links.disks = disks;
    await refreshData();
    drawCare();
  } catch (error) {
    alert(t`빼지 못했습니다: ${error.message}`);
  }
  target.disabled = false;
});

element("arrayForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const say = (text, tone = "") => Object.assign(element("arrayResult"), { textContent: text, className: `care-hint ${tone}` });
  const [name, address, second, username] = ["arrayName", "arrayAddress", "arraySecond", "arrayUser"].map((id) => element(id).value.trim());
  const password = element("arrayPassword").value;
  if (![name, address, username, password].every(Boolean)) return say(t("이름, 관리 주소, 계정, 비밀번호를 모두 적으세요."), "bad");
  form.querySelector("[type=submit]").disabled = true;
  say(t("장비에 연결하고 있습니다. 10초쯤 걸릴 수 있습니다."));
  try {
    const disks = await apiPost("/api/storage/arrays", { name, address, second, username, password });
    careTurn += 1; // An answer that is on its way was asked before this change.
    careData.links.disks = disks;
    form.reset();
    say(t`연결했습니다: ${name}. 하드웨어 화면의 랙에서 디스크를 볼 수 있습니다.`, "ok");
    await refreshData();
    drawCare();
  } catch (error) {
    say(error.message, "bad");
  }
  form.querySelector("[type=submit]").disabled = false;
  return undefined;
});

// Nobody has to type the http:// in front.
function typedAddress(id, scheme) {
  const typed = element(id).value.trim();
  return !typed || typed.includes("://") ? typed : `${scheme}://${typed}`;
}

const ADDRESS = { onto: (_, { url }) => url, about: { names: { url: t("주소") } } };

careForm("addressForm", "links", {
  ...ADDRESS, from: "links", data: () => careData.links?.prometheus?.url, fill: (url) => { element("prometheusAddress").value = url; }, read: () => ({ url: typedAddress("prometheusAddress", "http") }),
  path: "/api/prometheus/address", take: ({ url }) => { careData.links.prometheus.url = url; }
});

careForm("ondemandForm", "links", {
  ...ADDRESS, data: () => installed.ondemand_url || "", fill: (url) => { element("ondemandUrl").value = url; }, read: () => ({ url: typedAddress("ondemandUrl", "https") }),
  path: "/api/ondemand",
  take: ({ ondemand_url: url }) => {
    installed.ondemand_url = url;
    showSubmitButtons(!element("openSubmit").hidden);
  }
});

const WATCHED = [
  ["node_targets", t("서버 상태"), t("CPU, 메모리, 디스크, 네트워크를 봅니다. 서버에 node_exporter가 켜져 있어야 합니다."), () => true],
  ["dcgm_targets", "GPU", t("GPU 사용률, 온도, 전력을 봅니다. 서버에 GPU 측정 프로그램이 켜져 있어야 합니다. NVIDIA는 dcgm-exporter, AMD는 device-metrics-exporter(gpu01:5000처럼 포트까지), Intel은 XPU Manager입니다."), (node) => Number(node.gpu_total) > 0],
  ["ipmi_targets", t("전원과 온도"), t("서버 전체의 전력과 흡기 온도를 봅니다. 이미 ipmi_exporter를 쓰고 있을 때만 적으세요."), null]
];
let watched = {};

const serverPart = (target) => target.replace(/:\d+$/, "");
const watchedName = (key, target) => (target.endsWith(`:${careData.watched.ports[key]}`) ? serverPart(target) : target);
const missingNodes = (key, wanted) => {
  const there = new Set(watched[key].map(serverPart));
  return wanted ? latestNodes.filter((node) => wanted(node) && ![node.name, node.hostname, node.addr].some((name) => there.has(name))) : [];
};

function fillWatched({ prometheus }) {
  watched = { ...prometheus };
  element("watchedLists").innerHTML = WATCHED.map(([key, name, help]) => `
    <section class="watched-list" data-watched="${key}">
      <h4>${name}</h4>
      <p class="care-hint">${help}</p>
      <div class="chips"></div>
      <div class="add-row">
        <input id="add-${key}" spellcheck="false" placeholder="${t("서버 이름이나 IP 주소, 예: gpu[01-20], nas1")}" aria-label="${escapeHtml(t`${name}: 서버 이름 또는 IP 주소`)}" aria-describedby="about-${key}" />
        <button class="ghost-action" type="button" id="add-button-${key}">${t("추가")}</button>
      </div>
      <p class="care-hint" id="about-${key}" role="status"></p>
      <button class="ghost-action add-missing" type="button" data-missing hidden></button>
    </section>`).join("");
  WATCHED.forEach(([key]) => {
    const input = element(`add-${key}`);
    const say = () => {
      const [tone, text] = aboutTyped(input.value);
      Object.assign(element(`about-${key}`), { textContent: text, className: `care-hint ${tone}` });
      return tone !== "bad";
    };
    addField(input.id, `add-button-${key}`, () => {
      if (say()) {
        watch(key, unfoldServers(input.value).names);
        input.value = "";
        say();
      }
      input.focus();
      showChange(careForms.watchedForm);
    });
    input.addEventListener("input", say);
    // A list out of a file has one name on a line, and the field would glue them together.
    input.addEventListener("paste", (event) => {
      const text = event.clipboardData.getData("text").trim();
      if (!/[\r\n]/.test(text)) return;
      event.preventDefault();
      document.execCommand("insertText", false, text.replace(/\s*[\r\n]+\s*/g, ", "));
    });
  });
  drawWatched();
}

const withPort = (key, name) => (/:\d+$/.test(name) ? name : `${name}:${careData.watched.ports[key]}`);

function watch(key, names) {
  watched = { ...watched, [key]: [...new Set([...watched[key], ...names.map((name) => withPort(key, name))])] };
  drawWatched();
}

function drawWatched() {
  WATCHED.forEach(([key, , , wanted]) => {
    const box = document.querySelector(`[data-watched="${key}"]`);
    const [chips, html] = [box.querySelector(".chips"), watched[key].map((target) => chip(watchedName(key, target))).join("") || `<p class="care-hint">${t("아직 없습니다.")}</p>`];
    if (written.get(chips) !== html) chips.innerHTML = html;
    written.set(chips, html);
    const missing = missingNodes(key, wanted);
    box.querySelector("[data-missing]").hidden = !missing.length;
    box.querySelector("[data-missing]").textContent = t`빠진 Slurm 노드 ${missing.length}대 넣기`;
  });
}

element("watchedLists").addEventListener("click", ({ target }) => {
  const key = target.closest("[data-watched]")?.dataset.watched;
  if (target.dataset.remove) watched = { ...watched, [key]: watched[key].filter((item) => watchedName(key, item) !== target.dataset.remove) };
  else if ("missing" in target.dataset) watch(key, missingNodes(key, WATCHED.find(([name]) => name === key)[3]).map((node) => node.name));
  else return;
  drawWatched();
  showChange(careForms.watchedForm);
});

careForm("watchedForm", "links", {
  // Nodes that came in by themselves since the lists were shown are not taken out again: the server compares with what the form was filled with.
  from: "watched", data: () => (careData.watched?.prometheus ? careData.watched : undefined), fill: fillWatched,
  read: () => Object.fromEntries(WATCHED.map(([key]) => {
    const typed = element(`add-${key}`)?.value.trim();
    const { names, wrong, many } = unfoldServers(typed || "");
    return [key, [...new Set([...(watched[key] || []), ...(wrong || many ? [typed] : names.map((name) => withPort(key, name)))])]]; // The server says what is wrong.
  })),
  path: "/api/prometheus/config", take: (answer) => { careData.watched = answer; }
});

// --- alarms -----------------------------------------------------------------------------------

const CHANNEL_NAMES = { mail: t("메일"), teams: "Teams", telegram: t("텔레그램"), slack: "Slack", webhook: t("다른 프로그램"), alive: t("살아 있다는 신호") };
// Where to look after a test.
const ARRIVED = {
  mail: t("도착했는지 확인하세요. 안 보이면 스팸함도 보세요."), teams: t("Teams에 올라왔는지 확인하세요. 없으면 Teams의 '워크플로'에서 실행 기록을 보세요."), telegram: t("대화방에 왔는지 확인하세요."),
  slack: t("채널에 올라왔는지 확인하세요."), webhook: t("받는 프로그램에서 확인하세요."), alive: t("신호를 받는 곳의 화면에서 확인하세요.")
};
const PROBLEM_NOTES = {
  "node.down": t("노드가 답하지 않거나, Slurm이 노드가 꺼졌다고 할 때"),
  "node.drain": t("관리자나 Slurm이 노드를 쉬게 했을 때"),
  "slurm.down": t("작업을 나눠 주는 Slurm이 답하지 않을 때"),
  "server.down": t("Slurm을 쓰지 않는 서버가 꺼졌거나 네트워크가 끊겼을 때"),
  "service.failed": t("돌고 있던 서비스가 오류로 멈추거나 꺼졌을 때. 로그인, Slurm, 저장소에 필요한 서비스만 급한 장애로 알립니다."),
  "server.restarted": t("서버가 정상으로 끈 기록 없이 다시 켜졌을 때. 사람이 끄거나 다시 켠 것은 알리지 않습니다."),
  "memory.out": t("메모리가 바닥나 Linux가 프로그램을 강제로 끝냈을 때. 정한 메모리보다 많이 써서 끝난 작업은 알리지 않습니다."),
  "gpu.failed": t("GPU가 하드웨어 오류를 알리거나, 있던 GPU가 보이지 않거나, 드라이버를 바꾼 뒤 서버를 다시 켜지 않았을 때"),
  "gpu.hot": t("냉각이나 먼지를 의심할 만큼 뜨거울 때"),
  "room.hot": t("서버로 들어가는 공기가 여러 서버에서 뜨거울 때. 에어컨을 확인해야 합니다."),
  "rack.power": t("랙의 서버들이 배정한 전력의 90% 이상을 쓸 때. 3D 랙의 편집에서 배정한 전력을 적은 랙만 봅니다."),
  "disk.full": t("서버의 디스크나 함께 쓰는 저장소가 거의 찼을 때"),
  "storage.down": t("저장소(Lustre, NFS 등)의 연결이 끊기거나 서버가 답하지 않을 때, 디스크가 읽기 전용으로 바뀌었을 때"),
  "disk.failed": t("디스크가 고장 났거나 곧 고장 날 것 같을 때"),
  "part.failed": t("팬, 전원 장치, 메모리 같은 서버 부품이 고장 났거나 이상이 있을 때"),
  "link.down": t("연결되어 있던 InfiniBand나 네트워크 포트가 끊기거나 느려졌을 때, 연결에 오류가 계속 날 때"),
  "ups.power": t("정전으로 UPS가 배터리를 쓸 때, 배터리나 UPS에 이상이 있을 때, 전기를 한계까지 쓸 때"),
  "gear.failed": t("스위치나 전원 장치의 팬, 전원, 온도 등에 이상이 있을 때"),
  "gear.down": t("스위치, UPS, 랙 전원 장치가 답하지 않을 때"),
  "service.down": t("'서비스 감시'에 더한 웹 화면이나 포트가 답하지 않거나 오류를 낼 때"),
  "kube.down": t("연결한 쿠버네티스의 API 서버가 답하지 않거나 읽기 계정을 거절할 때"),
  "kube.node": t("쿠버네티스 노드가 준비되지 않았거나 메모리, 디스크 공간이 모자랄 때"),
  "kube.pod": t("늘 떠 있어야 하는 파드가 계속 다시 시작하거나 시작하지 못할 때. 한 번 돌고 끝나는 작업(Job)은 알리지 않습니다."),
  "service.certificate": t("'서비스 감시'에 더한 서비스의 인증서가 끝나기 30일, 14일, 7일, 1일 전과 끝났을 때"),
  "task.late": t("백업 같은 정기 작업이 끝났다는 신호가 제때 오지 않을 때"),
  "task.failed": t("정기 작업이 실패했다고 알려 왔을 때"),
  "clock.wrong": t("서버의 시각이 30초 넘게 어긋날 때. 작업과 로그인이 안 될 수 있습니다."),
  "target.down": t("서버나 GPU의 값이 더 들어오지 않을 때"),
  "aquila.trouble": t("D-aquila가 기록이나 사본을 남기지 못할 때, 서버나 저장소를 확인하지 못하고 있을 때, 알림이나 리포트가 나가지 못할 때, 접속 암호화가 꺼지거나 인증서 기간이 끝날 때"),
  "cluster.silent": t("연결된 클러스터에서 5분 동안 소식이 없을 때"),
  "cluster.problem": t("연결된 클러스터가 장애를 전해 올 때. 전할 클러스터는 클러스터 목록에서 고릅니다."),
  "aquila.off": t("다시 켜지면 언제부터 꺼져 있었는지 알려 줍니다"),
  "warranty.ends": t("끝나기 90일, 30일, 7일 전과 끝나는 날 아침에 한 번씩. 날짜는 '장비 보증'에 적습니다."),
  "approval.request": t("승인할 작업이 들어왔을 때"),
  "approval.decision": t("승인하거나 반려했을 때"),
  "approval.auto_submit": t("승인된 작업이 자동으로 제출됐을 때"),
  "job.submit": t("누군가 작업을 넣을 때마다"),
  "job.cancel": t("누군가 작업을 멈출 때마다")
};
const MAIL_PROVIDERS = {
  gmail: {
    host: "smtp.gmail.com", port: 587, user: t("Gmail 주소"), password: t("앱 비밀번호 (16자리)"), more: "https://knowledge.workspace.google.com/admin/gmail/send-email-from-a-printer-scanner-or-app",
    help: t("평소 쓰는 비밀번호로는 보낼 수 없습니다. Google 계정에서 2단계 인증을 켠 뒤 '앱 비밀번호'를 만들어 넣으세요.")
  },
  microsoft: {
    host: "smtp.office365.com", port: 587, user: t("메일 주소"), password: t("비밀번호"), more: "https://learn.microsoft.com/en-us/exchange/mail-flow-best-practices/how-to-set-up-a-multifunction-device-or-application-to-send-email-using-microsoft-365-or-office-365",
    help: t("회사의 Microsoft 365 관리자가 이 계정의 'Authenticated SMTP'를 켜 두어야 보낼 수 있습니다.")
  },
  worksmobile: {
    host: "smtp.worksmobile.com", port: 587, user: t("네이버웍스 메일 주소"), password: t("외부 앱 비밀번호"), more: "https://help.worksmobile.com/ko/use-guides/mail/settings/pop3-imap-smtp/",
    help: t("네이버웍스 메일의 환경설정에서 보안을 열고 '외부 앱 비밀번호'를 만들어 넣으세요.")
  },
  other: { user: t("계정 (없으면 비워 둠)"), password: t("비밀번호") }
};
let alarmPeople = [];
let telegramChats = []; // { id, name, on }: those that get the alarms, and those that were found
let telegramForgotten = false; // The saved token goes away with the next save.

function providerOf({ smtp_host: host, smtp_port: port, smtp_username: user, smtp_from: from, smtp_tls: tls, smtp_verify: verify }) {
  if (!host) return "";
  const name = Object.keys(MAIL_PROVIDERS).find((key) => MAIL_PROVIDERS[key].host === host);
  // Whoever chose something else than usual has to see it.
  return name && port === MAIL_PROVIDERS[name].port && tls && verify && (!from || from === user) ? name : "other";
}

const chosenProvider = () => document.querySelector("#alarmProviders input:checked")?.value || "";

function switchRows(id, names, labels, chosen, urgent = []) {
  element(id).innerHTML = names.map((name) => `
    <label class="switch-row${/^(node|slurm|job)\./.test(name) ? " needs-slurm" : ""}"><input class="switch" type="checkbox" role="switch" value="${escapeHtml(name)}" ${chosen.includes(name) ? "checked" : ""} /><span><strong>${escapeHtml(fromServer(labels[name]))}${urgent.includes(name) ? ` <em>${t("급함")}</em>` : ""}</strong><small>${escapeHtml((name === "server.down" && !usesSlurm() && t("서버가 꺼졌거나 네트워크가 끊겼을 때")) || PROBLEM_NOTES[name] || "")}</small></span></label>`).join("");
}

// Every way can tell everything, or only what cannot wait. What went wrong with it stands there as well.
const alarmWays = [...document.querySelectorAll(".way")].map((way) => way.dataset.way);
alarmWays.forEach((name) => {
  document.querySelector(`.way[data-way="${name}"] .way-body`).insertAdjacentHTML("beforeend", `
    <h4>${t("받을 알림")}</h4>
    <div class="pick-list" role="radiogroup" aria-label="${t`${CHANNEL_NAMES[name]}: 받을 알림`}">
      <label><input type="radio" name="much-${name}" value="all" />${t("모든 장애")}</label>
      <label><input type="radio" name="much-${name}" value="urgent" />${t("급한 장애만")}</label>
    </div>
    <p class="care-hint bad"></p>`);
});

const ALARM_LIMITS = { gpu: ["limitGpu", "°C"], storage: ["limitStorage", "%"], room: ["limitRoom", "°C"] };

function fillAlarms({ alert_channels: channels, ways, events, problem_events: problems, urgent_events: urgent, limits }) {
  alarmPeople = [...channels.email_recipients];
  drawAlarmPeople();
  element("alarmPerson").value = "";
  switchRows("alarmProblems", problems, events, channels.enabled_events, urgent);
  switchRows("alarmEvents", Object.keys(events).filter((name) => !problems.includes(name)), events, channels.enabled_events);
  document.querySelectorAll("#alarmProviders input").forEach((input) => { input.checked = input.value === providerOf(channels); });
  alarmWays.forEach((name) => { document.querySelector(`input[name="much-${name}"][value="${channels.urgent_only.includes(name) ? "urgent" : "all"}"]`).checked = true; });
  const values = {
    alarmHost: channels.smtp_host, alarmPort: channels.smtp_port, alarmUser: channels.smtp_username, alarmPassword: "", alarmFrom: channels.smtp_from, alarmLanguage: channels.language,
    alarmSlack: channels.slack_webhook_url, alarmTeams: channels.teams_webhook_url, alarmWebhook: channels.webhook_url, alarmBot: "", alarmAlive: channels.alive_url,
    // Whoever sets this up for the first time gets the address that is in use right now. One for this computer alone is of no use on a phone.
    alarmPage: channels.page_url || (Object.keys(ways).length || LOCAL_ONLY ? "" : window.location.origin)
  };
  Object.entries(values).forEach(([id, value]) => { element(id).value = value; });
  element("alarmTls").checked = channels.smtp_tls;
  element("alarmVerify").checked = channels.smtp_verify;
  Object.entries(ALARM_LIMITS).forEach(([name, [id, unit]]) => {
    const { value, usual, least, most } = limits[name];
    Object.assign(element(id), { value, min: least, max: most, placeholder: usual });
    element(id).closest("label").querySelector("small").textContent = t`보통 ${usual}${unit}, ${least}부터 ${most}까지`;
  });
  element("alarmRemind").checked = channels.remind;
  fillHears(channels);
  fillWays(channels);
  if (channels.alive_url) element("aliveMore").open = true;
  telegramChats = channels.telegram_chats.map((chat) => ({ ...chat, on: true }));
  telegramForgotten = false;
  setText("#alarmBotSays", "");
  drawTelegram();
  showMailFields();
  drawWays();
}

const LOCAL_ONLY = /^(localhost|127\.|\[::1\]|.*\.localhost$)/.test(window.location.hostname);
if (!LOCAL_ONLY) element("alarmPage").placeholder = window.location.origin;

// What the form has for one way: everything it needs, only a part of that, or nothing.
function filledIn(name, form) {
  const kept = form.telegram_token === "" && careData.alarms.alert_channels.telegram_token_set;
  const has = {
    mail: [form.smtp_host, form.email_recipients.length], teams: [form.teams_webhook_url], telegram: [form.telegram_token || kept, form.telegram_chats.length],
    slack: [form.slack_webhook_url], webhook: [form.webhook_url]
  }[name].filter(Boolean).length;
  return !has ? "nothing" : has === 2 || !["mail", "telegram"].includes(name) ? "all" : "part";
}

function wayState(name, form) {
  const { ways, status } = careData.alarms;
  const [filled, on] = [filledIn(name, form), name in ways];
  if (filled === "part") return usedByPlaces(name, form) ? ["ok", t("아래에 더한 곳에만 보냄")] : ["warn", t("다 채우지 않음")];
  if (filled === "nothing") return on ? ["warn", t("저장하면 꺼짐")] : ["off", t("쓰지 않음")];
  if (!on) return ["todo", t("저장하면 켜짐")];
  if (!ways[name]) return ["warn", t("받을 알림이 꺼져 있음")];
  if (status.last[name] && !status.last[name].ok) return [status.last[name].partly ? "warn" : "bad", status.last[name].partly ? t("일부에게만 보냄") : t("보내지 못함"), fromServer(status.last[name].detail)];
  if (wrongLook(name)) return wrongLook(name);
  if (ways[name] === "events") return ["ok", t("켜짐: 작업과 승인만")];
  return ["ok", t`켜짐: ${form.urgent_only.includes(name) ? t("급한 장애만") : t("모든 장애")}`];
}

function drawWays() {
  if (!careData.alarms?.alert_channels) return;
  const form = readAlarms();
  alarmWays.forEach((name) => {
    const way = document.querySelector(`.way[data-way="${name}"]`);
    const [tone, text, why = ""] = wayState(name, form);
    way.dataset.tone = tone;
    way.querySelector("summary em").textContent = text;
    way.querySelector(".way-body > .care-hint.bad").textContent = why;
  });
  element("alarmTeamsOld").hidden = !isOldTeams(form.teams_webhook_url);
  drawPlaces();
  drawDrill();
  drawArrivals();
  drawHears();
}

// The connectors of Microsoft 365 are gone. The same as is_old_teams in backend/messages.py.
const isOldTeams = (address) => /^https:\/\/(outlook\.office\.com|[^/]*webhook\.office\.com)(\/|$)/i.test(address);

// After a change that was not made in a field.
function alarmsChanged() {
  drawWays();
  showChange(careForms.alarmForm);
}

function drawAlarmPeople() {
  element("alarmPeople").innerHTML = alarmPeople.map((address) => chip(address)).join("");
}

function showMailFields() {
  const provider = chosenProvider();
  const words = MAIL_PROVIDERS[provider];
  const own = provider === "other";
  ["mailServer", "mailMore"].forEach((id) => { element(id).hidden = !own; });
  element("mailAccount").hidden = !provider;
  if (!words) return setText("#mailHelp", "");
  setText("#alarmUserLabel", words.user);
  setText("#alarmPasswordLabel", words.password);
  element("mailHelp").innerHTML = words.help ? `${escapeHtml(words.help)} <a href="${words.more}" target="_blank" rel="noopener">${t("설정 방법 보기")}</a>` : "";
  const saved = careData.alarms.alert_channels;
  const { smtp_host: host, smtp_username: user } = readAlarms();
  const kept = saved.smtp_password_set && host === saved.smtp_host && user === saved.smtp_username;
  element("alarmPassword").placeholder = kept ? t("저장되어 있습니다. 바꿀 때만 적으세요.") : "";
  return undefined;
}

// Somebody may paste a whole list, with the commas or semicolons of their mail program.
const addressesIn = (text) => text.split(/[,;\s]+/).filter(Boolean);

function readAlarms() {
  const value = (id) => element(id).value.trim();
  const provider = chosenProvider();
  const known = MAIL_PROVIDERS[provider]?.host ? MAIL_PROVIDERS[provider] : null;
  const boxes = [...document.querySelectorAll("#alarmProblems input, #alarmEvents input")];
  const shown = boxes.map((box) => box.value);
  return {
    email_recipients: [...new Set([...alarmPeople, ...addressesIn(value("alarmPerson"))])],
    smtp_host: known ? known.host : provider && value("alarmHost"),
    smtp_port: known ? known.port : Number(value("alarmPort")) || 587,
    smtp_username: provider && value("alarmUser"),
    smtp_password: element("alarmPassword").value,
    smtp_from: known ? value("alarmUser") : value("alarmFrom"),
    smtp_tls: known ? true : element("alarmTls").checked,
    smtp_verify: known ? true : element("alarmVerify").checked,
    slack_webhook_url: value("alarmSlack"),
    teams_webhook_url: value("alarmTeams"),
    webhook_url: value("alarmWebhook"),
    telegram_token: value("alarmBot") || (telegramForgotten ? null : ""),
    telegram_chats: telegramChats.filter((chat) => chat.on).map(({ id, name }) => ({ id, name })),
    urgent_only: alarmWays.filter((name) => document.querySelector(`input[name="much-${name}"][value="urgent"]`).checked),
    page_url: value("alarmPage"),
    alive_url: value("alarmAlive"),
    language: value("alarmLanguage"),
    // An empty field means the usual one, which stands in it in grey.
    limits: Object.fromEntries(Object.entries(ALARM_LIMITS).map(([name, [id]]) => [name, Math.round(Number(value(id)) || Number(element(id).placeholder))])),
    remind: element("alarmRemind").checked,
    ...readHears(),
    ...readWays(),
    // Kinds that this screen does not list stay as they were.
    enabled_events: [...boxes.filter((box) => box.checked).map((box) => box.value), ...(careData.alarms?.alert_channels.enabled_events || []).filter((name) => !shown.includes(name))]
  };
}

// ways: what each way that is set up is used for: "all" or "urgent" problems, "events" for jobs and approvals alone, "" for nothing.
const failedAlarms = ({ ways, status }) => Object.keys(ways).filter((name) => ways[name] && status.last[name] && !status.last[name].ok);
// Nothing went wrong with a message yet, but the quiet look says that the next one will not get out.
const cutAlarms = ({ ways, status }) => Object.keys(ways).filter((name) => ways[name] && status.looks?.[name]?.wrong > 1);
const brokenAlarms = (alarms) => failedAlarms(alarms).filter((name) => !alarms.status.last[name].partly);

function quietVerdict(ways) {
  const events = Object.keys(ways).filter((name) => ways[name]).map((name) => wayName(name)).join(", ");
  if (events) return careVerdict("todo", t("작업과 승인만 알리고 있습니다"), t`${events}. 장애가 나도 아무에게도 알리지 않습니다. 장애도 받으려면 아래 2번에서 켜세요.`);
  return careVerdict("todo", t("아직 아무에게도 알리지 않습니다"), Object.keys(ways).length ? t("받을 곳은 있지만 받을 알림이 모두 꺼져 있습니다. 아래 2번에서 켜세요.") : t("아래 1번부터 차례로 채우고 저장하면 켜집니다."));
}

function drawAlarms() {
  const { alert_channels: channels, in_use: used, status, failed } = careData.alarms || {};
  if (!channels) {
    put("alarmVerdict", careVerdict("off", failed ? t("알림 설정을 불러오지 못했습니다") : t("확인하는 중"), failed || t("잠시만 기다리세요.")));
    return;
  }
  const counted = { mail: () => t`메일 ${channels.email_recipients.length}명`, telegram: () => t`텔레그램 ${channels.telegram_chats.length}곳` };
  const ways = used.map((name) => `${counted[name]?.() || wayName(name)}${careData.alarms.ways[name] === "urgent" ? ` (${t("급한 장애만")})` : ""}`).join(" · ");
  const broken = brokenAlarms(careData.alarms);
  const [partly] = failedAlarms(careData.alarms); // One address of several was refused, and the others have it.
  const [cut] = cutAlarms(careData.alarms);
  const verdict = broken.length ? careVerdict("bad", t`${broken.map((name) => wayName(name)).join(", ")} 알림을 보내지 못했습니다`, fromServer(status.last[broken[0]].detail))
    : cut ? careVerdict("bad", t`${wayName(cut)} 알림이 나가지 않는 상태입니다`, fromServer(status.looks[cut].detail))
    : partly ? careVerdict("warn", t`${wayName(partly)} 알림이 일부에게만 갔습니다`, fromServer(status.last[partly].detail))
    : !used.length ? quietVerdict(careData.alarms.ways) : careVerdict("ok", t("장애 알림이 켜져 있습니다"), ways);
  put("alarmVerdict", verdict + lostAlarms());
  const { alive } = status;
  put("aliveState", !alive || !channels.alive_url ? "" : careRow(alive.ok ? { tone: "ok", title: t("신호를 보내고 있습니다"), detail: t`마지막 신호: ${formatWhen(alive.time * 1000)}` }
    : { tone: "bad", title: t("신호를 보내지 못했습니다"), detail: fromServer(alive.detail) }));
  fillForm(careForms.alarmForm);
  drawWays();
}

addField("alarmPerson", "alarmPersonAdd", () => {
  const input = element("alarmPerson");
  const addresses = addressesIn(input.value);
  input.value = addresses.join(", ");
  if (!addresses.length || !input.checkValidity()) return input.reportValidity() && input.focus();
  alarmPeople = [...new Set([...alarmPeople, ...addresses])];
  input.value = "";
  drawAlarmPeople();
  alarmsChanged();
  return input.focus();
});

element("alarmPeople").addEventListener("click", ({ target }) => {
  if (!target.dataset.remove) return;
  alarmPeople = alarmPeople.filter((address) => address !== target.dataset.remove);
  drawAlarmPeople();
  alarmsChanged();
});

element("alarmProviders").addEventListener("change", () => {
  element("alarmPassword").value = "";
  showMailFields();
  (chosenProvider() === "other" ? element("alarmHost") : element("alarmUser")).focus();
});
["alarmHost", "alarmUser"].forEach((id) => element(id).addEventListener("input", showMailFields));

function drawTelegram() {
  const saved = careData.alarms.alert_channels.telegram_token_set && !telegramForgotten;
  element("alarmBot").placeholder = saved ? t("저장되어 있습니다. 바꿀 때만 적으세요.") : "123456789:AAE...";
  element("alarmBotForget").hidden = !saved;
  element("alarmChats").innerHTML = telegramChats.map((chat, index) => `
    <label class="switch-row"><input class="switch" type="checkbox" role="switch" data-chat="${index}" ${chat.on ? "checked" : ""} /><span><strong>${escapeHtml(chat.name || chat.id)}</strong><small>${/^\d/.test(chat.id) ? t("한 사람") : t("그룹이나 채널")}</small></span></label>`).join("");
}

// Nobody knows the number of a chat by heart, so the server asks the bot where it is.
element("alarmChatsFind").addEventListener("click", async ({ currentTarget: button }) => {
  const says = (text, tone = "") => {
    setText("#alarmBotSays", text);
    element("alarmBotSays").className = `care-hint ${tone}`;
  };
  button.disabled = true;
  says(t("찾는 중"));
  try {
    const { bot, chats } = await apiPost("/api/alert-channels/telegram", { token: element("alarmBot").value.trim() });
    const chosen = telegramChats.filter((chat) => chat.on);
    const others = chats.filter((chat) => !chosen.some((item) => item.id === chat.id));
    // The only one there is will be the right one.
    telegramChats = [...chosen, ...others.map(({ id, name }) => ({ id, name, on: !chosen.length && others.length === 1 }))];
    drawTelegram();
    alarmsChanged();
    says(telegramChats.length ? t`봇: ${bot.name} (@${bot.username}). 알림을 받을 곳을 켜세요.` : t`봇: ${bot.name} (@${bot.username}). 대화방이 아직 없습니다. 봇에게 아무 말이나 보내거나 봇을 그룹에 초대한 뒤 다시 누르세요.`, telegramChats.length ? "ok" : "warn");
  } catch (error) {
    says(error.message, "bad");
  }
  button.disabled = false;
});

element("alarmChats").addEventListener("change", ({ target }) => { telegramChats[target.dataset.chat].on = target.checked; });
element("alarmBotForget").addEventListener("click", () => {
  telegramForgotten = true;
  [telegramChats, nextChats] = [[], []];
  element("alarmBot").value = "";
  setText("#alarmBotSays", t("저장하면 봇 토큰을 지웁니다."));
  drawTelegram();
  alarmsChanged();
});
["input", "change"].forEach((kind) => element("alarmForm").addEventListener(kind, drawWays));

element("alarmTest").addEventListener("click", async ({ currentTarget: button }) => {
  button.disabled = true;
  button.textContent = t("보내는 중");
  put("alarmTestResult", "");
  try {
    const { results } = await apiPost("/api/alert-channels/test", readAlarms());
    put("alarmTestResult", results.map((item) => careRow(item.ok
      ? { tone: "ok", title: t`${wayName(item.channel, item.label)} 보냄`, detail: `${item.detail ? `${item.detail}: ` : ""}${ARRIVED[item.way || item.channel]}` }
      : item.partly ? { tone: "warn", title: t`${wayName(item.channel, item.label)}: 일부에게만 보냄`, detail: fromServer(item.detail) }
      : { tone: "bad", title: t`${wayName(item.channel, item.label)} 보내지 못함`, detail: fromServer(item.detail) })).join(""));
  } catch (error) {
    put("alarmTestResult", careRow({ tone: "bad", title: t("시험 알림을 보내지 못했습니다"), detail: error.message }));
  }
  button.disabled = false;
  button.textContent = t("시험 알림 보내기");
  loadCare();
});

careForm("alarmForm", "alarms", {
  from: "alarms", data: () => (careData.alarms?.alert_channels ? { ...careData.alarms, status: null, drill: null } : undefined), fill: fillAlarms, read: readAlarms,
  path: "/api/alert-channels", take: (answer) => { careData.alarms = answer; },
  // marks: they tell the server whether somebody else saved another password meanwhile. The address of the page may only be a proposal that nobody saved.
  before: (values, { alert_channels: { marks, page_url } }) => ({ ...values, marks, page_url }),
  onto: (data, values) => ({
    ...data, alert_channels: { ...data.alert_channels, ...values }, limits: Object.fromEntries(Object.entries(data.limits).map(([name, limit]) => [name, { ...limit, value: values.limits[name] ?? limit.value }]))
  }),
  refill: ({ smtp_password: password, telegram_token: token, page_url: page }) => {
    [element("alarmPassword").value, element("alarmBot").value, element("alarmPage").value] = [password, token || "", page];
    telegramForgotten = token === null;
    drawTelegram();
    drawWays();
  },
  about: {
    names: {
      smtp_host: t("메일 서버 주소"), smtp_port: t("포트"), smtp_username: t("계정"), smtp_password: t("비밀번호"), smtp_from: t("보내는 주소"), smtp_tls: t("암호화해서 보내기"), smtp_verify: t("메일 서버의 인증서 확인"),
      teams_webhook_url: "Teams", slack_webhook_url: "Slack", webhook_url: t("다른 프로그램"), telegram_token: t("봇 토큰"), telegram_chats: t("대화방"), language: t("알림에 쓸 언어"),
      page_url: t("알림을 누르면 열릴 주소"), alive_url: t("신호를 보낼 주소"), remind: t("매일 아침 9시에 다시 알리기"), gpu: t("GPU 온도"), storage: t("저장 공간"), room: t("서버실 온도")
    },
    many: (fields) => (fields.includes("telegram_chats") ? t("텔레그램") : t("메일 서비스")),
    words: {
      smtp_password: (value) => (value ? t("새로 적은 것") : t("저장되어 있는 것")), telegram_token: (value) => (value ? t("새로 적은 것") : value === null ? t("지움") : t("저장되어 있는 것")),
      language: (value) => [...element("alarmLanguage").options].find((option) => option.value === value)?.text
    }
  }
});

// --- people and what they may do --------------------------------------------------------------

const ROLES = { admin: t("관리자", "role"), operator: t("운영자"), viewer: t("보기 전용") };
const ABILITIES = {
  "ops.view": t("로그, 전력/온도, 관리/설정 보기"), "jobs.view": t("작업 목록 보기"), "racks.view": t("3D 랙 보기"), "jobs.submit": t("작업 제출하기"),
  "files.manage": t("파일 올리고 고치기"), "approvals.request": t("승인 요청하기"), "jobs.cancel": t("다른 사람의 작업 멈추기"), "approvals.decide": t("승인하고 반려하기"),
  "templates.manage": t("작업 템플릿 만들기"), "facility.manage": t("클러스터 이름과 위치 바꾸기"), "prometheus.manage": t("지켜볼 서버 바꾸기"),
  "racks.arrange": t("랙 배치와 서버 이름 바꾸기"), "jobs.policy.manage": t("작업 규칙 바꾸기"), "alerts.manage": t("장애 알림 바꾸기"), "alerts.care": t("장애 맡기와 알림 잠시 멈추기"),
  "access.manage": t("사람과 권한 바꾸기"), "admin.manage": t("점검, 버전, 보증 바꾸기")
};
let people = []; // { kind: "user" or "group", name, role, locked, listed, unknown }
let abilities = {}; // permission -> roles

// The highest role counts, as on the server. Whoever the installation made an administrator stays one.
function fillPeople({ access_model: model }) {
  people = [];
  const meet = (kind, name, more) => {
    const person = people.find((item) => item.kind === kind && item.name === name);
    if (person) Object.assign(person, more);
    else people.push({ kind, name, ...more });
  };
  ["viewer", "operator", "admin"].forEach((role) => ["user", "group"].forEach((kind) => model[`${role}_${kind}s`].forEach((name) => meet(kind, name, { role, listed: true }))));
  ["user", "group"].forEach((kind) => model.installed_admins[`${kind}s`].forEach((name) => meet(kind, name, { role: "admin", locked: true })));
  const order = Object.keys(ROLES);
  people.sort((a, b) => order.indexOf(a.role) - order.indexOf(b.role) || b.kind.localeCompare(a.kind) || a.name.localeCompare(b.name));
  abilities = Object.fromEntries(Object.entries(model.permissions).map(([key, roles]) => [key, [...roles]]));
  element("personName").value = "";
  drawPeople();
  drawAbilities();
}

const roleOptions = (chosen) => Object.entries(ROLES).map(([role, name]) => `<option value="${role}" ${role === chosen ? "selected" : ""}>${name}</option>`).join("");

function drawPeople() {
  element("peopleList").innerHTML = people.map((person, index) => {
    const name = escapeHtml(person.name);
    const note = person.unknown ? t("이 서버에 없는 이름입니다. 맞게 적었는지 확인하세요.") : person.locked ? t("설치할 때 정한 관리자입니다. 여기서는 뺄 수 없습니다.") : person.kind === "group" ? t("이 그룹에 있는 사람 모두") : "";
    return `
      <div class="person ${person.unknown ? "unknown" : ""}" data-person="${index}">
        <span class="avatar ${person.kind} ${person.role}" aria-hidden="true">${person.kind === "group" ? '<svg class="icon" viewBox="0 0 24 24"><circle cx="9" cy="8" r="3.500"/><path d="M2.500 20a6.500 6.500 0 0 1 13 0M16 4.700a3.500 3.500 0 0 1 0 6.600M18 14.300a6.500 6.500 0 0 1 3.500 5.700"/></svg>' : escapeHtml([...person.name][0]?.toUpperCase() || "")}</span>
        <div><strong>${name}${person.kind === "group" ? ` <em>${t("그룹")}</em>` : ""}</strong>${note ? `<small>${note}</small>` : ""}</div>
        <select aria-label="${escapeHtml(t`${person.name}의 역할`)}" ${person.locked ? "disabled" : ""}>${roleOptions(person.role)}</select>
        ${person.locked ? "<span></span>" : `<button class="icon-button" type="button" data-remove aria-label="${escapeHtml(t`${person.name} 빼기`)}">×</button>`}
      </div>`;
  }).join("");
}

// Said from the table below, so that it stays true when somebody changes that.
function drawRoleCards() {
  // What fewer roles may do says more about a role, and comes first.
  const may = (role) => Object.keys(ABILITIES).filter((key) => abilities[key]?.includes(role)).sort((a, b) => abilities[a].length - abilities[b].length).map((key) => ABILITIES[key]);
  const words = (list, most = 4) => (list.length > most ? t`${list.slice(0, most).join(" · ")} 외 ${list.length - most}가지` : list.join(" · ")) || t("할 수 있는 일이 없습니다.");
  const everybody = careData.access.access_model.admins_only ? t("들어올 수 없습니다.") : words([t("서버 상태와 그래프 보기"), ...may("user")]);
  const cards = [["admin", ROLES.admin, t("모든 것을 보고, 모든 설정을 바꿉니다.")], ["operator", ROLES.operator, words(may("operator"))], ["viewer", ROLES.viewer, words(may("viewer"))], ["user", t("그 밖의 계정"), everybody]];
  put("roleCards", cards.map(([role, name, text]) => `<div class="role-card ${role}"><strong>${name}</strong><p>${escapeHtml(text)}</p></div>`).join(""));
}

function drawAbilities() {
  const roles = [["admin", ROLES.admin], ["operator", ROLES.operator], ["viewer", ROLES.viewer], ...(careData.access.access_model.admins_only ? [] : [["user", t("그 밖의 계정")]])];
  const rows = Object.entries(ABILITIES).filter(([key]) => key in abilities);
  element("roleTable").innerHTML = `
    <thead><tr><th scope="col">${t("할 수 있는 일")}</th>${roles.map(([, name]) => `<th scope="col">${name}</th>`).join("")}</tr></thead>
    <tbody>${rows.map(([key, name]) => `<tr><th scope="row">${escapeHtml(name)}</th>${roles.map(([role, title]) => `<td><input type="checkbox" data-ability="${key}" data-role="${role}" aria-label="${escapeHtml(`${title}: ${name}`)}" ${role === "admin" || abilities[key].includes(role) ? "checked" : ""} ${role === "admin" ? "disabled" : ""} /></td>`).join("")}</tr>`).join("")}</tbody>`;
  drawRoleCards();
}

// Whoever stood in another list leaves it. In two of them the higher role would count, not the chosen one.
function putRole(lists, kind, name, role) {
  if (people.some((person) => person.kind === kind && person.name === name && person.locked)) return;
  Object.keys(ROLES).forEach((other) => { lists[`${other}_${kind}s`] = lists[`${other}_${kind}s`].filter((item) => item !== name); });
  if (role) lists[`${role}_${kind}s`] = [...lists[`${role}_${kind}s`], name].sort();
}

function readPeople() {
  const names = (role, kind) => people.filter((person) => person.listed && person.role === role && person.kind === kind).map((person) => person.name).sort();
  const typed = element("personName").value.trim();
  const lists = Object.fromEntries(Object.keys(ROLES).flatMap((role) => ["user", "group"].map((kind) => [`${role}_${kind}s`, names(role, kind)])));
  if (typed) putRole(lists, element("personKind").value, typed, element("personRole").value);
  return { ...lists, permissions: abilities };
}

async function addPerson() {
  const input = element("personName");
  const [kind, role, typed] = [element("personKind").value, element("personRole").value, input.value.trim()];
  if (!typed) return input.focus();
  // A server that cannot say it right now is no reason to refuse the name.
  const { name: known } = await apiGet(`/api/accounts/check?kind=${kind}&name=${encodeURIComponent(typed)}`, 15000).catch(() => ({ name: typed }));
  const name = known || typed;
  const there = people.find((person) => person.kind === kind && person.name === name);
  if (there && !there.locked) there.role = role;
  if (!there) people.push({ kind, name, role, listed: true, unknown: !known });
  if (input.value.trim() === typed) input.value = ""; // The account server may take 15 seconds, and the next name may stand here by then.
  drawPeople();
  showChange(careForms.peopleForm);
  return input.focus();
}

function drawPeoplePage() {
  const { access_model: model, failed } = careData.access || {};
  const open = careData.links?.auth?.mode === "disabled";
  element("peopleForm").hidden = !model || open;
  element("roleCards").hidden = !model || open;
  if (!model) return put("peopleNote", careVerdict("off", failed ? t("권한을 불러오지 못했습니다") : t("확인하는 중"), failed || t("잠시만 기다리세요.")));
  put("peopleNote", open ? careVerdict("off", t("로그인 없이 쓰고 있습니다"), t("이 주소에 접속할 수 있는 사람은 누구나 모든 화면을 봅니다. 사람마다 권한을 나누려면 로그인을 켜서 다시 설치하세요.")) : "");
  element("personRole").innerHTML ||= roleOptions("viewer");
  if (can("access.manage") && !open) loadAccounts();
  return fillForm(careForms.peopleForm);
}

// Names to choose from. A large directory does not list them, and then they are typed.
let accountsNext = 0;
async function loadAccounts() {
  if (performance.now() < accountsNext) return;
  accountsNext = performance.now() + 300_000; // A directory (LDAP) that was away for a moment gives a short list, and nobody would think of loading the page again.
  try {
    careData.accounts = await apiGet("/api/accounts", 15000);
    offerNames();
  } catch {
    accountsNext = performance.now() + 60_000; // The names from before stay.
  }
}

function offerNames() {
  const kind = element("personKind").value;
  element("personName").placeholder = kind === "group" ? t("서버의 그룹 이름") : t("서버의 계정 이름");
  const names = (careData.accounts?.[`${kind}s`] || []).map(({ name, full_name: fullName }) => `<option value="${escapeHtml(name)}">${escapeHtml(fullName || "")}</option>`).join("");
  if (element("personNames").innerHTML !== names) element("personNames").innerHTML = names; // Somebody may be choosing from it.
}

addField("personName", "personAdd", addPerson);
element("personKind").addEventListener("change", offerNames);
element("peopleList").addEventListener("change", ({ target }) => {
  people[target.closest("[data-person]").dataset.person].role = target.value;
  showChange(careForms.peopleForm);
});
element("peopleList").addEventListener("click", ({ target }) => {
  if (!("remove" in target.dataset)) return;
  people.splice(Number(target.closest("[data-person]").dataset.person), 1);
  drawPeople();
  showChange(careForms.peopleForm);
});
element("roleTable").addEventListener("change", ({ target }) => {
  const { ability, role } = target.dataset;
  abilities[ability] = target.checked ? [...abilities[ability], role].sort() : abilities[ability].filter((name) => name !== role);
  drawRoleCards();
  showChange(careForms.peopleForm);
});

careForm("peopleForm", "people", {
  from: "access", data: () => (careData.access?.access_model ? careData.access : undefined), fill: fillPeople, read: readPeople,
  path: "/api/access-model", take: (answer) => { careData.access = answer; },
  onto: (data, values) => ({ ...data, access_model: { ...data.access_model, ...values } }),
  about: { names: { role: t("역할") }, words: { role: (role) => ROLES[role] }, where: ([kind, name]) => (kind === "group" ? `${name} (${t("그룹")})` : name) },
  settle: (values, { at: [kind, name] }, fields) => putRole(values, kind, name, fields?.role),
  after: async () => {
    refreshData();
    showApp(await apiGet("/api/auth/me")); // The change may be about whoever made it.
  }
});

// --- name and place ---------------------------------------------------------------------------

careForm("placeForm", "place", {
  from: "admin", data: () => careData.admin?.site,
  fill: ({ name, facility }) => {
    element("placeName").value = name;
    element("placeRoom").value = facility;
  },
  read: () => ({ name: element("placeName").value.trim(), facility: element("placeRoom").value.trim() }),
  path: "/api/site", take: ({ site }) => { careData.admin.site = site; }, after: () => refreshData(),
  about: { names: { name: t("클러스터 이름"), facility: t("위치") } }
});

element("arrangeRacks").addEventListener("click", async () => {
  hardTab = "racks";
  openView("hardware");
  await loadRacks();
  startRackEdit();
});

// --- jobs: rules, requests and templates (not where D-aquila only watches) --------------------

const APPROVAL_LABELS = { pending: t("대기"), approved: t("승인됨"), rejected: t("반려됨"), submitted: t("제출됨") };

function approvalRow(item) {
  const request = item.parameters || {};
  const size = request.partition && `${askedFor(request)}${request.nodes > 1 ? t` · 노드 ${request.nodes}` : ""}${request.array ? t` · 배열 ${request.array}` : ""}`;
  return `
    <div class="ops-row ${escapeHtml(item.status)}">
      <div>
        <strong>${escapeHtml(request.name || ownName(item.template_name) || item.template_id)}</strong>
        <small>${escapeHtml(item.requester || "-")} · ${escapeHtml(APPROVAL_LABELS[item.status] || item.status)} · ${escapeHtml(formatDateShort(item.created_at))}${item.job_id ? t` · 작업 ${escapeHtml(item.job_id)}` : ""}</small>
        ${size ? `<details class="approval-request"><summary>${escapeHtml(size)}</summary><pre>${escapeHtml(request.script || "")}</pre></details>` : ""}
      </div>
      ${item.status === "pending" && can("approvals.decide") ? `
        <span class="row-actions">
          <button class="ghost-action" type="button" data-approval="${escapeHtml(item.id)}" data-action="reject">${t("반려")}</button>
          <button class="primary-action" type="button" data-approval="${escapeHtml(item.id)}" data-action="approve">${t("승인")}</button>
        </span>` : ""}
    </div>`;
}

// Slurm writes "1-02:30:00", "02:30:00", "30:00" or just minutes.
function minutesOf(time) {
  const [, days, rest] = /^(?:(\d+)-)?([\d:]+)$/.exec(time) || [];
  if (!rest) return 60;
  const parts = rest.split(":").map(Number);
  const [hours = 0, minutes = 0, seconds = 0] = days || parts.length === 3 ? parts : [0, ...parts];
  return Number(days || 0) * 1440 + hours * 60 + minutes + Math.ceil(seconds / 60);
}

function gigabytesOf(memory) {
  const [, size = 4, unit = "G"] = /^([\d.]+)([KMGT]?)/i.exec(memory) || [];
  return Math.round(size * { K: 1 / 1048576, "": 1 / 1024, M: 1 / 1024, G: 1, T: 1024 }[unit.toUpperCase()] * 100) / 100;
}

// What a job asks for: "gpu · CPU 8 · GPU 1 · 32 GB · 2시간".
function askedFor(job) {
  const minutes = minutesOf(job.time);
  const time = [Math.floor(minutes / 60) ? t`${Math.floor(minutes / 60)}시간` : "", minutes % 60 ? t`${minutes % 60}분` : ""].filter(Boolean).join(" ");
  const per = { cpu: ` (${t("CPU당")})`, gpu: ` (${t("GPU당")})` }[job.memory_per] || "";
  return [job.partition, `CPU ${job.cpu}`, job.gpu ? `GPU ${job.gpu}` : "", `${gigabytesOf(job.memory)} GB${per}`, time].filter(Boolean).join(" · ");
}

function templateRow(item) {
  const [name, minutes] = [ownName(item.name), minutesOf(item.time)];
  const facts = [askedFor(item), item.requires_approval ? t("승인 필요") : ""];
  const rules = careData.policy?.policy;
  const refused = rules && ((rules.allowed_partitions.length && !rules.allowed_partitions.includes(item.partition))
    || item.cpu > rules.max_cpu || item.gpu > rules.max_gpu || gigabytesOf(item.memory) > rules.max_memory_gb || minutes > rules.max_time_hours * 60);
  return `
    <div class="ops-row">
      <div><strong>${escapeHtml(name)}</strong><small>${escapeHtml(facts.filter(Boolean).join(" · "))}</small>${refused ? `<small class="refused">${t("작업 규칙에 맞지 않아 제출할 수 없습니다.")}</small>` : ""}</div>
      ${can("templates.manage") ? `
        <span class="row-actions">
          <button class="ghost-action" type="button" data-template="${escapeHtml(item.id)}" data-action="edit">${t("고치기")}</button>
          <button class="ghost-action" type="button" data-template="${escapeHtml(item.id)}" data-action="delete" aria-label="${escapeHtml(t`${name} 지우기`)}">${t("지우기")}</button>
        </span>` : ""}
    </div>`;
}

const partitionNames = () => [...new Set((careData.partitions?.partitions || []).map((item) => item.partition))];

function fillPolicy(policy) {
  const names = [...new Set([...partitionNames(), ...policy.allowed_partitions])];
  element("policyPartitions").innerHTML = names.map((name) => `<label><input type="checkbox" value="${escapeHtml(name)}" ${policy.allowed_partitions.includes(name) ? "checked" : ""} /><span>${escapeHtml(name)}</span></label>`).join("");
  element("policyEnabled").checked = policy.enabled;
  element("policyCustomScript").checked = policy.allow_custom_script;
  element("policyAutoSubmit").checked = policy.auto_submit_approved;
  element("policyMaxCpu").value = policy.max_cpu;
  element("policyMaxGpu").value = policy.max_gpu;
  element("policyMaxMemory").value = policy.max_memory_gb;
  element("policyMaxTime").value = policy.max_time_hours;
}

function readPolicy() {
  const number = (id) => (element(id).value === "" ? null : Number(element(id).value));
  return {
    enabled: element("policyEnabled").checked, allowed_partitions: [...document.querySelectorAll("#policyPartitions input:checked")].map((box) => box.value),
    max_cpu: number("policyMaxCpu"), max_gpu: number("policyMaxGpu"), max_memory_gb: number("policyMaxMemory"), max_time_hours: number("policyMaxTime"),
    allow_custom_script: element("policyCustomScript").checked, auto_submit_approved: element("policyAutoSubmit").checked
  };
}

function drawJobSettings() {
  // Whatever waits, and the last few that somebody decided.
  const waiting = latestApprovals.filter((item) => item.status === "pending");
  const decided = latestApprovals.filter((item) => item.status !== "pending").slice(0, 5);
  const none = approvalTrouble ? t`승인 요청을 읽지 못했습니다: ${approvalTrouble}` : t("승인을 기다리는 요청이 없습니다.");
  put("approvalList", `${waiting.length ? "" : `<p class="care-hint">${escapeHtml(none)}</p>`}${[...waiting, ...decided].map(approvalRow).join("")}`);
  put("templateList", (careData.templates?.templates || []).map(templateRow).join("") || `<p class="care-hint">${t("아직 없습니다.")}</p>`);
  fillForm(careForms.policyForm);
}

careForm("policyForm", "jobs", {
  // The names of the partitions come from Slurm. Without them there would be nothing to choose.
  from: "policy", data: () => (careData.policy?.policy && careData.partitions ? { policy: careData.policy.policy, partitions: partitionNames() } : undefined),
  fill: ({ policy }) => fillPolicy(policy), read: readPolicy,
  check: () => (element("policyForm").reportValidity() ? "" : t("빈칸이 있거나 숫자가 맞지 않습니다.")),
  path: "/api/job-policy", take: (answer) => { careData.policy = answer; }, after: () => refreshData(),
  onto: (data, values) => ({ ...data, policy: { ...data.policy, ...values } }),
  about: {
    names: {
      enabled: t("여기에서 작업 제출하기"), max_cpu: "CPU", max_gpu: "GPU", max_memory_gb: t("메모리"), max_time_hours: t("실행 시간"), allow_custom_script: t("직접 쓴 스크립트 허용"), auto_submit_approved: t("승인하면 바로 제출하기")
    },
    words: { max_memory_gb: (value) => `${value} GB`, max_time_hours: (value) => t`${value}시간` }
  }
});

element("approvalList").addEventListener("click", async ({ target }) => {
  if (!target.dataset.approval) return;
  target.disabled = true;
  try {
    await apiPost(`/api/approvals/${encodeURIComponent(target.dataset.approval)}/decision`, { action: target.dataset.action, comment: "" });
  } catch (error) {
    alert(t`승인 처리 실패: ${error.message}`);
  }
  target.disabled = false;
  await refreshData();
});

let openedTemplate = null; // as the server has it. Without an id: a new one.

function fillTemplate(item) {
  const fields = element("templateForm").elements;
  const minutes = minutesOf(item.time || "01:00:00");
  const names = partitionNames();
  fields.partition.innerHTML = [...new Set([...names, ...(item.partition ? [item.partition] : [])])].map((name) => `<option>${escapeHtml(name)}</option>`).join("");
  const values = {
    name: item.name ? ownName(item.name) : "", partition: item.partition || names[0] || "", cpu: item.cpu ?? 4, gpu: item.gpu ?? 0, memory: gigabytesOf(item.memory || "16G"),
    hours: Math.floor(minutes / 60), minutes: minutes % 60, script: item.script || "#!/bin/bash\n"
  };
  Object.entries(values).forEach(([name, value]) => { fields[name].value = value; });
  fields.requires_approval.checked = item.requires_approval ?? false;
}

function readTemplate() {
  const fields = element("templateForm").elements;
  const memory = Number(fields.memory.value);
  return {
    name: fields.name.value.trim(), partition: fields.partition.value, cpu: Number(fields.cpu.value), gpu: Number(fields.gpu.value),
    memory: Number.isInteger(memory) ? `${memory}G` : `${Math.round(memory * 1024)}M`,
    time: [fields.hours, fields.minutes].map((field) => field.value.padStart(2, "0")).concat("00").join(":"),
    script: fields.script.value, requires_approval: fields.requires_approval.checked
  };
}

careForm("templateForm", "jobs", {
  data: () => openedTemplate, fill: fillTemplate, read: readTemplate,
  check: () => (readTemplate().time === "00:00:00" ? t("제한 시간을 1분 이상으로 적으세요.") : ""),
  path: "/api/job-templates",
  // What nobody touched goes back as it was written: the names that D-aquila gave are shown in the language of the reader, and "1-00:00:00" as 24 hours.
  pay: (values, shown, was) => ({ ...values, ...Object.fromEntries(Object.keys(values).filter((name) => name in was && values[name] === shown[name]).map((name) => [name, was[name]])), id: was.id || "" }),
  before: (_, was) => (was.id ? was : null),
  take: (answer) => {
    careData.templates = answer;
    openedTemplate = answer.templates.find((item) => item.id === openedTemplate.id) || openedTemplate;
  },
  after: () => { if (!isChanged(careForms.templateForm)) element("templateDialog").close(); },
  // Somebody else deleted it. Saving once more makes a new one.
  refused: ({ status }) => { if (status === 409) careForms.templateForm.filled = openedTemplate = { ...openedTemplate, id: "" }; },
  about: {
    names: {
      name: t("템플릿 이름"), partition: t("파티션"), cpu: t("CPU 코어"), gpu: t("GPU 수"), memory: t("메모리"), time: t("제한 시간"), script: t("실행할 명령"), requires_approval: t("승인을 받아야 실행하기")
    }
  }
});
careDialog("templateDialog", careForms.templateForm);

function openTemplate(item) {
  openedTemplate = item || {};
  setText("#templateTitle", item ? t("템플릿 고치기") : t("새 템플릿"));
  fillForm(careForms.templateForm, true);
  element("templateDialog").showModal();
}

element("templateNew").addEventListener("click", () => openTemplate(null));

element("templateList").addEventListener("click", async ({ target }) => {
  const item = careData.templates?.templates.find((template) => template.id === target.dataset.template);
  if (!item) return;
  if (target.dataset.action === "edit") return openTemplate(item);
  if (!window.confirm(t`${ownName(item.name)} 템플릿을 지울까요?`)) return;
  try {
    const answer = await apiPost(`/api/job-templates/${encodeURIComponent(item.id)}/delete`, {});
    careTurn += 1; // An answer that is on its way was asked before this change.
    careData.templates = answer;
    drawCare();
  } catch (error) {
    alert(t`템플릿을 지우지 못했습니다: ${error.message}`);
  }
});

// --- copies of everything, and which D-aquila this is ----------------------------------------

const BACKUP_KINDS = { night: t("밤에 자동으로 만든 사본"), hand: t("버튼으로 만든 사본"), before: t("되살리기 전의 상태") };
// The files that hold the records of D-aquila, in words. One that a later version adds has no name here yet.
const RECORDS = { "ledger.sqlite3": t("리포트의 기록"), "metrics.sqlite3": t("그래프의 기록"), "clusters.sqlite3": t("다른 클러스터의 소식") };
const missingIn = (copy) => [...new Set((copy?.without || []).map((file) => RECORDS[file] || t("다른 기록")))].join(", ");
const backupTime = (copy) => formatWhen(copy.time * 1000);
const backupLink = (name) => `/api/backups/${encodeURIComponent(name)}`;

function drawBackups() {
  const { copies, trouble, folder, keeps, failed } = careData.backups || {};
  if (!copies) return put("backupVerdict", failed ? careVerdict("off", t("확인할 수 없음"), failed) : "");
  const [newest] = copies;
  const missing = missingIn(newest);
  const whole = missing && copies.find((copy) => copy.without?.length === 0); // null: from a version that did not write it down.
  put("backupVerdict", trouble ? careVerdict("warn", t("밤에 사본을 만들지 못했습니다"), `${fromServer(trouble)} ${t("한 시간마다 자동으로 다시 시도합니다.")}`)
    : missing ? careVerdict("warn", t("마지막 사본에 빠진 기록이 있습니다"), `${t`파일이 손상되어 넣지 못한 것: ${missing}.`} ${whole ? t`모두 들어 있는 마지막 사본은 ${backupTime(whole)}에 만든 것이고, 지우지 않고 남겨 둡니다. 아래 방법으로 되살리면 설정도 그때로 돌아갑니다.` : t("모두 들어 있는 사본은 이 서버에 없습니다. 따로 내려받아 둔 사본이 있는지 찾아보세요.")}`)
      : newest ? careVerdict("ok", t`마지막 사본: ${backupTime(newest)}`, t`매일 밤 자동으로 만들고, 마지막 ${keeps}개를 남깁니다.`)
      : careVerdict("off", t("아직 사본이 없습니다"), t("오늘 밤부터 자동으로 만듭니다. 지금 하나 만들려면 아래 버튼을 누르세요.")));
  put("backupRows", copies.map((copy) => careRow({
    tone: missingIn(copy) ? "warn" : "ok", title: backupTime(copy), detail: `${BACKUP_KINDS[copy.kind] || copy.kind} · ${formatBytes(copy.size)}${missingIn(copy) ? ` · ${t`빠진 것: ${missingIn(copy)}`}` : ""}`,
    after: `<a class="ghost-action" href="${backupLink(copy.name)}" download aria-label="${escapeHtml(t`${backupTime(copy)} 사본 내려받기`)}">${t("내려받기")}</a>`
  })).join("") || `<p class="care-hint">${t("아직 없습니다.")}</p>`);
  put("backupReturn", `
    <h3>${t("사본으로 되살리기")}</h3>
    <p class="care-hint">${!onWindows() ? t("서버를 바꿨거나 설정을 잘못 고쳤을 때 씁니다. 새 서버라면 먼저 D-aquila를 설치하세요. 사본 파일을 그 서버에 옮기고, D-aquila를 내려받은 폴더에서 다음 명령을 실행합니다. 지금 있는 내용도 사본으로 남깁니다.")
    : t`서버를 바꿨거나 설정을 잘못 고쳤을 때 씁니다. D-aquila를 끄고, 다음 폴더의 내용을 다른 곳에 옮긴 뒤, 사본 파일을 그 폴더에 풀고 다시 켜세요: ${escapeHtml(folder)}`}</p>
    ${!onWindows() ? `<div class="command"><code>sudo bash scripts/install.sh --restore ${escapeHtml((whole || newest)?.name || "FILE.tar.gz")}</code><button class="ghost-action" type="button" data-copy>${t("복사")}</button></div>
    <p class="care-hint">${t`이 서버에 있는 사본의 위치: ${escapeHtml(folder)}`}</p>` : ""}`);
}

element("backupReturn").addEventListener("click", ({ target }) => {
  if ("copy" in target.dataset) copyBeside(target);
});

element("backupNow").addEventListener("click", async ({ currentTarget: button }) => {
  const say = (text, tone = "") => { element("backupSay").textContent = text; element("backupSay").className = `care-hint ${tone}`; };
  button.disabled = true;
  say(t("사본을 만들고 있습니다. 기록이 많으면 몇 분 걸립니다."));
  try {
    const { made, ...answer } = await apiPost("/api/backups/make", {});
    careTurn += 1; // An answer that is on its way was asked before this change.
    careData.backups = answer;
    const link = document.createElement("a");
    [link.href, link.download] = [backupLink(made), ""];
    link.click();
    say(t("사본을 만들었습니다. 브라우저가 내려받습니다."), "ok");
    drawCare();
  } catch (error) {
    say(error.message, "bad");
  }
  button.disabled = false;
});

// Small, for whoever is asked on the telephone which one it is.
function drawVersion() {
  if (typeof careData.admin?.version !== "string") return;
  const { version } = careData.admin;
  const line = element("careVersion");
  line.hidden = false;
  line.textContent = version ? t`D-aquila 버전 ${version}` : t("D-aquila 버전을 알 수 없음");
  line.title = !version ? t("설치 프로그램(install.sh)으로 다시 설치하면 버전이 나옵니다.") : version.endsWith("+") ? t("날짜와 번호입니다. +는 내려받은 뒤에 파일을 고쳤다는 뜻입니다.") : t("날짜와 번호입니다. 문의할 때 알려 주세요.");
}

// --- whether the way here is encrypted --------------------------------------------------------

const INSTALL_WITH = (settings) => `<div class="command"><code>sudo ${escapeHtml(settings)} bash scripts/install.sh</code><button class="ghost-action" type="button" data-copy>${t("복사")}</button></div>`;
const wayDay = (seconds) => new Date(seconds * 1000).toLocaleDateString(LOCALE, { year: "numeric", month: "long", day: "numeric" });

// Is the name in the address bar one of those in the certificate? "*.example.org" stands for one word.
function isNamed(names) {
  const here = location.hostname.replace(/^\[|\]$/g, "").toLowerCase();
  return names.includes(here) || names.includes(here.replace(/^[^.]+/, "*"));
}

const switchOn = () => `
  <section class="care-card">
    <h3>${t("켜는 방법")}</h3>
    <p class="care-hint">${t("이 서버에서, 설치할 때 받은 d-aquila 폴더로 가서 다음을 실행합니다. 지금 설정은 그대로 남습니다.")}</p>
    ${INSTALL_WITH("D_AQUILA_TLS=self")}
    <p class="care-hint">${t("인증서는 D-aquila가 만들고, 끝나기 전에 스스로 바꿉니다. 이 서버의 인증서를 이미 받아 두었다면 대신 다음처럼 실행하세요.")}</p>
    ${INSTALL_WITH("D_AQUILA_TLS_CERT=/etc/ssl/d-aquila.crt D_AQUILA_TLS_KEY=/etc/ssl/d-aquila.key")}
  </section>`;

const makeKnown = (way) => `
  <section class="care-card">
    <h3>${t("브라우저의 경고 없애기")}</h3>
    <p class="care-hint">${t("암호화는 이미 되고 있습니다. 다만 브라우저는 이 서버가 스스로 만든 인증서를 모르므로 처음에, 그리고 그 뒤로도 가끔 경고합니다. 아래 파일을 PC나 휴대전화에 한 번 등록하면 더 묻지 않습니다.")}</p>
    <a class="primary-action way-file" href="/api/tls/authority" download="d-aquila-authority.crt">${t("인증서 파일 내려받기")}</a>
    <ul class="way-steps">
      <li><strong>Windows</strong> ${t("파일을 두 번 눌러 '인증서 설치'를 고르고, 저장할 곳으로 '신뢰할 수 있는 루트 인증 기관'을 고릅니다.")}</li>
      <li><strong>macOS</strong> ${t("파일을 두 번 눌러 '키체인 접근'에 넣은 뒤, 그 안의 D-aquila 인증서를 열어 '신뢰'를 '항상 신뢰'로 바꿉니다.")}</li>
      <li><strong>${t("휴대전화")}</strong> ${t("아이폰은 파일을 연 뒤 설정에서 프로파일을 설치하고, '일반', '정보', '인증서 신뢰 설정'을 차례로 열어 켭니다. 안드로이드는 설정에서 'CA 인증서'를 찾아 이 파일을 고릅니다.")}</li>
    </ul>
    <details class="advanced-fields"><summary>${t("받은 파일이 맞는지 확인하기")}</summary><p class="care-hint">${t("파일을 열면 나오는 지문(SHA-256)이 다음과 같아야 합니다.")}</p><p class="way-mark">${escapeHtml(way.fingerprint)}</p></details>
  </section>`;

function wayRows(way) {
  const port = way.port === 443 ? "" : `:${way.port}`;
  // Those that lead to this server only from itself help nobody, unless a tunnel comes out there.
  const others = way.names.filter((name) => !/^(localhost|127\..*|::1)$/.test(name));
  const names = (way.local_only || !others.length ? way.names : others).map((name) => `https://${name.includes(":") ? `[${name}]` : name}${port}`);
  const known = isNamed(way.names);
  return `<section class="care-card"><h3>${t("인증서에 적힌 주소")}</h3>
    <p class="care-hint">${t("브라우저는 이 가운데 하나로 열 때만 인증서를 받아들입니다.")}</p>
    <p class="way-names">${names.map((name) => `<code>${escapeHtml(name)}</code>`).join(" ")}</p>
    ${known || location.protocol !== "https:" ? "" : careRow({
      tone: "warn", title: t`지금 연 주소가 인증서에 없습니다: ${location.hostname}`,
      detail: way.wanted === "self" ? t("'장애 알림'의 '알림을 누르면 열릴 주소'에 이 주소를 적으면, 10분 안에 그 이름을 넣은 인증서를 새로 만듭니다. 그러면 브라우저가 한 번 더 경고합니다.") : t("이 이름이 들어 있는 인증서를 새로 받으세요."),
      go: way.wanted === "self" && can("alerts.manage") ? ["care:alarms", t("장애 알림 열기")] : null
    })}</section>`;
}

function drawPrivate() {
  const way = careData.way;
  if (!way?.names) return put("privateState", careVerdict("off", way?.failed ? t("암호화를 확인하지 못했습니다") : t("확인하는 중"), way?.failed || t("잠시만 기다리세요.")));
  if (way.on) {
    const left = way.until - Date.now() / 1000;
    const [tone, title] = left <= 0 ? ["bad", t("인증서 기간이 끝났습니다")] : left < 14 * 86400 ? ["warn", t("인증서 기간이 곧 끝납니다")] : ["ok", t("접속이 암호화됩니다")];
    const until = way.wanted === "self" ? t`인증서는 ${wayDay(way.until)}까지입니다. 끝나기 전에 D-aquila가 스스로 새로 만듭니다.` : t`받아 둔 인증서는 ${wayDay(way.until)}까지입니다. 새 파일을 같은 곳에 두면 10분 안에 바꿔 씁니다.`;
    return put("privateState", careVerdict(tone, title, until) + (way.trouble ? careRow({ tone: "warn", title: t("새 인증서를 쓰지 못했습니다"), detail: fromServer(way.trouble) }) : "") + (way.authority ? makeKnown(way) : "") + wayRows(way));
  }
  if (way.wanted) {
    const [next, command] = way.taken
      ? [t("그래서 암호화 없이 켜졌습니다. 다른 포트로 열려면, 설치할 때 받은 d-aquila 폴더로 가서 다음을 실행하세요. 그 프로그램을 껐다면 D-aquila만 다시 켜면 됩니다."), INSTALL_WITH("D_AQUILA_TLS_PORT=9443")]
      : [t("그래서 암호화 없이 켜졌습니다. 고친 뒤 서버에서 다음을 실행하세요."), `<div class="command"><code>sudo docker restart d-aquila</code><button class="ghost-action" type="button" data-copy>${t("복사")}</button></div>`];
    return put("privateState", careVerdict("bad", t("암호화를 켜지 못했습니다"), `${fromServer(way.trouble)} ${next}`) + command);
  }
  if (way.proxy || location.protocol === "https:") return put("privateState", careVerdict("ok", t("접속이 암호화됩니다"), t("D-aquila 앞에 둔 프록시가 암호화합니다. 인증서도 그 프록시에서 관리합니다.")));
  if (way.local_only) return put("privateState", careVerdict("ok", t("접속이 암호화됩니다"), t("SSH 터널로만 열리고, 터널이 암호화합니다. 따로 할 일이 없습니다.")));
  return put("privateState", careVerdict("todo", t("로그인 비밀번호가 암호화되지 않은 채 오갑니다"), t("같은 네트워크를 엿볼 수 있는 사람이 비밀번호를 알아낼 수 있습니다. 이 비밀번호로는 서버에도 로그인할 수 있습니다.")) + switchOn());
}

element("privateState").addEventListener("click", ({ target }) => {
  if ("copy" in target.dataset) copyBeside(target);
});

// --- the list on the left, and loading --------------------------------------------------------

function careStates() {
  const { admin, alarms, access, links, policy, clusterSetup, backups, way } = careData;
  const states = {};
  if (admin?.checks) {
    const [wrong, missing, unknown] = ["warn", "todo", "unknown"].map(checksIn);
    const different = new Set(admin.versions.flatMap(othersOf)).size;
    const dated = [...admin.warranty.servers, ...admin.warranty.others].filter((row) => row.days !== null);
    const ending = dated.filter((row) => row.days <= admin.warranty.soon).length;
    states.checks = wrong ? ["warn", t`확인할 것 ${wrong}가지`] : missing ? ["todo", t`설정할 것 ${missing}가지`] : unknown ? ["off", t("확인할 수 없음")] : ["ok", t("모두 정상")];
    states.versions = !admin.versions.length ? ["off", t("정보 없음")] : different ? ["warn", t`${different}대가 다름`] : ["ok", admin.versions.some((row) => row.versions.length > 1) ? t("이상 없음") : t("모두 같음")];
    states.warranty = ending ? ["warn", t`확인할 장비 ${ending}대`] : dated.length ? ["ok", t`날짜를 적은 장비 ${dated.length}대`] : ["todo", t("날짜 없음")];
    states.place = admin.site.name ? ["ok", admin.site.name] : ["todo", t("이름 없음")];
  }
  if (links?.auth) {
    const wrong = allLinks().filter((link) => ["warn", "bad"].includes(link.tone));
    states.links = wrong.length ? [wrong.some((link) => link.tone === "bad") ? "bad" : "warn", t`${wrong[0].title} 확인`] : links.disks.hidden.length ? ["todo", t`${t("디스크")} 확인`] : ["ok", t("모두 연결됨")];
  }
  if (alarms?.in_use) states.alarms = brokenAlarms(alarms).length ? ["bad", t("보내지 못함")] : cutAlarms(alarms).length ? ["bad", t("연결되지 않음")] : failedAlarms(alarms).length ? ["warn", t("일부에게만 보냄")] : !alarms.in_use.length ? ["todo", Object.values(alarms.ways).includes("events") ? t("작업과 승인만") : t("꺼져 있음")] : ["ok", t`켜짐: ${alarms.in_use.map((name) => wayName(name)).join(", ")}`];
  if (access?.access_model) {
    const { access_model: model } = access;
    const users = new Set([...model.installed_admins.users, ...Object.keys(ROLES).flatMap((role) => model[`${role}_users`])]).size;
    const groups = new Set([...model.installed_admins.groups, ...Object.keys(ROLES).flatMap((role) => model[`${role}_groups`])]).size;
    states.people = links?.auth?.mode === "disabled" ? ["off", t("로그인 없음")] : ["ok", t`${users}명, 그룹 ${groups}개`];
  }
  if (way?.names) states.private = way.on ? (way.trouble || way.until - Date.now() / 1000 < 14 * 86400 ? ["warn", t("인증서 확인")] : ["ok", t("켜짐")]) : way.wanted ? ["bad", t("켜지 못함")] : way.proxy || way.local_only || location.protocol === "https:" ? ["ok", t("암호화됨")] : ["todo", t("꺼져 있음")];
  if (clusterSetup?.clusters) states.clusters = clusterCareState(clusterSetup);
  if (careData.services?.services) states.services = servicesCareState(careData.services);
  if (backups?.copies) {
    const [newest] = backups.copies;
    states.backup = backups.trouble ? ["warn", t("만들지 못함")] : missingIn(newest) ? ["warn", t("빠진 기록 있음")] : backups.away?.late ? ["warn", t("이 서버에만 있음")] : newest ? ["ok", backupTime(newest)] : ["off", t("아직 없음")];
  }
  if (policy?.policy) {
    const waiting = latestApprovals.filter((item) => item.status === "pending").length;
    states.jobs = waiting ? ["warn", t`승인 요청 ${waiting}건`] : policy.policy.enabled ? ["ok", t("제출할 수 있음")] : ["off", t("제출 꺼짐")];
  }
  return states;
}

// Which answer each part lives on.
const CARE_ANSWERS = { checks: "admin", versions: "admin", warranty: "admin", place: "admin", links: "links", alarms: "alarms", people: "access", private: "way", clusters: "clusterSetup", services: "services", jobs: "policy", backup: "backups" };

const CARE_PAGES = {
  checks: drawChecks, versions: drawVersions, warranty: () => { drawWarrantyNews(); fillForm(careForms.warrantyForm); }, links: () => { drawLinks(); drawReaders(); drawKubeCare(); }, alarms: drawAlarms,
  people: () => { drawPeoplePage(); drawScreens(); }, private: drawPrivate, place: () => fillForm(careForms.placeForm), clusters: () => drawClusterSetup(), jobs: drawJobSettings, backup: () => { drawBackups(); drawAway(); }, services: () => drawServicesPage()
};

function drawCare() {
  const states = careStates();
  drawVersion();
  document.querySelectorAll("[data-care]").forEach((item) => {
    const [tone, text] = states[item.dataset.care] || ["off", careData[CARE_ANSWERS[item.dataset.care]]?.failed ? t("확인할 수 없음") : t("확인하는 중")];
    item.dataset.tone = tone;
    item.querySelector("small").textContent = text;
  });
  const asked = CARE_ANSWERS[carePage];
  put("careOld", careLate[asked] ? escapeHtml(t`${formatWhen(careCame[asked])}에 불러온 내용입니다. 새로 불러오지 못했습니다: ${careLate[asked]}`) : "");
  CARE_PAGES[carePage]();
}

function turnCarePage(page) {
  carePage = page;
  document.querySelectorAll("[data-care]").forEach((item) => {
    if (item.dataset.care === page) item.setAttribute("aria-current", "page");
    else item.removeAttribute("aria-current");
  });
  document.querySelectorAll("[data-care-page]").forEach((panel) => { panel.hidden = panel.dataset.carePage !== page; });
  drawCare();
}

// On a phone there is room for the list or for one part.
function openCare(page) {
  tellAddress();
  turnCarePage(page);
  element("care").classList.add("open");
  showCareTop();
}

function showCareTop() {
  const { top } = element("care").getBoundingClientRect();
  if (top < 0) window.scrollBy(0, top - 90);
}

function showCareList() {
  element("care").classList.remove("open");
  turnCarePage(carePage);
  loadCare();
}

// Another person signs in: nothing of the one before stays.
function resetCare() {
  careTurn += 1;
  Object.keys(careData).forEach((name) => { delete careData[name]; });
  accountsNext = 0;
  Object.values(careForms).forEach((entry) => {
    entry.form.reset();
    Object.assign(entry, { source: "", saved: null, filled: null });
    setClashes(entry, []);
    showChange(entry);
  });
  resetServices();
  resetSupport();
  resetReaders();
  resetScreens();
  [watched, openedTemplate] = [{}, null];
  [careAsked, careLate].forEach((names) => Object.keys(names).forEach((name) => { delete names[name]; }));
  put("careOld", "");
  element("arrayForm").reset();
  element("clusterAddForm").reset();
  element("clusterAddForm").hidden = true;
  element("centerForm").reset();
  element("pauseForm").hidden = true;
  setText("#troubleSays", "");
  ["pauseRows", "alarmTroubles"].forEach((id) => put(id, ""));
  [alarmPeople, telegramChats, nextChats] = [[], [], []];
  ["aliveState", "nextState", "nextChats", "nextTestResult"].forEach((id) => put(id, ""));
  ["warrantyNews", "warrantyServers", "warrantyOthers", "diskLink", "arrayResult", "watchedLists", "alarmPeople", "alarmChats", "alarmProblems", "alarmEvents", "alarmTestResult", "peopleList", "roleTable", "policyPartitions", "clusterSentRows", "privateState", "backupVerdict", "backupAway", "backupRows", "backupSay"].forEach((id) => {
    written.delete(element(id)); // Otherwise the next person gets nothing when the same stands there again.
    element(id).innerHTML = "";
  });
  carePage = "checks";
}

// On a server where something does not answer, one of these can take longer than the 15 seconds until the page asks again. The question that is on
// its way counts then. Only what was asked before a change is thrown away.
async function loadCare(again = false) {
  if (!can("ops.view")) return;
  const [linux, jobsHere] = [!onWindows(), !onWindows() && !onlyWatches()];
  const ask = (name, path, there = true) => {
    if (!there) return undefined;
    const asked = careAsked[name];
    if (asked?.turn === careTurn && (asked.again || !again)) return asked.answer;
    const own = { again, turn: careTurn };
    careAsked[name] = own;
    own.answer = apiGet(path, 30000).catch((error) => ({ failed: error.message })).then((answer) => {
      if (careAsked[name] !== own) return;
      delete careAsked[name];
      if (own.turn !== careTurn || changesWaiting) return;
      // One answer that got lost is no reason to take away what is on the screen. But the screen says that it is not from now.
      const stays = answer.failed && careData[name] && !careData[name].failed;
      careLate[name] = stays ? answer.failed : "";
      if (!stays) [careData[name], careCame[name]] = [answer, Date.now()];
      drawCare();
    });
    return own.answer;
  };
  await Promise.all([
    ask("admin", `/api/admin?fresh=${again}`), ask("alarms", "/api/alert-channels"), ask("clusterSetup", "/api/clusters/settings"), ask("services", "/api/services"), ask("kube", "/api/kubernetes/settings", linux && can("admin.manage")), ask("readers", "/api/readers", linux && can("admin.manage")), ask("screens", "/api/screens", linux && can("admin.manage")), ask("backups", "/api/backups", can("admin.manage")), ask("access", "/api/access-model", linux), ask("links", "/api/discovery", linux), ask("way", "/api/tls", linux),
    ask("watched", "/api/prometheus/config", linux && installed.collects), ask("policy", "/api/job-policy", jobsHere), ask("partitions", "/api/partitions", jobsHere), ask("templates", "/api/job-templates", jobsHere)
  ]);
}

element("care").addEventListener("click", ({ target }) => {
  const page = target.closest("[data-care]")?.dataset.care;
  if (page) openCare(page);
});
// A line that says what to do can lead there from any screen.
document.querySelector(".main").addEventListener("click", ({ target }) => {
  const [kind, place, part] = target.closest("[data-go]")?.dataset.go.split(":") || [];
  if (kind === "care") {
    if (currentView !== "settings") openView("settings");
    openCare(place);
  }
  if (part && place === "logs") logTab = part;
  if (part && place === "hardware") [hardTab, partServer] = [part, null];
  if (kind === "view") openView(place);
});
element("careBack").addEventListener("click", () => {
  tellAddress();
  element("care").classList.remove("open");
  showCareTop();
});
