// The names that an administrator gave to servers. They only live in D-aquila: the servers keep their own.
// In the live picture they are changed right where they stand. The edit mode of the racks (racks.js) changes the same ones.

let givenNames = new Map();
let otherNames = new Map(); // what Prometheus calls a server that has another name here
let naming = false; // whether a press on a server of the live picture asks for its name

function learnNames(labels) {
  givenNames = new Map(Object.entries(labels || {}));
  otherNames = new Map(allServers().flatMap((server) => [server.measured_as, shortName(server.name)].filter(Boolean).map((name) => [name, server.name])));
}

// A switch or a UPS stands among the servers as "gear:NAME", because a server may have the same name.
const isGearName = (name) => String(name ?? "").startsWith("gear:");
const shownName = (name) => givenNames.get(name) || givenNames.get(otherNames.get(name)) || (isGearName(name) ? name.slice(5) : name);

// Letters of Hangul take more room than those of the names that computers get, and some of these are narrow.
const roomFor = (text) => [...text].reduce((sum, letter) => sum + (letter > "\u2e80" ? 1.7 : "fijlrt1.-".includes(letter) ? 0.6 : 1), 0);

// Where there is little room, a name keeps its beginning and the number at its end: 스토리지 서버 12 becomes 스토…12.
function squeeze(name, room) {
  const text = roomFor(name) > room ? name.replaceAll(" ", "") : name;
  if (roomFor(text) <= room) return text;
  const end = `…${/\d*$/.exec(text)[0].slice(-3)}`;
  const letters = [...text];
  while (letters.length && roomFor(letters.join("")) + roomFor(end) > room) letters.pop();
  return letters.join("") + end;
}

// Six letters fit into a cell of the node map. The names of nodes differ at their end.
function cellName(name) {
  if (shownName(name) !== name) return squeeze(shownName(name), 8);
  const short = roomFor(name) > 6 ? name.replace(/^(login|node|cpu|gpu)(?=.*\d)/, (word) => word[0]) : name;
  return roomFor(short) > 6 ? `…${short.slice(-5)}` : short;
}

// --- giving a name ----------------------------------------------------------------------------------------

const nameBox = document.querySelector("#serverNameForm");
const nameInput = document.querySelector("#serverNameInput");

function nameHint(text, wrong = false) {
  const hint = document.querySelector("#serverNameHint");
  hint.textContent = text;
  hint.classList.toggle("wrong", wrong);
}

let nameWas = {}; // the name that was there when somebody began to type, by server

// place: where it was pressed on the live picture. Without it the form takes its place in the text around it.
function askServerName(name, place, stage = document.querySelector("#clusterHero"), own = name) {
  rememberOpener(nameBox);
  if (place) stage.append(nameBox);
  else stage.prepend(nameBox);
  nameBox.dataset.server = name;
  nameWas = { [name]: givenNames.get(name) || "" };
  nameBox.hidden = false;
  nameInput.value = shownName(name) === name ? own : shownName(name);
  nameInput.placeholder = own;
  nameHint(own === name ? t`서버의 실제 이름은 ${name} 그대로입니다. 비우면 다시 이 이름으로 보입니다.` : t`비우면 다시 실제 이름(${own})으로 보입니다.`);
  if (place) {
    const half = nameBox.offsetWidth / 2 + 8;
    nameBox.style.left = `${Math.min(Math.max(place.x, half), stage.clientWidth - half)}px`;
    nameBox.style.top = `${Math.max(Math.min(place.y - 12, stage.clientHeight - nameBox.offsetHeight - 8), 8)}px`;
  }
  nameInput.focus({ preventScroll: true });
  nameInput.select();
}

function closeName() {
  closeForm(nameBox);
  delete nameBox.dataset.server;
}

function setNaming(on) {
  naming = on;
  if (!naming) closeName();
  document.querySelector("#clusterHero").classList.toggle("naming", naming);
}

nameBox.addEventListener("submit", async (event) => {
  event.preventDefault();
  const { server } = nameBox.dataset;
  const label = nameInput.value.trim() === nameInput.placeholder ? "" : nameInput.value;
  const save = nameBox.querySelector("[type=submit]");
  save.disabled = true;
  try {
    const { labels, before, version } = await apiPost("/api/servers/name", { name: server, label, before: { label: nameWas[server] ?? "" } });
    learnNames(labels);
    storeAsked = 0; // The list of the equipment has the old name.
    // Whoever has the racks open for editing as well can still save them.
    if (rackDraft?.version === before) {
      rackDraft.version = version;
      setLabel(server, label);
      rackDraft.before.labels = { ...rackDraft.before.labels, [server]: rackDraft.labels[server] || "" };
    }
    if (nameBox.dataset.server === server) closeName();
    drawDashboard();
    if (rackData) loadRacks();
  } catch (error) {
    if (error.answer?.clash && nameBox.dataset.server === server) {
      nameWas = { [server]: error.answer.now.label };
      nameHint(error.answer.now.label ? t`그사이에 다른 사람이 이 서버의 이름을 바꿨습니다: ${error.answer.now.label}. 저장을 다시 누르면 적은 이름으로 바꿉니다.` : t("그사이에 다른 사람이 이 서버의 이름을 지웠습니다. 저장을 다시 누르면 적은 이름으로 바꿉니다."), true);
    } else nameHint(t`저장하지 못했습니다: ${error.message}`, true);
  } finally {
    save.disabled = false;
  }
});

nameBox.addEventListener("keydown", (event) => {
  if (event.key === "Escape") closeName();
});
document.querySelector("#serverNameCancel").addEventListener("click", closeName);
document.querySelector("#sceneNames").addEventListener("click", () => {
  setNaming(!naming);
  drawDashboard();
});
document.querySelector("#rackDetail").addEventListener("click", ({ target }) => {
  if (target.closest("[data-rename]")) askServerName(rackPicked, null, document.querySelector("#rackRename"), plainNameOf(rackPicked));
  if (target.closest("[data-whole-server]")) showNode(rackPicked);
});
