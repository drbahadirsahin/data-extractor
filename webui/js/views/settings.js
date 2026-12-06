import { html, useState } from "../lib.js";
import { icon } from "../icons.js";
import { api, data as D } from "../api.js";
import { useStore, toast, go, openModal, closeModal, set } from "../store.js";
import { Seg, Modal, confirmBox, editRules, ruleSummary } from "../ui.js";
import { runSync } from "./records.js";

const SECTIONS = [
  { code: "redcap", label: "REDCap bağlantısı", icon: "database" },
  { code: "model", label: "Yapay zekâ modeli", icon: "chip" },
  { code: "rules", label: "Alanlar ve talimatlar", icon: "rules" },
  { code: "app", label: "Uygulama", icon: "app" },
];

export function SettingsView() {
  const [sec, setSec] = useState("redcap");
  return html`<div class="page"><div class="page-in">
    <div class="page-head"><div><h1>Ayarlar</h1><p class="sub">Bağlantılar, yapay zekâ ve uygulama tercihleri.</p></div></div>
    <div class="settings">
      <nav class="subnav" aria-label="Ayar bölümleri">
        ${SECTIONS.map((s) => html`<button aria-current=${sec === s.code} onClick=${() => setSec(s.code)}>${icon(s.icon)} ${s.label}</button>`)}
      </nav>
      <div class="stack">
        ${sec === "redcap" && html`<${RedcapSettings} />`}
        ${sec === "model" && html`<${ModelSettings} />`}
        ${sec === "rules" && html`<${RuleSettings} />`}
        ${sec === "app" && html`<${AppSettings} />`}
      </div>
    </div>
  </div></div>`;
}

export function TokenForm({ onSaved, compact }) {
  const s = useStore();
  const [token, setToken] = useState("");
  const [show, setShow] = useState(false);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState(null);
  const [error, setError] = useState("");
  const test = async () => {
    setBusy(true); setError(""); setResult(null);
    try { setResult(await api.validateToken(token)); } catch (e) { setError(e.message); }
    setBusy(false);
  };
  return html`<div>
    <div class="fld">
      <label for="api-url">REDCap sunucu adresi</label>
      <div class="with-icon"><input id="api-url" class="input" readonly value=${s.session?.apiUrl || ""} />${icon("lock")}</div>
      <span class="help">Kurumunuz tarafından ayarlandı.</span>
    </div>
    <div class="fld">
      <label for="api-token">API anahtarı (token)</label>
      <div style="display:flex;gap:8px">
        <input id="api-token" class="input" type=${show ? "text" : "password"} autocomplete="off" spellcheck="false" style="font-family:var(--mono)"
          placeholder="REDCap'ten kopyaladığınız anahtarı yapıştırın" value=${token} onInput=${(e) => { setToken(e.target.value.trim()); setResult(null); }} />
        <button class="btn" type="button" onClick=${() => setShow(!show)} aria-pressed=${show}>${icon("eye")} ${show ? "Gizle" : "Göster"}</button>
      </div>
      <span class="help">REDCap'te projenin “API” sayfasından alınır. Anahtar bu bilgisayarda şifreli saklanır.</span>
      ${error && html`<span class="err">${error}</span>`}
    </div>
    ${result && html`<div class="result-card">
      <strong>${icon("check")} Bağlantı başarılı</strong>
      <dl><dt>Proje</dt><dd>${result.projectName} (${result.projectId})</dd><dt>Kullanıcı</dt><dd>${result.user}</dd><dt>Grup</dt><dd>${result.dagName}</dd></dl>
    </div>`}
    <div style="display:flex;gap:10px;flex-wrap:wrap">
      ${result
        ? html`<button class="btn primary" onClick=${() => { toast(`${result.projectName} kaydedildi.`, "ok"); onSaved && onSaved(result); setToken(""); setResult(null); }}>${icon("check")} Projeyi kaydet</button>`
        : html`<button class="btn primary" disabled=${!token || busy} onClick=${test}>${busy ? "Kontrol ediliyor…" : "Bağlantıyı kontrol et"}</button>`}
    </div>
  </div>`;
}

