// The #SBATCH lines of a script that somebody brings along: what has a field of its own moves into the submit form, so
// that each value lives in one place. The rest stays in the script, where sbatch reads it. backend/slurm_jobs.py reads
// the same lines for the rules of the cluster (script_directives).

const DIRECTIVE_NAMES = {
  A: "account", a: "array", c: "cpus-per-task", D: "chdir", d: "dependency", e: "error", G: "gpus", J: "job-name",
  N: "nodes", n: "ntasks", o: "output", p: "partition", q: "qos", t: "time", w: "nodelist", x: "exclude", C: "constraint"
};
const DIRECTIVE_FIELDS = {
  "job-name": "name", "cpus-per-task": "cpu", time: "time", nodes: "nodes", ntasks: "ntasks", array: "array",
  account: "account", qos: "qos", dependency: "dependency", chdir: "workdir", output: "output"
};
const NUMBER_FIELDS = ["cpu", "nodes", "ntasks"];
const MEMORY_DIRECTIVES = { mem: "node", "mem-per-cpu": "cpu", "mem-per-gpu": "gpu" };
const GPU_DIRECTIVES = ["gres", "gpus", "gpus-per-node", "gpus-per-task", "gpus-per-socket", "tres-per-node", "tres-per-task", "tres-per-job"];
// sbatch takes a shortened name as well, as long as only one option begins like that.
const LONG_DIRECTIVES = [...Object.keys(DIRECTIVE_FIELDS), ...Object.keys(MEMORY_DIRECTIVES), ...GPU_DIRECTIVES, "partition", "ntasks-per-node", "cpus-per-gpu"];
// What a script can fill in. The rest of the form, such as the mail address, belongs to the person.
const SCRIPT_FIELDS = ["name", "partition", "cpu", "gpu", "gpu_type", "memory", "memory_per", "time", "workdir", "nodes", "ntasks", "array", "dependency", "account", "qos", "output"];

// Fields that somebody filled in by hand. Another script does not take them back, only those of the script before.
const typedFields = new Set();

