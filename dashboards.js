// What the monitoring screens show: numbers, gauges, graphs and the node map.
// Loaded after charts.js and before app.js, which fetches the current state of the cluster.

const TONE = {
  cpu: "#12b5a5", gpu: "#f0713a", memory: "#9a86f5", disk: "#cb8f08",
  receive: "#3b93f7", send: "#e2559a",
  heat: "#f0713a", power: "#cb8f08", plain: "#3b93f7",
  idle: "#2fb95d", busy: "#3b93f7", warn: "#f5b01b", down: "#f0504f",
  running: "#3b93f7", pending: "#f5b01b", failed: "#f0504f", completed: "#2fb95d", other: "#7c89a3"
};
const NODE_STATES = [["busy", "사용 중"], ["idle", "비어 있음"], ["warn", "점검/오류"], ["down", "꺼짐"]];
const HEAT_LEVELS = [[0, TONE.idle], [75, TONE.warn], [85, TONE.down]];
const FULL_LEVELS = [[0, TONE.idle], [80, TONE.warn], [90, TONE.down]];
const RANGES = [["15m", "15분"], ["1h", "1시간"], ["6h", "6시간"], ["24h", "24시간"], ["7d", "7일"], ["30d", "30일"], ["90d", "90일"]];
const RANGE_VIEWS = new Set(["overview", "resources", "graphs", "nodes", "power"]);
const NODE_METRICS = {
  cpu: { most: "CPU 사용률이", unit: "%", max: 100, ramp: "cool", tone: TONE.cpu },
  memory: { most: "메모리 사용률이", unit: "%", max: 100, ramp: "cool", tone: TONE.memory },
  gpu: { most: "GPU 사용률이", unit: "%", max: 100, ramp: "cool", tone: TONE.gpu },
  gpu_temp: { most: "GPU 온도가", unit: "°C", min: 25, max: 90, ramp: "heat", tone: TONE.heat },
  gpu_power: { most: "GPU 전력이", unit: "W", ramp: "power", tone: TONE.power },
  network: { most: "네트워크 사용량이", unit: "B/s", ramp: "power", tone: TONE.receive }
};

let currentView = "overview";
let graphRange = { name: RANGES.some(([name]) => name === localStorage.getItem("graphRange")) ? localStorage.getItem("graphRange") : "6h", start: null, end: null };
let graphData = null;
let graphRequest = 0;
let nodeMetric = "cpu";
let nodeMapMode = "state";
let sceneMode = localStorage.getItem("sceneMode"); // "nodes" or "resources"; until one is picked the number of nodes decides
let nodeFilter = "all";
const nodeGraphs = new Map();
let busiestNetwork = 1e6; // the most bytes per second seen, for cards that do not tell their speed

// --- history --------------------------------------------------------------

function rangeQuery() {
  return graphRange.start === null ? `range=${graphRange.name}` : `start=${graphRange.start}&end=${graphRange.end}`;
}

async function loadGraphs() {
  if (!RANGE_VIEWS.has(currentView) && currentView !== "jobs") return;
  const request = ++graphRequest;
  const query = rangeQuery();
  const jobsToDo = [apiGet(`/api/history?${query}`, 15000)];
  const metric = { graphs: nodeMetric, power: "gpu_temp" }[currentView];
  if (metric && can("ops.view")) jobsToDo.push(apiGet(`/api/history/nodes?metric=${metric}&${query}`, 20000));
  const [cluster, nodes] = await Promise.allSettled(jobsToDo);
  if (request !== graphRequest) return;
  if (cluster.status === "fulfilled") graphData = cluster.value;
  if (nodes?.status === "fulfilled") nodeGraphs.set(metric, nodes.value);
  document.querySelector(".main").classList.remove("loading-graphs");
  drawDashboard();
}

function setRange(name, start = null, end = null) {
  graphRange = { name, start, end };
  if (start === null) localStorage.setItem("graphRange", name);
  drawRangePicker();
  document.querySelector(".main").classList.add("loading-graphs");
  loadGraphs();
}

function drawRangePicker() {
  const picker = document.querySelector("#rangePicker");
  picker.hidden = !RANGE_VIEWS.has(currentView);
  const buttons = RANGES.map(([name, label]) => {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = label;
    button.setAttribute("aria-pressed", String(graphRange.start === null && graphRange.name === name));
    button.addEventListener("click", () => setRange(name));
    return button;
  });
  if (graphRange.start !== null) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "picked";
    const { start, end } = graphRange;
    const sameDay = new Date(start * 1000).toDateString() === new Date(end * 1000).toDateString();
    button.textContent = `${Charts.clock(start, 90000)} – ${Charts.clock(end, sameDay ? 0 : 90000)} ×`;
    button.setAttribute("aria-label", "확대한 구간 해제");
    button.addEventListener("click", () => setRange(graphRange.name));
    buttons.unshift(button);
  }
  picker.replaceChildren(...buttons);
}

Charts.onZoom((start, end) => {
  if (start === null) {
    if (graphRange.start !== null) setRange(graphRange.name);
  } else setRange(graphRange.name, Math.round(start), Math.round(Math.max(end, start + 300)));
});

// The cluster's own numbers, or those of this server when there is no cluster.
function track(name) {
  const series = graphData?.series || {};
  return series[name]?.some((value) => value !== null) ? series[name] : series[`server_${name}`] || [];
}

function serverTrack(name) {
  return graphData?.series?.[`server_${name}`] || [];
}

function drawLines(selector, options, series, tracks) {
  const host = document.querySelector(selector);
  if (!host || !graphData) return;
  const chart = host.chart || new Charts.LineChart(host, { ...options, series });
  const data = { ...graphData, series: Object.fromEntries(series.map((item) => [item.key, tracks?.[item.key] ?? graphData.series[item.key] ?? []])) };
  chart.set(data, series, options);
}

function facts(selector, items) {
  const host = document.querySelector(selector);
  if (!host) return;
  host.classList.add("facts");
  host.replaceChildren(...items.map(([name, value, wide]) => {
    const box = document.createElement("div");
    if (wide) box.className = "wide";
    const label = document.createElement("span");
    label.textContent = name;
    const text = document.createElement("strong");
    text.textContent = value || "–";
    text.title = value || "";
    box.append(label, text);
    return box;
  }));
}