function RedcapSettings() {
  const s = useStore();
  const ses = s.session;
  const [adding, setAdding] = useState(false);
  return html`
    <section class="panel">
      <header class="panel-h"><div><h2>Bağlı projeler</h2><p class="sub">Her proje kendi API anahtarıyla bağlanır.</p></div>
        <button class="btn" onClick=${() => setAdding(!adding)}>${icon("plus")} Proje bağla</button></header>
      ${ses.projects.map((p) => html`<div class="proj-row">
        <span class="file-icon" style="background:var(--brand-tint);color:var(--brand)">${icon("database")}</span>
        <div><strong>${p.name}</strong><small>Proje ${p.id} · ${p.user} · ${p.dagName}</small></div>
        ${p.id === ses.project.id ? html`<span class="badge b-ok">${icon("check")} Etkin proje</span>`
          : html`<button class="btn sm" onClick=${async () => { await api.setProject(p.id); set({ session: await api.session() }); toast(p.name + " etkin proje yapıldı.", "ok"); }}>Etkin yap</button>`}
        <button class="btn sm ghost danger" onClick=${async () => (await confirmBox({ title: "Projeyi kaldır", body: `${p.name} bağlantısı ve bu bilgisayardaki API anahtarı silinecek. REDCap'teki veriler etkilenmez.`, ok: "Kaldır", tone: "danger" })) === "ok" && toast("Prototipte proje kaldırılmaz.", "warn")}>Kaldır</button>
      </div>`)}
    </section>
    ${adding && html`<section class="panel"><header class="panel-h"><div><h2>Yeni proje bağla</h2></div></header>
      <div class="panel-b"><${TokenForm} onSaved=${() => setAdding(false)} /></div></section>`}
    ${ses.canSwitchDag && html`<section class="panel">
      <header class="panel-h"><div><h2>Veri erişim grubu</h2><p class="sub">Hangi merkezin kayıtlarıyla çalıştığınızı belirler. Üst çubuktan da değiştirilebilir.</p></div></header>
      <div class="panel-b"><dl class="kv"><dt>Etkin grup</dt><dd>${ses.dagName}</dd><dt>Kullanıcı</dt><dd>${ses.user}</dd></dl></div>
    </section>`}`;
}

function ModelSettings() {
  const [m, setM] = useState({ ...D.LLM_SETTINGS });
  const [busy, setBusy] = useState(false);
  const upd = (k, v) => setM({ ...m, [k]: v });
  const PROVIDERS = [
    { code: "gateway", label: "Kurum ağ geçidi" },
    { code: "local_ollama", label: "Bu bilgisayarda (Ollama)" },
    { code: "remote_ollama", label: "Ağdaki Ollama" },
    { code: "openai_compatible", label: "OpenAI uyumlu servis" },
  ];
  const urlKey = { gateway: "gatewayUrl", local_ollama: "localUrl", remote_ollama: "remoteUrl", openai_compatible: "apiUrl" }[m.provider];
  return html`<section class="panel">
    <header class="panel-h"><div><h2>Yapay zekâ modeli</h2><p class="sub">Belgelerden veri çıkaran açık kaynaklı model ve bağlantısı.</p></div>
      <span class="badge b-brand">Gelişmiş</span></header>
    <div class="panel-b">
      <div class="fld"><span class="lab">Model nerede çalışıyor?</span><${Seg} label="Sağlayıcı" value=${m.provider} onChange=${(v) => upd("provider", v)} options=${PROVIDERS} /></div>
      <div class="form-grid">
        <div class="fld"><label for="m-url">Adres</label><input id="m-url" class="input" value=${m[urlKey]} onInput=${(e) => upd(urlKey, e.target.value)} placeholder="https://…" /></div>
        <div class="fld"><label for="m-model">Model adı</label><input id="m-model" class="input" style="font-family:var(--mono)" value=${m.model} onInput=${(e) => upd("model", e.target.value)} /></div>
      </div>
      ${m.provider === "openai_compatible" && html`<div class="fld"><label for="m-key">API anahtarı</label><input id="m-key" class="input w-m" type="password" placeholder="Kayıtlı anahtar korunur" /></div>`}
      <details class="adv"><summary>Ayrıntılı ayarlar</summary>
        <div class="form-grid">
          <div class="fld"><label for="m-temp">Sıcaklık (temperature)</label><input id="m-temp" class="input w-s" type="number" step="0.1" min="0" max="2" value=${m.temperature} onInput=${(e) => upd("temperature", +e.target.value)} /><span class="help">0 en tutarlı sonuçları verir.</span></div>
          <div class="fld"><label for="m-tok">En fazla yanıt uzunluğu</label><div class="unit"><input id="m-tok" class="input" type="number" value=${m.maxTokens} onInput=${(e) => upd("maxTokens", +e.target.value)} /><span>token</span></div></div>
          <div class="fld"><label for="m-to">Zaman aşımı</label><div class="unit"><input id="m-to" class="input" type="number" value=${m.timeout} onInput=${(e) => upd("timeout", +e.target.value)} /><span>saniye</span></div></div>
          <div class="fld"><label for="m-ctx">Bağlam penceresi (num_ctx)</label><div class="unit"><input id="m-ctx" class="input" type="number" value=${m.numCtx} onInput=${(e) => upd("numCtx", +e.target.value)} /><span>token</span></div></div>
        </div>
        <label class="check"><input type="checkbox" checked=${m.jsonSchema} onChange=${(e) => upd("jsonSchema", e.target.checked)} /> Yanıtı JSON şemasıyla sınırla</label>
        <label class="check"><input type="checkbox" checked=${m.thinking} onChange=${(e) => upd("thinking", e.target.checked)} /> Düşünme modunu aç <span class="muted">(daha yavaş; bazı modellerde boş yanıta yol açabilir)</span></label>
      </details>
      <div style="display:flex;gap:10px;margin-top:18px;flex-wrap:wrap">
        <button class="btn" disabled=${busy} onClick=${async () => { setBusy(true); const r = await api.testModel(); setBusy(false); toast(`Model yanıt verdi (${(r.latencyMs / 1000).toFixed(1).replace(".", ",")} sn).`, "ok"); }}>${busy ? "Deneniyor…" : "Bağlantıyı dene"}</button>
        <button class="btn primary" onClick=${() => toast("Model ayarları kaydedildi.", "ok")}>Kaydet</button>
      </div>
    </div>
  </section>`;
}

