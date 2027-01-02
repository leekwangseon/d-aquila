// The screen "리포트": a document for people who know no Linux, on a sheet of paper, as it comes out of the printer.
// /api/report sends codes and numbers, the sentences are all here. What nobody knows is null, and is never drawn as zero.
// Loaded before app.js, like racks.js.

const REPORT_ROWS = 30; // More rows of a table stay behind a button, and out of the print.
const REPORT_SPANS = { last: t("지난달"), now: t("이번 달"), week: t("지난 7일", "span"), quarter: t("지난 3개월"), year: t("올해"), lastyear: t("지난해"), own: t("직접 고르기") };
const REPORT_STEPS = { waiting: t("차례를 기다리고 있습니다"), servers: t("서버의 기록을 읽고 있습니다"), before: t("앞 기간의 기록을 읽고 있습니다"), jobs: t("작업을 세고 있습니다"), now: t("장비를 살펴보고 있습니다"), done: t("거의 다 되었습니다") };
const REPORT_LIGHTS = {
  good: ["ok", t("클러스터가 문제없이 돌아갔습니다."), t("급히 할 일은 없습니다.")],
  warn: ["warn", t("대체로 잘 돌아갔지만 살펴볼 것이 있습니다."), t("아래의 것을 살펴보세요.")],
  bad: ["bad", t("바로 확인할 것이 있습니다."), t("아래의 것을 먼저 해결하세요.")]
};
const REPORT_REASONS = {
  "disk.failed": t("고장 난 디스크", "reason"), "part.bad": t("고장 난 부품"), "node.down": t("꺼져 있는 서버"), "storage.full": t("거의 다 찬 저장 공간"), "storage.soon": t("많이 찬 저장 공간"), "storage.grows": t("빨리 차는 저장 공간"), "storage.part": t("일부가 끊긴 저장소"), "storage.back": t("연결을 되찾고 있는 저장소"),
  "disk.warn": t("이상 징후가 있는 디스크"), "disk.hidden": t("볼 수 없는 디스크", "reason"), "pool.damaged": t("손상된 데이터가 있는 디스크 그룹"), "pool.mended": t("잘못된 데이터가 나온 디스크 그룹"), "part.warn": t("주의가 필요한 부품"), "node.often": t("자주 멈추는 서버"), "node.drained": t("점검 상태로 남은 노드"), "gpu.hot": t("뜨거워지는 GPU"), "gpu.failed": t("고장 난 GPU"), "room.hot": t("더웠던 서버실"), "link.down": t("끊긴 네트워크 연결"),
  "memory.failed": t("고장 난 메모리"), "memory.wrong": t("이상 징후가 있는 메모리"), "link.errors": t("오류가 나는 네트워크 연결"),
  "gear.down": t("응답이 없는 스위치·전원 장치"), "gear.bad": t("고장을 알린 스위치·전원 장치"), "gear.warn": t("주의가 필요한 스위치·전원 장치"), "ups.old": t("교체할 때가 된 UPS 배터리"), "ups.cuts": t("잦은 정전"), "ups.full": t("부하가 높은 UPS"), "pdu.full": t("한계에 가까운 랙 전원"),
  "folder.missing": t("빠진 폴더"), "server.restarted": t("저절로 다시 켜지는 서버"), "service.failed": t("멈춘 서비스"), "memory.out": t("메모리가 모자라는 서버"),
  "service.down": t("응답하지 않는 서비스"), "service.certificate": t("인증서가 곧 끝나는 서비스"), "task.bad": t("끝나지 않은 정기 작업"),
  "warranty.over": t("보증이 끝난 장비"), "alarms.none": t("받는 사람이 없는 장애 알림"), availability: t("낮은 가동률")
};
const REPORT_URGENT = { now: ["bad", t("바로")], soon: ["warn", t("곧")], plan: ["todo", t("계획")] };
const REPORT_TROUBLES = {
  "node.down": t("서버 꺼짐"), "node.drain": t("점검 상태"), "slurm.down": t("Slurm 응답 없음"), "gpu.hot": t("GPU 과열"), "disk.full": t("저장 공간 부족"),
  "disk.failed": t("디스크 고장과 이상 징후"), "part.failed": t("부품 고장"), "storage.down": t("저장소 끊김"), "target.down": t("측정 중단"), "aquila.off": t("D-aquila 서버 꺼짐"),
  "service.failed": t("서버의 서비스 멈춤"), "server.restarted": t("저절로 다시 켜짐"), "memory.out": t("메모리 부족"),
  "server.down": t("서버 응답 없음"), "gpu.failed": t("GPU 고장"), "room.hot": t("더운 서버실"), "rack.power": t("거의 찬 랙 전력"), "link.down": t("네트워크 연결 끊김"), "ups.power": t("정전과 UPS 이상"), "gear.failed": t("스위치·전원 장치 고장"), "gear.down": t("스위치·전원 장치 응답 없음"), "clock.wrong": t("틀린 서버 시계"),
  "service.down": t("감시하는 서비스 이상"), "service.certificate": t("서비스 인증서 기간이 끝남"), "kube.down": t("쿠버네티스를 볼 수 없음"), "kube.node": t("쿠버네티스 노드의 이상"), "kube.pod": t("쿠버네티스 파드의 이상"), "task.late": t("정기 작업 소식 없음"), "task.failed": t("정기 작업 실패"), "aquila.trouble": t("D-aquila 자체의 문제"),
  "cluster.silent": t("다른 클러스터의 소식 끊김"), "cluster.problem": t("다른 클러스터의 장애")
};
const REPORT_OUTCOMES = [["done", t("성공"), TONE.completed], ["failed", t("실패"), TONE.failed], ["timeout", t("제한 시간 초과"), "#f0a30a"], ["memory", t("메모리 부족"), "#7a55d6"], ["cancelled", t("취소", "state"), "#a3adb8"]];
const REPORT_DISKS = {
  failed: ["bad", t("고장")], "failed-already": ["bad", t("처음 볼 때 이미 고장")], warn: ["warn", t("이상 징후")], "warn-already": ["warn", t("처음 볼 때 이미 이상 징후")],
  replaced: ["ok", t("교체됨")], "taken-out": ["off", t("빼냄")], well: ["ok", t("다시 정상")], rebuild: ["warn", t("복구 중")]
};
const REPORT_POOLS = {
  damaged: ["bad", t("손상된 데이터 있음")], repaired: ["warn", t("잘못된 데이터를 고침")], differs: ["warn", t("맞지 않는 데이터 있음")],
  unchecked: ["off", t("60일 넘게 검사 안 함")], ok: ["ok", t("정상")], unknown: ["off", t("모름")]
};
const REPORT_SERVICES = { ok: ["ok", t("정상")], bad: ["bad", t("문제 있음")], late: ["bad", t("늦음")], failed: ["bad", t("실패")], new: ["off", t("모름")] };
const REPORT_DEVICES = { bad: ["bad", t("문제 있음")], warn: ["warn", t("주의")], ok: ["ok", t("정상")], note: ["todo", t("참고")] };
const REPORT_ROOM = { enough: ["ok", t("넉넉함")], tight: ["warn", t("빠듯함")], short: ["bad", t("모자람")], unknown: ["off", t("모름")] };
const REPORT_LEVELS = { bad: ["bad", t("고장")], warn: ["warn", t("주의")], info: ["off", t("정보")] };
const REPORT_PARTS = {
  fan: t("팬", "one"), power: t("전원 장치", "one"), memory: t("메모리"), processor: "CPU", disk: t("디스크"), temperature: t("온도"), battery: t("배터리", "one"), network: t("네트워크"), card: t("확장 카드"), other: t("그 밖의 부품")
};
const REPORT_CHANGED = { cores: t("CPU 코어 수"), memory_mb: t("메모리"), gpus: t("GPU 수"), kernel: t("커널"), os: t("운영체제"), nvidia_driver: t("GPU 드라이버"), slurm: "Slurm", bios: "BIOS", bmc: "BMC" };
// Why something is not in the report. Every code of missing() in backend/report.py has its sentence here.
const REPORT_MISSING = {
  "ledger-broken": ({ why }) => t`기록을 저장하지 못한 때가 있어서 빠진 값이 있을 수 있습니다: ${fromServer(why)}`,
  "nothing-yet": () => t("이 기간에는 서버를 지켜본 기록이 없습니다."),
  "known-later": ({ since }) => t`${reportDate(since)}부터 기록이 있습니다. 그 전은 알 수 없습니다.`,
  "little-time": ({ percent }) => t`서버를 지켜본 시간이 이 기간의 ${percent}%뿐이어서, 가동률과 장애는 지켜본 동안의 것만 나옵니다.`,
  "silent-slurm": ({ hours }) => t`Slurm이 응답하지 않은 ${reportNumber(hours, 1)}시간은 어느 계산 노드도 쓸 수 없던 시간으로 셉니다.`,
  "no-accounting": ({ why }) => `${t("Slurm이 끝난 작업을 기록하지 않아서(accounting 없음) 작업에 대해서는 알 수 없습니다.")}${why ? ` (${fromServer(why)})` : ""}`,
  "no-jobs": () => t("이 기간의 작업 기록이 없습니다."),
  "day-not-over": () => t("작업은 하루가 끝난 뒤에 셉니다. 내일부터 보입니다."),
  "some-days": ({ known, of }) => t`${of}일 가운데 ${known}일의 작업만 기록이 있습니다.`,
  "no-numbers": () => t("CPU와 메모리 사용률을 잰 기록이 없습니다."),
  "no-gpu-numbers": () => t("GPU 사용률을 잰 기록이 없습니다. GPU 서버에 GPU 측정 프로그램이 있어야 잴 수 있습니다."),
  "no-gpus": () => t("이 클러스터에는 GPU가 없습니다."),
  "some-servers": ({ known, of }) => t`CPU와 메모리 사용률은 서버 ${of}대 가운데 ${known}대에서만 쟀습니다. 평균도 그 서버들의 것입니다.`,
  "some-gpus": ({ known, of }) => t`GPU 사용률은 GPU 서버 ${of}대 가운데 ${known}대에서만 쟀습니다. 평균도 그 서버들의 것입니다.`,
  "no-storage": () => t("저장 공간을 잰 기록이 없습니다."),
  "too-few-days": ({ least }) => t`저장 공간이 차는 속도는 ${least}일이 지나야 알 수 있습니다.`,
  "no-disks": () => t("디스크 하나하나의 상태는 알 수 없습니다. 서버에 측정 프로그램이나 관리 보드(BMC)의 계정이 있어야 합니다."),
  "disks-later": ({ since }) => t`디스크가 고장 나거나 바뀐 일은 ${reportDate(since)}부터 알 수 있습니다.`,
  "hidden-disks": ({ count, names }) => t`서버 ${count}대에는 RAID 컨트롤러 뒤에 있어서 볼 수 없는 디스크가 있습니다. 그 디스크는 이 리포트에 없습니다: ${fromServer(names)}`,
  "no-watts": () => t("전력을 잰 기록이 없습니다. 서버의 관리 보드(BMC)나 전력계가 있어야 잴 수 있습니다."),
  "only-gpus": () => t("서버 전체의 전력을 알 수 없어서 GPU의 전력만 더했습니다. 실제로는 더 많이 씁니다."),
  "some-meters": ({ known, of }) => t`전력을 재는 서버는 ${of}대 가운데 ${known}대뿐입니다. 실제로는 더 많이 씁니다.`,
  "meters-later": () => t("서버의 전력을 모두 재지 못한 달에는, 모든 GPU가 쓴 전력이 더 많은 시간에 대신 GPU의 전력을 더했습니다. 그달에는 실제로 더 많이 썼습니다."),
  "some-meters-gpus": ({ known, of }) => t`전력을 재는 서버는 ${of}대 가운데 ${known}대뿐이라서, 모든 GPU가 쓴 전력이 그보다 많은 시간에는 대신 GPU의 전력을 더했습니다. 실제로는 더 많이 씁니다.`,
  "some-hours": ({ known, of }) => t`${of}시간 가운데 ${known}시간만 전력을 쟀습니다. 재지 못한 시간은 더하지 않았습니다.`,
  "services-later": ({ since }) => t`서비스와 정기 작업의 기록은 ${reportDate(since)}부터 있습니다.`,
  "devices-later": ({ since }) => t`스위치와 전원 장치의 기록은 ${reportDate(since)}부터 있습니다.`,
  "no-parts": () => t("팬, 전원 장치, 메모리 같은 부품의 상태를 알 수 없습니다. 서버의 관리 보드(BMC)의 계정이 있어야 합니다."),
  "long-ago": () => t("디스크와 부품의 상태는 지금 것만 알 수 있어서, 오래전 기간의 리포트에는 적지 않습니다."),
  "as-of-today": () => t("장비 목록은 리포트를 만든 날의 것입니다."),
  "no-sizes": () => t("서버의 CPU 코어 수나 메모리 크기를 알 수 없습니다."),
  "some-sizes": ({ known, of }) => t`CPU 코어와 메모리의 합은 서버 ${of}대 가운데 크기를 아는 ${known}대의 것입니다.`
};
const REPORT_WEEK = [t("월요일"), t("화요일"), t("수요일"), t("목요일"), t("금요일"), t("토요일"), t("일요일")];

let reportSettings = null; // the cover, the price, the mail, and which days the last month has
let reportData = null;
let reportSpan = ""; // Nobody chose one yet.
let reportDays = null; // [first, last]
let reportTurn = 0; // An answer to an older question comes too late.
let reportTaken = 0;
let reportWide = true;
let reportTips = [];
let reportPeople = [];
// How often each kind can go out by mail. backend/report_mail.py knows the same.
const REPORT_MAILS = { whole: ["week", "month"], check: ["day", "week", "month"], devices: ["month"], usage: ["week", "month"] };
const REPORT_RHYTHMS = { off: t("안 보냄"), day: t("매일"), week: t("매주 월요일"), month: t("매달 1일") };
const reportLeftOut = new Set();
const reportDrafts = new Map(); // what somebody typed and did not save yet, by the days it is about
const reportDraftOf = new Map(); // which opinion stood there when they began

// --- words and numbers ----------------------------------------------------------------------------

const reportNumber = (value, digits = 0) => (Number.isFinite(value) ? value.toLocaleString(LOCALE, { maximumFractionDigits: digits }) : "–");
const reportPercent = (value, digits = 1) => (Number.isFinite(value) ? `${reportNumber(value, digits)}%` : "–");
const reportMoment = (day) => new Date(`${day}T00:00:00Z`);
const dayPlus = (day, days) => new Date(reportMoment(day).getTime() + days * 86400000).toISOString().slice(0, 10);
const isKnown = (value) => value !== null && value !== undefined;

function reportSays(day, how) {
  const date = reportMoment(day);
  return Number.isNaN(date.getTime()) ? String(day) : date.toLocaleDateString(LOCALE, { ...how, timeZone: "UTC" });
}

const reportDate = (day) => reportSays(day, { year: "numeric", month: "long", day: "numeric" });
const reportShortDay = (day) => (LANGUAGE === "ko" ? `${Number(day.slice(5, 7))}/${Number(day.slice(8))}` : reportSays(day, { month: "short", day: "numeric" }));
const reportMonth = (day) => (LANGUAGE === "ko" ? t`${Number(day.slice(5, 7))}월` : reportSays(day, { month: "short" }));

// A report over the turn of a year writes the year everywhere.
const reportTurns = () => Boolean(reportData) && reportData.range.begin.slice(0, 4) !== reportData.range.end.slice(0, 4);

