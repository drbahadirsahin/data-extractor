import { html, useState, useEffect } from "../lib.js";
import { icon } from "../icons.js";
import { api, data as D, desktop } from "../api.js";
import { useStore, toast, go, openModal, closeModal, set, bump } from "../store.js";
import { Seg, Modal, confirmBox, editRules, ruleSummary, errorText, fmtWhen } from "../ui.js";
import { runSync } from "./records.js";

// The AI model and scan instructions belong with document import and move together with it.
const SECTIONS = [
  { code: "redcap", label: "REDCap bağlantısı", icon: "database", ported: true },
  { code: "model", label: "Yapay zekâ modeli", icon: "chip" },
  { code: "rules", label: "Alanlar ve talimatlar", icon: "rules" },
  { code: "app", label: "Uygulama", icon: "app", ported: true },
];

export function SettingsView() {
  const [sec, setSec] = useState("redcap");
  const sections = SECTIONS.filter((s) => s.ported || !desktop);
  return html`<div class="page"><div class="page-in">
    <div class="page-head"><div><h1>Ayarlar</h1><p class="sub">${desktop ? "REDCap bağlantıları ve uygulama bilgileri." : "Bağlantılar, yapay zekâ ve uygulama tercihleri."}</p></div></div>
    <div class="settings">
      <nav class="subnav" aria-label="Ayar bölümleri">
        ${sections.map((s) => html`<button aria-current=${sec === s.code} onClick=${() => setSec(s.code)}>${icon(s.icon)} ${s.label}</button>`)}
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

// Connect a project with its API token: check it first, then keep it.
// The token goes to Python once, for the check; saving uses the one checked there.
export function TokenForm({ onSaved }) {
  const s = useStore();
  const locked = !!s.session?.apiUrlLocked;
  const [url, setUrl] = useState(s.session?.apiUrl || "");
  const [token, setToken] = useState("");
  const [show, setShow] = useState(false);
  const [busy, setBusy] = useState("");
  const [result, setResult] = useState(null);
  const [error, setError] = useState("");
  const reset = () => { setResult(null); setError(""); };
  const check = async () => {
    setBusy("check"); reset();
    try { setResult(await api.checkConnection(token, locked ? null : url.trim())); } catch (e) { setError(errorText(e)); }
    setBusy("");
  };
  const save = async () => {
    setBusy("save"); setError("");
    try {
      const r = await api.saveConnection();
      set({ session: r.session, records: [], recordId: null, form: null });
      bump();
      toast(r.replaced ? `${r.projectName}: API anahtarı yenilendi.` : `${r.projectName} bağlandı.`, "ok");
      if (r.warning) toast(r.warning, "warn");
      setToken(""); setResult(null);
      onSaved && onSaved(r);
    } catch (e) { setError(errorText(e)); }
    setBusy("");
  };
  return html`<div>
    <div class="fld">
      <label for="api-url">REDCap sunucu adresi</label>
      ${locked
        ? html`<div class="with-icon"><input id="api-url" class="input" readonly value=${s.session?.apiUrl || ""} />${icon("lock")}</div>
            <span class="help">Kurumunuz tarafından ayarlandı.</span>`
        : html`<input id="api-url" class="input" type="url" spellcheck="false" placeholder="https://redcap.kurumunuz.org/api/"
              value=${url} onInput=${(e) => { setUrl(e.target.value); reset(); }} />
            <span class="help">REDCap'in API adresi; çoğunlukla sonu <code>/api/</code> ile biter.</span>`}
    </div>
    <div class="fld">
      <label for="api-token">API anahtarı (token)</label>
      <div style="display:flex;gap:8px">
        <input id="api-token" class="input" type=${show ? "text" : "password"} autocomplete="off" spellcheck="false" style="font-family:var(--mono)"
          placeholder="REDCap'ten kopyaladığınız anahtarı yapıştırın" value=${token}
          onInput=${(e) => { setToken(e.target.value.trim()); reset(); }}
          onKeyDown=${(e) => e.key === "Enter" && token && !busy && !result && check()} />
        <button class="btn" type="button" onClick=${() => setShow(!show)} aria-pressed=${show}>${icon("eye")} ${show ? "Gizle" : "Göster"}</button>
      </div>
      <span class="help">REDCap'te projenin “API” sayfasından alınır. Anahtar bu bilgisayarda şifreli saklanır.</span>
      ${error && html`<span class="err" role="alert">${error}</span>`}
    </div>
    ${result && html`<div class="result-card">
      <strong>${icon("check")} Bağlantı başarılı</strong>
      <dl><dt>Proje</dt><dd>${result.projectName} (${result.projectId})</dd>
        <dt>Kullanıcı</dt><dd>${result.user || "bilinmiyor"}</dd>
        <dt>Grup</dt><dd>${result.dagName || "Grup yok"}</dd></dl>
    </div>`}
    ${result && result.known && html`<div class="notice info">${icon("info")}<div class="txt">Bu proje zaten bağlı. Kaydederseniz API anahtarı bu yenisiyle değiştirilir.</div></div>`}
    ${result && result.apiExport === false && html`<div class="notice warn">${icon("alert")}<div class="txt"><strong>Veri indirme yetkisi yok.</strong>
      <span> Bu anahtarın REDCap'te “API Export” yetkisi olmadığı için kayıtlar bilgisayara indirilemez. Proje yöneticinizden bu yetkiyi isteyin.</span></div></div>`}
    ${result && result.apiImport === false && html`<div class="notice warn">${icon("alert")}<div class="txt"><strong>Veri gönderme yetkisi yok.</strong>
      <span> Kayıtları görebilirsiniz ama değişiklikleriniz REDCap'e gönderilemez (“API Import” yetkisi gerekir).</span></div></div>`}
    <div style="display:flex;gap:10px;flex-wrap:wrap">
      ${result
        ? html`<button class="btn primary" disabled=${!!busy} onClick=${save}>${icon("check")} ${busy === "save" ? "Form tanımları indiriliyor…" : "Projeyi kaydet"}</button>`
        : html`<button class="btn primary" disabled=${!token || (!locked && !url.trim()) || !!busy} onClick=${check}>${busy === "check" ? "Kontrol ediliyor…" : "Bağlantıyı kontrol et"}</button>`}
    </div>
  </div>`;
}

function RedcapSettings() {
  const s = useStore();
  const ses = s.session;
  const [adding, setAdding] = useState(!ses.projects.length);
  const [refreshing, setRefreshing] = useState(false);
  const activate = async (p) => {
    try {
      set({ session: await api.setProject(p.id), records: [], recordId: null, form: null });
      bump();
      toast(p.name + " etkin proje yapıldı.", "ok");
    } catch (err) { toast(errorText(err), "danger"); }
  };
  const remove = async (p) => {
    const pending = p.pending ? ` Bu projede henüz gönderilmemiş ${p.pending} değişiklik var; proje yeniden bağlanana kadar gönderilemez.` : "";
    const answer = await confirmBox({
      title: "Projeyi kaldır",
      body: `${p.name} bağlantısı ve bu bilgisayardaki API anahtarı silinecek. REDCap'teki veriler etkilenmez. Kayıtların bu bilgisayardaki kopyaları silinmez; projeyi yeniden bağladığınızda kaldığınız yerden devam edersiniz.${pending}`,
      ok: "Kaldır", tone: "danger",
    });
    if (answer !== "ok") return;
    try {
      const session = await api.removeProject(p.id);
      set({ session, records: [], recordId: null, form: null });
      bump();
      toast(`${p.name} kaldırıldı.`, "ok");
      if (!session.projects.length) setAdding(true);
    } catch (err) { toast(errorText(err), "danger"); }
  };
  const refresh = async () => {
    setRefreshing(true);
    try {
      const r = await api.refreshMetadata();
      set({ form: null });
      bump();
      toast(`Form tanımları yenilendi: ${r.forms} form, ${r.fields} alan.`, "ok");
    } catch (err) { toast(errorText(err), "danger"); }
    setRefreshing(false);
  };
  return html`
    <section class="panel">
      <header class="panel-h"><div><h2>Bağlı projeler</h2><p class="sub">Her proje kendi API anahtarıyla bağlanır.</p></div>
        <button class="btn" aria-expanded=${adding} onClick=${() => setAdding(!adding)}>${icon("plus")} Proje bağla</button></header>
      ${!ses.projects.length && html`<div class="panel-b"><p class="muted">Henüz bağlı proje yok.</p></div>`}
      ${ses.projects.map((p) => html`<div class="proj-row" key=${p.id}>
        <span class="file-icon" style="background:var(--brand-tint);color:var(--brand)">${icon("database")}</span>
        <div><strong>${p.name}</strong><small>Proje ${p.id}${p.user ? " · " + p.user : ""}${p.dagName ? " · " + p.dagName : ""}</small>
          ${p.pending > 0 && html`<small style="color:var(--warn)">${p.pending} değişiklik gönderilmedi</small>`}</div>
        ${ses.project && p.id === ses.project.id ? html`<span class="badge b-ok">${icon("check")} Etkin proje</span>`
          : html`<button class="btn sm" onClick=${() => activate(p)}>Etkin yap</button>`}
        <button class="btn sm ghost danger" onClick=${() => remove(p)}>Kaldır</button>
      </div>`)}
    </section>
    ${adding && html`<section class="panel"><header class="panel-h"><div><h2>Yeni proje bağla</h2></div></header>
      <div class="panel-b"><${TokenForm} onSaved=${() => setAdding(false)} /></div></section>`}
    ${ses.connected && html`<section class="panel">
      <header class="panel-h"><div><h2>Form tanımları</h2><p class="sub">REDCap'te ${ses.project.name} formlarına alan eklendiyse ya da formlar değiştiyse buradan yeniden indirin. Bu bilgisayardaki kayıtlar ve ayarlarınız korunur.</p></div>
        <button class="btn" disabled=${refreshing} onClick=${refresh}>${icon("sync")} ${refreshing ? "İndiriliyor…" : "Form tanımlarını yenile"}</button></header>
    </section>`}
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
  const [info, setInfo] = useState(null);
  const [busy, setBusy] = useState(false);
  const [update, setUpdate] = useState(null);
  useEffect(() => { api.appInfo().then(setInfo, (err) => toast(errorText(err), "danger")); }, []);
  const check = async () => {
    setBusy(true);
    try {
      const r = await api.checkUpdates();
      setUpdate(r);
      if (!r.newer) toast("En güncel sürümü kullanıyorsunuz.", "ok");
    } catch (err) { toast(errorText(err), "danger"); }
    setBusy(false);
  };
  const install = async () => {
    const answer = await confirmBox({
      title: "Güncellemeyi kur",
      body: `Sürüm ${update.version} indirilip kurulacak ve uygulama yeniden başlayacak. Gönderilmemiş değişiklikleriniz bu bilgisayarda kalır.`,
      ok: "İndir ve yeniden başlat",
    });
    if (answer === "ok") api.installUpdate().catch((err) => toast(errorText(err), "danger"));
  };
  const open = (fn) => fn().catch((err) => toast(errorText(err), "danger"));
  if (!info) return html`<section class="panel"><div class="panel-b muted">Yükleniyor…</div></section>`;
  return html`
    <section class="panel"><header class="panel-h"><div><h2>Güncellemeler</h2><p class="sub">Sürüm ${info.version}</p></div>
        ${info.updates && html`<button class="btn" disabled=${busy} onClick=${check}>${icon("sync")} ${busy ? "Denetleniyor…" : "Güncellemeleri denetle"}</button>`}</header>
      <div class="panel-b">
        ${!info.updates && html`<p class="muted">${info.installed ? "Bu kurulumda otomatik güncelleme kapalı." : "Geliştirme kopyası: güncellemeler yalnızca kurulu uygulamada denetlenir."}</p>`}
        ${info.updates && !update?.newer && html`<p class="muted">Uygulama her açılışta yeni sürümü kendisi denetler.</p>`}
        ${update?.newer && html`<div class="notice info" style="margin:0">${icon("download")}<div class="txt"><strong>Yeni sürüm hazır: ${update.version}</strong>${update.notes && html`<span> ${update.notes}</span>`}</div>
          <button class="btn primary" onClick=${install}>İndir ve yeniden başlat</button></div>`}
      </div></section>
    <section class="panel"><header class="panel-h"><div><h2>Veriler</h2><p class="sub">Kayıtların bu bilgisayardaki kopyaları, ayarlar ve günlük dosyası uygulama klasöründe tutulur.</p></div></header>
      <div class="panel-b"><dl class="kv">
        <dt>Veri klasörü</dt><dd style="font-family:var(--mono);overflow-wrap:anywhere">${info.dataDir}</dd>
        <dt>Günlük dosyası</dt><dd style="font-family:var(--mono);overflow-wrap:anywhere">${info.logFile}</dd>
        <dt>Son eşitleme</dt><dd>${fmtWhen(s.session.lastSync)}</dd>
      </dl>
      <div style="display:flex;gap:10px;margin-top:16px;flex-wrap:wrap">
        <button class="btn" onClick=${() => open(api.openDataFolder)}>${icon("folder")} Veri klasörünü aç</button>
        <button class="btn" onClick=${() => open(api.openLogFile)}>${icon("doc")} Günlük dosyasını aç</button>
        ${!desktop && html`<button class="btn ghost" onClick=${() => go("welcome")}>İlk kurulum ekranını göster</button>`}
      </div></div></section>`;
}

// ================= First run =================
// Shown until a project is connected; after connecting it offers the first download.
export function WelcomeView() {
  const s = useStore();
  const [step, setStep] = useState(s.session.connected ? 1 : 0);
  const [project, setProject] = useState(null);
  const [syncing, setSyncing] = useState(false);
  const download = async () => {
    setSyncing(true);
    const report = await runSync();
    setSyncing(false);
    if (report) setStep(2);
  };
  const pct = s.syncing && s.syncing.total ? Math.round((s.syncing.done / s.syncing.total) * 100) : null;
  return html`<div class="welcome"><div class="welcome-card">
    <h1>Hoş geldiniz</h1>
    <p class="sub">LLM Extractor, REDCap projenize veri girmenizi ve belgelerden bilgi aktarmanızı kolaylaştırır. Başlamak için iki adım yeter.</p>
    <ol class="wsteps">
      <li class=${"wstep" + (step > 0 ? " done" : "")}>
        <span class="n">${step > 0 ? icon("check") : 1}</span>
        <h2>REDCap projenizi bağlayın</h2>
        <div class="body">${step === 0 ? html`<p class="sub" style="margin-bottom:14px">REDCap'te projenin “API” sayfasındaki anahtarı yapıştırın. Anahtarınız yoksa REDCap yöneticinizden API yetkisi isteyin.</p>
            <${TokenForm} onSaved=${(r) => { setProject(r); setStep(1); }} />`
          : html`<p class="sub">${project ? project.projectName : s.session.project?.name} bağlandı.</p>`}</div>
      </li>
      <li class=${"wstep" + (step < 1 ? " off" : step > 1 ? " done" : "")}>
        <span class="n">${step > 1 ? icon("check") : 2}</span>
        <h2>Kayıtları bilgisayarınıza indirin</h2>
        <div class="body"><p class="sub" style="margin-bottom:14px">Erişiminiz olan kayıtlar bu bilgisayara kopyalanır; internet kesilse bile çalışmaya devam edebilirsiniz.</p>
          ${step === 1 && html`<button class="btn primary" disabled=${syncing} onClick=${download}>${icon("download")} ${syncing ? `İndiriliyor…${pct === null ? "" : ` %${pct}`}` : "Kayıtları indir"}</button>`}</div>
      </li>
    </ol>
    ${step === 2 && html`<div class="notice ok" style="margin-top:16px">${icon("check")}<div class="txt"><strong>Hazırsınız.</strong> Kayıtlarınız indirildi.</div>
      <button class="btn primary" onClick=${() => go("records")}>Kayıtlara git ${icon("arrowRight")}</button></div>`}
    ${step === 1 && !syncing && html`<p style="margin-top:20px"><button class="link" onClick=${() => go("records")}>Şimdi değil, kayıtlara git</button></p>`}
  </div></div>`;
}
