import { html, useState } from "../lib.js";
import { icon } from "../icons.js";
import { api, data as D } from "../api.js";
import { toast, openModal, closeModal, go, bump, set } from "../store.js";
import { Steps, Seg, DropZone, FileList, Modal, Combo, confirmBox, displayValue, hasVal, tcValid, maskTc, norm, editRules, ruleSummary } from "../ui.js";

const FIELD_INDEX = Object.fromEntries(D.allFields().map((f) => [f.name, f]));
const fieldLabel = (name) => FIELD_INDEX[name]?.label || name;
const formLabel = (name) => D.FORMS[name]?.label || name;
const TOTAL_FIELDS = D.allFields().filter((f) => !["calc", "readonly"].includes(f.type)).length;

// One name for a queued patient everywhere in the flow.
function patientName(p) {
  if (p.label) return p.label;
  if (p.mode === "new") return "Yeni hasta";
  return p.idType === "record" ? "Kayıt " + p.identifier : "Kayıtlı hasta";
}

function idLine(p) {
  if (p.mode === "new") return "Yeni hasta · kayıt gönderimde açılır";
  if (p.idType === "tc") return `Kayıtlı hasta · T.C. ${maskTc(p.identifier)}`;
  return `Kayıtlı hasta · Kayıt ${p.identifier}`;
}

// ================= Document import =================
export function DocumentsView() {
  const [step, setStep] = useState(0);
  const [queue, setQueue] = useState(D.SAMPLE_QUEUE);
  const [scope, setScope] = useState({ mode: "custom", fields: new Set(["hasta_dogum_tarihi", "hasta_yasadigi_sehir", ...D.fieldsOf("tani_lab").map((f) => f.name), ...D.fieldsOf("mr").map((f) => f.name), ...D.fieldsOf("biyopsi").map((f) => f.name), "tedavi_tipi", ...D.fieldsOf("onkolojik_izlem").map((f) => f.name), ...D.fieldsOf("fonksiyonel_izlem").map((f) => f.name)]) });
  const [scan, setScan] = useState(null);
  const [results, setResults] = useState(null);

  const startScan = async () => {
    setStep(2);
    setScan({ patient: 0, doc: 0, total: queue.length });
    const out = await api.scan(queue, (patient, doc, total) => setScan({ patient, doc, total }));
    setResults(queue.map((q) => ({ ...q, fields: out[q.id], approved: false })));
    setScan(null);
    setStep(3);
    toast("Tarama tamamlandı. Sonuçları kontrol edip onaylayın.", "ok");
  };

  const labels = ["Hastalar ve belgeler", "Çıkarılacak bilgiler", "Tarama", "İnceleme ve gönderim"];
  const scopeCount = scope.mode === "all" ? TOTAL_FIELDS : scope.fields.size;
  let body, bar;
  if (step === 0) {
    body = html`<${QueueStep} queue=${queue} setQueue=${setQueue} />`;
    bar = html`<span class="ab-status">${queue.length} hasta, ${queue.reduce((n, q) => n + q.docs.length, 0)} belge taranmaya hazır.</span>
      <button class="btn primary" disabled=${!queue.length} onClick=${() => setStep(1)}>Devam: bilgileri seçin ${icon("arrowRight")}</button>`;
  } else if (step === 1) {
    body = html`<${ScopeStep} scope=${scope} setScope=${setScope} />`;
    bar = html`<button class="btn ghost" onClick=${() => setStep(0)}>${icon("arrowLeft")} Geri</button>
      <span class="ab-status">${scopeCount} alan aranacak.</span>
      <button class="btn primary" disabled=${!scopeCount} onClick=${startScan}>${icon("sparkle")} Taramayı başlat</button>`;
  } else if (step === 2) {
    body = html`<${ScanStep} queue=${queue} scan=${scan} />`;
    bar = html`<span class="ab-status"><span class="spin"></span> Tarama sürüyor. Bu sırada uygulamanın diğer bölümlerini kullanabilirsiniz.</span>
      <button class="btn" onClick=${() => { setScan(null); setStep(1); toast("Tarama durduruldu.", "warn"); }}>Durdur</button>`;
  } else {
    body = html`<${Review} patients=${results} setPatients=${setResults} />`;
    bar = html`<${ReviewBar} patients=${results} setPatients=${setResults} onRestart=${() => { setResults(null); setStep(0); }} />`;
  }

  return html`<div class="wizard">
    <div class="page"><div class="page-in">
      <div class="page-head"><div><h1>Belgelerden veri aktarımı</h1>
        <p class="sub">Hasta belgelerini yükleyin, yapay zekâ REDCap alanlarını bulsun, siz kontrol edip gönderin.</p></div></div>
      <${Steps} labels=${labels} current=${step} />
      ${body}
    </div></div>
    <div class="wiz-bar">${bar}</div>
  </div>`;
}

