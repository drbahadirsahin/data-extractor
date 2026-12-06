import { html, useState, useEffect } from "../lib.js";
import { icon } from "../icons.js";
import { api } from "../api.js";
import { S, useStore, toast, openModal, closeModal, go, bump, set } from "../store.js";
import { Steps, Seg, FileList, Modal, Combo, confirmBox, errorText, displayValue, hasVal, tcValid, maskTc, norm, editRules, ruleSummary } from "../ui.js";


// One name for a queued patient everywhere in the flow.
function patientName(p) {
  if (p.label) return p.label;
  if (p.mode === "new") return "Yeni hasta";
  return p.idType === "record" ? "Kayıt " + p.identifier : "Hasta";
}

// How the patient will be found in REDCap. T.C. numbers arrive masked already.
function idLine(p) {
  if (p.mode === "new") return p.idType === "tc" ? `Yeni hasta · T.C. ${maskTc(p.identifier)}` : "Yeni hasta · kayıt gönderimde açılır";
  if (p.idType === "record") return `Kayıt ${p.identifier}`;
  if (p.idType === "tc") return p.mode === "auto" ? `T.C. ${maskTc(p.identifier)} · kaydı varsa güncellenir, yoksa açılır` : `Kayıtlı hasta · T.C. ${maskTc(p.identifier)}`;
  return "T.C. kimlik numarası gönderimde sorulacak";
}

// A patient waiting in the scan list.
const queueLine = (q) => (q.mode === "new" ? "Yeni hasta · T.C. numarası belgelerde aranır" : idLine(q));

// ================= Document import =================
// Kept outside the component so leaving the screen keeps the list, the choice of fields
// and a running scan (Python carries on; its progress lands here).
const Dc = () => S.documents || {};
const dpatch = (p) => set({ documents: { ...Dc(), ...p } });
let scanJob = null;

// Before an import replaces results nobody has sent yet, ask.
export async function confirmReplaceReview() {
  const pending = await api.reviewState().catch(() => null);
  if (!pending || !pending.patients.length) return true;
  const kind = pending.source === "excel" ? "Excel" : "belge";
  const answer = await confirmBox({
    title: "Gönderilmemiş sonuçlar var",
    body: `${kind === "Excel" ? "Excel'den" : "Belgelerden"} aktarılan ${pending.patients.length} hastanın sonuçları henüz REDCap'e gönderilmedi. Yeni aktarım bu listeyi ve düzeltmelerinizi silecek.`,
    ok: "Sil ve devam et",
    tone: "danger",
  });
  return answer === "ok";
}

const scopeCountOf = (info, scope) => (scope.mode === "all" ? info.forms.reduce((n, f) => n + f.fields.length, 0) : scope.fields.length);

export function DocumentsView() {
  const s = useStore();
  const d = Dc();
  const projectId = s.session?.project?.id;

  useEffect(() => {
    if (d.project !== projectId) {
      dpatch({ project: projectId, queue: [], scope: null, step: 0, scan: null, review: null, summary: null, done: false });
      api.reviewState().then((review) => review && review.source === "documents" && dpatch({ review }), () => {});
    }
    if (!projectId) return;
    dpatch({ failed: null });
    // Instructions may have changed in Settings: read them again on every visit.
    api.documentsState().then((info) => dpatch({ info, scope: Dc().scope || info.selection }), (err) => dpatch({ failed: errorText(err) }));
  }, [projectId]);

  const info = d.info;
  const queue = d.queue || [];
  const scope = d.scope || { mode: "all", fields: [] };
  const setReview = (fn) => {
    const next = typeof fn === "function" ? fn(Dc().review) : fn;
    dpatch(next ? { review: next } : { review: null, summary: null, step: 0, done: !!Dc().review });
  };
  const restart = () => dpatch({ review: null, summary: null, step: 0, done: false, queue: Dc().queue || [] });

  const startScan = async () => {
    if (!(await confirmReplaceReview())) return;
    const list = Dc().queue || [];
    const sc = Dc().scope || scope;
    dpatch({ step: 2, scan: { patient: 0, doc: 0, total: list.length }, stopping: false, done: false });
    scanJob = api.scanDocuments(
      list.map((q) => ({ label: q.label, mode: q.mode, idType: q.idType, identifier: q.identifier, docs: q.docs.map((x) => ({ path: x.path })) })),
      { mode: sc.mode, fields: sc.fields },
      (patient, doc, total) => dpatch({ scan: { patient, doc, total } }),
    );
    try {
      const out = await scanJob;
      const remaining = list.slice(out.processed);
      const summary = { scanned: out.scanned, total: out.total, skipped: out.skipped, stopped: out.stopped, error: out.error, remaining: remaining.length, tcRemoved: out.tcRemoved || 0 };
      if (out.review) {
        dpatch({ review: out.review, summary, step: 3, scan: null, queue: remaining });
        toast(out.stopped ? "Tarama tamamlanmadan durdu; taranan hastaları inceleyebilirsiniz." : "Tarama tamamlandı. Sonuçları kontrol edip onaylayın.", out.stopped ? "warn" : "ok");
      } else {
        dpatch({ step: 1, scan: null, summary: null, queue: remaining.length ? remaining : list });
        toast(out.error || (out.stopped === "cancelled" ? "Tarama durduruldu." : out.skipped.length ? "Belgelerin hiçbiri okunamadı: " + out.skipped[0].error : "Taramadan sonuç çıkmadı."), out.error ? "danger" : "warn");
      }
    } catch (err) {
      dpatch({ step: 1, scan: null });
      toast(errorText(err), "danger");
    }
    scanJob = null;
  };
  const stop = () => {
    if (!scanJob) return;
    scanJob.cancel();
    dpatch({ stopping: true });
  };

  const labels = ["Hastalar ve belgeler", "Çıkarılacak bilgiler", "Tarama", "İnceleme ve gönderim"];
  let step = d.review ? 3 : d.done ? 3 : d.step || 0;
  let body, bar;
  if (!projectId) {
    body = html`<section class="panel"><div class="panel-b muted">Önce Ayarlar'dan bir REDCap projesi bağlayın.</div></section>`;
  } else if (d.failed) {
    body = html`<div class="notice danger">${icon("alert")}<div class="txt"><span>${d.failed}</span></div></div>`;
  } else if (!info) {
    body = html`<section class="panel"><div class="panel-b muted">Yükleniyor…</div></section>`;
  } else if (d.review) {
    body = html`${d.summary && html`<${ScanSummary} summary=${d.summary} onClose=${() => dpatch({ summary: null })} />`}
      <${Review} key=${d.review.patients[0]?.id} review=${d.review} setReview=${setReview} />`;
    bar = html`<${ReviewBar} review=${d.review} setReview=${setReview} onRestart=${restart} />`;
  } else if (d.done) {
    body = html`<${AllSent} onRestart=${restart} />`;
    bar = html`<span class="ab-status">Onaylanan hastaların hepsi gönderildi.</span>`;
  } else if (step === 2) {
    body = html`<${ScanStep} queue=${queue} scan=${d.scan} />`;
    bar = html`<span class="ab-status"><span class="spin"></span> ${d.stopping ? "Durduruluyor; o anki belge bitince tarama duracak…" : "Tarama sürüyor. Bu sırada uygulamanın diğer bölümlerini kullanabilirsiniz."}</span>
      <button class="btn" disabled=${d.stopping || !scanJob} onClick=${stop}>Durdur</button>`;
  } else if (step === 1) {
    const count = scopeCountOf(info, scope);
    body = html`${!info.aiReady && html`<${AiMissing} message=${info.aiMessage} />`}<${ScopeStep} info=${info} scope=${scope} setScope=${(next) => dpatch({ scope: next })} />`;
    bar = html`<button class="btn ghost" onClick=${() => dpatch({ step: 0 })}>${icon("arrowLeft")} Geri</button>
      <span class="ab-status">${count} alan aranacak.</span>
      <button class="btn primary" disabled=${!count || !info.aiReady} onClick=${startScan}>${icon("sparkle")} Taramayı başlat</button>`;
  } else {
    body = html`${!info.aiReady && html`<${AiMissing} message=${info.aiMessage} />`}<${QueueStep} info=${info} queue=${queue} setQueue=${(next) => dpatch({ queue: next })} />`;
    bar = html`<span class="ab-status">${queue.length ? `${queue.length} hasta, ${queue.reduce((n, q) => n + q.docs.length, 0)} belge taranmaya hazır.` : "Taranacak hastaları ve belgelerini ekleyin."}</span>
      <button class="btn primary" disabled=${!queue.length} onClick=${() => dpatch({ step: 1 })}>Devam: bilgileri seçin ${icon("arrowRight")}</button>`;
  }

  return html`<div class="wizard">
    <div class="page"><div class="page-in">
      <div class="page-head"><div><h1>Belgelerden veri aktarımı</h1>
        <p class="sub">Hasta belgelerini ekleyin, yapay zekâ REDCap alanlarını bulsun, siz kontrol edip gönderin.</p></div></div>
      <${Steps} labels=${labels} current=${step} />
      ${body}
    </div></div>
    ${bar && html`<div class="wiz-bar">${bar}</div>`}
  </div>`;
}

