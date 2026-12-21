/**
 * ARCH-L1-001 ReactFrontend — PermissionsSection (WorkspaceSettings).
 *
 * leaf_id: COMP-RF-001 (NavigationShell scope — Workspace-Konfigurations-UI)
 * req_id:  REQ-L1-039 (ItemPermission CRUD, COMP-AT-005)
 *
 * Admin-only section (parent gates rendering on the admin role) for
 * workspace item permissions:
 *   - list rules for a given user (the backend requires a user_id filter)
 *   - grant a rule (user, optional artifact, level read/write/none)
 *   - revoke a rule
 *
 * The subject user is chosen from the workspace member directory
 * (GET /workspaces/{id}/members/, REQ-014) via a searchable dropdown that
 * resolves the user_id automatically — no more copy-pasting raw UUIDs.
 *
 * This member directory (also rendered below as a "Workspace Members" table,
 * multi-user management design spec §5 Task 13) additionally exposes
 * suspend/reactivate role actions for workspace-admins, extending the
 * pre-existing GET-only `WorkspaceMembersView` with
 * `workspaceMembersApi.suspendRole`/`reactivateRole` (Task 11). Button
 * visibility here is UX only — real enforcement stays server-side
 * (`WorkspaceMemberRoleTransitionView`, `AuthorizationService.suspend_role`/
 * `reactivate_role`).
 *
 * `LAST_ADMIN` (409) handling mirrors `UserManagement.tsx` (Task 12): the
 * backend (`rest_workspace_members.py`'s `_err()`) answers the canonical nested
 * envelope `{error: {code, message, details}}` — it emitted a FLAT
 * `{error, message}` body until #1081 — and `apiClient.apiFetch` throws that
 * body directly for a non-2xx response, NOT an axios-style
 * `{response: {status, data}}` wrapper. The shape-tolerant
 * `errorCode`/`extractMessage` pair therefore lives in `shared/apiError`
 * (shared with, and to be hoisted out of, `UserManagement.tsx`); reading only
 * one shape is what silently killed this branch.
 *
 * `GET /members/` only returns a member's ACTIVE (non-suspended) roles
 * (`AuthorizationService.list_workspace_members` filters
 * `suspended_at__isnull=True`) — a role vanishes from the list the moment
 * it is suspended, and a member with zero remaining active roles vanishes
 * entirely. `suspendedRoleSnapshots` below keeps a client-side, session-only
 * memory of roles suspended through this UI so the just-suspended role (and
 * its member row, if it would otherwise disappear) stays visible with a
 * "Reactivate" action — a deliberate frontend-only workaround, not a
 * backend change: `GET /members/` intentionally stays active-only for its
 * original purpose (the item-permission picker above must never offer a
 * suspended member).
 */

import { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  itemPermissionsApi,
  type ItemPermission,
  type ItemPermissionLevel,
} from "../../api/item-permissions";
import { workspaceMembersApi, type WorkspaceMember } from "../../api/workspace-members";
import { artifactsApi } from "../../api/artifacts";
import { ConfirmDialog } from "../shared/ConfirmDialog";
import { useRequiredValidation } from "../shared/useRequiredValidation";
import type { Artifact, UUID } from "../../types";
import { extractMessage, isLastAdminError, parseLastAdminMessage } from "../shared/apiError";
import styles from "./PermissionsSection.module.css";
import { toUserErrorMessage } from "../../utils/userErrorMessage";

function memberRoleKey(userId: string, role: string): string {
  return `${userId}::${role}`;
}

const LEVELS: ItemPermissionLevel[] = ["read", "write", "none"];

export interface PermissionsSectionProps {
  workspaceId: UUID;
}