// The clock of the servers counts, not the one of the reader.
function reportTime(seconds, withYear = reportTurns()) {
  if (!Number.isFinite(seconds)) return "–";
  const how = { year: withYear ? "numeric" : undefined, month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hourCycle: "h23" };
  try {
    return new Date(seconds * 1000).toLocaleString(LOCALE, { ...how, timeZone: reportData?.range.zone || undefined });
  } catch (error) {
    return new Date(seconds * 1000).toLocaleString(LOCALE, how); // A zone that this browser does not know.
  }
}

function reportLasted(seconds) {
  if (!Number.isFinite(seconds)) return "–";
  if (seconds < 5400) return t`${Math.max(1, Math.round(seconds / 60))}분`;
  const hours = seconds / 3600;
  return hours < 48 ? t`${reportNumber(hours, hours < 10 ? 1 : 0)}시간` : t`${reportNumber(hours / 24, hours < 240 ? 1 : 0)}일`;
}

const reportBytes = (value) => (Number.isFinite(value) ? `${value < 0 ? "−" : ""}${formatBytes(Math.abs(value))}` : "–");
const reportServer = (name) => escapeHtml(shownName(String(name ?? "")));

// A name or a reason can be ten thousand letters long. The Excel file has more of it.
function reportCut(value) {
  if (typeof value === "string") return value.length > 300 ? `${value.slice(0, 299)}…` : value;
  if (Array.isArray(value)) return value.map(reportCut);
  return value && typeof value === "object" ? Object.fromEntries(Object.entries(value).map(([key, item]) => [key, reportCut(item)])) : value;
}

// cpu01, cpu02, cpu03 and gpu01 become "cpu01–03, gpu01".
function reportNames(names) {
  const runs = [];
  [...new Set(names.map((name) => shownName(String(name))))].sort(Charts.byName.compare).forEach((name) => {
    const [, front, number] = /^(.*?)(\d+)$/.exec(name) || [null, name, ""];
    const last = runs[runs.length - 1];
    if (number && last?.number && last.front === front && last.number.length === number.length && Number(number) === Number(last.number) + 1) Object.assign(last, { number, last: name, count: last.count + 1 });
    else runs.push({ first: name, last: name, front, number, count: 1 });
  });
  return runs.map(({ first, last, number, count }) => (count > 2 ? `${first}–${number}` : count === 2 ? `${first}, ${last}` : first)).join(", ");
}

// The maker without the legal form of its company.
const reportModel = (row) => [row.vendor, row.model].filter(Boolean).join(" ").replace(/\b(Inc\.?|Corporation|Co\.,? Ltd\.?)\s*/g, "");

// The names of servers that share a line, and how many they are.
const reportGroup = (names) => `${escapeHtml(reportNames(names))}${names.length > 1 ? ` <small>${t`${names.length}대`}</small>` : ""}`;

const reportSign = ([tone, word]) => `<span class="report-sign ${tone}"><i></i>${escapeHtml(word)}</span>`;
const isWholeMonth = ({ begin, end }) => begin.slice(8) === "01" && dayPlus(end, 1).slice(8) === "01" && begin.slice(0, 7) === end.slice(0, 7);
const isWholeYear = ({ begin, end }) => begin.slice(4) === "-01-01" && end === `${begin.slice(0, 4)}-12-31`;
const reportSpanName = (range) => (isWholeMonth(range) ? range.begin.slice(0, 7) : isWholeYear(range) ? range.begin.slice(0, 4) : `${range.begin} ~ ${range.end}`); // In the name of a file.
const reportSpanText = (range) => (isWholeMonth(range) ? reportSays(range.begin, { year: "numeric", month: "long" }) : isWholeYear(range) ? reportSays(range.begin, { year: "numeric" }) : range.begin === range.end ? reportDate(range.begin) : `${reportDate(range.begin)} ~ ${reportDate(range.end)}`);

// --- pieces of the document -----------------------------------------------------------------------

// columns: [heading, what stands in the cell (HTML), "number" | "wide" | ""]. Only the first rows are shown and printed.
function reportTable(columns, rows, { most = REPORT_ROWS } = {}) {
  if (!rows.length) return "";
  const more = rows.length - most;
  // A short text stays on one line. One that is long all the same may break, so that the table stays on the paper.
  const field = (html, kind) => `<td class="${kind || (String(html).replace(/<[^>]*>/g, "").length > 40 ? "wide" : "")}">${html}</td>`;
  const row = (item, index) => `<tr${index >= most ? ' class="beyond"' : ""}>${columns.map(([, cell, kind = ""]) => field(cell(item, index) ?? "–", kind)).join("")}</tr>`;
  return `
    <div class="report-table${rows.length <= 8 ? " short" : ""}"><div class="table-wrap"><table>
      <thead><tr>${columns.map(([title, , kind = ""]) => `<th scope="col" class="${kind}">${title}</th>`).join("")}</tr></thead>
      <tbody>${rows.map(row).join("")}</tbody></table></div>
      ${more > 0 ? `<p class="report-more"><span>${t`${more}개가 더 있습니다. 모두 Excel 파일에 있습니다.`}</span><button class="ghost-action" type="button" data-report-more>${t`나머지 ${more}개 보기`}</button></p>` : ""}
    </div>`;
}

const reportFacts = (facts) => `<dl class="report-facts">${facts.filter(Boolean).map(([name, value, note]) => `<div><dt>${name}</dt><dd>${value}${note ? `<small>${note}</small>` : ""}</dd></div>`).join("")}</dl>`;
const reportPart = (title, body, note = "") => (body ? `<div class="report-part"><h3>${title}</h3>${note ? `<p class="report-note">${note}</p>` : ""}${body}</div>` : "");
const reportPair = (...parts) => (parts.filter(Boolean).length ? `<div class="report-pair">${parts.filter(Boolean).join("")}</div>` : "");
const reportSay = (...sentences) => `<p class="report-say">${sentences.filter(Boolean).join(" ")}</p>`;

function reportGaps(chapter) {
  const rows = reportData.missing.filter((row) => row.chapter === chapter && REPORT_MISSING[row.code]);
  return rows.map((row) => `<p class="report-gap">${escapeHtml(REPORT_MISSING[row.code](row))}</p>`).join("");
}

// --- drawings: SVG, so that they are sharp on paper -------------------------------------------------

const paperWidth = (half) => (!reportWide ? 320 : half ? 334 : 700);
const at = (number) => Math.round(number * 10) / 10;

// tell(x, y) says what is there: [title, rows of the small box, x of the line that shows the place].
function reportDrawing(wide, tall, body, label, tell) {
  const index = tell ? reportTips.push(tell) - 1 : "";
  return `<svg class="report-drawing" viewBox="0 0 ${wide} ${tall}" role="img" aria-label="${escapeHtml(label)}" data-tell="${index}">${body}<line class="report-here" y1="0" y2="${tall}" x1="-9" x2="-9"/></svg>`;
}

const reportLegend = (lines) => (lines.length < 2 ? "" : `<div class="report-legend">${lines.map(({ name, tone, dash, area }) => `<span><svg viewBox="0 0 24 10" aria-hidden="true">${area ? `<rect width="24" height="10" fill="${tone}" fill-opacity="0.35"/>` : ""}<path d="M0 ${area ? 1 : 5}h24" stroke="${tone}" stroke-width="2.200" ${dash ? `stroke-dasharray="${dash}"` : ""}/></svg>${name}</span>`).join("")}</div>`);

// More days than have room next to each other become weeks. A mean, so that a week that is cut off does not look low.
function reportWeeks(days) {
  const size = days.length > 120 ? 7 : 1;
  const starts = days.filter((_, index) => index % size === 0);
  const parts = (values) => starts.map((_, index) => values.slice(index * size, (index + 1) * size).filter(Number.isFinite));
  return { size, starts, mean: (values) => parts(values).map((part) => (part.length ? part.reduce((sum, value) => sum + value, 0) / part.length : null)) };
}

function reportScale(most) {
  const rough = (most || 1) / 4;
  const power = 10 ** Math.floor(Math.log10(rough));
  const step = [1, 2, 2.5, 5, 10].map((factor) => factor * power).find((size) => size * 4 >= most * 0.999);
  return { step, top: Math.ceil((most || 1) / step - 0.001) * step };
}

// Which days have their name below a drawing.
function reportDayMarks(days, size, wide) {
  const room = Math.max(3, Math.floor(wide / 62));
  if (days.length * size > 95) {
    const firsts = days.map((day, index) => [day, index]).filter(([day, index]) => index && day.slice(0, 7) !== days[index - 1].slice(0, 7));
    const every = Math.ceil(firsts.length / room);
    return firsts.filter((_, index) => index % every === 0).map(([day, index]) => [index, reportMonth(day)]);
  }
  const every = [1, 2, 5, 7, 10, 14, 21, 28].find((number) => days.length / number <= room) || 28;
  return days.map((day, index) => [index, reportShortDay(day)]).filter(([index]) => index % every === 0 && index <= days.length - every / 2);
}

function reportFrame(days, size, wide, tall, scale, unit, digits) {
  const frame = { left: 36, right: 6, top: 8, bottom: 18 };
  if (scale.step < 1) digits = Math.max(digits, 1 + Math.ceil(-Math.log10(scale.step))); // Otherwise 0.02 and 0.04 are both "0".
  frame.across = wide - frame.left - frame.right;
  frame.down = tall - frame.top - frame.bottom;
  frame.y = (value) => at(frame.top + frame.down * (1 - value / scale.top));
  const ticks = Array.from({ length: Math.round(scale.top / scale.step) + 1 }, (_, index) => index * scale.step);
  frame.back = ticks.map((value) => `<path class="${value ? "grid" : "axis"}" d="M${frame.left} ${frame.y(value)}H${wide - frame.right}"/><text x="${frame.left - 5}" y="${frame.y(value) + 3.5}" text-anchor="end">${reportNumber(value, digits)}${unit}</text>`).join("");
  // The first day keeps clear of the "0%" to its left.
  frame.marks = (place) => reportDayMarks(days, size, frame.across).map(([index, text]) => `<text x="${at(Math.min(Math.max(place(index), frame.left - 2 + text.length * 3.2), wide - text.length * 3.2))}" y="${tall - 4}" text-anchor="middle">${text}</text>`).join("");
  return frame;
}

const reportDayTitle = (day, size) => (size > 1 ? t`${reportShortDay(day)}부터 ${size}일 동안의 평균` : `${reportShortDay(day)} (${reportSays(day, { weekday: "short" })})`);

// lines: [{name, tone, values, dash, area}], a value for each day or null.
function reportLines(days, lines, { half = false, tall = 160, unit = "%", top, digits = 1, label = "" } = {}) {
  const { size, starts, mean } = reportWeeks(days);
  const drawn = lines.map((line) => ({ ...line, values: mean(line.values) })).filter(({ values }) => values.some(Number.isFinite));
  if (!drawn.length) return "";
  const wide = paperWidth(half);
  const scale = reportScale(top || Math.max(...drawn.flatMap(({ values }) => values.filter(Number.isFinite))));
  const frame = reportFrame(starts, size, wide, tall, scale, unit, 1);
  const x = (index) => at(frame.left + (starts.length < 2 ? frame.across / 2 : (index / (starts.length - 1)) * frame.across));
  const paths = drawn.map(({ values, tone, dash, area }) => {
    const pieces = [];
    values.forEach((value, index) => {
      if (!Number.isFinite(value)) return;
      if (index && Number.isFinite(values[index - 1])) pieces[pieces.length - 1].push(index);
      else pieces.push([index]);
    });
    return pieces.map((piece) => {
      const line = piece.map((index, place) => `${place ? "L" : "M"}${x(index)} ${frame.y(values[index])}`).join("");
      if (piece.length === 1) return `<circle cx="${x(piece[0])}" cy="${frame.y(values[piece[0]])}" r="2.500" fill="${tone}"/>`;
      const below = area ? `<path d="${line}L${x(piece[piece.length - 1])} ${frame.y(0)}L${x(piece[0])} ${frame.y(0)}Z" fill="${tone}" fill-opacity="0.22"/>` : "";
      return `${below}<path d="${line}" fill="none" stroke="${tone}" stroke-width="2" stroke-linejoin="round" ${dash ? `stroke-dasharray="${dash}"` : ""}/>`;
    }).join("");
  }).join("");
  const tell = (place) => {
    const index = Math.min(starts.length - 1, Math.max(0, Math.round(((place - frame.left) / frame.across) * (starts.length - 1))));
    return [reportDayTitle(starts[index], size), drawn.map(({ name, tone, values }) => ({ name, color: tone, value: isKnown(values[index]) ? `${reportNumber(values[index], digits)}${unit}` : t("모름") })), x(index)];
  };
  return reportLegend(drawn) + reportDrawing(wide, tall, frame.back + frame.marks(x) + paths, label || drawn.map(({ name }) => name).join(", "), tell) + (size > 1 ? `<p class="report-note">${t("7일씩 묶은 평균입니다.")}</p>` : "");
}

function reportBars(days, values, { half = false, tall = 140, unit = "", tone = TONE.plain, digits = 0, name = "" } = {}) {
  const { size, starts, mean } = reportWeeks(days);
  const sums = mean(values);
  if (!sums.some(Number.isFinite)) return "";
  const wide = paperWidth(half);
  const frame = reportFrame(starts, size, wide, tall, reportScale(Math.max(...sums.filter(Number.isFinite), 1)), "", 1);
  const step = frame.across / starts.length;
  const thick = Math.min(26, Math.max(step - 2, step * 0.7));
  const middle = (index) => frame.left + step * (index + 0.5);
  const bars = sums.map((value, index) => (value > 0 ? `<rect x="${at(middle(index) - thick / 2)}" y="${frame.y(value)}" width="${at(thick)}" height="${at(frame.y(0) - frame.y(value))}" fill="${tone}"/>` : "")).join("");
  const tell = (place) => {
    const index = Math.min(starts.length - 1, Math.max(0, Math.floor((place - frame.left) / step)));
    return [reportDayTitle(starts[index], size), [{ name, color: tone, value: isKnown(sums[index]) ? `${reportNumber(sums[index], digits)}${unit}` : t("모름") }], at(middle(index))];
  };
  return reportDrawing(wide, tall, frame.back + bars + frame.marks(middle), name, tell) + (size > 1 ? `<p class="report-note">${t("7일씩 묶은 하루 평균입니다.")}</p>` : "");
}

// One colour from light to dark, which a printer without colours shows as well.
function reportShade(part) {
  const mix = [[238, 244, 250], [120, 178, 226], [10, 64, 122]];
  const place = Math.min(0.999, Math.max(0, part)) * 2;
  const from = mix[Math.floor(place)];
  const to = mix[Math.floor(place) + 1];
  return `rgb(${from.map((value, index) => Math.round(value + (to[index] - value) * (place % 1))).join(",")})`;
}

