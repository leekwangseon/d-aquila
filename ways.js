// The ways to the people, in the form of the alarms (settings.js): when something arrived there for the last time, and how the quiet look of the day went.

// "12일 전에 마지막으로 보냄" in place of what the way is good for: whoever has turned it on knows that already.
function lastArrival(name) {
  const { ways, status } = careData.alarms;
  if (!ways[name]) return "";
  const [sent, look] = [status.sent?.[name], status.looks?.[name]];
  const passed = (since) => Math.max(serverSeconds() - since, 0);
  const arrived = !sent ? (look?.ok ? t("보낸 기록 없음") : t("보낸 기록이 없습니다. 시험 알림을 보내 보세요.")) : passed(sent) < 120 ? t("방금 보냄") : t`${clusterAgo(passed(sent))}에 마지막으로 보냄`;
  return look?.ok ? `${arrived} · ${passed(look.time) < 120 ? t("방금 연결 확인함") : t`${clusterAgo(passed(look.time))}에 연결 확인함`}` : arrived;
}

// What the quiet look found: [tone, what is wrong, why], or null. After one look it may still be a server that was busy for a moment.
function wrongLook(name) {
  const look = careData.alarms.status.looks?.[name];
  if (!look || look.ok) return null;
  return [look.wrong > 1 ? "bad" : "warn", look.partly ? t("일부에게는 가지 않음") : t("연결되지 않음"), fromServer(look.detail)];
}

function drawArrivals() {
  document.querySelectorAll(".ways .way[data-way]").forEach((way) => {
    const words = way.querySelector("summary small");
    words.dataset.about ??= words.textContent;
    words.textContent = lastArrival(way.dataset.way) || words.dataset.about;
  });
}

// --- the form --------------------------------------------------------------------------------

const CALM_WORDS = { "": t("보내지 않음"), week: t("매주 월요일 아침 9시"), month: t("매달 1일 아침 9시") };

Object.assign(careForms.alarmForm.about.names, { calm: t("이상이 없어도 알리기") });
Object.assign(careForms.alarmForm.about.words, { calm: (value) => CALM_WORDS[value] });

function fillWays(channels) {
  element("alarmCalm").value = channels.calm;
  places = Object.fromEntries(Object.entries(channels.places).map(([id, place]) => [id, { ...place, mails: place.mails.join(", ") }]));
  buildPlaces();
}

const readWays = () => ({ calm: element("alarmCalm").value, places: readPlaces() });

// --- more places, each for some kinds of problems only -----------------------------------------
// The usual ways above hear of everything. A place takes the same mail account or the same bot, and has addresses and kinds of its own (backend/ways.py).

const PLACE_WAYS = ["mail", "teams", "slack", "telegram"];
const MOST_PLACES = 20;
let places = {}; // name for the server -> { name, way, mails, url, chats, groups, urgent }

const wayName = (id, label = "") => CHANNEL_NAMES[id] || careData.alarms?.alert_channels?.places?.[id]?.name || label || t("더한 받는 곳");
const placeAsSent = (id) => ({ ...places[id], mails: addressesIn(places[id].mails) }); // As it is sent. What was typed into the field stays as it is.
const readPlaces = () => Object.fromEntries(Object.keys(places).map((id) => [id, placeAsSent(id)]));
const isPlaceWhole = ({ name, way, mails, url, chats, groups }) => !!(name.trim() && groups.length && ({ mail: mails.length, telegram: chats.length }[way] ?? url.trim()));
const usedByPlaces = (way, form) => Object.values(form.places).some((place) => place.way === way && isPlaceWhole(place));

function newPlaceId() {
  const letters = "abcdefghijklmnopqrstuvwxyz234567";
  return `way:${[...crypto.getRandomValues(new Uint8Array(8))].map((number) => letters[number % 32]).join("")}`;
}

// What the card says it gets: one that hears of the storage only must not say "all problems".
function placeHears({ groups, urgent }) {
  const all = careData.alarms.groups, mine = all.filter(({ id }) => groups.includes(id)).map(({ name }) => fromServer(name));
  const much = urgent ? t("급한 장애만") : t("모든 장애");
  if (!mine.length || mine.length === all.length) return much;
  const named = mine.length > 1 ? t`${mine[0]} 외 ${mine.length - 1}가지` : mine[0];
  return urgent ? `${named} (${much})` : named;
}