function QueueStep({ queue, setQueue }) {
  const [mode, setMode] = useState("new");
  const [idType, setIdType] = useState("tc");
  const [identifier, setIdentifier] = useState("");
  const [label, setLabel] = useState("");
  const [docs, setDocs] = useState([]);
  const idOk = mode === "new" || (idType === "tc" ? tcValid(identifier) : /^\d+-\d+$/.test(identifier.trim()));
  const add = () => {
    setQueue([...queue, { id: "q" + Date.now(), label: label.trim(), mode, idType: mode === "new" ? null : idType, identifier: identifier.trim(), docs }]);
    setDocs([]); setLabel(""); setIdentifier("");
    toast("Hasta listeye eklendi.", "ok");
  };
  return html`<div class="grid2">
    <section class="panel">
      <header class="panel-h"><div><h2>Hasta ekle</h2><p class="sub">Bir hastanın tüm belgelerini birlikte ekleyin.</p></div></header>
      <div class="panel-b">
        <div class="fld"><span class="lab">Hasta</span>
          <${Seg} label="Hasta türü" value=${mode} onChange=${setMode} options=${[{ code: "new", label: "Yeni hasta" }, { code: "existing", label: "REDCap'te kayıtlı" }]} /></div>
        ${mode === "existing" && html`<div class="fld"><span class="lab">Hastayı nasıl bulalım?</span>
          <${Seg} small label="Tanımlayıcı" value=${idType} onChange=${(v) => { setIdType(v); setIdentifier(""); }} options=${[{ code: "tc", label: "T.C. kimlik no" }, { code: "record", label: "Kayıt no" }]} />
          <input class="input w-m" aria-label=${idType === "tc" ? "T.C. kimlik numarası" : "Kayıt numarası"} inputmode=${idType === "tc" ? "numeric" : "text"}
            placeholder=${idType === "tc" ? "11 haneli numara" : "Örn. 17-5"} value=${identifier} onInput=${(e) => setIdentifier(idType === "tc" ? e.target.value.replace(/\D/g, "").slice(0, 11) : e.target.value)} />
          ${identifier && !idOk && html`<span class="err">${idType === "tc" ? "Geçerli bir T.C. kimlik numarası girin." : "Kayıt numarasını 17-5 biçiminde yazın."}</span>`}
        </div>`}
        <div class="fld"><label for="q-label">Listede görünecek kısa ad <span class="muted">(isteğe bağlı)</span></label>
          <input id="q-label" class="input w-m" placeholder="Örn. AY-01" value=${label} onInput=${(e) => setLabel(e.target.value)} />
          <span class="help">Hastanın adını yazmayın; yalnızca sizin ayırt etmeniz için.</span></div>
        <div class="fld"><span class="lab">Belgeler</span>
          <${DropZone} onFiles=${(list) => setDocs([...docs, ...list.map((x) => ({ name: x.name }))])} hint="PDF, Word (DOCX), TXT, RTF veya görüntü dosyası" />
          <${FileList} files=${docs} onRemove=${(i) => setDocs(docs.filter((_, j) => j !== i))} /></div>
        <button class="btn primary" disabled=${!docs.length || !idOk} onClick=${add}>${icon("plus")} Hastayı listeye ekle</button>
        ${!docs.length && html`<p class="help" style="margin-top:8px">Eklemek için en az bir belge seçin.</p>`}
      </div>
    </section>
    <section class="panel">
      <header class="panel-h"><div><h2>Taranacak hastalar</h2><p class="sub">${queue.length} hasta</p></div></header>
      ${queue.length ? html`<ul class="queue">${queue.map((q, i) => html`<li key=${q.id}>
          <span class="avatar">${i + 1}</span>
          <div><strong>${patientName(q)}</strong><small class="muted" style="display:block">${idLine(q)}</small></div>
          <button class="icon-btn" aria-label="Hastayı listeden çıkar" onClick=${() => setQueue(queue.filter((x) => x.id !== q.id))}>${icon("trash")}</button>
          <div class="docs">${q.docs.map((d) => html`<span class="chip">${icon("doc")}<span>${d.name}</span></span>`)}</div>
        </li>`)}</ul>`
        : html`<div class="empty">${icon("doc")}<strong>Henüz hasta eklenmedi</strong><span>Soldaki formdan hasta ve belgelerini ekleyin.</span></div>`}
    </section>
  </div>`;
}

