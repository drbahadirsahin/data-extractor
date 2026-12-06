// Preact + htm in one ES module, no build step, served from the app's own files
// so the interface works without internet access.
export {
  html,
  render,
  useState,
  useEffect,
  useRef,
  useMemo,
  useCallback,
  useReducer,
} from "../vendor/preact-htm.module.js";