export function PermissionsSection({ workspaceId }: PermissionsSectionProps): JSX.Element {
  const { t } = useTranslation();

  const [filterUserId, setFilterUserId] = useState("");
  const [permissions, setPermissions] = useState<ItemPermission[]>([]);
  const [hasLoaded, setHasLoaded] = useState(false);
  const [isLoading, setIsLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Grant form state
  const [grantUserId, setGrantUserId] = useState("");
  const [grantArtifactId, setGrantArtifactId] = useState("");
  const [grantLevel, setGrantLevel] = useState<ItemPermissionLevel>("read");
  const [isGranting, setIsGranting] = useState(false);

  const [artifacts, setArtifacts] = useState<Artifact[]>([]);
  const [revokingId, setRevokingId] = useState<string | null>(null);
  // UI-20: unified on the shared ConfirmDialog instead of window.confirm.
  const [pendingRevokeId, setPendingRevokeId] = useState<string | null>(null);

  const [members, setMembers] = useState<WorkspaceMember[]>([]);

  // Workspace-members roster (Task 13): suspend/reactivate role actions.
  const [membersError, setMembersError] = useState<string | null>(null);
  const [pendingRoleKey, setPendingRoleKey] = useState<string | null>(null);
  // Session-only memory of roles suspended through this UI, keyed by
  // `memberRoleKey(user_id, role)` — see the file-level doc comment above
  // for why this exists (GET /members/ is active-roles-only).
  const [suspendedRoleSnapshots, setSuspendedRoleSnapshots] = useState<
    Record<string, WorkspaceMember>
  >({});
  // UI-09 (system audit P4): suspending a role is destructive (immediately
  // revokes it) — require explicit confirmation. Reactivation stays direct.
  const [pendingSuspend, setPendingSuspend] = useState<{
    member: WorkspaceMember;
    role: string;
  } | null>(null);

  // Load artifact options for the optional artifact-scoped rule.
  useEffect(() => {
    let cancelled = false;
    artifactsApi
      .list(workspaceId)
      .then((resp) => {
        if (!cancelled) setArtifacts(resp.results);
      })
      .catch(() => {
        /* artifact options are a convenience — non-fatal */
      });
    return () => {
      cancelled = true;
    };
  }, [workspaceId]);

  // Load the workspace member directory for the user picker (REQ-014).
  useEffect(() => {
    let cancelled = false;
    workspaceMembersApi
      .list(workspaceId)
      .then((rows) => {
        if (!cancelled) setMembers(rows);
      })
      .catch((err) => {
        if (!cancelled) setError(toUserErrorMessage(err, t));
      });
    return () => {
      cancelled = true;
    };
  }, [workspaceId]);

  const memberLabel = useCallback((m: WorkspaceMember): string => {
    const roles = m.roles.length > 0 ? ` [${m.roles.join(", ")}]` : "";
    return `${m.display_name} · ${m.email}${roles}`;
  }, []);

  const loadPermissions = useCallback(
    async (userId: string): Promise<void> => {
      if (!userId.trim()) return;
      setIsLoading(true);
      setError(null);
      try {
        const rows = await itemPermissionsApi.list(workspaceId, userId.trim());
        setPermissions(rows);
        setHasLoaded(true);
      } catch (err) {
        setError(toUserErrorMessage(err, t));
        setPermissions([]);
      } finally {
        setIsLoading(false);
      }
    },
    [workspaceId]
  );

  // #1732: the grant button validates on click and marks the member select,
  // instead of greying out with no stated reason.
  const {
    errors: requiredErrors,
    validate,
    focusFirstInvalid,
    clearError,
    fieldProps,
    errorId,
  } = useRequiredValidation();

  const handleGrant = useCallback(async (): Promise<void> => {
    const fields = [{ name: "grantUserId", value: grantUserId, inputId: "permission-user-input" }];
    const invalid = validate(fields);
    if (invalid.length > 0) {
      focusFirstInvalid(fields, invalid);
      return;
    }
    setIsGranting(true);
    setError(null);
    try {
      await itemPermissionsApi.grant(workspaceId, {
        user_id: grantUserId.trim(),
        artifact_id: grantArtifactId || null,
        permission_level: grantLevel,
      });
      // Refresh the list for the user the rule was granted to.
      setFilterUserId(grantUserId.trim());
      await loadPermissions(grantUserId.trim());
    } catch (err) {
      setError(toUserErrorMessage(err, t));
    } finally {
      setIsGranting(false);
    }
  }, [
    workspaceId,
    grantUserId,
    grantArtifactId,
    grantLevel,
    loadPermissions,
    validate,
    focusFirstInvalid,
  ]);

  const handleRevoke = useCallback(
    async (permissionId: string): Promise<void> => {
      setRevokingId(permissionId);
      setError(null);
      try {
        await itemPermissionsApi.revoke(workspaceId, permissionId);
        if (filterUserId.trim()) {
          await loadPermissions(filterUserId);
        } else {
          setPermissions((prev) => prev.filter((p) => p.id !== permissionId));
        }
      } catch (err) {
        setError(toUserErrorMessage(err, t));
      } finally {
        setRevokingId(null);
      }
    },
    [workspaceId, filterUserId, loadPermissions]
  );

  const confirmRevoke = useCallback((): void => {
    if (!pendingRevokeId) return;
    const permissionId = pendingRevokeId;
    setPendingRevokeId(null);
    void handleRevoke(permissionId);
  }, [pendingRevokeId, handleRevoke]);

  const loadMembers = useCallback(async (): Promise<void> => {
    try {
      const rows = await workspaceMembersApi.list(workspaceId);
      setMembers(rows);
    } catch (err) {
      setMembersError(toUserErrorMessage(err, t));
    }
  }, [workspaceId]);

  const handleMembersApiError = useCallback(
    (err: unknown): void => {
      // `isLastAdminError` used to be a type guard narrowed to the FLAT
      // `{error: "<code>", message}` body, so `err.message` was read off that
      // shape. #1081 migrated the backend to the canonical nested envelope, the
      // guard stopped matching (an object is never `=== "LAST_ADMIN"`), and this
      // whole branch became unreachable. Both the guard and the message read now
      // come from `shared/apiError`, which tolerates both shapes.
      const lastAdminMessage = isLastAdminError(err) ? extractMessage(err) : null;
      if (lastAdminMessage !== null) {
        const parsed = parseLastAdminMessage(lastAdminMessage);
        setMembersError(
          parsed
            ? t(
                "permissions.members.lastAdminError",
                "Cannot complete this action: {{scope}} {{identifier}} would have no active admin left.",
                { scope: parsed.scope, identifier: parsed.identifier }
              )
            : lastAdminMessage
        );
        return;
      }
      setMembersError(toUserErrorMessage(err, t));
    },
    [t]
  );

  const handleSuspendRole = useCallback(
    async (member: WorkspaceMember, role: string): Promise<void> => {
      const key = memberRoleKey(member.user_id, role);
      setMembersError(null);
      setPendingRoleKey(key);
      try {
        await workspaceMembersApi.suspendRole(workspaceId, member.user_id, role);
        // Snapshot the member as it looked right before suspension so the
        // row/role stays visible (with a Reactivate action) even if the
        // refetch below drops it from the active-only roster.
        setSuspendedRoleSnapshots((prev) => ({ ...prev, [key]: member }));
        await loadMembers();
      } catch (err) {
        handleMembersApiError(err);
      } finally {
        setPendingRoleKey(null);
      }
    },
    [workspaceId, loadMembers, handleMembersApiError]
  );

  const requestSuspendRole = useCallback((member: WorkspaceMember, role: string): void => {
    setPendingSuspend({ member, role });
  }, []);

  const confirmSuspendRole = useCallback(async (): Promise<void> => {
    if (!pendingSuspend) return;
    const { member, role } = pendingSuspend;
    setPendingSuspend(null);
    await handleSuspendRole(member, role);
  }, [pendingSuspend, handleSuspendRole]);

  const handleReactivateRole = useCallback(
    async (member: WorkspaceMember, role: string): Promise<void> => {
      const key = memberRoleKey(member.user_id, role);
      setMembersError(null);
      setPendingRoleKey(key);
      try {
        await workspaceMembersApi.reactivateRole(workspaceId, member.user_id, role);
        setSuspendedRoleSnapshots((prev) => {
          const next = { ...prev };
          delete next[key];
          return next;
        });
        await loadMembers();
      } catch (err) {
        handleMembersApiError(err);
      } finally {
        setPendingRoleKey(null);
      }
    },
    [workspaceId, loadMembers, handleMembersApiError]
  );

  // Merge the live (active-only) roster with any session-suspended
  // snapshots so a member whose last active role was just suspended does
  // not vanish before the admin can reactivate it.
  const memberById = new Map(members.map((m) => [m.user_id, m]));
  const ghostMembers = Object.values(suspendedRoleSnapshots).filter(
    (m) => !memberById.has(m.user_id)
  );
  const dedupedGhosts = Array.from(new Map(ghostMembers.map((m) => [m.user_id, m])).values());
  const displayMembers = [...members, ...dedupedGhosts];

  const rolesForDisplay = useCallback(
    (member: WorkspaceMember): string[] => {
      const live = memberById.get(member.user_id)?.roles ?? [];
      const suspended = Object.entries(suspendedRoleSnapshots)
        .filter(([key]) => key.startsWith(`${member.user_id}::`))
        .map(([key]) => key.slice(`${member.user_id}::`.length));
      return Array.from(new Set([...live, ...suspended]));
    },
    // memberById is derived fresh from `members` every render; depend on
    // `members` directly instead so this callback's identity tracks it.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [members, suspendedRoleSnapshots]
  );

  const isRoleSuspended = useCallback(
    (member: WorkspaceMember, role: string): boolean => {
      const key = memberRoleKey(member.user_id, role);
      const live = memberById.get(member.user_id)?.roles ?? [];
      return key in suspendedRoleSnapshots && !live.includes(role);
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [members, suspendedRoleSnapshots]
  );

  return (
    <section className={styles.section} data-testid="permissions-section">
      <h2 className={styles.heading}>{t("permissions.title", "Item Permissions")}</h2>
      <p className={styles.hint}>
        {t(
          "permissions.hint",
          "Per-user access rules for this workspace. A rule without an artifact applies workspace-wide; level 'none' is an explicit deny."
        )}
      </p>

      {/* Workspace members roster — suspend/reactivate role actions (Task 13) */}
      <div data-testid="workspace-members-section" className={styles.membersSection}>
        {/* Issue #2583: one level below the card's <h2> — as an <h4> this
            skipped a level once the card title became an <h2>. */}
        <h3 className={styles.membersHeading}>
          {t("permissions.members.title", "Workspace Members")}
        </h3>

        {membersError && (
          <p role="alert" data-testid="workspace-members-error" className={styles.membersError}>
            {membersError}
          </p>
        )}

        {displayMembers.length === 0 ? (
          <p data-testid="workspace-members-empty" className={styles.membersEmpty}>
            {t("permissions.members.empty", "No workspace members.")}
          </p>
        ) : (
          <table data-testid="workspace-members-table" className={styles.table}>
            <caption className="visually-hidden">{t("common.tableCaption")}</caption>
            <thead>
              <tr>
                <th scope="col" className={styles.th}>
                  {t("permissions.members.member", "Member")}
                </th>
                <th scope="col" className={styles.th}>
                  {t("permissions.members.roles", "Roles")}
                </th>
              </tr>
            </thead>
            <tbody>
              {displayMembers.map((m) => (
                <tr key={m.user_id} data-testid={`workspace-member-row-${m.user_id}`}>
                  <td className={styles.td}>{memberLabel(m)}</td>
                  <td className={styles.td}>
                    {rolesForDisplay(m).map((role) => {
                      const key = memberRoleKey(m.user_id, role);
                      const suspended = isRoleSuspended(m, role);
                      const isPending = pendingRoleKey === key;
                      return (
                        <span
                          key={role}
                          data-testid={`workspace-member-role-${m.user_id}-${role}`}
                          className={styles.roleChipWrapper}
                        >
                          <span
                            className={
                              suspended ? styles.roleLabelSuspended : styles.roleLabelActive
                            }
                          >
                            {role}
                          </span>
                          {suspended ? (
                            <button
                              type="button"
                              data-testid={`workspace-member-reactivate-${m.user_id}-${role}`}
                              onClick={() => void handleReactivateRole(m, role)}
                              disabled={isPending}
                              className={`btn-secondary ${styles.roleActionBase} ${
                                isPending ? styles.reactivateActionPending : styles.reactivateAction
                              }`}
                            >
                              {t("permissions.members.reactivate", "Reactivate")}
                            </button>
                          ) : (
                            <button
                              type="button"
                              data-testid={`workspace-member-suspend-${m.user_id}-${role}`}
                              onClick={() => requestSuspendRole(m, role)}
                              disabled={isPending}
                              className={`btn-danger ${styles.roleActionBase} ${
                                isPending ? styles.suspendActionPending : styles.suspendAction
                              }`}
                            >
                              {t("permissions.members.suspend", "Suspend")}
                            </button>
                          )}
                        </span>
                      );
                    })}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      {/* Grant form */}
      <div data-testid="permission-grant-form" className={styles.grantForm}>
        <select
          id="permission-user-input"
          data-testid="permission-user-input"
          value={grantUserId}
          onChange={(e) => {
            setGrantUserId(e.target.value);
            clearError("grantUserId");
          }}
          disabled={isGranting || members.length === 0}
          className={`${styles.input} ${styles.inputFlexWide}`}
          {...fieldProps("grantUserId")}
        >
          <option value="">
            {members.length === 0
              ? t("permissions.noMembers", "No workspace members")
              : t("permissions.selectUser", "Select a member…")}
          </option>
          {members.map((m) => (
            <option key={m.user_id} value={m.user_id}>
              {memberLabel(m)}
            </option>
          ))}
        </select>
        <select
          data-testid="permission-artifact-select"
          value={grantArtifactId}
          onChange={(e) => setGrantArtifactId(e.target.value)}
          disabled={isGranting}
          className={styles.input}
        >
          <option value="">
            {t("permissions.workspaceWide", "Workspace-wide (all artifacts)")}
          </option>
          {artifacts.map((a) => (
            <option key={a.id} value={a.id}>
              {a.artifact_type} — {a.id.slice(0, 8)}…
            </option>
          ))}
        </select>
        <select
          data-testid="permission-level-select"
          value={grantLevel}
          onChange={(e) => setGrantLevel(e.target.value as ItemPermissionLevel)}
          disabled={isGranting}
          className={styles.input}
        >
          {LEVELS.map((lvl) => (
            <option key={lvl} value={lvl}>
              {lvl}
            </option>
          ))}
        </select>
        <button
          type="button"
          data-testid="permission-grant-btn"
          onClick={() => void handleGrant()}
          disabled={isGranting}
          className="btn-primary"
        >
          {isGranting ? "…" : `+ ${t("permissions.grant", "Grant")}`}
        </button>
      </div>
      {requiredErrors.grantUserId ? (
        <p
          id={errorId("grantUserId")}
          role="alert"
          data-testid="permission-grant-user-error"
          className={styles.errorText}
        >
          {requiredErrors.grantUserId}
        </p>
      ) : null}

      {/* Filter / list */}
      <div className={styles.filterRow}>
        <select
          data-testid="permission-filter-input"
          value={filterUserId}
          onChange={(e) => {
            const value = e.target.value;
            setFilterUserId(value);
            if (value) void loadPermissions(value);
          }}
          disabled={members.length === 0}
          className={`${styles.input} ${styles.inputFlex}`}
        >
          <option value="">
            {members.length === 0
              ? t("permissions.noMembers", "No workspace members")
              : t("permissions.filterSelect", "Show rules for member…")}
          </option>
          {members.map((m) => (
            <option key={m.user_id} value={m.user_id}>
              {memberLabel(m)}
            </option>
          ))}
        </select>
        <button
          type="button"
          data-testid="permission-load-btn"
          onClick={() => void loadPermissions(filterUserId)}
          disabled={isLoading || !filterUserId.trim()}
          className={`btn-secondary ${styles.outlineButton}`}
        >
          {isLoading ? "…" : t("permissions.load", "Load rules")}
        </button>
      </div>

      {error && (
        <p role="alert" data-testid="permissions-error" className={styles.errorText}>
          {error}
        </p>
      )}

      {hasLoaded && permissions.length === 0 && !isLoading && (
        <p data-testid="permissions-empty" className={styles.emptyText}>
          {t("permissions.empty", "No permission rules for this user.")}
        </p>
      )}

      {permissions.length > 0 && (
        <table data-testid="permissions-table" className={styles.table}>
          <caption className="visually-hidden">{t("common.tableCaption")}</caption>
          <thead>
            <tr>
              <th scope="col" className={styles.th}>
                {t("permissions.user", "User")}
              </th>
              <th scope="col" className={styles.th}>
                {t("permissions.artifact", "Artifact")}
              </th>
              <th scope="col" className={styles.th}>
                {t("permissions.level", "Level")}
              </th>
              <th scope="col" className={styles.th} />
            </tr>
          </thead>
          <tbody>
            {permissions.map((perm) => (
              <tr key={perm.id} data-testid={`permission-row-${perm.id}`}>
                <td className={styles.td}>
                  {members.find((m) => m.user_id === perm.user_id)?.display_name ??
                    `${perm.user_id.slice(0, 8)}…`}
                </td>
                <td className={`${styles.td} ${styles.tdMono}`}>
                  {perm.artifact_id
                    ? `${perm.artifact_id.slice(0, 8)}…`
                    : t("permissions.workspaceWideShort", "workspace-wide")}
                </td>
                <td className={styles.td}>
                  <span
                    className={`${styles.levelChip} ${
                      perm.is_explicit_deny ? styles.levelChipDeny : ""
                    }`}
                  >
                    {perm.permission_level}
                  </span>
                </td>
                <td className={`${styles.td} ${styles.tdRight}`}>
                  <button
                    type="button"
                    data-testid={`permission-revoke-${perm.id}`}
                    onClick={() => setPendingRevokeId(perm.id)}
                    disabled={revokingId === perm.id}
                    className={`btn-danger ${styles.revokeButton}`}
                  >
                    {t("permissions.revoke", "Revoke")}
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}

      {pendingSuspend && (
        <ConfirmDialog
          title={t("permissions.members.suspendConfirmTitle", "Suspend role")}
          message={t(
            "permissions.members.suspendConfirmMessage",
            'Suspend role "{{role}}" for {{member}}? This immediately revokes it; it can be reactivated later.',
            { role: pendingSuspend.role, member: memberLabel(pendingSuspend.member) }
          )}
          confirmLabel={t("permissions.members.suspend", "Suspend")}
          onConfirm={() => void confirmSuspendRole()}
          onCancel={() => setPendingSuspend(null)}
          testId="workspace-member-suspend-confirm"
        />
      )}

      {pendingRevokeId && (
        <ConfirmDialog
          title={t("permissions.revoke", "Revoke")}
          message={t("permissions.revokeConfirm", "Revoke this permission rule?")}
          confirmLabel={t("permissions.revoke", "Revoke")}
          onConfirm={confirmRevoke}
          onCancel={() => setPendingRevokeId(null)}
          testId="permission-revoke-confirm"
        />
      )}
    </section>
  );
}
