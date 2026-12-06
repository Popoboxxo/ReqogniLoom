/**
 * #2223 — the Q1 preference keys the artifact lists consume.
 *
 * Registered server-side in `auth_tenancy/apps.py`; the client only reads the
 * effective value through `usePreferenceValue`, so a user/workspace/tenant
 * default all resolve the same way and the key never appears as a magic string
 * in a component.
 */
export const PREFERENCE_KEYS = {
  /** Show the "12 of 48" result counter (default: true, opt-out). */
  showResultCounts: "ui.list.show_result_counts",
  /** Show the lifecycle control (default: true, opt-out). */
  showLifecycleControl: "ui.list.show_lifecycle_control",
} as const;
