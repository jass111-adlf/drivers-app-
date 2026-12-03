const panel = document.querySelector("#today-panel");
const rows = document.querySelector("#queue-rows");
const alert = document.querySelector("#driver-alert");
const warning = document.querySelector("#sync-notice");
const badge = document.querySelector("#upload-badge");
const retry = document.querySelector("#retry-uploads");
const uploadSummary = document.querySelector("#queue-summary");
const storageStatus = document.querySelector("#queue-storage");

export function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

export function showAlert(message, tone = "neutral", signIn = false) {
  alert.hidden = !message;
  alert.className = "notice notice-" + tone;
  alert.replaceChildren(document.createTextNode(message || ""));
  if (signIn) {
    const link = element("a", "text-link inline-link", "Sign in");
    link.href = "/login/";
    alert.append(link);
  }
}

function formatDate(date) {
  return new Intl.DateTimeFormat(undefined, {
    weekday: "long", month: "long", day: "numeric", timeZone: "UTC",
  }).format(new Date(date + "T12:00:00Z"));
}

function camera(target, capture, disabled) {
  const label = element("label", "button secondary camera-button", "Add photo");
  const input = element("input", "sr-only");
  input.type = "file";
  input.accept = "image/*";
  input.setAttribute("capture", "environment");
  input.setAttribute("aria-label", "Add photo for " + target.label);
  input.disabled = disabled;
  if (disabled) label.classList.add("disabled");
  input.addEventListener("change", () => {
    const [file] = input.files;
    if (file) capture(file, target);
    input.value = "";
  });
  label.append(input);
  return label;
}

function matchesTarget(photo, target) {
  return photo.kind === target.kind && (photo.kind === "delivery"
    ? photo.stop === target.stop
    : photo.shift === target.shift && photo.revision === target.revision);
}

function hasPendingProof(captures, shift, route) {
  const dropIds = new Set(route.stops.map((stop) => stop.id));
  return captures.some((photo) => photo.kind === "delivery" ? dropIds.has(photo.stop)
    : photo.shift === shift.id && photo.revision === shift.inspection_revision);
}

function renderTarget(context, shift, kind, counts, stop, route, captureAllowed) {
  const {report, captures, capture, busy} = context;
  const name = stop ? "Drop " + String(stop.position).padStart(2, "0") : kind === "start" ? "Start inspection" : "End inspection";
  const target = {
    shift: shift.id, date: shift.date, expiresAt: shift.expires_at,
    kind, label: name, stop: stop?.id ?? null, route: route?.id ?? null,
    revision: stop ? 0 : shift.inspection_revision,
  };
  const queued = captures.filter((photo) => matchesTarget(photo, target)).length;
  const complete = counts.verified >= report.required[kind] && !counts.missing;
  const section = element(stop ? "div" : "section", stop ? "driver-stop" : "panel driver-inspection");
  const text = element("div", "capture-text");
  text.append(element(stop ? "h3" : "h2", "", name));
  const requirements = counts.verified + "/" + report.required[kind] + " required verified";
  const status = queued ? " · " + queued + " on this device" : counts.failed ? " · Upload failed" : counts.pending ? " · Pending at server" : "";
  text.append(element("p", complete ? "good-text" : "muted", requirements + status));
  if (counts.missing) text.append(element("p", "danger-text", "Evidence needs to be captured again."));
  section.append(text);
  if (captureAllowed && counts.verified + queued < report.maximum[kind]) {
    section.append(camera(target, capture, busy));
  } else if (complete) {
    section.append(element("span", "pill submitted", "Verified"));
  }
  return section;
}

function renderRoute(context, shift, route, opened) {
  const routePanel = element("article", "panel driver-route");
  const heading = element("div", "driver-route-header");
  const title = element("div");
  title.append(element("h2", "", route.name), element("p", "muted", route.complete + " of " + route.total + " drops verified"));
  const routeStatus = route.submitted ? "Submitted" : route.ready ? "Ready to submit" : "Open";
  heading.append(title, element("span", "pill " + route.status, routeStatus));
  routePanel.append(heading);
  if (route.instructions) routePanel.append(element("p", "driver-instructions", route.instructions));
  const details = element("details", "driver-details");
  details.dataset.route = String(route.id);
  details.open = opened.has(String(route.id)) || (!opened.has("initialised") && !route.submitted);
  const summary = element("summary");
  summary.append(element("strong", "", "Delivery drops"), element("span", "muted", route.total + " assigned"));
  details.append(summary);
  for (const stop of route.stops) {
    details.append(renderTarget(context, shift, "delivery", stop, stop, route, !route.submitted && context.canCapture));
  }
  routePanel.append(details);
  if (!route.submitted) {
    const footer = element("div", "driver-route-footer");
    const routePending = hasPendingProof(context.captures, shift, route);
    const submit = element("button", "button primary", "Submit route");
    submit.type = "button";
    submit.disabled = !context.live || !route.ready || routePending || context.busy;
    submit.addEventListener("click", () => context.submit(route));
    const guidance = routePending ? "Verify the queued photos before submitting."
      : !context.live ? "Connect to the internet to submit."
      : !route.ready ? "Complete both inspections and the required delivery photos."
      : "";
    if (guidance) footer.append(element("small", "", guidance));
    footer.append(submit);
    routePanel.append(footer);
  }
  return routePanel;
}

