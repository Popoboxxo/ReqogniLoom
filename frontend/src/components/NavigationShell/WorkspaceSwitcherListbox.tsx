/**
 * WorkspaceSwitcherListbox — filterable, keyboard-drivable workspace picker.
 *
 * leaf_id: COMP-RF-001 (NavigationShell / sidebar workspace switcher)
 * req_id:  REQ-L2-RF-012 (Workspace-Konfigurations-UI + Workspace-Switcher),
 *          issue #2102
 *
 * Why this exists
 * ---------------
 * Issue #2102: the sidebar switcher rendered a flat, unfiltered `ul` of every
 * workspace. With 77 workspaces in a tenant it was unusable — no way to find
 * one by name, no keyboard navigation (the options were plain buttons in the
 * page tab order, so arrow keys did nothing), no Escape-to-close and no focus
 * return to the trigger. This component is the popup body only; the trigger
 * button stays in `SidebarNavigation` (it is the pinned footer control and
 * keeps `data-testid="workspace-switcher"` as the E2E contract).
 *
 * Pattern (APG "Combobox with Listbox Popup", ARIA 1.2 — the same family as
 * `shared/CreateTraceLinkDialog/link-type-listbox.tsx`, which is the accepted
 * pattern in this repo):
 *   - focus lives in the filter `<input role="combobox" aria-autocomplete="list">`
 *     for the whole interaction; DOM focus never moves into the popup, so
 *     typing always filters and the sidebar's focus behaviour is unchanged;
 *   - `aria-expanded="true"` + `aria-controls` point at the listbox, which is
 *     always rendered (an empty listbox is valid; the ID reference never
 *     dangles);
 *   - the visually active row is conveyed through `aria-activedescendant` on
 *     the input; every option carries `tabIndex={-1}` and suppresses the
 *     mousedown focus shift, so a click cannot steal focus from the input;
 *   - options are `role="option"` with `aria-selected` for the *currently
 *     active workspace* — selection (which workspace is live) and the active
 *     cursor (what Enter would pick) are deliberately two different things.
 *
 * Keyboard contract:
 *   ArrowDown / ArrowUp — move the active option, clamped (no wrap)
 *   Home / End          — first / last option
 *   Enter               — select the active option
 *   Escape              — close and return focus to the trigger
 *   Tab                 — close and let the browser move focus onward
 *
 * Recents
 * -------
 * The caller passes `recentIds` (already resolved from the user-level Q1
 * preference `ui.workspace.recent_ids`, see `SidebarNavigation`). They are
 * rendered as one `role="group"` at the top of the same listbox and are
 * deduplicated against the rest of the list — a workspace is an option exactly
 * once, so an index-based `aria-activedescendant` stays unambiguous.
 *
 * Empty states
 * ------------
 * Two distinct ones, both announced: "no workspaces at all" (the caller's
 * existing `workspace-empty-state`) and "filter matched nothing"
 * (`workspace-switcher-no-results`, role="status"). A filter that silently
 * empties the list reads as a defect.
 *
 * Escape is additionally handled by a `window` capture listener, the same
 * trick `link-type-listbox` uses: below the drawer breakpoint the sidebar is a
 * modal drawer whose `useFocusTrap` owns Escape via a `document` capture
 * listener, so a plain React `onKeyDown` would let the drawer swallow the
 * first Escape and close everything instead of just the popup. `window`
 * captures before `document`.
 *
 * The cursor starts on the first row (recents first) rather than on the
 * workspace currently in use: opening the switcher is a "pick another one"
 * gesture, and with 77 entries scrolling the frame to entry #70 would hide the
 * recently-used group that is meant to be the fast path.
 */

import React, { useEffect, useId, useMemo, useRef } from "react";
import { Check } from "lucide-react";
import { useTranslation } from "react-i18next";

import type { Workspace } from "../../types";
// The popover is positioned relative to the sidebar footer wrapper and shares
// its nav-surface tokens, so it reuses the parent's module instead of
// duplicating the token block in a second file (same approach as
// `CreateWorkspaceModal` reusing `shared/FieldHints.module.css`).
import styles from "./SidebarNavigation.module.css";

