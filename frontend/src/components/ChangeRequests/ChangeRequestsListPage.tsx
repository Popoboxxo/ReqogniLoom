/**
 * ARCH-L1-001 ReactFrontend — ChangeRequest list page (#2449).
 *
 * The CR detail surface (`/change-requests/:id`) already existed, but no list:
 * the documented v1 decision was "the entry is a direct link from the reviews
 * queue". A QA pass showed that a CR created by an agent was therefore not
 * discoverable by a human at all, so this page adds the missing index.
 *
 * Deliberately thin: the generic `ArtifactTableView` renders the table
 * (columns from the resolved `ChangeRequest` definition, filters, saved views,
 * inline edit and the CCB workflow transitions on the status column); a row
 * opens the existing detail view.
 */
import { useTranslation } from "react-i18next";
import { useNavigate } from "react-router-dom";

import { ArtifactTableView } from "../shared/ArtifactTable";
import { PageHeader } from "../shared/PageHeader";

export function ChangeRequestsListPage(): JSX.Element {
  const { t } = useTranslation();
  const navigate = useNavigate();

  return (
    <>
      <PageHeader
        title={t("changeRequests.list.title")}
        summary={t("changeRequests.list.summary")}
      />
      <ArtifactTableView
        itemType="ChangeRequest"
        onOpenRow={(row) => navigate(`/change-requests/${row.id}`)}
      />
    </>
  );
}
