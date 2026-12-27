// What is kept, and where: how much Prometheus keeps, the copy that lies in another place, and the file for a question to somebody who helps.

// One line under the state of Prometheus. Only the one of D-aquila itself can be changed from here.
function keptRow(kept, own) {
  const { days, bytes, limit_days: longest, limit_bytes: most } = kept || {};
  if (bytes === undefined || days === undefined) return "";
  const long = longest && Math.round(longest * 10) / 10;
  const now = days < 1 ? t`아직 하루치가 되지 않았고, ${formatBytes(bytes)}를 쓰고 있습니다.` : t`${days}일치가 ${formatBytes(bytes)}를 쓰고 있습니다.`;
  const limit = long && most ? t`${long}일이 지나거나 ${formatBytes(most)}를 넘으면 오래된 것부터 지웁니다.`
    : long ? t`${long}일이 지나면 지웁니다. 크기 한도는 없습니다.` : most ? t`${formatBytes(most)}를 넘으면 오래된 것부터 지웁니다.` : "";
  return careRow({ tone: "off", title: t("보관하는 측정값"), detail: [now, limit].filter(Boolean).join(" ") }) + (own ? `
    <details class="advanced-fields"><summary>${t("보관 한도 바꾸기")}</summary>
      <p class="care-hint">${t("이 서버에서, 설치할 때 받은 d-aquila 폴더로 가서 날짜 수와 크기를 고쳐 실행합니다. 지금보다 줄이면 넘는 값은 지워지고, 다시 가져올 수 없습니다.")}</p>
      ${INSTALL_WITH("D_AQUILA_PROMETHEUS_DAYS=60 D_AQUILA_PROMETHEUS_MOST=100GB")}
    </details>` : "");
}

// Whether the disk of this server is the only place where the copies are.
function awayRow(away) {
  if (!away) return { tone: "off", title: t("사본을 이 서버의 디스크에만 둡니다"), detail: t("디스크가 고장 나면 함께 사라집니다. 한 달에 한 번은 아래에서 내려받아 다른 곳에 두세요.") };
  const last = away.last ? t`마지막으로 옮긴 때는 ${formatWhen(away.last * 1000)}입니다.` : t("아직 옮긴 사본이 없습니다.");
  if (away.trouble) return { tone: "warn", title: t("사본을 다른 곳에 두지 못했습니다"), detail: `${fromServer(away.trouble)} ${last} ${t("한 시간마다 자동으로 다시 시도합니다.")}` };
  if (away.same_disk) return { tone: "warn", title: t`같은 디스크에 한 부 더 있습니다: ${away.folder}`, detail: t("디스크가 고장 나면 함께 사라집니다. 다른 서버의 저장소에 있는 폴더로 바꾸세요.") };
  if (!away.last) return { tone: "off", title: t`다른 곳에도 둡니다: ${away.folder}`, detail: t("아직 옮긴 사본이 없습니다. 밤에 사본을 만들면 한 시간 안에 옮깁니다.") };
  if (away.same_disk === null) return { tone: "off", title: t`한 부 더 있습니다: ${away.folder}`, detail: `${t("다른 디스크인지 확인하지 못했습니다. 같은 디스크라면 고장 날 때 함께 사라집니다. 다른 서버의 저장소에 있는 폴더가 안전합니다.")} ${last}` };
  return { tone: "ok", title: t`다른 곳에도 있습니다: ${away.folder}`, detail: t`마지막으로 옮긴 때는 ${formatWhen(away.last * 1000)}입니다. 그곳에는 마지막 14개를 남깁니다.` };
}

function drawAway() {
  if (!careData.backups?.copies) return;
  const { away } = careData.backups;
  put("backupAway", careRow(awayRow(away)) + (onWindows() || (away && !away.trouble && away.same_disk === false) ? "" : `
    <details class="advanced-fields"><summary>${away ? t("둘 곳 바꾸기") : t("다른 곳에도 자동으로 두기")}</summary>
      <p class="care-hint">${t("다른 서버의 저장소를 이 서버에 연결(마운트)하고, 그 안에 폴더를 하나 만드세요. 그다음 설치할 때 받은 d-aquila 폴더로 가서, 폴더 이름을 고쳐 다음을 실행합니다. 매일 밤 만드는 사본이 그곳에도 놓입니다.")}</p>
      ${INSTALL_WITH("D_AQUILA_COPY_DIR=/mnt/backup/d-aquila")}
      <p class="care-hint warn">${t("사본에는 비밀번호가 들어 있습니다. 여러 사람이 여는 폴더에는 두지 마세요.")}</p>
    </details>`));
}

["prometheusLink", "backupAway"].forEach((id) => element(id).addEventListener("click", ({ target }) => {
  if ("copy" in target.dataset) copyBeside(target);
}));

// --- the file for a question to somebody who helps ---------------------------------------------

// What is saved is what the window shows, letter by letter. D-aquila sends it nowhere.
let [supportFile, supportTurn] = [null, 0];

function resetSupport() {
  [supportFile, supportTurn] = [null, supportTurn + 1];
  element("supportText").textContent = "";
  element("supportSave").disabled = true;
}

element("supportOpen").addEventListener("click", async () => {
  const [dialog, text] = [element("supportDialog"), element("supportText")];
  resetSupport();
  text.textContent = t("모으고 있습니다. 답하지 않는 서버가 있으면 20초쯤 걸립니다.");
  dialog.showModal();
  const turn = supportTurn;
  let made;
  try {
    made = await apiGet("/api/support", 40000);
  } catch (error) {
    made = { failed: error.message };
  }
  if (turn !== supportTurn) return; // Closed meanwhile, or somebody else is here.
  supportFile = made.failed ? null : made;
  text.textContent = made.failed || made.text;
  text.scrollTop = 0;
  element("supportSave").disabled = !supportFile;
});

// Whoever only has to sign in again finds it as it was. resetCare empties it for the next person.
element("supportDialog").addEventListener("close", ({ target }) => { if (!("covered" in target.dataset)) resetSupport(); });

element("supportSave").addEventListener("click", () => {
  const link = document.createElement("a");
  link.href = URL.createObjectURL(new Blob([supportFile.text], { type: "text/plain" }));
  link.download = supportFile.name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 60000);
});
