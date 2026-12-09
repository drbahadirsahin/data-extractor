// Prototype data. Fictional records only: no real patient information.
// Form definitions follow the structure of the project's REDCap data dictionary.

const ch = (s) => s.split("|").map((p) => {
  const i = p.indexOf(",");
  return { code: p.slice(0, i).trim(), label: p.slice(i + 1).trim() };
});
const F = (name, label, type, o = {}) => ({ name, label, type, ...o });
const num = (v) => {
  if (v === "" || v == null) return null;
  const x = +String(v).replace(",", ".");
  return Number.isFinite(x) ? x : null;
};
const r1 = (x) => Math.round(x * 10) / 10;

export const CENTERS = ch("10, Altunizade Merkezi|11, Kadıköy Merkezi|12, Marmara Üroloji|13, Bursa Merkezi|14, Ankara Çankaya Merkezi|15, İzmir Konak Merkezi");
export const CITIES = ch("1, Adana|6, Ankara|7, Antalya|16, Bursa|21, Diyarbakır|25, Erzurum|26, Eskişehir|27, Gaziantep|33, Mersin|34, İstanbul|35, İzmir|38, Kayseri|41, Kocaeli|42, Konya|44, Malatya|55, Samsun|61, Trabzon|65, Van");
const VYB = ch("0, Yok|1, Var|2, Bilinmiyor");
const VARYOK = ch("1, Var|0, Yok");
const VYB2 = ch("1, Var|2, Yok|3, Bilinmiyor");
const SIDES = ch("1, Orta|2, Sağ|3, Sol|0, Yok");
const GLEASON = ch("3, 3|4, 4|5, 5");

function isup(v) {
  const a = num(v.gleason_primer), b = num(v.gleason_sekonder);
  if (!a || !b) return "";
  const t = a + b;
  if (t <= 6) return 1;
  if (t === 7) return a === 3 ? 2 : 3;
  return t === 8 ? 4 : 5;
}

