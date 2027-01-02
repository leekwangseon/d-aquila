// How the servers and the switches are connected: the tab "연결 구조" on the screen "하드웨어". The answer comes from /api/links
// (backend/links.py). Loaded after parts.js, whose look it shares, and before app.js.

const LINK_NETS = { ethernet: t("이더넷"), infiniband: "InfiniBand", slurm: t("Slurm에 적힌 구성") };
const LINK_STATES = { ok: t("정상"), part: t("일부 끊김"), cut: t("연결 끊김"), off: t("서버 꺼짐"), unknown: t("알 수 없음") };
const LINK_BOX = { wide: 168, high: 48, gap: 28, between: 104, pad: 16, named: 24, chip: 92, chipHigh: 24, dot: 16, across: 12 };

let linkData = null;
let linkNet = ""; // which of the networks is shown
let linkChosen = ""; // the switch that somebody pressed

const shownNet = () => linkData?.nets.find((net) => net.kind === linkNet) || linkData?.nets[0];

function resetLinks() {
  [linkData, linkNet, linkChosen] = [null, "", ""];
}

// --- where everything stands --------------------------------------------------------------------------

// How large the box of a group is. A few servers have their names in there, and many are only dots.
function linkGroupSize({ members }) {
  const { named, chip, chipHigh, dot, across } = LINK_BOX;
  const few = members.length <= named;
  const columns = Math.min(few ? (members.length > 16 ? 3 : 2) : across, members.length);
  const rows = Math.ceil(members.length / columns);
  return { few, columns, wide: Math.max(columns * (few ? chip : dot) + 20, 124), high: rows * (few ? chipHigh : dot) + 42 };
}

// In a row, each as near as it gets to where it wants to be, and none over another.
function linkRow(items, gap) {
  const row = [...items].sort((a, b) => a.wish - b.wish || a.order - b.order);
  let end = -Infinity;
  row.forEach((item) => {
    item.x = Math.max(item.wish - item.wide / 2, end);
    end = item.x + item.wide + gap;
  });
  const off = row.reduce((sum, item) => sum + item.x + item.wide / 2 - item.wish, 0) / (row.length || 1);
  row.forEach((item) => { item.x -= off; });
}

function linkPlaces(net) {
  const { wide, high, gap, between, pad } = LINK_BOX;
  const top = Math.max(...net.switches.map(({ tier }) => tier));
  const switches = net.switches.map((one, order) => ({ ...one, order, wide, high }));
  const named = Object.fromEntries(switches.map((one) => [one.name, one]));
  const middle = (names) => names.reduce((sum, name) => sum + named[name].x + wide / 2, 0) / names.length;
  const groups = net.groups.map((one, order) => ({ ...one, ...linkGroupSize(one), order }));
  // What is no server and hangs only on the upper switches, such as the way out of the building, stands above them.
  const above = (group) => group.kind === "other" && top > 1 && group.switches.every((name) => named[name].tier > 1);
  const [upper, lower] = [groups.filter(above), groups.filter((group) => !above(group))];

  // The switches with servers come first, as wide apart as what hangs on them needs. Everything else goes by them.
  let x = 0;
  switches.filter(({ tier }) => tier === 1).forEach((one) => {
    const own = lower.filter((group) => group.switches[0] === one.name).reduce((sum, group) => sum + group.wide + gap, 0) - gap;
    const room = Math.max(wide, own);
    one.x = x + (room - wide) / 2;
    x += room + gap;
  });
  for (let tier = 2; tier <= top; tier += 1) {
    const row = switches.filter((one) => one.tier === tier);
    row.forEach((one) => {
      const below = net.links.flatMap(({ a, b }) => (a === one.name ? [b] : b === one.name ? [a] : [])).filter((name) => named[name].tier === tier - 1);
      one.wish = below.length ? middle(below) : 0;
    });
    linkRow(row, gap);
  }
  [upper, lower].forEach((row) => {
    row.forEach((group) => { group.wish = middle(group.switches); });
    linkRow(row, gap);
  });

  const all = [...switches, ...groups];
  const left = Math.min(...all.map((one) => one.x));
  const start = pad + (upper.length ? Math.max(...upper.map((group) => group.high)) + between - 40 : 0);
  switches.forEach((one) => { one.y = start + (top - one.tier) * (high + between); });
  upper.forEach((group) => { group.y = start - (between - 40) - group.high; });
  lower.forEach((group) => { group.y = start + (top - 1) * (high + between) + high + between - 20; });
  all.forEach((one) => { one.x += pad - left; });
  return { switches, groups, wide: Math.max(...all.map((one) => one.x + one.wide)) + pad, high: Math.max(...all.map((one) => one.y + one.high)) + pad };
}

