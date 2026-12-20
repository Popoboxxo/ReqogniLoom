/**
 * GlossarySynonyms — C10 synonym rendering for the glossary detail pane
 * (REQ-006).
 *
 * A synonym whose text matches an existing entry's term renders as a
 * clickable chip (the backend has no ID-based synonym-link field, so linking
 * is the normalized-text match); an unmatched synonym renders a "link"
 * button that opens the picker whose selection normalizes the synonym text
 * via PATCH (GlossaryTerm.synonyms is a plain string[] with no /tracelinks/
 * support — GlossaryTerm is not an Artifact subtype).
 *
 * Extracted from GlossaryView.tsx (repowise code-health refactor) —
 * identical markup and data-testid attributes.
 */
import { useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useTranslation } from "react-i18next";
import { Link2 } from "lucide-react";
import type { GlossaryTerm } from "../../types";
import { resolveSynonymLink } from "./glossary-view-shared";
import styles from "./GlossaryView.module.css";

export interface SynonymLinkingTarget {
  termId: string;
  index: number;
}

interface GlossarySynonymsProps {
  term: GlossaryTerm;
  terms: GlossaryTerm[];
  synonymLinkIndex: Map<string, GlossaryTerm>;
  linkingSynonym: SynonymLinkingTarget | null;
  synonymLinkQuery: string;
  onToggleLinking: (termId: string, index: number) => void;
  onSynonymLinkQueryChange: (value: string) => void;
  onCancelLinking: () => void;
  onLinkSynonym: (term: GlossaryTerm, index: number, target: GlossaryTerm) => void;
  onEditLinked: (term: GlossaryTerm) => void;
}

