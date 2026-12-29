const AREAS = ["NYC", "NYC commute", "SF Bay", "SoCal", "DC area", "Remote US", "Other US", "Unknown"];
const REASONS = ["Wrong kind of work", "Wrong place", "Too senior"];
const FILLER = ["the", "inc", "incorporated", "llc", "corp", "corporation", "company", "co", "ltd", "limited", "holdings", "group"];
const DAY = 24 * 60 * 60 * 1000;
const byId = (id) => document.getElementById(id);

let jobs = [];
let picked = null;
let area = "All";
let tab = "new";
let saving = false;
let undoAction = null;
let mine = [];
let known = [];

function make(tag, className, text) {
  const element = document.createElement(tag);
  element.className = className;
  element.textContent = text;
  return element;
}

function daysAgo(job) {
  const now = new Date();
  const today = Date.UTC(now.getFullYear(), now.getMonth(), now.getDate());
  return Math.max(0, Math.round((today - Date.parse(job.date)) / DAY));
}

function shortDate(job) {
  return new Date(job.date).toLocaleDateString("en-US", { month: "short", day: "numeric", timeZone: "UTC" });
}

function nameKey(name) {
  const plain = name.normalize("NFD").replace(/[\u0300-\u036f'’.]/g, "").toLowerCase().replace(/&/g, " and ");
  const words = plain.replace(/\(.*?\)/g, " ").match(/[\p{L}\p{N}]+/gu) || [plain];
  const main = words.filter((word) => !FILLER.includes(word));
  return (main.length ? main : words).join(" ");
}

function isMine(job) {
  const keys = mine.map(nameKey);
  return job.names.some((name) => keys.includes(nameKey(name)));
}

function isDated(name) {
  return name === "new" || name === "companies";
}

function inTab(job, name) {
  if (!isDated(name)) return job.mark === name;
  return job.listed && ["", "saved"].includes(job.mark) && (name === "new" || isMine(job));
}

function matching(name) {
  const words = byId("search").value.trim().toLowerCase();
  const oldest = new Date(Date.now() - Number(byId("days").value) * DAY).toISOString().slice(0, 10);
  return jobs.filter((job) => inTab(job, name) && (!isDated(name) || job.date >= oldest) && `${job.company} ${job.title}`.toLowerCase().includes(words));
}

function showAreas(found) {
  const options = ["All", ...AREAS].map((name) => {
    const count = name === "All" ? found.length : found.filter((job) => job.area === name).length;
    return new Option(`${name} ${count}`, name, false, name === area);
  });
  byId("area").replaceChildren(...options);
}

function makeRow(job) {
  const row = make("button", "row", "");
  const text = make("span", "row-text", "");
  const company = make("span", "row-company", job.company);
  if (isMine(job)) {
    const star = byId("connect").querySelector("svg").cloneNode(true);
    star.setAttribute("class", "star");
    star.setAttribute("role", "img");
    star.setAttribute("aria-label", "My company");
    star.removeAttribute("aria-hidden");
    company.append(star);
  }
  text.append(make("span", "row-title", job.title), company, make("span", "row-place", job.place));
  if (job.repost) text.append(make("span", "repost", job.repost));
  if (tab === "no" && job.reason) text.append(make("span", "row-reason", job.reason));
  const day = make("span", "row-day", shortDate(job));
  if (isDated(tab) && job.mark === "saved") day.append(make("strong", "", "Saved"));
  row.append(text, day);
  row.setAttribute("aria-pressed", job === picked);
  row.addEventListener("click", () => {
    byId("list").querySelector('[aria-pressed="true"]')?.setAttribute("aria-pressed", "false");
    row.setAttribute("aria-pressed", "true");
    showJob(job);
  });
  return row;
}

function makeHeading(name, count) {
  const heading = make("h2", "group", "");
  const beads = make("span", "beads", name.toUpperCase());
  beads.setAttribute("aria-label", name);
  heading.append(beads, make("span", "", count));
  return heading;
}

function makeLine(line) {
  const isBullet = /^[-•*·]\s+/.test(line);
  if (isBullet) {
    const bullet = make("div", "bullet", "");
    bullet.append(make("span", "", line.replace(/^[-•*·]\s+/, "")));
    return bullet;
  }
  const isHeading = line.length < 70 && (line.endsWith(":") || (line === line.toUpperCase() && /[A-Z]{3}/.test(line)));
  return make(isHeading ? "h3" : "p", "", line);
}

function showButtons(job) {
  byId("apply").hidden = job.mark === "applied";
  byId("notion").hidden = job.mark !== "applied" || job.in_notion || job.adding;
  byId("save").hidden = job.mark === "saved";
  byId("skip").hidden = job.mark === "no";
  byId("clear").hidden = !job.mark;
  byId("clear").textContent = job.mark === "saved" ? "Unsave" : "Move back to New";
  byId("connect").setAttribute("aria-pressed", isMine(job));
  byId("connect-text").textContent = isMine(job) ? "In My companies" : "Add to My companies";
}

function showJob(job) {
  const changed = job !== picked;
  picked = job;
  byId("job").hidden = !job;
  if (!job) return;
  showButtons(job);
  if (!changed) return;
  const ago = daysAgo(job);
  byId("title").textContent = job.title;
  byId("company").textContent = job.company;
  byId("place").textContent = job.place ? `, ${job.place}` : "";
  byId("when").textContent = `Posted ${job.around ? "around " : ""}${shortDate(job)}, ${ago === 0 ? "today" : ago === 1 ? "1 day ago" : `${ago} days ago`}`;
  byId("repost").textContent = job.repost;
  byId("repost").hidden = !job.repost;
  const safe = /^https?:\/\//i.test(job.url);
  byId("open").hidden = !safe;
  byId("open").href = safe ? job.url : "#";
  const lines = job.description.split("\n").map((line) => line.trim()).filter(Boolean);
  byId("words").replaceChildren(...(lines.length ? lines : ["No description saved for this job."]).map(makeLine));
  byId("read").scrollTop = 0;
}

function makeGroups() {
  const found = matching(tab).filter((job) => area === "All" || job.area === area);
  return AREAS.map((name) => [name, found.filter((job) => job.area === name)]).filter(([, list]) => list.length);
}

function visibleJobs() {
  return makeGroups().flatMap(([, list]) => list);
}

function makeTally() {
  const counts = REASONS.map((reason) => [reason, jobs.filter((job) => job.mark === "no" && job.reason === reason).length]);
  const used = counts.filter(([, count]) => count).sort((a, b) => b[1] - a[1]);
  if (!used.length) return [];
  const tally = make("p", "tally", "");
  tally.append(make("strong", "", "Your reasons: "), used.map(([reason, count]) => `${reason.toLowerCase()} ${count}`).join(", "));
  return [tally];
}

function makeCompanies() {
  const box = make("div", "my-companies", "");
  const form = make("form", "", "");
  const input = make("input", "", "");
  input.id = "company-name";
  input.placeholder = "Add a company";
  input.setAttribute("aria-label", "Add a company");
  input.setAttribute("list", "known");
  const options = make("datalist", "", "");
  options.id = "known";
  options.append(...known.map((name) => new Option(name, name)));
  form.append(input, options, make("button", "button pink", "Add"));
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    addTyped(input.value.trim());
  });
  box.append(form);
  const found = matching("companies");
  const names = make("div", "names", "");
  names.append(...[...mine].sort((a, b) => a.localeCompare(b)).map((name) => {
    const button = make("button", "button", name);
    const count = found.filter((job) => job.names.some((other) => nameKey(other) === nameKey(name))).length;
    button.append(make("span", "", count), byId("close").querySelector("svg").cloneNode(true));
    button.querySelector("svg").setAttribute("width", 11);
    button.setAttribute("aria-label", `Remove ${name}`);
    button.addEventListener("click", () => changeMine([], [name], `${name} removed from My companies`));
    return button;
  }));
  if (mine.length) box.append(names);
  return [box];
}

