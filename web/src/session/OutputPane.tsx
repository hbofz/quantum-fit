import { useRef, useState, type KeyboardEvent } from "react";
import * as copy from "../copy";
import { Frame } from "../ui/Frame";
import { Chevron } from "../ui/glyphs";
import { useDismiss, useSheetFocus } from "./focus";
import s from "./Shell.module.css";
import { Output } from "./outputs/Output";
import type { Output as Published, OutputVersion } from "./types";

const t = copy.site.workspace;

type Props = {
  output: Published;
  version: OutputVersion;
  onVersion: (version: number) => void;
  /** Given on a phone, where the output opens as a full-screen sheet. */
  onBack?: () => void;
};

/** The shown version as a button, "Version 2 of 2", that opens a menu of every version. */
export function VersionMenu({ versions, current, onVersion }: { versions: OutputVersion[]; current: number; onVersion: (v: number) => void }) {
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);

  const leave = useDismiss(open, box, () => setOpen(false));
  const last = versions.at(-1)!.version;

  const close = () => {
    setOpen(false);
    button.current?.focus();
  };
  const keys = (e: KeyboardEvent<HTMLDivElement>) => {
    if (!open) return;
    if (e.key === "Escape") {
      e.preventDefault(); // the shell's own Escape is not for this
      close();
      return;
    }
    const step = ({ ArrowDown: 1, ArrowUp: -1 } as Record<string, number>)[e.key];
    if (!step) return;
    e.preventDefault();
    const items = [...(box.current?.querySelectorAll<HTMLElement>('[role="menuitemradio"]') ?? [])];
    const at = items.indexOf(document.activeElement as HTMLElement);
    // from outside the items, down goes to the first and up to the last
    const to = at < 0 ? (step > 0 ? 0 : items.length - 1) : (at + step + items.length) % items.length;
    items[to]?.focus();
  };

  return (
    <div ref={box} className={s.more} onKeyDown={keys} onBlur={leave}>
      <button
        ref={button}
        type="button"
        className="btn small num"
        aria-label={t.versionButton(current, last)}
        aria-haspopup="menu"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
      >
        {t.versionOf(current, last)}
        <Chevron className={s.progressMore} />
      </button>
      {open ? (
        <div className={`popover ${s.menu} ${s.versionMenu}`} role="menu" aria-label={t.chooseVersion}>
          {versions.map((v) => (
            <button
              key={v.version}
              type="button"
              role="menuitemradio"
              className="t-small num"
              aria-checked={v.version === current}
              autoFocus={v.version === current}
              onClick={() => {
                onVersion(v.version);
                close();
              }}
            >
              {t.versionItem(v.version)}
            </button>
          ))}
        </div>
      ) : null}
    </div>
  );
}

/** One output in its panel, with its versions, a download and full screen; on a phone, a sheet with Back. */
export function OutputPane({ output, version, onVersion, onBack }: Props) {
  const pane = useRef<HTMLDivElement>(null);
  const [drawn, setDrawn] = useState<string>();
  const sheet = useSheetFocus<HTMLDivElement>(!!onBack);
  const versioned = output.versions.length > 1;
  const download = (
    <a className="btn small quiet" href={version.downloadUrl} download>
      {copy.outputCopy.download}
    </a>
  );
  const tools = (
    <>
      {versioned ? <VersionMenu versions={output.versions} current={version.version} onVersion={onVersion} /> : null}
      {onBack ? null : (
        <>
          {download}
          <button type="button" className="btn small quiet" onClick={() => void pane.current?.requestFullscreen?.()}>
            {t.fullScreen}
          </button>
        </>
      )}
    </>
  );
  const frame = (
    <div ref={pane} className={s.pane} data-output data-output-ready={drawn === version.url || undefined}>
      <Frame title={output.title} tools={tools}>
        {versioned && version.change ? (
          <p className={`${s.change} t-small`}>
            <span className={s.newIn}>{t.newIn(version.version)}</span> {version.change}
          </p>
        ) : null}
        {version.caption ? <p className={`${s.caption} t-small`}>{version.caption}</p> : null}
        <Output key={version.url} type={output.type} version={version} title={output.title} onReady={() => setDrawn(version.url)} />
      </Frame>
    </div>
  );
  if (!onBack) return frame;
  return (
    <div ref={sheet} className={s.sheet} role="dialog" aria-modal="true" aria-label={output.title}>
      <div className={s.sheetBar}>
        <button type="button" className={`btn small quiet ${s.back}`} onClick={onBack}>
          <Chevron />
          {t.back}
        </button>
        {download}
      </div>
      {frame}
    </div>
  );
}
