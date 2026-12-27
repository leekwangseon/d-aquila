// The card "다른 프로그램에서 읽기" at the end of the page of the links: who reads the numbers of D-aquila, and a key for each. The answers come from
// /api/readers (backend/readers.py). Loaded after settings.js and services.js, whose pieces it uses.

let readerMade = null; // { id, name, key } of the key that was just made. Nobody sees it again.

const readerSay = (text, tone = "") => Object.assign(element("readerSays"), { textContent: text, className: `care-hint ${tone}` });

// Where a program reaches D-aquila. This browser may have come through a tunnel.
function readerAddress() {
  const { way } = careData.readers;
  if (way.local_only) return `http://127.0.0.1:${onWindows() ? location.port : way.plain}/metrics`;
  if (["localhost", "127.0.0.1", "[::1]"].includes(location.hostname)) return `${way.encrypted ? "https" : "http"}://${way.host}:${way.port}/metrics`;
  return `${location.origin}/metrics`;
}

const copyLine = (text) => `<div class="command"><code>${escapeHtml(text)}</code><button class="ghost-action" type="button" data-copy>${t("복사")}</button></div>`;
const readAt = (row) => t`마지막으로 읽음: ${clusterAgo(Math.max(serverSeconds() - row.last, 0))}`;

function readerRow(row) {
  return careRow({
    tone: row.last && serverSeconds() - row.last < 600 ? "ok" : "off", title: row.name, detail: row.last ? readAt(row) : t("D-aquila가 켜진 뒤로 아직 읽지 않았습니다."),
    after: `<button class="ghost-action" type="button" data-reader-out="${escapeHtml(row.id)}">${t("빼기")}</button>`
  });
}

function readerMadeBox(row) {
  const close = `<button class="ghost-action" type="button" data-reader-close>${t("닫기")}</button>`;
  if (row.last) return `<div class="cluster-code" data-tone="ok">${careRow({ tone: "ok", title: t`${row.name}에서 읽어 갔습니다`, detail: t("이 키로 잘 읽고 있습니다."), after: close })}</div>`;
  return `
    <div class="cluster-code" data-tone="todo">
      <h4>${escapeHtml(t`${row.name}에 적을 키`)}</h4>
      <p class="care-hint">${t("지금 한 번만 보이니 바로 복사하세요. 이 키를 가진 사람은 누구나 읽을 수 있으니 다른 사람에게 보이지 않게 하세요.")}</p>
      ${copyLine(readerMade.key)}
      <div class="cluster-wait">${logIcon("wait")}<span>${t("처음 읽기를 기다리는 중입니다. 읽어 가면 여기에 바로 나옵니다.")}</span>${close}</div>
    </div>`;
}

function drawReaders() {
  const data = careData.readers;
  if (!data?.readers) return put("readerRows", data?.failed ? careRow({ tone: "off", title: t("확인할 수 없음"), detail: data.failed }) : "");
  const made = readerMade && data.readers.find((row) => row.id === readerMade.id);
  put("readerRows", data.readers.map(readerRow).join(""));
  put("readerMade", made ? readerMadeBox(made) : "");
  put("readerPlace", !data.readers.length ? "" : `
    <h4>${t("프로그램에 적을 주소")}</h4>
    ${copyLine(readerAddress())}
    ${data.way.local_only ? `<p class="care-hint">${t("D-aquila가 이 서버 안에서만 열리게 설치되어 있어, 이 서버에서 도는 프로그램만 읽을 수 있습니다.")}</p>` : ""}
    ${careData.way?.authority && !data.way.local_only ? `<p class="care-hint">${t("D-aquila가 스스로 만든 인증서를 쓰고 있습니다. '접속 암호화'에서 인증서 파일을 내려받아 그 프로그램에도 알려 주세요.")}</p>` : ""}`);
  return undefined;
}

function takeReaders(answer) {
  careTurn += 1; // An answer that is on its way was asked before this change.
  careData.readers = answer;
  if (answer.made) readerMade = answer.made;
  drawReaders();
}

element("readerForm").addEventListener("submit", (event) => {
  event.preventDefault();
  if (element("readerSubmit").disabled) return;
  askWith(element("readerSubmit"), readerSay, async () => {
    const name = element("readerName").value.trim();
    if (!name) return readerSay(t("이름을 적으세요."), "bad");
    takeReaders(await apiPost("/api/readers", { name }));
    element("readerForm").reset();
    return readerSay("");
  });
});

element("readersCard").addEventListener("click", ({ target }) => {
  const button = target.closest("button");
  if (!button) return undefined;
  if ("copy" in button.dataset) return copyBeside(button);
  if ("readerClose" in button.dataset) {
    readerMade = null;
    return drawReaders();
  }
  const row = careData.readers?.readers?.find((one) => one.id === button.dataset.readerOut);
  if (row && window.confirm(t`'${row.name}'의 키를 없앨까요? 그 프로그램은 바로 읽을 수 없게 됩니다.`)) return askWith(button, readerSay, async () => {
    takeReaders(await apiPost("/api/readers/remove", { id: row.id }));
    readerSay("");
  });
  return undefined;
});

// Another person signs in.
function resetReaders() {
  readerMade = null;
  element("readerForm").reset();
  readerSay("");
  ["readerRows", "readerMade", "readerPlace"].forEach((id) => put(id, ""));
}