function ScopeStep({ scope, setScope }) {
  const forms = Object.keys(D.FORMS);
  const [active, setActive] = useState("mr");
  const [q, setQ] = useState("");
  const fieldsIn = (form) => D.fieldsOf(form).filter((f) => !["calc", "readonly"].includes(f.type));
  const countIn = (form) => fieldsIn(form).filter((f) => scope.fields.has(f.name)).length;
  const setFields = (names, on) => {
    const next = new Set(scope.fields);
    names.forEach((n) => (on ? next.add(n) : next.delete(n)));
    setScope({ ...scope, fields: next });
  };
  const shown = q ? D.allFields().filter((f) => !["calc", "readonly"].includes(f.type) && norm(f.label + " " + f.name).includes(norm(q))) : fieldsIn(active).map((f) => ({ ...f, form: active }));
  return html`<div>
    <div class="choice-cards">
      <button class=${"choice-card" + (scope.mode === "all" ? " on" : "")} onClick=${() => setScope({ ...scope, mode: "all" })}>
        <span class="box"></span>
        <div><strong>Projedeki tüm alanlar</strong><span>${TOTAL_FIELDS} alan. Belgede ne varsa bulunur; tarama daha uzun sürer.</span></div>
      </button>
      <button class=${"choice-card" + (scope.mode === "custom" ? " on" : "")} onClick=${() => setScope({ ...scope, mode: "custom" })}>
        <span class="box"></span>
        <div><strong>Seçtiğim formlar ve alanlar</strong><span>${scope.fields.size} alan seçili. Daha hızlı ve daha az hatalı.</span></div>
      </button>
    </div>
    ${scope.mode === "custom" && html`<section class="panel">
      <header class="panel-h"><div><h2>Aranacak alanlar</h2><p class="sub">Seçiminiz bu proje için hatırlanır.</p></div>
        <label class="search" style="flex:0 1 320px">${icon("search")}<input class="input" type="search" placeholder="Alan ara" aria-label="Alan ara" value=${q} onInput=${(e) => setQ(e.target.value)} /></label>
      </header>
      <div class="scope">
        <div class="scope-forms">
          ${forms.map((form) => {
            const n = countIn(form), total = fieldsIn(form).length;
            return html`<div class=${"scope-row" + (form === active && !q ? " on" : "")}>
              <input type="checkbox" aria-label=${formLabel(form) + " formunun tüm alanları"} checked=${n === total} ref=${(el) => el && (el.indeterminate = n > 0 && n < total)}
                onChange=${(e) => setFields(fieldsIn(form).map((f) => f.name), e.target.checked)} style="width:20px;height:20px;accent-color:var(--brand)" />
              <button class="name" onClick=${() => { setActive(form); setQ(""); }}>${formLabel(form)}</button>
              <small class="num">${n}/${total}</small>
              ${D.RULES.forms[form] && html`<span class="badge b-brand" title=${ruleSummary(D.RULES.forms[form])}>talimat</span>`}
            </div>`;
          })}
        </div>
        <div class="scope-fields">
          <div class="scope-head">
            <strong style="flex:1">${q ? `“${q}” için sonuçlar` : formLabel(active)}</strong>
            ${!q && html`<button class="btn sm" onClick=${async () => { const p = await editRules(formLabel(active) + " formu", D.RULES.forms[active] || {}); if (p) { D.RULES.forms[active] = p; setScope({ ...scope }); } }}>${icon("rules")} Form talimatları</button>`}
          </div>
          ${shown.map((f) => html`<div class="scope-row">
            <input type="checkbox" id=${"sc-" + f.name} checked=${scope.fields.has(f.name)} onChange=${(e) => setFields([f.name], e.target.checked)} style="width:20px;height:20px;accent-color:var(--brand)" />
            <label for=${"sc-" + f.name} style="flex:1">${f.label}${q && html` <small>· ${formLabel(f.form)}</small>`}<small style="display:block;font-family:var(--mono)">${f.name}</small></label>
            ${D.RULES.fields[f.name] && html`<span class="badge b-brand" title=${ruleSummary(D.RULES.fields[f.name])}>talimat</span>`}
            <button class="icon-btn" title="Bu alan için yapay zekâ talimatı" aria-label=${f.label + " için talimat"}
              onClick=${async () => { const p = await editRules(f.label + " alanı", D.RULES.fields[f.name] || {}); if (p) { D.RULES.fields[f.name] = p; setScope({ ...scope }); } }}>${icon("rules")}</button>
          </div>`)}
        </div>
      </div>
    </section>`}
  </div>`;
}

