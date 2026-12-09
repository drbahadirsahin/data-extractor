import { useReducer, useEffect } from "./lib.js";

// One small app-wide store. Views read it with useStore() and change it with set().
const listeners = new Set();

export const S = {
  route: "records",
  session: null,
  recordId: null,
  records: [], // the record list as last shown, for next/previous and labels
  key: null, // the open form instance (context key from the record map)
  view: "form", // "form" | "overview" | "compare"
  form: null, // loaded form: { key, record, sections, saved, values, ev: { visible, calc, status, ... } }
  showMissing: false,
  drawer: false,
  sugg: {}, // form key -> { fieldName: suggestion }
  toasts: [],
  modal: null,
  syncing: null, // { done, total }
  bulk: null, // the bulk T.C. screen, kept while a long run goes on
  version: 0, // bump to make lists reload
};

export function set(patch) {
  Object.assign(S, typeof patch === "function" ? patch(S) : patch);
  listeners.forEach((fn) => fn());
}

export function useStore() {
  const [, force] = useReducer((n) => n + 1, 0);
  useEffect(() => {
    listeners.add(force);
    force(); // catch changes made between the first render and this subscription
    return () => listeners.delete(force);
  }, []);
  return S;
}

let toastId = 0;
export function toast(text, tone = "info") {
  const id = ++toastId;
  set({ toasts: [...S.toasts, { id, text, tone }] });
  setTimeout(() => set({ toasts: S.toasts.filter((t) => t.id !== id) }), 4500);
}

export function openModal(Component, props = {}) {
  return new Promise((resolve) => set({ modal: { Component, props, resolve } }));
}

export function closeModal(result) {
  const modal = S.modal;
  set({ modal: null });
  if (modal) modal.resolve(result);
}

export const ROUTES = ["records", "record", "documents", "excel", "preferences", "welcome", "tc-bulk"];

export function go(route) {
  if (location.hash !== "#" + route) location.hash = route;
  else set({ route });
}

export function bump() {
  set({ version: S.version + 1 });
}