// When the week is busy: a row for each weekday, a column for each hour.
function reportGrid(grid, name) {
  const known = (grid || []).flat().filter(Number.isFinite);
  if (!known.length) return "";
  const [low, high] = [Math.min(...known), Math.max(...known)];
  const wide = paperWidth(true);
  const [left, top, tall] = [30, 2, 14];
  const step = (wide - left - 2) / 24;
  const part = (value) => (high - low < 1 ? 0.5 : (value - low) / (high - low));
  const cells = grid.map((line, day) => line.map((value, hour) => `<rect x="${at(left + hour * step)}" y="${top + day * (tall + 1.5)}" width="${at(step - 1.5)}" height="${tall}" ${Number.isFinite(value) ? `fill="${reportShade(part(value))}"` : 'class="unknown"'}/>`).join("")).join("");
  const days = REPORT_WEEK.map((_, day) => `<text x="${left - 5}" y="${top + day * (tall + 1.5) + 10.5}" text-anchor="end">${reportSays(dayPlus("2024-01-01", day), { weekday: "short" })}</text>`).join("");
  const height = top + 7 * (tall + 1.5) + 14;
  const hours = [0, 6, 12, 18].map((hour) => `<text x="${at(left + (hour + 0.5) * step)}" y="${height - 3}" text-anchor="middle">${t`${hour}시`}</text>`).join("");
  const tell = (x, y) => {
    const [day, hour] = [Math.floor((y - top) / (tall + 1.5)), Math.floor((x - left) / step)];
    if (!grid[day] || hour < 0 || hour > 23) return null;
    return [`${REPORT_WEEK[day]} ${t`${hour}시`}`, [{ name, color: TONE.plain, value: reportPercent(grid[day][hour]) }], -9];
  };
  return `${reportDrawing(wide, height, cells + days + hours, name, tell)}
    <div class="report-ramp"><span>${reportPercent(low, 0)}</span><i style="background: linear-gradient(90deg, ${[0, 0.5, 1].map(reportShade).join(", ")})"></i><span>${reportPercent(high, 0)}</span></div>`;
}

// A field for each day. The darker, the longer the server was away, so that it can be read without colours too.
const REPORT_DAYS = [[99.95, "#a7d9b2", t("하루 내내 쓸 수 있었음")], [90, "#f0a30a", t("잠깐 멈춤")], [0, "#b01626", t("오래 멈춤")]];
const reportDayLevel = (percent) => REPORT_DAYS.find(([least]) => percent >= least) || REPORT_DAYS[2];

function reportStrip(days, values) {
  const size = Math.ceil(days.length / 62);
  const cells = days.filter((_, index) => index % size === 0).map((_, index) => {
    const known = values.slice(index * size, (index + 1) * size).filter(Number.isFinite);
    return known.length ? Math.min(...known) : null;
  });
  const wide = 10 * cells.length;
  const tell = (x) => {
    const index = Math.min(cells.length - 1, Math.max(0, Math.floor(x / 10)));
    const [day, last] = [days[index * size], days[Math.min(days.length, (index + 1) * size) - 1]];
    return [day === last ? reportShortDay(day) : `${reportShortDay(day)} ~ ${reportShortDay(last)}`, [{ name: size > 1 ? t("가장 나쁜 날") : t("쓸 수 있던 시간"), value: isKnown(cells[index]) ? reportPercent(cells[index]) : t("모름"), color: isKnown(cells[index]) ? reportDayLevel(cells[index])[1] : "" }], -9];
  };
  const body = cells.map((value, index) => `<rect x="${index * 10 + 0.6}" y="0.500" width="8.800" height="13" ${isKnown(value) ? `fill="${reportDayLevel(value)[1]}"` : 'class="unknown"'}/>`).join("");
  return `<svg class="report-strip" viewBox="0 0 ${wide} 14" preserveAspectRatio="none" data-tell="${reportTips.push(tell) - 1}" aria-hidden="true">${body}</svg>`;
}

const reportStripKey = (days) => {
  const size = Math.ceil(days / 62);
  return `<div class="report-legend">${[...REPORT_DAYS.map(([, tone, word]) => [`fill="${tone}"`, word]), ['class="unknown"', t("모름")]].map(([look, word]) => `<span><svg viewBox="0 0 10 10" class="report-square" aria-hidden="true"><rect x="0.500" y="0.500" width="9" height="9" ${look}/></svg>${word}</span>`).join("")}<span>${size > 1 ? t`한 칸은 ${size}일이고, 그 가운데 가장 나쁜 날의 색입니다.` : t("한 칸은 하루입니다.")}</span></div>`;
};

// Rows with a bar each: how the jobs spread over steps such as "up to ten minutes".
function reportSpread(title, rows, say) {
  const known = (rows || []).map((row, index) => ({ ...row, word: say(row.most, rows[index - 1]?.most) }));
  const all = sumOf(known, "number");
  if (!all) return "";
  const most = Math.max(...known.map((row) => row.number));
  return reportPart(title, `<div class="report-spread">${known.map(({ word, number }) => `<span>${word}</span><i>${number ? `<b style="width: ${at((100 * number) / most)}%"></b>` : ""}</i><span>${reportNumber(number)}</span><em>${reportPercent((100 * number) / all, 0)}</em>`).join("")}</div>`);
}

// --- the chapters ---------------------------------------------------------------------------------

const REPORT_CHAPTERS = {
  glance: [t("한눈에 보기"), reportGlance], months: [t("달마다"), reportMonths], note: [t("담당자 의견"), reportOpinion], advice: [t("할 일"), reportAdvice], availability: [t("가동률"), reportAvailability],
  troubles: [t("장애"), reportTroubles], use: [t("사용률"), reportUse], jobs: [t("작업"), reportJobs], capacity: [t("늘릴 때가 되었나"), reportCapacity], storage: [t("저장 공간과 디스크"), reportStorage], power: [t("전력과 온도"), reportPower],
  hardware: [t("하드웨어 상태"), reportHardware], devices: [t("스위치와 전원 장치"), reportDevices], services: [t("서비스와 정기 작업"), reportServices], equipment: [t("장비 목록"), reportEquipment], changes: [t("바뀐 것"), reportChanges], measured: [t("어떻게 쟀는지"), reportMeasured]
};

function reportCover({ range, cover, made, cluster }) {
  const title = isWholeMonth(range) ? t("월간 운영 리포트") : isWholeYear(range) ? t("연간 운영 리포트") : t("운영 리포트");
  const row = (name, value) => (value ? `<div><dt>${name}</dt><dd>${escapeHtml(value)}</dd></div>` : "");
  return `
    <header class="report-cover">
      <div class="report-cover-name">
        <p>${escapeHtml(cover.customer || cluster)}</p>
        <h1>${title}</h1>
        <p class="report-cover-time">${reportSpanText(range)}</p>
      </div>
      <dl>
        ${row(t("클러스터", "one"), cluster)}
        ${row(t("기간"), `${reportDate(range.begin)} ~ ${reportDate(range.end)} (${t`${range.days}일`})`)}
        ${row(t("작성"), [cover.company, cover.person].filter(Boolean).join(" · "))}
        ${row(t("연락처"), cover.phone)}
        ${row(t("만든 시각"), reportTime(made.time, true))}
      </dl>
      <nav aria-label="${t("차례")}"><h2>${t("차례")}</h2><ol>${Object.entries(REPORT_CHAPTERS).map(([name, [title]]) => `<li data-contents="${name}"><a href="#report-${name}">${title}</a></li>`).join("")}</ol></nav>
      <p class="report-cover-foot">D-aquila</p>
    </header>`;
}

// How much more or less than in the time before. up: whether more is good (1), bad (-1) or neither (0).
function reportChange({ value, before }, { points = false, count = false, up = 0, sums = false, say = (number) => reportNumber(number, 1) } = {}) {
  if (!isKnown(value) || !isKnown(before) || (sums && !reportData.range.over)) return "";
  const change = value - before;
  const shown = points ? `${reportNumber(Math.abs(change), 1)}%p` : count ? say(Math.abs(change)) : before ? reportPercent((100 * Math.abs(change)) / before) : say(Math.abs(change));
  const same = Number.parseFloat(shown.replace(/,/g, "")) === 0;
  const tone = same || !up ? "" : change * up > 0 ? "good" : "bad";
  return `<small class="report-change ${tone}">${same ? t("앞 기간과 같음") : `<b>${change > 0 ? "▲" : "▼"} ${shown}</b> ${t`앞 기간 ${say(before)}`}`}</small>`;
}

function reportGlance({ glance, range, power }) {
  const none = isKnown(glance.availability.value) ? ["off", t("기록이 적어서 이 기간이 어땠는지 판단하지 않습니다."), t("아래에는 지켜본 동안의 값만 있습니다.")] : ["off", t("이 기간의 기록이 없습니다."), t("D-aquila가 지켜보기 시작한 때부터 채워집니다.")];
  const [tone, title, detail] = glance.light === "warn" && !glance.enough ? ["warn", t("살펴볼 것이 있습니다."), REPORT_LIGHTS.warn[2]] : REPORT_LIGHTS[glance.light] || none;
  // "was.node.down" is a trouble that is over, but went on for long.
  const because = [...new Set(glance.because.map((code) => REPORT_REASONS[code] || REPORT_TROUBLES[code.replace(/^was\./, "")]).filter(Boolean))];
  const percent = (value) => reportPercent(value);
  const tiles = [
    ["availability", t("가동률"), (value) => reportPercent(value, 2), { points: true, up: 1 }, ""],
    ["troubles", t("장애", "count"), (value) => t`${reportNumber(value)}건`, { up: -1, sums: true, count: true }, isKnown(glance.trouble_seconds.value) && glance.troubles.value ? t`모두 더해 ${reportLasted(glance.trouble_seconds.value)}` : ""],
    ["cpu", t("평균 CPU 사용률"), percent, { points: true }, ""],
    ["gpu", t("평균 GPU 사용률"), percent, { points: true }, ""],
    ["memory", t("평균 메모리 사용률"), percent, { points: true }, ""],
    ["jobs", t("끝난 작업"), (value) => t`${reportNumber(value)}개`, { sums: true }, ""],
    ["cpu_hours", t("CPU 사용 시간"), (value) => t`${reportNumber(value)}시간`, { sums: true }, ""],
    ["gpu_hours", t("GPU 사용 시간"), (value) => t`${reportNumber(value)}시간`, { sums: true }, ""],
    ["kwh", power.from === "gpu" ? t("GPU 전력량") : t("전력량"), (value) => `${reportNumber(value)} kWh`, { sums: true }, isKnown(glance.money.value) ? (power.from === "gpu" ? t`GPU 전기 요금 ${reportNumber(glance.money.value)}원` : t`전기 요금 ${reportNumber(glance.money.value)}원`) : ""],
    ["storage_percent", t("저장 공간 사용률"), percent, { points: true }, glance.storage_growth.value > 0 ? t`${reportBytes(glance.storage_growth.value)} 늘어남` : glance.storage_growth.value < 0 ? t`${reportBytes(-glance.storage_growth.value)} 줄어듦` : ""],
    ["disks_failed", t("이 기간에 고장 난 디스크"), (value) => t`${reportNumber(value)}개`, {}, glance.disks_replaced.value ? t`교체한 디스크 ${glance.disks_replaced.value}개` : ""],
    ["cuts", t("정전"), (value) => t`${reportNumber(value)}번`, {}, glance.cuts.value ? t`배터리로 ${reportLasted(sumOf(reportData.devices.cuts, "seconds"))}` : ""],
    ["parts_bad", t("고장 난 부품", "count"), (value) => t`${reportNumber(value)}개`, {}, ""],
    ["warranties", t("보증이 끝났거나 90일 안에 끝남"), (value) => t`${reportNumber(value)}대`, {}, ""]
  ].filter(([name]) => isKnown(glance[name].value) && name !== (glance.gpu_hours.value ? "cpu_hours" : "gpu_hours") && !(name === "disks_failed" && !reportData.storage.disks.count && !reportData.storage.events.length));
  return `
    <div class="report-verdict ${tone}">${careMark(tone)}<div><strong>${title}</strong><p>${because.length ? `${detail} <span>${because.join(", ")}</span>` : detail}</p></div></div>
    ${range.over ? "" : `<p class="report-gap">${t("아직 끝나지 않은 기간입니다. 작업 수나 전력량처럼 더해 가는 값은 앞 기간과 비교하지 않습니다.")}</p>`}
    <div class="report-tiles">${tiles.map(([name, title_, say, how, note]) => `<div><span>${title_}</span><strong>${say(glance[name].value)}</strong>${reportChange(glance[name], { say, ...how })}${note ? `<small>${note}</small>` : ""}</div>`).join("")}</div>
    <p class="report-note">${t`앞 기간은 ${reportDate(range.before.begin)}부터 ${reportDate(range.before.end)}까지입니다.`}</p>`;
}

// A long time month by month. Only what somebody measured has a column.
function reportMonths({ months, power }) {
  if (!months) return "";
  const { rows, busiest, worst } = months;
  const named = (month) => (reportTurns() ? reportSays(`${month}-01`, { year: "numeric", month: "long" }) : reportMonth(month));
  const cards = rows.some((row) => row.gpu_hours);
  const columns = [
    ["availability", t("가동률"), (value) => reportPercent(value, 2)], ["troubles", t("장애", "count"), (value) => reportNumber(value)], ["cpu", t("평균 CPU"), (value) => reportPercent(value)], ["gpu", t("평균 GPU"), (value) => reportPercent(value)], ["jobs", t("끝난 작업"), (value) => reportNumber(value)],
    [cards ? "gpu_hours" : "cpu_hours", cards ? t("GPU 시간") : t("CPU 시간"), (value) => reportNumber(value)], ["kwh", power.from === "gpu" ? t("GPU 전력량") : t("전력량"), (value) => `${reportNumber(value)} kWh`], ["storage", t("저장 공간"), (value) => reportPercent(value)], ["replaced", t("교체한 디스크"), (value) => reportNumber(value)]
  ].filter(([name]) => rows.some((row) => isKnown(row[name])));
  const busy = busiest && named(busiest);
  const bad = worst && named(worst);
  const both = () => (busy === bad ? t`가장 바빴던 달도, 장애가 가장 많던 달도 ${busy}입니다.` : t`가장 바빴던 달은 ${busy}, 장애가 가장 많던 달은 ${bad}입니다.`);
  const say = busy && bad ? both() : busy ? t`가장 바빴던 달은 ${busy}입니다.` : bad ? t`장애가 가장 많던 달은 ${bad}입니다.` : "";
  return `
    ${say ? reportSay(say) : ""}
    ${reportTable([[t("달"), (row) => `${named(row.month)}${row.part ? ` <small>${t("일부만 기록됨")}</small>` : ""}`], ...columns.map(([name, title, cell]) => [title, (row) => (isKnown(row[name]) ? cell(row[name]) : "–"), "number"])], rows)}
    <p class="report-note">${t("저장 공간은 그달의 마지막 날의 것입니다. 여러 달에 걸친 장애는 달마다 셉니다.")}${power.from === "mixed" ? ` ${REPORT_MISSING["meters-later"]()}` : ""}</p>`;
}

function reportOpinion({ note }) {
  const key = reportDays.join();
  const text = reportDrafts.get(key) ?? note?.text ?? "";
  const by = note ? `<p class="report-note">${escapeHtml(note.user)} · ${reportTime(note.time, true)}</p>` : "";
  if (!can("admin.manage")) return note ? `<div class="report-opinion">${escapeHtml(note.text)}</div>${by}` : "";
  return `
    <div class="report-opinion print-only">${escapeHtml(text)}</div>
    <form class="report-opinion-form" id="reportNoteForm">
      <textarea name="text" rows="5" maxlength="8000" aria-label="${t("담당자 의견")}" placeholder="${t("이 기간에 있었던 일, 한 일, 다음에 할 일을 적으세요. 비워 두면 인쇄에 나오지 않습니다.")}">${escapeHtml(text)}</textarea>
      <div class="incident-clash"></div>
      <div><button class="primary-action" type="submit" ${reportDrafts.has(key) ? "" : "disabled"}>${t("저장")}</button><small role="status"></small></div>
    </form>${by}`;
}

