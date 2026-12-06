// Talks to Python through Qt WebChannel (only inside the desktop app).
//
//   const result = await call("form", recordId, key);
//   await call("sync", (...progress) => ...);   // a trailing function receives progress
//
// Every call gets an id; Python answers on the `reply` signal with the same id.

let bridgePromise = null;
let seq = 0;
const waiting = new Map(); // id -> { resolve, reject, onProgress }
const listeners = new Map(); // event name -> Set<fn>

export const inDesktop = () => !!(window.qt && window.qt.webChannelTransport);

function connect() {
  if (!bridgePromise) {
    bridgePromise = new Promise((resolve, reject) => {
      if (!inDesktop() || typeof QWebChannel === "undefined") {
        reject(new Error("Masaüstü bağlantısı bulunamadı."));
        return;
      }
      new QWebChannel(window.qt.webChannelTransport, (channel) => {
        const bridge = channel.objects.bridge;
        bridge.reply.connect(onReply);
        bridge.event.connect(onEvent);
        resolve(bridge);
      });
    });
  }
  return bridgePromise;
}

function onReply(id, json) {
  const entry = waiting.get(id);
  if (!entry) return;
  waiting.delete(id);
  let payload;
  try {
    payload = JSON.parse(json);
  } catch {
    entry.reject(new Error("Yanıt okunamadı."));
    return;
  }
  if (payload.ok) entry.resolve(payload.result);
  else {
    const err = new Error(payload.error?.message || "Bilinmeyen hata");
    err.code = payload.error?.code || null;
    entry.reject(err);
  }
}

function onEvent(name, json) {
  let data = null;
  try {
    data = json ? JSON.parse(json) : null;
  } catch {
    return;
  }
  if (name === "progress" && data) {
    const entry = waiting.get(data.id);
    if (entry && entry.onProgress) entry.onProgress(...(data.values || []));
    return;
  }
  for (const fn of listeners.get(name) || []) fn(data);
}

// The promise has a cancel(): a job sees it through its `cancelled()` argument.
export function call(method, ...args) {
  const onProgress = typeof args[args.length - 1] === "function" ? args.pop() : null;
  const id = `r${++seq}`;
  const promise = connect().then(
    (bridge) =>
      new Promise((resolve, reject) => {
        waiting.set(id, { resolve, reject, onProgress });
        // JSON drops `undefined`; send null so positions stay right.
        bridge.call(id, method, JSON.stringify(args.map((a) => (a === undefined ? null : a))));
      }),
  );
  promise.cancel = () => cancel(id);
  return promise;
}

export async function cancel(id) {
  (await connect()).cancel(id);
}

export function on(name, fn) {
  if (!listeners.has(name)) listeners.set(name, new Set());
  listeners.get(name).add(fn);
  return () => listeners.get(name).delete(fn);
}
