// The report "점검 보고서": how everything is right now, on a page that somebody signs. backend/inspection.py writes the sentences.
// What nobody could see is never shown as fine: it has a sign and a line of its own. Loaded after papers.js.

const CHECK_STATES = { ok: ["ok", t("정상", "state")], warn: ["warn", t("주의", "state")], bad: ["bad", t("고장", "state")], unknown: ["unknown", t("확인 못 함")] };
const CHECK_SPANS = [["last", t("지난 점검부터")], ["1", t("지난 하루")], ["7", t("지난 7일", "span")], ["30", t("지난 30일")]];
const CHECK_KEPT = 600000; // After ten minutes it is looked at again when somebody comes back to it.

// days: "last" goes back to the paper that was kept last. kept: the number of the paper that is open, 0 for the inspection of now. typed: what somebody writes on that one.
const checked = { host: null, data: null, days: "last", kept: 0, turn: 0, taken: 0, typed: { remark: "", by: "", seen: "" } };

const checkTime = (seconds) => paperTime(seconds, checked.data?.zone);

function checkWrong({ title, detail, since, state, taken, new: fresh }) {
  // The whole detail, with the words of the maker, stands on the log screen.
  const what = detail ? fromServer(detail) : "";
  const notes = [what.length > 220 ? `${what.slice(0, 219)}…` : what, since && t`${checkTime(since)}부터`, taken && t("담당자가 확인하고 있음"), fresh && t("방금 생겨서 아직 지켜보는 중")].filter(Boolean);
  return `<li class="${state === "bad" ? "bad" : "warn"}"><strong>${escapeHtml(fromServer(title))}</strong>${notes.length ? `<small>${escapeHtml(notes.join(" · "))}</small>` : ""}</li>`;
}

function checkRow({ id, name, about, state, says, wrong, count, needs }, index, all) {
  const more = count - wrong.length;
  return `
    <tr>
      ${all[index - 1]?.id === id ? "" : `<th scope="rowgroup" rowspan="${all.filter((row) => row.id === id).length}">${escapeHtml(capital(fromServer(name)))}<small>${escapeHtml(fromServer(about))}</small></th>`}
      <td class="check-state">${reportSign(CHECK_STATES[state] || CHECK_STATES.unknown)}</td>
      <td class="check-says"><span>${escapeHtml(inSentences(says.map(fromServer)))}</span>
        ${wrong.length ? `<ul>${wrong.map(checkWrong).join("")}${more > 0 ? `<li>${t`이 밖에 ${more}건이 더 있습니다.`}</li>` : ""}</ul>` : ""}
        ${needs ? `<small>${escapeHtml(fromServer(needs))}</small>` : ""}</td>
    </tr>`;
}

function checkPast({ begin, end, says, rows, more, disks }) {
  return `
    <section class="report-part">
      <h3>${escapeHtml(t`${checkTime(begin)}부터 ${checkTime(end)}까지 있었던 일`)}</h3>
      ${reportSay(...says.map((text) => escapeHtml(fromServer(text))))}
      ${reportTable([
    [t("무슨 일"), (row) => `${escapeHtml(reportCut(fromServer(row.title)))}${row.reason ? `<small>${escapeHtml(reportCut(row.reason))}</small>` : ""}`, "wide"], [t("시작"), (row) => checkTime(row.since)],
    [t("끝"), (row) => (row.ended ? checkTime(row.ended) : `<b>${t("아직")}</b>`)]
  ], rows)}
      ${more ? `<p class="report-note">${t`이 밖에 ${more}건이 더 있습니다. 모두 종합 리포트에 있습니다.`}</p>` : ""}
      ${disks.length ? `<ul class="report-list">${disks.map((row) => `<li>${escapeHtml(fromServer(row.title))} <small>${checkTime(row.time)}</small></li>`).join("")}</ul>` : ""}
    </section>`;
}

// What became of the things of the last paper that was kept.
const CHECK_CHANGES = [["new", t("새로 생김"), "bad"], ["still", t("그대로"), "warn"], ["solved", t("해결"), "ok"], ["unsure", t("확인 못 함"), "unknown"]];

function checkNews(name, { title, times, worse, unseen, dropped }) {
  const notes = [name === "still" && t`점검 ${times}번째 그대로`, worse && t("더 나빠짐"), unseen && t("지난번에는 확인하지 못한 항목"), name === "unsure" && (dropped ? t("알림은 끝났지만 고쳐졌는지는 알 수 없음") : t("지난번에는 문제가 있었고, 지금은 볼 수 없음"))].filter(Boolean);
  return `<li class="${name === "solved" ? "ok" : name === "unsure" ? "unknown" : ""}"><strong>${escapeHtml(fromServer(title))}</strong>${notes.length ? `<small>${escapeHtml(notes.join(" · "))}</small>` : ""}</li>`;
}

const checkSinceCalled = (since) => escapeHtml(t`지난 점검(${paperNumber(since.number)}, ${checkTime(since.time)}) 뒤에 달라진 것`);

