/**
 * ARCH-L1-001 ReactFrontend — derive a requirement from an architecture element
 * (#598 S2).
 *
 * Extracted from `ArchitectureEditors.tsx`: the "Ableiten" form creates a
 * Requirement and allocates it to the selected element
 * (SE: Req --allocated-to--> ArchitectureElement). It is independent of the
 * element create, the decompose panel and the AI dialogs.
 *
 * Contract kept verbatim: the title is required locally, the link is written
 * after the requirement, and a failed link leaves the message in the form
 * (the component's own error slot) without navigating away.
 *
 * M-199/M-200 (audit #2519): the create+link pair is two independent REST
 * calls, not one transaction. A synchronous in-flight ref stops a double click
 * from creating two requirements (state is stale within one tick), and a
 * failed link soft-deletes the already-created requirement on a best-effort
 * basis instead of leaving it orphaned silently.
 */

import { useCallback, useRef, useState } from "react";
import type { TFunction } from "i18next";

import { requirementsApi } from "../../api/requirements";
import { tracelinksApi } from "../../api/tracelinks";
import type { ArchitectureElement, Requirement } from "../../types";

interface ApiErrorShape {
  error?: { message?: string };
}

export interface UseArchitectureDeriveOptions {
  element: ArchitectureElement | null;
  workspaceId: string | undefined;
  t: TFunction;
  navigate: (path: string) => void;
}

export interface UseArchitectureDeriveResult {
  showDeriveForm: boolean;
  deriveTitle: string;
  isDeriving: boolean;
  deriveError: string | null;
  openDeriveForm: () => void;
  closeDeriveForm: () => void;
  setDeriveTitle: (value: string) => void;
  handleDeriveRequirement: () => Promise<void>;
}

export function useArchitectureDerive({
  element,
  workspaceId,
  t,
  navigate,
}: UseArchitectureDeriveOptions): UseArchitectureDeriveResult {
  const [showDeriveForm, setShowDeriveForm] = useState(false);
  const [deriveTitle, setDeriveTitle] = useState("");
  const [isDeriving, setIsDeriving] = useState(false);
  const [deriveError, setDeriveError] = useState<string | null>(null);
  // M-199: `isDeriving` only disables the button after the next render; two
  // submit events in the same tick both read the stale `false`. A ref is the
  // synchronous guard.
  const inFlightRef = useRef(false);

  const openDeriveForm = useCallback((): void => {
    setShowDeriveForm(true);
  }, []);

  const closeDeriveForm = useCallback((): void => {
    setShowDeriveForm(false);
    setDeriveError(null);
  }, []);

  const handleDeriveRequirement = useCallback(async (): Promise<void> => {
    if (inFlightRef.current) return;
    if (!element || !workspaceId) return;
    if (!deriveTitle.trim()) {
      setDeriveError(t("traceability.deriveTitleRequired"));
      return;
    }
    inFlightRef.current = true;
    setIsDeriving(true);
    setDeriveError(null);
    let created: Requirement | null = null;
    try {
      created = await requirementsApi.create({
        workspace_id: workspaceId,
        title: deriveTitle.trim(),
      });
      await tracelinksApi.create({
        source_id: created.id,
        target_id: element.id,
        link_type: "allocated-to",
      });
      setShowDeriveForm(false);
      setDeriveTitle("");
      navigate(`/requirements/${created.id}`);
    } catch (err: unknown) {
      const apiErr = err as ApiErrorShape;
      const baseMessage = apiErr?.error?.message ?? t("needs.deriveFailed");
      if (created) {
        // M-200: best-effort compensating action — never leave the orphan
        // silently. The reason is passed because the extended preset makes
        // change_reason mandatory on delete as well.
        const orphanId = created.id;
        try {
          await requirementsApi.delete(orphanId, "Rollback after failed trace link creation");
          setDeriveError(
            t("arch.deriveRolledBack", {
              message: baseMessage,
              defaultValue: `${baseMessage} The already-created requirement was rolled back (archived).`,
            })
          );
        } catch {
          setDeriveError(
            t("arch.derivePartialFailure", {
              message: baseMessage,
              id: orphanId,
              defaultValue: `${baseMessage} Warning: a requirement was already created, but linking it to the architecture element failed and the automatic rollback failed too. Please check manually (requirement id: ${orphanId}).`,
            })
          );
        }
      } else {
        setDeriveError(baseMessage);
      }
    } finally {
      inFlightRef.current = false;
      setIsDeriving(false);
    }
  }, [element, workspaceId, deriveTitle, t, navigate]);

  return {
    showDeriveForm,
    deriveTitle,
    isDeriving,
    deriveError,
    openDeriveForm,
    closeDeriveForm,
    setDeriveTitle,
    handleDeriveRequirement,
  };
}
