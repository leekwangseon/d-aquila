// Planned work: which servers somebody works on, and when. The list and its form stand on the page of the troubles, beside the pauses. While a plan goes on
// every page says so at its top, and the next one stands on the overview. All of it comes with /api/problems (backend/planned.py), and the times are those
// of the clock at the server. Loaded after pauses.js, whose pieces it uses.

const PLAN_NTH = { 1: t("첫째"), 2: t("둘째"), 3: t("셋째"), 4: t("넷째"), 5: t("마지막", "nth") };
let planEdited = ""; // the id of the plan that somebody changes

const plansNow = () => troubleAnswer?.plans || [];
const planZone = () => troubleAnswer?.zone || undefined;
// The first of January 2024 was a Monday, and so is day 0 on the server.
const planDayName = (day, weekday = "short") => new Date(Date.UTC(2024, 0, 1 + day)).toLocaleDateString(LOCALE, { weekday, timeZone: "UTC" });
const PLAN_HOURS = { hour: "2-digit", minute: "2-digit", hourCycle: "h23" };
const planTime = (seconds) => new Date(seconds * 1000).toLocaleString(LOCALE, { month: "short", day: "numeric", weekday: "short", ...PLAN_HOURS, timeZone: planZone() });
// Nobody needs to read the same day twice.
const planEnd = (begin, end) => (planField(begin).slice(0, 10) === planField(end).slice(0, 10) ? new Date(end * 1000).toLocaleTimeString(LOCALE, { ...PLAN_HOURS, timeZone: planZone() }) : planTime(end));
// As the fields of a form want it: 2026-07-05T02:00. In Swedish a time is written like that.
const planField = (seconds) => new Date(seconds * 1000).toLocaleString("sv-SE", { year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", timeZone: planZone() }).replace(" ", "T");
const planWhere = ({ servers }, most = 3) => (servers.length ? manyNames(servers.map(shownName), most) : t("모든 서버와 장비"));
const isPlanOver = ({ now }) => Boolean(now) && serverSeconds() >= now.end; // The servers may still be starting.

function planRhythm({ repeat, days, nth }) {
  if (repeat === "week") return t`매주 ${days.map((day) => planDayName(day)).join(", ")}`;
  return repeat === "month" ? t`매달 ${PLAN_NTH[nth]} ${planDayName(days[0], "long")}` : "";
}

function planWhen(plan) {
  const { now, next } = plan;
  if (now) return isPlanOver(plan) ? t`끝났습니다. ${planTime(now.until)}까지 서버가 켜지기를 기다립니다` : t`지금 하는 중, ${planTime(now.end)}까지`;
  return next ? t`${planTime(next.begin)}부터 ${planEnd(next.begin, next.end)}까지` : t("더 남은 날이 없습니다");
}

function planRow(plan) {
  const { id, name, now, next, left_out: leftOut, last, by } = plan;
  const button = (what, text, key = "") => `<button class="ghost-action" type="button" data-plan="${what}" data-id="${escapeHtml(id)}" data-key="${escapeHtml(key)}">${text}</button>`;
  const rhythm = planRhythm(plan);
  return careRow({
    tone: now ? "todo" : "off", title: name,
    detail: [planWhen(plan), planWhere(plan), rhythm, leftOut && t`${planTime(leftOut.begin)}은 건너뜀`, rhythm && t`${last}까지 되풀이`, by].filter(Boolean).join(" · "),
    after: mayCare() ? `<span class="gear-buttons">${[
      now && !isPlanOver(plan) && button("end", t("지금 끝내기")), rhythm && next && button("skip", t("다음 번 건너뛰기"), next.key), leftOut && button("unskip", t("건너뛰지 않기"), leftOut.key),
      button("edit", t("바꾸기")), button("remove", t("지우기"))
    ].filter(Boolean).join("")}</span>` : ""
  });
}

// The problems stand below the plans, and they matter more: above them is only what goes on now, or the next one.
function planRows(plans) {
  if (!plans.length) return "";
  const rows = plans.map(planRow), first = Math.max(plans.filter(({ now }) => now).length, 1), rest = rows.slice(first);
  return `<h3>${t("점검 일정")}</h3>${rows.slice(0, first).join("")}${rest.length ? `<details class="advanced-fields"><summary>${t`점검 ${rest.length}개 더 보기`}</summary><div class="care-rows">${rest.join("")}</div></details>` : ""}`;
}

// What stands at the top of every page while a plan goes on. Whoever may not see the servers learns only that somebody works on them.
function planNote(plans, work) {
  const running = plans.filter(({ now }) => now);
  if (running.length) {
    const line = (plan) => `<span><strong>${escapeHtml(isPlanOver(plan) ? t`계획된 작업이 끝났습니다: ${plan.name}` : t`계획된 작업 중: ${plan.name}`)}</strong> ${escapeHtml(isPlanOver(plan)
      ? t`${planWhere(plan)} · ${planTime(plan.now.until)}까지 서버가 켜지기를 기다린 뒤, 남은 장애가 있으면 알려 드립니다.`
      : t`${planWhere(plan)} · ${planTime(plan.now.end)}까지 · 그동안 여기의 장애는 알리지 않습니다.`)}</span>`;
    return `<div>${running.slice(0, 3).map(line).join("")}${running.length > 3 ? `<span>${t`그 밖에 ${running.length - 3}개가 더 있습니다.`}</span>` : ""}</div><button class="ghost-action" type="button" data-go="view:troubles">${t("점검 일정 보기")}</button>`;
  }
  if (!work) return "";
  return `<span>${escapeHtml(work.all ? t`계획된 작업을 하고 있습니다. ${planTime(work.until)}까지 서버를 쓰지 못할 수 있습니다.` : t`일부 서버에서 계획된 작업을 하고 있습니다. ${planTime(work.until)}까지 그 서버를 쓰지 못할 수 있습니다.`)}</span>`;
}

function drawPlans() {
  const plans = plansNow(), note = planNote(plans, troubleAnswer?.work), next = plans.find((plan) => plan.next);
  put("planNote", note);
  element("planNote").hidden = !note;
  put("planRows", planRows(plans));
  put("planNext", next && !plans.some(({ now }) => now) ? `<button class="more-events" type="button" data-go="view:troubles">${escapeHtml(t`다음 점검: ${next.name}, ${planTime(next.next.begin)}부터, ${planWhere(next)}`)}</button>` : "");
  element("planAdd").hidden = !mayCare();
  if (!mayCare()) element("planForm").hidden = true;
  // The list of the servers can come later than somebody opens the form.
  if (element("planForm").hidden === false && pausableNames(planChosen()).length > planBoxes().length) drawPlanNames(planChosen());
}

function resetPlans() {
  planEdited = "";
  element("planForm").hidden = true;
  drawPlans();
}

// --- the form -------------------------------------------------------------------------------------

const planPart = (name) => element("planForm").querySelector(`[name="${name}"]:checked`)?.value;
const planBoxes = () => [...element("planNames").querySelectorAll("input")];
const planChosen = () => planBoxes().filter(({ checked }) => checked).map(({ value }) => value);
const planDays = () => [...element("planDays").querySelectorAll("input:checked")].map(({ value }) => Number(value));
const isForAll = () => planPart("plan-where") === "all";

// chosen: the servers that are ticked. Returns the names of all.
function drawPlanNames(chosen = []) {
  const names = pausableNames(chosen), ticked = new Set(chosen.map(oneName));
  put("planNames", names.map((name) => `<label><input type="checkbox" value="${escapeHtml(name)}" />${escapeHtml(shownName(name))}</label>`).join(""));
  planBoxes().forEach((box) => { box.checked = ticked.has(oneName(box.value)); });
  drawPlanRacks();
  return names;
}

// Only where servers were put into racks is there anything to choose from.
function drawPlanRacks() {
  const here = new Map(planBoxes().map(({ value }) => [oneName(value), value]));
  const racks = shownRacks().map((rack) => ({ id: rack.id, title: rackTitle(rack), names: shownServers().filter((server) => server.rack === rack.id && here.has(oneName(server.name))).map((server) => here.get(oneName(server.name))) })).filter(({ names }) => names.length);
  element("planRacks").hidden = racks.length < 2;
  put("planRacks", racks.map(({ title, names }) => `<button class="ghost-action" type="button" data-names="${escapeHtml(JSON.stringify(names))}">${escapeHtml(t`${title} 모두 (${names.length}대)`)}</button>`).join(""));
}

function drawPlanForm() {
  const repeat = element("planRepeat").value, chosen = planChosen().length;
  const [from, to] = [element("planFrom").value, element("planTo").value];
  element("planServers").hidden = isForAll();
  setText("#planCount", chosen ? t`${chosen}대를 골랐습니다.` : "");
  setText("#planQuiet", isForAll()
    ? t("그동안 모든 장애를 알리지 않습니다. 공유 저장소, 서버실 온도와 정전, 서비스 감시와 정기 작업도 마찬가지입니다. 일부만 점검하면 서버를 고르세요.")
    : t("고른 서버의 장애만 알리지 않습니다. 공유 저장소, Slurm, 서비스 감시, 정기 작업처럼 서버 하나의 일이 아닌 장애는 그동안에도 알립니다."));
  [element("planDays").hidden, element("planMonth").hidden, element("planEndField").hidden] = [repeat !== "week", repeat !== "month", repeat !== ""];
  setText("#planDayText", repeat ? t("이날부터") : t("시작하는 날"));
  const zone = planZone(), elsewhere = zone && zone !== Intl.DateTimeFormat().resolvedOptions().timeZone;
  setText("#planClock", [repeat && from && to && to <= from ? t`다음 날 ${to}에 끝납니다.` : "", elsewhere ? t`서버가 있는 곳의 시각(${zone})으로 적으세요.` : ""].filter(Boolean).join(" "));
}

function openPlan(plan = null) {
  rememberOpener(element("planForm"));
  element("planForm").reset();
  planEdited = plan?.id || "";
  const hour = Math.ceil(serverSeconds() / 3600) * 3600;
  const [begin, end] = plan ? [plan.begin, plan.end] : [planField(hour), planField(hour + 7200)];
  const names = drawPlanNames(plan?.servers);
  setText("#planTitle", plan ? t`'${plan.name}' 바꾸기` : t("점검 일정 잡기"));
  element("planName").value = plan?.name || "";
  // Where there is only one server, nobody has to choose it. While their list has not come, nobody knows that, and a plan must not become one for everything.
  element("planWhere").hidden = Boolean(lastGood("nodes")) && names.length === 1 && !plan?.servers.length;
  element("planForm").querySelector(`[name="plan-where"][value="${element("planWhere").hidden || (plan && !plan.servers.length) ? "all" : "some"}"]`).checked = true;
  element("planRepeat").value = plan?.repeat || "";
  [element("planDay").value, element("planFrom").value] = begin.split("T");
  [element("planEndDay").value, element("planTo").value] = end.split("T");
  element("planDays").querySelectorAll("input").forEach((box) => { box.checked = plan?.repeat === "week" && plan.days.includes(Number(box.value)); });
  if (plan?.repeat === "month") [element("planNth").value, element("planWeekday").value] = [plan.nth, plan.days[0]];
  setText("#planSays", "");
  if (!rackData) loadRacks().then(() => { if (!element("planForm").hidden) drawPlanRacks(); });
  drawPlanForm();
  element("planForm").hidden = false;
  element("planForm").scrollIntoView({ block: "nearest" });
  element("planName").focus({ preventScroll: true });
}

// What the server wants to know. After midnight it is the next day, and only a plan for once can go on for longer.
function typedPlan() {
  const [day, from, to, repeat] = ["planDay", "planFrom", "planTo", "planRepeat"].map((id) => element(id).value);
  const next = day && new Date(Date.parse(`${day}T00:00Z`) + 86400000).toISOString().slice(0, 10);
  return {
    id: planEdited, name: element("planName").value.trim(), everything: isForAll(), servers: isForAll() ? [] : planChosen(), more: isForAll() ? "" : element("planMore").value.trim(), repeat,
    days: repeat === "week" ? planDays() : repeat === "month" ? [Number(element("planWeekday").value)] : [], nth: repeat === "month" ? Number(element("planNth").value) : 0,
    begin: `${day}T${from}`, end: `${repeat ? (to > from ? day : next) : element("planEndDay").value}T${to}`
  };
}

element("planDays").innerHTML = [0, 1, 2, 3, 4, 5, 6].map((day) => `<label><input type="checkbox" value="${day}" />${planDayName(day)}</label>`).join("");
element("planWeekday").innerHTML = [0, 1, 2, 3, 4, 5, 6].map((day) => `<option value="${day}">${planDayName(day, "long")}</option>`).join("");
element("planNth").innerHTML = Object.entries(PLAN_NTH).map(([nth, text]) => `<option value="${nth}">${text}</option>`).join("");

element("planAdd").addEventListener("click", () => openPlan());
element("planCancel").addEventListener("click", () => closeForm(element("planForm")));
element("planForm").addEventListener("keydown", (event) => { if (event.key === "Escape") closeForm(element("planForm")); });
element("planForm").addEventListener("change", ({ target }) => {
  const day = element("planDay").value;
  if (target.id === "planDay" && element("planEndDay").value < day) element("planEndDay").value = day;
  if (target.id === "planRepeat" && day) { // Whoever chose a Sunday means Sundays.
    const weekday = (new Date(`${day}T00:00Z`).getUTCDay() + 6) % 7;
    if (!planDays().length) element("planDays").querySelector(`[value="${weekday}"]`).checked = true;
    element("planWeekday").value = weekday;
    element("planNth").value = Math.min(Math.ceil(Number(day.slice(8)) / 7), 5);
  }
  drawPlanForm();
});
element("planRacks").addEventListener("click", ({ target }) => {
  const names = new Set(JSON.parse(target.closest("[data-names]")?.dataset.names || "[]"));
  const boxes = planBoxes().filter(({ value }) => names.has(value)), all = boxes.every(({ checked }) => checked);
  boxes.forEach((box) => { box.checked = !all; });
  drawPlanForm();
});
element("planForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const plan = typedPlan();
  const asks = plan.repeat ? t("점검할 때마다 모든 장애의 알림이 멈춥니다. 이대로 저장할까요?") : element("planWhere").hidden ? "" : t("점검하는 동안 모든 서버와 장비의 장애 알림이 멈춥니다. 이대로 저장할까요?");
  if (plan.everything && asks && !window.confirm(asks)) return;
  const button = event.target.querySelector('[type="submit"]');
  const done = await careFor("/api/plans", plan, button, "#planSays");
  button.disabled = false;
  if (!done) return;
  closeForm(element("planForm"));
  const more = element("planRows").querySelector("details"); // What was just saved may stand there.
  if (more) more.open = true;
});
element("planRows").addEventListener("click", ({ target }) => {
  const button = target.closest("[data-plan]"), { plan: what, id, key } = button?.dataset || {};
  const plan = plansNow().find((row) => row.id === id);
  if (!plan) return;
  if (what === "edit") openPlan(plan);
  else if (what === "remove") {
    if (window.confirm(plan.now ? t`'${plan.name}' 점검을 지울까요? 지금 하는 중이라 알림이 바로 다시 켜집니다.` : t`'${plan.name}' 점검을 지울까요?`)) careFor("/api/plans/remove", { id }, button);
  } else if (what === "end") careFor("/api/plans/end", { id }, button);
  else careFor("/api/plans/skip", { id, key, skip: what === "skip" }, button);
});
