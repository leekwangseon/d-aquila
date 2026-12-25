// What the screens say when an answer of the server is late, lost or empty. The last good one stays for five minutes, marked with its age.
// After that nobody can tell any more, and the screens say so with the reason. A number that nobody knows is never a 0.
// Loaded before app.js, which asks the questions.

const KEEP_ANSWERS = 300; // seconds
const goodAnswers = new Map(); // question -> { answer, at }: the last good one, however old it is
const lateAnswers = new Map(); // question -> { why, told }: those whose last answer was no good. told: D-aquila itself gave the reason.

const isLate = (name) => lateAnswers.has(name);
const lastGood = (name) => goodAnswers.get(name)?.answer;
// Not below 0: somebody may set the clock of the PC back meanwhile.
const ageOf = (name) => (goodAnswers.has(name) ? Math.abs(Date.now() - goodAnswers.get(name).at) / 1000 : Number.POSITIVE_INFINITY);
const isUnknown = (name) => isLate(name) && ageOf(name) >= KEEP_ANSWERS;
// One answer that got lost is no news, the next one is on its way.
const isAway = (name) => isLate(name) && ageOf(name) >= 60;
const whyLate = (...names) => names.map((name) => lateAnswers.get(name)?.why).find(Boolean) || "";

function forgetAnswers() {
  goodAnswers.clear();
  lateAnswers.clear();
}

// Gives the answer, or the last good one in its place. isGood: an answer can come and say nothing.
function keepAnswer(name, answer, isGood = true) {
  if (answer.absent) return answer; // Nobody asked for it.
  if (isGood && !answer.unavailable) {
    goodAnswers.set(name, { answer, at: Date.now() });
    lateAnswers.delete(name);
    return answer;
  }
  if (answer.refused) goodAnswers.delete(name); // This person may not see it any more.
  lateAnswers.set(name, { why: fromServer(answer.error) || t("서버의 응답이 늦습니다."), told: Boolean(answer.told) });
  return ageOf(name) < KEEP_ANSWERS ? lastGood(name) : answer;
}

// The oldest of these answers that the screens still show: { text: "3분 전 값", why }. null when all of them are of now.
function oldValue(...names) {
  const [name] = names.filter((one) => isLate(one) && ageOf(one) < KEEP_ANSWERS).sort((a, b) => ageOf(b) - ageOf(a));
  if (!name) return null;
  const age = ageOf(name);
  return { text: age < 60 ? t`${Math.max(Math.round(age / 5) * 5, 5)}초 전 값` : t`${Math.floor(age / 60)}분 전 값`, why: whyLate(name) };
}

// --- the summary ----------------------------------------------------------------------------

// Without Prometheus it comes all the same, with nothing but zeros. The numbers of this server alone must not take their place.
function keepSummary(answer) {
  const measuredBefore = Number(lastGood("summary")?.cluster_memory_measured_bytes) > 0;
  const isEmpty = !answer.unavailable && measuredBefore && !(Number(answer.cluster_memory_measured_bytes) > 0);
  return keepAnswer("summary", isEmpty ? { ...answer, error: t("Prometheus가 답하지 않습니다."), told: true } : answer, !isEmpty);
}

// --- the servers ----------------------------------------------------------------------------

const namesOfServer = (server) => [server.name, server.hostname, server.addr].filter(Boolean).map((name) => shortName(name).toLowerCase());
// Of this server only the name is still true.
const unsureServer = ({ name, addr, hostname, kind, storage, gres, gpu_total }) => ({ name, addr, hostname, kind, storage: storage && { roles: storage.roles }, gres, gpu_total, state: "UNKNOWN", unsure: true });

// Slurm is silent, and D-aquila tells of the other servers only. What Slurm said last stands in for a while, with what is measured now.
function besideSilentSlurm(answer) {
  const said = keepAnswer("slurm", { nodes: answer.nodes || [], unavailable: Boolean(answer.error), error: answer.error, told: true });
  const before = lastGood("slurm")?.nodes || [];
  if (!answer.error || answer.nodes?.length || !before.length) return answer;
  const others = answer.others || [];
  const byName = new Map(others.flatMap((server) => namesOfServer(server).map((name) => [name, server])));
  const nowOf = (node) => namesOfServer(node).map((name) => byName.get(name)).find(Boolean);
  if (said.unavailable) return { ...answer, others: [...others, ...before.filter((node) => !nowOf(node)).map((node) => ({ ...unsureServer(node), kind: "watched" }))] };
  const found = new Set(before.map(nowOf));
  const nodes = before.map((node) => {
    const { on = null, uptime_seconds, cpu_usage_percent, memory_usage_percent, spaces, storage } = nowOf(node) || {};
    return { ...node, on, uptime_seconds, cpu_usage_percent, memory_usage_percent, spaces, storage };
  });
  return { ...answer, nodes, others: others.filter((server) => !found.has(server)) };
}

function keepServers(answer) {
  const isGood = !answer.unavailable && Array.isArray(answer.nodes);
  const kept = keepAnswer("nodes", isGood ? besideSilentSlurm(answer) : answer, isGood);
  const before = lastGood("nodes");
  if ((kept.nodes && !kept.unavailable) || kept.absent || kept.refused || !before) return kept;
  // The servers are still there, so they do not vanish from the picture. How they are is not known.
  return { ...kept, nodes: (before.nodes || []).map(unsureServer), others: (before.others || []).map(unsureServer), labels: before.labels };
}

// Whether this cluster hands out its servers to jobs at all. The server knows it best, see slurm_here in d_aquila.py.
const usesSlurm = () => !onWindows() && (installed.slurm || latestNodes.length > 0 || jobs.length > 0);

// Slurm belongs to this cluster, also when it says nothing at the moment. One that was never there is not missed.
const expectsSlurm = () => !onWindows() && (Boolean(lastGood("slurm")?.nodes.length) || (troubleAnswer?.problems || []).some((row) => row?.key === "slurm.down:slurm"));
