// Who hears of a problem, and who looks after it: the line above the paper of an incident (incident.js), and what the form of the alarms (settings.js) says
// about a problem that nobody takes and about messages that can wait until the morning.

// --- who looks after what stands in the open report ----------------------------------------------

let careOfIncident = null; // what a press on the button is about, in the form of takeTrouble() in troubles.js

// Only what goes on and is not paused can be taken. The alarms know that, and they give each of their problems the name of its report.
function drawIncidentCare() {
  if (!incidentName || !element("incidentCare")) return;
  const here = new Set((incidentData?.rows || []).map(({ id }) => id));
  const rows = (troubleAnswer?.problems || []).filter(({ report, paused }) => report && here.has(report) && !paused);
  const [free, mine] = [rows.filter(({ taken }) => !taken), rows.filter(({ taken }) => taken?.by === currentUser.username)];
  const others = [...new Set(rows.map(({ taken }) => taken?.by).filter((by) => by && by !== currentUser.username))];
  const who = [mine.length && t("내가 보는 중"), others.length && t`${others.join(", ")} 님이 보는 중`].filter(Boolean).join(", ");
  const chosen = free.length ? free : mine;
  careOfIncident = chosen.length && troubleAnswer.may ? { id: "incident", keys: chosen.map(({ key }) => key), takenBy: free.length ? "" : currentUser.username } : null;
  put("incidentCare", !rows.length ? "" : `
    <div><strong>${escapeHtml(!free.length ? who : free.length < rows.length ? t`장애 ${rows.length}건 가운데 ${free.length}건은 아직 맡은 사람이 없습니다` : t("아직 맡은 사람이 없습니다"))}</strong>
      <small>${escapeHtml(!free.length ? "" : who || t("맡으면 이름이 함께 보이고, 같은 장애를 다시 알리지 않습니다."))}</small>
      ${troubleSaid ? `<small class="bad" role="alert">${escapeHtml(troubleSaid)}</small>` : ""}</div>
    ${careOfIncident ? `<button type="button" class="${free.length ? "primary" : "ghost"}-action" ${troubleBusy ? "disabled" : ""}>${free.length ? t("제가 볼게요") : t("맡기 취소")}</button>` : ""}`);
}

async function pressIncidentCare({ target }) {
  if (!target.closest("button") || !careOfIncident) return;
  await takeTrouble(careOfIncident);
  renewIncident(); // It is part of the course.
}

// --- the form of the alarms ----------------------------------------------------------------------

const HEARS_WAITS = { 15: t("15분 뒤"), 30: t("30분 뒤"), 60: t("1시간 뒤"), 120: t("2시간 뒤") };
const HEARS_NAMES = { // for the question which of two values stays
  again: t("급한 장애를 한 번 더 알리기"), next_name: t("더 알릴 사람"), next_mails: t("더 알릴 사람의 메일 주소"), next_chats: t("더 알릴 사람의 대화방"), next_after: t("더 알리기까지 기다릴 시간"),
  quiet: t("급하지 않은 알림은 아침에 모아서 받기"), quiet_from: t("기다리기 시작하는 시각"), quiet_to: t("모아서 알리는 시각"), quiet_weekend: t("주말에도 기다리기")
};
const HEARS_WORDS = {
  again: (value) => HEARS_WAITS[value] || t("알리지 않음"), next_after: (value) => HEARS_WAITS[value], quiet_from: (value) => t`${value}시`, quiet_to: (value) => t`${value}시`
};
let nextChats = []; // { id, name } of the Telegram chats in which the next person is told
const inOrder = (chats) => chats.sort((a, b) => a.id.localeCompare(b.id)); // So that turning one off and on again is no change.

Object.assign(careForms.alarmForm.about.names, HEARS_NAMES);
Object.assign(careForms.alarmForm.about.words, HEARS_WORDS);

