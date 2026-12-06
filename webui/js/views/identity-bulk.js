// Administrators: bind existing records to their patients from a spreadsheet of record
// numbers and T.C. numbers. The file is read on this computer; the page only ever sees
// column names, counts and the report (rows and records, never numbers).
import { html, useEffect } from "../lib.js";
import { icon } from "../icons.js";
import { api, desktop } from "../api.js";
import { S, useStore, set, toast, go, bump } from "../store.js";
import { Steps, confirmBox, errorText } from "../ui.js";

// Survives leaving the screen while a long run goes on.
const B = () => S.bulk || {};
const patch = (p) => set({ bulk: { ...B(), ...p } });
let job = null;

const TONE = {
  attached: "b-ok", unchanged: "b-ok", skipped_linked: "",
  duplicate_identity: "b-danger", record_has_other_identity: "b-danger", conflict_record: "b-danger", conflict_tc: "b-danger",
  record_not_found: "b-warn", invalid_tc: "b-warn", missing_record: "b-warn", missing_tc: "b-warn", repeat: "",
  not_sent: "b-warn", error: "b-danger",
};

const rowNote = (r) => (r.otherRecord ? `Hastanın kaydı: ${r.otherRecord}` : r.sameAs ? `Satır ${r.sameAs} ile aynı` : r.message || "");

function duration(ms) {
  const min = Math.round(ms / 60000);
  if (min < 1) return "1 dakikadan az";
  if (min < 60) return `yaklaşık ${min} dakika`;
  return `yaklaşık ${Math.floor(min / 60)} sa ${min % 60} dk`;
}

export function IdentityBulkView() {
  const s = useStore();
  const b = B();
  const projectId = s.session?.project?.id;

  useEffect(() => {
    if (b.project === projectId && b.access) return;
    patch({ project: projectId, access: null, file: null, report: null });
    api.bulkIdentityAccess().then(
      (access) => patch({ access }),
      (err) => patch({ access: { allowed: false, message: errorText(err) } }),
    );
  }, [projectId]);

  const load = async (path, sheet) => {
    patch({ reading: true });
    try {
      const file = await api.identitySheet(path, sheet);
      patch({ file: { path, ...file }, record: file.recordColumn || "", tc: file.tcColumn || "", report: null });
    } catch (err) {
      toast(errorText(err), "danger");
    }
    patch({ reading: false });
  };
  const choose = async () => {
    try {
      const path = await api.chooseSpreadsheet();
      if (path) await load(path, null);
    } catch (err) {
      toast(errorText(err), "danger");
    }
  };

  const start = async () => {
    const f = B().file;
    const ok = await confirmBox({
      title: "Toplu T.C. yüklemesi başlasın mı?",
      body: `${f.rows} satır işlenecek. T.C. kimlik numaraları bu bilgisayarda geri çevrilemeyen anahtarlara dönüştürülüp şifreli gönderilir; numaralar sunucuya ulaşmaz ve hiçbir yerde saklanmaz. Kayıtlarda zaten olan bağlar değiştirilmez.`,
      ok: "Yüklemeyi başlat",
    });
    if (!ok) return;
    patch({ run: { done: 0, total: 0, started: Date.now() }, report: null });
    job = api.bulkLinkIdentity(f.path, f.sheet, B().record, B().tc, B().skip !== false, (done, total) =>
      patch({ run: { ...B().run, done, total, ...(done === 0 ? { started: Date.now() } : {}) } }),
    );
    try {
      const report = await job;
      patch({ report });
      bump();
    } catch (err) {
      toast(errorText(err), "danger");
    }
    job = null;
    patch({ run: null });
  };
  const stop = () => {
    if (job && job.cancel) job.cancel();
    patch({ run: { ...B().run, stopping: true } });
  };
  const restart = () => patch({ file: null, report: null });

  let body;
  let bar = null;
  let step = 0;
  if (!b.access) {
    body = html`<p class="muted">Yetkiniz kontrol ediliyor…</p>`;
  } else if (!b.access.allowed) {
    body = html`<div class="empty">${icon("lock")}<strong>Bu ekran uygulama yöneticileri içindir.</strong>
      <span>${b.access.message || "Toplu T.C. yüklemeyi yalnızca uygulama yöneticileri yapabilir."}</span>
      <button class="btn" onClick=${() => go("records")}>Kayıtlara dön</button></div>`;
  } else if (b.run) {
    step = 1;
    body = html`<${Running} run=${b.run} />`;
    bar = html`<span class="ab-status"><span class="spin"></span> ${b.run.stopping ? "Durduruluyor; gönderilmekte olan bölüm bitince duracak…" : "Yükleme sürüyor. Bu sırada uygulamanın diğer bölümlerini kullanabilirsiniz."}</span>
      <button class="btn" disabled=${!!b.run.stopping} onClick=${stop}>Durdur</button>`;
  } else if (b.report) {
    step = 2;
    body = html`<${Report} report=${b.report} filter=${b.filter || "all"} />`;
    bar = html`<span class="ab-status">${b.report.linked} kayıt T.C.'ye bağlı.</span>
      ${desktop && html`<button class="btn" onClick=${() => api.saveBulkReport().then((p) => p && toast("Rapor kaydedildi.", "ok"), (e) => toast(errorText(e), "danger"))}>${icon("download")} Raporu kaydet</button>`}
      <button class="btn" onClick=${restart}>Başka dosya</button>
      <button class="btn primary" onClick=${() => go("records")}>Kayıtlara dön</button>`;
  } else {
    body = html`<${Choose} b=${b} onChoose=${choose} onSheet=${(sheet) => load(b.file.path, sheet)} />`;
    const ready = b.file && b.record && b.tc && b.record !== b.tc;
    bar = html`<span class="ab-status">${b.reading ? html`<span class="spin"></span> Dosya okunuyor…` : b.file ? `${b.file.rows} satır okunacak.` : "Kayıt numarası ve T.C. sütunları olan bir dosya seçin."}</span>
      <button class="btn primary" disabled=${!ready || b.reading} onClick=${start}>Yüklemeyi başlat ${icon("arrowRight")}</button>`;
  }

  return html`<div class="wizard">
    <div class="page"><div class="page-in">
      <div class="page-head"><div><h1>Toplu T.C. yükleme</h1>
        <p class="sub">Var olan kayıtları Excel listesiyle hastalarının T.C. kimlik numarasına bağlayın. Yalnızca uygulama yöneticileri.</p></div></div>
      ${b.access?.allowed && html`<${Steps} labels=${["Dosya ve sütunlar", "Yükleme", "Rapor"]} current=${step} />`}
      ${body}
    </div></div>
    ${bar && html`<div class="wiz-bar">${bar}</div>`}
  </div>`;
}

