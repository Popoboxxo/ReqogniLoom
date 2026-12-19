/**
 * ARCH-L1-001 ReactFrontend — UserManagement (multi-user management design spec).
 *
 * leaf_id: COMP-RF-001 (NavigationShell — Settings scope)
 * req_id:  multi-user management design spec (Task 12)
 *
 * Tenant-admin-only admin surface: list/create/activate/deactivate users of
 * the caller's tenant and grant/revoke the tenant-admin role. Consumes
 * `usersApi` (Task 11) exclusively — no direct model access, no new RBAC
 * concept invented client-side.
 *
 * Gating: `useAuth().isTenantAdmin` (backed by the `is_tenant_admin` field
 * this task added to `/api/v1/auth/{login,refresh,me}/`, mirroring how
 * `WorkspaceSettings`/`SystemSettings` gate on the workspace `admin` role).
 * This is UX-only — the real enforcement is server-side
 * (`UserViewSet`/`AuthorizationService.is_tenant_admin`, Task 7-9); a
 * non-admin who somehow reaches this component still gets 403s from every
 * `usersApi` call.
 *
 * `LastAdminError` (409, code `LAST_ADMIN`): the backend
 * (`user_management_views.py`'s `_err()`) returns the project-wide error
 * envelope `{error: {code, message, details}}`, and `apiClient.apiFetch`
 * (client.ts) throws that body directly for a non-2xx response — NOT an
 * axios-style `{response: {status, data}}` wrapper. `error.message` is a
 * fixed-format English sentence ("Cannot complete this action: it would
 * leave {scope} {identifier} with no active admin."); `parseLastAdminMessage`
 * below extracts `{scope, identifier}` from it so the UI can render the
 * LOCALIZED `settings.userManagement.lastAdminError` copy (DE/EN) instead
 * of always leaking the backend's English sentence into a German UI.
 *
 * Until the 2026-08-27 system audit (P1 item 13) `_err()` emitted a FLAT
 * `{error: "<code>", message}` body. Both shapes are still accepted below:
 * `PermissionsSection.tsx` reads the same `LAST_ADMIN` code from
 * `auth_tenancy/rest_workspace_members.py`, which was out of that audit
 * item's scope and still answers flat — so the tolerant read is what keeps
 * the two mirrored components genuinely interchangeable.
 *
 * Styling follows the CSS-Module convention (Dialog/Goals precedent) rather
 * than WorkspaceSettings.tsx's legacy inline object-literal style props —
 * see `UserManagement.module.css` and the UI concept ratchet
 * (frontend/src/test/ui-ratchet.test.ts), which freezes the project-wide
 * inline-style-prop count and fails on any net increase.
 */
import { useState, useEffect, useCallback, useRef } from "react";
import { useTranslation } from "react-i18next";
import { Check } from "lucide-react";
import { useAuth } from "../../../context/AuthContext";
import { usersApi, type ManagedUser } from "../../../api/users";
import { ConfirmDialog } from "../../shared/ConfirmDialog";
import { Dialog } from "../../shared/Dialog";
import { PageHeader } from "../../shared/PageHeader";
import { extractMessage, isLastAdminError, parseLastAdminMessage } from "../../shared/apiError";
import styles from "./UserManagement.module.css";

// ---------------------------------------------------------------------------
// LAST_ADMIN error handling — shared with WorkspaceSettings/PermissionsSection
// ---------------------------------------------------------------------------

// ---------------------------------------------------------------------------
// Component
// ---------------------------------------------------------------------------