function reportAdvice({ advice }) {
  const none = { good: t("지금 권할 일이 없습니다."), warn: t("따로 권할 일은 없습니다. 위에서 살펴보라고 한 것은 '가동률'과 '장애'에 자세히 나와 있습니다.") };
  if (!advice.length) return reportSay(reportData.glance.light ? none[reportData.glance.light] || none.warn : t("기록이 없어서 권할 일도 알 수 없습니다."));
  const counts = Object.entries(REPORT_URGENT).map(([name, [, word]]) => [word, advice.filter((row) => row.urgent === name).length]).filter(([, count]) => count).map(([word, count]) => `${word} ${count}`).join(", ");
  return `${reportSay(t`할 일이 ${advice.length}가지 있습니다 (${counts}). 급한 것부터 적었습니다.`)}
    <ol class="report-advice">${advice.map((row) => `<li>${reportSign(REPORT_URGENT[row.urgent] || REPORT_URGENT.plan)}<div><strong>${escapeHtml(fromServer(row.what))}</strong><p>${escapeHtml(fromServer(row.why))}</p></div></li>`).join("")}</ol>`;
}

function reportAvailability({ availability: there, range }) {
  if (!there.servers.length) return "";
  const servers = there.servers.slice().sort((a, b) => a.share - b.share || b.times - a.times || Charts.byName.compare(a.server, b.server));
  const slurm = servers.some((row) => isKnown(row.usable));
  const planned = servers.some((row) => row.planned_minutes);
  // Servers of which there is nothing to tell stand in one line.
  const lines = new Map();
  servers.forEach((row) => {
    const key = row.times ? row.server : [row.share, row.on, row.planned_minutes, ...row.days].join();
    lines.set(key, { ...row, names: [...(lines.get(key)?.names || []), row.server] });
  });
  return `
    ${reportSay(t`서버 ${servers.length}대를 모두 합해서 이 기간의 ${reportPercent(there.share, 2)} 동안 쓸 수 있었습니다.`, there.times ? t`서버가 멈춘 일은 ${there.times}번 있었습니다.` : t("멈춘 서버는 없었습니다."))}
    ${reportFacts([
    [t("가동률"), reportPercent(there.share, 2)], [t("멈춘 횟수"), t`${there.times}번`],
    isKnown(there.hours_between) && [t("멈춤 없이 일한 시간"), reportLasted(there.hours_between * 3600), t("서버 한 대의 평균")], isKnown(there.hours_to_repair) && [t("다시 쓸 수 있을 때까지 걸린 시간"), reportLasted(there.hours_to_repair * 3600), t("한 번의 평균")]
  ])}
    ${reportPart(t("서버별 가동률"), reportTable([
    [t("서버"), (row) => reportGroup(row.names), "wide names"], [t("쓸 수 있던 시간"), (row) => reportPercent(row.share, 2), "number"], ...(slurm ? [[t("켜져 있던 시간"), (row) => reportPercent(row.on, 2), "number"]] : []),
    [reportTurns() ? `${reportDate(range.begin)} ~ ${reportDate(range.end)}` : `${reportShortDay(range.begin)} ~ ${reportShortDay(range.end)}`, (row) => reportStrip(there.days, row.days), "strip"], [t("멈춘 횟수"), (row) => (row.times ? reportNumber(row.times) : ""), "number"], [t("가장 길게"), (row) => (row.times ? reportLasted(row.longest_minutes * 60) : ""), "number"],
    ...(planned ? [[t("계획된 작업"), (row) => (row.planned_minutes ? reportLasted(row.planned_minutes * 60) : ""), "number"]] : [])
  ], [...lines.values()]) + reportStripKey(range.days), slurm ? t("계산 노드는 Slurm이 작업을 보낼 수 있던 시간을 셉니다. 서버가 켜져 있어도 점검 상태였던 시간은 쓸 수 없던 시간으로 셉니다. 미리 계획한 점검은 빼고 셉니다.") : "")}
    ${planned ? `<p class="report-note">${t("계획된 작업 제외: 점검 일정이 있거나 알림을 멈춘 동안 멈춰 있던 시간은 쓸 수 있던 시간으로도, 쓸 수 없던 시간으로도 세지 않습니다.")}</p>` : ""}`;
}

function reportTroubles({ troubles, glance, availability: there }) {
  const planned = new Map();
  troubles.planned.forEach((row) => {
    // One without servers is about all of them.
    const key = [Math.round(row.since / 600), row.ended && Math.round(row.ended / 600), row.reason, row.servers.length > 0].join();
    planned.set(key, { ...row, servers: [...new Set([...(planned.get(key)?.servers || []), ...row.servers])] });
  });
  const { handled } = troubles;
  const usual = (value) => value && [t`보통 ${reportLasted(value.middle)}`, t`가장 길게 ${reportLasted(value.longest)}`];
  const people = [
    handled.unnamed && t`급한 장애 ${handled.number}건 가운데 ${handled.unnamed}건은 누가 맡았는지 적혀 있지 않습니다.`,
    handled.untold && t`${handled.untold}건은 알림을 보낸 기록이 없습니다.`,
    handled.left_out && t`알림을 멈춘 동안 생겼거나 시작이나 끝을 D-aquila가 보지 못한 급한 장애 ${handled.left_out}건은 세지 않았습니다.`
  ].filter(Boolean).join(" ");
  const times = [[t("알리기까지"), usual(handled.told)], [t("알린 뒤 맡기까지"), usual(handled.taken)], [t("해결까지"), usual(handled.solved)]].filter(([, value]) => value);
  const work = !times.length ? "" : reportPart(t("어떻게 처리했나"), reportFacts(times.map(([name, value]) => [name, ...value])), `${t("급한 장애만 셉니다. 보통 걸린 시간은 짧은 것부터 줄 세웠을 때 한가운데 있는 값입니다.")} ${people}`);
  const plans = reportPart(t("계획된 작업"), reportTable([
    [t("시작"), (row) => reportTime(row.since)], [t("끝"), (row) => (row.ended ? reportTime(row.ended) : t("아직"))],
    [t("서버"), (row) => (row.servers.length ? reportGroup(row.servers) : t("모든 서버와 장비")), "wide"],
    [t("무슨 작업"), (row) => escapeHtml(row.reason) || (row.from === "pause" ? t("알림 멈춤") : ""), "wide"]
  ], [...planned.values()]), troubles.wanted ? t`이 시간에 꺼졌다가 제때 다시 켜진 일 ${troubles.wanted}번은 장애로 세지 않았습니다.` : "");
  if (!troubles.number) return (isKnown(glance.troubles.value) ? reportSay(t("이 기간에는 장애가 없었습니다.")) : reportSay(t("이 기간에 장애가 있었는지 알 수 없습니다."))) + plans;
  const sums = (title, name) => [[title, name], [t("횟수"), (row) => reportNumber(row.number), "number"], [t("모두 더해"), (row) => reportLasted(row.seconds), "number"], [t("가장 길게"), (row) => reportLasted(row.longest), "number"]];
  return `
    ${reportSay(t`장애가 ${troubles.number}건 있었고, 모두 더하면 ${reportLasted(troubles.seconds)}입니다.`, troubles.open ? t`그 가운데 ${troubles.open}건은 아직 끝나지 않았습니다.` : t("모두 해결되었습니다."))}
    ${there.servers.length && troubles.number !== there.times ? `<p class="report-note">${t("'가동률'의 멈춘 횟수와 다를 수 있습니다. 서버가 멈추지 않은 장애(과열, 저장소 문제)도 세고, 서버가 꺼졌다가 이어서 점검 상태가 되면 따로 셉니다.")}</p>` : ""}
    ${reportPair(reportPart(t("종류별"), reportTable(sums(t("종류"), (row) => escapeHtml(REPORT_TROUBLES[row.kind] || row.kind)), troubles.kinds)), reportPart(t("서버별"), reportTable(sums(t("서버"), (row) => reportServer(row.server)), troubles.servers, { most: 10 })))}
    ${work}
    ${reportPart(t("장애 목록"), reportTable([
    [t("시작"), reportThen], [t("끝"), (row) => (row.ended ? `${reportTime(row.ended)}${row.latest ? ` ~<br>${reportTime(row.latest)}` : ""}` : `<b>${t("아직")}</b>`)], [t("이 기간 안의 길이"), (row) => reportLasted(row.seconds), "number"],
    [t("무슨 일"), (row) => `${escapeHtml(fromServer(row.title))}${reportHandled(row)}`, "wide"], [t("이유"), (row) => escapeHtml(row.reason || fromServer(row.detail)), "wide"]
  ], troubles.rows), `${troubles.rows.some((row) => row.latest) ? `${t("'끝'에 시각이 둘 있는 것은 D-aquila가 꺼져 있는 동안 끝난 장애입니다. 길이는 마지막으로 본 때까지만 셉니다.")} ` : ""}${troubles.rows.some((row) => hasGraphsOf(row.since)) ? `<span class="screen-only">${t("시작 시각을 누르면 그때의 그래프가 열립니다.")}</span>` : ""}`)}
    ${plans}`;
}

// What people did about a trouble. All of it stands in its own report, where they write it. Who took it is not printed.
function reportHandled(row) {
  const lines = [[t("원인"), row.cause], [t("한 일"), row.done]].filter(([, text]) => text).map(([name, text]) => `<small class="report-did">${name}: ${escapeHtml(text)}</small>`);
  const work = row.planned ? `<small class="report-did">${t("계획된 작업 중에 생김")}</small>` : "";
  if (!row.id) return work;
  return `${work}${lines.join("")}<small class="report-did screen-only">${row.by ? `${t`${escapeHtml(row.by)} 님이 맡음`} · ` : ""}<a href="#report/incident/${escapeHtml(row.id)}">${lines.length ? t("장애 보고서 열기") : t("원인과 한 일 적기")}</a></small>`;
}

// When a trouble began. It leads to the graphs of that time as far back as these reach.
function reportThen(row) {
  if (!hasGraphsOf(row.since)) return reportTime(row.since);
  return `<button class="report-then" type="button" data-report-then="${Number(row.since)}" data-kind="${escapeHtml(row.kind)}" data-title="${escapeHtml(fromServer(row.title))}" title="${t("그때의 그래프 보기")}">${reportTime(row.since)}</button>`;
}

function reportUse({ use, equipment }) {
  if (!use.days.some((row) => ["cpu", "memory", "gpu"].some((name) => isKnown(row[name])))) return "";
  const days = use.days.map((row) => row.day);
  const line = (name, key, tone, more = {}) => ({ name, tone, values: use.days.map((row) => row[key]), ...more });
  const given = (key, tone) => [line(t("작업에 준 것"), `${key}_given`, "#3f4d5c", { dash: "5 3" }), line(t("실제로 쓴 것"), key, tone, { area: true })];
  const servers = use.servers.filter((row) => use.of !== "nodes" || row.kind === "slurm").map((row) => ({ ...row, load: row.gpu ?? row.cpu })).filter((row) => isKnown(row.load)).sort((a, b) => b.load - a.load);
  const columns = [[t("서버"), (row) => reportServer(row.server)], ["CPU", (row) => reportPercent(row.cpu, 0), "number"], [t("메모리"), (row) => reportPercent(row.memory, 0), "number"], ...(servers.some((row) => isKnown(row.gpu)) ? [["GPU", (row) => reportPercent(row.gpu, 0), "number"]] : [])];
  const some = servers.length > 12;
  const grids = [["cpu", "CPU"], ["gpu", "GPU"]].map(([key, name]) => reportPart(t`${name} 사용률: 요일과 시간`, reportGrid(use.grid[key], name)));
  const wasted = isKnown(use.gpu) && isKnown(use.gpu_given) && use.gpu_given - use.gpu >= 10;
  return `
    ${reportSay(t`${use.of === "nodes" ? t("계산 노드") : t("모든 서버")} 평균으로 CPU ${reportPercent(use.cpu, 0)}, 메모리 ${reportPercent(use.memory, 0)}를 썼습니다.`, isKnown(use.gpu) ? t`GPU 사용률은 평균 ${reportPercent(use.gpu, 0)}입니다.` : "", wasted ? t`GPU의 ${reportPercent(use.gpu_given, 0)}를 작업에 주었으니, 받아 놓고 쉬게 한 GPU가 있습니다.` : "")}
    ${reportPart(t("날짜별 사용률"), reportLines(days, [line("CPU", "cpu", TONE.cpu), line(t("메모리"), "memory", TONE.memory, { dash: "2 3" }), line("GPU", "gpu", TONE.gpu, { dash: "7 3" })], { top: 100 }))}
    ${reportPair(...[["cpu", "CPU"], ["gpu", "GPU"]].map(([key, name]) => (use.days.some((row) => isKnown(row[`${key}_given`])) ? reportPart(t`${name}: 작업에 준 것과 실제로 쓴 것`, reportLines(days, given(key, TONE[key]), { half: true, tall: 130, top: 100 })) : "")))}
    ${reportPair(...grids)}
    ${some ? reportPair(reportPart(t("가장 바빴던 서버"), reportTable(columns, servers.slice(0, 5))), reportPart(t("가장 한가했던 서버"), reportTable(columns, servers.slice(-5).reverse()))) : reportPart(t("서버별 사용률"), reportTable(columns, servers))}
    ${some && equipment.sums.gpus ? `<p class="report-note">${t("GPU가 있는 서버는 GPU, 없는 서버는 CPU 사용률로 차례를 정했습니다.")}</p>` : ""}
    ${reportPart(t("네트워크: 서버 한 대의 평균"), reportLines(days, [{ name: t("받기와 보내기"), tone: TONE.receive, values: use.days.map((row) => (isKnown(row.network) ? row.network / 1024 : null)), area: true }], { unit: "", tall: 110 }), t("1초에 몇 MB가 오갔는지 보여 줍니다."))}`;
}

