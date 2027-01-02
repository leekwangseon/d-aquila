// The screen "쿠버네티스": nodes, pods and who uses the GPUs. And its card in the settings under '연결'. The answers come from /api/kubernetes
// (backend/kube.py). In the menu only where a cluster was added. Loaded after settings.js, whose pieces it uses.

const KUBE_WHICH = { wrong: t("문제 있음"), gpu: t("GPU 쓰는 파드"), "": t("모두") };
const KUBE_WRONG = { crash: t("계속 다시 시작함"), image: t("이미지를 받지 못함"), start: t("시작하지 못함"), place: t("들어갈 노드가 없음"), failed: t("실패로 끝남") };
const KUBE_STATES = { ok: t("실행 중"), ending: t("끝나는 중"), waits: t("자리를 기다림"), starts: t("시작하는 중") };
const KUBE_SHORT = { memory: t("메모리가 모자람"), disk: t("디스크 공간이 모자람"), processes: t("프로세스가 너무 많음") };
const KUBE_TONES = { ok: "ok", bad: "bad", new: "off" };

let kubeData = null;
let kubeTrouble = "";
let kubeTurn = 0;
let kubeShown = ""; // the id of the cluster, where there are several
let kubeWhich = null; // null until somebody chose: what is wrong, where something is
let kubeFind = "";
let kubeWait = 0;

const inKube = () => currentView === "kubernetes";

function showKubeMenu(there) {
  installed.kubernetes = there;
  document.querySelector('.nav-item[data-view="kubernetes"]').hidden = !there;
}

function resetKube() {
  kubeTurn += 1;
  [kubeData, kubeTrouble, kubeShown, kubeWhich, kubeFind] = [null, "", "", null, ""];
  element("kubeSearch").value = "";
}

function openKube() {
  drawKube();
  loadKube();
}

async function loadKube() {
  if (document.hidden || !can("ops.view")) return;
  const turn = ++kubeTurn;
  const asked = new URLSearchParams({ id: kubeShown, which: kubeWhich ?? "auto", find: kubeFind });
  const answer = await apiGet(`/api/kubernetes?${asked}`, 20000).catch((error) => ({ failed: error.message }));
  if (turn !== kubeTurn) return;
  kubeTrouble = answer.failed || "";
  if (!answer.failed) kubeData = answer;
  drawKube();
}

// --- the page ---------------------------------------------------------------------------------------------

function kubeVerdict({ name, state, said, since, read, counts, nodes }) {
  const about = kubeData.clusters.length > 1 ? `${name}: ` : "";
  if (state === "bad") return careVerdict("bad", about + t("쿠버네티스를 볼 수 없습니다"), [fromServer(said), since ? t`${formatWhen(since * 1000)}부터입니다.` : "", read ? t`아래는 ${formatWhen(read * 1000)}의 값입니다.` : ""].filter(Boolean).join(" "));
  if (state === "new") return careVerdict("off", about + t("쿠버네티스를 읽고 있습니다"), t("1분 안에 나옵니다."));
  const [away, short, pods] = [counts.nodes - counts.ready, nodes.filter((node) => node.ready && node.short.length).length, counts.wrong];
  const wrong = [away && t`준비되지 않은 노드 ${away}대`, short && t`자원이 모자란 노드 ${short}대`, pods && t`문제 있는 파드 ${pods}개`].filter(Boolean);
  const detail = t`노드 ${counts.nodes}대와 파드 ${counts.pods}개를 1분마다 봅니다.`;
  return careVerdict(away ? "bad" : wrong.length ? "warn" : "ok", about + (wrong.join(", ") || t("모두 정상입니다")), detail);
}

function kubeSums({ counts }) {
  const tile = (name, value, more = "") => `<div><small>${name}</small><strong>${value}</strong><span>${more}</span></div>`;
  return [
    tile(t("준비된 노드"), `${counts.ready} / ${counts.nodes}`), tile(t("실행 중인 파드"), counts.running, counts.waits ? t`자리를 기다림 ${counts.waits}개` : ""),
    counts.gpus || counts.wanted ? tile(t("파드가 맡은 GPU"), `${counts.used} / ${counts.gpus}`, counts.wanted ? t`기다리는 파드가 원하는 GPU ${counts.wanted}개` : "") : ""
  ].join("");
}

const kubeChip = (tone, text) => `<span class="kube-chip ${tone}">${escapeHtml(text)}</span>`;

