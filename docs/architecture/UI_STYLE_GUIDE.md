# ReqFlow UI Style Guide

> **Scope:** Frontend — React 19 + TypeScript 5.5  
> **Toolchain (from `frontend/package.json`):** `react@^19.2.8`, `react-dom@^19.3.1`,
> `typescript@^5.5.0`, `vite@^8.3.8`, `vitest@^5.1.2`, `eslint@^10.16.0`,
> `eslint-plugin-react-hooks@^7.1.1`, `eslint-plugin-jsx-a11y@^6.10.2`, Node `>=26`.  
> **Derived from:** Analysis of the established Split-View pattern across NeedsEditors,
> RequirementEditors, ArchitectureEditors, and the shared `SplitView` component.  
> **Companion:** `docs/UI_STANDARDS.md` covers the ArtifactInspector (unified right
> sidebar) specifically; this document covers the broader component vocabulary.  
> **Status:** Design specification — implementations MUST follow this contract.

---

## Styling contract (enforced, not illustrative)

Component styles are **CSS Modules** (`<Component>.module.css` / `.module.scss`) plus the
design tokens in `frontend/src/styles/tokens.css`. A static inline style object is a lint
error, not a preference:

- `local/no-static-inline-style` is `"error"` for `src/**/*.{ts,tsx}` (test files
  excluded) — `frontend/eslint.config.js`.
- `local/no-literal-color-in-inline-style` rejects hex/named/functional colour literals
  inside any inline style.

How to read the examples in this document:

- `className={styles.card}` is the pattern. The class names are **illustrative** — every
  component owns its own `*.module.css`; there is no shared class list to reuse.
- The rule reports exactly one AST shape: a JSX `style` attribute whose expression is
  directly an object literal (`style={{ … }}`). A **hoisted constant** referenced by
  identifier (`style={rowStyle}`) is not reported and is the sanctioned hatch for genuinely
  dynamic geometry (drag offsets, computed widths). Never add a new literal object.
- Pre-existing carriers were frozen per file in
  `frontend/eslint-rules/legacy-static-inline-style-files.js`. That list is a ratchet
  ("never add an entry to make a build pass", delete the entry in the PR that migrates the
  file) and is **empty today**, so there is no standing exception to point at.
- Global, non-module classes that ARE shared live in `frontend/src/styles/global.css`:
  `.btn-primary` / `.btn-secondary` / `.btn-danger` / `.btn-ghost` / `.btn-icon`,
  `.btn-sm` / `.btn-lg` / `.btn-tab`, `.field-input` / `.field-select` / `.field-textarea`
  (§9, §4.4).

---

## Table of Contents

