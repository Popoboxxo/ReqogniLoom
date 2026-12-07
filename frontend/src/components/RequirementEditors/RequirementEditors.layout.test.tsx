/**
 * #2212 / #2218 — the Requirements page has exactly two layout states and
 * both are the documented SplitView contract (UI_KONZEPT ch. 6.2):
 *
 *   - table view (`viewMode === "table"`) is a page mode: one full-width
 *     column holding the table, no list column width, no empty detail pane;
 *   - list view without a route selection also hands the full width to the
 *     tree, and only a selection builds the 40/60 split.
 *
 * These are unit-level pins of the rendered geometry. The same widths are
 * measured against a real browser in `e2e/tests/master-detail-layout.spec.ts`.
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Route, Routes } from 'react-router-dom';

let mockAuthRoles: string[] = ['editor'];

vi.mock('react-i18next', async (importActual) => {
  const actual = await importActual<typeof import('react-i18next')>();
  return {
    ...actual,
    useTranslation: () => ({
      t: (key: string, fallback?: string) => resolveLocaleKey(key) ?? fallback ?? key,
      i18n: { language: 'de', t: (key: string) => resolveLocaleKey(key) ?? key },
      ready: true,
    }),
  };
});

vi.mock('../../api/client', async (importActual) => {
  const actual = await importActual<typeof import('../../api/client')>();
  return {
    ...actual,
    getList: vi.fn().mockResolvedValue({ results: [], count: 0 }),
    extractErrorMessage: vi.fn().mockReturnValue('Error'),
    extractApiErrorMessage: vi.fn().mockReturnValue('Error'),
    setAuthToken: vi.fn(),
    setUnauthorizedHandler: vi.fn(),
    apiClient: {
      get: vi.fn((path?: string) =>
        Promise.resolve(
          path === '/auth/me/'
            ? {
                user: {
                  id: 'u-1',
                  username: 'tester',
                  email: 't@x.test',
                  first_name: '',
                  last_name: '',
                  is_active: true,
                  tenant_id: 't-1',
                  roles: mockAuthRoles,
                },
                tenant_id: 't-1',
                roles: mockAuthRoles,
              }
            : {}
        )
      ),
      post: vi.fn().mockResolvedValue({}),
      put: vi.fn().mockResolvedValue({}),
      patch: vi.fn().mockResolvedValue({}),
      delete: vi.fn().mockResolvedValue({}),
    },
  };
});

vi.mock('../../api/requirements', () => ({
  requirementsApi: {
    list: vi.fn(),
    listAll: vi.fn(),
    create: vi.fn(),
    update: vi.fn(),
    delete: vi.fn(),
    get: vi.fn(),
    versions: vi.fn().mockResolvedValue([]),
    diff: vi.fn().mockResolvedValue({ fields: [], unchanged: [] }),
    getTransitions: vi.fn().mockResolvedValue({
      current_state: 'draft',
      states: ['draft'],
      allowed_transitions: [],
    }),
    transition: vi.fn().mockResolvedValue({}),
    aiDecomposeNextLevel: vi.fn().mockResolvedValue({ drafts: [], parent_requirement_id: 'req-1' }),
  },
}));

vi.mock('../../api/tracelinks', () => ({
  tracelinksApi: {
    list: vi.fn(),
    listForArtifact: vi.fn().mockResolvedValue({ results: [] }),
    create: vi.fn(),
    delete: vi.fn(),
    impact: vi.fn().mockResolvedValue([]),
  },
}));

vi.mock('../../api/traceability', () => ({
  traceabilityApi: { resolve: vi.fn().mockResolvedValue([]) },
}));

vi.mock('../../api/workspaces', () => ({
  workspacesApi: { list: vi.fn(), downloadPdfReport: vi.fn() },
}));

vi.mock('../../api/testcases', () => ({
  testcasesApi: { list: vi.fn().mockResolvedValue({ results: [], count: 0 }) },
}));

vi.mock('../../api/groups', () => ({
  loadGroupsWithMembers: vi.fn().mockResolvedValue([]),
  groupsApi: {
    list: vi.fn(),
    create: vi.fn(),
    members: vi.fn(),
    addMember: vi.fn(),
    removeMember: vi.fn(),
    moveMember: vi.fn(),
  },
}));

// The table view is a self-fetching slice of its own (ArtifactTableView test
// suite). Here it is only the *occupant* of the full-width column.
vi.mock('../shared/ArtifactTable', async (importActual) => {
  const actual = await importActual<typeof import('../shared/ArtifactTable')>();
  return {
    ...actual,
    ArtifactTableView: ({ itemType }: { itemType: string }) => (
      <div data-testid="artifact-table-view-stub" data-item-type={itemType} />
    ),
  };
});

// The detail column is heavy (form, trace panel, inspector, memory). This
// suite asserts where it is mounted, not what it contains.
vi.mock('./RequirementArtifactForm', () => ({
  RequirementArtifactForm: () => <div data-testid="requirement-form-stub" />,
  REQUIREMENT_ATTRIBUTE_OVERRIDES: {},
}));

vi.mock('./ReqTraceLinkPanel', () => ({
  ReqTraceLinkPanel: () => <div data-testid="req-trace-panel-stub" />,
}));

vi.mock('./SimilarRequirementsPanel', () => ({
  SimilarRequirementsPanel: () => <div data-testid="similar-req-stub" />,
}));

vi.mock('../Memory/ArtifactMemoryPanel', () => ({
  ArtifactMemoryPanel: () => <div data-testid="memory-panel-stub" />,
}));

vi.mock('../shared/BaselineDriftBadge/BaselineDriftBadge', () => ({
  BaselineDriftBadge: () => <div data-testid="drift-badge-stub" />,
}));

vi.mock('../shared/ArtifactInspector', () => ({
  InspectorShell: () => <aside data-testid="inspector-shell-stub" />,
}));

vi.mock('../shared/TraceSpine', () => ({
  TraceSpineFooter: () => <div data-testid="trace-spine-stub" />,
}));

// Must be imported AFTER the vi.mock calls.
import RequirementEditors from './RequirementEditors';
import { requirementsApi } from '../../api/requirements';
import { AuthProvider } from '../../context/AuthContext';
import { WorkspaceProvider } from '../../context/WorkspaceContext';
import { ThemeProvider } from '../../context/ThemeContext';
import { REQUIREMENT_VIEW_MODE_KEY } from './RequirementViewToggle';
import { viewModeStorageKey } from '../ArtifactViews/storage';
import { resolveLocaleKey } from '../../test/i18n-test-helpers';

function installLocalStorageStub(): void {
  const store = new Map<string, string>();
  Object.defineProperty(window, 'localStorage', {
    configurable: true,
    value: {
      getItem: (key: string) => store.get(key) ?? null,
      setItem: (key: string, value: string) => void store.set(key, value),
      removeItem: (key: string) => void store.delete(key),
      clear: () => store.clear(),
    },
  });
}
installLocalStorageStub();

const REQUIREMENT = {
  id: 'req-1',
  workspace_id: 'ws-001',
  artifact_id: 'art-req-1',
  title: 'Brake pressure',
  description: '',
  category: 'functional',
  status: 'draft',
  change_reason: '',
  version: 1,
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
};

function renderEditor(initialEntry = '/requirements'): ReturnType<typeof render> {
  sessionStorage.setItem('reqflow_token', 'test-token');
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });

  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[initialEntry]}>
        <AuthProvider>
          <ThemeProvider>
            <WorkspaceProvider>
              <Routes>
                <Route path="/requirements" element={<RequirementEditors />} />
                <Route path="/requirements/:id" element={<RequirementEditors />} />
              </Routes>
            </WorkspaceProvider>
          </ThemeProvider>
        </AuthProvider>
      </MemoryRouter>
    </QueryClientProvider>
  );
}

async function renderReady(initialEntry = '/requirements'): Promise<ReturnType<typeof render>> {
  const view = renderEditor(initialEntry);
  await waitFor(() => {
    expect(screen.getByTestId('list-toolbar')).toBeInTheDocument();
  });
  return view;
}

/** SplitView's full-width list style (ch. 6.2). */
function expectListAtFullWidth(): HTMLElement {
  const list = screen.getByTestId('splitview-list');
  expect(list.style.flex).toBe('1 1 100%');
  expect(list.style.maxWidth).toBe('100%');
  return list;
}

