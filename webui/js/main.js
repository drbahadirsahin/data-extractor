import { html, render, useState, useEffect } from "./lib.js";
import { icon } from "./icons.js";
import { api, desktop } from "./api.js";
import { on } from "./bridge.js";
import { S, set, useStore, ROUTES, go, toast, bump, openModal, closeModal } from "./store.js";
import { fmtWhen, errorText, selectedDagsLabel, Modal } from "./ui.js";
import { RecordsView, runSync, sendAll } from "./views/records.js";
import { RecordView, leaveFormGuard, formIsDirty } from "./views/record.js";
import { DocumentsView, ExcelView } from "./views/importing.js";
import { SettingsView, WelcomeView } from "./views/settings.js";
import { IdentityBulkView } from "./views/identity-bulk.js";

const NAV = [
  { route: "records", label: "Kayıtlar", icon: "records", also: ["record"] },
  { route: "documents", label: "Belgelerden aktar", icon: "doc" },
  { route: "excel", label: "Excel'den aktar", icon: "table" },
];

function SyncButton() {
  const s = useStore();
  const ses = s.session;
  if (s.syncing) {
    const word = s.syncing.sending ? "Gönderiliyor" : "Eşitleniyor";
    if (!s.syncing.total) return html`<button class="bar-btn" disabled><span class="dot busy"></span><span>${word}…</span></button>`;
    if (s.syncing.label) {
      return html`<button class="bar-btn" disabled title=${s.syncing.label}><span class="dot busy"></span><span>${word}<span class="sb-long"> · ${s.syncing.label}</span> ${s.syncing.done + 1}/${s.syncing.total}</span></button>`;
    }
    const pct = Math.round((s.syncing.done / s.syncing.total) * 100);
    return html`<button class="bar-btn" disabled><span class="dot busy"></span><span><span class="sb-long">${word} </span>%${pct}</span></button>`;
  }
  if (ses.pending) {
    return html`<button class="bar-btn" title="Bekleyen değişiklikleri REDCap'e gönder" onClick=${sendAll}><span class="dot warn"></span><span>${ses.pending}<span class="sb-long"> değişiklik gönderilmedi</span><span class="sb-short"> bekliyor</span></span></button>`;
  }
  return html`<button class="bar-btn" title="Sunucuyla şimdi eşitle" onClick=${runSync}><span class="dot"></span><span>${ses.lastSync ? "Eşitlendi" : "Eşitle"}<span class="sb-long"> · ${fmtWhen(ses.lastSync)}</span></span></button>`;
}

function ContextSwitcher() {
  const s = useStore();
  const ses = s.session;
  const [open, setOpen] = useState(false);
  useEffect(() => {
    if (!open) return;
    const close = (e) => !e.target.closest(".pop, .ctx-trigger") && setOpen(false);
    addEventListener("mousedown", close);
    return () => removeEventListener("mousedown", close);
  }, [open]);

  // Several groups can be on at once; the menu stays open while ticking them.
  const selection = ses.dagSelection || [];
  const canPick = (d) => selection.includes(d.id) || d.active || (ses.canSwitchDag && d.switchable !== false);
  const toggleDag = async (d) => {
    const on = selection.includes(d.id);
    if (on && selection.length === 1) {
      toast("En az bir grup seçili kalmalı.", "warn");
      return;
    }
    try {
      set({ session: await api.setDagSelection(on ? selection.filter((id) => id !== d.id) : [...selection, d.id]) });
      bump();
    } catch (err) {
      toast(errorText(err), "danger");
    }
  };
  const changeProject = async (p) => {
    setOpen(false);
    if (p.id === ses.project.id || !(await leaveFormGuard())) return;
    try {
      set({ session: await api.setProject(p.id), recordId: null, form: null, records: [] });
      go("records");
      bump();
      toast(`Etkin proje: ${p.name}`, "ok");
    } catch (err) {
      toast(errorText(err), "danger");
    }
  };

  return html`<button class="bar-btn ctx-trigger" aria-expanded=${open} aria-haspopup="true" onClick=${() => setOpen(!open)}>
      <span class="ctx"><b>${ses.project.name}</b><small>${[selectedDagsLabel(ses), ses.user].filter(Boolean).join(" · ")}</small></span>${icon("chevDown")}
    </button>
    ${open && html`<div class="pop" role="menu">
      <h3>Proje</h3>
      ${ses.projects.map((p) => html`<button class=${"opt" + (p.id === ses.project.id ? " on" : "")} role="menuitemradio" aria-checked=${p.id === ses.project.id} onClick=${() => changeProject(p)}>
        <span class="box"></span><span class="opt-text">${p.name}<small>Proje ${p.id}</small></span></button>`)}
      ${ses.dags.length > 0 && html`<hr /><h3>Veri erişim grupları</h3>
        ${ses.dags.map((d) => {
          const on = selection.includes(d.id);
          return html`<button class=${"opt" + (on ? " on" : "")} role="menuitemcheckbox" aria-checked=${on}
            disabled=${!canPick(d)} onClick=${() => toggleDag(d)}>
            <span class="box sq">${on && icon("check")}</span><span class="opt-text">${d.name}</span></button>`;
        })}
        <p class="note">${ses.canSwitchDag ? "Birden fazla grup seçebilirsiniz. Kayıt listesinde seçili grupların kayıtları görünür." : "Kayıt listesinde bu grubun kayıtları görünür."}</p>`}
      ${ses.canBulkLink && html`<hr /><button class="opt" onClick=${() => { setOpen(false); go("tc-bulk"); }}>${icon("upload")}<span class="opt-text">Toplu T.C. yükle (yönetici)</span></button>`}
      <hr /><button class="opt" onClick=${() => { setOpen(false); go("preferences"); }}>${icon("settings")}<span class="opt-text">Projeleri yönet</span></button>
    </div>`}`;
}

