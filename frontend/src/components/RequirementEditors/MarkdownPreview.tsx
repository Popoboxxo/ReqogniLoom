/**
 * ARCH-L1-001 ReactFrontend — Markdown Preview Toggle.
 *
 * leaf_id: COMP-RF-003 (RequirementEditors)
 * req_id:  REQ-L3-RF003-001 (Inline-Editing — Markdown Preview toggleable)
 *
 * #1266: in addition to the legacy `@Term` inline mention this editor renders
 * version-bound glossary reference tokens `[[glossary:<uuid>@<revision>]]` as
 * highlighted marks (tooltip = definition + resolved version), offers an
 * "insert glossary reference" affordance, and surfaces version drift with a
 * per-field "raise to head" bulk action. The token text stays in the stored
 * value untouched — only the preview resolves it.
 *
 * #2268: the edit view shows the same references as readable chips (term +
 * abbreviation + pinned version, unknown ids as a labelled placeholder) in a
 * strip under the textarea and makes them removable. The textarea keeps the
 * canonical token, so round-trips, diffs and exports stay byte-identical.
 */

import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import ReactMarkdown, { defaultUrlTransform } from "react-markdown";
import remarkGfm from "remark-gfm";
import { useTranslation } from "react-i18next";
import { SlidersHorizontal } from "lucide-react";
import { useWorkspace } from "../../context/WorkspaceContext";
import { glossaryApi } from "../../api/glossary";
import {
  applyMarkdownFormat,
  type MarkdownAction,
} from "../shared/MarkdownField/markdown-format";
import { MarkdownToolbar } from "../shared/MarkdownField/MarkdownToolbar";
import { GlossaryTooltip } from "./GlossaryTooltip";
import { GlossaryReferenceChip } from "./GlossaryReferenceChip";
import { GlossaryEditorChips } from "./GlossaryEditorChips";
import {
  GLOSSARY_REFERENCE_PATTERN,
  GLOSSARY_REFERENCE_PRESENCE,
  referenceKey,
} from "./glossary-references";
import {
  filterReferenceSuggestions,
  findReferenceTrigger,
  type ReferenceTrigger,
} from "../WorkItems/referenceAutocomplete";
import type {
  GlossaryReferenceResolution,
  GlossaryReferenceResolutionPayload,
  GlossaryTerm,
} from "../../types";
import styles from "./MarkdownPreview.module.css";

interface MarkdownPreviewProps {
  value: string;
  onChange: (value: string) => void;
  disabled?: boolean;
  /**
   * Id applied to the underlying `<textarea>` so a caller's `<label htmlFor>`
   * resolves to a real form control (WCAG 1.3.1 / 4.1.2). Without it, the
   * label and the textarea are visually adjacent but programmatically
   * unrelated to assistive tech.
   */
  id?: string;
  /** Accessible name fallback when no external `<label htmlFor>` is used. */
  ariaLabel?: string;
  /**
   * #1266: backing Artifact id of the field's entity. Required to create the
   * usage trace link on insert (an unsaved artifact has none yet, so insertion
   * degrades to writing the token text without a link).
   */
  artifactId?: string | null;
  /**
   * #1287: show the markdown formatting toolbar above the edit textarea. The
   * decision (preference key + `auto` line threshold) lives in
   * `<MarkdownField>`; this editor only renders what it is told.
   */
  showToolbar?: boolean;
  /**
   * #1287: renders the show/hide toggle in the editor head. Omitted by callers
   * that opt out of the preference layer entirely — then there is no toggle at
   * all (and no dead control).
   */
  onToggleToolbar?: () => void;
  /**
   * R4 document reading view: render the preview pane only — no edit/preview
   * tabs and no textarea. The Markdown renderer stays the single place that
   * turns Markdown into DOM (react-markdown; raw HTML is never injected).
   */
  readOnly?: boolean;
}

/** GFM keeps tables/task lists consistent between the editor preview and read-only surfaces. */
const REMARK_PLUGINS = [remarkGfm];

/** Internal markdown-link scheme carrying a reference through ReactMarkdown. */
const REF_SCHEME = "glossary-ref:";