export function UserManagement(): JSX.Element {
  const { t } = useTranslation();
  // Keep the latest `t` in a ref so the data-loading/action callbacks below
  // do not depend on it directly (mirrors CreateTraceLinkDialog.tsx): a
  // language switch — or an unstable test-only i18next mock that returns a
  // fresh `t` closure on every render — would otherwise give `reload`/
  // `handleApiError`/`handleCreate` a new identity every render, re-firing
  // the load-on-mount effect in an infinite loop.
  const tRef = useRef(t);
  tRef.current = t;
  const { isTenantAdmin } = useAuth();

  const [users, setUsers] = useState<ManagedUser[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  // Create-user dialog state
  const [showCreateDialog, setShowCreateDialog] = useState(false);
  const [createUsername, setCreateUsername] = useState("");
  const [createEmail, setCreateEmail] = useState("");
  const [createPassword, setCreatePassword] = useState("");
  const [createError, setCreateError] = useState<string | null>(null);
  const [isCreating, setIsCreating] = useState(false);

  // UI-09 (system audit P4): deactivating a user or revoking tenant-admin
  // are destructive/high-impact actions — require an explicit confirmation
  // before firing the request. Activating / granting stay one-click.
  const [pendingDeactivateUser, setPendingDeactivateUser] = useState<ManagedUser | null>(null);
  const [pendingRevokeAdminUser, setPendingRevokeAdminUser] = useState<ManagedUser | null>(null);

  const reload = useCallback(async (): Promise<void> => {
    setIsLoading(true);
    try {
      const list = await usersApi.list();
      setUsers(list);
    } catch {
      setError(tRef.current("errors.generic"));
    } finally {
      setIsLoading(false);
    }
  }, []);

  useEffect(() => {
    // Never fires the tenant-admin-guarded list request for a non-admin —
    // it would only ever 403 (server-side enforcement, this gate is UX only).
    if (!isTenantAdmin) return;
    void reload();
  }, [isTenantAdmin, reload]);

  const handleApiError = useCallback((err: unknown): void => {
    if (isLastAdminError(err)) {
      const lastAdminMessage = extractMessage(err) ?? "";
      const parsed = parseLastAdminMessage(lastAdminMessage);
      setError(
        parsed
          ? tRef.current("settings.userManagement.lastAdminError", {
              scope: parsed.scope,
              identifier: parsed.identifier,
            })
          : // Unparseable sentence (backend wording drift) — fall back to the
            // server's raw text rather than a generic failure, so the user
            // still learns *why* the action was refused.
            lastAdminMessage
      );
      return;
    }
    setError(extractMessage(err) ?? tRef.current("errors.generic"));
  }, []);

  const handleToggleActive = useCallback(
    async (u: ManagedUser): Promise<void> => {
      setError(null);
      try {
        if (u.is_active) {
          await usersApi.deactivate(u.id);
        } else {
          await usersApi.activate(u.id);
        }
        await reload();
      } catch (err) {
        handleApiError(err);
      }
    },
    [reload, handleApiError]
  );

  // Only deactivation is destructive (loses the user's session/access
  // immediately) — activation stays a direct one-click action.
  const requestToggleActive = useCallback(
    (u: ManagedUser): void => {
      if (u.is_active) {
        setPendingDeactivateUser(u);
      } else {
        void handleToggleActive(u);
      }
    },
    [handleToggleActive]
  );

  const confirmDeactivate = useCallback(async (): Promise<void> => {
    if (!pendingDeactivateUser) return;
    const u = pendingDeactivateUser;
    setPendingDeactivateUser(null);
    await handleToggleActive(u);
  }, [pendingDeactivateUser, handleToggleActive]);

  const handleToggleTenantAdmin = useCallback(
    async (u: ManagedUser): Promise<void> => {
      setError(null);
      try {
        if (u.is_tenant_admin) {
          await usersApi.revokeTenantAdmin(u.id);
        } else {
          await usersApi.grantTenantAdmin(u.id);
        }
        await reload();
      } catch (err) {
        handleApiError(err);
      }
    },
    [reload, handleApiError]
  );

  // Only revoking tenant-admin is destructive (loses elevated access
  // immediately) — granting stays a direct one-click action.
  const requestToggleTenantAdmin = useCallback(
    (u: ManagedUser): void => {
      if (u.is_tenant_admin) {
        setPendingRevokeAdminUser(u);
      } else {
        void handleToggleTenantAdmin(u);
      }
    },
    [handleToggleTenantAdmin]
  );

  const confirmRevokeAdmin = useCallback(async (): Promise<void> => {
    if (!pendingRevokeAdminUser) return;
    const u = pendingRevokeAdminUser;
    setPendingRevokeAdminUser(null);
    await handleToggleTenantAdmin(u);
  }, [pendingRevokeAdminUser, handleToggleTenantAdmin]);

  const resetCreateForm = useCallback((): void => {
    setCreateUsername("");
    setCreateEmail("");
    setCreatePassword("");
    setCreateError(null);
  }, []);

  const handleCreate = useCallback(async (): Promise<void> => {
    setIsCreating(true);
    setCreateError(null);
    try {
      await usersApi.create({
        username: createUsername.trim(),
        email: createEmail.trim(),
        password: createPassword,
      });
      setShowCreateDialog(false);
      resetCreateForm();
      await reload();
    } catch (err) {
      setCreateError(extractMessage(err) ?? tRef.current("settings.userManagement.createFailed"));
    } finally {
      setIsCreating(false);
    }
  }, [createUsername, createEmail, createPassword, reload, resetCreateForm]);

  const canSubmitCreate =
    createUsername.trim().length > 0 && createEmail.trim().length > 0 && createPassword.length > 0;

  // #2516: the submit is disabled until all three fields are filled, but the
  // dialog never said which one was missing (and checkValidity() said True
  // because the inputs carried no `required`). Name the missing fields and
  // wire the message to the button.
  const missingCreateFields = [
    createUsername.trim().length === 0 ? t("settings.userManagement.username") : null,
    createEmail.trim().length === 0 ? t("settings.userManagement.email") : null,
    createPassword.length === 0 ? t("settings.userManagement.password") : null,
  ].filter((label): label is string => label !== null);

  if (!isTenantAdmin) {
    return (
      <div className={styles.gatePage} data-testid="user-management">
        <PageHeader title={t("nav.userManagement", "User Management")} />
        <p data-testid="user-management-tenant-admin-only" className={styles.gateMessage}>
          {t("settings.userManagement.tenantAdminOnly")}
        </p>
      </div>
    );
  }

  return (
    <div className={styles.page} data-testid="user-management">
      <PageHeader
        title={t("settings.userManagement.title")}
        summary={t("settings.userManagement.summary", { count: users.length })}
        primaryAction={{
          label: t("users.newUser"),
          prefixWithPlus: true,
          onClick: () => {
            resetCreateForm();
            setShowCreateDialog(true);
          },
          testId: "user-management-create-btn",
        }}
      />

      <section className={styles.card}>
        {isLoading ? (
          <p>{t("loading")}</p>
        ) : (
          /* Issue #2121: a five-column table with two action buttons per row has
             a content minimum of ~800px, wider than the 720px a 768px viewport
             leaves inside <main>. The table must scroll in its own box instead
             of widening the page. */
          <div className={styles.tableScroll} data-testid="user-management-table-scroll">
            <table data-testid="user-management-table" className={styles.table}>
              <thead>
                <tr className={styles.tableHeadRow}>
                  <th scope="col" className={styles.th}>
                    {t("settings.userManagement.username")}
                  </th>
                  <th scope="col" className={styles.th}>
                    {t("settings.userManagement.email")}
                  </th>
                  <th scope="col" className={styles.th}>
                    {t("settings.userManagement.status")}
                  </th>
                  <th scope="col" className={styles.th}>
                    {t("settings.userManagement.tenantAdmin")}
                  </th>
                  <th scope="col" className={styles.th} />
                </tr>
              </thead>
              <tbody>
                {users.length === 0 && (
                  <tr>
                    <td colSpan={5} className={styles.emptyCell}>
                      {t("settings.userManagement.noUsers")}
                    </td>
                  </tr>
                )}
                {users.map((u) => (
                  <tr key={u.id} data-testid={`user-management-row-${u.id}`} className={styles.row}>
                    <td className={styles.td}>{u.username}</td>
                    <td className={styles.td}>{u.email}</td>
                    <td className={styles.td}>
                      {u.is_active
                        ? t("settings.userManagement.active")
                        : t("settings.userManagement.inactive")}
                    </td>
                    <td
                      className={styles.td}
                      aria-label={u.is_tenant_admin ? t("common.yes", "Yes") : t("common.no", "No")}
                    >
                      {u.is_tenant_admin ? <Check aria-hidden="true" size={14} /> : "—"}
                    </td>
                    <td className={styles.tdActions}>
                      <button
                        type="button"
                        data-testid={`user-management-toggle-active-${u.id}`}
                        onClick={() => requestToggleActive(u)}
                        className={`btn-secondary ${styles.actionButton}`}
                      >
                        {u.is_active
                          ? t("settings.userManagement.deactivate")
                          : t("settings.userManagement.activate")}
                      </button>
                      <button
                        type="button"
                        data-testid={`user-management-toggle-admin-${u.id}`}
                        onClick={() => requestToggleTenantAdmin(u)}
                        className={`btn-secondary ${styles.actionButton}`}
                      >
                        {u.is_tenant_admin
                          ? t("settings.userManagement.revokeTenantAdmin")
                          : t("settings.userManagement.grantTenantAdmin")}
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {error && (
        <p role="alert" data-testid="user-management-error" className={styles.error}>
          {error}
        </p>
      )}

      {pendingDeactivateUser && (
        <ConfirmDialog
          title={t("settings.userManagement.deactivateConfirmTitle")}
          message={t("settings.userManagement.deactivateConfirmMessage", {
            username: pendingDeactivateUser.username,
          })}
          confirmLabel={t("settings.userManagement.deactivate")}
          onConfirm={() => void confirmDeactivate()}
          onCancel={() => setPendingDeactivateUser(null)}
          testId="user-management-deactivate-confirm"
        />
      )}

      {pendingRevokeAdminUser && (
        <ConfirmDialog
          title={t("settings.userManagement.revokeTenantAdminConfirmTitle")}
          message={t("settings.userManagement.revokeTenantAdminConfirmMessage", {
            username: pendingRevokeAdminUser.username,
          })}
          confirmLabel={t("settings.userManagement.revokeTenantAdmin")}
          onConfirm={() => void confirmRevokeAdmin()}
          onCancel={() => setPendingRevokeAdminUser(null)}
          testId="user-management-revoke-admin-confirm"
        />
      )}

      {showCreateDialog && (
        <Dialog
          title={t("settings.userManagement.createUser")}
          onClose={() => {
            setShowCreateDialog(false);
            resetCreateForm();
          }}
          testId="user-management-create-dialog"
          footer={
            <div className={styles.dialogFooter}>
              <button
                type="button"
                data-testid="user-management-create-cancel"
                className="btn-secondary"
                onClick={() => {
                  setShowCreateDialog(false);
                  resetCreateForm();
                }}
                disabled={isCreating}
              >
                {t("actions.cancel")}
              </button>
              <button
                type="submit"
                form="user-management-create-form"
                data-testid="user-management-create-submit"
                className="btn-primary"
                disabled={isCreating || !canSubmitCreate}
                aria-describedby={
                  !canSubmitCreate ? "user-management-create-missing-hint" : undefined
                }
              >
                {isCreating ? t("actions.creating") : t("actions.create", "Erstellen")}
              </button>
            </div>
          }
        >
          <form
            id="user-management-create-form"
            className={styles.formGrid}
            onSubmit={(e) => {
              e.preventDefault();
              void handleCreate();
            }}
          >
            <div>
              <label htmlFor="user-management-create-username" className={styles.label}>
                {t("settings.userManagement.username")}
              </label>
              <input
                id="user-management-create-username"
                data-testid="user-management-create-username"
                value={createUsername}
                onChange={(e) => setCreateUsername(e.target.value)}
                className={styles.input}
                disabled={isCreating}
                required
                aria-required="true"
              />
            </div>
            <div>
              <label htmlFor="user-management-create-email" className={styles.label}>
                {t("settings.userManagement.email")}
              </label>
              <input
                id="user-management-create-email"
                data-testid="user-management-create-email"
                type="email"
                value={createEmail}
                onChange={(e) => setCreateEmail(e.target.value)}
                className={styles.input}
                disabled={isCreating}
                required
                aria-required="true"
              />
            </div>
            <div>
              <label htmlFor="user-management-create-password" className={styles.label}>
                {t("settings.userManagement.password")}
              </label>
              <input
                id="user-management-create-password"
                data-testid="user-management-create-password"
                type="password"
                value={createPassword}
                onChange={(e) => setCreatePassword(e.target.value)}
                className={styles.input}
                disabled={isCreating}
                required
                aria-required="true"
              />
            </div>
            {!canSubmitCreate && (
              <p
                id="user-management-create-missing-hint"
                data-testid="user-management-create-missing-hint"
                className={styles.formHint}
                role="status"
              >
                {t("settings.userManagement.createMissingFields", {
                  fields: missingCreateFields.join(", "),
                  defaultValue: "Still needed: {{fields}}",
                })}
              </p>
            )}
            {createError && (
              <p
                role="alert"
                data-testid="user-management-create-error"
                className={styles.formError}
              >
                {createError}
              </p>
            )}
          </form>
        </Dialog>
      )}
    </div>
  );
}

UserManagement.displayName = "UserManagement";
