// What is wrong now, who looks after it, and for which servers nobody is told anything for a while. It stands at the top of
// "장애 알림" in the settings. Loaded after settings.js, whose pieces it uses.

const FIRST_TROUBLES = 6;
const MOST_PAUSE_DAYS = 30;
// The same server is "gpu01" in one list and "gpu01.cluster" in another, like one_name in backend/care.py.
const oneName = (name) => (/^[\d.]+$|:/.test(name) ? name : name.split(".")[0]).toLowerCase();
const mayCare = () => !!careData.problems?.may;

const does = (...buttons) => (buttons.filter(Boolean).length ? `<span class="care-does">${buttons.filter(Boolean).join("")}</span>` : "");
const doButton = (what, value, text) => `<button class="ghost-action" type="button" data-${what}="${escapeHtml(value)}">${text}</button>`;

function pausedRow({ id, server, until, by, why }) {
  return careRow({
    tone: "off", title: server ? t`${shownName(server)}: 알림을 멈췄습니다` : t("모든 알림을 멈췄습니다"),
    detail: [t`${formatWhen(until * 1000)}까지 멈춤`, by, why].filter(Boolean).join(" · "),
    after: mayCare() ? does(doButton("resume", id, t("다시 알리기"))) : ""
  });
}

function troubleRow(row, pauses) {
  const { key, report, urgent, sure, server, title, detail, since, taken, paused } = row;
  const resting = paused && !pauses.some((pause) => !pause.server || oneName(pause.server) === oneName(server));
  const words = [
    sure ? t`${formatWhen(since * 1000)}부터` : t("방금 시작됨"), taken && t`${taken.by} 님이 보고 있습니다`,
    resting ? t("Slurm의 점검 예약 동안에는 알리지 않습니다") : paused && t("알림 멈춤"), fromServer(detail || "")
  ];
  return careRow({
    tone: urgent ? "bad" : "warn", title: fromServer(title), detail: words.filter(Boolean).join(" · "),
    after: does(
      mayCare() && (taken ? doButton("release", key, t("맡기 취소")) : doButton("take", key, t("제가 볼게요"))), mayCare() && server && !paused && doButton("pause", server, t("알림 멈추기")),
      sure && report && can("ops.view") && doButton("incident", report, t("보고서"))
    )
  });
}

function drawOpenTroubles() {
  const { problems, pauses = [], looked, failed } = careData.problems || {};
  element("pauseAll").hidden = !mayCare() || pauses.some((pause) => !pause.server);
  if (!mayCare()) element("pauseForm").hidden = true;
  if (!problems) {
    put("troubleRows", careRow({ tone: "off", title: failed ? t("장애 목록을 불러오지 못했습니다") : t("확인하는 중"), detail: failed || t("잠시만 기다리세요.") }));
    return;
  }
  // The urgent ones that nobody looks after come first.
  const order = ({ urgent, taken, paused }) => (paused ? 4 : taken ? 2 : 0) + (urgent ? 0 : 1);
  const rows = problems.slice().sort((a, b) => order(a) - order(b) || a.since - b.since).map((row) => troubleRow(row, pauses));
  const more = rows.length > FIRST_TROUBLES + 2 ? rows.splice(FIRST_TROUBLES) : [];
  put("troubleRows", pauses.map(pausedRow).join("")
    + (rows.join("") || careRow(looked === null ? { tone: "off", title: t("처음으로 살펴보는 중입니다"), detail: t("1분 안에 결과가 나옵니다.") } : { tone: "ok", title: t("지금은 장애가 없습니다"), detail: t("30초마다 다시 확인합니다.") }))
    + (more.length ? `<details class="advanced-fields"><summary>${t`나머지 ${more.length}건 보기`}</summary><div class="care-rows">${more.join("")}</div></details>` : ""));
}

