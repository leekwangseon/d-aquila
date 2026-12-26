// Files screen: browse the server, upload, download, edit, move and delete.
// Loaded before app.js, like jobs.js. Everything runs with the user's own Linux permissions.

const JOB_SCRIPT_NAME = /\.(sh|bash|slurm|sbatch|job)$/i;

let filesData = null;
let filesRequest = 0;
let filesHidden = false;
let upload = null;
let editor = null;
let nameAction = null;

function joinPath(folder, name) {
  return `${folder === "/" ? "" : folder}/${name}`;
}

function baseName(path) {
  return path.split("/").pop() || "/";
}

function openFilesView() {
  if (!filesData) loadFiles("");
}

// The next person who signs in here must not see the folder of the one before, nor the text of an open file.
function resetFiles() {
  upload?.request?.abort();
  if (upload) upload.cancelled = true;
  filesRequest += 1;
  [filesData, editor, nameAction] = [null, null, null];
  editorText().value = "";
  ["#editorTitle", "#editorPath", "#editorNote", "#editorError", "#filesError", "#uploadText", "#uploadFailures"].forEach((selector) => setText(selector, ""));
  document.querySelector("#uploadPanel").hidden = true;
  document.querySelector("#filesPathForm").reset();
  renderFiles();
}

function showFolder(path) {
  filesData = filesData || {};
  openView("files");
  loadFiles(path);
}

async function loadFiles(path) {
  const request = ++filesRequest;
  setText("#filesError", "");
  try {
    const data = await apiGet(`/api/files?path=${encodeURIComponent(path)}&hidden=${filesHidden}`, 30000);
    if (request !== filesRequest) return;
    if (!upload && filesData?.path !== data.path) document.querySelector("#uploadPanel").hidden = true;
    filesData = data;
    renderFiles();
  } catch (error) {
    if (request !== filesRequest) return;
    setText("#filesError", error.message);
    if (!filesData?.path) {
      filesData = null;
      renderFiles();
    }
  }
}

function reloadFiles() {
  return loadFiles(filesData?.path || "");
}

function filesNote(data) {
  if (data.blocked) return fromServer(data.blocked);
  if (data.read_only) return t("D-aquila가 읽기만 할 수 있는 저장소입니다. 쓰려면 관리자가 이 저장소를 쓸 수 있게 연결해야 합니다.");
  if (!data.writable) return t("이 폴더에는 쓸 권한이 없습니다. 보거나 받을 수는 있습니다.");
  return t("파일이나 폴더를 이 화면에 끌어다 놓아도 올라갑니다.");
}

function renderFiles() {
  const data = filesData;
  const canChange = Boolean(data?.path && !data.blocked && data.writable && !data.read_only);
  document.querySelectorAll("[data-files-change]").forEach((element) => { element.hidden = !canChange; });
  document.querySelector("#filesUp").disabled = !data?.parent;
  document.querySelector("#filesSubmitHere").hidden = !data?.path;
  setText("#filesNote", data ? filesNote(data) : "");
  const table = document.querySelector("#filesTable");
  if (!data) {
    table.innerHTML = "";
    return;
  }
  document.querySelector("#filesPathForm").elements.path.value = data.path;

  const rows = data.entries.map((entry, index) => {
    const kind = `${entry.folder ? t("폴더") : t("파일", "one")}${entry.link ? t(" 링크") : ""}`;
    const label = `<span class="picker-kind">${kind}</span><strong>${escapeHtml(entry.name)}</strong>`;
    const name = entry.odd_name
      ? `<span class="file-name" title="${t("파일 이름이 UTF-8이 아니라 여기서 다룰 수 없습니다")}">${label}</span>`
      : `<button class="file-name" type="button" data-file-action="open">${label}</button>`;
    const actions = [];
    if (!entry.odd_name) {
      if (!entry.folder && JOB_SCRIPT_NAME.test(entry.name)) actions.push(["submit", t("작업 제출")]);
      if (!entry.folder && !data.blocked) actions.push(["download", t("받기", "file")]);
      if (canChange) actions.push(["rename", t("이름 바꾸기")], ["delete", t("지우기")]);
    }
    return `<tr data-file-index="${index}">
      <td>${name}</td>
      <td>${entry.folder ? "" : formatBytes(entry.size)}</td>
      <td>${formatWhen(entry.modified * 1000)}</td>
      <td class="file-actions">${actions.map(([action, text]) => `<button type="button" data-file-action="${action}">${text}</button>`).join("")}</td>
    </tr>`;
  });
  if (!rows.length) rows.push(`<tr><td colspan="4" class="files-empty">${t("빈 폴더입니다.")}</td></tr>`);
  if (data.total > data.entries.length) {
    rows.push(`<tr><td colspan="4" class="files-empty">${t`항목 ${data.total}개 중 ${data.entries.length}개만 표시합니다. 나머지는 위에 경로를 직접 적어 열 수 있습니다.`}</td></tr>`);
  }
  table.innerHTML = rows.join("");
}

