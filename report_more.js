// The reports "장비 현황" and "사용량". They are made of what the full report has already: its answer and its chapters, with a few of their own.
// Loaded last of the reports, because the row of buttons follows the order in which they put themselves in.

const PICKED = {
  devices: {
    name: t("장비 현황"), about: t("무엇이 몇 대 있는지"), title: t("장비 현황"),
    icon: '<rect x="4" y="4" width="16" height="6"/><rect x="4" y="14" width="16" height="6"/><path d="M8 7h.010M8 17h.010M12 7h4M12 17h4"/>',
    chapters: { models: [t("모델별"), devicesByModel], equipment: [t("장비 목록"), (data) => reportEquipment(data)], gear: [t("스위치와 전원 장치"), (data) => reportDevices(data)], disks: [t("디스크", "count"), devicesDisks] }
  },
  usage: {
    name: t("사용량"), about: () => (usesSlurm() ? t("누가 얼마나 썼는지") : t("무엇을 얼마나 썼는지")), title: t("사용량"), spans: true,
    icon: '<path d="M4 4v16h16M8 16v-4M12 16V8M16 16v-6"/>',
    chapters: {
      short: [t("한눈에 보기"), usageShort], use: [t("사용률"), (data) => reportUse(data)], jobs: [t("작업"), (data) => reportJobs(data)], capacity: [t("늘릴 때가 되었나"), (data) => reportCapacity(data)],
      // The disks themselves belong to the equipment.
      storage: [t("저장 공간"), (data) => reportStorage({ storage: { ...data.storage, disks: { ...data.storage.disks, count: 0, worn: [], worn_unknown: [] }, events: [], pools: [] } })]
    }
  }
};

// --- chapters of their own ------------------------------------------------------------------------

// The switches and power devices of the same model as one line, like the servers.
function devicesOfModel({ rows }) {
  const found = new Map();
  rows.filter(({ watched }) => watched).forEach((row) => {
    const key = [row.kind, row.maker, row.model].join("\n");
    found.set(key, { vendor: row.maker, model: row.model, labels: [...(found.get(key)?.labels || []), row.label] });
  });
  return [...found.values()].map((one) => ({ ...one, number: one.labels.length }));
}

function devicesByModel({ equipment, devices }) {
  const models = [...(equipment.models || []), ...devicesOfModel(devices)];
  if (!models.length) return "";
  const unknown = equipment.servers.filter((row) => row.kind !== "box" && !row.cores).length;
  const name = (row) => escapeHtml(reportModel(row) || (row.virtual ? t("가상 서버") : t("모델을 모름")));
  return `
    ${reportSay(t`장비는 모두 ${sumOf(models, "number")}대이고, 종류는 ${models.length}가지입니다.`)}
    ${reportTable([
    [t("모델"), (row) => name(row), "wide"], [t("대수"), (row) => reportNumber(row.number), "number"], [t("CPU 코어"), (row) => (row.cores ? reportNumber(row.cores) : ""), "number"], [t("메모리"), (row) => (row.memory_gb ? `${reportNumber(row.memory_gb)} GB` : ""), "number"],
    ...(models.some((row) => row.gpus) ? [["GPU", (row) => (row.gpus ? `${row.gpus} × ${escapeHtml(row.gpu_model || "GPU")}` : ""), "wide"]] : []), [t("이름"), (row) => escapeHtml(reportNames(row.labels)), "wide"]
  ], models)}
    <p class="report-note">${t("코어, 메모리, GPU는 한 대에 있는 것입니다.")}</p>
    ${unknown ? `<p class="report-gap">${t`서버 ${unknown}대는 CPU와 메모리를 알 수 없어서 아래의 합계에 들어 있지 않습니다.`}</p>` : ""}`;
}

