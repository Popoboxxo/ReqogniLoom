/**
 * ARCH-L1-001 ReactFrontend — i18n initialization.
 *
 * Configures react-i18next with DE/EN language resources (REQ-L1-016).
 *
 * Issue #2229: the initial language is the *last active* one (cached in
 * `localStorage["reqflow_language"]` by `language-cache.ts`), falling back to
 * the browser locale and finally to English. Seeding from `navigator.language`
 * alone made every cold start paint English for 1–3 s before the workspace
 * language arrived from `GET /workspaces/`.
 *
 * The server stays authoritative: `useWorkspaceLanguage` still overrides this
 * value once the workspace is ready — but only when it actually differs, and
 * the override is cached again so the *next* cold start is correct from
 * frame one.
 *
 * TODO(COMP-RF-001): Extend translation keys as features are implemented.
 *   Each missing key in production is a build error (lint rule per ARCH-L1-002).
 */
import i18n from "i18next";
import { initReactI18next } from "react-i18next";
import en from "./locales/en.json";
import de from "./locales/de.json";
import { persistLanguage, readCachedLanguage, resolveInitialLanguage } from "./language-cache";

/** Shape of the dev-only i18next options below (subset of `InitOptions`). */
export interface MissingKeyDiagnostics {
  saveMissing?: boolean;
  missingKeyHandler?: (
    lngs: readonly string[],
    _ns: string,
    key: string
  ) => void;
}

/**
 * FE-005: build the missing-key diagnostics options from an explicit flag.
 *
 * i18next consults `missingKeyHandler` only when `saveMissing` is enabled, so
 * both options are gated together. Kept as a pure factory so the dev/prod
 * branches are testable — Vite inlines `import.meta.env.DEV` at transform time,
 * so a test cannot flip that flag at runtime. The known 19/1223 ratchet
 * baselines stay untouched; source-scan ratchets remain the enforcement path.
 */
export function createMissingKeyDiagnostics(
  isDev: boolean
): MissingKeyDiagnostics {
  if (!isDev) return {};
  return {
    saveMissing: true,
    missingKeyHandler: (
      lngs: readonly string[],
      _ns: string,
      key: string
    ): void => {
      console.warn(
        `[i18n] Missing translation key "${key}" (${lngs.join(", ")})`
      );
    },
  };
}

// #2229: cache first, browser locale only as the first-visit fallback.
const initialLanguage = resolveInitialLanguage(
  readCachedLanguage(),
  typeof navigator !== "undefined" ? navigator.language : undefined
);

i18n
  .use(initReactI18next)
  .init({
    resources: {
      en: { translation: en },
      de: { translation: de },
    },
    lng: initialLanguage,
    fallbackLng: "en",
    interpolation: {
      escapeValue: false, // React already escapes values
    },
    ...createMissingKeyDiagnostics(import.meta.env.DEV),
  });

// WCAG 3.1.1: the document language must match the rendered language even
// before login/workspace resolution. Previously only the post-login shell set
// it, so the login page declared `lang="en"` while rendering German.
const syncDocumentLanguage = (lng: string): void => {
  document.documentElement.lang = lng.startsWith("de") ? "de" : "en";
};
syncDocumentLanguage(i18n.resolvedLanguage ?? i18n.language);
i18n.on("languageChanged", syncDocumentLanguage);

// #2229: persist the effective language on every change so the next cold
// start can seed itself from it (sidebar toggle, /settings radios and the
// workspace restore all funnel through `changeLanguage`).
i18n.on("languageChanged", persistLanguage);

export { i18n };