export const FORMS = {
  hasta_bilgileri: { label: "Hasta bilgileri", sections: [
    { title: "Kimlik", fields: [
      F("record_id", "Kayıt no", "readonly"),
      F("hasta_kayit_tarihi", "Kayıt tarihi", "date", { req: 1 }),
      F("hasta_no", "Hasta numarası", "text", { req: 1, w: "m" }),
      F("hasta_ad", "Adı", "text", { req: 1, w: "s", note: "Adın yalnızca ilk iki harfini yazın." }),
      F("hasta_soyad", "Soyadı", "text", { req: 1, w: "s", note: "Soyadın yalnızca ilk iki harfini yazın." }),
      F("center", "Katılımcı merkez", "dropdown", { req: 1, choices: CENTERS, search: 1 }),
    ] },
    { title: "Demografi", fields: [
      F("hasta_dogum_tarihi", "Doğum tarihi", "date", { req: 1 }),
      F("hasta_yasadigi_sehir", "Yaşadığı şehir", "dropdown", { req: 1, choices: CITIES, search: 1 }),
      F("hasta_egitim_durumu", "Eğitim durumu", "radio", { choices: ch("1, Bilinmiyor|2, İlkokul|3, Ortaokul|4, Yüksekokul veya üniversite|5, Yüksek lisans veya doktora") }),
      F("hasta_medeni_durum", "Medeni durum", "radio", { choices: ch("1, Evli|2, Bekâr|3, Dul") }),
      F("hasta_meslek", "Meslek", "text", { w: "m" }),
      F("hasta_cocuk_sayisi", "Çocuk sayısı", "integer", { w: "s" }),
    ] },
    { title: "Fiziksel ölçümler", fields: [
      F("hasta_boy", "Boy", "integer", { unit: "cm" }),
      F("hasta_kilo", "Kilo", "integer", { unit: "kg" }),
      F("hasta_vki", "Vücut kitle indeksi", "calc", { unit: "kg/m²", formula: "kilo ÷ boy²", calc: (v) => (num(v.hasta_boy) && num(v.hasta_kilo) ? r1((num(v.hasta_kilo) * 10000) / num(v.hasta_boy) ** 2) : "") }),
    ] },
  ] },
  tani: { label: "Tanı", sections: [
    { title: "Başvuru şekli", fields: [
      F("tani_basvuru_tarihi", "Doktora başvurma tarihi", "date"),
      F("yakinma", "Yakınma", "radio", { choices: VYB }),
      F("tani_hematuri", "Hematüri", "radio", { choices: VYB, show: (v) => v.yakinma === "1", when: "Yakınma: Var" }),
      F("tani_hematuri_detay", "Hematüri tipi", "radio", { choices: ch("1, Mikroskopik|2, Makroskopik"), show: (v) => v.yakinma === "1" && v.tani_hematuri === "1", when: "Hematüri: Var" }),
      F("tani_agri", "Ağrı", "radio", { choices: VYB, show: (v) => v.yakinma === "1", when: "Yakınma: Var" }),
      F("tani_agri_yeri", "Ağrı yeri", "checkbox", { choices: ch("1, Bel|2, Bacak|3, Sırt|4, Omuz|5, Diğer"), show: (v) => v.yakinma === "1" && v.tani_agri === "1", when: "Ağrı: Var" }),
      F("tani_agri_diger", "Diğer ağrı açıklaması", "text", { show: (v) => v.yakinma === "1" && v.tani_agri === "1" && (v.tani_agri_yeri || []).includes("5"), when: "Ağrı yeri: Diğer" }),
    ] },
    { title: "Fizik inceleme (rektal muayene)", fields: [
      F("tani_fizik_inceleme", "Muayene bulgusu", "radio", { choices: ch("1, Benign|2, Malign") }),
      F("tani_uicc", "Klinik evre (UICC)", "radio", { choices: ch("1, cT2a|2, cT2b|3, cT3a|4, cT3b|5, cT4"), show: (v) => v.tani_fizik_inceleme === "2", when: "Muayene bulgusu: Malign" }),
    ] },
    { title: "Transrektal ultrason (TRUS)", fields: [
      F("tani_trus_tarihi", "TRUS tarihi", "date"),
      F("tani_prostat_en", "Prostat eni", "number", { unit: "mm" }),
      F("tani_prostat_boy", "Prostat boyu", "number", { unit: "mm" }),
      F("tani_prostat_yukseklik", "Prostat yüksekliği", "number", { unit: "mm" }),
      F("tani_prost_vol", "Prostat volümü", "calc", { unit: "mL", formula: "en × boy × yükseklik ÷ 2000", calc: (v) => { const a = num(v.tani_prostat_en), b = num(v.tani_prostat_boy), c = num(v.tani_prostat_yukseklik); return a && b && c ? r1((a * b * c) / 2000) : ""; } }),
      F("tani_tz_volum", "Transizyonel zon volümü", "number", { unit: "mL" }),
      F("tani_pz_hipoekoik", "Periferik zonda hipoekoik alan", "checkbox", { choices: SIDES }),
    ] },
  ] },
  tani_lab: { label: "Tanı laboratuvarı", sections: [
    { title: "PSA", fields: [
      F("psa_tarihi", "PSA tarihi", "date"),
      F("total_psa", "Total PSA", "number", { unit: "ng/mL", req: 1 }),
      F("serbest_psa", "Serbest PSA", "number", { unit: "ng/mL" }),
      F("psa_oran", "Serbest / total PSA", "calc", { unit: "%", formula: "serbest ÷ total × 100", calc: (v) => { const t = num(v.total_psa), f = num(v.serbest_psa); return t && f != null ? r1((f / t) * 100) : ""; } }),
    ] },
    { title: "Biyokimya", fields: [
      F("kreatinin", "Kreatinin", "number", { unit: "mg/dL" }),
      F("testosteron", "Total testosteron", "number", { unit: "ng/dL" }),
    ] },
  ] },
  mr: { label: "Multiparametrik MR", sections: [
    { title: "Çekim", fields: [
      F("tani_mr_tarihi", "MR tarihi", "date", { req: 1 }),
      F("tani_mr_gucu", "MR gücü", "radio", { choices: ch("1, 1,5 Tesla|2, 3 Tesla|3, Diğer") }),
      F("tani_mr_gucu_diger", "Diğer MR gücü", "text", { show: (v) => v.tani_mr_gucu === "3", when: "MR gücü: Diğer", w: "m" }),
      F("tani_rectal_coil", "Rektal coil", "radio", { choices: VARYOK }),
    ] },
    { title: "Prostat boyutları", fields: [
      F("mr_en", "En", "number", { unit: "mm" }),
      F("mr_boy", "Boy", "number", { unit: "mm" }),
      F("mr_yukseklik", "Yükseklik", "number", { unit: "mm" }),
      F("mr_volum", "MR prostat volümü", "calc", { unit: "mL", formula: "en × boy × yükseklik ÷ 2000", calc: (v) => { const a = num(v.mr_en), b = num(v.mr_boy), c = num(v.mr_yukseklik); return a && b && c ? r1((a * b * c) / 2000) : ""; } }),
    ] },
    { title: "Bulgular", fields: [
      F("mr_pirads", "En yüksek PI-RADS skoru", "dropdown", { choices: ch("1, PI-RADS 1|2, PI-RADS 2|3, PI-RADS 3|4, PI-RADS 4|5, PI-RADS 5") }),
      F("mr_ece", "Ekstrakapsüler yayılım", "radio", { choices: VYB2 }),
      F("mr_sv_invz", "Seminal vezikül invazyonu", "radio", { choices: VYB2 }),
    ] },
  ] },
  mr_lezyon: { label: "MR lezyonu", repeating: true, sections: [
    { title: "Lezyon", fields: [
      F("lezyon_mr", "İlişkili MR çekimi", "dynamic", { note: "Seçenekler bu kaydın MR formundan hesaplanır." }),
      F("lezyon_zon", "Lokalizasyon", "radio", { req: 1, choices: ch("1, Periferik zon|2, Transizyonel zon|3, Anterior fibromüsküler stroma|4, Santral zon") }),
      F("lezyon_taraf", "Taraf", "radio", { choices: ch("1, Sağ|2, Sol|3, Bilateral") }),
      F("lezyon_pirads", "PI-RADS", "radio", { req: 1, choices: ch("1, 1|2, 2|3, 3|4, 4|5, 5") }),
      F("lezyon_boyut", "En büyük boyut", "number", { unit: "mm" }),
    ] },
  ] },
  biyopsi: { label: "Klasik biyopsi", sections: [
    { title: "İşlem", fields: [
      F("biyopsi_tarihi", "Biyopsi tarihi", "date", { req: 1 }),
      F("biyopsi_zamani", "İşlem başlangıcı", "datetime"),
      F("biyopsi_yolu", "Biyopsi yolu", "radio", { choices: ch("1, Transrektal|2, Transperineal") }),
      F("kor_sayisi", "Alınan kor sayısı", "integer", { w: "s" }),
      F("pozitif_kor", "Pozitif kor sayısı", "integer", { w: "s" }),
      F("pozitif_oran", "Pozitif kor oranı", "calc", { unit: "%", formula: "pozitif ÷ toplam × 100", calc: (v) => { const t = num(v.kor_sayisi), p = num(v.pozitif_kor); return t && p != null ? r1((p / t) * 100) : ""; } }),
      F("antibiyotik", "Antibiyotik profilaksisi verildi mi?", "yesno"),
    ] },
    { title: "Patoloji", fields: [
      F("gleason_primer", "Gleason primer", "dropdown", { choices: GLEASON }),
      F("gleason_sekonder", "Gleason sekonder", "dropdown", { choices: GLEASON }),
      F("gleason_toplam", "Gleason toplam skoru", "calc", { formula: "primer + sekonder", calc: (v) => (num(v.gleason_primer) && num(v.gleason_sekonder) ? num(v.gleason_primer) + num(v.gleason_sekonder) : "") }),
      F("isup", "ISUP derecesi", "calc", { formula: "Gleason örüntüsünden", calc: isup }),
      F("biyopsi_notu", "Patoloji notu", "textarea"),
    ] },
  ] },
  tedavi: { label: "Birincil küratif tedavi", sections: [
    { title: "Tedavi", fields: [
      F("tedavi_tarihi", "Tedavi tarihi", "date", { req: 1 }),
      F("tedavi_tipi", "Tedavi tipi", "radio", { req: 1, choices: ch("1, Radikal prostatektomi|2, Radyoterapi|3, Aktif izlem|4, Fokal tedavi|5, Diğer") }),
      F("cerrahi_yontem", "Cerrahi yöntem", "radio", { choices: ch("1, Açık|2, Laparoskopik|3, Robotik"), show: (v) => v.tedavi_tipi === "1", when: "Tedavi tipi: Radikal prostatektomi" }),
      F("lenf_diseksiyonu", "Lenf nodu diseksiyonu yapıldı mı?", "yesno", { show: (v) => v.tedavi_tipi === "1", when: "Tedavi tipi: Radikal prostatektomi" }),
      F("rt_doz", "Toplam radyoterapi dozu", "number", { unit: "Gy", show: (v) => v.tedavi_tipi === "2", when: "Tedavi tipi: Radyoterapi" }),
      F("tedavi_notu", "Not", "textarea"),
    ] },
  ] },
  rp_patoloji: { label: "Prostatektomi patolojisi", sections: [
    { title: "Patoloji", fields: [
      F("rp_tarih", "Patoloji rapor tarihi", "date"),
      F("rp_pt", "Patolojik evre (pT)", "dropdown", { choices: ch("1, pT2|2, pT3a|3, pT3b|4, pT4") }),
      F("rp_sinir", "Cerrahi sınır", "radio", { choices: ch("0, Negatif|1, Pozitif") }),
      F("rp_lenf", "Lenf nodu tutulumu var mı?", "yesno"),
    ] },
  ] },
  onkolojik_izlem: { label: "Onkolojik izlem", sections: [
    { title: "Kontrol", fields: [
      F("izlem_tarihi", "Kontrol tarihi", "date", { req: 1 }),
      F("izlem_psa", "PSA", "number", { unit: "ng/mL" }),
      F("izlem_nuks", "Biyokimyasal nüks var mı?", "yesno"),
      F("izlem_notu", "Not", "textarea"),
    ] },
  ] },
  fonksiyonel_izlem: { label: "Fonksiyonel izlem", sections: [
    { title: "Fonksiyon", fields: [
      F("kontinans", "Kontinans durumu", "radio", { choices: ch("1, Tam kontinan|2, Günde 1 ped|3, Günde 2 veya daha fazla ped") }),
      F("ereksiyon", "Ereksiyon", "radio", { choices: ch("1, Normal|2, İlaçla yeterli|3, Yetersiz") }),
    ] },
  ] },
};

