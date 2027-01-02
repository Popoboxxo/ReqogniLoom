/**
 * ARCH-L1-001 ReactFrontend -- MemoryPage ("Gedächtnis", RFC #1002, PR D).
 *
 * Workspace-visible hub over the three memory tiers:
 *   - Workspace (`scope="workspace"`) -- workspace-scoped facts.
 *   - Meins     (`scope="user"`)      -- the caller's own user-scoped facts.
 *   - Artefakt  (`scope="artifact"`)  -- facts of a chosen artifact.
 *
 * Supports semantic search (`/memory/search/`) alongside a plain substring
 * filter (the list endpoint's `q`), a contributor filter, an add-fact dialog
 * and per-row promote (own user facts, Editor+) / forget (owner or
 * Workspace-Admin -- mirrors `memory/policy.py`'s delete matrix).
 *
 * #1295: the scope formerly labelled "Team" is named "Workspace" throughout
 * (the API calls it `workspace`), and the active workspace's name is shown in
 * the page header.
 *
 * #1296: every one of the four failure states (load/search/action/digest)
 * renders a `data-testid`-tagged alert enriched with the HTTP status / error
 * code and offers a retry control.
 */

import { useMemo } from "react";
import { useTranslation } from "react-i18next";
import type { MemoryEntry, MemoryScope } from "../../api/memory";
import { useWorkspace } from "../../context/WorkspaceContext";
import { useHasRole } from "../../hooks/useHasRole";
import { ConfirmDialog } from "../shared/ConfirmDialog";
import { InlineAlert } from "../shared/InlineAlert/InlineAlert";
import { PageHeader } from "../shared/PageHeader";
import { AddMemoryFactDialog } from "./AddMemoryFactDialog";
import { MemoryAskPanel } from "./MemoryAskPanel";
import { MemorySessionSummariesPanel } from "./MemorySessionSummariesPanel";
import { contributorLabel, formatMemoryDate } from "./memory-format";
import { useMemoryDigest } from "./use-memory-digest";
import { useMemoryEntryActions } from "./use-memory-entry-actions";
import { PAGE_SIZE, useMemoryBrowse, type MemoryTab } from "./use-memory-browse";
import { useMemorySearch } from "./use-memory-search";
import styles from "./MemoryPage.module.css";

const TABS: MemoryTab[] = ["workspace", "user", "artifact"];

const TAB_LABEL_KEYS: Record<MemoryTab, string> = {
  workspace: "memory.tab.workspace",
  user: "memory.tab.user",
  artifact: "memory.tab.artifact",
};

const MEMORY_LEVEL_LABEL_KEYS: Record<string, string> = {
  explicit: "memory.level.explicit",
  deductive: "memory.level.deductive",
  inductive: "memory.level.inductive",
  contradiction: "memory.level.contradiction",
  derived_message: "memory.level.derivedMessage",
};

const SCOPE_LABEL_KEYS: Record<MemoryScope, string> = {
  workspace: "memory.scope.workspace",
  user: "memory.scope.user",
  artifact: "memory.scope.artifact",
};