function kubeNode(node, withGpus) {
  const chips = [
    node.ready ? kubeChip("ok", t("준비됨")) : kubeChip("bad", t("준비되지 않음")), ...node.short.map((name) => kubeChip("warn", KUBE_SHORT[name])),
    node.closed ? kubeChip("off", t("새 파드를 받지 않음")) : ""
  ].join("");
  const name = node.server ? `<button class="text-action" type="button" data-kube-server="${escapeHtml(node.server)}">${escapeHtml(node.name)}</button>` : escapeHtml(node.name);
  const gpus = !node.gpus ? "-" : `<span class="kube-gpus"><meter min="0" max="${node.gpus}" value="${Math.min(node.used, node.gpus)}"></meter>${node.used} / ${node.gpus}</span>`;
  return `
    <tr class="${node.ready ? (node.short.length ? "warn" : "") : "bad"}">
      <td><strong>${name}</strong>${node.roles.length ? `<small>${escapeHtml(node.roles.join(", "))}</small>` : ""}</td>
      <td>${chips}${node.ready || !node.since ? "" : `<small>${t`${formatWhen(node.since * 1000)}부터`}</small>`}</td>
      ${withGpus ? `<td data-name="GPU">${gpus}</td>` : ""}<td data-name="${t("파드")}">${node.pods}</td><td data-name="${t("버전")}">${escapeHtml(node.version)}</td>
    </tr>`;
}

// Kinds that are not simply whole GPUs are named: a slice of one is less than one.
const gpuText = (gpus) => Object.entries(gpus).map(([name, count]) => (/^[^/]+\/gpu$/.test(name) ? `${count}` : `${count} (${name.split("/")[1]})`)).join(", ");

function kubePod(pod, withGpus) {
  const bad = pod.wrong;
  const state = bad ? kubeChip(bad === "failed" ? "warn" : "bad", KUBE_WRONG[bad]) : kubeChip(pod.state === "ok" ? "ok" : "off", KUBE_STATES[pod.state]);
  const why = [pod.memory && pod.restarts ? t("메모리 한도를 넘어 멈춘 적이 있습니다.") : "", pod.said].filter(Boolean).join(" ");
  return `
    <tr class="${bad ? (bad === "failed" ? "warn" : "bad") : ""}">
      <td><strong>${escapeHtml(pod.name)}</strong><small>${escapeHtml(pod.space)}</small></td>
      <td>${state}${why ? `<small>${escapeHtml(why)}</small>` : ""}</td>
      <td data-name="${t("다시 시작한 횟수")}">${pod.restarts}</td>${withGpus ? `<td data-name="GPU">${escapeHtml(gpuText(pod.gpus)) || "-"}</td>` : ""}
      <td data-name="${t("노드")}">${escapeHtml(pod.node) || "-"}</td><td data-name="${t("시작")}">${pod.since ? formatWhen(pod.since * 1000) : "-"}</td>
    </tr>`;
}

function drawKube() {
  if (!inKube()) return;
  const row = kubeData?.shown;
  element("kubeBody").hidden = !row || (row.state !== "ok" && !row.read);
  if (!row) return put("kubeVerdict", kubeTrouble ? careVerdict("warn", t("쿠버네티스의 상태를 불러오지 못했습니다"), kubeTrouble) : careVerdict("off", t("쿠버네티스를 읽고 있습니다"), ""));
  kubeShown = row.id;
  element("kubeClusters").hidden = kubeData.clusters.length < 2;
  put("kubeClusters", kubeData.clusters.map(({ id, name, state }) => `<button type="button" data-kube-cluster="${escapeHtml(id)}" aria-pressed="${id === row.id}">${escapeHtml(name)}${state === "bad" ? " !" : ""}</button>`).join(""));
  put("kubeVerdict", kubeVerdict(row) + (kubeTrouble ? `<p class="care-hint">${escapeHtml(t`새로 불러오지 못했습니다: ${kubeTrouble}`)}</p>` : ""));
  put("kubeSums", kubeSums(row));
  const withGpus = row.counts.gpus + row.counts.wanted > 0;
  const head = (...names) => `<thead><tr>${names.filter(Boolean).map((name) => `<th scope="col">${name}</th>`).join("")}</tr></thead>`;
  put("kubeNodes", `<table class="kube-table">${head(t("노드"), t("상태"), withGpus && "GPU", t("파드"), t("버전"))}<tbody>${row.nodes.map((node) => kubeNode(node, withGpus)).join("")}</tbody></table>`);
  put("kubeWhich", Object.entries(KUBE_WHICH).filter(([name]) => name !== "gpu" || withGpus).map(([name, text]) => `<button type="button" data-kube-which="${name}" aria-pressed="${name === kubeData.which}">${text}</button>`).join(""));
  put("kubePods", row.pods.length ? `<table class="kube-table">${head(t("파드"), t("상태"), t("다시 시작한 횟수"), withGpus && "GPU", t("노드"), t("시작"))}<tbody>${row.pods.map((pod) => kubePod(pod, withGpus)).join("")}</tbody></table>`
    : `<p class="care-hint">${kubeFind ? t("찾는 파드가 없습니다.") : kubeData.which === "wrong" ? t("문제 있는 파드가 없습니다.") : t("파드가 없습니다.")}</p>`);
  setText("#kubeMore", row.picked > row.pods.length ? t`${row.picked}개 가운데 ${row.pods.length}개를 보여 줍니다. 이름으로 찾으세요.` : row.more ? t("파드가 너무 많아 일부만 읽었습니다.") : "");
  return undefined;
}

