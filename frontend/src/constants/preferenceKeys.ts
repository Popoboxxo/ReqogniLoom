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
  /**
   * REQ-219 (#2214): the last view mode per user × workspace × artifact type.
   * Stored as a `str_list` of `<itemType>@<workspaceId>=<modeId>` assignments,
   * so one user-level key carries every page without a key per artifact type.
   */
  viewModeByItemType: "ui.view_mode.by_item_type",
} as const;
