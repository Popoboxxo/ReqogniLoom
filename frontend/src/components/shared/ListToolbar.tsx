/**
 * ARCH-L1-001 ReactFrontend — ListToolbar (shared).
 *
 * req_id: REQ-003 (Skalierbare Listen-Toolbar — Suche/Filter/Sortierung)
 * issue: #2222 (verbindlicher Slot-Vertrag für alle 16 Listenseiten)
 *
 * ── Slot contract (v2) ────────────────────────────────────────────────────
 * Every list page composes its toolbar from the same fixed slots, in this
 * order. A page fills only the slots its domain actually has; an absent slot
 * renders nothing and reserves no height.
 *
 *   [ leading ] [ search ] [ filters ] [ sort ] [ viewMode ] [ actions ]
 *   [ lifecycle ]                                        [ count ]
 *
 *   1. leading        page title / summary block (optional node)
 *   2. search         free-text search input (always)
 *   3. filters        domain filter <select>s; the workflow/lifecycle status
 *                     filter is always the FIRST one and carries
 *                     data-slot="status"
 *   4. sort           sort <select> (when the list is server-sortable)
 *   5. viewMode       list/table/graph switch (optional node)
 *   6. actions        primaryAction → secondaryActions → overflow menu
 *   7. lifecycle      "Show outdated" toggle — INSIDE the toolbar, second row
 *   8. count          result count; only "x von y" while a filter is active
 *
 * Wrapping rule: the toolbar is a single flex column. Row 1 (search + controls
 * + actions) wraps as a unit; `search` and the filter group may each wrap onto
 * their own line, the action group never shrinks below its content width. At
 * ≤1024 px the secondary actions collapse into the `⋯` overflow menu so the
 * toolbar never runs past the viewport.
 *
 * Contract testids (stable, used by the page tests and the matrix guard):
 *   - root:            data-testid="list-toolbar"  (+ legacy `${prefix}-toolbar`)
 *   - each slot:       data-slot="leading|search|status|filters|sort|viewMode|lifecycle|count|actions"
 *   - search input:    `${prefix}-search-input`
 *   - filter select:   `${prefix}-filter-${id}`
 *   - sort select:     `${prefix}-sort-select`
 *   - count:           `${prefix}-count`
 *
 * The component is i18n-agnostic: callers pass translated labels/placeholders
 * so it stays decoupled from any specific namespace. All filtering/sorting
 * itself happens in the caller — this component only owns the controls.
 */

