import { useEffect, useState } from "react";
import { Frame } from "../ui/Frame";
import s from "./Shell.module.css";
import { Output } from "./outputs/Output";
import { outputVersion } from "./reduce";
import type { OutputType, OutputVersion } from "./types";

type Props = { session: string; artifact: string };
type Found = { title: string; type: OutputType; version: OutputVersion };

const fail = (reason: string) => void (document.body.dataset.error = reason);

/**
 * One published output alone at 1280 by 800, with its caption, as the viewer sees it in its panel, for the server's
 * screenshot. The body carries data-ready once the output and its fonts have drawn, or data-error with the reason it
 * cannot be shown.
 */
export function RenderView({ session, artifact }: Props) {
  const [found, setFound] = useState<Found | null>(null);

  useEffect(() => {
    fetch(`/api/sessions/${encodeURIComponent(session)}/artifacts`)
      .then((r) => (r.ok ? r.json() : r.json().then((body) => Promise.reject(new Error(body.detail)))))
      .then((all: any[]) => {
        const d = all.find((a) => a.id === artifact);
        if (!d) return fail("There is no output by that id.");
        setFound({ title: d.title, type: d.type, version: outputVersion(d, d.at) });
      })
      .catch((e: Error) => fail(e.message || "The outputs of this session could not be read."));
  }, []);

  const ready = () => {
    void document.body.offsetWidth; // lay out first, so every face in use has started loading
    document.fonts.ready.then(() => void (document.body.dataset.ready = "true"));
  };

  if (!found) return null;
  return (
    <div style={{ display: "grid", width: 1280, height: 800, padding: "var(--s4)", boxSizing: "border-box" }}>
      <Frame title={found.title} meta={`Version ${found.version.version}`}>
        {found.version.caption ? <p className={`${s.caption} t-small`}>{found.version.caption}</p> : null}
        <Output type={found.type} version={found.version} title={found.title} onReady={ready} mode="render" />
      </Frame>
    </div>
  );
}
