"""Fixed example for trying the complete export flow without a model."""

BRIEF = "Build a simple garden watering planner for a balcony"

PLAN = {
    "title": "Balcony garden",
    "files": [
        {"path": "index.html", "purpose": "A plant form and a watering schedule."},
        {"path": "style.css", "purpose": "A responsive layout for phones and larger screens."},
        {"path": "planner.js", "purpose": "Sort reminders, record watering and save plants locally."},
    ],
}

FILES = {
    "index.html": """<!doctype html>
<html lang="en-IE">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Balcony garden</title>
  <link rel="stylesheet" href="style.css">
  <script defer src="planner.js"></script>
</head>
<body>
<header>
  <div>
    <p id="today"></p>
    <h1>Balcony garden</h1>
    <p>Check the soil before you water. Skip a day if it's still damp.</p>
  </div>
  <svg aria-hidden="true" viewBox="0 0 220 145">
    <circle cx="158" cy="50" r="44" fill="#ffbf4f"/>
    <path d="M5 132h210" stroke="#164f3b" stroke-width="3"/>
    <g fill="#398264">
      <path d="M72 84Q14 79 15 36Q60 33 72 84M74 83Q66 27 113 27Q112 65 74 83"/>
      <path d="M163 105Q120 97 123 67Q155 66 163 105M163 104Q171 61 203 71Q202 97 163 104"/>
    </g>
    <path d="M73 80Q41 44 66 5Q98 25 73 80M163 105Q135 64 169 39Q186 69 163 105" fill="#164f3b"/>
    <path d="M37 78h72l-10 53H47zM136 99h54l-5 32h-44z" fill="#d26742"/>
    <path d="M33 78h80m19 21h62" stroke="#a34327" stroke-width="8"/>
  </svg>
</header>
<main>
  <form>
    <h2>Add a plant</h2>
    <label>Plant name
      <input id="plant" list="ideas" required maxlength="54" placeholder="Basil" autocomplete="off">
    </label>
    <datalist id="ideas">
      <option>Basil</option><option>Mint</option><option>Tomatoes</option>
      <option>Rosemary</option><option>Lavender</option>
    </datalist>
    <label>Days between checks
      <input id="interval" type="number" min="1" max="365" value="2" required>
    </label>
    <label>Last watered
      <input id="last" type="date" min="1900-01-01" required>
    </label>
    <button>Add to schedule</button>
    <small id="storage" role="status"></small>
  </form>
  <section>
    <h2>Watering schedule</h2>
    <p id="summary" aria-live="polite"></p>
    <ul></ul>
    <button id="undo" hidden>Undo last change</button>
  </section>
</main>
</body>
</html>
""",
    "style.css": """* {box-sizing:border-box}
body {margin:0 auto;width:min(960px,91%);padding:4vh 0;background:#f8f6ed;
  color:#164331;font:16px/1.5 system-ui,sans-serif}
header,li {display:flex;align-items:center;justify-content:space-between;gap:12px}
header {padding:24px 4%;background:#dfebd8;border-radius:22px;margin-bottom:32px}
h1,h2 {font:normal clamp(38px,6vw,68px)/1.12 Georgia,serif;letter-spacing:-.04em;margin:8px 0}
h2 {font-size:30px}
svg {width:24%;flex-shrink:0}
p,small {margin:0;color:#526650}
#today {font:bold 12px monospace;letter-spacing:.1em;text-transform:uppercase}
main {display:grid;grid-template-columns:300px 1fr;gap:5%;align-items:start}
form {background:white;border-radius:18px;padding:22px;display:grid;gap:16px}
label {font-size:14px;font-weight:600;min-width:0}
input,button {border:1px solid #bdcdbd;border-radius:9px;font:inherit;color:inherit;
  padding:10px 12px;min-height:44px;background:white}
input {display:block;width:100%;margin-top:5px;font:16px system-ui}
button {border:none;background:#175b43;color:white;cursor:pointer;font-weight:600;font-size:14px}
button:hover {filter:brightness(.92)}
button:disabled {background:#dfead7;color:#335636;cursor:default}
:focus-visible {outline:3px solid #b74c22;outline-offset:3px}
section,form {min-width:0}
ul {padding:0;margin:20px 0;list-style:none}
li {padding:18px 0;border-top:1px solid #c8d4c4;flex-wrap:wrap}
li div {flex:1 1 190px;overflow-wrap:anywhere}
strong,small {display:block}
strong {font-size:19px}
.due {color:#a03916;font-weight:bold}
.remove,#undo {background:transparent;color:#7a422d;text-decoration:underline}
#undo {padding-left:0}
@media (max-width:760px) {
  main {grid-template-columns:1fr;gap:24px}
  header {padding:20px;margin-bottom:18px}
  svg {width:28%}
  li div {flex-basis:100%}
}
@media (max-width:390px) {svg {display:none}}
""",
    "planner.js": """'use strict';
const get = id => document.getElementById(id);
const form = document.querySelector('form');
const list = document.querySelector('ul');
const plant = get('plant'), last = get('last'), interval = get('interval');
const key = 'balcony.plants.v1';

// Compare calendar dates as whole days, including across clock changes.
const day = 86400000;
function today() {
  const d = new Date();
  return Date.UTC(d.getFullYear(), d.getMonth(), d.getDate()) / day;
}
const iso = n => new Date(n * day).toISOString().slice(0, 10);
const format = n => new Date(n * day).toLocaleDateString('en-IE', {
  weekday:'short', day:'numeric', month:'short', year:'numeric', timeZone:'UTC'
});
const due = p => p.last + p.interval;
let plants = [], previous;
let persistent = true;
try {
  const saved = JSON.parse(localStorage.getItem(key) || '[]');
  if (!Array.isArray(saved) || !saved.every(p => p && typeof p.name === 'string'
      && p.name.trim() && p.name.length <= 54 && Number.isInteger(p.interval)
      && p.interval >= 1 && p.interval <= 365 && Number.isInteger(p.last)
      && p.last >= Date.parse(last.min) / day && p.last <= today())) throw Error();
  plants = saved;
} catch { persistent = false; }

function update(next, undo = false) {
  previous = undo ? undefined : plants;
  plants = next;
  if (persistent) {
    try { localStorage.setItem(key, JSON.stringify(plants)); }
    catch { persistent = false; }
  }
  render();
}

function element(tag, text) {
  const node = document.createElement(tag);
  node.textContent = text;
  return node;
}

function render() {
  const now = today();
  if (!last.value || last.value === last.max) last.value = iso(now);
  last.max = iso(now);
  get('today').textContent = format(now);
  get('storage').textContent = persistent
    ? 'Saved in this browser.' : 'Storage unavailable. Changes last only in this tab.';
  const count = plants.filter(p => due(p) <= now).length;
  get('summary').textContent = !plants.length ? 'Add your first plant to start planning.'
    : count ? count + ' to check today' : 'All caught up for today.';
  list.replaceChildren();
  for (const p of [...plants].sort((a,b) => due(a) - due(b))) {
    const row = document.createElement('li');
    const info = document.createElement('div');
    const gap = due(p) - now;
    const when = element('div', gap < 0 ? 'Overdue since ' + format(due(p))
      : gap === 0 ? 'Check today' : gap === 1 ? 'Check tomorrow' : 'Check ' + format(due(p)));
    if (gap <= 0) when.className = 'due';
    info.append(element('strong', p.name), when, element('small',
      'Watered ' + format(p.last) + ' · ' + (p.interval === 1 ? 'Daily' : 'Every ' + p.interval + ' days')));
    const water = element('button', p.last === now ? 'Watered today' : 'Mark watered');
    water.disabled = p.last === now;
    water.onclick = () => update(plants.map(x => x === p ? {...p, last:today()} : x));
    const remove = element('button', 'Remove');
    remove.className = 'remove';
    remove.setAttribute('aria-label', 'Remove ' + p.name);
    remove.onclick = () => update(plants.filter(x => x !== p));
    row.append(info, water, remove);
    list.append(row);
  }
  get('undo').hidden = !previous;
}

plant.oninput = () => plant.setCustomValidity('');
form.onsubmit = event => {
  event.preventDefault();
  const name = plant.value.trim();
  if (!name) {
    plant.setCustomValidity('Enter a plant name.');
    return plant.reportValidity();
  }
  update([...plants, {name, interval:interval.valueAsNumber, last:last.valueAsNumber / day}]);
  plant.value = '';
  last.value = iso(today());
  plant.focus();
};
get('undo').onclick = () => update(previous, true);
document.addEventListener('visibilitychange', () => { if (!document.hidden) render(); });
render();
""",
}