function AiMissing({ message }) {
  return html`<div class="notice warn">${icon("alert")}<div class="txt"><strong>Yapay zekâ kullanılamıyor</strong><span> ${message}</span></div>
    <button class="btn" onClick=${() => go("preferences")}>Ayarlar</button></div>`;
}

function ScanSummary({ summary, onClose }) {
  const s = summary;
  const tone = s.error || s.skipped.length || s.stopped ? "warn" : "ok";
  return html`<div class=${"notice " + tone}>${icon(tone === "ok" ? "check" : "alert")}<div class="txt">
      <strong>${s.scanned} / ${s.total} hastanın belgeleri tarandı.</strong>
      ${s.error && html`<span> Tarama durdu: ${s.error}</span>`}
      ${s.stopped === "cancelled" && html`<span> Tarama sizin isteğinizle durduruldu.</span>`}
      ${s.remaining > 0 && html`<span> Taranmayan ${s.remaining} hasta “Hastalar ve belgeler” listesinde bekliyor.</span>`}
      ${s.tcRemoved > 0 && html`<span> Yapay zekâ ${s.tcRemoved} alana T.C. kimlik numarası yazdı; numaralar çıkarıldı.</span>`}
      ${s.skipped.length > 0 && html`<ul style="margin:6px 0 0 18px">${s.skipped.slice(0, MAX_LIST).map((x) => html`<li>${x.label} · ${x.error}</li>`)}</ul>`}
    </div>
    <button class="icon-btn" aria-label="Kapat" onClick=${onClose}>${icon("x")}</button></div>`;
}

function QueueStep({ info, queue, setQueue }) {
  const [mode, setMode] = useState("new");
  const [idType, setIdType] = useState("tc");
  const [identifier, setIdentifier] = useState("");
  const [label, setLabel] = useState("");
  const [docs, setDocs] = useState([]);
  const idOk = mode === "new" || (idType === "tc" ? tcValid(identifier) : identifier.trim().length > 0);
  const choose = async () => {
    try {
      const picked = await api.chooseDocuments();
      const known = new Set(docs.map((x) => x.path));
      setDocs([...docs, ...picked.filter((x) => !known.has(x.path))]);
    } catch (err) {
      toast(errorText(err), "danger");
    }
  };
  const add = () => {
    setQueue([...queue, { id: "q" + Date.now(), label: label.trim(), mode, idType: mode === "new" ? null : idType, identifier: mode === "new" ? "" : identifier.trim(), docs }]);
    setDocs([]); setLabel(""); setIdentifier("");
    toast("Hasta listeye eklendi.", "ok");
  };
  const ext = (info.extensions || []).map((e) => e.replace(".", "").toUpperCase()).join(", ");
  return html`<div class="grid2">
    <section class="panel">
      <header class="panel-h"><div><h2>Hasta ekle</h2><p class="sub">Bir hastanın tüm belgelerini birlikte ekleyin.</p></div></header>
      <div class="panel-b">
        <div class="fld"><span class="lab">Hasta</span>
          <${Seg} label="Hasta türü" value=${mode} onChange=${setMode} options=${[{ code: "new", label: "Yeni hasta" }, { code: "existing", label: "REDCap'te kayıtlı" }]} /></div>
        ${mode === "new" && html`<p class="help" style="margin-top:-6px">T.C. kimlik numarası belgelerde aranır; bulunamazsa gönderirken sorulur.</p>`}
        ${mode === "existing" && html`<div class="fld"><span class="lab">Hastayı nasıl bulalım?</span>
          <${Seg} small label="Tanımlayıcı" value=${idType} onChange=${(v) => { setIdType(v); setIdentifier(""); }} options=${[{ code: "tc", label: "T.C. kimlik no" }, { code: "record", label: "Kayıt no" }]} />
          <input class="input w-m" aria-label=${idType === "tc" ? "T.C. kimlik numarası" : "Kayıt numarası"} inputmode=${idType === "tc" ? "numeric" : "text"} autocomplete="off"
            placeholder=${idType === "tc" ? "11 haneli numara" : "REDCap kayıt numarası"} value=${identifier} onInput=${(e) => setIdentifier(idType === "tc" ? e.target.value.replace(/\D/g, "").slice(0, 11) : e.target.value)} />
          ${identifier && !idOk && html`<span class="err">Geçerli bir T.C. kimlik numarası girin.</span>`}
          ${idType === "tc" && html`<span class="help">Numara yalnızca eşleştirme için kullanılır; bu bilgisayarda saklanmaz.</span>`}
        </div>`}
        <div class="fld"><label for="q-label">Listede görünecek kısa ad <span class="muted">(isteğe bağlı)</span></label>
          <input id="q-label" class="input w-m" placeholder="Örn. AY-01" value=${label} onInput=${(e) => setLabel(e.target.value)} />
          <span class="help">Hastanın adını yazmayın; yalnızca sizin ayırt etmeniz için.</span></div>
        <div class="fld"><span class="lab">Belgeler</span>
          <div class="drop">${icon("upload")}<strong>Hastanın belgelerini seçin</strong>
            <button type="button" class="btn sm" onClick=${choose}>Bilgisayardan seçin</button>
            <small class="muted">${ext}. Görüntüler OCR ile okunur.</small></div>
          <${FileList} files=${docs} onRemove=${(i) => setDocs(docs.filter((_, j) => j !== i))} /></div>
        <button class="btn primary" disabled=${!docs.length || !idOk} onClick=${add}>${icon("plus")} Hastayı listeye ekle</button>
        ${!docs.length && html`<p class="help" style="margin-top:8px">Eklemek için en az bir belge seçin.</p>`}
      </div>
    </section>
    <section class="panel">
      <header class="panel-h"><div><h2>Taranacak hastalar</h2><p class="sub">${queue.length} hasta</p></div></header>
      ${queue.length ? html`<ul class="queue">${queue.map((q, i) => html`<li key=${q.id}>
          <span class="avatar">${i + 1}</span>
          <div><strong>${patientName(q)}</strong><small class="muted" style="display:block">${queueLine(q)}</small></div>
          <button class="icon-btn" aria-label="Hastayı listeden çıkar" onClick=${() => setQueue(queue.filter((x) => x.id !== q.id))}>${icon("trash")}</button>
          <div class="docs">${q.docs.map((x) => html`<span class="chip" title=${x.name}>${icon("doc")}<span>${x.name}</span></span>`)}</div>
        </li>`)}</ul>`
        : html`<div class="empty">${icon("doc")}<strong>Henüz hasta eklenmedi</strong><span>Soldaki formdan hasta ve belgelerini ekleyin.</span></div>`}
    </section>
  </div>`;
}