function runFileAction(action, entry) {
  const path = joinPath(filesData.path, entry.name);
  setText("#filesError", "");
  if (action === "open") {
    if (entry.folder) loadFiles(path);
    else openEditor(path);
  } else if (action === "download") {
    downloadFile(path);
  } else if (action === "submit") {
    submitFromFile(path);
  } else if (action === "rename") {
    askName({
      title: t("이름 바꾸기"),
      label: t("새 이름"),
      value: entry.name,
      note: t("다른 폴더로 옮기려면 경로까지 적으세요. 예: results/log.txt"),
      run: (value) => apiPost("/api/files/move", { path, new_path: value })
    });
  } else if (action === "delete") {
    deleteEntry(path, entry);
  }
}

function downloadFile(path) {
  const link = document.createElement("a");
  link.href = `${API_BASE}/api/files/download?path=${encodeURIComponent(path)}`;
  link.download = baseName(path);
  link.click();
}

async function deleteEntry(path, entry) {
  const what = entry.link ? t`'${entry.name}' 링크를 지울까요? 링크가 가리키는 원본은 그대로 둡니다.`
    : entry.folder ? t`'${entry.name}' 폴더와 그 안의 모든 파일을 지울까요? 되돌릴 수 없습니다.`
      : t`'${entry.name}' 파일을 지울까요? 되돌릴 수 없습니다.`;
  if (!window.confirm(`${what}\n\n${path}`)) return;
  setText("#filesNote", t`'${entry.name}' 지우는 중`);
  let failure = "";
  try {
    await apiPost("/api/files/delete", { path, recursive: entry.folder && !entry.link });
  } catch (error) {
    failure = error.message;
  }
  await reloadFiles();
  if (failure) setText("#filesError", failure);
}

async function submitFromFile(path) {
  typedFields.clear();
  await openSubmitForm();
  await openServerScript(path);
}

// --- One small dialog for names ------------------------------------------

function askName(action) {
  nameAction = action;
  const form = document.querySelector("#nameForm");
  setText("#nameTitle", action.title);
  setText("#nameLabel", action.label);
  setText("#nameNote", action.note || "");
  setText("#nameError", "");
  form.elements.name.value = action.value || "";
  document.querySelector("#nameDialog").showModal();
  const dot = form.elements.name.value.lastIndexOf(".");
  form.elements.name.focus();
  form.elements.name.setSelectionRange(0, dot > 0 ? dot : form.elements.name.value.length);
}

async function sendName(event) {
  event.preventDefault();
  const action = nameAction;
  const value = event.target.elements.name.value.trim();
  if (!value || !action) return;
  setText("#nameError", "");
  try {
    await action.run(value);
    document.querySelector("#nameDialog").close();
    await reloadFiles();
  } catch (error) {
    setText("#nameError", error.message);
  }
}

// --- Sending contents ----------------------------------------------------