// --- numbers shared by several screens ------------------------------------

const sumOf = (rows, name) => rows.reduce((sum, row) => sum + Number(row[name] || 0), 0);
const share = (part, whole) => (whole > 0 ? (part / whole) * 100 : Number.NaN);
const measured = (value) => (value !== null && value !== undefined && Number.isFinite(Number(value)) ? Number(value) : Number.NaN);

function currentNumbers() {
  const system = latestSystem;
  const summary = latestSummary;
  const states = Object.fromEntries(NODE_STATES.map(([name]) => [name, latestNodes.filter((node) => nodeHealthType(node) === name).length]));
  const clusterMemory = Number(summary?.cluster_memory_total_bytes || 0);
  const local = system?.gpu?.summary || {};
  const gpuKnown = Number(summary?.gpu_total || 0) > 0;
  const serverTemp = Number(system?.temperature?.max_celsius || 0);
  const gpuTemp = Number(summary?.max_gpu_temp_celsius || local.max_temperature_celsius || 0);
  return {
    states,
    nodes: latestNodes.length,
    cpuAlloc: sumOf(latestNodes, "cpu_alloc"), cpuTotal: sumOf(latestNodes, "cpu_total"),
    gpuAlloc: sumOf(latestNodes, "gpu_alloc"), gpuTotal: sumOf(latestNodes, "gpu_total") || Number(summary?.gpu_total || local.count || 0),
    // Without exporters the summary says 0, which would be wrong for a busy cluster.
    cpu: Number(summary?.cluster_core_total || 0) > 0 ? measured(summary.cluster_cpu_usage_percent) : measured(system?.cpu?.usage_percent),
    gpu: gpuKnown ? measured(summary.gpu_usage_percent) : local.count ? measured(local.avg_utilization_percent) : Number.NaN,
    memory: clusterMemory ? measured(summary.cluster_memory_usage_percent) : measured(system?.memory?.usage_percent),
    memoryUsed: clusterMemory ? summary.cluster_memory_used_bytes : system?.memory?.used_bytes,
    memoryTotal: clusterMemory || system?.memory?.total_bytes,
    disk: measured(system?.disk?.usage_percent),
    wire: summary?.network || system?.network,
    running: jobs.filter((job) => ["running", "completing"].includes(job.status)).length,
    pending: jobs.filter((job) => jobStatusType(job.status) === "pending").length,
    cores: Number(summary?.cluster_core_total || summary?.cpu_total || system?.cpu?.logical_count || 0),
    serverTemp, gpuTemp, hottest: Math.max(serverTemp, gpuTemp),
    gpuPower: Number(summary?.gpu_power_watts || local.total_power_watts || 0)
  };
}

function totalsNow(...names) {
  const lines = names.map((name) => graphData?.series?.[name] || []);
  return (lines[0] || []).map((_, index) => {
    const values = lines.map((line) => line[index]).filter((value) => value !== null && value !== undefined);
    return values.length ? values.reduce((sum, value) => sum + value, 0) : null;
  });
}

// --- node map ---------------------------------------------------------------

function nodeCell(node, mode) {
  const type = nodeHealthType(node);
  const cpu = Number.isFinite(measured(node.cpu_usage_percent)) ? measured(node.cpu_usage_percent) : nodeUsagePercent(node.cpu_alloc, node.cpu_total);
  const gpus = Number(node.gpu_total || 0);
  const rows = [
    { name: "상태", value: `${node.state || "-"}`, color: TONE[type] },
    { name: "CPU 사용률", value: `${Math.round(cpu)}%`, color: TONE.cpu },
    { name: "CPU 할당", value: `${node.cpu_alloc || 0} / ${node.cpu_total || 0}` }
  ];
  if (Number.isFinite(measured(node.memory_usage_percent))) rows.push({ name: "메모리", value: `${Math.round(node.memory_usage_percent)}%`, color: TONE.memory });
  if (gpus) rows.push({ name: "GPU 할당", value: `${node.gpu_alloc || 0} / ${gpus}`, color: TONE.gpu });
  if (node.reason && ["warn", "down"].includes(type)) rows.push({ name: "이유", value: String(node.reason).slice(0, 60) });
  const short = String(node.name || "-").replace(/^(login|node|cpu|gpu)(?=.*\d)/, (word) => word[0]);
  const cell = { name: node.name || "-", short: short.length > 6 ? `…${short.slice(-5)}` : short, rows, pulse: type === "down", node };
  const values = { cpu, memory: measured(node.memory_usage_percent), gpu: gpus ? nodeUsagePercent(node.gpu_alloc, gpus) : Number.NaN };
  if (mode === "state") return { ...cell, label: `${Math.round(cpu)}%`, color: Charts.fade(TONE[type], type === "idle" ? 0.2 : 0.36), edge: TONE[type] };
  const value = values[mode];
  if (!Number.isFinite(value) || type === "down") return { ...cell, label: "", color: "rgba(124, 137, 163, 0.12)", edge: "rgba(124, 137, 163, 0.4)", ink: "#8b97ad" };
  return { ...cell, label: `${Math.round(value)}%`, color: Charts.ramp("cool", value / 100), edge: Charts.ramp("cool", Math.min(value / 100 + 0.18, 1)), ink: value > 55 ? "#04201d" : "#ffffff" };
}

function sortedNodes(nodes) {
  const order = { login: 0, cpu: 1, gpu: 2 };
  return nodes.slice().sort((a, b) => order[nodeFarmType(a)] - order[nodeFarmType(b)] || String(a.name).localeCompare(String(b.name), "en", { numeric: true }));
}

function showNode(name) {
  openView("nodes");
  nodeFilter = "all";
  drawDashboard();
  const card = document.querySelector(`#nodeCardList [data-node="${CSS.escape(name)}"]`);
  if (!card) return;
  card.scrollIntoView({ block: "center", behavior: Charts.motion.paused ? "auto" : "smooth" });
  card.classList.remove("found");
  requestAnimationFrame(() => card.classList.add("found"));
}

function drawNodeMap(selector, nodes, mode, options) {
  const host = document.querySelector(selector);
  if (!host) return;
  if (!nodes.length) {
    host.replaceChildren();
    renderEmptyInline(selector, "노드 데이터 없음", "Slurm이 연결되면 노드마다 한 칸씩 표시됩니다.");
    return;
  }
  Charts.honeycomb(host, sortedNodes(nodes).map((node) => nodeCell(node, mode)), { onSelect: (cell) => showNode(cell.name), ...options });
}

