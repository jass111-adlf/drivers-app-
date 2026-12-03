import {
  clearOfflineAccess, editCapture, listCaptures, offlineAssignment, preparePhoto, removeCapture,
  saveAssignment, saveCapture,
} from "./queue.js";
import {renderDay, renderQueue, showAlert, showProgress} from "./driver-view.js";

const state = {
  report: null, live: false, captures: [], storageReady: false, persistence: null,
  isSaving: false, isSyncing: false, submitting: false, progress: null, lastChecked: 0,
};
const nav = document.querySelector("#driver-nav");
const logout = document.querySelector("#driver-logout");
const todayButton = document.querySelector("#show-today");
const uploadsButton = document.querySelector("#show-uploads");
const retryButton = document.querySelector("#retry-uploads");
let refreshPromise;
let persistenceRequested = false;
let unloadingWarning = false;

class ApiError extends Error {
  constructor(message, code, status) {
    super(message);
    this.code = code;
    this.status = status;
  }

  get retryable() {
    return !this.status || this.status === 429 || this.status >= 500 || this.code === "csrf";
  }
}

function warnBeforeClose(event) {
  event.preventDefault();
  event.returnValue = true;
}

function paintQueue() {
  const warn = Boolean(state.captures.length || state.isSaving);
  if (warn !== unloadingWarning) {
    if (warn) window.addEventListener("beforeunload", warnBeforeClose);
    else window.removeEventListener("beforeunload", warnBeforeClose);
    unloadingWarning = warn;
  }
  renderQueue(state.captures, state);
}

function paint() {
  nav.hidden = !state.report;
  logout.hidden = !state.live;
  document.querySelector("#driver-csrf").value = state.report?.csrf || "";
  renderDay({
    report: state.report, captures: state.captures, live: state.live,
    canCapture: state.storageReady, busy: state.isSaving || state.submitting, capture, submit: submitRoute,
  });
  paintQueue();
}

function openTab(tab) {
  document.querySelector("#today-panel").hidden = tab === "uploads";
  document.querySelector("#uploads-panel").hidden = tab !== "uploads";
  todayButton.setAttribute("aria-pressed", tab !== "uploads");
  uploadsButton.setAttribute("aria-pressed", tab === "uploads");
}

todayButton.addEventListener("click", () => openTab("today"));
uploadsButton.addEventListener("click", () => openTab("uploads"));

async function jsonRequest(path, options = {}) {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 15_000);
  try {
    const response = await fetch(path, {
      cache: "no-store", credentials: "same-origin", signal: controller.signal, ...options,
    });
    const result = await response.json().catch(() => ({}));
    if (!response.ok) throw new ApiError(result.error || "The server could not complete the request.", result.code, response.status);
    return result;
  } finally {
    clearTimeout(timeout);
  }
}

function sessionEnded(message, clear = true) {
  state.report = null;
  state.live = false;
  state.captures = [];
  state.storageReady = false;
  if (clear) clearOfflineAccess();
  showAlert(message || "Sign in to access your assignment and resume queued uploads.", "warning", true);
  paint();
}

async function readCaptures() {
  state.captures = state.report ? await listCaptures(state.report.user.id) : [];
  state.captures.sort((first, second) => first.createdAt - second.createdAt);
}

async function fetchAssignment() {
  let report;
  try {
    report = await jsonRequest("/api/driver/day/");
    if (!report.user || !report.csrf) throw new Error("The server did not return an assignment.");
    state.live = true;
    state.lastChecked = Date.now();
    showAlert("");
  } catch (error) {
    if (error.status === 401 || error.status === 403) {
      sessionEnded(error.message);
      return;
    }
    state.live = false;
    try {
      report = await offlineAssignment();
    } catch (storageError) {
      report = null;
    }
    showAlert(report ? "Offline view. Keep the app open or return when you have a stable connection."
      : "Connect to the internet to load your assignment.", "warning", !report);
  }
  state.report = report;
  try {
    if (state.live) await saveAssignment(report);
    await readCaptures();
    state.storageReady = Boolean(report && window.isSecureContext && crypto.subtle);
    if (report && !state.storageReady) showAlert("A secure HTTPS connection is required to save and verify photos.", "danger");
  } catch (error) {
    state.storageReady = false;
    showAlert("This browser could not access device storage. Enable site storage before capturing photos.", "danger");
  }
  paint();
}