function AppBar() {
  const s = useStore();
  return html`<header class="appbar">
    <div class="brand"><span class="brand-mark">${icon("logo")}</span><span class="brand-name">LLM Extractor</span>${!desktop && html`<span class="proto">Prototip</span>`}</div>
    <nav class="nav" aria-label="Ana menü">
      ${s.session.connected && NAV.map((n) => html`<a href=${"#" + n.route} title=${n.label} aria-label=${n.label} aria-current=${s.route === n.route || (n.also || []).includes(s.route) ? "page" : null}>${icon(n.icon)}<span>${n.label}</span></a>`)}
    </nav>
    <div class="bar-right">
      ${s.session.connected && html`<${SyncButton} /><${ContextSwitcher} />`}
      <a class="bar-btn" href="#preferences" aria-label="Ayarlar" title="Ayarlar" aria-current=${s.route === "preferences" ? "page" : null}>${icon("settings")}</a>
    </div>
  </header>`;
}

function Toasts() {
  const s = useStore();
  return html`<div class="toasts" role="status" aria-live="polite">
    ${s.toasts.map((t) => html`<div class=${"toast " + t.tone} key=${t.id}>${icon(t.tone === "ok" ? "check" : t.tone === "warn" || t.tone === "danger" ? "alert" : "info")}<span>${t.text}</span></div>`)}
  </div>`;
}

// Screens that are still only in the classic window while the move goes on.
const NOT_PORTED = {};

const openClassic = () => api.openClassic().catch((err) => toast(errorText(err), "danger"));

function NotPortedView({ route }) {
  const info = NOT_PORTED[route];
  return html`<div class="page"><div class="page-in">
    <div class="page-head"><div><h1>${info.title}</h1></div></div>
    <div class="empty">${icon("info")}<strong>${info.text} henüz yeni arayüze taşınmadı.</strong>
      <span>Bu bölümü şimdilik klasik arayüzde kullanabilirsiniz. Yaptıklarınız aynı verilere kaydedilir.</span>
      <button class="btn primary" onClick=${openClassic}>Klasik arayüzü aç</button></div>
  </div></div>`;
}

// Shown once to people who used a release with the classic window: the first time they
// see this interface, they should know nothing was lost and where things are now.
const INTRO_ITEMS = [
  { icon: "records", title: "Kayıtlar", text: "Hastaları arayın, formları açın, değişiklikleri REDCap'e gönderin." },
  { icon: "doc", title: "Belgelerden aktar", text: "Hasta belgelerindeki bilgileri yapay zekâyla forma aktarın." },
  { icon: "table", title: "Excel'den aktar", text: "Bir tablodaki hastaları kontrol edip REDCap'e gönderin." },
  { icon: "settings", title: "Ayarlar (sağ üstteki düğme)", text: "REDCap bağlantısı, yapay zekâ ve uygulama ayarları." },
];