function reportJobs({ jobs }) {
  if (!jobs) return "";
  if (!jobs.number && !jobs.cpu_hours) return reportSay(t("이 기간에 끝난 작업이 없습니다."));
  const cards = jobs.gpu_hours > 0;
  const days = jobs.days.map((row) => row.day);
  const outcomes = REPORT_OUTCOMES.filter(([key]) => jobs[key]);
  const group = (title, rows) => reportTable([
    [title, (row) => escapeHtml(row.name || t("없음"))], [t("끝난 작업"), (row) => reportNumber(row.number), "number"], [t("성공"), (row) => (row.number ? reportPercent((100 * row.done) / row.number, 0) : "–"), "number"],
    [t("노드 시간"), (row) => reportNumber(row.node_hours), "number"], [t("CPU 시간"), (row) => reportNumber(row.cpu_hours), "number"], ...(cards ? [[t("GPU 시간"), (row) => reportNumber(row.gpu_hours), "number"]] : []), [t("평균 대기"), (row) => reportLasted(row.wait), "number"]
  ], rows.filter((row) => row.number || row.node_hours || row.cpu_hours || row.gpu_hours), { most: 15 });
  const edge = (seconds) => (seconds % 86400 === 0 ? t`${seconds / 86400}일` : seconds % 3600 === 0 ? t`${seconds / 3600}시간` : t`${Math.round(seconds / 60)}분`);
  const until = (most, before) => (isKnown(most) ? t`${edge(most)}까지` : t`${edge(before)} 넘게`);
  const size = (say) => (most, before) => (isKnown(most) ? (most - (before ?? 0) <= 1 ? say(most) : say(`${(before ?? 0) + 1}–${most}`)) : t`${say(before)}보다 많이`);
  const daily = (title, key, tone, name) => reportPart(title, reportBars(days, jobs.days.map((row) => row[key]), { half: true, tone, name }));
  return `
    ${reportSay(jobs.number ? t`작업 ${reportNumber(jobs.number)}개가 끝났고, 그 가운데 ${reportPercent((100 * jobs.done) / jobs.number, 0)}가 성공했습니다.` : t("이 기간에 끝난 작업이 없습니다. 아래의 시간은 아직 끝나지 않은 작업이 쓴 것입니다."), isKnown(jobs.wait) ? t`작업은 시작하기까지 평균 ${reportLasted(jobs.wait)} 기다렸습니다.` : "")}
    ${reportFacts([[t("끝난 작업"), t`${reportNumber(jobs.number)}개`], [t("노드 시간"), reportNumber(jobs.node_hours)], [t("CPU 시간"), reportNumber(jobs.cpu_hours)], cards && [t("GPU 시간"), reportNumber(jobs.gpu_hours)]])}
    ${reportPart(t("어떻게 끝났는지"), jobs.number && `<div class="report-stack" aria-hidden="true">${outcomes.map(([key, , tone]) => `<i style="flex-grow: ${jobs[key]}; background: ${tone}"></i>`).join("")}</div>
      <div class="report-outcomes">${outcomes.map(([key, word, tone]) => `<span><i style="background: ${tone}"></i>${word} <b>${reportNumber(jobs[key])}</b> <em>${reportPercent((100 * jobs[key]) / jobs.number)}</em></span>`).join("")}</div>`)}
    ${reportPair(daily(t("하루에 끝난 작업"), "number", TONE.plain, t("끝난 작업")), cards ? daily(t("하루의 GPU 시간"), "gpu_hours", TONE.gpu, t("GPU 시간")) : daily(t("하루의 CPU 시간"), "cpu_hours", TONE.cpu, t("CPU 시간")))}
    ${reportPart(t("사용자별"), group(t("사용자"), jobs.users))}
    ${reportPart(t("계정별"), jobs.accounts.length > 1 ? group(t("계정", "slurm"), jobs.accounts) : "")}
    ${reportPart(t("파티션별"), jobs.partitions.length > 1 ? group(t("파티션"), jobs.partitions) : "")}
    ${reportPair(reportSpread(t("시작하기까지 기다린 시간"), jobs.waits, until), reportSpread(t("작업에 걸린 시간"), jobs.lengths, until))}
    ${reportPair(reportSpread(t("쓴 CPU 코어"), jobs.cores, size((number) => t`${number}개`)), cards ? reportSpread(t("쓴 GPU"), jobs.cards, (most, before) => (most === 0 ? t("GPU 없이") : size((number) => t`${number}장`)(most, before))) : reportSpread(t("쓴 노드"), jobs.nodes, size((number) => t`${number}대`)))}
    <p class="report-note">${t("노드 시간은 노드 한 대, CPU 시간은 코어 하나, GPU 시간은 GPU 한 장(MIG로 나눈 GPU는 조각 하나)이 한 시간 일한 것을 1로 셉니다.")}</p>`;
}

// Whether it is time to add more. backend/capacity.py judges, and what costs nothing comes first.
function reportCapacity({ capacity: { rows, first, notes } }) {
  if (!rows.length) return notes.map((text) => `<p class="report-gap">${escapeHtml(fromServer(text))}</p>`).join("");
  return `
    ${reportPart(t("사기 전에 먼저 해 볼 것"), first.length ? `<ul class="report-list">${first.map((text) => `<li>${escapeHtml(capital(fromServer(text)))}</li>`).join("")}</ul>` : "")}
    ${reportTable([
    [t("항목"), (row) => escapeHtml(fromServer(row.thing))], [t("판단"), (row) => reportSign(REPORT_ROOM[row.word])], [t("근거"), (row) => row.numbers.map((text) => escapeHtml(capital(fromServer(text)))).join("<br />") || "–"], [t("설명"), (row) => escapeHtml(capital(fromServer(row.why))), "wide"]
  ], rows)}
    ${notes.map((text) => `<p class="report-note">${escapeHtml(fromServer(text))}</p>`).join("")}`;
}

function reportStorage({ storage }) {
  const { places, disks, events } = storage;
  // A box looks the same for the most and the least urgent. One line for each, the fullest ones drawn.
  const tones = ["#0672cb", "#e8641b", "#0a9e8c", "#7a55d6"];
  const looks = ["", "7 3", "2 3", "9 3 2 3"];
  const lines = places.slice(0, 4);
  const days = [...new Set(lines.flatMap((row) => row.days.map((item) => item.day)))].sort();
  const drawn = lines.map((row, index) => {
    const known = new Map(row.days.map((item) => [item.day, item.percent]));
    return { name: escapeHtml(row.place), tone: tones[index], dash: looks[index], values: days.map((day) => known.get(day) ?? null) };
  });
  const there = places.filter((row) => !row.gone);
  const fullest = there[0] || places[0];
  // 0: nobody wants to hear how full it is.
  const limitOf = (row) => row.limit ?? storage.limit;
  const filling = there.filter((row) => isKnown(row.full_in)).sort((a, b) => a.full_in - b.full_in);
  const soon = filling.find(limitOf);
  const others = places.filter((row) => limitOf(row) !== storage.limit).map((row) => `${escapeHtml(row.place)} (${limitOf(row) ? `${limitOf(row)}%` : t("알리지 않음", "limit")})`);
  const level = (row) => (!limitOf(row) ? "" : row.percent >= limitOf(row) ? "bad" : row.percent >= limitOf(row) - 5 ? "warn" : "");
  const states = disks.states || {};
  const watch = (states.warn || 0) + (states.rebuild || 0);
  const space = places.length ? `
    ${reportSay(t`가장 많이 찬 곳은 ${escapeHtml(fullest.place)} (${reportPercent(fullest.percent, 0)})입니다.`, soon ? t`이 속도로 늘면 ${escapeHtml(soon.place)} 공간이 가장 먼저, ${reportDate(soon.full_day)}쯤 가득 찹니다.` : !filling.length && fullest.percent < (limitOf(fullest) || 100) && there.some((row) => isKnown(row.per_day)) ? t("지금 속도로는 3년 안에 가득 차는 곳이 없습니다.") : "")}
    ${reportPart(t("저장 공간"), reportTable([
    [t("위치"), (row) => `${escapeHtml(row.place)}${row.label && row.label !== row.place ? `<small>${escapeHtml(fromServer(row.label))}</small>` : ""}`, "wide"], [t("전체"), (row) => reportBytes(row.total), "number"],
    [t("기간의 처음"), (row) => reportPercent(row.begin_percent), "number"], [t("기간의 끝"), (row) => `${reportPercent(row.percent)}${row.gone ? `<small>${t`${reportShortDay(row.last_day)}까지 있었음`}</small>` : ""}`, "number"], ["", (row) => `<span class="report-level ${level(row)}"><b style="width: ${at(Math.min(100, row.percent))}%"></b></span>`, "level"],
    [t("늘어난 양"), (row) => reportBytes(row.growth), "number"], [t("하루에"), (row) => reportBytes(row.per_day), "number"], [t("가득 차는 날"), (row) => (row.full_day && !row.gone ? reportSays(row.full_day, { year: "numeric", month: "short", day: "numeric" }) : ""), "number"]
  ], places), [t`장애 알림에 정한 한계는 ${storage.limit}%입니다.`, others.length && t`따로 정한 곳: ${others.join(", ")}`].filter(Boolean).join(" "))}
    ${reportPart(places.length > 4 ? t("얼마나 찼는지: 가장 많이 찬 네 곳") : t("얼마나 찼는지"), days.length > 1 ? reportLines(days, drawn, { top: 100 }) : "")}` : "";
  const list = disks.count || events.length ? `
    ${reportPart(t("디스크", "count"), disks.count && `${reportFacts([[t("전체"), t`${reportNumber(disks.count)}개`], [t("고장"), t`${states.failed || 0}개`], [t("지켜볼 것"), t`${watch}개`], ...(isKnown(reportData.glance.disks_replaced.value) ? [[t("이 기간에 교체"), t`${reportData.glance.disks_replaced.value}개`]] : [])])}
    ${reportTable([
    [t("장비"), (row) => escapeHtml(row.name)], [t("슬롯", "bay"), (row) => escapeHtml(row.slot), "number"], [t("상태"), (row) => reportSign(REPORT_DISKS[row.state] || ["off", row.state])], [t("이유"), (row) => escapeHtml(fromServer(row.why)), "wide"], [t("모델"), (row) => escapeHtml(row.model)], [t("일련번호"), (row) => escapeHtml(row.serial)]
  ], disks.rows)}`, t("리포트를 만든 시점의 상태입니다."))}
    ${reportPart(t("이 기간에 디스크에 있었던 일"), reportTable([
    [t("시각"), (row) => reportTime(row.time)], [t("장비"), (row) => escapeHtml(row.name)], [t("슬롯", "bay"), (row) => escapeHtml(row.slot), "number"], [t("무슨 일"), (row) => reportSign(REPORT_DISKS[row.what] || ["off", row.what])],
    [t("자세히"), (row) => escapeHtml(row.what === "replaced" && row.before ? t`${row.before} 대신 ${row.serial}` : [fromServer(row.why), row.serial].filter(Boolean).join(" · ")), "wide"]
  ], events))}` : "";
  return space + list + reportWorn(storage) + reportPools(storage);
}

// The most worn first: whoever buys new ones wants to know that long before one of them breaks. "slot" is a number or the name of the disk.
const reportWorn = ({ disks: { worn = [], worn_unknown: unknown = [] } }) => reportPart(t("SSD 수명"), worn.length ? reportTable([
  [t("장비"), (row) => escapeHtml(row.name)], [t("슬롯", "bay"), (row) => escapeHtml(row.slot)], [t("쓴 수명"), (row) => reportPercent(row.worn, 0), "number"], ["", (row) => `<span class="report-level ${row.worn >= 90 ? "warn" : ""}"><b style="width: ${at(Math.min(100, row.worn))}%"></b></span>`, "level"],
  [t("모델"), (row) => escapeHtml(row.model), "wide"], [t("크기"), (row) => (row.size ? diskSize(row.size) : t("모름")), "number"], [t("일련번호"), (row) => escapeHtml(row.serial)]
], worn, { most: 10 }) : unknown.length && `<p class="report-gap">${t`SSD ${unknown.length}개의 수명을 알 수 없습니다. 서버에 smartmontools나 nvme-cli를 설치하면 대개 나옵니다.`}</p>`, worn.length ? [t("제조사가 정한 쓰기 수명 가운데 이미 쓴 만큼입니다. 100%를 넘어도 바로 고장 나는 것은 아니지만, 90%부터는 새 디스크를 준비하세요."), unknown.length ? t`수명을 알려 주지 않는 SSD가 ${unknown.length}개 더 있습니다.` : ""].filter(Boolean).join(" ") : "");

// What the regular check of the RAID and ZFS pools found. Their disks may all be fine while the data on them is not.
const reportPools = ({ pools = [] }) => reportPart(t("RAID와 ZFS 검사"), reportTable([
  [t("서버"), (row) => reportServer(row.server)], [t("디스크 그룹"), (row) => escapeHtml(row.name), "wide"], [t("마지막 검사"), (row) => (row.last ? reportTime(row.last) : t("모름"))], [t("상태"), (row) => reportSign(REPORT_POOLS[row.state])]
], pools), t("RAID와 ZFS는 정기 검사 때 모든 데이터를 읽고 잘못된 곳을 찾습니다. 리포트를 만든 시점의 상태입니다."));

function reportPower({ power, use }) {
  const { heat } = power;
  const hot = isKnown(heat.gpu) || isKnown(heat.cpu) || isKnown(heat.air);
  if (!isKnown(power.kwh) && !hot) return "";
  const degrees = (value) => (isKnown(value) ? `${reportNumber(value)}°C` : "–");
  const days = power.days.map((row) => row.day);
  const has = (key) => power.servers.some((row) => isKnown(row[key]));
  const servers = power.servers.slice().sort((a, b) => (b.kwh ?? -1) - (a.kwh ?? -1) || (b.gpu_heat ?? b.cpu_heat ?? 0) - (a.gpu_heat ?? a.cpu_heat ?? 0));
  const air = use.days.length && isKnown(heat.air) ? t`들어오는 공기는 가장 더울 때 ${degrees(heat.air)}였습니다.` : "";
  return `
    ${isKnown(power.kwh) ? reportSay(power.from === "gpu" ? t`이 기간에 GPU가 전기를 ${reportNumber(power.kwh)} kWh 썼습니다.` : t`이 기간에 전기를 ${reportNumber(power.kwh)} kWh 썼습니다.`, isKnown(power.money) ? t`1kWh에 ${reportNumber(power.price, 1)}원으로 계산하면 ${reportNumber(power.money)}원입니다.` : "", isKnown(heat.gpu) ? (heat.hot_hours ? t`GPU 온도가 ${heat.limit}°C를 넘은 때가 있습니다.` : t`GPU 온도는 ${heat.limit}°C를 넘지 않았습니다.`) : "") : isKnown(heat.gpu) ? reportSay(heat.hot_hours ? t`GPU 온도가 ${heat.limit}°C를 넘은 때가 있습니다.` : t`GPU 온도는 ${heat.limit}°C를 넘지 않았습니다.`) : ""}
    ${reportFacts([
    isKnown(power.mean) && [t("평균 전력"), `${reportNumber(power.mean / 1000, 1)} kW`], isKnown(power.peak) && [t("가장 높은 전력 (한 시간 평균)"), `${reportNumber(power.peak / 1000, 1)} kW`, reportTime(power.peak_time)],
    isKnown(heat.gpu) && [t("가장 뜨거운 GPU"), degrees(heat.gpu)], isKnown(heat.cpu) && [t("가장 뜨거운 CPU"), degrees(heat.cpu)], isKnown(heat.air) && !isKnown(heat.gpu) && [t("들어오는 공기"), degrees(heat.air)]
  ])}
    ${reportPart(power.from === "gpu" ? t("날마다 GPU가 쓴 전력량 (kWh)") : t("날마다 쓴 전력량 (kWh)"), reportBars(days, power.days.map((row) => row.kwh), { tone: TONE.power, unit: " kWh", digits: 1, name: power.from === "gpu" ? t("GPU 전력량") : t("전력량") }), power.hours < power.hours_all ? t("전력을 재지 못한 시간이 있는 날은 막대가 낮습니다.") : "")}
    ${reportPart(t("서버별 전력과 온도"), reportTable([
    [t("서버"), (row) => reportServer(row.server)], ...(has("kwh") ? [[t("전력량"), (row) => (isKnown(row.kwh) ? `${reportNumber(row.kwh)} kWh` : "–"), "number"], [t("평균"), (row) => (isKnown(row.mean) ? `${reportNumber(row.mean)} W` : "–"), "number"], [t("최고"), (row) => (isKnown(row.peak) ? `${reportNumber(row.peak)} W` : "–"), "number"]] : []),
    ...(has("gpu_heat") ? [[t("GPU 최고"), (row) => (row.gpu_heat >= heat.limit ? `<b class="report-hot">${degrees(row.gpu_heat)}</b>` : isKnown(row.gpu_heat) ? degrees(row.gpu_heat) : ""), "number"]] : []), ...(has("cpu_heat") ? [[t("CPU 최고"), (row) => degrees(row.cpu_heat), "number"]] : []), ...(has("air") ? [[t("들어오는 공기"), (row) => degrees(row.air), "number"]] : []),
    ...(heat.hot_hours ? [[t`${heat.limit}°C를 넘은 시간 수`, (row) => (row.hot_hours ? reportNumber(row.hot_hours) : ""), "number"]] : [])
  ], servers, { most: 15 }), air)}`;
}

