// When a rack loses its power, two hundred servers go off at once. In the lists that is one line that can be opened, not two hundred that push everything
// else away. Only the drawing does this: the counts, the messages, a search and the filters go on with every single one. Loaded after troubles.js.

const TOGETHER_FROM = 10;
const TOGETHER_WITHIN = 300; // Seconds between one beginning and the next. A report puts them together in the same way (incident.py).
const TOGETHER_NAMES = 5;
const togetherOpen = new Set(); // The ids of the rows whose line somebody opened. More of them may come while it is open.
const togetherNow = new Map(); // The rows behind each line, as they were drawn last.

// Rows of the list of troubles, with { id, together: [rows], … } in place of those that belong together.
function foldTroubles(rows) {
  const alike = new Map();
  rows.filter((row) => row.kind && !row.hurry).forEach((row) => {
    const key = `${row.kind} ${row.level} ${!!row.paused}`;
    alike.set(key, [...(alike.get(key) || []), row]);
  });
  const lines = new Map();
  alike.forEach((all) => {
    if (all.length < TOGETHER_FROM) return;
    const sorted = [...all].sort((a, b) => (a.since || 0) - (b.since || 0));
    let begin = 0;
    sorted.forEach((row, index) => {
      if (index + 1 < sorted.length && (sorted[index + 1].since || 0) - (row.since || 0) <= TOGETHER_WITHIN) return;
      const some = sorted.slice(begin, index + 1);
      begin = index + 1;
      if (some.length < TOGETHER_FROM) return;
      const line = togetherLine(some);
      some.forEach((one) => lines.set(one, line));
    });
  });
  const folded = [...new Set(rows.map((row) => lines.get(row) || row))];
  // What hit many at once stands first among those that are as bad. Where there is room for a few lines only, it is one of them.
  const first = (line) => folded.findIndex((other) => !other.hurry && other.level === line.level && !!other.paused === !!line.paused);
  return folded.map((line, index) => [line, line.together ? first(line) - 0.5 : index]).sort((a, b) => a[1] - b[1]).map(([line]) => line);
}

function togetherLine(some) {
  const [first] = some;
  const names = some.map((row) => shownName(row.server || "") || row.short || row.title).sort((a, b) => a.localeCompare(b, LOCALE, { numeric: true }));
  const taken = some.filter(({ takenBy }) => takenBy).length;
  return {
    id: `together ${first.id}`, together: some, level: first.level, paused: first.paused, since: first.since, sure: some.some(({ sure }) => sure !== false),
    title: t`${REPORT_TROUBLES[first.kind] || first.kind} ${some.length}건`,
    detail: names.slice(0, TOGETHER_NAMES).join(", ") + (some.length > TOGETHER_NAMES ? ` ${t`외 ${some.length - TOGETHER_NAMES}건`}` : ""),
    care: taken ? t`맡은 사람이 있는 장애 ${taken}건` : "", next: some.every(({ next }) => next === first.next) ? first.next : ""
  };
}

const isUnfolded = (line) => line.together.some(({ id }) => togetherOpen.has(id));
// With the rows of every line that is open below it.
const unfolded = (lines) => lines.flatMap((line) => (line.together && isUnfolded(line) ? [line, ...line.together.map((row) => ({ ...row, inside: true }))] : [line]));
// How many troubles stand in these lines. Those of an open one stand below it.
const howMany = (lines) => lines.reduce((sum, line) => sum + (line.together ? (isUnfolded(line) ? 0 : line.together.length) : 1), 0);

function togetherRow(line, place = "") {
  const open = isUnfolded(line);
  togetherNow.set(line.id, line.together);
  const tags = [line.paused && t("알림 멈춤"), line.care].filter(Boolean);
  const way = [whenTrouble(line), open ? t("접기") : t("하나씩 보기")].filter(Boolean).join(" · ");
  return `
    <div class="event ${line.level} ${line.paused ? "paused" : ""}">
      <span></span>
      <button type="button" class="event-text" id="${place}${escapeHtml(line.id)}" data-together="${escapeHtml(line.id)}" aria-expanded="${open}">
        <strong>${escapeHtml(line.title)}</strong>
        ${tags.map((tag) => `<b>${escapeHtml(tag)}</b>`).join("")}
        <small>${escapeHtml(line.detail)}</small>
        ${line.next ? `<small class="event-next">${escapeHtml(line.next)}</small>` : ""}
        <em>${escapeHtml(way)} ${open ? "⌃" : "⌄"}</em>
      </button>
    </div>`;
}

const troubleLines = (lines, place = "") => lines.map((line) => (line.together ? togetherRow(line, place) : troubleLine(line, place))).join("");

function pressTogether(id) {
  const rows = togetherNow.get(id) || [];
  if (rows.some((row) => togetherOpen.has(row.id))) {
    // A search or a filter shows only a part of a line. Closing the part closes the whole, or that would be open again as soon as the search is over.
    const ids = new Set(rows.map((row) => row.id));
    const whole = foldTroubles(troubleRows()).filter((line) => line.together?.some((row) => ids.has(row.id)));
    [...rows, ...whole.flatMap((line) => line.together)].forEach((row) => togetherOpen.delete(row.id));
  } else rows.forEach((row) => togetherOpen.add(row.id));
  drawTroubles();
}
