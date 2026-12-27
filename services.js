// The page "서비스 감시" in the settings: web pages and ports that have to answer, and tasks that say when they are done. And the card of both on the
// overview. The answers come from /api/services (backend/services.py, backend/tasks.py). Loaded after settings.js, whose pieces it uses.

let latestServices = {}; // For the overview. The settings have their own, see careData.
let serviceEdited = ""; // the id of the service that somebody changes
let taskEdited = "";
let taskMade = null; // { id, name, key, since } of the address that was just made. Nobody sees it again.
let serviceOpen = { id: "", days: 1, data: null }; // the graph under the list

const SERVICE_DAYS = [[1, t("하루")], [30, t("30일")], [365, t("1년")]];
const TASK_EVERY = { 1: t("1시간마다"), 3: t("3시간마다"), 6: t("6시간마다"), 12: t("12시간마다"), 24: t("하루에 한 번"), 168: t("일주일에 한 번"), 744: t("한 달에 한 번") };
const SERVICE_TONES = { ok: "ok", bad: "bad", late: "bad", failed: "bad", new: "off" };

const watchedServices = () => careData.services?.services || [];
const watchedTasks = () => careData.services?.tasks || [];
const daysLeft = (time) => Math.floor((time - serverSeconds()) / 86400);
const dayText = (time) => new Date(time * 1000).toLocaleDateString(LOCALE, { year: "numeric", month: "numeric", day: "numeric" });
const atTime = (time) => formatWhen(time * 1000);

function certificateText({ until, certificate }) {
  if (!until || !certificate) return "";
  const left = daysLeft(until);
  return left < 0 ? t("인증서 기간이 끝났습니다.") : left < 30 ? t`인증서가 ${left}일 뒤에 끝납니다.` : t`인증서: ${dayText(until)}까지`;
}

function serviceAbout(row) {
  if (row.state === "new") return t("확인하는 중입니다.");
  if (row.state === "bad") return inSentences([fromServer(row.said), t`${atTime(row.since)}부터입니다.`]);
  return [row.ms === null ? t("응답함") : t`${Charts.format(row.ms, "ms")} 만에 답함`, certificateText(row)].filter(Boolean).join(" · ");
}

function taskAbout(row) {
  if (row.state === "new") return t("첫 신호를 기다리는 중입니다. 신호가 한 번 온 뒤부터 지켜봅니다.");
  if (row.state === "late") return t`${atTime(row.until)}까지 와야 할 신호가 오지 않았습니다. 마지막 신호: ${atTime(row.last)}`;
  if (row.state === "failed") return row.code === null ? t`실패했다는 신호가 왔습니다: ${atTime(row.last)}` : t`실패했다는 신호가 왔습니다: ${atTime(row.last)} (종료 코드 ${row.code})`;
  return [t`마지막 신호: ${atTime(row.last)}`, TASK_EVERY[row.every]].filter(Boolean).join(" · ");
}

const isServiceWrong = (row) => ["bad", "late", "failed"].includes(row.state);
const isServiceEnding = (row) => row.state === "ok" && row.certificate && row.until && daysLeft(row.until) < 30;
const serviceTone = (row) => (isServiceEnding(row) ? "warn" : SERVICE_TONES[row.state]);

// In the list on the left.
function servicesCareState({ services, tasks }) {
  const all = [...services, ...tasks];
  const [wrong, ending] = [all.filter(isServiceWrong).length, services.filter(isServiceEnding).length];
  return !all.length ? ["off", t("아직 없음")] : wrong ? ["bad", t`문제 있음 ${wrong}개`] : ending ? ["warn", t`인증서 확인 ${ending}개`] : ["ok", t`${all.length}개 지켜보는 중`];
}

// --- the page in the settings -------------------------------------------------------------------