document.querySelector('[data-view-panel="kubernetes"]').addEventListener("click", ({ target }) => {
  const { kubeCluster, kubeWhich: which, kubeServer } = target.closest("button")?.dataset || {};
  if (kubeServer) return showNode(kubeServer);
  if (kubeCluster === undefined && which === undefined) return undefined;
  if (kubeCluster !== undefined) [kubeShown, kubeWhich] = [kubeCluster, null];
  else kubeWhich = which;
  return loadKube();
});
element("kubeSearch").addEventListener("input", ({ target }) => {
  clearTimeout(kubeWait);
  kubeWait = setTimeout(() => {
    kubeFind = target.value.trim();
    if (kubeFind && kubeWhich === null) kubeWhich = ""; // Who looks for a name means all of them.
    loadKube();
  }, 300);
});

// --- the card in the settings --------------------------------------------------------------------------------

const KUBE_COMMAND = "bash scripts/kubernetes-reader.sh";
const kubeSay = (text, tone = "") => Object.assign(element("kubeSays"), { textContent: text, className: `care-hint ${tone}` });

function kubeCareRow(row) {
  const detail = row.state === "bad" ? fromServer(row.said) : row.state === "new" ? t("확인하는 중입니다.") : t`노드 ${row.nodes}대, 파드 ${row.pods}개`;
  return careRow({
    tone: KUBE_TONES[row.state], title: row.name, detail: `${detail} · ${row.address}`,
    after: `<span class="gear-buttons"><button class="ghost-action" type="button" data-kube-out="${escapeHtml(row.id)}">${t("빼기")}</button></span>`
  });
}

function drawKubeCare() {
  const data = careData.kube;
  element("kubeCard").hidden = !can("admin.manage") || onWindows();
  if (!data?.clusters) return;
  put("kubeRows", data.clusters.map(kubeCareRow).join("") || careRow({ tone: "off", title: t("쿠버네티스"), detail: t("쿠버네티스를 쓰고 있다면 노드와 파드의 상태, 파드가 맡은 GPU를 볼 수 있습니다.") }));
  put("kubeCommand", `<div class="command"><code>${KUBE_COMMAND}</code><button class="primary-action" type="button" data-copy>${t("복사")}</button></div>`);
}

function takeKube(answer) {
  careTurn += 1; // An answer that is on its way was asked before this change.
  careData.kube = answer;
  showKubeMenu(answer.clusters.length > 0);
  drawKubeCare();
}

element("kubeForm").addEventListener("submit", (event) => {
  event.preventDefault();
  const button = element("kubeSubmit");
  if (button.disabled) return;
  askWith(button, kubeSay, async () => {
    const code = element("kubeCode").value.trim();
    if (!code) return kubeSay(t("연결 코드를 붙여 넣으세요."), "bad");
    kubeSay(t("연결하고 있습니다. 답이 없으면 1분쯤 걸립니다."));
    const answer = await apiPost("/api/kubernetes", { code, name: element("kubeName").value.trim() });
    element("kubeForm").reset();
    takeKube(answer);
    const row = answer.clusters.find(({ id }) => id === answer.added);
    if (row?.state !== "ok") return kubeSay(inSentences([t`저장했습니다: ${row?.name}`, t`그런데 지금은 문제가 있습니다. ${fromServer(row?.said || "")}`]), "warn");
    return kubeSay(t`연결했습니다: ${row.name}. 노드 ${row.nodes}대, 파드 ${row.pods}개`, "ok");
  });
});
element("kubeRows").addEventListener("click", ({ target }) => {
  const button = target.closest("[data-kube-out]");
  const row = careData.kube?.clusters.find(({ id }) => id === button?.dataset.kubeOut);
  if (!row || !window.confirm(t`${row.name}을(를) 목록에서 뺄까요? 쿠버네티스의 읽기 계정은 그대로 남습니다.`)) return;
  askWith(button, kubeSay, async () => {
    takeKube(await apiPost("/api/kubernetes/remove", { id: row.id }));
    kubeSay(t`뺐습니다: ${row.name}. 읽기 계정도 지우려면 같은 명령을 --remove를 붙여 실행하세요.`, "ok");
  });
});