function devicesDisks({ equipment, storage, missing }) {
  const disks = equipment.disks || [];
  const gaps = missing.filter((row) => ["no-disks", "hidden-disks"].includes(row.code)).map((row) => `<p class="report-gap">${escapeHtml(REPORT_MISSING[row.code](row))}</p>`).join("");
  // A pool can lie on volumes of a RAID card, whose disks nobody sees.
  if (!disks.length) return (gaps || `<p class="report-gap">${REPORT_MISSING["no-disks"]()}</p>`) + reportPools(storage);
  return `
    ${reportSay(t`디스크는 모두 ${sumOf(disks, "number")}개입니다.`)}
    ${reportTable([
    [t("모델"), (row) => escapeHtml(row.model || t("모델을 모름")), "wide"], [t("크기"), (row) => (row.size ? diskSize(row.size) : t("모름")), "number"], [t("개수"), (row) => reportNumber(row.number), "number"],
    [t("고장", "state"), (row) => (row.failed ? `<b class="report-hot">${row.failed}</b>` : ""), "number"], [t("이상 징후"), (row) => row.warn || "", "number"], [t("있는 곳"), (row) => escapeHtml(reportNames(row.places)), "wide"]
  ], disks)}
    ${reportPart(t("확인할 디스크"), reportTable([
    [t("장비"), (row) => escapeHtml(row.name)], [t("슬롯", "bay"), (row) => escapeHtml(row.slot), "number"], [t("상태"), (row) => reportSign(REPORT_DISKS[row.state] || ["off", row.state])], [t("이유"), (row) => escapeHtml(fromServer(row.why)), "wide"], [t("일련번호"), (row) => escapeHtml(row.serial)]
  ], storage.disks.rows || []))}
    ${reportWorn(storage)}
    ${reportPools(storage)}
    ${gaps}`;
}

function usageShort({ use, jobs, slurm }) {
  const cards = jobs?.gpu_hours > 0;
  const hours = cards ? "gpu_hours" : "cpu_hours";
  const facts = [
    isKnown(use.cpu) && [t("평균 CPU 사용률"), reportPercent(use.cpu)], isKnown(use.memory) && [t("평균 메모리 사용률"), reportPercent(use.memory)], isKnown(use.gpu) && [t("평균 GPU 사용률"), reportPercent(use.gpu)],
    jobs && [t("끝난 작업"), t`${reportNumber(jobs.number)}개`], jobs && [cards ? t("GPU 시간") : t("CPU 시간"), reportNumber(jobs[hours])], isKnown(jobs?.wait) && [t("평균 대기"), reportLasted(jobs.wait)]
  ].filter(Boolean);
  const busy = (jobs?.days || []).filter((row) => row.number).sort((a, b) => b[hours] - a[hours] || b.number - a.number).slice(0, 5);
  return `
    ${facts.length ? reportFacts(facts) : ""}
    ${jobs || !slurm ? "" : `<p class="report-gap">${t("누가 얼마나 썼는지는 Slurm의 작업 기록(accounting)이 있어야 알 수 있습니다.")}</p>`}
    ${busy.length > 1 ? reportPart(t("가장 바빴던 날"), reportTable([
    [t("날짜"), (row) => reportDate(row.day)], [t("끝난 작업"), (row) => reportNumber(row.number), "number"], [t("CPU 시간"), (row) => reportNumber(row.cpu_hours), "number"], ...(cards ? [[t("GPU 시간"), (row) => reportNumber(row.gpu_hours), "number"]] : [])
  ], busy)) : ""}`;
}

// --- the paper ------------------------------------------------------------------------------------