function Choose({ b, onChoose, onSheet }) {
  const f = b.file;
  const tcCol = f && f.columns.find((c) => c.name === b.tc);
  const badTc = tcCol ? tcCol.filled - tcCol.validTc : 0;
  return html`<div class="grid2">
    <section class="panel"><header class="panel-h"><div><h2>Liste dosyası</h2></div></header>
      <div class="panel-b">
        ${f ? html`<div class="file-card" style="padding:0 0 16px">
            <span class="file-icon">${icon("table")}</span>
            <div style="flex:1"><strong>${f.name}</strong><p class="sub">${f.rows} satır · ${f.columns.length} sütun</p></div>
            <button class="btn sm" onClick=${onChoose}>Başka dosya seç</button>
          </div>
          <div class="form-grid">
            ${f.sheets.length > 1 && html`<div class="fld"><label for="tb-sheet">Sayfa</label>
              <select id="tb-sheet" class="input" value=${f.sheet} onChange=${(e) => onSheet(e.target.value)}>${f.sheets.map((n) => html`<option value=${n}>${n}</option>`)}</select></div>`}
            <div class="fld"><label for="tb-record">Kayıt numarası sütunu</label>
              <select id="tb-record" class="input" value=${b.record} onChange=${(e) => patch({ record: e.target.value })}>
                <option value="">Seçin</option>${f.columns.map((c) => html`<option value=${c.name}>${c.name} · ${c.filled} dolu</option>`)}</select></div>
            <div class="fld"><label for="tb-tc">T.C. kimlik no sütunu</label>
              <select id="tb-tc" class="input" value=${b.tc} onChange=${(e) => patch({ tc: e.target.value })}>
                <option value="">Seçin</option>${f.columns.map((c) => html`<option value=${c.name}>${c.name} · ${c.validTc} geçerli T.C.</option>`)}</select>
              ${b.record && b.record === b.tc && html`<span class="err">Kayıt ve T.C. için farklı sütunlar seçin.</span>`}
              ${tcCol && !tcCol.validTc && html`<span class="err">Bu sütunda geçerli T.C. kimlik numarası yok.</span>`}
              ${tcCol && tcCol.validTc > 0 && badTc > 0 && html`<span class="help">${badTc} satırdaki numara geçersiz; bu satırlar gönderilmez, raporda listelenir.</span>`}
            </div>
          </div>
          <label class="check"><input type="checkbox" checked=${b.skip !== false} onChange=${(e) => patch({ skip: e.target.checked })} />
            Bu bilgisayarda zaten T.C. bağlı görünen kayıtları atla</label>
          <span class="help">Yarıda kalan bir yüklemeyi sürdürmek için açık bırakın. Kapatırsanız her satır sunucuda yeniden doğrulanır; uzun sürer.</span>`
          : html`<div class="empty" style="padding:24px 12px">${icon("table")}<strong>Kayıt numarası ve T.C. sütunu olan bir dosya seçin</strong>
              <span>Excel (.xlsx) ya da CSV. İlk dolu satır başlık sayılır.</span>
              <button class="btn primary" onClick=${onChoose}>${icon("upload")} Dosya seç</button></div>`}
      </div>
    </section>
    <section class="panel"><header class="panel-h"><div><h2>Nasıl çalışır?</h2></div></header>
      <div class="panel-b"><ol style="margin:0;padding-left:20px;display:grid;gap:10px;color:var(--ink-2)">
        <li>Dosya yalnızca bu bilgisayarda okunur; kopyası alınmaz, numaralar ekranda gösterilmez.</li>
        <li>Önce dosyanın kendisi denetlenir: geçersiz numaralar, iki farklı T.C.'si olan kayıtlar ve iki kayda yazılmış T.C.'ler gönderilmez.</li>
        <li>Her T.C. bu bilgisayarın işlemci çekirdeklerinde geri çevrilemeyen bir anahtara dönüştürülür ve sunucuya şifreli gider.</li>
        <li>Zaten bir hastaya bağlı kayıtlar değiştirilmez; farklıysa raporda gösterilir.</li>
        <li>Sonunda satır satır rapor alırsınız. Raporda T.C. yer almaz.</li>
      </ol></div>
    </section>
  </div>`;
}