describe('Requirements master-detail layout (#2212 / #2218)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    sessionStorage.clear();
    window.localStorage.clear();
    mockAuthRoles = ['editor'];
    vi.mocked(requirementsApi.listAll).mockResolvedValue([REQUIREMENT]);
    vi.mocked(requirementsApi.get).mockResolvedValue(REQUIREMENT as never);
  });

  it('list view, no selection: the tree runs at full width and no detail pane exists', async () => {
    await renderReady();

    expectListAtFullWidth();
    expect(screen.queryByTestId('splitview-detail')).not.toBeInTheDocument();
    expect(screen.queryByTestId('tree-width-separator')).not.toBeInTheDocument();
    // The former empty-state detail prompt is gone by design.
    expect(screen.queryByTestId('requirement-select-placeholder')).not.toBeInTheDocument();
  });

  it('a route selection restores the normal 40/60 split', async () => {
    await renderReady('/requirements/req-1');

    await waitFor(() => {
      expect(screen.getByTestId('splitview-detail')).toBeInTheDocument();
    });
    const list = screen.getByTestId('splitview-list');
    expect(list.style.flex).toMatch(/^0 0 \d+px$/);
    expect(screen.getByTestId('tree-width-separator')).toBeInTheDocument();
    expect(
      within(screen.getByTestId('splitview-detail')).getByTestId('requirement-form-stub')
    ).toBeInTheDocument();
  });

  it('table view is a page mode: one full-width column, no list panel width, no detail', async () => {
    const user = userEvent.setup();
    await renderReady();

    // The switch is a page-level control (#2212), not a list-panel tool.
    const toggle = within(screen.getByTestId('page-header')).getByTestId('req-view-toggle');
    await user.click(within(toggle).getByTestId('req-view-toggle-table'));

    await waitFor(() => {
      expect(screen.getByTestId('artifact-table-view-stub')).toBeInTheDocument();
    });

    const list = expectListAtFullWidth();
    expect(within(list).getByTestId('artifact-table-view-stub')).toHaveAttribute(
      'data-item-type',
      'Requirement'
    );
    expect(screen.queryByTestId('splitview-detail')).not.toBeInTheDocument();
    expect(screen.queryByTestId('tree-width-separator')).not.toBeInTheDocument();
    // List-only toolbar controls must not survive into the full-width table.
    expect(screen.queryByTestId('list-toolbar')).not.toBeInTheDocument();
    expect(screen.queryByTestId('req-list-include-deleted')).not.toBeInTheDocument();
    // REQ-219 (#2214): the named ID is persisted under the new per-type key;
    // the legacy key is only ever read (alias), never written.
    expect(window.localStorage.getItem(viewModeStorageKey('Requirement'))).toBe(
      'grid'
    );
    expect(window.localStorage.getItem(REQUIREMENT_VIEW_MODE_KEY)).toBeNull();
  });

  it('a ?view=grid deep link opens the page in the full-width table mode', async () => {
    renderEditor('/requirements?view=grid');

    await waitFor(() => {
      expect(screen.getByTestId('artifact-table-view-stub')).toBeInTheDocument();
    });
    expect(screen.getByTestId('requirements-page')).toHaveAttribute(
      'data-view-mode',
      'grid'
    );
    expectListAtFullWidth();
    expect(screen.queryByTestId('splitview-detail')).not.toBeInTheDocument();
  });

  it('an unknown ?view=<id> falls back to explorer without an error state', async () => {
    await renderReady('/requirements?view=does-not-exist');

    expect(screen.getByTestId('requirements-page')).toHaveAttribute(
      'data-view-mode',
      'explorer'
    );
    expect(screen.getByTestId('splitview-list')).toBeInTheDocument();
    expect(screen.queryByTestId('artifact-table-view-stub')).not.toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('migrates the legacy localStorage value table → grid on first read', async () => {
    window.localStorage.setItem(REQUIREMENT_VIEW_MODE_KEY, 'table');
    renderEditor();

    await waitFor(() => {
      expect(screen.getByTestId('artifact-table-view-stub')).toBeInTheDocument();
    });
    expect(screen.getByTestId('requirements-page')).toHaveAttribute(
      'data-view-mode',
      'grid'
    );
  });

  it('the mode switch is a labelled group with aria-pressed and no focus loss', async () => {
    const user = userEvent.setup();
    await renderReady();

    const toggle = within(screen.getByTestId('page-header')).getByTestId(
      'req-view-toggle'
    );
    expect(toggle).toHaveAttribute('role', 'group');
    expect(toggle).toHaveAccessibleName();

    const listButton = within(toggle).getByTestId('req-view-toggle-list');
    const tableButton = within(toggle).getByTestId('req-view-toggle-table');
    expect(listButton).toHaveAttribute('aria-pressed', 'true');
    expect(tableButton).toHaveAttribute('aria-pressed', 'false');

    listButton.focus();
    await user.click(tableButton);
    expect(tableButton).toHaveAttribute('aria-pressed', 'true');
    expect(listButton).toHaveAttribute('aria-pressed', 'false');
    // The switch itself stays mounted, so the pressed button keeps focus.
    expect(tableButton).toHaveFocus();
  });
});
