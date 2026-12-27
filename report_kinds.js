// The kinds of reports, and the row of buttons above them. Each kind stands on a sheet of its own and lives in a file of its own,
// which puts itself in here. Loaded before report.js, which is the first of them.

const REPORT_KINDS = new Map();
let reportKind = "whole";
let reportTitle = "";

/* name, about: the words of its button. about may be a function, where the words depend on the cluster. icon: what is inside the <svg>.
   open(host): somebody chose it, or came back to it. host is the element that belongs to it, empty at first.
   reset(): somebody else signed in, so nothing of the one before may stay.
   file(): the name of the PDF, "" while there is nothing to print. foot(): what stands at the foot of every page.
   draw(wide): wide is true for the printer, and missing when the page is to look as before.
   coverless: the first page is one like the others, with a foot. */
function addReportKind(key, { name, about, icon, open, reset = () => {}, file = () => "", foot = () => "", draw = () => {}, coverless = false }) {
  const view = document.querySelector('[data-view-panel="report"]');
  let host = view.querySelector(`[data-report-kind="${key}"]`);
  if (!host) {
    host = document.createElement("div");
    host.dataset.reportKind = key;
    host.hidden = true;
    view.append(host);
  }
  REPORT_KINDS.set(key, { name, about, icon, open, reset, file, foot, draw, coverless, host });
}

function drawReportKinds() {
  const row = document.getElementById("reportKinds");
  row.hidden = REPORT_KINDS.size < 2;
  row.innerHTML = [...REPORT_KINDS].map(([key, { name, about, icon }]) => `
    <button type="button" data-kind="${key}" aria-pressed="${key === reportKind}"><svg class="icon" viewBox="0 0 24 24" aria-hidden="true">${icon}</svg><span><strong>${name}</strong><small>${typeof about === "function" ? about() : about}</small></span></button>`).join("");
  REPORT_KINDS.forEach(({ host }, key) => { host.hidden = key !== reportKind; });
}

// Also for links from other screens: openView("report") first, then this.
function openReportKind(key = reportKind) {
  reportKind = REPORT_KINDS.has(key) ? key : "whole";
  drawReportKinds();
  const { open, host } = REPORT_KINDS.get(reportKind);
  open(host);
  showReportPages(currentView === "report");
  tellAddress();
}

function resetReportKinds() {
  REPORT_KINDS.forEach(({ reset }) => reset());
  reportKind = "whole";
}

document.getElementById("reportKinds").addEventListener("click", ({ target }) => {
  const key = target.closest("button")?.dataset.kind;
  if (!key || key === reportKind) return;
  openReportKind(key);
  document.querySelector(`#reportKinds [data-kind="${key}"]`).focus();
});

// The numbers of the pages, and what stands at the foot of each. Only this screen wants them, so the rule comes and goes with it.
function showReportPages(on) {
  let sheet = document.getElementById("reportPages");
  if (!sheet) {
    sheet = document.createElement("style");
    sheet.id = "reportPages";
    document.head.append(sheet);
  }
  const foot = on ? REPORT_KINDS.get(reportKind)?.foot() : "";
  const quoted = (text) => `"${text.replace(/["\\<\n\r]/g, (letter) => `\\${letter.charCodeAt(0).toString(16)} `)}"`;
  const look = "font: 8pt 'Malgun Gothic', 'Noto Sans KR', sans-serif; color: #5d6b7a; vertical-align: top; padding-top: 4mm;";
  sheet.textContent = foot ? `
    @page { size: A4; margin: 15mm 15mm 17mm; @bottom-left { content: ${quoted(foot)}; ${look} } @bottom-right { content: counter(page) " / " counter(pages); ${look} } }
    ${REPORT_KINDS.get(reportKind).coverless ? "" : "@page :first { @bottom-left { content: none; } @bottom-right { content: none; } }"}` : "";
}

// Without what no name of a file may have.
const reportFile = (...words) => `D-aquila ${words.filter(Boolean).join(" ")}`.replace(/[\\/:*?"<>|]/g, " ");

window.addEventListener("beforeprint", () => {
  const kind = currentView === "report" && REPORT_KINDS.get(reportKind);
  const name = kind && kind.file();
  if (!name) return;
  reportTitle = document.title;
  document.title = name; // The browser takes it as the name of the PDF.
  kind.draw(true);
});
window.addEventListener("afterprint", () => {
  if (!reportTitle) return;
  document.title = reportTitle;
  reportTitle = "";
  REPORT_KINDS.get(reportKind).draw();
});
