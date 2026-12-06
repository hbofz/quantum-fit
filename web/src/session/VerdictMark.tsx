import type { Fit } from "./types";
import { verdictShape } from "./select";

/**
 * The verdict's mark, a 7 px square in the text colour beside the verdict's words: filled when it fits, its left half
 * filled when it partly fits, an outline when it does not. Never cobalt or ochre, which belong to run data.
 */
export function VerdictMark({ verdict }: { verdict: Fit["verdict"] }) {
  const shape = verdictShape(verdict);
  return (
    <svg width={7} height={7} viewBox="0 0 7 7" aria-hidden="true" style={{ flex: "none" }}>
      {shape === "filled" ? (
        <rect width={7} height={7} fill="currentColor" />
      ) : (
        <>
          <rect x={0.5} y={0.5} width={6} height={6} fill="none" stroke="currentColor" />
          {shape === "half" ? <rect width={3.5} height={7} fill="currentColor" /> : null}
        </>
      )}
    </svg>
  );
}