export const EVENTS = [
  { id: "basvuru", label: "Başvuru ve tanı", forms: ["hasta_bilgileri", "tani", "tani_lab", "mr", "mr_lezyon", "biyopsi"] },
  { id: "tedavi", label: "Birincil tedavi", forms: ["tedavi", "rp_patoloji"] },
  { id: "izlem", label: "İzlem", repeating: true, forms: ["onkolojik_izlem", "fonksiyonel_izlem"] },
];

export const fieldsOf = (form) => FORMS[form].sections.flatMap((s) => s.fields);
export const allFields = () => Object.keys(FORMS).flatMap((f) => fieldsOf(f).map((x) => ({ ...x, form: f })));

export const PROJECTS = [
  { id: "17", name: "Prostat Kanseri Kayıt Çalışması", user: "dr.ornek", dag: "marmara", canSwitchDag: true,
    dags: [{ id: "marmara", name: "Marmara Üroloji" }, { id: "altunizade", name: "Altunizade Merkezi" }, { id: "kadikoy", name: "Kadıköy Merkezi" }] },
  { id: "23", name: "Böbrek Taşı İzlem Projesi", user: "dr.ornek", dag: "", canSwitchDag: false, dags: [] },
];
export const API_URL = "https://redcap.ornek-hastane.org/api/";