function checkSince(since) {
  if (!since) return "";
  const parts = CHECK_CHANGES.filter(([name]) => since[name].count);
  return `
    <section class="report-part">
      <h3>${checkSinceCalled(since)}</h3>
      ${reportSay(...since.says.map((text) => escapeHtml(fromServer(text))))}
      ${parts.length ? `<table class="check-table"><tbody>${parts.map(([name, word, tone]) => `
        <tr>
          <td class="check-state">${reportSign([tone, word])}</td>
          <td class="check-says"><ul>${since[name].rows.map((row) => checkNews(name, row)).join("")}${since[name].count > since[name].rows.length ? `<li>${t`이 밖에 ${since[name].count - since[name].rows.length}건이 더 있습니다.`}</li>` : ""}</ul></td>
        </tr>`).join("")}</tbody></table>` : ""}
    </section>`;
}

function drawCheck() {
  const { data, kept } = checked;
  if (!data) return;
  const typed = kept ? data.typed : checked.typed;
  const { result, groups, past, cover, place, by } = data;
  const [tone, word] = CHECK_STATES[result.state] || CHECK_STATES.unknown;
  checked.host.querySelector(".report-paper").innerHTML = `
    ${reportHead(t("점검 보고서"), cover.customer || place, [
    ...paperRows(data), [t("클러스터", "one"), place], [t("확인한 시각"), checkTime(data.time)], [t("작성"), [cover.company, cover.person].filter(Boolean).join(" · ")], [t("연락처"), cover.phone], [t("만든 사람"), by || ""]
  ])}
    <div class="report-verdict check-verdict ${tone}">${careMark(tone === "unknown" ? "off" : tone)}<div><strong>${t("전체 결과")}: ${word}</strong><p>${result.says.map((text) => escapeHtml(fromServer(text))).join(" ")}</p>
      ${data.since ? `<p><span>${checkSinceCalled(data.since)}</span> ${data.since.says.map((text) => escapeHtml(fromServer(text))).join(" ")}</p>` : ""}</div></div>
    ${groups.map(({ name, rows }) => `<section class="report-part"><h3>${escapeHtml(fromServer(name))}</h3><table class="check-table"><tbody>${rows.map(checkRow).join("")}</tbody></table></section>`).join("")}
    ${checkSince(data.since)}
    ${checkPast(past)}
    ${paperRemark(typed.remark, kept)}
    <div class="check-sign">${paperSigner("by", t("점검한 사람"), typed.by, kept)}${paperSigner("seen", t("확인한 사람"), typed.seen, kept)}</div>
    ${kept ? "" : `<p class="report-note screen-only">${can("alerts.care") ? t("'보관하고 인쇄'를 누르면 의견과 이름까지 그대로 번호를 붙여 보관합니다. 보관한 뒤에는 바꾸거나 지울 수 없고, 다음 점검은 이 점검과 비교합니다.") : t("의견과 이름은 이 화면에만 있고 저장되지 않습니다. 인쇄하거나 PDF로 저장해서 보관하세요.")}</p>`}
    <p class="report-note">${t("'확인 못 함'은 고장이라는 뜻이 아니라, 정상인지 알 수 없다는 뜻입니다.")}${data.version ? ` D-aquila ${escapeHtml(data.version)}` : ""}</p>`;
  checked.host.querySelectorAll("[data-check-print], [data-check-keep]").forEach((button) => { button.disabled = false; });
}

function drawCheckBar() {
  const { host, data, days, kept } = checked;
  host.querySelectorAll("[data-days]").forEach((button) => {
    button.setAttribute("aria-pressed", String(button.dataset.days === days));
    if (button.dataset.days === "last" && data && !kept) button.hidden = !data.since; // There is nothing to go back to yet.
  });
  host.querySelectorAll("[data-check-now]").forEach((item) => { item.hidden = Boolean(kept); });
  host.querySelector("[data-check-back]").hidden = !kept;
}

const drawCheckList = () => drawKeptPapers(checked.host.querySelector(".report-kept"), "check", t("보관한 점검 보고서"), [
  [t("확인한 시각"), (row, zone) => paperTime(row.checked, zone)], [t("결과"), (row) => reportSign(CHECK_STATES[row.state] || CHECK_STATES.unknown)],
  [t("달라진 것"), (row) => (row.changes ? t`새로 생김 ${row.changes.new}, 해결 ${row.changes.solved}` : "–")], [t("점검한 사람"), (row) => escapeHtml(row.person || "–")], [t("보관"), (row) => escapeHtml(row.by || "–")]
]);

function drawCheckTrouble(error) {
  checked.host.querySelector(".report-paper").innerHTML = `<div class="empty-state"><strong>${t("리포트를 불러오지 못했습니다")}</strong><span>${escapeHtml(error.message)}</span><p><button class="ghost-action" type="button" data-check-again>${t("다시 확인")}</button></p></div>`;
}