function ScopeStep({ info, scope, setScope }) {
  const forms = info.forms.filter((f) => f.fields.length);
  const [active, setActive] = useState(forms[0]?.name);
  const [q, setQ] = useState("");
  const chosen = new Set(scope.fields);
  const total = forms.reduce((n, f) => n + f.fields.length, 0);
  const countIn = (form) => form.fields.filter((f) => chosen.has(f.name)).length;
  const setFields = (names, on) => {
    const next = new Set(chosen);
    names.forEach((n) => (on ? next.add(n) : next.delete(n)));
    setScope({ ...scope, fields: [...next] });
  };
  const refresh = () => api.documentsState().then((next) => dpatch({ info: next }), () => {});
  const editForm = async (form) => {
    const p = await editRules(form.label + " formu", form.rule || {});
    if (!p) return;
    try { await api.saveFormRule(form.name, p); toast("Talimat kaydedildi.", "ok"); refresh(); } catch (err) { toast(errorText(err), "danger"); }
  };
  const editField = async (f) => {
    const p = await editRules(f.label + " alanı", f.rule || {});
    if (!p) return;
    try { await api.saveFieldRule(f.name, p); toast("Talimat kaydedildi.", "ok"); refresh(); } catch (err) { toast(errorText(err), "danger"); }
  };
  const activeForm = forms.find((f) => f.name === active) || forms[0];
  const shown = q
    ? forms.flatMap((form) => form.fields.filter((f) => norm(f.label + " " + f.name).includes(norm(q))).map((f) => ({ ...f, formLabel: form.label })))
    : (activeForm?.fields || []);
  return html`<div>
    <div class="choice-cards">
      <button class=${"choice-card" + (scope.mode === "all" ? " on" : "")} onClick=${() => setScope({ ...scope, mode: "all" })}>
        <span class="box"></span>
        <div><strong>Projedeki tüm alanlar</strong><span>${total} alan. Belgede ne varsa bulunur; tarama daha uzun sürer.</span></div>
      </button>
      <button class=${"choice-card" + (scope.mode === "custom" ? " on" : "")} onClick=${() => setScope({ ...scope, mode: "custom" })}>
        <span class="box"></span>
        <div><strong>Seçtiğim formlar ve alanlar</strong><span>${scope.fields.length} alan seçili. Daha hızlı ve daha az hatalı.</span></div>
      </button>
    </div>
    ${(info.centralInstructions?.length > 0 || info.forms.some((f) => f.central || f.fields.some((x) => x.central))) && html`<p class="help" style="margin:10px 2px 0">REDCap yöneticilerinin belirlediği merkezi kurallar her taramada uygulanır (Ayarlar › Alanlar ve talimatlar).</p>`}
    ${scope.mode === "custom" && html`<section class="panel">
      <header class="panel-h"><div><h2>Aranacak alanlar</h2><p class="sub">Seçiminiz bu proje için hatırlanır. Talimatlar Ayarlar > Alanlar ve talimatlar bölümünde de düzenlenebilir.</p></div>
        <label class="search" style="flex:0 1 320px">${icon("search")}<input class="input" type="search" placeholder="Alan ara" aria-label="Alan ara" value=${q} onInput=${(e) => setQ(e.target.value)} /></label>
      </header>
      <div class="scope">
        <div class="scope-forms">
          ${forms.map((form) => {
            const n = countIn(form), all = form.fields.length;
            return html`<div class=${"scope-row" + (form.name === activeForm?.name && !q ? " on" : "")}>
              <input type="checkbox" aria-label=${form.label + " formunun tüm alanları"} checked=${n === all} ref=${(el) => el && (el.indeterminate = n > 0 && n < all)}
                onChange=${(e) => setFields(form.fields.map((f) => f.name), e.target.checked)} style="width:20px;height:20px;accent-color:var(--brand)" />
              <button class="name" onClick=${() => { setActive(form.name); setQ(""); }}>${form.label}</button>
              <small class="num">${n}/${all}</small>
              ${form.central && html`<span class="badge b-info" title=${"Merkezi kural: " + ruleSummary(form.central)}>${icon("lock")} merkezi</span>`}
              ${form.rule && html`<span class="badge b-brand" title=${ruleSummary(form.rule)}>talimat</span>`}
            </div>`;
          })}
        </div>
        <div class="scope-fields">
          <div class="scope-head">
            <strong style="flex:1">${q ? `“${q}” için sonuçlar` : activeForm?.label}</strong>
            ${!q && activeForm && html`<button class="btn sm" onClick=${() => editForm(activeForm)}>${icon("rules")} Form talimatları</button>`}
          </div>
          ${shown.map((f) => html`<div class="scope-row">
            <input type="checkbox" id=${"sc-" + f.name} checked=${chosen.has(f.name)} onChange=${(e) => setFields([f.name], e.target.checked)} style="width:20px;height:20px;accent-color:var(--brand)" />
            <label for=${"sc-" + f.name} style="flex:1">${f.label}${q && html` <small>· ${f.formLabel}</small>`}<small style="display:block;font-family:var(--mono)">${f.name}</small></label>
            ${f.extra && html`<span class="badge">ek alan</span>`}
            ${f.central && html`<span class="badge b-info" title=${"Merkezi kural: " + ruleSummary(f.central)}>${icon("lock")} merkezi</span>`}
            ${f.rule && html`<span class="badge b-brand" title=${ruleSummary(f.rule)}>talimat</span>`}
            <button class="icon-btn" title="Bu alan için yapay zekâ talimatı" aria-label=${f.label + " için talimat"} onClick=${() => editField(f)}>${icon("rules")}</button>
          </div>`)}
          ${!shown.length && html`<p class="muted" style="padding:12px">Eşleşen alan yok.</p>`}
        </div>
      </div>
    </section>`}
  </div>`;
}