function drawNodeKey(selector, nodes, mode) {
  const host = document.querySelector(selector);
  if (!host) return;
  if (mode !== "state") {
    const colors = [0, 0.2, 0.4, 0.6, 0.8, 1].map((part) => Charts.ramp("cool", part)).join(", ");
    host.innerHTML = `<span>0%</span><i class="ramp" style="background: linear-gradient(90deg, ${colors})"></i><span>100%</span>`;
    return;
  }
  host.replaceChildren(...NODE_STATES.map(([type, name]) => {
    const item = document.createElement("span");
    const key = document.createElement("i");
    key.style.background = TONE[type];
    const count = document.createElement("b");
    count.textContent = nodes.filter((node) => nodeHealthType(node) === type).length;
    item.append(key, name, " ", count);
    return item;
  }));
}

// --- screens ----------------------------------------------------------------

// The Windows Edition watches one PC, without Slurm.
function onWindows() {
  return document.body.classList.contains("windows-edition");
}

// "gpu[01-03,07],login1" means five nodes.
function expandHosts(text) {
  const names = [];
  (String(text || "").match(/[^,[]+(?:\[[^\]]*\][^,[]*)*/g) || []).forEach((part) => {
    const range = part.match(/^(.*?)\[([^\]]*)\](.*)$/);
    if (!range) names.push(part.trim());
    else range[2].split(",").forEach((piece) => {
      const [from, to = from] = piece.split("-");
      for (let number = Number(from); number <= Number(to) && names.length < 5000; number += 1) names.push(`${range[1]}${String(number).padStart(from.length, "0")}${range[3]}`);
    });
  });
  return names;
}

// How much of the network is in use. Cards carry as much in both directions at once, so the busier direction counts.
function networkUse(wire) {
  const [received, sent, link] = ["rx", "tx", "link"].map((way) => Number(wire?.[`${way}_bytes_per_sec`] || 0));
  const before = !link && wire === latestSystem?.network ? [...(graphData?.series?.server_net_rx || []), ...(graphData?.series?.server_net_tx || [])] : [];
  busiestNetwork = Math.max(busiestNetwork, received, sent, ...before);
  const [receivedPercent, sentPercent] = [received, sent].map((bytes) => (100 * bytes) / (link || busiestNetwork));
  const percent = Math.max(receivedPercent, sentPercent);
  return {
    percent, receivedPercent, sentPercent,
    rows: [
      { name: "받는 속도", value: Charts.format(received, "B/s"), color: TONE.receive },
      { name: "보내는 속도", value: Charts.format(sent, "B/s"), color: TONE.send },
      link ? { name: wire === latestSystem?.network ? "회선 속도" : "모든 회선 속도", value: linkText(link) } : { name: "최근 최고치", value: Charts.format(busiestNetwork, "B/s") },
      { name: link ? "사용률" : "최고치 대비", value: Charts.format(percent, "%") }
    ]
  };
}

// Network cards are sold by bits, not by bytes: 1.25 GB/s is 10 Gbps.
function linkText(bytes) {
  const [size, unit] = [[1e12, "Tbps"], [1e9, "Gbps"], [1e6, "Mbps"]].find(([least]) => bytes * 8 >= least) || [1e6, "Mbps"];
  return `${Charts.format((bytes * 8) / size)} ${unit}`;
}

// The moving picture: the nodes of the cluster, or the resources in use.
function drawScene(now) {
  const hero = document.querySelector("#clusterHero");
  hero.hidden = !window.ClusterScene || (!latestSystem && !now.nodes);
  if (hero.hidden) return;
  const slurm = now.nodes > 0 && !onWindows();
  const many = slurm && now.nodes > 1;
  const cluster = slurm && (sceneMode ? sceneMode === "nodes" : many);
  const picker = document.querySelector("#sceneMode");
  picker.hidden = !slurm;
  picker.querySelectorAll("button").forEach((button) => button.setAttribute("aria-pressed", String((button.dataset.scene === "nodes") === cluster)));
  let items;
  let rings;
  const streams = [];
  if (cluster) {
    rings = [{ value: share(now.cpuAlloc, now.cpuTotal) / 100, color: TONE.cpu }, ...(now.gpuTotal ? [{ value: share(now.gpuAlloc, now.gpuTotal) / 100, color: TONE.gpu }] : [])];
    items = sortedNodes(latestNodes).map((node) => {
      const type = nodeHealthType(node);
      const { name, short, rows } = nodeCell(node, "state");
      const cpu = measured(node.cpu_usage_percent);
      return {
        name, short, rows, color: TONE[type], alarm: type === "warn" || type === "down", off: type === "down",
        value: (Number.isFinite(cpu) ? cpu : nodeUsagePercent(node.cpu_alloc, node.cpu_total)) / 100,
        lights: Number(node.gpu_total || 0), lit: Number(node.gpu_alloc || 0), open: () => showNode(name)
      };
    });
    const place = new Map(items.map((item, index) => [item.name, index]));
    jobs.filter((job) => ["running", "completing"].includes(job.status)).forEach((job) => expandHosts(job.nodelist).forEach((name, part) => {
      if (place.has(name)) streams.push({ to: place.get(name), color: Number(job.gpus) > 0 ? TONE.gpu : TONE.cpu, seed: ((Number.parseInt(job.id, 10) || 0) * 0.618 + part * 0.37) % 1 });
    }));
  } else {
    const gpus = latestSystem?.gpu?.gpus || [];
    const network = networkUse(now.wire);
    items = [
      { name: "CPU", value: now.cpu, color: TONE.cpu },
      { name: "메모리", value: now.memory, color: TONE.memory },
      { name: many ? "서버 디스크" : "디스크", value: now.disk, color: FULL_LEVELS.reduce((tone, [from, color]) => (now.disk >= from ? color : tone), TONE.disk) },
      ...(now.gpuTotal ? [{ name: "GPU", value: now.gpu, color: TONE.gpu, lights: now.gpuTotal, lit: many ? now.gpuAlloc : gpus.filter((gpu) => Number(gpu.utilization_percent) > 5).length }] : []),
      ...(now.wire ? [{ name: "네트워크", value: network.percent, color: TONE.receive, rows: network.rows, out: network.sentPercent / 100, back: network.receivedPercent / 100 }] : [])
    ].map((item) => ({ rows: [{ name: "사용률", value: Charts.format(item.value, "%"), color: item.color }], ...item, value: (item.value || 0) / 100 }));
    items.forEach((item, to) => streams.push({ to, color: item.color, seed: 0.2 + to * 0.23, out: item.out, back: item.back }));
    rings = items.map(({ value, color }) => ({ value, color }));
  }
  window.ClusterScene.update({ items, streams, rings, waiting: now.pending, load: (cluster ? share(now.cpuAlloc, now.cpuTotal) : now.cpu) / 100 });
  // Without exporters on the nodes only this server is measured.
  const whole = many && Number(latestSummary?.cluster_core_total || 0) > 0;
  setText("#heroTitle", cluster || whole ? "라이브 클러스터" : "라이브 서버");
  setText("#heroText", cluster
    ? `노드 ${now.nodes}대에서 작업 ${now.running}개가 실행 중입니다.${now.pending ? ` ${now.pending}개가 차례를 기다립니다.` : ""}`
    : whole ? `노드 ${now.nodes}대가 지금 쓰는 자원입니다.` : "이 서버가 지금 쓰는 자원입니다.");
  const waiting = ["dot", TONE.pending, "가운데 떼: 대기 중인 작업"];
  const keys = cluster ? [
    ["bar", TONE.busy, "기둥 높이: CPU 사용률"], ["stream", TONE.cpu, "빛줄기: 실행 중인 작업"], ...(now.gpuTotal ? [["stream", TONE.gpu, "GPU 작업"], ["dot", TONE.gpu, "기둥 위 불빛: 할당된 GPU"]] : []),
    ["ring", TONE.cpu, now.gpuTotal ? "가운데 고리: 할당된 CPU와 GPU" : "가운데 고리: 할당된 CPU"], waiting
  ] : [
    ["bar", TONE.plain, "기둥 높이와 가운데 고리: 사용률"], ...(now.gpuTotal ? [["dot", TONE.gpu, `기둥 위 불빛: ${many ? "할당된" : "사용 중인"} GPU`]] : []), ...(now.pending ? [waiting] : [])
  ];
  document.querySelector("#heroKey").replaceChildren(...keys.map(([kind, color, text]) => {
    const item = document.createElement("span");
    const key = document.createElement("i");
    key.className = kind;
    key.style.setProperty("--tone", color);
    item.append(key, text);
    return item;
  }));
}

