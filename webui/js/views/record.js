import { html, useState, useEffect } from "../lib.js";
import { icon, StatusIcon } from "../icons.js";
import { api } from "../api.js";
import { S, set, useStore, go, toast, bump, openModal, closeModal } from "../store.js";
import { useLoad, hasVal, sameVal, displayValue, confirmBox, Combo, FileList, editRules, ruleSummary, errorText, dagNameOf, Modal, tcValid } from "../ui.js";
import { stateBadge, openRecord, refreshSession, sendReport } from "./records.js";

const clone = (x) => JSON.parse(JSON.stringify(x));
const COMPLETION = { 0: "Tamamlanmadı", 1: "Doğrulanmadı", 2: "Tamamlandı" };

// ---------- form state actions ----------
export function dirtyNames(f) {
  if (!f || f.loading || f.error) return [];
  const keys = new Set([...Object.keys(f.saved), ...Object.keys(f.values)]);
  return [...keys].filter((k) => !sameVal(f.saved[k], f.values[k]));
}
const isDirty = (f) => dirtyNames(f).length > 0;
export const formIsDirty = () => isDirty(S.form);

async function loadForm(id, key) {
  set({ form: { loading: true, record: id, key } });
  try {
    const { visible, calc, status, required, missing, filled, ...f } = await api.form(id, key);
    if (S.form && S.form.key === key && S.form.record === id) {
      set({ form: { ...f, saved: clone(f.values), ev: { visible, calc, status, required, missing, filled } }, showMissing: false });
    }
  } catch (err) {
    if (S.form && S.form.key === key) set({ form: { error: errorText(err), record: id, key } });
  }
}

// Branching logic and calculations are worked out in Python, so the page asks again
// after each change; only the newest answer is used.
let evalSeq = 0;
function setValue(name, value) {
  const f = S.form;
  const values = { ...f.values, [name]: value };
  set({ form: { ...f, values } });
  const seq = ++evalSeq;
  api.evaluate(f.record, f.key, values).then(
    (ev) => seq === evalSeq && S.form && S.form.key === f.key && set({ form: { ...S.form, ev } }),
    () => {}
  );
}

function showMissing() {
  set({ showMissing: true });
  requestAnimationFrame(() => document.querySelector(".row.missing")?.scrollIntoView({ block: "center", behavior: "smooth" }));
}

let saving = false;
export async function saveForm(send) {
  const f = S.form;
  if (!f || f.loading || f.error || saving) return false;
  if (f.ev.missing > 0 && !S.showMissing && isDirty(f)) {
    const answer = await confirmBox({
      title: "Zorunlu alanlar boş",
      body: `${f.ev.missing} zorunlu alan henüz doldurulmadı. Formu bu haliyle kaydedip daha sonra tamamlayabilirsiniz.`,
      ok: send ? "Yine de kaydet ve gönder" : "Yine de kaydet",
      cancel: "Boş alanlara dön",
    });
    if (answer !== "ok") {
      showMissing();
      return false;
    }
  }
  saving = true;
  set({ busy: send ? "Gönderiliyor…" : "Kaydediliyor…" });
  try {
    let changed = 0;
    if (isDirty(f)) {
      ({ changed } = await api.saveForm(f.record, f.key, f.values));
      if (S.form && S.form.key === f.key) set({ form: { ...S.form, saved: clone(f.values) } });
    }
    if (send) {
      const res = await api.send([f.record]);
      sendReport(res);
      followSettled(res, f.record);
    } else toast(changed ? `${changed} değişiklik bu bilgisayara kaydedildi. Göndermek için “Kaydet ve gönder”i kullanın.` : "Kaydedilecek yeni değişiklik yok.", "ok");
    return true;
  } catch (err) {
    toast(errorText(err), "danger");
    return false;
  } finally {
    saving = false;
    set({ busy: null });
    await refreshSession();
    bump();
  }
}

export async function leaveFormGuard() {
  const f = S.form;
  if (!isDirty(f)) return true;
  const answer = await confirmBox({
    title: "Kaydedilmemiş değişiklikler",
    body: `Bu formda ${dirtyNames(f).length} değişiklik henüz kaydedilmedi.`,
    ok: "Kaydet ve devam et",
    extra: "Kaydetmeden devam et",
    cancel: "Formda kal",
  });
  if (answer === "ok") return saveForm(false);
  return answer === "extra";
}

async function selectKey(key) {
  if (key !== S.key && !(await leaveFormGuard())) return;
  set({ key, view: "form", drawer: false });
}

async function addRepeat(id, option) {
  if (!(await leaveFormGuard())) return;
  try {
    const res = await api.addRepeat(id, option.kind, option.event, option.form);
    bump();
    set({ key: res.key, view: "form", drawer: false, form: null });
    toast(`${res.label} eklendi. Alanları doldurup kaydedin.`, "ok");
  } catch (err) {
    toast(errorText(err), "danger");
  }
}

const repeatOption = (tree, kind, event, form = "") =>
  (tree.repeatOptions || []).find((o) => o.kind === kind && o.event === event && (kind !== "form" || o.form === form));

const firstKey = (tree) => {
  for (const ev of tree.events) for (const inst of ev.instances) for (const fm of inst.forms) if (fm.items.length) return fm.items[0].key;
  return null;
};
const hasKey = (tree, key) => tree.events.some((ev) => ev.instances.some((inst) => inst.forms.some((fm) => fm.items.some((it) => it.key === key))));

// ---------- record view ----------
export function RecordView() {
  const s = useStore();
  const id = s.recordId;
  const { data: tree, error } = useLoad(() => (id ? api.record(id) : Promise.resolve(null)), [id, s.version]);

  const key = tree && (s.key && hasKey(tree, s.key) ? s.key : firstKey(tree));
  // Also when an action dropped the loaded form (sent, undone, merged): it is read again.
  useEffect(() => {
    if (id && key && s.view === "form" && (!s.form || s.form.key !== key || s.form.record !== id)) loadForm(id, key);
  }, [id, key, s.view, !s.form]);

  if (!id) {
    return html`<div class="page"><div class="empty">${icon("records")}<strong>Kayıt seçilmedi</strong>
      <button class="btn primary" onClick=${() => go("records")}>Kayıtlara dön</button></div></div>`;
  }
  if (error) {
    return html`<div class="page"><div class="page-in"><div class="notice danger">${icon("alert")}
      <div class="txt"><strong>Kayıt açılamadı.</strong><span> ${errorText(error)}</span></div>
      <button class="btn sm" onClick=${() => go("records")}>Kayıtlara dön</button></div></div></div>`;
  }
  if (!tree) return html`<div class="page"><p class="muted">Kayıt açılıyor…</p></div>`;

  return html`<div class="record">
    <${RecordHead} tree=${tree} />
    <${Rail} tree=${tree} current=${key} view=${s.view} />
    ${s.view === "overview" ? html`<${Overview} tree=${tree} />` : html`<${FormSheet} tree=${tree} />`}
    ${s.drawer && s.view === "form" && s.form && !s.form.loading && !s.form.error && html`<${AIDrawer} />`}
  </div>`;
}