function ScanStep({ queue, scan }) {
  const s = scan || { patient: queue.length, doc: 0, total: queue.length };
  const docsTotal = queue.reduce((n, q) => n + q.docs.length, 0);
  const docsDone = queue.slice(0, s.patient).reduce((n, q) => n + q.docs.length, 0) + s.doc;
  const pct = Math.round((docsDone / docsTotal) * 100);
  const current = queue[s.patient];
  return html`<section class="panel">
    <div class="scan-hero">
      <div style="display:flex;align-items:baseline;gap:14px;flex-wrap:wrap"><span class="big">%${pct}</span>
        <span class="sub">${current ? `${s.patient + 1}. hasta taranıyor · ${current.docs[s.doc]?.name || ""}` : "Sonuçlar hazırlanıyor"}</span></div>
      <div class="bar-progress"><i style=${`width:${pct}%`}></i></div>
    </div>
    <ul class="scan-list">${queue.map((q, i) => html`<li>
      ${i < s.patient ? html`<span class="badge b-ok">${icon("check")} Bitti</span>` : i === s.patient ? html`<span class="spin"></span>` : html`<span class="badge">Sırada</span>`}
      <span class="lbl"><strong>${patientName(q)}</strong> <span class="muted">· ${idLine(q)}</span></span>
      <span class="muted small">${q.docs.length} belge</span>
    </li>`)}</ul>
  </section>`;
}

// ================= Review (shared by document and Excel imports) =================
function needs(f) {
  return f.status === "uncertain" || f.status === "conflict";
}

