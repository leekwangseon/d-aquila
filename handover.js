// The report "인수인계서": what was handed over, with its serial numbers, the inspection, what is left to do and two signatures. backend/handover.py makes the
// draft. Once it is kept it stays as it is, and what is different since that day stands beside it. Loaded after inspection.js.

const HANDED_KEPT = 600000; // After ten minutes a draft is made again when somebody comes back to it.
const LOGO_WIDE = 360;
const LOGO_TALL = 128;

// kept: the number of the paper that is open, 0 for the draft. changes: the comparison with now instead of the paper.
const handed = { host: null, data: null, kept: 0, changes: false, turn: 0, taken: 0, typed: null };

const emptyHandover = () => ({ day: "", giver: "", taker: "", remark: "", logo: "" });
handed.typed = emptyHandover();

const HANDED_NEWS = {
  serial: ["bad", t("일련번호가 다름")], changed: ["warn", t("교체됨")], moved: ["todo", t("자리가 바뀜")], gone: ["bad", t("빠짐")], added: ["todo", t("추가됨")],
  renamed: ["todo", t("이름이 바뀜")], left: ["bad", t("목록에 없음")], new: ["todo", t("새로 들어옴")]
};
const handedKind = (about) => (about === "server" ? t("서버") : about === "gear" ? t("스위치·전원 장치") : partKindName(about));

function handedServers({ servers }) {
  const size = ({ cores, memory_gb: memory, gpus, gpu_model: model }) => [cores && t`코어 ${cores}개`, memory && `${reportNumber(memory)} GB`, gpus && `${model || "GPU"} × ${gpus}`].filter(Boolean).join(", ");
  return reportTable([
    [t("이름"), (row) => `${escapeHtml(row.label)}${row.on === false ? `<small>${t("꺼져 있음")}</small>` : ""}`], [t("모델"), (row) => escapeHtml([row.vendor, row.model].filter(Boolean).join(" ") || t("모름")), "wide"],
    [t("서비스 태그 / 일련번호"), (row) => escapeHtml([...new Set([row.tag, row.serial].filter(Boolean))].join(" / ") || (row.virtual ? t("가상 서버") : t("모름")))],
    [t("사양"), (row) => escapeHtml(size(row) || "–"), "wide"], [t("부품", "count"), (row) => reportNumber(row.parts ?? NaN), "number"], [t("디스크", "count"), (row) => reportNumber(row.disks ?? NaN), "number"]
  ], servers, { most: Infinity });
}

function handedEquipment(data) {
  const { sums, gear, others } = data;
  return `
    ${reportPart(t("인계하는 장비"), `
      ${reportFacts([[t("서버", "count"), reportNumber(sums.servers)], sums.boxes && [t("디스크 상자"), reportNumber(sums.boxes)], sums.gear && [t("스위치·전원 장치"), reportNumber(sums.gear)], [t("일련번호를 확인한 부품"), reportNumber(sums.parts ?? NaN)], [t("일련번호를 확인한 디스크"), reportNumber(sums.disks ?? NaN)]])}
      ${handedServers(data)}
      <p class="report-note">${t("부품과 디스크는 일련번호를 확인한 개수입니다. 번호는 보관한 뒤 Excel 파일에 모두 나옵니다.")}</p>`)}
    ${reportPart(t("스위치·전원 장치"), reportTable([
    [t("이름"), (row) => escapeHtml(row.label)], [t("모델"), (row) => escapeHtml([row.maker, row.model].filter(Boolean).join(" ") || t("모름")), "wide"], [t("일련번호"), (row) => escapeHtml(row.serial || t("모름"))]
  ], gear, { most: Infinity }))}
    ${reportPart(t("사람이 적은 장비"), reportTable([[t("이름"), (row) => escapeHtml(row.label), "wide"], [t("서비스 태그"), (row) => escapeHtml(row.tag || "–")], [t("보증 끝"), (row) => row.until || "–"]], others, { most: Infinity }))}`;
}

