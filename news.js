// "이번 업데이트로 바뀐 점" on the overview: a few lines with what is to do, until an administrator has read them. The texts come from /api/news in both
// languages (backend/news.json). Loaded after settings.js, whose rows it uses.

const NEWS_AT_ONCE = 8;
let newsAnswer = {};
let newsAll = false; // Somebody asked in the settings for all of it.
let newsSaid = ""; // Why it could not be written down that they were read.

const newsToShow = () => (newsAnswer.entries || []).filter((row) => newsAll || row.new).slice(0, newsAll ? undefined : NEWS_AT_ONCE);

function drawNews() {
  const rows = newsToShow();
  element("newsPanel").hidden = !rows.length;
  element("newsAgain").hidden = !newsAnswer.entries?.length;
  element("newsOld").hidden = !newsAnswer.old;
  setText("#newsOld", newsAnswer.old ? t`이 버전은 ${newsAnswer.old}일 전에 나왔습니다. GitHub에 새 버전이 있는지 확인하세요.` : "");
  element("newsDone").textContent = newsAll ? t("닫기") : t("확인했습니다");
  put("newsRows", rows.map(({ day, go, [LANGUAGE]: { title, text } }) => careRow({ tone: "todo", title, detail: newsAll ? `${day} · ${text}` : text, go: [go, t("보러 가기")] })).join("")
    + (newsSaid ? `<p class="form-error" role="alert">${escapeHtml(newsSaid)}</p>` : ""));
}

async function loadNews() {
  const asker = currentUser.username;
  const answer = can("admin.manage") ? await apiGet("/api/news").catch(() => ({})) : {};
  if (currentUser.username !== asker) return;
  newsAnswer = answer;
  drawNews();
}

element("newsDone").addEventListener("click", async () => {
  const [asker, names] = [currentUser.username, newsToShow().filter((row) => row.new).map((row) => row.id)];
  let [answer, said] = [newsAnswer, ""];
  element("newsDone").disabled = true;
  try {
    if (names.length) answer = await apiPost("/api/news", { read: names });
  } catch (error) {
    said = error.message;
  }
  element("newsDone").disabled = false;
  if (currentUser.username !== asker) return;
  [newsAnswer, newsAll, newsSaid] = [answer, newsAll && !!said, said];
  drawNews();
});

element("newsAgain").addEventListener("click", () => {
  newsAll = true;
  drawNews();
  openView("overview");
  element("newsPanel").scrollIntoView({ block: "center" });
});

// Another person signs in.
function resetNews() {
  [newsAnswer, newsAll, newsSaid] = [{}, false, ""];
  drawNews();
  loadNews();
}