export interface WorkspaceSwitcherListboxProps {
  /** Every workspace the tenant exposes (already fully paginated). */
  workspaces: Workspace[];
  /** Id of the workspace currently in use. */
  activeWorkspaceId: string;
  /** Most-recently-used workspace ids, newest first (may contain stale ids). */
  recentIds: readonly string[];
  onSelect: (workspace: Workspace) => void;
  /**
   * Closes the popup; `restoreFocus` asks the caller to move focus back to the
   * trigger. The caller owns the trigger ref, so focus return stays in one
   * place (`SidebarNavigation.closeSwitcher`).
   */
  onClose: (options?: { restoreFocus?: boolean }) => void;
}

/** One listbox row after filtering and de-duplication. */
interface WorkspaceRow {
  workspace: Workspace;
  /** True for the first `recentRows.length` entries. */
  isRecent: boolean;
}

export function WorkspaceSwitcherListbox({
  workspaces,
  activeWorkspaceId,
  recentIds,
  onSelect,
  onClose,
}: WorkspaceSwitcherListboxProps): JSX.Element {
  const { t } = useTranslation();
  const baseId = useId();
  const listboxId = `${baseId}-listbox`;
  const rowId = (index: number): string => `${baseId}-option-${index}`;

  const [query, setQuery] = React.useState<string>("");
  const [activeIndex, setActiveIndex] = React.useState<number>(0);
  const inputRef = useRef<HTMLInputElement | null>(null);

  // The filter input owns focus for the whole interaction: opening the popup
  // must land the caret in it (mouse and keyboard opens alike).
  useEffect(() => {
    inputRef.current?.focus();
  }, []);

  /**
   * Escape must dismiss the popup, not the enclosing mobile drawer. Registered
   * on `window` in the capture phase so it runs before the drawer's focus trap
   * on `document` (see the file header). Only Escape is touched.
   */
  useEffect(() => {
    const handleWindowKeyDown = (event: KeyboardEvent): void => {
      if (event.key !== "Escape") return;
      event.preventDefault();
      event.stopPropagation();
      onClose({ restoreFocus: true });
    };
    window.addEventListener("keydown", handleWindowKeyDown, true);
    return () => window.removeEventListener("keydown", handleWindowKeyDown, true);
  }, [onClose]);

  const { recentRows, otherRows, rows } = useMemo(() => {
    const needle = query.trim().toLowerCase();
    const matches = (workspace: Workspace): boolean =>
      needle.length === 0 || workspace.name.toLowerCase().includes(needle);

    // Recent order is the stored order, not the server's. Stale ids (a closed
    // workspace) simply do not match any workspace and drop out.
    const byId = new Map(workspaces.map((workspace) => [workspace.id, workspace]));
    const seen = new Set<string>();
    const recents: WorkspaceRow[] = [];
    for (const id of recentIds) {
      const workspace = byId.get(id);
      if (!workspace || seen.has(id) || !matches(workspace)) continue;
      seen.add(id);
      recents.push({ workspace, isRecent: true });
    }
    const others: WorkspaceRow[] = workspaces
      .filter((workspace) => !seen.has(workspace.id) && matches(workspace))
      .map((workspace) => ({ workspace, isRecent: false }));

    return { recentRows: recents, otherRows: others, rows: [...recents, ...others] };
  }, [workspaces, recentIds, query]);

  const rowCount = rows.length;
  const activeRow = rows[activeIndex];

  // A shorter list (typing) must never leave the cursor past the end.
  useEffect(() => {
    setActiveIndex((previous) => (rowCount === 0 ? 0 : Math.min(previous, rowCount - 1)));
  }, [rowCount]);

  // Keep the active row visible inside the scrolling list (77+ entries).
  useEffect(() => {
    const node = document.getElementById(rowId(activeIndex));
    node?.scrollIntoView?.({ block: "nearest" });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeIndex, rows.length]);

  const close = (restoreFocus: boolean): void => {
    onClose({ restoreFocus });
  };

  const commit = (row: WorkspaceRow | undefined): void => {
    if (!row) return;
    onSelect(row.workspace);
  };

  const handleKeyDown = (event: React.KeyboardEvent<HTMLInputElement>): void => {
    switch (event.key) {
      case "ArrowDown":
        event.preventDefault();
        if (rowCount > 0) setActiveIndex((index) => Math.min(rowCount - 1, index + 1));
        break;
      case "ArrowUp":
        event.preventDefault();
        if (rowCount > 0) setActiveIndex((index) => Math.max(0, index - 1));
        break;
      case "Home":
        if (rowCount > 0) {
          event.preventDefault();
          setActiveIndex(0);
        }
        break;
      case "End":
        if (rowCount > 0) {
          event.preventDefault();
          setActiveIndex(rowCount - 1);
        }
        break;
      case "Enter":
        event.preventDefault();
        commit(activeRow);
        break;
      case "Escape":
        // Defensive fallback: the window-capture listener above normally
        // stops this event before it reaches React. Keeping the case means a
        // host without window listeners still dismisses on Escape.
        event.preventDefault();
        event.stopPropagation();
        close(true);
        break;
      case "Tab":
        // Let the browser move focus onward; only the popup is dismissed.
        close(false);
        break;
      default:
        break;
    }
  };

  /** `index` is the row's position in the flat, de-duplicated list. */
  const renderRow = (row: WorkspaceRow, index: number): JSX.Element => {
    const isActive = row.workspace.id === activeWorkspaceId;
    const isCursor = index === activeIndex;
    // `btn-ghost` is composed in the attribute (not hoisted into a variable):
    // the design-system ratchet scans the tag text for a btn-* class, and a
    // hoisted constant would read as "button without design-system chrome".
    const baseClass = isActive ? styles.workspaceOptionActive : styles.workspaceOption;
    const cursorClass = isCursor ? ` ${styles.workspaceOptionCursor}` : "";

    return (
      <button
        key={row.workspace.id}
        type="button"
        role="option"
        id={rowId(index)}
        aria-selected={isActive}
        tabIndex={-1}
        data-testid="workspace-switcher-option"
        data-workspace-id={row.workspace.id}
        data-workspace-name={row.workspace.name}
        // Keep focus in the filter input: without this the browser would move
        // focus to the clicked button on mousedown, and typing would stop
        // filtering.
        onMouseDown={(event) => event.preventDefault()}
        onMouseEnter={() => setActiveIndex(index)}
        onClick={() => commit(row)}
        className={`btn-ghost ${baseClass}${cursorClass}`}
      >
        <span className={styles.workspaceOptionLabel} title={row.workspace.name}>
          {row.workspace.name}
        </span>
        {isActive && (
          <span aria-hidden="true" className={styles.workspaceOptionCheck}>
            <Check size={14} />
          </span>
        )}
      </button>
    );
  };

  return (
    <div data-testid="workspace-switcher-popover" className={styles.workspacePopover}>
      <input
        ref={inputRef}
        type="text"
        role="combobox"
        data-testid="workspace-switcher-filter"
        className={styles.workspaceFilterInput}
        aria-label={t("nav.workspaceSearchLabel")}
        aria-expanded="true"
        aria-autocomplete="list"
        aria-controls={listboxId}
        aria-activedescendant={activeRow ? rowId(activeIndex) : undefined}
        placeholder={t("nav.workspaceSearchPlaceholder")}
        autoComplete="off"
        spellCheck={false}
        value={query}
        onChange={(event) => {
          setQuery(event.target.value);
          // A new needle invalidates the old cursor position: the first match
          // is the useful default.
          setActiveIndex(0);
        }}
        onKeyDown={handleKeyDown}
      />
      {/* Always in the DOM so `aria-controls` never dangles; an empty listbox
          is valid and the reason is announced next to it. */}
      <div
        role="listbox"
        id={listboxId}
        data-testid="workspace-switcher-listbox"
        aria-label={t("nav.workspaceSwitcher")}
        className={styles.workspaceListbox}
      >
        {recentRows.length > 0 && (
          // Group label lives in `aria-label`; the visual heading is
          // decorative so the listbox contains options only (ARIA 1.2).
          <div role="group" aria-label={t("nav.recentWorkspaces")}>
            <div
              aria-hidden="true"
              data-testid="workspace-switcher-recent-heading"
              className={styles.workspaceSectionHeading}
            >
              {t("nav.recentWorkspaces")}
            </div>
            {recentRows.map((row, index) => renderRow(row, index))}
          </div>
        )}
        {otherRows.map((row, index) => renderRow(row, recentRows.length + index))}
      </div>

      {rowCount === 0 && (
        <div
          role="status"
          data-testid="workspace-switcher-no-results"
          className={styles.workspaceNoResults}
        >
          {t("nav.noWorkspaceMatches")}
        </div>
      )}
    </div>
  );
}

WorkspaceSwitcherListbox.displayName = "WorkspaceSwitcherListbox";
