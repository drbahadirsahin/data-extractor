// A record changed in REDCap while edits made here waited to be sent: both sides side by side.
// The sync leaves such a record alone; here REDCap's current values are fetched once, and the
// user chooses which value stays wherever both sides changed the same field.
import { html, useState } from "../lib.js";
import { icon } from "../icons.js";
import { api } from "../api.js";
import { set, useStore, toast, bump } from "../store.js";
import { useLoad, errorText } from "../ui.js";
import { refreshSession } from "./records.js";

const shown = (text) => (text === "" || text == null ? html`<span class="cmp-empty">boş</span>` : text);

const when = (iso) => {
  const d = new Date(iso);
  return isNaN(d) ? "" : d.toLocaleTimeString("tr-TR", { hour: "2-digit", minute: "2-digit" });
};

// Values grouped by where they are: event, form and form instance, in the record's order.
function groups(items) {
  const out = new Map();
  for (const it of [...items].sort((a, b) => cmpOrder(a.order, b.order))) {
    // The instance number belongs to the repeating form, or else to the repeating event.
    const form = it.formLabel + (it.instance && it.instrument ? ` ${it.instance}` : "");
    const event = it.eventLabel + (it.instance && !it.instrument ? ` ${it.instance}` : "");
    const title = [form, event].filter(Boolean).join(" · ") || "Diğer alanlar";
    if (!out.has(title)) out.set(title, []);
    out.get(title).push(it);
  }
  return [...out.entries()];
}

function cmpOrder(a = [], b = []) {
  for (let i = 0; i < Math.max(a.length, b.length); i++) if ((a[i] ?? 0) !== (b[i] ?? 0)) return (a[i] ?? 0) - (b[i] ?? 0);
  return 0;
}