export function Review({ patients, setPatients }) {
  const [sel, setSel] = useState(patients[0].id);
  const [tab, setTab] = useState(() => (patients[0].fields.some(needs) ? "review" : "all"));
  const [open, setOpen] = useState(null);
  const p = patients.find((x) => x.id === sel) || patients[0];
  const review = p.fields.filter(needs);
  const missing = p.fields.filter((f) => f.status === "not_found");
  const rows = tab === "review" ? review : tab === "missing" ? missing : p.fields;
  const updatePatient = (patch) => setPatients(patients.map((x) => (x.id === p.id ? { ...x, ...patch } : x)));
  const updateField = (i, patch) => updatePatient({ fields: p.fields.map((f, j) => (j === i ? { ...f, ...patch } : f)) });

  const approve = async () => {
    if (review.length) {
      const r = await confirmBox({ title: "İnceleme bekleyen alanlar var", body: `${review.length} alan için yapay zekâ emin değil. Bu değerlerle onaylamak istiyor musunuz?`, ok: "Yine de onayla", cancel: "Alanlara dön" });
      if (r !== "ok") { setTab("review"); return; }
    }
    updatePatient({ approved: true });
    const next = patients.find((x) => x.id !== p.id && !x.approved);
    if (next) setSel(next.id);
  };

  return html`<div class="review">
    <aside class="rv-list" aria-label="Hastalar">
      <h3>Hastalar · ${patients.filter((x) => x.approved).length}/${patients.length} onaylandı</h3>
      ${patients.map((pt) => {
        const n = pt.fields.filter(needs).length;
        return html`<button class=${"rv-pt" + (pt.id === p.id ? " on" : "")} onClick=${() => { setSel(pt.id); setOpen(null); setTab(pt.fields.some(needs) ? "review" : "all"); }}>
          <strong>${patientName(pt)}</strong>
          ${pt.approved ? html`<span class="badge b-ok">${icon("check")} Onaylandı</span>` : n ? html`<span class="badge b-warn">${n} inceleme</span>` : html`<span class="badge b-brand">Hazır</span>`}
          <small>${idLine(pt)}</small>
        </button>`;
      })}
    </aside>
    <section class="panel">
      <header class="panel-h">
        <div><h2>${patientName(p)}</h2>
          <p class="sub">${idLine(p)}${p.docs ? ` · ${p.docs.length} belge` : ""} · ${p.fields.filter((f) => f.status !== "not_found").length} alan bulundu</p></div>
        ${p.approved
          ? html`<button class="btn" onClick=${() => updatePatient({ approved: false })}>Onayı kaldır</button>`
          : html`<button class="btn primary" onClick=${approve}>${icon("check")} Bu hastayı onayla</button>`}
      </header>
      ${p.approved && html`<div class="notice ok" style="margin:14px 20px 0">${icon("check")}<div class="txt">Bu hasta onaylandı. Değer değiştirmek için önce onayı kaldırın.</div></div>`}
      <div class="tabs" role="tablist">
        <button role="tab" aria-selected=${tab === "review"} onClick=${() => setTab("review")}>İnceleme gerekenler (${review.length})</button>
        <button role="tab" aria-selected=${tab === "all"} onClick=${() => setTab("all")}>Tüm alanlar (${p.fields.length})</button>
        <button role="tab" aria-selected=${tab === "missing"} onClick=${() => setTab("missing")}>Bulunamayanlar (${missing.length})</button>
      </div>
      <div style="overflow-x:auto">
        <table class="data rv-table">
          <thead><tr><th>Alan</th><th>Değer</th><th>Güven</th><th>Kaynak</th><th></th></tr></thead>
          <tbody>${rows.map((fr) => {
            const i = p.fields.indexOf(fr);
            const def = FIELD_INDEX[fr.field] || {};
            const isOpen = open === fr.field;
            return [
              html`<tr class=${"click" + (needs(fr) ? " need" : "") + (fr.edited ? " edited" : "")} tabindex="0" onClick=${() => setOpen(isOpen ? null : fr.field)} onKeyDown=${(e) => e.key === "Enter" && setOpen(isOpen ? null : fr.field)}>
                <td><strong>${fieldLabel(fr.field)}</strong><small>${formLabel(fr.form)}</small></td>
                <td>${hasVal(fr.value) ? html`<span class="rv-val">${displayValue(def, fr.value)}</span>` : html`<span class="rv-val none">bulunamadı</span>`}
                  ${needs(fr) && html` <span class="badge b-warn">${fr.status === "conflict" ? "Çelişki" : "Emin değil"}</span>`}</td>
                <td>${fr.conf ? html`<span class=${"conf" + (fr.conf < 0.75 ? " low" : "")}><span class="meter"><i style=${`width:${Math.round(fr.conf * 100)}%`}></i></span>%${Math.round(fr.conf * 100)}</span>` : "—"}</td>
                <td>${fr.evidence ? html`<q>${fr.evidence}</q>` : html`<span class="muted">—</span>`}</td>
                <td>${icon(isOpen ? "chevDown" : "chevRight")}</td>
              </tr>`,
              isOpen && html`<tr class="rv-detail"><td colspan="5"><${FieldDetail} fr=${fr} def=${def} locked=${p.approved}
                onSave=${(value) => { updateField(i, { value, status: hasVal(value) ? "found" : "not_found", edited: true, conf: fr.conf || 1 }); setOpen(null); toast("Değer güncellendi.", "ok"); }} /></td></tr>`,
            ];
          })}</tbody>
        </table>
        ${rows.length === 0 && html`<div class="empty">${icon("check")}<strong>${tab === "review" ? "İnceleme bekleyen alan yok" : "Bu listede alan yok"}</strong></div>`}
      </div>
    </section>
  </div>`;
}

