// Slurm screens: my jobs, the whole queue, job detail with live output, and the submit form.
// Loaded before app.js. Nothing here uses app.js until the page is running.

const JOB_STATES = {
  running: t("실행 중"),
  pending: t("대기 중"),
  configuring: t("노드 준비 중"),
  completing: t("마무리 중"),
  suspended: t("일시 정지"),
  completed: t("완료"),
  failed: t("실패"),
  cancelled: t("취소됨"),
  timeout: t("시간 초과"),
  out_of_memory: t("메모리 부족"),
  node_fail: t("노드 장애"),
  boot_fail: t("노드 부팅 실패"),
  preempted: t("다른 작업에 밀림"),
  deadline: t("기한 초과"),
  requeued: t("다시 대기"),
  unknown: t("결과 기록 없음")
};

const FAILED_STATES = ["failed", "timeout", "out_of_memory", "node_fail", "boot_fail", "deadline"];
const ACTIVE_STATES = ["running", "pending", "configuring", "completing", "suspended", "requeued"];

const PENDING_REASONS = {
  Priority: t("우선순위가 높은 작업이 먼저 실행됩니다"),
  Resources: t("빈 자원을 기다립니다"),
  Dependency: t("선행 작업이 끝나기를 기다립니다"),
  DependencyNeverSatisfied: t("선행 작업이 조건을 채우지 못해 실행되지 않습니다"),
  JobHeldUser: t("보류 중입니다"),
  JobHeldAdmin: t("관리자가 보류했습니다"),
  BeginTime: t("예약한 시작 시각을 기다립니다"),
  PartitionTimeLimit: t("제한 시간이 파티션 최대 시간을 넘어 실행되지 않습니다"),
  PartitionNodeLimit: t("노드 수가 파티션 한도를 넘어 실행되지 않습니다"),
  PartitionDown: t("파티션이 멈춰 있습니다"),
  PartitionInactive: t("파티션이 멈춰 있습니다"),
  ReqNodeNotAvail: t("필요한 노드를 지금 쓸 수 없습니다"),
  PartitionConfig: t("요청한 자원이 파티션 구성과 맞지 않아 실행되지 않습니다"),
  BadConstraints: t("조건에 맞는 노드가 없습니다"),
  JobArrayTaskLimit: t("배열의 동시 실행 한도에 걸려 기다립니다"),
  Licenses: t("라이선스를 기다립니다")
};

const ACTION_LABELS = { cancel: t("작업 취소"), hold: t("보류"), release: t("보류 해제"), requeue: t("처음부터 다시 실행") };

let jobTab = "mine";
let myJobIds = new Set();
let pastJobs = null;
let pastTurn = 0; // goes up with every question for them
let submitOptions = null;
let openJob = null;
let jupyterTimer = null;
let submitMode = "job";
let outputTimer = null;

function jobStateLabel(status) {
  const kind = status === "running" ? "running"
    : status === "completed" ? "completed"
      : FAILED_STATES.includes(status) ? "failed"
        : ACTIVE_STATES.includes(status) ? "pending" : "neutral";
  return `<span class="status-pill ${kind}">${escapeHtml(JOB_STATES[status] || status)}</span>`;
}

