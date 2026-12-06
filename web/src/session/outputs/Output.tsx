import { useEffect, useRef, useState } from "react";
import * as copy from "../../copy";
import { Close } from "../../ui/glyphs";
import type { OutputType, OutputVersion } from "../types";
import { Chart } from "./Chart";
import { Document } from "./Document";
import { FilePreview } from "./FilePreview";
import { GeoMap, type MapData } from "./GeoMap";
import { HtmlFrame } from "./HtmlFrame";
import s from "./outputs.module.css";
import { Table } from "./Table";
import type { TableData } from "./table";

type Props = {
  type: OutputType;
  version: OutputVersion;
  /** The output's title, for the frame's and the map's accessible names. */
  title?: string;
  /** Called once, when the output has drawn (or has said it cannot be shown). */
  onReady?: () => void;
  /** "render" is the single view the agent's own check captures: a deck shows its first pages side by side. */
  mode?: "view" | "render";
};

/** The types whose file the client reads and draws itself, and how it reads each. */
const READ: Partial<Record<OutputType, "json" | "text">> = { chart: "json", map: "json", table: "json", document: "text" };

function Unreadable() {
  return (
    <p className={`error ${s.problem}`}>
      <Close />
      <strong>{copy.outputCopy.notShown}</strong>
      {copy.outputCopy.unreadable}
    </p>
  );
}

/** One version of a published output, drawn by the renderer for its type. */
export function Output({ type, version, title = "", onReady, mode = "view" }: Props) {
  const done = useRef(false);
  const ready = () => {
    if (done.current) return;
    done.current = true;
    onReady?.();
  };
  const read = READ[type];
  const [content, setContent] = useState<{ url: string; data: any } | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    if (!read) return;
    let gone = false;
    fetch(version.url)
      .then((r) => (r.ok ? (read === "json" ? r.json() : r.text()) : Promise.reject(new Error(r.statusText))))
      .then((data) => gone || setContent({ url: version.url, data }))
      .catch(() => gone || setFailed(true));
    return () => void (gone = true);
  }, [version.url]);

  // text is drawn as soon as it is read, and a sentence as soon as it is shown
  useEffect(() => void ((failed || (content && (type === "table" || type === "document"))) && ready()), [failed, content]);

  const fail = () => setFailed(true);
  if (failed) return <Unreadable />;
  if (read && content?.url !== version.url) return null;
  const data = content?.data;
  switch (type) {
    case "chart":
      return <Chart key={version.url} spec={data} format={version.format} onReady={ready} onFail={fail} />;
    case "map":
      return <GeoMap key={version.url} data={data as MapData} title={title} onReady={ready} />;
    case "table":
      return <Table table={data as TableData} label={title} />;
    case "document":
      return <Document markdown={data as string} />;
    case "file":
      return <FilePreview key={version.url} version={version} title={title} mode={mode} onReady={ready} />;
    case "image":
      return (
        <div className={s.image}>
          <img src={version.url} alt={version.caption || title} onLoad={ready} onError={fail} />
        </div>
      );
    case "html":
      return <HtmlFrame version={version} title={title} onLoad={ready} />;
  }
}