function FieldDetail({ fr, def, locked, onSave }) {
  const [value, setValue] = useState(fr.value);
  const choices = def.choices || [];
  return html`<div class="rv-detail-in">
    <div>
      ${fr.candidates ? html`<div class="fld"><span class="lab">Belgelerde bulunan adaylar</span>
          <div class="opts">${fr.candidates.map((c) => html`<button type="button" class=${"opt" + (c.value === value ? " on" : "")} disabled=${locked} onClick=${() => setValue(c.value)}>
            <span class="box"></span><span class="opt-text">${displayValue(def, c.value)}<small>“${c.evidence}”</small></span></button>`)}</div></div>`
        : html`<div class="fld"><span class="lab">Kanıt</span><span>${fr.evidence ? html`<q>${fr.evidence}</q>` : "Belgelerde bu alana ait bilgi bulunamadı."}</span>
          ${fr.source && html`<span class="help">${icon("doc")} ${fr.source}</span>`}</div>`}
    </div>
    <div class="fld">
      <label for=${"rv-" + fr.field}>REDCap'e gidecek değer</label>
      ${choices.length
        ? html`<select id=${"rv-" + fr.field} class="input" disabled=${locked} value=${value} onChange=${(e) => setValue(e.target.value)}>
            <option value="">Boş bırak</option>${choices.map((c) => html`<option value=${c.code}>${c.label}</option>`)}</select>`
        : html`<input id=${"rv-" + fr.field} class="input" type=${def.type === "date" ? "date" : "text"} disabled=${locked} value=${Array.isArray(value) ? value.join(", ") : value} onInput=${(e) => setValue(e.target.value)} />`}
      <div style="display:flex;gap:8px;margin-top:6px">
        <button class="btn primary sm" disabled=${locked} onClick=${() => onSave(value)}>Bu değeri kullan</button>
        <button class="btn sm" disabled=${locked} onClick=${() => onSave("")}>Alanı boş bırak</button>
      </div>
    </div>
  </div>`;
}

function TcModal({ patients }) {
  const [tcs, setTcs] = useState({});
  const ok = patients.every((p) => tcValid(tcs[p.id] || ""));
  return html`<${Modal} title="T.C. kimlik numaraları" onClose=${() => closeModal(null)}
    footer=${html`<button class="btn ghost" onClick=${() => closeModal(null)}>Vazgeç</button><button class="btn primary" disabled=${!ok} onClick=${() => closeModal(tcs)}>Gönderime devam et</button>`}>
    <p>Yeni hastalar için REDCap'te kayıt açılacak. Mükerrer kaydı önlemek için T.C. kimlik numaralarını girin. Numaralar bu bilgisayarda saklanmaz.</p>
    ${patients.map((p) => {
      const v = tcs[p.id] || "";
      return html`<div class="fld"><label for=${"tc-" + p.id}>${patientName(p)}</label>
        <input id=${"tc-" + p.id} class="input w-m" inputmode="numeric" maxlength="11" value=${v} onInput=${(e) => setTcs({ ...tcs, [p.id]: e.target.value.replace(/\D/g, "") })} />
        ${v.length === 11 && !tcValid(v) && html`<span class="err">Geçerli bir T.C. kimlik numarası değil.</span>`}</div>`;
    })}
  <//>`;
}

function ResultModal({ result }) {
  return html`<${Modal} title="Gönderim tamamlandı" onClose=${() => closeModal(null)}
    footer=${html`<button class="btn" onClick=${() => closeModal("records")}>Kayıtlara git</button><button class="btn primary" onClick=${() => closeModal(null)}>Tamam</button>`}>
    <div class="notice ok">${icon("check")}<div class="txt"><strong>${result.done.length} hasta REDCap'e gönderildi.</strong></div></div>
    <table class="data"><tbody>${result.done.map((d) => html`<tr><td>${d.label || "Hasta"}</td><td><span class="rid">${d.record}</span></td><td>${d.created ? html`<span class="badge b-brand">Yeni kayıt açıldı</span>` : html`<span class="badge b-ok">Güncellendi</span>`}</td></tr>`)}</tbody></table>
    ${result.warnings.length > 0 && html`<div class="fld" style="margin-top:16px"><span class="lab">Bilgi</span>${result.warnings.map((w) => html`<span class="help">${w}</span>`)}</div>`}
  <//>`;
}

