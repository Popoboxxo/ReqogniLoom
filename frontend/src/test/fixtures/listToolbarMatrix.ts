/**
 * Single source of truth for the list-toolbar slot contract (#2222).
 *
 * Every list route composes the shared <ListToolbar> from the same fixed
 * slot set. This fixture is consumed by `src/test/list-toolbar-matrix.test.tsx`
 * (the CI guard) and documents the intentional deviations.
 *
 * Rule:
 *   - `deviation: null`      → every slot listed in `slots` is mandatory.
 *   - `deviation: [...]`     → the named slot MAY be absent, but only because
 *                              it is registered here with a substantive reason.
 *
 * "Missing without a register entry" is a test failure, not a silent omission.
 */

export const TOOLBAR_SLOTS = [
  'leading',
  'search',
  'filters',
  'status',
  'sort',
  'viewMode',
  'actions',
  'lifecycle',
  'count',
] as const;

export type ToolbarSlot = (typeof TOOLBAR_SLOTS)[number];

/** Slots every list page MUST render, regardless of domain. */
export const REQUIRED_SLOTS: readonly ToolbarSlot[] = ['search', 'count'];

/** The three domain-optional axes that need a deviation entry when absent. */
export const OPTIONAL_AXES: readonly ToolbarSlot[] = ['status', 'sort', 'lifecycle'];

export interface ToolbarDeviation {
  slot: ToolbarSlot;
  reason: string;
}

export interface ListPageSpec {
  /** User-facing route (static list route, no `:id` suffix). */
  route: string;
  /** Artifact / item type shown by the page. */
  itemType: string;
  /** Component file relative to `frontend/src/components`. */
  componentFile: string;
  /** Slots this page actually renders today. */
  slots: ToolbarSlot[];
  /** Documented, intentional omissions. Empty array = full contract. */
  deviation: ToolbarDeviation[];
}

const fullContract: ToolbarDeviation[] = [];