const FIELD_TYPES = [
  { code: "text", label: "Metin" }, { code: "textarea", label: "Uzun metin" }, { code: "radio", label: "Tek seçim" },
  { code: "dropdown", label: "Açılır liste" }, { code: "checkbox", label: "Çoklu seçim" }, { code: "yesno", label: "Evet / Hayır" },
];

function ExtraFieldModal({ field }) {
  const [f, setF] = useState(field || { form: "hasta_bilgileri", name: "", label: "", type: "text", note: "", choices: [] });
  const upd = (k, v) => setF({ ...f, [k]: v });
  const needsChoices = ["radio", "dropdown", "checkbox"].includes(f.type);
  const choices = f.choices || [];
  const ok = f.name && f.label && (!needsChoices || choices.some((c) => c.code && c.label));
  return html`<${Modal} wide title=${field ? "Ek alanı düzenle" : "Ek alan ekle"} onClose=${() => closeModal(null)}
    footer=${html`<button class="btn ghost" onClick=${() => closeModal(null)}>Vazgeç</button><button class="btn primary" disabled=${!ok} onClick=${() => closeModal(f)}>Kaydet</button>`}>
    <p>Ek alanlar REDCap sözlüğünde olmayan, yalnızca bu proje dosyasında tutulan alanlardır.</p>
    <div class="form-grid">
      <div class="fld"><label for="ef-form">Form</label><select id="ef-form" class="input" value=${f.form} onChange=${(e) => upd("form", e.target.value)}>${Object.entries(D.FORMS).map(([k, v]) => html`<option value=${k}>${v.label}</option>`)}</select></div>
      <div class="fld"><label for="ef-type">Alan tipi</label><select id="ef-type" class="input" value=${f.type} onChange=${(e) => upd("type", e.target.value)}>${FIELD_TYPES.map((t) => html`<option value=${t.code}>${t.label}</option>`)}</select></div>
      <div class="fld"><label for="ef-name">Alan adı (değişken)</label><input id="ef-name" class="input" style="font-family:var(--mono)" value=${f.name} onInput=${(e) => upd("name", e.target.value.toLowerCase().replace(/[^a-z0-9_]/g, "_"))} /></div>
      <div class="fld"><label for="ef-label">Etiket</label><input id="ef-label" class="input" value=${f.label} onInput=${(e) => upd("label", e.target.value)} /></div>
    </div>
    <div class="fld"><label for="ef-note">Not</label><input id="ef-note" class="input" value=${f.note} onInput=${(e) => upd("note", e.target.value)} /></div>
    ${needsChoices && html`<div class="fld"><span class="lab">Seçenekler</span>
      ${choices.map((c, i) => html`<div style="display:flex;gap:8px">
        <input class="input w-s" aria-label="Kod" placeholder="Kod" value=${c.code} onInput=${(e) => upd("choices", choices.map((x, j) => (j === i ? { ...x, code: e.target.value } : x)))} />
        <input class="input" aria-label="Etiket" placeholder="Etiket" value=${c.label} onInput=${(e) => upd("choices", choices.map((x, j) => (j === i ? { ...x, label: e.target.value } : x)))} />
        <button class="icon-btn" aria-label="Seçeneği sil" onClick=${() => upd("choices", choices.filter((_, j) => j !== i))}>${icon("trash")}</button>
      </div>`)}
      <button class="btn sm" style="justify-self:start" onClick=${() => upd("choices", [...choices, { code: String(choices.length + 1), label: "" }])}>${icon("plus")} Seçenek ekle</button>
    </div>`}
  <//>`;
}