function drawPicked(key, wide) {
  const my = PICKED[key];
  if (!my.data) return;
  const paper = my.host.querySelector(".report-paper");
  my.wide = wide ?? paper.clientWidth >= 600;
  // The chapters read these. The full report may be open behind this one, so it gets its own back.
  const before = [reportData, reportWide, reportTips];
  [reportData, reportWide, reportTips] = [my.data, my.wide, []];
  try {
    const { range, cover, made, cluster } = my.data;
    const about = my.spans ? reportSpanText(range) : t`${reportDate(range.end)} 현재`;
    const chapters = Object.entries(my.chapters).filter(([name]) => (name !== "jobs" || my.data.slurm) && (name !== "gear" || my.data.devices.rows.length)).map(([name, [title, draw]]) => {
      let body = "";
      try {
        body = draw(my.data);
      } catch (error) {
        // One strange number must not cost the whole report.
        console.error(name, error);
        body = `<p class="report-gap">${t("이 장은 만들지 못했습니다.")}</p>`;
      }
      const gaps = my.data.missing.filter((row) => row.chapter === name && !["no-disks", "hidden-disks", "as-of-today"].includes(row.code) && REPORT_MISSING[row.code]).map((row) => `<p class="report-gap">${escapeHtml(REPORT_MISSING[row.code](row))}</p>`).join("");
      return `<section class="report-chapter" id="report-${key}-${name}"><h2>${title}</h2>${body}${gaps || (body.trim() ? "" : `<p class="report-gap">${my.spans ? t("이 기간의 기록이 없습니다.") : t("아직 찾은 장비가 없습니다.")}</p>`)}</section>`;
    }).join("");
    paper.innerHTML = reportHead(my.title, about, [
      [t("고객"), cover.customer], [t("클러스터", "one"), cluster], [t("작성"), [cover.company, cover.person].filter(Boolean).join(" · ")], [t("연락처"), cover.phone], [t("만든 시각"), reportTime(made.time, true)]
    ]) + chapters;
    my.tips = reportTips;
  } finally {
    [reportData, reportWide, reportTips] = before;
  }
}

function drawPickedBar(key) {
  const my = PICKED[key];
  my.host.querySelectorAll("[data-picked-span]").forEach((button) => {
    button.setAttribute("aria-pressed", String(button.dataset.pickedSpan === my.span));
    button.hidden = !hasReportSpan(button.dataset.pickedSpan);
  });
  const own = my.host.querySelector(".report-own");
  if (own) own.hidden = my.span !== "own";
  my.host.querySelector("[data-picked-print]").disabled = !my.data;
  const file = my.host.querySelector("[data-picked-file]");
  file.classList.toggle("waiting", !my.data);
  if (my.data) file.href = `/api/report.xlsx?begin=${my.days[0]}&end=${my.days[1]}&kind=${key}`;
  else file.removeAttribute("href");
}

function drawPickedTrouble(key, title, detail) {
  PICKED[key].host.querySelector(".report-paper").innerHTML = `<div class="empty-state"><strong>${title}</strong><span>${escapeHtml(detail)}</span><p><button class="ghost-action" type="button" data-picked-again>${t("다시 만들기")}</button></p></div>`;
}

async function loadPicked(key, fresh = false) {
  const my = PICKED[key];
  const turn = ++my.turn;
  const paper = my.host.querySelector(".report-paper");
  const wait = (share, step) => {
    paper.innerHTML = `<div class="report-wait" role="status"><strong>${t("리포트를 만들고 있습니다")}</strong><div class="report-progress"><b style="width: ${Math.round(share * 100)}%"></b></div><span>${REPORT_STEPS[step] || ""}</span></div>`;
  };
  my.data = null;
  drawPickedBar(key);
  wait(0, "waiting");
  let again = fresh;
  try {
    // The days of "last month" and today come from the server, whose clock counts.
    if (!my.days) {
      const settings = await apiGet("/api/report/settings");
      if (turn !== my.turn) return;
      reportSettings ??= settings;
      const { today } = settings.months;
      my.today = today;
      my.span ||= reportFirstSpan(settings);
      my.days = my.spans ? reportSpanDays(my.span) : [today, today];
      drawPickedBar(key);
    }
    // Whoever looks at another kind by now starts again when he comes back.
    while (turn === my.turn && reportKind === key) {
      const answer = await apiGet(`/api/report?begin=${my.days[0]}&end=${my.days[1]}${again ? "&fresh=true" : ""}`, 30000);
      again = false;
      if (turn !== my.turn) return;
      if (answer.state === "ready") {
        my.data = reportCut(answer.report);
        my.taken = Date.now();
        drawPickedBar(key);
        drawPicked(key);
        showReportPages(currentView === "report");
        return;
      }
      if (answer.state === "failed") {
        drawPickedTrouble(key, t("리포트를 만들지 못했습니다"), fromServer(answer.why) || "");
        return;
      }
      wait(answer.share, answer.step);
      await new Promise((done) => setTimeout(done, 600));
    }
  } catch (error) {
    if (turn === my.turn) drawPickedTrouble(key, t("리포트를 불러오지 못했습니다"), error.message);
  }
}

