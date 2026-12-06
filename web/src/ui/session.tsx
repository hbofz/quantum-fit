import { useState } from "react";
import type { Refusal } from "../api";
import * as copy from "../copy";

export function useTheme() {
  const [theme, setTheme] = useState(() => document.documentElement.dataset.theme ?? "light");
  const toggle = () => {
    const next = theme === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    try {
      localStorage.setItem("theme", next);
    } catch {
      // storage can be blocked; the choice then lasts for this page only
    }
    setTheme(next);
  };
  return [theme, toggle] as const;
}

export function EndSession({ onEnd }: { onEnd: () => Promise<Refusal> }) {
  const [asking, setAsking] = useState(false);
  const [ending, setEnding] = useState(false);
  if (!asking)
    return (
      <button type="button" className="btn small quiet" onClick={() => setAsking(true)}>
        {copy.END_SESSION}
      </button>
    );
  return (
    <span style={{ display: "inline-flex", gap: "var(--s1)" }}>
      <button
        type="button"
        className="btn small primary"
        disabled={ending}
        autoFocus
        onClick={async () => {
          setEnding(true);
          if (await onEnd()) setEnding(false);
        }}
      >
        {copy.END_NOW}
      </button>
      <button type="button" className="btn small quiet" onClick={() => setAsking(false)}>
        {copy.KEEP_WORKING}
      </button>
    </span>
  );
}
