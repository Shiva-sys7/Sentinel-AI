import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { lazy, Suspense } from "react";
import { Navigate, NavLink, Route, Routes } from "react-router";
import { api, ApiError } from "./api";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { ErrorNote } from "./components/ui";
import { MeContext, useLiveUpdates, useMe } from "./hooks";
import { IncidentsPage } from "./pages/Incidents";
import { LoginPage } from "./pages/Login";

const RunbooksPage = lazy(() => import("./pages/Runbooks"));
const InsightsPage = lazy(() => import("./pages/Insights"));
const SettingsPage = lazy(() => import("./pages/Settings"));

export function App() {
  const me = useQuery({ queryKey: ["me"], queryFn: api.me, staleTime: Infinity });

  if (me.error instanceof ApiError && me.error.status === 401) return <LoginPage />;
  if (me.data) {
    return (
      <MeContext value={me.data}>
        <Shell />
      </MeContext>
    );
  }
  return (
    <main className="centered">
      {me.error ? <ErrorNote error={me.error} retry={() => void me.refetch()} /> : <p>Loading</p>}
    </main>
  );
}

function Shell() {
  const { user, tenant_name } = useMe();
  const client = useQueryClient();
  const connected = useLiveUpdates();
  const logout = useMutation({
    mutationFn: api.logout,
    // Drop everything cached, so the next person on this computer cannot see it.
    onSettled: () => {
      client.clear();
      location.assign("/");
    },
  });

  return (
    <div className="shell">
      <a className="skip" href="#main">
        Skip to content
      </a>
      <header className="topbar">
        <span className="brand">
          <img src="/icon.svg" alt="" width="24" height="24" />
          Sentinel
        </span>
        <nav aria-label="Main">
          <NavLink to="/incidents">Incidents</NavLink>
          <NavLink to="/runbooks">Runbooks</NavLink>
          <NavLink to="/insights">Insights</NavLink>
          {user.role === "admin" && <NavLink to="/settings">Settings</NavLink>}
        </nav>
        <div className="account">
          <span>
            {user.name}, {tenant_name}
          </span>
          <button className="quiet" onClick={() => logout.mutate()} disabled={logout.isPending}>
            Sign out
          </button>
        </div>
      </header>
      {!connected && (
        <p className="offline" role="status">
          Live updates are paused. Reconnecting; what you see may be out of date.
        </p>
      )}
      <main id="main" tabIndex={-1}>
        <ErrorBoundary>
          <Suspense fallback={<p className="pad">Loading</p>}>
            <Routes>
              <Route path="/incidents/:id?" element={<IncidentsPage />} />
              <Route path="/runbooks/:id?" element={<RunbooksPage />} />
              <Route path="/insights" element={<InsightsPage />} />
              {user.role === "admin" && <Route path="/settings" element={<SettingsPage />} />}
              <Route path="*" element={<Navigate to="/incidents" replace />} />
            </Routes>
          </Suspense>
        </ErrorBoundary>
      </main>
    </div>
  );
}
