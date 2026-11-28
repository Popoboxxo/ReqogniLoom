/**
 * R2/T1 (systemaudit 2026-09-02): shared workspace-role gate.
 *
 * Extracted from the `hasRole` check Task 4 (R2/T1 nav-item gating,
 * SidebarNavigation.tsx) introduced first, so this and every later
 * consumer (RequirementForm/RequirementList/RequirementEditors Save/
 * Delete/Ableiten/Testfall-generieren/Status-ändern gating) share one
 * implementation instead of re-deriving the same `roles.includes(...)`
 * check independently. `admin` is treated as a superset of `editor` (and
 * of any other lesser role), matching every other admin check in the app.
 *
 * 2026-11-28 (spec §4.7 / plan S6.4): `approver` joined the vocabulary. The
 * CR detail view needs it for the change-impact disposal actions
 * (`canDispose`) and for the `force` flag of an analysis, neither of which an
 * editor may take. It is modelled as its own required role — **not** as
 * "editor or approver" — so a call site states the authority it actually
 * needs and an editor can never satisfy an approver gate by accident.
 * `admin` still supersets every level (it is the only role list the server
 * treats as all-powerful too).
 *
 * UX-only: real enforcement is server-side, same as every other role gate
 * in this codebase (see SidebarNavigation.tsx's NAV_ITEMS comment).
 */

import { useAuth } from '../context/AuthContext';

export type RequiredRole = 'admin' | 'editor' | 'approver';

export function useHasRole(): (required?: RequiredRole) => boolean {
  const { roles } = useAuth();
  return (required?: RequiredRole): boolean =>
    !required || roles.includes(required) || roles.includes('admin');
}
