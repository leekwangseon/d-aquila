// The language of the screen: English, until the reader chooses Korean. D-aquila is written in Korean, and english.js holds the English for all of it.
// A text there can have values: {0} is the first one, and {0:job|jobs} the word that goes with it as a number.

const LANGUAGE = /(?:^|;\s*)d_aquila_language=ko(?:;|$)/.test(document.cookie) ? "ko" : "en";
const LOCALE = LANGUAGE === "en" ? "en-US" : "ko-KR";
const KOREAN = /[가-힣]/;
const NUMBER = `[^${KOREAN.source.slice(1)}+`; // Or a letter, or what else a maker writes on a part.
// What stands before one of these is a number: "{}일" are days, while a job can be called "매월 1일".
const UNITS = /^(?:일|시간|분|개|건|대|장|번|GB|%|°C)/;

function fillIn(sentence, values) {
  return sentence.replace(/\{(\d)(?::([^|}]*)\|([^}]*))?\}/g, (_, index, one, many) => {
    if (one === undefined) return values[index];
    return String(values[index]) === "1" ? one : many;
  });
}

// t("작업") or t`작업 ${count}개`. Where one Korean word needs two English ones, a hint tells them apart: t("제출", "time").
function t(text, ...values) {
  if (typeof text === "string") return (LANGUAGE === "en" && ENGLISH.page[values[0] ? `${text}|${values[0]}` : text]) || text;
  const sentence = LANGUAGE === "en" && ENGLISH.page[text.join("{}")];
  return sentence ? fillIn(sentence, values) : String.raw({ raw: text }, ...values);
}

// The server answers in Korean, so that one server can have readers of both languages. backend/language.py does the same for mails.
// What an older version has written down is still in its lists, in the words of that time.
const SERVER_TEXTS = LANGUAGE === "en" ? { ...ENGLISH.before, ...ENGLISH.server } : {};
const SERVER_SENTENCES = Object.keys(SERVER_TEXTS)
  .filter((key) => key.includes("{}"))
  .sort((a, b) => b.replaceAll("{}", "").length - a.replaceAll("{}", "").length)
  .map((key) => [patternOf(key), SERVER_TEXTS[key]])
  .concat(LANGUAGE === "en" ? sentencesOfDevices() : []);

function escaped(text) {
  return text.replace(/[.*+?^${}()|[\]\\/]/g, "\\$&");
}

function patternOf(key) {
  const parts = key.split("{}").map((part, index) => (index ? (UNITS.test(part) ? "([0-9.,]+)" : "(.*?)") : "") + escaped(part));
  return new RegExp(`^${parts.join("")}$`, "s");
}

function capital(text) {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

// "leaf01 팬 4 고장": a switch or a UPS, one of its parts, and what is wrong with it. There are too many of these for a sentence each, so every piece is said by itself.
function sentencesOfDevices() {
  const first = (texts) => Object.keys(texts).sort((a, b) => b.length - a.length);
  const { names, states } = ENGLISH;
  return [
    ...first(states).map((state) => [new RegExp(`^(.+?) ${escaped(state)}$`, "s"), `{0}: ${states[state]}`]),
    ...first(names).flatMap((name) => [
      [new RegExp(`^${escaped(name)} (${NUMBER})$`), `${capital(names[name])} {0}`],
      [new RegExp(`^(.+?) ${escaped(name)} (${NUMBER})$`, "s"), `{0} ${names[name]} {1}`], [new RegExp(`^(.+?) ${escaped(name)}$`, "s"), `{0} ${names[name]}`]
    ])
  ];
}

function fromServer(text) {
  if (LANGUAGE !== "en" || !KOREAN.test(text ?? "")) return text;
  if (text.includes(" · ")) return text.split(" · ").map(fromServer).join(" · "); // Several texts in one line.
  if (SERVER_TEXTS[text]) return SERVER_TEXTS[text];
  if (ENGLISH.names[text] || ENGLISH.states[text]) return capital(ENGLISH.names[text] || ENGLISH.states[text]);
  for (const [pattern, sentence] of SERVER_SENTENCES) {
    const match = pattern.exec(text);
    if (match) return fillIn(sentence, match.slice(1).map(fromServer));
  }
  const colon = text.indexOf(": ");
  if (colon >= 0) return `${fromServer(text.slice(0, colon))}: ${fromServer(text.slice(colon + 2))}`;
  // The names of several parts in one line. A sentence with a comma, but without English, stays as it is.
  const several = text.includes(", ") ? text.split(", ").map(fromServer) : [text];
  return several.some((part) => KOREAN.test(part)) ? text : several.join(", ");
}

// A name that D-aquila gave by itself, such as the one of its first template. A name that someone typed stays as it is.
function ownName(name) {
  return (LANGUAGE === "en" && ENGLISH.server[name]) || name;
}

function translatePage() {
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  while (walker.nextNode()) {
    const { data, parentElement } = walker.currentNode;
    if (!KOREAN.test(data) || parentElement.lang === "ko") continue;
    walker.currentNode.data = data.replace(/\S(?:.*\S)?/s, (text) => t(text.replace(/\s+/g, " "), parentElement.dataset.hint));
  }
  ["placeholder", "title", "aria-label"].forEach((name) => {
    document.querySelectorAll(`[${name}]:not([lang="ko"])`).forEach((element) => element.setAttribute(name, t(element.getAttribute(name))));
  });
}

function switchLanguage(language) {
  document.cookie = `d_aquila_language=${language}; path=/; max-age=31536000; SameSite=Lax`;
  window.location.reload();
}

document.documentElement.lang = LANGUAGE;
if (LANGUAGE === "en") {
  // The page is Korean until all of it is here. Nobody should see that flash by.
  document.documentElement.classList.add("translating");
  document.addEventListener("readystatechange", () => {
    translatePage();
    document.documentElement.classList.remove("translating");
  }, { once: true });
}
