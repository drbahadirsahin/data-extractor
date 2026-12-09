import { html, useState, useEffect } from "../lib.js";
import { icon } from "../icons.js";
import { api, desktop } from "../api.js";
import { useStore, toast, go, openModal, closeModal, set, bump } from "../store.js";
import { Seg, Modal, Combo, confirmBox, editRules, ruleSummary, errorText, fmtWhen } from "../ui.js";
import { runSync } from "./records.js";

const SECTIONS = [
  { code: "redcap", label: "REDCap bağlantısı", icon: "database", ported: true },
  { code: "model", label: "Yapay zekâ", icon: "chip", ported: true },
  { code: "rules", label: "Alanlar ve talimatlar", icon: "rules", ported: true },
  { code: "app", label: "Uygulama", icon: "app", ported: true },
];

export function SettingsView() {
  const [sec, setSec] = useState("redcap");
  const sections = SECTIONS.filter((s) => s.ported || !desktop);
  return html`<div class="page"><div class="page-in">
    <div class="page-head"><div><h1>Ayarlar</h1><p class="sub">REDCap bağlantıları, yapay zekâ sunucusu, talimatlar ve uygulama bilgileri.</p></div></div>
    <div class="settings">
      <nav class="subnav" aria-label="Ayar bölümleri">
        ${sections.map((s) => html`<button aria-current=${sec === s.code} onClick=${() => setSec(s.code)}>${icon(s.icon)} ${s.label}</button>`)}
      </nav>
      <div class="stack">
        ${sec === "redcap" && html`<${RedcapSettings} />`}
        ${sec === "model" && html`<${AiSettings} />`}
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

// The AI service is set in the REDCap module (system-wide or for the project) and reaches
// every computer with the user context. App administrators may try another one here, on
// this computer only.
const SOURCE_TEXT = {
  override: "Bu bilgisayardaki yönetici deneme ayarı",
  app: "Uygulamanın yerleşik ayarı",
  none: "Ayarlanmamış",
};
const sourceText = (st) => (st.source === "module"
  ? (st.scope === "project" ? "REDCap modülü · bu projeye özel" : "REDCap modülü · tüm projeler")
  : SOURCE_TEXT[st.source]);
const seconds = (ms) => (ms / 1000).toFixed(1).replace(".", ",");

function testResultText(r) {
  const text = `Sunucu ${seconds(r.latencyMs)} saniyede yanıt verdi`;
  return r.answered ? `${text}.` : `${text}, ancak yanıt beklenen biçimde değildi. Model yapılandırılmış çıktıyı desteklemiyor olabilir.`;
}

function AiSettings() {
  const [st, setSt] = useState(null);
  const [busy, setBusy] = useState("");
  const [result, setResult] = useState(null);
  const load = () => api.aiStatus().then(setSt, (err) => toast(errorText(err), "danger"));
  useEffect(() => { load(); }, []);
  const refresh = async () => {
    setBusy("refresh");
    try {
      const changed = await api.refreshContext();
      await load();
      if (changed) api.session().then((fresh) => set({ session: fresh }), () => {});
      toast(changed ? "Ayarlar REDCap'ten yeniden alındı." : "REDCap'e ulaşılamadı; kayıtlı ayar kullanılıyor.", changed ? "ok" : "warn");
    } catch (err) { toast(errorText(err), "danger"); }
    setBusy("");
  };
  const test = async () => {
    setBusy("test"); setResult(null);
    try { setResult({ ok: true, text: testResultText(await api.testModel()) }); }
    catch (err) { setResult({ ok: false, text: errorText(err) }); }
    setBusy("");
  };
  if (!st) return html`<section class="panel"><div class="panel-b muted">Yükleniyor…</div></section>`;
  return html`
    <section class="panel">
      <header class="panel-h"><div><h2>Yapay zekâ sunucusu</h2><p class="sub">Belgelerden form doldururken belge metni bu sunucuya gönderilir. Sunucu ve model REDCap'teki TC Identity Guard modülünün ayarlarından yönetilir; değişiklik bir sonraki bağlantıda bu bilgisayara gelir.</p></div>
        <button class="btn" disabled=${!!busy} onClick=${refresh}>${icon("sync")} ${busy === "refresh" ? "Alınıyor…" : "REDCap'ten yenile"}</button></header>
      <div class="panel-b">
        ${!st.ready && html`<div class="notice warn" style="margin:0">${icon("alert")}<div class="txt"><strong>Yapay zekâ kullanılamıyor</strong><span> ${st.message}</span></div></div>`}
        ${st.ready && html`<dl class="kv">
          <dt>Ayarın kaynağı</dt><dd>${sourceText(st)}</dd>
          <dt>Sunucu türü</dt><dd>${st.protocol}</dd>
          <dt>Sunucu</dt><dd style="font-family:var(--mono);overflow-wrap:anywhere">${st.server}</dd>
          <dt>Model</dt><dd style="font-family:var(--mono);overflow-wrap:anywhere">${st.model}</dd>
        </dl>`}
        ${st.source === "app" && html`<p class="help" style="margin-top:12px">REDCap modülü bu proje için henüz yapay zekâ ayarı göndermiyor; uygulamanın yerleşik test ayarı kullanılıyor. Modül güncellendiğinde onun ayarı geçerli olur.</p>`}
        ${st.source === "override" && html`<p class="help" style="margin-top:12px">REDCap modülündeki ayar bu bilgisayarda devre dışı. Aşağıdan “Modülün ayarına dön” ile geri alabilirsiniz.</p>`}
        ${st.ready && html`<div style="display:flex;gap:12px;margin-top:16px;align-items:center;flex-wrap:wrap">
          <button class="btn" disabled=${!!busy} onClick=${test}>${busy === "test" ? "Deneniyor…" : "Bağlantıyı dene"}</button>
          ${result && html`<span role="status" class=${result.ok ? "" : "danger-text"} style=${result.ok ? "color:var(--ok)" : "color:var(--danger)"}>${result.text}</span>`}
        </div>
        <p class="help" style="margin-top:8px">Deneme, hasta verisi içermeyen kısa bir istek gönderir.</p>`}
      </div>
    </section>
    ${st.isAdmin && html`<${AiOverride} status=${st} onChange=${(next) => { setSt(next); setResult(null); }} />`}`;
}

const THINKING = [
  { code: "", label: "Sunucu karar versin" },
  { code: "off", label: "Kapalı" },
  { code: "on", label: "Açık" },
];

function overrideDraft(o) {
  return {
    protocol: o.protocol || "openai_compatible", base_url: o.baseUrl || "", model: o.model || "",
    max_tokens: o.maxTokens ?? "", timeout_seconds: o.timeoutSeconds ?? "", context_window: o.contextWindow ?? "",
    temperature: o.temperature ?? "", thinking: o.thinking || "", structured_output: o.structuredOutput !== false,
    request_options: o.requestOptions || "", key: "", clear_key: false,
  };
}

// An app administrator's own AI service on this computer, to try a model or a server
// before it is set for everyone in the module.
function AiOverride({ status, onChange }) {
  const o = status.override;
  const [d, setD] = useState(() => overrideDraft(o));
  const [busy, setBusy] = useState("");
  const [result, setResult] = useState(null);
  const upd = (k, v) => { setD((cur) => ({ ...cur, [k]: v })); setResult(null); };
  const ollama = d.protocol === "ollama";
  const run = async (what, fn) => {
    setBusy(what);
    try { await fn(); } catch (err) { setResult({ ok: false, text: errorText(err) }); }
    setBusy("");
  };
  const test = () => run("test", async () => { setResult(null); setResult({ ok: true, text: testResultText(await api.testModel(d)) }); });
  const save = () => run("save", async () => {
    const next = await api.aiSaveOverride({ ...d, enabled: true });
    setD(overrideDraft(next.override));
    onChange(next);
    toast("Bu bilgisayarda yönetici deneme ayarı kullanılıyor.", "ok");
  });
  const useModule = () => run("off", async () => {
    onChange(await api.aiUseOverride(false));
    toast("Bu bilgisayar yeniden REDCap modülünün ayarını kullanıyor.", "ok");
  });
  const num = (k, label, unit, help) => html`<div class="fld"><label for=${"ov-" + k}>${label}</label>
    <div class="unit"><input id=${"ov-" + k} class="input" inputmode="numeric" value=${d[k]} onInput=${(e) => upd(k, e.target.value.replace(/[^0-9]/g, ""))} placeholder=${help} /><span>${unit}</span></div></div>`;
  return html`<section class="panel">
    <header class="panel-h"><div><h2>Bu bilgisayarda başka bir sunucu dene</h2><p class="sub">Yalnızca uygulama yöneticileri görür. Bir modeli herkes için REDCap'te ayarlamadan önce burada deneyin; ayar yalnızca bu bilgisayarda geçerlidir.</p></div>
      <span class=${"badge " + (o.enabled ? "b-warn" : "b-brand")}>${o.enabled ? "Kullanılıyor" : "Yönetici"}</span></header>
    <div class="panel-b">
      <div class="notice warn" style="margin:0 0 16px">${icon("alert")}<div class="txt"><span>Belgelerdeki hasta bilgileri bu sunucuya gönderilir. Yalnızca kurumunuzun denetimindeki sunucuları kullanın.</span></div></div>
      <div class="fld"><span class="lab">Sunucu türü</span><${Seg} label="Sunucu türü" value=${d.protocol} onChange=${(v) => upd("protocol", v)}
        options=${[{ code: "openai_compatible", label: "OpenAI uyumlu (vLLM, llama.cpp, ağ geçidi)" }, { code: "ollama", label: "Ollama" }]} /></div>
      <div class="form-grid">
        <div class="fld"><label for="ov-url">Sunucu adresi</label><input id="ov-url" class="input" style="font-family:var(--mono)" value=${d.base_url} onInput=${(e) => upd("base_url", e.target.value)} placeholder=${ollama ? "http://10.0.0.5:11434" : "http://10.0.0.5:8000/v1"} /></div>
        <div class="fld"><label for="ov-model">Model adı</label><input id="ov-model" class="input" style="font-family:var(--mono)" value=${d.model} onInput=${(e) => upd("model", e.target.value)} placeholder=${ollama ? "gemma3:27b" : "qwen3-32b"} /></div>
      </div>
      <div class="fld"><label for="ov-key">Erişim anahtarı <span class="muted">(sunucu istiyorsa)</span></label>
        <input id="ov-key" class="input w-m" type="password" autocomplete="off" value=${d.key} disabled=${d.clear_key} onInput=${(e) => upd("key", e.target.value)} placeholder=${o.hasKey ? "Kayıtlı anahtar korunur" : ""} />
        ${o.hasKey && html`<label class="check"><input type="checkbox" checked=${d.clear_key} onChange=${(e) => { upd("clear_key", e.target.checked); if (e.target.checked) upd("key", ""); }} /> Kayıtlı anahtarı sil</label>`}</div>
      <details class="adv"><summary>Ayrıntılı ayarlar</summary>
        <div class="form-grid">
          ${num("max_tokens", "En uzun yanıt", "token", "8192")}
          ${num("timeout_seconds", "Bekleme süresi", "saniye", "600")}
          ${ollama && num("context_window", "Bağlam penceresi (num_ctx)", "token", "modelin varsayılanı")}
          <div class="fld"><label for="ov-temp">Sıcaklık</label><input id="ov-temp" class="input w-s" inputmode="decimal" value=${d.temperature} onInput=${(e) => upd("temperature", e.target.value.replace(",", "."))} placeholder="0" /><span class="help">0 en tutarlı sonucu verir.</span></div>
          <div class="fld"><label for="ov-think">Düşünme</label><select id="ov-think" class="input" value=${d.thinking} onChange=${(e) => upd("thinking", e.target.value)}>${THINKING.map((t) => html`<option value=${t.code}>${t.label}</option>`)}</select></div>
        </div>
        ${!ollama && html`<label class="check"><input type="checkbox" checked=${d.structured_output} onChange=${(e) => upd("structured_output", e.target.checked)} /> Yanıtı JSON şemasıyla sınırla <span class="muted">(sunucu desteklemiyorsa kapatın)</span></label>`}
        <div class="fld"><label for="ov-opts">İsteğe eklenecek alanlar (JSON)</label>
          <textarea id="ov-opts" class="input" rows="3" style="font-family:var(--mono)" value=${d.request_options} onInput=${(e) => upd("request_options", e.target.value)} placeholder='{"chat_template_kwargs": {"enable_thinking": false}}'></textarea>
          <span class="help">Gelişmiş: sunucuya özel seçenekler. Boş bırakılabilir.</span></div>
      </details>
      ${result && html`<p role="status" style=${"margin-top:14px;color:var(--" + (result.ok ? "ok" : "danger") + ")"}>${result.text}</p>`}
      <div style="display:flex;gap:10px;margin-top:16px;flex-wrap:wrap">
        <button class="btn" disabled=${!!busy} onClick=${test}>${busy === "test" ? "Deneniyor…" : "Bu ayarı dene"}</button>
        <button class="btn primary" disabled=${!!busy} onClick=${save}>${busy === "save" ? "Kaydediliyor…" : o.enabled ? "Kaydet" : "Kaydet ve kullan"}</button>
        ${o.enabled && html`<button class="btn ghost" disabled=${!!busy} onClick=${useModule}>Modülün ayarına dön</button>`}
      </div>
    </div>
  </section>`;
}

// Extra fields: fields the AI looks for in documents that are not in the REDCap dictionary.
// They stay in the project file on this computer and never go to REDCap.
const FIELD_TYPES = [
  { code: "text", label: "Metin" }, { code: "radio", label: "Tek seçim" }, { code: "dropdown", label: "Açılır liste" },
  { code: "checkbox", label: "Çoklu seçim" }, { code: "yesno", label: "Evet / Hayır" },
];
const CHOICE_TYPES = ["radio", "dropdown", "checkbox", "yesno"];

function ExtraFieldModal({ field, forms }) {
  const [f, setF] = useState(() => field ? { ...field, choices: [...(field.choices || [])] } : { form: forms[0]?.name || "", name: "", label: "", type: "text", note: "", choices: [] });
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const upd = (k, v) => { setF((cur) => ({ ...cur, [k]: v })); setError(""); };
  const needsChoices = CHOICE_TYPES.includes(f.type);
  const choices = f.choices || [];
  const save = async () => {
    setBusy(true);
    try { closeModal(await api.saveExtraField(field ? field.name : null, { ...f, choices: needsChoices ? choices : [] })); }
    catch (err) { setError(errorText(err)); setBusy(false); }
  };
  const ok = f.name && f.label && f.form;
  return html`<${Modal} wide title=${field ? "Ek alanı düzenle" : "Ek alan ekle"} onClose=${() => closeModal(null)}
    footer=${html`<button class="btn ghost" onClick=${() => closeModal(null)}>Vazgeç</button><button class="btn primary" disabled=${!ok || busy} onClick=${save}>${busy ? "Kaydediliyor…" : "Kaydet"}</button>`}>
    <p>Ek alanlar REDCap sözlüğünde olmayan, yapay zekânın belgelerde aramasını istediğiniz alanlardır. Yalnızca bu bilgisayardaki proje dosyasında tutulur, REDCap'e gönderilmez.</p>
    <div class="form-grid">
      <div class="fld"><label for="ef-form">Form</label><select id="ef-form" class="input" value=${f.form} onChange=${(e) => upd("form", e.target.value)}>${forms.map((x) => html`<option value=${x.name}>${x.label}</option>`)}</select></div>
      <div class="fld"><label for="ef-type">Alan tipi</label><select id="ef-type" class="input" value=${f.type} onChange=${(e) => upd("type", e.target.value)}>${FIELD_TYPES.map((t) => html`<option value=${t.code}>${t.label}</option>`)}</select></div>
      <div class="fld"><label for="ef-name">Alan adı (değişken)</label><input id="ef-name" class="input" style="font-family:var(--mono)" value=${f.name} onInput=${(e) => upd("name", e.target.value.toLowerCase().replace(/[^a-z0-9_]/g, "_"))} /></div>
      <div class="fld"><label for="ef-label">Etiket</label><input id="ef-label" class="input" value=${f.label} onInput=${(e) => upd("label", e.target.value)} /></div>
    </div>
    <div class="fld"><label for="ef-note">Not <span class="muted">(yapay zekâya ipucu)</span></label><textarea id="ef-note" class="input" rows="2" value=${f.note} onInput=${(e) => upd("note", e.target.value)}></textarea></div>
    ${needsChoices && html`<div class="fld"><span class="lab">Seçenekler</span>
      ${f.type === "yesno" && !choices.length && html`<span class="help">Boş bırakırsanız 1 = Evet, 0 = Hayır kullanılır.</span>`}
      ${choices.map((c, i) => html`<div style="display:flex;gap:8px">
        <input class="input w-s" aria-label="Kod" placeholder="Kod" value=${c.code} onInput=${(e) => upd("choices", choices.map((x, j) => (j === i ? { ...x, code: e.target.value } : x)))} />
        <input class="input" aria-label="Etiket" placeholder="Etiket" value=${c.label} onInput=${(e) => upd("choices", choices.map((x, j) => (j === i ? { ...x, label: e.target.value } : x)))} />
        <button class="icon-btn" aria-label="Seçeneği sil" onClick=${() => upd("choices", choices.filter((_, j) => j !== i))}>${icon("trash")}</button>
      </div>`)}
      <button class="btn sm" style="justify-self:start" onClick=${() => upd("choices", [...choices, { code: String(choices.length + 1), label: "" }])}>${icon("plus")} Seçenek ekle</button>
    </div>`}
    ${error && html`<p role="alert" style="color:var(--danger);margin-top:12px">${error}</p>`}
  <//>`;
}

