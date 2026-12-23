/**
 * Deterministic i18n lookup for the reaction-rules component tests: resolves
 * keys against the real German locale so assertions can check the exact
 * rendered text (e.g. the visibility hint) rather than raw keys.
 */

import de from "../../../i18n/locales/de.json";

function resolve(key: string): string | null {
  let node: unknown = de;
  for (const part of key.split(".")) {
    if (node === null || typeof node !== "object" || Array.isArray(node)) return null;
    node = (node as Record<string, unknown>)[part];
  }
  return typeof node === "string" ? node : null;
}

export function testTranslation(key: string, options?: unknown): string {
  if (typeof options === "string") return options;
  const value = resolve(key) ?? key;
  if (options && typeof options === "object") {
    return value.replace(/\{\{(\w+)\}\}/g, (_match, name: string) => {
      const replacement = (options as Record<string, unknown>)[name];
      return replacement === undefined || replacement === null ? "" : String(replacement);
    });
  }
  return value;
}