function reportHardware({ hardware: { health, noted, events, inventory, looked, unknown } }) {
  if (!health && !events && !inventory) return "";
  const models = new Map();
  (inventory || []).forEach((row) => {
    const key = reportModel(row) || "–";
    // A server of which nothing is known would only be a line of dashes.
    if (reportModel(row) || row.bios || row.bmc) models.set(key, [...(models.get(key) || []), row]);
  });
  const versions = (rows, key) => {
    const found = new Map();
    rows.forEach((row) => row[key] && found.set(row[key], [...(found.get(row[key]) || []), row.server]));
    return [...found].sort((a, b) => b[1].length - a[1].length).map(([version, names]) => (found.size > 1 ? `<div>${escapeHtml(version)} <small>${escapeHtml(names.length > 3 ? t`${names.length}대` : reportNames(names))}</small></div>` : escapeHtml(version))).join("") || "–";
  };
  const bad = (health || []).filter((row) => row.level === "bad").length;
  const remarks = noted || []; // What no alarm speaks of, as it was never different.
  // What servers write down every day, like a cover that was opened, is in the Excel file only.
  const told = (events || []).filter((row) => row.level !== "info").sort((a, b) => b.time - a.time);
  const daily = (events || []).length - told.length;
  const called = [[t("서버"), (row) => reportServer(row.server)], [t("종류"), (row) => escapeHtml(REPORT_PARTS[row.part] || row.part)], [t("부품"), (row) => escapeHtml(fromServer(row.name))]];
  const why = [t("이유"), (row) => escapeHtml(fromServer(row.why)), "wide"];
  return `
    ${health ? reportSay(health.length ? t`확인할 부품이 ${health.length}개 있고, 그 가운데 ${bad}개는 고장입니다.` : remarks.length ? t("고장 난 부품이 없습니다.") : t("모든 부품이 정상입니다."), remarks.length ? t`고장은 아니지만 알아 둘 부품이 ${remarks.length}개 있습니다.` : "", t`서버 ${looked}대의 관리 보드(BMC)가 알려 준 것입니다.`, unknown ? t`나머지 ${unknown}대의 부품은 알 수 없습니다.` : "") : ""}
    ${reportPart(t("확인할 부품"), reportTable([...called, [t("상태"), (row) => reportSign(REPORT_LEVELS[row.level] || REPORT_LEVELS.info)], why], health || []), t("리포트를 만든 시점의 상태입니다."))}
    ${reportPart(t("알아 둘 부품"), reportTable([...called, why], remarks), t("고장이 아니어서 알리지 않습니다. 대부분 D-aquila가 살펴보기 전부터 그랬던 것입니다."))}
    ${events ? reportPart(t("서버가 남긴 하드웨어 기록"), reportTable([
    [t("시각"), (row) => reportTime(row.time)], [t("서버"), (row) => reportServer(row.server)], [t("정도"), (row) => reportSign(REPORT_LEVELS[row.level] || REPORT_LEVELS.info)], [t("종류"), (row) => escapeHtml(REPORT_PARTS[row.part] || row.part)], [t("내용"), (row) => escapeHtml(row.text), "wide"]
  ], told) || `<p class="report-gap">${daily ? t("이 기간에 문제를 알린 기록이 없습니다.") : t("이 기간에 남긴 기록이 없습니다.")}</p>`, daily ? t`문제를 알린 것만 적었습니다. 평소 기록 ${daily}개는 Excel 파일에 있습니다.` : "") : ""}
    ${reportPart(t("모델별 펌웨어"), reportTable([
    [t("모델"), ([model]) => escapeHtml(model), "wide"], [t("서버", "count"), ([, rows]) => t`${rows.length}대`, "number"], ["BIOS", ([, rows]) => versions(rows, "bios"), "wide"], ["BMC", ([, rows]) => versions(rows, "bmc"), "wide"]
  ], [...models].sort((a, b) => b[1].length - a[1].length)), t("같은 모델에 버전이 여럿이면 맞추는 것이 좋습니다."))}`;
}

// Three tables, because nobody asks the same of a UPS and of a switch.
function reportDevices({ devices: { rows, cuts } }) {
  if (!rows.length) return "";
  const of = (...kinds) => rows.filter(({ kind }) => kinds.includes(kind));
  const has = (key) => (row) => isKnown(row[key]);
  const watts = (key) => (row) => (isKnown(row[key]) ? `${reportNumber(row[key])} W` : "");
  const name = [t("이름"), (row) => `${escapeHtml(row.label)}<small>${escapeHtml([row.maker, row.model].filter(Boolean).join(" "))}</small>`, "wide"];
  const answered = (some) => (some.some((row) => isKnown(row.share) || row.planned_minutes || !row.watched) ? [[t("응답한 시간"), (row) => `${isKnown(row.share) ? reportPercent(row.share, 2) : ""}${row.planned_minutes ? `<small>${t`계획된 작업 ${reportLasted(row.planned_minutes * 60)}`}</small>` : ""}${row.watched ? "" : `<small>${t("지금은 지켜보지 않음")}</small>`}`, "number"]] : []);
  const says = ({ wrong, noted = [] }) => [...wrong, ...noted];
  const now = rows.some(({ level }) => level) ? [[t("지금 상태"), (row) => (row.level ? `${reportSign(REPORT_DEVICES[row.level] || ["off", t("모름")])}${says(row).length ? `<small>${escapeHtml(says(row).slice(0, 3).map(fromServer).join(", "))}${says(row).length > 3 ? " …" : ""}</small>` : ""}` : ""), "wide"]] : [];
  const used = (some) => (some.some(has("kwh")) ? [[t("평균 전력"), watts("watts"), "number"], [t("전력량"), (row) => (isKnown(row.kwh) ? `${reportNumber(row.kwh)} kWh` : ""), "number"]] : []);
  const [ups, units, switches] = [of("ups"), of("pdu", "ats"), of("switch", "other")];
  const lasted = (seconds) => (seconds < 90 ? t`${seconds}초` : reportLasted(seconds));
  const power = ups.length ? (cuts.length ? t`정전이 ${cuts.length}번 있었고, UPS가 배터리로 모두 ${lasted(sumOf(cuts, "seconds"))} 버텼습니다.` : t("UPS가 본 정전은 없었습니다.")) : "";
  return `
    ${reportSay(t`스위치와 전원 장치 ${rows.filter(({ watched }) => watched).length}대를 지켜봅니다.`, power)}
    ${reportPart("UPS", ups.length && reportTable([name, ...answered(ups), [t("부하"), (row) => (isKnown(row.load_max) ? `${reportPercent(row.load, 0)}<small>${t`최고 ${reportPercent(row.load_max, 0)}`}</small>` : ""), "number"], ...used(ups),
    [t("정전", "count"), (row) => (row.cuts ? `${t`${row.cuts}번`}<small>${lasted(row.cut_seconds)}</small>` : t("없음")), "number"], ...(ups.some(has("charge")) ? [[t("배터리 최저"), (row) => reportPercent(row.charge, 0), "number"]] : []), ...now], ups))}
    ${reportPart(t("정전 기록"), cuts.length && reportTable([[t("시작"), (row) => reportTime(row.since)], [t("끝"), (row) => (row.ended ? reportTime(row.ended) : t("아직"))], [t("길이"), (row) => lasted(row.seconds), "number"], ["UPS", (row) => escapeHtml(reportNames(row.labels)), "wide"]], cuts), t("아주 짧은 정전도 들어 있습니다. 그런 것은 알림을 보내지 않습니다."))}
    ${reportPart(t("랙 전원"), units.length && reportTable([name, ...answered(units), [t("가장 많이 쓴 곳"), (row) => (isKnown(row.load_max) ? `${reportPercent(row.load_max, 0)}<small>${escapeHtml(fromServer(row.load_at))}</small>` : ""), "number"], ...used(units), ...now], units), t("가장 많이 쓴 곳은 이 기간에 한계 전류에 가장 가까웠던 곳입니다. 80%를 넘으면 나누어 꽂는 것이 좋습니다."))}
    ${reportPart(t("스위치", "many"), switches.length && reportTable([name, ...answered(switches), [t("쓰는 포트"), (row) => (isKnown(row.used) ? `${row.used} / ${row.sockets}` : ""), "number"], [t("끊긴 연결"), (row) => (row.links ? t`${row.links}번` : t("없음")), "number"], [t("다시 시작"), (row) => (row.restarts ? t`${row.restarts}번` : t("없음")), "number"], ...now], switches))}`;
}

function reportServices({ services: { services, tasks } }) {
  if (!services.length && !tasks.length) return "";
  const name = [t("이름"), (row) => `${escapeHtml(row.label)}${row.watched ? "" : `<small>${t("지금은 지켜보지 않음")}</small>`}`, "wide"];
  const now = (rows) => (rows.some(({ state }) => state) ? [[t("지금 상태"), (row) => (row.state ? reportSign(REPORT_SERVICES[row.state] || ["off", t("모름")]) : "")]] : []);
  const [away, wrong] = [services.filter((row) => row.times).length, tasks.filter((row) => row.failed || row.late).length];
  // Nothing is said of what nobody looked at in this time.
  const [seen, heard] = [services.filter((row) => isKnown(row.times)).length, tasks.filter((row) => isKnown(row.came)).length];
  const times = (value) => (!isKnown(value) ? "–" : value ? t`${reportNumber(value)}번` : t("없음"));
  return `
    ${reportSay(
    seen ? (away ? t`서비스 ${seen}개 가운데 ${away}개가 답하지 않은 때가 있었습니다.` : t`서비스 ${seen}개 모두 답하지 않은 때가 없었습니다.`) : "",
    heard ? (wrong ? t`정기 작업 ${heard}개 가운데 ${wrong}개가 늦거나 실패한 때가 있었습니다.` : t`정기 작업 ${heard}개 모두 늦거나 실패한 때가 없었습니다.`) : ""
  )}
    ${reportPart(t("서비스", "many"), services.length && reportTable([name, [t("응답한 시간"), (row) => reportPercent(row.share, 2), "number"],
    [t("답하지 않은 때"), (row) => `${times(row.times)}${row.times ? `<small>${t`가장 길게 ${reportLasted(row.longest)}`}</small>` : ""}`, "number"],
    [t("평균 응답 속도"), (row) => (isKnown(row.ms) ? `${reportNumber(row.ms)} ms` : ""), "number"],
    ...(services.some((row) => row.until) ? [[t("인증서 끝"), (row) => (row.until ? `${row.days < 30 ? '<b class="report-hot">' : ""}${escapeHtml(row.until)}${row.days < 30 ? "</b>" : ""}` : ""), "number"]] : []), ...now(services)], services))}
    ${services.length ? `<p class="report-gap">${t("D-aquila가 설치된 서버에서 1분마다 확인한 결과입니다. 모든 서비스에 한꺼번에 닿지 않은 때는 그 서버의 네트워크 문제로 보고 세지 않습니다.")}</p>` : ""}
    ${reportPart(t("정기 작업"), tasks.length && reportTable([name, [t("끝났다는 신호"), (row) => (isKnown(row.came) ? t`${reportNumber(row.came)}번` : "–"), "number"], [t("실패"), (row) => times(row.failed), "number"],
    [t("늦음"), (row) => times(row.late), "number"], ...(tasks.some((row) => row.last) ? [[t("마지막 신호"), (row) => (row.last ? reportTime(row.last) : "")]] : []), ...now(tasks)], tasks))}`;
}

function reportEquipment({ equipment: { servers, others, ending, sums }, devices }) {
  const watched = devices.rows.filter(({ watched: here }) => here).map((row) => ({ ...row, vendor: row.maker }));
  if (!servers.length && !others.length && !watched.length) return reportSay(t("아직 찾은 장비가 없습니다."));
  const until = (row) => (row.until ? `${row.days < 0 ? '<b class="report-hot">' : ""}${escapeHtml(row.until)}${row.days < 0 ? "</b>" : ""}` : "");
  // Servers with the same versions stand in one line.
  const alike = new Map();
  servers.filter((row) => row.os || row.kernel).forEach((row) => {
    const key = [row.os, row.kernel, row.nvidia_driver, row.slurm].join("\n");
    alike.set(key, { ...row, labels: [...(alike.get(key)?.labels || []), row.label] });
  });
  const gpus = (row) => (row.gpus ? `${row.gpus} × ${escapeHtml(row.gpu_model || "GPU")}` : "");
  return `
    ${reportFacts([[t("서버", "count"), t`${sums.servers}대`], isKnown(sums.cores) && [t("CPU 코어"), t`${reportNumber(sums.cores)}개`], isKnown(sums.memory_gb) && [t("메모리"), reportBytes(sums.memory_gb * 1024 ** 3)], sums.gpus && ["GPU", t`${reportNumber(sums.gpus)}장`]])}
    ${reportPart(t("보증이 끝났거나 곧 끝나는 장비"), reportTable([
    [t("장비"), (row) => reportGroup(row.labels), "wide"], [t("보증 끝"), (row) => escapeHtml(row.until), "number"], [t("남은 날"), (row) => (row.days < 0 ? `<b class="report-hot">${t`${-row.days}일 지남`}</b>` : t`${row.days}일`), "number"]
  ], reportSameEnd(ending)))}
    ${reportPart(t("모든 장비"), reportTable([
    [t("이름"), (row) => escapeHtml(row.label)], [t("모델"), (row) => escapeHtml(reportModel(row)), "wide"], ...(servers.some((row) => row.place) ? [[t("랙과 자리"), (row) => escapeHtml(row.place)]] : []), [t("서비스 태그"), (row) => escapeHtml(row.tag || row.serial)], [t("보증 끝"), until, "number"],
    [t("CPU 코어"), (row) => (row.cores ? reportNumber(row.cores) : ""), "number"], [t("메모리"), (row) => (row.memory_gb ? `${reportNumber(row.memory_gb)} GB` : ""), "number"], ...(sums.gpus ? [["GPU", gpus, "wide"]] : [])
  ], [...servers, ...watched, ...others.map((row) => ({ ...row, vendor: "", model: "" }))], { most: 60 }))}
    ${reportPart(t("설치된 버전"), reportTable([
    [t("서버"), (row) => reportGroup(row.labels), "wide"], [t("운영체제"), (row) => escapeHtml(row.os || "–"), "wide"], [t("커널"), (row) => escapeHtml(row.kernel), "wide"], ...(servers.some((row) => row.nvidia_driver) ? [[t("GPU 드라이버"), (row) => escapeHtml(row.nvidia_driver)]] : []), ...(servers.some((row) => row.slurm) ? [["Slurm", (row) => escapeHtml(row.slurm)]] : [])
  ], [...alike.values()].sort((a, b) => b.labels.length - a.labels.length)), t("버전이 같은 서버끼리 묶었습니다."))}`;
}

function reportSameEnd(rows) {
  const same = new Map();
  rows.forEach((row) => same.set(row.until, { ...row, labels: [...(same.get(row.until)?.labels || []), row.label] }));
  return [...same.values()];
}

const reportNumbered = (model, serial) => (model && serial ? `${model} (${serial})` : model || serial);