function FieldRulePicker({ fields }) {
  const [code, setCode] = useState("");
  return html`<${Modal} title="Alan talimatı ekle" onClose=${() => closeModal(null)}
    footer=${html`<button class="btn ghost" onClick=${() => closeModal(null)}>Vazgeç</button><button class="btn primary" disabled=${!code} onClick=${() => closeModal(fields.find((x) => x.code === code))}>Devam</button>`}>
    <div class="fld"><label for="frp">Hangi alan için?</label><${Combo} id="frp" value=${code} options=${fields} onChange=${setCode} placeholder="Alan adı ya da etiketiyle arayın" /></div>
  <//>`;
}

// Rules REDCap administrators set in the module: shown here, changed only in REDCap.
function CentralRules({ central }) {
  const c = central || { instructions: [], forms: [], fields: [] };
  const none = !c.instructions.length && !c.forms.length && !c.fields.length;
  const prompt = (rule) => rule?.prompt_append && html`<p class="central-text">${rule.prompt_append}</p>`;
  const choices = (rule) => ruleSummary({ ...(rule || {}), prompt_append: undefined });
  return html`<section class="panel">
    <header class="panel-h"><div><h2>Merkezi kurallar</h2><p class="sub">REDCap yöneticileri TC Identity Guard modülünde belirler. Her taramada uygulanır ve buradan değiştirilemez; aşağıdaki kendi talimatlarınız bunlara eklenir.</p></div>
      <span class="badge b-info">${icon("lock")} REDCap</span></header>
    ${none ? html`<div class="panel-b muted">Bu proje için merkezi kural tanımlanmamış.</div>` : html`<div class="panel-b central">
      ${c.instructions.length > 0 && html`<div><span class="lab">Genel talimatlar</span>${c.instructions.map((t) => html`<p class="central-text">${t}</p>`)}</div>`}
      ${c.forms.length > 0 && html`<div><span class="lab">Formlar</span><ul class="central-list">${c.forms.map((f) => html`<li>
        <strong>${f.label}</strong>${choices(f.rule) && html` <span class="muted">· ${choices(f.rule)}</span>`}${prompt(f.rule)}</li>`)}</ul></div>`}
      ${c.fields.length > 0 && html`<div><span class="lab">Alanlar</span><ul class="central-list">${c.fields.map((f) => html`<li>
        <strong>${f.label}</strong>${f.exclude && html` <span class="badge b-warn">Yapay zekâya gönderilmez</span>`}${choices(f.rule) && html` <span class="muted">· ${choices(f.rule)}</span>`}${prompt(f.rule)}</li>`)}</ul></div>`}
    </div>`}
  </section>`;
}

