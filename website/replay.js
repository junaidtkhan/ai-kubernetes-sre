// Replays a recording made by record.py. Everything shown is derived from the
// recorded pods, logs, tool results and report at the cursor's time.

const $ = (id) => document.getElementById(id);
const BUCKET = 10; // seconds
const DEPLOYMENT = "checkout-service";
const EVIDENCE = /wrong-host|DATABASE_TIMEOUT_MS|statement timeout/i;
const BAD_LINE = /fail|error|refused/i;

let recording, buckets, now, playing = false, approved = false, frame, lastTick;

const escape = (text) =>
  String(text).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const clock = (seconds) => new Date(seconds * 1000).toISOString().slice(11, 19);
const shortPod = (name) => String(name).replace(/-[a-z0-9]+-[a-z0-9]+$/, "");
const clip = (text, length = 170) => (text.length > length ? text.slice(0, length) + "…" : text);

// ---- What each tool found, in one line, taken from its real result ----

const summaries = {
  get_pods({ items }) {
    const failing = items.filter((pod) => !pod.ready);
    return failing.length
      ? failing.map((pod) => `${pod.deployment} is not ready, with ${pod.restarts} restarts`).join("; ")
      : `All ${items.length} pods are ready`;
  },
  describe_pod({ name, containers }) {
    const [container] = containers;
    const last = container.last_terminated;
    const state = container.waiting_reason || (container.ready ? "ready" : "not ready");
    return `${shortPod(name)}: ${state}` + (last ? `; last run ended with ${last.reason}, exit code ${last.exit_code}` : "");
  },
  get_events({ items }) {
    const warnings = items.filter((event) => event.type !== "Normal");
    return warnings.length
      ? warnings.slice(0, 2).map((event) => `${event.count}× ${event.reason}: ${event.message}`).join("; ")
      : "No warnings";
  },
  get_deployment({ name, containers, ready_replicas, replicas }) {
    const env = containers.flatMap((container) => container.env).map((item) => `${item.name}=${item.value}`);
    return `${name}: ${ready_replicas} of ${replicas} ready. ${env.join(", ")}`;
  },
  get_deployment_history({ name, revisions }) {
    const [latest] = revisions;
    const changes = latest?.changes_from_previous;
    if (!changes) return `${name}: no earlier version stored`;
    if (!changes.length) return `${name}: restarted only, no setting changed`;
    return `Revision ${latest.revision} changed ` +
      changes.map((change) => `${change.field.split(".").pop()} from ${change.before} to ${change.after}`).join("; ");
  },
  get_services: ({ items }) => items.map((item) => `${item.name}:${item.ports[0]?.port}`).join(", "),
  get_endpoints: ({ items }) =>
    items.map((item) => `${item.name}: ${item.addresses.length || "no"} ready ${item.addresses.length === 1 ? "address" : "addresses"}`).join(", "),
  query_metrics({ series, unit, metric }) {
    if (!series.items.length) return `No ${metric} data recorded`;
    return series.items.slice(0, 3)
      .map((item) => `${shortPod(item.pod)}: now ${item.last}, highest ${item.max} (${unit})`).join("; ");
  },
  query_logs({ groups }) {
    if (!groups.length) return "Nothing matched";
    const best = groups.filter((group) => EVIDENCE.test(group.line));
    return (best.length ? best : groups).slice(-1)
      .map((group) => `${group.count}× ${shortPod(group.pod)}: ${group.line}`).join("; ") +
      (groups.length > 1 ? ` (and ${groups.length - 1} other kinds of line)` : "");
  },
  get_pod_logs({ result }) {
    const lines = result.trim().split("\n");
    return lines.findLast((line) => EVIDENCE.test(line)) || lines.findLast((line) => BAD_LINE.test(line)) || lines.at(-1);
  },
};

function describeStep({ tool, result }) {
  let value;
  try {
    value = JSON.parse(result);
  } catch {
    return clip(result);
  }
  if (value.error) return `Error: ${clip(value.details.join(" "), 260)}`;
  return clip(summaries[tool](value), 260);
}