function handedCheck({ result, groups }) {
  const sign = (state) => reportSign(CHECK_STATES[state] || CHECK_STATES.unknown);
  return `
    <section class="report-part">
      <h3>${t("이날의 점검 결과")}</h3>
      ${reportSay(sign(result.state), ...result.says.map((text) => escapeHtml(fromServer(text))))}
      <table class="check-table"><tbody>${groups.flatMap(({ rows }) => rows).map(({ name, state, says }) => `
        <tr><th scope="row">${escapeHtml(capital(fromServer(name)))}</th><td class="check-state">${sign(state)}</td><td class="check-says">${escapeHtml(inSentences(says.map(fromServer)))}</td></tr>`).join("")}</tbody></table>
    </section>`;
}

function handedOpen({ todo, unseen }) {
  return `
    ${reportPart(t("남은 일"), todo.length ? reportTable([
    [t("할 일"), (row) => `<strong>${escapeHtml(fromServer(row.title))}</strong>${row.detail ? `<small>${escapeHtml(reportCut(fromServer(row.detail)))}</small>` : ""}`, "wide"], [t("항목"), (row) => escapeHtml(capital(fromServer(row.area)))],
    [t("담당"), () => "", "blank"], [t("언제까지"), () => "", "blank"]
  ], todo, { most: Infinity }) : reportSay(t("D-aquila가 확인한 것 가운데 남은 일은 없습니다.")))}
    ${reportPart(t("확인하지 못한 것"), unseen.length ? `<ul class="report-list">${unseen.map((row) => `<li>${escapeHtml(capital(fromServer(row.area)))}: ${escapeHtml(inSentences(row.sentences.map(fromServer)))}${row.needs ? `<small>${escapeHtml(fromServer(row.needs))}</small>` : ""}</li>`).join("")}</ul>` : "")}`;
}

// The day of today stands there until somebody writes another one. A page that stays open over night has the new day, not the old one.
const handedTyped = () => ({ ...handed.typed, day: handed.typed.day || handed.data.day });

function drawHandover() {
  const { data, kept, host } = handed;
  if (!data) return;
  if (handed.changes) return drawHandedChanges();
  const typed = kept ? data.typed : handedTyped(), { cover, place, waits = [] } = data;
  host.querySelector(".report-paper").innerHTML = `
    ${reportHead(t("인수인계서"), cover.customer || place, [
    ...paperRows(data), [t("클러스터", "one"), place], [t("인수한 날"), reportDate(typed.day)], [t("확인한 시각"), paperTime(data.time, data.zone)], [t("인계하는 쪽"), [cover.company, cover.person].filter(Boolean).join(" · ")], [t("연락처"), cover.phone]
  ], typed.logo)}
    ${kept ? "" : `
      <div class="paper-form screen-only">
        <label><span>${t("인수한 날")}</span><input type="date" name="day" value="${typed.day}" /></label>
        <label class="ghost-action file-button">${typed.logo ? t("다른 로고 고르기") : t("로고 넣기")}<input type="file" name="logo" accept="image/*" /></label>
        ${typed.logo ? `<button class="ghost-action" type="button" data-logo-away>${t("로고 빼기")}</button>` : ""}
      </div>`}
    ${waits.length ? `<div class="paper-waits screen-only" role="status"><strong>${t("아직 보관할 수 없습니다.")}</strong><ul>${waits.map((text) => `<li>${escapeHtml(fromServer(text))}</li>`).join("")}</ul><p>${t("다 읽은 뒤에 '다시 확인'을 누르세요.")}</p></div>` : ""}
    ${handedEquipment(data)}
    ${handedCheck(data)}
    ${handedOpen(data)}
    ${paperRemark(typed.remark, kept, t("비고"))}
    <div class="check-sign">${paperSigner("giver", t("인계하는 사람"), typed.giver, kept)}${paperSigner("taker", t("인수하는 사람"), typed.taker, kept)}</div>
    <p class="report-note">${t("이 문서에는 D-aquila가 확인한 것만 있습니다. 성능 시험처럼 사람이 따로 한 검사는 들어 있지 않습니다.")}${data.version ? ` D-aquila ${escapeHtml(data.version)}` : ""}</p>
    ${kept || !can("admin.manage") ? "" : `<p class="report-note screen-only">${t("'이대로 보관'을 누르면 번호가 붙습니다. 보관한 뒤에는 바꾸거나 지울 수 없습니다.")}</p>`}`;
}