function putFile(path, body, { overwrite = false, version = "", parents = false, onProgress, onStart } = {}) {
  const query = new URLSearchParams({ path, overwrite, version, parents });
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    const fail = (message, status = 0) => reject(Object.assign(new Error(message), { status }));
    request.open("PUT", `${API_BASE}/api/files/content?${query}`);
    request.responseType = "json";
    request.setRequestHeader("Content-Type", "application/octet-stream");
    if (onProgress) request.upload.addEventListener("progress", (event) => onProgress(event.loaded));
    request.addEventListener("load", () => {
      if (request.status === 200) {
        resolve(request.response);
        return;
      }
      if (request.status === 401) showLogin(t("로그인 시간이 끝났습니다. 다시 로그인하세요."), true);
      const fallback = request.status === 413
        ? t("D-aquila 앞에 있는 프록시가 큰 파일을 막았습니다. 관리자에게 업로드 크기 제한을 늘려 달라고 하세요.")
        : t`올리지 못했습니다 (${request.status})`;
      fail(errorDetail(request.response, fallback), request.status);
    });
    request.addEventListener("error", () => fail(t("연결이 끊겨 올리지 못했습니다.")));
    request.addEventListener("abort", () => fail(t("취소했습니다.")));
    if (onStart) onStart(request);
    request.send(body);
  });
}

async function uploadFiles(items) {
  if (!items.length || upload) return;
  const { path: folder, max_upload: limit } = filesData;
  const existing = new Set(filesData.entries.map((entry) => entry.name));
  const clashes = [...new Set(items.map((item) => item.name.split("/")[0]))].filter((name) => existing.has(name));
  const overwrite = clashes.length > 0 && window.confirm(
    t`이미 있는 이름입니다: ${clashes.slice(0, 5).join(", ")}${clashes.length > 5 ? t` 외 ${clashes.length - 5}개` : ""}\n\n확인: 같은 이름의 파일을 덮어씁니다.\n취소: 이미 있는 파일은 건너뛰고 나머지만 올립니다.`
  );

  const total = items.reduce((sum, item) => sum + item.file.size, 0);
  const current = { cancelled: false, request: null };
  upload = current;
  let sent = 0;
  let done = 0;
  let stored = 0;
  const skipped = [];
  const failures = [];
  const show = (item, loaded) => {
    setText("#uploadText", t`${items.length}개 중 ${done + 1}번째 · ${item.name} · ${formatBytes(sent + loaded)} / ${formatBytes(total)}`);
    document.querySelector("#uploadBar").value = total ? (sent + loaded) / total : done / items.length;
  };
  document.querySelector("#uploadPanel").hidden = false;
  document.querySelector("#uploadCancel").hidden = false;
  document.querySelector("#uploadBar").hidden = false;
  setText("#uploadFailures", "");

  for (const item of items) {
    if (current.cancelled) break;
    show(item, 0);
    try {
      if (item.file.size > limit) throw new Error(t`파일 하나에 최대 ${formatBytes(limit)}까지 올릴 수 있습니다.`);
      await putFile(joinPath(folder, item.name), item.file, {
        overwrite,
        parents: item.name.includes("/"),
        onProgress: (loaded) => show(item, Math.min(loaded, item.file.size)),
        onStart: (request) => { current.request = request; }
      });
      stored += 1;
    } catch (error) {
      if (current.cancelled) break;
      if (error.status === 409 && !overwrite) skipped.push(item.name);
      else failures.push(`${item.name}: ${error.message}`);
      // Without a session, or without space, the rest would fail the same way.
      if (error.status === 401 || error.status === 507) break;
    }
    sent += item.file.size;
    done += 1;
  }

  upload = null;
  const summary = [t`${stored}개 올렸습니다`];
  if (current.cancelled) summary.unshift(t("취소했습니다"));
  if (skipped.length) summary.push(t`이미 있어 건너뜀 ${skipped.length}개`);
  if (failures.length) summary.push(t`실패 ${failures.length}개`);
  setText("#uploadText", summary.join(" · "));
  setText("#uploadFailures", [...failures.slice(0, 20), failures.length > 20 ? t`외 ${failures.length - 20}개` : ""].filter(Boolean).join("\n"));
  document.querySelector("#uploadCancel").hidden = true;
  document.querySelector("#uploadBar").hidden = true;
  if (filesData?.path === folder) await reloadFiles();
}