// ---- Report: the small part of Markdown that the model uses ----

function renderMarkdown(source) {
  const inline = (text) =>
    escape(text).replace(/`([^`]+)`/g, "<code>$1</code>").replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  const html = [];
  let list = null;
  let code = null;
  const closeList = () => { if (list) html.push(`</${list}>`); list = null; };
  const cells = (line, tag) =>
    `<tr>${line.trim().replace(/^\||\|$/g, "").split("|").map((cell) => `<${tag}>${inline(cell.trim())}</${tag}>`).join("")}</tr>`;

  for (const line of source.split("\n")) {
    if (line.trim().startsWith("```")) {
      closeList();
      if (code) html.push(`<pre>${escape(code.join("\n"))}</pre>`);
      code = code ? null : [];
      continue;
    }
    if (code) { code.push(line); continue; }

    if (line.trim().startsWith("|")) {
      if (/^[\s|:-]+$/.test(line)) continue;
      if (list !== "table") { closeList(); html.push("<table>"); list = "table"; html.push(cells(line, "th")); }
      else html.push(cells(line, "td"));
      continue;
    }

    const heading = line.match(/^#+\s+(.*)/);
    const item = line.match(/^\s*(?:([-*])|\d+\.)\s+(.*)/);
    if (heading) {
      closeList();
      html.push(`<h5>${inline(heading[1])}</h5>`);
    } else if (item) {
      const kind = item[1] ? "ul" : "ol";
      if (list !== kind) { closeList(); html.push(`<${kind}>`); list = kind; }
      html.push(`<li>${inline(item[2])}</li>`);
    } else if (line.trim() && line.trim() !== "---") {
      closeList();
      html.push(`<p>${inline(line)}</p>`);
    }
  }
  closeList();
  return html.join("");
}

// ---- Drawing ----

function setUpChart() {
  const length = recording.finished - recording.started;
  const count = Math.ceil(length / BUCKET);
  buckets = Array(count).fill(0);
  for (const [time, pod, line] of recording.logs) {
    if (shortPod(pod) === "checkout-traffic" && BAD_LINE.test(line)) {
      buckets[Math.min(count - 1, Math.floor((time - recording.started) / BUCKET))]++;
    }
  }

  const top = Math.max(...buckets) * 1.15;
  const x = (index) => ((index + 0.5) / count) * 1000;
  const y = (value) => 146 - (value / top) * 140;
  const line = buckets.map((value, index) => `${index ? "L" : "M"}${x(index).toFixed(1)},${y(value).toFixed(1)}`).join("");
  const at = (time) => ((time - recording.started) / length) * 1000;
  const marks = [
    ["Change deployed", recording.broken],
    ["Agent starts", recording.investigation.started],
    ["Report", recording.investigation.finished],
  ];

  $("chart").innerHTML =
    [0.25, 0.5, 0.75].map((part) => `<path class="grid" d="M0,${150 * part}H1000"/>`).join("") +
    marks.map(([, time]) => `<path class="mark" d="M${at(time)},0V150"/>`).join("") +
    `<path class="future" d="${line}"/>` +
    `<clipPath id="shown"><rect id="shown-rect" x="0" y="0" width="0" height="150"/></clipPath>` +
    `<g clip-path="url(#shown)"><path class="area" d="${line}L${x(count - 1)},150L${x(0)},150Z"/><path class="past" d="${line}"/></g>` +
    `<path class="cursor" id="cursor" d="M0,0V150"/>`;
  $("marks").innerHTML = marks
    .map(([label, time], index) => {
      const left = at(time) / 10;
      // The last label sits left of its line, so it stays inside on a phone.
      return index === marks.length - 1
        ? `<span style="right:${100 - left}%;padding-right:0.3rem">${label}</span>`
        : `<span style="left:${left}%">${label}</span>`;
    })
    .join("");
}

