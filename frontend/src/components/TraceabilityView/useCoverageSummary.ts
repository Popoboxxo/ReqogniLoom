/**
 * #2331/#424: load the requirement coverage report summary for the coverage
 * surface.
 *
 * One fetch shared by the coverage panel and its pending-AI-review note, so the
 * ratio/target/traffic light and the `include_unreviewed_ai` opt-in cannot
 * disagree about what was measured.
 *
 * Every failure mode is fail-open: the note and the traffic light are
 * advisory on top of the client-side coverage summary, so a missing or failing
 * endpoint yields `summary: null` instead of breaking the view.
 */

import { useEffect, useState } from "react";

import { requirementsApi } from "../../api/requirements";
import type { RequirementCoverageSummary } from "../../api/requirements";

export interface CoverageSummaryState {
  summary: RequirementCoverageSummary | null;
  includeUnreviewedAi: boolean;
  setIncludeUnreviewedAi: (value: boolean) => void;
}

export function useCoverageSummary(workspaceId: string | undefined): CoverageSummaryState {
  const [includeUnreviewedAi, setIncludeUnreviewedAi] = useState(false);
  const [summary, setSummary] = useState<RequirementCoverageSummary | null>(null);

  // A workspace switch must not keep showing the previous workspace's
  // target/traffic light while the new report is in flight. The raw-view
  // opt-in is a view preference and survives the switch.
  useEffect(() => {
    setSummary(null);
  }, [workspaceId]);

  useEffect(() => {
    if (!workspaceId) {
      setSummary(null);
      return undefined;
    }
    let cancelled = false;
    // Fail-open even if the wrapper is unavailable (a partially mocked API in
    // a host test): this note is advisory and must never break the view.
    let request: ReturnType<typeof requirementsApi.coverageReport> | undefined;
    try {
      request = requirementsApi.coverageReport(workspaceId, { includeUnreviewedAi });
    } catch {
      request = undefined;
    }
    if (!request) {
      setSummary(null);
      return () => {
        cancelled = true;
      };
    }
    request
      .then((report) => {
        if (!cancelled) setSummary(report?.summary ?? null);
      })
      .catch(() => {
        // Fail-open: the surrounding client-side coverage summary stays
        // authoritative when the report endpoint is unavailable.
        if (!cancelled) setSummary(null);
      });
    return () => {
      cancelled = true;
    };
  }, [workspaceId, includeUnreviewedAi]);

  return { summary, includeUnreviewedAi, setIncludeUnreviewedAi };
}