async function droppedFiles(transfer) {
  // Entries must be taken before the first await. The browser empties the list after that.
  const roots = [...transfer.items].map((item) => item.webkitGetAsEntry?.()).filter(Boolean);
  if (!roots.length) return [...transfer.files].map((file) => ({ file, name: file.name }));
  const found = [];
  const walk = async (entry, prefix) => {
    if (entry.isFile) {
      const file = await new Promise((resolve, reject) => entry.file(resolve, reject));
      found.push({ file, name: prefix + entry.name });
      return;
    }
    const reader = entry.createReader();
    for (;;) {
      const batch = await new Promise((resolve, reject) => reader.readEntries(resolve, reject));
      if (!batch.length) break;
      for (const child of batch) await walk(child, `${prefix}${entry.name}/`);
    }
  };
  for (const root of roots) await walk(root, "");
  return found;
}

// --- Editor --------------------------------------------------------------

function editorText() {
  return document.querySelector("#editorForm").elements.content;
}

function editorChanged() {
  return Boolean(editor) && editorText().value !== editor.saved;
}

async function openEditor(path) {
  try {
    const data = await apiGet(`/api/files/text?path=${encodeURIComponent(path)}`, 30000);
    showEditor({ path: data.path, version: data.version, writable: data.writable, content: data.content });
  } catch (error) {
    setText("#filesError", error.message);
  }
}

function showEditor({ path, version, writable, content }) {
  const text = editorText();
  text.value = content;
  // The text box turns every kind of line end into a plain one. Those of Windows are put back on save, when all of them were.
  const plain = content.replaceAll("\r\n", "");
  const mixed = content.includes("\r\n") ? /[\r\n]/.test(plain) : plain.includes("\r");
  editor = { path, version, writable, windowsLines: content.includes("\r\n") && !mixed, saved: text.value };
  text.readOnly = !writable;
  setText("#editorTitle", baseName(path));
  setText("#editorPath", path);
  setText("#editorError", "");
  setText("#editorNote", writable
    ? (editor.windowsLines ? t("Windows 줄바꿈(CRLF) 파일입니다. 그대로 저장됩니다.") : mixed ? t("줄바꿈이 섞여 있는 파일입니다. 저장하면 모두 Linux 줄바꿈으로 바뀝니다.") : "")
    : t("읽기 전용입니다. 고칠 권한이 없습니다."));
  document.querySelector("#editorSave").hidden = !writable;
  document.querySelector("#editorSubmit").hidden = !JOB_SCRIPT_NAME.test(path);
  document.querySelector("#editorDialog").showModal();
  text.setSelectionRange(0, 0);
  text.scrollTop = 0;
  text.focus();
}

async function saveEditor() {
  const current = editor;
  if (!current?.writable) return false;
  const button = document.querySelector("#editorSave");
  const value = editorText().value;
  const body = new Blob([current.windowsLines ? value.replaceAll("\n", "\r\n") : value]);
  setText("#editorError", "");
  button.disabled = true;
  try {
    let result;
    try {
      result = await putFile(current.path, body, { overwrite: Boolean(current.version), version: current.version });
    } catch (error) {
      if (error.status !== 412) throw error;
      if (!window.confirm(t("이 파일을 연 뒤에 다른 곳에서 내용이 바뀌었습니다. 지금 화면의 내용으로 덮어쓸까요?"))) throw error;
      result = await putFile(current.path, body, { overwrite: true });
    }
    current.version = result.version;
    current.saved = value;
    setText("#editorNote", t`저장했습니다 (${new Date().toLocaleTimeString(LOCALE)})`);
    reloadFiles();
    return true;
  } catch (error) {
    setText("#editorError", error.message);
    return false;
  } finally {
    button.disabled = false;
  }
}

function closeEditor() {
  if (editorChanged() && !window.confirm(t("저장하지 않은 내용이 있습니다. 버리고 닫을까요?"))) return;
  document.querySelector("#editorDialog").close();
}

// --- Events --------------------------------------------------------------