export function ReviewBar({ patients, setPatients, onRestart }) {
  const approved = patients.filter((p) => p.approved);
  const [busy, setBusy] = useState(null);
  const submit = async () => {
    const fresh = approved.filter((p) => p.mode === "new");
    if (fresh.length) {
      const tcs = await openModal(TcModal, { patients: fresh });
      if (!tcs) return;
    }
    setBusy({ i: 0, n: approved.length });
    const result = await api.submit(approved, (i, n) => setBusy({ i, n }));
    setBusy(null);
    setPatients(patients.filter((p) => !p.approved));
    bump();
    set({ session: await api.session() });
    const next = await openModal(ResultModal, { result });
    if (next === "records") go("records");
    else if (patients.length === approved.length) onRestart();
  };
  return html`<button class="btn ghost" onClick=${async () => (await confirmBox({ title: "Baştan başla", body: "Tarama sonuçları silinecek. Emin misiniz?", ok: "Baştan başla", tone: "danger" })) === "ok" && onRestart()}>${icon("arrowLeft")} Baştan başla</button>
    <span class="ab-status">${busy ? html`<span class="spin"></span> ${busy.i + 1}/${busy.n} hasta gönderiliyor…` : `${approved.length} / ${patients.length} hasta onaylandı.`}</span>
    <button class="btn" onClick=${() => toast("Excel dosyası kaydedildi: Belgeler/tarama_sonuclari.xlsx", "ok")}>${icon("download")} Excel olarak kaydet</button>
    <button class="btn primary" disabled=${!approved.length || !!busy} onClick=${submit}>${icon("send")} Onaylanan ${approved.length} hastayı REDCap'e gönder</button>`;
}