// --- the picture ------------------------------------------------------------------------------------------

const linkTone = ({ count, cut, known }, dead) => (dead || (cut && cut >= count) ? "cut" : cut ? "part" : known ? "ok" : "unknown");

function linkLine(from, to, tone, words) {
  const [x1, x2] = [from.x + from.wide / 2, to.x + to.wide / 2];
  const level = from.y === to.y;
  const [y1, y2] = level ? [from.y, to.y] : [from.y + from.high, to.y];
  const bend = level ? -34 : (y2 - y1) / 2;
  const path = `M${x1.toFixed(1)} ${y1}C${x1.toFixed(1)} ${y1 + bend} ${x2.toFixed(1)} ${level ? y2 + bend : y2 - bend} ${x2.toFixed(1)} ${y2}`;
  return `<path class="link-line ${tone}" d="${path}"><title>${escapeHtml(words)}</title></path>`;
}

function linkSays(a, b, { count, cut, speed }) {
  return [`${a} – ${b}`, t`케이블 ${count}개`, cut ? t`${cut}개 끊김` : "", speed ? portSpeed(speed) : ""].filter(Boolean).join(" · ");
}

function linkPicture(net) {
  const places = linkPlaces(net);
  const named = Object.fromEntries(places.switches.map((one) => [one.name, one]));
  const chosen = named[linkChosen];
  const [lost, slower] = [new Set(chosen?.lost), new Set(chosen?.slower)];
  const dead = (name) => named[name].state === "down";
  const lines = [
    ...net.links.map((link) => {
      const [upper, lower] = [named[link.a], named[link.b]].sort((one, other) => one.y - other.y);
      return linkLine(upper, lower, linkTone(link, dead(link.a) || dead(link.b)), linkSays(upper.label, lower.label, link));
    }),
    ...places.groups.flatMap((group) => group.switches.map((name) => {
      const cut = group.members.filter((member) => member.gone.includes(name)).length;
      const tone = cut && cut === group.members.length ? "cut" : cut ? "part" : group.members.every(({ state }) => state === "unknown") ? "unknown" : "ok";
      const words = [`${named[name].label} – ${linkGroupName(group)}`, cut ? t`${cut}대 끊김` : ""].filter(Boolean).join(" · ");
      return group.y < named[name].y ? linkLine(group, named[name], tone, words) : linkLine(named[name], group, tone, words);
    }))
  ];
  const boxes = places.switches.map((one) => {
    const state = { ok: "", down: t("응답 없음"), unknown: t("알 수 없음") }[one.state];
    const says = state || (one.lost.length ? t`서버 ${one.lost.length}대의 유일한 길` : one.slower.length ? t("멈춰도 다른 길이 있음") : "");
    return `
      <g class="link-switch ${one.state}${one.name === linkChosen ? " chosen" : ""}" transform="translate(${one.x.toFixed(1)} ${one.y})" role="button" tabindex="0" aria-pressed="${one.name === linkChosen}" data-link-switch="${escapeHtml(one.name)}">
        <title>${escapeHtml([one.label, says].filter(Boolean).join(" · "))}</title>
        <rect width="${one.wide}" height="${one.high}" rx="3"/><text class="name" x="12" y="21">${escapeHtml(linkShort(one.label, 20))}</text><text class="more" x="12" y="38">${escapeHtml(linkShort(says || t("스위치"), 22))}</text>
      </g>`;
  });
  const groups = places.groups.map((group) => {
    const members = group.members.map((member, index) => {
      const [column, row] = [index % group.columns, Math.floor(index / group.columns)];
      const hit = lost.has(member.name) ? "lost" : slower.has(member.name) ? "slower" : "";
      const look = `link-member ${member.state} ${hit}`;
      const title = `<title>${escapeHtml([member.label, group.kind === "other" && member.state === "ok" ? "" : LINK_STATES[member.state]].filter(Boolean).join(" · "))}</title>`;
      const click = group.kind === "server" ? `role="button" tabindex="0" data-link-server="${escapeHtml(member.name)}"` : "";
      const { chip, chipHigh, dot } = LINK_BOX;
      return group.few ? `<g class="${look}" transform="translate(${10 + column * chip} ${32 + row * chipHigh})" ${click}>${title}<rect width="${chip - 4}" height="${chipHigh - 4}" rx="2"/><text x="7" y="14">${escapeHtml(linkShort(member.label, 12))}</text></g>`
        : `<g class="${look}" transform="translate(${10 + column * dot} ${32 + row * dot})" ${click}>${title}<rect width="${dot - 4}" height="${dot - 4}" rx="2"/></g>`;
    });
    return `<g class="link-group ${group.kind}" transform="translate(${group.x.toFixed(1)} ${group.y})"><rect width="${group.wide}" height="${group.high}" rx="3"/><text class="name" x="10" y="21">${escapeHtml(linkGroupName(group))}</text>${members.join("")}</g>`;
  });
  return `<svg width="${Math.ceil(places.wide)}" height="${Math.ceil(places.high)}" viewBox="0 0 ${Math.ceil(places.wide)} ${Math.ceil(places.high)}" role="group" aria-label="${t("서버와 스위치의 연결")}">${lines.join("")}${boxes.join("")}${groups.join("")}</svg>`;
}

