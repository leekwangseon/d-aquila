// Two people changed the same thing at the same time. Both values stand side by side here, and somebody chooses. Nobody types again.
// Where they changed different things, the server keeps both by itself, and this is never seen (backend/forms.py).
// A clash is { at, now, mine }: where in the form it is, what the other one saved there, and what stands in this form. null: taken away.

// about: how a form calls its fields (names), several of them that belong together (many), how it says their values (words), and what stands
// before a field, such as a server (where).
function clashWords({ at, now, mine }, { names = {}, words = {}, where = () => "", many = () => "" }) {
  const fields = Object.keys(now || mine).filter((field) => !now || !mine || JSON.stringify(now[field]) !== JSON.stringify(mine[field]));
  const say = (field, value) => {
    if (words[field]) return words[field](value);
    if (typeof value === "boolean") return value ? t("켜짐") : t("꺼짐");
    return Array.isArray(value) ? value.map((item) => item?.name || item?.id || item).join(", ") : String(value ?? "");
  };
  const one = fields.length === 1;
  const side = (values) => (!values ? t("목록에서 뺌") : fields.map((field) => `${one || !names[field] ? "" : `${names[field]}: `}${say(field, values[field]) || t("(비어 있음)")}`).join(", "));
  return { title: [where(at), one ? names[fields[0]] ?? fields[0] : many(fields)].filter(Boolean).join(": "), now: side(now), mine: side(mine) };
}

const clashRows = (id, clashes, about) => clashes.map((clash, index) => {
  const { title, now, mine } = clashWords(clash, about);
  const choice = (side, who, text) => `<label><input type="radio" name="${id}-clash-${index}" data-clash="${index}" value="${side}" ${side === "mine" ? "checked" : ""} /><span><small>${who}</small> ${escapeHtml(text)}</span></label>`;
  return `<div class="clash" role="radiogroup" aria-label="${escapeHtml(title)}"><strong>${escapeHtml(title)}</strong>${choice("mine", t("내가 적은 것"), mine)}${choice("now", t("다른 사람이 저장한 것"), now)}</div>`;
}).join("");

// The values of a form with one side of a clash in them.
function settleClash(values, { at }, fields) {
  Object.assign(at.reduce((part, name) => part[name], values), fields);
}
