// Televisions on the wall that stay signed in. The first part is the television itself: on the page to sign in it asks for a number, shows it and waits
// until somebody has typed it in. The other part is the card "벽에 거는 TV" in the settings, where an administrator does that. The answers come from
// /api/screens (backend/screens.py). Loaded after settings.js, services.js and clusters.js, whose pieces it uses, and before app.js.

// This page is the one on such a television. It shows the wall and nothing else.
const isScreen = () => currentUser.role === "screen";

// --- on the television ---------------------------------------------------------------------------

let numberTurn = 0; // Goes up when the number on the page does not count any more.

function showNumber(shown) {
  element("loginForm").hidden = shown;
  element("screenCard").hidden = !shown;
}

function leaveNumber() {
  numberTurn += 1;
  showNumber(false);
}

// The key came with the number, and begins to count as soon as somebody has typed the number in.
async function waitForScreen(lasts) {
  const turn = ++numberTurn;
  const until = performance.now() + lasts;
  while (performance.now() < until) {
    setText("#screenLeft", t`${Math.ceil((until - performance.now()) / 60000)}분 안에 적으세요. 연결되면 이 화면이 저절로 바뀝니다.`);
    await wait(3);
    const auth = turn === numberTurn ? await apiGet("/api/auth/me").catch(() => null) : null;
    if (turn !== numberTurn) return;
    if (auth?.authenticated) {
      startSession(auth);
      return;
    }
  }
  setText("#screenNumber", "--- ---");
  setText("#screenLeft", t("이 번호를 쓸 수 있는 시간이 지났습니다."));
  element("screenAgain").hidden = false;
}

function askForNumber({ currentTarget: button }) {
  askWith(button, (text) => ["#loginMessage", "#screenLeft"].forEach((id) => setText(id, text)), async () => {
    const { number, minutes } = await apiPost("/api/auth/screen", {});
    setText("#screenNumber", `${number.slice(0, 3)} ${number.slice(3)}`);
    element("screenAgain").hidden = true;
    showNumber(true);
    waitForScreen(minutes * 60000);
  });
}

element("screenAsk").addEventListener("click", askForNumber);
element("screenAgain").addEventListener("click", askForNumber);
element("screenCancel").addEventListener("click", () => {
  leaveNumber();
  element("screenAsk").focus();
});

function disconnectScreen() {
  if (window.confirm(t("이 TV의 연결을 끊을까요? 로그인 화면으로 돌아가고, 다시 걸려면 번호를 새로 받아야 합니다."))) element("logoutButton").click();
}

// --- in the settings ------------------------------------------------------------------------------

const screenSay = (text, tone = "") => Object.assign(element("screenSays"), { textContent: text, className: `care-hint ${tone}` });

function screenRow(row) {
  const rests = row.last ? Math.max(serverSeconds() - row.last, 0) : null; // It asks every few seconds while it is on.
  const isOn = rests !== null && rests < 120;
  return careRow({
    tone: isOn ? "ok" : "off", title: row.name,
    detail: [isOn ? t("지금 켜져 있습니다") : row.last ? t`마지막으로 켜져 있던 때: ${clusterAgo(rests)}` : t("D-aquila가 켜진 뒤로 아직 켜지지 않았습니다"), row.from].filter(Boolean).join(" · "),
    after: `<button class="ghost-action" type="button" data-screen-out="${escapeHtml(row.id)}">${t("빼기")}</button>`
  });
}

function drawScreens() {
  const data = careData.screens;
  element("screensCard").hidden = !can("admin.manage") || careData.links?.auth?.mode === "disabled"; // Without a login nothing ever ends.
  put("screenRows", data?.screens ? data.screens.map(screenRow).join("") : data?.failed ? careRow({ tone: "off", title: t("확인할 수 없음"), detail: data.failed }) : "");
}

function takeScreens(answer) {
  careTurn += 1; // An answer that is on its way was asked before this change.
  careData.screens = answer;
  drawScreens();
}

element("screenForm").addEventListener("submit", (event) => {
  event.preventDefault();
  if (element("screenSubmit").disabled) return;
  askWith(element("screenSubmit"), screenSay, async () => {
    const [number, name] = [element("screenTyped").value.replace(/\D/g, ""), element("screenName").value.trim()];
    if (number.length !== 6) return screenSay(t("TV에 나온 번호 여섯 자리를 적으세요."), "bad");
    if (!name) return screenSay(t("TV의 이름을 적으세요."), "bad");
    takeScreens(await apiPost("/api/screens", { number, name }));
    element("screenForm").reset();
    return screenSay(t`연결했습니다: ${name}. TV에 곧 라이브 화면이 나옵니다.`, "ok");
  });
});

element("screenRows").addEventListener("click", ({ target }) => {
  const button = target.closest("[data-screen-out]");
  const row = button && careData.screens?.screens?.find((one) => one.id === button.dataset.screenOut);
  if (row && window.confirm(t`'${row.name}' TV를 뺄까요? 그 TV에는 로그인 화면이 나오고, 다시 걸려면 번호를 새로 받아야 합니다.`)) askWith(button, screenSay, async () => {
    takeScreens(await apiPost("/api/screens/remove", { id: row.id }));
    screenSay("");
  });
});

// Another person signs in.
function resetScreens() {
  element("screenForm").reset();
  screenSay("");
  put("screenRows", "");
}
