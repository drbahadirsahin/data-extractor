// The only door between the screens and the program's core.
// Inside the desktop app calls go to Python over the bridge; opened in a plain
// browser (scripts/serve_webui.py) the same calls are answered with sample data.
import { inDesktop, call } from "./bridge.js";
import { mockApi } from "./api-mock.js";

export const desktop = inDesktop();

const desktopApi = {
  session: () => call("session"),
  refreshContext: () => call("refreshContext"),
  dismissIntro: () => call("dismissIntro"),
  setProject: (id) => call("setProject", id),
  setDagSelection: (ids) => call("setDagSelection", ids),

  records: (search) => call("records", search || ""),
  recordsProgress: (ids) => call("recordsProgress", ids),
  record: (id) => call("record", id),
  form: (id, key) => call("form", id, key),
  evaluate: (id, key, values) => call("evaluate", id, key, values),
  saveForm: (id, key, values) => call("saveForm", id, key, values),
  addRepeat: (id, kind, event, form) => call("addRepeat", id, kind, event || "", form || ""),
  discardChanges: (id) => call("discardChanges", id),
  resolveMerge: (id, keepServer) => call("resolveMerge", id, keepServer || []),
  conflict: (id) => call("conflict", id),
  resolveConflict: (id, keepServer, keepLocal) => call("resolveConflict", id, keepServer || [], keepLocal || []),

  // Long jobs: Python adds its own progress/cancel arguments, so send only ours.
  send: (ids) => call("send", ids && ids.length ? ids : null),
  sync: (onProgress) => (onProgress ? call("sync", onProgress) : call("sync")),
  createRecord: (tc, dag) => call("createRecord", tc, dag || null),
  linkIdentity: (id, tc, replace) => call("linkIdentity", id, tc, !!replace),

  // Administrators: bind records to patients from a spreadsheet.
  bulkIdentityAccess: () => call("bulkIdentityAccess"),
  chooseSpreadsheet: () => call("chooseSpreadsheet"),
  identitySheet: (path, sheet) => call("identitySheet", path, sheet || null),
  bulkLinkIdentity: (path, sheet, recordCol, tcCol, skipLinked, onProgress) =>
    call("bulkLinkIdentity", path, sheet || null, recordCol, tcCol, !!skipLinked, onProgress),
  saveBulkReport: () => call("saveBulkReport"),

  // Settings: projects and the app.
  checkConnection: (token, apiUrl) => call("checkConnection", token, apiUrl || null),
  saveConnection: () => call("saveConnection"),
  removeProject: (id) => call("removeProject", id),
  refreshMetadata: () => call("refreshMetadata"),
  appInfo: () => call("appInfo"),
  checkUpdates: () => call("checkUpdates"),
  installUpdate: () => call("installUpdate"),
  openDataFolder: () => call("openDataFolder"),
  openLogFile: () => call("openLogFile"),

  // Settings: the AI service (set in the REDCap module; administrators may try their own here).
  aiStatus: () => call("aiStatus"),
  testModel: (draft) => call("testModel", draft || null),
  aiSaveOverride: (draft) => call("aiSaveOverride", draft),
  aiUseOverride: (on) => call("aiUseOverride", !!on),
  rulesState: () => call("rulesState"),
  saveFormRule: (form, rule) => call("saveFormRule", form, rule || null),
  saveFieldRule: (field, rule) => call("saveFieldRule", field, rule || null),
  saveExtraField: (original, field) => call("saveExtraField", original || null, field),
  removeExtraField: (name) => call("removeExtraField", name),

  // Document import: patients' documents are scanned by the AI service, then reviewed.
  documentsState: () => call("documentsState"),
  chooseDocuments: () => call("chooseDocuments"),
  scanDocuments: (queue, scope, onProgress) => call("scanDocuments", queue, scope, onProgress),
  aiFillState: (id, key) => call("aiFillState", id, key),
  aiFill: ({ record, key, paths, fields, formRule, fieldRules }, onProgress) =>
    call("aiFill", record, key, paths, fields, formRule ?? null, fieldRules || {}, ...(onProgress ? [onProgress] : [])),

  // Excel import, then review and sending of the imported patients.
  chooseExcel: () => call("chooseExcel"),
  excelOpen: (path, sheet) => call("excelOpen", path, sheet || null),
  excelImport: (path, sheet, patientColumn, mappings, useLlmMapping, useLlmValues, onProgress) =>
    call("excelImport", path, sheet || null, patientColumn, mappings, !!useLlmMapping, !!useLlmValues, onProgress),
  reviewState: () => call("reviewState"),
  reviewSetValue: (id, field, value) => call("reviewSetValue", id, field, value),
  reviewApprove: (id, approved) => call("reviewApprove", id, !!approved),
  reviewApproveAll: (approved) => call("reviewApproveAll", !!approved),
  reviewClear: () => call("reviewClear"),
  reviewPrepare: (onProgress) => call("reviewPrepare", onProgress),
  reviewSubmit: (tcs, onProgress) => call("reviewSubmit", tcs || {}, onProgress),
  reviewExport: () => call("reviewExport"),

  openClassic: () => call("openClassic"),
};

export const api = desktop ? desktopApi : mockApi;
