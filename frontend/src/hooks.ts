import { useQuery, useQueryClient } from "@tanstack/react-query";
import { createContext, useContext, useEffect, useState } from "react";
import { api, type Me } from "./api";

export const MeContext = createContext<Me | null>(null);

export function useMe(): Me {
  const me = useContext(MeContext);
  if (!me) throw new Error("useMe must be used inside the signed-in app");
  return me;
}

export const useCanRespond = () => useMe().user.role !== "viewer";

export const useUsers = () =>
  useQuery({ queryKey: ["users"], queryFn: api.users, staleTime: 5 * 60_000 });

export function useDebounced<T>(value: T, ms: number): T {
  const [settled, setSettled] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setSettled(value), ms);
    return () => clearTimeout(timer);
  }, [value, ms]);
  return settled;
}

/** Re-renders every 30 s so that "2 min ago" stays true. */
export function useNow(): number {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 30_000);
    return () => clearInterval(timer);
  }, []);
  return now;
}

interface LiveMessage {
  type: "resync" | "incident";
  incident_id?: string | null;
}

/**
 * Turns server events into refetches. Events carry no data: they only say what is stale, so
 * a lost or repeated one is harmless. Bursts are merged, because an alert flood can produce
 * dozens of events a second and one refetch covers them all.
 */
export function useLiveUpdates(): boolean {
  const client = useQueryClient();
  const [connected, setConnected] = useState(true);

  useEffect(() => {
    const source = new EventSource("/v1/stream");
    const stale = new Set<string>();
    let everything = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let first = true;

    const flush = () => {
      timer = undefined;
      if (everything) {
        void client.invalidateQueries();
      } else {
        void client.invalidateQueries({ queryKey: ["incidents"] });
        void client.invalidateQueries({ queryKey: ["overview"] });
        stale.forEach((id) => void client.invalidateQueries({ queryKey: ["incident", id] }));
      }
      stale.clear();
      everything = false;
    };

    source.onopen = () => setConnected(true);
    source.onerror = () => {
      setConnected(false);
      // EventSource retries on its own, except after an HTTP error such as 401. Asking who we
      // are sends the person to sign in if the session has ended.
      if (source.readyState === EventSource.CLOSED) {
        void client.invalidateQueries({ queryKey: ["me"] });
      }
    };
    source.onmessage = (event: MessageEvent<string>) => {
      const message = JSON.parse(event.data) as LiveMessage;
      if (message.type === "resync") {
        // The very first one only confirms the connection; the page has just loaded its data.
        if (first) {
          first = false;
          return;
        }
        everything = true;
      } else if (message.incident_id) {
        stale.add(message.incident_id);
      }
      timer ??= setTimeout(flush, 400);
    };
    return () => {
      source.close();
      clearTimeout(timer);
    };
  }, [client]);

  return connected;
}