// ================= Excel import =================
export function ExcelView() {
  const [step, setStep] = useState(0);
  const [file, setFile] = useState(D.EXCEL_FILE);
  const [sheet, setSheet] = useState(D.EXCEL_FILE.sheets[0]);
  const [groupCol, setGroupCol] = useState("Hasta No");
  const [mapping, setMapping] = useState(D.EXCEL_MAPPING);
  const [llmUnmatched, setLlmUnmatched] = useState(true);
  const [llmNormalize, setLlmNormalize] = useState(false);
  const [busy, setBusy] = useState(null);
  const [results, setResults] = useState(null);

  const fieldOptions = D.allFields().filter((f) => !["calc", "readonly"].includes(f.type)).map((f) => ({ code: f.name, label: `${f.label} · ${formLabel(f.form)}`, hint: f.name }));
  const used = mapping.filter((m) => m.field).map((m) => m.field);
  const dup = used.filter((f, i) => used.indexOf(f) !== i);
  const mappedCount = mapping.filter((m) => m.field).length;

  const runImport = async () => {
    setBusy({ i: 0, n: 10 });
    const out = await api.excelImport((i, n) => setBusy({ i, n }));
    setBusy(null);
    setResults(out.map((x) => ({ ...x, approved: false })));
    setStep(2);
  };

  let body, bar;
  if (step === 0) {
    body = html`<div class="grid2">
      <section class="panel"><header class="panel-h"><div><h2>Excel dosyası</h2></div></header>
        <div class="panel-b">
          ${file ? html`<div class="file-card" style="padding:0 0 16px">
              <span class="file-icon">${icon("table")}</span>
              <div style="flex:1"><strong>${file.name}</strong><p class="sub">${file.rows} satır · ${file.columns.length} sütun</p></div>
              <button class="btn sm" onClick=${() => setFile(null)}>Başka dosya seç</button>
            </div>`
            : html`<${DropZone} title="Excel dosyasını buraya sürükleyin" accept=".xlsx,.xls,.csv" hint="XLSX, XLS veya CSV" onFiles=${(l) => l[0] && setFile({ ...D.EXCEL_FILE, name: l[0].name })} />`}
          ${file && html`<div class="form-grid">
            <div class="fld"><label for="x-sheet">Sayfa</label><select id="x-sheet" class="input" value=${sheet} onChange=${(e) => setSheet(e.target.value)}>${file.sheets.map((s) => html`<option value=${s}>${s}</option>`)}</select></div>
            <div class="fld"><label for="x-group">Hangi sütun hastayı belirtiyor?</label><select id="x-group" class="input" value=${groupCol} onChange=${(e) => setGroupCol(e.target.value)}>${file.columns.map((c) => html`<option value=${c.name}>${c.name}</option>`)}</select>
              <span class="help">Aynı değere sahip satırlar tek hasta sayılır.</span></div>
          </div>`}
        </div>
      </section>
      <section class="panel"><header class="panel-h"><div><h2>Nasıl çalışır?</h2></div></header>
        <div class="panel-b"><ol style="margin:0;padding-left:20px;display:grid;gap:10px;color:var(--ink-2)">
          <li>Sütunlar REDCap alanlarıyla otomatik eşleştirilir; siz kontrol edersiniz.</li>
          <li>Ad-soyad gibi sütunlardan yalnızca gereken kısım (örn. ilk iki harf) alınabilir.</li>
          <li>Eşleşmeyen sütunlar için yapay zekâ öneri yapabilir.</li>
          <li>Sonuçları hasta hasta inceleyip onayladıktan sonra REDCap'e gönderirsiniz.</li>
        </ol></div>
      </section>
    </div>`;
    bar = html`<span class="ab-status">${file ? `${file.rows} satır okunacak.` : "Bir Excel dosyası seçin."}</span>
      <button class="btn primary" disabled=${!file} onClick=${() => setStep(1)}>Devam: sütunları eşleştir ${icon("arrowRight")}</button>`;
  } else if (step === 1) {
    body = html`<section class="panel">
      <header class="panel-h"><div><h2>Sütun eşleştirme</h2><p class="sub">${mappedCount} eşleştirme · ${file.columns.length} sütun. Bir sütunu birden çok alana bağlayabilirsiniz.</p></div>
        <button class="btn sm" onClick=${() => setMapping([...mapping, { col: file.columns[0].name, field: "", tf: "direct" }])}>${icon("plus")} Satır ekle</button></header>
      <div class="map-row head"><span>Excel sütunu</span><span></span><span>REDCap alanı</span><span>Dönüşüm</span><span></span></div>
      ${mapping.map((m, i) => {
        const col = file.columns.find((c) => c.name === m.col);
        const upd = (patch) => setMapping(mapping.map((x, j) => (j === i ? { ...x, ...patch, auto: false } : x)));
        return html`<div class=${"map-row" + (m.field ? "" : " unmapped")}>
          <div class="col">
            <select class="input" aria-label="Excel sütunu" value=${m.col} onChange=${(e) => upd({ col: e.target.value })}>${file.columns.map((c) => html`<option value=${c.name}>${c.name}</option>`)}</select>
            <small style="margin-top:4px">Örnek: ${col.samples.filter(Boolean).join(" · ")}</small>
          </div>
          ${icon("arrowRight")}
          <div>
            <${Combo} value=${m.field} options=${fieldOptions} onChange=${(v) => upd({ field: v })} placeholder=${llmUnmatched ? "Eşleşme yok · yapay zekâ önerecek" : "Eşleşme yok"} />
            ${m.auto && html`<small class="muted">Otomatik eşleştirildi</small>`}
            ${m.field && dup.includes(m.field) && html`<span class="err">Bu alan başka satırda da seçili.</span>`}
          </div>
          <select class="input" aria-label="Dönüşüm" value=${m.tf} onChange=${(e) => upd({ tf: e.target.value })}>${D.TRANSFORMS.map((t) => html`<option value=${t.code}>${t.label}</option>`)}</select>
          <button class="icon-btn" aria-label="Satırı kaldır" onClick=${() => setMapping(mapping.filter((_, j) => j !== i))}>${icon("trash")}</button>
        </div>`;
      })}
      <div class="panel-b" style="display:grid;gap:4px">
        <label class="check"><input type="checkbox" checked=${llmUnmatched} onChange=${(e) => setLlmUnmatched(e.target.checked)} /> Eşleşmeyen sütunlar için yapay zekâdan öneri iste</label>
        <label class="check"><input type="checkbox" checked=${llmNormalize} onChange=${(e) => setLlmNormalize(e.target.checked)} /> REDCap biçimine uymayan değerleri yapay zekâ ile düzeltmeyi dene</label>
      </div>
    </section>`;
    bar = html`<button class="btn ghost" onClick=${() => setStep(0)}>${icon("arrowLeft")} Geri</button>
      <span class="ab-status">${busy ? html`<span class="spin"></span> Satırlar okunuyor… %${busy.i * 10}` : dup.length ? html`<span class="err">Aynı REDCap alanı birden fazla satırda seçili.</span>` : `${mappedCount} sütun eşleştirildi.`}</span>
      <button class="btn primary" disabled=${!!busy || dup.length > 0 || (!mappedCount && !llmUnmatched)} onClick=${runImport}>İçe aktar ve incele ${icon("arrowRight")}</button>`;
  } else {
    body = html`<${Review} patients=${results} setPatients=${setResults} />`;
    bar = html`<${ReviewBar} patients=${results} setPatients=${setResults} onRestart=${() => { setResults(null); setStep(0); }} />`;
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