function RuleSettings() {
  const [, force] = useState(0);
  const [extras, setExtras] = useState(D.EXTRA_FIELDS);
  const fieldRules = Object.entries(D.RULES.fields);
  return html`
    <section class="panel">
      <header class="panel-h"><div><h2>Yapay zekâ talimatları</h2><p class="sub">Belge taramasında hangi değerin seçileceğini form veya alan bazında yönlendirin.</p></div><span class="badge b-brand">Gelişmiş</span></header>
      <table class="data"><thead><tr><th>Form</th><th>Talimat</th><th></th></tr></thead><tbody>
        ${Object.entries(D.FORMS).map(([k, v]) => html`<tr><td><strong>${v.label}</strong></td><td class="muted">${ruleSummary(D.RULES.forms[k]) || "Proje varsayılanı"}</td>
          <td style="text-align:right"><button class="btn sm" onClick=${async () => { const p = await editRules(v.label + " formu", D.RULES.forms[k] || {}); if (p) { D.RULES.forms[k] = p; force((n) => n + 1); toast("Talimat kaydedildi.", "ok"); } }}>Düzenle</button></td></tr>`)}
      </tbody></table>
      ${fieldRules.length > 0 && html`<div class="panel-b"><span class="lab" style="font-weight:600">Alanlara özel talimatlar</span>
        <ul class="files">${fieldRules.map(([name, p]) => html`<li>${icon("rules")}<span><strong>${name}</strong> · ${ruleSummary(p)}</span>
          <button class="btn sm ghost" onClick=${async () => { const r = await editRules(name + " alanı", p); if (r) { D.RULES.fields[name] = r; force((n) => n + 1); } }}>Düzenle</button></li>`)}</ul>
        <p class="help" style="margin-top:8px">Alan talimatı eklemek için belge aktarımında “Çıkarılacak bilgiler” adımını kullanın.</p></div>`}
    </section>
    <section class="panel">
      <header class="panel-h"><div><h2>Ek alanlar</h2><p class="sub">REDCap sözlüğünde olmayan, yalnızca bu projede kullanılan alanlar.</p></div>
        <button class="btn" onClick=${async () => { const f = await openModal(ExtraFieldModal, {}); if (f) { setExtras([...extras, f]); toast("Ek alan eklendi.", "ok"); } }}>${icon("plus")} Ek alan ekle</button></header>
      <table class="data"><thead><tr><th>Alan</th><th>Form</th><th>Tip</th><th></th></tr></thead><tbody>
        ${extras.map((f, i) => html`<tr><td><strong>${f.label}</strong><small style="font-family:var(--mono)">${f.name}</small></td><td>${D.FORMS[f.form].label}</td><td>${FIELD_TYPES.find((t) => t.code === f.type)?.label}</td>
          <td style="text-align:right;white-space:nowrap"><button class="btn sm" onClick=${async () => { const r = await openModal(ExtraFieldModal, { field: f }); if (r) setExtras(extras.map((x, j) => (j === i ? r : x))); }}>Düzenle</button>
          <button class="btn sm ghost danger" onClick=${async () => (await confirmBox({ title: "Ek alanı sil", body: `${f.label} silinsin mi?`, ok: "Sil", tone: "danger" })) === "ok" && setExtras(extras.filter((_, j) => j !== i))}>Sil</button></td></tr>`)}
      </tbody></table>
    </section>`;
}