// Records: id, initials, birth year, group, completed contexts, state, last change, pending changes
const RAW = [
  ["17-1", "ME DE", 1951, "marmara", 10, "synced", "04.12.2026"],
  ["17-2", "AL KA", 1949, "marmara", 6, "synced", "03.12.2026"],
  ["17-3", "AH YI", 1958, "marmara", null, "pending", "Bugün 09:41", 2],
  ["17-4", "HA ÇE", 1962, "altunizade", 4, "synced", "28.11.2026"],
  ["17-5", "MU AR", 1955, "marmara", 3, "synced", "26.11.2026"],
  ["17-6", "İB ŞA", 1947, "kadikoy", 10, "synced", "20.11.2026"],
  ["17-7", "OS KI", 1960, "marmara", 2, "synced", "18.11.2026"],
  ["17-8", "YU ÖZ", 1953, "marmara", 5, "pending", "Dün 16:20", 1],
  ["17-9", "RE AY", 1966, "marmara", 1, "synced", "12.11.2026"],
  ["17-10", "KE TE", 1957, "marmara", 7, "synced", "09.11.2026"],
  ["17-11", "SE KO", 1950, "marmara", 6, "conflict", "Dün 11:05"],
  ["17-12", "EM PO", 1963, "marmara", 3, "synced", "30.10.2026"],
  ["17-13", "HÜ ÇA", 1959, "altunizade", 8, "synced", "22.10.2026"],
  ["17-14", "CE AK", 1964, "marmara", 0, "synced", "Bugün 10:12"],
  ["G-4F7A2C", "", "", "marmara", 1, "pending", "Bugün 10:30", 3],
];

export const RECORDS = RAW.map(([id, initials, birthYear, dag, done, state, updated, pending = 0]) => ({ id, initials, birthYear, dag, done, state, updated, pending }));

// One record whose changes the server refused, to show how that looks.
Object.assign(RECORDS.find((r) => r.id === "17-8"), {
  state: "failed",
  sendError: {
    reason: "fields",
    message: "Değiştirdiğiniz alanlardan bazıları REDCap projesinde artık yok; formlar sunucuda değişmiş olabilir. Ayarlar > REDCap bağlantısı bölümünden “Form tanımlarını yenile”yi kullanın.",
    detail: "The following fields were not found in the project as real data fields: izlem_ped",
  },
});

// A record changed in REDCap while edits made here waited: what the comparison shows.
Object.assign(RECORDS.find((r) => r.id === "17-11"), {
  conflictReview: {
    both: [
      { key: "basvuru|hasta_kilo||", form: "hasta_bilgileri", formLabel: "Hasta bilgileri", event: "basvuru", eventLabel: "Başvuru ve tanı", instance: "", label: "Kilo", baseText: "82", serverText: "84", localText: "81", order: [0, 0, 0, 14] },
      { key: "basvuru|hasta_medeni_durum||", form: "hasta_bilgileri", formLabel: "Hasta bilgileri", event: "basvuru", eventLabel: "Başvuru ve tanı", instance: "", label: "Medeni durum", baseText: "", serverText: "Evli", localText: "Dul", order: [0, 0, 0, 10] },
      { key: "izlem|onk_psa||2", form: "onkolojik_izlem", formLabel: "Onkolojik izlem", event: "izlem", eventLabel: "İzlem", instance: "2", instrument: "", label: "PSA", baseText: "0,04", serverText: "0,4", localText: "0,04", order: [2, 6, 2, 3] },
    ],
    mine: [
      { key: "basvuru|hasta_meslek||", form: "hasta_bilgileri", formLabel: "Hasta bilgileri", event: "basvuru", eventLabel: "Başvuru ve tanı", instance: "", label: "Meslek", baseText: "", serverText: "", localText: "Emekli öğretmen", order: [0, 0, 0, 11] },
      { key: "basvuru|hasta_boy||", form: "hasta_bilgileri", formLabel: "Hasta bilgileri", event: "basvuru", eventLabel: "Başvuru ve tanı", instance: "", label: "Boy", baseText: "174", serverText: "174", localText: "175", order: [0, 0, 0, 13] },
    ],
    server: [
      { key: "tedavi|tedavi_tarihi||", form: "tedavi", formLabel: "Tedavi", event: "tedavi", eventLabel: "Birincil tedavi", instance: "", label: "Tedavi tarihi", baseText: "", serverText: "30.11.2026", localText: null, order: [1, 6, 0, 2] },
      { key: "tedavi|tedavi_complete||", form: "tedavi", formLabel: "Tedavi", event: "tedavi", eventLabel: "Birincil tedavi", instance: "", label: "Form durumu", baseText: "Tamamlanmadı", serverText: "Tamamlandı", localText: null, order: [1, 6, 0, 99] },
    ],
    same: 1,
  },
});