function refreshAssignment() {
  if (!refreshPromise) refreshPromise = fetchAssignment().finally(() => { refreshPromise = null; });
  return refreshPromise;
}

async function requestPersistence() {
  if (persistenceRequested) return;
  persistenceRequested = true;
  try {
    state.persistence = Boolean(await navigator.storage?.persist?.());
  } catch (error) {
    state.persistence = false;
  }
  paintQueue();
}

document.addEventListener("click", (event) => {
  if (event.target.closest(".camera-button")) void requestPersistence();
});

async function capture(file, target) {
  if (state.isSaving || !state.storageReady || !state.report) return;
  const report = state.report;
  if (new Date(target.expiresAt) <= new Date() || new Date(report.session_expires_at) <= new Date()) {
    showAlert("This assignment or session has expired. Connect to refresh your assignment.", "warning");
    return;
  }
  state.isSaving = true;
  paint();
  try {
    void requestPersistence();
    const space = await navigator.storage?.estimate?.().catch(() => null);
    if (space?.quota && space.quota - (space.usage || 0) < file.size + report.max_bytes) {
      throw new Error("Free device storage before adding another photo.");
    }
    if (!file.size) throw new Error("This photo is empty. Capture it again.");
    const item = {
      ...target, id: crypto.randomUUID(), owner: report.user.id, blob: file,
      createdAt: Date.now(), attempts: 0, retryAt: 0, stage: "waiting", issue: "",
    };
    await saveCapture(item);
    await readCaptures();
    showAlert("Photo saved on this device. It will stay queued until the server verifies it.");
  } catch (error) {
    showAlert(error.name === "QuotaExceededError" ? "Device storage is full. Free space and capture the photo again."
      : error.message || "The photo could not be saved. Capture it again.", "danger");
  } finally {
    state.isSaving = false;
    paint();
  }
  void sync();
}

function setProgress(id, percent, label) {
  state.progress = {id, percent, label};
  showProgress(state.progress);
}

function transfer(item, csrf) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("PUT", "/api/driver/uploads/" + item.id + "/");
    xhr.timeout = 55_000;
    xhr.setRequestHeader("X-CSRFToken", csrf);
    xhr.setRequestHeader("Content-Type", "image/jpeg");
    xhr.upload.onprogress = (event) => {
      if (!event.lengthComputable) return;
      const percent = Math.round(event.loaded * 100 / event.total);
      setProgress(item.id, percent, percent === 100 ? "Verifying with server…" : "Uploading " + percent + "%");
    };
    xhr.upload.onload = () => setProgress(item.id, 100, "Verifying with server…");
    xhr.onload = () => {
      let result;
      try {
        result = JSON.parse(xhr.responseText);
      } catch (error) {
        reject(new ApiError("The server did not confirm the upload.", "response", xhr.status));
        return;
      }
      if (xhr.status >= 200 && xhr.status < 300) resolve(result);
      else reject(new ApiError(result.error || "The upload could not finish.", result.code, xhr.status));
    };
    xhr.onerror = xhr.ontimeout = xhr.onabort = () => reject(new ApiError("Connection interrupted. Photo is still on this device."));
    xhr.send(item.prepared);
  });
}

async function syncPhoto(item, report) {
  try {
    if (new Date(item.expiresAt) <= new Date()) {
      throw new ApiError("The retention window ended before this photo was verified. Contact your administrator.", "expired", 410);
    }
    if (!item.prepared) {
      setProgress(item.id, 0, "Preparing photo…");
      try {
        Object.assign(item, await preparePhoto(item.blob, report.max_bytes));
      } catch (error) {
        throw new ApiError(error.message, "format", 422);
      }
      await editCapture(item.id, {prepared: item.prepared, size: item.size, sha256: item.sha256});
    }
    setProgress(item.id, 0, "Connecting to server…");
    let result;
    try {
      result = await jsonRequest("/api/driver/uploads/", {
        method: "POST",
        headers: {"Content-Type": "application/json", "X-CSRFToken": report.csrf},
        body: JSON.stringify({
          id: item.id, shift: item.shift, kind: item.kind, stop: item.stop, revision: item.revision,
          size: item.size, sha256: item.sha256,
        }),
      });
    } catch (error) {
      if (error.code !== "restore") throw error;
      result = {state: "missing"};
    }
    if (result.state !== "verified") result = await transfer(item, report.csrf);
    if (result.state !== "verified" || result.id !== item.id || result.sha256 !== item.sha256) {
      throw new ApiError("The verification receipt did not match this photo. Retry the upload.");
    }
    await removeCapture(item.id);
    return true;
  } catch (error) {
    const attempts = item.attempts + 1;
    const needsSignIn = error.status === 401 || error.code === "role";
    const retryable = needsSignIn || !(error instanceof ApiError) || error.retryable;
    await editCapture(item.id, {
      attempts, retryAt: Date.now() + Math.min(120_000, 4000 * 2 ** Math.min(attempts, 5)),
      stage: retryable ? "retry" : "blocked",
      issue: error.name === "AbortError" ? "Connection interrupted. Photo is still on this device."
        : error.message || "Upload interrupted. Retry when connected.",
    });
    if (needsSignIn) sessionEnded("Sign in to resume the photos saved on this device.");
    if (!navigator.onLine || error instanceof TypeError) state.live = false;
    return false;
  } finally {
    state.progress = null;
  }
}

