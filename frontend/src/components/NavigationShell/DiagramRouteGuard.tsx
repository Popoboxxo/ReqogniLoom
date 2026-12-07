/**
 * ARCH-L1-001 ReactFrontend — <DiagramRouteGuard> (issue #2299).
 *
 * The fullscreen diagram editors (`/diagrams/:id/canvas`, `/diagrams/:id/graph`)
 * are whole screens: the navigation shell renders no page header around them,
 * so before this guard an unknown id left the screen with **no `<h1>`** at all
 * (the canvas editor has no not-found path of its own and simply mounted an
 * empty Fabric surface).
 *
 * The guard owns the existence check for those routes. It deliberately asks
 * for the diagram detail through the shared `diagramKeys.detail` query key: the
 * graph page's own `useGraphPayload` reads the same key, so the browser still
 * issues exactly one GET (TanStack Query dedupes it), and the canvas route —
 * which previously loaded nothing — gains the check without a second request.
 *
 * The not-found state is rendered at `level="h1"`: the route has no other
 * heading, so it is the screen's only one. Loading and non-404 errors stay
 * with the editor below: they are its state, not an existence verdict.
 */

import type { ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { diagramsApi } from "../../api/diagrams";
import { isNotFoundError } from "../../api/errors";
import { ArtifactNotFound } from "../shared/ArtifactNotFound/ArtifactNotFound";
import { diagramKeys } from "../DiagramView/useDiagramData";

export interface DiagramRouteGuardProps {
  /** Route `:id` param; callers guard the empty case before mounting. */
  diagramId: string;
  children: ReactNode;
}

export function DiagramRouteGuard({
  diagramId,
  children,
}: DiagramRouteGuardProps): JSX.Element {
  const detailQuery = useQuery({
    queryKey: diagramKeys.detail(diagramId),
    queryFn: () => diagramsApi.get(diagramId),
    enabled: !!diagramId,
  });

  if (isNotFoundError(detailQuery.error)) {
    // No custom back label: `artifactNotFound.back` ("Zurück zur Liste") is
    // exactly the right copy and already exists in both locales.
    return <ArtifactNotFound level="h1" backTo="/diagrams" />;
  }

  return <>{children}</>;
}