function reportChanges({ changes, glance }) {
  const servers = [
    ...changes.new.map((row) => ({ ...row, what: t("새 서버") })), ...changes.gone.map((row) => ({ ...row, what: t("사라진 서버") })),
    ...changes.versions.map((row) => ({ ...row, what: REPORT_CHANGED[row.what] || row.what })),
    ...(changes.parts || []).map((row) => ({ time: row.time, server: row.server, what: t`${REPORT_PARTS[row.kind] || REPORT_PARTS.other} 교체: ${row.name}`, before: reportNumbered(row.before_model, row.before), after: reportNumbered(row.model, row.serial) }))
  ];
  // One update of many servers is one line.
  const same = new Map();
  servers.forEach((row) => {
    const key = [reportTime(row.time).replace(/\d+:\d+$/, ""), row.what, row.before, row.after].join("\n");
    same.set(key, { ...row, time: Math.min(row.time, same.get(key)?.time ?? Infinity), names: [...(same.get(key)?.names || []), row.server] });
  });
  const who = (user) => (user === "(unknown)" ? t("모르는 이름") : user === "system" ? "D-aquila" : user);
  const settings = changes.rows.map((row) => ({ ...row, word: AUDIT_NAMES[row.action] || row.action }));
  if (!servers.length && !settings.length) return reportSay(isKnown(glance.troubles.value) ? t("이 기간에 바뀐 것이 없습니다.") : t("이 기간에 무엇이 바뀌었는지 알 수 없습니다."));
  return `
    ${reportPart(t("서버", "count"), reportTable([
    [t("시각"), (row) => reportTime(row.time)], [t("서버"), (row) => reportGroup(row.names), "wide"], [t("무엇이"), (row) => escapeHtml(row.what)], [t("바뀌기 전"), (row) => escapeHtml(row.before ?? ""), "wide"], [t("바뀐 뒤"), (row) => escapeHtml(row.after ?? ""), "wide"]
  ], [...same.values()].sort((a, b) => a.time - b.time)))}
    ${reportPart(t("D-aquila의 설정"), reportTable([
    [t("시각"), (row) => reportTime(row.time)], [t("사용자"), (row) => escapeHtml(who(row.user))], [t("한 일"), (row) => escapeHtml(row.word), "wide"], [t("결과"), (row) => (row.status === "ok" ? t("됨") : row.status === "denied" ? t("거절됨") : t("실패"))]
  ], settings))}`;
}

function reportMeasured({ known, power, missing, range, made, storage, slurm }) {
  const names = { servers: t("서버", "count"), jobs: t("작업"), storage: t("저장 공간"), troubles: t("장애"), disks: t("디스크", "count"), devices: t("스위치와 전원 장치") };
  const since = Object.entries(names).filter(([key]) => known[key]).map(([key, name]) => `${name} ${reportDate(known[key])}`).join(", ");
  const watts = { server: t("전력은 서버의 관리 보드나 전력계가 알려 준 값을 한 시간씩 더했습니다."), gpu: t("전력은 GPU가 알려 준 값만 더했습니다."), mixed: t("전력은 서버가 알려 준 값과 GPU가 알려 준 값 가운데 큰 것을 한 시간씩 더했습니다.") }[power.from];
  const gaps = [...new Set(missing.filter((row) => REPORT_MISSING[row.code] && row.code !== "as-of-today").map((row) => REPORT_MISSING[row.code](row)))];
  return `
    <ul class="report-list">
      <li>${t`D-aquila가 ${reportLasted(known.every)}마다 서버를 보고, 한 시간씩 모아 둔 값으로 만들었습니다.`}${isKnown(known.share) ? ` ${t`이 기간의 ${reportPercent(known.share, 0)}를 지켜봤습니다.`}` : ""}</li>
      <li>${t("가동률은 쓸 수 있던 시간을 지켜본 시간으로 나눈 것입니다. 지켜보지 못한 시간과 미리 계획한 점검은 넣지 않습니다.")}</li>
      <li>${slurm ? t("장애는 D-aquila가 본 것이고, 보지 않던 때는 Slurm이 적어 둔 것입니다.") : t("장애는 D-aquila가 본 것입니다.")}</li>
      ${slurm ? `<li>${t("작업은 Slurm의 기록에서 가져왔고, 끝난 날에 셉니다.")}</li>` : ""}
      ${watts ? `<li>${watts}</li>` : ""}
      ${storage.places.length ? `<li>${t("저장 공간의 사용률은 df 명령과 같이 셉니다. 관리자(root)만 쓸 수 있게 남겨 둔 공간은 전체에 넣지 않습니다. 전에 만든 리포트는 이 공간도 전체에 넣어서 사용률이 조금 더 낮습니다.")}</li>` : ""}
      ${since ? `<li>${t`기록이 시작된 날: ${since}`}</li>` : ""}
      ${range.zone ? `<li>${t`날짜와 시각은 서버의 시간대(${escapeHtml(range.zone)})를 따릅니다.`}</li>` : ""}
      <li>${t("모든 표의 전체 내용은 함께 드리는 Excel 파일에 있습니다.")}</li>
      <li>${made.version ? t`이 리포트를 만든 D-aquila의 버전: ${escapeHtml(made.version)}` : t("이 리포트를 만든 D-aquila의 버전은 알 수 없습니다.")}</li>
    </ul>
    ${reportPart(t("알 수 없었던 것"), gaps.length ? `<ul class="report-list">${gaps.map((text) => `<li>${escapeHtml(text)}</li>`).join("")}</ul>` : "")}
    ${reportPart(t("이 리포트에 나오는 말"), `<dl class="report-words">${reportWords(reportData).map(([word, text]) => `<div><dt>${word}</dt><dd>${text}</dd></div>`).join("")}</dl>`)}`;
}

// For readers who never worked with a cluster.
const reportWords = ({ use, jobs, hardware, equipment, devices }) => [
  [t("노드", "word"), t("클러스터를 이루는 서버 한 대입니다.")],
  use.of === "nodes" && ["Slurm", t("사용자의 작업을 차례대로 빈 서버에 보내는 프로그램입니다.")],
  devices.rows.some(({ kind }) => kind === "ups") && ["UPS", t("정전이 나면 배터리로 전기를 잠깐 대신 주는 장치입니다. 그동안 서버를 안전하게 끌 수 있습니다.")],
  devices.rows.some(({ kind }) => kind === "pdu") && [t("랙 전원 장치"), t("랙 안의 서버에 전기를 나누어 주는 긴 멀티탭입니다. 전류를 재고, 너무 많이 쓰면 차단기가 내려갑니다.")],
  use.of === "nodes" && [t("점검 상태"), t("관리자나 Slurm이 새 작업을 받지 않게 해 둔 상태입니다. 서버는 켜져 있을 수도 있습니다.")],
  jobs && [t("작업", "word"), t("사용자가 클러스터에 맡긴 계산 하나입니다.")],
  jobs && [t("파티션"), t("작업을 줄 세우는 곳입니다. 서버의 종류나 제한 시간에 따라 나눕니다.")],
  jobs && [t("계정", "slurm"), t("사용자를 연구실이나 과제로 묶은 것입니다.")],
  hardware.health && ["BMC", t("서버 안에 따로 있는 작은 관리 보드입니다. 서버가 꺼져 있어도 부품을 지켜봅니다.")],
  (hardware.inventory || equipment.servers.length > 0) && [t("펌웨어, BIOS"), t("부품 안에 들어 있는 프로그램입니다. 제조사가 새 버전을 냅니다.")]
].filter(Boolean);


// --- drawing the paper ----------------------------------------------------------------------------

function drawReport(wide = element("reportPaper").clientWidth >= 600) {
  if (!reportData) return;
  reportWide = wide;
  reportTips = [];
  const paper = element("reportPaper");
  const chapters = Object.entries(REPORT_CHAPTERS).map(([name, [title, draw]]) => {
    let body = "";
    try {
      body = draw(reportData);
    } catch (error) {
      // One strange number must not cost the whole report.
      console.error(name, error);
      body = `<p class="report-gap">${t("이 장은 만들지 못했습니다.")}</p>`;
    }
    const gaps = name === "measured" ? "" : reportGaps(name);
    const nothing = (name === "months" && !reportData.months) || (name === "note" && !can("admin.manage") && !body) || (name === "jobs" && !reportData.slurm) || (name === "devices" && !reportData.devices.rows.length) || (name === "services" && !reportData.services.services.length && !reportData.services.tasks.length);
    // An opinion that nobody wrote is only there for the one who can write it.
    const quiet = name === "note" && !(reportDrafts.get(reportDays.join()) ?? reportData.note?.text ?? "").trim();
    return nothing ? "" : `<section class="report-chapter${quiet ? " screen-only" : ""}" id="report-${name}" data-chapter="${name}"><h2>${title}</h2>${body}${gaps || (body.trim() ? "" : `<p class="report-gap">${t("이 기간의 기록이 없습니다.")}</p>`)}</section>`;
  }).join("");
  paper.innerHTML = reportCover(reportData) + chapters;
  paper.setAttribute("aria-busy", "false");
  chooseReportChapters();
}

// The list beside the paper. What is switched off there is not on the paper, and the numbers close up.
function chooseReportChapters() {
  const there = [...document.querySelectorAll("#reportPaper [data-chapter]")];
  there.forEach((chapter) => { chapter.hidden = reportLeftOut.has(chapter.dataset.chapter); });
  document.querySelectorAll("#reportPaper [data-contents]").forEach((item) => {
    const chapter = there.find((one) => one.dataset.chapter === item.dataset.contents);
    item.hidden = !chapter || chapter.hidden;
    item.className = chapter?.classList.contains("screen-only") ? "screen-only" : "";
  });
  put("reportChapters", there.map(({ dataset: { chapter } }) => `
    <div class="report-choice"><input type="checkbox" value="${chapter}" ${reportLeftOut.has(chapter) ? "" : "checked"} aria-label="${escapeHtml(t`${REPORT_CHAPTERS[chapter][0]} 넣기`)}" /><a href="#report-${chapter}">${REPORT_CHAPTERS[chapter][0]}</a></div>`).join(""));
}

function drawReportBar() {
  put("reportSpans", Object.entries(REPORT_SPANS).filter(([name]) => hasReportSpan(name)).map(([name, word]) => `<button type="button" data-span="${name}" aria-pressed="${name === reportSpan}">${word}</button>`).join(""));
  element("reportOwn").hidden = reportSpan !== "own";
  const ready = Boolean(reportData);
  element("reportPrint").disabled = !ready;
  element("reportFresh").disabled = !ready;
  const file = element("reportFile");
  file.classList.toggle("waiting", !ready);
  if (ready) file.href = `/api/report.xlsx?begin=${reportDays[0]}&end=${reportDays[1]}`;
  else file.removeAttribute("href");
}

function drawReportWait(share, step) {
  element("reportPaper").setAttribute("aria-busy", "true");
  put("reportPaper", `
    <div class="report-wait" role="status"><strong>${t("리포트를 만들고 있습니다")}</strong><div class="report-progress"><b style="width: ${Math.round(share * 100)}%"></b></div><span>${REPORT_STEPS[step] || ""}</span></div>`);
}

function drawReportTrouble(title, detail) {
  put("reportPaper", `<div class="empty-state"><strong>${title}</strong><span>${escapeHtml(detail)}</span><p><button class="ghost-action" type="button" data-report-again>${t("다시 만들기")}</button></p></div>`);
  put("reportChapters", "");
}

// --- asking for it --------------------------------------------------------------------------------

// Of the month before D-aquila came there is nothing to tell. Its first reports are about this month.
const reportFirstSpan = ({ first_day: first, months }) => (first && first > months.last[1] ? "now" : "last");

// Last year is only there where somebody looked at a day of it.
const hasReportSpan = (name) => name !== "lastyear" || Boolean(reportSettings?.first_day && reportSettings.first_day <= reportSpanDays(name)[1]);

function reportSpanDays(name) {
  const { last, today } = reportSettings.months;
  const year = Number(today.slice(0, 4));
  const early = new Date(Date.UTC(Number(last[0].slice(0, 4)), Number(last[0].slice(5, 7)) - 3, 1)).toISOString().slice(0, 10);
  return { last, now: [`${today.slice(0, 8)}01`, today], week: [dayPlus(today, -7), dayPlus(today, -1)], quarter: [early, last[1]], year: [`${year}-01-01`, today], lastyear: [`${year - 1}-01-01`, `${year - 1}-12-31`] }[name];
}

async function loadReport(fresh = false) {
  const turn = ++reportTurn;
  reportData = null;
  drawReportBar();
  drawReportWait(0, "waiting");
  let again = fresh;
  try {
    while (turn === reportTurn) {
      const answer = await apiGet(`/api/report?begin=${reportDays[0]}&end=${reportDays[1]}${again ? "&fresh=true" : ""}`, 30000);
      again = false;
      if (turn !== reportTurn) return;
      if (answer.state === "ready") {
        reportData = { ...reportCut(answer.report), note: answer.report.note };
        reportTaken = Date.now();
        drawReportBar();
        drawReport();
        showReportPages(currentView === "report");
        return;
      }
      if (answer.state === "failed") {
        drawReportTrouble(t("리포트를 만들지 못했습니다"), fromServer(answer.why) || "");
        return;
      }
      drawReportWait(answer.share, answer.step);
      await new Promise((done) => setTimeout(done, 600));
    }
  } catch (error) {
    if (turn === reportTurn) drawReportTrouble(t("리포트를 불러오지 못했습니다"), error.message);
  }
}

async function openReport() {
  drawReportBar();
  // The numbers of a report stay as they are while somebody reads it. After half an hour it is made again.
  if (reportData && Date.now() - reportTaken < 1800000) {
    if (reportWide !== element("reportPaper").clientWidth >= 600) drawReport();
    return;
  }
  if (reportData && [...reportDrafts.keys()].length) return;
  try {
    reportSettings = await apiGet("/api/report/settings");
  } catch (error) {
    drawReportTrouble(t("리포트를 불러오지 못했습니다"), error.message);
    return;
  }
  if (!reportSpan || (reportSpan === "own" && !reportDays)) reportSpan = reportFirstSpan(reportSettings);
  if (reportSpan !== "own") reportDays = reportSpanDays(reportSpan);
  await loadReport();
}

// The page can stay open for days. Which days "this month" has is asked again every time.
async function chooseReportDays(name, fresh = false) {
  const turn = ++reportTurn;
  reportSpan = name;
  reportData = null;
  drawReportBar();
  drawReportWait(0, "waiting");
  try {
    const settings = await apiGet("/api/report/settings");
    if (turn === reportTurn) reportSettings = settings;
  } catch (error) {
    console.error(error); // The report itself says what is wrong.
  }
  if (turn !== reportTurn) return;
  if (name !== "own") reportDays = reportSpanDays(name);
  await loadReport(fresh);
}

function resetReport() {
  reportTurn += 1;
  reportData = null;
  reportSettings = null;
  reportDays = null;
  reportSpan = "";
  reportLeftOut.clear();
  reportDrafts.clear();
  put("reportPaper", "");
  put("reportChapters", "");
}

element("reportSpans").addEventListener("click", ({ target }) => {
  const name = target.dataset.span;
  if (!name || !reportSettings) return;
  if (name === "own") {
    [element("reportFrom").value, element("reportTo").value] = reportDays;
    element("reportFrom").max = element("reportTo").max = reportSettings.months.today;
    reportSpan = "own";
    drawReportBar();
    element("reportFrom").focus();
    return;
  }
  if (name === reportSpan && reportData && Date.now() - reportTaken < 1800000) return;
  chooseReportDays(name);
});

element("reportOwn").addEventListener("submit", (event) => {
  event.preventDefault();
  reportDays = [element("reportFrom").value, element("reportTo").value];
  loadReport();
});

element("reportFresh").addEventListener("click", () => chooseReportDays(reportSpan, true));

element("reportChapters").addEventListener("change", ({ target }) => {
  if (target.checked) reportLeftOut.delete(target.value);
  else reportLeftOut.add(target.value);
  chooseReportChapters();
  element("reportChapters").querySelector(`[value="${target.value}"]`)?.focus();
});