function servicesVerdict({ services, tasks, cut_off: cutOff }) {
  const wrong = [...services, ...tasks].filter(isServiceWrong);
  if (cutOff) return careVerdict("bad", t("지켜보는 서비스가 모두 응답하지 않습니다"), t("이 서버의 네트워크와 DNS 설정부터 확인하세요. 서비스마다 따로 알리지 않고 한 번만 알립니다."));
  if (wrong.length) return careVerdict("bad", t`확인할 것이 ${wrong.length}개 있습니다`, wrong.map((row) => row.name).join(", "));
  if (!services.length && !tasks.length) return careVerdict("off", t("아직 지켜보는 것이 없습니다"), t("웹 화면, 로그인 서버, 파일 서버처럼 늘 답해야 하는 것과, 백업처럼 때마다 끝나야 하는 작업을 더하세요. 멈추면 알려 드립니다."));
  return "";
}

function serviceRow(row) {
  const button = (name, text) => `<button class="ghost-action" type="button" data-service-${name}="${escapeHtml(row.id)}">${text}</button>`;
  return careRow({
    tone: serviceTone(row), title: row.name, detail: [serviceAbout(row), row.address].filter(Boolean).join(" · "),
    after: `<span class="gear-buttons">${button("graph", t("기록 보기"))}${can("admin.manage") ? button("edit", t("바꾸기")) + button("out", t("빼기")) : ""}</span>`
  });
}

function taskRow(row) {
  const button = (name, text) => `<button class="ghost-action" type="button" data-task-${name}="${escapeHtml(row.id)}">${text}</button>`;
  return careRow({
    tone: SERVICE_TONES[row.state], title: row.name, detail: taskAbout(row),
    after: can("admin.manage") ? `<span class="gear-buttons">${button("key", t("새 주소 만들기"))}${button("edit", t("바꾸기"))}${button("out", t("빼기"))}</span>` : ""
  });
}

// Where a script reaches D-aquila. Not always where this browser does: that one may come through a tunnel, or with a certificate that a script does not know.
function beatAddress(key) {
  const { way } = careData.services;
  const near = ["localhost", "127.0.0.1", "[::1]"].includes(location.hostname);
  if (way.local_only) return `http://127.0.0.1:${onWindows() ? location.port : way.port}/api/beat/${key}`;
  if (way.encrypted || near) return `http://${near ? way.host : location.hostname}:${way.port}/api/beat/${key}`;
  return `${location.origin}/api/beat/${key}`;
}

const beatLine = (key) => (onWindows() ? `curl.exe -fsS -m 10 -o NUL "${beatAddress(key)}/%ERRORLEVEL%"` : `curl -fsS -m 10 --retry 3 -o /dev/null "${beatAddress(key)}/$?"`);

function taskMadeBox() {
  const row = taskMade && watchedTasks().find((one) => one.id === taskMade.id);
  if (!row) return "";
  const close = `<button class="ghost-action" type="button" data-task-made="close">${t("닫기")}</button>`;
  if (row.last && row.last > taskMade.since) return `<div class="cluster-code" data-tone="ok">${careRow({ tone: "ok", title: t`신호가 왔습니다: ${row.name}`, detail: t("이제부터 제때 오지 않으면 알려 드립니다."), after: close })}</div>`;
  return `
    <div class="cluster-code" data-tone="todo">
      <h4>${escapeHtml(t`'${row.name}' 작업에 한 줄을 더하세요`)}</h4>
      <p class="care-hint">${t("작업이 끝날 때마다 이 한 줄이 D-aquila에 끝났다고 알립니다. 지금 한 번만 보이니 바로 복사하세요.")}</p>
      <details class="advanced-fields" id="taskLine">
        <summary>${t("기술 정보")}</summary>
        <div class="command"><code>${escapeHtml(beatLine(taskMade.key))}</code><button class="primary-action" type="button" data-copy>${t("복사")}</button></div>
        <p class="care-hint">${onWindows() ? t("배치 파일(.bat)에서 작업 명령의 바로 다음 줄에 붙여 넣으세요. 주소 끝의 숫자로 성공과 실패를 구별합니다.") : t("스크립트에서 작업 명령의 바로 다음 줄에 붙여 넣으세요. cron이라면 명령 뒤에 세미콜론(;)을 적고 이어서 붙입니다. 주소 끝의 숫자로 성공과 실패를 구별합니다.")}</p>
        <p class="care-hint">${t("주소에 이 작업만의 긴 열쇠가 들어 있습니다. 다른 사람에게 보이지 않게 하세요.")}</p>
      </details>
      <div class="cluster-wait">${logIcon("wait")}<span>${t("첫 신호를 기다리는 중입니다. 오면 여기에 바로 나옵니다.")}</span>${close}</div>
    </div>`;
}