const linkShort = (text, most) => (text.length > most ? `${text.slice(0, most - 1)}…` : text);
const linkGroupName = ({ kind, members }) => (kind === "server" ? t`서버 ${members.length}대` : t`그 밖의 장비 ${members.length}대`);

// --- the page ------------------------------------------------------------------------------------------------

function linkVerdict(net) {
  const members = net.groups.filter(({ kind }) => kind === "server").flatMap((group) => group.members);
  const [dead, cut, part] = [net.switches.filter(({ state }) => state === "down").length, ...["cut", "part"].map((state) => members.filter((member) => member.state === state).length)];
  const broken = net.links.reduce((sum, link) => sum + link.cut, 0);
  const wrong = [dead && t`응답이 없는 스위치 ${dead}대`, cut && t`연결이 끊긴 서버 ${cut}대`, part && t`일부만 연결된 서버 ${part}대`, broken && t`스위치 사이에서 끊긴 케이블 ${broken}개`].filter(Boolean);
  const unknown = net.switches.every(({ state }) => state === "unknown");
  const read = net.kind === "infiniband" && linkData.read ? t`케이블은 ${roughSpan(Math.max(serverSeconds() - linkData.read, 60))} 전에 읽었습니다.` : "";
  const detail = [t`스위치 ${net.switches.length}대와 서버 ${members.length}대의 연결입니다.`, read, net.kind === "slurm" ? t("Slurm 설정에 적힌 구성이라 지금 상태는 알 수 없습니다. 스위치를 더하면 상태도 나옵니다.") : ""].filter(Boolean).join(" ");
  if (wrong.length) return { level: dead || cut ? "bad" : "warn", title: wrong.join(", "), detail };
  return unknown ? { level: "unknown", title: t("지금 연결 상태는 알 수 없습니다"), detail } : { level: "ok", title: t("끊긴 연결이 없습니다"), detail };
}