async function loadCheck(fresh = false) {
  const turn = ++checked.turn;
  checked.host.querySelector(".paper-trouble").hidden = true;
  checked.data = null;
  drawCheckBar();
  checked.host.querySelectorAll("[data-check-print], [data-check-keep]").forEach((button) => { button.disabled = true; });
  checked.host.querySelector(".report-paper").innerHTML = `<div class="report-wait" role="status"><strong>${t("살펴보고 있습니다")}</strong></div>`;
  try {
    const answer = await apiGet(checked.kept ? `/api/papers/check/${checked.kept}` : `/api/inspection?days=${checked.days}${fresh ? "&fresh=true" : ""}`, 60000);
    if (turn !== checked.turn) return false;
    checked.data = answer;
    checked.taken = Date.now();
    if (!checked.kept) checked.days = String(answer.days);
    drawCheckBar();
    drawCheck();
    showReportPages(currentView === "report");
    return true;
  } catch (error) {
    if (turn === checked.turn) drawCheckTrouble(error);
    return false;
  }
}

// number: a paper that was kept. 0: how everything is now.
function openCheckPaper(number) {
  checked.kept = number;
  checked.host.scrollIntoView({ block: "start" });
  return loadCheck();
}

async function keepCheck(button) {
  const { data, turn } = checked, trouble = checked.host.querySelector(".paper-trouble");
  button.disabled = true;
  trouble.hidden = true;
  try {
    const { number } = await apiPost("/api/papers/check", { id: data.id, typed: checked.typed });
    if (turn !== checked.turn) return;
    Object.assign(checked.typed, { remark: "" }); // The names are often the same the next time.
    checked.days = "last";
    drawCheckList();
    if (await openCheckPaper(number)) window.print();
  } catch (error) {
    if (turn !== checked.turn) return;
    button.disabled = false;
    trouble.textContent = error.message;
    trouble.hidden = false;
  }
}

function openCheck(host) {
  checked.host = host;
  if (!host.firstElementChild) {
    host.innerHTML = `
      <div class="report-bar">
        <button class="ghost-action" type="button" data-check-back hidden>${t("‹ 지금 상태로")}</button>
        <div class="segmented" role="group" aria-label="${t("리포트의 기간")}" data-check-now>${CHECK_SPANS.map(([days, word]) => `<button type="button" data-days="${days}"${days === "last" ? " hidden" : ""}>${word}</button>`).join("")}</div>
        <div class="report-doings">
          <button class="ghost-action" type="button" data-check-again data-check-now>${t("다시 확인")}</button>
          ${can("admin.manage") ? `<button class="ghost-action" type="button" data-report-mails data-check-now>${t("표지와 메일")}</button>` : ""}
          <button class="${can("alerts.care") ? "ghost-action" : "primary-action"}" type="button" data-check-print title="${t("인쇄 창에서 'PDF로 저장'을 고르면 파일이 됩니다.")}">${t("인쇄 · PDF")}</button>
          ${can("alerts.care") ? `<button class="primary-action" type="button" data-check-keep data-check-now>${t("보관하고 인쇄")}</button>` : ""}
        </div>
      </div>
      <p class="paper-trouble" role="alert" hidden></p>
      <div class="report-desk alone"><article class="report-paper check-paper" aria-live="off"></article><section class="report-kept screen-only" hidden></section></div>`;
    drawCheckList();
  }
  if (!checked.data || Date.now() - checked.taken > CHECK_KEPT) loadCheck();
}

function resetCheck() {
  Object.assign(checked, { data: null, days: "last", kept: 0, turn: checked.turn + 1, typed: { remark: "", by: "", seen: "" } });
  if (checked.host) checked.host.innerHTML = "";
}

addReportKind("check", {
  name: t("점검 보고서"), about: t("지금 상태를 확인하고 서명"),
  icon: '<path d="M8 4H5v17h14V4h-3M8 3h8v4H8zM8.500 14l2.500 2.500 4.500-5"/>',
  open: openCheck, reset: resetCheck,
  file: () => (checked.data ? reportFile(t("점검 보고서"), checked.data.day, checked.data.place) : ""),
  foot: () => (checked.data ? [checked.data.place, t("점검 보고서"), checkTime(checked.data.time)].filter(Boolean).join(" · ") : "")
});

{
  document.addEventListener("reportcover", ({ detail }) => {
    if (!checked.data || checked.kept) return;
    Object.keys(checked.data.cover).forEach((name) => { checked.data.cover[name] = detail[name]; });
    drawCheck();
  });
  const host = document.querySelector('[data-report-kind="check"]');
  host.addEventListener("click", ({ target }) => {
    const days = target.closest("[data-days]")?.dataset.days;
    if (days && days !== checked.days) {
      checked.days = days;
      loadCheck();
    }
    const paper = target.closest("[data-paper]")?.dataset.paper;
    if (paper) openCheckPaper(Number(paper));
    if (target.closest("[data-check-back]")) openCheckPaper(0);
    if (target.closest("[data-check-keep]")) keepCheck(target.closest("[data-check-keep]"));
    if (target.closest("[data-check-again]")) loadCheck(true);
    if (target.closest("[data-check-print]")) window.print();
  });
  host.addEventListener("input", ({ target }) => {
    if (!(target.name in checked.typed)) return;
    checked.typed[target.name] = target.value;
    target.parentElement.querySelector(".print-only").textContent = target.value;
  });
}
