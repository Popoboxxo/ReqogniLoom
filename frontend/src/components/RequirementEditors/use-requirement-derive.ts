/**
 * ARCH-L1-001 ReactFrontend — requirement manual derive (#2110).
 *
 * Extracted from `ReqTraceLinkPanel.tsx`: the MANUAL derive (name a new
 * requirement, allocate it to an architecture element) used to live at the
 * very end of that panel — i.e. behind the whole detail form and the complete
 * trace-link list. At 1440x900 the trigger measured y≈3000 (issue #2110
 * reported y≈4660 on the extended demo workspace), far below the first
 * viewport.
 *
 * The state lives here, next to the other route hooks (`use-requirement-ai-
 * derivation`, `use-requirement-route-actions`), so the page can render the
 * trigger in the detail toolbar right under the artifact head while the
 * trace-link panel keeps owning trace links only.
 *
 * Contract kept verbatim from the panel implementation:
 *   - opening the form clears title/element/error,
 *   - a blank title and a missing architecture element are reported as the
 *     panel reported them (both are required for `/requirements/<id>/derive/`),
 *   - a server rejection is shown inline as the server's own message,
 *   - a success closes the form, refreshes the page's list and navigates to
 *     the derived requirement.
 *
 * One deliberate difference: the architecture-element options are loaded when
 * the form is opened, not on mount. They are only rendered inside the form,
 * and `ReqTraceLinkPanel` already loads the same list for its link titles — so
 * loading on mount here would double that request on every requirement detail
 * open. The visible behaviour is unchanged (the select is populated by the
 * time it is on screen).
 */

import { useCallback, useRef, useState } from "react";
import type { FormEvent } from "react";
import type { TFunction } from "i18next";
import { useNavigate } from "react-router-dom";

import { architectureApi } from "../../api/architecture";
import { requirementsApi } from "../../api/requirements";
import type { ArchitectureElement, UUID } from "../../types";

interface ApiErrorShape {
  error?: { message?: string };
}

export interface UseRequirementDeriveOptions {
  /** Requirement to derive FROM. */
  requirementId: UUID | null | undefined;
  workspaceId: UUID | null | undefined;
  /** Called after a successful derive (the page refreshes its list). */
  onDerived: () => void;
  t: TFunction;
}

export interface UseRequirementDeriveResult {
  isOpen: boolean;
  title: string;
  architectureElementId: string;
  architectureElements: ArchitectureElement[];
  isSubmitting: boolean;
  error: string | null;
  open: () => void;
  cancel: () => void;
  setTitle: (value: string) => void;
  setArchitectureElementId: (value: string) => void;
  submit: (event: FormEvent<HTMLFormElement>) => void;
}

export function useRequirementDerive({
  requirementId,
  workspaceId,
  onDerived,
  t,
}: UseRequirementDeriveOptions): UseRequirementDeriveResult {
  const navigate = useNavigate();
  const [isOpen, setIsOpen] = useState(false);
  const [title, setTitle] = useState("");
  const [architectureElementId, setArchitectureElementId] = useState("");
  const [architectureElements, setArchitectureElements] = useState<ArchitectureElement[]>([]);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // Options are fetched at most once per mount (see the module docstring).
  const optionsRequestedRef = useRef(false);

  const open = useCallback((): void => {
    setTitle("");
    setArchitectureElementId("");
    setError(null);
    setIsOpen(true);
    if (!workspaceId || optionsRequestedRef.current) return;
    optionsRequestedRef.current = true;
    architectureApi
      .list(workspaceId)
      .then((resp) => setArchitectureElements(resp.results))
      .catch((err: unknown) => {
        // Non-fatal: the select simply stays empty and the submit reports the
        // missing element. Same degradation as the panel's own load.
        // Dev-only diagnostic, matching the enum-registry pattern
        // (`utils/enumLabels.ts`): a production build must not log.
        if (!import.meta.env.DEV) return;
        console.warn(
          "Failed to load ArchitectureElements for the derive form:",
          (err as ApiErrorShape)?.error?.message ?? String(err)
        );
      });
  }, [workspaceId]);

  const cancel = useCallback((): void => {
    setIsOpen(false);
    setError(null);
  }, []);

  const submit = useCallback(
    (event: FormEvent<HTMLFormElement>): void => {
      event.preventDefault();
      if (!title.trim()) {
        setError(t("traceability.deriveTitleRequired"));
        return;
      }
      if (!architectureElementId) {
        setError(t("traceability.deriveArchitectureElementRequired"));
        return;
      }
      if (!requirementId) return;
      setIsSubmitting(true);
      setError(null);
      void requirementsApi
        .derive(requirementId, {
          title: title.trim(),
          architecture_element_id: architectureElementId,
        })
        .then(({ requirement: created }) => {
          setIsOpen(false);
          setTitle("");
          setArchitectureElementId("");
          onDerived();
          navigate(`/requirements/${created.id}`);
        })
        .catch((err: unknown) => {
          setError((err as ApiErrorShape)?.error?.message ?? String(err));
        })
        .finally(() => setIsSubmitting(false));
    },
    [architectureElementId, navigate, onDerived, requirementId, t, title]
  );

  return {
    isOpen,
    title,
    architectureElementId,
    architectureElements,
    isSubmitting,
    error,
    open,
    cancel,
    setTitle,
    setArchitectureElementId,
    submit,
  };
}