export function GlossarySynonyms({
  term,
  terms,
  synonymLinkIndex,
  linkingSynonym,
  synonymLinkQuery,
  onToggleLinking,
  onSynonymLinkQueryChange,
  onCancelLinking,
  onLinkSynonym,
  onEditLinked,
}: GlossarySynonymsProps): JSX.Element | null {
  const { t } = useTranslation();
  // #M-395: Escape closes the picker and hands focus back to the button that
  // opened it. Only one picker is open at a time, so one ref is enough.
  const linkButtonRef = useRef<HTMLButtonElement | null>(null);
  // M-397: the picker is portaled to <body> and positioned from the trigger's
  // viewport rect, so the detail pane's scroll container can no longer clip it.
  const pickerRef = useRef<HTMLDivElement | null>(null);
  const [pickerPosition, setPickerPosition] = useState<{ top: number; left: number } | null>(null);
  const pickerOpen = linkingSynonym !== null;

  useLayoutEffect(() => {
    if (!pickerOpen) {
      setPickerPosition(null);
      return;
    }
    const updatePosition = (): void => {
      const trigger = linkButtonRef.current;
      if (!trigger) return;
      const rect = trigger.getBoundingClientRect();
      const width = 220; // .synonymPicker width
      const height = pickerRef.current?.offsetHeight ?? 0;
      const left = Math.max(8, Math.min(rect.left, window.innerWidth - width - 8));
      const below = rect.bottom + 4;
      const top =
        height > 0 && below + height > window.innerHeight
          ? Math.max(8, rect.top - height - 4)
          : below;
      setPickerPosition({ top, left });
    };
    updatePosition();
    // Capture-phase scroll keeps the picker glued to its trigger while the
    // detail column scrolls underneath it.
    window.addEventListener("scroll", updatePosition, true);
    window.addEventListener("resize", updatePosition);
    return () => {
      window.removeEventListener("scroll", updatePosition, true);
      window.removeEventListener("resize", updatePosition);
    };
  }, [pickerOpen]);

  if (!term.synonyms || term.synonyms.length === 0) return null;

  return (
    <div className={styles.synonyms}>
      <strong>{t("glossary.synonymsLabel", "Synonyms")}:</strong>
      {term.synonyms.map((syn, idx) => {
        const linked = resolveSynonymLink(synonymLinkIndex, syn, term.id);
        const isLinking = linkingSynonym?.termId === term.id && linkingSynonym?.index === idx;
        const pickerQuery = synonymLinkQuery.trim().toLowerCase();
        const pickerCandidates = isLinking
          ? terms.filter(
              (candidate) =>
                candidate.id !== term.id && candidate.term.toLowerCase().includes(pickerQuery)
            )
          : [];
        return (
          <span key={`${term.id}-syn-${idx}`} className={styles.synonymWrap}>
            {linked ? (
              <button
                type="button"
                data-testid={`glossary-synonym-link-${term.id}-${idx}`}
                onClick={() => onEditLinked(linked)}
                title={t("glossary.synonymLinkedTooltip", "Zu verlinktem Eintrag springen")}
                className={`btn-ghost ${styles.synonymLinkedBtn}`}
              >
                <Link2 size={12} />
                {syn}
              </button>
            ) : (
              <>
                <span>{syn}</span>
                <button
                  type="button"
                  ref={isLinking ? linkButtonRef : undefined}
                  data-testid={`glossary-synonym-linkbtn-${term.id}-${idx}`}
                  onClick={() => onToggleLinking(term.id, idx)}
                  title={t("glossary.linkSynonym", "Mit bestehendem Eintrag verlinken")}
                  aria-label={`${t("glossary.linkSynonym", "Mit bestehendem Eintrag verlinken")}: ${syn}`}
                  className={`btn-icon ${styles.synonymLinkBtn}`}
                >
                  <Link2 size={12} />
                </button>
              </>
            )}
            {isLinking &&
              createPortal(
                // #M-395: the picker is a real dialog-owned combobox + listbox
                // (APG), not an unlabeled div cluster, and Escape closes it
                // returning focus to the button that opened it.
                <div
                  ref={pickerRef}
                  style={pickerPosition ?? { visibility: "hidden" }}
                  className={styles.synonymPicker}
                  role="dialog"
                  aria-label={t("glossary.linkSynonym")}
                  onKeyDown={(e) => {
                    if (e.key === "Escape") {
                      e.stopPropagation();
                      onCancelLinking();
                      linkButtonRef.current?.focus();
                    }
                  }}
                >
                  <input
                    autoFocus
                    role="combobox"
                    aria-expanded={true}
                    aria-controls={`glossary-synonym-listbox-${term.id}-${idx}`}
                    aria-autocomplete="list"
                    aria-label={t("glossary.searchPlaceholder")}
                    data-testid={`glossary-synonym-search-${term.id}-${idx}`}
                    className={`${styles.input} ${styles.inputMarginBottom}`}
                    placeholder={t("glossary.searchPlaceholder")}
                    value={synonymLinkQuery}
                    onChange={(e) => onSynonymLinkQueryChange(e.target.value)}
                  />
                  <div
                    id={`glossary-synonym-listbox-${term.id}-${idx}`}
                    role="listbox"
                    aria-label={t("glossary.synonymsLabel")}
                    className={styles.synonymPickerList}
                  >
                    {pickerCandidates.slice(0, 20).map((candidate) => (
                      <button
                        key={candidate.id}
                        type="button"
                        role="option"
                        aria-selected={false}
                        data-testid={`glossary-synonym-option-${term.id}-${idx}-${candidate.id}`}
                        onClick={() => onLinkSynonym(term, idx, candidate)}
                        className={`btn-ghost ${styles.synonymPickerOption}`}
                      >
                        {candidate.term}
                      </button>
                    ))}
                    {pickerCandidates.length === 0 && (
                      <p className={styles.synonymPickerEmpty}>{t("glossary.noTerms")}</p>
                    )}
                  </div>
                  <button
                    type="button"
                    data-testid={`glossary-synonym-cancel-${term.id}-${idx}`}
                    onClick={onCancelLinking}
                    className={`btn-secondary ${styles.synonymPickerCancel}`}
                  >
                    {t("actions.cancel", "Cancel")}
                  </button>
                </div>,
                document.body
              )}
          </span>
        );
      })}
    </div>
  );
}
