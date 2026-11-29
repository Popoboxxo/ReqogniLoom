/**
 * `useRequirementDerive` unit test (issue #2110).
 *
 * The manual "Ableiten" action moved out of `ReqTraceLinkPanel`'s tail into the
 * route's detail toolbar, because at 1440x900 its trigger sat at y≈3000 of a
 * 3791px detail scroll (y≈4660 in the beta.8 finding's extended workspace) and
 * could only be found by scrolling three screens. The state moved with it into
 * this hook, so the trigger can render at the top of the pane while still
 * navigating to the derived requirement.
 *
 * What this file pins — the parts the move could silently break:
 *   1. the two client-side validations the panel performed (title, then
 *      architecture element) still fire, with the same i18n keys,
 *   2. a valid submit calls the same endpoint with the same payload, then
 *      closes, notifies the page and navigates to the derived requirement,
 *   3. a server rejection is shown inline as the server's own message,
 *   4. the architecture-element options are fetched at most once, and only
 *      when the form is opened (not on mount — see the hook's docstring).
 */

import { describe, it, expect, vi, beforeEach } from 'vitest';
import { renderHook, act, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { MemoryRouter, useLocation } from 'react-router-dom';

vi.mock('../../api/architecture', () => ({
  architectureApi: { list: vi.fn() },
}));
vi.mock('../../api/requirements', () => ({
  requirementsApi: { derive: vi.fn() },
}));

import { architectureApi } from '../../api/architecture';
import { requirementsApi } from '../../api/requirements';
import { useRequirementDerive } from './use-requirement-derive';

const mockArchitectureList = vi.mocked(architectureApi.list);
const mockDerive = vi.mocked(requirementsApi.derive);

/** Minimal `TFunction` stand-in: returns the key, which is what we assert on. */
const t = ((key: string) => key) as unknown as Parameters<
  typeof useRequirementDerive
>[0]['t'];

const ARCH_ELEMENT = {
  id: 'arch-1',
  workspace_id: 'ws-1',
  title: 'System A',
  artifact_id: 'art-1',
} as never;

let location: { pathname: string } = { pathname: '' };
function LocationProbe(): null {
  location = useLocation();
  return null;
}

function wrapper({ children }: { children: ReactNode }): JSX.Element {
  return (
    <MemoryRouter initialEntries={['/requirements/req-1']}>
      <LocationProbe />
      {children}
    </MemoryRouter>
  );
}

function renderDerive(overrides: { onDerived?: () => void } = {}) {
  const onDerived = overrides.onDerived ?? vi.fn();
  const view = renderHook(
    () =>
      useRequirementDerive({
        requirementId: 'req-1',
        workspaceId: 'ws-1',
        onDerived,
        t,
      }),
    { wrapper },
  );
  return { ...view, onDerived };
}

beforeEach(() => {
  vi.clearAllMocks();
  location = { pathname: '/requirements/req-1' };
  mockArchitectureList.mockResolvedValue({ results: [ARCH_ELEMENT] } as never);
  mockDerive.mockResolvedValue({
    requirement: { id: 'req-2' },
    trace_link_ids: [],
  } as never);
});

describe('useRequirementDerive (#2110 — moved out of ReqTraceLinkPanel)', () => {
  it('opens a cleared form and loads the architecture-element options once', async () => {
    const { result } = renderDerive();

    expect(result.current.isOpen).toBe(false);
    // Lazy by contract: nothing is fetched before the form is opened.
    expect(mockArchitectureList).not.toHaveBeenCalled();

    act(() => result.current.open());
    expect(result.current.isOpen).toBe(true);
    expect(result.current.title).toBe('');
    expect(result.current.architectureElementId).toBe('');

    await waitFor(() =>
      expect(result.current.architectureElements).toEqual([ARCH_ELEMENT]),
    );
    expect(mockArchitectureList).toHaveBeenCalledWith('ws-1');

    // Re-opening (cancel -> open) does not re-fetch.
    act(() => result.current.cancel());
    expect(result.current.isOpen).toBe(false);
    act(() => result.current.open());
    expect(mockArchitectureList).toHaveBeenCalledTimes(1);
  });

  it('refuses a blank title with the panel’s own message', async () => {
    const { result } = renderDerive();
    act(() => result.current.open());
    await waitFor(() => expect(result.current.architectureElements).toHaveLength(1));
    act(() =>
      result.current.submit({
        preventDefault: vi.fn(),
      } as unknown as Parameters<typeof result.current.submit>[0]),
    );

    expect(result.current.error).toBe('traceability.deriveTitleRequired');
    expect(mockDerive).not.toHaveBeenCalled();
  });

  it('refuses a missing architecture element with the panel’s own message', async () => {
    const { result } = renderDerive();
    act(() => result.current.open());
    await waitFor(() => expect(result.current.architectureElements).toHaveLength(1));
    act(() => result.current.setTitle('ABL-1'));
    act(() =>
      result.current.submit({
        preventDefault: vi.fn(),
      } as unknown as Parameters<typeof result.current.submit>[0]),
    );

    expect(result.current.error).toBe('traceability.deriveArchitectureElementRequired');
    expect(mockDerive).not.toHaveBeenCalled();
  });

  it('derives with the same payload, then closes, notifies and navigates', async () => {
    const { result, onDerived } = renderDerive();
    act(() => result.current.open());
    await waitFor(() => expect(result.current.architectureElements).toHaveLength(1));
    act(() => result.current.setTitle('  ABL-1  '));
    act(() => result.current.setArchitectureElementId('arch-1'));

    act(() =>
      result.current.submit({
        preventDefault: vi.fn(),
      } as unknown as Parameters<typeof result.current.submit>[0]),
    );

    await waitFor(() => expect(location.pathname).toBe('/requirements/req-2'));
    expect(mockDerive).toHaveBeenCalledWith('req-1', {
      title: 'ABL-1',
      architecture_element_id: 'arch-1',
    });
    expect(onDerived).toHaveBeenCalledTimes(1);
    expect(result.current.isOpen).toBe(false);
    expect(result.current.title).toBe('');
  });

  it('shows a server rejection inline and keeps the form open', async () => {
    mockDerive.mockRejectedValue({
      error: { message: 'Architecture element is outdated' },
    } as never);
    const { result, onDerived } = renderDerive();
    act(() => result.current.open());
    await waitFor(() => expect(result.current.architectureElements).toHaveLength(1));
    act(() => result.current.setTitle('ABL-1'));
    act(() => result.current.setArchitectureElementId('arch-1'));

    act(() =>
      result.current.submit({
        preventDefault: vi.fn(),
      } as unknown as Parameters<typeof result.current.submit>[0]),
    );

    await waitFor(() =>
      expect(result.current.error).toBe('Architecture element is outdated'),
    );
    expect(result.current.isOpen).toBe(true);
    expect(onDerived).not.toHaveBeenCalled();
    expect(location.pathname).toBe('/requirements/req-1');
  });
});