// A record opened offline, waiting for the identity server.
Object.assign(RECORDS.find((r) => r.id === "G-4F7A2C"), { provisional: true });

// A record that took over values entered offline; two of them differ from REDCap's.
Object.assign(RECORDS.find((r) => r.id === "17-5"), {
  state: "review",
  pending: 2,
  mergeReview: {
    from: "G-91B0D3",
    at: "Bugün 10:05",
    differences: [
      { key: "basvuru||kilo|1", field_name: "kilo", instance: "1", label: "Kilo (kg)", server: "78", local: "81", serverText: "78", localText: "81" },
      { key: "basvuru||sigara|1", field_name: "sigara", instance: "1", label: "Sigara kullanımı", server: "0", local: "1", serverText: "Hayır", localText: "Evet" },
    ],
  },
});

// values[record][ctxKey] = { field: value }, instances[record] = { izlem: n, "basvuru/mr_lezyon": n }
export const VALUES = {};
export const INSTANCES = {};
export const FORM_STATUS = {}; // REDCap "form complete" field per context

export const ctxKey = (c) => `${c.event}:${c.ei}:${c.form}:${c.fi}`;

let seed = 7;
const rnd = () => (seed = (seed * 16807) % 2147483647) / 2147483647;
const pick = (arr) => arr[Math.floor(rnd() * arr.length)];
const pad = (n) => String(n).padStart(2, "0");
const randDate = (y0, y1) => `${y0 + Math.floor(rnd() * (y1 - y0 + 1))}-${pad(1 + Math.floor(rnd() * 12))}-${pad(1 + Math.floor(rnd() * 28))}`;

function sample(f, rec) {
  if (f.name === "record_id") return rec.id;
  if (f.name === "hasta_ad") return rec.initials.split(" ")[0];
  if (f.name === "hasta_soyad") return rec.initials.split(" ")[1];
  if (f.name === "hasta_no") return `20${20 + Math.floor(rnd() * 6)}-0${100 + Math.floor(rnd() * 800)}`;
  if (f.name === "hasta_dogum_tarihi") return `${rec.birthYear}-${pad(1 + Math.floor(rnd() * 12))}-${pad(1 + Math.floor(rnd() * 28))}`;
  if (f.type === "date") return randDate(2022, 2026);
  if (f.type === "integer") return String(f.unit === "cm" ? 160 + Math.floor(rnd() * 25) : f.unit === "kg" ? 62 + Math.floor(rnd() * 35) : 1 + Math.floor(rnd() * 12));
  if (f.type === "number") return String(r1(f.unit === "mm" ? 32 + rnd() * 25 : 1 + rnd() * 18));
  if (f.type === "radio" || f.type === "dropdown") return pick(f.choices).code;
  if (f.type === "checkbox") return [pick(f.choices).code];
  if (f.type === "yesno") return pick(["0", "1"]);
  if (f.type === "text") return pick(["Emekli", "Memur", "Serbest meslek", "Öğretmen"]);
  return "";
}

function fillForm(form, rec, partial) {
  const out = {};
  for (const f of fieldsOf(form)) {
    if (["calc", "readonly", "dynamic", "descriptive", "textarea"].includes(f.type) && f.name !== "record_id") continue;
    if (f.show && !f.show(out)) continue;
    if (partial && f.req) continue;
    if (partial && rnd() < 0.5) continue;
    out[f.name] = sample(f, rec);
  }
  return out;
}

export function contextsOf(id) {
  const inst = INSTANCES[id];
  const list = [];
  for (const ev of EVENTS) {
    const eventCount = ev.repeating ? inst[ev.id] || 0 : 1;
    for (let ei = 1; ei <= eventCount; ei++) {
      for (const form of ev.forms) {
        const formCount = FORMS[form].repeating ? Math.max(inst[`${ev.id}/${form}`] || 0, 1) : 1;
        for (let fi = 1; fi <= formCount; fi++) list.push({ event: ev.id, ei, form, fi });
      }
    }
  }
  return list;
}

for (const rec of RECORDS) {
  VALUES[rec.id] = {};
  INSTANCES[rec.id] = { izlem: rec.done >= 9 ? 1 : 0, "basvuru/mr_lezyon": 1 };
  if (rec.done == null) continue;
  const ctxs = contextsOf(rec.id);
  ctxs.forEach((c, i) => {
    if (i < rec.done) VALUES[rec.id][ctxKey(c)] = { ...fillForm(c.form, rec, false), ...(c.form === "hasta_bilgileri" ? { record_id: rec.id } : {}) };
    else if (i === rec.done && rec.done > 0) VALUES[rec.id][ctxKey(c)] = fillForm(c.form, rec, true);
    if (i < rec.done) FORM_STATUS[`${rec.id}|${ctxKey(c)}`] = "2";
  });
  if (rec.done === 0) {
    VALUES[rec.id][ctxKey({ event: "basvuru", ei: 1, form: "hasta_bilgileri", fi: 1 })] = { record_id: rec.id, hasta_kayit_tarihi: "2026-12-06" };
  }
}