function RuleSettings() {
  const ses = useStore().session;
  const [st, setSt] = useState(null);
  const [failed, setFailed] = useState("");
  useEffect(() => {
    if (!ses.connected) return;
    api.rulesState().then(setSt, (err) => setFailed(errorText(err)));
  }, [ses.project?.id]);
  if (!ses.connected) return html`<section class="panel"><div class="panel-b muted">Önce bir REDCap projesi bağlayın.</div></section>`;
  if (failed) return html`<section class="panel"><div class="panel-b"><div class="notice danger" style="margin:0">${icon("alert")}<div class="txt"><span>${failed}</span></div></div></div></section>`;
  if (!st) return html`<section class="panel"><div class="panel-b muted">Yükleniyor…</div></section>`;
  const apply = async (fn, msg) => {
    try { setSt(await fn()); if (msg) toast(msg, "ok"); } catch (err) { toast(errorText(err), "danger"); }
  };
  const editForm = async (f) => {
    const p = await editRules(f.label + " formu", f.rule || {});
    if (p) apply(() => api.saveFormRule(f.name, p), "Talimat kaydedildi.");
  };
  const editField = async (name, label, rule) => {
    const p = await editRules(label + " alanı", rule || {});
    if (p) apply(() => api.saveFieldRule(name, p), "Talimat kaydedildi.");
  };
  const pickField = async () => {
    const options = [...st.fields, ...st.extras.map((x) => ({ code: x.name, label: `${x.label} · ek alan`, hint: x.name }))];
    const f = await openModal(FieldRulePicker, { fields: options });
    if (f) editField(f.code, f.label, st.fieldRules.find((r) => r.name === f.code)?.rule);
  };
  const formLabel = Object.fromEntries(st.forms.map((f) => [f.name, f.label]));
  const removeExtra = async (x) => {
    const answer = await confirmBox({ title: "Ek alanı sil", body: `“${x.label}” ek alanı ve varsa talimatı bu projeden silinsin mi?`, ok: "Sil", tone: "danger" });
    if (answer === "ok") apply(() => api.removeExtraField(x.name), "Ek alan silindi.");
  };
  return html`
    <${CentralRules} central=${st.central} />
    <section class="panel">
      <header class="panel-h"><div><h2>Yapay zekâ talimatları</h2><p class="sub">Belgelerden doldururken hangi değerin seçileceğini form ya da alan bazında yönlendirin. Talimatlar bu bilgisayardaki proje dosyasında tutulur.</p></div></header>
      <table class="data"><thead><tr><th>Form</th><th>Talimat</th><th></th></tr></thead><tbody>
        ${st.forms.map((f) => html`<tr><td><strong>${f.label}</strong></td><td class="muted">${ruleSummary(f.rule) || "Proje varsayılanı"}</td>
          <td style="text-align:right;white-space:nowrap"><button class="btn sm" onClick=${() => editForm(f)}>Düzenle</button>
            ${f.rule && html` <button class="btn sm ghost" onClick=${() => apply(() => api.saveFormRule(f.name, null), "Talimat kaldırıldı.")}>Kaldır</button>`}</td></tr>`)}
      </tbody></table>
      <div class="panel-b"><div style="display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap">
          <span class="lab" style="font-weight:600">Alanlara özel talimatlar</span>
          <button class="btn sm" onClick=${pickField}>${icon("plus")} Alan talimatı ekle</button></div>
        ${st.fieldRules.length === 0 && html`<p class="help" style="margin-top:8px">Henüz alana özel talimat yok.</p>`}
        ${st.fieldRules.length > 0 && html`<ul class="files">${st.fieldRules.map((r) => html`<li>${icon("rules")}<span><strong>${r.label}</strong> · ${ruleSummary(r.rule)}</span>
          <button class="btn sm ghost" onClick=${() => editField(r.name, r.label, r.rule)}>Düzenle</button>
          <button class="btn sm ghost" onClick=${() => apply(() => api.saveFieldRule(r.name, null), "Talimat kaldırıldı.")}>Kaldır</button></li>`)}</ul>`}
      </div>
    </section>
    <section class="panel">
      <header class="panel-h"><div><h2>Ek alanlar</h2><p class="sub">REDCap sözlüğünde olmayan, yapay zekânın belgelerde aramasını istediğiniz alanlar. REDCap'e gönderilmez.</p></div>
        <button class="btn" onClick=${async () => { const next = await openModal(ExtraFieldModal, { forms: st.forms }); if (next) { setSt(next); toast("Ek alan eklendi.", "ok"); } }}>${icon("plus")} Ek alan ekle</button></header>
      ${st.extras.length === 0 && html`<div class="panel-b muted">Bu projede ek alan yok.</div>`}
      ${st.extras.length > 0 && html`<table class="data"><thead><tr><th>Alan</th><th>Form</th><th>Tip</th><th></th></tr></thead><tbody>
        ${st.extras.map((x) => html`<tr><td><strong>${x.label}</strong><small style="font-family:var(--mono)">${x.name}</small></td><td>${formLabel[x.form] || x.form}</td><td>${FIELD_TYPES.find((t) => t.code === x.type)?.label || x.type}</td>
          <td style="text-align:right;white-space:nowrap"><button class="btn sm" onClick=${async () => { const next = await openModal(ExtraFieldModal, { field: x, forms: st.forms }); if (next) { setSt(next); toast("Ek alan kaydedildi.", "ok"); } }}>Düzenle</button>
          <button class="btn sm ghost danger" onClick=${() => removeExtra(x)}>Sil</button></td></tr>`)}
      </tbody></table>`}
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
      </div></div></section>
    <section class="panel"><header class="panel-h"><div><h2>Klasik arayüz</h2><p class="sub">Önceki sürümlerin penceresi geçiş döneminde açık kalıyor. Yeni arayüzde bulamadığınız bir şey olursa oradan yapabilirsiniz; ikisi de aynı verileri kullanır.</p></div>
        <button class="btn" onClick=${() => open(api.openClassic)}>${icon("app")} Klasik arayüzü aç</button></header></section>`;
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
