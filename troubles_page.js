// The page of the troubles: the pauses, what is wrong now, and what was. The rows of now are those of the overview (troubles.js), and what was is the
// list of the reports (incident.js), which moves here while this page is open. So there is one of each. Loaded after troubles.js and before app.js.

const TROUBLES_AT_ONCE = 40;
let troublesAll = false; // whether more of them than that are shown
let troublesListed = { keys: "", at: 0 }; // what was wrong when the list of what was came the last time

const onTroublesPage = () => currentView === "troubles";
// Whether the answers can be trusted is no trouble, and no filter may hide it.
const isAboutTheLook = (row) => row.id === "look" || row.level === "unknown";
const presentTroubles = () => troubleRows().filter((row) => isOpen(row) || row.paused || isAboutTheLook(row));

function openTroublesPage() {
  const { host } = REPORT_KINDS.get("incident");
  buildIncidents(host);
  element("troublesHost").append(element("incidentList"));
  element("incidentList").hidden = false;
  troublesListed = { keys: "", at: 0 };
  if (!careData.links) loadCare(); // The names of the switches and the UPS, for whoever pauses their alarms.
  drawTroublesPage();
}

function drawTroublesPage() {
  const { problems = [], pauses = [], unwatched = [] } = troubleAnswer || {};
  put("alarmTroubles", troubleSum ? careRow({
    tone: { quiet: "off", unknown: "off" }[troubleSum.level] || troubleSum.level, title: troubleSum.count ? t`지금 있는 장애 ${troubleSum.count}건` : troubleSum.title, detail: troubleSum.detail, go: ["view:troubles", t("장애 보기")]
  }) : "");
  put("unwatchedRows", unwatchedRows(unwatched));
  put("ownLimits", ownLimitRows());
  if (!onTroublesPage()) return;
  element("pauseAll").hidden = !mayCare() || pauses.some((pause) => !pause.server);
  if (!mayCare()) element("pauseForm").hidden = true;
  const planned = troubleRows().filter(({ id }) => id === "own planned");
  put("pauseRows", (troubleAnswer?.drill ? drillRow(troubleAnswer.drill) : "") + pauses.filter(({ plan }) => !plan).map(pausedRow).join("") + planned.map(({ title, detail }) => careRow({ tone: "off", title, detail, go: canOpen("nodes") && ["view:nodes", t("노드에서 보기")] })).join(""));
  // What has just ended belongs into the list of what was at once. The rest of it changes seldom.
  const keys = problems.map(({ key }) => key).sort().join("\n");
  if (arrived && (keys !== troublesListed.keys || Date.now() - troublesListed.at > 60000)) {
    troublesListed = { keys, at: Date.now() };
    loadIncidents();
  }
  drawIncidentRows();
}

function troublesNow() {
  const rows = presentTroubles().filter((row) => isAboutTheLook(row) || isSought({ kind: row.kind, server: row.server, urgent: row.level === "bad" }, () => [
    row.title, row.detail, row.raw, row.server, shownName(row.server || ""), REPORT_TROUBLES[row.kind], row.takenBy, ...(row.names || [])
  ]));
  const lines = unfolded(foldTroubles(rows));
  const shown = troublesAll ? lines : lines.slice(0, TROUBLES_AT_ONCE);
  const none = incidentIsSearched() ? { tone: "off", title: t("찾는 장애가 없습니다"), detail: t("지금 있는 장애 가운데에는 없습니다.") } : { tone: "ok", title: t("지금은 장애가 없습니다"), detail: troubleSum?.detail || "" };
  return `<h2>${t("지금 있는 장애")} <span>${rows.filter(isOpen).length}</span></h2>${troubleLines(shown, "page ") || careRow(none)}
    ${lines.length > shown.length ? `<button class="more-events" type="button" id="troublesAll">${t`나머지 ${howMany(lines.slice(TROUBLES_AT_ONCE))}건 보기`}</button>` : ""}
    ${troubleSaid ? `<p class="form-error" role="alert">${escapeHtml(troubleSaid)}</p>` : ""}`;
}

element("troublesHost").addEventListener("click", (event) => {
  const button = event.target.closest("#troublesNow button");
  if (!button) return;
  if (button.id === "troublesAll") {
    troublesAll = true;
    drawIncidentRows();
  } else if (button.dataset.pause) openPause(button.dataset.pause);
  else pressTrouble(event);
});