async function careFor(what, payload, control) {
  careTurn += 1; // An answer that is on its way was asked before this change.
  if (control) control.disabled = true;
  try {
    const answer = await apiPost(`/api/problems/${what}`, payload);
    careTurn += 1; // So was one that was asked while this was on its way.
    careData.problems = answer;
    troubleTurn += 1; // The overview shows the same list.
    keepTroubles(answer);
    setText("#troubleSays", "");
    drawCare();
    return true;
  } catch (error) {
    setText("#troubleSays", error.message);
    if (control) control.disabled = false;
    return false;
  }
}

element("troubleRows").addEventListener("click", ({ target }) => {
  const button = target.closest("button");
  if (!button) return;
  const { take, release, resume, pause, incident } = button.dataset;
  if (take || release) careFor("take", { key: take || release, on: !!take }, button);
  if (resume) careFor("resume", { id: resume }, button);
  if (pause) openPause(pause);
  if (incident) openIncident(incident);
});

// --- the form for a pause ---------------------------------------------------------------------

// The server ends a pause by its own clock. With a PC that is two hours ahead, "one hour" would keep every alarm quiet for three.
const pauseClock = () => serverSeconds() * 1000;

// Nine in the morning, so many days from today.
function morning(days) {
  const day = new Date(pauseClock());
  day.setDate(day.getDate() + days);
  day.setHours(9, 0, 0, 0);
  return day;
}

const dayOf = (date) => [date.getFullYear(), date.getMonth() + 1, date.getDate()].map((part) => String(part).padStart(2, "0")).join("-");
const pauseUntil = () => element("pauseForm").querySelector('input[name="pause-until"]:checked').value;

function openPause(server = "") {
  const names = new Map([...allServers().map(({ name }) => name), ...typedGear().map(({ name }) => `gear:${name}`), ...(careData.problems?.problems || []).map((row) => row.server), server].filter(Boolean).map((name) => [oneName(name), name]));
  const list = [...names.values()].sort((a, b) => shownName(a).localeCompare(shownName(b), LOCALE, { numeric: true }));
  rememberOpener(element("pauseForm"));
  element("pauseForm").reset();
  element("pauseServer").innerHTML = `<option value="">${t("모든 서버와 장비")}</option>${list.map((name) => `<option value="${escapeHtml(name)}">${escapeHtml(shownName(name))}</option>`).join("")}`;
  element("pauseServer").value = names.get(oneName(server)) || "";
  const last = morning(MOST_PAUSE_DAYS);
  if (last - pauseClock() > MOST_PAUSE_DAYS * 86400000) last.setDate(last.getDate() - 1);
  Object.assign(element("pauseDay"), { min: dayOf(morning(1)), max: dayOf(last), value: dayOf(morning(2)) });
  setText("#pauseSays", "");
  element("pauseDayField").hidden = true;
  element("pauseForm").hidden = false;
  element("pauseForm").scrollIntoView({ block: "nearest" });
  element("pauseServer").focus({ preventScroll: true });
}

element("pauseAll").addEventListener("click", () => openPause());
element("pauseCancel").addEventListener("click", () => closeForm(element("pauseForm")));
element("pauseForm").addEventListener("keydown", (event) => { if (event.key === "Escape") closeForm(element("pauseForm")); });
element("pauseForm").addEventListener("change", () => { element("pauseDayField").hidden = pauseUntil() !== "day"; });
element("pauseForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const chosen = pauseUntil();
  const until = chosen === "hour" ? pauseClock() + 3600000 : chosen === "tomorrow" ? morning(1).getTime() : new Date(`${element("pauseDay").value}T09:00`).getTime();
  if (!(until > pauseClock())) {
    setText("#pauseSays", t("내일이나 그 뒤의 날짜를 고르세요."));
    return;
  }
  const button = event.target.querySelector('[type="submit"]');
  const done = await careFor("pause", { server: element("pauseServer").value, until: until / 1000, why: element("pauseWhy").value.trim() }, button);
  button.disabled = false;
  if (done) closeForm(element("pauseForm"));
  else setText("#pauseSays", element("troubleSays").textContent);
  setText("#troubleSays", "");
});
