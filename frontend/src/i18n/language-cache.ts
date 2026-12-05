/**
 * ARCH-L1-001 ReactFrontend — client-side language cache (issue #2229).
 *
 * The UI language used to be seeded from `navigator.language` on every cold
 * start and only corrected from `workspace.language` after auth restore +
 * `GET /workspaces/` finished (1–3 s). A German user with an English browser
 * locale saw an English shell first and a German one afterwards — the
 * "language FOUC" measured in #2229.
 *
 * The fix is a tiny cache of the *effective* language: whatever i18next is
 * switched to (sidebar toggle, `/settings` radio, workspace restore) is
 * persisted here, and `i18n/index.ts` seeds `lng` from it before the first
 * render. The server stays authoritative — `useWorkspaceLanguage` still
 * overrides — but the first paint already matches the last active language.
 *
 * Deliberately free of any `react-i18next` import: `hooks/useWorkspaceLanguage`
 * must be able to read/write the cache without pulling the barrel's eager
 * `.use(initReactI18next)` side effect into every component test (see the
 * F-01 note in that hook).
 */
import { safeLocalStorage } from "../utils/safeStorage";

/** Languages this UI actually ships translations for. */
export type SupportedLanguage = "de" | "en";

/**
 * localStorage key for the last active UI language (issue #2229). Follows the
 * existing `reqflow_*` naming convention (`reqflow_workspace_id_last`,
 * `reqflow_inspector_width_*`, ...).
 */
export const LANGUAGE_STORAGE_KEY = "reqflow_language";

const SUPPORTED_LANGUAGES: readonly SupportedLanguage[] = ["de", "en"];

/** Type guard: only the exactly stored `de`/`en` values are honoured. */
function isSupportedLanguage(value: unknown): value is SupportedLanguage {
  return typeof value === "string" && SUPPORTED_LANGUAGES.includes(value as SupportedLanguage);
}

/**
 * Previously cached language, or `null` when the key is absent, storage is
 * unavailable (private browsing) or the stored value is not one we ship.
 * A stale/foreign value is ignored rather than "repaired": the next
 * `languageChanged` overwrites it.
 */
export function readCachedLanguage(): SupportedLanguage | null {
  const raw = safeLocalStorage.getItem(LANGUAGE_STORAGE_KEY);
  return isSupportedLanguage(raw) ? raw : null;
}

/** Persist the now-active language; unsupported values are ignored. */
export function persistLanguage(lng: string | null | undefined): void {
  if (!isSupportedLanguage(lng)) return;
  safeLocalStorage.setItem(LANGUAGE_STORAGE_KEY, lng);
}

/**
 * Map a BCP-47 tag (`de-DE`, `en-US`, ...) onto the shipped languages.
 * Anything that is not German resolves to English, matching the previous
 * `navigator.language.startsWith("de") ? "de" : "en"` behaviour.
 */
export function browserLanguage(
  navigatorLanguage: string | null | undefined
): SupportedLanguage {
  return navigatorLanguage?.toLowerCase().startsWith("de") ? "de" : "en";
}

/**
 * Initial i18next language: cached value first, browser locale as fallback.
 *
 * Exported as a pure function so the precedence is testable without a DOM.
 */
export function resolveInitialLanguage(
  cached: string | null | undefined,
  navigatorLanguage: string | null | undefined
): SupportedLanguage {
  return isSupportedLanguage(cached) ? cached : browserLanguage(navigatorLanguage);
}
