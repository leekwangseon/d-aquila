// The live picture as large as the screen, for a television on the wall: how it is in big letters, what is wrong, the numbers and the clock.
// Nobody stands there with a mouse, so it has to say by itself when nothing arrives any more. Loaded after troubles.js and before app.js.

const WALL_ROWS = 5;
const WALL_LATE = 60000; // The page asks every 15 seconds, and some answers may take ten of them.
const WALL_STILL = 4000;
const wall = { open: false, came: 0, clock: null, still: null, awake: null };

function openWall(onTheWholeScreen) {
  if (wall.open) return;
  backToNow(); // Nobody at a television could tell that it shows last week.
  if (currentView !== "overview") openView("overview");
  Object.assign(wall, { open: true, came: Date.now(), clock: setInterval(drawWallClock, 1000) });
  setNaming(false);
  document.body.classList.add("wall");
  nameWallButton();
  tellAddress(true); // #wall: the page may load itself again after an update, and somebody may open it at the wall with this address.
  // The whole page and not only the picture, so that signing in again is seen as well. Without it, as on an iPhone, the picture fills the window.
  if (onTheWholeScreen) document.documentElement.requestFullscreen?.({ navigationUI: "hide" }).catch(() => {});
  keepAwake();
  showWallButtons();
  drawWall();
  drawWallClock();
  if (arrived) drawInPieces();
}

function closeWall() {
  if (!wall.open || isScreen()) return; // A television on the wall has no other screen.
  clearInterval(wall.clock);
  clearTimeout(wall.still);
  wall.open = false;
  document.body.classList.remove("wall", "wall-still", "wall-old");
  nameWallButton();
  tellAddress(true);
  if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
  wall.awake?.release();
  if (arrived) drawInPieces();
}

function nameWallButton() {
  element("wallButton").textContent = isScreen() ? t("TV 연결 끊기") : wall.open ? t("원래 크기로") : t("크게 보기");
}

// Only pages that were opened with https may do this.
async function keepAwake() {
  if (!wall.open || wall.awake || document.hidden) return;
  const awake = await navigator.wakeLock?.request("screen").catch(() => null);
  if (!awake) return;
  wall.awake = awake;
  awake.addEventListener("release", () => { wall.awake = null; });
  if (!wall.open) awake.release();
}

// The buttons are only there while somebody moves the mouse or presses a key.
function showWallButtons() {
  if (!wall.open) return;
  document.body.classList.remove("wall-still");
  clearTimeout(wall.still);
  wall.still = setTimeout(() => document.body.classList.add("wall-still"), WALL_STILL);
}

function wallRow(row) {
  const about = [whenTrouble(row), row.takenBy && t`${row.takenBy} 님이 보는 중`, row.detail].filter(Boolean).join(" · ");
  return `<li class="${row.level}"><span></span><strong>${escapeHtml(row.title)}</strong><small>${escapeHtml(about)}</small></li>`;
}

function drawWall() {
  if (!wall.open || !troubleSum) return;
  if (serverAnswers) wall.came = Date.now();
  const rows = foldTroubles([...troubleRowsNow.values()].filter(isOpen));
  element("wallBoard").dataset.level = troubleSum.level;
  setText("#wallState", troubleSum.title);
  setText("#wallText", rows.length ? "" : troubleSum.detail);
  put("wallRows", rows.slice(0, WALL_ROWS).map(wallRow).join("") + (rows.length > WALL_ROWS ? `<li class="more">${t`외 ${howMany(rows.slice(WALL_ROWS))}건`}</li>` : ""));
}

function drawWallClock() {
  const now = new Date(serverSeconds() * 1000);
  setText("#wallTime", now.toLocaleTimeString(LOCALE, { hour: "2-digit", minute: "2-digit", hourCycle: "h23" }));
  setText("#wallDay", now.toLocaleDateString(LOCALE, { month: "long", day: "numeric", weekday: "long" }));
  const late = Date.now() - wall.came > WALL_LATE;
  document.body.classList.toggle("wall-old", late);
  setText("#wallLate", late ? t`${formatClock(new Date(wall.came + serverAhead * 1000))}부터 새 값이 오지 않습니다` : "");
}

element("wallButton").addEventListener("click", () => (isScreen() ? disconnectScreen() : wall.open ? closeWall() : openWall(true)));
document.addEventListener("fullscreenchange", () => { if (!document.fullscreenElement) closeWall(); });
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && !isScreen() && !document.querySelector("dialog[open]")) closeWall();
  else showWallButtons();
});
document.addEventListener("pointermove", showWallButtons, { passive: true });
document.addEventListener("visibilitychange", keepAwake);
