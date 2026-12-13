/**
 * ARCH-L1-001 ReactFrontend — TestPlans page (#2448).
 *
 * The ISTQB test-strategy artifact was fully server-side in `1.9.0-beta.12`
 * (REST `/api/v1/test-plans/`, MCP `test_plan.*`, workflow
 * `Entwurf → In Prüfung → Freigegeben → Archiviert`) but had no surface at all:
 * humans could neither read a plan an agent created nor approve it.
 *
 * Deliberately thin: the generic `ArtifactTableView` already renders any
 * attribute-defined item type (columns from the resolved definition, filters,
 * saved views, inline edit and the workflow-transition dialog on the status
 * column). `TestPlan` was added to its item-type union and the workflow map,
 * so this page only adds the route header.
 */
import { useTranslation } from "react-i18next";

import { ArtifactTableView } from "../shared/ArtifactTable";
import { PageHeader } from "../shared/PageHeader";

export default function TestPlansView(): JSX.Element {
  const { t } = useTranslation();

  return (
    <>
      <PageHeader title={t("testPlans.title")} summary={t("testPlans.summary")} />
      <ArtifactTableView itemType="TestPlan" />
    </>
  );
}