function IntroModal({ pending }) {
  const done = () => closeModal(true);
  return html`<${Modal} title="LLM Extractor yenilendi" onClose=${done}
    footer=${html`<button class="btn primary" onClick=${done}>Başlayalım</button>`}>
    <p>Uygulamanın görünümü baştan yenilendi. Kayıtlarınız, ayarlarınız ve REDCap bağlantınız olduğu gibi duruyor.</p>
    ${pending > 0 && html`<div class="notice warn">${icon("send")}<div class="txt"><strong>${pending} değişikliğiniz henüz REDCap'e gönderilmedi.</strong><span> Kaybolmadı; Kayıtlar sayfasının üstündeki “Hepsini gönder” ile gönderebilirsiniz.</span></div></div>`}
    <ul class="intro-list">
      ${INTRO_ITEMS.map((item) => html`<li key=${item.title}><span class="intro-ico">${icon(item.icon)}</span><div><strong>${item.title}</strong><span>${item.text}</span></div></li>`)}
    </ul>
    <p class="muted">Alışana kadar eski pencereyi Ayarlar › Uygulama › “Klasik arayüzü aç” ile açabilirsiniz. İkisi de aynı verileri kullanır.</p>
  <//>`;
}

let introOpened = false;

function useIntro(s) {
  const show = !!(s.session && s.session.showIntro) && s.route !== "welcome" && !s.modal;
  useEffect(() => {
    if (!show || introOpened) return;
    introOpened = true;
    openModal(IntroModal, { pending: S.session.pending || 0 }).then(() => {
      set({ session: { ...S.session, showIntro: false } });
      api.dismissIntro().catch(() => {});
    });
  }, [show]);
}

function App() {
  const s = useStore();
  useIntro(s);
  // An administrator screen is not reachable by address either.
  const adminOnly = s.session && s.route === "tc-bulk" && !s.session.canBulkLink;
  useEffect(() => {
    if (adminOnly) go("records");
  }, [adminOnly]);
  // Without a project only the first-run steps and Settings make sense.
  const firstRun = s.session && !s.session.connected && s.route !== "welcome" && s.route !== "preferences";
  useEffect(() => {
    if (firstRun) go("welcome");
  }, [firstRun]);
  if (s.bootError) {
    return html`<div class="boot"><div class="notice danger">${icon("alert")}<div class="txt"><strong>Uygulama başlatılamadı.</strong><span> ${s.bootError}</span></div></div></div>`;
  }
  if (!s.session) return html`<div class="boot">Yükleniyor…</div>`;
  let view;
  if (firstRun || s.route === "welcome") view = html`<${WelcomeView} />`;
  else if (desktop && NOT_PORTED[s.route]) view = html`<${NotPortedView} route=${s.route} />`;
  else if (s.route === "record") view = html`<${RecordView} />`;
  else if (s.route === "documents") view = html`<${DocumentsView} />`;
  else if (s.route === "excel") view = html`<${ExcelView} />`;
  else if (s.route === "preferences") view = html`<${SettingsView} />`;
  else if (s.route === "tc-bulk" && !adminOnly) view = html`<${IdentityBulkView} />`;
  else view = html`<${RecordsView} />`;
  const Modal = s.modal && s.modal.Component;
  return html`<div class="shell">
    <${AppBar} />
    <main class="main">${view}</main>
    <${Toasts} />
    ${Modal && html`<${Modal} ...${s.modal.props} />`}
  </div>`;
}

function routeFromHash() {
  const r = location.hash.replace("#", "");
  return ROUTES.includes(r) ? r : "records";
}

let restoring = false;
addEventListener("hashchange", async () => {
  if (restoring) {
    restoring = false;
    return;
  }
  const next = routeFromHash();
  if (S.route === "record" && next !== "record" && formIsDirty()) {
    restoring = true;
    location.hash = "record";
    if (!(await leaveFormGuard())) return;
    set({ form: null, drawer: false, route: next });
    restoring = true;
    location.hash = next;
    return;
  }
  set({ route: next === "record" && !S.recordId ? "records" : next, drawer: false });
});

// Anything that fails without its own handling still reaches the user.
addEventListener("unhandledrejection", (e) => {
  e.preventDefault();
  toast(errorText(e.reason), "danger");
});

if (desktop) {
  on("pending", (n) => S.session && set({ session: { ...S.session, pending: n } }));
}

{
  const start = routeFromHash();
  set({ route: start === "record" ? "records" : start });
  render(html`<${App} />`, document.getElementById("app"));
  api.session().then(
    (session) => {
      set({ session });
      // Rights, groups and the administrator flag may have changed on the server since the
      // last start; offline the saved answer stays.
      if (desktop && session.connected) {
        api.refreshContext().then((changed) => changed && api.session().then((fresh) => set({ session: fresh })), () => {});
      }
    },
    (err) => set({ bootError: errorText(err) })
  );
}
