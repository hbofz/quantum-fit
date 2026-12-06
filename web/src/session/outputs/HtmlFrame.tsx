import type { OutputVersion } from "../types";
import s from "./outputs.module.css";

type Props = { version: OutputVersion; title?: string; onLoad?: () => void };

/**
 * A published HTML page, in a frame that may run scripts but has an origin of its own: it cannot reach the app, its
 * cookies or its storage. The frame route serves the page with a CSP that blocks every network request, and nothing
 * here listens for messages from it.
 */
export function HtmlFrame({ version, title, onLoad }: Props) {
  return (
    <iframe
      className={s.frame}
      sandbox="allow-scripts"
      src={`${version.url}/frame`}
      referrerPolicy="no-referrer"
      title={version.caption || title}
      onLoad={onLoad}
    />
  );
}
