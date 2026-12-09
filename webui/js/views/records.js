import { html, useState, useEffect } from "../lib.js";
import { icon } from "../icons.js";
import { api, desktop } from "../api.js";
import { S, set, useStore, go, toast, openModal, closeModal, bump } from "../store.js";
import { useLoad, norm, Modal, tcValid, fmtWhen, errorText, dagNameOf, selectedDagsLabel } from "../ui.js";

const PROGRESS_CHUNK = 20;

const FILTERS = [
  { code: "all", label: "Tümü" },
  { code: "pending", label: "Gönderilmemiş" },
  { code: "incomplete", label: "Eksik formlu" },
  { code: "conflict", label: "Çakışma" },
];

export function stateBadge(r) {
  if (r.state === "review") return html`<span class="badge b-warn">${icon("alert")} Farkları seçin</span>`;
  if (r.provisional) {
    return html`<span class="badge b-info" title=${r.sendError?.message || "Gönderirken sunucuda doğrulanacak"}>${icon("clock")} Geçici kayıt</span>`;
  }
  if (r.state === "conflict") return html`<span class="badge b-danger">${icon("alert")} Çakışma var</span>`;
  if (r.state === "failed") return html`<span class="badge b-danger" title=${r.sendError?.message || ""}>${icon("alert")} Gönderilemedi</span>`;
  if (r.pending) return html`<span class="badge b-warn">${icon("send")} ${r.pending} değişiklik bekliyor</span>`;
  return html`<span class="badge b-ok">${icon("check")} Eşitlendi</span>`;
}

export function openRecord(id) {
  set({ recordId: id, key: null, view: "form", form: null, drawer: false, showMissing: false });
  go("record");
}

export const refreshSession = async () => set({ session: await api.session() });

// The sync report, or null when it failed (the user has been told).
export async function runSync() {
  if (S.syncing) return null;
  set({ syncing: { done: 0, total: 0 } });
  try {
    // With several groups the server is visited once per group.
    const report = await api.sync((kind, done, total, name) => kind === "dag" && total > 1 && set({ syncing: { done, total, label: name } }));
    toast(`${report.checked} kayıt kontrol edildi, ${report.pulled} kayıt güncellendi.` + (report.conflicts ? ` ${report.conflicts} kayıtta çakışma var.` : "") +
      (report.identityError ? ` Hasta kimliği dizini güncellenemedi: ${report.identityError}` : "") +
      (report.metadataError ? ` Form tanımları yenilenemedi: ${report.metadataError}` : ""),
      report.conflicts || report.identityError || report.metadataError ? "warn" : "ok");
    return report;
  } catch (err) {
    toast(errorText(err), "danger");
    return null;
  } finally {
    set({ syncing: null });
    await refreshSession();
    bump();
  }
}

// Report of a send: what went, what waits for a conflict, what failed.
export function sendReport(res) {
  const failed = res.failed || [];
  const ident = res.identity || {};
  const settled = (ident.created || []).length + (ident.merged || []).length + (ident.removed || []).length;
  const parts = [res.sent ? `${res.sent} değişiklik REDCap'e gönderildi.` : failed.length || settled ? "" : "Gönderilecek değişiklik yok."];
  for (const item of ident.created || []) parts.push(`Geçici kayıt ${item.from} REDCap'te ${item.record} numarasıyla açıldı.`);
  for (const item of ident.merged || []) {
    parts.push(`Geçici kayıt ${item.from}: hasta zaten ${item.record} numarasıyla kayıtlıydı; değerler o kayda aktarıldı.` +
      (item.differences ? ` ${item.differences} alanda farklı değer var, kaydı açıp hangisinin kalacağını seçin.` : ""));
  }
  for (const item of ident.removed || []) {
    parts.push(`Geçici kayıt ${item.from} silindi: hasta bu projede erişiminiz olmayan bir grupta ${item.record} numarasıyla kayıtlı.`);
  }
  if (res.skippedConflicts) parts.push(`${res.skippedConflicts} değişiklik çakışma çözülene kadar bekletildi.`);
  if (failed.length === 1) parts.push(`Kayıt ${failed[0].record} gönderilemedi: ${failed[0].message}`);
  else if (failed.length) parts.push(`${failed.length} kayıt gönderilemedi. Nedenini kaydı açınca görebilirsiniz.`);
  const warn = res.skippedConflicts || (ident.removed || []).length || (ident.merged || []).some((item) => item.differences);
  toast(parts.filter(Boolean).join(" "), failed.length ? "danger" : warn ? "warn" : "ok");
}