function emptyMessage() {
  if (tab === "companies" && !mine.length) {
    return "Add the companies where you know someone. Their jobs show up here and stay in New too.";
  }
  if (tab === "companies") return "No jobs at your companies match. Try more days, a different search or another area.";
  const nothingMarked = tab !== "new" && !jobs.some((job) => inTab(job, tab));
  return nothingMarked
    ? "Nothing here yet. Jobs you mark will show up in this tab."
    : "No jobs match. Try a different search, area or date range.";
}

function show(keepScroll = false) {
  const scroll = keepScroll ? byId("list").scrollTop : 0;
  showAreas(matching(tab));
  for (const button of document.querySelectorAll("[data-tab]")) {
    button.querySelector("span").textContent = matching(button.dataset.tab).length;
    button.classList.toggle("pink", button.dataset.tab === tab);
    button.setAttribute("aria-pressed", button.dataset.tab === tab);
  }
  const visible = visibleJobs();
  showJob(visible.includes(picked) ? picked : visible[0] || null);
  const parts = makeGroups().flatMap(([name, list]) => [makeHeading(name, list.length), ...list.map(makeRow)]);
  if (!parts.length) parts.push(make("p", "message", emptyMessage()));
  const top = tab === "no" ? makeTally() : tab === "companies" ? makeCompanies() : [];
  byId("list").replaceChildren(...top, ...parts);
  byId("list").scrollTop = scroll;
}