window.addEventListener("cluster-scene-ready", () => drawDashboard());

function drawOverview() {
  const now = currentNumbers();
  const slurm = now.nodes > 0 && !onWindows();
  drawScene(now);
  const upNodes = now.nodes - now.states.warn - now.states.down;
  Charts.stats(document.querySelector("#overviewStats"), [
    { key: "cpu", label: "CPU 사용률", value: now.cpu, unit: "%", color: TONE.cpu, points: track("cpu"), note: slurm ? `${now.cpuAlloc.toLocaleString("ko-KR")} / ${now.cpuTotal.toLocaleString("ko-KR")} 코어 할당` : `${now.cores} 코어` },
    { key: "gpu", label: "GPU 사용률", value: now.gpu, text: now.gpuTotal ? "–" : "없음", unit: "%", color: TONE.gpu, points: track("gpu"), note: now.gpuTotal ? `${now.gpuAlloc} / ${now.gpuTotal}장 할당` : "GPU가 감지되지 않음" },
    { key: "memory", label: "메모리 사용률", value: now.memory, unit: "%", color: TONE.memory, points: track("memory"), note: now.memoryTotal ? `${formatBytes(now.memoryUsed)} / ${formatBytes(now.memoryTotal)}` : "" },
    ...(slurm || jobs.length ? [
      { key: "running", label: "실행 중인 작업", value: now.running, unit: "count", color: TONE.running, points: graphData?.series?.jobs_running || [], note: "Slurm" },
      { key: "pending", label: "대기 중인 작업", value: now.pending, unit: "count", color: TONE.pending, points: graphData?.series?.jobs_pending || [], note: now.pending ? "자원을 기다리는 중" : "기다리는 작업 없음" },
      { key: "nodes", label: "가동 중인 노드", value: upNodes, unit: "count", of: now.nodes, color: now.states.down ? TONE.down : now.states.warn ? TONE.warn : TONE.idle, points: totalsNow("nodes_busy", "nodes_idle"), note: now.nodes - upNodes ? `확인할 노드 ${now.nodes - upNodes}대` : "모두 정상" }
    ] : [
      { key: "disk", label: "디스크 사용률", value: now.disk, unit: "%", color: TONE.disk, points: serverTrack("disk"), note: latestSystem?.disk ? `${formatBytes(latestSystem.disk.free_bytes)} 남음` : "" },
      { key: "load", label: "시스템 부하", value: measured(latestSystem?.cpu?.load1), unit: "load", color: TONE.plain, points: serverTrack("load1"), note: `${latestSystem?.cpu?.logical_count || "-"} 코어` }
    ])
  ]);

  drawLines("#usageChart", { unit: "%", min: 0, max: 100, label: "사용률 추이" }, [
    { key: "cpu", name: "CPU", color: TONE.cpu }, { key: "gpu", name: "GPU", color: TONE.gpu }, { key: "memory", name: "메모리", color: TONE.memory }
  ], { cpu: track("cpu"), gpu: track("gpu"), memory: track("memory") });

  const gauges = document.querySelector("#overviewGauges");
  const shown = [
    ...(slurm ? [{ key: "cpu", label: "CPU 할당", value: share(now.cpuAlloc, now.cpuTotal), note: `${now.cpuAlloc} / ${now.cpuTotal}`, color: TONE.cpu }] : [{ key: "cpu", label: "CPU", value: now.cpu, note: `${now.cores} 코어`, color: TONE.cpu }]),
    { key: "gpu", label: slurm ? "GPU 할당" : "GPU", value: slurm ? share(now.gpuAlloc, now.gpuTotal) : now.gpu, note: now.gpuTotal ? `${slurm ? `${now.gpuAlloc} / ` : ""}${now.gpuTotal}장` : "없음", color: TONE.gpu },
    { key: "memory", label: "메모리", value: now.memory, note: formatBytes(now.memoryTotal), color: TONE.memory },
    { key: "disk", label: "서버 디스크", value: now.disk, note: latestSystem?.disk ? `${formatBytes(latestSystem.disk.free_bytes)} 남음` : "", color: TONE.idle, levels: FULL_LEVELS }
  ];
  shown.forEach((item, index) => {
    const host = gauges.children[index] || gauges.appendChild(document.createElement("div"));
    Charts.gauge(host, item);
  });

  drawNodeMap("#overviewNodes", latestNodes, nodeMapMode, { height: 280, maxSize: 34 });
  drawNodeKey("#overviewNodeKey", latestNodes, nodeMapMode);
  drawLines("#jobFlowChart", { unit: "count", min: 0, stacked: true, label: "작업 수 추이", empty: "Slurm 작업 기록이 아직 없습니다." }, [
    { key: "jobs_running", name: "실행 중", color: TONE.running }, { key: "jobs_pending", name: "대기 중", color: TONE.pending }
  ]);
  drawHealth(now);
  const site = latestSummary?.site || {};
  facts("#serverProfile", [
    ["서버", latestSystem?.hostname], ["IP", latestSystem?.ip_address], ["운영체제", formatOs(latestSystem?.os), true],
    ["전체 CPU", now.cores ? `${Math.round(now.cores).toLocaleString("ko-KR")} 코어` : ""], ["전체 GPU", now.gpuTotal ? `${now.gpuTotal}장` : "없음"],
    ["켜진 시간", latestSystem?.uptime_human], ["서버 시각", formatClock(latestSystem?.time)],
    ["위치", [site.name, site.facility].filter(Boolean).join(" · ") || "설정 안 함", true]
  ]);
}