async function sync(force = false) {
  if (state.isSyncing || !state.report || !state.storageReady || !navigator.onLine) return;
  if (!state.captures.length) return;
  state.isSyncing = true;
  paintQueue();
  try {
    if (!state.live || force || Date.now() - state.lastChecked > 60_000) await refreshAssignment();
    if (!state.live || !state.report?.csrf) return;
    const owner = state.report.user.id;
    const process = async () => {
      if (!state.live || state.report?.user.id !== owner) return;
      await readCaptures();
      const eligible = state.captures.filter((item) => force || (item.stage !== "blocked" && item.retryAt <= Date.now()));
      for (const item of eligible) {
        if (!state.live || state.report?.user.id !== owner) break;
        await syncPhoto(item, state.report);
        await readCaptures();
        paintQueue();
      }
      if (eligible.length && state.live) await refreshAssignment();
    };
    if (navigator.locks) {
      await navigator.locks.request("fleet-upload-" + owner, {ifAvailable: true}, (lock) => lock ? process() : undefined);
    } else {
      await process();
    }
  } catch (error) {
    showAlert("Upload interrupted. The queue will retry from device storage when it is available.", "warning");
  } finally {
    state.isSyncing = false;
    paint();
  }
}

retryButton.addEventListener("click", () => {
  if (!navigator.onLine) {
    showAlert("Connect to the internet to retry your queued photos.", "warning");
    return;
  }
  void sync(true);
});

async function submitRoute(route) {
  if (!state.live || !state.report || state.submitting) return;
  state.submitting = true;
  paint();
  let error;
  try {
    await jsonRequest("/api/driver/routes/" + route.id + "/submit/", {
      method: "POST", headers: {"X-CSRFToken": state.report.csrf},
    });
  } catch (failure) {
    error = failure;
  } finally {
    state.submitting = false;
  }
  await refreshAssignment();
  showAlert(error ? error.message : "Route submitted and evidence verified in storage.", error ? "danger" : "success", error?.status === 401);
}

logout.addEventListener("submit", (event) => {
  if (state.isSaving || state.isSyncing) {
    event.preventDefault();
    showAlert("Wait for the current photo to finish saving or syncing before signing out.", "warning");
    return;
  }
  if (state.captures.length && !window.confirm("Photos are still waiting on this device. Sign out and resume them later?")) {
    event.preventDefault();
    return;
  }
  window.removeEventListener("beforeunload", warnBeforeClose);
  clearOfflineAccess();
});

async function resume() {
  await refreshAssignment();
  await sync();
}

window.addEventListener("online", () => void resume());
window.addEventListener("offline", () => {
  state.live = false;
  showAlert("Offline. Photos are kept on this device until the server verifies them.", "warning");
  paint();
});
window.addEventListener("pageshow", (event) => {
  if (event.persisted) void resume();
});
window.addEventListener("storage", (event) => {
  if (state.report && event.key === "fleet-active-driver" && Number(event.newValue) !== state.report.user.id) {
    sessionEnded("The active account changed. Sign in to access your assignment.", false);
  }
});
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible") void resume();
});
window.setInterval(() => {
  if (document.visibilityState !== "visible") return;
  if (state.report && new Date(state.report.session_expires_at) <= new Date()) {
    sessionEnded("Connect and sign in again to access your queued uploads.");
  } else if (state.captures.length) {
    void sync();
  }
}, 12_000);

if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("/driver/sw.js").catch(() => {
    // The online workspace remains available if app-shell installation fails.
  });
}
void resume();