{
  const usual = (value) => `<option value="${value}">${HEARS_WAITS[value]}${Number(value) === 30 ? ` (${t("보통")})` : ""}</option>`;
  const waits = ["30", "15", "60", "120"].map(usual).join("");
  element("alarmAgain").innerHTML = `${waits}<option value="0">${t("알리지 않음")}</option>`;
  element("nextAfter").innerHTML = waits;
  ["quietFrom", "quietTo"].forEach((id) => { element(id).innerHTML = Array.from({ length: 24 }, (_, hour) => `<option value="${hour}">${t`${hour}시`}</option>`).join(""); });
}

function fillHears(channels) {
  nextChats = inOrder(channels.next_chats.map(({ id, name }) => ({ id, name })));
  const values = {
    alarmAgain: channels.again, nextName: channels.next_name, nextMails: channels.next_mails.join(", "), nextAfter: channels.next_after, quietFrom: channels.quiet_from, quietTo: channels.quiet_to
  };
  Object.entries(values).forEach(([id, value]) => { element(id).value = value; });
  element("alarmQuiet").checked = channels.quiet;
  element("quietWeekend").checked = channels.quiet_weekend;
  if (channels.next_name) element("alarmNext").open = true;
}

const readHears = () => ({
  again: Number(element("alarmAgain").value), next_name: element("nextName").value.trim(), next_mails: [...new Set(addressesIn(element("nextMails").value))], next_chats: nextChats,
  next_after: Number(element("nextAfter").value), quiet: element("alarmQuiet").checked, quiet_from: Number(element("quietFrom").value), quiet_to: Number(element("quietTo").value),
  quiet_weekend: element("quietWeekend").checked
});

// What has no effect is not shown: nobody comes after a message that is not sent, and without a bot there are no chats.
function drawHears() {
  const { again, next_name: name, quiet } = readHears();
  const { alert_channels: channels, status: { next } } = careData.alarms;
  element("alarmNext").hidden = !again;
  element("quietHours").hidden = !quiet;
  const bot = element("alarmBot").value.trim() || (channels.telegram_token_set && !telegramForgotten);
  element("nextOnTelegram").hidden = !bot;
  const chats = inOrder([...nextChats, ...telegramChats.filter(({ id }) => !nextChats.some((chat) => chat.id === id))]);
  put("nextChats", chats.map(({ id, name: called }) => `
    <label class="switch-row"><input class="switch" type="checkbox" role="switch" value="${escapeHtml(id)}" /><span><strong>${escapeHtml(called || id)}</strong></span></label>`).join(""));
  element("nextChats").querySelectorAll("input").forEach((box) => { box.checked = nextChats.some(({ id }) => id === box.value); });
  const said = { title: next?.partly ? t`${name} 님께 일부만 보냈습니다` : t`${name} 님께 보내지 못했습니다`, detail: fromServer(next?.detail || "") };
  put("nextState", !next || !name || name !== channels.next_name ? "" : careRow(next.ok ? { tone: "ok", title: t`${name} 님께 보냈습니다`, detail: formatWhen(next.time * 1000) } : { tone: next.partly ? "warn" : "bad", ...said }));
}

element("nextChats").addEventListener("change", ({ target }) => {
  const chat = [...nextChats, ...telegramChats].find(({ id }) => id === target.value);
  nextChats = inOrder([...nextChats.filter(({ id }) => id !== target.value), ...(target.checked ? [{ id: chat.id, name: chat.name }] : [])]);
});

element("nextTest").addEventListener("click", async ({ currentTarget: button }) => {
  button.disabled = true;
  put("nextTestResult", "");
  try {
    const { sent, partly, detail } = await apiPost("/api/alert-channels/test-next", readAlarms());
    put("nextTestResult", careRow(sent ? { tone: "ok", title: t("시험 알림을 보냈습니다"), detail: t("이 사람에게 도착했는지 물어보세요.") }
      : { tone: partly ? "warn" : "bad", title: partly ? t("일부에게만 보냈습니다") : t("시험 알림을 보내지 못했습니다"), detail: fromServer(detail) }));
  } catch (error) {
    put("nextTestResult", careRow({ tone: "bad", title: t("시험 알림을 보내지 못했습니다"), detail: error.message }));
  }
  button.disabled = false;
  loadCare();
});