function drawHealth(now) {
  const downTargets = latestTargets.filter((target) => target.health !== "up").length;
  const troubled = now.states.down + now.states.warn;
  const full = [["디스크", now.disk], ["메모리", now.memory]].filter(([, value]) => value >= 90);
  const connected = !!latestSystem || !!latestSummary;
  const level = !connected ? "unknown" : now.states.down || full.length ? "bad" : troubled || downTargets ? "warn" : "ok";
  const badge = document.querySelector("#healthBadge");
  badge.textContent = { ok: "정상", warn: "주의", bad: "확인 필요", unknown: "연결 안 됨" }[level];
  badge.className = `health-badge ${level}`;
  setText("#healthTitle", { ok: "모두 정상입니다", warn: "살펴볼 것이 있습니다", bad: "지금 확인해야 할 것이 있습니다", unknown: "서버에 연결하지 못했습니다" }[level]);
  const reasons = [
    now.states.down ? `꺼진 노드 ${now.states.down}대` : "", now.states.warn ? `점검 중이거나 오류인 노드 ${now.states.warn}대` : "",
    downTargets ? `응답하지 않는 수집 대상 ${downTargets}개` : "", ...full.map(([name, value]) => `${name} ${Math.round(value)}%`)
  ].filter(Boolean);
  setText("#healthDetail", reasons.length ? reasons.join(", ") : connected ? "노드, 저장 공간, 수집 대상에 문제가 없습니다." : "D-aquila가 실행 중인지 확인하세요.");
  const slurm = now.nodes > 0 || jobs.length > 0;
  const signals = [["D-aquila", connected], ...(onWindows() ? [] : [["Slurm", slurm]]), ...(can("ops.view") ? [["Prometheus", latestTargets.length > 0]] : [])];
  document.querySelector("#healthSignals").innerHTML = signals.map(([name, on]) => `<div class="${on ? "on" : ""}"><i></i><span>${name}</span><strong>${on ? "연결됨" : "연결 안 됨"}</strong></div>`).join("");
}

function drawResources() {
  const system = latestSystem;
  const network = Number(system?.network?.rx_bytes_per_sec || 0) + Number(system?.network?.tx_bytes_per_sec || 0);
  const load = measured(system?.cpu?.load1);
  const cores = Number(system?.cpu?.logical_count || 0);
  const temperature = Number(system?.temperature?.max_celsius || 0);
  Charts.stats(document.querySelector("#resourceStats"), [
    { key: "cpu", label: "CPU 사용률", value: measured(system?.cpu?.usage_percent), unit: "%", color: TONE.cpu, points: serverTrack("cpu"), note: system?.cpu ? `${cores} 스레드 / ${system.cpu.physical_count || "-"} 코어` : "" },
    { key: "load", label: "부하 (1분)", value: load, unit: "load", color: TONE.plain, points: serverTrack("load1"), note: cores ? `코어당 ${(load / cores).toFixed(2)}` : "" },
    { key: "memory", label: "메모리", value: measured(system?.memory?.usage_percent), unit: "%", color: TONE.memory, points: serverTrack("memory"), note: system?.memory ? `${formatBytes(system.memory.available_bytes)} 남음` : "" },
    { key: "network", label: "네트워크", value: network, unit: "B/s", color: TONE.receive, points: totalsNow("server_net_rx", "server_net_tx"), note: "받기 + 보내기" },
    { key: "disk", label: "디스크 사용률", value: measured(system?.disk?.usage_percent), unit: "%", color: TONE.disk, points: serverTrack("disk"), note: system?.disk ? `${formatBytes(system.disk.free_bytes)} 남음` : "" },
    { key: "temp", label: "서버 온도", value: temperature || null, text: "센서 없음", unit: "°C", color: TONE.heat, points: serverTrack("temp"), note: "가장 뜨거운 센서" }
  ]);
  drawLines("#serverCpuChart", { unit: "%", min: 0, max: 100, label: "CPU 사용률" }, [{ key: "server_cpu", name: "CPU", color: TONE.cpu }]);
  drawLines("#serverLoadChart", { unit: "load", min: 0, label: "시스템 부하", limits: cores ? [{ value: cores, name: "코어 수", color: "#8b97ad" }] : [] }, [
    { key: "server_load1", name: "1분", color: "#9ccbff" }, { key: "server_load5", name: "5분", color: "#5aa5f7" }, { key: "server_load15", name: "15분", color: "#2f6fcb" }
  ]);
  drawLines("#serverMemoryChart", { unit: "%", min: 0, max: 100, label: "메모리 사용률" }, [{ key: "server_memory", name: "메모리", color: TONE.memory }]);
  drawLines("#serverNetworkChart", { unit: "B/s", label: "네트워크" }, [
    { key: "server_net_rx", name: "받기", color: TONE.receive }, { key: "server_net_tx", name: "보내기 (아래쪽)", color: TONE.send, below: true }
  ]);
  drawLines("#serverDiskChart", { unit: "B/s", label: "디스크 입출력" }, [
    { key: "server_disk_read", name: "읽기", color: TONE.receive }, { key: "server_disk_write", name: "쓰기 (아래쪽)", color: TONE.send, below: true }
  ]);
  Charts.bars(document.querySelector("#filesystemList"), (system?.filesystems || []).map((disk) => ({
    name: disk.label ? `${disk.label} (${disk.mountpoint || "-"})` : disk.mountpoint || "-",
    note: `${formatBytes(disk.used_bytes)} / ${formatBytes(disk.total_bytes)}`,
    value: Number(disk.usage_percent || 0),
    color: FULL_LEVELS.reduce((tone, [from, color]) => (Number(disk.usage_percent || 0) >= from ? color : tone), TONE.idle)
  })), "마운트 정보를 읽을 수 없습니다.");
  facts("#serverFacts", [
    ["메모리 사용", system?.memory ? `${formatBytes(system.memory.used_bytes)} / ${formatBytes(system.memory.total_bytes)}` : ""],
    ["부하 1 / 5 / 15분", system?.cpu ? `${system.cpu.load1} / ${system.cpu.load5} / ${system.cpu.load15}` : ""],
    ["받은 양 (부팅 후)", formatBytes(system?.network?.bytes_recv)], ["보낸 양 (부팅 후)", formatBytes(system?.network?.bytes_sent)],
    ["읽은 양 (부팅 후)", formatBytes(system?.disk_io?.read_bytes)], ["쓴 양 (부팅 후)", formatBytes(system?.disk_io?.write_bytes)],
    ["읽기 횟수", Number(system?.disk_io?.read_count || 0).toLocaleString("ko-KR")], ["쓰기 횟수", Number(system?.disk_io?.write_count || 0).toLocaleString("ko-KR")],
    ["부팅한 시각", system?.boot_time ? new Date(system.boot_time).toLocaleString("ko-KR") : ""], ["켜진 시간", system?.uptime_human]
  ]);
}