function Running({ run }) {
  const pct = run.total ? Math.round((run.done / run.total) * 100) : 0;
  const elapsed = Date.now() - run.started;
  const left = run.done > 0 && run.total ? (elapsed / run.done) * (run.total - run.done) : null;
  return html`<section class="panel">
    <div class="scan-hero">
      <div style="display:flex;align-items:baseline;gap:14px;flex-wrap:wrap"><span class="big">%${pct}</span>
        <span class="sub">${run.total ? `${run.done} / ${run.total} satır gönderildi` : "Dosya denetleniyor, ilk anahtarlar hesaplanıyor…"}${left !== null ? ` · kalan süre ${duration(left)}` : ""}</span></div>
      <div class="bar-progress"><i style=${`width:${pct}%`}></i></div>
      <p class="help" style="margin:0">Durdurursanız o ana kadar bağlananlar kalır; aynı dosyayı yeniden yüklediğinizde kaldığı yerden sürer.</p>
    </div>
  </section>`;
}

function Report({ report, filter }) {
  const labels = report.labels || {};
  const c = report.counts || {};
  const problemCodes = [...new Set(report.rows.map((r) => r.outcome))];
  const rows = filter === "all" ? report.rows : report.rows.filter((r) => r.outcome === filter);
  const tiles = [
    { n: c.attached || 0, label: "Yeni bağlandı", tone: "ok" },
    { n: c.unchanged || 0, label: "Zaten bağlıydı", tone: "ok" },
    { n: c.skipped_linked || 0, label: "Atlandı (bağlı)", tone: "" },
    { n: report.problems || 0, label: "Sorunlu satır", tone: report.problems ? "warn" : "" },
  ].concat(c.not_sent ? [{ n: c.not_sent, label: "Gönderilmedi", tone: "warn" }] : []);
  return html`<div class="stack">
    ${report.stopped && html`<div class="notice warn">${icon("alert")}<div class="txt">
      <strong>${report.stopped === "cancelled" ? "Yükleme durduruldu." : "Yükleme yarıda kaldı."}</strong>
      <span> ${report.stopped === "cancelled" ? "" : report.stopped + " "}${c.not_sent || 0} satır gönderilmedi. Aynı dosyayı yeniden yüklediğinizde bağlanan kayıtlar atlanır.</span></div></div>`}
    <div class="tiles">${tiles.map((t) => html`<div class=${"tile " + t.tone}><strong>${t.n}</strong><span>${t.label}</span></div>`)}</div>
    ${report.rows.length > 0 ? html`<section class="panel">
      <header class="panel-h"><div><h2>Bakılması gereken satırlar</h2>
        <p class="sub">${report.rowsTotal > report.rowsShown ? `İlk ${report.rowsShown} / ${report.rowsTotal} satır gösteriliyor; tamamı için raporu kaydedin.` : `${report.rowsTotal} satır`}</p></div></header>
      <div class="panel-b" style="padding-bottom:0">
        <div class="seg small" role="group" aria-label="Sonuç filtresi">
          <button type="button" aria-pressed=${filter === "all"} onClick=${() => patch({ filter: "all" })}>Tümü</button>
          ${problemCodes.map((code) => html`<button type="button" aria-pressed=${filter === code} onClick=${() => patch({ filter: code })}>${labels[code] || code} (${c[code]})</button>`)}
        </div>
      </div>
      <table class="data"><thead><tr><th>Satır</th><th>Kayıt</th><th>Sonuç</th><th>Açıklama</th></tr></thead>
        <tbody>${rows.map((r) => html`<tr key=${r.row}>
          <td class="num">${r.row}</td><td><span class="rid">${r.record || "—"}</span></td>
          <td><span class=${"badge " + (TONE[r.outcome] ?? "b-warn")}>${labels[r.outcome] || r.outcome}</span></td>
          <td class="muted">${rowNote(r)}</td></tr>`)}</tbody></table>
    </section>`
    : html`<div class="notice ok">${icon("check")}<div class="txt"><strong>Dosyadaki tüm satırlar sorunsuz işlendi.</strong></div></div>`}
  </div>`;
}