// The showcase record, written out by hand.
INSTANCES["17-3"] = { izlem: 0, "basvuru/mr_lezyon": 2 };
VALUES["17-3"] = {
  "basvuru:1:hasta_bilgileri:1": { record_id: "17-3", hasta_kayit_tarihi: "2024-03-04", hasta_no: "2024-0412", hasta_ad: "AH", hasta_soyad: "YI", center: "12", hasta_dogum_tarihi: "1958-06-14", hasta_yasadigi_sehir: "34", hasta_medeni_durum: "1" },
  "basvuru:1:tani:1": { tani_basvuru_tarihi: "2024-02-12", yakinma: "1", tani_hematuri: "0", tani_agri: "1", tani_agri_yeri: ["1"], tani_fizik_inceleme: "2", tani_trus_tarihi: "2024-02-20", tani_prostat_en: "48", tani_prostat_boy: "41", tani_prostat_yukseklik: "39" },
  "basvuru:1:tani_lab:1": { psa_tarihi: "2024-02-20", total_psa: "8.4", serbest_psa: "1.1" },
  "basvuru:1:mr:1": { tani_mr_tarihi: "2024-03-12", tani_mr_gucu: "2", tani_rectal_coil: "0", mr_en: "46", mr_boy: "40", mr_yukseklik: "38", mr_pirads: "4", mr_ece: "2", mr_sv_invz: "2" },
  "basvuru:1:mr_lezyon:1": { lezyon_mr: "2024-03-12", lezyon_zon: "1", lezyon_taraf: "1", lezyon_pirads: "4", lezyon_boyut: "14" },
  "basvuru:1:mr_lezyon:2": { lezyon_mr: "2024-03-12", lezyon_taraf: "2" },
};
FORM_STATUS["17-3|basvuru:1:hasta_bilgileri:1"] = "2";
FORM_STATUS["17-3|basvuru:1:tani_lab:1"] = "2";
FORM_STATUS["17-3|basvuru:1:mr:1"] = "1";

// ---------- AI suggestions for the data-entry "fill with AI" flow ----------
const DOC_A = "poliklinik_notu_04.03.2024.pdf";
const DOC_B = "hemsire_degerlendirme.docx";
const DOC_C = "uroloji_konsultasyon.pdf";

export const AI_SUGGESTIONS = {
  hasta_bilgileri: [
    { field: "hasta_meslek", value: "Emekli öğretmen", conf: 0.93, evidence: "…40 yıl öğretmenlik yapmış, emekli…", source: DOC_A },
    { field: "hasta_egitim_durumu", value: "4", conf: 0.81, evidence: "Üniversite mezunu.", source: DOC_A },
    { field: "hasta_cocuk_sayisi", value: "2", conf: 0.88, evidence: "Evli, 2 çocuk babası.", source: DOC_A },
    { field: "hasta_boy", value: "174", conf: 0.96, evidence: "Boy: 174 cm, kilo: 82 kg", source: DOC_B },
    { field: "hasta_kilo", value: "82", conf: 0.96, evidence: "Boy: 174 cm, kilo: 82 kg", source: DOC_B },
  ],
  tani: [
    { field: "tani_uicc", value: "2", conf: 0.62, review: true, evidence: "DRE: sağ lobda yaklaşık 1,5 cm sert nodül, orta hattı geçmiyor", source: DOC_C,
      candidates: [{ value: "1", evidence: "sağ lobun yarısından azını tutan nodül" }, { value: "2", evidence: "sağ lobda 1,5 cm sert nodül" }] },
    { field: "tani_tz_volum", value: "22", conf: 0.86, evidence: "TZ volümü 22 cc olarak ölçüldü", source: DOC_C },
    { field: "tani_pz_hipoekoik", value: ["2"], conf: 0.84, evidence: "PZ sağ bölümde hipoekoik alan izlendi", source: DOC_C },
  ],
  biyopsi: [
    { field: "biyopsi_tarihi", value: "2024-03-20", conf: 0.95, evidence: "20.03.2024 tarihinde TRUS eşliğinde biyopsi", source: DOC_C },
    { field: "biyopsi_yolu", value: "1", conf: 0.9, evidence: "TRUS eşliğinde transrektal 12 kadran biyopsi", source: DOC_C },
    { field: "kor_sayisi", value: "12", conf: 0.94, evidence: "12 kadran biyopsi", source: DOC_C },
    { field: "pozitif_kor", value: "4", conf: 0.77, evidence: "12 korun 4'ünde adenokarsinom", source: DOC_C },
    { field: "gleason_primer", value: "3", conf: 0.91, evidence: "Gleason skoru 3+4=7", source: DOC_C },
    { field: "gleason_sekonder", value: "4", conf: 0.91, evidence: "Gleason skoru 3+4=7", source: DOC_C },
  ],
};

// ---------- document import: scan results ----------
const R = (form, field, value, conf, evidence, source, extra = {}) => ({ form, field, value, conf, evidence, source, status: value === "" ? "not_found" : extra.review ? "uncertain" : "found", ...extra });