1. [Split-View Layout Pattern](#1-split-view-layout-pattern)
2. [ListToolbar Pattern](#2-listtoolbar-pattern)
3. [List Item / Card Pattern](#3-list-item--card-pattern)
4. [Form Pattern](#4-form-pattern)
5. [Error Handling Standards](#5-error-handling-standards)
6. [Confirmation Dialogs](#6-confirmation-dialogs)
7. [Loading States](#7-loading-states)
8. [Status Badges](#8-status-badges)
9. [Action Buttons](#9-action-buttons)
10. [Feedback / Toast Notifications](#10-feedback--toast-notifications)
11. [Design Tokens Reference](#11-design-tokens-reference)

---

## 1. Split-View Layout Pattern

Every artifact mask uses `SplitView` (`frontend/src/components/SplitView/SplitView.tsx`).
It owns **both** panes and the divider: a list/tree on one side, the detail form plus the
ArtifactInspector on the other.

### 1.1 Standard usage

```tsx
<SplitView
  list={<NeedList needs={needs} selectedId={selectedId} onSelect={selectNeed} ... />}
  detail={need ? <NeedArtifactForm need={need} onRefetch={refetch} ... /> : null}
  ratio={[40, 60]}              // INITIAL ratio — only used while no width is stored
  minWidths={[380, 520]}        // CLAMP bounds in px (default; a mask may widen the list)
  moduleType="needs"            // ← REQUIRED: per-module default width + storage key
  detailKey={need?.id ?? null}  // route-driven deep link opens the detail pane on a phone
  treeWidth={treeWidth}         // controlled width seam (useTreeWidth)
  onTreeWidthChange={setTreeWidth}
/>
```

The pre-UI-001 props `leftPanel` / `rightPanel` / `leftMinWidth` /
`leftMaxWidthPercent` / `initialLeftWidth` **no longer exist** — passing them does nothing.
Do not wrap the two panes in a styled `<div>` yourself; `SplitView` provides the pane row,
its scroll surfaces and the resize handle.

`detail={null}` (or `undefined`) collapses the layout to a full-width list — no empty
panel, no width constraint.

### 1.2 `moduleType` is mandatory

Every `SplitView` MUST receive a unique `moduleType`: it selects the per-module default
width and is the only storage key segment. Persistence lives in
`frontend/src/hooks/useTreeWidth.ts`; the single key family is

```
reqflow.splitview.treeWidth.v2.<moduleType>
```

The pre-UI-001 `reqflow_splitview_<moduleType>` keys are gone and never read again.

| Mask               | `moduleType` (as used in the component) |
|--------------------|-----------------------------------------|
| Requirements       | `"requirements"`                        |
| Architecture       | `"architecture"`                        |
| Stakeholder Needs  | `"needs"`                               |
| ADRs               | `"adr"`                                 |
| Risks              | `"risks"`                               |
| Issues             | `"issues"`                              |
| Test Cases         | `"testcases"`                           |
| Goals              | `"goals"`                               |

Default widths per module live in `DEFAULT_TREE_WIDTH_BY_MODULE` (ADR 350 px,
Requirements 424 px, Needs/Risks 380 px, fallback 380 px). Omitting `moduleType` collapses
every mask onto the same default and the same key — a persistent UX bug.

### 1.3 Dimensions

| Constraint          | Value                      |
|---------------------|----------------------------|
| List panel clamp    | `minWidths[0] … effMax` (default `minWidths = [380, 520]`) |
| `effMax`            | `min(70% × contentWidth, contentWidth − minWidths[1] − dividerWidth)`, measured at runtime |
| Detail panel        | fills the remaining space   |
| Divider             | 24 px pointer target, resizes the list by 16 px (Shift: 64 px), Enter / double-click restores the module default |
| Mobile breakpoint   | ≤ 768 px (`--bp-md`) → stacked list/detail with back navigation (`useSplitViewMobileState`) |

After the first resize the stored pixel width is authoritative; `ratio` only seeds the
initial value.

### 1.4 Loading and error state wiring

The container component (e.g. `NeedsEditors`) MUST handle the loading and error states
returned by its data hook before rendering `SplitView`, using the shared `EmptyState`
(`frontend/src/components/shared/EmptyState`) variants rather than hand-rolled markup:

```tsx
const { needs, need, isLoading, error, refresh } = useNeedData(selectedId);

if (isLoading) {
  return <EmptyState variant="loading" label={t('loading')} testId="needs-loading" />;
}

if (error) {
  return (
    <EmptyState
      variant="error"
      title={t('errors.loadFailed')}
      description={error.message}
      onRetry={refresh}
      testId="needs-load-error"
    />
  );
}

return <SplitView ... />;
```

Reference: `Documents.tsx` and `GlossaryView.tsx` are the migrated examples (loading +
error through `EmptyState`). Older routes such as `RequirementEditors.tsx` still hand-roll a
`role="status"` paragraph and a page-level `role="alert"` banner with the component's own
`styles.errorText`; that markup is the pattern being migrated, not the target.

---

## 2. ListToolbar Pattern

All left-panel lists use the shared `ListToolbar` component
(`frontend/src/components/shared/ListToolbar.tsx`). Do not re-implement search/filter
inline — always delegate to `ListToolbar`.

### 2.1 Standard wiring

```tsx
<ListToolbar
  testIdPrefix="need-list"           // used for data-testid attributes in tests
  searchValue={listSearch}
  onSearchChange={setListSearch}
  searchPlaceholder={t('editor.searchPlaceholder', 'Search needs...')}
  filters={[
    {
      id: 'status',
      allLabel: t('editor.allStatuses'),
      value: statusFilter,
      // GH-453: derive the options from the loaded items — never from a
      // hardcoded state list. `buildStatusFilterOptions` returns only states
      // that actually occur (plus the active one) in lifecycle order.
      options: buildStatusFilterOptions(needs, statusFilter, t),
      onChange: setStatusFilter,
    },
  ]}
  sortValue={sortKey}
  sortOptions={[
    { value: 'default', label: t('editor.sortDefault') },
    { value: 'title',   label: t('editor.sortTitleAsc') },
    { value: 'status',  label: t('editor.sortStatus') },
    { value: 'updated', label: t('editor.sortUpdatedDesc') },
  ]}
  onSortChange={val => setSortKey(val as SortKey)}
  sortLabel={t('editor.sortLabel')}
  countLabel={
    hasActiveListControls
      ? t('editor.filteredCount', { shown: visible.length, total: all.length })
      : null
  }
/>
```

### 2.2 Create button placement

The "+ New" action is the **primary action of the page header** (`PageHeader.primaryAction`,
`frontend/src/components/shared/PageHeader.tsx`) — or of `ListToolbar.primaryAction` on a
route without a page header. It is not a separate button rendered below the toolbar.

```tsx
<PageHeader
  title={t('nav.needs')}
  summary={needsSummary}
  primaryAction={{
    label: t('needs.newNeed'),
    prefixWithPlus: true,
    ariaLabel: t('needs.openCreateFormLabel'),   // distinct from the empty-state action
    onClick: openCreate,
    disabled: showCreate,                        // one form at a time
    testId: 'create-need-btn',
    triggerRef: createTriggerRef,                // focus returns here when the dialog closes
  }}
/>
```

`testId` stays `create-<entity>-btn` (the E2E contract).

### 2.3 Filter design

- **Maximum 2 filter dropdowns** in the filter row. Additional filters should use an
  "Advanced filters" popover (not yet implemented — design TBD).
- Each filter has an "All …" first option with `value=""` so the filter can be cleared.
- Active filter state is shown via the `countLabel` ("12 of 240 shown").

---

## 3. List Item / Card Pattern

### 3.1 Structure

Each list item is an `<li className={styles.item}>` inside a `styles.list` (`<ul>`) whose
module rule sets `list-style: none; padding: 0; margin: 0`. The card is a clickable area
that navigates to the detail view.

```tsx
// NeedList.module.css — the class names are illustrative, the module is per component.
// .list { list-style: none; padding: 0; margin: 0; }
// .item { background: var(--color-surface); border-left: 3px solid transparent; … }
// .itemActive { background: var(--color-card-active-bg); border-left-color: var(--color-primary); }

<li
  className={isActive ? `${styles.item} ${styles.itemActive}` : styles.item}
  onMouseEnter={() => setHoveredId(item.id)}
  onMouseLeave={() => setHoveredId(null)}
>
  <a
    className={styles.itemLink}
    href={`/needs/${item.id}`}
    onClick={(e) => { e.preventDefault(); navigate(`/needs/${item.id}`); }}
  >
    <span className={styles.itemTitle}>{item.title}</span>
    <div className={styles.itemMeta}>
      {item.uid && <span className={styles.uid}>{item.uid}</span>}
      <StatusBadge status={item.status} />
    </div>
  </a>
</li>
```

### 3.2 Card styles

Hover and active state are **CSS**, not a style object:

```css
/* <Component>.module.css */
.item {
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  padding: var(--space-3) var(--space-4);
  margin-bottom: var(--space-2);
  border-left: 3px solid transparent;
  border-radius: var(--radius-md);
  background: var(--color-surface);
  box-shadow: var(--shadow-sm);
  cursor: pointer;
  transition: var(--transition-fast);
  overflow-wrap: anywhere;
}
.item:hover {
  background: var(--color-surface-raised);
  box-shadow: var(--shadow-card);
}
/* Selected row: the app-wide active-card token, not a literal tint. */
.itemActive {
  background: var(--color-card-active-bg);
  border-left-color: var(--color-primary);
}
```

**DO NOT** use a hardcoded hex or `rgba()` literals (they break the other themes) — and do
not put the tint in an inline style at all: `local/no-literal-color-in-inline-style` rejects
the colour, `local/no-static-inline-style` rejects the object. `--color-card-active-bg` is
the theme-aware selection token (`frontend/src/utils/statusBadge.ts` exports it as
`ACTIVE_CARD_STYLE` for the few call sites that still need a dynamic background).

### 3.3 UID style

```css
.uid {
  font-family: var(--font-mono);
  font-size: var(--font-size-xs);   /* 0.75 rem / 12 px */
  color: var(--color-text-muted);
}
```

`--font-size-xs` is defined in `tokens.css` (0.75 rem / 12 px) — reference the token, never
the literal. Prefer the shared `<IdChip>` (`frontend/src/components/shared/IdChip`) over a
hand-built UID span.

### 3.4 Hierarchy / indentation

When the data model has a `parent_id` field (Requirements, StakeholderNeeds), children are
indented **by the renderer**, not by an inline offset: the tree renders one node component
per level and the node applies `.node` / `.nodeIndented`
(`RequirementTreeNode.tsx` / `RequirementTreeNode.module.css`, issue #416). `data-depth`
carries the level for tests and diagnostics, `MAX_DEPTH` bounds the recursion.

```css
/* <Node>.module.css */
.node { margin-left: 0; }
.nodeIndented { margin-left: var(--space-5); }
```

If a flat list ever needs a per-row depth offset instead of nesting, pass it as a **hoisted**
style object (see the styling contract at the top of this document) — a literal object in
the attribute is a lint error:

```tsx
const depthStyle = { "--row-depth": depth } as CSSProperties;
<li className={styles.item} style={depthStyle}>…</li>
```

```css
.item { padding-inline-start: calc(var(--row-depth, 0) * var(--space-4)); }
```

### 3.5 Empty states

Use the shared `EmptyState` (`frontend/src/components/shared/EmptyState`), which owns the
`role`, the spacing and the reset action:

```tsx
// No items at all
{items.length === 0 && (
  <EmptyState
    variant="empty"
    title={t('editor.empty', 'No items available.')}
    description={t('editor.emptyHint')}
    actions={[{ label: t('actions.create'), onClick: openCreate, testId: 'needs-empty-create' }]}
    testId="needs-empty"
  />
)}

// Items exist but none match the current filter
{items.length > 0 && visible.length === 0 && (
  <EmptyState
    variant="no-match"
    onResetFilters={resetFilters}
    resetFiltersLabel={t('editor.resetFilters')}
    testId="needs-list-no-matches"
  />
)}
```

`data-testid="<entity>-list-no-matches"` is part of the E2E contract — keep it.

---

## 4. Form Pattern

### 4.1 Field order (standard)

1. **Header bar** — UID (monospace, muted), status badge (read-only display), version badge, action buttons (Save, Delete)
2. **Section: General Information** — Title (required, with asterisk), Description (MarkdownPreview)
3. **Section: Classification & Properties** — grid of dropdowns (Category, Status/WorkflowState, Type, etc.)
4. **Section: Change Control** (extended preset only) — Change Reason textarea
5. **Inline error message** (`<p role="alert">`) — rendered directly above the action buttons when save fails
6. **Action buttons** — Save (primary), secondary actions (View Diff, etc.)
7. **TraceLink / Derive panel** — below the main form fields

The action buttons MUST also appear in the **form header** for long forms (so the user
does not need to scroll to save). The header placement is primary; the footer placement
is secondary.

### 4.2 Required fields

Mark required fields with a `<span className={styles.requiredMark}>*</span>` in the label
(§4.4) **and** `required` / `aria-required="true"` on the control. Validate client-side
before the API call:

```tsx
const validateForm = (): string | null => {
  if (!title.trim()) return t('editor.titleRequired');
  // ... additional rules
  return null;
};

const handleSave = async () => {
  const err = validateForm();
  if (err) { setSaveError(err); return; }
  // ...
};
```

### 4.3 Label-to-input association

Every label MUST use `htmlFor` paired with a matching `id` on the input. This is
required for accessibility.

```tsx
<label htmlFor="need-title" className={styles.label}>
  {t('editor.title')} <span className={styles.requiredMark}>*</span>
</label>
<input
  id="need-title"
  data-testid="need-title"
  className="field-input"
  value={title}
  onChange={...}
  required
  aria-required="true"
/>
```

### 4.4 Standard field and label styling

Do **not** define a local `inputStyle`/`labelStyle` object. The global field standard in
`frontend/src/styles/global.css` owns the geometry (`--control-border-width`,
`--control-font-size`, `--radius-btn`, `--space-*`) and is opt-in by class:

| Element            | Class                                   |
|--------------------|------------------------------------------|
| `<input>`          | `field-input`                            |
| `<select>`         | `field-select`                           |
| `<textarea>`       | `field-textarea`                         |

```css
/* <Component>.module.css — label + required marker only */
.label {
  display: block;
  margin-bottom: var(--space-1);
  font-weight: var(--weight-medium);
  color: var(--color-text);
}
.requiredMark {
  color: var(--color-danger-text);   /* AA-safe text token, not --color-danger */
}
```

`--color-danger` is a border/icon accent; as *text* it misses WCAG AA on several themes.
Text uses `--color-danger-text` (`tokens.css`, enforced by `src/test/theme-contrast.test.ts`).

### 4.5 Status field

Status is **workflow-owned**, not a free-form form field: the editable control is the
shared `<WorkflowStatusEditor>` (`frontend/src/components/WorkflowStatusEditor`), rendered
by `ArtifactForm` for every attribute whose definition carries `editable: "workflow"`
(`renderAttribute.tsx`). It offers exactly the transitions the workspace allows
(`useAllowedTransitions` → `api/workflow-transitions`), so it can never offer a state the
state machine rejects. The status badge in the header stays read-only.

```tsx
<WorkflowStatusEditor
  artifactType="Requirement"
  artifactId={item.id}
  currentStatus={item.status}
  onTransitionComplete={(next) => onRefetch(next)}
/>
```

Do **not** hand-build a `<select>` of state names: the option list differs per entity type
and per workspace, and `WORKFLOW_STATES` — the one hardcoded Title-Case array this guide
used to recommend — was removed because it matched no entity exactly (GH-453). Labels come
from `getWorkflowStatusLabel` (`frontend/src/utils/workflowStatus.ts`), so a raw value such
as `in_review` never becomes visible text.

### 4.6 Form container

```css
/* <Component>.module.css */
.formPanel {
  flex: 1;
  padding: var(--space-6);
  border-radius: var(--radius-lg);
  background: var(--color-surface);
  box-shadow: var(--shadow-card);
}
```

```tsx
<div className={styles.formPanel}>
  {/* Header, Sections, Error, Buttons */}
</div>
```

---

## 5. Error Handling Standards

### Hard rule: NEVER use `alert()` or `window.alert()`

`alert()` blocks the browser's event loop, cannot be styled, breaks in CSP-strict
and embedded environments, and cannot be dismissed programmatically. Replace every
occurrence with inline error state.

### 5.1 Inline save error (standard pattern)

```tsx
// State
const [saveError, setSaveError] = useState<string | null>(null);

// In handleSave catch block
} catch (err: unknown) {
  const msg = (err as { error?: { message?: string } })?.error?.message ?? String(err);
  setSaveError(msg);
} finally {
  setIsSaving(false);
}

// In JSX — render directly above the action buttons
{saveError && (
  <p role="alert" className={styles.formError}>{saveError}</p>
)}
```

```css
/* <Component>.module.css */
.formError {
  margin-bottom: var(--space-4);
  font-size: var(--font-size-sm);
  color: var(--color-danger-text);   /* AA-safe text token (§4.4) */
}
```

Reference: `frontend/src/components/shared/ArtifactForm/ArtifactFormActions.tsx` renders the
inline save/transition error with `role="alert"` directly above the action row of the
definition-driven form this guide's §4 describes.

### 5.2 Inline create error

In the inline create form (e.g. `NeedList`), the create error belongs inside the
create form panel, rendered below the input:

```tsx
{createError && (
  <p role="alert" className={styles.createError}>{createError}</p>
)}
```

```css
.createError { margin: 0; font-size: var(--font-size-sm); color: var(--color-danger-text); }
```

The error state lives in the container component (e.g. `NeedsEditors`) and is passed
down as a prop to the list component. Clear the error when the form is closed.

### 5.3 Load error (page-level)

A failed initial load uses the shared `EmptyState` error variant — it owns the `role`,
the retry button and the layout:

```tsx
if (error) {
  return (
    <EmptyState
      variant="error"
      title={t('errors.loadFailed')}
      description={error instanceof Error ? error.message : String(error)}
      onRetry={refresh}
      retryLabel={t('actions.reload')}
      testId="need-load-error"
    />
  );
}
```

### 5.4 Error clearing

Clear the save error when:
- The user starts editing any field (clear on first change after an error)
- The form is reset / a new item is selected

---

## 6. Confirmation Dialogs

### Hard rule: NEVER use `window.confirm()`

`window.confirm()` has the same blocking/styling problems as `alert()`. All delete
confirmations use an inline confirmation pattern.

### 6.1 Inline confirmation pattern (preferred)

Replace the delete button with a two-step confirmation rendered inline:

```tsx
const [confirmDelete, setConfirmDelete] = useState(false);

// In JSX — header action area
{!confirmDelete ? (
  <button
    className="btn-danger"
    onClick={() => setConfirmDelete(true)}
  >
    {t('actions.delete')}
  </button>
) : (
  <div className={styles.confirmRow}>
    <span className={styles.confirmPrompt}>
      {t('actions.deleteConfirmPrompt', 'Delete?')}
    </span>
    <button className="btn-danger" onClick={handleDelete} disabled={isDeleting}>
      {isDeleting ? t('actions.deleting') : t('actions.confirmDelete', 'Yes, delete')}
    </button>
    <button className="btn-ghost" onClick={() => setConfirmDelete(false)}>
      {t('actions.cancel')}
    </button>
  </div>
)}
```

```css
/* <Component>.module.css */
.confirmRow { display: flex; align-items: center; gap: var(--space-2); }
.confirmPrompt { font-size: var(--font-size-sm); color: var(--color-text-muted); }
```

### 6.2 When to use a modal

For destructive operations that affect **multiple items** (bulk delete, clear baseline) use
the shared `Dialog` (`frontend/src/components/shared/Dialog`) — never a hand-built modal.
It owns the focus trap (`useFocusTrap`), `role="dialog"` + `aria-modal`, the close button,
the optional `footer`, and focus return through `triggerRef`:

```tsx
<Dialog
  title={t('bulkDelete.title')}
  onClose={() => setOpen(false)}
  footer={<button className="btn-danger" onClick={handleBulkDelete}>{t('actions.confirmDelete')}</button>}
  size="sm"
  testId="bulk-delete-dialog"
  triggerRef={deleteTriggerRef}
>
  {t('bulkDelete.body', { count: selected.length })}
</Dialog>
```

For single-item deletes, the inline pattern (§6.1) stays preferred. `aria-modal` without
`role="dialog"` on the same element is an ESLint error (`no-restricted-syntax`), which is
why every modal goes through `Dialog`.

### 6.3 Delete error handling

A failed delete MUST display an error, never silently fail:

```tsx
const handleDelete = async () => {
  setIsDeleting(true);
  try {
    await api.delete(item.id);
    onDeleted();
  } catch (err: unknown) {
    const msg = (err as { error?: { message?: string } })?.error?.message ?? t('actions.deleteFailed');
    setDeleteError(msg);
    setConfirmDelete(false);  // reset to normal state
  } finally {
    setIsDeleting(false);
  }
};
```

---

## 7. Loading States

### 7.1 Page-level loading (initial data fetch)

```tsx
if (isLoading) {
  return <EmptyState variant="loading" label={t('loading')} testId="needs-loading" />;
}
```

`EmptyState` owns the `role="status"` region, so no hand-written `<p role="status">` and no
inline padding. For a richer experience a skeleton screen is preferred (§7.3).

### 7.2 Button loading state

When a mutation (save, create, delete) is in flight, the triggering button MUST show
a loading label and be `disabled`:

```tsx
<button className="btn-primary" onClick={handleSave} disabled={isSaving}>
  {isSaving ? t('actions.saving') : t('actions.save')}
</button>
```

All other action buttons in the same area SHOULD also be disabled while a mutation
is in flight to prevent concurrent submits.

### 7.3 Skeleton / spinner (future standard)

When a skeleton screen component is available, use it for list loading to avoid
layout shift. Until then, the `role="status"` text message is acceptable for the
initial load. **Never** show a blank screen with no loading indicator.

### 7.4 Async task status

For long-running backend tasks (e.g. AI-driven requirement derivation), do NOT use
`setTimeout` to fake completion. Instead:

1. Show an in-progress label with a spinner (`isDeriving` state).
2. Poll the task endpoint or use a WebSocket event.
3. On confirmed completion, show the success state (see §10 for notification pattern).

Hardcoded timeouts that pretend an async task succeeded are a blocking bug.

---

## 8. Status Badges

Status badge styling is **not** implemented per list anymore. There is exactly one
component and one variant map:

| Piece | Location | Role |
|-------|----------|------|
| `<StatusBadge status testId? label? badgeVariant?>` | `frontend/src/components/shared/StatusBadge.tsx` | the component every list and detail view renders |
| `<Badge variant? testId? dataStatus? title? ariaLabel?>` | `frontend/src/components/shared/Badge.tsx` | the shared primitive (geometry + colour channel) |
| `resolveBadgeVariant(status, badgeVariant?)` | `frontend/src/utils/statusBadge.ts` | status → variant |
| `getBadgeVariantStyle(variant)` | `frontend/src/utils/statusBadge.ts` | variant → token pair (the single colour map) |

```tsx
<StatusBadge status={item.status} testId="need-status-badge" />
```

The visible text is the **translated** workflow label (`getWorkflowStatusLabel`, #2116);
the raw state travels as `data-status`, so assert on `data-status` and never on the
rendered string.

### 8.1 The five variants

`getBadgeVariantStyle` maps a variant to one token pair and nothing else — a status must
render identically in every list and detail view:

| Variant   | Background token              | Text token                   | States (see `STATUS_VARIANT_MAP`) |
|-----------|-------------------------------|------------------------------|-----------------------------------|
| `success` | `--color-badge-success-bg`    | `--color-badge-success-text` | approved, active, done, passed, resolved, implemented, verified, mitigated, freigegeben |
| `info`    | `--color-badge-info-bg`       | `--color-badge-info-text`    | proposed, review, in_review, in_progress, monitored, submitted, under_review, ready |
| `warning` | `--color-badge-warning-bg`    | `--color-badge-warning-text` | suspect, partial, outdated, archived, archiviert, blocked, skipped |
| `danger`  | `--color-badge-danger-bg`     | `--color-badge-danger-text`  | rejected, deprecated, failed, wontfix, superseded |
| `neutral` | `--color-badge-neutral-bg`    | `--color-badge-neutral-text` | draft, entwurf, open, identified, accepted, closed, not_run, *unknown* |

Do **not** add a per-domain colour table: `components/Goals/goal-workflow.ts` uses the
variant as a semantic classifier, so a second table would silently reclassify workflow
states. Domain colouring goes through the explicit `badgeVariant` argument at the call site.

### 8.2 Tokens

All badge tokens already exist in `tokens.css` for every theme (dark, light, bauhaus,
nordic, sepia) — there is nothing to add:

```
--color-badge-{success,info,warning,danger,neutral}-bg
--color-badge-{success,info,warning,danger,neutral}-text
```

**DO NOT** hardcode hex values or a literal `color: 'white'` in a badge — both break
themes, and both are lint errors. Text on a solid semantic fill uses the
`--color-on-*` tokens (§11.1).

### 8.3 Geometry

Badge geometry (box model, radius, font size) comes from `BADGE_BASE_STYLE`
(`frontend/src/utils/badgeBase.ts`), shared with `<VersionBadge>` and `<LevelBadge>`, so
every badge in one row is the same physical size. Do not re-declare radius or font size at
a call site.

### 8.4 Level and type chips

`<LevelBadge>` (`frontend/src/components/shared/LevelBadge.tsx`) is deliberately
**neutral**: a level (L0–L4) is not a state, and a coloured level chip reads as an approval
to anyone who learned the status palette. Requirement types (`StReq`, `SyReq`, `SWReq`,
`HWReq`) are rendered as translated labels through `frontend/src/utils/enumLabels.ts`
(`reqType.*`), not as coloured badges.

---

## 9. Action Buttons

ReqFlow uses CSS class-based buttons defined in `frontend/src/styles/global.css`.
Use these classes — do not recreate button styles with inline styles.

### 9.1 Button hierarchy

| Class          | Use case                                      | Colour                        |
|----------------|-----------------------------------------------|-------------------------------|
| `btn-primary`  | Primary confirm action (Save, Create, Submit) | `--color-primary` fill, `--color-on-primary` label |
| `btn-secondary`| Secondary action (View Diff, CSV Import)      | bordered, no fill             |
| `btn-danger`   | Irreversible destructive action (Delete)      | `--color-danger` border, `--color-danger-text` label, fills on hover |
| `btn-ghost`    | Cancel, dismiss, low-emphasis action          | no border, subtle             |
| `btn-icon`     | Icon-only control (§9.4)                      | square `--btn-h-md`, `--color-text-muted` |

### 9.2 Button placement in forms

```
[header area]    [Delete btn-danger]  [Save btn-primary]
[footer area]    [Save btn-primary]   [Secondary btn-secondary]
```

- The **Delete** button is always to the **left** of the Save button.
- The **Save** button is always the **rightmost** primary action.
- On mobile (< 768 px), stack buttons vertically, full width.

### 9.3 Disabled state

- Disabled buttons render at `opacity: 0.55` with `cursor: not-allowed` — the shared
  rules in `global.css` own that, so never restate it.
- Add a `title` tooltip to disabled buttons explaining why they are disabled when the
  reason is not self-evident.

### 9.4 Icon-only buttons

Icon-only controls use the shared `.btn-icon` class (`global.css`, issue #1099): square,
`--btn-h-md` (36 px, clearing WCAG 2.2 SC 2.5.8's 24 px minimum), `--radius-btn`,
colour + hover/active feedback included. Do **not** build one with an inline style.

```tsx
<button
  type="button"
  className="btn-icon"
  data-testid="need-delete-btn"
  aria-label={t('actions.delete')}   // accessible name is part of the contract
  title={t('actions.delete')}
  onClick={(e) => { e.stopPropagation(); onDelete(item.id); }}
>
  <Trash2 size={16} aria-hidden="true" />
</button>
```

An icon-only button has no text content, so it MUST carry an accessible name
(`aria-label`, `aria-labelledby` or a visually-hidden label) plus a `title` when the
meaning is not obvious. The icon itself is 16–20 px in `currentColor` — never an emoji.

---

## 10. Feedback / Toast Notifications

A shared transient-notification primitive **exists**: `useToast()` +
`<Toast>` in `frontend/src/components/shared/Toast/`. Errors still prefer the inline
pattern (§5) because they must stay on screen; the toast is for confirmations.

### 10.1 `useToast()` + `<Toast>` (the standard)

`useToast` owns the timer and its cleanup (UI-51); `<Toast>` owns the rendering and the
accessibility behaviour (A11Y-10). Every toast lives in the view that raised it — this is
deliberately **not** a global notification centre, so there is no provider, no portal and
no prop-drilling contract to satisfy.

```tsx
import { useToast } from '../shared/Toast/useToast';
import { Toast } from '../shared/Toast/Toast';

const toast = useToast();                       // { message, show, clear, pause, resume }

// after a successful mutation
toast.show(t('adr.created'));

// when a modal opens and the page toast must not linger
toast.clear();

<Toast controller={toast} testId="adr-create-toast" className={styles.toast} role="status" />
```

Contract, as implemented:

| Piece | Behaviour |
|-------|-----------|
| `TOAST_DISMISS_MS` | `3000` ms canonical auto-dismiss delay (three of the four replaced page-local implementations already used it) |
| `show(message)` | shows the message and (re)starts the timer; a new message cancels the pending one |
| `clear()` | hides the message and cancels the pending timer |
| `pause()` / `resume()` | WCAG 2.2 SC 2.2.1 "Timing Adjustable": `Toast` pauses on `mouseenter`/`focus` and resumes with the remaining time on `mouseleave`/`blur`, so a reader is never raced by the dismiss |
| visible text | `controller.message`; the component owns no i18n keys |
| dismiss control | a `btn btn-icon` button with `data-testid="<testId>-dismiss"` and `aria-label={t('banners.dismiss')}`; `.btn-icon` gives it the 36 px square target, clearing SC 2.5.8's 24 px minimum |
| `role` | `"status"` (default) or `"alert"`; the role sits on the toast wrapper, not on the inner text |
| `testId` | required, and kept byte-identical to the previous page-local testid so E2E assertions survive the migration |
| `className` | optional, for the consumer's own surface/spacing class — the module only guarantees the message/dismiss row |

Do not re-implement a page-local `useState<string | null>` + `window.setTimeout` toast: the
uncleaned timers and the three different delays were exactly the finding behind UI-51.

### 10.2 Inline status instead of a toast

Long-running work stays inline: show the progress next to the triggering control (and see
§7.4 — never fake completion with `setTimeout`). A toast is for the *result* of a completed
action, not for the fact that one started.

```tsx
{derivationStatus && (
  <p
    role="status"
    className={derivationStatus.isError ? styles.statusError : styles.statusMuted}
  >
    {derivationStatus.message}
  </p>
)}
```

```css
/* <Component>.module.css */
.statusMuted { margin-top: var(--space-2); font-size: var(--font-size-sm); color: var(--color-text-muted); }
.statusError { margin-top: var(--space-2); font-size: var(--font-size-sm); color: var(--color-danger-text); }
```

### 10.3 Success feedback

A successful save needs a one-line confirmation. Use `toast.show(...)` (§10.1) — the ADR
create flow (`AdrEditors`, `adr-create-toast`) is the reference call site. **Never**
`alert('Saved!')`: `alert()` is forbidden outright (§5).

---

## 11. Design Tokens Reference

All tokens are defined in `frontend/src/styles/tokens.css`. Dark is the default theme and
lives on bare `:root` (so it also applies before `ThemeContext` writes `data-theme`). The
other themes are `:root[data-theme="light"]`, `"bauhaus"`, `"nordic"` (plus
`[data-theme-mode="light"]`) and `"sepia"`.

Tokens are two-layered: `--palette-*` primitives, then semantic names that map onto them.
**Always reference the semantic token** below — never a palette primitive, never a hex
literal.

### 11.1 Colors (semantic → primitive, dark default)

| Token                        | Maps to (dark)              | Usage                                   |
|------------------------------|-----------------------------|-----------------------------------------|
| `--color-primary`            | `--palette-indigo-600`      | primary **fill** (white text on it)     |
| `--color-primary-text`       | `--palette-indigo-400`      | primary **as text** (AA on surface)     |
| `--color-primary-dark`       | `--palette-indigo-700`      | hover for primary fills                 |
| `--color-surface`            | `--palette-slate-900`       | page background                         |
| `--color-surface-raised`     | `--palette-slate-800`       | elevated card, form header              |
| `--color-card-active-bg`     | `--palette-indigo-500-a15`  | selected list row / active card         |
| `--color-border`             | `--palette-slate-700`       | input borders, dividers                 |
| `--color-border-hover`       | `--palette-slate-600`       | hover for borders                       |
| `--color-text`               | `--palette-slate-50`        | primary text                            |
| `--color-text-muted`         | `--palette-slate-400`       | secondary text, labels                  |
| `--color-success`            | `--palette-emerald-500`     | success **fill/accent**                 |
| `--color-warning`            | `--palette-amber-500`       | warning **fill/accent**                 |
| `--color-warning-text`       | `--palette-amber-500`       | warning **as text** (AA)                |
| `--color-danger`             | `--palette-red-500`         | error **border/icon accent**            |
| `--color-danger-text`        | `--palette-red-300`         | error **as text** (AA on both surfaces) |
| `--color-danger-dark`        | `--palette-red-600`         | danger hover/active                     |
| `--color-focus`              | `--palette-indigo-400`      | focus ring                              |
| `--color-on-primary`         | `--palette-white`           | text on a solid primary fill            |
| `--color-on-success`         | `--palette-black`           | text on a solid success fill            |
| `--color-on-warning`         | `--palette-black`           | text on a solid warning fill            |
| `--color-on-danger`          | `--palette-black`           | text on a solid danger fill             |

Two rules follow from the contrast work (#1258/#1280, enforced by
`src/test/theme-contrast.test.ts`):

- `--color-primary`, `--color-danger` and `--color-warning` are tuned as **fills and
  accents**. As *text* they miss WCAG AA in at least one theme — use the matching
  `*-text` token.
- Text on a solid semantic background uses the `--color-on-*` token, never `white`: on
  dark's `--color-success` / `--color-warning` / `--color-danger`, white measures
  2.54:1 / 2.15:1 / 3.76:1 while black measures 8.29:1 / 9.78:1 / 5.58:1.

Badge colours are covered in §8.2.


### 11.2 Spacing (4 px scale)

| Token        | Value    |
|--------------|----------|
| `--space-1`  | 0.25 rem |
| `--space-2`  | 0.5 rem  |
| `--space-3`  | 0.75 rem |
| `--space-4`  | 1 rem    |
| `--space-5`  | 1.25 rem |
| `--space-6`  | 1.5 rem  |
| `--space-8`  | 2 rem    |

There is no `--space-7`: the scale skips from `--space-6` to `--space-8`.

### 11.3 Typography

| Token               | Value                                                    |
|---------------------|----------------------------------------------------------|
| `--font-sans`       | `"IBM Plex Sans", system-ui, -apple-system, sans-serif`   |
| `--font-mono`       | `"IBM Plex Mono", ui-monospace, "SFMono-Regular", Menlo, Consolas, monospace` |
| `--font-cond`       | `"IBM Plex Sans Condensed", "IBM Plex Sans", system-ui, sans-serif` |
| `--font-size-xs`    | 0.75 rem (12 px)                                         |
| `--font-size-sm`    | 0.875 rem (14 px)                                        |
| `--font-size-base`  | 1 rem (16 px)                                            |
| `--font-size-md`    | 1.0625 rem (17 px)                                       |
| `--font-size-lg`    | 1.125 rem (18 px)                                        |
| `--font-size-xl`    | 1.25 rem (20 px)                                         |
| `--font-size-2xl`   | 1.5 rem (24 px)                                          |
| `--font-size-3xl`   | 1.875 rem (30 px) — the single `<h1>` of a `PageHeader`  |

`--font-size-xs` **is** defined — use `var(--font-size-xs)` for 12 px text (UID badges,
captions, meta lines), not the literal `0.75rem`. The same block carries the typographic
rhythm (`--leading-tight/normal/relaxed`, `--tracking-*`, `--measure`) and the weight scale
(`--weight-regular` 400, `--weight-medium` 500, `--weight-semibold` 600).

### 11.4 Borders, radii, shadows and control geometry

| Token                  | Value                                                   |
|------------------------|---------------------------------------------------------|
| `--radius-sm`          | 6 px                                                    |
| `--radius-md`          | 12 px                                                   |
| `--radius-btn`         | `var(--radius-sm)` — the one button radius              |
| `--radius-lg`          | 16 px                                                   |
| `--radius-full`        | 9999 px (pills, badges)                                 |
| `--shadow-sm`          | subtle box shadow for list items                        |
| `--shadow-md`          | medium elevation                                        |
| `--shadow-card`        | heavier shadow for form panels and hovered/active cards |
| `--shadow-glow`        | accent glow, used sparingly                             |
| `--btn-h-xs`           | 24 px — icon buttons (WCAG 2.2 SC 2.5.8 minimum target) |
| `--btn-h-sm`           | 32 px                                                   |
| `--btn-h-md`           | 36 px — the default text-button height                  |
| `--btn-h-lg`           | 44 px                                                   |

Controls share `--control-border-width` (1 px), `--control-font-size`
(`var(--font-size-sm)`) and `--control-focus-ring` (`2px solid var(--color-focus)`).

### 11.5 Transitions

| Token                 | Value                               |
|-----------------------|-------------------------------------|
| `--transition-fast`   | 150 ms cubic-bezier(0.4, 0, 0.2, 1) |
| `--transition-normal` | 250 ms cubic-bezier(0.4, 0, 0.2, 1) |
| `--transition-slow`   | 400 ms cubic-bezier(0.4, 0, 0.2, 1) |

All interactive elements SHOULD use `transition: var(--transition-fast)`.

---

*End of document. All new masks and form components MUST follow this style guide.
Deviations require an update to this file and review by the ui-ux-designer agent.*