function drawServicesPage() {
  const data = careData.services;
  if (!data?.services) return put("servicesVerdict", data?.failed ? careVerdict("off", t("확인할 수 없음"), data.failed) : "");
  const none = `<p class="care-hint">${t("아직 없습니다.")}</p>`;
  put("servicesVerdict", servicesVerdict(data));
  put("serviceRows", data.services.map(serviceRow).join("") || none);
  put("serviceFound", data.found.length ? `<h4>${t("이 서버가 쓰는 것")}</h4><p class="care-hint">${t("D-aquila가 이 서버에서 찾았습니다. '지켜보기'를 누른 것만 지켜봅니다.")}</p>${data.found.map((one, index) => careRow({
    tone: "todo", title: one.name, detail: one.address, after: `<button class="ghost-action" type="button" data-service-add="${index}">${t("지켜보기")}</button>`
  })).join("")}` : "");
  const folded = !element("taskLine");
  put("taskMade", taskMadeBox());
  if (folded && element("taskLine")) element("taskLine").open = true; // It is there this once.
  put("taskRows", data.tasks.map(taskRow).join("") || none);
  put("taskHints", data.way.local_only && can("admin.manage") ? careRow({ tone: "warn", title: t("이 서버의 작업만 알릴 수 있습니다"), detail: t("D-aquila가 이 서버 안에서만 열리게 설치되어 있어, 다른 서버의 작업은 신호를 보낼 수 없습니다.") }) : "");
  drawServiceHistory();
  return undefined;
}

function drawServiceHistory() {
  const row = watchedServices().find((one) => one.id === serviceOpen.id);
  element("serviceHistory").hidden = !row;
  if (!row) return;
  const { data } = serviceOpen;
  setText("#serviceHistoryName", t`${row.name}의 기록`);
  put("serviceHistoryDays", SERVICE_DAYS.map(([days, text]) => `<button type="button" data-service-days="${days}" aria-pressed="${days === serviceOpen.days}">${text}</button>`).join(""));
  setText("#serviceHistorySay", !data ? t("불러오는 중입니다.") : data.failed || (data.share === null ? t("이 기간의 기록이 없습니다.")
    : data.times ? t`응답한 시간 ${Charts.format(data.share, "%")}, 답하지 않은 횟수 ${data.times}번` : t`응답한 시간 ${Charts.format(data.share, "%")}`));
  put("serviceAway", (data?.away || []).slice(-10).reverse().map(([begin, end]) => `<li>${escapeHtml(t`${atTime(begin)}부터 ${atTime(end)}까지 답하지 않음`)}</li>`).join(""));
  element("serviceChart").hidden = !data?.series;
  if (data?.series) drawLines("#serviceChart", { unit: "ms", min: 0, label: t("응답 속도"), empty: t("이 기간의 기록이 없습니다.") }, [{ key: "ms", name: t("응답 속도"), color: TONE.cpu }], undefined, data);
}

async function openServiceHistory(id, days = 1) {
  const own = { id, days, data: null };
  serviceOpen = own;
  drawServiceHistory();
  if (!id) return;
  own.data = await apiGet(`/api/services/history?id=${encodeURIComponent(id)}&days=${days}`).catch((error) => ({ failed: error.message }));
  if (serviceOpen === own) drawServiceHistory();
}

function takeServices(answer) {
  careTurn += 1; // An answer that is on its way was asked before this change.
  careData.services = answer;
  if (answer.made) taskMade = { ...answer.made, since: watchedTasks().find((row) => row.id === answer.made.id)?.last || 0 };
  drawCare();
}

const serviceSay = (text, tone = "") => Object.assign(element("serviceSays"), { textContent: text, className: `care-hint ${tone}` });
const taskSay = (text, tone = "") => Object.assign(element("taskSays"), { textContent: text, className: `care-hint ${tone}` });
const typedService = () => ({ address: element("serviceAddress").value.trim(), word: element("serviceWord").value.trim() });

