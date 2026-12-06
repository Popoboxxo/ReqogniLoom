/**
 * ARCH-L1-001 ReactFrontend — redirect for retired routes (#575, #2220).
 *
 * The alias routes in `NavigationShell` exist so old bookmarks and deep links
 * keep landing on the page that replaced them. A plain `<Navigate to="/x" />`
 * silently *drops* the query string, which breaks exactly the deep links the
 * aliases are there for: `/workspace-settings?tab=llm` used to open the LLM
 * prompts tab and instead landed on the default tab (#2263 E2E).
 *
 * This component carries `search` and `hash` over, so the target sees the same
 * parameters the bookmark named — the settings page keeps honouring `?tab=`.
 */

import { Navigate, useLocation } from "react-router-dom";

export interface LegacyRedirectProps {
  /** Current route path of the replacement page, e.g. `/settings`. */
  to: string;
}

export function LegacyRedirect({ to }: LegacyRedirectProps): JSX.Element {
  const location = useLocation();
  return (
    <Navigate
      to={{ pathname: to, search: location.search, hash: location.hash }}
      replace
    />
  );
}

LegacyRedirect.displayName = "LegacyRedirect";