// The address stays as it is: a link only brings its chapter into sight.
document.querySelector('[data-view-panel="report"]').addEventListener("click", ({ target }) => {
  const link = target.closest('a[href^="#report-"]');
  if (link) {
    document.querySelector(link.getAttribute("href"))?.scrollIntoView({ behavior: "smooth", block: "start" });
    return;
  }
  const then = target.closest("[data-report-then]");
  if (then) showMoment(Number(then.dataset.reportThen), then.dataset.title, then.dataset.kind === "gpu.hot" ? "gpu_temp" : "");
  if (target.closest("[data-report-again]")) (reportSettings && reportDays ? loadReport(true) : openReport());
  const more = target.closest("[data-report-more]");
  if (more) {
    more.closest(".report-table").classList.add("all");
    more.remove();
  }
});
document.querySelector('[data-view-panel="report"]').addEventListener("click", (event) => {
  if (event.target.closest('a[href^="#report-"]')) event.preventDefault();
}, true);

// The small box with the numbers below the pointer. tips(): what the drawings on this paper have to tell.
function tellReportDrawings(paper, tips) {
paper.addEventListener("pointermove", (event) => {
  const drawing = event.target.closest?.("[data-tell]");
  const tell = drawing && tips()[drawing.dataset.tell];
  paper.querySelectorAll(".report-here.on").forEach((line) => line.ownerSVGElement !== drawing && line.classList.remove("on"));
  const box = tell && drawing.getBoundingClientRect();
  const found = tell && tell(((event.clientX - box.left) / box.width) * drawing.viewBox.baseVal.width, ((event.clientY - box.top) / box.height) * drawing.viewBox.baseVal.height);
  if (!found) return Charts.hideTip();
  const [title, rows, x] = found;
  const line = drawing.querySelector(".report-here");
  if (line) {
    line.setAttribute("x1", x);
    line.setAttribute("x2", x);
    line.classList.add("on");
  }
  return Charts.showTip(event.clientX, event.clientY, title, rows);
});
paper.addEventListener("pointerleave", () => {
  Charts.hideTip();
  paper.querySelectorAll(".report-here.on").forEach((line) => line.classList.remove("on"));
});
}

tellReportDrawings(element("reportPaper"), () => reportTips);

window.addEventListener("resize", () => {
  if (currentView === "report" && reportData && reportWide !== element("reportPaper").clientWidth >= 600) drawReport();
});

// --- the opinion ----------------------------------------------------------------------------------

element("reportPaper").addEventListener("input", ({ target }) => {
  if (target.name !== "text") return;
  const key = reportDays.join();
  if (!reportDrafts.has(key)) reportDraftOf.set(key, reportData.note?.text ?? "");
  if (target.value.trim() === (reportData.note?.text ?? "")) reportDrafts.delete(key);
  else reportDrafts.set(key, target.value);
  document.querySelector("#reportPaper .report-opinion").textContent = target.value;
  const form = target.form;
  form.querySelector("[type=submit]").disabled = !reportDrafts.has(key);
  form.querySelector("small").textContent = reportDrafts.has(key) ? t("저장하지 않은 내용이 있습니다.") : "";
  const quiet = !target.value.trim();
  form.closest(".report-chapter").classList.toggle("screen-only", quiet);
  document.querySelector('#reportPaper [data-contents="note"]').classList.toggle("screen-only", quiet);
});

element("reportPaper").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.target;
  const [key, days] = [reportDays.join(), reportDays];
  const say = form.querySelector("small");
  form.querySelector("[type=submit]").disabled = true;
  say.textContent = t("저장하는 중");
  try {
    const typed = form.elements.text.value;
    const { note } = await apiPost("/api/report/note", { begin: days[0], end: days[1], text: typed, before: { text: reportDraftOf.get(key) ?? "" } });
    // Somebody may have typed on, or looks at other days by now.
    if ((reportDrafts.get(key) ?? typed) === typed) reportDrafts.delete(key);
    if (reportData && reportDays.join() === key) {
      reportData.note = note;
      reportDraftOf.set(key, note?.text ?? "");
      form.querySelector(".incident-clash").innerHTML = "";
      say.textContent = t("저장했습니다.");
      form.querySelector("[type=submit]").disabled = !reportDrafts.has(key);
    }
  } catch (error) {
    if (error.answer?.clash && reportDays.join() === key) return showOpinionClash(form, error.answer.now.note);
    say.textContent = error.message;
    form.querySelector("[type=submit]").disabled = false;
  }
  return undefined;
});

// Somebody else wrote an opinion meanwhile. It is shown here, and saving again puts the own one in its place.
function showOpinionClash(form, note) {
  reportData.note = note;
  reportDraftOf.set(reportDays.join(), note?.text ?? "");
  const box = form.querySelector(".incident-clash");
  box.innerHTML = `
    <p>${escapeHtml(note ? t`${note.user} 님이 그사이에 이 칸을 고쳤습니다. 지금 저장된 글:` : t("그사이에 다른 사람이 이 의견을 지웠습니다."))}</p>${note ? `<blockquote>${escapeHtml(note.text)}</blockquote>` : ""}
    <div>${note ? `<button class="ghost-action" type="button" data-opinion="both">${t("둘 다 남기기")}</button>` : ""}<button class="ghost-action" type="button" data-opinion="theirs">${t("저장된 글 그대로 두기")}</button></div>`;
  form.querySelector("small").textContent = t("아직 저장하지 않았습니다. 저장을 다시 누르면 내 글로 바꿉니다.");
  form.querySelector("[type=submit]").disabled = false;
}

element("reportPaper").addEventListener("click", ({ target }) => {
  if (!target.dataset.opinion) return;
  const field = target.closest("form").elements.text;
  const theirs = reportData.note?.text ?? "";
  field.value = target.dataset.opinion === "both" ? `${theirs}\n\n${field.value}` : theirs;
  target.closest(".incident-clash").innerHTML = "";
  field.dispatchEvent(new Event("input", { bubbles: true }));
});

window.addEventListener("beforeunload", (event) => {
  if (reportDrafts.size) event.preventDefault();
});

// --- the cover, the price and the mail ------------------------------------------------------------

const reportForm = element("reportForm");

function readReportForm() {
  const value = (name) => reportForm.elements[name].value.trim();
  const price = Number.parseFloat(value("price"));
  return {
    customer: value("customer"), company: value("company"), person: value("person"), phone: value("phone"), price: Number.isFinite(price) ? price : null,
    mails: Object.fromEntries([...document.querySelectorAll("#reportMails [data-mail]")].map((row) => [row.dataset.mail, {
      when: row.querySelector("[data-when]").value, hour: Number(row.querySelector("[data-hour]").value), to: row.querySelector("[data-own]").checked ? [...new Set(addressesIn(row.querySelector("[data-to]").value))] : []
    }])), language: value("language"), recipients: [...new Set([...reportPeople, ...addressesIn(value("address"))])]
  };
}

function drawReportPeople() {
  element("reportPeople").innerHTML = reportPeople.map((address) => chip(address)).join("");
}

// One line for each kind of report: how often, at what hour, to whom, and how the last one went.
function drawReportMails({ mails, outcomes, mail_ready: ready, zone }) {
  const option = (value, word, chosen) => `<option value="${value}" ${String(value) === String(chosen) ? "selected" : ""}>${word}</option>`;
  written.delete(element("reportMails")); // Somebody may have chosen something else there, and it is to stand as it is saved.
  put("reportMails", Object.entries(REPORT_MAILS).filter(([kind]) => REPORT_KINDS.has(kind)).map(([kind, rhythms]) => {
    const { when, hour, to } = mails[kind];
    const last = outcomes[kind];
    const name = REPORT_KINDS.get(kind).name;
    const came = !last ? "" : last.ok ? (last.why ? t`${formatWhen(last.time * 1000)}에 보냈지만 받지 못한 주소가 있습니다: ${fromServer(last.why)}` : t`마지막으로 보낸 시각: ${formatWhen(last.time * 1000)}`) : t`${formatWhen(last.time * 1000)}에 보내지 못했습니다: ${fromServer(last.why)}`;
    return `
      <div class="mail-kind ${when === "off" ? "off" : ""}" data-mail="${kind}">
        <strong>${name}</strong>
        <select data-when aria-label="${escapeHtml(t`${name}: 보내는 때`)}">${["off", ...rhythms].map((key) => option(key, REPORT_RHYTHMS[key], when)).join("")}</select>
        <select data-hour aria-label="${escapeHtml(t`${name}: 보내는 시각`)}">${Array.from({ length: 24 }, (_, index) => option(index, `${String(index).padStart(2, "0")}:00`, hour)).join("")}</select>
        <button class="ghost-action" type="button" data-try ${ready ? "" : "disabled"}>${t("지금 시험으로 보내기")}</button>
        <label class="mail-own"><input type="checkbox" data-own ${to.length ? "checked" : ""} />${t("받는 사람을 따로 정하기")}</label>
        <input type="text" data-to value="${escapeHtml(to.join(", "))}" ${to.length ? "" : "hidden"} maxlength="4000" autocomplete="off" placeholder="name@example.com" aria-label="${escapeHtml(t`${name}: 받는 사람의 메일 주소`)}" />
        ${came ? `<small class="${last.ok && !last.why ? "" : "wrong"}">${escapeHtml(came)}</small>` : ""}
      </div>`;
  }).join(""));
  setText("#reportMailClock", zone ? t`시각은 서버의 시간대(${zone})를 따릅니다. 서버가 그때 꺼져 있었으면 켜진 뒤에 보냅니다.` : t("시각은 서버의 시계를 따릅니다. 서버가 그때 꺼져 있었으면 켜진 뒤에 보냅니다."));
}

function fillReportForm(settings) {
  ["customer", "company", "person", "phone", "language"].forEach((name) => { reportForm.elements[name].value = settings[name] ?? ""; });
  reportForm.elements.price.value = settings.price ?? "";
  reportForm.elements.address.value = "";
  reportPeople = [...settings.recipients];
  drawReportPeople();
  drawReportMails(settings);
  element("reportNoMail").hidden = settings.mail_ready;
}

let reportPrice = null; // with which the report on the screen was made

careForm("reportForm", "report", {
  data: () => reportSettings, fill: fillReportForm, read: readReportForm,
  path: "/api/report/settings", take: (answer) => { reportSettings = answer; },
  onto: (data, values) => ({ ...data, ...values, mails: Object.fromEntries(Object.entries(data.mails).map(([kind, mail]) => [kind, { ...mail, ...values.mails[kind] }])) }),
  about: {
    names: {
      customer: t("받는 고객"), company: t("우리 회사"), person: t("담당자"), phone: t("연락처"), price: t("1kWh의 요금"), language: t("메일에 쓸 언어"), when: t("보내는 때"), hour: t("보내는 시각")
    },
    words: { when: (value) => REPORT_RHYTHMS[value], hour: (value) => `${String(value).padStart(2, "0")}:00`, language: (value) => [...reportForm.elements.language.options].find((option) => option.value === value)?.text },
    where: ([, kind]) => REPORT_KINDS.get(kind)?.name || ""
  },
  after: (answer) => {
    if (!isChanged(careForms.reportForm)) element("reportDialog").close();
    document.dispatchEvent(new CustomEvent("reportcover", { detail: answer })); // The other kinds have the same names at their top.
    // Another price changes the sums, so the report is made again. A new cover alone does not need that.
    if (reportPrice !== answer.price) loadReport();
    else if (reportData) {
      Object.keys(reportData.cover).forEach((name) => { reportData.cover[name] = answer[name]; });
      drawReport();
    }
    reportPrice = answer.price;
  }
});
careDialog("reportDialog", careForms.reportForm);

// Every kind of report has a button for it. The answer is asked for again, because a mail may have gone out since.
document.querySelector('[data-view-panel="report"]').addEventListener("click", async ({ target }) => {
  const button = target.closest("#reportCoverButton, [data-report-mails]");
  if (!button) return;
  button.disabled = true;
  try {
    reportSettings = await apiGet("/api/report/settings");
    reportPrice = reportSettings.price;
    put("reportResult", "");
    fillForm(careForms.reportForm, true);
    element("reportDialog").showModal();
  } catch (error) {
    alert(error.message);
  }
  button.disabled = false;
});

element("reportMails").addEventListener("change", ({ target }) => {
  const row = target.closest("[data-mail]");
  row.classList.toggle("off", row.querySelector("[data-when]").value === "off");
  if (!("own" in target.dataset)) return;
  const to = row.querySelector("[data-to]");
  to.hidden = !target.checked;
  if (target.checked) to.focus();
});

addField("reportAddress", "reportAddressAdd", () => {
  const input = element("reportAddress");
  const addresses = addressesIn(input.value);
  input.value = addresses.join(", ");
  if (!addresses.length || !input.checkValidity()) return input.reportValidity() && input.focus();
  reportPeople = [...new Set([...reportPeople, ...addresses])];
  input.value = "";
  drawReportPeople();
  showChange(careForms.reportForm);
  return input.focus();
});

element("reportPeople").addEventListener("click", ({ target }) => {
  if (!target.dataset.remove) return;
  reportPeople = reportPeople.filter((address) => address !== target.dataset.remove);
  drawReportPeople();
  showChange(careForms.reportForm);
});

element("reportToAlarms").addEventListener("click", () => {
  if (isChanged(careForms.reportForm) && !window.confirm(t("저장하지 않은 내용이 있습니다. 버리고 닫을까요?"))) return;
  element("reportDialog").close();
  openView("settings");
  document.querySelector('[data-care="alarms"]')?.click();
});

element("reportMails").addEventListener("click", async ({ target: button }) => {
  if (!("try" in button.dataset)) return;
  const { mail: kind } = button.closest("[data-mail]").dataset;
  button.disabled = true;
  button.textContent = t("보내는 중");
  put("reportResult", "");
  try {
    const { sent, partly, detail } = await apiPost("/api/report/test", { ...readReportForm(), kind });
    put("reportResult", careRow(partly ? { tone: "warn", title: t`${REPORT_KINDS.get(kind).name}: 일부에게만 보냈습니다`, detail: fromServer(detail) } : sent ? { tone: "ok", title: t`${REPORT_KINDS.get(kind).name}: 메일을 보냈습니다`, detail: `${detail}: ${t("도착했는지 확인하세요. 안 보이면 스팸함도 보세요.")}` } : { tone: "bad", title: t("메일을 보내지 못했습니다"), detail: fromServer(detail) }));
  } catch (error) {
    put("reportResult", careRow({ tone: "bad", title: t("메일을 보내지 못했습니다"), detail: error.message }));
  }
  button.disabled = false;
  button.textContent = t("지금 시험으로 보내기");
});

// --- one of the kinds ------------------------------------------------------------------------------

element("reportPrint").addEventListener("click", () => window.print());

addReportKind("whole", {
  name: t("종합 리포트"), about: t("한 기간에 있었던 일 모두"),
  icon: '<path d="M6 3h9l4 4v14H6zM15 3v4h4M9 12h7M9 16h7M9 8h3"/>',
  open: openReport, reset: resetReport,
  file: () => (reportData ? reportFile(t("리포트"), reportSpanName(reportData.range), reportData.cluster) : ""),
  foot: () => (reportData ? [reportData.cluster, reportSpanText(reportData.range)].filter(Boolean).join(" · ") : ""),
  draw: (wide = element("reportPaper").clientWidth >= 600) => { if (reportData && wide !== reportWide) drawReport(wide); }
});