function drawGraphs() {
  const now = currentNumbers();
  const metric = NODE_METRICS[nodeMetric];
  const data = nodeGraphs.get(nodeMetric);
  document.querySelectorAll("#nodeMetricPicker button").forEach((button) => button.setAttribute("aria-pressed", String(button.dataset.metric === nodeMetric)));
  if (data) {
    const host = document.querySelector("#nodeHeatMap");
    const kind = nodeMetric.startsWith("gpu") ? "dcgm-exporter" : "node-exporter";
    const chart = host.chart || new Charts.HeatMap(host, { label: "노드별 추이" });
    chart.set(data, { unit: metric.unit, min: metric.min ?? 0, max: metric.max, ramp: metric.ramp, empty: data.error ? "Prometheus에 연결하지 못했습니다. 설정 화면에서 주소를 확인하세요." : `이 구간에 기록이 없습니다. 노드에 ${kind}가 설치되어 있어야 합니다.` });
    const rows = Object.entries(data.nodes);
    const at = (index, pick) => {
      const values = rows.map(([, line]) => line[index]).filter((value) => value !== null);
      return values.length ? pick(values) : null;
    };
    const columns = Array.from({ length: data.count }, (_, index) => index);
    const spread = {
      ...data, series: {
        high: columns.map((index) => at(index, (values) => Math.max(...values))),
        mean: columns.map((index) => at(index, (values) => values.reduce((sum, value) => sum + value, 0) / values.length)),
        low: columns.map((index) => at(index, (values) => Math.min(...values)))
      }
    };
    const lines = document.querySelector("#nodeSpreadChart");
    const options = { unit: metric.unit, min: metric.min === undefined ? 0 : undefined, max: metric.unit === "%" ? 100 : undefined, label: "노드 사이의 차이" };
    const series = [{ key: "high", name: "가장 높은 노드", color: "#d5dceb" }, { key: "mean", name: "평균", color: metric.tone }, { key: "low", name: "가장 낮은 노드", color: "#7c89a3" }];
    (lines.chart || new Charts.LineChart(lines, { series })).set(spread, series, options);
    const latest = rows.map(([name, line]) => ({ name, value: line[line.length - 1] ?? line[line.length - 2] })).filter((row) => Number.isFinite(row.value)).sort((a, b) => b.value - a.value).slice(0, 10);
    const top = metric.max || Math.max(...latest.map((row) => row.value), 1);
    Charts.bars(document.querySelector("#busiestNodes"), latest.map((row) => ({ name: row.name, value: (row.value / top) * 100, text: Charts.format(row.value, metric.unit), color: metric.tone })), "표시할 노드가 없습니다.");
    setText("#busiestTitle", `${metric.most} 가장 높은 노드`);
  }
  drawLines("#clusterUsageChart", { unit: "%", min: 0, max: 100, label: "실제 사용률" }, [
    { key: "cpu", name: "CPU", color: TONE.cpu }, { key: "gpu", name: "GPU", color: TONE.gpu }, { key: "memory", name: "메모리", color: TONE.memory }, { key: "gpu_memory", name: "GPU 메모리", color: TONE.power }
  ], { cpu: track("cpu"), gpu: track("gpu"), memory: track("memory"), gpu_memory: graphData?.series?.gpu_memory || [] });
  drawLines("#allocationChart", { unit: "%", min: 0, max: 100, label: "Slurm 할당률", empty: "Slurm 기록이 아직 없습니다." }, [
    { key: "cpu_alloc", name: "CPU 할당", color: TONE.cpu }, { key: "gpu_alloc", name: "GPU 할당", color: TONE.gpu }
  ]);
  drawNodeStates("#nodeStateChart");
  drawLines("#jobCountChart", { unit: "count", min: 0, stacked: true, label: "작업 수", empty: "Slurm 작업 기록이 아직 없습니다." }, [
    { key: "jobs_running", name: "실행 중", color: TONE.running }, { key: "jobs_pending", name: "대기 중", color: TONE.pending }
  ]);
  drawLines("#gpuPowerChart", { unit: "W", min: 0, label: "GPU 전력", empty: "GPU 기록이 없습니다. 노드에 dcgm-exporter가 설치되어 있어야 합니다." }, [{ key: "gpu_power", name: "GPU 전력 합계", color: TONE.power }]);
  Charts.donut(document.querySelector("#nodeStateDonut"), NODE_STATES.map(([type, name]) => ({ name, value: now.states[type], color: TONE[type] })), "노드");
}

