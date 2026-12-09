// Sample answers for the browser prototype (scripts/serve_webui.py).
// Same calls and shapes as the desktop bridge in api.js, answered from mock-data.js.
import * as D from "./mock-data.js";

const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const hasVal = (v) => (Array.isArray(v) ? v.length > 0 : v !== undefined && v !== null && String(v).trim() !== "");
const clone = (x) => JSON.parse(JSON.stringify(x));
const NOT_ADMIN = new URLSearchParams(location.search).has("user");
// ?new starts as on a fresh computer: no project connected yet.
const FRESH = new URLSearchParams(location.search).has("new");
// ?intro starts as right after an update from a release with the classic window.
const INTRO = new URLSearchParams(location.search).has("intro");

const state = {
  projects: FRESH ? [] : clone(D.PROJECTS), checked: null,
  project: FRESH ? null : "17", dag: "marmara", dagSelection: ["marmara"], lastSync: FRESH ? null : "Bugün 09:30", nextId: 15,
  tcIndex: { "10000000146": "17-6" },
  introSeen: !INTRO,
  // Older records nobody has bound to a patient yet.
  unlinked: new Set(["17-2", "17-7", "17-9", "17-12"]),
  // Fields chosen for the last document scan (the project file keeps it in the app).
  docSelection: { mode: "custom", fields: ["hasta_dogum_tarihi", "hasta_yasadigi_sehir", "total_psa", "serbest_psa", "mr_pirads", "gleason_primer", "gleason_sekonder", "biyopsi_tarihi"] },
  // The AI service: as the REDCap module sets it, and an administrator's own one on this computer.
  ai: {
    module: { configured: true, source: "system", protocol: "openai_compatible", base_url: "http://10.20.0.5:8000/v1", model: "qwen3-32b" },
    override: { enabled: false, protocol: "openai_compatible", baseUrl: "", model: "", maxTokens: null, timeoutSeconds: null, contextWindow: null, temperature: null, thinking: "", structuredOutput: true, requestOptions: "", hasKey: false },
  },
};
const PROTOCOL_TEXT = { openai_compatible: "OpenAI uyumlu", ollama: "Ollama" };
const hostOf = (url) => { try { return new URL(url).host; } catch { return url; } };
function aiStatus() {
  const admin = !NOT_ADMIN && !!state.project;
  const o = state.ai.override;
  if (admin && o.enabled) {
    return { source: "override", ready: true, scope: null, protocol: PROTOCOL_TEXT[o.protocol], server: hostOf(o.baseUrl), model: o.model, message: null, isAdmin: true, override: { ...o } };
  }
  const m = state.ai.module;
  const ready = !!state.project && m.configured;
  return {
    source: ready ? "module" : "none", ready, scope: m.source, protocol: ready ? PROTOCOL_TEXT[m.protocol] : null,
    server: ready ? hostOf(m.base_url) : null, model: ready ? m.model : null,
    message: ready ? null : state.project ? "Yapay zekâ sunucusu ayarlanmamış. REDCap yöneticiniz TC Identity Guard modülünün ayarlarından sunucuyu tanımlamalı." : "Önce bir REDCap projesi bağlayın.",
    isAdmin: admin, override: admin ? { ...o } : null,
  };
}
function aiDraftProblem(d) {
  if (!String(d.base_url || "").trim()) return "Sunucu adresini yazın.";
  if (!/^https?:\/\/[^\s/?#@]+(\/[^\s?#]*)?$/.test(String(d.base_url).trim())) return "Sunucu adresi kullanıcı adı, parola veya sorgu içermeyen bir http:// ya da https:// adresi olmalı.";
  if (!String(d.model || "").trim()) return "Model adını yazın.";
  if (d.request_options && String(d.request_options).trim()) {
    try { const v = JSON.parse(d.request_options); if (!v || typeof v !== "object" || Array.isArray(v)) throw 0; }
    catch { return 'İsteğe eklenecek alanlar bir JSON nesnesi olmalı, örneğin {"chat_template_kwargs": {"enable_thinking": false}}.'; }
  }
  return null;
}
const aiFail = (message, code) => { const err = new Error(message); err.code = code; throw err; };

// ---------- scan instructions and extra fields (same shapes as services/project_rules.py) ----------
const cleanRule = (r) => {
  const out = {};
  for (const [k, v] of Object.entries(r || {})) if (v !== "" && v != null) out[k] = typeof v === "string" ? v.trim() : v;
  return Object.keys(out).length ? out : null;
};
const centralRule = (r) => cleanRule(Object.fromEntries(Object.entries(r || {}).filter(([k]) => k !== "exclude")));
const centralHidden = () => new Set(Object.entries(D.CENTRAL_RULES.fields).filter(([, r]) => r.exclude).map(([n]) => n));
function rulesState() {
  const fields = [];
  for (const [form, def] of Object.entries(D.FORMS)) {
    for (const sec of def.sections) for (const f of sec.fields) {
      if (f.type === "readonly" || f.type === "calc") continue;
      fields.push({ code: f.name, label: `${f.label} · ${def.label}`, hint: f.name });
    }
  }
  const labelOf = Object.fromEntries(fields.map((f) => [f.code, f.label]));
  return {
    forms: Object.entries(D.FORMS).map(([name, def]) => ({ name, label: def.label, rule: cleanRule(D.RULES.forms[name]) })),
    fieldRules: Object.entries(D.RULES.fields).filter(([, r]) => cleanRule(r)).map(([name, r]) => ({ name, label: labelOf[name] || name, rule: cleanRule(r) })),
    fields,
    extras: D.EXTRA_FIELDS.map((f) => ({ name: f.name, form: f.form, type: f.type, label: f.label, note: f.note || "", choices: f.choices || [] })),
    central: {
      instructions: [...D.CENTRAL_RULES.instructions],
      forms: Object.entries(D.CENTRAL_RULES.forms).map(([name, r]) => ({ name, label: D.FORMS[name]?.label || name, rule: centralRule(r) })),
      fields: Object.entries(D.CENTRAL_RULES.fields).map(([name, r]) => ({ name, label: labelOf[name] || name, exclude: !!r.exclude, rule: centralRule(r) })),
    },
  };
}
const inView = (r) => !projectOf().dags.length || state.dagSelection.includes(r.dag);

const projectOf = () => state.projects.find((p) => p.id === state.project);
const dagName = (id, p = projectOf()) => p.dags.find((d) => d.id === id)?.name || "Grup yok";
const eventOf = (id) => D.EVENTS.find((e) => e.id === id);
const ctxOf = (key) => {
  const [event, ei, form, fi] = key.split(":");
  return { event, ei: +ei, form, fi: +fi };
};

// ---------- review list (same shapes as services/review.py) ----------
const maskTc = (s) => (s ? "•••••••" + String(s).slice(-4) : "");
function reviewPatient(p, source) {
  return {
    id: p.id, label: p.label, mode: p.mode, idType: p.idType,
    identifier: p.idType === "tc" ? maskTc(p.identifier) : p.identifier || "",
    needsTc: p.mode === "new" && p.idType !== "tc", approved: false, docs: source === "documents" ? (p.docs || []).length : null,
    fields: p.fields.map((f) => ({
      field: f.field, form: f.form, value: f.value, status: f.status, conf: f.conf, evidence: f.evidence, source: f.source || null,
      candidates: f.candidates || null, needsReview: !!f.review || f.status === "uncertain" || f.status === "conflict",
      reasons: f.review ? ["Belgelerde birden fazla olası değer var ya da yapay zekâ emin değil."] : [], edited: false,
    })),
  };
}
function reviewPayload() {
  if (!state.review || !state.review.patients.length) return null;
  const index = Object.fromEntries(D.allFields().map((f) => [f.name, f]));
  const defs = {};
  for (const p of state.review.patients) {
    for (const f of p.fields) {
      const d = index[f.field] || { label: f.field, type: "text", form: f.form };
      defs[f.field] = { label: d.label, form: d.form, formLabel: D.FORMS[d.form]?.label || d.form, type: d.type, choices: d.choices, unit: d.unit };
    }
  }
  return { source: state.review.source, project: state.review.project, busy: false, defs, patients: clone(state.review.patients) };
}
function reviewFind(id) {
  const p = state.review?.patients.find((x) => x.id === id);
  if (!p) throw new Error("Bu hasta artık inceleme listesinde değil. Sayfayı yenileyin.");
  return p;
}

function evaluate(form, values) {
  const visible = {};
  const calc = {};
  let filled = 0, missing = 0, required = 0;
  for (const f of D.fieldsOf(form)) {
    const show = !f.show || f.show(values);
    visible[f.name] = show;
    if (!show) continue;
    if (f.type === "calc") {
      calc[f.name] = f.calc(values);
      continue;
    }
    if (f.type === "readonly") continue;
    if (hasVal(values[f.name])) filled++;
    if (f.req) {
      required++;
      if (!hasVal(values[f.name])) missing++;
    }
  }
  const status = filled === 0 ? "empty" : missing ? "partial" : "complete";
  return { visible, calc, status, required, missing };
}

function ctxStatus(id, c) {
  const v = D.VALUES[id][D.ctxKey(c)];
  if (!v) return D.FORMS[c.form].repeating && c.fi > 1 ? "draft" : "empty";
  return evaluate(c.form, v).status;
}

function progress(id) {
  const ctxs = D.contextsOf(id);
  return { complete: ctxs.filter((c) => ctxStatus(id, c) === "complete").length, total: ctxs.length };
}

const summary = (rec) => ({
  id: rec.id, label: rec.birthYear ? `${rec.initials} · ${rec.birthYear}` : "", dag: rec.dag,
  pending: rec.pending || 0, conflict: rec.state === "conflict", state: rec.state, updated: rec.updated,
  sendError: rec.pending ? rec.sendError || null : null,
  provisional: !!rec.provisional, mergeReview: !!rec.mergeReview,
  identity: rec.provisional ? "provisional" : state.unlinked.has(rec.id) ? "none" : "linked",
});
const tcValid = (s) => /^[1-9]\d{10}$/.test(s || "");

function dynamicChoices(id, field) {
  if (field.name !== "lezyon_mr") return [];
  const mr = D.VALUES[id]["basvuru:1:mr:1"];
  if (!mr?.tani_mr_tarihi) return [];
  const [y, m, d] = mr.tani_mr_tarihi.split("-");
  const power = D.FORMS.mr.sections[0].fields[1].choices.find((c) => c.code === mr.tani_mr_gucu)?.label || "";
  return [{ code: mr.tani_mr_tarihi, label: `${d}.${m}.${y} · ${power}`.trim() }];
}

export const mockApi = {
  async session() {
    const p = projectOf();
    const projects = state.projects.map((x) => ({ id: x.id, name: x.name, user: x.user, dagName: x.dag ? dagName(x.dag, x) : null, pending: x.id === "17" ? 4 : 0 }));
    if (!p) {
      return {
        connected: false, desktop: false, project: null, projects, user: null, dag: null, dagName: null, dags: [], dagSelection: [],
        canSwitchDag: false, isAdmin: false, canBulkLink: false, pending: 0, pendingRecords: 0, lastSync: state.lastSync,
        apiUrl: D.API_URL, apiUrlLocked: true, version: "0.3.0-dev",
      };
    }
    const pending = D.RECORDS.filter((r) => inView(r) && r.state !== "conflict").reduce((n, r) => n + (r.pending || 0), 0);
    return {
      connected: true, desktop: false, pendingRecords: D.RECORDS.filter((r) => r.pending).length,
      project: { id: p.id, name: p.name }, projects,
      user: p.user, dag: state.dag, dagName: dagName(state.dag), dags: p.dags, canSwitchDag: p.canSwitchDag,
      dagSelection: p.dags.length ? state.dagSelection : [],
      lastSync: state.lastSync, pending, apiUrl: D.API_URL, apiUrlLocked: true, version: "0.3.0-dev", channel: "early",
      // ?user shows the app as someone who is not an app administrator sees it.
      isAdmin: !NOT_ADMIN, canBulkLink: !NOT_ADMIN,
      showIntro: !state.introSeen,
    };
  },
  async dismissIntro() { state.introSeen = true; return true; },
  async setDagSelection(ids) {
    await wait(150);
    if (!ids.length) throw Object.assign(new Error("En az bir grup seçin."), { code: "no_dag_selected" });
    state.dagSelection = projectOf().dags.map((d) => d.id).filter((id) => ids.includes(id));
    return mockApi.session();
  },
  async setProject(id) { await wait(300); if (state.review && state.review.project !== id) state.review = null; state.project = id; return mockApi.session(); },
  async refreshContext() { await wait(300); return false; },

  async records(search) {
    // A T.C. number finds its patient wherever the record is; otherwise the chosen groups.
    if (tcValid(search)) return D.RECORDS.filter((r) => r.id === state.tcIndex[search]).map(summary);
    return D.RECORDS.filter(inView).map(summary);
  },

  async recordsProgress(ids) {
    return Object.fromEntries(ids.map((id) => [id, progress(id)]));
  },

  async record(id) {
    const rec = summary(D.RECORDS.find((r) => r.id === id));
    const inst = D.INSTANCES[id];
    const repeatOptions = [];
    const events = D.EVENTS.map((ev) => {
      const count = ev.repeating ? inst[ev.id] || 0 : 1;
      if (ev.repeating) repeatOptions.push({ kind: "event", event: ev.id, form: "", label: `Yeni ${ev.label.toLocaleLowerCase("tr")}`, next: String(count + 1) });
      const instances = [];
      for (let ei = 1; ei <= count; ei++) {
        instances.push({ n: ev.repeating ? String(ei) : "", forms: ev.forms.map((form) => {
          const repeating = !!D.FORMS[form].repeating;
          const n = repeating ? Math.max(inst[`${ev.id}/${form}`] || 0, 1) : 1;
          if (repeating && ei === 1) repeatOptions.push({ kind: "form", event: ev.id, form, label: `Yeni ${D.FORMS[form].label.toLocaleLowerCase("tr")}`, next: String(n + 1) });
          const items = [];
          for (let fi = 1; fi <= n; fi++) {
            const c = { event: ev.id, ei, form, fi };
            items.push({ key: D.ctxKey(c), fi: repeating ? String(fi) : "", status: ctxStatus(id, c) });
          }
          return { name: form, label: D.FORMS[form].label, repeating, items };
        }) });
      }
      return { id: ev.id, label: ev.label, repeating: !!ev.repeating, instances };
    });
    const ctxs = D.contextsOf(id);
    const raw = D.RECORDS.find((r) => r.id === id);
    return {
      ...rec, ...progress(id), total: ctxs.length, events, repeatOptions,
      provisional: raw.provisional ? { error: raw.provisionalError || null } : null,
      mergeReview: raw.mergeReview || null,
    };
  },

  async form(id, key) {
    const c = ctxOf(key);
    const def = D.FORMS[c.form];
    const ev = eventOf(c.event);
    const sections = def.sections.map((s) => ({ title: s.title, fields: s.fields.map(({ show, calc, ...f }) => (f.type === "dynamic" ? { ...f, choices: dynamicChoices(id, f) } : f)) }));
    const values = clone(D.VALUES[id][D.ctxKey(c)] || {});
    if (c.form === "hasta_bilgileri" && !values.record_id) values.record_id = id;
    return {
      key, record: id, form: c.form, label: def.label, repeating: !!def.repeating, instance: def.repeating ? String(c.fi) : "",
      eventLabel: ev.label + (ev.repeating ? ` ${c.ei}` : ""), sections, values,
      completion: D.FORM_STATUS[`${id}|${key}`] || "0", ...evaluate(c.form, values),
    };
  },

  async evaluate(id, key, values) {
    return evaluate(ctxOf(key).form, values);
  },

  async saveForm(id, key, values) {
    await wait(250);
    const before = D.VALUES[id][key] || {};
    const changed = Object.keys({ ...before, ...values }).filter((k) => JSON.stringify(before[k] ?? "") !== JSON.stringify(values[k] ?? "")).length;
    D.VALUES[id][key] = clone(values);
    const rec = D.RECORDS.find((r) => r.id === id);
    if (changed) {
      rec.pending = (rec.pending || 0) + changed;
      if (rec.state !== "conflict") rec.state = "pending";
      rec.updated = "Şimdi";
    }
    return { changed };
  },

  async send(ids) {
    await wait(900);
    let sent = 0;
    const failed = [];
    const identity = { created: [], merged: [], removed: [], failed: [] };
    for (const rec of D.RECORDS) {
      if (ids && !ids.includes(rec.id)) continue;
      if (rec.provisional) {
        // The identity server opens the record; the provisional one takes its name.
        const id = `17-${state.nextId++}`;
        identity.created.push({ from: rec.id, record: id });
        for (const table of [D.VALUES, D.INSTANCES]) {
          table[id] = table[rec.id];
          delete table[rec.id];
        }
        for (const values of Object.values(D.VALUES[id] || {})) if (values.record_id === rec.id) values.record_id = id;
        for (const [tc, rid] of Object.entries(state.tcIndex)) if (rid === rec.id) state.tcIndex[tc] = id;
        Object.assign(rec, { id, provisional: false });
      }
      if (rec.state === "conflict" || rec.state === "review") continue;
      if (rec.sendError) {
        failed.push({ record: rec.id, ...rec.sendError });
        continue;
      }
      sent += rec.pending || 0;
      rec.pending = 0;
      if (rec.state === "pending") rec.state = "synced";
    }
    return { sent, skippedConflicts: 0, failed, identity };
  },

  async linkIdentity(id, tc, replace) {
    await wait(600);
    // Prototype: 10000000078 belongs to a record in a group the user cannot see.
    if (tc === "10000000078") return { outcome: "duplicate", record: "17-412", accessible: false };
    const current = state.tcIndex[tc];
    if (current === id) return { outcome: "unchanged", record: id };
    if (current) return { outcome: "duplicate", record: current, accessible: true };
    const linked = !state.unlinked.has(id);
    if (linked && !replace) return { outcome: "other_identity", record: id };
    for (const [known, rid] of Object.entries(state.tcIndex)) if (rid === id) delete state.tcIndex[known];
    state.tcIndex[tc] = id;
    state.unlinked.delete(id);
    return { outcome: linked ? "replaced" : "attached", record: id };
  },

  async conflict(id) {
    await wait(700);
    const rec = D.RECORDS.find((r) => r.id === id);
    if (!rec || !rec.conflictReview) aiFail("Bu kayıt REDCap'te bulunamadı ya da artık size açık değil.", "record_not_on_server");
    return { record: id, fetchedAt: new Date().toISOString(), ...clone(rec.conflictReview) };
  },

  async resolveConflict(id, keepServer, keepLocal) {
    await wait(300);
    const rec = D.RECORDS.find((r) => r.id === id);
    const review = rec.conflictReview;
    const both = review.both.map((d) => d.key);
    const chosen = new Set([...(keepServer || []), ...(keepLocal || [])]);
    if (both.some((k) => !chosen.has(k))) aiFail("Her alan için seçim yapın.", "conflict_choice_missing");
    const kept = review.mine.length + (keepLocal || []).length;
    Object.assign(rec, { conflictReview: null, pending: kept, state: kept ? "pending" : "synced" });
    return { kept, fromServer: review.server.length + (keepServer || []).length };
  },

  async resolveMerge(id, keepServer) {
    await wait(200);
    const rec = D.RECORDS.find((r) => r.id === id);
    const kept = (keepServer || []).length;
    rec.pending = Math.max((rec.pending || 0) - kept, 0);
    Object.assign(rec, { mergeReview: null, state: rec.pending ? "pending" : "synced" });
    return { keptServer: kept };
  },

  async sync(onProgress) {
    // Like the desktop: one server pass per selected group.
    const groups = projectOf().dags.filter((d) => state.dagSelection.includes(d.id));
    const total = 460;
    for (let i = 0; i < Math.max(groups.length, 1); i++) {
      onProgress && onProgress("dag", i, groups.length, groups[i]?.name || "");
      await wait(500);
    }
    state.lastSync = new Date().toISOString();
    return { checked: total, pulled: 3, conflicts: D.RECORDS.filter((r) => r.state === "conflict").length, lastSync: state.lastSync };
  },

  async discardChanges(id) {
    await wait(200);
    const rec = D.RECORDS.find((r) => r.id === id);
    const discarded = rec.pending || 0;
    Object.assign(rec, { pending: 0, state: "synced", sendError: null });
    return { discarded };
  },

  async addRepeat(id, kind, event, form) {
    const inst = D.INSTANCES[id];
    if (kind === "form") {
      const key = `${event}/${form}`;
      inst[key] = Math.max(inst[key] || 0, 1) + 1;
      return { key: D.ctxKey({ event, ei: 1, form, fi: inst[key] }), label: `${D.FORMS[form].label} ${inst[key]}` };
    }
    inst[event] = (inst[event] || 0) + 1;
    return { key: D.ctxKey({ event, ei: inst[event], form: eventOf(event).forms[0], fi: 1 }), label: `${eventOf(event).label} ${inst[event]}` };
  },

  async createRecord(tc, dag) {
    await wait(700);
    // Prototype: 10000000078 is in a group the user cannot see; numbers starting with 2 open offline.
    if (tc === "10000000078") return { outcome: "inaccessible", id: null, record: "17-412", created: false };
    if (state.tcIndex[tc]) {
      const id = state.tcIndex[tc];
      return { outcome: "existing", id, created: false, provisional: !!D.RECORDS.find((r) => r.id === id)?.provisional };
    }
    const offline = tc.startsWith("2");
    const id = offline ? `G-${Math.random().toString(16).slice(2, 8).toUpperCase()}` : `17-${state.nextId++}`;
    D.RECORDS.unshift({ id, initials: "—", birthYear: "", dag, done: 0, state: offline ? "pending" : "synced", updated: "Şimdi", pending: 0, provisional: offline });
    if (dag && !state.dagSelection.includes(dag)) state.dagSelection.push(dag);
    D.VALUES[id] = { "basvuru:1:hasta_bilgileri:1": { record_id: id } };
    D.INSTANCES[id] = { izlem: 0, "basvuru/mr_lezyon": 1 };
    state.tcIndex[tc] = id;
    return offline ? { outcome: "provisional", id, created: true, provisional: true } : { outcome: "created", id, created: true };
  },

  // ---------- filling the open form from documents (same shapes as services/ai_fill.py) ----------
  async aiFillState(record, key, form) {
    await wait(150);
    const st = aiStatus();
    const fieldRules = {};
    for (const f of D.FORMS[form] ? D.fieldsOf(form) : []) if (cleanRule(D.RULES.fields[f.name])) fieldRules[f.name] = cleanRule(D.RULES.fields[f.name]);
    const hidden = centralHidden();
    const fields = D.FORMS[form] ? D.fieldsOf(form).filter((f) => !["calc", "readonly", "descriptive"].includes(f.type) && f.name !== "record_id" && !hidden.has(f.name)).map((f) => f.name) : [];
    const centralFields = {};
    for (const name of fields) if (centralRule(D.CENTRAL_RULES.fields[name])) centralFields[name] = centralRule(D.CENTRAL_RULES.fields[name]);
    return { aiReady: st.ready, aiMessage: st.ready ? null : st.message, fields, formRule: cleanRule(D.RULES.forms[form]), fieldRules, extensions: [".doc", ".docx", ".jpeg", ".jpg", ".odt", ".pdf", ".png", ".rtf", ".txt"],
      central: { instructions: [...D.CENTRAL_RULES.instructions], form: centralRule(D.CENTRAL_RULES.forms[form]), fields: centralFields } };
  },
  aiFill({ form, paths, fields }, onProgress) {
    let stop = false;
    const promise = (async () => {
      if (!aiStatus().ready) throw new Error(aiStatus().message);
      const names = paths.map((p) => p.split("/").pop());
      let read = 0;
      let stopped = null;
      for (let i = 0; i < names.length; i++) {
        if (stop) { stopped = "cancelled"; break; }
        onProgress && onProgress(i, names.length, names[i]);
        await wait(700);
        read++;
      }
      onProgress && onProgress(names.length, names.length, "");
      await wait(300);
      const suggestions = read ? (D.AI_SUGGESTIONS[form] || []).filter((s) => fields.includes(s.field)).map((s, i) => ({ ...clone(s), source: names[i % read] })) : [];
      return { suggestions, tcRemoved: read && fields.includes("hasta_no") ? ["hasta_no"] : [], read, total: names.length, skipped: [], stopped, error: null };
    })();
    promise.cancel = () => { stop = true; };
    return promise;
  },

  // ---------- document import (same shapes as services/document_import.py) ----------
  async documentsState() {
    await wait(200);
    const st = aiStatus();
    return {
      forms: Object.entries(D.FORMS).map(([name, def]) => ({
        name, label: def.label, rule: cleanRule(D.RULES.forms[name]), central: centralRule(D.CENTRAL_RULES.forms[name]),
        fields: D.fieldsOf(name).filter((f) => !["calc", "readonly"].includes(f.type) && !centralHidden().has(f.name))
          .map((f) => ({ name: f.name, label: f.label, rule: cleanRule(D.RULES.fields[f.name]), central: centralRule(D.CENTRAL_RULES.fields[f.name]), extra: false }))
          .concat(D.EXTRA_FIELDS.filter((x) => x.form === name).map((x) => ({ name: x.name, label: x.label, rule: cleanRule(D.RULES.fields[x.name]), central: null, extra: true }))),
      })),
      selection: clone(state.docSelection),
      aiReady: st.ready, aiMessage: st.ready ? null : st.message,
      pendingReview: state.review?.patients?.length ? { source: state.review.source, patients: state.review.patients.length } : null,
      extensions: [".doc", ".docx", ".jpeg", ".jpg", ".odt", ".pdf", ".png", ".rtf", ".txt"],
      centralInstructions: [...D.CENTRAL_RULES.instructions],
    };
  },
  async chooseDocuments() {
    await wait(200);
    const n = (state.docPicks = (state.docPicks || 0) + 1);
    const names = [["patoloji_raporu.pdf", "mr_raporu.pdf", "poliklinik_notu.docx"], ["epikriz_2024-11.pdf", "laboratuvar_2024-11.pdf"], ["biyopsi_patoloji.pdf"]][(n - 1) % 3];
    return names.map((name) => ({ path: `/Users/ornek/Belgeler/hasta${n}/${name}`, name }));
  },
  scanDocuments(queue, scope, onProgress) {
    let stop = false;
    const promise = (async () => {
      state.docSelection = { mode: scope.mode, fields: [...(scope.fields || [])] };
      const done = [];
      const skipped = [];
      let processed = 0;
      let stopped = null;
      for (let i = 0; i < queue.length && !stopped; i++) {
        for (let d = 0; d < queue[i].docs.length; d++) {
          if (stop) { stopped = "cancelled"; break; }
          onProgress && onProgress(i, d, queue.length);
          await wait(550);
          if (/okunamaz|bozuk/.test(queue[i].docs[d].path)) skipped.push({ label: queue[i].label || `Hasta ${i + 1}`, error: `${queue[i].docs[d].path.split("/").pop()}: Dosyada okunabilir yazı bulunamadı.` });
        }
        if (stopped) break;
        processed = i + 1;
        const sample = ["q1", "q2", "q3"][i % 3];
        done.push(reviewPatient({ id: "d" + i, label: queue[i].label || (queue[i].idType === "record" ? "Kayıt " + queue[i].identifier : `Hasta ${i + 1}`), mode: queue[i].mode,
          idType: queue[i].mode === "new" ? (sample === "q1" ? null : "tc") : queue[i].idType, identifier: queue[i].mode === "new" ? (sample === "q1" ? "" : "10000000078") : queue[i].identifier,
          docs: queue[i].docs, fields: clone(D.SCAN_RESULTS[sample]) }, "documents"));
      }
      onProgress && onProgress(queue.length, 0, queue.length);
      if (done.length) state.review = { source: "documents", project: state.project, patients: done };
      return { review: done.length ? reviewPayload() : null, tcRemoved: done.length ? 1 : 0, scanned: done.length, processed, total: queue.length, skipped, stopped, error: null };
    })();
    promise.cancel = () => { stop = true; };
    return promise;
  },

  // ---------- Excel import ----------
  async chooseExcel() { await wait(200); return "/Users/ornek/Masaüstü/" + D.EXCEL_FILE.name; },
  async excelOpen(path, sheet) {
    await wait(350);
    if (sheet === "Notlar") throw new Error("Bu sayfada başlıktan sonra veri satırı yok.");
    const forms = (name) => D.FORMS[name]?.label || name;
    return {
      path, name: path.split("/").pop(), sheets: D.EXCEL_FILE.sheets, sheet: sheet || D.EXCEL_FILE.sheets[0], rows: D.EXCEL_FILE.rows,
      columns: clone(D.EXCEL_FILE.columns), patientColumn: "Hasta No", labelColumn: null, mappings: clone(D.EXCEL_MAPPING),
      fields: D.allFields().filter((f) => !["calc", "readonly"].includes(f.type)).map((f) => ({ code: f.name, label: `${f.label} · ${forms(f.form)}`, hint: f.name })),
      transforms: clone(D.TRANSFORMS),
    };
  },
  async excelImport(path, sheet, patientColumn, mappings, useLlmMapping, useLlmValues, onProgress) {
    if (!mappings.some((m) => m.field && m.col !== patientColumn) && !useLlmMapping) throw new Error("En az bir sütunu bir REDCap alanıyla eşleştirin.");
    onProgress && onProgress(0, 0, "mapping");
    await wait(500);
    if (useLlmValues) {
      for (let i = 0; i <= 6; i++) { onProgress && onProgress(i, 6, "normalizing_values"); await wait(180); }
    }
    onProgress && onProgress(0, 0, "building_patients");
    await wait(400);
    state.review = { source: "excel", project: state.project, patients: D.EXCEL_RESULTS.map((p) => reviewPatient(clone(p), "excel")) };
    const mapped = mappings.filter((m) => m.field && m.col !== patientColumn).length;
    return {
      summary: { patients: D.EXCEL_RESULTS.length, mapped: mapped + (useLlmMapping ? 1 : 0), ignored: useLlmMapping ? 1 : 2, normalized: useLlmValues ? 2 : 0,
        aiMapped: useLlmMapping ? [{ col: "Gleason", field: "gleason_primer", label: "Gleason birincil" }] : [] },
      warnings: [],
      review: reviewPayload(),
    };
  },

  // ---------- review of imported patients ----------
  async reviewState() { await wait(100); return reviewPayload(); },
  async reviewSetValue(id, field, value) {
    await wait(150);
    const p = reviewFind(id);
    if (p.approved) throw new Error("Onaylanmış hastanın değerleri değiştirilemez; önce onayı kaldırın.");
    const f = p.fields.find((x) => x.field === field);
    Object.assign(f, { value, status: hasVal(value) ? "found" : "not_found", conf: hasVal(value) ? 1 : 0, needsReview: false, reasons: [], edited: true, candidates: null });
    return clone(p);
  },
  async reviewApprove(id, approved) { await wait(120); const p = reviewFind(id); p.approved = !!approved; return clone(p); },
  async reviewApproveAll(approved) { await wait(200); state.review.patients.forEach((p) => (p.approved = !!approved)); return clone(state.review.patients); },
  async reviewClear() { await wait(100); state.review = null; return true; },
  async reviewPrepare(onProgress) {
    const approved = state.review.patients.filter((p) => p.approved);
    if (!approved.length) throw new Error("Önce gönderilecek hastaları onaylayın.");
    onProgress && onProgress(0, 0);
    await wait(500);
    const issues = [];
    for (const p of approved) {
      for (const f of p.fields) {
        const def = D.allFields().find((x) => x.name === f.field);
        if (def?.choices && hasVal(f.value) && !Array.isArray(f.value) && !def.choices.some((c) => c.code === String(f.value)))
          issues.push({ id: p.id, label: p.label, field: f.field, fieldLabel: def.label, value: String(f.value), reason: "Değer, alanın seçeneklerinden biriyle eşleşmedi." });
      }
    }
    return { repaired: 0, warnings: [], issues, needTc: approved.filter((p) => p.needsTc).map((p) => ({ id: p.id, label: p.label })), patients: clone(approved) };
  },
  async reviewSubmit(tcs, onProgress) {
    const approved = state.review.patients.filter((p) => p.approved);
    const done = [], failed = [];
    for (let i = 0; i < approved.length; i++) {
      onProgress && onProgress(i, approved.length);
      await wait(600);
      const p = approved[i];
      if (p.needsTc && !tcValid(tcs[p.id])) { failed.push({ id: p.id, label: p.label, error: "T.C. kimlik numarası gerekli." }); continue; }
      const known = p.needsTc && state.tcIndex[tcs[p.id]];
      const record = p.idType === "record" ? p.identifier : known || `17-${state.nextId++}`;
      done.push({ id: p.id, label: p.label || "Hasta", record, created: p.idType !== "record" && !known });
    }
    onProgress && onProgress(approved.length, approved.length);
    const sent = new Set(done.map((d) => d.id));
    state.review.patients = state.review.patients.filter((p) => !sent.has(p.id));
    if (!state.review.patients.length) state.review = null;
    return { done, failed, warnings: done.length ? ["PSA değeri “12,6” REDCap için “12.6” olarak gönderildi."] : [], review: reviewPayload() };
  },
  async reviewExport() { await wait(300); return "/Users/ornek/Belgeler/aktarim_sonuclari.xlsx"; },

  // Any 32-character key connects the sample project 31; one starting with 0 is refused.
  async checkConnection(token) {
    await wait(800);
    state.checked = null;
    if (!/^[0-9A-Fa-f]{32}$/.test(token.trim())) {
      throw Object.assign(new Error("Bu bir REDCap API anahtarına benzemiyor: anahtar 32 harf ve rakamdan oluşur. REDCap'te projenin API sayfasından olduğu gibi kopyalayın."), { code: "bad_token" });
    }
    if (token.startsWith("0")) {
      throw Object.assign(new Error("REDCap bu API anahtarını kabul etmedi. Anahtarı eksiksiz kopyaladığınızdan ve bu sunucuya ait olduğundan emin olun; anahtar REDCap'te yenilendiyse yenisini kullanın."), { code: "token_refused" });
    }
    state.checked = { id: "31", name: "Mesane Tümörü Kayıt Projesi", user: "dr.ornek", dag: "", canSwitchDag: false, dags: [] };
    return { projectId: "31", projectName: state.checked.name, user: "dr.ornek", dagName: null, apiImport: true, apiExport: true,
      known: state.projects.some((x) => x.id === "31") };
  },
  async saveConnection() {
    await wait(1200);
    const p = state.checked;
    if (!p) throw Object.assign(new Error("Önce bağlantıyı kontrol edin."), { code: "not_checked" });
    const replaced = state.projects.some((x) => x.id === p.id);
    state.projects = [...state.projects.filter((x) => x.id !== p.id), p];
    state.project = p.id;
    state.checked = null;
    return { projectId: p.id, projectName: p.name, replaced, warning: null, session: await mockApi.session() };
  },
  async removeProject(id) {
    await wait(250);
    state.projects = state.projects.filter((x) => x.id !== id);
    if (state.project === id) state.project = state.projects[0]?.id || null;
    return mockApi.session();
  },
  async refreshMetadata() {
    await wait(1100);
    return { forms: Object.keys(D.FORMS).length, fields: D.allFields().length };
  },
  async appInfo() {
    await wait(150);
    return { version: "0.3.0-dev", dataDir: "/Users/ornek/LLMExtractor/data", logFile: "/Users/ornek/LLMExtractor/data/llm_extractor.log", updates: true, installed: true };
  },

  // Bulk T.C. linking (administrators). The prototype's file has 1 240 rows; the
  // "Eski liste" sheet is a short one with every kind of problem.
  async bulkIdentityAccess() { await wait(400); return { allowed: true }; },
  async chooseSpreadsheet() { await wait(200); return "/Users/ornek/Masaüstü/hasta_tc_listesi.xlsx"; },
  async identitySheet(path, sheet) {
    await wait(350);
    const short = sheet === "Eski liste";
    const rows = short ? 14 : 1240;
    return {
      name: path.split("/").pop(), sheets: ["Hastalar", "Eski liste"], sheet: sheet || "Hastalar", rows,
      columns: [
        { name: "Sıra", filled: rows, validTc: 0 },
        { name: "Kayıt No", filled: rows, validTc: 0 },
        { name: "Ad Soyad", filled: rows - 3, validTc: 0 },
        { name: "T.C. Kimlik No", filled: rows - 1, validTc: rows - 3 },
      ],
      recordColumn: "Kayıt No", tcColumn: "T.C. Kimlik No",
    };
  },
  bulkLinkIdentity(path, sheet, recordCol, tcCol, skipLinked, onProgress) {
    let stop = false;
    const promise = (async () => {
      const total = sheet === "Eski liste" ? 12 : 1200;
      const step = Math.max(1, Math.round(total / 12));
      let done = 0;
      onProgress && onProgress(0, total);
      await wait(700);
      while (done < total && !stop) {
        done = Math.min(total, done + step);
        onProgress && onProgress(done, total);
        await wait(450);
      }
      for (const id of ["17-2", "17-7"]) state.unlinked.delete(id);
      const labels = {
        attached: "Bağlandı", unchanged: "Zaten bu T.C.'ye bağlıydı", skipped_linked: "Atlandı: kayıt zaten bir T.C.'ye bağlı",
        duplicate_identity: "Bu hasta başka bir kayıtta", record_has_other_identity: "Kayıt başka bir T.C.'ye bağlı",
        record_not_found: "Kayıt REDCap'te yok", invalid_tc: "T.C. geçersiz", missing_record: "Kayıt numarası boş", missing_tc: "T.C. boş",
        conflict_record: "Kayıt dosyada farklı T.C.'lerle geçiyor", conflict_tc: "T.C. dosyada başka kayıtla da geçiyor",
        repeat: "Aynı satır dosyada tekrar ediyor", not_sent: "Gönderilmedi", error: "Sunucu hatası",
      };
      const rows = [
        { row: 7, record: "17-31", outcome: "duplicate_identity", otherRecord: "17-6" },
        { row: 12, record: "17-40", outcome: "record_has_other_identity" },
        { row: 15, record: "17-902", outcome: "record_not_found" },
        { row: 21, record: "17-44", outcome: "invalid_tc" },
        { row: 22, record: "17-45", outcome: "invalid_tc" },
        { row: 30, record: "", outcome: "missing_record" },
        { row: 33, record: "17-52", outcome: "conflict_record" },
        { row: 34, record: "17-52", outcome: "conflict_record" },
        { row: 41, record: "17-60", outcome: "repeat", sameAs: 18 },
        { row: 48, record: "17-66", outcome: "missing_tc" },
      ];
      const notSent = stop ? total - done : 0;
      const counts = {};
      for (const r of rows) counts[r.outcome] = (counts[r.outcome] || 0) + 1;
      if (notSent) counts.not_sent = notSent;
      counts.attached = Math.max(0, done - 30);
      counts.unchanged = Math.min(done, 18);
      if (skipLinked) counts.skipped_linked = 26;
      const problems = rows.length;
      return {
        rows: rows.sort((a, b) => a.row - b.row), rowsShown: rows.length, rowsTotal: rows.length,
        counts, linked: counts.attached + counts.unchanged, problems, sent: done,
        stopped: stop ? "cancelled" : null, labels,
      };
    })();
    promise.cancel = () => { stop = true; };
    return promise;
  },
  async saveBulkReport() { await wait(200); return "/Users/ornek/Masaüstü/tc_yukleme_raporu.csv"; },

  async rulesState() { await wait(150); return rulesState(); },
  async saveFormRule(form, rule) {
    await wait(150);
    const r = cleanRule(rule);
    if (r) D.RULES.forms[form] = r; else delete D.RULES.forms[form];
    return rulesState();
  },
  async saveFieldRule(field, rule) {
    await wait(150);
    const r = cleanRule(rule);
    if (r) D.RULES.fields[field] = r; else delete D.RULES.fields[field];
    return rulesState();
  },
  async saveExtraField(original, field) {
    await wait(200);
    if (!field.name || !field.label || !field.form) aiFail("Form, alan adı ve etiket gerekli.", "extra_field_invalid");
    if (!/^[a-z][a-z0-9_]*$/.test(field.name)) aiFail("Alan adı küçük harfle başlamalı; yalnızca küçük harf, rakam ve alt çizgi içerebilir.", "extra_field_invalid");
    const taken = rulesState().fields.map((f) => f.code).concat(D.EXTRA_FIELDS.filter((f) => f.name !== original).map((f) => f.name));
    if (taken.includes(field.name)) aiFail("Bu alan adı projede zaten var. Başka bir ad seçin.", "extra_field_exists");
    const choices = (field.choices || []).filter((c) => c.code || c.label);
    if (["radio", "dropdown", "checkbox"].includes(field.type) && !choices.length) aiFail("Seçenekli alanlara en az bir seçenek ekleyin.", "extra_field_invalid");
    const item = { ...field, choices: field.type === "yesno" && !choices.length ? [{ code: "1", label: "Evet" }, { code: "0", label: "Hayır" }] : choices };
    const i = D.EXTRA_FIELDS.findIndex((f) => f.name === original);
    if (i >= 0) D.EXTRA_FIELDS[i] = item; else D.EXTRA_FIELDS.push(item);
    return rulesState();
  },
  async removeExtraField(name) {
    await wait(150);
    const i = D.EXTRA_FIELDS.findIndex((f) => f.name === name);
    if (i >= 0) D.EXTRA_FIELDS.splice(i, 1);
    delete D.RULES.fields[name];
    return rulesState();
  },
  async aiStatus() { await wait(150); return aiStatus(); },
  async testModel(draft) {
    await wait(900);
    if (draft) {
      const problem = aiDraftProblem(draft);
      if (problem) aiFail(problem, "ai_override_invalid");
      if (/fail|hata/.test(draft.base_url)) aiFail("Yapay zekâ sunucusu denenemedi: Sunucuya ulaşılamadı. Adresi ve ağ bağlantısını kontrol edin.", "ai_test_failed");
      return { latencyMs: 640, model: draft.model, server: hostOf(draft.base_url), answered: true };
    }
    const st = aiStatus();
    if (!st.ready) aiFail(st.message, "ai_not_configured");
    return { latencyMs: 820, model: st.model, server: st.server, answered: true };
  },
  async aiSaveOverride(draft) {
    await wait(250);
    if (NOT_ADMIN) aiFail("Bu ayarı yalnızca uygulama yöneticileri değiştirebilir.", "admin_only");
    const problem = aiDraftProblem(draft);
    if (problem) aiFail(problem, "ai_override_invalid");
    const o = state.ai.override;
    Object.assign(o, {
      enabled: draft.enabled !== false, protocol: draft.protocol === "ollama" ? "ollama" : "openai_compatible",
      baseUrl: String(draft.base_url).trim().replace(/\/+$/, ""), model: String(draft.model).trim(),
      maxTokens: draft.max_tokens || null, timeoutSeconds: draft.timeout_seconds || null, contextWindow: draft.context_window || null,
      temperature: draft.temperature === "" || draft.temperature == null ? null : +draft.temperature,
      thinking: draft.thinking || "", structuredOutput: draft.structured_output !== false, requestOptions: draft.request_options || "",
      hasKey: draft.key ? true : draft.clear_key ? false : o.hasKey,
    });
    return aiStatus();
  },
  async aiUseOverride(on) {
    await wait(150);
    const o = state.ai.override;
    if (on && !(o.baseUrl && o.model)) aiFail("Önce sunucu adresini ve model adını kaydedin.", "ai_override_invalid");
    o.enabled = !!on;
    return aiStatus();
  },
  async checkUpdates() { await wait(900); return { current: "0.3.0-dev", newer: false, version: null, notes: "" }; },
  async installUpdate() { await wait(200); return true; },
  async openDataFolder() { await wait(100); return true; },
  async openLogFile() { await wait(100); return true; },
  async openClassic() { await wait(200); return true; },
};
