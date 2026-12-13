/**
 * ChangeRequests — public surface of the CR detail view (plan S6).
 *
 * One route component and the pieces it composes. Kept as a barrel so
 * `NavigationShell` can `lazy(() => import("../ChangeRequests"))` without
 * naming the file (same pattern as `GlossaryView`, `Documents`).
 */

export { ChangeRequestDetailView } from "./ChangeRequestDetailView";
export { ChangeRequestsListPage } from "./ChangeRequestsListPage";
export { ChangeSetTable } from "./ChangeSetTable";
export { ImpactFindingsTable } from "./ImpactFindingsTable";
export { ImpactRunPanel } from "./ImpactRunPanel";
export { ImpactWarnings } from "./ImpactWarnings";