function drawNodeStates(selector) {
  drawLines(selector, { unit: "count", min: 0, stacked: true, label: "노드 상태", empty: "Slurm 노드 기록이 아직 없습니다." }, NODE_STATES.map(([type, name]) => ({ key: `nodes_${type}`, name, color: TONE[type] })));
}

function drawNodes() {
  const now = currentNumbers();
  const series = graphData?.series || {};
  Charts.stats(document.querySelector("#nodeStats"), [
    { key: "all", label: "전체 노드", value: now.nodes, unit: "count", color: TONE.plain, note: "Slurm에 등록됨" },
    { key: "busy", label: "사용 중", value: now.states.busy, unit: "count", color: TONE.busy, points: series.nodes_busy || [], note: "작업이 실행 중" },
    { key: "idle", label: "비어 있음", value: now.states.idle, unit: "count", color: TONE.idle, points: series.nodes_idle || [], note: "바로 쓸 수 있음" },
    { key: "bad", label: "확인할 노드", value: now.states.warn + now.states.down, unit: "count", color: now.states.warn + now.states.down ? TONE.down : TONE.other, points: totalsNow("nodes_warn", "nodes_down"), note: `점검/오류 ${now.states.warn} · 꺼짐 ${now.states.down}` },
    { key: "cpu", label: "CPU 할당률", value: share(now.cpuAlloc, now.cpuTotal), unit: "%", color: TONE.cpu, points: series.cpu_alloc || [], note: `${now.cpuAlloc} / ${now.cpuTotal} 코어` },
    { key: "gpu", label: "GPU 할당률", value: share(now.gpuAlloc, now.gpuTotal), text: "없음", unit: "%", color: TONE.gpu, points: series.gpu_alloc || [], note: now.gpuTotal ? `${now.gpuAlloc} / ${now.gpuTotal}장` : "" }
  ]);
  const visible = latestNodes.filter((node) => nodeFilter === "all" || (nodeFilter === "gpu" ? Number(node.gpu_total || 0) > 0 : ["warn", "down"].includes(nodeHealthType(node))));
  document.querySelectorAll("#nodeFilter button").forEach((button) => button.setAttribute("aria-pressed", String(button.dataset.filter === nodeFilter)));
  drawNodeMap("#nodeMap", visible, nodeMapMode, { height: 420, maxSize: 44 });
  drawNodeKey("#nodeMapKey", visible, nodeMapMode);
  drawNodeStates("#nodeHistoryChart");
  renderNodeCards(visible);
}

function drawPower() {
  const now = currentNumbers();
  const series = graphData?.series || {};
  const exporters = (name) => {
    const found = latestTargets.filter((target) => String(target.job || "").toLowerCase().includes(name));
    return { total: found.length, up: found.filter((target) => target.health === "up").length };
  };
  const dcgm = exporters("dcgm");
  const ipmi = exporters("ipmi");
  const sensors = latestSystem?.temperature?.readings || [];
  const level = now.hottest >= 85 ? "bad" : now.hottest >= 75 ? "warn" : now.hottest > 0 ? "ok" : "unknown";
  Charts.stats(document.querySelector("#powerStats"), [
    { key: "gpuTemp", label: "GPU 최고 온도", value: now.gpuTemp || null, text: "기록 없음", unit: "°C", color: TONE.heat, points: series.gpu_temp || [], note: "모든 노드에서 가장 높은 값" },
    { key: "power", label: "GPU 전력 합계", value: now.gpuPower || null, text: "기록 없음", unit: "W", color: TONE.power, points: series.gpu_power || [], note: now.gpuTotal && now.gpuPower ? `GPU당 평균 ${Math.round(now.gpuPower / now.gpuTotal)} W` : "" },
    { key: "server", label: "이 서버 온도", value: now.serverTemp || null, text: "센서 없음", unit: "°C", color: TONE.send, points: series.server_temp || [], note: sensors.length ? `센서 ${sensors.length}개 중 최고` : "" },
    { key: "room", label: "85°C까지 여유", value: now.hottest ? Math.max(0, 85 - now.hottest) : null, unit: "°C", color: { ok: TONE.idle, warn: TONE.warn, bad: TONE.down, unknown: TONE.other }[level], note: "가장 뜨거운 곳 기준" }
  ]);
  Charts.gauge(document.querySelector("#thermalGauge"), { value: now.hottest || Number.NaN, max: 100, unit: "°C", label: { ok: "정상", warn: "주의", bad: "위험", unknown: "센서 없음" }[level], note: "75°C부터 주의, 85°C부터 위험", color: TONE.idle, levels: HEAT_LEVELS });
  drawLines("#thermalChart", { unit: "°C", min: 20, label: "온도 추이", empty: "온도 기록이 없습니다.", limits: [{ value: 75, name: "주의", color: TONE.warn }, { value: 85, name: "위험", color: TONE.down }] }, [
    { key: "gpu_temp", name: "GPU 최고", color: TONE.heat }, { key: "server_temp", name: "이 서버", color: TONE.send }
  ]);
  drawLines("#powerChart", { unit: "W", min: 0, label: "GPU 전력 추이", empty: "GPU 기록이 없습니다. 노드에 dcgm-exporter가 설치되어 있어야 합니다." }, [{ key: "gpu_power", name: "GPU 전력 합계", color: TONE.power }]);
  const heat = nodeGraphs.get("gpu_temp");
  if (heat) {
    const host = document.querySelector("#thermalMap");
    const metric = NODE_METRICS.gpu_temp;
    (host.chart || new Charts.HeatMap(host, { label: "노드별 GPU 온도" })).set(heat, { ...metric, empty: heat.error ? "Prometheus에 연결하지 못했습니다." : "GPU 온도 기록이 없습니다. 노드에 dcgm-exporter가 설치되어 있어야 합니다." });
  }
  const source = (name, found) => `<div class="${found.up ? "on" : ""}"><i></i><span>${name}</span><strong>${found.total ? `${found.up} / ${found.total}` : "없음"}</strong></div>`;
  document.querySelector("#powerSources").innerHTML = source("DCGM (GPU)", dcgm) + source("IPMI (서버 전원)", ipmi) + source("이 서버의 센서", { total: sensors.length, up: sensors.length });
  Charts.bars(document.querySelector("#sensorList"), sensors.slice().sort((a, b) => b.current_celsius - a.current_celsius).slice(0, 10).map((sensor) => ({
    name: sensor.label || sensor.chip || "-", note: sensor.chip === sensor.label ? "" : sensor.chip, value: sensor.current_celsius, text: `${Math.round(sensor.current_celsius)}°C`,
    color: HEAT_LEVELS.reduce((tone, [from, color]) => (sensor.current_celsius >= from ? color : tone), TONE.idle)
  })), "이 서버에서 온도 센서를 읽을 수 없습니다.");
  const events = [];
  if (level === "warn" || level === "bad") events.push({ level, title: `온도가 높습니다 (${Math.round(now.hottest)}°C)`, detail: now.gpuTemp >= now.serverTemp ? "GPU 온도입니다. 아래 지도에서 노드를 확인하세요." : "이 서버의 온도입니다." });
  if (dcgm.total > dcgm.up) events.push({ level: "warn", title: "응답하지 않는 DCGM 수집 대상", detail: `${dcgm.total - dcgm.up}개` });
  if (ipmi.total > ipmi.up) events.push({ level: "warn", title: "응답하지 않는 IPMI 수집 대상", detail: `${ipmi.total - ipmi.up}개` });
  if (!dcgm.total) events.push({ level: "info", title: "GPU 온도와 전력을 모으려면", detail: "노드에 dcgm-exporter를 설치하고 설정 화면에 추가하세요." });
  if (!ipmi.total) events.push({ level: "info", title: "서버 전원과 흡기 온도를 모으려면", detail: "ipmi-exporter를 설치하고 설정 화면에 추가하세요." });
  if (!events.length) events.push({ level: "ok", title: "확인할 것 없음", detail: "온도와 전력이 안정적입니다." });
  document.querySelector("#powerEventList").innerHTML = eventRows(events);
}