function ScanStep({ queue, scan }) {
  const s = scan || { patient: queue.length, doc: 0, total: queue.length };
  const docsTotal = Math.max(1, queue.reduce((n, q) => n + q.docs.length, 0));
  const docsDone = queue.slice(0, s.patient).reduce((n, q) => n + q.docs.length, 0) + s.doc;
  const pct = Math.min(100, Math.round((docsDone / docsTotal) * 100));
  const current = queue[s.patient];
  return html`<section class="panel">
    <div class="scan-hero">
      <div style="display:flex;align-items:baseline;gap:14px;flex-wrap:wrap"><span class="big">%${pct}</span>
        <span class="sub">${current ? `${s.patient + 1}. hasta taranıyor · ${current.docs[s.doc]?.name || ""}` : "Sonuçlar hazırlanıyor"}</span></div>
      <div class="bar-progress"><i style=${`width:${pct}%`}></i></div>
    </div>
    <ul class="scan-list">${queue.map((q, i) => html`<li>
      ${i < s.patient ? html`<span class="badge b-ok">${icon("check")} Bitti</span>` : i === s.patient ? html`<span class="spin"></span>` : html`<span class="badge">Sırada</span>`}
      <span class="lbl"><strong>${patientName(q)}</strong> <span class="muted">· ${queueLine(q)}</span></span>
      <span class="muted small">${q.docs.length} belge</span>
    </li>`)}</ul>
  </section>`;
}

// ================= Review (shared by document and Excel imports) =================
// The patients live in Python; every correction and approval is saved there at once,
// so leaving the screen loses nothing. `review` is { defs, patients }.
const needs = (f) => f.needsReview || f.status === "uncertain" || f.status === "conflict";
const MAX_LIST = 30;

export function Review({ review, setReview }) {
  const patients = review.patients;
  const defs = review.defs || {};
  const [sel, setSel] = useState(patients[0]?.id);
  const p = patients.find((x) => x.id === sel) || patients[0];
  const [tab, setTab] = useState(() => (p && p.fields.some(needs) ? "review" : "all"));
  const [open, setOpen] = useState(null);
  const [saving, setSaving] = useState(false);
  const def = (name) => defs[name] || { label: name, type: "text" };
  const pick = (pt) => { setSel(pt.id); setOpen(null); setTab(pt.fields.some(needs) ? "review" : "all"); };
  const replace = (pt) => setReview((r) => ({ ...r, patients: r.patients.map((x) => (x.id === pt.id ? pt : x)) }));

  const save = async (field, value) => {
    setSaving(true);
    try {
      replace(await api.reviewSetValue(p.id, field, value));
      setOpen(null);
      toast("Değer güncellendi.", "ok");
    } catch (err) {
      toast(errorText(err), "danger");
    }
    setSaving(false);
  };
  const setApproved = async (on) => {
    try {
      const pt = await api.reviewApprove(p.id, on);
      replace(pt);
      return pt;
    } catch (err) {
      toast(errorText(err), "danger");
      return null;
    }
  };
  const review_ = p.fields.filter(needs);
  const approve = async () => {
    if (review_.length) {
      const r = await confirmBox({ title: "İnceleme bekleyen alanlar var", body: `${review_.length} alan kontrol bekliyor. Bu değerlerle onaylamak istiyor musunuz?`, ok: "Yine de onayla", cancel: "Alanlara dön" });
      if (r !== "ok") { setTab("review"); return; }
    }
    if (!(await setApproved(true))) return;
    const next = patients.find((x) => x.id !== p.id && !x.approved);
    if (next) pick(next);
  };
  const approveAll = async () => {
    const waiting = patients.filter((x) => !x.approved && x.fields.some(needs)).length;
    const r = await confirmBox({
      title: "Tüm hastalar onaylansın mı?",
      body: waiting ? `${waiting} hastada kontrol bekleyen alan var. Hepsi bu değerlerle onaylanacak.` : `${patients.length} hastanın hepsi onaylanacak.`,
      ok: "Hepsini onayla",
    });
    if (r !== "ok") return;
    try {
      const list = await api.reviewApproveAll(true);
      setReview((cur) => ({ ...cur, patients: list }));
    } catch (err) {
      toast(errorText(err), "danger");
    }
  };

  if (!p) return null;
  const missing = p.fields.filter((f) => f.status === "not_found");
  const rows = tab === "review" ? review_ : tab === "missing" ? missing : p.fields;
  const approvedCount = patients.filter((x) => x.approved).length;

  return html`<div class="review">
    <aside class="rv-list" aria-label="Hastalar">
      <h3 style="display:flex;align-items:center;gap:8px">
        <span style="flex:1">Hastalar · ${approvedCount}/${patients.length} onaylandı</span>
        ${patients.length > 1 && approvedCount < patients.length && html`<button class="btn sm" onClick=${approveAll}>Tümünü onayla</button>`}
      </h3>
      ${patients.map((pt) => {
        const n = pt.fields.filter(needs).length;
        return html`<button key=${pt.id} class=${"rv-pt" + (pt.id === p.id ? " on" : "")} onClick=${() => pick(pt)}>
          <strong>${patientName(pt)}</strong>
          ${pt.approved ? html`<span class="badge b-ok">${icon("check")} Onaylandı</span>` : n ? html`<span class="badge b-warn">${n} inceleme</span>` : html`<span class="badge b-brand">Hazır</span>`}
          <small>${idLine(pt)}</small>
        </button>`;
      })}
    </aside>
    <section class="panel">
      <header class="panel-h">
        <div><h2>${patientName(p)}</h2>
          <p class="sub">${idLine(p)}${p.docs ? ` · ${p.docs} belge` : ""} · ${p.fields.filter((f) => f.status !== "not_found").length} alan dolu</p></div>
        ${p.approved
          ? html`<button class="btn" onClick=${() => setApproved(false)}>Onayı kaldır</button>`
          : html`<button class="btn primary" onClick=${approve}>${icon("check")} Bu hastayı onayla</button>`}
      </header>
      ${p.approved && html`<div class="notice ok" style="margin:14px 20px 0">${icon("check")}<div class="txt">Bu hasta onaylandı. Değer değiştirmek için önce onayı kaldırın.</div></div>`}
      <div class="tabs" role="tablist">
        <button role="tab" aria-selected=${tab === "review"} onClick=${() => setTab("review")}>İnceleme gerekenler (${review_.length})</button>
        <button role="tab" aria-selected=${tab === "all"} onClick=${() => setTab("all")}>Tüm alanlar (${p.fields.length})</button>
        <button role="tab" aria-selected=${tab === "missing"} onClick=${() => setTab("missing")}>Boş olanlar (${missing.length})</button>
      </div>
      <div style="overflow-x:auto">
        <table class="data rv-table">
          <thead><tr><th>Alan</th><th>Değer</th><th>Güven</th><th>Kaynak</th><th></th></tr></thead>
          <tbody>${rows.map((fr) => {
            const d = def(fr.field);
            const isOpen = open === fr.field;
            return [
              html`<tr class=${"click" + (needs(fr) ? " need" : "") + (fr.edited ? " edited" : "")} tabindex="0" onClick=${() => setOpen(isOpen ? null : fr.field)} onKeyDown=${(e) => e.key === "Enter" && setOpen(isOpen ? null : fr.field)}>
                <td><strong>${d.label}</strong><small>${d.formLabel || d.form || fr.form}</small></td>
                <td>${hasVal(fr.value) ? html`<span class="rv-val">${displayValue(d, fr.value)}</span>` : html`<span class="rv-val none">boş</span>`}
                  ${needs(fr) && html` <span class="badge b-warn">${fr.status === "conflict" ? "Çelişki" : "Kontrol edin"}</span>`}
                  ${fr.edited && html` <span class="badge">Düzeltildi</span>`}</td>
                <td>${fr.conf && fr.status !== "not_found" ? html`<span class=${"conf" + (fr.conf < 0.75 ? " low" : "")}><span class="meter"><i style=${`width:${Math.round(fr.conf * 100)}%`}></i></span>%${Math.round(fr.conf * 100)}</span>` : "—"}</td>
                <td>${fr.evidence ? html`<q>${fr.evidence}</q>` : html`<span class="muted">—</span>`}</td>
                <td>${icon(isOpen ? "chevDown" : "chevRight")}</td>
              </tr>`,
              isOpen && html`<tr class="rv-detail"><td colspan="5"><${FieldDetail} key=${p.id + fr.field} fr=${fr} def=${d} locked=${p.approved || saving}
                onSave=${(value) => save(fr.field, value)} /></td></tr>`,
            ];
          })}</tbody>
        </table>
        ${rows.length === 0 && html`<div class="empty">${icon("check")}<strong>${tab === "review" ? "İnceleme bekleyen alan yok" : "Bu listede alan yok"}</strong></div>`}
      </div>
    </section>
  </div>`;
}

