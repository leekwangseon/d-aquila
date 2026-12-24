// Graphs drawn without any library, because many clusters have no internet connection.
// Loaded before app.js. dashboards.js decides what is drawn where.

const Charts = (() => {
  const SVG = "http://www.w3.org/2000/svg";
  const INK = "#e8ecf4";
  const MUTED = "#8b97ad";
  const GRID = "rgba(148, 163, 196, 0.13)";
  const FONT = '11px Inter, "Segoe UI", "Noto Sans KR", sans-serif';
  const PLOT = { top: 10, right: 14, bottom: 22 };
  const timed = new Set();
  const byName = new Intl.Collator("en", { numeric: true });
  let hover = null;
  let onZoom = null; // nothing while the graphs run with the time: a piece of them would be gone in a moment

  function element(tag, className, text) {
    const item = document.createElement(tag);
    if (className) item.className = className;
    if (text !== undefined) item.textContent = text;
    return item;
  }

  // Many texts are the same as a second ago. Writing them again would make the browser lay out the page for nothing.
  function write(item, text) {
    if (item.textContent !== text) item.textContent = text;
  }

  function change(item, name, value) {
    if (item.getAttribute(name) !== String(value)) item.setAttribute(name, value);
  }

  function svg(tag, attributes = {}, parent = null) {
    const item = document.createElementNS(SVG, tag);
    Object.entries(attributes).forEach(([name, value]) => item.setAttribute(name, value));
    if (parent) parent.append(item);
    return item;
  }

  function fade(color, opacity) {
    const number = parseInt(color.slice(1), 16);
    return `rgba(${number >> 16}, ${(number >> 8) & 255}, ${number & 255}, ${opacity})`;
  }

  // --- movement ----------------------------------------------------------

  // Everything that moves by itself stops together: with the button on the overview, or from the
  // start where the system asks for less movement.
  const MOTION_KEY = "sceneStill";
  const less = window.matchMedia("(prefers-reduced-motion: reduce)");
  const tired = new Set(); // the 3D pictures that come too slowly
  const motion = {
    paused: localStorage.getItem(MOTION_KEY) === "true" || (less.matches && localStorage.getItem(MOTION_KEY) !== "false"),
    quiet: false,
    show() {
      document.body.classList.toggle("calm", motion.paused);
      wakeLights();
      window.dispatchEvent(new CustomEvent("motion-change"));
    },
    set(paused) {
      motion.paused = paused;
      localStorage.setItem(MOTION_KEY, String(paused));
      motion.show();
    },
    // Lets everything around the 3D pictures rest while one of them needs the time for itself.
    hush(picture, on) {
      if (on) tired.add(picture);
      else tired.delete(picture);
      motion.quiet = tired.size > 0;
      document.body.classList.toggle("quiet", motion.quiet);
      wakeLights();
    }
  };

  const lights = new Set();
  let looping = false;
  let painted = 0;
  let backdrop = null;
  let due = 0;

  const watched = new IntersectionObserver((entries) => {
    entries.forEach((entry) => { entry.target.light.near = entry.isIntersecting; });
    wakeLights();
  });

  const lightsMove = () => !motion.paused && !motion.quiet && !document.hidden;

  function wakeLights() {
    if (looping || !lightsMove()) return;
    looping = true;
    requestAnimationFrame(paintLights);
  }

  function paintLights(now) {
    const active = [...lights].filter((light) => light.near && light.lines.length);
    if (!lightsMove() || (!active.length && !backdrop)) {
      looping = false;
      lights.forEach((light) => light.clear());
      return;
    }
    requestAnimationFrame(paintLights);
    if (now - painted < 30) return;
    painted = now;
    active.forEach((light) => light.paint(now / 1000));
    // The sparks cover the whole page and move slowly: only a shooting star needs every picture.
    if (backdrop && now >= due) due = now + (backdrop(now / 1000) ? 0 : 60);
  }

  const lamps = new Map();

  // A soft round light, drawn once for every colour.
  function lamp(color) {
    if (!lamps.has(color)) {
      const picture = document.createElement("canvas");
      picture.width = 64;
      picture.height = 64;
      const context = picture.getContext("2d");
      const glow = context.createRadialGradient(32, 32, 0, 32, 32, 32);
      glow.addColorStop(0, "#ffffff");
      glow.addColorStop(0.12, "#ffffff");
      glow.addColorStop(0.28, fade(color, 0.85));
      glow.addColorStop(1, fade(color, 0));
      context.fillStyle = glow;
      context.fillRect(0, 0, 64, 64);
      lamps.set(color, picture);
    }
    return lamps.get(color);
  }

  // Light that runs along the lines of a graph, and a beat at the newest value.
  class Light {
    constructor(owner, before) {
      this.canvas = element("canvas", "chart-light");
      this.canvas.setAttribute("aria-hidden", "true");
      this.lines = [];
      this.near = false;
      this.phase = Math.random() * 7;
      owner.insertBefore(this.canvas, before);
      owner.light = this;
      watched.observe(owner);
      lights.add(this);
    }

    // lines: [{color, points: [[x, y], ...], live}]
    set(width, height, lines) {
      if (width !== this.width || height !== this.height) {
        this.context = fit(this.canvas, width, height);
        Object.assign(this, { width, height });
      } else this.clear();
      this.lines = lines.filter((line) => line.points.length > 1);
      wakeLights();
    }

    clear() {
      this.context?.clearRect(0, 0, this.width, this.height);
    }

    paint(time) {
      const { context } = this;
      const size = Math.min(26, this.height * 0.36);
      this.clear();
      context.globalCompositeOperation = "lighter";
      this.lines.forEach(({ color, points, live }, index) => {
        const first = points[0][0];
        const last = points[points.length - 1][0];
        const long = Math.min(150, (last - first) * 0.3);
        const part = ((time + this.phase + index * 1.9) / 6.5) % 1;
        const head = first + part * (last - first + long);
        const from = head - long;
        const path = new Path2D();
        let tip = null;
        points.forEach(([x, y], place) => {
          if (x < from || x > head) return;
          if (tip) path.lineTo(x, y);
          else path.moveTo(x, y);
          tip = points[place];
        });
        if (tip) {
          const glow = context.createLinearGradient(from, 0, head, 0);
          glow.addColorStop(0, fade(color, 0));
          glow.addColorStop(0.7, fade(color, 0.8));
          glow.addColorStop(1, "rgba(255, 255, 255, 0.95)");
          context.strokeStyle = glow;
          context.lineWidth = 3;
          context.lineJoin = "round";
          context.stroke(path);
          if (head <= last) context.drawImage(lamp(color), tip[0] - size / 2, tip[1] - size / 2, size, size);
        }
        if (!live) return;
        const [x, y] = points[points.length - 1];
        [0, 0.5].forEach((later) => {
          const beat = (time / 2.2 + later + index * 0.17) % 1;
          context.strokeStyle = fade(color, (1 - beat) ** 2 * 0.9);
          context.lineWidth = 1.5;
          context.beginPath();
          context.arc(x, y, 3 + beat * 13, 0, Math.PI * 2);
          context.stroke();
        });
        context.drawImage(lamp(color), x - 10, y - 10, 20, 20);
      });
      context.globalCompositeOperation = "source-over";
    }

    remove() {
      lights.delete(this);
    }
  }

  // Slow sparks and now and then a shooting star behind all panels.
  function spread() {
    if (backdrop) return;
    const canvas = element("canvas", "backdrop");
    canvas.setAttribute("aria-hidden", "true");
    document.body.prepend(canvas);
    const colors = ["#2dd4bf", "#5a8bff", "#a277ff", "#ff9a5c"];
    const context = canvas.getContext("2d");
    const sparks = Array.from({ length: 90 }, (_, index) => ({ x: Math.random(), y: Math.random(), size: 2 + Math.random() ** 3 * 16, speed: 0.004 + Math.random() * 0.012, phase: Math.random() * 6.3, color: colors[index % colors.length] }));
    let star = null;
    backdrop = (time) => {
      const { innerWidth: width, innerHeight: height } = window;
      if (canvas.width !== width || canvas.height !== height) Object.assign(canvas, { width, height });
      context.clearRect(0, 0, width, height);
      context.globalCompositeOperation = "lighter";
      sparks.forEach((spark) => {
        const y = (((spark.y - time * spark.speed) % 1) + 1) % 1;
        const x = spark.x + Math.sin(time * 0.15 + spark.phase) * 0.012;
        context.globalAlpha = (0.16 + 0.3 * Math.abs(Math.sin(time * 0.7 + spark.phase))) * Math.sin(y * Math.PI);
        context.drawImage(lamp(spark.color), x * width - spark.size / 2, y * height - spark.size / 2, spark.size, spark.size);
      });
      if (!star && Math.random() < 0.008) star = { x: Math.random() * width * 0.8, y: Math.random() * height * 0.4, begin: time };
      if (star) {
        const part = (time - star.begin) / 1.1;
        const [x, y] = [star.x + part * 460, star.y + part * 190];
        const tail = context.createLinearGradient(x, y, x - 150, y - 62);
        tail.addColorStop(0, `rgba(214, 240, 255, ${Math.max(0, 0.7 - part * 0.7).toFixed(3)})`);
        tail.addColorStop(1, "rgba(214, 240, 255, 0)");
        context.globalAlpha = 1;
        context.strokeStyle = tail;
        context.lineWidth = 2;
        context.beginPath();
        context.moveTo(x, y);
        context.lineTo(x - 150, y - 62);
        context.stroke();
        if (part >= 1) star = null;
      }
      context.globalAlpha = 1;
      context.globalCompositeOperation = "source-over";
      return !!star;
    };
    wakeLights();
  }

  document.addEventListener("visibilitychange", wakeLights);

  // The edge of the panel under the pointer lights up next to the pointer.
  let lit = null;
  document.addEventListener("pointermove", (event) => {
    const panel = event.target.closest?.(".panel, .stat") || null;
    if (panel !== lit) lit?.classList.remove("lit");
    lit = panel;
    if (!panel || event.pointerType === "touch") return;
    const box = panel.getBoundingClientRect();
    panel.style.setProperty("--mx", `${Math.round(event.clientX - box.left)}px`);
    panel.style.setProperty("--my", `${Math.round(event.clientY - box.top)}px`);
    panel.classList.add("lit");
  }, { passive: true });

  // --- numbers and times -------------------------------------------------

  const NUMBERS = [0, 1, 2].map((digits) => new Intl.NumberFormat(LOCALE, { maximumFractionDigits: digits }));
  const SCALED = { "B/s": ["B/s", "KB/s", "MB/s", "GB/s", "TB/s"], B: ["B", "KB", "MB", "GB", "TB", "PB"], W: ["W", "kW", "MW"] };

  function scaleOf(value, unit) {
    const names = SCALED[unit];
    if (!names) return [1, unit || ""];
    const base = unit === "W" ? 1000 : 1024;
    let size = 1;
    let index = 0;
    // 9,500 W reads better than 9.5 kW next to other wattages, bytes do not.
    while (Math.abs(value) / size >= base * (unit === "W" ? 10 : 1) && index < names.length - 1) {
      size *= base;
      index += 1;
    }
    return [size, names[index]];
  }

  function format(value, unit = "") {
    if (value === null || value === undefined || !Number.isFinite(value)) return "–";
    const [size, name] = scaleOf(value, unit);
    const number = Math.abs(value / size);
    const digits = unit === "count" || Number.isInteger(number) ? 0 : number >= 100 ? 0 : number >= 10 ? 1 : unit === "load" || (unit === "%" && number < 1) ? 2 : 1;
    const text = NUMBERS[digits].format(number);
    const label = unit === "count" || unit === "load" ? "" : name;
    return `${text}${label && !label.startsWith("%") && !label.startsWith("°") ? " " : ""}${label}`;
  }

  // Where there is little room: "87%", and "0.04%" for a server that rests.
  const share = (value) => format(value >= 10 ? Math.round(value) : value, "%");

  // A server that rests uses less than one percent. On a scale up to 100% its line would lie on the floor and look as if
  // nothing moved, so the scale ends right above what there is.
  const TOPS = [0.2, 0.5, 1, 2, 5, 10, 25, 50, 100];

  function topFor(values, least = 0) {
    const most = values.reduce((found, value) => Math.max(found, value ?? 0), 0);
    return most > 0 ? TOPS.find((top) => top >= least && top >= most * 1.15) ?? 100 : 100;
  }

  function niceStep(span, parts) {
    const rough = span / parts;
    const power = 10 ** Math.floor(Math.log10(rough));
    return ([1, 2, 2.5, 5, 10].find((step) => step * power >= rough) || 10) * power;
  }

  function clock(seconds, span) {
    const when = new Date(seconds * 1000);
    const two = (value) => String(value).padStart(2, "0");
    const day = `${when.getMonth() + 1}/${when.getDate()}`;
    const time = `${two(when.getHours())}:${two(when.getMinutes())}`;
    if (span === "seconds") return `${time}:${two(when.getSeconds())}`;
    if (span === "full") return `${day} ${time}:${two(when.getSeconds())}`;
    if (span > 3 * 86400) return day;
    return span > 86400 ? `${day} ${time}` : time;
  }

  function timeTicks(start, end, width) {
    const steps = [10, 15, 20, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 10800, 21600, 43200, 86400, 172800, 432000, 864000, 1728000];
    const span = end - start;
    const room = (step) => (step < 60 ? 72 : span > 86400 && span <= 3 * 86400 ? 90 : 62);
    const step = steps.find((value) => (span / value) * room(value) <= width) || 1728000;
    const shift = new Date(start * 1000).getTimezoneOffset() * 60;
    const ticks = [];
    for (let tick = Math.ceil((start - shift) / step) * step + shift; tick <= end; tick += step) ticks.push(tick);
    return [ticks, step < 60 ? "seconds" : span];
  }

  // --- canvas ------------------------------------------------------------

  function fit(canvas, width, height) {
    const ratio = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = Math.round(width * ratio);
    canvas.height = Math.round(height * ratio);
    canvas.style.width = `${width}px`;
    canvas.style.height = `${height}px`;
    const context = canvas.getContext("2d");
    context.setTransform(ratio, 0, 0, ratio, 0, 0);
    context.clearRect(0, 0, width, height);
    context.font = FONT;
    return context;
  }

  // Calls draw(part) with a part that grows from 0 to 1.
  function animate(owner, milliseconds, draw) {
    cancelAnimationFrame(owner.frame);
    if (motion.paused || document.hidden) return draw(1);
    const begin = performance.now();
    const step = (now) => {
      const part = Math.min((now - begin) / milliseconds, 1);
      draw(1 - (1 - part) ** 3);
      if (part < 1) owner.frame = requestAnimationFrame(step);
    };
    owner.frame = requestAnimationFrame(step);
    return undefined;
  }

  const resized = new ResizeObserver((entries) => entries.forEach((entry) => entry.target.chart?.resize()));

  // --- tooltip -----------------------------------------------------------

  let tip = null;

  // rows: [{ name, value, color }], or what makes them when somebody looks
  function showTip(x, y, title, rows) {
    if (!tip) {
      tip = element("div", "chart-tip");
      tip.setAttribute("aria-hidden", "true");
      document.body.append(tip);
    }
    tip.replaceChildren(element("div", "chart-tip-title", title));
    (typeof rows === "function" ? rows() : rows).forEach((row) => {
      const line = element("div", "chart-tip-row");
      const key = element("i");
      key.style.background = row.color || "transparent";
      line.append(key, element("span", "", row.name), element("b", "", row.value));
      tip.append(line);
    });
    tip.classList.add("shown");
    const box = tip.getBoundingClientRect();
    const left = x + 18 + box.width > window.innerWidth ? x - box.width - 18 : x + 18;
    const top = Math.min(Math.max(y - box.height / 2, 8), window.innerHeight - box.height - 8);
    tip.style.transform = `translate(${Math.round(Math.max(left, 8))}px, ${Math.round(top)}px)`;
  }

  function hideTip() {
    tip?.classList.remove("shown");
  }

  // Charts below each other show the same moment.
  function setHover(time, owner = null) {
    hover = time;
    timed.forEach((chart) => chart.isConnected() && chart.drawHover(chart === owner));
  }

  // Shared by the charts that have time from left to right.
  class TimedChart {
    constructor(host, options) {
      this.host = host;
      this.options = options;
      this.data = null;
      host.classList.add("chart");
      host.chart = this;
      this.stage = element("div", "chart-stage");
      this.base = element("canvas");
      this.top = element("canvas", "chart-top");
      this.top.tabIndex = 0;
      this.top.setAttribute("role", "img");
      this.top.setAttribute("aria-label", options.label || t("그래프"));
      this.note = element("p", "chart-note");
      this.stage.append(this.base, this.top, this.note);
      host.append(this.stage);
      if (options.series) this.light = new Light(this.stage, this.top);
      resized.observe(this.stage);
      this.stage.chart = this;
      timed.add(this);
      this.listen();
    }

    isConnected() {
      return this.host.offsetParent !== null;
    }

    // The pointer stands still while the time goes on below it: it shows what is there now.
    keepHover() {
      if (this.pointer && this.isConnected()) setHover(this.timeAt(this.pointer.x), this);
    }

    timeAt(x) {
      const { start, end } = this.data;
      const part = (x - this.left) / Math.max(this.width - this.left - PLOT.right, 1);
      const time = start + Math.min(Math.max(part, 0), 1) * (end - start);
      return start + Math.round((time - start) / this.data.step) * this.data.step;
    }

    xOf(time) {
      const { start, end } = this.data;
      return this.left + ((time - start) / Math.max(end - start, 1)) * (this.width - this.left - PLOT.right);
    }

    listen() {
      const place = (event) => {
        const box = this.top.getBoundingClientRect();
        return { x: event.clientX - box.left, y: event.clientY - box.top };
      };
      this.top.addEventListener("pointermove", (event) => {
        if (!this.data) return;
        this.pointer = { ...place(event), clientX: event.clientX, clientY: event.clientY };
        setHover(this.timeAt(this.pointer.x), this);
      });
      this.top.addEventListener("pointerdown", (event) => {
        if (!this.data || !onZoom || event.button || event.pointerType === "touch") return;
        this.drag = place(event).x;
        this.top.setPointerCapture(event.pointerId);
      });
      this.top.addEventListener("pointerup", (event) => {
        const from = this.drag;
        this.drag = null;
        if (from === null || from === undefined) return;
        const to = place(event).x;
        if (Math.abs(to - from) > 10 && onZoom) {
          const [begin, end] = [this.timeAt(Math.min(from, to)), this.timeAt(Math.max(from, to))];
          this.pointer = null;
          hideTip();
          setHover(null);
          onZoom(begin, end);
        } else setHover(hover, this);
      });
      this.top.addEventListener("dblclick", () => onZoom?.(null, null));
      this.top.addEventListener("pointerleave", () => {
        this.pointer = null;
        hideTip();
        setHover(null);
      });
      this.top.addEventListener("keydown", (event) => {
        const move = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
        if (!move || !this.data) return;
        event.preventDefault();
        const { start, end, step } = this.data;
        const next = Math.min(Math.max((hover ?? (move > 0 ? start - step : end + step)) + move * step, start), end);
        const box = this.top.getBoundingClientRect();
        this.pointer = { x: this.xOf(next), y: this.height / 2, clientX: box.left + this.xOf(next), clientY: box.top + this.height / 2 };
        setHover(next, this);
      });
      this.top.addEventListener("blur", () => {
        this.pointer = null;
        hideTip();
        setHover(null);
      });
    }

    resize() {
      const width = this.stage.clientWidth;
      if (!width || !this.data || (width === this.width && this.stage.clientHeight === this.height)) return;
      this.draw(1);
    }

    drawTimes(context) {
      const { start, end } = this.data;
      context.textAlign = "center";
      context.textBaseline = "top";
      const [ticks, span] = timeTicks(start, end, this.width - this.left - PLOT.right);
      ticks.forEach((tick) => {
        const x = Math.round(this.xOf(tick)) + 0.5;
        if (this.gridTimes) {
          context.strokeStyle = GRID;
          context.beginPath();
          context.moveTo(x, PLOT.top);
          context.lineTo(x, this.height - PLOT.bottom);
          context.stroke();
        }
        context.fillStyle = MUTED;
        const text = clock(tick, span);
        const half = context.measureText(text).width / 2;
        context.fillText(text, Math.min(Math.max(x, half), this.width - half), this.height - PLOT.bottom + 7);
      });
    }

    drawDrag(context) {
      if (this.drag === null || this.drag === undefined || !this.pointer) return;
      const [from, to] = [this.drag, this.pointer.x].sort((a, b) => a - b);
      context.fillStyle = "rgba(94, 234, 212, 0.14)";
      context.fillRect(from, PLOT.top, to - from, this.height - PLOT.top - PLOT.bottom);
      context.strokeStyle = "rgba(94, 234, 212, 0.7)";
      context.strokeRect(from + 0.5, PLOT.top + 0.5, to - from, this.height - PLOT.top - PLOT.bottom);
    }
  }

  // Lines over time. options: series [{key, name, color, below}], unit, stacked, min, max, limits [{value, name, color}]
  class LineChart extends TimedChart {
    constructor(host, options) {
      super(host, options);
      this.gridTimes = true;
      this.alone = null;
      this.legend = element("div", "chart-legend");
      this.head = element("div", "chart-legend-row chart-legend-head");
      this.head.append(element("span"), element("b", "", t("최근")), element("b", "", t("평균")), element("b", "", t("최대")));
      this.keys = new Map();
      if (options.legend !== false) host.append(this.legend);
    }

    set(data, series = this.options.series, changes = {}) {
      Object.assign(this.options, changes);
      const first = !this.data || this.empty;
      const known = series.filter((item) => data.series[item.key]?.some((value) => value !== null));
      this.data = { start: data.start, step: data.step, count: data.count, end: data.start + (data.count - 1) * data.step };
      this.lines = known.map((item) => ({ ...item, values: data.series[item.key] }));
      this.empty = !known.length;
      if (!known.some((item) => item.key === this.alone)) this.alone = null;
      this.note.textContent = this.empty ? this.options.empty || t("이 구간에는 기록이 없습니다.") : "";
      this.drawLegend();
      if (first && !this.empty && this.isConnected()) animate(this, 700, (part) => this.draw(part));
      else {
        cancelAnimationFrame(this.frame);
        this.draw(1);
      }
      this.keepHover();
    }

    shown() {
      return this.alone ? this.lines.filter((line) => line.key === this.alone) : this.lines;
    }

    // The value that is drawn, with the lines under it added when they are stacked.
    layers() {
      const lines = this.shown();
      if (!this.options.stacked) {
        return lines.map((line) => ({ line, upper: line.below ? line.values.map((value) => (value === null ? null : -value)) : line.values, lower: null }));
      }
      let floor = new Array(this.data.count).fill(0);
      return lines.map((line) => {
        const lower = floor;
        const upper = line.values.map((value, index) => (value === null ? null : value + lower[index]));
        floor = upper.map((value, index) => value ?? lower[index]);
        return { line, upper, lower };
      });
    }

    // Where the scale ends, or nothing when the values decide.
    ceiling() {
      const { unit, max } = this.options;
      return unit === "%" && max === 100 && !this.empty ? topFor(this.layers().flatMap((layer) => layer.upper)) : max;
    }

    draw(part) {
      const width = this.stage.clientWidth;
      const height = this.stage.clientHeight;
      if (!width || !height) return;
      this.width = width;
      this.height = height;
      const context = fit(this.base, width, height);
      fit(this.top, width, height);
      const { unit = "", limits = [] } = this.options;
      const layers = this.empty ? [] : this.layers();
      const values = layers.flatMap((layer) => layer.upper).filter((value) => value !== null);
      let high = this.ceiling() ?? Math.max(...values, 0);
      let low = this.options.min ?? Math.min(...values, 0);
      if (this.options.max === undefined) {
        limits.forEach((limit) => {
          if (limit.value < high * 1.6) high = Math.max(high, limit.value * 1.02);
        });
      }
      if (high - low <= 0) high = low + (unit === "count" ? 4 : 1);
      const [size] = scaleOf(Math.max(Math.abs(high), Math.abs(low)), unit);
      let step = niceStep((high - low) / size, height < 170 ? 3 : 4) * size;
      if (unit === "count") step = Math.max(1, Math.round(step));
      if (this.options.max === undefined) high = Math.ceil((high * 1.02) / step) * step;
      if (this.options.min === undefined) low = Math.floor((low * 1.02) / step) * step;
      const ticks = [];
      for (let tick = Math.ceil(low / step) * step; tick <= high + step / 1000; tick += step) ticks.push(Math.abs(tick) < step / 1000 ? 0 : tick);
      const labels = ticks.map((tick) => format(Math.abs(tick), unit));
      this.left = Math.ceil(Math.max(...labels.map((label) => context.measureText(label).width), 18)) + 12;
      const bottom = height - PLOT.bottom;
      const yOf = (value) => bottom - ((value - low) / (high - low)) * (bottom - PLOT.top);
      this.yOf = yOf;

      context.lineWidth = 1;
      context.textAlign = "right";
      context.textBaseline = "middle";
      ticks.forEach((tick, index) => {
        const y = Math.round(yOf(tick)) + 0.5;
        context.strokeStyle = tick === 0 && low < 0 ? "rgba(148, 163, 196, 0.4)" : GRID;
        context.beginPath();
        context.moveTo(this.left, y);
        context.lineTo(width - PLOT.right, y);
        context.stroke();
        context.fillStyle = MUTED;
        context.fillText(labels[index], this.left - 8, y);
      });
      this.drawTimes(context);

      context.save();
      context.beginPath();
      context.rect(this.left - 1, 0, (width - PLOT.right - this.left + 8) * part, bottom + 3);
      context.clip();
      layers.slice().reverse().forEach((layer) => this.drawLayer(context, layer, yOf, layers.length));
      context.restore();

      limits.filter((limit) => limit.value <= high && limit.value >= low).forEach((limit) => {
        const y = Math.round(yOf(limit.value)) + 0.5;
        context.save();
        context.strokeStyle = limit.color || MUTED;
        context.lineWidth = 1.5;
        context.setLineDash([6, 4]);
        context.beginPath();
        context.moveTo(this.left, y);
        context.lineTo(width - PLOT.right, y);
        context.stroke();
        context.restore();
        const text = `${limit.name} ${format(limit.value, unit)}`;
        const wide = context.measureText(text).width + 12;
        context.fillStyle = "rgba(10, 14, 24, 0.88)";
        context.fillRect(this.left + 6, y - 9, wide, 18);
        context.fillStyle = INK;
        context.textAlign = "left";
        context.textBaseline = "middle";
        context.fillText(text, this.left + 12, y);
      });
      if (hover !== null) this.drawHover(false);
      this.light?.set(width, height, part < 1 || layers.length > 6 ? [] : layers.map((layer) => this.track(layer, yOf)));
    }

    // The newest unbroken piece of a line, for the light that runs along it.
    track({ line, upper }, yOf) {
      const { start, step, end } = this.data;
      const points = [];
      let index = upper.length - 1;
      while (index >= 0 && (upper[index] === null || upper[index] === undefined)) index -= 1;
      const newest = start + index * step;
      for (; index >= 0 && upper[index] !== null && upper[index] !== undefined; index -= 1) points.unshift([this.xOf(start + index * step), yOf(upper[index])]);
      return { color: line.color, points, live: end - newest <= step * 2 && Date.now() / 1000 - end < step * 3 + 60 };
    }

    drawLayer(context, { line, upper, lower }, yOf, total) {
      const { start, step, count } = this.data;
      const stacked = !!lower;
      const zero = yOf(Math.max(0, this.options.min ?? 0));
      const parts = [];
      let current = [];
      for (let index = 0; index < count; index += 1) {
        if (upper[index] === null || upper[index] === undefined) {
          if (current.length) parts.push(current);
          current = [];
        } else current.push(index);
      }
      if (current.length) parts.push(current);
      const xAt = (index) => this.xOf(start + index * step);
      parts.forEach((indexes) => {
        const path = new Path2D();
        indexes.forEach((index, place) => (place ? path.lineTo(xAt(index), yOf(upper[index])) : path.moveTo(xAt(index), yOf(upper[index]))));
        if (indexes.length > 1 && total <= 6) {
          const area = new Path2D(path);
          if (stacked) indexes.slice().reverse().forEach((index) => area.lineTo(xAt(index), yOf(lower[index])));
          else {
            area.lineTo(xAt(indexes[indexes.length - 1]), zero);
            area.lineTo(xAt(indexes[0]), zero);
          }
          area.closePath();
          const edge = line.below ? this.height - PLOT.bottom : PLOT.top;
          const glow = context.createLinearGradient(0, edge, 0, zero);
          const strength = stacked ? 0.6 : total === 1 ? 0.42 : 0.22;
          glow.addColorStop(0, fade(line.color, strength));
          glow.addColorStop(1, fade(line.color, stacked ? 0.28 : 0.01));
          context.fillStyle = glow;
          context.fill(area);
        }
        context.save();
        context.strokeStyle = line.color;
        context.fillStyle = line.color;
        context.lineWidth = total > 6 ? 1.5 : 2;
        context.lineJoin = "round";
        context.lineCap = "round";
        if (total <= 6 && !stacked) {
          context.shadowColor = fade(line.color, 0.75);
          context.shadowBlur = 9;
        }
        if (indexes.length > 1) context.stroke(path);
        else {
          context.beginPath();
          context.arc(xAt(indexes[0]), yOf(upper[indexes[0]]), 2.5, 0, Math.PI * 2);
          context.fill();
        }
        context.restore();
      });
    }

    drawHover(owner) {
      if (!this.data || !this.width) return;
      const context = fit(this.top, this.width, this.height);
      if (owner) this.drawDrag(context);
      const { start, end, step } = this.data;
      if (hover === null || this.empty || hover < start - step || hover > end + step) return;
      const index = Math.min(Math.max(Math.round((hover - start) / step), 0), this.data.count - 1);
      const x = Math.round(this.xOf(start + index * step)) + 0.5;
      context.strokeStyle = "rgba(226, 232, 245, 0.5)";
      context.beginPath();
      context.moveTo(x, PLOT.top);
      context.lineTo(x, this.height - PLOT.bottom);
      context.stroke();
      const layers = this.layers();
      if (layers.length <= 12) {
        layers.forEach(({ line, upper }) => {
          if (upper[index] === null || upper[index] === undefined) return;
          context.fillStyle = "#0c1019";
          context.beginPath();
          context.arc(x, this.yOf(upper[index]), 6, 0, Math.PI * 2);
          context.fill();
          context.fillStyle = line.color;
          context.beginPath();
          context.arc(x, this.yOf(upper[index]), 4, 0, Math.PI * 2);
          context.fill();
        });
      }
      if (!owner || !this.pointer) return;
      const rows = this.shown().map((line) => ({ name: line.name, color: line.color, number: line.values[index], value: format(line.values[index], line.unit || this.options.unit) }));
      if (this.options.sorted) rows.sort((a, b) => (b.number ?? -1) - (a.number ?? -1));
      showTip(this.pointer.clientX, this.pointer.clientY, clock(start + index * step, "full"), rows.slice(0, 14));
    }

    legendRow(key) {
      const row = element("button", "chart-legend-row");
      row.type = "button";
      row.title = t("누르면 이 항목만 봅니다");
      row.append(element("span"), element("b"), element("b"), element("b"));
      row.firstChild.append(element("i"), document.createTextNode(""));
      row.addEventListener("click", () => {
        this.alone = this.alone === key ? null : key;
        this.drawLegend();
        this.draw(1);
      });
      this.keys.set(key, row);
      return row;
    }

    // The rows stay while the numbers in them change. A new row every second would take away the one that is being clicked.
    drawLegend() {
      const { unit, max } = this.options;
      const top = this.ceiling();
      const scale = this.head.firstChild;
      write(scale, top < max ? t`눈금 0–${format(top, unit)}` : "");
      scale.title = scale.textContent && t("값이 작아서 잘 보이도록 눈금을 줄였습니다.");
      const rows = this.lines.map((line) => {
        const values = line.values.filter((value) => value !== null);
        const row = this.keys.get(line.key) || this.legendRow(line.key);
        change(row, "aria-pressed", this.alone === line.key);
        row.classList.toggle("dim", !!this.alone && this.alone !== line.key);
        const [name, latest, mean, most] = row.children;
        name.firstChild.style.background = line.color;
        name.firstChild.style.boxShadow = `0 0 8px ${fade(line.color, 0.8)}`;
        if (name.lastChild.data !== line.name) name.lastChild.data = line.name;
        const average = values.reduce((sum, value) => sum + value, 0) / values.length;
        write(latest, format(line.values[line.values.length - 1] ?? line.values[line.values.length - 2], unit));
        write(mean, unit === "count" ? NUMBERS[1].format(average) : format(average, unit));
        write(most, format(Math.max(...values), unit));
        return row;
      });
      const wanted = rows.length ? [this.head, ...rows] : [];
      const { children } = this.legend;
      if (children.length !== wanted.length || wanted.some((row, index) => children[index] !== row)) this.legend.replaceChildren(...wanted);
    }
  }

  // One row for every node, one column for every moment. The lowest color still differs from a moment without a value,
  // or a cluster at rest would look like one that nobody measures.
  const RAMPS = {
    cool: ["#182c41", "#164a62", "#117484", "#14a098", "#5ee6c5", "#e9fff6"],
    heat: ["#2a1d42", "#552463", "#962c65", "#d9474e", "#f98d3c", "#fdeaa0"],
    power: ["#1b2747", "#2a3c7c", "#4059bd", "#5c86ee", "#93c0fb", "#eaf4ff"]
  };

  function ramp(name, part) {
    const colors = RAMPS[name];
    const place = Math.min(Math.max(part, 0), 1) * (colors.length - 1);
    const index = Math.min(Math.floor(place), colors.length - 2);
    const mix = place - index;
    const [from, to] = [colors[index], colors[index + 1]].map((color) => parseInt(color.slice(1), 16));
    const channel = (shift) => Math.round(((from >> shift) & 255) * (1 - mix) + ((to >> shift) & 255) * mix);
    return `rgb(${channel(16)}, ${channel(8)}, ${channel(0)})`;
  }

  class HeatMap extends TimedChart {
    constructor(host, options) {
      super(host, options);
      this.scale = element("div", "chart-scale");
      host.append(this.scale);
    }

    set(data, changes = {}) {
      Object.assign(this.options, changes);
      this.rows = Object.entries(data.nodes || {}).sort(([a], [b]) => byName.compare(a, b));
      this.data = { start: data.start, step: data.step, count: data.count, end: data.start + (data.count - 1) * data.step };
      this.note.textContent = this.rows.length ? "" : this.options.empty || "";
      const all = this.rows.flatMap(([, values]) => values);
      const { unit, min = 0, max } = this.options;
      this.low = min;
      this.high = unit === "%" && max === 100 ? topFor(all, 10) : max ?? all.reduce((most, value) => Math.max(most, value ?? 0), 1);
      const size = this.rows.length > 60 ? 10 : this.rows.length > 30 ? 14 : 18;
      this.stage.style.height = this.rows.length ? `${this.rows.length * size + PLOT.top + PLOT.bottom}px` : "";
      this.draw();
      const colors = RAMPS[this.options.ramp || "cool"];
      const bar = element("i");
      bar.style.background = `linear-gradient(90deg, ${colors.join(", ")})`;
      this.scale.replaceChildren(...(this.rows.length ? [element("span", "", format(this.low, unit)), bar, element("span", "", format(this.high, unit))] : []));
      this.keepHover();
    }

    draw() {
      const width = this.stage.clientWidth;
      const height = this.stage.clientHeight;
      if (!width || !height) return;
      this.width = width;
      this.height = height;
      const context = fit(this.base, width, height);
      fit(this.top, width, height);
      this.left = Math.ceil(Math.max(...this.rows.map(([name]) => context.measureText(name).width), 18)) + 12;
      const cell = (height - PLOT.top - PLOT.bottom) / Math.max(this.rows.length, 1);
      const wide = (width - this.left - PLOT.right) / this.data.count;
      const every = Math.ceil(12 / cell);
      const gap = cell > 12 ? 2 : 1;
      this.rows.forEach(([name, values], row) => {
        const y = PLOT.top + row * cell;
        if (row % every === 0) {
          context.fillStyle = MUTED;
          context.textAlign = "right";
          context.textBaseline = "middle";
          context.fillText(name, this.left - 8, y + cell / 2);
        }
        values.forEach((value, column) => {
          context.fillStyle = value === null ? "rgba(148, 163, 196, 0.05)" : ramp(this.options.ramp || "cool", (value - this.low) / (this.high - this.low));
          context.fillRect(this.left + column * wide, y, wide + 0.6, cell - gap);
        });
      });
      this.drawTimes(context);
    }

    xOf(time) {
      const { start, step, count } = this.data;
      return this.left + ((time - start) / step + 0.5) * ((this.width - this.left - PLOT.right) / count);
    }

    drawHover(owner) {
      if (!this.data || !this.width || !this.rows.length) return;
      const context = fit(this.top, this.width, this.height);
      if (owner) this.drawDrag(context);
      const { start, end, step, count } = this.data;
      if (hover === null || hover < start - step || hover > end + step) return;
      const column = Math.min(Math.max(Math.round((hover - start) / step), 0), count - 1);
      const x = Math.round(this.xOf(start + column * step)) + 0.5;
      context.strokeStyle = "rgba(226, 232, 245, 0.55)";
      context.beginPath();
      context.moveTo(x, PLOT.top);
      context.lineTo(x, this.height - PLOT.bottom);
      context.stroke();
      if (!owner || !this.pointer) return;
      const cell = (this.height - PLOT.top - PLOT.bottom) / this.rows.length;
      const row = Math.min(Math.max(Math.floor((this.pointer.y - PLOT.top) / cell), 0), this.rows.length - 1);
      const wide = (this.width - this.left - PLOT.right) / count;
      context.strokeStyle = "#ffffff";
      context.lineWidth = 1.5;
      context.strokeRect(this.left + column * wide - 1, PLOT.top + row * cell - 1, Math.max(wide, 4) + 2, cell);
      const [name, values] = this.rows[row];
      showTip(this.pointer.clientX, this.pointer.clientY, name, [
        { name: clock(start + column * step, "full"), value: format(values[column], this.options.unit), color: values[column] === null ? "" : ramp(this.options.ramp || "cool", (values[column] - this.low) / (this.high - this.low)) }
      ]);
    }
  }

  // --- small pictures ----------------------------------------------------

  // The faint line behind a big number.
  function sparkline(canvas, values, color, width = canvas.parentElement.clientWidth, height = canvas.parentElement.clientHeight * 0.36) {
    if (!width || !height) return;
    const context = fit(canvas, width, height);
    const light = canvas.parentElement.light;
    const known = values.filter((value) => value !== null);
    if (known.length < 2) {
      light?.set(width, height, []);
      return;
    }
    const points = [];
    const low = Math.min(...known);
    const span = Math.max(...known) - low || 1;
    const path = new Path2D();
    let first = null;
    let last = null;
    values.forEach((value, index) => {
      if (value === null) return;
      const x = (index / (values.length - 1)) * width;
      const y = height - 5 - ((value - low) / span) * (height - 14);
      if (first === null) path.moveTo(x, y);
      else path.lineTo(x, y);
      first ??= x;
      last = x;
      points.push([x, y]);
    });
    const area = new Path2D(path);
    area.lineTo(last, height);
    area.lineTo(first, height);
    area.closePath();
    const glow = context.createLinearGradient(0, 0, 0, height);
    glow.addColorStop(0, fade(color, 0.5));
    glow.addColorStop(1, fade(color, 0.02));
    context.fillStyle = glow;
    context.fill(area);
    context.strokeStyle = color;
    context.lineWidth = 2;
    context.lineJoin = "round";
    context.shadowColor = color;
    context.shadowBlur = 8;
    context.stroke(path);
    light?.set(width, height, [{ color, points }]);
  }

  // Boxes with one big number each. They are kept, so numbers can count up instead of jumping. Those that change by the
  // second only glide on: counting and flashing all the time would be too much of it.
  // Several answers below one number, each with a light of its own: [{ name, text, color, title }].
  function noteLines(note, lines) {
    if (note.firstChild?.nodeType === Node.TEXT_NODE) note.textContent = "";
    while (note.children.length > lines.length) note.lastChild.remove();
    lines.forEach((line, index) => {
      let row = note.children[index];
      if (!row) {
        row = element("span", "stat-line");
        row.append(element("i"), element("b"), element("em"));
        note.append(row);
      }
      row.style.setProperty("--light", line.color);
      write(row.children[1], line.name);
      write(row.children[2], line.text);
      change(row, "title", line.title || line.text);
    });
  }

  function stats(host, items, gliding = false) {
    host.classList.add("stat-row");
    const kept = new Map([...host.children].map((box) => [box.dataset.key, box]));
    const boxes = items.map((item) => {
      let box = kept.get(item.key);
      if (!box) {
        box = element("article", "stat");
        box.dataset.key = item.key;
        box.append(element("span", "stat-label"), element("strong", "stat-value"), element("small", "stat-note"), element("canvas"));
        const line = box.lastChild;
        line.setAttribute("aria-hidden", "true");
        new Light(box, null);
        box.append(element("span", "edge"));
        box.chart = { resize: () => sparkline(line, box.points || [], box.color) };
        resized.observe(box);
      }
      kept.delete(item.key);
      const [label, value, note] = box.children;
      box.style.setProperty("--tone", item.color);
      write(label, item.label);
      if (item.lines) noteLines(note, item.lines);
      else write(note, item.note || "");
      const number = typeof item.value === "number" && Number.isFinite(item.value) ? item.value : null;
      box.classList.toggle("text", number === null && !!item.text);
      const whole = Number.isInteger(number);
      const show = (now) => {
        box.seen = now;
        write(value, `${format(whole ? Math.round(now) : now, item.unit)}${item.of ? ` / ${item.of}` : ""}`);
      };
      const from = box.seen ?? 0;
      if (number === null || from === number) cancelAnimationFrame(box.frame);
      if (number === null) {
        box.seen = null;
        write(value, item.text || "–");
      } else if (from === number) show(number);
      else {
        if (!gliding && box.seen !== undefined && box.seen !== null) {
          value.classList.remove("changed");
          requestAnimationFrame(() => value.classList.add("changed"));
        }
        if (gliding && motion.quiet) show(number);
        else animate(box, gliding ? 350 : 700, (part) => show(part < 1 ? from + (number - from) * part : number));
      }
      box.points = item.points || [];
      box.color = item.color;
      return box;
    });
    kept.forEach((box) => {
      resized.unobserve(box);
      watched.unobserve(box);
      box.light.remove();
      box.remove();
    });
    boxes.forEach((box, index) => {
      if (host.children[index] !== box) host.insertBefore(box, host.children[index] || null);
    });
    // Asking for a size makes the browser lay out the page, so all sizes are asked for at once.
    const sizes = boxes.map((box) => [box.clientWidth, box.clientHeight * 0.36]);
    boxes.forEach((box, index) => sparkline(box.querySelector("canvas"), box.points, box.color, ...sizes[index]));
  }

  // Three quarters of a circle. levels: [[from, color], ...] draws the thin outer ring.
  function gauge(host, { value, max = 100, unit = "%", label, note = "", color, levels = [] }) {
    if (!host.gauge) {
      host.classList.add("gauge");
      const picture = svg("svg", { viewBox: "0 0 120 104", role: "img" });
      const arc = (radius) => {
        const at = (degrees) => {
          const angle = (degrees * Math.PI) / 180;
          return `${(60 + radius * Math.cos(angle)).toFixed(2)} ${(60 + radius * Math.sin(angle)).toFixed(2)}`;
        };
        return `M ${at(135)} A ${radius} ${radius} 0 1 1 ${at(45)}`;
      };
      const name = `gauge-${Math.random().toString(36).slice(2)}`;
      const definitions = svg("defs", {}, picture);
      const gradient = svg("linearGradient", { id: name, x1: 0, y1: 1, x2: 1, y2: 0 }, definitions);
      const colors = [svg("stop", { offset: 0 }, gradient), svg("stop", { offset: 1 }, gradient)];
      const ring = svg("g", {}, picture);
      svg("path", { d: arc(44), class: "gauge-track", pathLength: 100 }, picture);
      const fill = svg("path", { d: arc(44), class: "gauge-fill", pathLength: 100, stroke: `url(#${name})`, "stroke-dasharray": "0 200" }, picture);
      const shine = svg("path", { d: arc(44), class: "gauge-shine", pathLength: 100, "stroke-dasharray": "5 200" }, picture);
      const text = svg("text", { x: 60, y: 66, class: "gauge-value" }, picture);
      const caption = element("div", "gauge-caption");
      caption.append(element("strong"), element("small"));
      host.replaceChildren(picture, caption);
      host.gauge = { picture, colors, ring, fill, shine, text, caption, arc };
    }
    const { picture, colors, ring, fill, shine, text, caption, arc } = host.gauge;
    const known = Number.isFinite(value);
    const part = known ? Math.min(Math.max(value / max, 0), 1) * 100 : 0;
    const tone = levels.reduce((found, [from, shade]) => (known && value >= from ? shade : found), color);
    colors[0].setAttribute("stop-color", tone);
    colors[0].setAttribute("stop-opacity", 0.55);
    colors[1].setAttribute("stop-color", tone);
    fill.style.filter = `drop-shadow(0 0 5px ${fade(tone, 0.7)})`;
    requestAnimationFrame(() => fill.setAttribute("stroke-dasharray", `${part} 200`));
    fill.style.opacity = part > 0 ? 1 : 0;
    shine.style.setProperty("--end", -Math.max(part - 5, 0));
    shine.style.visibility = part > 12 ? "visible" : "hidden";
    write(text, format(known ? (value >= 10 ? Math.round(value) : value) : null, unit));
    const steps = `${max} ${levels}`;
    if (host.gauge.steps !== steps) {
      host.gauge.steps = steps;
      ring.replaceChildren();
      levels.forEach(([from, shade], index) => {
        const to = levels[index + 1]?.[0] ?? max;
        const length = Math.max(((to - from) / max) * 100 - 1, 0);
        svg("path", { d: arc(53), class: "gauge-ring", pathLength: 100, stroke: shade, "stroke-dasharray": `${length} 200`, "stroke-dashoffset": -(from / max) * 100 }, ring);
      });
    }
    write(caption.children[0], label);
    write(caption.children[1], note);
    change(picture, "aria-label", `${label} ${text.textContent}`);
  }

  // Bars made of small lights, like the level meter of a stereo.
  function bars(host, items, empty = "") {
    host.classList.add("led-list");
    if (!items.length) {
      host.replaceChildren(element("p", "chart-note", empty));
      return;
    }
    while (host.children.length > items.length) host.lastChild.remove();
    items.forEach((item, index) => {
      let row = host.children[index];
      if (!row || !row.classList.contains("led")) {
        const fresh = element("div", "led");
        const head = element("div", "led-head");
        head.append(element("span"), element("small"), element("b"));
        const track = element("div", "led-track");
        track.append(element("i"));
        fresh.append(head, track);
        if (row) row.replaceWith(fresh);
        else host.append(fresh);
        row = fresh;
      }
      const [name, note, value] = row.firstChild.children;
      write(name, item.name);
      name.title = item.name;
      write(note, item.note || "");
      write(value, item.text ?? share(item.value));
      const fill = row.lastChild.firstChild;
      fill.style.setProperty("--colors", item.colors || `${fade(item.color, 0.45)}, ${item.color}`);
      requestAnimationFrame(() => fill.style.setProperty("--part", `${Math.min(Math.max(item.value || 0, 0), 100)}%`));
    });
  }

  // A few parts of one whole.
  function donut(host, items, title) {
    const total = items.reduce((sum, item) => sum + item.value, 0);
    host.classList.add("donut");
    const picture = svg("svg", { viewBox: "0 0 120 120", role: "img", "aria-label": items.map((item) => `${item.name} ${item.value}`).join(", ") });
    svg("circle", { cx: 60, cy: 60, r: 56, class: "donut-orbit" }, picture);
    svg("circle", { cx: 60, cy: 60, r: 46, class: "donut-track" }, picture);
    let before = 0;
    items.filter((item) => item.value > 0).forEach((item) => {
      const part = (item.value / total) * 100;
      const gap = part < 99 ? 0.9 : 0;
      const slice = svg("circle", { cx: 60, cy: 60, r: 46, class: "donut-slice", pathLength: 100, stroke: item.color, "stroke-dasharray": `${Math.max(part - gap, 0.6)} 200`, "stroke-dashoffset": -before, transform: "rotate(-90 60 60)" }, picture);
      slice.style.filter = `drop-shadow(0 0 4px ${fade(item.color, 0.55)})`;
      slice.addEventListener("pointermove", (event) => showTip(event.clientX, event.clientY, item.name, [{ name: `${Math.round(part)}%`, value: format(item.value, "count"), color: item.color }]));
      slice.addEventListener("pointerleave", hideTip);
      before += part;
    });
    svg("text", { x: 60, y: 62, class: "gauge-value" }, picture).textContent = format(total, "count");
    svg("text", { x: 60, y: 78, class: "donut-title" }, picture).textContent = title;
    const list = element("ul", "donut-list");
    items.forEach((item) => {
      const row = element("li");
      const key = element("i");
      key.style.background = item.color;
      row.append(key, element("span", "", item.name), element("b", "", format(item.value, "count")));
      list.append(row);
    });
    host.replaceChildren(picture, list);
  }

  let repeatTip = null; // shows the tip of a cell again, with the numbers of now

  // One cell of the honeycomb. It stays while the numbers of its node change.
  class Cell {
    constructor(picture, points, size, index, glint, onSelect) {
      this.size = size;
      this.node = svg("g", { class: "hex", tabindex: 0, role: "button" }, picture);
      this.shape = svg("polygon", { points }, this.node);
      this.shape.style.setProperty("--delay", `${Math.min(index * 14, 500)}ms`);
      // A wave of light crosses the map.
      if (glint !== null) svg("polygon", { points, class: "hex-glint", style: `animation-delay: ${glint}s` }, this.node);
      this.name = size >= 17 ? svg("text", { class: "hex-name", "font-size": Math.min(size * 0.36, 11.5) }, this.node) : null;
      this.label = size >= 24 ? svg("text", { y: 12, class: "hex-label", "font-size": Math.min(size * 0.36, 11) }, this.node) : null;
      const show = (x, y) => {
        repeatTip = () => showTip(x, y, this.item.title || this.item.name, this.item.rows);
        repeatTip();
      };
      const hide = () => {
        repeatTip = null;
        hideTip();
      };
      const select = () => {
        hide();
        onSelect?.(this.item);
      };
      this.node.addEventListener("pointermove", (event) => show(event.clientX, event.clientY));
      this.node.addEventListener("pointerleave", hide);
      this.node.addEventListener("focus", () => {
        const box = this.node.getBoundingClientRect();
        show(box.right, box.top + box.height / 2);
      });
      this.node.addEventListener("blur", hide);
      this.node.addEventListener("click", select);
      this.node.addEventListener("keydown", (event) => {
        if (event.key !== "Enter" && event.key !== " ") return;
        event.preventDefault();
        select();
      });
    }

    // spoken: also what a screen reader says. That takes longer than all the rest, so not every second.
    fill(item, spoken) {
      this.item = item;
      const ink = item.ink || "#ffffff";
      this.node.classList.toggle("pulse", !!item.pulse);
      change(this.shape, "fill", item.color);
      change(this.shape, "stroke", item.edge || item.color);
      if (this.label) {
        write(this.label, item.label || "");
        change(this.label, "fill", ink);
      }
      if (this.name) {
        write(this.name, item.short || item.name);
        change(this.name, "y", this.label && item.label ? -2 : 4);
        change(this.name, "fill", ink);
      }
      if (spoken) change(this.node, "aria-label", `${item.title || item.name} ${item.rows().map((row) => `${row.name} ${row.value}`).join(", ")}`);
    }
  }

  // A honeycomb with one cell for every node. items: [{ name, label, color, rows(), pulse }]
  function honeycomb(host, items, { onSelect, maxSize = 34, height = 0, moving = false } = {}) {
    host.classList.add("honeycomb");
    host.redraw = () => honeycomb(host, items, { onSelect, maxSize, height });
    if (!host.chart) {
      host.chart = { resize: () => host.clientWidth !== host.drawnWidth && host.redraw() };
      resized.observe(host);
    }
    const width = host.clientWidth;
    host.drawnWidth = width;
    if (!width) return;
    const { drawn } = host;
    if (drawn?.picture.isConnected && drawn.width === width && drawn.cells.length === items.length && items.every((item, index) => item.name === drawn.cells[index].item.name)) {
      drawn.cells.forEach((cell, index) => cell.fill(items[index], !moving));
      repeatTip?.();
      return;
    }
    if (drawn?.cells.some((cell) => cell.node.matches(":hover"))) {
      repeatTip = null;
      hideTip();
    }
    // The largest cells with which everything fits.
    let size = maxSize;
    let columns = 1;
    let rows = items.length;
    for (; size > 9; size -= 1) {
      columns = Math.max(1, Math.floor((width - size * 0.9) / (size * 1.74)));
      rows = Math.ceil(items.length / columns);
      if (!height || rows * size * 1.52 + size * 0.5 <= height) break;
    }
    const across = size * 1.74;
    const down = size * 1.52;
    const used = Math.min(columns, items.length) * across + (rows > 1 ? across / 2 : 0);
    const picture = svg("svg", { width, height: Math.ceil(rows * down + size * 0.55), role: "group", "aria-label": t("노드 지도") });
    const corner = size * 0.94;
    const points = Array.from({ length: 6 }, (_, index) => {
      const angle = (Math.PI / 3) * index - Math.PI / 2;
      return `${(corner * Math.cos(angle)).toFixed(1)},${(corner * Math.sin(angle)).toFixed(1)}`;
    }).join(" ");
    const cells = items.map((item, index) => {
      const row = Math.floor(index / columns);
      const x = (width - used) / 2 + across / 2 + (index % columns) * across + (row % 2 ? across / 2 : 0);
      const y = size * 1.02 + row * down;
      const cell = new Cell(picture, points, size, index, items.length <= 150 ? (((x + y * 0.6) / 260) % 6).toFixed(2) : null, onSelect);
      cell.node.setAttribute("transform", `translate(${x.toFixed(1)} ${y.toFixed(1)})`);
      cell.fill(item, true);
      return cell;
    });
    const fresh = !host.querySelector("svg");
    host.classList.toggle("entering", fresh && !motion.paused);
    host.replaceChildren(picture);
    host.drawn = { picture, width, cells };
  }

  // The night sky behind the login form, with the constellation this program is named after.
  const AQUILA = {
    stars: [[0.5, 0.36, 3.4], [0.44, 0.27, 2.2], [0.55, 0.45, 1.9], [0.66, 0.3, 1.8], [0.71, 0.26, 1.6], [0.5, 0.56, 2], [0.38, 0.72, 1.9], [0.64, 0.79, 1.9], [0.3, 0.52, 1.7]],
    lines: [[1, 0], [0, 2], [1, 4], [4, 3], [0, 5], [2, 5], [5, 7], [5, 8], [8, 6]]
  };

  function sky(canvas) {
    let running = true;
    let stars = [];
    let shooting = null;
    let width = 0;
    let height = 0;
    let context = null;
    let drawn = 0;
    const measure = () => {
      width = window.innerWidth;
      height = window.innerHeight;
      context = fit(canvas, width, height);
      stars = Array.from({ length: Math.round((width * height) / 5200) }, () => ({ x: Math.random() * width, y: Math.random() * height, size: Math.random() ** 3 * 1.5 + 0.4, speed: 0.4 + Math.random() * 1.6, phase: Math.random() * 6.3 }));
    };
    const ribbon = (time, base, color, swing) => {
      const path = new Path2D();
      path.moveTo(0, height);
      for (let x = 0; x <= width + 24; x += 24) {
        path.lineTo(x, height * base + Math.sin(x / 260 + time * 0.22 + swing) * 46 + Math.sin(x / 97 + time * 0.31) * 15);
      }
      path.lineTo(width, height);
      path.closePath();
      const glow = context.createLinearGradient(0, height * base - 70, 0, height * base + 260);
      glow.addColorStop(0, fade(color, 0));
      glow.addColorStop(0.22, fade(color, 0.2));
      glow.addColorStop(1, fade(color, 0));
      context.fillStyle = glow;
      context.fill(path);
    };
    const paint = (now) => {
      if (!running) return;
      if (!motion.paused) requestAnimationFrame(paint);
      if (now - drawn < (motion.quiet ? 90 : 30)) return;
      drawn = now;
      const time = now / 1000;
      context.clearRect(0, 0, width, height);
      ribbon(time, 0.52, "#12b5a5", 0);
      ribbon(time, 0.62, "#3b6ff7", 1.7);
      ribbon(time, 0.74, "#8d63f2", 3.1);
      stars.forEach((star) => {
        context.globalAlpha = 0.35 + 0.5 * Math.abs(Math.sin(time * star.speed * 0.6 + star.phase));
        context.fillStyle = "#dcebff";
        context.beginPath();
        context.arc(star.x, star.y, star.size, 0, Math.PI * 2);
        context.fill();
      });
      context.globalAlpha = 1;
      if (width > 900) {
        const size = Math.min(height * 0.8, width * 0.42);
        const place = ([x, y]) => [width * 0.02 + x * size, height * 0.08 + y * size];
        context.strokeStyle = "rgba(140, 200, 255, 0.34)";
        context.lineWidth = 1.2;
        AQUILA.lines.forEach(([from, to]) => {
          context.beginPath();
          context.moveTo(...place(AQUILA.stars[from]));
          context.lineTo(...place(AQUILA.stars[to]));
          context.stroke();
        });
        AQUILA.stars.forEach((star, index) => {
          const [x, y] = place(star);
          context.save();
          context.shadowColor = index ? "#8fd3ff" : "#5eead4";
          context.shadowBlur = 16 + 8 * Math.sin(time * 1.4 + index);
          context.fillStyle = "#ffffff";
          context.beginPath();
          context.arc(x, y, star[2] * 1.3, 0, Math.PI * 2);
          context.fill();
          context.restore();
        });
      }
      if (!shooting && Math.random() < 0.005) shooting = { x: Math.random() * width * 0.7, y: Math.random() * height * 0.3, begin: now };
      if (shooting) {
        const part = (now - shooting.begin) / 900;
        const x = shooting.x + part * 420;
        const y = shooting.y + part * 170;
        const tail = context.createLinearGradient(x, y, x - 130, y - 53);
        tail.addColorStop(0, `rgba(255, 255, 255, ${Math.max(0, 0.9 - part)})`);
        tail.addColorStop(1, "rgba(255, 255, 255, 0)");
        context.strokeStyle = tail;
        context.lineWidth = 2;
        context.beginPath();
        context.moveTo(x, y);
        context.lineTo(x - 130, y - 53);
        context.stroke();
        if (part >= 1) shooting = null;
      }
    };
    const again = () => {
      measure();
      drawn = 0;
      if (motion.paused) paint(4000);
    };
    window.addEventListener("resize", again);
    measure();
    requestAnimationFrame(paint);
    return () => {
      running = false;
      window.removeEventListener("resize", again);
    };
  }

  motion.show();

  return {
    AQUILA, sky, spread, motion, LineChart, HeatMap, stats, gauge, bars, donut, honeycomb, format, share, clock, fade, ramp, showTip, hideTip, byName, write,
    onZoom: (callback) => { onZoom = callback; }
  };
})();
