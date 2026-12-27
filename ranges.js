// Many servers in one word: "gpu[01-03,07], nas1" and back again. The server looks at it by the same rule (typed_targets in d_aquila.py), and the
// script that installs the measuring program knows it as well. Loaded before settings.js.

const MOST_AT_ONCE = 2000;
const ONE_SERVER = /^([A-Za-z0-9_.-]+|\[(?=[^\]]*[:.])[0-9A-Fa-f:.]+\])(:\d{1,5})?$/; // an address with ":" in it stands in brackets, too
const WITH_RANGE = /^([^[\]]*)\[(\d[\d,-]*)\](.*)$/;

// null for a word that is neither a name nor a range of names.
function unfoldServer(word) {
  const range = WITH_RANGE.exec(word);
  if (!range) return ONE_SERVER.test(word) ? [word] : null;
  const [, before, inside, after] = range;
  const rest = unfoldServer(`x${after}`)?.map((name) => name.slice(1));
  const numbers = inside.split(",").flatMap((piece) => {
    const [, first, last = first] = /^(\d{1,9})(?:-(\d{1,9}))?$/.exec(piece) || [];
    const count = Number(last) - Number(first) + 1;
    return count > 0 && count <= MOST_AT_ONCE ? Array.from({ length: count }, (_, step) => String(Number(first) + step).padStart(first.length, "0")) : [null];
  });
  if (!rest || numbers.includes(null) || numbers.length * rest.length > MOST_AT_ONCE) return null;
  const names = numbers.flatMap((number) => rest.map((end) => `${before}${number}${end}`));
  return ONE_SERVER.test(names[0]) ? names : null;
}

// { names, wrong, many }: every server that was typed, the first word that is none, and whether all together are more than can be added at once.
function unfoldServers(text) {
  const words = (text.match(/(?:[^\r\n,[\]]|\[[^[\]\r\n]*\]|[[\]])+/g) || []).map((word) => word.trim()).filter(Boolean);
  const found = words.map((word) => [word, unfoldServer(word)]);
  const names = [...new Set(found.flatMap(([, some]) => some || []))];
  const wrong = found.find(([, some]) => !some)?.[0] || "";
  return { names, wrong, many: !wrong && names.length > MOST_AT_ONCE };
}

// The shortest way to write them down, for a command that somebody copies.
function foldServers(names) {
  const [groups, lines] = [new Map(), []];
  [...new Set(names)].sort((a, b) => a.localeCompare(b, "en", { numeric: true })).forEach((name) => {
    const [, before = "", digits, after = ""] = /^([^.]*?)(\d{1,9})([^.\d]*(?:\..*)?)$/.exec(name) || [];
    if (!digits || /^[\d.]+$/.test(name)) return lines.push({ text: name });
    const [key, runs] = [`${before}/${after}`, groups.get(`${before}/${after}`)?.runs || []];
    if (!runs.length) {
      groups.set(key, { runs });
      lines.push({ before, runs, after });
    }
    const run = runs.at(-1);
    if (run && digits === String(Number(run[1]) + 1).padStart(run[0].length, "0")) run[1] = digits;
    else runs.push([digits, digits]);
    return undefined;
  });
  return lines.map(({ text, before, runs, after }) => {
    if (text) return text;
    const inside = runs.map(([first, last]) => (first === last ? first : `${first}-${last}`)).join(",");
    return /[-,]/.test(inside) ? `'${before}[${inside}]${after}'` : `${before}${inside}${after}`; // In quotes, or some shells look for files of that name.
  }).join(" ");
}

// Under the field while somebody types, so that nobody adds the wrong hundred.
function aboutTyped(text) {
  const { names, wrong, many } = unfoldServers(text);
  if (many) return ["bad", t`모두 ${names.length}대입니다. 한 번에 ${MOST_AT_ONCE}대까지 더할 수 있습니다. 나누어 더하세요.`];
  if (wrong) return ["bad", /[[\]]/.test(wrong) ? t`이렇게 적으세요: gpu[01-20]. 한 번에 ${MOST_AT_ONCE}대까지 됩니다.` : t`서버 이름이나 IP 주소만 적으세요: ${wrong}`];
  return names.length > 1 ? ["", t`${names.length}대를 더합니다: ${names.length > 4 ? `${names.slice(0, 2).join(", ")} … ${names.at(-1)}` : names.join(", ")}`] : ["", ""];
}