function ValueInput({ id, def, value, setValue, locked }) {
  const choices = def.choices || [];
  if (def.type === "checkbox") {
    const list = Array.isArray(value) ? value : hasVal(value) ? String(value).split(",") : [];
    const toggle = (code, on) => setValue(on ? [...list, code] : list.filter((c) => c !== code));
    return html`<div class="opts" id=${id}>${choices.map((c) => html`<label class="check"><input type="checkbox" disabled=${locked} checked=${list.includes(c.code)} onChange=${(e) => toggle(c.code, e.target.checked)} /> ${c.label}</label>`)}</div>`;
  }
  if (choices.length) {
    const known = choices.some((c) => c.code === value);
    return html`<select id=${id} class="input" disabled=${locked} value=${known ? value : ""} onChange=${(e) => setValue(e.target.value)}>
      <option value="">${hasVal(value) && !known ? `Seçin (dosyadaki değer: ${value})` : "Boş bırak"}</option>${choices.map((c) => html`<option value=${c.code}>${c.label}</option>`)}</select>`;
  }
  if (def.type === "textarea") return html`<textarea id=${id} class="input" rows="3" disabled=${locked} value=${value} onInput=${(e) => setValue(e.target.value)}></textarea>`;
  const isDate = def.type === "date" && (!hasVal(value) || /^\d{4}-\d{2}-\d{2}$/.test(value));
  return html`<input id=${id} class="input" type=${isDate ? "date" : "text"} inputmode=${def.type === "number" ? "decimal" : undefined} disabled=${locked}
    value=${Array.isArray(value) ? value.join(", ") : value} onInput=${(e) => setValue(e.target.value)} />`;
}

function FieldDetail({ fr, def, locked, onSave }) {
  const [value, setValue] = useState(fr.value);
  const same = (a, b) => JSON.stringify(a ?? "") === JSON.stringify(b ?? "");
  return html`<div class="rv-detail-in">
    <div>
      ${fr.reasons && fr.reasons.length > 0 && html`<div class="notice warn" style="margin-bottom:12px">${icon("alert")}<div class="txt">${fr.reasons.map((r) => html`<div>${r}</div>`)}</div></div>`}
      ${fr.candidates ? html`<div class="fld"><span class="lab">Bulunan farklı değerler</span>
          <div class="opts">${fr.candidates.map((c) => html`<button type="button" class=${"opt" + (same(c.value, value) ? " on" : "")} disabled=${locked} onClick=${() => setValue(c.value)}>
            <span class="box"></span><span class="opt-text">${displayValue(def, c.value)}<small>${c.evidence ? `“${c.evidence}”` : ""}${c.date ? ` · ${c.date}` : ""}</small></span></button>`)}</div></div>`
        : html`<div class="fld"><span class="lab">Kaynak</span><span>${fr.evidence ? html`<q>${fr.evidence}</q>` : "Bu alan için değer bulunamadı."}</span>
          ${fr.source && html`<span class="help">${icon("doc")} ${fr.source}</span>`}</div>`}
    </div>
    <div class="fld">
      <label for=${"rv-" + fr.field}>REDCap'e gidecek değer</label>
      <${ValueInput} id=${"rv-" + fr.field} def=${def} value=${value} setValue=${setValue} locked=${locked} />
      <div style="display:flex;gap:8px;margin-top:6px">
        <button class="btn primary sm" disabled=${locked} onClick=${() => onSave(value)}>Bu değeri kullan</button>
        <button class="btn sm" disabled=${locked || !hasVal(fr.value)} onClick=${() => onSave(def.type === "checkbox" ? [] : "")}>Alanı boş bırak</button>
      </div>
    </div>
  </div>`;
}