function RecordHead({ tree }) {
  const s = useStore();
  const i = s.records.findIndex((r) => r.id === tree.id);
  const prev = i > 0 ? s.records[i - 1].id : null;
  const next = i >= 0 && i < s.records.length - 1 ? s.records[i + 1].id : null;
  const label = i >= 0 ? s.records[i].label : "";
  const group = s.session.dags.length ? dagNameOf(s.session, tree.dag || (i >= 0 ? s.records[i].dag : "")) : "";
  const goTo = async (rid) => {
    if (!rid || !(await leaveFormGuard())) return;
    openRecord(rid);
  };
  return html`<header class="rec-head">
    <button class="btn ghost back" aria-label="Kayıtlara dön" onClick=${() => go("records")}>${icon("arrowLeft")}<span class="back-lbl">Kayıtlar</span></button>
    <div class="rec-id"><span class="rid">${tree.id}</span><span class="rec-meta">${[label, group].filter(Boolean).join(" · ")}</span></div>
    ${stateBadge(tree)}
    ${tree.identity === "none" && html`<button class="btn sm" title="Bu kayıt henüz bir hastaya bağlı değil" onClick=${() => linkIdentity(tree)}>${icon("user")} T.C. bağla</button>`}
    ${tree.identity === "linked" && html`<button class="btn ghost sm id-linked" title="Kayıt bir hastaya bağlı; değiştirmek için tıklayın" onClick=${() => linkIdentity(tree)}>${icon("check")} T.C. bağlı</button>`}
    <div class="spacer"></div>
    <div class="pager">
      <button class="icon-btn" aria-label="Önceki kayıt" title="Önceki kayıt" disabled=${!prev} onClick=${() => goTo(prev)}>${icon("chevLeft")}</button>
      <button class="icon-btn" aria-label="Sonraki kayıt" title="Sonraki kayıt" disabled=${!next} onClick=${() => goTo(next)}>${icon("chevRight")}</button>
    </div>
  </header>`;
}

const groupStatus = (items) =>
  !items.length ? "empty" : items.every((i) => i.status === "complete") ? "complete" : items.some((i) => i.status !== "empty") ? "partial" : "empty";

function Rail({ tree, current, view }) {
  const [closed, setClosed] = useState({});
  const on = (key) => view === "form" && key === current;
  const formItems = (ev, inst) => inst.forms.map((fm) => {
    if (!fm.repeating) {
      const it = fm.items[0];
      return html`<button class="rail-item" aria-current=${on(it.key)} onClick=${() => selectKey(it.key)}>
        <${StatusIcon} status=${it.status} /><span class="lbl">${fm.label}</span></button>`;
    }
    const option = repeatOption(tree, "form", ev.id, fm.name);
    return html`<div>
      <div class="rail-item" style="cursor:default">
        <${StatusIcon} status=${groupStatus(fm.items)} />
        <span class="lbl">${fm.label}</span>
        ${option && fm.items.length > 0 && html`<button class="mini-add" title=${"Yeni " + fm.label.toLocaleLowerCase("tr") + " ekle"} aria-label=${"Yeni " + fm.label.toLocaleLowerCase("tr") + " ekle"}
          onClick=${() => addRepeat(tree.id, option)}>${icon("plus")}</button>`}
      </div>
      ${fm.items.map((it) => html`<button class="rail-item sub" aria-current=${on(it.key)} onClick=${() => selectKey(it.key)}>
          <${StatusIcon} status=${it.status} /><span class="lbl">${fm.label} ${it.fi}</span></button>`)}
      ${option && fm.items.length === 0 && html`<button class="add-line sub" onClick=${() => addRepeat(tree.id, option)}>${icon("plus")} Ekle</button>`}
    </div>`;
  });

  return html`<nav class="rail" aria-label="Olaylar ve formlar">
    <button class="rail-item" aria-current=${view === "overview"} onClick=${async () => { if (await leaveFormGuard()) set({ view: "overview", drawer: false }); }}>
      ${icon("grid")}<span class="lbl">Kayıt özeti</span></button>
    ${tree.events.map((ev) => {
      const open = !closed[ev.id];
      const option = ev.repeating && repeatOption(tree, "event", ev.id);
      return html`<div class="ev" key=${ev.id}>
        <button class="ev-head" aria-expanded=${open} onClick=${() => setClosed({ ...closed, [ev.id]: open })}>
          ${icon("chevDown")} ${ev.label}${ev.repeating && html`<span class="count">${ev.instances.length}</span>`}
        </button>
        ${open && (ev.repeating
          ? html`${ev.instances.map((inst) => html`<div><div class="inst-label">${ev.label} ${inst.n}</div>${formItems(ev, inst)}</div>`)}
              ${ev.instances.length === 0 && html`<p class="help" style="padding:2px 10px">Henüz ${ev.label.toLocaleLowerCase("tr")} eklenmedi.</p>`}
              ${option && html`<button class="add-line" onClick=${() => addRepeat(tree.id, option)}>${icon("plus")} Yeni ${ev.label.toLocaleLowerCase("tr")} ekle</button>`}`
          : ev.instances.map((inst) => formItems(ev, inst)))}
      </div>`;
    })}
    <div class="legend" aria-label="Simgelerin anlamı">
      <span><${StatusIcon} status="complete" /> Tamamlandı</span>
      <span><${StatusIcon} status="partial" /> Zorunlu alan eksik</span>
      <span><${StatusIcon} status="empty" /> Veri yok</span>
    </div>
  </nav>`;
}

