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
 * strip under the editor and makes them removable. The editor keeps the
 * canonical token, so round-trips, diffs and exports stay byte-identical.
 *
 * #2267: the edit surface is the shared CodeMirror 6 host (`CodeEditor`) — one
 * editor for every markdown field in the app. The `value`/`onChange` contract,
 * the toolbar, the `[[` reference listbox and the chip strip are unchanged;
 * cursor/selection commands now address the live editor view instead of a
 * `<textarea>` selection.
 *
 * #2269: the same strip also renders artifact references (`[[art:<uuid>]]`) —
 * type, key (`REQ-L1-007`), title and workflow state — because the strip is
 * kind-agnostic (`parseInlineReferences`). The token keeps the UUID, so a key
 * rename or a copy into another workspace never rewrites the reference.
 */

import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import ReactMarkdown, { defaultUrlTransform } from "react-markdown";
import remarkGfm from "remark-gfm";
import { useTranslation } from "react-i18next";
import { SlidersHorizontal } from "lucide-react";
import { keymap, type EditorView } from "@codemirror/view";
import { useWorkspace } from "../../context/WorkspaceContext";
import { glossaryApi } from "../../api/glossary";
import {
  resolveArtifactReferences,
  type ResolvedArtifactReference,
} from "../../api/artifact-reference-resolve";
import {
  applyMarkdownFormat,
  type MarkdownAction,
} from "../shared/MarkdownField/markdown-format";
import { MarkdownToolbar } from "../shared/MarkdownField/MarkdownToolbar";
import { CodeEditor } from "../shared/CodeEditor/CodeEditor";
import { markdownEditingExtensions } from "../shared/CodeEditor/markdown-extensions";
import { GlossaryTooltip } from "./GlossaryTooltip";
import { GlossaryReferenceChip } from "./GlossaryReferenceChip";
import { ArtifactReferenceChip } from "./ArtifactReferenceChip";
import { EditorReferenceChips } from "./EditorReferenceChips";
import {
  ARTIFACT_REFERENCE_PATTERN,
  ARTIFACT_REFERENCE_PRESENCE,
  GLOSSARY_REFERENCE_PATTERN,
  GLOSSARY_REFERENCE_PRESENCE,
  parseArtifactReferences,
  referenceKey,
} from "./reference-tokens";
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
   * Id of the editor host. The visible `<label htmlFor={id}>` is bridged to the
   * `contenteditable` via `aria-labelledby` (a `contenteditable` is not a
   * labelable element), so the field keeps its accessible name (WCAG 1.3.1 /
   * 4.1.2).
   */
  id?: string;
  /** Accessible name fallback when no external `<label htmlFor>` is used. */
  ariaLabel?: string;
  /**
   * Id of the element naming the editor when the label is not a
   * `<label htmlFor>` (e.g. a tab that owns the panel). Wins over the
   * `id`-based label bridge.
   */
  ariaLabelledBy?: string;
  /**
   * #1266: backing Artifact id of the field's entity. Required to create the
   * usage trace link on insert (an unsaved artifact has none yet, so insertion
   * degrades to writing the token text without a link).
   */
  artifactId?: string | null;
  /**
   * #1287: show the markdown formatting toolbar above the editor. The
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
   * tabs and no editor. The Markdown renderer stays the single place that
   * turns Markdown into DOM (react-markdown; raw HTML is never injected).
   */
  readOnly?: boolean;
}

/** GFM keeps tables/task lists consistent between the editor preview and read-only surfaces. */
const REMARK_PLUGINS = [remarkGfm];

/** Internal markdown-link scheme carrying a reference through ReactMarkdown. */
const REF_SCHEME = "glossary-ref:";
/** Same mechanism for artifact references (#2269). */
const ARTIFACT_REF_SCHEME = "artifact-ref:";