function placeState(id) {
  const place = placeAsSent(id), { ways, status } = careData.alarms, last = status.last[id];
  if (!isPlaceWhole(place)) return ["warn", t("다 채우지 않음")];
  if (!(id in ways)) return ["todo", t("저장하면 켜짐")];
  if (!ways[id]) return ["warn", t("받을 알림이 꺼져 있음")];
  if (last && !last.ok) return [last.partly ? "warn" : "bad", last.partly ? t("일부에게만 보냄") : t("보내지 못함"), fromServer(last.detail)];
  return wrongLook(id) || ["ok", t`켜짐: ${placeHears(place)}`];
}

function placeCard(id) {
  const { name, way, mails, url, groups, urgent } = places[id], { groups: all, events } = careData.alarms;
  const field = (what) => `data-place="${id}" data-field="${what}"`;
  const pick = (what, value, text, on) => `<label><input type="radio" name="${what}-${id}" ${field(what)} value="${value}" ${on ? "checked" : ""} />${text}</label>`;
  const address = {
    mail: () => `<label class="care-field">${t("메일 주소")}<input type="text" maxlength="2000" autocomplete="off" spellcheck="false" placeholder="name@example.com" value="${escapeHtml(mails)}" ${field("mails")} /></label><p class="care-hint">${t("보내는 메일은 위의 '메일'에 적은 것을 함께 씁니다.")}</p>`,
    telegram: () => `<div class="switch-list" id="chats-${id}"></div><p class="care-hint">${t("봇은 위의 '텔레그램'에 적은 것을 함께 씁니다. 대화방이 없으면 그곳에서 '대화방 찾기'를 누르세요.")}</p>`
  }[way] || (() => `<label class="care-field">${way === "teams" ? t("Teams 웹후크 주소") : t("Slack 웹후크 주소")}<input type="url" maxlength="2000" autocomplete="off" spellcheck="false" placeholder="https://" value="${escapeHtml(url)}" ${field("url")} /></label><p class="care-hint">${t("주소를 만드는 방법은 위와 같습니다. 채널이 다르면 주소도 다릅니다.")}</p>`);
  return `
    <details class="way" data-way="${id}">
      <summary>${document.querySelector(`.way[data-way="${way}"] summary .icon`).outerHTML}<span><strong></strong><small>${wayName(way)}</small></span><em></em></summary>
      <div class="way-body">
        <label class="care-field">${t("이름")}<input type="text" maxlength="40" autocomplete="off" placeholder="${t("예: 저장소 담당")}" value="${escapeHtml(name)}" ${field("name")} /></label>
        <h4>${t("어떻게 보낼까요?")}</h4>
        <div class="pick-list" role="radiogroup" aria-label="${t("어떻게 보낼까요?")}">${PLACE_WAYS.map((one) => pick("way", one, wayName(one), one === way)).join("")}</div>
        ${address()}
        <h4>${t("받을 알림")}</h4>
        <div class="switch-list">${all.map((group) => `
          <label class="switch-row"><input class="switch" type="checkbox" role="switch" value="${group.id}" ${field("groups")} ${groups.includes(group.id) ? "checked" : ""} /><span><strong>${escapeHtml(fromServer(group.name))}</strong><small>${escapeHtml(group.kinds.map((kind) => fromServer(events[kind])).join(", "))}</small></span></label>`).join("")}</div>
        <div class="pick-list" role="radiogroup" aria-label="${t("받을 알림")}">${pick("urgent", "", t("모든 장애"), !urgent)}${pick("urgent", "urgent", t("급한 장애만"), urgent)}</div>
        <p class="care-hint bad"></p>
        <div class="button-row"><button class="ghost-action" type="button" data-place-test="${id}">${t("이곳에만 시험 알림 보내기")}</button><button class="ghost-action" type="button" data-place-drop="${id}">${t("이 받는 곳 빼기")}</button></div>
        <div class="care-rows" id="tested-${id}" role="status"></div>
      </div>
    </details>`;
}

// Written anew only when a place comes, goes or takes another way. Otherwise somebody would lose the field they type in.
function buildPlaces(opened = "") {
  const open = new Set([...document.querySelectorAll("#alarmPlaces .way[open]")].map((card) => card.dataset.way));
  element("alarmPlaces").innerHTML = Object.keys(places).map(placeCard).join("");
  element("alarmPlaces").hidden = !Object.keys(places).length;
  element("placeAdd").disabled = Object.keys(places).length >= MOST_PLACES;
  document.querySelectorAll("#alarmPlaces .way").forEach((card) => { card.open = open.has(card.dataset.way) || card.dataset.way === opened; });
}