export function CompareView({ tree }) {
  const s = useStore();
  const [round, setRound] = useState(0);
  const { data, loading, error } = useLoad(() => api.conflict(tree.id), [tree.id, round]);
  const [choice, setChoice] = useState({});
  const back = () => set({ view: "form" });

  if (loading) {
    return html`<div class="sheet-area"><article class="sheet"><div class="sheet-head"><div>
      <h2>REDCap'teki değişikliklerle karşılaştırma</h2>
      <p class="sub">${icon("sync")} REDCap'teki güncel değerler alınıyor…</p></div></div></article></div>`;
  }
  if (error) {
    return html`<div class="sheet-area"><div style="max-width:1000px;margin:0 auto"><div class="notice danger">${icon("alert")}
      <div class="txt"><strong>Karşılaştırma açılamadı.</strong><span> ${errorText(error)}</span></div>
      <button class="btn sm" onClick=${() => setRound(round + 1)}>Tekrar dene</button>
      <button class="btn sm" onClick=${back}>Kayda dön</button></div></div></div>`;
  }

  const both = data.both;
  const chosen = both.filter((d) => choice[d.key]).length;
  const ready = chosen === both.length;
  const pick = (key, side) => setChoice({ ...choice, [key]: side });
  const all = (side) => setChoice(Object.fromEntries(both.map((d) => [d.key, side])));
  const apply = async () => {
    set({ busy: "Uygulanıyor…" });
    try {
      const res = await api.resolveConflict(
        tree.id,
        both.filter((d) => choice[d.key] === "server").map((d) => d.key),
        both.filter((d) => choice[d.key] === "local").map((d) => d.key)
      );
      toast(res.kept ? `Seçimleriniz uygulandı. ${res.kept} değişikliğiniz gönderilmeye hazır.` : "Seçimleriniz uygulandı. Kayıt REDCap'teki haliyle güncellendi.", "ok");
      set({ view: "form", form: null });
    } catch (err) {
      toast(errorText(err), "danger");
      // The record may have changed meanwhile: show it as it is now.
      if (err && err.code === "conflict_choice_missing") { setChoice({}); setRound(round + 1); }
    } finally {
      set({ busy: null });
      await refreshSession();
      bump();
    }
  };

  return html`<div class="sheet-area"><article class="sheet cmp" aria-labelledby="cmp-title">
    <header class="sheet-head">
      <div>
        <h2 id="cmp-title">REDCap'teki değişikliklerle karşılaştırma</h2>
        <p class="sub">Bu kayıt, siz değişiklik yaparken REDCap'te başka biri tarafından da değiştirildi. REDCap'teki değerler saat ${when(data.fetchedAt)} itibarıyla.</p>
      </div>
      <button class="btn sm ghost" disabled=${!!s.busy} onClick=${() => { setChoice({}); setRound(round + 1); }}>${icon("sync")} Yeniden al</button>
    </header>

    <div class="cmp-stats">
      <div class=${"cmp-stat" + (both.length ? " need" : "")}><b>${both.length}</b><span>alanda seçim gerekiyor</span></div>
      <div class="cmp-stat"><b>${data.mine.length}</b><span>değişikliğiniz olduğu gibi gönderilecek</span></div>
      <div class="cmp-stat"><b>${data.server.length}</b><span>değer REDCap'ten bu bilgisayara alınacak</span></div>
    </div>

    ${both.length > 0 && html`<section class="cmp-sec" aria-labelledby="cmp-both">
      <div class="cmp-sec-head">
        <div><h3 id="cmp-both">Seçim gereken alanlar</h3>
          <p class="help">Bu alanları hem siz hem REDCap'te başka biri değiştirdi. Her biri için kalacak değeri seçin.</p></div>
        <div class="cmp-bulk">
          <button class="btn sm" onClick=${() => all("server")}>Hepsinde REDCap'teki kalsın</button>
          <button class="btn sm" onClick=${() => all("local")}>Hepsinde benimki kalsın</button>
        </div>
      </div>
      ${groups(both).map(([title, items]) => html`<div class="cmp-group" key=${title}>
        <div class="band">${title}</div>
        ${items.map((d) => html`<div class="cmp-row" key=${d.key}>
          <div class="cmp-label"><strong>${d.label}</strong><small>Son eşitlemede: ${shown(d.baseText)}</small></div>
          <div class="cmp-opts" role="radiogroup" aria-label=${d.label}>
            <button type="button" role="radio" aria-label=${`REDCap'te şimdi: ${d.serverText || "boş"}`} aria-checked=${choice[d.key] === "server"} class=${"opt" + (choice[d.key] === "server" ? " on" : "")} onClick=${() => pick(d.key, "server")}>
              <span class="box"></span><span class="opt-text"><small>REDCap'te şimdi</small>${shown(d.serverText)}</span></button>
            <button type="button" role="radio" aria-label=${`Sizin girdiğiniz: ${d.localText || "boş"}`} aria-checked=${choice[d.key] === "local"} class=${"opt" + (choice[d.key] === "local" ? " on" : "")} onClick=${() => pick(d.key, "local")}>
              <span class="box"></span><span class="opt-text"><small>Sizin girdiğiniz</small>${shown(d.localText)}</span></button>
          </div>
        </div>`)}
      </div>`)}
    </section>`}

    ${data.mine.length > 0 && html`<details class="cmp-sec" open=${data.mine.length <= 8}>
      <summary><h3>Gönderilecek değişiklikleriniz (${data.mine.length})</h3>
        <span class="help">REDCap'te değişmeyen alanlar; girdiğiniz değerler gönderilecek.</span></summary>
      <${ValueTable} items=${data.mine} left="Önceki değer" right="Sizin girdiğiniz" pickRight=${(d) => d.localText} />
    </details>`}

    ${data.server.length > 0 && html`<details class="cmp-sec" open=${data.server.length <= 8}>
      <summary><h3>REDCap'ten gelecek değerler (${data.server.length})</h3>
        <span class="help">Yalnızca REDCap'te değişen alanlar; bu bilgisayardaki kayda alınacak.</span></summary>
      <${ValueTable} items=${data.server} left="Bu bilgisayarda" right="REDCap'te şimdi" pickRight=${(d) => d.serverText} />
    </details>`}

    ${data.same > 0 && html`<p class="cmp-same">${icon("check")} ${data.same} alanda siz ve REDCap aynı değeri girmiş; bunlar yeniden gönderilmeyecek.</p>`}
  </article></div>
  <div class="actionbar">
    <span class="ab-status">${icon("info")} ${both.length ? `${both.length} alandan ${chosen} tanesi için seçim yapıldı.` : "Seçim gerektiren alan yok."}</span>
    <button class="btn" disabled=${!!s.busy} onClick=${back}>Vazgeç</button>
    <button class="btn primary" disabled=${!ready || !!s.busy} onClick=${apply}>${icon("check")} Seçimleri uygula</button>
  </div>`;
}

function ValueTable({ items, left, right, pickRight }) {
  return html`<div class="cmp-table">${groups(items).map(([title, rows]) => html`<div class="cmp-group" key=${title}>
    <div class="band">${title}</div>
    <table class="data">
      <thead><tr><th>Alan</th><th>${left}</th><th>${right}</th></tr></thead>
      <tbody>${rows.map((d) => html`<tr key=${d.key}><td>${d.label}</td><td class="cmp-old">${shown(d.baseText)}</td><td><strong>${shown(pickRight(d))}</strong></td></tr>`)}</tbody>
    </table>
  </div>`)}</div>`;
}