function IssuesModal({ issues }) {
  return html`<${Modal} title="Bazı değerler gönderilemeyecek" onClose=${() => closeModal(null)}
    footer=${html`<button class="btn ghost" onClick=${() => closeModal(null)}>Düzeltmeye dön</button><button class="btn primary" onClick=${() => closeModal("ok")}>Bunlar olmadan gönder</button>`}>
    <p>Bu değerler REDCap alanının biçimine uymuyor. Devam ederseniz yalnızca bu alanlar boş geçilir, hastanın diğer değerleri gönderilir.</p>
    <table class="data"><tbody>${issues.slice(0, MAX_LIST).map((it) => html`<tr><td>${it.label}</td><td><strong>${it.fieldLabel}</strong><small style="display:block">${it.reason}</small></td><td><span class="rv-val">${it.value}</span></td></tr>`)}</tbody></table>
    ${issues.length > MAX_LIST && html`<p class="help">ve ${issues.length - MAX_LIST} değer daha.</p>`}
  <//>`;
}

function TcModal({ patients }) {
  const [tcs, setTcs] = useState({});
  const ok = patients.every((p) => tcValid(tcs[p.id] || ""));
  return html`<${Modal} title="T.C. kimlik numaraları" onClose=${() => closeModal(null)}
    footer=${html`<button class="btn ghost" onClick=${() => closeModal(null)}>Vazgeç</button><button class="btn primary" disabled=${!ok} onClick=${() => closeModal(tcs)}>Gönderime devam et</button>`}>
    <p>Bu hastaların REDCap'te bulunması ya da kaydının açılması için T.C. kimlik numaraları gerekiyor. Numaralar bu bilgisayarda saklanmaz; sunucuya yalnızca geri çevrilemeyen bir anahtarı şifreli gider.</p>
    ${patients.map((p) => {
      const v = tcs[p.id] || "";
      return html`<div class="fld"><label for=${"tc-" + p.id}>${patientName(p)}</label>
        <input id=${"tc-" + p.id} class="input w-m" inputmode="numeric" autocomplete="off" maxlength="11" value=${v} onInput=${(e) => { const v = e.target.value.replace(/\D/g, ""); setTcs((cur) => ({ ...cur, [p.id]: v })); }} />
        ${v.length === 11 && !tcValid(v) && html`<span class="err">Geçerli bir T.C. kimlik numarası değil.</span>`}</div>`;
    })}
  <//>`;
}

function ResultModal({ result }) {
  const { done, failed, warnings } = result;
  return html`<${Modal} title=${failed.length ? "Gönderim tamamlandı, bazı hastalar gönderilemedi" : "Gönderim tamamlandı"} onClose=${() => closeModal(null)}
    footer=${html`<button class="btn" onClick=${() => closeModal("records")}>Kayıtlara git</button><button class="btn primary" onClick=${() => closeModal(null)}>Tamam</button>`}>
    ${done.length > 0 && html`<div class="notice ok">${icon("check")}<div class="txt"><strong>${done.length} hasta REDCap'e gönderildi.</strong> Kayıt listesinde görmek için eşitleyin.</div></div>
      <table class="data"><tbody>${done.map((d) => html`<tr><td>${d.label || "Hasta"}</td><td><span class="rid">${d.record}</span></td><td>${d.created ? html`<span class="badge b-brand">Yeni kayıt açıldı</span>` : html`<span class="badge b-ok">Güncellendi</span>`}</td></tr>`)}</tbody></table>`}
    ${failed.length > 0 && html`<div class="notice danger" style="margin-top:12px">${icon("alert")}<div class="txt"><strong>${failed.length} hasta gönderilemedi.</strong> İnceleme listesinde duruyorlar; sorunu giderip yeniden gönderebilirsiniz.</div></div>
      <table class="data"><tbody>${failed.map((d) => html`<tr><td>${d.label || "Hasta"}</td><td>${d.error}</td></tr>`)}</tbody></table>`}
    ${warnings.length > 0 && html`<div class="fld" style="margin-top:16px"><span class="lab">Bilgi</span>${warnings.slice(0, MAX_LIST).map((w) => html`<span class="help">${w}</span>`)}
      ${warnings.length > MAX_LIST && html`<span class="help">ve ${warnings.length - MAX_LIST} not daha.</span>`}</div>`}
  <//>`;
}

export function ReviewBar({ review, setReview, onRestart }) {
  const patients = review.patients;
  const approved = patients.filter((p) => p.approved);
  const [busy, setBusy] = useState(null);

  const submit = async () => {
    setBusy({ stage: "prepare" });
    let prep;
    try {
      prep = await api.reviewPrepare((i, n) => setBusy({ stage: "prepare", i, n }));
    } catch (err) {
      setBusy(null);
      toast(errorText(err), "danger");
      return;
    }
    setBusy(null);
    setReview((r) => ({ ...r, patients: r.patients.map((x) => prep.patients.find((y) => y.id === x.id) || x) }));
    if (prep.issues.length && (await openModal(IssuesModal, { issues: prep.issues })) !== "ok") return;
    let tcs = {};
    if (prep.needTc.length) {
      tcs = await openModal(TcModal, { patients: prep.needTc });
      if (!tcs) return;
    }
    setBusy({ stage: "send", i: 0, n: approved.length });
    let result;
    try {
      result = await api.reviewSubmit(tcs, (i, n) => setBusy({ stage: "send", i, n }));
    } catch (err) {
      setBusy(null);
      toast(errorText(err), "danger");
      return;
    }
    setBusy(null);
    const notes = [...(prep.repaired ? [`${prep.repaired} değer gönderimden önce REDCap biçimine çevrildi.`] : []), ...prep.warnings, ...result.warnings];
    setReview(result.review);
    bump();
    const next = await openModal(ResultModal, { result: { ...result, warnings: notes } });
    if (next === "records") go("records");
  };
  const restart = async () => {
    const r = await confirmBox({ title: "Baştan başla", body: "Gönderilmemiş sonuçlar ve düzeltmeleriniz silinecek. Emin misiniz?", ok: "Baştan başla", tone: "danger" });
    if (r !== "ok") return;
    try {
      await api.reviewClear();
      onRestart();
    } catch (err) {
      toast(errorText(err), "danger");
    }
  };
  const exportFile = async () => {
    try {
      const path = await api.reviewExport();
      if (path) toast("Sonuçlar Excel dosyasına kaydedildi.", "ok");
    } catch (err) {
      toast(errorText(err), "danger");
    }
  };
  const status = !busy
    ? `${approved.length} / ${patients.length} hasta onaylandı.`
    : busy.stage === "prepare"
      ? html`<span class="spin"></span> Değerler REDCap'e uygun mu kontrol ediliyor${busy.n ? ` · ${busy.i}/${busy.n}` : "…"}`
      : html`<span class="spin"></span> ${Math.min(busy.i + 1, busy.n)}/${busy.n} hasta gönderiliyor…`;
  return html`<button class="btn ghost" disabled=${!!busy} onClick=${restart}>${icon("arrowLeft")} Baştan başla</button>
    <span class="ab-status">${status}</span>
    <button class="btn" disabled=${!!busy} onClick=${exportFile}>${icon("download")} Excel olarak kaydet</button>
    <button class="btn primary" disabled=${!approved.length || !!busy} onClick=${submit}>${icon("send")} Onaylanan ${approved.length} hastayı REDCap'e gönder</button>`;
}