// ---------- unsent changes the server refused ----------
// A provisional record that the server settled lives on under another number, or not at all.
export function followSettled(res, id) {
  const ident = (res && res.identity) || {};
  const moved = [...(ident.created || []), ...(ident.merged || [])].find((item) => item.from === id);
  if (moved) openRecord(moved.record);
  else if ((ident.removed || []).some((item) => item.from === id)) go("records");
}

async function retrySend(tree) {
  if (!(await leaveFormGuard())) return;
  set({ busy: "Gönderiliyor…" });
  try {
    const res = await api.send([tree.id]);
    sendReport(res);
    followSettled(res, tree.id);
  } catch (err) {
    toast(errorText(err), "danger");
  } finally {
    set({ busy: null, form: null });
    await refreshSession();
    bump();
  }
}

async function discardChanges(tree) {
  const answer = await confirmBox({
    title: "Değişiklikleri geri al",
    body: `Bu kayıtta bu bilgisayarda yapılan ve gönderilemeyen ${tree.pending} değişiklik silinecek; alanlar son eşitlemedeki değerlerine döner. Bu işlem geri alınamaz.`,
    ok: "Değişiklikleri sil",
    cancel: "Vazgeç",
  });
  if (answer !== "ok") return;
  try {
    const res = await api.discardChanges(tree.id);
    toast(`${res.discarded} değişiklik geri alındı.`, "ok");
  } catch (err) {
    toast(errorText(err), "danger");
  } finally {
    set({ form: null });
    await refreshSession();
    bump();
  }
}