function openPicked(key, host) {
  const my = PICKED[key];
  my.host = host;
  if (!host.firstElementChild) {
    host.innerHTML = `
      <div class="report-bar">
        ${my.spans ? `<div class="segmented" role="group" aria-label="${t("리포트의 기간")}">${Object.entries(REPORT_SPANS).map(([name, word]) => `<button type="button" data-picked-span="${name}">${word}</button>`).join("")}</div>
        <form class="report-own" hidden><input type="date" name="from" required aria-label="${t("첫날")}" /><span>~</span><input type="date" name="to" required aria-label="${t("마지막 날")}" /><button class="primary-action" type="submit">${t("보기")}</button></form>` : ""}
        <div class="report-doings">
          <button class="ghost-action" type="button" data-picked-fresh>${t("다시 만들기")}</button>
          ${can("admin.manage") ? `<button class="ghost-action" type="button" data-report-mails>${t("표지와 메일")}</button>` : ""}
          <a class="ghost-action" data-picked-file download>Excel</a>
          <button class="primary-action" type="button" data-picked-print title="${t("인쇄 창에서 'PDF로 저장'을 고르면 파일이 됩니다.")}">${t("인쇄 · PDF")}</button>
        </div>
      </div>
      <div class="report-desk alone"><article class="report-paper" aria-live="off"></article></div>`;
  }
  if (my.data && Date.now() - my.taken < 1800000) {
    if (my.wide !== host.querySelector(".report-paper").clientWidth >= 600) drawPicked(key);
    return;
  }
  if (my.span !== "own") my.days = null; // Midnight may have passed.
  loadPicked(key);
}

Object.entries(PICKED).forEach(([key, my]) => {
  const start = { data: null, days: null, span: "", taken: 0, tips: [] };
  Object.assign(my, start, { turn: 0 });
  addReportKind(key, {
    name: my.name, about: my.about, icon: my.icon, open: (host) => openPicked(key, host),
    reset: () => {
      Object.assign(my, start, { turn: my.turn + 1 });
      if (my.host) my.host.innerHTML = "";
    },
    file: () => (my.data ? reportFile(my.title, my.spans ? reportSpanName(my.data.range) : my.data.range.end, my.data.cluster) : ""),
    foot: () => (my.data ? [my.data.cluster, my.title, my.spans ? reportSpanText(my.data.range) : reportDate(my.data.range.end)].filter(Boolean).join(" · ") : ""),
    draw: (wide) => { if (my.data && (wide ?? my.host.querySelector(".report-paper").clientWidth >= 600) !== my.wide) drawPicked(key, wide); }
  });
  const host = document.querySelector(`[data-report-kind="${key}"]`);
  host.addEventListener("click", ({ target }) => {
    const span = target.closest("[data-picked-span]")?.dataset.pickedSpan;
    if (span === "own" && my.days) {
      const form = host.querySelector(".report-own");
      [form.elements.from.value, form.elements.to.value] = my.days;
      form.elements.from.max = form.elements.to.max = my.today;
      my.span = "own";
      drawPickedBar(key);
      form.elements.from.focus();
    } else if (span && span !== "own" && (span !== my.span || !my.data)) {
      Object.assign(my, { span, days: null });
      loadPicked(key);
    }
    if (target.closest("[data-picked-fresh], [data-picked-again]")) loadPicked(key, true);
    if (target.closest("[data-picked-print]")) window.print();
  });
  host.addEventListener("submit", (event) => {
    event.preventDefault();
    my.days = [event.target.elements.from.value, event.target.elements.to.value];
    loadPicked(key);
  });
  tellReportDrawings(host, () => my.tips);
  document.addEventListener("reportcover", ({ detail }) => {
    if (!my.data) return;
    Object.keys(my.data.cover).forEach((name) => { my.data.cover[name] = detail[name]; });
    if (reportKind === key) drawPicked(key);
    else my.wide = null; // Its paper has no width while it is hidden. It is drawn when somebody comes back.
  });
});

window.addEventListener("resize", () => {
  const my = currentView === "report" && PICKED[reportKind];
  if (my && my.data && my.wide !== my.host.querySelector(".report-paper").clientWidth >= 600) drawPicked(reportKind);
});