// The words of a line the way a shell splits them, each with the place where it stands. Null when a quote is not closed.
function wordsOfLine(line, start) {
  const words = [];
  let place = start;
  while (place < line.length) {
    if (/\s/.test(line[place])) {
      place += 1;
      continue;
    }
    if (line[place] === "#") break; // The rest is a remark.
    const from = place;
    let text = "";
    while (place < line.length && !/[\s#]/.test(line[place])) {
      const letter = line[place];
      if (letter === "'" || letter === '"') {
        for (place += 1; line[place] !== letter; place += 1) {
          if (place >= line.length) return null;
          if (letter === '"' && line[place] === "\\" && /["\\]/.test(line[place + 1] || "")) place += 1;
          text += line[place];
        }
      } else {
        if (letter === "\\") place += 1;
        text += line[place] ?? "";
      }
      place += 1;
    }
    words.push({ text, from, to: Math.min(place, line.length) });
  }
  return words;
}

function longName(name) {
  const longer = LONG_DIRECTIVES.filter((option) => option.startsWith(name));
  return longer.length === 1 && name.length > 2 ? longer[0] : name;
}

// Every option of the #SBATCH lines, with its line and its place there. Lines after the first command do not count.
function readDirectives(lines) {
  const found = [];
  for (let line = 1; line < lines.length; line += 1) {
    const text = lines[line].trim();
    if (text && !text.startsWith("#")) break;
    if (!lines[line].startsWith("#SBATCH")) continue;
    const words = wordsOfLine(lines[line], "#SBATCH".length) || [];
    for (let index = 0; index < words.length; index += 1) {
      const { text: word, from, to } = words[index];
      const option = { line, from, to };
      if (word.startsWith("--")) {
        const cut = word.indexOf("=");
        option.name = longName(word.slice(2, cut < 0 ? undefined : cut));
        option.value = cut < 0 ? null : word.slice(cut + 1);
      } else if (/^-[^-]/.test(word)) {
        option.name = DIRECTIVE_NAMES[word[1]] || word[1];
        option.value = word.slice(2) || null;
        if (/^-[HOQ]./.test(word)) option.name = word; // Several short ones in one word: sbatch takes that apart, the form does not.
      } else {
        continue;
      }
      const next = words[index + 1];
      if (option.value === null && next && !next.text.startsWith("-")) {
        option.value = next.text;
        option.to = next.to;
        index += 1;
      }
      option.value ??= "";
      found.push(option);
    }
  }
  return found;
}

function withoutDirectives(lines, taken) {
  const left = lines.map((line, index) => {
    const here = taken.filter((option) => option.line === index);
    if (!here.length) return line;
    const rest = here.reduceRight((text, option) => text.slice(0, option.from) + text.slice(option.to).replace(/^\s+/, ""), line).trimEnd();
    return /^#SBATCH\s*(#.*)?$/.test(rest) ? null : rest;
  });
  return left.filter((line) => line !== null).join("\n").replace(/^(#!.*\n)\n+/, "$1\n");
}

// One count of GPUs for each node is all that the form knows. Everything else stays in the script, and sbatch does what it says there.
function gpusForForm(names, value) {
  const [name] = names;
  if (names.length !== 1) return null;
  const typed = "([\\w.-]+)";
  if (name === "gres") {
    const match = value.match(new RegExp(`^(?:gres/)?gpu(?::(\\d+)|:${typed}(?::(\\d+))?)?$`));
    return match && { type: match[2] || "", count: Number(match[1] || match[3] || 1) };
  }
  const form = submitForm();
  // Four GPUs for a job of several nodes or tasks may come from several nodes.
  const oneNode = Number(form.elements.nodes.value || 0) === 1 || (!form.elements.nodes.value && Number(form.elements.ntasks.value || 1) === 1);
  if (name !== "gpus-per-node" && !(name === "gpus" && oneNode)) return null;
  const match = value.match(new RegExp(`^(?:${typed}:)?(\\d+)$`));
  return match && { type: match[1] || "", count: Number(match[2]) };
}

// Move what has a field of its own into the form. The order of the lines makes no difference.
function moveDirectivesToForm() {
  const form = submitForm();
  const lines = form.elements.script.value.replace(/\r\n?/g, "\n").split("\n");
  const found = readDirectives(lines);
  const values = new Map(found.map((option) => [option.name, option.value])); // The last of two equal ones counts, as for sbatch.
  const moved = [];
  const remarks = [];
  const put = (name, field, value) => {
    form.elements[field].value = value;
    typedFields.delete(field);
    if (!moved.includes(name)) moved.push(name);
  };

  Object.entries(DIRECTIVE_FIELDS).forEach(([name, field]) => {
    const value = values.get(name);
    if (!value || (NUMBER_FIELDS.includes(field) && !/^\d+$/.test(value))) return;
    const folder = form.elements.workdir.value;
    put(name, field, field === "workdir" && folder && !/^[/~]/.test(value) ? joinPath(folder, value) : value);
    if (["nodes", "ntasks", "array", "account", "qos", "dependency", "output"].includes(field)) document.querySelector("#advancedFields").open = true;
  });
  // sbatch refuses a script with two of them. So does the server, with a sentence that says it.
  const memory = Object.keys(MEMORY_DIRECTIVES).filter((name) => values.get(name));
  if (memory.length === 1) {
    put(memory[0], "memory", values.get(memory[0]));
    put(memory[0], "memory_per", MEMORY_DIRECTIVES[memory[0]]);
  }
  const partition = values.get("partition");
  if (partition && selectPartition(partition)) {
    moved.push("partition");
    typedFields.delete("partition");
  } else if (partition && submitOptions) {
    remarks.push(t`스크립트의 파티션(${partition})은 여기서 고를 수 없습니다. 위에서 다른 파티션을 고르고 스크립트의 그 줄을 지우세요.`);
  }
  // Which types there are depends on the partition, and what "4 GPUs" means on the nodes.
  const asked = GPU_DIRECTIVES.filter((name) => values.has(name));
  const gpus = asked.length ? gpusForForm(asked, values.get(asked[0])) : null;
  const { cards, types } = gpusOfPartition();
  if (gpus && cards && (!gpus.type || types.includes(gpus.type))) {
    put(asked[0], "gpu", gpus.count);
    form.elements.gpu_type.value = gpus.type;
    typedFields.delete("gpu_type");
  } else if (asked.length && !cards) {
    remarks.push(t("스크립트는 GPU를 요청하는데 고른 파티션에는 GPU가 없습니다. GPU가 있는 파티션을 고르세요."));
  }

  const kept = [...values.keys()].filter((name) => !moved.includes(name) && name !== "partition");
  if (kept.length) remarks.push(t`스크립트에 남아 그대로 적용되는 옵션: ${kept.map((name) => (name.length === 1 || name.startsWith("-") ? `-${name.replace(/^-/, "")}` : `--${name}`)).join(", ")}`);
  if (moved.length) {
    form.elements.script.value = withoutDirectives(lines, found.filter((option) => moved.includes(option.name)));
    remarks.unshift(t`스크립트의 #SBATCH 값 ${moved.length}개를 입력란으로 옮겼습니다: ${moved.join(", ")}`);
  }
  setText("#scriptNote", remarks.join("\n"));
}

// Before another script: what came from the one before must not go out with it.
function forgetScript() {
  const form = submitForm();
  delete form.dataset.gpuType;
  SCRIPT_FIELDS.filter((name) => !typedFields.has(name)).forEach((name) => {
    const field = form.elements[name];
    if (field.tagName === "SELECT") field.selectedIndex = 0;
    else field.value = field.defaultValue;
  });
  renderPartitionHelp();
  setText("#scriptNote", "");
}

// sbatch names a job after its file, and runs it in the folder where somebody stands.
function bringScript(script, file, folder = "") {
  const form = submitForm();
  forgetScript();
  if (!typedFields.has("name") && file) form.elements.name.value = file.slice(0, form.elements.name.maxLength);
  if (folder) form.elements.workdir.value = folder;
  form.elements.script.value = script;
  moveDirectivesToForm();
}

// The form for a job that was sent from a terminal. Slurm knows how large it was, but not every option.
function requestOfJob(job, tasksOfScript) {
  const nodes = Number.parseInt(job.nodes, 10) || 1;
  const known = Number(job.tasks) || tasksOfScript(nodes); // Accounting does not say it.
  const tasks = known > nodes ? known : 0;
  const megabytes = megabytesOf(job.memory) / nodes;
  return {
    name: job.name, partition: job.partition, account: job.account, qos: job.qos, workdir: job.workdir,
    cpu: job.cpus_per_task || Math.max(Math.ceil(Number(job.cpus || 1) / (tasks || nodes)), 1),
    gpu: Math.ceil(Number(job.gpus || 0) / nodes), gpu_type: job.gpu_type || "",
    memory: !megabytes ? undefined : megabytes % 1024 ? `${Math.ceil(megabytes)}M` : `${megabytes / 1024}G`, memory_per: "node",
    time: /^\d[\d:-]*$/.test(job.limit || "") ? job.limit : "", // Without an end the person has to say one.
    nodes: nodes > 1 ? nodes : "", ntasks: tasks || ""
  };
}

function fillFromJob(job, script) {
  const form = submitForm();
  typedFields.clear();
  bringScript(script);
  // What the job really got wins over the lines of its script: whoever sent it may have said something else in the terminal.
  const left = new Map(readDirectives(form.elements.script.value.split("\n")).map((option) => [option.name, option.value]));
  const request = requestOfJob(job, (nodes) => Number(form.elements.ntasks.value) || Number(left.get("ntasks-per-node") || 0) * nodes);
  if (GPU_DIRECTIVES.some((name) => left.has(name))) ["gpu", "gpu_type"].forEach((name) => delete request[name]);
  if (left.has("cpus-per-gpu")) delete request.cpu;
  if (left.has("nodes")) delete request.nodes;
  if (left.has("ntasks-per-node") || left.has("ntasks")) delete request.ntasks;
  fillFields(request);
  const remarks = [t("터미널에서 제출한 작업이라 Slurm이 아는 값으로 채웠습니다. 제출하기 전에 확인하세요.")];
  if (/_/.test(job.id) && !form.elements.array.value) remarks.push(t("작업 배열의 번호는 알 수 없습니다. 필요하면 고급 설정에 적으세요."));
  setText("#scriptNote", remarks.join("\n"));
}
