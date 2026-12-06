import { html, useState, useEffect, useRef } from "./lib.js";
import { icon } from "./icons.js";
import { openModal, closeModal } from "./store.js";

// ---------- helpers ----------
export const norm = (s) => String(s ?? "").toLocaleLowerCase("tr").trim();
export const hasVal = (v) => (Array.isArray(v) ? v.length > 0 : v !== undefined && v !== null && String(v).trim() !== "");
export const sameVal = (a, b) => JSON.stringify(a ?? "") === JSON.stringify(b ?? "");

export function fmtDate(iso) {
  if (!iso || !/^\d{4}-\d{2}-\d{2}$/.test(iso)) return iso || "";
  const [y, m, d] = iso.split("-");
  return `${d}.${m}.${y}`;
}

// "Bugün 09:30", "Dün 14:05" or "03.11.2026 09:30" for a stored time stamp.
// Text that is not a time stamp is shown as is.
export function fmtWhen(value, empty = "henüz yok") {
  if (!value) return empty;
  const text = String(value);
  if (!/^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}/.test(text)) return text;
  const at = new Date(text.includes("T") ? text : text.replace(" ", "T"));
  if (isNaN(at)) return text;
  const pad = (n) => String(n).padStart(2, "0");
  const time = `${pad(at.getHours())}:${pad(at.getMinutes())}`;
  const day = (d) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
  const diff = Math.round((day(new Date()) - day(at)) / 86400000);
  if (diff === 0) return `Bugün ${time}`;
  if (diff === 1) return `Dün ${time}`;
  return `${pad(at.getDate())}.${pad(at.getMonth() + 1)}.${at.getFullYear()} ${time}`;
}

export const errorText = (err) => (err && err.message) || "Beklenmeyen bir hata oluştu.";

// Name of one data access group, from the code stored with a record.
export const dagNameOf = (ses, code) => ses.dags.find((d) => d.id === code)?.name || code || "";

// The groups whose records are on screen, in a few words.
export function selectedDagsLabel(ses) {
  const ids = ses.dagSelection || [];
  if (!ses.dags.length || !ids.length) return ses.dagName || "";
  if (ids.length === 1) return dagNameOf(ses, ids[0]);
  return ids.length === ses.dags.length ? "Tüm gruplar" : `${ids.length} grup`;
}

export function displayValue(field, value) {
  if (!hasVal(value)) return "";
  const choices = field.choices || [];
  const label = (code) => choices.find((c) => c.code === String(code))?.label ?? code;
  if (Array.isArray(value)) return value.map(label).join(", ");
  if (field.type === "yesno") return value === "1" ? "Evet" : value === "0" ? "Hayır" : value;
  if (field.type === "date") return fmtDate(value);
  if (choices.length) return label(value);
  return field.unit ? `${value} ${field.unit}` : String(value);
}

export function tcValid(s) {
  if (!/^[1-9]\d{10}$/.test(s)) return false;
  const d = [...s].map(Number);
  const odd = d[0] + d[2] + d[4] + d[6] + d[8];
  const even = d[1] + d[3] + d[5] + d[7];
  if ((((odd * 7 - even) % 10) + 10) % 10 !== d[9]) return false;
  return d.slice(0, 10).reduce((a, b) => a + b, 0) % 10 === d[10];
}

export const maskTc = (s) => (s ? "•••••••" + String(s).slice(-4) : "");

export function useLoad(fn, deps) {
  const [st, setSt] = useState({ data: null, loading: true, error: null });
  useEffect(() => {
    let live = true;
    setSt((s) => ({ ...s, loading: true }));
    fn().then(
      (data) => live && setSt({ data, loading: false, error: null }),
      (error) => live && setSt({ data: null, loading: false, error })
    );
    return () => {
      live = false;
    };
  }, deps);
  return st;
}

// ---------- modal ----------
export function Modal({ title, children, footer, onClose, wide }) {
  useEffect(() => {
    const onKey = (e) => e.key === "Escape" && onClose && onClose();
    addEventListener("keydown", onKey);
    return () => removeEventListener("keydown", onKey);
  }, []);
  return html`<div class="scrim" onMouseDown=${(e) => e.target === e.currentTarget && onClose && onClose()}>
    <div class=${"modal" + (wide ? " wide" : "")} role="dialog" aria-modal="true" aria-label=${title}>
      <header class="modal-h">
        <h2>${title}</h2>
        <button class="icon-btn" aria-label="Kapat" onClick=${onClose}>${icon("x")}</button>
      </header>
      <div class="modal-b">${children}</div>
      ${footer && html`<footer class="modal-f">${footer}</footer>`}
    </div>
  </div>`;
}