function dayStatus(report, live, captures) {
  const handlesPending = report.assignments.some((shift) => shift.date === report.date
    && shift.routes.some((route) => hasPendingProof(captures, shift, route)));
  if (!live) return ["Offline", "Connect to the internet to verify your uploads.", "ready"];
  if (handlesPending) return ["Uploads pending", "Keep the app open and connect to the internet to sync your photos.", "ready"];
  const statuses = {
    complete: ["Day complete", "All routes are submitted and photo storage is verified.", "submitted"],
    ready: ["Ready to submit", "Your required photos are verified. Submit your routes.", "ready"],
    incomplete: ["Day in progress", "Complete outstanding stops and inspections, then connect to sync.", "in-progress"],
    "storage-missing": ["Evidence unavailable", "Ask an administrator to reopen the affected route.", "problem"],
    "verification-unavailable": ["Verification unavailable", "Refresh when connected to check the server again.", "problem"],
    "no-assignment": ["No assignment today", "Contact your dispatcher if you expected a route.", "scheduled"],
  };
  return statuses[report.status] || statuses.incomplete;
}

export function renderDay(context) {
  const {report, captures, live} = context;
  if (!report) {
    panel.replaceChildren();
    return;
  }
  const openDetails = new Set(Array.from(panel.querySelectorAll("details[open]"), (detail) => detail.dataset.route));
  if (panel.querySelector("details")) openDetails.add("initialised");
  const contents = document.createDocumentFragment();
  const [label, guidance, tone] = dayStatus(report, live, captures);
  const current = report.assignments.filter((shift) => shift.date === report.date);
  const hero = element("header", "driver-hero");
  const title = current.length === 1 ? current[0].van : "Today’s assignments";
  hero.append(element("p", "driver-date", formatDate(report.date)), element("h1", "", title));
  if (current.length) {
    const drops = current.flatMap((shift) => shift.routes).reduce((total, route) => total + route.total, 0);
    const vehicle = current.length === 1 ? current[0].registration : current.length + " vans";
    hero.append(element("p", "driver-van-meta", vehicle + " · " + drops + " assigned drops"));
  }
  const daySummary = element("div", "day-summary");
  daySummary.append(element("span", "pill " + tone, label), element("p", "", guidance));
  hero.append(daySummary);
  contents.append(hero);

  for (const shift of report.assignments) {
    const group = element("section", "driver-assignment");
    const canCapture = context.canCapture && new Date(shift.expires_at) > new Date();
    const captureInspection = canCapture && shift.routes.some((route) => !route.submitted);
    if (shift.date !== report.date) {
      group.append(element("h2", "earlier-heading", formatDate(shift.date) + " · " + shift.van));
    } else if (current.length > 1) {
      group.append(element("h2", "earlier-heading", shift.van + " · " + shift.registration));
    }
    group.append(renderTarget(context, shift, "start", shift.start, null, null, captureInspection));
    for (const route of shift.routes) group.append(renderRoute({...context, canCapture}, shift, route, openDetails));
    group.append(renderTarget(context, shift, "end", shift.end, null, null, captureInspection));
    contents.append(group);
  }
  panel.replaceChildren(contents);
}

export function renderQueue(captures, {isSaving, isSyncing, progress, persistence}) {
  const count = captures.length;
  uploadSummary.textContent = count ? count + (count === 1 ? " photo" : " photos") + " on this device awaiting verification."
    : "No photos awaiting verification.";
  badge.hidden = !count;
  badge.textContent = String(count);
  warning.hidden = !(count || isSaving);
  warning.textContent = isSaving ? "Saving the photo to this device. Keep Fleet Dispatch open."
    : "Keep Fleet Dispatch open until your uploads are verified. If you need to leave, reopen the app when you have a stable connection.";
  retry.disabled = !count || isSyncing;
  storageStatus.hidden = persistence === null;
  storageStatus.textContent = persistence ? "The browser granted persistent device storage."
    : "The browser did not grant persistent storage. Keep the app open until sync completes.";
  if (!count) {
    rows.replaceChildren(element("div", "panel queue-empty", "Captured photos appear here until the server verifies them."));
    return;
  }
  const list = document.createDocumentFragment();
  for (const photo of captures) {
    const card = element("article", "panel queue-card");
    card.append(element("h2", "", photo.label), element("p", "muted", formatDate(photo.date)));
    const itemProgress = progress?.id === photo.id ? progress : null;
    const text = itemProgress ? itemProgress.label : photo.issue || "Waiting to upload";
    const status = element("p", photo.stage === "blocked" ? "danger-text" : "muted", text);
    status.dataset.uploadMessage = photo.id;
    const bar = element("progress");
    bar.max = 100;
    bar.value = itemProgress?.percent || 0;
    bar.dataset.uploadBar = photo.id;
    bar.setAttribute("aria-label", "Upload progress for " + photo.label);
    card.append(status, bar);
    list.append(card);
  }
  rows.replaceChildren(list);
}

export function showProgress(progress) {
  const bar = rows.querySelector('[data-upload-bar="' + progress.id + '"]');
  const label = rows.querySelector('[data-upload-message="' + progress.id + '"]');
  if (bar) bar.value = progress.percent;
  if (label) label.textContent = progress.label;
}
