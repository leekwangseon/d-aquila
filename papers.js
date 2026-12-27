// Papers that are kept with a number and stay as they are: the inspections and the papers of a handover. Loaded before both, after report.js.

// The clock of the servers counts, not the one of the reader.
function paperTime(seconds, zone) {
  if (!Number.isFinite(seconds)) return "–";
  const how = { year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23" };
  try {
    return new Date(seconds * 1000).toLocaleString(LOCALE, { ...how, timeZone: zone || undefined });
  } catch (error) {
    return new Date(seconds * 1000).toLocaleString(LOCALE, how); // A zone that this browser does not know.
  }
}

const paperNumber = (number) => t`제${number}호`;

// The top of a report that needs no cover page. rows: [name, value], without a value the row is not there. logo: a picture as a data: address.
function reportHead(title, under, rows, logo = "") {
  return `
    <header class="report-head">
      ${logo ? `<img class="paper-logo" src="${escapeHtml(logo)}" alt="" />` : ""}
      <h1>${title}</h1><p>${escapeHtml(under)}</p>
      <dl>${rows.filter(([, value]) => value).map(([name, value]) => `<div><dt>${name}</dt><dd>${escapeHtml(value)}</dd></div>`).join("")}</dl>
    </header>`;
}

// What stands on the head of a paper that was kept.
const paperRows = ({ number, kept, kept_by: by, zone }) => (number ? [[t("문서 번호"), paperNumber(number)], [t("보관"), [paperTime(kept, zone), by].filter(Boolean).join(" · ")]] : []);

// Where people sign. A paper that was kept has the name as it was typed, and a new one has a field for it.
const paperSigner = (key, name, value, fixed) => `
  <div><span>${name}</span>${fixed ? "" : `<input name="${key}" maxlength="60" autocomplete="off" value="${escapeHtml(value)}" aria-label="${name}" />`}<b${fixed ? "" : ' class="print-only"'}>${escapeHtml(value)}</b><i>${t("서명", "sign")}</i><i>${t("날짜")}</i></div>`;

function paperRemark(value, fixed, title = t("의견")) {
  if (fixed && !value) return "";
  return `
    <section class="report-part check-remark">
      <h3>${title}</h3>
      ${fixed ? `<p class="paper-text">${escapeHtml(value)}</p>` : `
        <textarea name="remark" rows="3" maxlength="2000" aria-label="${title}" placeholder="${t("덧붙일 말이 있으면 적으세요. 비워 두면 손으로 적을 자리가 인쇄됩니다.")}">${escapeHtml(value)}</textarea>
        <p class="print-only">${escapeHtml(value)}</p>`}
    </section>`;
}

/* The papers of one kind below the one that is open. host: the element for the list. columns: like those of reportTable(), behind the number. */
async function drawKeptPapers(host, kind, title, columns) {
  try {
    const { rows, zone } = await apiGet(`/api/papers/${kind}`);
    host.hidden = !rows.length;
    host.innerHTML = rows.length ? `<h2>${title}</h2>${reportTable([
      [t("번호"), (row) => `<button class="ghost-action" type="button" data-paper="${row.number}">${paperNumber(row.number)}</button>`],
      ...columns.map(([name, cell, look]) => [name, (row) => cell(row, zone), look])
    ], rows, { most: Infinity })}` : "";
  } catch (error) {
    host.hidden = false;
    host.innerHTML = `<h2>${title}</h2><p>${escapeHtml(error.message)}</p>`;
  }
}