const handedPlace = ({ name, where, about }) => (where ? `${escapeHtml(where)}<small>${escapeHtml(about === "disk" ? diskCalled(name) : name)}</small>` : escapeHtml(name));

function drawHandedChanges() {
  const { data, host, found } = handed;
  host.querySelector(".report-paper").innerHTML = `
    ${reportHead(t("인수한 날과 달라진 것"), data.cover.customer || data.place, [
    [t("비교한 문서"), `${t("인수인계서")} ${paperNumber(data.number)}`], [t("클러스터", "one"), data.place], [t("그날 확인한 시각"), paperTime(found.since, found.zone)], [t("지금 확인한 시각"), paperTime(found.time, found.zone)]
  ])}
    ${reportSay(...found.says.map((text) => escapeHtml(fromServer(text))))}
    ${found.waits.length ? `<div class="paper-waits"><strong>${t("아직 다 읽지 못했습니다.")}</strong><ul>${found.waits.map((text) => `<li>${escapeHtml(fromServer(text))}</li>`).join("")}</ul></div>` : ""}
    ${reportPart(t("달라진 것"), reportTable([
    [t("무엇"), (row) => reportSign(HANDED_NEWS[row.what])], [t("종류"), (row) => escapeHtml(handedKind(row.about))], [t("어디"), handedPlace], [t("모델"), (row) => escapeHtml(row.model || "–"), "wide"],
    [t("인수한 날"), (row) => (row.was ? handedPlace({ name: row.was, where: row.before, about: row.about }) : escapeHtml(row.before || "–"))], [t("지금"), (row) => escapeHtml(row.after || "–")], [t("바뀐 때"), (row) => (row.time ? paperTime(row.time, found.zone) : "–")]
  ], found.rows, { most: Infinity }))}
    ${reportPart(t("지금 확인하지 못한 것"), found.unseen.length ? `<ul class="report-list">${found.unseen.map(({ why, names, count }) => `<li>${escapeHtml(fromServer(why))} <small>${escapeHtml(fromServer(names))} (${reportNumber(count)})</small></li>`).join("")}</ul>` : "")}
    <p class="report-note">${t("일련번호가 있는 서버, 장비, 부품, 디스크만 비교합니다. 크기나 펌웨어 버전은 비교하지 않습니다.")}</p>`;
}

function drawHandoverBar() {
  const { host, data, kept, changes } = handed;
  const show = (name, on) => host.querySelectorAll(name).forEach((item) => { item.hidden = !on; });
  show("[data-hand-back]", kept && !changes);
  show("[data-hand-paper]", changes);
  show("[data-hand-now]", !kept);
  show("[data-hand-changes]", kept && !changes);
  show("[data-hand-file]", kept && !changes);
  host.querySelector("[data-hand-file]").href = kept ? `/api/papers/handover/${kept}/excel` : "";
  host.querySelectorAll("[data-hand-print], [data-hand-changes]").forEach((button) => { button.disabled = !data; });
  host.querySelectorAll("[data-hand-keep]").forEach((button) => { button.disabled = !data || data.waits?.length > 0; });
}