export function MemoryPage(): JSX.Element {
  const { t } = useTranslation();
  const { activeWorkspace } = useWorkspace();
  const hasRole = useHasRole();
  const workspaceId = activeWorkspace?.id;

  const {
    activeTab,
    setActiveTab,
    entries,
    total,
    page,
    isLoading,
    hasLoaded,
    loadError,
    isDegraded,
    setIsDegraded,
    filterInput,
    filterQuery,
    handleFilterChange,
    contributorInput,
    setContributorInput,
    contributorId,
    handleContributorApply,
    artifactId,
    setArtifactId,
    artifacts,
    loadEntries,
    totalPages,
  } = useMemoryBrowse({ workspaceId, t });

  // --- semantic search --------------------------------------------------
  const {
    searchInput,
    includeDerived,
    setIncludeDerived,
    searchResults,
    noReliableMatch,
    partialIndex,
    isSearching,
    searchError,
    setSearchInput,
    handleSearch,
    clearSearch,
  } = useMemorySearch({
    workspaceId,
    scope: activeTab,
    artifactId,
    t,
    onDegraded: setIsDegraded,
    resetKey: [activeTab, workspaceId, artifactId, contributorId, filterQuery].join("|"),
  });

  // --- digest (#1296) ---------------------------------------------------
  const { digest, isDigestLoading, digestError, loadDigest } = useMemoryDigest(workspaceId, t);

  // --- actions ----------------------------------------------------------

  // --- digest (RFC #1002 F6 / Phase 3) ----------------------------------

  const {
    showAddFact,
    openAddFact,
    closeAddFact,
    pendingForget,
    requestForget,
    cancelForget,
    busyId,
    actionError,
    handlePromote,
    handleForget,
    retryFailedAction,
    handleCreated,
  } = useMemoryEntryActions({
    workspaceId,
    page,
    reloadEntries: loadEntries,
    t,
  });

  const isShowingSearch = searchResults !== null;

  const renderEntry = (entry: MemoryEntry): JSX.Element => {
    const isBusy = busyId === entry.entry_id;
    const canPromote = entry.scope === "user" && hasRole("editor");
    const canForget = entry.scope === "user" || hasRole("admin");
    return (
      <li key={entry.entry_id} className={styles.row} data-testid={`memory-row-${entry.entry_id}`}>
        <div className={styles.rowMain}>
          <p className={styles.content}>{entry.content}</p>
          <div className={styles.metaRow}>
            <span className={styles.scopeBadge} data-testid={`memory-scope-${entry.entry_id}`}>
              {t(SCOPE_LABEL_KEYS[entry.scope], entry.scope)}
            </span>
            {entry.memory_level && (
              <span className={styles.badge} data-testid={`memory-level-${entry.entry_id}`}>
                {t(
                  MEMORY_LEVEL_LABEL_KEYS[entry.memory_level] ?? "memory.level.unknown",
                  entry.memory_level
                )}
              </span>
            )}
            <span className={styles.badge} data-testid={`memory-contributor-${entry.entry_id}`}>
              {contributorLabel(entry, t)}
            </span>
            <span className={styles.meta} data-testid={`memory-date-${entry.entry_id}`}>
              {formatMemoryDate(entry.created_at)}
            </span>
          </div>
        </div>
        <div className={styles.rowActions}>
          {canPromote && (
            <button
              type="button"
              className="btn-secondary"
              data-testid={`memory-promote-${entry.entry_id}`}
              disabled={isBusy}
              onClick={() => void handlePromote(entry)}
            >
              {t("memory.action.promote", "Als Workspace-Fakt befördern")}
            </button>
          )}
          {canForget && (
            <button
              type="button"
              className={`btn-danger ${styles.forgetBtn}`}
              data-testid={`memory-forget-${entry.entry_id}`}
              disabled={isBusy}
              onClick={() => requestForget(entry)}
            >
              {t("memory.action.forget", "Vergessen")}
            </button>
          )}
        </div>
      </li>
    );
  };

  const summary = useMemo(() => {
    if (!hasLoaded) return undefined;
    return t("memory.summary", {
      count: total,
      defaultValue: "{{count}} Fakten",
    });
  }, [hasLoaded, total, t]);

  // RFC #1002 PR D: the hub is workspace-bound. Without an active workspace
  // every scope would resolve to a phantom id, so render one explicit empty
  // state instead — while keeping `data-testid="memory-page"` mounted so the
  // `/memory` route never looks broken.
  if (!activeWorkspace) {
    return (
      <div data-testid="memory-page" className={styles.page}>
        <PageHeader title={t("memory.title", "Gedächtnis")} />
        <InlineAlert tone="empty" testId="memory-no-workspace" className={styles.empty}>
          {t("memory.noWorkspace", "Kein Workspace ausgewählt.")}
        </InlineAlert>
      </div>
    );
  }

  return (
    <div data-testid="memory-page" className={styles.page}>
      <PageHeader title={t("memory.title", "Gedächtnis")} summary={summary} />

      {/* #1295: make the workspace the memory is scoped to visible — the model
          calls the tier `workspace`, so the UI names it and shows which one. */}
      <p className={styles.workspaceLine}>
        <span data-testid="memory-active-workspace" className={styles.badge}>
          {t("memory.activeWorkspace", {
            name: activeWorkspace.name,
            defaultValue: "Workspace: {{name}}",
          })}
        </span>
      </p>

      <p className={styles.hint}>
        {t(
          "memory.pageHint",
          "Fakten, die die KI sich über den Workspace, dich oder einzelne Artefakte gemerkt hat. Du kannst suchen, filtern, Fakten hinzufügen, in den Workspace befördern oder vergessen."
        )}
      </p>

      <div className={styles.tabRow}>
        {/* A11Y-08: only the tabs may live inside role="tablist"; the spacer
            and the add button are sibling actions, and a non-tab child made
            axe report aria-required-children. */}
        <div className={styles.tabList} role="tablist" aria-label={t("memory.title", "Gedächtnis")}>
          {TABS.map((tab) => (
            <button
              key={tab}
              type="button"
              role="tab"
              aria-selected={activeTab === tab}
              data-testid={`memory-tab-${tab}`}
              className={`btn-tab ${activeTab === tab ? styles.tabActive : styles.tab}`}
              onClick={() => setActiveTab(tab)}
            >
              {t(TAB_LABEL_KEYS[tab], tab)}
            </button>
          ))}
        </div>
        <div className={styles.tabSpacer} />
        {hasRole("editor") && (
          <button
            type="button"
            className="btn-primary"
            data-testid="memory-add-fact-btn"
            onClick={openAddFact}
          >
            {t("memory.add.title", "Fakt hinzufügen")}
          </button>
        )}
      </div>

      {isDegraded && (
        <InlineAlert tone="degraded" testId="memory-degraded-banner" className={styles.degraded}>
          {t("memory.degraded", "Gedächtnis aktuell nicht erreichbar.")}
        </InlineAlert>
      )}

      <section
        className={styles.digest}
        data-testid="memory-digest"
        aria-label={t("memory.digest.heading", "Digest")}
      >
        <div className={styles.digestHeader}>
          <h2 className={styles.digestHeading}>{t("memory.digest.heading", "Digest")}</h2>
          <button
            type="button"
            className="btn-secondary"
            data-testid="memory-digest-btn"
            disabled={isDigestLoading}
            onClick={loadDigest}
          >
            {isDigestLoading ? "…" : t("memory.digest.refresh", "Digest aktualisieren")}
          </button>
        </div>

        {digestError && (
          <InlineAlert
            tone="error"
            testId="memory-digest-error"
            className={styles.error}
            containerClassName={styles.errorBlock}
            onRetry={loadDigest}
            retryLabel={t("actions.retry")}
            retryTestId="memory-digest-retry"
          >
            {digestError}
          </InlineAlert>
        )}

        {isDigestLoading && (
          <InlineAlert tone="loading" testId="memory-digest-loading" className={styles.loading}>
            {t("loading", "Loading...")}
          </InlineAlert>
        )}

        {!isDigestLoading && digest && (
          <>
            {digest.degraded && (
              <InlineAlert
                tone="degraded"
                testId="memory-digest-degraded"
                className={styles.degraded}
              >
                {t(
                  "memory.digest.degraded",
                  "Der Digest stammt aus einem eingeschränkten Gedächtnis-Backend und ist möglicherweise unvollständig."
                )}
              </InlineAlert>
            )}
            {digest.digest === "" ? (
              <InlineAlert tone="empty" testId="memory-digest-empty" className={styles.empty}>
                {t("memory.digest.empty", "Noch kein Digest vorhanden.")}
              </InlineAlert>
            ) : (
              <p className={styles.digestText} data-testid="memory-digest-text">
                {digest.digest}
              </p>
            )}
            <p className={styles.digestMeta}>
              <span data-testid="memory-digest-backend">
                {t("memory.digest.backend", {
                  backend: digest.backend,
                  defaultValue: "Backend: {{backend}}",
                })}
              </span>
              <span data-testid="memory-digest-generated-at">
                {t("memory.digest.generatedAt", {
                  date: formatMemoryDate(digest.generated_at),
                  defaultValue: "Erzeugt: {{date}}",
                })}
              </span>
            </p>
          </>
        )}
      </section>

      {/* RFC #1002 #1155 Aspekt 1: ask the memory in free text. Workspace
          scope by default; on the artifact tab the selected artifact is
          passed through so the question targets that artifact's memory. */}
      <MemoryAskPanel
        workspaceId={activeWorkspace.id}
        artifactId={activeTab === "artifact" && artifactId ? artifactId : undefined}
      />

      <MemorySessionSummariesPanel workspaceId={activeWorkspace.id} />

      <div className={styles.controlsRow}>
        <div className={styles.searchGroup}>
          <input
            type="search"
            data-testid="memory-search-input"
            className={styles.input}
            value={searchInput}
            placeholder={t("memory.searchPlaceholder", "Semantisch suchen …")}
            aria-label={t("memory.searchPlaceholder", "Semantisch suchen …")}
            onChange={(e) => setSearchInput(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") {
                e.preventDefault();
                handleSearch();
              }
            }}
          />
          <label data-testid="memory-search-derived-label">
            <input
              type="checkbox"
              data-testid="memory-search-include-derived"
              checked={includeDerived}
              onChange={(e) => setIncludeDerived(e.target.checked)}
            />
            {t("memory.searchIncludeDerived", "Ableitungen einbeziehen")}
          </label>
          <button
            type="button"
            className="btn-secondary"
            data-testid="memory-search-submit"
            disabled={isSearching || !searchInput.trim()}
            onClick={handleSearch}
          >
            {isSearching ? "…" : t("memory.searchButton", "Suchen")}
          </button>
          {isShowingSearch && (
            <button
              type="button"
              className={`btn-ghost ${styles.linkBtn}`}
              data-testid="memory-search-clear"
              onClick={clearSearch}
            >
              {t("memory.searchClear", "Suche zurücksetzen")}
            </button>
          )}
        </div>

        <div className={styles.filterGroup}>
          <input
            type="text"
            data-testid="memory-filter-input"
            className={styles.input}
            value={filterInput}
            placeholder={t("memory.filterPlaceholder", "Textfilter …")}
            aria-label={t("memory.filterPlaceholder", "Textfilter …")}
            onChange={(e) => handleFilterChange(e.target.value)}
          />
          {activeTab === "workspace" && (
            <>
              <input
                type="text"
                data-testid="memory-contributor-input"
                className={styles.input}
                value={contributorInput}
                placeholder={t("memory.contributorPlaceholder", "Beitragender (UUID)")}
                aria-label={t("memory.contributorPlaceholder", "Beitragender (UUID)")}
                onChange={(e) => setContributorInput(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") {
                    e.preventDefault();
                    handleContributorApply();
                  }
                }}
              />
              <button
                type="button"
                className="btn-secondary"
                data-testid="memory-contributor-apply"
                onClick={handleContributorApply}
              >
                {t("memory.contributorApply", "Filter anwenden")}
              </button>
            </>
          )}
          {activeTab === "artifact" && (
            <select
              data-testid="memory-artifact-select"
              className={styles.input}
              aria-label={t("memory.artifactSelect", "Artefakt auswählen")}
              value={artifactId}
              onChange={(e) => setArtifactId(e.target.value)}
            >
              <option value="">
                {t("memory.artifactSelectPlaceholder", "Artefakt auswählen …")}
              </option>
              {artifacts.map((artifact) => (
                <option key={artifact.id} value={artifact.id}>
                  {`${artifact.artifact_type} · ${artifact.id.slice(0, 8)}`}
                </option>
              ))}
            </select>
          )}
        </div>
      </div>

      {searchError && (
        <InlineAlert
          tone="error"
          testId="memory-search-error"
          className={styles.error}
          containerClassName={styles.errorBlock}
          onRetry={handleSearch}
          retryLabel={t("actions.retry")}
          retryTestId="memory-search-retry"
        >
          {searchError}
        </InlineAlert>
      )}
      {loadError && (
        <InlineAlert
          tone="error"
          testId="memory-load-error"
          className={styles.error}
          containerClassName={styles.errorBlock}
          onRetry={() => loadEntries(page)}
          retryLabel={t("actions.retry")}
          retryTestId="memory-load-retry"
        >
          {loadError}
        </InlineAlert>
      )}
      {actionError && (
        <InlineAlert
          tone="error"
          testId="memory-action-error"
          className={styles.error}
          containerClassName={styles.errorBlock}
          onRetry={retryFailedAction}
          retryLabel={t("actions.retry")}
          retryTestId="memory-action-retry"
        >
          {actionError}
        </InlineAlert>
      )}

      {isLoading && !isShowingSearch && (
        <InlineAlert tone="loading" testId="memory-loading" className={styles.loading}>
          {t("loading", "Loading...")}
        </InlineAlert>
      )}

      {isShowingSearch && (
        <div data-testid="memory-search-results">
          {noReliableMatch && !isSearching && (
            <InlineAlert
              tone="empty"
              testId="memory-search-no-reliable-match"
              className={styles.empty}
            >
              {t("memory.searchNoReliableMatch", "Keine ausreichend relevanten Treffer.")}
            </InlineAlert>
          )}
          {partialIndex && !isSearching && (
            <InlineAlert
              tone="degraded"
              testId="memory-search-partial-index"
              className={styles.degraded}
            >
              {t(
                "memory.searchPartialIndex",
                "Der Suchindex ist unvollständig — Treffer können fehlen."
              )}
            </InlineAlert>
          )}
          {isSearching && (
            <InlineAlert tone="loading" testId="memory-search-loading" className={styles.loading}>
              {t("loading", "Loading...")}
            </InlineAlert>
          )}
          {!isSearching && searchResults.length === 0 && !searchError && (
            <InlineAlert tone="empty" testId="memory-search-empty" className={styles.empty}>
              {t("memory.searchEmpty", "Keine Treffer.")}
            </InlineAlert>
          )}
          {!isSearching && searchResults.length > 0 && (
            <ul className={styles.list} data-testid="memory-search-list">
              {searchResults.map(renderEntry)}
            </ul>
          )}
        </div>
      )}

      {!isShowingSearch && !isLoading && !loadError && hasLoaded && entries.length === 0 && (
        <InlineAlert tone="empty" testId="memory-empty" className={styles.empty}>
          {activeTab === "artifact" && !artifactId
            ? t("memory.artifactRequired", "Bitte zuerst ein Artefakt auswählen.")
            : t("memory.empty", "Noch keine Fakten in diesem Bereich.")}
        </InlineAlert>
      )}

      {!isShowingSearch && !isLoading && entries.length > 0 && (
        <>
          <ul className={styles.list} data-testid="memory-list">
            {entries.map(renderEntry)}
          </ul>
          {total > PAGE_SIZE && (
            <div className={styles.pagination}>
              <button
                type="button"
                className={`btn-secondary ${styles.pageButton}`}
                data-testid="memory-page-prev"
                disabled={page <= 1 || isLoading}
                onClick={() => loadEntries(page - 1)}
              >
                {t("systemSettings.memory.viz.prev", "Zurück")}
              </button>
              <span className={styles.pageInfo}>
                {t("systemSettings.memory.viz.pageInfo", "Seite {{page}} / {{totalPages}}", {
                  page,
                  totalPages,
                })}
              </span>
              <button
                type="button"
                className={`btn-secondary ${styles.pageButton}`}
                data-testid="memory-page-next"
                disabled={page >= totalPages || isLoading}
                onClick={() => loadEntries(page + 1)}
              >
                {t("systemSettings.memory.viz.next", "Weiter")}
              </button>
            </div>
          )}
        </>
      )}

      {showAddFact && (
        <AddMemoryFactDialog
          workspaceId={workspaceId}
          artifacts={artifacts}
          defaultScope={activeTab === "artifact" ? "artifact" : "workspace"}
          onClose={closeAddFact}
          onCreated={handleCreated}
        />
      )}

      {pendingForget && (
        <ConfirmDialog
          title={t("memory.action.forget", "Vergessen")}
          message={t(
            "memory.action.forgetConfirm",
            "Diesen Fakt endgültig vergessen? Das kann nicht rückgängig gemacht werden."
          )}
          confirmLabel={t("memory.action.forget", "Vergessen")}
          onConfirm={() => {
            if (pendingForget) void handleForget(pendingForget);
          }}
          onCancel={cancelForget}
          testId="memory-forget-confirm"
        />
      )}
    </div>
  );
}