function showToast(text, undo = null, choices = []) {
  undoAction = undo;
  byId("toast-text").textContent = text;
  byId("reasons").replaceChildren(...choices.map(([label, action]) => {
    const button = make("button", "button", label);
    button.addEventListener("click", action);
    return button;
  }));
  byId("undo").hidden = !undo;
  byId("toast").hidden = false;
}

function hideToast() {
  byId("toast").hidden = true;
}

async function send(address, change) {
  if (saving) return null;
  saving = true;
  try {
    const response = await fetch(address, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(change),
    });
    if (!response.ok) throw new Error(response.status);
    return await response.json();
  } catch {
    showToast("That didn't save. Check that the terminal is still running, then try again.");
    return null;
  } finally {
    saving = false;
  }
}

async function save(job, mark, reason = "", markedAt = "") {
  const saved = await send("mark", { keys: job.keys, mark, reason, marked_at: markedAt });
  if (saved) Object.assign(job, { mark, reason, marked_at: saved.marked_at });
  return Boolean(saved);
}

function showNext(job, list) {
  const at = list.indexOf(job);
  if (picked === job && !inTab(job, tab)) showJob(list[at + 1] || list[at - 1] || null);
  show(true);
}

async function markPicked(mark, words) {
  const job = picked;
  const { mark: oldMark, reason, marked_at: markedAt } = job;
  const oldTab = tab;
  const list = visibleJobs();
  if (!(await save(job, mark))) return;
  const undo = async () => {
    if (!(await save(job, oldMark, reason, markedAt))) return;
    hideToast();
    tab = oldTab;
    showJob(job);
    show(true);
    if (mark === "applied") undoNotion(job);
  };
  showNext(job, list);
  if (mark === "no") {
    const choices = REASONS.map((name) => [name, () => giveReason(job, name, undo)]);
    showToast(`${job.company} ${words}. Why?`, undo, choices);
  } else if (mark === "applied") {
    addToNotion(job, undo);
  } else if (oldMark === "applied" && job.in_notion) {
    showToast(`${job.company} ${words}. Its row is still in Notion`, undo);
  } else {
    showToast(`${job.company} ${words}`, undo);
  }
}

async function askNotion(address, job, extra = {}) {
  const { keys, names, company, title, marked_at } = job;
  try {
    const response = await fetch(address, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ keys, names, company, title, marked_at, add_anyway: false, same_job: false, ...extra }),
    });
    if (!response.ok) throw new Error(response.status);
    return await response.json();
  } catch {
    return null;
  }
}

function inTurn(job, work) {
  job.notionTurn = (job.notionTurn || Promise.resolve()).then(work);
}

function addToNotion(job, undo, extra = {}) {
  const waiting = `${job.company} is in Applied. Adding it to Notion...`;
  showToast(waiting, undo);
  job.adding = true;
  if (picked === job) showButtons(job);
  inTurn(job, async () => {
    const answer = job.mark === "applied" ? await askNotion("notion", job, extra) : null;
    job.adding = false;
    if (answer) job.in_notion = ["added", "exists"].includes(answer.result);
    if (picked === job) showButtons(job);
    if (job.mark === "applied") showAnswer(job, undo, answer, waiting);
  });
}

function showAnswer(job, undo, answer, waiting) {
  if (!answer) {
    showToast(`${job.company} is in Applied but didn't get added to Notion. To try again, open it in the Applied tab and click Add to Notion`, undo);
    return;
  }
  if (answer.result === "added") {
    if (byId("toast-text").textContent === waiting) showToast(`${job.company} is in Applied and added to Notion`, undo);
    return;
  }
  const details = [answer.status, answer.date].filter(Boolean).join(", ");
  const row = `${answer.role || "a row with no role"}${details ? ` (${details})` : ""}`;
  const addAnyway = ["Add it anyway", () => addToNotion(job, undo, { add_anyway: true })];
  if (answer.result === "exists") {
    showToast(`${job.company} is already in Notion: ${row}`, undo, [addAnyway]);
  } else {
    const sameJob = ["Same job", () => addToNotion(job, undo, { same_job: true })];
    showToast(`Notion already has ${job.company}: ${row}. Is it the same job?`, undo, [sameJob, addAnyway]);
  }
}

