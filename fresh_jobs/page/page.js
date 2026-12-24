const AREAS = ["NYC", "NYC commute", "SF Bay", "SoCal", "DC area", "Remote US", "Other US", "Unknown"];
const REASONS = ["Wrong kind of work", "Wrong place", "Too senior"];
const DAY = 24 * 60 * 60 * 1000;
const byId = (id) => document.getElementById(id);

let jobs = [];
let picked = null;
let area = "All";
let tab = "new";
let saving = false;
let lastChange = null;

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

function inTab(job, name) {
  return name === "new" ? job.listed && ["", "saved"].includes(job.mark) : job.mark === name;
}

function matching(name) {
  const words = byId("search").value.trim().toLowerCase();
  const oldest = new Date(Date.now() - Number(byId("days").value) * DAY).toISOString().slice(0, 10);
  return jobs.filter((job) => inTab(job, name) && (name !== "new" || job.date >= oldest) && `${job.company} ${job.title}`.toLowerCase().includes(words));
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
  text.append(make("span", "row-title", job.title), make("span", "row-company", job.company), make("span", "row-place", job.place));
  if (job.repost) text.append(make("span", "repost", job.repost));
  if (tab === "no" && job.reason) text.append(make("span", "row-reason", job.reason));
  const day = make("span", "row-day", shortDate(job));
  if (tab === "new" && job.mark === "saved") day.append(make("strong", "", "Saved"));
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
  byId("save").hidden = job.mark === "saved";
  byId("skip").hidden = job.mark === "no";
  byId("clear").hidden = !job.mark;
  byId("clear").textContent = job.mark === "saved" ? "Unsave" : "Move back to New";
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
  byId("when").textContent = `Posted ${shortDate(job)}, ${ago === 0 ? "today" : ago === 1 ? "1 day ago" : `${ago} days ago`}`;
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

function emptyMessage() {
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
  byId("list").replaceChildren(...(tab === "no" ? makeTally() : []), ...parts);
  byId("list").scrollTop = scroll;
}

function showToast(text, reasonsFor = null, canUndo = true) {
  byId("toast-text").textContent = text;
  byId("reasons").replaceChildren(...(reasonsFor ? REASONS : []).map((reason) => {
    const button = make("button", "button", reason);
    button.addEventListener("click", () => giveReason(reasonsFor, reason));
    return button;
  }));
  byId("undo").hidden = !canUndo;
  byId("toast").hidden = false;
}

function hideToast() {
  byId("toast").hidden = true;
}

async function save(job, mark, reason = "", markedAt = "") {
  if (saving) return false;
  saving = true;
  try {
    const response = await fetch("mark", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ keys: job.keys, mark, reason, marked_at: markedAt }),
    });
    if (!response.ok) throw new Error(response.status);
    const saved = await response.json();
    Object.assign(job, { mark, reason, marked_at: saved.marked_at });
    return true;
  } catch {
    showToast("That didn't save. Check that the terminal is still running, then try again.", null, false);
    return false;
  } finally {
    saving = false;
  }
}

async function markPicked(mark, words) {
  const job = picked;
  const before = { job, tab, mark: job.mark, reason: job.reason, markedAt: job.marked_at };
  const list = visibleJobs();
  const at = list.indexOf(job);
  if (!(await save(job, mark))) return;
  lastChange = before;
  if (picked === job && !inTab(job, tab)) showJob(list[at + 1] || list[at - 1] || null);
  show(true);
  showToast(mark === "no" ? `${job.company} ${words}. Why?` : `${job.company} ${words}`, mark === "no" ? job : null);
}

async function giveReason(job, reason) {
  if (!(await save(job, "no", reason, job.marked_at))) return;
  show(true);
  showToast(`Got it: ${reason.toLowerCase()}`);
}

async function undo() {
  const { job, mark, reason, markedAt } = lastChange;
  if (!(await save(job, mark, reason, markedAt))) return;
  hideToast();
  tab = lastChange.tab;
  showJob(job);
  show(true);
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
    const response = await fetch("jobs");
    if (!response.ok) throw new Error(response.status);
    jobs = await response.json();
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
  onSingleClick("save", () => markPicked("saved", "saved"));
  onSingleClick("skip", () => markPicked("no", "moved to Not interested"));
  onSingleClick("clear", () => markPicked("", picked.mark === "saved" ? "removed from Saved" : "moved back to New"));
  onSingleClick("undo", undo);
  byId("close").addEventListener("click", hideToast);
  show();
}

start();
