const ACTIVE_DRIVER = "fleet-active-driver";
const DATABASE = "fleet-driver";
let database;

function openDatabase() {
  if (database) return database;
  database = new Promise((resolve, reject) => {
    const request = indexedDB.open(DATABASE, 1);
    request.onupgradeneeded = () => {
      const db = request.result;
      const captures = db.createObjectStore("captures", {keyPath: "id"});
      captures.createIndex("owner", "owner");
      db.createObjectStore("assignments", {keyPath: "owner"});
    };
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  }).catch((error) => {
    database = undefined;
    throw error;
  });
  return database;
}

async function transact(storeName, mode, operation) {
  const db = await openDatabase();
  return new Promise((resolve, reject) => {
    let transaction;
    try {
      transaction = db.transaction(storeName, mode, {durability: "strict"});
    } catch (error) {
      if (!(error instanceof TypeError)) throw error;
      transaction = db.transaction(storeName, mode);
    }
    const request = operation(transaction.objectStore(storeName));
    transaction.oncomplete = () => resolve(request?.result);
    transaction.onabort = () => reject(transaction.error || new Error("Device storage could not save the photo."));
    transaction.onerror = () => reject(transaction.error || request?.error);
  });
}

export function listCaptures(owner) {
  return transact("captures", "readonly", (store) => store.index("owner").getAll(owner));
}

export function saveCapture(capture) {
  return transact("captures", "readwrite", (store) => store.add(capture));
}

export function editCapture(id, changes) {
  return transact("captures", "readwrite", (store) => {
    const request = store.get(id);
    request.onsuccess = () => {
      if (request.result) store.put({...request.result, ...changes});
    };
    return request;
  });
}

export function removeCapture(id) {
  return transact("captures", "readwrite", (store) => store.delete(id));
}

export async function saveAssignment(report) {
  const {csrf, ...snapshot} = report;
  await transact("assignments", "readwrite", (store) => store.put({owner: report.user.id, snapshot}));
  try {
    localStorage.setItem(ACTIVE_DRIVER, String(report.user.id));
  } catch (error) {
    // IndexedDB still keeps queued photos when localStorage is disabled.
  }
}

export async function offlineAssignment() {
  const identity = localStorage.getItem(ACTIVE_DRIVER);
  if (!identity) return null;
  const record = await transact("assignments", "readonly", (store) => store.get(Number(identity)));
  if (!record || new Date(record.snapshot.session_expires_at) <= new Date()) return null;
  const report = record.snapshot;
  report.assignments = report.assignments.filter((shift) => new Date(shift.expires_at) > new Date());
  return report;
}

export function clearOfflineAccess() {
  try {
    localStorage.removeItem(ACTIVE_DRIVER);
  } catch (error) {
    // There is no active snapshot pointer when localStorage is disabled.
  }
}

function loadImage(file) {
  const url = URL.createObjectURL(file);
  return new Promise((resolve, reject) => {
    const image = new Image();
    image.onload = () => resolve(image);
    image.onerror = () => reject(new Error("This photo format could not be opened. Use your camera or a JPEG image."));
    image.src = url;
  }).finally(() => URL.revokeObjectURL(url));
}

function encode(canvas, quality) {
  return new Promise((resolve, reject) => {
    canvas.toBlob((blob) => blob ? resolve(blob) : reject(new Error("The photo could not be compressed.")), "image/jpeg", quality);
  });
}

export async function preparePhoto(file, maxBytes) {
  const image = await loadImage(file);
  const scale = Math.min(1, 1920 / Math.max(image.naturalWidth, image.naturalHeight));
  const canvas = document.createElement("canvas");
  canvas.width = Math.max(1, Math.round(image.naturalWidth * scale));
  canvas.height = Math.max(1, Math.round(image.naturalHeight * scale));
  try {
    const context = canvas.getContext("2d", {alpha: false});
    context.fillStyle = "#fff";
    context.fillRect(0, 0, canvas.width, canvas.height);
    context.drawImage(image, 0, 0, canvas.width, canvas.height);
    let prepared = await encode(canvas, 0.84);
    if (prepared.size > maxBytes) prepared = await encode(canvas, 0.65);
    if (prepared.size > maxBytes) throw new Error("The compressed photo is still too large.");
    const digest = await crypto.subtle.digest("SHA-256", await prepared.arrayBuffer());
    const sha256 = Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, "0")).join("");
    return {prepared, sha256, size: prepared.size};
  } finally {
    canvas.width = canvas.height = 1;
  }
}