function ConfirmModal({ title, body, ok = "Tamam", cancel = "Vazgeç", extra, tone }) {
  return html`<${Modal} title=${title} onClose=${() => closeModal(null)}
    footer=${html`
      <button class="btn ghost" onClick=${() => closeModal(null)}>${cancel}</button>
      ${extra && html`<button class="btn" onClick=${() => closeModal("extra")}>${extra}</button>`}
      <button class=${"btn " + (tone === "danger" ? "danger" : "primary")} onClick=${() => closeModal("ok")}>${ok}</button>`}>
    <p>${body}</p>
  <//>`;
}

export const confirmBox = (props) => openModal(ConfirmModal, props);

// ---------- combobox with search ----------
export function Combo({ id, value, options, onChange, placeholder = "Seçin veya yazıp arayın" }) {
  const [open, setOpen] = useState(false);
  const [q, setQ] = useState("");
  const [hl, setHl] = useState(0);
  const current = options.find((o) => o.code === value);
  const list = q ? options.filter((o) => norm(o.label + " " + (o.hint || "")).includes(norm(q))) : options;
  const pick = (o) => {
    onChange(o ? o.code : "");
    setOpen(false);
    setQ("");
  };
  const onKey = (e) => {
    if (e.key === "ArrowDown") {
      e.preventDefault();
      setOpen(true);
      setHl(Math.min(hl + 1, list.length - 1));
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      setHl(Math.max(hl - 1, 0));
    } else if (e.key === "Enter" && open && list[hl]) {
      e.preventDefault();
      pick(list[hl]);
    } else if (e.key === "Escape") setOpen(false);
  };
  return html`<div class="combo">
    <input id=${id} class="input" role="combobox" aria-expanded=${open} autocomplete="off"
      value=${open ? q : current ? current.label : ""}
      placeholder=${current ? current.label : placeholder}
      onFocus=${() => { setOpen(true); setQ(""); setHl(0); }}
      onBlur=${() => setTimeout(() => setOpen(false), 120)}
      onInput=${(e) => { setQ(e.target.value); setHl(0); setOpen(true); }}
      onKeyDown=${onKey} />
    ${icon(open ? "search" : "chevDown")}
    ${open && html`<div class="combo-list" role="listbox">
      ${value && !q && html`<button type="button" onMouseDown=${(e) => { e.preventDefault(); pick(null); }}><span class="muted">Seçimi temizle</span></button>`}
      ${list.length
        ? list.slice(0, 200).map((o, i) => html`<button type="button" role="option" aria-selected=${o.code === value} class=${i === hl ? "hl" : ""}
            onMouseDown=${(e) => { e.preventDefault(); pick(o); }}>
            <span>${o.label}</span>${o.hint && html`<small>${o.hint}</small>`}
          </button>`)
        : html`<div class="combo-empty">“${q}” için sonuç yok</div>`}
    </div>`}
  </div>`;
}

// ---------- file drop zone ----------
export function DropZone({ onFiles, accept, title = "Belgeleri buraya sürükleyin", hint }) {
  const [over, setOver] = useState(false);
  const input = useRef(null);
  return html`<div class=${"drop" + (over ? " over" : "")}
    onDragOver=${(e) => { e.preventDefault(); setOver(true); }}
    onDragLeave=${() => setOver(false)}
    onDrop=${(e) => { e.preventDefault(); setOver(false); onFiles([...e.dataTransfer.files]); }}>
    ${icon("upload")}
    <strong>${title}</strong>
    <button type="button" class="btn sm" onClick=${() => input.current.click()}>Bilgisayardan seçin</button>
    <input ref=${input} type="file" multiple hidden accept=${accept}
      onChange=${(e) => { onFiles([...e.target.files]); e.target.value = ""; }} />
    ${hint && html`<small class="muted">${hint}</small>`}
  </div>`;
}

export function FileList({ files, onRemove }) {
  if (!files.length) return null;
  return html`<ul class="files">
    ${files.map((f, i) => html`<li key=${f.name + i}>
      ${icon("doc")}<span title=${f.name}>${f.name}</span>
      ${onRemove && html`<button class="icon-btn" aria-label=${f.name + " dosyasını çıkar"} onClick=${() => onRemove(i)}>${icon("x")}</button>`}
    </li>`)}
  </ul>`;
}

// ---------- wizard steps ----------
export function Steps({ labels, current }) {
  return html`<ol class="steps">
    ${labels.map((label, i) => html`<li class=${i < current ? "done" : i === current ? "on" : ""} aria-current=${i === current ? "step" : null}>
      <span class="n">${i < current ? icon("check") : i + 1}</span><span class="lbl">${label}</span>
    </li>`)}
  </ol>`;
}