export const SCAN_RESULTS = {
  q1: [
    R("hasta_bilgileri", "hasta_dogum_tarihi", "1961-09-02", 0.97, "Doğum tarihi: 02.09.1961", "poliklinik_notu_AY.docx"),
    R("hasta_bilgileri", "hasta_yasadigi_sehir", "41", 0.83, "Kocaeli'de ikamet ediyor", "poliklinik_notu_AY.docx"),
    R("tani_lab", "total_psa", "12.6", 0.94, "Total PSA: 12,6 ng/mL (14.01.2024)", "poliklinik_notu_AY.docx"),
    R("tani_lab", "serbest_psa", "1.4", 0.9, "fPSA 1,4 ng/mL", "poliklinik_notu_AY.docx"),
    R("mr", "tani_mr_tarihi", "2024-01-22", 0.95, "22.01.2024 tarihli multiparametrik prostat MR", "mr_raporu_AY.pdf"),
    R("mr", "tani_mr_gucu", "2", 0.9, "3 Tesla cihazda çekilmiştir", "mr_raporu_AY.pdf"),
    R("mr", "mr_pirads", "4", 0.71, "Sol PZ'de PI-RADS 4 lezyon; sağ TZ'de PI-RADS 3 alan", "mr_raporu_AY.pdf", { review: true,
      candidates: [{ value: "4", evidence: "Sol PZ'de 13 mm PI-RADS 4 lezyon" }, { value: "3", evidence: "Sağ TZ'de PI-RADS 3 alan" }] }),
    R("mr", "mr_ece", "2", 0.88, "Ekstrakapsüler yayılım izlenmedi", "mr_raporu_AY.pdf"),
    R("biyopsi", "kor_sayisi", "12", 0.93, "12 kadran sistematik biyopsi", "patoloji_raporu_AY.pdf"),
    R("biyopsi", "pozitif_kor", "", 0, "", ""),
    R("biyopsi", "gleason_primer", "4", 0.9, "Gleason 4+3=7 (ISUP 3)", "patoloji_raporu_AY.pdf"),
    R("biyopsi", "gleason_sekonder", "3", 0.9, "Gleason 4+3=7 (ISUP 3)", "patoloji_raporu_AY.pdf"),
    R("tedavi", "tedavi_tipi", "1", 0.58, "Radikal prostatektomi planlandı; RT seçeneği de konuşuldu", "poliklinik_notu_AY.docx", { review: true, status: "conflict",
      candidates: [{ value: "1", evidence: "RP planlandı" }, { value: "2", evidence: "RT seçeneği konuşuldu" }] }),
  ],
  q2: [
    R("onkolojik_izlem", "izlem_tarihi", "2024-11-18", 0.96, "Kontrol: 18.11.2024", "epikriz_2024-11.pdf"),
    R("onkolojik_izlem", "izlem_psa", "0.04", 0.95, "PSA < 0,04 ng/mL", "laboratuvar_2024-11.pdf"),
    R("onkolojik_izlem", "izlem_nuks", "0", 0.89, "Biyokimyasal nüks lehine bulgu yok", "epikriz_2024-11.pdf"),
    R("fonksiyonel_izlem", "kontinans", "2", 0.74, "Günde bir güvenlik pedi kullanıyor", "epikriz_2024-11.pdf"),
    R("fonksiyonel_izlem", "ereksiyon", "", 0, "", ""),
  ],
  q3: [
    R("biyopsi", "biyopsi_tarihi", "2024-05-07", 0.97, "Biyopsi tarihi: 07.05.2024", "biyopsi_patoloji.pdf"),
    R("biyopsi", "kor_sayisi", "14", 0.92, "14 kor incelendi", "biyopsi_patoloji.pdf"),
    R("biyopsi", "pozitif_kor", "3", 0.9, "3 korda tümör", "biyopsi_patoloji.pdf"),
    R("biyopsi", "gleason_primer", "3", 0.93, "Gleason 3+3=6", "biyopsi_patoloji.pdf"),
    R("biyopsi", "gleason_sekonder", "3", 0.93, "Gleason 3+3=6", "biyopsi_patoloji.pdf"),
  ],
};

// ---------- Excel import ----------
export const EXCEL_FILE = {
  name: "hasta_listesi_2024.xlsx",
  sheets: ["Hastalar", "Notlar"],
  rows: 128,
  columns: [
    { name: "Hasta No", samples: ["2024-0412", "2024-0413", "2024-0420"] },
    { name: "Ad Soyad", samples: ["Ahmet Yılmaz", "Mehmet Demir", "Ali Kaya"] },
    { name: "Doğum Tarihi", samples: ["14.06.1958", "02.09.1961", "23.11.1949"] },
    { name: "PSA (ng/ml)", samples: ["8,4", "12,6", "5,1"] },
    { name: "Biyopsi Tarihi", samples: ["20.03.2024", "05.02.2024", ""] },
    { name: "Gleason", samples: ["3+4", "4+3", "3+3"] },
    { name: "Şehir", samples: ["İstanbul", "Kocaeli", "İstanbul"] },
    { name: "Açıklama", samples: ["Kontrole gelmedi", "", "Ailede kanser öyküsü"] },
  ],
};