document.querySelector("#filesPathForm").addEventListener("submit", (event) => {
  event.preventDefault();
  loadFiles(event.target.elements.path.value.trim());
});
document.querySelector("#filesUp").addEventListener("click", () => loadFiles(filesData.parent));
document.querySelector("#filesHome").addEventListener("click", () => loadFiles(""));
document.querySelector("#filesReload").addEventListener("click", reloadFiles);
document.querySelector("#filesShowHidden").addEventListener("change", (event) => {
  filesHidden = event.target.checked;
  reloadFiles();
});
document.querySelector("#filesTable").addEventListener("click", (event) => {
  const button = event.target.closest("[data-file-action]");
  if (button) runFileAction(button.dataset.fileAction, filesData.entries[button.closest("tr").dataset.fileIndex]);
});
document.querySelector("#filesSubmitHere").addEventListener("click", () => {
  openSubmitForm({ request: { workdir: filesData.path } });
});
document.querySelector("#filesNewFolder").addEventListener("click", () => askName({
  title: t("새 폴더"),
  label: t("폴더 이름"),
  run: (value) => apiPost("/api/files/folder", { path: joinPath(filesData.path, value) })
}));
document.querySelector("#filesNewFile").addEventListener("click", () => askName({
  title: t("새 파일"),
  label: t("파일 이름"),
  value: "job.sh",
  run: async (value) => {
    if (filesData.entries.some((entry) => entry.name === value)) throw new Error(t("같은 이름이 이미 있습니다."));
    const content = JOB_SCRIPT_NAME.test(value) ? "#!/bin/bash -l\n\n" : "";
    showEditor({ path: joinPath(filesData.path, value), version: "", writable: true, content });
    editor.saved = null;
  }
}));
document.querySelector("#nameForm").addEventListener("submit", sendName);

["#uploadFilesInput", "#uploadFolderInput"].forEach((selector) => {
  document.querySelector(selector).addEventListener("change", (event) => {
    const items = [...event.target.files].map((file) => ({ file, name: file.webkitRelativePath || file.name }));
    event.target.value = "";
    uploadFiles(items);
  });
});
document.querySelector("#uploadCancel").addEventListener("click", () => {
  if (!upload) return;
  upload.cancelled = true;
  upload.request?.abort();
});

const filesPanel = document.querySelector("#filesPanel");
filesPanel.addEventListener("dragover", (event) => {
  event.preventDefault();
  const allowed = !upload && !document.querySelector("#filesNewFile").hidden;
  event.dataTransfer.dropEffect = allowed ? "copy" : "none";
  filesPanel.classList.toggle("drop-target", allowed);
});
filesPanel.addEventListener("dragleave", (event) => {
  if (!filesPanel.contains(event.relatedTarget)) filesPanel.classList.remove("drop-target");
});
filesPanel.addEventListener("drop", async (event) => {
  event.preventDefault();
  filesPanel.classList.remove("drop-target");
  if (upload || document.querySelector("#filesNewFile").hidden) return;
  try {
    await uploadFiles(await droppedFiles(event.dataTransfer));
  } catch (error) {
    setText("#filesError", t`끌어다 놓은 파일을 읽지 못했습니다. ${error.message}`);
  }
});

document.querySelector("#editorForm").addEventListener("submit", (event) => {
  event.preventDefault();
  saveEditor();
});
document.querySelector("#editorDialog").addEventListener("keydown", (event) => {
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s") {
    event.preventDefault();
    saveEditor();
  }
});
document.querySelector("#editorDialog").addEventListener("cancel", (event) => {
  event.preventDefault();
  closeEditor();
});
document.querySelector("#editorDialog").addEventListener("close", ({ target }) => {
  if (target.dataset.covered === undefined) editor = null; // Only out of sight, until this person has signed in again.
});
document.querySelectorAll("[data-close-editor]").forEach((button) => button.addEventListener("click", closeEditor));
document.querySelector("#editorSubmit").addEventListener("click", async () => {
  const { path } = editor;
  if (editorChanged() && !(await saveEditor())) return;
  document.querySelector("#editorDialog").close();
  submitFromFile(path);
});

window.addEventListener("beforeunload", (event) => {
  if (upload || editorChanged()) event.preventDefault();
});