// ---------- binding a record to its patient ----------
function LinkIdentityModal({ tree }) {
  const [tc, setTc] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [answer, setAnswer] = useState(null);
  const ok = tcValid(tc);
  const linked = tree.identity === "linked";
  const link = async (replace) => {
    setBusy(true);
    setError("");
    try {
      const res = await api.linkIdentity(tree.id, tc, replace);
      if (["attached", "replaced", "unchanged"].includes(res.outcome)) closeModal(res);
      else setAnswer(res);
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  };
  const other = answer?.outcome === "other_identity";
  return html`<${Modal} title=${linked ? "Hasta kimliğini değiştir" : "Kaydı hastaya bağla"} onClose=${() => closeModal(null)}
    footer=${html`<button class="btn ghost" onClick=${() => closeModal(null)}>Vazgeç</button>
      ${other
        ? html`<button class="btn danger" disabled=${busy} onClick=${() => link(true)}>${busy ? "Değiştiriliyor…" : "Yine de değiştir"}</button>`
        : html`<button class="btn primary" disabled=${!ok || busy} onClick=${() => link(false)}>${busy ? "Kontrol ediliyor…" : "Bağla"}</button>`}`}>
    <p>${linked
      ? "Bu kayıt bir hastaya bağlı. Yanlış hastaya bağlandıysa doğru T.C. kimlik numarasını girin."
      : "Bu kayıt henüz bir hastaya bağlı değil. Hastanın T.C. kimlik numarasını girdiğinizde aynı hasta için bu projede ikinci bir kayıt açılamaz ve hasta internet yokken de aranabilir."}</p>
    <div class="fld">
      <label for="li-tc">T.C. kimlik numarası</label>
      <input id="li-tc" class="input w-m" inputmode="numeric" maxlength="11" autocomplete="off" value=${tc}
        onInput=${(e) => { setTc(e.target.value.replace(/\D/g, "")); setAnswer(null); }} />
      ${tc.length === 11 && !ok ? html`<span class="err">Bu numara geçerli bir T.C. kimlik numarası değil.</span>`
        : html`<span class="help">Numaranın kendisi hiçbir yerde saklanmaz. Bağlamak için internet bağlantısı gerekir.</span>`}
    </div>
    ${error && html`<div class="notice danger">${icon("alert")}<div class="txt">${error}</div></div>`}
    ${answer?.outcome === "duplicate" && answer.accessible && html`<div class="notice warn">${icon("alert")}<div class="txt">
      <strong>Bu hasta bu projede zaten ${answer.record} numaralı kayıtta.</strong>
      <span> Bir hastanın tek kaydı olabilir; bu kayıt bağlanmadı. İki kayıt aynı hastaya aitse REDCap'te birleştirilmeleri gerekir.</span></div>
      <button class="btn sm" onClick=${() => { closeModal(null); openRecord(answer.record); }}>Kaydı aç</button></div>`}
    ${answer?.outcome === "duplicate" && !answer.accessible && html`<div class="notice danger">${icon("lock")}<div class="txt">
      <strong>Bu hasta bu projede erişiminiz olmayan bir grupta kayıtlı (kayıt ${answer.record}).</strong>
      <span> Bu kayıt bağlanmadı. Gerekirse REDCap yöneticinize kayıt numarasıyla başvurun.</span></div></div>`}
    ${other && html`<div class="notice warn">${icon("alert")}<div class="txt">
      <strong>Bu kayıt başka bir hastaya bağlı.</strong>
      <span> Değiştirirseniz kayıt bu T.C. kimlik numarasının hastasına bağlanır, önceki bağlantı kaldırılır.</span></div></div>`}
  <//>`;
}

async function linkIdentity(tree) {
  const res = await openModal(LinkIdentityModal, { tree });
  if (!res) return;
  toast(res.outcome === "unchanged" ? "Kayıt zaten bu hastaya bağlı." : res.outcome === "replaced" ? "Kaydın hastası değiştirildi." : "Kayıt hastaya bağlandı.", "ok");
  bump();
}

// ---------- records opened offline, and their merge into an existing record ----------
function Provisional({ tree }) {
  const s = useStore();
  if (!tree.provisional) return null;
  const error = tree.provisional.error;
  return html`<div class=${"notice " + (error ? "danger" : "info")}>${icon(error ? "alert" : "clock")}
    <div class="txt"><strong>Geçici kayıt: internet yokken açıldı, sunucuda henüz doğrulanmadı.</strong>
      <span> Gönderirken hasta yeni ise REDCap'te kayıt açılır; zaten kayıtlıysa değerler mevcut kayda aktarılır.
        Hasta erişiminiz olmayan bir grupta kayıtlıysa bu geçici kayıt silinir.</span>
      ${error && html`<span> Son deneme: ${error}</span>`}</div>
    <button class="btn sm" disabled=${!!s.busy} onClick=${() => retrySend(tree)}>${icon("send")} Şimdi gönder</button>
  </div>`;
}

function MergeReview({ tree }) {
  const s = useStore();
  const review = tree.mergeReview;
  const [choice, setChoice] = useState({});
  if (!review) return null;
  const rows = review.differences;
  const ready = rows.every((d) => choice[d.key]);
  const apply = async () => {
    const keepServer = rows.filter((d) => choice[d.key] === "server").map((d) => d.key);
    set({ busy: "Kaydediliyor…" });
    try {
      await api.resolveMerge(tree.id, keepServer);
      toast("Seçimleriniz kaydedildi. Değişiklikler gönderilmeye hazır.", "ok");
    } catch (err) {
      toast(errorText(err), "danger");
    } finally {
      set({ busy: null, form: null });
      await refreshSession();
      bump();
    }
  };
  const pick = (key, value) => setChoice({ ...choice, [key]: value });
  return html`<div class="notice warn merge-review">${icon("alert")}
    <div class="txt">
      <strong>Geçici kayıt ${review.from}, hastanın bu kaydıyla birleştirildi.</strong>
      <span> ${rows.length} alanda REDCap'teki değer çevrimdışı girilen değerden farklı. Her alan için kalacak değeri seçin; seçim bitene kadar bu kayıt gönderilmez.</span>
      <table class="data merge-table">
        <thead><tr><th>Alan</th><th>REDCap'teki değer</th><th>Bu bilgisayarda girilen</th></tr></thead>
        <tbody>${rows.map((d) => html`<tr key=${d.key}>
          <td>${d.label}${d.instance && d.instance !== "1" ? html` <span class="muted">(${d.instance})</span>` : ""}</td>
          <td><label class="choice"><input type="radio" name=${"m-" + d.key} checked=${choice[d.key] === "server"} onChange=${() => pick(d.key, "server")} /> ${d.serverText}</label></td>
          <td><label class="choice"><input type="radio" name=${"m-" + d.key} checked=${choice[d.key] === "local"} onChange=${() => pick(d.key, "local")} /> ${d.localText}</label></td>
        </tr>`)}</tbody>
      </table>
      <div class="row-actions">
        <button class="btn sm" onClick=${() => setChoice(Object.fromEntries(rows.map((d) => [d.key, "server"])))}>Hepsinde REDCap'teki kalsın</button>
        <button class="btn sm" onClick=${() => setChoice(Object.fromEntries(rows.map((d) => [d.key, "local"])))}>Hepsinde girdiğim kalsın</button>
        <button class="btn sm primary" disabled=${!ready || !!s.busy} onClick=${apply}>Seçimleri uygula</button>
      </div>
    </div>
  </div>`;
}

function RecordNotices({ tree }) {
  return html`<${MergeReview} key=${tree.id} tree=${tree} /><${Provisional} tree=${tree} /><${SendFailure} tree=${tree} />`;
}

function SendFailure({ tree }) {
  const s = useStore();
  const e = tree.sendError;
  if (!e || !tree.pending || tree.provisional) return null;
  return html`<div class="notice danger send-failure">${icon("alert")}
    <div class="txt"><strong>Bu kayıttaki ${tree.pending} değişiklik REDCap'e gönderilemedi.</strong>
      <span> ${e.message}</span>
      ${e.detail && html`<details><summary>REDCap'in yanıtı</summary><code>${e.detail}</code></details>`}</div>
    <button class="btn sm" disabled=${!!s.busy} onClick=${() => retrySend(tree)}>Tekrar gönder</button>
    <button class="btn sm" disabled=${!!s.busy} onClick=${() => discardChanges(tree)}>Değişiklikleri geri al</button>
  </div>`;
}

// ---------- overview grid ----------
function Overview({ tree }) {
  const cols = tree.events.flatMap((ev) => (ev.instances.length ? ev.instances.map((inst) => ({ ev, inst })) : [{ ev, inst: null }]));
  const forms = [...new Map(tree.events.flatMap((ev) => ev.instances.flatMap((inst) => inst.forms)).map((f) => [f.name, f])).values()];
  const eventHasForm = (ev, name) => ev.instances.some((inst) => inst.forms.some((x) => x.name === name));
  const eventOptions = tree.events.map((e) => e.repeating && repeatOption(tree, "event", e.id)).filter(Boolean);
  return html`<div class="sheet-area"><${RecordNotices} tree=${tree} /><article class="sheet">
    <header class="sheet-head"><div><h2>Kayıt özeti</h2><p class="sub">Tüm olaylardaki formların durumu. Açmak için bir simgeye tıklayın.</p></div></header>
    <div class="scroll" style="overflow-x:auto">
      <table class="grid-table">
        <thead><tr><th>Form</th>${cols.map(({ ev, inst }) => html`<th>${ev.label}${ev.repeating && inst ? " " + inst.n : ""}</th>`)}</tr></thead>
        <tbody>${forms.map((f) => html`<tr>
          <th>${f.label}</th>
          ${cols.map(({ ev, inst }) => {
            const fm = inst && inst.forms.find((x) => x.name === f.name);
            if (!fm) return html`<td class="cell-na">${eventHasForm(ev, f.name) ? "" : "—"}</td>`;
            return html`<td>${fm.items.map((it) => html`<button class="cell-btn" title=${`${f.label}${fm.repeating ? " " + it.fi : ""}`}
              onClick=${() => set({ key: it.key, view: "form" })}><${StatusIcon} status=${it.status} /></button>`)}</td>`;
          })}
        </tr>`)}</tbody>
      </table>
    </div>
  </article></div>
  <div class="actionbar">
    <span class="ab-status">${icon("info")} ${eventOptions.length ? "Tekrarlanan olaylar için yeni sütun ekleyebilirsiniz." : `${tree.complete} / ${tree.total} form tamamlandı.`}</span>
    ${eventOptions.map((o) => html`<button class="btn" onClick=${() => addRepeat(tree.id, o)}>${icon("plus")} ${o.label}</button>`)}
  </div>`;
}

// ---------- form sheet ----------
function FormSheet({ tree }) {
  const s = useStore();
  const f = s.form;
  useEffect(() => {
    const onKey = (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
        e.preventDefault();
        saveForm(false);
      }
    };
    addEventListener("keydown", onKey);
    return () => removeEventListener("keydown", onKey);
  }, []);
  if (f && f.error) {
    return html`<div class="sheet-area"><div class="notice danger">${icon("alert")}<div class="txt"><strong>Form açılamadı.</strong><span> ${f.error}</span></div>
      <button class="btn sm" onClick=${() => loadForm(f.record, f.key)}>Tekrar dene</button></div></div>`;
  }
  if (!f || f.loading) return html`<div class="sheet-area"><div class="sheet"><div class="sheet-head"><p class="muted">Form açılıyor…</p></div></div></div>`;

  const sugg = s.sugg[f.key] || {};
  const suggCount = Object.keys(sugg).length;
  const dirty = dirtyNames(f);
  const ev = f.ev;
  const reqDone = ev.required - ev.missing;
  const instanceText = f.repeating && f.instance ? ` ${f.instance}` : "";
  const openAI = () => set({ drawer: true });
  const acceptAll = () => {
    for (const [name, sg] of Object.entries(sugg)) setValue(name, sg.value);
    set({ sugg: { ...S.sugg, [f.key]: {} } });
    toast(`${suggCount} öneri forma işlendi. Kaydetmeyi unutmayın.`, "ok");
  };

  return html`
    <div class="sheet-area">
      <div style="max-width:1000px;margin:0 auto">
        <${RecordNotices} tree=${tree} />
        ${tree.state === "conflict" && html`<div class="notice danger">${icon("alert")}<div class="txt"><strong>Bu kayıt sunucuda başka biri tarafından da değiştirildi.</strong>
          <span> Göndermeden önce farklı olan değerleri karşılaştırın.</span></div><button class="btn sm" onClick=${() => toast("Karşılaştırma ekranı henüz yeni arayüze taşınmadı.")}>Farkları göster</button></div>`}
        ${suggCount > 0 && html`<div class="notice mark">${icon("sparkle")}
          <div class="txt"><strong>Yapay zekâ ${suggCount} alan için öneri buldu.</strong> Sarı işaretli alanları kontrol edip kabul edin ya da reddedin.</div>
          <button class="btn sm" onClick=${() => set({ sugg: { ...S.sugg, [f.key]: {} } })}>Tümünü reddet</button>
          <button class="btn sm primary" onClick=${acceptAll}>Tümünü kabul et</button>
        </div>`}
      </div>
      <article class="sheet" aria-labelledby="form-title">
        <header class="sheet-head">
          <div>
            <h2 id="form-title">${f.label}${instanceText}</h2>
            <p class="sub">${[f.eventLabel, "Kayıt " + f.record].filter(Boolean).join(" · ")}</p>
          </div>
          ${ev.required > 0 ? html`<div class="req-meter">
            <b>Zorunlu alanlar: ${reqDone} / ${ev.required}</b>
            <span class="meter"><i style=${`width:${Math.round((reqDone / ev.required) * 100)}%;${ev.missing ? "background:var(--warn)" : ""}`}></i></span>
            ${ev.missing > 0 && html`<button class="link small" onClick=${showMissing}>Boş zorunlu alanları göster</button>`}
          </div>` : html`<span class="badge">Zorunlu alan yok</span>`}
        </header>
        ${f.sections.map((sec) => {
          const fields = sec.fields.filter((fl) => ev.visible[fl.name] !== false);
          if (!fields.length) return null;
          return html`<section>
            ${sec.title && html`<h3 class="band">${sec.title}</h3>`}
            ${fields.map((fl) => html`<${FieldRow} key=${fl.name} field=${fl} value=${f.values[fl.name]} calc=${ev.calc[fl.name]}
              dirty=${dirty.includes(fl.name)} sugg=${sugg[fl.name]} showMissing=${s.showMissing} formKey=${f.key} />`)}
          </section>`;
        })}
        <footer class="sheet-foot">
          <span class="lab">REDCap form durumu</span>
          <span class="badge">${COMPLETION[f.completion] || "Belirtilmemiş"}</span>
          <span class="help">Bu durum REDCap'te değiştirilir; buradan gönderilmez.</span>
        </footer>
      </article>
    </div>
    <div class="actionbar">
      ${!s.drawer && html`<button class="btn ai" onClick=${openAI}>${icon("sparkle")} Yapay zekâ ile doldur</button>`}
      <span class=${"ab-status" + (isDirty(f) ? " dirty" : "")}>
        ${s.busy ? html`<span class="spin"></span> ${s.busy}`
          : isDirty(f) ? html`${icon("edit")} ${dirty.length} alanda kaydedilmemiş değişiklik`
          : tree.pending ? html`${icon("clock")} Bu kayıtta ${tree.pending} değişiklik gönderilmeyi bekliyor`
          : html`${icon("check")} Tüm değişiklikler kaydedildi ve gönderildi`}
      </span>
      <button class="btn" disabled=${!isDirty(f) || !!s.busy} onClick=${() => saveForm(false)} title="Ctrl+S">${icon("check")} Kaydet</button>
      <button class="btn primary" disabled=${(!isDirty(f) && !tree.pending) || !!s.busy || tree.state === "conflict" || tree.state === "review"} onClick=${() => saveForm(true)}
        title=${tree.state === "conflict" ? "Çakışma çözülmeden gönderilemez" : tree.state === "review" ? "Önce farklı değerleri seçin" : ""}>${icon("send")} Kaydet ve gönder</button>
    </div>`;
}

function FieldRow({ field, value, calc, dirty, sugg, showMissing, formKey }) {
  if (field.type === "descriptive") return html`<div class="row"><p class="desc">${field.label}</p></div>`;
  const editable = !["calc", "readonly"].includes(field.type) && !field.readOnly;
  const missing = showMissing && field.req && editable && !hasVal(value);
  const cls = ["row", missing && "missing", sugg && "suggested", dirty && "dirty", field.when && "cond"].filter(Boolean).join(" ");
  const id = "f-" + field.name;
  return html`<div class=${cls}>
    <div class="lbl">
      <label id=${id + "-l"} for=${id}>${field.label}</label>${field.req && html`<span class="req" title="Zorunlu alan">*</span>`}
      ${field.note && html`<span class="note">${field.note}</span>`}
      ${field.when && html`<span class="when">${icon("branch")} ${field.when}</span>`}
    </div>
    <div class="ctl">
      <${Editor} id=${id} field=${field} value=${value} calc=${calc} onChange=${(v) => setValue(field.name, v)} />
      ${missing && html`<p class="err">Bu alan zorunlu.</p>`}
      ${sugg && html`<${Suggestion} field=${field} sugg=${sugg} formKey=${formKey} />`}
    </div>
  </div>`;
}

function Suggestion({ field, sugg, formKey }) {
  const drop = () => {
    const next = { ...(S.sugg[formKey] || {}) };
    delete next[field.name];
    set({ sugg: { ...S.sugg, [formKey]: next } });
  };
  const choose = (value) => set({ sugg: { ...S.sugg, [formKey]: { ...S.sugg[formKey], [field.name]: { ...sugg, value } } } });
  return html`<div class="sugg" role="group" aria-label=${field.label + " için yapay zekâ önerisi"}>
    <div class="sugg-top">${icon("sparkle")} <span>Öneri:</span> <strong>${displayValue(field, sugg.value)}</strong>
      <span class="small">· güven %${Math.round(sugg.conf * 100)}</span>
      ${sugg.review && html`<span class="badge b-warn">Kontrol edin</span>`}</div>
    ${(sugg.evidence || sugg.source) && html`<div>${sugg.evidence && html`<q>${sugg.evidence}</q> `}${sugg.source && html`<span class="src">— ${sugg.source}</span>`}</div>`}
    ${sugg.candidates && html`<div class="cands">
      <span class="small">Belgelerde birden fazla aday var, doğru olanı seçin:</span>
      ${sugg.candidates.map((c) => html`<button type="button" class=${"opt" + (c.value === sugg.value ? " on" : "")} onClick=${() => choose(c.value)}>
        <span class="box"></span><span class="opt-text">${displayValue(field, c.value)}<small>“${c.evidence}”</small></span></button>`)}
    </div>`}
    <div class="sugg-act">
      <button class="btn sm primary" onClick=${() => { setValue(field.name, sugg.value); drop(); }}>${icon("check")} Kabul et</button>
      <button class="btn sm" onClick=${drop}>${icon("x")} Reddet</button>
    </div>
  </div>`;
}

function NumberInput({ id, value, onChange, unit, integer, w }) {
  const v = value ?? "";
  const bad = v !== "" && !(integer ? /^-?\d+$/ : /^-?\d+([.,]\d+)?$/).test(String(v).trim());
  const input = html`<input id=${id} class=${"input" + (w ? " w-" + w : "")} inputmode=${integer ? "numeric" : "decimal"} value=${v}
    onInput=${(e) => onChange(e.target.value)} onBlur=${(e) => !integer && onChange(e.target.value.replace(",", "."))} />`;
  return html`${unit ? html`<div class="unit">${input}<span>${unit}</span></div>` : input}
    ${bad && html`<p class="err">${integer ? "Tam sayı girin." : "Sayı girin; ondalık için virgül veya nokta kullanabilirsiniz."}</p>`}`;
}

// REDCap keeps date-times as "YYYY-MM-DD HH:MM[:SS]"; the browser input uses a "T".
const toLocalInput = (v) => String(v || "").replace(" ", "T");
const fromLocalInput = (v) => String(v || "").replace("T", " ");

// A click anywhere in a date field opens the calendar, not only the small icon.
// From the keyboard the date can still be typed; Alt+↓ opens the calendar.
const openPicker = (e) => {
  try {
    e.currentTarget.showPicker?.();
  } catch {
    // Not allowed at this moment (e.g. already open); the field still works.
  }
};

function Editor({ id, field, value, calc, onChange }) {
  const t = field.type;
  if (t === "readonly" || (field.readOnly && t !== "calc")) {
    const shown = Array.isArray(value) ? displayValue(field, value) : field.choices ? displayValue(field, value) : value;
    return html`<div class="ro" id=${id}>${icon("lock")} ${shown || "—"}</div>`;
  }
  if (t === "calc") {
    // Long REDCap formulas are one unbroken line; they fold away instead of widening the form.
    const formula = field.formula || "";
    return html`<div class="calc" id=${id}><b>${calc === "" || calc == null ? "—" : String(calc).replace(".", ",")}</b>${field.unit && calc !== "" ? html`<span>${field.unit}</span>` : null}
      ${formula.length > 80
        ? html`<details class="formula"><summary>${icon("lock")} Otomatik hesaplanır · formülü göster</summary><code>${formula}</code></details>`
        : html`<small>${icon("lock")} Otomatik: ${formula}</small>`}</div>`;
  }
  if (t === "text") return html`<input id=${id} class=${"input" + (field.w ? " w-" + field.w : "")} value=${value ?? ""} onInput=${(e) => onChange(e.target.value)} />`;
  if (t === "textarea") return html`<textarea id=${id} class="input" value=${value ?? ""} onInput=${(e) => onChange(e.target.value)}></textarea>`;
  if (t === "integer" || t === "number") return html`<${NumberInput} id=${id} value=${value} onChange=${onChange} unit=${field.unit} integer=${t === "integer"} w=${field.w} />`;
  if (t === "date" && hasVal(value) && !/^\d{4}-\d{2}-\d{2}$/.test(String(value))) {
    // A stored value the date picker cannot show would look empty; show it as text instead.
    return html`<input id=${id} class="input w-m" value=${value} onInput=${(e) => onChange(e.target.value)} />
      <p class="err">Tarih biçimi tanınmadı. YYYY-AA-GG biçiminde yazın (ör. 2025-03-14) ya da silip yeniden seçin.</p>`;
  }
  if (t === "date") return html`<input id=${id} type="date" class="input w-date" value=${value ?? ""} onClick=${openPicker} onInput=${(e) => onChange(e.target.value)} />`;
  if (t === "datetime" || t === "datetime_seconds") {
    return html`<input id=${id} type="datetime-local" step=${t === "datetime_seconds" ? 1 : 60} class="input w-m" value=${toLocalInput(value)}
      onClick=${openPicker} onInput=${(e) => onChange(fromLocalInput(e.target.value))} />`;
  }
  if (t === "yesno") {
    return html`<div class="seg" role="radiogroup" aria-labelledby=${id + "-l"}>
      ${[{ code: "1", label: "Evet" }, { code: "0", label: "Hayır" }].map((o) => html`<button type="button" role="radio" aria-checked=${value === o.code} aria-pressed=${value === o.code} onClick=${() => onChange(value === o.code ? "" : o.code)}>${o.label}</button>`)}
    </div>`;
  }
  if (t === "dropdown" || t === "dynamic") {
    if (!field.choices || !field.choices.length) {
      return html`<p class="help">${t === "dynamic" ? "Seçenek yok: önce bu kayıtta MR formunu doldurun." : "Bu alan için seçenek yok. Seçenekler kayıttaki başka formlardan gelir; önce onları doldurup kaydedin."}</p>`;
    }
    if (field.search || field.choices.length > 8) return html`<div class="w-m"><${Combo} id=${id} value=${value || ""} options=${field.choices} onChange=${onChange} /></div>`;
    return html`<select id=${id} class="input w-m" value=${value || ""} onChange=${(e) => onChange(e.target.value)}>
      <option value="">Seçin…</option>${field.choices.map((c) => html`<option value=${c.code}>${c.label}</option>`)}
    </select>`;
  }
  if (t === "radio") {
    const short = field.choices.length <= 5 && field.choices.every((c) => c.label.length <= 16);
    return html`<div role="radiogroup" aria-labelledby=${id + "-l"}>
      ${short
        ? html`<div class="seg">${field.choices.map((c) => html`<button type="button" role="radio" aria-checked=${value === c.code} aria-pressed=${value === c.code} onClick=${() => onChange(c.code)}>${c.label}</button>`)}</div>`
        : html`<div class="opts">${field.choices.map((c) => html`<button type="button" role="radio" aria-checked=${value === c.code} class=${"opt" + (value === c.code ? " on" : "")} onClick=${() => onChange(c.code)}>
            <span class="box"></span><span class="opt-text">${c.label}</span></button>`)}</div>`}
      ${hasVal(value) && html`<button type="button" class="clear" onClick=${() => onChange("")}>Seçimi kaldır</button>`}
    </div>`;
  }
  if (t === "checkbox") {
    const arr = Array.isArray(value) ? value : [];
    const toggle = (code) => onChange(arr.includes(code) ? arr.filter((x) => x !== code) : [...arr, code]);
    return html`<div class="opts cols" role="group" aria-labelledby=${id + "-l"}>
      ${field.choices.map((c) => html`<button type="button" role="checkbox" aria-checked=${arr.includes(c.code)} class=${"opt" + (arr.includes(c.code) ? " on" : "")} onClick=${() => toggle(c.code)}>
        <span class="box sq">${arr.includes(c.code) && icon("check")}</span><span class="opt-text">${c.label}</span></button>`)}
    </div>`;
  }
  return html`<input id=${id} class="input" value=${value ?? ""} onInput=${(e) => onChange(e.target.value)} />`;
}

// ---------- AI fill drawer ----------
// Suggestions only: nothing is written to the form until the user accepts it.
// Instructions edited here apply to this scan only (Settings changes the saved ones).
let fillJob = null;

function AIDrawer() {
  const s = useStore();
  const f = s.form;
  const [info, setInfo] = useState(null);
  const allowed = info?.fields ? new Set(info.fields) : null; // the record ID and read-only fields are never offered
  const fillable = f.sections.flatMap((sec) => sec.fields)
    .filter((fl) => !["calc", "readonly", "descriptive"].includes(fl.type) && !fl.readOnly && f.ev.visible[fl.name] !== false && (!allowed || allowed.has(fl.name)));
  const isEmpty = (fl) => !hasVal(f.values[fl.name]);
  const [files, setFiles] = useState([]);
  const [sel, setSel] = useState(() => new Set(fillable.filter(isEmpty).map((fl) => fl.name)));
  useEffect(() => { if (allowed) setSel(new Set([...sel].filter((name) => allowed.has(name)))); }, [info]);
  const [run, setRun] = useState(null);
  const [formRule, setFormRule] = useState(undefined); // undefined: the saved instruction is used
  const [fieldRules, setFieldRules] = useState({});
  const [ruleField, setRuleField] = useState("");

  useEffect(() => {
    api.aiFillState(f.record, f.key, f.form).then(setInfo, (err) => setInfo({ failed: errorText(err) }));
    return () => fillJob && fillJob.cancel(); // closing the drawer stops a scan
  }, [f.key]);

  const toggle = (name) => {
    const next = new Set(sel);
    next.has(name) ? next.delete(name) : next.add(name);
    setSel(next);
  };
  const choose = async () => {
    try {
      const picked = await api.chooseDocuments();
      const known = new Set(files.map((x) => x.path));
      setFiles([...files, ...picked.filter((x) => !known.has(x.path))]);
    } catch (err) {
      toast(errorText(err), "danger");
    }
  };
  const shownFormRule = formRule === undefined ? info?.formRule : formRule;
  const central = { instructions: [], form: null, fields: {}, ...(info?.central || {}) };
  const hasCentral = central.instructions.length > 0 || !!central.form || Object.keys(central.fields).length > 0;
  const centralText = (rule) => [rule.prompt_append, ruleSummary({ ...rule, prompt_append: undefined })].filter(Boolean).join(" · ");
  const shownFieldRule = (name) => (name in fieldRules ? fieldRules[name] : info?.fieldRules?.[name]) || null;
  const editField = async () => {
    const fl = fillable.find((x) => x.name === ruleField);
    const p = await editRules(fl.label + " alanı", shownFieldRule(ruleField) || {});
    if (p) setFieldRules({ ...fieldRules, [ruleField]: p });
  };

  const start = async () => {
    const key = f.key;
    setRun({ index: 0, total: files.length, name: "" });
    fillJob = api.aiFill(
      { record: f.record, key, form: f.form, paths: files.map((x) => x.path), fields: [...sel], formRule: formRule === undefined ? null : formRule, fieldRules },
      (index, total, name) => setRun({ index, total, name }),
    );
    let out;
    try {
      out = await fillJob;
    } catch (err) {
      fillJob = null;
      setRun(null);
      return toast(errorText(err), "danger");
    }
    fillJob = null;
    setRun(null);
    const current = S.form && S.form.key === key ? S.form.values : {};
    const found = out.suggestions.filter((sg) => !sameVal(current[sg.field], sg.value));
    const map = { ...(S.sugg[key] || {}) }; // earlier suggestions not yet answered stay
    for (const sg of found) map[sg.field] = sg;
    set({ sugg: { ...S.sugg, [key]: map }, ...(found.length ? { drawer: false } : {}) });
    const notes = [];
    if (out.tcRemoved?.length) notes.push(`yapay zekâ ${out.tcRemoved.length} alana T.C. kimlik numarası yazdı, çıkarıldı`);
    if (out.skipped.length) notes.push(`${out.skipped.length} belge okunamadı (${out.skipped[0]})`);
    if (out.error) notes.push(`tarama durdu: ${out.error}`);
    else if (out.stopped === "cancelled") notes.push(`tarama durduruldu (${out.read} / ${out.total} belge)`);
    const tail = notes.length ? " " + notes.join("; ") + "." : "";
    if (found.length) toast(`${found.length} alan için öneri hazır. Formda sarı ile işaretlendi.${tail}`, notes.length ? "warn" : "ok");
    else if (out.error && !out.read) toast(out.error, "danger");
    else toast((out.read ? "Belgelerde bu alanlar için yeni bilgi bulunamadı." : "Belgelerin hiçbiri okunamadı.") + tail, "warn");
  };

  const ext = (info?.extensions || []).map((e) => e.replace(".", "").toUpperCase()).join(", ");
  const ready = info && !info.failed && info.aiReady;
  return html`<aside class="drawer" aria-label="Yapay zekâ ile doldur">
    <header class="drawer-head">
      <div><h2>Yapay zekâ ile doldur</h2><p class="sub">${f.label} formu · Kayıt ${f.record}</p></div>
      <button class="icon-btn" aria-label="Kapat" onClick=${() => set({ drawer: false })}>${icon("x")}</button>
    </header>
    <div class="drawer-body">
      ${info?.failed && html`<div class="notice danger">${icon("alert")}<div class="txt"><span>${info.failed}</span></div></div>`}
      ${info && !info.failed && !info.aiReady && html`<div class="notice warn">${icon("alert")}<div class="txt"><strong>Yapay zekâ kullanılamıyor</strong><span> ${info.aiMessage}</span></div>
        <button class="btn sm" onClick=${() => { set({ drawer: false }); go("preferences"); }}>Ayarlar</button></div>`}
      <section class="step">
        <h3><span class="n">1</span> Belgeleri ekleyin</h3>
        <div class="drop">${icon("upload")}<strong>Bu hastanın belgelerini seçin</strong>
          <button type="button" class="btn sm" disabled=${!!run} onClick=${choose}>Bilgisayardan seçin</button>
          ${ext && html`<small class="muted">${ext}. Görüntüler OCR ile okunur.</small>`}</div>
        <${FileList} files=${files} onRemove=${run ? null : (i) => setFiles(files.filter((_, j) => j !== i))} />
      </section>
      <section class="step">
        <h3><span class="n">2</span> Hangi alanlar doldurulsun?</h3>
        <div class="quick">
          <button class="chip" onClick=${() => setSel(new Set(fillable.filter(isEmpty).map((fl) => fl.name)))}>Yalnızca boş alanlar</button>
          <button class="chip" onClick=${() => setSel(new Set(fillable.map((fl) => fl.name)))}>Tümü</button>
          <button class="chip" onClick=${() => setSel(new Set())}>Hiçbiri</button>
        </div>
        <ul class="checklist">
          ${fillable.map((fl) => html`<li><label class="check">
            <input type="checkbox" checked=${sel.has(fl.name)} onChange=${() => toggle(fl.name)} />
            <span>${fl.label}</span>
            ${isEmpty(fl) ? html`<span class="badge">Boş</span>` : html`<span class="badge b-ok">Dolu</span>`}
          </label></li>`)}
        </ul>
        <p class="help" style="margin-top:8px">Dolu alanlar varsayılan olarak korunur. Seçerseniz yalnızca öneri olarak gösterilir.</p>
        <details class="adv">
          <summary>Gelişmiş: yapay zekâ talimatları</summary>
          <div class="fld">
            <span class="lab">Bu form için</span>
            ${central.form && html`<span class="help">${icon("lock")} Merkezi kural: ${centralText(central.form)}</span>`}
            <span class="help">${ruleSummary(shownFormRule) || "Proje varsayılanı kullanılıyor."}</span>
            <button class="btn sm" style="justify-self:start" disabled=${!info || !!info.failed}
              onClick=${async () => { const p = await editRules(f.label + " formu", shownFormRule || {}); if (p) setFormRule(p); }}>${icon("rules")} Form talimatlarını düzenle</button>
          </div>
          <div class="fld">
            <label for="rule-field">Tek bir alan için</label>
            <select id="rule-field" class="input" value=${ruleField} onChange=${(e) => setRuleField(e.target.value)}>
              <option value="">Alan seçin…</option>${fillable.map((fl) => html`<option value=${fl.name}>${fl.label}${central.fields[fl.name] ? " · merkezi kural" : ""}${shownFieldRule(fl.name) ? " · talimat var" : ""}</option>`)}
            </select>
            ${ruleField && central.fields[ruleField] && html`<span class="help">${icon("lock")} Merkezi kural: ${centralText(central.fields[ruleField])}</span>`}
            ${ruleField && html`<span class="help">${ruleSummary(shownFieldRule(ruleField)) || "Proje varsayılanı kullanılıyor."}</span>`}
            <button class="btn sm" style="justify-self:start" disabled=${!ruleField || !info || !!info.failed} onClick=${editField}>${icon("rules")} Alan talimatını düzenle</button>
          </div>
          <p class="help">Burada yaptığınız değişiklikler yalnızca bu tarama için geçerlidir. Kalıcı talimatlar: Ayarlar › Alanlar ve talimatlar.${hasCentral ? " REDCap yöneticilerinin merkezi kuralları her zaman uygulanır ve buradan değiştirilemez." : ""}</p>
        </details>
      </section>
    </div>
    <footer class="drawer-foot">
      ${run ? html`<div style="display:grid;gap:8px">
          <div style="display:flex;align-items:center;gap:10px"><span class="spin"></span>
            <strong>${run.index < run.total ? `Belge ${run.index + 1} / ${run.total} okunuyor` : "Öneriler hazırlanıyor"}…</strong></div>
          ${run.name && html`<span class="small muted">${run.name}</span>`}
          <div class="bar-progress"><i style=${`width:${Math.round((Math.min(run.index, run.total) / Math.max(run.total, 1)) * 100)}%`}></i></div>
          <button class="btn" onClick=${() => fillJob && fillJob.cancel()}>Durdur</button>
        </div>`
        : html`<button class="btn primary block" disabled=${!ready || !files.length || !sel.size} onClick=${start}>${icon("sparkle")} ${sel.size} alanı belgelerde ara</button>
          <p class="help">${!files.length ? "Önce en az bir belge ekleyin." : "Bulunan değerler forma doğrudan yazılmaz; her birini siz onaylarsınız."}</p>`}
    </footer>
  </aside>`;
}