function pendingReason(reason) {
  const key = String(reason || "").split(/[,\s(]/)[0];
  if (!key) return "";
  if (PENDING_REASONS[key]) return PENDING_REASONS[key];
  if (/^QOS/.test(key)) return t`QOS 한도로 대기합니다 (${key})`;
  if (/^(Assoc|MaxCpu|MaxGRES|MaxMem)/.test(key)) return t`계정 한도로 대기합니다 (${key})`;
  return reason;
}

function jobSize(job) {
  const parts = [];
  if (Number(job.gpus)) parts.push(`GPU ${job.gpus}`);
  parts.push(`CPU ${job.cpus || "-"}`);
  if (job.memory) parts.push(formatSlurmMemory(job.memory));
  if (Number(job.nodes) > 1) parts.push(t`노드 ${job.nodes}`);
  return parts.join(" · ");
}

function megabytesOf(value) {
  const match = String(value ?? "").match(/^([\d.]+)([KMGT]?)/i);
  return match ? Number(match[1]) * { K: 1 / 1024, "": 1, M: 1, G: 1024, T: 1024 * 1024 }[match[2].toUpperCase()] : 0;
}

function formatSlurmMemory(value) {
  const megabytes = megabytesOf(value);
  if (!megabytes) return value;
  return megabytes >= 1024 ? `${Math.round((megabytes / 1024) * 10) / 10}GB` : `${Math.round(megabytes)}MB`;
}

function formatSpan(seconds) {
  const total = Math.floor(Number(seconds) / 60);
  const [days, hours, minutes] = [Math.floor(total / 1440), Math.floor(total / 60) % 24, total % 60];
  return [days && t`${days}일`, hours && t`${hours}시간`, minutes && t`${minutes}분`].filter(Boolean).join(" ");
}

// Without the small parts, which nobody needs in a long span: "12일 4시간", or only "12일".
function roughSpan(seconds, parts = 2) {
  const largest = seconds >= 86400 ? 86400 : seconds >= 3600 ? 3600 : 60;
  const step = parts > 1 && largest > 60 ? largest / (largest === 86400 ? 24 : 60) : largest;
  return formatSpan(Math.floor(seconds / step) * step);
}

function formatDuration(value) {
  const match = String(value).match(/^(?:(\d+)-)?(\d+):(\d+):(\d+)$/);
  if (!match) return value;
  const [days, hours, minutes] = match.slice(1, 4).map((part) => Number(part || 0));
  return formatSpan(((days * 24 + hours) * 60 + minutes) * 60) || value;
}

function formatWhen(value) {
  const date = value ? new Date(value) : null;
  if (!date || Number.isNaN(date.getTime())) return "-";
  const sameYear = date.getFullYear() === new Date().getFullYear();
  return date.toLocaleString(LOCALE, { year: sameYear ? undefined : "numeric", month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
}

// --- Lists ---------------------------------------------------------------

function matchesSearch(job, query) {
  const text = query.trim().toLowerCase();
  return !text || [job.id, job.name, job.user, job.partition, job.account, job.nodelist].join(" ").toLowerCase().includes(text);
}

const JOB_ROWS = 300; // More of them hold a slow PC too long.

// Several tables list jobs. cells: what this one says of a job
function putJobs(table, rows, cells, more = "") {
  const all = [rows.length > JOB_ROWS ? t`작업 ${rows.length}개 중 ${JOB_ROWS}개만 표시합니다. 검색이나 필터로 좁혀 보세요.` : "", more].filter(Boolean).join(" ");
  const shown = rows.slice(0, JOB_ROWS).map((job) => [job.id, cells(job)]);
  putRows(table, shown, all && `<tr><td class="table-empty" colspan="${shown[0][1].length}">${all}</td></tr>`);
}

function jobNameCell(job) {
  return `<td><button class="job-link" type="button" data-job-id="${escapeHtml(job.id)}" title="${escapeHtml(job.name || "")}"><strong>${escapeHtml(job.name || t("(이름 없음)"))}</strong><small>${escapeHtml(job.id)}</small></button></td>`;
}

function jobWhereabouts(job) {
  if (job.status === "pending") return pendingReason(job.reason);
  return job.nodelist || "";
}

function emptyRow(columns, title, detail) {
  return `<tr><td class="table-empty" colspan="${columns}"><strong>${escapeHtml(title)}</strong><br>${escapeHtml(detail)}</td></tr>`;
}

function renderJobs(query = "") {
  renderJobFilters();
  renderMyJobs(query);
  renderQueue(query);
  renderPastJobs(query);

  const ids = new Set(jobs.filter((job) => job.mine).map((job) => job.base_id));
  const someFinished = [...myJobIds].some((id) => !ids.has(id));
  if (!latestJobError) {
    if (pastJobs === null || someFinished) loadPastJobs();
    myJobIds = ids;
  }
}

function renderMyJobs(query) {
  const mine = jobs.filter((job) => job.mine);
  const running = mine.filter((job) => job.status === "running").length;
  const pending = countJobs(mine.filter((job) => job.status === "pending"));
  setText("#myJobSummary", mine.length ? t`실행 중 ${running}개, 대기 중 ${pending}개` : t("지금 실행 중이거나 대기 중인 작업이 없습니다."));
  const rows = mine.filter((job) => matchesSearch(job, query));
  const table = document.querySelector("#myJobTable");
  if (latestJobError) {
    putRows(table, [], emptyRow(6, t("작업 목록을 불러오지 못했습니다"), latestJobError));
  } else if (!rows.length) {
    putRows(table, [], mine.length
      ? emptyRow(6, t("검색 결과 없음"), t("검색어에 맞는 작업이 없습니다."))
      : emptyRow(6, t("진행 중인 작업 없음"), t("위의 '작업 제출'을 누르면 새 작업을 보낼 수 있습니다.")));
  } else {
    putJobs(table, rows, (job) => [
      jobNameCell(job),
      `<td>${jobStateLabel(job.status)}<small class="cell-note">${escapeHtml(jobWhereabouts(job))}</small></td>`,
      `<td>${escapeHtml(job.partition)}</td>`,
      `<td>${escapeHtml(jobSize(job))}</td>`,
      `<td>${job.status === "pending" ? "-" : escapeHtml(job.elapsed)} / ${escapeHtml(job.limit)}</td>`,
      `<td>${escapeHtml(formatWhen(job.submit_time))}</td>`
    ]);
  }
}

function renderQueue(query) {
  const user = document.querySelector("#jobUserFilter")?.value || "all";
  const state = document.querySelector("#jobStateFilter")?.value || "all";
  const rows = jobs.filter((job) => matchesSearch(job, query)
    && (user === "all" || job.user === user)
    && (state === "all" || job.status === state));
  // Whoever types a whole number means this job, also where hundreds have it somewhere inside.
  const exact = rows.findIndex((job) => String(job.id) === query.trim());
  if (exact > 0) rows.unshift(...rows.splice(exact, 1));
  const table = document.querySelector("#jobTable");
  if (latestJobError) {
    putRows(table, [], emptyRow(7, t("작업 목록을 불러오지 못했습니다"), latestJobError));
    return;
  }
  if (!rows.length) {
    putRows(table, [], emptyRow(7, t("표시할 작업 없음"), jobs.length ? t("조건에 맞는 작업이 없습니다.") : t("지금은 큐가 비어 있습니다.")));
    return;
  }
  putJobs(table, rows, (job) => [
    jobNameCell(job),
    `<td>${escapeHtml(job.user)}</td>`,
    `<td>${jobStateLabel(job.status)}<small class="cell-note">${escapeHtml(jobWhereabouts(job))}</small></td>`,
    `<td>${escapeHtml(job.partition)}</td>`,
    `<td>${escapeHtml(jobSize(job))}</td>`,
    `<td>${job.status === "pending" ? "-" : escapeHtml(job.elapsed)} / ${escapeHtml(job.limit)}</td>`,
    `<td>${escapeHtml(formatWhen(job.submit_time))}</td>`
  ]);
}

function renderJobFilters() {
  const filter = document.querySelector("#jobUserFilter");
  if (!filter) return;
  const current = filter.value || "all";
  const users = Array.from(new Set(jobs.map((job) => job.user).filter(Boolean))).sort();
  put(filter, `<option value="all">${t("모든 사용자")}</option>${users.map((user) => `<option value="${escapeHtml(user)}">${escapeHtml(user)}</option>`).join("")}`);
  filter.value = users.includes(current) ? current : "all";
}

async function loadPastJobs() {
  if (document.body.classList.contains("windows-edition") || onlyWatches()) return;
  const whose = currentUser.username;
  pastJobs = pastJobs || { jobs: [], loading: true };
  const turn = ++pastTurn;
  const days = document.querySelector("#pastJobDays")?.value || "7";
  const answer = await apiGet(`/api/jobs/history?days=${days}`, 30000).catch((error) => ({ jobs: [], error: error.message }));
  if (whose !== currentUser.username) return; // Somebody else has signed in since.
  if (turn !== pastTurn) return; // Half a year takes longer than one day, which somebody may have chosen meanwhile.
  pastJobs = answer;
  renderPastJobs(searchInput.value);
}

function renderPastJobs(query) {
  const table = document.querySelector("#pastJobTable");
  if (!table || !pastJobs) return;
  const note = document.querySelector("#pastJobNote");
  // A job still in the queue belongs to the table above, not here.
  const active = new Set(jobs.map((job) => job.id));
  const all = pastJobs.jobs.filter((job) => !active.has(job.id) && !(ACTIVE_STATES.includes(job.status) && active.has(job.base_id)));
  const rows = all.filter((job) => matchesSearch(job, query));
  // Whoever finds nothing has to know as well that not all are here.
  const older = pastJobs.total > pastJobs.jobs.length ? t`이 기간에 끝난 작업 ${pastJobs.total}개 가운데 마지막 ${pastJobs.jobs.length}개까지만 찾을 수 있습니다.` : "";
  note.textContent = pastJobs.source === "d-aquila"
    ? t("이 클러스터의 Slurm 작업 기록(sacct)을 읽을 수 없어, D-aquila에서 제출한 작업만 표시합니다.")
    : t("끝난 작업의 출력과 스크립트를 다시 볼 수 있습니다.");
  if (pastJobs.error) {
    putRows(table, [], emptyRow(6, t("지난 작업을 불러오지 못했습니다"), pastJobs.error));
  } else if (!rows.length) {
    putRows(table, [], emptyRow(6, pastJobs.loading ? t("불러오는 중") : t("지난 작업 없음"), pastJobs.loading ? t("잠시만 기다리세요.") : all.length ? [t("검색어에 맞는 작업이 없습니다."), older].filter(Boolean).join(" ") : t("이 기간에 끝난 작업이 없습니다.")));
  } else {
    putJobs(table, rows, (job) => [
      jobNameCell(job),
      `<td>${jobStateLabel(ACTIVE_STATES.includes(job.status) ? "unknown" : job.status)}</td>`,
      `<td>${escapeHtml(job.partition)}</td>`,
      `<td>${escapeHtml(jobSize(job))}</td>`,
      `<td>${escapeHtml(job.elapsed || "-")}</td>`,
      `<td>${escapeHtml(formatWhen(job.end_time || job.submit_time))}</td>`
    ], older);
  }
}

function renderMyApprovals() {
  const target = document.querySelector("#myApprovals");
  if (!target) return;
  const labels = { pending: t("승인을 기다립니다"), approved: t("승인됨"), rejected: t("반려됨") };
  const rows = latestApprovals.filter((item) => item.requester === currentUser.username && labels[item.status]).slice(0, 5);
  target.hidden = !rows.length;
  put(target, rows.map((item) => `
    <div class="ops-row ${escapeHtml(item.status)}">
      <div>
        <strong>${escapeHtml(item.parameters?.name || ownName(item.template_name))}</strong>
        <small>${escapeHtml(fromServer(item.auto_submit_error) || [labels[item.status], item.comment].filter(Boolean).join(" · "))}</small>
      </div>
      ${item.status === "approved" ? `<button class="primary-action" type="button" data-submit-approval="${escapeHtml(item.id)}">${t("제출")}</button>` : ""}
    </div>
  `).join(""));
}

const JOB_DIALOG_PARTS = ["jobDialogState", "jobDialogFacts", "jobDialogActions", "jobDialogTasks"];

// Nothing of one person stays for the next one who signs in on the same page: not their jobs, their script, their folder or their mail address.
function resetJobs() {
  [jobs, latestApprovals, pastJobs, myJobIds, submitOptions, openJob, pickerPath, jobDraft] = [[], [], null, new Set(), null, null, "", false];
  clearTimeout(outputTimer);
  clearTimeout(jupyterTimer);
  submitForm().reset();
  typedFields.clear();
  forgetScript();
  document.querySelector("#advancedFields").open = false;
  ["myApprovals", ...JOB_DIALOG_PARTS].forEach((id) => put(id, ""));
  ["#myJobTable", "#jobTable", "#pastJobTable", "#pickerList", "#accountChoices", "#qosChoices"]
    .forEach((selector) => { document.querySelector(selector).innerHTML = ""; });
  ["#jobDialogTitle", "#jobDialogId", "#jobDialogError", "#jobOutput", "#jobOutputPath", "#pickerPath", "#submitError", "#submitNotice"].forEach((selector) => setText(selector, ""));
}

function selectJobTab(tab) {
  jobTab = tab;
  document.querySelectorAll("[data-job-tab]").forEach((button) => {
    const selected = button.dataset.jobTab === tab;
    button.classList.toggle("active", selected);
    button.setAttribute("aria-selected", String(selected));
  });
  document.querySelectorAll("[data-job-panel]").forEach((panel) => {
    panel.hidden = panel.dataset.jobPanel !== tab;
  });
}

// --- Job detail ----------------------------------------------------------

function cleanOutput(text) {
  return text
    .replace(/\x1b\[[0-9;?]*[A-Za-z]/g, "")
    .replace(/\r\n/g, "\n")
    .replace(/[^\n]*\r(?=[^\r\n])/g, "") // A progress bar rewrites its line. Keep the latest version.
    .replace(/\r/g, "");
}

async function showJob(jobId) {
  clearTimeout(outputTimer);
  clearTimeout(jupyterTimer);
  document.querySelector("#jupyterPanel").hidden = true;
  openJob = { id: jobId, tab: "stdout", raw: "", offset: -1, job: null };
  const dialog = document.querySelector("#jobDialog");
  setText("#jobDialogTitle", jobId);
  setText("#jobDialogId", t("불러오는 중"));
  JOB_DIALOG_PARTS.forEach((id) => put(id, ""));
  setText("#jobDialogError", "");
  if (!dialog.open) dialog.showModal();
  if (onlyWatches()) {
    await followJob();
    return;
  }
  await refreshJobDetail();
  selectOutputTab("stdout");
}

// Where D-aquila only watches there is no output to follow, so the facts alone stay up to date.
async function followJob() {
  const current = openJob;
  await refreshJobDetail();
  if (openJob === current && ACTIVE_STATES.includes(current?.job?.status)) outputTimer = setTimeout(followJob, 10000);
}

async function refreshJobDetail() {
  const current = openJob;
  if (!current) return;
  try {
    const data = await apiGet(`/api/jobs/${encodeURIComponent(current.id)}`, 30000);
    if (openJob !== current) return;
    current.job = data.job;
    renderJobDetail(data);
    if (data.job.jupyter && ACTIVE_STATES.includes(data.job.status)) {
      if (!current.jupyter) followJupyter();
    } else {
      document.querySelector("#jupyterPanel").hidden = true;
    }
  } catch (error) {
    if (openJob === current) setText("#jobDialogError", error.message);
  }
}

// "0:9" is a program that signal 9 ended, and not one that ended well.
function exitText(code) {
  const [, status, signal] = String(code).match(/^(\d+):(\d+)$/) || [];
  return Number(signal) ? t`종료 신호 ${signal}` : t`종료 코드 ${status ?? code}`;
}

function renderJobDetail({ job, actions }) {
  const active = ACTIVE_STATES.includes(job.status);
  setText("#jobDialogTitle", job.name || job.id);
  setText("#jobDialogId", t`작업 ${job.id}${job.mine ? "" : ` · ${job.user}`}`);
  const reason = job.status === "pending" ? pendingReason(job.reason) : job.status === "failed" && job.exit_code ? exitText(job.exit_code) : "";
  put("jobDialogState", `${jobStateLabel(job.status)}<span>${escapeHtml(reason)}</span>`);

  const facts = [
    [t("파티션"), job.partition],
    [t("자원"), jobSize(job)],
    [t("실행 노드"), job.nodelist],
    [t("경과 / 제한"), `${job.elapsed || "-"} / ${job.limit || "-"}`],
    [t("제출", "time"), formatWhen(job.submit_time)],
    [job.status === "pending" ? t("예상 시작") : t("시작", "time"), job.start_time ? formatWhen(job.start_time) : ""],
    [t("종료"), !active && job.end_time ? formatWhen(job.end_time) : ""],
    [t("Slurm 계정"), job.account],
    ["QOS", job.qos],
    [t("선행 작업"), job.dependency],
    [t("작업 폴더"), job.workdir]
  ].filter(([, value]) => value);
  put("jobDialogFacts", facts.map(([label, value]) => `<div><dt>${label}</dt><dd>${escapeHtml(value)}</dd></div>`).join(""));

  const buttons = actions.map((action) => `<button class="${action === "cancel" ? "danger-action" : "ghost-action"}" type="button" data-job-action="${action}">${ACTION_LABELS[action]}</button>`);
  if (job.mine && can("jobs.submit")) {
    buttons.push(`<button class="ghost-action" type="button" data-job-resubmit>${t("같은 설정으로 새로 제출")}</button>`);
    if (job.workdir && opensFiles()) buttons.push(`<button class="ghost-action" type="button" data-job-folder>${t("작업 폴더 열기")}</button>`);
  }
  put("jobDialogActions", buttons.join(""));
  put("jobDialogTasks", job.tasks
    ? `<strong>${t("작업 배열")}</strong><div>${job.tasks.map((task) => `<button class="task-chip ${escapeHtml(task.status)}" type="button" data-task-id="${escapeHtml(task.id)}" title="${escapeHtml(JOB_STATES[task.status] || task.status)}">${escapeHtml(task.id.split("_").slice(1).join("_") || task.id)}</button>`).join("")}</div>`
    : "");
}

// Ask whether JupyterLab answers yet. The button appears once it does.
async function followJupyter() {
  const current = openJob;
  current.jupyter = true;
  const link = document.querySelector("#jupyterLink");
  let answer;
  try {
    answer = await apiGet(`/api/jupyter/${encodeURIComponent(current.id)}`, 30000);
  } catch (error) {
    answer = { state: "unreachable", detail: error.message };
  }
  if (openJob !== current || !ACTIVE_STATES.includes(current.job?.status)) return;
  const ready = answer.state === "ready";
  document.querySelector("#jupyterPanel").hidden = false;
  setText("#jupyterState", ready ? t("JupyterLab이 준비되었습니다. 다 쓰면 작업을 취소해 자원을 돌려주세요.") : fromServer(answer.detail));
  link.hidden = !ready;
  if (ready) link.href = answer.url;
  else link.removeAttribute("href");
  jupyterTimer = setTimeout(followJupyter, ready ? 20000 : 3000);
}

function selectOutputTab(tab) {
  if (!openJob) return;
  clearTimeout(outputTimer);
  Object.assign(openJob, { tab, raw: "", offset: -1, ticks: 0 });
  document.querySelectorAll("[data-output-tab]").forEach((button) => {
    const selected = button.dataset.outputTab === tab;
    button.classList.toggle("active", selected);
    button.setAttribute("aria-selected", String(selected));
  });
  setText("#jobOutput", "");
  setText("#jobOutputPath", "");
  if (tab === "script") loadJobScript();
  else followOutput();
}

async function loadJobScript() {
  const current = openJob;
  try {
    const data = await apiGet(`/api/jobs/${encodeURIComponent(current.id)}/script`, 30000);
    if (openJob === current && current.tab === "script") setText("#jobOutput", data.script);
  } catch (error) {
    if (openJob === current && current.tab === "script") setText("#jobOutputPath", error.message);
  }
}

async function followOutput() {
  const current = openJob;
  const tab = current?.tab;
  if (!current || tab === "script") return;
  const stillHere = () => openJob === current && current.tab === tab;
  if (current.job?.is_array) {
    setText("#jobOutputPath", current.job.tasks
      ? t("작업 배열입니다. 위에서 번호를 고르면 그 작업의 출력이 열립니다.")
      : t("작업 배열입니다. 실행이 시작되면 번호마다 출력을 볼 수 있습니다."));
    if (ACTIVE_STATES.includes(current.job.status)) {
      outputTimer = setTimeout(async () => {
        await refreshJobDetail();
        if (stillHere()) followOutput();
      }, 5000);
    }
    return;
  }
  let active = ACTIVE_STATES.includes(current.job?.status);
  try {
    const data = await apiGet(`/api/jobs/${encodeURIComponent(current.id)}/output?stream=${tab}&offset=${current.offset}`, 30000);
    if (!stillHere()) return;
    active = ACTIVE_STATES.includes(data.status);
    showOutput(current, data, active);
    // The file still had more than one answer can hold, so fetch the rest right away.
    if (data.exists && data.next_offset < data.size && data.content) {
      outputTimer = setTimeout(followOutput, 50);
      return;
    }
  } catch (error) {
    if (!stillHere()) return;
    setText("#jobOutputPath", error.message);
  }
  current.ticks = (current.ticks || 0) + 1;
  const changed = active !== ACTIVE_STATES.includes(current.job?.status);
  if (changed || (active && current.ticks % 3 === 0)) await refreshJobDetail();
  if (active && stillHere()) outputTimer = setTimeout(followOutput, 4000);
}

function showOutput(current, data, active) {
  const box = document.querySelector("#jobOutput");
  if (!data.exists) {
    setText("#jobOutputPath", active ? t`아직 출력 파일이 없습니다. 작업이 시작되면 여기에 나타납니다. (${data.path})` : t`출력 파일이 없습니다: ${data.path}`);
    return;
  }
  if (data.reset) current.raw = "";
  if (current.offset < 0) current.cutStart = data.start > 0;
  current.offset = data.next_offset;
  const notes = [data.path];
  if (data.shared) notes.push(t("표준 출력과 오류 출력이 같은 파일에 저장됩니다"));
  if (current.cutStart) notes.push(t("파일이 커서 끝부분만 표시합니다"));
  if (!data.size) notes.push(t("아직 내용이 없습니다"));
  setText("#jobOutputPath", notes.join(" · "));
  if (!data.content && !data.reset) return;
  const atEnd = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
  current.raw = (current.raw + data.content).slice(-2000000);
  box.textContent = cleanOutput(current.raw);
  if (atEnd) box.scrollTop = box.scrollHeight;
}

async function runJobAction(action) {
  const current = openJob;
  const question = action === "cancel" ? t`${current.id}번 작업을 취소할까요? 실행 중이면 바로 멈춥니다.`
    : action === "requeue" ? t`${current.id}번 작업을 멈추고 처음부터 다시 실행할까요?` : "";
  if (question && !confirm(question)) return;
  setText("#jobDialogError", "");
  const buttons = document.querySelectorAll("#jobDialogActions button");
  buttons.forEach((button) => { button.disabled = true; });
  try {
    await apiPost(`/api/jobs/${encodeURIComponent(current.id)}/action`, { action });
    await Promise.all([refreshJobDetail(), refreshData()]);
  } catch (error) {
    setText("#jobDialogError", error.message);
  } finally {
    buttons.forEach((button) => { button.disabled = false; });
  }
}

// --- Submit form ---------------------------------------------------------

function submitForm() {
  return document.querySelector("#jobForm");
}

// Slurm takes several partitions as well: "gpu,gpu-long". The job starts where there is room first.
function selectPartition(name) {
  const select = submitForm().elements.partition;
  const known = Array.from(select.options);
  if (!known.some((option) => option.value === name)) {
    const names = String(name || "").split(",");
    if (names.length < 2 || !names.every((one) => known.some((option) => option.value === one))) return false;
    select.add(new Option(name, name));
  }
  select.value = name;
  renderPartitionHelp();
  return true;
}

function gpusOfPartition() {
  const names = submitForm().elements.partition.value.split(",");
  const chosen = (submitOptions?.partitions || []).filter((item) => names.includes(item.name));
  return { chosen, cards: !chosen.length || chosen.some((item) => item.gpus), types: [...new Set(chosen.flatMap((item) => item.gpu_types || []))] };
}

function renderPartitionHelp() {
  const form = submitForm();
  const { chosen, cards, types } = gpusOfPartition();
  const partition = chosen[0];
  const typeSelect = form.elements.gpu_type;
  const wanted = form.dataset.gpuType ?? typeSelect.value;
  typeSelect.innerHTML = `<option value="">${t("종류 상관없음")}</option>${types.map((type) => `<option value="${escapeHtml(type)}">${escapeHtml(type)}</option>`).join("")}`;
  typeSelect.value = types.includes(wanted) ? wanted : "";
  delete form.dataset.gpuType;
  document.querySelector("#gpuTypeField").hidden = !types.length;
  form.elements.gpu.disabled = !cards;
  if (!partition) {
    setText("#partitionHelp", "");
    return;
  }
  if (chosen.length > 1) {
    setText("#partitionHelp", t("고른 파티션 가운데 먼저 자리가 나는 곳에서 실행됩니다."));
    return;
  }
  const parts = [t`빈 CPU ${partition.cpus_free}/${partition.cpus}`];
  if (partition.gpus) parts.push(t`빈 GPU ${partition.gpus_free}/${partition.gpus}`);
  parts.push(t`노드 하나에 CPU ${partition.node_cpus}${partition.node_gpus ? `, GPU ${partition.node_gpus}` : ""}, 메모리 ${formatSlurmMemory(`${partition.node_memory_mb}M`)}`);
  if (partition.max_time) parts.push(t`최대 ${formatDuration(partition.max_time)}`);
  if (!partition.up) parts.unshift(t("지금은 멈춘 파티션입니다"));
  setText("#partitionHelp", parts.join(" · "));
}

function setNotify(email, on) {
  const ready = !!submitOptions?.mail_ready;
  const box = document.querySelector("#notifyFailure");
  const input = submitForm().elements.notify_email;
  box.disabled = !ready;
  box.checked = ready && on;
  if (email) input.value = email;
  input.hidden = !box.checked;
  input.required = box.checked;
  setText("#notifyHelp", !submitOptions || ready ? (box.checked ? t("제한 시간 초과와 메모리 부족도 알려 줍니다. 작업 배열은 많아야 두 번 보냅니다.") : "") : t("관리자가 관리/설정의 '장애 알림'에서 보내는 메일을 정해 두면 쓸 수 있습니다."));
}

function selectedTemplate() {
  return submitOptions?.templates.find((item) => item.id === submitForm().elements.template_id.value) || null;
}

function needsApproval() {
  return !!submitOptions?.needs_approval && !!selectedTemplate()?.requires_approval;
}

// The same dialog submits a script or starts JupyterLab. Only the fields of the current one can be filled in.
function setSubmitMode(mode) {
  submitMode = mode;
  setText("#submitTitle", mode === "jupyter" ? t("Jupyter 열기") : t("작업 제출"));
  submitForm().querySelectorAll("[data-submit-mode]").forEach((part) => {
    part.hidden = part.dataset.submitMode !== mode;
    part.querySelectorAll("input, select, textarea").forEach((field) => { field.disabled = part.hidden; });
  });
}

function renderSubmitMode() {
  const form = submitForm();
  if (submitMode === "jupyter") {
    const reason = fromServer(submitOptions?.blocked || submitOptions?.jupyter_blocked || "");
    document.querySelector("#submitJob").textContent = t("시작");
    document.querySelector("#submitJob").disabled = !!reason || !submitOptions;
    setText("#submitNotice", reason);
    return;
  }
  const blocked = fromServer(submitOptions?.blocked || "");
  const locked = !!submitOptions && !submitOptions.custom_script;
  form.elements.script.readOnly = locked;
  document.querySelector("#scriptTools").hidden = locked;
  const button = document.querySelector("#submitJob");
  button.textContent = needsApproval() ? t("승인 요청") : t("제출");
  button.disabled = !!blocked || !submitOptions || (locked && !selectedTemplate());
  setText("#submitNotice", blocked
    || (locked && !selectedTemplate() ? t("이 클러스터에서는 템플릿을 골라야 제출할 수 있습니다.")
      : needsApproval() ? t("담당자가 승인한 뒤에 실행되는 템플릿입니다.") : ""));
}

async function openSubmitForm(prefill = null, mode = "job") {
  const dialog = document.querySelector("#submitDialog");
  const form = submitForm();
  setText("#submitError", "");
  setText("#scriptNote", "");
  setSubmitMode(mode);
  if (!dialog.open) dialog.showModal();
  submitOptions = null;
  renderSubmitMode();
  const chosen = form.elements.partition.value;
  try {
    submitOptions = await apiGet("/api/submit-options", 30000);
  } catch (error) {
    setText("#submitError", error.message);
    return;
  }
  form.elements.partition.innerHTML = submitOptions.partitions
    .map((item) => `<option value="${escapeHtml(item.name)}">${escapeHtml(item.name)}</option>`).join("");
  if (!selectPartition(chosen)) renderPartitionHelp();
  const template = form.elements.template_id.value;
  form.elements.template_id.innerHTML = `<option value="">${t("직접 작성")}</option>${submitOptions.templates.map((item) => `<option value="${escapeHtml(item.id)}">${escapeHtml(ownName(item.name))}</option>`).join("")}`;
  form.elements.template_id.value = submitOptions.templates.some((item) => item.id === template) ? template : "";
  document.querySelector("#accountChoices").innerHTML = submitOptions.accounts.map((item) => `<option value="${escapeHtml(item)}"></option>`).join("");
  document.querySelector("#qosChoices").innerHTML = submitOptions.qos.map((item) => `<option value="${escapeHtml(item)}"></option>`).join("");
  form.elements.workdir.placeholder = submitOptions.home;
  setNotify(form.elements.notify_email.value || submitOptions.last_email, document.querySelector("#notifyFailure").checked);
  if (mode === "jupyter") fillJupyterForm(prefill?.request || submitOptions.last_jupyter);
  else if (prefill) fillSubmitForm(prefill);
  renderSubmitMode();
}

function fillJupyterForm(request) {
  if (!request) return;
  const form = submitForm();
  ["cpu", "gpu", "memory", "time", "account", "qos", "workdir", "setup"].forEach((field) => {
    form.elements[field].value = request[field] ?? "";
  });
  form.elements.install.checked = !!request.install;
  form.dataset.gpuType = request.gpu_type || "";
  if (!selectPartition(request.partition)) renderPartitionHelp();
}

function fillFields(request) {
  const form = submitForm();
  SCRIPT_FIELDS.filter((name) => !["partition", "gpu_type"].includes(name) && request[name] !== undefined).forEach((name) => {
    form.elements[name].value = request[name] ?? "";
  });
  if ("gpu_type" in request) form.dataset.gpuType = request.gpu_type || "";
  if (!selectPartition(request.partition)) renderPartitionHelp();
}

function fillSubmitForm({ request, script, job }) {
  const form = submitForm();
  form.elements.template_id.value = "";
  if (job) {
    fillFromJob(job, script);
    return;
  }
  if (script === undefined) { // Only a folder to start in.
    form.elements.workdir.value = request.workdir;
    typedFields.add("workdir");
    return;
  }
  forgetScript();
  if (request) {
    // An old dependency has usually finished, and would stop the new job from ever starting.
    fillFields({ ...request, dependency: "" });
    if ("notify_email" in request) setNotify(request.notify_email, !!request.notify_email);
  }
  form.elements.script.value = script;
  moveDirectivesToForm();
}

function submitPayload() {
  const form = submitForm();
  const value = (name) => form.elements[name].value.trim();
  return {
    name: value("name"),
    partition: value("partition"),
    cpu: Number(value("cpu")),
    gpu: form.elements.gpu.disabled ? 0 : Number(value("gpu") || 0),
    gpu_type: form.elements.gpu.disabled ? "" : value("gpu_type"),
    memory: value("memory"),
    memory_per: value("memory_per"),
    time: value("time"),
    nodes: value("nodes") ? Number(value("nodes")) : null,
    ntasks: value("ntasks") ? Number(value("ntasks")) : null,
    array: value("array"),
    account: value("account"),
    qos: value("qos"),
    dependency: value("dependency"),
    workdir: value("workdir"),
    output: value("output"),
    template_id: value("template_id"),
    notify_email: document.querySelector("#notifyFailure").checked ? value("notify_email") : "",
    language: LANGUAGE,
    script: form.elements.script.value
  };
}

function jupyterPayload() {
  const { partition, cpu, gpu, gpu_type, memory, time, account, qos, workdir, language } = submitPayload();
  const form = submitForm();
  return { partition, cpu, gpu, gpu_type, memory, time, account, qos, workdir, language, setup: form.elements.setup.value, install: form.elements.install.checked };
}

async function sendSubmitForm(event) {
  event.preventDefault();
  const notebook = submitMode === "jupyter";
  if (!notebook) moveDirectivesToForm();
  const button = document.querySelector("#submitJob");
  const payload = notebook ? jupyterPayload() : submitPayload();
  const approval = !notebook && needsApproval();
  setText("#submitError", "");
  button.disabled = true;
  button.textContent = t("보내는 중");
  try {
    const result = notebook ? await apiPost("/api/jupyter", payload) : approval
      ? await apiPost("/api/approvals", { template_id: payload.template_id, parameters: payload })
      : await apiPost("/api/jobs/submit", payload);
    jobDraft = false;
    typedFields.clear();
    document.querySelector("#submitDialog").close();
    openView("jobs");
    selectJobTab("mine");
    await refreshData();
    if (!approval) await showJob(result.job_id);
  } catch (error) {
    setText("#submitError", error.message);
  } finally {
    renderSubmitMode();
  }
}

async function resubmitJob() {
  const current = openJob;
  setText("#jobDialogError", "");
  try {
    const data = await apiGet(`/api/jobs/${encodeURIComponent(current.id)}/script`, 30000);
    document.querySelector("#jobDialog").close();
    if (data.request?.kind === "jupyter") {
      await openSubmitForm({ request: data.request }, "jupyter");
      return;
    }
    typedFields.clear();
    await openSubmitForm(data.request ? { request: data.request, script: data.script } : { job: current.job, script: data.script });
  } catch (error) {
    setText("#jobDialogError", error.message);
  }
}

// --- Folder and script picker --------------------------------------------

let pickerMode = "folder";
let pickerPath = "";

async function openPicker(mode) {
  pickerMode = mode;
  setText("#pickerTitle", mode === "folder" ? t("작업 폴더 고르기") : t("서버에서 스크립트 열기"));
  document.querySelector("#pickerChoose").hidden = mode !== "folder";
  document.querySelector("#pickerDialog").showModal();
  await browseTo(submitForm().elements.workdir.value.trim());
}

async function browseTo(path) {
  const list = document.querySelector("#pickerList");
  setText("#pickerError", "");
  try {
    const data = await apiGet(`/api/files?path=${encodeURIComponent(path)}`, 30000);
    pickerPath = data.path;
    setText("#pickerPath", data.path);
    const entries = data.entries.filter((entry) => entry.folder || pickerMode === "script");
    const rows = entries.map((entry) => `
      <button type="button" data-${entry.folder ? "folder" : "file"}="${escapeHtml(`${data.path === "/" ? "" : data.path}/${entry.name}`)}">
        <span class="picker-kind">${entry.folder ? t("폴더") : t("파일", "one")}</span><span>${escapeHtml(entry.name)}</span>
      </button>`);
    if (data.parent) rows.unshift(`<button type="button" data-folder="${escapeHtml(data.parent)}"><span class="picker-kind">${t("위로")}</span><span>${t("상위 폴더")}</span></button>`);
    if (!entries.length) rows.push(`<p>${pickerMode === "folder" ? t("하위 폴더가 없습니다.") : t("파일이 없습니다.")}</p>`);
    if (data.total > data.entries.length) rows.push(`<p>${t`항목 ${data.total}개 중 ${data.entries.length}개만 표시합니다.`}</p>`);
    list.innerHTML = rows.join("");
    list.scrollTop = 0;
  } catch (error) {
    setText("#pickerError", error.message);
    if (!pickerPath && path) await browseTo("");
  }
}

async function openServerScript(path) {
  try {
    const data = await apiGet(`/api/files/script?path=${encodeURIComponent(path)}`, 30000);
    bringScript(data.script, baseName(path), data.folder);
    document.querySelector("#pickerDialog").close();
  } catch (error) {
    setText(document.querySelector("#pickerDialog").open ? "#pickerError" : "#submitError", error.message);
  }
}

// --- Events --------------------------------------------------------------

document.querySelectorAll("[data-job-tab]").forEach((button) => {
  button.addEventListener("click", () => selectJobTab(button.dataset.jobTab));
});

document.querySelector('[data-view-panel="jobs"]').addEventListener("click", async (event) => {
  const link = event.target.closest(".job-link");
  if (link) {
    showJob(link.dataset.jobId);
    return;
  }
  const approval = event.target.closest("[data-submit-approval]");
  if (approval) {
    approval.disabled = true;
    try {
      const result = await apiPost(`/api/approvals/${encodeURIComponent(approval.dataset.submitApproval)}/submit`, {});
      await refreshData();
      showJob(result.approval.job_id);
    } catch (error) {
      approval.closest(".ops-row").querySelector("small").textContent = error.message;
    }
    approval.disabled = false;
  }
});

document.querySelector("#pastJobDays").addEventListener("change", loadPastJobs);
document.querySelector("#jobUserFilter").addEventListener("change", () => renderQueue(searchInput.value));
document.querySelector("#jobStateFilter").addEventListener("change", () => renderQueue(searchInput.value));
document.querySelectorAll("[data-refresh-jobs]").forEach((button) => {
  button.addEventListener("click", () => Promise.all([refreshData(), loadPastJobs()]));
});

document.querySelector("#jobDialog").addEventListener("click", (event) => {
  const action = event.target.closest("[data-job-action]");
  const task = event.target.closest("[data-task-id]");
  const tab = event.target.closest("[data-output-tab]");
  if (action) runJobAction(action.dataset.jobAction);
  else if (task) showJob(task.dataset.taskId);
  else if (tab) selectOutputTab(tab.dataset.outputTab);
  else if (event.target.closest("[data-job-resubmit]")) resubmitJob();
  else if (event.target.closest("[data-job-folder]")) {
    const folder = openJob.job.workdir;
    document.querySelector("#jobDialog").close();
    showFolder(folder);
  }
});
document.querySelector("#jobDialog").addEventListener("close", () => {
  clearTimeout(outputTimer);
  clearTimeout(jupyterTimer);
  openJob = null;
});

document.querySelector("#openSubmit").addEventListener("click", () => openSubmitForm());
document.querySelector("#openJupyter").addEventListener("click", () => openSubmitForm(null, "jupyter"));
document.querySelector("#jobForm").addEventListener("submit", sendSubmitForm);
// What somebody wrote stays in the form when it is closed, until the job is sent.
let jobDraft = false;
document.querySelector("#jobForm").addEventListener("input", (event) => {
  jobDraft = true;
  if (SCRIPT_FIELDS.includes(event.target.name)) typedFields.add(event.target.name);
});
window.addEventListener("beforeunload", (event) => {
  if (jobDraft) event.preventDefault();
});
document.querySelector("#notifyFailure").addEventListener("change", (event) => {
  setNotify("", event.target.checked);
  if (event.target.checked) submitForm().elements.notify_email.focus();
});
document.querySelector("#jobForm").elements.partition.addEventListener("change", () => {
  renderPartitionHelp();
  moveDirectivesToForm(); // GPUs that waited in the script for a partition that has some.
});
// Whoever pastes over everything brings another script.
document.querySelector("#jobForm").elements.script.addEventListener("paste", ({ target }) => {
  if (!target.readOnly && target.selectionStart === 0 && target.selectionEnd === target.value.length) forgetScript();
});
document.querySelector("#jobForm").elements.script.addEventListener("change", moveDirectivesToForm);
document.querySelector("#jobForm").elements.template_id.addEventListener("change", () => {
  const template = selectedTemplate();
  if (template) {
    const id = template.id;
    fillSubmitForm({ request: template, script: template.script });
    submitForm().elements.template_id.value = id;
  }
  renderSubmitMode();
});
document.querySelector("#openLocalScript").addEventListener("change", async (event) => {
  const file = event.target.files[0];
  event.target.value = "";
  if (!file) return;
  if (file.size > 200000) {
    setText("#scriptNote", t("파일이 너무 큽니다. 200KB 이하의 스크립트만 열 수 있습니다."));
    return;
  }
  bringScript(await file.text(), file.name);
});
document.querySelector("#openServerScript").addEventListener("click", () => openPicker("script"));
document.querySelector("#browseWorkdir").addEventListener("click", () => openPicker("folder"));
document.querySelector("#pickerList").addEventListener("click", (event) => {
  const entry = event.target.closest("button");
  if (!entry) return;
  if (entry.dataset.folder) browseTo(entry.dataset.folder);
  else openServerScript(entry.dataset.file);
});
document.querySelector("#pickerChoose").addEventListener("click", () => {
  submitForm().elements.workdir.value = pickerPath;
  document.querySelector("#pickerDialog").close();
});
document.querySelectorAll("[data-close-dialog]").forEach((button) => {
  button.addEventListener("click", () => button.closest("dialog").close());
});