function AllSent({ onRestart }) {
  return html`<section class="panel"><div class="empty">${icon("check")}<strong>İnceleme listesinde hasta kalmadı</strong>
    <span>Gönderilen kayıtları kayıt listesinde görmek için eşitleyin.</span>
    <div style="display:flex;gap:8px"><button class="btn" onClick=${() => go("records")}>Kayıtlara git</button><button class="btn primary" onClick=${onRestart}>Yeni aktarım</button></div></div></section>`;
}

// ================= Excel import =================
// Kept outside the component so leaving the screen keeps the file and the mapping.
const X = () => S.excel || {};
const patch = (p) => set({ excel: { ...X(), ...p } });
const STAGE = {
  mapping: () => "Sütunlar ve hastalar hazırlanıyor…",
  normalizing_values: (i, n) => `Uymayan değerler yapay zekâ ile düzeltiliyor${n ? ` · ${i}/${n}` : "…"}`,
  building_patients: () => "Hasta sonuçları hazırlanıyor…",
};

export function ExcelView() {
  const s = useStore();
  const x = X();
  const projectId = s.session?.project?.id;

  useEffect(() => {
    if (x.project === projectId) return;
    patch({ project: projectId, file: null, step: 0, review: null, summary: null, busy: null, llmUnmatched: false, llmNormalize: false });
    api.reviewState().then((review) => review && review.source === "excel" && patch({ review }), () => {});
  }, [projectId]);

  const f = x.file;
  const setReview = (fn) => {
    const next = typeof fn === "function" ? fn(X().review) : fn;
    // Everything sent: say so instead of offering the same file again.
    patch(next ? { review: next } : { review: null, summary: null, file: null, step: 0, done: !!X().review });
  };
  const restart = () => patch({ review: null, summary: null, file: null, step: 0, done: false });

  const load = async (path, sheet) => {
    patch({ reading: true });
    try {
      const file = await api.excelOpen(path, sheet);
      patch({ file, groupCol: file.patientColumn, mapping: file.mappings, step: 0, done: false });
    } catch (err) {
      toast(errorText(err), "danger");
    }
    patch({ reading: false });
  };
  const choose = async () => {
    try {
      const path = await api.chooseExcel();
      if (path) await load(path, null);
    } catch (err) {
      toast(errorText(err), "danger");
    }
  };
  const runImport = async () => {
    if (!(await confirmReplaceReview())) return;
    const cur = X();
    patch({ busy: { stage: "mapping" } });
    try {
      const out = await api.excelImport(cur.file.path, cur.file.sheet, cur.groupCol, cur.mapping, !!cur.llmUnmatched, !!cur.llmNormalize,
        (i, n, stage) => patch({ busy: { i, n, stage } }));
      patch({ review: out.review, summary: { ...out.summary, warnings: out.warnings }, busy: null });
    } catch (err) {
      patch({ busy: null });
      toast(errorText(err), "danger");
    }
  };

  let step = 0;
  let body, bar;
  if (x.review) {
    step = 2;
    body = html`${x.summary && html`<${ImportSummary} summary=${x.summary} onClose=${() => patch({ summary: null })} />`}
      <${Review} key=${x.review.patients[0]?.id} review=${x.review} setReview=${setReview} />`;
    bar = html`<${ReviewBar} review=${x.review} setReview=${setReview} onRestart=${restart} />`;
  } else if (x.done) {
    step = 2;
    body = html`<${AllSent} onRestart=${restart} />`;
    bar = html`<span class="ab-status">Onaylanan hastaların hepsi gönderildi.</span>`;
  } else if (f && x.step === 1) {
    step = 1;
    body = html`<${MappingStep} x=${x} />`;
    const used = (x.mapping || []).filter((m) => m.field && m.col !== x.groupCol).map((m) => m.field);
    const dup = used.filter((name, i) => used.indexOf(name) !== i);
    const mapped = used.length;
    bar = html`<button class="btn ghost" disabled=${!!x.busy} onClick=${() => patch({ step: 0 })}>${icon("arrowLeft")} Geri</button>
      <span class="ab-status">${x.busy ? html`<span class="spin"></span> ${(STAGE[x.busy.stage] || STAGE.mapping)(x.busy.i, x.busy.n)}`
        : dup.length ? html`<span class="err">Aynı REDCap alanı birden fazla satırda seçili.</span>` : `${mapped} sütun eşleştirildi.`}</span>
      <button class="btn primary" disabled=${!!x.busy || dup.length > 0 || (!mapped && !x.llmUnmatched)} onClick=${runImport}>İçe aktar ve incele ${icon("arrowRight")}</button>`;
  } else {
    body = html`<${FileStep} x=${x} onChoose=${choose} onSheet=${(sheet) => load(f.path, sheet)} />`;
    bar = html`<span class="ab-status">${x.reading ? html`<span class="spin"></span> Dosya okunuyor…` : f ? `${f.rows} satır okunacak.` : "Bir Excel dosyası seçin."}</span>
      <button class="btn primary" disabled=${!f || x.reading} onClick=${() => patch({ step: 1 })}>Devam: sütunları eşleştir ${icon("arrowRight")}</button>`;
  }

  return html`<div class="wizard">
    <div class="page"><div class="page-in">
      <div class="page-head"><div><h1>Excel'den veri aktarımı</h1>
        <p class="sub">Çok sayıda hastanın verisini tek dosyadan REDCap'e aktarın.</p></div></div>
      <${Steps} labels=${["Dosya", "Sütun eşleştirme", "İnceleme ve gönderim"]} current=${step} />
      ${body}
    </div></div>
    <div class="wiz-bar">${bar}</div>
  </div>`;
}