export const LIST_PAGES: ListPageSpec[] = [
  {
    route: '/requirements',
    itemType: 'Requirement',
    componentFile: 'RequirementEditors/RequirementList.tsx',
    slots: ['search', 'filters', 'status', 'sort', 'actions', 'lifecycle', 'count'],
    deviation: fullContract,
  },
  {
    route: '/needs',
    itemType: 'StakeholderNeed',
    componentFile: 'NeedsEditors/NeedList.tsx',
    slots: ['search', 'status', 'sort', 'lifecycle', 'count'],
    deviation: fullContract,
  },
  {
    route: '/architecture',
    itemType: 'ArchitectureElement',
    componentFile: 'ArchitectureEditors/ArchitectureEditors.tsx',
    slots: ['search', 'status', 'lifecycle', 'count'],
    deviation: [
      {
        slot: 'sort',
        reason:
          'The architecture tree is ordered by hierarchy (parent/child + drag-drop reorder), not by a flat sort key; a sort select would fight the tree order.',
      },
    ],
  },
  {
    route: '/icds',
    itemType: 'Icd',
    componentFile: 'IcdView/IcdList.tsx',
    slots: ['search', 'sort', 'count'],
    deviation: [
      {
        slot: 'status',
        reason:
          'The ICD list payload carries no status field (workflow mirror exists only on IcdDetail), so there is nothing to filter on yet.',
      },
      {
        slot: 'lifecycle',
        reason: 'ICDs have no soft-delete / outdated state on the list payload.',
      },
    ],
  },
  {
    route: '/adrs',
    itemType: 'Adr',
    componentFile: 'AdrEditors/AdrList.tsx',
    slots: ['search', 'status', 'sort', 'lifecycle', 'count'],
    deviation: fullContract,
  },
  {
    route: '/risks',
    itemType: 'Risk',
    componentFile: 'RiskEditors/RiskList.tsx',
    slots: ['search', 'status', 'sort', 'lifecycle', 'count'],
    deviation: fullContract,
  },
  {
    route: '/issues',
    itemType: 'Issue',
    componentFile: 'IssueEditors/IssueList.tsx',
    slots: ['search', 'status', 'sort', 'lifecycle', 'count'],
    deviation: fullContract,
  },
  {
    route: '/testcases',
    itemType: 'TestCase',
    componentFile: 'TestCaseEditors/TestCaseList.tsx',
    slots: ['search', 'status', 'sort', 'lifecycle', 'count'],
    deviation: fullContract,
  },
  {
    route: '/test-runs',
    itemType: 'TestRun',
    componentFile: 'TestRuns/TestRunsList.tsx',
    slots: ['search', 'status', 'count'],
    deviation: [
      {
        slot: 'sort',
        reason:
          'Test runs are already returned newest-first by the API; no separate sort control is wired.',
      },
      {
        slot: 'lifecycle',
        reason: 'Test runs have no soft-delete / outdated state.',
      },
    ],
  },
  {
    route: '/documents',
    itemType: 'Document',
    componentFile: 'Documents/DocumentList.tsx',
    slots: ['search', 'filters', 'status', 'sort', 'lifecycle', 'count'],
    deviation: fullContract,
  },
  {
    route: '/glossary',
    itemType: 'GlossaryTerm',
    componentFile: 'GlossaryView/GlossaryView.tsx',
    slots: ['search', 'filters', 'status', 'sort', 'count'],
    deviation: [
      {
        slot: 'lifecycle',
        reason: 'Glossary terms are hard-deleted; there is no outdated state to toggle.',
      },
    ],
  },
  {
    route: '/goals',
    itemType: 'Goal',
    componentFile: 'Goals/GoalsTree.tsx',
    slots: ['search', 'status', 'sort', 'count'],
    deviation: [
      {
        slot: 'lifecycle',
        reason:
          'Goals are lineage-versioned and archived through the workflow, not soft-deleted; there is no outdated toggle.',
      },
    ],
  },
  {
    route: '/diagrams',
    itemType: 'Diagram',
    componentFile: 'DiagramView/DiagramList.tsx',
    slots: ['search', 'filters', 'sort', 'count'],
    deviation: [
      {
        slot: 'status',
        reason:
          'Diagrams have no workflow status on the list payload; the domain filter is the diagram type.',
      },
      {
        slot: 'lifecycle',
        reason: 'Diagrams were not soft-deletable when the matrix was captured.',
      },
    ],
  },
  {
    route: '/baselines',
    itemType: 'Baseline',
    componentFile: 'BaselinesView/BaselinesView.tsx',
    slots: ['search', 'filters', 'count'],
    deviation: [
      {
        slot: 'status',
        reason: 'Baselines are immutable snapshots; they have no workflow status.',
      },
      {
        slot: 'sort',
        reason: 'Baselines are ordered newest-first by the API; no client sort control.',
      },
      {
        slot: 'lifecycle',
        reason: 'Baselines are immutable and not soft-deletable.',
      },
    ],
  },
  {
    route: '/reviews',
    itemType: 'Review',
    componentFile: 'Reviews/ReviewQueuePanel.tsx',
    slots: ['search', 'count'],
    deviation: [
      {
        slot: 'status',
        reason:
          'The review queue is already scoped to pending approvals; a status filter would be redundant.',
      },
      {
        slot: 'sort',
        reason:
          'The queue is ordered by approval age (server-defined), not a user-selectable sort.',
      },
      {
        slot: 'lifecycle',
        reason: 'Review queue items are live approvals; there is no outdated state.',
      },
    ],
  },
  {
    route: '/interviews',
    itemType: 'InterviewSession',
    componentFile: 'InterviewEditors/InterviewList.tsx',
    slots: ['search', 'status', 'sort', 'count'],
    deviation: [
      {
        slot: 'lifecycle',
        reason: 'Interviews have an abandoned state, not a soft-delete/outdated state.',
      },
    ],
  },
];

/**
 * Allow-list of non-list consumers that legitimately use <ListToolbar> for a
 * filtered panel but are not one of the 16 primary list routes. A NEW consumer
 * that is not listed here (and not in LIST_PAGES) fails the discovery guard —
 * forcing an explicit matrix decision.
 */
export const NON_LIST_TOOLBAR_CONSUMERS: readonly string[] = [
  'DashboardViews/DashboardViews.tsx',
  'TraceabilityView/TraceabilityView.tsx',
  'WorkItems/WorkItemList.tsx',
];