function AppSettings() {
  const s = useStore();
  const [lang, setLang] = useState("tr");
  const [auto, setAuto] = useState(true);
  const [busy, setBusy] = useState(false);
  return html`
    <section class="panel"><header class="panel-h"><div><h2>Dil</h2></div></header>
      <div class="panel-b"><${Seg} label="Dil" value=${lang} onChange=${(v) => { setLang(v); toast(v === "en" ? "The interface will switch to English after restart." : "Arayüz Türkçe.", "ok"); }} options=${[{ code: "tr", label: "Türkçe" }, { code: "en", label: "English" }]} /></div></section>
    <section class="panel"><header class="panel-h"><div><h2>Güncellemeler</h2><p class="sub">Sürüm ${s.session.version} · ${s.session.channel} kanalı</p></div>
        <button class="btn" disabled=${busy} onClick=${async () => { setBusy(true); await api.checkUpdates(); setBusy(false); toast("En güncel sürümü kullanıyorsunuz.", "ok"); }}>${icon("sync")} ${busy ? "Denetleniyor…" : "Güncellemeleri denetle"}</button></header>
      <div class="panel-b"><label class="check"><input type="checkbox" checked=${auto} onChange=${(e) => setAuto(e.target.checked)} /> Açılışta güncellemeleri otomatik denetle</label></div></section>
    <section class="panel"><header class="panel-h"><div><h2>Veriler</h2><p class="sub">Uygulama taşınabilir çalışır; kayıtlar ve ayarlar uygulama klasöründe tutulur.</p></div></header>
      <div class="panel-b"><dl class="kv">
        <dt>Veri klasörü</dt><dd style="font-family:var(--mono);overflow-wrap:anywhere">LLMExtractor/data</dd>
        <dt>Yerel kayıt sayısı</dt><dd>14</dd>
        <dt>Son eşitleme</dt><dd>${s.session.lastSync}</dd>
      </dl>
      <div style="display:flex;gap:10px;margin-top:16px;flex-wrap:wrap">
        <button class="btn" onClick=${() => toast("Klasör açılıyor…")}>${icon("folder")} Veri klasörünü aç</button>
        <button class="btn" onClick=${() => toast("Günlük dosyası açılıyor…")}>${icon("doc")} Günlük dosyasını aç</button>
        <button class="btn ghost" onClick=${() => go("welcome")}>İlk kurulum ekranını göster</button>
      </div></div></section>`;
}

// ================= First run =================
export function WelcomeView() {
  const s = useStore();
  const [step, setStep] = useState(0);
  const [project, setProject] = useState(null);
  const [syncing, setSyncing] = useState(false);
  const download = async () => {
    setSyncing(true);
    await runSync();
    setSyncing(false);
    setStep(2);
  };
  return html`<div class="welcome"><div class="welcome-card">
    <h1>Hoş geldiniz</h1>
    <p class="sub">LLM Extractor, REDCap projenize veri girmenizi ve belgelerden bilgi aktarmanızı kolaylaştırır. Başlamak için iki adım yeter.</p>
    <ol class="wsteps">
      <li class=${"wstep" + (step > 0 ? " done" : "")}>
        <span class="n">${step > 0 ? icon("check") : 1}</span>
        <h2>REDCap projenizi bağlayın</h2>
        <div class="body">${step === 0 ? html`<p class="sub" style="margin-bottom:14px">REDCap yöneticinizin verdiği API anahtarını yapıştırın.</p>
            <${TokenForm} onSaved=${(r) => { setProject(r); setStep(1); }} />`
          : html`<p class="sub">${project ? project.projectName : s.session.project.name} bağlandı.</p>`}</div>
      </li>
      <li class=${"wstep" + (step < 1 ? " off" : step > 1 ? " done" : "")}>
        <span class="n">${step > 1 ? icon("check") : 2}</span>
        <h2>Kayıtları bilgisayarınıza indirin</h2>
        <div class="body"><p class="sub" style="margin-bottom:14px">Erişiminiz olan kayıtlar bu bilgisayara kopyalanır; internet kesilse bile çalışmaya devam edebilirsiniz.</p>
          ${step === 1 && html`<button class="btn primary" disabled=${syncing} onClick=${download}>${icon("download")} ${syncing ? `İndiriliyor… ${s.syncing ? Math.round((s.syncing.done / (s.syncing.total || 1)) * 100) : 0}%` : "Kayıtları indir"}</button>`}</div>
      </li>
    </ol>
    ${step === 2 && html`<div class="notice ok" style="margin-top:16px">${icon("check")}<div class="txt"><strong>Hazırsınız.</strong> Kayıtlarınız indirildi.</div>
      <button class="btn primary" onClick=${() => go("records")}>Kayıtlara git ${icon("arrowRight")}</button></div>`}
    ${step < 2 && html`<p style="margin-top:20px"><button class="link" onClick=${() => go("records")}>Bu adımı atla ve uygulamayı gez</button></p>`}
  </div></div>`;
}