function linkImpact(net) {
  const one = net.switches.find(({ name }) => name === linkChosen);
  if (!one) return `<p class="part-quiet">${t("스위치를 누르면, 그 스위치가 멈췄을 때 어느 서버와 작업이 영향을 받는지 나옵니다.")}</p>`;
  const jobs = (names) => new Set(names.flatMap((name) => linkData.jobs[name] || [])).size;
  const labels = Object.fromEntries(net.groups.flatMap(({ members }) => members.map(({ name, label }) => [name, label])));
  const part = (level, title, names, note) => (names.length ? `
    <div class="link-hit ${level}">${partMark(level)}<div><strong>${escapeHtml(title)}</strong><small>${escapeHtml([jobs(names) ? t`지금 그 서버에서 실행 중인 작업 ${jobs(names)}개` : "", note].filter(Boolean).join(" · "))}</small>
      <p>${names.slice(0, 60).map((name) => `<button class="log-chip" type="button" data-link-server="${escapeHtml(name)}">${escapeHtml(labels[name] || name)}</button>`).join("")}${names.length > 60 ? `<span>${t`외 ${names.length - 60}대`}</span>` : ""}</p></div></div>` : "");
  return `
    <header><h3>${escapeHtml(one.state === "down" ? t`${one.label} 스위치가 응답하지 않습니다` : t`${one.label} 스위치가 멈추면`)}</h3>${one.gear ? `<button class="ghost-action" type="button" data-link-gear="${escapeHtml(one.gear)}">${t("스위치 상태 보기")}</button>` : ""}</header>
    ${part("bad", t`서버 ${one.lost.length}대의 연결이 끊깁니다`, one.lost, t("다른 길이 없습니다."))}${part("warn", t`서버 ${one.slower.length}대는 다른 스위치로 계속 연결됩니다`, one.slower, t("느려질 수 있습니다."))}
    ${one.lost.length + one.slower.length ? "" : `<p class="part-quiet">${t("연결이 끊기는 서버가 없습니다.")}</p>`}`;
}

function drawConnections() {
  const net = shownNet();
  element("linkBody").hidden = !net;
  if (!net) {
    put("linkTop", partVerdict(partTrouble ? { level: "warn", title: t("연결 구조를 불러오지 못했습니다"), after: `<button class="ghost-action" type="button" data-part-again>${t("다시 시도")}</button>` }
      : linkData ? { level: "note", title: t("아직 아는 연결이 없습니다"), detail: t("스위치를 더하면 어느 서버가 어디에 꽂혀 있는지 그림으로 나옵니다.") } : { level: "unknown", title: t("연결 구조를 읽고 있습니다") }));
    return;
  }
  if (!net.switches.some(({ name }) => name === linkChosen)) linkChosen = net.switches.find(({ state }) => state === "down")?.name || "";
  put("linkTop", partVerdict(linkVerdict(net)));
  element("linkNets").hidden = linkData.nets.length < 2;
  put("linkNets", linkData.nets.map(({ kind }) => `<button type="button" data-link-net="${kind}" aria-pressed="${kind === net.kind}">${LINK_NETS[kind]}</button>`).join(""));
  put("linkPicture", linkPicture(net));
  put("linkImpact", linkImpact(net));
}

function pressLink(target) {
  const { linkNet: kind, linkSwitch: name, linkServer: server, linkGear: device } = target.closest("[data-link-net], [data-link-switch], [data-link-server], [data-link-gear]")?.dataset || {};
  if (server) return showNode(server);
  if (device) return openGear(device);
  if (!kind && !name) return undefined;
  if (kind) [linkNet, linkChosen] = [kind, ""];
  else linkChosen = linkChosen === name ? "" : name;
  return drawConnections();
}

document.querySelector('[data-hard-panel="links"]').addEventListener("click", ({ target }) => pressLink(target));
document.querySelector("#linkPicture").addEventListener("keydown", (event) => {
  if (!["Enter", " "].includes(event.key)) return;
  event.preventDefault();
  const pressed = event.target.dataset.linkSwitch;
  pressLink(event.target);
  if (pressed) document.querySelector(`[data-link-switch="${CSS.escape(pressed)}"]`)?.focus(); // The picture was drawn anew.
});