function fillService(row = null) {
  serviceEdited = row?.id || "";
  element("serviceForm").reset();
  setText("#serviceFormTitle", row ? t`${row.name} 바꾸기` : t("서비스 더하기"));
  element("serviceSubmit").textContent = row ? t("저장", "action") : t("더하기");
  element("serviceCancel").hidden = !row;
  if (!row) return;
  [element("serviceName").value, element("serviceAddress").value, element("serviceWord").value, element("serviceMinutes").value] = [row.name, row.address, row.word, row.minutes];
  [element("serviceUrgent").checked, element("serviceCertificate").checked] = [row.urgent, row.certificate];
  element("serviceMore").open = Boolean(row.word) || !row.certificate;
}

function fillTask(row = null) {
  taskEdited = row?.id || "";
  element("taskForm").reset();
  setText("#taskFormTitle", row ? t`${row.name} 바꾸기` : t("정기 작업 더하기"));
  element("taskSubmit").textContent = row ? t("저장", "action") : t("주소 만들기");
  element("taskCancel").hidden = !row;
  if (row) [element("taskName").value, element("taskEvery").value, element("taskLate").value, element("taskUrgent").checked] = [row.name, row.every, row.late, row.urgent];
}

function openToEdit(form, field) {
  element(form).scrollIntoView({ block: "center" });
  element(field).focus({ preventScroll: true });
}

// The button rests while its question is on the way.
async function askWith(button, say, work) {
  button.disabled = true;
  try {
    await work();
  } catch (error) {
    say(error.message, "bad");
  }
  button.disabled = false;
}

element("serviceTry").addEventListener("click", ({ currentTarget: button }) => askWith(button, serviceSay, async () => {
  if (!typedService().address) return serviceSay(t("주소를 적으세요."), "bad");
  serviceSay(t("확인하고 있습니다. 답이 없으면 30초쯤 걸립니다."));
  const seen = await apiPost("/api/services/try", typedService());
  if (!seen.ok) return serviceSay(inSentences([fromServer(seen.said), t("이 서버에서 본 결과입니다.")]), "bad");
  return serviceSay([t`이 서버에서 잘 보입니다. ${Charts.format(seen.ms, "ms")} 만에 답했습니다.`, seen.until ? t`인증서는 ${dayText(seen.until)}까지입니다.` : ""].filter(Boolean).join(" "), "ok");
}));

element("serviceForm").addEventListener("submit", (event) => {
  event.preventDefault();
  if (element("serviceSubmit").disabled) return;
  askWith(element("serviceSubmit"), serviceSay, async () => {
    const name = element("serviceName").value.trim().replace(/\s+/g, " ");
    if (!name) return serviceSay(t("이름을 적으세요."), "bad");
    if (!typedService().address) return serviceSay(t("주소를 적으세요."), "bad");
    serviceSay(t("저장하고 한 번 확인하고 있습니다. 답이 없으면 30초쯤 걸립니다."));
    const answer = await apiPost("/api/services", { id: serviceEdited, name, ...typedService(), minutes: Number(element("serviceMinutes").value), urgent: element("serviceUrgent").checked, certificate: element("serviceCertificate").checked });
    fillService();
    takeServices(answer);
    const row = watchedServices().find((one) => one.name === name);
    if (row?.state === "bad") return serviceSay(inSentences([t`저장했습니다: ${name}`, t`그런데 지금은 문제가 있습니다. ${fromServer(row.said)}`]), "warn");
    return serviceSay(t`저장했습니다: ${name}`, "ok");
  });
});

element("taskForm").addEventListener("submit", (event) => {
  event.preventDefault();
  if (element("taskSubmit").disabled) return;
  askWith(element("taskSubmit"), taskSay, async () => {
    const name = element("taskName").value.trim();
    if (!name) return taskSay(t("이름을 적으세요."), "bad");
    const answer = await apiPost("/api/tasks", { id: taskEdited, name, every: Number(element("taskEvery").value), late: Number(element("taskLate").value), urgent: element("taskUrgent").checked });
    fillTask();
    takeServices(answer);
    taskSay(answer.made ? "" : t`저장했습니다: ${name}`, "ok");
    if (answer.made) element("taskMade").scrollIntoView({ block: "center" });
    return undefined;
  });
});

