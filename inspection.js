// The report "점검 보고서": how everything is right now, on a page that somebody signs. backend/inspection.py writes the sentences.
// What nobody could see is never shown as fine: it has a sign and a line of its own. Loaded after report.js.

const CHECK_STATES = { ok: ["ok", t("정상", "state")], warn: ["warn", t("주의", "state")], bad: ["bad", t("고장", "state")], unknown: ["unknown", t("확인 못 함")] };
const CHECK_SPANS = { 1: t("지난 하루"), 7: t("지난 7일", "span"), 30: t("지난 30일") };
const CHECK_KEPT = 600000; // After ten minutes it is looked at again when somebody comes back to it.

const checked = { host: null, data: null, days: 1, turn: 0, taken: 0, typed: { remark: "", by: "", seen: "" } };

// The clock of the servers counts, not the one of the reader.
function checkTime(seconds) {
  if (!Number.isFinite(seconds)) return "–";
  const how = { year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23" };
  try {
    return new Date(seconds * 1000).toLocaleString(LOCALE, { ...how, timeZone: checked.data?.zone || undefined });
  } catch (error) {
    return new Date(seconds * 1000).toLocaleString(LOCALE, how); // A zone that this browser does not know.
  }
}

// The top of a report that needs no cover page. rows: [name, value], without a value the row is not there.
function reportHead(title, under, rows) {
  return `
    <header class="report-head">
      <h1>${title}</h1><p>${escapeHtml(under)}</p>
      <dl>${rows.filter(([, value]) => value).map(([name, value]) => `<div><dt>${name}</dt><dd>${escapeHtml(value)}</dd></div>`).join("")}</dl>
    </header>`;
}

function checkWrong({ title, detail, since, state, taken, new: fresh }) {
  // The whole detail, with the words of the maker, stands on the log screen.
  const what = detail ? fromServer(detail) : "";
  const notes = [what.length > 110 ? `${what.slice(0, 109)}…` : what, since && t`${checkTime(since)}부터`, taken && t("담당자가 확인하고 있음"), fresh && t("방금 생겨서 아직 지켜보는 중")].filter(Boolean);
  return `<li class="${state === "bad" ? "bad" : "warn"}"><strong>${escapeHtml(fromServer(title))}</strong>${notes.length ? `<small>${escapeHtml(notes.join(" · "))}</small>` : ""}</li>`;
}

function checkRow({ id, name, about, state, says, wrong, count, needs }, index, all) {
  const more = count - wrong.length;
  return `
    <tr>
      ${all[index - 1]?.id === id ? "" : `<th scope="rowgroup" rowspan="${all.filter((row) => row.id === id).length}">${escapeHtml(fromServer(name))}<small>${escapeHtml(fromServer(about))}</small></th>`}
      <td class="check-state">${reportSign(CHECK_STATES[state] || CHECK_STATES.unknown)}</td>
      <td class="check-says">${says.map((text) => `<span>${escapeHtml(fromServer(text))}</span>`).join(" ")}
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

const checkSigner = (key, name) => `
  <div><span>${name}</span><input name="${key}" maxlength="60" autocomplete="off" value="${escapeHtml(checked.typed[key])}" aria-label="${name}" /><b class="print-only">${escapeHtml(checked.typed[key])}</b><i>${t("서명", "sign")}</i><i>${t("날짜")}</i></div>`;

function drawCheck() {
  const { data, typed } = checked;
  if (!data) return;
  const { result, groups, past, cover, place, by } = data;
  const [tone, word] = CHECK_STATES[result.state] || CHECK_STATES.unknown;
  checked.host.querySelector(".report-paper").innerHTML = `
    ${reportHead(t("점검 보고서"), cover.customer || place, [
    [t("클러스터", "one"), place], [t("확인한 시각"), checkTime(data.time)], [t("작성"), [cover.company, cover.person].filter(Boolean).join(" · ")], [t("연락처"), cover.phone], [t("만든 사람"), by || ""]
  ])}
    <div class="report-verdict check-verdict ${tone}">${careMark(tone === "unknown" ? "off" : tone)}<div><strong>${t("전체 결과")}: ${word}</strong><p>${result.says.map((text) => escapeHtml(fromServer(text))).join(" ")}</p></div></div>
    ${groups.map(({ name, rows }) => `<section class="report-part"><h3>${escapeHtml(fromServer(name))}</h3><table class="check-table"><tbody>${rows.map(checkRow).join("")}</tbody></table></section>`).join("")}
    ${checkPast(past)}
    <section class="report-part check-remark">
      <h3>${t("의견")}</h3>
      <textarea name="remark" rows="3" maxlength="2000" aria-label="${t("의견")}" placeholder="${t("덧붙일 말이 있으면 적으세요. 비워 두면 손으로 적을 자리가 인쇄됩니다.")}">${escapeHtml(typed.remark)}</textarea>
      <p class="print-only">${escapeHtml(typed.remark)}</p>
    </section>
    <div class="check-sign">${checkSigner("by", t("점검한 사람"))}${checkSigner("seen", t("확인한 사람"))}</div>
    <p class="report-note screen-only">${t("의견과 이름은 이 화면에만 있고 저장되지 않습니다. 인쇄하거나 PDF로 저장해서 보관하세요.")}</p>
    <p class="report-note">${t("'확인 못 함'은 고장이라는 뜻이 아니라, 정상인지 알 수 없다는 뜻입니다.")}${data.version ? ` D-aquila ${escapeHtml(data.version)}` : ""}</p>`;
  checked.host.querySelector("[data-check-print]").disabled = false;
}

function drawCheckBar() {
  checked.host.querySelectorAll("[data-days]").forEach((button) => button.setAttribute("aria-pressed", String(Number(button.dataset.days) === checked.days)));
}

function drawCheckTrouble(error) {
  checked.host.querySelector(".report-paper").innerHTML = `<div class="empty-state"><strong>${t("리포트를 불러오지 못했습니다")}</strong><span>${escapeHtml(error.message)}</span><p><button class="ghost-action" type="button" data-check-again>${t("다시 확인")}</button></p></div>`;
}

async function loadCheck(fresh = false) {
  const turn = ++checked.turn;
  checked.data = null;
  drawCheckBar();
  checked.host.querySelector("[data-check-print]").disabled = true;
  checked.host.querySelector(".report-paper").innerHTML = `<div class="report-wait" role="status"><strong>${t("살펴보고 있습니다")}</strong></div>`;
  try {
    const answer = await apiGet(`/api/inspection?days=${checked.days}${fresh ? "&fresh=true" : ""}`, 60000);
    if (turn !== checked.turn) return;
    checked.data = answer;
    checked.taken = Date.now();
    drawCheck();
    showReportPages(currentView === "report");
  } catch (error) {
    if (turn === checked.turn) drawCheckTrouble(error);
  }
}

function openCheck(host) {
  checked.host = host;
  if (!host.firstElementChild) {
    host.innerHTML = `
      <div class="report-bar">
        <div class="segmented" role="group" aria-label="${t("리포트의 기간")}">${Object.entries(CHECK_SPANS).map(([days, word]) => `<button type="button" data-days="${days}">${word}</button>`).join("")}</div>
        <div class="report-doings">
          <button class="ghost-action" type="button" data-check-again>${t("다시 확인")}</button>
          ${can("admin.manage") ? `<button class="ghost-action" type="button" data-report-mails>${t("표지와 메일")}</button>` : ""}
          <button class="primary-action" type="button" data-check-print title="${t("인쇄 창에서 'PDF로 저장'을 고르면 파일이 됩니다.")}">${t("인쇄 · PDF")}</button>
        </div>
      </div>
      <div class="report-desk alone"><article class="report-paper check-paper" aria-live="off"></article></div>`;
  }
  if (!checked.data || Date.now() - checked.taken > CHECK_KEPT) loadCheck();
}

function resetCheck() {
  Object.assign(checked, { data: null, days: 1, turn: checked.turn + 1, typed: { remark: "", by: "", seen: "" } });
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
    if (!checked.data) return;
    Object.keys(checked.data.cover).forEach((name) => { checked.data.cover[name] = detail[name]; });
    drawCheck();
  });
  const host = document.querySelector('[data-report-kind="check"]');
  host.addEventListener("click", ({ target }) => {
    const days = target.closest("[data-days]")?.dataset.days;
    if (days && Number(days) !== checked.days) {
      checked.days = Number(days);
      loadCheck();
    }
    if (target.closest("[data-check-again]")) loadCheck(true);
    if (target.closest("[data-check-print]")) window.print();
  });
  host.addEventListener("input", ({ target }) => {
    if (!(target.name in checked.typed)) return;
    checked.typed[target.name] = target.value;
    target.parentElement.querySelector(".print-only").textContent = target.value;
  });
}
