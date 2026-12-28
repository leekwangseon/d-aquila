// "이번 업데이트로 바뀐 점" on the overview: a few lines with what is to do, until an administrator has read them. The texts come from /api/news in both
// languages (backend/news.json). Loaded after settings.js, whose rows it uses.

const NEWS_FIRST = 5; // The others open with one press. One "확인했습니다" is for all of them, or the panel seems to stay.
let newsAnswer = {};
let newsAll = false; // Somebody asked in the settings for all of it.
let newsSaid = ""; // Why it could not be written down that they were read.

const newsToShow = () => (newsAnswer.entries || []).filter((row) => newsAll || row.new);

function drawNews() {
  const rows = newsToShow().map(({ day, go, [LANGUAGE]: { title, text } }) => careRow({ tone: "todo", title, detail: newsAll ? `${day} · ${text}` : text, go: [go, t("보러 가기")] }));
  const rest = newsAll ? [] : rows.slice(NEWS_FIRST);
  element("newsPanel").hidden = !rows.length;
  element("newsAgain").hidden = !newsAnswer.entries?.length;
  element("newsOld").hidden = !newsAnswer.old;
  setText("#newsOld", newsAnswer.old ? t`이 버전은 ${newsAnswer.old}일 전에 나왔습니다. GitHub에 새 버전이 있는지 확인하세요.` : "");
  element("newsDone").textContent = newsAll ? t("닫기") : t("확인했습니다");
  put("newsRows", rows.slice(0, rows.length - rest.length).join("")
    + (rest.length ? `<details class="advanced-fields"><summary>${t`${rest.length}개 더 보기`}</summary><div class="care-rows">${rest.join("")}</div></details>` : "")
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