element("serviceCancel").addEventListener("click", () => {
  fillService();
  serviceSay("");
});
element("taskCancel").addEventListener("click", () => {
  fillTask();
  taskSay("");
});

element("servicesPage").addEventListener("click", ({ target }) => {
  const button = target.closest("button");
  if (!button) return undefined;
  const { serviceGraph: graph, serviceDays: days, serviceAdd: add, serviceEdit, serviceOut, taskEdit, taskOut, taskKey } = button.dataset;
  const service = watchedServices().find((row) => row.id === (serviceEdit || serviceOut));
  const task = watchedTasks().find((row) => row.id === (taskEdit || taskOut || taskKey));
  const change = (say, path, values) => askWith(button, say, async () => {
    takeServices(await apiPost(path, values));
    say("");
  });
  if ("copy" in button.dataset) return copyBeside(button);
  if (graph) return openServiceHistory(serviceOpen.id === graph ? "" : graph);
  if (days) return openServiceHistory(serviceOpen.id, Number(days));
  if (add) return change(serviceSay, "/api/services", careData.services.found[Number(add)]);
  if ("taskMade" in button.dataset) {
    taskMade = null;
    return drawServicesPage();
  }
  if (service && serviceEdit) {
    fillService(service);
    serviceSay("");
    return openToEdit("serviceForm", "serviceName");
  }
  if (task && taskEdit) {
    fillTask(task);
    taskSay("");
    return openToEdit("taskForm", "taskName");
  }
  if (service && window.confirm(t`'${service.name}' 서비스를 목록에서 뺄까요? 더는 지켜보지 않고, 알림도 오지 않습니다.`)) {
    if (serviceEdited === service.id) fillService();
    return change(serviceSay, "/api/services/remove", { id: service.id });
  }
  if (task && taskOut && window.confirm(t`'${task.name}' 작업을 목록에서 뺄까요? 그 주소로 오는 신호를 더는 받지 않습니다.`)) {
    if (taskEdited === task.id) fillTask();
    return change(taskSay, "/api/tasks/remove", { id: task.id });
  }
  if (task && taskKey && window.confirm(t`'${task.name}' 작업의 새 주소를 만들까요? 지금 스크립트에 있는 주소는 바로 쓸 수 없게 됩니다.`)) return change(taskSay, "/api/tasks/key", { id: task.id });
  return undefined;
});

// --- the card on the overview, which is only there when something is watched ------------------------

function drawServicesPanel() {
  const { services = [], tasks = [], cut_off: cutOff } = latestServices;
  const order = ["bad", "warn", "off", "ok"];
  const colors = [TONE.down, TONE.warn, TONE.other, TONE.idle];
  const all = [...services.map((row) => [row, serviceAbout(row)]), ...tasks.map((row) => [row, taskAbout(row)])].map(([row, about]) => ({ row, about, level: order.indexOf(serviceTone(row)) }));
  element("servicesPanel").hidden = !all.length;
  if (!all.length) return;
  const wrong = all.filter(({ row }) => isServiceWrong(row)).length;
  setText("#servicesSum", cutOff ? t("지켜보는 서비스가 모두 응답하지 않습니다. D-aquila 서버의 네트워크부터 확인하세요.") : wrong ? t`${all.length}개 가운데 ${wrong}개에 문제가 있습니다.` : t`${all.length}개를 지켜보고 있습니다. 지금 문제가 없습니다.`);
  put("servicesCards", all.sort((one, other) => one.level - other.level).map(({ row, about, level }) => (
    `<button type="button" data-go="care:services" style="--tone:${colors[level]}"><i></i><span>${escapeHtml(row.name)}<small>${escapeHtml(about)}</small></span></button>`
  )).join(""));
}

// Another person signs in.
function resetServices() {
  [latestServices, taskMade, serviceOpen] = [{}, null, { id: "", days: 1, data: null }];
  fillService();
  fillTask();
  serviceSay("");
  taskSay("");
  ["servicesVerdict", "serviceRows", "serviceFound", "serviceAway", "taskMade", "taskHints", "taskRows", "servicesCards"].forEach((id) => put(id, ""));
  element("servicesPanel").hidden = true;
  element("serviceHistory").hidden = true;
}