function FileStep({ x, onChoose, onSheet }) {
  const f = x.file;
  return html`<div class="grid2">
    <section class="panel"><header class="panel-h"><div><h2>Excel dosyası</h2></div></header>
      <div class="panel-b">
        ${f ? html`<div class="file-card" style="padding:0 0 16px">
            <span class="file-icon">${icon("table")}</span>
            <div style="flex:1"><strong>${f.name}</strong><p class="sub">${f.rows} satır · ${f.columns.length} sütun</p></div>
            <button class="btn sm" disabled=${x.reading} onClick=${onChoose}>Başka dosya seç</button>
          </div>
          <div class="form-grid">
            ${f.sheets.length > 1 && html`<div class="fld"><label for="x-sheet">Sayfa</label><select id="x-sheet" class="input" disabled=${x.reading} value=${f.sheet} onChange=${(e) => onSheet(e.target.value)}>${f.sheets.map((n) => html`<option value=${n}>${n}</option>`)}</select></div>`}
            <div class="fld"><label for="x-group">Hangi sütun hastayı belirtiyor?</label><select id="x-group" class="input" value=${x.groupCol} onChange=${(e) => patch({ groupCol: e.target.value })}>${f.columns.map((c) => html`<option value=${c.name}>${c.name}</option>`)}</select>
              <span class="help">Bu sütunda aynı değere sahip satırlar tek hasta sayılır. Bu sütun bir alana eşleştirilmez.</span></div>
          </div>`
          : html`<div class="empty" style="padding:24px 12px">${icon("table")}<strong>Hasta verilerinin olduğu Excel dosyasını seçin</strong>
              <span>Excel (.xlsx, .xlsm). İlk dolu satır başlık sayılır; her sütun bir bilgi, her satır bir hasta ya da bir hastanın bir kaydıdır.</span>
              <button class="btn primary" disabled=${x.reading} onClick=${onChoose}>${x.reading ? html`<span class="spin"></span>` : icon("upload")} Dosya seç</button></div>`}
      </div>
    </section>
    <section class="panel"><header class="panel-h"><div><h2>Nasıl çalışır?</h2></div></header>
      <div class="panel-b"><ol style="margin:0;padding-left:20px;display:grid;gap:10px;color:var(--ink-2)">
        <li>Sütunlar REDCap alanlarıyla otomatik eşleştirilir; siz kontrol edersiniz.</li>
        <li>Ad-soyad gibi sütunlardan yalnızca gereken kısım (örn. ilk iki harf) alınabilir.</li>
        <li>T.C. kimlik numarası sütunu varsa hasta REDCap'te onunla bulunur, yoksa kaydı açılır. Numara REDCap'e yazılmaz.</li>
        <li>Sonuçları hasta hasta inceleyip onayladıktan sonra REDCap'e gönderirsiniz.</li>
      </ol></div>
    </section>
  </div>`;
}

function MappingStep({ x }) {
  const f = x.file;
  const mapping = x.mapping || [];
  const used = mapping.filter((m) => m.field && m.col !== x.groupCol).map((m) => m.field);
  const dup = used.filter((name, i) => used.indexOf(name) !== i);
  const setMapping = (next) => patch({ mapping: next });
  const firstOther = f.columns.find((c) => c.name !== x.groupCol)?.name || f.columns[0].name;
  return html`<section class="panel">
    <header class="panel-h"><div><h2>Sütun eşleştirme</h2><p class="sub">${used.length} eşleştirme · ${f.columns.length} sütun. Bir sütunu birden çok alana bağlayabilirsiniz; boş bırakılan sütunlar aktarılmaz.</p></div>
      <button class="btn sm" onClick=${() => setMapping([...mapping, { col: firstOther, field: "", tf: "direct" }])}>${icon("plus")} Satır ekle</button></header>
    <div class="map-row head"><span>Excel sütunu</span><span></span><span>REDCap alanı</span><span>Dönüşüm</span><span></span></div>
    ${mapping.map((m, i) => {
      const col = f.columns.find((c) => c.name === m.col);
      const upd = (p) => setMapping(mapping.map((y, j) => (j === i ? { ...y, ...p, auto: false } : y)));
      const isGroup = m.col === x.groupCol;
      return html`<div class=${"map-row" + (m.field && !isGroup ? "" : " unmapped")}>
        <div class="col">
          <select class="input" aria-label="Excel sütunu" value=${m.col} onChange=${(e) => upd({ col: e.target.value })}>${f.columns.map((c) => html`<option value=${c.name}>${c.name}</option>`)}</select>
          <small style="margin-top:4px">${col && col.samples.length ? `Örnek: ${col.samples.filter(Boolean).join(" · ")}` : "Bu sütun boş"}</small>
        </div>
        ${icon("arrowRight")}
        <div>
          <${Combo} value=${m.field} options=${f.fields} onChange=${(v) => upd({ field: v })} placeholder=${x.llmUnmatched ? "Eşleşme yok · yapay zekâ önerecek" : "Eşleşme yok · aktarılmaz"} />
          ${isGroup ? html`<span class="err" style="display:block">Bu sütun hastayı belirtiyor; eşleştirilmez.</span>`
            : m.auto && html`<small class="muted">Otomatik eşleştirildi</small>`}
          ${m.field && !isGroup && dup.includes(m.field) && html`<span class="err">Bu alan başka satırda da seçili.</span>`}
        </div>
        <select class="input" aria-label="Dönüşüm" value=${m.tf} onChange=${(e) => upd({ tf: e.target.value })}>${f.transforms.map((t) => html`<option value=${t.code}>${t.label}</option>`)}</select>
        <button class="icon-btn" aria-label="Satırı kaldır" onClick=${() => setMapping(mapping.filter((_, j) => j !== i))}>${icon("trash")}</button>
      </div>`;
    })}
    <div class="panel-b" style="display:grid;gap:4px">
      <label class="check"><input type="checkbox" checked=${!!x.llmUnmatched} onChange=${(e) => patch({ llmUnmatched: e.target.checked })} /> Eşleşmeyen sütunlar için yapay zekâdan öneri iste</label>
      <label class="check"><input type="checkbox" checked=${!!x.llmNormalize} onChange=${(e) => patch({ llmNormalize: e.target.checked })} /> REDCap biçimine uymayan değerleri yapay zekâ ile düzeltmeyi dene</label>
      ${(x.llmUnmatched || x.llmNormalize) && html`<span class="help">Sütun başlıkları ve örnek değerler projenin yapay zekâ modeline gönderilir.</span>`}
    </div>
  </section>`;
}

function ImportSummary({ summary, onClose }) {
  const ai = summary.aiMapped || [];
  return html`<div class=${"notice " + (summary.warnings?.length ? "warn" : "ok")} style="margin-bottom:16px">${icon(summary.warnings?.length ? "alert" : "check")}
    <div class="txt"><strong>${summary.patients} hasta aktarıldı.</strong> ${summary.mapped} sütun eşleşti${summary.ignored ? `, ${summary.ignored} sütun aktarılmadı` : ""}.
      ${summary.normalized > 0 && html` ${summary.normalized} değer REDCap biçimine çevrildi.`}
      ${ai.length > 0 && html`<div>Yapay zekânın eşleştirdiği sütunlar: ${ai.map((m) => `${m.col} → ${m.label}`).join(", ")}</div>`}
      ${(summary.warnings || []).map((w) => html`<div>${w}</div>`)}</div>
    <button class="icon-btn" aria-label="Kapat" onClick=${onClose}>${icon("x")}</button></div>`;
}