function phase() {
  const { broken, investigation, rollback } = recording;
  if (now < broken) return ["Healthy", "good"];
  if (now < rollback.started || !approved) {
    return [now < investigation.started ? "Failing"
      : now < investigation.finished ? "Failing, the agent is investigating"
      : "Failing, waiting for your approval", "fail"];
  }
  return now < rollback.finished ? ["Rolling back", "fail"] : ["Recovered", "good"];
}

function draw() {
  const { started, finished, broken, pods, logs, investigation, rollback } = recording;
  const position = ((now - started) / (finished - started)) * 1000;

  $("cursor").setAttribute("d", `M${position},0V150`);
  $("shown-rect").setAttribute("width", position);
  $("seek").value = position;
  $("seek").setAttribute("aria-valuetext", `${clock(now)} UTC, ${phase()[0]}`);
  $("clock").textContent = `${clock(now)} UTC`;
  const [label, tone] = phase();
  if ($("phase").textContent !== label) $("phase").textContent = label;
  $("phase").className = `phase ${tone}`;

  const { pods: current } = pods.findLast((sample) => sample.time <= now) || pods[0];
  $("pods").tBodies[0].innerHTML = current
    .map((pod) => {
      const waiting = ["Terminating", "Pending", "ContainerCreating"].includes(pod.status);
      const color = waiting ? "wait" : pod.ready ? "good" : pod.status === "Running" ? "wait" : "fail";
      return `<tr><td>${escape(pod.name)}</td><td>${pod.ready ? "1/1" : "0/1"}</td><td class="${color}">${escape(pod.status)}</td><td>${pod.restarts}</td></tr>`;
    })
    .join("");

  let end = logs.findIndex(([time]) => time > now);
  if (end < 0) end = logs.length;
  $("logs").innerHTML = logs.slice(Math.max(0, end - 9), end)
    .map(([time, pod, line]) =>
      `<li class="${BAD_LINE.test(line) ? "bad" : ""}"><time>${clock(time)}</time> ${escape(shortPod(pod).replace("checkout-", ""))}: ${escape(clip(line, 130))}</li>`)
    .join("");

  const [change] = rollback.changes;
  $("change").hidden = now < broken;
  $("change").innerHTML = `<strong>What was deployed:</strong> <code>${escape(change.field.split(".").pop())}</code> changed from <code>${escape(change.after)}</code> to <code>${escape(change.before)}</code>. The agent is not told this.`;

  drawSteps(investigation);

  const reported = now >= investigation.finished;
  $("after").hidden = !reported;
  if (reported) drawDecision(rollback);

  const over = now >= finished;
  $("play").textContent = playing ? "Pause"
    : over ? "Play again"
    : now < broken ? "Break the service"
    : reported && !approved ? "Waiting for your approval"
    : "Continue";
  $("play").disabled = reported && !approved;
}

function drawSteps({ started, finished, steps }) {
  const shown = steps.filter((step) => step.time <= now).length;
  $("agent-state").textContent = now < started ? "Not started. It will be asked: “Users report that checkout fails.”"
    : now < finished ? `${shown} tool calls so far. The model is deciding what to check next.`
    : `Finished after ${Math.round(finished - started)} seconds and ${steps.length} tool calls.`;

  const list = $("steps");
  if (list.childElementCount === shown) return;
  list.innerHTML = steps.slice(0, shown)
    .map((step) => {
      const found = describeStep(step);
      const details = Object.entries(step.arguments).filter(([key]) => key !== "namespace")
        .map(([key, value]) => `${key}=${value}`).join(", ");
      let raw = step.result;
      try { raw = JSON.stringify(JSON.parse(raw), null, 2); } catch { /* plain text */ }
      return `<li class="${EVIDENCE.test(found) ? "key" : ""}">
        <div class="call">${escape(step.tool)} <span>${escape(details)}</span></div>
        <div class="found">${escape(found)}</div>
        <details><summary>Full result</summary><pre tabindex="0">${escape(raw)}</pre></details></li>`;
    })
    .join("");
  list.scrollTop = list.scrollHeight;
}