export function MarkdownPreview({
  value,
  onChange,
  disabled = false,
  id,
  ariaLabel,
  ariaLabelledBy,
  artifactId = null,
  showToolbar = false,
  onToggleToolbar,
  readOnly = false,
}: MarkdownPreviewProps): JSX.Element {
  const { t } = useTranslation();
  const [isPreview, setIsPreview] = useState(false);
  const { activeWorkspace, workspaces } = useWorkspace();
  const [terms, setTerms] = useState<GlossaryTerm[]>([]);
  const [resolved, setResolved] = useState<GlossaryReferenceResolutionPayload | null>(null);
  const [artifactReferences, setArtifactReferences] = useState<
    Record<string, ResolvedArtifactReference>
  >({});
  const [trigger, setTrigger] = useState<ReferenceTrigger | null>(null);
  const [suggestionIndex, setSuggestionIndex] = useState(0);
  const suggestionListId = useId();
  /**
   * #2267: the live CodeMirror view. Cursor/selection commands (toolbar,
   * reference insertion, suggestion accept) address the view directly instead
   * of a `<textarea>` selection, so they cannot act on a stale string.
   */
  const viewRef = useRef<EditorView | null>(null);
  const termsLoadingRef = useRef(false);

  const workspaceId = activeWorkspace?.id;
  const referenceMode = activeWorkspace?.glossary_reference_mode ?? "pinned";
  const hasToken = GLOSSARY_REFERENCE_PRESENCE.test(value ?? "");
  const hasArtifactToken = ARTIFACT_REFERENCE_PRESENCE.test(value ?? "");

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

  /**
   * #2269: artifact ids carried by this value. The UUID is the identity, so the
   * same id may appear more than once — resolve each distinct id once.
   */
  const artifactIds = useMemo(() => {
    if (!hasArtifactToken) return [] as string[];
    return [
      ...new Set(
        parseArtifactReferences(value).map((reference) => reference.artifactId)
      ),
    ];
  }, [hasArtifactToken, value]);

  // #2269: resolve artifact tokens (identity → key/title/status). Same shape as
  // the glossary effect: debounced while typing, immediate in preview/read-only.
  // A field without an artifact token never calls the resolver at all.
  useEffect(() => {
    if (!workspaceId || artifactIds.length === 0) {
      // Keep the previous object when it is already empty: a fresh `{}` per
      // keystroke would re-render every markdown field in the app.
      setArtifactReferences((current) =>
        Object.keys(current).length === 0 ? current : {}
      );
      return;
    }
    let cancelled = false;
    const run = (): void => {
      // `Promise.resolve` + `catch` keep a partial client stub or a network
      // failure from rejecting: the chip degrades to "resolving".
      Promise.resolve(resolveArtifactReferences(artifactIds))
        .then((byArtifactId) => {
          if (cancelled || !byArtifactId) return;
          // Keys are lower-cased so a hand-typed upper-case UUID in the token
          // still finds the canonical id the API answers with.
          const normalized: Record<string, ResolvedArtifactReference> = {};
          Object.values(byArtifactId).forEach((entry) => {
            normalized[entry.artifactId.toLowerCase()] = entry;
          });
          setArtifactReferences(normalized);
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
  }, [artifactIds, isPreview, readOnly, workspaceId]);

  /** Workspace display names, so a cross-workspace reference can name itself. */
  const workspaceNames = useMemo(() => {
    const map = new Map<string, string>();
    (workspaces ?? []).forEach((workspace) => map.set(workspace.id, workspace.name));
    return map;
  }, [workspaces]);

  // Pre-process markdown: `@Term` mentions, `[[glossary:…]]` and `[[art:…]]`
  // tokens become links the custom `a` renderer can intercept.
  const processedValue = useMemo(() => {
    if (!value) return "*" + t("editor.empty") + "*";

    const withMentions = value.replace(/@([a-zA-ZäöüßÄÖÜ0-9_-]+)/g, (match, word) => {
      const term = termsMap.get(String(word).toLowerCase());
      if (term) {
        return `[${word}](glossary:${term.id})`;
      }
      return match;
    });

    const withGlossary = withMentions.replace(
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

    return withGlossary.replace(
      ARTIFACT_REFERENCE_PATTERN,
      (_match: string, artifactId: string) => {
        const artifact = artifactReferences[artifactId.toLowerCase()];
        // Same rule for artifacts (#2269): the label is the readable key, and
        // an unresolved id becomes a placeholder — never the UUID.
        const label = (artifact?.resolved && artifact.key
          ? artifact.key
          : t("markdown.artifactReference.unknownLabel")
        ).replace(/[[\]]/g, "");
        return `[${label}](${ARTIFACT_REF_SCHEME}${artifactId})`;
      }
    );
  }, [value, termsMap, resolutionMap, artifactReferences, t]);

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
      if (href && href.startsWith(ARTIFACT_REF_SCHEME)) {
        const artifactId = href.slice(ARTIFACT_REF_SCHEME.length);
        const artifact = artifactReferences[artifactId.toLowerCase()];
        if (artifact && artifact.resolved) {
          const foreignWorkspaceId =
            artifact.workspaceId &&
            workspaceId &&
            artifact.workspaceId !== workspaceId
              ? artifact.workspaceId
              : "";
          return (
            <ArtifactReferenceChip
              artifactKey={artifact.key}
              title={artifact.title}
              entityType={artifact.entityType}
              status={artifact.status}
              foreignWorkspace={
                foreignWorkspaceId
                  ? (workspaceNames.get(foreignWorkspaceId) ??
                    t("markdown.artifactReference.foreignWorkspace"))
                  : ""
              }
              testId="artifact-reference-mark"
            />
          );
        }
        if (artifact && !artifact.resolved) {
          return (
            <ArtifactReferenceChip
              unknown
              testId="artifact-reference-unresolved"
            />
          );
        }
        return (
          <ArtifactReferenceChip
            pending
            testId="artifact-reference-pending"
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
    url.startsWith(REF_SCHEME) ||
    url.startsWith(ARTIFACT_REF_SCHEME) ||
    url.startsWith("glossary:")
      ? url
      : defaultUrlTransform(url);

  /**
   * #2267: every text mutation goes through the live view, never through a
   * sliced `value`. The dispatch is what emits `onChange` (via the editor's
   * update listener), so there is exactly one write path per keystroke and the
   * caret lands where the command put it.
   */
  const dispatchReplace = useCallback(
    (from: number, to: number, insert: string): void => {
      const view = viewRef.current;
      if (!view) {
        const doc = value;
        onChange(`${doc.slice(0, from)}${insert}${doc.slice(to)}`);
        return;
      }
      const docLength = view.state.doc.length;
      const safeFrom = Math.min(Math.max(from, 0), docLength);
      const safeTo = Math.min(Math.max(to, safeFrom), docLength);
      view.dispatch({
        changes: { from: safeFrom, to: safeTo, insert },
        selection: { anchor: safeFrom + insert.length },
      });
      view.focus();
    },
    [onChange, value]
  );

  const insertAtCursor = useCallback(
    (token: string): void => {
      const view = viewRef.current;
      const pos = view ? view.state.selection.main.head : value.length;
      dispatchReplace(pos, pos, token);
    },
    [dispatchReplace, value.length]
  );

  /**
   * #1287: run one toolbar action against the live editor selection. The
   * marker placement is `applyMarkdownFormat`'s job; this callback only feeds
   * it the selection and restores the caret/selection it returns.
   */
  const handleFormat = useCallback(
    (action: MarkdownAction): void => {
      const view = viewRef.current;
      if (!view) {
        const result = applyMarkdownFormat(value, value.length, value.length, action);
        onChange(result.value);
        return;
      }
      const doc = view.state.doc.toString();
      const { from, to } = view.state.selection.main;
      const result = applyMarkdownFormat(doc, from, to, action);
      view.dispatch({
        changes: { from: 0, to: doc.length, insert: result.value },
        selection: { anchor: result.selStart, head: result.selEnd },
      });
      view.focus();
    },
    [value, onChange]
  );

  const handleViewReady = useCallback((view: EditorView | null): void => {
    viewRef.current = view;
  }, []);

  /**
   * Suggestion keys must beat the editor's own bindings while the reference
   * listbox is open (Arrow cycles, Enter/Tab accept, Escape closes). The
   * handler lives in a ref so the keymap extension is created once and still
   * sees the current suggestions.
   */
  const suggestionNavRef = useRef<(key: string) => boolean>(() => false);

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
      const view = viewRef.current;
      const start = trigger.start;
      const end = view
        ? view.state.selection.main.head
        : trigger.start + 2 + trigger.query.length;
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
      dispatchReplace(start, end, token);
    },
    [trigger, buildToken, workspaceId, artifactId, dispatchReplace]
  );

  suggestionNavRef.current = (key: string): boolean => {
    if (!trigger || suggestions.length === 0) return false;
    if (key === "ArrowDown") {
      setSuggestionIndex((current) => (current + 1) % suggestions.length);
      return true;
    }
    if (key === "ArrowUp") {
      setSuggestionIndex(
        (current) => (current - 1 + suggestions.length) % suggestions.length
      );
      return true;
    }
    if (key === "Enter" || key === "Tab") {
      const chosen = suggestions[suggestionIndex];
      if (chosen) void chooseSuggestion(chosen);
      return true;
    }
    if (key === "Escape") {
      setTrigger(null);
      return true;
    }
    return false;
  };

  const suggestionKeymap = useMemo(
    () =>
      keymap.of(
        (["ArrowDown", "ArrowUp", "Enter", "Tab", "Escape"] as const).map(
          (name) => ({
            key: name,
            run: () => suggestionNavRef.current(name),
          })
        )
      ),
    []
  );

  const editorExtensions = useMemo(
    () => [...markdownEditingExtensions, suggestionKeymap],
    [suggestionKeymap]
  );

  const editorContentAttributes = useMemo<Record<string, string | undefined>>(
    () => ({
      "aria-autocomplete": trigger ? "list" : undefined,
      "aria-controls":
        trigger && suggestions.length > 0 ? suggestionListId : undefined,
      "aria-activedescendant":
        trigger && suggestions.length > 0
          ? `${suggestionListId}-${suggestionIndex}`
          : undefined,
    }),
    [trigger, suggestions.length, suggestionListId, suggestionIndex]
  );

  const handleEditorChange = useCallback(
    (next: string): void => {
      onChange(next);
      const view = viewRef.current;
      const caret = view ? view.state.selection.main.head : next.length;
      const nextTrigger = findReferenceTrigger(next, caret);
      if (nextTrigger) {
        ensureTermsForAutocomplete();
        setTrigger(nextTrigger);
        setSuggestionIndex(0);
      } else {
        setTrigger(null);
      }
    },
    [onChange, ensureTermsForAutocomplete]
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
   * only. No tablist and no editor — an editable control on a read surface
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
          <CodeEditor
            id={id}
            value={value}
            onChange={handleEditorChange}
            onViewReady={handleViewReady}
            testId={id ? `${id}-textarea` : "md-textarea"}
            ariaLabel={ariaLabel}
            ariaLabelledBy={ariaLabelledBy}
            disabled={disabled}
            placeholder={t("editor.descriptionPlaceholder")}
            extensions={editorExtensions}
            contentAttributes={editorContentAttributes}
          />
          <EditorReferenceChips
            value={value}
            onChange={onChange}
            terms={terms}
            glossaryResolved={resolved}
            artifacts={artifactReferences}
            activeWorkspaceId={workspaceId}
            workspaceName={(id) => workspaceNames.get(id)}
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