export function Seg({ value, options, onChange, small, label }) {
  return html`<div class=${"seg" + (small ? " small" : "")} role="group" aria-label=${label}>
    ${options.map((o) => html`<button type="button" aria-pressed=${o.code === value} onClick=${() => onChange(o.code)}>${o.label}</button>`)}
  </div>`;
}

// ---------- AI rule editor (override payload) ----------
const CARDINALITY = [
  { code: "", label: "Varsayılanı kullan" },
  { code: "single", label: "Tek değer" },
  { code: "multiple", label: "Birden çok değer" },
  { code: "repeat_entity", label: "Tekrarlayan kayıt (her biri ayrı)" },
];
const SELECTION = [
  { code: "", label: "Varsayılanı kullan" },
  { code: "latest", label: "En yeni tarihli olanı al" },
  { code: "earliest", label: "En eski tarihli olanı al" },
  { code: "highest", label: "En yüksek değeri al" },
  { code: "lowest", label: "En düşük değeri al" },
  { code: "all", label: "Hepsini al" },
  { code: "manual_review", label: "Bana sor (inceleme listesine düşsün)" },
];

function RuleModal({ subject, payload = {} }) {
  const [p, setP] = useState({ ...payload });
  const upd = (k, v) => setP({ ...p, [k]: v });
  return html`<${Modal} title="Yapay zekâ talimatları" onClose=${() => closeModal(null)}
    footer=${html`<button class="btn ghost" onClick=${() => closeModal(null)}>Vazgeç</button>
      <button class="btn primary" onClick=${() => closeModal(p)}>Kaydet</button>`}>
    <p><strong>${subject}</strong> için yapay zekânın nasıl davranacağını belirleyin. Boş bıraktığınız ayarlar proje varsayılanını kullanır.</p>
    <div class="fld">
      <label for="r-prompt">Ek talimat</label>
      <textarea id="r-prompt" class="input" placeholder="Örn. Sadece patoloji raporundaki değeri kullan." value=${p.prompt_append || ""} onInput=${(e) => upd("prompt_append", e.target.value)}></textarea>
    </div>
    <div class="form-grid">
      <div class="fld">
        <label for="r-card">Kaç değer aransın?</label>
        <select id="r-card" class="input" value=${p.cardinality || ""} onChange=${(e) => upd("cardinality", e.target.value)}>
          ${CARDINALITY.map((o) => html`<option value=${o.code}>${o.label}</option>`)}
        </select>
      </div>
      <div class="fld">
        <label for="r-sel">Birden fazla aday bulunursa</label>
        <select id="r-sel" class="input" value=${p.selection_rule || ""} onChange=${(e) => upd("selection_rule", e.target.value)}>
          ${SELECTION.map((o) => html`<option value=${o.code}>${o.label}</option>`)}
        </select>
      </div>
    </div>
    <div class="form-grid">
      <div class="fld">
        <label class="check"><input type="checkbox" checked=${p.max_candidates != null} onChange=${(e) => upd("max_candidates", e.target.checked ? 3 : null)} /> En fazla aday sayısını sınırla</label>
        <input class="input w-s" type="number" min="1" max="50" aria-label="En fazla aday" disabled=${p.max_candidates == null} value=${p.max_candidates ?? 3} onInput=${(e) => upd("max_candidates", +e.target.value)} />
      </div>
      <div class="fld">
        <label class="check"><input type="checkbox" checked=${p.limit_output_length != null} onChange=${(e) => upd("limit_output_length", e.target.checked ? 100 : null)} /> Yanıt uzunluğunu sınırla</label>
        <div class="unit"><input class="input" type="number" min="1" max="5000" aria-label="En fazla karakter" disabled=${p.limit_output_length == null} value=${p.limit_output_length ?? 100} onInput=${(e) => upd("limit_output_length", +e.target.value)} /><span>karakter</span></div>
      </div>
    </div>
  <//>`;
}

export const editRules = (subject, payload) => openModal(RuleModal, { subject, payload });

export function ruleSummary(p) {
  if (!p) return "";
  const parts = [];
  if (p.prompt_append) parts.push("ek talimat");
  if (p.cardinality) parts.push(CARDINALITY.find((o) => o.code === p.cardinality)?.label.toLocaleLowerCase("tr"));
  if (p.selection_rule) parts.push(SELECTION.find((o) => o.code === p.selection_rule)?.label.toLocaleLowerCase("tr"));
  if (p.max_candidates != null) parts.push(`en fazla ${p.max_candidates} aday`);
  if (p.limit_output_length != null) parts.push(`${p.limit_output_length} karakter sınırı`);
  return parts.filter(Boolean).join(" · ");
}