const drawHandoverList = () => drawKeptPapers(handed.host.querySelector(".report-kept"), "handover", t("보관한 인수인계서"), [
  [t("인수한 날"), (row) => reportDate(row.day)], [t("서버", "count"), (row) => reportNumber(row.servers), "number"], [t("부품", "count"), (row) => reportNumber(row.parts), "number"], [t("디스크", "count"), (row) => reportNumber(row.disks), "number"],
  [t("인계하는 사람"), (row) => escapeHtml(row.giver || "–")], [t("인수하는 사람"), (row) => escapeHtml(row.taker || "–")], [t("보관"), (row, zone) => escapeHtml([paperTime(row.time, zone), row.by].filter(Boolean).join(" · "))]
]);

function tellHandedTrouble(text = "") {
  const trouble = handed.host.querySelector(".paper-trouble");
  trouble.textContent = text;
  trouble.hidden = !text;
}

async function loadHandover(fresh = false) {
  const turn = ++handed.turn, paper = handed.host.querySelector(".report-paper");
  if (!handed.changes) handed.data = null;
  drawHandoverBar();
  tellHandedTrouble();
  paper.innerHTML = `<div class="report-wait" role="status"><strong>${t("살펴보고 있습니다")}</strong></div>`;
  try {
    const answer = await apiGet(handed.changes ? `/api/papers/handover/${handed.kept}/changes` : handed.kept ? `/api/papers/handover/${handed.kept}` : `/api/handover${fresh ? "?fresh=true" : ""}`, 90000);
    if (turn !== handed.turn) return false;
    handed[handed.changes ? "found" : "data"] = answer;
    handed.taken = Date.now();
    drawHandoverBar();
    drawHandover();
    showReportPages(currentView === "report");
    return true;
  } catch (error) {
    if (turn === handed.turn) paper.innerHTML = `<div class="empty-state"><strong>${t("리포트를 불러오지 못했습니다")}</strong><span>${escapeHtml(error.message)}</span><p><button class="ghost-action" type="button" data-hand-again>${t("다시 확인")}</button></p></div>`;
    return false;
  }
}

// number: a paper that was kept. 0: the draft.
function openHandoverPaper(number, changes = false) {
  Object.assign(handed, { kept: number, changes });
  handed.host.scrollIntoView({ block: "start" });
  return loadHandover();
}

async function keepHandover(button) {
  const { data, turn } = handed;
  if (!window.confirm(t("번호를 붙여 보관합니다. 보관한 뒤에는 바꾸거나 지울 수 없습니다. 이대로 보관할까요?"))) return;
  button.disabled = true;
  tellHandedTrouble();
  try {
    const { number } = await apiPost("/api/papers/handover", { id: data.id, typed: handedTyped() });
    if (turn !== handed.turn) return;
    handed.typed = emptyHandover();
    drawHandoverList();
    openHandoverPaper(number);
  } catch (error) {
    if (turn !== handed.turn) return;
    button.disabled = false;
    tellHandedTrouble(error.message);
  }
}

// Whatever picture somebody has becomes a small PNG, so that a paper never carries a photo of ten megabytes.
async function takeLogo(file) {
  const address = URL.createObjectURL(file);
  try {
    const picture = new Image();
    picture.src = address;
    await picture.decode();
    const scale = Math.min(1, LOGO_WIDE / picture.naturalWidth, LOGO_TALL / picture.naturalHeight), canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.round(picture.naturalWidth * scale));
    canvas.height = Math.max(1, Math.round(picture.naturalHeight * scale));
    canvas.getContext("2d").drawImage(picture, 0, 0, canvas.width, canvas.height);
    handed.typed.logo = canvas.toDataURL("image/png");
    tellHandedTrouble();
    drawHandover();
  } catch (error) {
    tellHandedTrouble(t("그림을 읽지 못했습니다. PNG나 JPEG 파일을 고르세요."));
  } finally {
    URL.revokeObjectURL(address);
  }
}