function drawDecision({ started, finished, output }) {
  const prompt = output.indexOf('Type "');
  const answer = output.indexOf("\n", prompt) + 1;
  const done = output.indexOf("Done:");
  const shown = !approved || now < started ? output.slice(0, prompt)
    : now < finished ? output.slice(0, done)
    : output;
  if ($("terminal").textContent !== shown) $("terminal").textContent = shown;
  $("approve").hidden = approved;
  if (approved && answer) $("answer-note").textContent = "";
}

// ---- Playing ----

function tick(time) {
  if (!playing) return;
  now += ((time - lastTick) / 1000) * Number($("speed").value);
  lastTick = time;

  if (now >= recording.investigation.finished && !approved) {
    now = recording.investigation.finished;
    playing = false;
  } else if (now >= recording.finished) {
    now = recording.finished;
    playing = false;
  }
  draw();
  if (playing) frame = requestAnimationFrame(tick);
}

function play() {
  cancelAnimationFrame(frame);
  playing = true;
  lastTick = performance.now();
  draw();
  frame = requestAnimationFrame(tick);
}

function reset() {
  playing = false;
  approved = false;
  now = (recording.started + recording.broken) / 2;
  $("answer").value = "";
  $("answer-note").textContent = "";
  $("steps").innerHTML = "";
  draw();
}

const loaded = {};
async function load(name) {
  playing = false;
  loaded[name] ??= await (await fetch(`data/${name}.json`)).json();
  recording = loaded[name];
  for (const button of document.querySelectorAll("[data-incident]")) {
    button.setAttribute("aria-checked", button.dataset.incident === name);
  }
  const date = new Date(recording.recorded_at).toLocaleDateString("en-GB", { day: "numeric", month: "long", year: "numeric" });
  $("recorded").textContent = `Recorded on ${date} with ${recording.model}.`;
  $("report").innerHTML = renderMarkdown(recording.investigation.report);
  $("checked").innerHTML = CHECKED[name];
  setUpChart();
  reset();
}

// Not generated: written after comparing each report with its evidence.
const CHECKED = {
  crash_loop: "<strong>Checked against the evidence:</strong> the cause, the time of the change and the suggested rollback are right. One detail is wrong. The report gives the time of the change as the time of the first failure, which came one second later.",
  failing_requests: "<strong>Checked against the evidence:</strong> the cause, the time of the change and the suggested rollback are right. One detail is wrong. The report says that the client cancelled the queries. Postgres cancelled them, because checkout set the 20 ms limit.",
};

$("play").addEventListener("click", () => {
  if (playing) { playing = false; draw(); return; }
  if (now >= recording.finished) reset();
  if (now < recording.broken) {
    now = recording.broken;
    $("recorder").scrollIntoView(); // so that both panels are visible
  }
  play();
});
$("restart").addEventListener("click", reset);
$("seek").addEventListener("input", (event) => {
  playing = false;
  now = recording.started + (event.target.value / 1000) * (recording.finished - recording.started);
  approved = now >= recording.rollback.started;
  draw();
});
$("approve").addEventListener("submit", (event) => {
  event.preventDefault();
  if ($("answer").value.trim() !== DEPLOYMENT) {
    $("answer-note").textContent = "Cancelled. Nothing was changed, and checkout still fails.";
    return;
  }
  approved = true;
  now = recording.rollback.started;
  play();
});
for (const button of document.querySelectorAll("[data-incident]")) {
  button.addEventListener("click", () => load(button.dataset.incident));
}

for (const block of document.querySelectorAll(".install pre")) {
  const box = document.createElement("div");
  box.className = "copy";
  block.replaceWith(box);
  const button = document.createElement("button");
  button.type = "button";
  button.textContent = "Copy";
  button.addEventListener("click", async () => {
    await navigator.clipboard.writeText(block.textContent);
    button.textContent = "Copied";
    setTimeout(() => { button.textContent = "Copy"; }, 1500);
  });
  box.append(block, button);
}

load("crash_loop").catch(() => {
  $("agent-state").textContent = "The recording could not be loaded. Reload the page to try again.";
});
