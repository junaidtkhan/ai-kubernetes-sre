// Replays a recording made by record.py. Everything shown, including the state of
// the 3D scene, is derived from the recorded pods, logs, tool results and report
// at the cursor's time.

const $ = (id) => document.getElementById(id);
const BUCKET = 10; // seconds
const CRANE_SECONDS = 6; // about as long as Kubernetes needed to replace the pod
const DEPLOYMENT = "checkout-service";
const EVIDENCE = /wrong-host|DATABASE_TIMEOUT_MS|statement timeout/i;
const BAD_LINE = /fail|error|refused/i;

let recording, failures, now, scene, playing = false, approved = false, frame, lastTick;

const escape = (text) =>
  String(text).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const clock = (seconds) => new Date(seconds * 1000).toISOString().slice(11, 19);
const shortPod = (name) => String(name).replace(/-[a-z0-9]+-[a-z0-9]+$/, "");
const between = (from, to) => Math.min(1, Math.max(0, (now - from) / (to - from)));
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
  const buckets = Array(count).fill(0);
  for (const [time] of failures) {
    buckets[Math.min(count - 1, Math.floor((time - recording.started) / BUCKET))]++;
  }

  const top = Math.max(...buckets) * 1.15;
  const x = (index) => ((index + 0.5) / count) * 1000;
  const y = (value) => 97 - (value / top) * 94;
  const line = buckets.map((value, index) => `${index ? "L" : "M"}${x(index).toFixed(1)},${y(value).toFixed(1)}`).join("");
  const at = (time) => ((time - recording.started) / length) * 1000;
  const marks = [
    ["Deploy", recording.broken],
    ["Agent starts", recording.investigation.started],
    ["Report", recording.investigation.finished],
  ];

  $("chart").innerHTML =
    marks.map(([, time]) => `<path class="mark" d="M${at(time)},0V100"/>`).join("") +
    `<path class="future" d="${line}"/>` +
    `<clipPath id="shown"><rect id="shown-rect" x="0" y="0" width="0" height="100"/></clipPath>` +
    `<g clip-path="url(#shown)"><path class="area" d="${line}L${x(count - 1)},100L${x(0)},100Z"/><path class="past" d="${line}"/></g>` +
    `<path class="cursor" id="cursor" d="M0,0V100"/>`;
  $("marks").innerHTML = marks
    .map(([label, time], index) => {
      const left = at(time) / 10;
      // The last label sits left of its line, so it stays inside on a phone.
      return index === marks.length - 1
        ? `<span style="right:${100 - left}%">${label}</span>`
        : `<span style="left:${left}%">${label}</span>`;
    })
    .join("");
}

function phase() {
  const { broken, investigation, rollback } = recording;
  if (now < broken) return ["Healthy", "good"];
  if (now < rollback.started || !approved) {
    return [now < investigation.started ? "Checkout is failing"
      : now < investigation.finished ? "The agent is investigating"
      : "Waiting for your approval", "fail"];
  }
  return now < rollback.finished ? ["Rolling back", "wait"] : ["Recovered", "good"];
}

function tone(pod) {
  if (["Terminating", "Pending", "ContainerCreating"].includes(pod.status)) return "wait";
  return pod.ready ? "good" : pod.status === "Running" ? "wait" : "fail";
}

function draw() {
  const { started, finished, broken, pods, logs, investigation, rollback } = recording;
  const position = ((now - started) / (finished - started)) * 1000;
  const reported = now >= investigation.finished;
  const waiting = reported && !approved;

  $("cursor").setAttribute("d", `M${position},0V100`);
  $("shown-rect").setAttribute("width", position);
  $("seek").value = position;
  $("seek").setAttribute("aria-valuetext", `${clock(now)} UTC, ${phase()[0]}`);
  $("clock").textContent = `${clock(now)} UTC`;
  const [label, color] = phase();
  if ($("phase").textContent !== label) $("phase").textContent = label;
  $("phase").className = `phase ${color}`;

  const { pods: current } = pods.findLast((sample) => sample.time <= now) || pods[0];
  $("pods").tBodies[0].innerHTML = current
    .map((pod) => `<tr><td>${escape(pod.name)}</td><td>${pod.ready ? "1/1" : "0/1"}</td><td class="${tone(pod)}">${escape(pod.status)}</td><td>${pod.restarts}</td></tr>`)
    .join("");

  let end = logs.findIndex(([time]) => time > now);
  if (end < 0) end = logs.length;
  $("logs").innerHTML = logs.slice(Math.max(0, end - 9), end)
    .map(([time, pod, line]) =>
      `<li class="${BAD_LINE.test(line) ? "bad" : ""}"><time>${clock(time)}</time> ${escape(shortPod(pod).replace("checkout-", ""))}: ${escape(clip(line, 130))}</li>`)
    .join("") || "<li>Nothing was logged yet.</li>";

  const [change] = rollback.changes;
  const caption = now >= rollback.finished && approved
    ? "The earlier version is back, and checkout works again."
    : `<code>${escape(change.field.split(".").pop())}</code> was changed from <code>${escape(change.after)}</code> to <code>${escape(change.before)}</code>. The agent is not told this.`;
  if ($("caption").innerHTML !== caption) $("caption").innerHTML = caption;

  drawSteps(investigation);

  $("after").hidden = !reported;
  $("approval").hidden = !reported || now >= rollback.finished;
  $("caption").hidden = !$("approval").hidden; // the terminal shows the same change
  if (reported) drawDecision(rollback);

  $("incident").dataset.view = now < broken ? "intro" : "replay";
  $("play").textContent = playing ? "Pause"
    : now >= finished ? "Play again"
    : now < broken ? "Break the service"
    : waiting ? "Waiting for you"
    : "Continue";
  $("play").disabled = waiting;

  drawScene(current, waiting);
}