export function MarkdownPreview({
  value,
  onChange,
  disabled = false,
  id,
  ariaLabel,
  artifactId = null,
  showToolbar = false,
  onToggleToolbar,
  readOnly = false,
}: MarkdownPreviewProps): JSX.Element {
  const { t } = useTranslation();
  const [isPreview, setIsPreview] = useState(false);
  const { activeWorkspace } = useWorkspace();
  const [terms, setTerms] = useState<GlossaryTerm[]>([]);
  const [resolved, setResolved] = useState<GlossaryReferenceResolutionPayload | null>(null);
  const [trigger, setTrigger] = useState<ReferenceTrigger | null>(null);
  const [suggestionIndex, setSuggestionIndex] = useState(0);
  const suggestionListId = useId();
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const termsLoadingRef = useRef(false);
  /**
   * #1287: a formatting action changes `value`, which re-renders the textarea
   * and puts the caret at the end. The offsets computed by
   * `applyMarkdownFormat` are therefore applied after React committed the new
   * value — never before (they would address the old string).
   */
  const pendingSelectionRef = useRef<{ start: number; end: number } | null>(
    null
  );

  const workspaceId = activeWorkspace?.id;
  const referenceMode = activeWorkspace?.glossary_reference_mode ?? "pinned";
  const hasToken = GLOSSARY_REFERENCE_PRESENCE.test(value ?? "");

  useEffect(() => {
    const el = textareaRef.current;
    const pending = pendingSelectionRef.current;
    if (!el || !pending) return;
    pendingSelectionRef.current = null;
    el.focus();
    el.setSelectionRange(pending.start, pending.end);
  }, [value]);

  // Terms supply the readable name + abbreviation for the chips (#2268), so
  // they are loaded in edit mode too — not only once a preview is shown. A
  // read-only surface loads them only when the chapter actually carries a
  // token; legacy `@Term` mentions still resolve through the preview path.
  useEffect(() => {
    if (!workspaceId) return;
    const needsTerms = hasToken || (!readOnly && isPreview);
    if (!needsTerms || terms.length > 0) return;
    let cancelled = false;
    glossaryApi
      .list(workspaceId)
      .then((list) => {
        if (!cancelled) setTerms(list);
      })
      .catch(console.error);
    return () => {
      cancelled = true;
    };
  }, [hasToken, isPreview, readOnly, workspaceId, terms.length]);

  const termsMap = useMemo(() => {
    const map = new Map<string, GlossaryTerm>();
    terms.forEach((term) => map.set(term.term.toLowerCase(), term));
    return map;
  }, [terms]);

  /** Identity lookup for chips: `global_uuid` → term (name, abbreviation). */
  const termsByUuid = useMemo(() => {
    const map = new Map<string, GlossaryTerm>();
    terms.forEach((term) => {
      if (term.global_uuid) map.set(term.global_uuid.toLowerCase(), term);
    });
    return map;
  }, [terms]);

  const suggestions = useMemo(
    () => (trigger ? filterReferenceSuggestions(terms, trigger.query) : []),
    [terms, trigger]
  );

  const buildToken = useCallback(
    (term: GlossaryTerm): string => {
      if (!term.global_uuid) return "";
      return referenceMode === "always_head" || term.version === undefined
        ? `[[glossary:${term.global_uuid}]]`
        : `[[glossary:${term.global_uuid}@${term.version}]]`;
    },
    [referenceMode]
  );

  const ensureTermsForAutocomplete = useCallback((): void => {
    if (!workspaceId || terms.length > 0 || termsLoadingRef.current) return;
    termsLoadingRef.current = true;
    glossaryApi
      .list(workspaceId)
      .then(setTerms)
      .catch(console.error)
      .finally(() => {
        termsLoadingRef.current = false;
      });
  }, [workspaceId, terms.length]);

  // #1266 / #2268: resolve reference tokens against the pinned revision / head
  // in every mode — the edit-mode chip strip needs the same readable data.
  // Edit mode debounces the call so typing does not fire one request per
  // keystroke; the preview/read-only surfaces resolve immediately.
  useEffect(() => {
    if (!workspaceId || !hasToken) {
      setResolved(null);
      return;
    }
    let cancelled = false;
    const run = (): void => {
      // `Promise.resolve` keeps a partial test/client stub (no resolver) from
      // throwing synchronously: an unavailable resolver degrades to "pending".
      Promise.resolve(glossaryApi.resolveReferences(workspaceId, value))
        .then((payload) => {
          if (!cancelled) setResolved(payload ?? null);
        })
        .catch(console.error);
    };
    if (isPreview || readOnly) {
      run();
      return () => {
        cancelled = true;
      };
    }
    const timer = setTimeout(run, 300);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [isPreview, readOnly, workspaceId, hasToken, value]);

  const resolutionMap = useMemo(() => {
    const map = new Map<string, GlossaryReferenceResolution>();
    resolved?.references.forEach((ref) =>
      map.set(referenceKey(ref.global_uuid, ref.requested_revision), ref)
    );
    return map;
  }, [resolved]);

  // Pre-process markdown: `@Term` mentions and `[[glossary:…]]` tokens become
  // links the custom `a` renderer can intercept.
  const processedValue = useMemo(() => {
    if (!value) return "*" + t("editor.empty") + "*";

    const withMentions = value.replace(/@([a-zA-ZäöüßÄÖÜ0-9_-]+)/g, (match, word) => {
      const term = termsMap.get(String(word).toLowerCase());
      if (term) {
        return `[${word}](glossary:${term.id})`;
      }
      return match;
    });

    return withMentions.replace(
      GLOSSARY_REFERENCE_PATTERN,
      (_match: string, uuid: string, revision: string | undefined) => {
        const key = referenceKey(uuid, revision ? Number(revision) : null);
        const ref = resolutionMap.get(key);
        // Never let a raw UUID become the rendered label (#2268): an
        // unresolved token degrades to a labelled placeholder chip.
        const label = (ref?.resolved
          ? ref.term
          : t("markdown.reference.unknownLabel")
        ).replace(/[[\]]/g, "");
        return `[${label}](${REF_SCHEME}${key})`;
      }
    );
  }, [value, termsMap, resolutionMap, t]);

  const components = {
    a: ({
      node: _node,
      href,
      children,
      ...props
    }: JSX.IntrinsicElements["a"] & { node?: unknown }) => {
      if (href && href.startsWith(REF_SCHEME)) {
        const key = href.slice(REF_SCHEME.length);
        const ref = resolutionMap.get(key);
        if (ref && ref.resolved) {
          const termData = termsByUuid.get(ref.global_uuid.toLowerCase());
          return (
            <GlossaryReferenceChip
              term={ref.term}
              abbreviation={termData?.abbreviation}
              definition={ref.definition}
              version={ref.resolved_revision}
              headRevision={ref.head_revision}
              testId="glossary-reference-mark"
            />
          );
        }
        if (ref && !ref.resolved) {
          return (
            <GlossaryReferenceChip
              term=""
              unknown
              testId="glossary-reference-unresolved"
            />
          );
        }
        return (
          <GlossaryReferenceChip
            term={String(children)}
            pending
            testId="glossary-reference-pending"
          />
        );
      }
      if (href && href.startsWith("glossary:")) {
        const termId = href.split("glossary:")[1];
        const termData = terms.find((term) => term.id === termId);
        if (termData) {
          return <GlossaryTooltip termText={String(children)} termData={termData} />;
        }
      }
      return (
        <a href={href} {...props}>
          {children}
        </a>
      );
    },
  };

  /**
   * One URL policy for both panes: the internal reference schemes must survive
   * react-markdown's sanitiser, everything else goes through its default.
   */
  const transformUrl = (url: string): string =>
    url.startsWith(REF_SCHEME) || url.startsWith("glossary:")
      ? url
      : defaultUrlTransform(url);

  const insertAtCursor = useCallback(
    (token: string): void => {
      const el = textareaRef.current;
      if (!el) {
        onChange(`${value}${token}`);
        return;
      }
      const start = el.selectionStart ?? value.length;
      const end = el.selectionEnd ?? value.length;
      onChange(`${value.slice(0, start)}${token}${value.slice(end)}`);
    },
    [value, onChange]
  );

  /**
   * #1287: run one toolbar action against the live textarea selection. The
   * marker placement is `applyMarkdownFormat`'s job; this callback only feeds
   * it the selection and restores the caret/selection it returns.
   */
  const handleFormat = useCallback(
    (action: MarkdownAction): void => {
      const el = textareaRef.current;
      const start = el?.selectionStart ?? value.length;
      const end = el?.selectionEnd ?? value.length;
      const result = applyMarkdownFormat(value, start, end, action);
      pendingSelectionRef.current = {
        start: result.selStart,
        end: result.selEnd,
      };
      onChange(result.value);
    },
    [value, onChange]
  );

  /**
   * Insert a reference for the chosen term. When the field belongs to a saved
   * artifact the backend creates the usage trace link and returns the pinned
   * token; otherwise (create mode) the token is built locally.
   */
  const handleInsertTerm = useCallback(
    async (globalUuid: string): Promise<void> => {
      const term = terms.find((candidate) => candidate.global_uuid === globalUuid);
      if (!term) return;
      if (workspaceId && artifactId) {
        try {
          const result = await glossaryApi.insertReference(
            workspaceId,
            artifactId,
            globalUuid
          );
          insertAtCursor(result.token);
          return;
        } catch (err) {
          console.error("Failed to create glossary reference link", err);
        }
      }
      insertAtCursor(buildToken(term));
    },
    [terms, workspaceId, artifactId, buildToken, insertAtCursor]
  );

  /**
   * Insert the chosen term over the open `[[…` trigger. A saved artifact goes
   * through `references/insert/` so the usage trace link exists (I-1); an
   * unsaved one builds the same token locally.
   */
  const chooseSuggestion = useCallback(
    async (term: GlossaryTerm): Promise<void> => {
      if (!trigger || !term.global_uuid) return;
      const el = textareaRef.current;
      const start = trigger.start;
      const end =
        el?.selectionEnd ?? trigger.start + 2 + trigger.query.length;
      let token = buildToken(term);
      if (workspaceId && artifactId) {
        try {
          const result = await glossaryApi.insertReference(
            workspaceId,
            artifactId,
            term.global_uuid
          );
          token = result.token;
        } catch (err) {
          console.error("Failed to create glossary reference link", err);
        }
      }
      setTrigger(null);
      onChange(`${value.slice(0, start)}${token}${value.slice(end)}`);
      pendingSelectionRef.current = {
        start: start + token.length,
        end: start + token.length,
      };
    },
    [trigger, buildToken, workspaceId, artifactId, value, onChange]
  );

  const handleUpgradeToHead = useCallback(async (): Promise<void> => {
    if (!workspaceId) return;
    try {
      const result = await glossaryApi.upgradeReferencesToHead(workspaceId, value);
      if (result.upgraded > 0) onChange(result.text);
    } catch (err) {
      console.error("Failed to upgrade glossary references", err);
    }
  }, [workspaceId, value, onChange]);

  const loadTermsForInsert = useCallback(
    async (open: boolean): Promise<void> => {
      if (!open || !workspaceId || terms.length > 0) return;
      try {
        setTerms(await glossaryApi.list(workspaceId));
      } catch (err) {
        console.error(err);
      }
    },
    [workspaceId, terms.length]
  );

  /*
   * R4: a read-only consumer (document reading view) gets the preview pane
   * only. No tablist and no textarea — an editable control on a read surface
   * would be a promise the caller cannot keep.
   */
  if (readOnly) {
    return (
      <div className={styles.readOnlyBody} data-testid="markdown-read-only">
        <ReactMarkdown
          components={components}
          remarkPlugins={REMARK_PLUGINS}
          urlTransform={transformUrl}
        >
          {processedValue}
        </ReactMarkdown>
      </div>
    );
  }

  return (
    <div>
      <div role="tablist" className={styles.tablist}>
        <button
          type="button"
          role="tab"
          className="btn-tab"
          aria-selected={!isPreview}
          data-testid="md-edit-btn"
          onClick={() => setIsPreview(false)}
        >
          {t("editor.editMode")}
        </button>
        <button
          type="button"
          role="tab"
          className="btn-tab"
          aria-selected={isPreview}
          data-testid="md-preview-btn"
          onClick={() => setIsPreview(true)}
        >
          {t("editor.previewMode")}
        </button>
      </div>

      {isPreview ? (
        <div className={styles.previewBox}>
          {resolved?.has_drift ? (
            <div role="alert" className={styles.driftHint} data-testid="glossary-drift-hint">
              <span>{t("markdown.reference.driftHint")}</span>
              <button
                type="button"
                className="btn-secondary"
                data-testid="glossary-drift-upgrade"
                onClick={() => void handleUpgradeToHead()}
              >
                {t("markdown.reference.upgradeToHead")}
              </button>
            </div>
          ) : null}
          <ReactMarkdown
            components={components}
            remarkPlugins={REMARK_PLUGINS}
            urlTransform={transformUrl}
          >
            {processedValue}
          </ReactMarkdown>
        </div>
      ) : (
        <>
          <div className={styles.editorHead}>
            <div className={styles.editToolbar}>
              <label className={styles.insertLabel}>
                {t("markdown.reference.insert")}
                <select
                  className="field-select"
                  data-testid="md-insert-reference"
                  disabled={disabled}
                  value=""
                  onFocus={() => void loadTermsForInsert(true)}
                  onChange={(event) => {
                    if (event.target.value)
                      void handleInsertTerm(event.target.value);
                  }}
                >
                  <option value="">{t("markdown.reference.pick")}</option>
                  {terms
                    .filter((term) => term.global_uuid)
                    .map((term) => (
                      <option key={term.global_uuid} value={term.global_uuid}>
                        {term.term}
                      </option>
                    ))}
                </select>
              </label>
            </div>
            {onToggleToolbar ? (
              <button
                type="button"
                className="btn-icon"
                data-testid="md-toolbar-toggle"
                aria-label={t(
                  showToolbar ? "markdown.toolbar.hide" : "markdown.toolbar.show"
                )}
                title={t(
                  showToolbar ? "markdown.toolbar.hide" : "markdown.toolbar.show"
                )}
                aria-pressed={showToolbar}
                disabled={disabled}
                onClick={onToggleToolbar}
              >
                <SlidersHorizontal size={16} aria-hidden="true" />
              </button>
            ) : null}
          </div>
          {showToolbar ? (
            <MarkdownToolbar onAction={handleFormat} disabled={disabled} />
          ) : null}
          <textarea
            ref={textareaRef}
            id={id}
            data-testid={id ? `${id}-textarea` : "md-textarea"}
            aria-label={id ? undefined : ariaLabel}
            value={value}
            aria-autocomplete={trigger ? "list" : undefined}
            aria-controls={
              trigger && suggestions.length > 0 ? suggestionListId : undefined
            }
            aria-activedescendant={
              trigger && suggestions.length > 0
                ? `${suggestionListId}-${suggestionIndex}`
                : undefined
            }
            onChange={(e) => {
              const next = e.target.value;
              onChange(next);
              const caret = e.target.selectionStart ?? next.length;
              const nextTrigger = findReferenceTrigger(next, caret);
              if (nextTrigger) {
                ensureTermsForAutocomplete();
                setTrigger(nextTrigger);
                setSuggestionIndex(0);
              } else {
                setTrigger(null);
              }
            }}
            onKeyDown={(e) => {
              if (!trigger || suggestions.length === 0) return;
              if (e.key === "ArrowDown") {
                e.preventDefault();
                setSuggestionIndex(
                  (current) => (current + 1) % suggestions.length
                );
              } else if (e.key === "ArrowUp") {
                e.preventDefault();
                setSuggestionIndex(
                  (current) =>
                    (current - 1 + suggestions.length) % suggestions.length
                );
              } else if (e.key === "Enter" || e.key === "Tab") {
                e.preventDefault();
                const chosen = suggestions[suggestionIndex];
                if (chosen) void chooseSuggestion(chosen);
              } else if (e.key === "Escape") {
                e.preventDefault();
                setTrigger(null);
              }
            }}
            disabled={disabled}
            rows={6}
            className={styles.textarea}
            placeholder={t("editor.descriptionPlaceholder")}
          />
          <GlossaryEditorChips
            value={value}
            onChange={onChange}
            terms={terms}
            resolved={resolved}
            disabled={disabled}
          />
          {trigger && suggestions.length > 0 && (
            <ul
              role="listbox"
              id={suggestionListId}
              className={styles.suggestions}
              data-testid="md-reference-suggestions"
              aria-label={t("markdown.reference.suggestions")}
            >
              {suggestions.map((term, index) => (
                <li
                  key={term.global_uuid}
                  id={`${suggestionListId}-${index}`}
                  role="option"
                  aria-selected={index === suggestionIndex}
                  className={`${styles.suggestion} ${
                    index === suggestionIndex ? styles.suggestionActive : ""
                  } btn-ghost`}
                  data-testid={`md-reference-option-${term.global_uuid}`}
                  onMouseDown={(event) => {
                    event.preventDefault();
                    void chooseSuggestion(term);
                  }}
                >
                  {term.term}
                </li>
              ))}
            </ul>
          )}
        </>
      )}
    </div>
  );
}