export const EXCEL_MAPPING = [
  { col: "Hasta No", field: "hasta_no", tf: "direct", auto: true },
  { col: "Ad Soyad", field: "hasta_ad", tf: "name_given_first_2", auto: true },
  { col: "Ad Soyad", field: "hasta_soyad", tf: "name_family_first_2", auto: true },
  { col: "Doğum Tarihi", field: "hasta_dogum_tarihi", tf: "direct", auto: true },
  { col: "PSA (ng/ml)", field: "total_psa", tf: "direct", auto: true },
  { col: "Biyopsi Tarihi", field: "biyopsi_tarihi", tf: "direct", auto: true },
  { col: "Gleason", field: "", tf: "direct" },
  { col: "Şehir", field: "hasta_yasadigi_sehir", tf: "direct", auto: true },
  { col: "Açıklama", field: "", tf: "direct" },
];

export const TRANSFORMS = [
  { code: "direct", label: "Değeri aynen al" },
  { code: "name_given", label: "Adı al" },
  { code: "name_family", label: "Soyadı al" },
  { code: "first_2", label: "İlk 2 karakter" },
  { code: "name_given_first_2", label: "Adın ilk 2 harfi" },
  { code: "name_family_first_2", label: "Soyadın ilk 2 harfi" },
];

export const EXCEL_RESULTS = [
  { id: "x1", label: "Satır 2 · 2024-0412", mode: "existing", idType: "record", identifier: "17-3", fields: [
    R("hasta_bilgileri", "hasta_no", "2024-0412", 1, "Hasta No = 2024-0412", "Hastalar!A2"),
    R("hasta_bilgileri", "hasta_ad", "AH", 1, "Ad Soyad = Ahmet Yılmaz → AH", "Hastalar!B2"),
    R("hasta_bilgileri", "hasta_soyad", "YI", 1, "Ad Soyad = Ahmet Yılmaz → YI", "Hastalar!B2"),
    R("tani_lab", "total_psa", "8.4", 1, "PSA = 8,4 → 8.4", "Hastalar!D2"),
    R("biyopsi", "gleason_primer", "3", 0.9, "Gleason = 3+4 (yapay zekâ ile ayrıştırıldı)", "Hastalar!F2"),
    R("biyopsi", "gleason_sekonder", "4", 0.9, "Gleason = 3+4 (yapay zekâ ile ayrıştırıldı)", "Hastalar!F2"),
  ] },
  { id: "x2", label: "Satır 3 · 2024-0413", mode: "new", idType: null, identifier: "", fields: [
    R("hasta_bilgileri", "hasta_no", "2024-0413", 1, "Hasta No = 2024-0413", "Hastalar!A3"),
    R("hasta_bilgileri", "hasta_ad", "ME", 1, "Ad Soyad → ME", "Hastalar!B3"),
    R("hasta_bilgileri", "hasta_soyad", "DE", 1, "Ad Soyad → DE", "Hastalar!B3"),
    R("hasta_bilgileri", "hasta_dogum_tarihi", "1961-09-02", 1, "Doğum Tarihi = 02.09.1961", "Hastalar!C3"),
    R("tani_lab", "total_psa", "12.6", 1, "PSA = 12,6 → 12.6", "Hastalar!D3"),
    R("hasta_bilgileri", "hasta_yasadigi_sehir", "41", 0.97, "Şehir = Kocaeli", "Hastalar!G3"),
  ] },
  { id: "x3", label: "Satır 4 · 2024-0420", mode: "new", idType: null, identifier: "", fields: [
    R("hasta_bilgileri", "hasta_no", "2024-0420", 1, "Hasta No = 2024-0420", "Hastalar!A4"),
    R("hasta_bilgileri", "hasta_dogum_tarihi", "1949-11-23", 1, "Doğum Tarihi = 23.11.1949", "Hastalar!C4"),
    R("tani_lab", "total_psa", "5.1", 1, "PSA = 5,1 → 5.1", "Hastalar!D4"),
    R("biyopsi", "biyopsi_tarihi", "", 0, "", ""),
    R("biyopsi", "gleason_primer", "3", 0.62, "Gleason = 3+3; biyopsi tarihi boş", "Hastalar!F4", { review: true,
      candidates: [{ value: "3", evidence: "Gleason sütunu 3+3" }] }),
  ] },
];

// ---------- settings ----------
export const RULES = {
  forms: { biyopsi: { prompt_append: "Patoloji raporu varsa radyoloji raporundaki değerleri kullanma.", selection_rule: "latest" } },
  fields: { total_psa: { selection_rule: "latest", max_candidates: 3 }, mr_pirads: { selection_rule: "highest" } },
};

// Central rules set by REDCap administrators in the module (same shape as settings_store.coerce_ai_rules).
export const CENTRAL_RULES = {
  instructions: ["Hiçbir alana T.C. kimlik numarası, telefon numarası ya da açık adres yazma."],
  forms: { tani_lab: { prompt_append: "Yalnızca laboratuvar raporundaki değerleri kullan.", selection_rule: "latest" } },
  fields: {
    hasta_no: { prompt_append: "Bu alan hastane protokol numarasıdır; T.C. kimlik numarası döndürme." },
    hasta_soyad: { exclude: true },
  },
};

export const EXTRA_FIELDS = [
  { form: "hasta_bilgileri", name: "tc_identity", label: "T.C. kimlik numarası (yalnızca eşleştirme için)", type: "text", note: "Yalnızca hastayı mevcut kayıtla eşleştirmek için kullanılır." },
  { form: "tani", name: "aile_oykusu_ozet", label: "Aile öyküsü özeti", type: "textarea", note: "" },
];