export async function sendAll() {
  if (S.syncing) return;
  set({ syncing: { done: 0, total: 0, sending: true } });
  try {
    sendReport(await api.send());
  } catch (err) {
    toast(errorText(err), "danger");
  } finally {
    set({ syncing: null });
    await refreshSession();
    bump();
  }
}

// Groups a new record can be opened in, the ones on screen first.
function newRecordGroups(ses) {
  const usable = ses.dags.filter((d) => d.active || (ses.canSwitchDag && d.switchable !== false));
  const selected = ses.dagSelection || [];
  const rank = (d) => (selected.includes(d.id) ? (d.id === ses.dag ? 0 : 1) : 2);
  return usable.slice().sort((a, b) => rank(a) - rank(b));
}

function NewRecordModal({ session, tc: initialTc }) {
  const groups = newRecordGroups(session);
  const [tc, setTc] = useState(initialTc || "");
  const [dag, setDag] = useState(groups.length ? groups[0].id : null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [found, setFound] = useState(null);
  const ok = tcValid(tc);
  const create = async () => {
    setBusy(true);
    setError("");
    setFound(null);
    try {
      const res = await api.createRecord(tc, dag);
      if (res.outcome === "created" || res.outcome === "provisional") closeModal(res);
      else setFound(res);
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  };
  return html`<${Modal} title="Yeni kayıt" onClose=${() => closeModal(null)}
    footer=${html`<button class="btn ghost" onClick=${() => closeModal(null)}>Vazgeç</button>
      <button class="btn primary" disabled=${!ok || busy} onClick=${create}>${busy ? "Kontrol ediliyor…" : "Kaydı oluştur"}</button>`}>
    <p>Hastanın T.C. kimlik numarasıyla REDCap'te yeni bir kayıt açılır. Hasta bu projede zaten kayıtlıysa yeni kayıt açılmaz, mevcut kayıt gösterilir.</p>
    <div class="fld">
      <label for="nr-tc">T.C. kimlik numarası</label>
      <input id="nr-tc" class="input w-m" inputmode="numeric" maxlength="11" autocomplete="off" value=${tc}
        onInput=${(e) => { setTc(e.target.value.replace(/\D/g, "")); setFound(null); }} />
      ${tc.length === 11 && !ok ? html`<span class="err">Bu numara geçerli bir T.C. kimlik numarası değil.</span>`
        : html`<span class="help">Numaranın kendisi hiçbir yerde saklanmaz; eşleştirme için geri çevrilemeyen bir özeti kullanılır.</span>`}
    </div>
    ${groups.length > 1 && html`<div class="fld">
      <label for="nr-dag">Kaydın ait olacağı grup</label>
      <select id="nr-dag" class="input w-m" value=${dag} onChange=${(e) => setDag(e.target.value)}>
        ${groups.map((d) => html`<option value=${d.id}>${d.name}</option>`)}
      </select>
    </div>`}
    ${error && html`<div class="notice danger">${icon("alert")}<div class="txt">${error}</div></div>`}
    ${found?.outcome === "existing" && html`<div class="notice info">${icon("info")}<div class="txt"><strong>Bu hasta zaten kayıtlı: ${found.id}</strong>
      ${found.provisional && html`<span> Bu bilgisayarda geçici kayıt olarak açılmış; gönderirken sunucuda doğrulanacak.</span>`}</div>
      <button class="btn sm" onClick=${() => closeModal(found)}>Kaydı aç</button></div>`}
    ${found?.outcome === "inaccessible" && html`<div class="notice danger">${icon("lock")}<div class="txt">
      <strong>Bu hasta bu projede erişiminiz olmayan bir grupta kayıtlı (kayıt ${found.record}).</strong>
      <span> Yeni kayıt açılmadı. Bu hastanın verisi girilecekse REDCap yöneticinize kayıt numarasıyla başvurun.</span></div></div>`}
    <p class="help">İnternet yoksa kayıt bu bilgisayarda geçici olarak açılır ve gönderirken sunucuda doğrulanır. Hasta erişiminiz olmayan bir grupta kayıtlı çıkarsa geçici kayıt silinir.</p>
    ${!desktop && html`<p class="help">Prototipte 10000000146 “zaten kayıtlı”, 10000000078 “başka grupta kayıtlı” durumunu gösterir; numarası 2 ile başlayanlar çevrimdışı açılır.</p>`}
  <//>`;
}

export async function newRecord(tc) {
  const res = await openModal(NewRecordModal, { session: S.session, tc: typeof tc === "string" ? tc : "" });
  if (!res) return;
  await refreshSession();
  bump();
  if (res.outcome === "provisional") {
    toast(`Sunucuya ulaşılamadı; ${res.id} geçici kayıt olarak açıldı. Gönderirken sunucuda doğrulanacak.`, "warn");
  } else if (res.outcome === "created") {
    toast(`Kayıt ${res.id} açıldı.`, "ok");
  }
  openRecord(res.id);
}

// Form completeness is slower to work out than the list itself, so it arrives in
// small batches after the list is on screen.
function useProgress(rows) {
  const [progress, setProgress] = useState({});
  useEffect(() => {
    let live = true;
    setProgress({});
    (async () => {
      const ids = (rows || []).map((r) => r.id);
      for (let i = 0; live && i < ids.length; i += PROGRESS_CHUNK) {
        try {
          const part = await api.recordsProgress(ids.slice(i, i + PROGRESS_CHUNK));
          if (live) setProgress((p) => ({ ...p, ...part }));
        } catch {
          return;
        }
      }
    })();
    return () => {
      live = false;
    };
  }, [rows]);
  return progress;
}

export function RecordsView() {
  const s = useStore();
  const [q, setQ] = useState("");
  const [filter, setFilter] = useState("all");
  // A full T.C. number is looked up in this computer's patient index, never as text.
  const tcQuery = tcValid(q.trim()) ? q.trim() : "";
  const { data: all, error } = useLoad(() => api.records(), [s.version]);
  const { data: byTc } = useLoad(() => (tcQuery ? api.records(tcQuery) : Promise.resolve(null)), [s.version, tcQuery]);
  const loaded = tcQuery ? byTc : all;
  const progress = useProgress(loaded);
  const ses = s.session;
  if (error) {
    return html`<div class="page"><div class="page-in"><div class="notice danger">${icon("alert")}
      <div class="txt"><strong>Kayıtlar yüklenemedi.</strong><span> ${errorText(error)}</span></div>
      <button class="btn sm" onClick=${bump}>Tekrar dene</button></div></div></div>`;
  }
  if (!all || !ses) return html`<div class="page"><p class="muted">Kayıtlar yükleniyor…</p></div>`;
  const dagName = (code) => dagNameOf(ses, code) || "—";
  const groupsLabel = selectedDagsLabel(ses);
  const rows = (loaded || []).map((r) => ({ ...r, ...(progress[r.id] || {}) }));

  const counts = {
    failed: rows.filter((r) => r.state === "failed").length,
    pending: rows.filter((r) => r.pending).length,
    incomplete: rows.filter((r) => r.total !== undefined && r.complete < r.total).length,
    conflict: rows.filter((r) => r.state === "conflict").length,
    review: rows.filter((r) => r.state === "review").length,
    provisional: rows.filter((r) => r.provisional).length,
    unlinked: rows.filter((r) => r.identity === "none").length,
  };
  const nq = tcQuery ? "" : norm(q);
  const list = rows.filter((r) => {
    if (filter === "pending" && !r.pending) return false;
    if (filter === "failed" && r.state !== "failed") return false;
    if (filter === "incomplete" && !(r.total !== undefined && r.complete < r.total)) return false;
    if (filter === "conflict" && r.state !== "conflict") return false;
    if (filter === "review" && r.state !== "review") return false;
    if (filter === "provisional" && !r.provisional) return false;
    if (filter === "unlinked" && r.identity !== "none") return false;
    return !nq || norm(`${r.id} ${r.label} ${dagName(r.dag)}`).includes(nq);
  });
  // Next/previous in the record screen follow the list as the user sees it.
  if (s.records.length !== list.length || s.records.some((r, i) => r.id !== list[i].id)) {
    queueMicrotask(() => set({ records: list.map(({ id, label, dag }) => ({ id, label, dag })) }));
  }
  const pendingRecords = rows.filter((r) => r.pending && r.state === "pending");
  const pendingTotal = pendingRecords.reduce((n, r) => n + r.pending, 0);
  const extraFilters = [
    counts.failed && { code: "failed", label: "Gönderilemeyen" },
    counts.review && { code: "review", label: "Farkları seçilecek" },
    counts.provisional && { code: "provisional", label: "Geçici" },
    counts.unlinked && { code: "unlinked", label: "T.C. bağlanmamış" },
  ].filter(Boolean);

  return html`<div class="page"><div class="page-in">
    <div class="page-head">
      <div>
        <h1>Kayıtlar</h1>
        <p class="sub">${ses.project.name}${groupsLabel ? " · " + groupsLabel : ""} · ${rows.length} kayıt · son eşitleme ${fmtWhen(ses.lastSync)}</p>
      </div>
      <div class="head-actions">
        <button class="btn" onClick=${runSync} disabled=${!!s.syncing}>${icon("sync")} ${s.syncing ? "Eşitleniyor…" : "Sunucuyla eşitle"}</button>
        <button class="btn primary" onClick=${newRecord}>${icon("plus")} Yeni kayıt</button>
      </div>
    </div>

    ${pendingTotal > 0 && html`<div class="notice warn">${icon("send")}
      <div class="txt"><strong>${pendingTotal} değişiklik henüz REDCap'e gönderilmedi.</strong>
        <span> ${pendingRecords.length} kayıtta bekliyor; gönderene kadar yalnızca bu bilgisayarda saklanır.</span></div>
      <button class="btn sm" onClick=${sendAll}>Hepsini gönder</button>
    </div>`}
    ${counts.failed > 0 && filter !== "failed" && html`<div class="notice danger">${icon("alert")}
      <div class="txt"><strong>${counts.failed} kayıttaki değişiklikler REDCap'e gönderilemedi.</strong>
        <span> Kaydı açınca nedenini ve ne yapabileceğinizi görürsünüz.</span></div>
      <button class="btn sm" onClick=${() => setFilter("failed")}>Göster</button>
    </div>`}
    ${counts.conflict > 0 && filter !== "conflict" && html`<div class="notice danger">${icon("alert")}
      <div class="txt"><strong>${counts.conflict} kayıt sunucuda başka biri tarafından da değiştirildi.</strong>
        <span> Yerel değişiklikleriniz korunuyor; kaydı açıp hangi değerin kalacağını seçin.</span></div>
      <button class="btn sm" onClick=${() => setFilter("conflict")}>Göster</button>
    </div>`}
    ${counts.review > 0 && filter !== "review" && html`<div class="notice warn">${icon("alert")}
      <div class="txt"><strong>${counts.review} kayıtta çevrimdışı girilen değerler hastanın mevcut kaydına aktarıldı.</strong>
        <span> Bazı alanlarda REDCap'teki değer farklı; kaydı açıp hangisinin kalacağını seçin.</span></div>
      <button class="btn sm" onClick=${() => setFilter("review")}>Göster</button>
    </div>`}
    ${counts.provisional > 0 && filter !== "provisional" && html`<div class="notice info">${icon("clock")}
      <div class="txt"><strong>${counts.provisional} geçici kayıt sunucuda doğrulanmayı bekliyor.</strong>
        <span> İnternet varken “Hepsini gönder”e basın: hasta yeni ise REDCap'te kayıt açılır, zaten kayıtlıysa değerler mevcut kayda aktarılır.</span></div>
      <button class="btn sm" onClick=${() => setFilter("provisional")}>Göster</button>
    </div>`}

    ${filter === "unlinked" && ses.canBulkLink && html`<div class="notice info">${icon("upload")}
      <div class="txt"><strong>Bu kayıtların T.C.'lerini bir Excel listesiyle toplu bağlayabilirsiniz.</strong>
        <span> Kayıt numarası ve T.C. sütunu olan bir dosya yeterli; numaralar bu bilgisayarda şifrelenir.</span></div>
      <button class="btn sm" onClick=${() => go("tc-bulk")}>Toplu T.C. yükle</button>
    </div>`}

    <div class="toolbar">
      <label class="search">${icon("search")}
        <input class="input" type="search" placeholder="Kayıt no, hasta bilgisi veya T.C. kimlik no ile ara" aria-label="Kayıtlarda ara" value=${q} onInput=${(e) => setQ(e.target.value)} />
      </label>
      <div class="seg small" role="group" aria-label="Kayıt filtresi">
        ${FILTERS.concat(extraFilters).map((f) => html`<button type="button" aria-pressed=${filter === f.code} onClick=${() => setFilter(f.code)}>
          ${f.label}${f.code !== "all" && counts[f.code] ? ` (${counts[f.code]})` : ""}</button>`)}
      </div>
    </div>

    <div class="table-wrap">
      <table class="data">
        <thead><tr><th>Kayıt no</th><th>Hasta</th><th class="col-dag">Grup</th><th>Doluluk</th><th>Son değişiklik</th><th>Durum</th></tr></thead>
        <tbody>
          ${list.map((r) => html`<tr key=${r.id} class="click" tabindex="0" onClick=${() => openRecord(r.id)}
              onKeyDown=${(e) => e.key === "Enter" && openRecord(r.id)}>
            <td><span class="rid">${r.id}</span></td>
            <td class="nowrap">${r.label ? r.label : html`<span class="muted">—</span>`}</td>
            <td class="col-dag">${dagName(r.dag)}</td>
            <td>${r.total === undefined ? html`<span class="muted small">…</span>`
              : html`<div class="progress-cell"><span class="meter"><i style=${`width:${r.total ? Math.round((r.complete / r.total) * 100) : 0}%`}></i></span>
              <span class="num">${r.complete} / ${r.total} form</span></div>`}</td>
            <td class="muted nowrap">${fmtWhen(r.updated, "—")}</td>
            <td>${stateBadge(r)}</td>
          </tr>`)}
        </tbody>
      </table>
      ${list.length === 0 && (tcQuery
        ? html`<div class="empty">${icon("search")}<strong>${byTc ? "Bu T.C. kimlik numarasıyla bu bilgisayarda kayıt yok" : "Aranıyor…"}</strong>
            ${byTc && html`<span>Hasta bu projede başka bir grupta ya da henüz eşitlenmemiş olabilir. Yeni kayıt açmayı denediğinizde sunucu kontrol eder.</span>
            <button class="btn primary" onClick=${() => newRecord(tcQuery)}>${icon("plus")} Bu numarayla yeni kayıt</button>`}</div>`
        : rows.length
        ? html`<div class="empty">${icon("search")}<strong>Eşleşen kayıt yok</strong><span>Aramayı veya filtreyi değiştirin.</span></div>`
        : html`<div class="empty">${icon("records")}<strong>Bu bilgisayarda henüz kayıt yok</strong>
            <span>REDCap'teki kayıtları getirmek için “Sunucuyla eşitle”ye basın.</span></div>`)}
    </div>
    ${!desktop && html`<p class="help" style="margin-top:12px">Prototip: tüm kayıtlar örnek veridir.</p>`}
  </div></div>`;
}
