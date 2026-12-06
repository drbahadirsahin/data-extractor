// The only door between the screens and the program's core.
// Inside the desktop app calls go to Python over the bridge; opened in a plain
// browser (scripts/serve_webui.py) the same calls are answered with sample data.
import { inDesktop, call } from "./bridge.js";
import { mockApi } from "./api-mock.js";
import * as D from "./mock-data.js";

export const desktop = inDesktop();

const notYet = async () => {
  const err = new Error("Bu bölüm yeni arayüze henüz taşınmadı. Klasik arayüzden kullanabilirsiniz.");
  err.code = "not_ported";
  throw err;
};

const desktopApi = {
  session: () => call("session"),
  refreshContext: () => call("refreshContext"),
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

  // Not moved to the new interface yet; their screens point to the classic window.
  aiFill: notYet, scan: notYet, testModel: notYet,
};

export const api = desktop ? desktopApi : mockApi;

// Sample content still used by screens that are not connected yet.
export { D as data };
