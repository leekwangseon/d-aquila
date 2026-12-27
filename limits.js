// From where on one storage is too full, where it is not the same as for all others: the button at its line, the small window behind that, and the
// list in the settings of the alarms. What counts for a place says limitAt in troubles.js. Loaded after settings.js and pauses.js, whose pieces it uses.

let limitOpen = null; // { place, was } of the open window. was: the limit that the person saw. undefined: the one for all

const limitSays = (limit) => (limit ? t`${limit}%부터 장애로 봅니다` : t("가득 차도 알리지 않습니다"));

// The name that the alarms have for it, for people: "/home", "n1:/var", "share nfs1:/data".
function placeCalled(place) {
  const [, server, folder] = /^([^/:\\]{2,}):(.+)$/.exec(place) || [];
  return place.startsWith("share ") ? place.slice(6) : server ? `${shownName(server)} ${folder}` : place;
}

// The colour of its bar, what stands below that, and the button of the administrator.
function limitLook(place, name, percent, days = null) {
  const own = ownLimit(place);
  return {
    color: fullTone(percent, own === 0 ? TONE.other : TONE.idle, limitAt(place)), more: [own !== undefined && limitSays(own), own !== 0 && whenFull(days)].filter(Boolean).join(" · "),
    press: place && can("alerts.manage") && troubleAnswer?.limits ? { text: t("알림 기준"), title: t`${name}: 얼마나 차면 알릴지 정하기`, data: { limit: place } } : null
  };
}

function ownLimitRows() {
  const rows = troubleAnswer?.own_limits || [];
  if (!rows.length) return "";
  const lines = rows.map(({ place, limit, gone, now }, index) => careRow({
    tone: limit && !now ? "ok" : "off", title: placeCalled(place),
    // The share of a file server that is measured itself since then.
    detail: now ? t`지금은 ${placeCalled(now)}의 기준을 따르므로 이 기준은 쓰이지 않습니다` : [limitSays(limit), gone && t("지금은 보이지 않는 저장 공간입니다")].filter(Boolean).join(" · "),
    after: `<button class="ghost-action" type="button" id="limitBack-${index}" data-limit-back="${escapeHtml(place)}">${t("다른 곳과 같게")}</button>`
  }));
  return `<h5>${t("따로 정한 저장 공간")}</h5><div class="care-rows">${lines.join("")}</div>`;
}

element("ownLimits").addEventListener("click", async ({ target }) => {
  const button = target.closest("[data-limit-back]");
  if (!button) return;
  const place = button.dataset.limitBack;
  if (await careFor("/api/storage/limit", { place, limit: null, before: { limit: ownLimit(place) ?? null } }, button, "#ownLimitsSay")) drawDashboard();
});

// --- the window ---------------------------------------------------------------------------------

const limitChoice = () => element("limitForm").querySelector('input[name="limit-kind"]:checked').value;

function showLimitChoice() {
  element("limitOwn").hidden = limitChoice() !== "own";
}

function openLimit(place) {
  const was = ownLimit(place);
  limitOpen = { place, was };
  setText("#limitPlace", placeCalled(place));
  setText("#limitForAll", t`다른 곳과 같게 (${storageLimit()}%)`);
  setText("#limitSays", "");
  element("limitForm").querySelector(`input[value="${was === undefined ? "all" : was ? "own" : "never"}"]`).checked = true;
  element("limitPercent").value = was || storageLimit();
  showLimitChoice();
  element("limitDialog").showModal();
}

document.addEventListener("click", ({ target }) => {
  const button = target.closest("[data-limit]");
  if (button) openLimit(button.dataset.limit);
});
element("limitForm").addEventListener("change", showLimitChoice);

element("limitForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  const { place, was } = limitOpen;
  const typed = element("limitPercent").value;
  if (limitChoice() === "own" && !Number.isInteger(Number(typed || Number.NaN))) return setText("#limitSays", t("몇 %부터 알릴지 숫자로 적으세요."));
  const save = element("limitSave");
  save.disabled = true;
  setText("#limitSays", "");
  try {
    const answer = await apiPost("/api/storage/limit", { place, limit: { all: null, own: Number(typed), never: 0 }[limitChoice()], before: { limit: was ?? null } });
    troubleTurn += 1; // An answer that is on its way was asked before this change.
    keepTroubles(answer);
    element("limitDialog").close();
    drawDashboard();
    drawTroubles();
  } catch (error) {
    if (error.answer?.clash) {
      const { limit } = error.answer.now;
      limitOpen.was = limit ?? undefined;
      setText("#limitSays", t`그사이에 다른 사람이 바꿨습니다: ${limit === null ? t("다른 곳과 같게") : limitSays(limit)}. 저장을 다시 누르면 고른 대로 바꿉니다.`);
    } else setText("#limitSays", error.message);
  } finally {
    save.disabled = false;
  }
});