function drawScene(pods, waiting) {
  const { broken, investigation, rollback } = recording;
  const state = { pods: {}, waiting, target: null, shift: -0.1 }; // left of the agent's panel

  for (const pod of pods) {
    if (pod.status !== "Terminating") state.pods[pod.app] = { tone: tone(pod), restarts: pod.restarts };
    const text = pod.restarts ? `${pod.status}, ${pod.restarts} ${pod.restarts === 1 ? "restart" : "restarts"}` : pod.status;
    const label = document.querySelector(`[data-label="${pod.app}"]`);
    label.className = `label ${tone(pod)}`;
    label.innerHTML = `<b>${escape(pod.app)}</b><span> ${escape(text)}</span>`;
  }
  if (!scene) return;

  // A refused connection fails at the service. An HTTP 500 comes from the
  // service, after its database query was cancelled.
  const recent = failures.findLast(([time]) => time <= now);
  state.failing = recent && now - recent[0] < 5 && (/HTTP Error 500/.test(recent[1]) ? "database" : "service");

  const undo = approved ? between(rollback.started, rollback.started + CRANE_SECONDS) : 0;
  state.load = between(broken, broken + CRANE_SECONDS) * (1 - undo);

  const dawn = approved ? between(rollback.started + CRANE_SECONDS, rollback.finished) : 0;
  state.mood = between(broken, broken + 25) + dawn;

  state.agent = now >= investigation.started && now < rollback.finished ? "on" : "off";
  const step = investigation.steps.findLast(({ time }) => time <= now);
  const name = now >= investigation.finished ? DEPLOYMENT
    : step?.arguments.deployment_name || shortPod(step?.arguments.pod_name || "");
  if (state.pods[name]) state.target = name;

  state.view = now < broken ? "intro" : waiting || (undo > 0 && undo < 1) ? "decide" : "replay";
  if (state.view === "intro") state.shift = 0.19;
  if (state.view === "decide") state.shift = 0.075; // between the card and the agent
  scene.update(state);
}

function drawSteps({ started, finished, steps }) {
  const shown = steps.filter((step) => step.time <= now).length;
  $("agent-state").textContent = now < started ? "Not started. Soon it is asked: “Users report that checkout fails.”"
    : now < finished ? `${shown} ${shown === 1 ? "tool call" : "tool calls"} so far. The model is deciding what to check next.`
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
  if ($("terminal").textContent !== shown) {
    $("terminal").textContent = shown;
    $("terminal").scrollTop = approved ? $("terminal").scrollHeight : 0;
  }
  $("approve").hidden = approved;
  if (approved && answer) $("answer-note").textContent = "";
}

// ---- Playing ----

/** The chosen speed, but slow enough to see the crane work. */
function rate() {
  const chosen = Number($("speed").value);
  const moving = [recording.broken, recording.rollback.started].some((start) => now >= start && now < start + CRANE_SECONDS);
  return moving ? Math.min(chosen, 2) : chosen;
}

function tick(time) {
  if (!playing) return;
  now += ((time - lastTick) / 1000) * rate();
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

/** The working and the harmful revision, as the rollback command printed them. */
function revisions() {
  const [, harmful, working] = recording.rollback.output.match(/revision (\d+) -> (\d+)/);
  return [working, harmful];
}

const loaded = {};
let wanted;
async function load(name) {
  wanted = name;
  playing = false;
  for (const button of document.querySelectorAll("[data-incident]")) {
    button.setAttribute("aria-checked", button.dataset.incident === name);
  }
  $("play").disabled = $("seek").disabled = true; // until its recording is here
  loaded[name] ??= await (await fetch(`data/${name}.json`)).json();
  if (wanted !== name) return; // another incident was chosen meanwhile
  recording = loaded[name];
  $("seek").disabled = false;
  const date = new Date(recording.recorded_at).toLocaleDateString("en-GB", { day: "numeric", month: "long", year: "numeric" });
  $("recorded").textContent = `Recorded on ${date} with ${recording.model}.`;
  $("report").innerHTML = renderMarkdown(recording.investigation.report);
  $("checked").innerHTML = CHECKED[name];
  failures = recording.logs
    .filter(([, pod, line]) => shortPod(pod) === "checkout-traffic" && BAD_LINE.test(line))
    .map(([time, , line]) => [time, line]);
  setUpChart();
  scene?.setVersions(...revisions());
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
    scrollTo({ top: 0 });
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
  $("view").scrollIntoView({ block: "center" });
  play();
});
for (const button of document.querySelectorAll("[data-incident]")) {
  button.addEventListener("click", () => choose(button.dataset.incident));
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

function choose(name) {
  load(name).catch(() => {
    $("incident").dataset.view = "replay";
    $("phase").textContent = "Nothing to replay";
    $("caption").textContent = "The recording could not be loaded. Reload the page to try again.";
  });
}
choose("crash_loop");

// The page also works without the 3D scene, for example when WebGL is turned off.
async function startScene() {
  const { createScene } = await import("./scene.js");
  const labels = Object.fromEntries([...document.querySelectorAll("[data-label]")].map((label) => [label.dataset.label, label]));
  scene = await createScene($("incident"), $("scene"), labels);
  if (recording) {
    scene.setVersions(...revisions());
    draw();
  }
  $("view").classList.add("ready");
}
startScene().catch((error) => console.warn("The 3D scene could not start.", error));
