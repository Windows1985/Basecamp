import { useCallback, useEffect, useState } from "react";

/**
 * GET a JSON endpoint. Returns { data, error, loading, reload }.
 *
 * A 404 means "nothing recorded yet" and gives data = null without an error; any
 * other failure is an error, so a dead server never looks like an empty database.
 * Reloads when the page becomes visible again; old data stays until the new arrives.
 */
export function useApi(path) {
  const [state, setState] = useState({ data: null, error: null, loading: true });
  const [version, setVersion] = useState(0);
  const reload = useCallback(() => setVersion(v => v + 1), []);

  useEffect(() => {
    if (!path) return undefined;
    const abort = new AbortController();
    setState(s => ({ ...s, loading: true }));
    fetch(path, { signal: abort.signal })
      .then(async response => {
        if (response.status === 404) return null;
        // /health answers 503 with a normal body when a service is silent
        if (!response.ok && response.status !== 503) throw new Error(`HTTP ${response.status}`);
        return response.json();
      })
      .then(data => setState({ data, error: null, loading: false }))
      .catch(error => {
        if (error.name !== "AbortError") setState(s => ({ ...s, error, loading: false }));
      });
    return () => abort.abort();
  }, [path, version]);

  useEffect(() => {
    const onVisible = () => document.visibilityState === "visible" && reload();
    document.addEventListener("visibilitychange", onVisible);
    return () => document.removeEventListener("visibilitychange", onVisible);
  }, [reload]);

  return { ...state, reload };
}
