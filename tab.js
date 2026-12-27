// What is wrong, for people who look at something else: the number in the menu, and the title and the picture of the tab in the browser. All of them say what
// the list says (troubleSum in troubles.js), and nothing of it stays when somebody signs out. Loaded after troubles.js and before app.js.

const TAB_TITLE = document.title;
const TAB_ICONS = [...document.querySelectorAll('link[rel="icon"]')].map((link) => ({ link, href: link.getAttribute("href"), type: link.type }));
let tabMark = ""; // the colour of the dot on the picture, "" without one

function tabTitle() {
  if (!signedIn()) return TAB_TITLE;
  const name = latestSummary?.site?.name || latestSystem?.hostname || "";
  const say = (...parts) => parts.filter(Boolean).join(" · ");
  if (troubleSum && troubleLook() === "away") return say(t("연결 안 됨"), name || "D-aquila");
  const worst = troubleSum?.count ? [...troubleRowsNow.values()].find(isOpen) : null;
  return worst ? `(${troubleSum.count}) ${say(worst.short || worst.title, name || "D-aquila")}` : say(name, "D-aquila");
}

function drawTab() {
  const title = tabTitle();
  if (reportTitle) reportTitle = title; // While something is printed the title is the name of the file.
  else if (document.title !== title) document.title = title;
  const count = (signedIn() && troubleSum?.count) || 0;
  const level = count ? troubleSum.level : "";
  const number = element("troubleNumber");
  number.hidden = !count;
  number.className = `nav-number ${level}`;
  if (number.textContent !== String(count)) number.textContent = count;
  drawTabIcon(level);
}

function drawTabIcon(mark) {
  if (mark === tabMark) return;
  tabMark = mark;
  if (!mark) {
    TAB_ICONS.forEach(({ link, href, type }) => Object.assign(link, { href, type }));
    return;
  }
  const picture = new Image();
  picture.onload = () => {
    if (mark !== tabMark) return; // It changed meanwhile.
    const canvas = Object.assign(document.createElement("canvas"), { width: 64, height: 64 });
    const pen = canvas.getContext("2d");
    pen.drawImage(picture, 0, 0, 64, 64);
    pen.arc(45, 19, 16, 0, 2 * Math.PI);
    pen.fillStyle = getComputedStyle(document.documentElement).getPropertyValue(mark === "bad" ? "--bad-fill" : "--warn-fill");
    pen.fill();
    Object.assign(pen, { strokeStyle: "#fff", lineWidth: 4 });
    pen.stroke();
    const href = canvas.toDataURL("image/png");
    TAB_ICONS.forEach(({ link }) => Object.assign(link, { href, type: "image/png" }));
  };
  picture.src = TAB_ICONS[0].href;
}