function drawJobQueue() {
  const now = currentNumbers();
  const series = graphData?.series || {};
  const running = jobs.filter((job) => ["running", "completing"].includes(job.status));
  Charts.stats(document.querySelector("#jobStats"), [
    { key: "running", label: "실행 중", value: now.running, unit: "count", color: TONE.running, points: series.jobs_running || [], note: "지금" },
    { key: "pending", label: "대기 중", value: now.pending, unit: "count", color: TONE.pending, points: series.jobs_pending || [], note: "지금" },
    { key: "cpu", label: "쓰는 CPU", value: sumOf(running, "cpus"), unit: "count", color: TONE.cpu, points: series.cpu_alloc || [], note: "실행 중인 작업의 코어" },
    { key: "gpu", label: "쓰는 GPU", value: sumOf(running, "gpus"), unit: "count", color: TONE.gpu, points: series.gpu_alloc || [], note: "실행 중인 작업의 GPU" }
  ]);
  const kinds = [["running", "실행 중"], ["pending", "대기 중"], ["failed", "실패"], ["completed", "완료"]].map(([type, name]) => ({ name, value: jobs.filter((job) => jobStatusType(job.status) === type).length, color: TONE[type] }));
  Charts.donut(document.querySelector("#jobStateDonut"), kinds.filter((item, index) => index < 2 || item.value), "작업");
  const ranking = (name) => {
    const groups = new Map();
    jobs.forEach((job) => {
      const row = groups.get(job[name]) || { name: job[name] || "-", total: 0, running: 0 };
      row.total += 1;
      row.running += Number(["running", "completing"].includes(job.status));
      groups.set(job[name], row);
    });
    const rows = [...groups.values()].sort((a, b) => b.total - a.total).slice(0, 6);
    return rows.map((row) => ({ name: row.name, note: `실행 ${row.running} · 대기 ${row.total - row.running}`, text: `${row.total}개`, value: (row.total / rows[0].total) * 100, color: name === "user" ? TONE.memory : TONE.receive }));
  };
  Charts.bars(document.querySelector("#jobUserList"), ranking("user"), "작업이 없습니다.");
  Charts.bars(document.querySelector("#jobPartitionList"), ranking("partition"), "작업이 없습니다.");
}

function eventRows(events) {
  return events.map((event) => `
    <div class="event ${event.level}">
      <span></span>
      <div title="${escapeHtml(event.raw || event.detail)}">
        <strong>${escapeHtml(event.title)}</strong>
        <small>${escapeHtml(event.detail)}</small>
      </div>
    </div>
  `).join("");
}

const DASHBOARDS = { overview: drawOverview, resources: drawResources, graphs: drawGraphs, nodes: drawNodes, power: drawPower, jobs: drawJobQueue };

function drawDashboard() {
  DASHBOARDS[currentView]?.();
}

function openDashboard(view) {
  currentView = view;
  drawRangePicker();
  drawDashboard();
  loadGraphs();
}

document.querySelectorAll("[data-node-map] button").forEach((button) => {
  button.addEventListener("click", () => {
    nodeMapMode = button.dataset.mode;
    document.querySelectorAll("[data-node-map] button").forEach((item) => item.setAttribute("aria-pressed", String(item.dataset.mode === nodeMapMode)));
    drawDashboard();
  });
});

document.querySelectorAll("#sceneMode button").forEach((button) => {
  button.addEventListener("click", () => {
    sceneMode = button.dataset.scene;
    localStorage.setItem("sceneMode", sceneMode);
    drawScene(currentNumbers());
  });
});

document.querySelectorAll("#nodeFilter button").forEach((button) => {
  button.addEventListener("click", () => {
    nodeFilter = button.dataset.filter;
    drawDashboard();
  });
});

document.querySelectorAll("#nodeMetricPicker button").forEach((button) => {
  button.addEventListener("click", () => {
    nodeMetric = button.dataset.metric;
    drawDashboard();
    document.querySelector(".main").classList.add("loading-graphs");
    loadGraphs();
  });
});
