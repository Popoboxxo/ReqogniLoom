/**
 * ARCH-L1-001 ReactFrontend — artifact reference resolution (#2269).
 *
 * The stored form of an artifact reference is `[[art:<uuid>]]` — identity, not
 * a key. `REQ-042` is only unique *per workspace*, so a document copied into
 * another workspace would silently start pointing at a different requirement if
 * the token carried the key. The chip therefore resolves the UUID at render
 * time and displays `key + title + status`.
 *
 * Two id spaces again (#414): `GET /api/v1/traceability/resolve/` is keyed by
 * **Artifact** id and answers the **domain-entity** id; the typed detail
 * endpoint that carries `uid`/`title`/`status` takes the entity id. This module
 * composes exactly those two calls, in that order — it never guesses that the
 * ids are interchangeable.
 *
 * Degradation is deliberate and total (§AC "defekte UUID → kein Throw"):
 *   - `resolved: false` from the backend (deleted row, foreign tenant) →
 *     `resolved: false`, the chip shows the labelled placeholder;
 *   - a type without a detail fetcher, or a failed detail call → the chip still
 *     knows the *type* (from the resolve answer) but not the key, so the caller
 *     renders a type-only chip rather than inventing an id;
 *   - a failed resolve request degrades every id in that batch to unresolved.
 */

import { architectureApi } from "./architecture";
import { adrsApi } from "./adrs";
import { issuesApi } from "./issues";
import { requirementsApi } from "./requirements";
import { risksApi } from "./risks";
import { stakeholderNeedApi } from "./stakeholder-need";
import { testcasesApi } from "./testcases";
import { RESOLVE_BATCH_LIMIT, traceabilityApi } from "./traceability";
import type { UUID } from "../types";

/** The parts of a referenced artifact the chip renders. */
export interface ResolvedArtifactReference {
  /** Backing Artifact id — the identity the token carries. */
  artifactId: UUID;
  /** False when the id names no live artifact (deleted, unknown, other tenant). */
  resolved: boolean;
  /** `Requirement`, `ArchitectureElement`, …; `null` when unresolved. */
  entityType: string | null;
  /** Human-readable key (`REQ-L1-007`); empty when the type cannot be detailed. */
  key: string;
  /** Artifact title; empty when unavailable. */
  title: string;
  /** Workflow state at read time; `null` when unavailable. */
  status: string | null;
  /** Owning workspace, so a cross-workspace reference is visible as such. */
  workspaceId: UUID | null;
}

/**
 * Detail fetchers keyed by the entity type the resolve endpoint reports. Only
 * types whose detail payload carries `uid`/`title`/`status`/`workspace_id` are
 * listed: an unlisted type still resolves (its chip shows the type label) but
 * never fabricates a key.
 */
const DETAIL_FETCHERS: Record<
  string,
  (id: UUID) => Promise<{
    uid?: string | null;
    title?: string;
    status?: string;
    workspace_id?: UUID;
  }>
> = {
  Requirement: (id) => requirementsApi.get(id),
  ArchitectureElement: (id) => architectureApi.get(id),
  StakeholderNeed: (id) => stakeholderNeedApi.get(id),
  TestCase: (id) => testcasesApi.get(id),
  Adr: (id) => adrsApi.get(id),
  Risk: (id) => risksApi.get(id),
  Issue: (id) => issuesApi.get(id),
};

function unresolved(artifactId: UUID): ResolvedArtifactReference {
  return {
    artifactId,
    resolved: false,
    entityType: null,
    key: "",
    title: "",
    status: null,
    workspaceId: null,
  };
}

/** Split `ids` into chunks the resolve endpoint accepts in a single request. */
function chunk(ids: readonly UUID[], size: number): UUID[][] {
  const out: UUID[][] = [];
  for (let i = 0; i < ids.length; i += size) out.push(ids.slice(i, i + size));
  return out;
}

/**
 * Resolve artifact ids to what a chip displays.
 *
 * Never throws and never omits a requested id: an id that cannot be resolved
 * maps to `unresolved`, which is a normal answer, not an error.
 */
export async function resolveArtifactReferences(
  ids: readonly UUID[]
): Promise<Record<UUID, ResolvedArtifactReference>> {
  const unique = [...new Set(ids.filter(Boolean))];
  const resolved: Record<UUID, ResolvedArtifactReference> = {};
  for (const id of unique) resolved[id] = unresolved(id);
  if (unique.length === 0) return resolved;

  const responses = await Promise.all(
    chunk(unique, RESOLVE_BATCH_LIMIT).map((batch) =>
      // A failed batch degrades to "not resolvable" for its ids rather than
      // rejecting the whole render.
      traceabilityApi.resolve(batch).catch(() => [])
    )
  );

  await Promise.all(
    responses.flat().map(async (entry) => {
      if (!entry.resolved || !entry.entity_type || !entry.entity_id) return;
      const base: ResolvedArtifactReference = {
        artifactId: entry.artifact_id,
        resolved: true,
        entityType: entry.entity_type,
        key: "",
        title: "",
        status: null,
        workspaceId: null,
      };
      const fetchDetail = DETAIL_FETCHERS[entry.entity_type];
      if (!fetchDetail) {
        // Type is known, its readable fields are not: a type-only chip is
        // still better than dropping a live reference.
        resolved[entry.artifact_id] = base;
        return;
      }
      try {
        const detail = await fetchDetail(entry.entity_id);
        resolved[entry.artifact_id] = {
          ...base,
          key: detail.uid?.trim() ?? "",
          title: detail.title?.trim() ?? "",
          status: detail.status?.trim() ?? null,
          workspaceId: detail.workspace_id ?? null,
        };
      } catch {
        // A failed detail call keeps the reference alive without inventing a
        // key — never a raw UUID, never a crash.
        resolved[entry.artifact_id] = base;
      }
    })
  );

  return resolved;
}