function openHandover(host) {
  handed.host = host;
  if (!host.firstElementChild) {
    host.innerHTML = `
      <div class="report-bar">
        <button class="ghost-action" type="button" data-hand-back hidden>${t("‹ 새로 만들기")}</button>
        <button class="ghost-action" type="button" data-hand-paper hidden>${t("‹ 보관한 문서로")}</button>
        <div class="report-doings">
          <button class="ghost-action" type="button" data-hand-again data-hand-now>${t("다시 확인")}</button>
          ${can("admin.manage") ? `<button class="ghost-action" type="button" data-report-mails data-hand-now>${t("표지와 메일")}</button>` : ""}
          <button class="ghost-action" type="button" data-hand-changes hidden>${t("인수한 날과 달라진 것")}</button>
          <a class="ghost-action" data-hand-file hidden>Excel</a>
          <button class="ghost-action" type="button" data-hand-print title="${t("인쇄 창에서 'PDF로 저장'을 고르면 파일이 됩니다.")}">${t("인쇄 · PDF")}</button>
          ${can("admin.manage") ? `<button class="primary-action" type="button" data-hand-keep data-hand-now>${t("이대로 보관")}</button>` : ""}
        </div>
      </div>
      <p class="paper-trouble" role="alert" hidden></p>
      <div class="report-desk alone"><article class="report-paper check-paper" aria-live="off"></article><section class="report-kept screen-only" hidden></section></div>`;
    drawHandoverList();
  }
  if (!handed.data || !handed.kept && Date.now() - handed.taken > HANDED_KEPT) loadHandover();
}

function resetHandover() {
  Object.assign(handed, { data: null, kept: 0, changes: false, turn: handed.turn + 1, typed: emptyHandover() });
  if (handed.host) handed.host.innerHTML = "";
}

const handedTitle = () => (handed.changes ? t("인수한 날과 달라진 것") : t("인수인계서"));

addReportKind("handover", {
  name: t("인수인계서"), about: t("장비의 일련번호와 서명, 그 뒤의 변화"),
  icon: '<path d="M5 3h10l4 4v14H5zM15 3v4h4M8 11h8M8 14.500h8M8 18h3M13.500 18H16"/>',
  open: openHandover, reset: resetHandover,
  file: () => (handed.data ? reportFile(handedTitle(), handed.data.number ? paperNumber(handed.data.number) : handed.data.day, handed.data.place) : ""),
  foot: () => (handed.data ? [handed.data.place, handedTitle(), handed.data.number ? paperNumber(handed.data.number) : t("초안"), paperTime(handed.data.time, handed.data.zone)].filter(Boolean).join(" · ") : "")
});

{
  document.addEventListener("reportcover", ({ detail }) => {
    if (!handed.data || handed.kept) return;
    Object.keys(handed.data.cover).forEach((name) => { handed.data.cover[name] = detail[name]; });
    drawHandover();
  });
  const host = document.querySelector('[data-report-kind="handover"]');
  host.addEventListener("click", ({ target }) => {
    const paper = target.closest("[data-paper]")?.dataset.paper;
    if (paper) openHandoverPaper(Number(paper));
    if (target.closest("[data-hand-back]")) openHandoverPaper(0);
    if (target.closest("[data-hand-paper]")) openHandoverPaper(handed.kept);
    if (target.closest("[data-hand-changes]")) openHandoverPaper(handed.kept, true);
    if (target.closest("[data-hand-again]")) loadHandover(true);
    if (target.closest("[data-hand-print]")) window.print();
    if (target.closest("[data-hand-keep]")) keepHandover(target.closest("[data-hand-keep]"));
    if (target.closest("[data-logo-away]")) {
      handed.typed.logo = "";
      drawHandover();
    }
  });
  host.addEventListener("input", ({ target }) => {
    if (target.name === "logo" || !(target.name in handed.typed)) return;
    handed.typed[target.name] = target.value;
    const printed = target.parentElement.querySelector(".print-only");
    if (printed) printed.textContent = target.value;
  });
  host.addEventListener("change", ({ target }) => {
    if (target.name === "logo" && target.files[0]) takeLogo(target.files[0]);
    if (target.name === "day") drawHandover();
  });
}
