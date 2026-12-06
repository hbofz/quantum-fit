import { useEffect, useState } from "react";
import * as copy from "../copy";
import { Frame } from "../ui/Frame";
import { Chevron } from "../ui/glyphs";
import type { InputPreview, SessionActions } from "./actions";
import { useSheetFocus } from "./focus";
import s from "./Shell.module.css";
import i from "./Inspector.module.css";
import { OutputPane } from "./OutputPane";
import type { OutputVersion } from "./types";

const t = copy.site.inputFile;

type Props = {
  name: string;
  preview: SessionActions["preview"];
  /** What Back says: where it returns to. */
  back: string;
  onBack: () => void;
  /** On a phone the file opens as a full-screen sheet. */
  phone?: boolean;
};

/** A file the person attached, shown as published files are, under a row that returns to where they came from. */
export function InputPane({ name, preview, back, onBack, phone = false }: Props) {
  // undefined while the server makes or finds the preview, null when it has no such file
  const [found, setFound] = useState<InputPreview | null>();
  const sheet = useSheetFocus<HTMLDivElement>(phone);
  useEffect(() => {
    let gone = false;
    setFound(undefined);
    preview(name)
      .catch(() => undefined)
      .then((p) => gone || setFound(p ?? null));
    return () => void (gone = true);
  }, [name]);

  const version: OutputVersion | undefined = found
    ? { id: name, version: 1, format: found.format, caption: t.caption, change: "", url: found.downloadUrl, downloadUrl: found.downloadUrl, source: "", bytes: found.bytes, previews: found.previews, at: 0 }
    : undefined;
  const output = version && { title: name, type: "file" as const, versions: [version] };
  const waiting = (
    <div className={s.pane}>
      <Frame title={name}>
        <p className={`${s.caption} t-small`}>{found === undefined ? t.making : copy.outputCopy.noPreview}</p>
      </Frame>
    </div>
  );
  const backButton = (
    <button type="button" className={`btn small quiet ${phone ? s.back : i.back}`} onClick={onBack}>
      <Chevron />
      {back}
    </button>
  );

  if (phone)
    return output && version ? (
      <OutputPane output={output} version={version} onVersion={() => {}} onBack={onBack} />
    ) : (
      <div ref={sheet} className={s.sheet} role="dialog" aria-modal="true" aria-label={name}>
        <div className={s.sheetBar}>{backButton}</div>
        {waiting}
      </div>
    );
  return (
    <div className={s.inputPane}>
      <div className={i.head}>{backButton}</div>
      <div className={s.inputBody}>{output && version ? <OutputPane output={output} version={version} onVersion={() => {}} /> : waiting}</div>
    </div>
  );
}
