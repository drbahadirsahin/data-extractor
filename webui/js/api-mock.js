// Sample answers for the browser prototype (scripts/serve_webui.py).
// Same calls and shapes as the desktop bridge in api.js, answered from mock-data.js.
import * as D from "./mock-data.js";

const wait = (ms) => new Promise((r) => setTimeout(r, ms));
const hasVal = (v) => (Array.isArray(v) ? v.length > 0 : v !== undefined && v !== null && String(v).trim() !== "");
const clone = (x) => JSON.parse(JSON.stringify(x));
const NOT_ADMIN = new URLSearchParams(location.search).has("user");
// ?new starts as on a fresh computer: no project connected yet.
const FRESH = new URLSearchParams(location.search).has("new");

const state = {
  projects: FRESH ? [] : clone(D.PROJECTS), checked: null,
  project: FRESH ? null : "17", dag: "marmara", dagSelection: ["marmara"], lastSync: FRESH ? null : "Bugün 09:30", nextId: 15,
  tcIndex: { "10000000146": "17-6" },
  // Older records nobody has bound to a patient yet.
  unlinked: new Set(["17-2", "17-7", "17-9", "17-12"]),
};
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
    };
  },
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

  async aiFill({ form, fields }, onProgress) {
    const steps = ["Belgeler okunuyor", "Metin hazırlanıyor", "Yapay zekâ yanıtı bekleniyor", "Değerler REDCap biçimine çevriliyor"];
    for (let i = 0; i < steps.length; i++) {
      onProgress && onProgress(i, steps.length, steps[i]);
      await wait(650);
    }
    return (D.AI_SUGGESTIONS[form] || []).filter((s) => fields.includes(s.field));
  },

  // Document scan (prototype only): the results wait in the same review list as Excel's.
  async scan(queue, onProgress) {
    for (let i = 0; i < queue.length; i++) {
      for (let d = 0; d < queue[i].docs.length; d++) {
        onProgress && onProgress(i, d, queue.length);
        await wait(550);
      }
    }
    onProgress && onProgress(queue.length, 0, queue.length);
    const patients = queue.map((q) => reviewPatient({ ...q, fields: clone(D.SCAN_RESULTS[q.id] || D.SCAN_RESULTS.q3) }, "documents"));
    state.review = { source: "documents", project: state.project, patients };
    return reviewPayload();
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

  async testModel() { await wait(900); return { ok: true, latencyMs: 820 }; },
  async checkUpdates() { await wait(900); return { current: "0.3.0-dev", newer: false, version: null, notes: "" }; },
  async installUpdate() { await wait(200); return true; },
  async openDataFolder() { await wait(100); return true; },
  async openLogFile() { await wait(100); return true; },
  async openClassic() { await wait(200); return true; },
};