function undoNotion(job) {
  inTurn(job, async () => {
    if (!job.in_notion) return;
    if (await askNotion("notion/undo", job)) job.in_notion = false;
    else showToast(`${job.company} is still in Notion because Notion didn't answer. Delete the row there`);
    if (picked === job) showButtons(job);
  });
}

async function giveReason(job, reason, undo) {
  if (!(await save(job, "no", reason, job.marked_at))) return;
  show(true);
  showToast(`Got it: ${reason.toLowerCase()}`, undo);
}

async function changeMine(add, remove, words) {
  const job = picked;
  const list = visibleJobs();
  if (!(await send("companies", { add, remove }))) return;
  mine = [...mine.filter((name) => !remove.includes(name)), ...add];
  showNext(job, list);
  showToast(words, async () => {
    if (!(await send("companies", { add: remove, remove: add }))) return;
    mine = [...mine.filter((name) => !add.includes(name)), ...remove];
    hideToast();
    if (job) showJob(job);
    show(true);
  });
}

function togglePicked() {
  const keys = picked.names.map(nameKey);
  const added = mine.filter((name) => keys.includes(nameKey(name)));
  if (added.length) changeMine([], added, `${picked.company} removed from My companies`);
  else changeMine([picked.company], [], `${picked.company} added to My companies`);
}

function addTyped(typed) {
  if (!typed) return;
  const key = nameKey(typed);
  if (mine.some((name) => nameKey(name) === key)) {
    showToast(`${typed} is already in My companies`);
    return;
  }
  const match = known.find((name) => name.toLowerCase() === typed.toLowerCase()) || known.find((name) => nameKey(name) === key);
  if (match) {
    changeMine([match], [], `${match} added to My companies`);
    return;
  }
  const addAnyway = () => changeMine([typed], [], `${typed} added. Its jobs will show up if its board gets added to your sync`);
  const similar = known.filter((name) => ` ${nameKey(name)} `.includes(` ${key} `)).slice(0, 3);
  if (!similar.length) {
    addAnyway();
    return;
  }
  const choices = similar.map((name) => [name, () => {
    if (mine.includes(name)) showToast(`${name} is already in My companies`);
    else changeMine([name], [], `${name} added to My companies`);
  }]);
  showToast(`Which ${typed}?`, null, [...choices, [`Just "${typed}"`, addAnyway]]);
}

function onSingleClick(id, action) {
  byId(id).addEventListener("click", (event) => {
    if (event.detail < 2) action();
  });
}

async function start() {
  for (let days = 1; days <= 30; days++) {
    byId("days").append(new Option(days === 1 ? "1 day" : `${days} days`, days, days === 7, days === 7));
  }
  try {
    const responses = await Promise.all([fetch("jobs"), fetch("companies")]);
    if (!responses.every((response) => response.ok)) throw new Error("Not loaded");
    jobs = await responses[0].json();
    ({ mine, known } = await responses[1].json());
  } catch {
    byId("list").replaceChildren(make("p", "message", "Your jobs didn't load. Look at the terminal for the error, then refresh this page."));
    return;
  }
  byId("search").addEventListener("input", () => show());
  byId("days").addEventListener("change", () => show());
  byId("area").addEventListener("change", (event) => {
    area = event.target.value;
    show();
  });
  for (const button of document.querySelectorAll("[data-tab]")) {
    button.addEventListener("click", () => {
      tab = button.dataset.tab;
      area = "All";
      hideToast();
      show();
    });
  }
  onSingleClick("apply", () => markPicked("applied", "moved to Applied"));
  onSingleClick("notion", () => {
    const job = picked;
    addToNotion(job, () => {
      hideToast();
      undoNotion(job);
    });
  });
  onSingleClick("save", () => markPicked("saved", "saved"));
  onSingleClick("skip", () => markPicked("no", "moved to Not interested"));
  onSingleClick("clear", () => markPicked("", picked.mark === "saved" ? "removed from Saved" : "moved back to New"));
  onSingleClick("connect", togglePicked);
  onSingleClick("undo", () => undoAction());
  byId("close").addEventListener("click", hideToast);
  show();
}

start();