// The names, how each one is, and the chats that can be chosen. Those that were found above can be chosen here as well.
function drawPlaces() {
  document.querySelectorAll("#alarmPlaces .way").forEach((card) => {
    const id = card.dataset.way, place = places[id], [tone, text, why = ""] = placeState(id);
    card.dataset.tone = tone;
    card.querySelector("summary strong").textContent = place.name.trim() || t("이름 없는 받는 곳");
    card.querySelector("summary em").textContent = text;
    card.querySelector(".way-body > .care-hint.bad").textContent = why;
    if (place.way !== "telegram") return;
    const chats = inOrder([...place.chats, ...telegramChats.filter((chat) => !place.chats.some((one) => one.id === chat.id))]);
    put(`chats-${id}`, chats.map((chat) => `
      <label class="switch-row"><input class="switch" type="checkbox" role="switch" value="${escapeHtml(chat.id)}" data-place="${id}" data-field="chats" /><span><strong>${escapeHtml(chat.name || chat.id)}</strong></span></label>`).join(""));
    card.querySelectorAll('[data-field="chats"]').forEach((box) => { box.checked = place.chats.some((chat) => chat.id === box.value); });
  });
}

// What somebody switched on, and what nobody hears of all the same.
function lostAlarms() {
  const { lost = [], events, urgent_events: urgent, in_use: used } = careData.alarms;
  if (!lost.length || !used.length) return "";
  const worse = lost.filter((kind) => urgent.includes(kind)), names = (kinds) => kinds.map((kind) => fromServer(events[kind])).join(", ");
  return careRow(worse.length ? { tone: "warn", title: t("급한 장애인데 아무에게도 가지 않는 종류가 있습니다"), detail: t`${names(worse)}. 아래 1번에서 받을 곳을 정하세요.` }
    : { tone: "off", title: t("급하지 않아서 아무에게도 알리지 않는 장애가 있습니다"), detail: t`${names(lost)}. 받으려면 한 곳에서 '모든 장애'를 고르세요.` });
}

function changePlace({ target }) {
  const { place: id, field } = target.dataset;
  if (!id) return;
  const place = places[id];
  if (field === "groups") place.groups = careData.alarms.groups.map((group) => group.id).filter((name) => (name === target.value ? target.checked : place.groups.includes(name)));
  else if (field === "chats") place.chats = inOrder([...place.chats, ...telegramChats].filter((chat, index, all) => all.findIndex((one) => one.id === chat.id) === index && (chat.id === target.value ? target.checked : place.chats.some((one) => one.id === chat.id))).map(({ id: number, name }) => ({ id: number, name })));
  else place[field] = field === "urgent" ? target.value === "urgent" : target.value;
  if (field !== "way") return;
  buildPlaces(id);
  document.querySelector(`#alarmPlaces [data-place="${id}"][data-field="way"]:checked`).focus();
}

async function testPlace(id, button) {
  button.disabled = true;
  put(`tested-${id}`, "");
  try {
    const { results: [{ ok, partly, detail }] } = await apiPost(`/api/alert-channels/test?only=${encodeURIComponent(id)}`, readAlarms());
    put(`tested-${id}`, careRow(ok ? { tone: "ok", title: t("시험 알림을 보냈습니다"), detail: ARRIVED[places[id].way] }
      : { tone: partly ? "warn" : "bad", title: partly ? t("일부에게만 보냈습니다") : t("시험 알림을 보내지 못했습니다"), detail: fromServer(detail) }));
  } catch (error) {
    put(`tested-${id}`, careRow({ tone: "bad", title: t("시험 알림을 보내지 못했습니다"), detail: error.message }));
  }
  button.disabled = false;
  loadCare();
}

["input", "change"].forEach((kind) => element("alarmPlaces").addEventListener(kind, changePlace));
element("alarmPlaces").addEventListener("click", ({ target }) => {
  const { placeTest, placeDrop } = target.dataset;
  if (placeTest) testPlace(placeTest, target);
  if (!placeDrop) return;
  delete places[placeDrop];
  buildPlaces();
  alarmsChanged();
});
element("placeAdd").addEventListener("click", () => {
  const id = newPlaceId();
  places[id] = { name: "", way: "mail", mails: "", url: "", chats: [], groups: careData.alarms.groups.map((group) => group.id), urgent: false };
  buildPlaces(id);
  alarmsChanged();
  document.querySelector(`#alarmPlaces [data-place="${id}"][data-field="name"]`).focus();
});

