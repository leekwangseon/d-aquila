// For which servers nobody is told anything for a while. It stands at the top of the page of the troubles (troubles_page.js).
// Loaded after settings.js, whose pieces it uses.

const MOST_PAUSE_DAYS = 30;
// The same server is "gpu01" in one list and "gpu01.cluster" in another, like one_name in backend/care.py.
const oneName = (name) => (/^[\d.]+$|:/.test(name) ? name : name.split(".")[0]).toLowerCase();
const mayCare = () => troubleAnswer?.may === true;

function pausedRow({ id, server, until, by, why }) {
  return careRow({
    tone: "off", title: server ? t`${shownName(server)}: 알림을 멈췄습니다` : t("모든 알림을 멈췄습니다"),
    detail: [t`${formatWhen(until * 1000)}까지 멈춤`, by, why].filter(Boolean).join(" · "),
    after: mayCare() ? `<button class="ghost-action" type="button" data-resume="${escapeHtml(id)}">${t("다시 알리기")}</button>` : ""
  });
}

// The services and folders of which nobody wants to hear, with the way back.
function unwatchedRows(rows) {
  if (!rows.length) return "";
  const lines = rows.map(({ server, what }, index) => careRow({
    tone: "off", title: thingCalled(what), detail: server ? t`${shownName(server)}에서만 지켜보지 않습니다` : t("모든 서버에서 지켜보지 않습니다"),
    after: mayCare() ? `<button class="ghost-action" type="button" data-watch="${index}">${t("다시 지켜보기")}</button>` : ""
  }));
  return `<details class="advanced-fields" id="unwatched" ${element("unwatched")?.open ? "open" : ""}><summary>${t`지켜보지 않는 서비스와 폴더 ${rows.length}개`}</summary><div class="care-rows">${lines.join("")}</div></details>`;
}

// says: where people read why it did not work.
async function careFor(what, payload, control, says = "#troubleSays") {
  if (control) control.disabled = true;
  try {
    const answer = await apiPost(what.startsWith("/") ? what : `/api/problems/${what}`, payload);
    troubleTurn += 1; // An answer that is on its way was asked before this change.
    keepTroubles(answer);
    setText(says, "");
    drawTroubles();
    return true;
  } catch (error) {
    setText(says, error.message);
    if (control) control.disabled = false;
    return false;
  }
}

element("pauseRows").addEventListener("click", ({ target }) => {
  const button = target.closest("[data-resume]");
  if (button) careFor("resume", { id: button.dataset.resume }, button);
});

element("unwatchedRows").addEventListener("click", ({ target }) => {
  const button = target.closest("[data-watch]");
  if (button) careFor("watch", troubleAnswer.unwatched[Number(button.dataset.watch)], button, "#unwatchedSays");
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

// Every server and device by the name that counts, in the order of what people read. more: those that have to be there in any case.
function pausableNames(more = []) {
  const names = new Map([...allServers().map(({ name }) => name), ...typedGear().map(({ name }) => `gear:${name}`), ...(troubleAnswer?.problems || []).map((row) => row.server), ...more].filter(Boolean).map((name) => [oneName(name), name]));
  return [...names.values()].sort((a, b) => shownName(a).localeCompare(shownName(b), LOCALE, { numeric: true }));
}

function openPause(server = "") {
  const list = pausableNames([server]);
  rememberOpener(element("pauseForm"));
  element("pauseForm").reset();
  element("pauseServer").innerHTML = `<option value="">${t("모든 서버와 장비")}</option>${list.map((name) => `<option value="${escapeHtml(name)}">${escapeHtml(shownName(name))}</option>`).join("")}`;
  element("pauseServer").value = list.find((name) => server && oneName(name) === oneName(server)) || "";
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
