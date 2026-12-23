const AREAS = ["NYC", "NYC commute", "SF Bay", "SoCal", "DC area", "Remote US", "Other US", "Unknown"];
const DAY = 24 * 60 * 60 * 1000;
const byId = (id) => document.getElementById(id);

let jobs = [];
let picked = null;
let area = "All";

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

function matching() {
  const words = byId("search").value.trim().toLowerCase();
  const oldest = new Date(Date.now() - Number(byId("days").value) * DAY).toISOString().slice(0, 10);
  return jobs.filter((job) => job.date >= oldest && `${job.company} ${job.title}`.toLowerCase().includes(words));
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
  row.append(text, make("span", "row-day", shortDate(job)));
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

function showJob(job) {
  const changed = job !== picked;
  picked = job;
  byId("job").hidden = !job;
  if (!job || !changed) return;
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

function show() {
  const found = matching();
  showAreas(found);
  byId("new-count").textContent = found.length;
  const groups = AREAS.filter((name) => area === "All" || area === name)
    .map((name) => [name, found.filter((job) => job.area === name)])
    .filter(([, list]) => list.length);
  const visible = groups.flatMap(([, list]) => list);
  showJob(visible.includes(picked) ? picked : visible[0] || null);
  const parts = groups.flatMap(([name, list]) => [makeHeading(name, list.length), ...list.map(makeRow)]);
  byId("list").replaceChildren(...(parts.length ? parts : [make("p", "message", "No jobs match. Try a different search, area or date range.")]));
  byId("list").scrollTop = 0;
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
  byId("search").addEventListener("input", show);
  byId("days").addEventListener("change", show);
  byId("area").addEventListener("change", (event) => {
    area = event.target.value;
    show();
  });
  show();
}

start();