{
  const PLACE_NAMES = { name: t("이름"), way: t("보내는 방법"), mails: t("메일 주소"), url: t("웹후크 주소"), chats: t("대화방"), groups: t("받을 알림"), urgent: t("급한 장애만") };
  const { about, settle } = careForms.alarmForm, { many } = about;
  Object.assign(about.names, PLACE_NAMES);
  Object.assign(about.words, { way: (value) => wayName(value), groups: (value) => careData.alarms.groups.filter((group) => value.includes(group.id)).map((group) => fromServer(group.name)).join(", ") });
  about.where = ([part, id]) => (part === "places" ? t`받는 곳 '${places[id]?.name || wayName(id)}'` : "");
  about.many = (fields) => (fields.some((field) => field in PLACE_NAMES) ? "" : many(fields));
  // Of a place the whole row is chosen, or that it is gone.
  careForms.alarmForm.settle = (values, clash, fields) => {
    if (clash.at[0] !== "places") settle(values, clash, fields);
    else if (fields) values.places[clash.at[1]] = fields;
    else delete values.places[clash.at[1]];
  };
}

// --- a drill ----------------------------------------------------------------------------------
// A made-up failure that goes the way of a real one (backend/drill.py). It stands on the page of the troubles as well, where people take it, and nothing counts it.

const drillReceiver = ({ name, way, where }) => `${name ? `'${name}'` : CHANNEL_NAMES[way]}${where ? ` (${where})` : ""}`;

function drillRow({ title, by, taken, told, ended, stopped }) {
  const button = (what, text) => `<button class="ghost-action" type="button" data-drill="${what}">${text}</button>`;
  return careRow({
    tone: taken || ended ? "ok" : "warn", title: `${t("[훈련]")} ${fromServer(title)}`,
    detail: ended || stopped ? t("훈련을 끝내는 중입니다.") : taken ? t`${taken.by} 님이 맡았습니다. 곧 끝납니다.` : told ? t`${by} 님이 시작한 훈련입니다. 실제 장애가 아닙니다.` : t`${by} 님이 시작한 훈련입니다. 곧 알림이 나갑니다.`,
    after: !mayCare() || ended || stopped ? "" : `${told && !taken ? button("take", t("제가 볼게요")) : ""}${button("stop", t("훈련 멈추기"))}`
  });
}

function drawDrill() {
  const drill = careData.alarms?.drill;
  element("alarmDrill").hidden = !drill;
  if (!drill) return;
  const { to, now, last, next } = drill, server = element("drillServer"), chosen = server.value, unsaved = isChanged(careForms.alarmForm);
  put(server, allServers().map(({ name }) => `<option value="${escapeHtml(name)}">${escapeHtml(shownName(name))}</option>`).join(""));
  if (chosen) server.value = chosen;
  put("drillTo", now ? "" : unsaved ? careRow({ tone: "todo", title: t("바꾼 내용을 먼저 저장하세요"), detail: t("훈련은 저장된 설정으로 알립니다.") })
    : !to.length ? careRow({ tone: "todo", title: t("서버가 꺼졌을 때 알림을 받을 곳이 없습니다"), detail: t("먼저 받을 곳을 정하고 저장하세요.") })
    : careRow({ tone: "off", title: t`시작하면 ${to.length}곳에 메시지가 갑니다`, detail: `${to.map(drillReceiver).join(", ")}${next ? `. ${t("실제 장애와 달리, 맡은 사람이 없어도 다음 한 사람에게는 알리지 않습니다.")}` : ""}` }));
  element("drillStart").hidden = !!now;
  element("drillStart").disabled = unsaved || !to.length || !server.value;
  setText("#drillStart", to.length ? t`훈련 시작하고 ${to.length}곳에 알리기` : t("훈련 시작하기"));
  put("drillState", now ? drillRow(now) : last ? careRow({
    tone: last.missed.length || !last.taken ? "warn" : "ok", title: t`마지막 훈련: ${formatWhen(last.begun * 1000)}`,
    detail: [shownName(last.server), fromServer(last.how), last.missed.length && t`알림을 받지 못한 곳: ${last.missed.map((one) => drillReceiver({ ...one, where: "" })).join(", ")}`].filter(Boolean).join(" · ")
  }) : "");
}

element("drillStart").addEventListener("click", async ({ currentTarget: button }) => {
  button.disabled = true;
  setText("#drillSays", "");
  try {
    careData.alarms = await apiPost("/api/drill", { server: element("drillServer").value, to: careData.alarms.drill.to });
    askForTroubles();
  } catch (error) {
    setText("#drillSays", error.message);
    loadCare(); // Who gets a message may have changed.
  }
  drawDrill();
});

document.addEventListener("click", async ({ target }) => {
  const what = target.dataset?.drill;
  if (what && await careFor(`/api/drill/${what}`, {}, target, target.closest("#alarmDrill") ? "#drillSays" : "#troubleSays")) loadCare();
});