import { useCallback, useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import styles from "./ListToolbar.module.css";

export interface ListToolbarFilterOption {
  value: string;
  label: string;
}

export interface ListToolbarFilter {
  /** Stable id, used for data-testid and React keys. */
  id: string;
  /** Label of the "no filter" option (e.g. "All categories"). */
  allLabel: string;
  /** Current value; empty string = filter inactive. */
  value: string;
  options: ListToolbarFilterOption[];
  onChange: (value: string) => void;
}

export interface ListToolbarSortOption {
  value: string;
  label: string;
}

/**
 * Structured action for the toolbar's action slot. `secondaryActions` collapse
 * into the overflow menu at narrow widths; `primaryAction` stays visible.
 */
export interface ListToolbarAction {
  label: string;
  onClick: () => void;
  testId?: string;
  ariaLabel?: string;
  disabled?: boolean;
  prefixWithPlus?: boolean;
}

export interface ListToolbarProps {
  // ── leading ────────────────────────────────────────────────────────────
  /**
   * Page title / summary block, rendered left of the search input. Routes
   * that render their title in a PageHeader leave this empty.
   */
  leading?: React.ReactNode;

  // ── search ─────────────────────────────────────────────────────────────
  searchValue?: string;
  onSearchChange?: (value: string) => void;
  searchPlaceholder?: string;

  // ── filters / sort ─────────────────────────────────────────────────────
  filters?: ListToolbarFilter[];
  sortValue?: string;
  sortOptions?: ListToolbarSortOption[];
  onSortChange?: (value: string) => void;
  /** Accessible label for the sort dropdown. */
  sortLabel?: string;

  // ── viewMode ───────────────────────────────────────────────────────────
  /** List/table/graph switch, rendered after sort and before the actions. */
  viewMode?: React.ReactNode;

  // ── lifecycle ──────────────────────────────────────────────────────────
  /**
   * "Show outdated" control (<IncludeDeletedToggle>). Rendered on the second
   * row, inside the toolbar — never free-floating above it.
   */
  lifecycle?: React.ReactNode;

  // ── count ──────────────────────────────────────────────────────────────
  /**
   * Preformatted result count (e.g. "12 von 240" while filtered, "240"
   * otherwise). `null` is accepted for routes without a meaningful count.
   */
  countLabel?: string | null;

  // ── actions ────────────────────────────────────────────────────────────
  /** Always-visible primary action (e.g. "New requirement"). */
  primaryAction?: ListToolbarAction;
  /**
   * Secondary actions. Rendered inline on wide viewports and absorbed into
   * the overflow menu at ≤1024 px.
   */
  secondaryActions?: ListToolbarAction[];
  /** Rare actions, always behind the overflow menu. */
  overflowActions?: ListToolbarAction[];
  /**
   * Free-form actions node (legacy API). Rendered at the right end of the
   * toolbar; never collapses into the overflow menu.
   */
  actions?: React.ReactNode;

  /**
   * `compact` tightens the row gap for narrow split-view panels. Page-level
   * toolbars use the default.
   */
  density?: "default" | "compact";

  /** Prefix for data-testid attributes, e.g. "req-list" / "arch-tree". */
  testIdPrefix: string;
}

function ActionButton({
  action,
  variant,
  role,
  onActivate,
}: {
  action: ListToolbarAction;
  variant: "primary" | "secondary" | "ghost";
  role?: "menuitem";
  onActivate?: () => void;
}): JSX.Element {
  return (
    <button
      type="button"
      role={role}
      className={
        variant === "primary" ? "btn-primary" : variant === "ghost" ? "btn-ghost" : "btn-secondary"
      }
      data-testid={action.testId}
      aria-label={action.ariaLabel}
      disabled={action.disabled}
      onClick={() => {
        onActivate?.();
        action.onClick();
      }}
    >
      {action.prefixWithPlus ? `+ ${action.label}` : action.label}
    </button>
  );
}

export function ListToolbar({
  leading,
  searchValue = "",
  onSearchChange,
  searchPlaceholder = "",
  filters,
  sortValue,
  sortOptions,
  onSortChange,
  sortLabel,
  viewMode,
  lifecycle,
  countLabel,
  primaryAction,
  secondaryActions = [],
  overflowActions = [],
  actions,
  density = "default",
  testIdPrefix,
}: ListToolbarProps): JSX.Element {
  const { t } = useTranslation();
  const [menuOpen, setMenuOpen] = useState(false);
  const menuId = useId();
  const containerRef = useRef<HTMLDivElement | null>(null);
  const triggerRef = useRef<HTMLButtonElement | null>(null);

  const closeMenu = useCallback((restoreFocus: boolean) => {
    setMenuOpen(false);
    if (restoreFocus) triggerRef.current?.focus();
  }, []);

  // Same menu rules as <PageHeader>: Escape closes and returns focus, a click
  // outside dismisses without stealing focus. A menu is not modal.
  useEffect(() => {
    if (!menuOpen) return;
    const onKeyDown = (e: KeyboardEvent): void => {
      if (e.key === "Escape") {
        e.stopPropagation();
        closeMenu(true);
      }
    };
    const onPointerDown = (e: MouseEvent): void => {
      if (!containerRef.current?.contains(e.target as Node)) closeMenu(false);
    };
    document.addEventListener("keydown", onKeyDown);
    document.addEventListener("mousedown", onPointerDown);
    return () => {
      document.removeEventListener("keydown", onKeyDown);
      document.removeEventListener("mousedown", onPointerDown);
    };
  }, [menuOpen, closeMenu]);

  const hasFilters = !!(filters && filters.length > 0);
  const hasSort = !!(sortOptions && sortOptions.length > 0 && onSortChange);
  const hasOverflow = secondaryActions.length > 0 || overflowActions.length > 0;
  const hasActions = !!primaryAction || hasOverflow || actions != null;
  const hasMetaRow = countLabel != null || lifecycle != null;

  return (
    <div
      ref={containerRef}
      data-testid="list-toolbar"
      data-toolbar-prefix={testIdPrefix}
      data-toolbar-density={density}
      className={
        density === "compact" ? `${styles.toolbar} ${styles.toolbarCompact}` : styles.toolbar
      }
    >
      {leading != null && (
        <div data-slot="leading" className={styles.leading}>
          {leading}
        </div>
      )}

      <div className={styles.mainRow} data-slot="main">
        <input
          type="search"
          data-slot="search"
          data-testid={`${testIdPrefix}-search-input`}
          value={searchValue}
          onChange={(e) => onSearchChange?.(e.target.value)}
          placeholder={searchPlaceholder}
          // M-1658: an absent placeholder must not leave the search input
          // without an accessible name.
          aria-label={searchPlaceholder || t("listToolbar.searchLabel")}
          className={`${styles.control} ${styles.searchInput}`}
        />

        <div className={styles.controls}>
          {(hasFilters || hasSort) && (
            <div data-slot="filters" className={styles.filtersGroup}>
              {(filters ?? []).map((filter) => (
                <select
                  key={filter.id}
                  data-slot={filter.id === "status" ? "status" : "filter"}
                  data-filter-id={filter.id}
                  data-testid={`${testIdPrefix}-filter-${filter.id}`}
                  value={filter.value}
                  onChange={(e) => filter.onChange(e.target.value)}
                  aria-label={filter.allLabel}
                  className={`${styles.control} ${styles.select} ${styles.selectFlex}`}
                >
                  <option value="">{filter.allLabel}</option>
                  {filter.options.map((opt) => (
                    <option key={opt.value} value={opt.value}>
                      {opt.label}
                    </option>
                  ))}
                </select>
              ))}

              {hasSort && (
                <select
                  data-slot="sort"
                  data-testid={`${testIdPrefix}-sort-select`}
                  value={sortValue ?? ""}
                  onChange={(e) => onSortChange?.(e.target.value)}
                  aria-label={sortLabel ?? "Sort"}
                  className={`${styles.control} ${styles.select} ${styles.selectFlex}`}
                >
                  {sortOptions!.map((opt) => (
                    <option key={opt.value} value={opt.value}>
                      {opt.label}
                    </option>
                  ))}
                </select>
              )}
            </div>
          )}

          {viewMode != null && (
            <div data-slot="viewMode" className={styles.viewMode}>
              {viewMode}
            </div>
          )}

          {hasActions && (
            <div data-slot="actions" className={styles.actionsGroup}>
              {primaryAction && <ActionButton action={primaryAction} variant="primary" />}

              {secondaryActions.length > 0 && (
                <span className={styles.secondaryInline}>
                  {secondaryActions.map((action) => (
                    <ActionButton key={action.label} action={action} variant="secondary" />
                  ))}
                </span>
              )}

              {hasOverflow && (
                <div className={styles.overflow}>
                  <button
                    ref={triggerRef}
                    type="button"
                    className={`btn-secondary ${styles.overflowTrigger}`}
                    data-testid={`${testIdPrefix}-overflow-trigger`}
                    aria-haspopup="menu"
                    aria-expanded={menuOpen}
                    aria-controls={menuOpen ? menuId : undefined}
                    aria-label={t("pageHeader.moreLabel", "Weitere Aktionen anzeigen")}
                    title={t("pageHeader.more", "Weitere Aktionen")}
                    onClick={() => setMenuOpen((open) => !open)}
                  >
                    <span aria-hidden="true">⋯</span>
                  </button>
                  {menuOpen && (
                    <div
                      id={menuId}
                      role="menu"
                      data-testid={`${testIdPrefix}-overflow-menu`}
                      aria-label={t("pageHeader.more", "Weitere Aktionen")}
                      className={styles.menu}
                    >
                      {[...secondaryActions, ...overflowActions].map((action) => (
                        <ActionButton
                          key={`overflow-${action.label}`}
                          action={action}
                          role="menuitem"
                          variant="ghost"
                          onActivate={() => closeMenu(true)}
                        />
                      ))}
                    </div>
                  )}
                </div>
              )}

              {actions != null && <div className={styles.legacyActions}>{actions}</div>}
            </div>
          )}
        </div>
      </div>

      {hasMetaRow && (
        <div className={styles.metaRow}>
          {lifecycle != null && (
            <div data-slot="lifecycle" className={styles.lifecycle}>
              {lifecycle}
            </div>
          )}
          {countLabel != null && (
            <span data-slot="count" data-testid={`${testIdPrefix}-count`} className={styles.count}>
              {countLabel}
            </span>
          )}
        </div>
      )}
    </div>
  );
}

ListToolbar.displayName = "ListToolbar";
