import { useLayoutEffect, useRef, useState, type DragEvent, type ReactNode } from "react";
import * as copy from "../copy";
import { Paperclip } from "./glyphs";
import s from "./Narration.module.css";

/** True when the column is within 24 px of its bottom, so a new item should bring it into view. */
export const shouldFollow = (scrollTop: number, scrollHeight: number, clientHeight: number) =>
  scrollHeight - clientHeight - scrollTop <= 24;

type AskProps = {
  turn: { label: string; text: string; files: string[] };
  /** Opens one of the message's files; without it the names are plain text. */
  onOpenFile?: (name: string) => void;
  /** The file open in the workspace, which reads Showing. */
  showingFile?: string;
};

/** A message from the person: who sent it, its text and the files it brought, each a way to open it when given one. */
export function Ask({ turn, onOpenFile, showingFile }: AskProps) {
  if (!turn.text && !turn.files.length) return null;
  return (
    <blockquote className={s.ask}>
      <span className="t-caption">{turn.label}</span>
      {turn.text ? <p className="t-body">{turn.text}</p> : null}
      {turn.files.length ? (
        <ul className={`${s.files} t-small`}>
          {turn.files.map((f) => (
            <li key={f}>
              {onOpenFile ? (
                <button
                  type="button"
                  className={s.fileLink}
                  aria-label={copy.site.inputFile.open(f)}
                  aria-current={f === showingFile || undefined}
                  onClick={() => onOpenFile(f)}
                >
                  <Paperclip width={14} height={14} />
                  <span className={s.fileName}>{f}</span>
                  {f === showingFile ? <span className={s.fileShowing}>{copy.site.card.showing}</span> : null}
                </button>
              ) : (
                <>
                  <Paperclip width={14} height={14} />
                  {f}
                </>
              )}
            </li>
          ))}
        </ul>
      ) : null}
    </blockquote>
  );
}

type Props = {
  /** The conversation as ready-made items. */
  entries: ReactNode[];
  /** The now line and the composer, pinned below the scrolling items. */
  children?: ReactNode;
  /** Takes files dropped on the column; without it a drop is ignored. */
  onDropFiles?: (files: File[]) => void;
  /** What the column says before the first message. */
  empty: string;
};

/**
 * The conversation column: the items scroll, with the composer pinned below them, centred at --conversation-measure.
 * It follows new items only while the viewer is already at the bottom.
 */
export function Narration({ entries, children, onDropFiles, empty }: Props) {
  const scroller = useRef<HTMLDivElement>(null);
  const content = useRef<HTMLDivElement>(null);
  const following = useRef(true);
  /** The scroller's content and box heights at its last scroll event. */
  const size = useRef({ scroll: 0, client: 0 });
  const [behind, setBehind] = useState(false);
  const [dragging, setDragging] = useState(false);
  const items = entries.length;
  const seen = useRef(items);

  useLayoutEffect(() => {
    const el = scroller.current;
    if (!el) return;
    if (following.current) el.scrollTop = el.scrollHeight;
    else if (items > seen.current) setBehind(true);
    seen.current = items;
  }, [items]);

  // an item growing changes the room; a viewer at the bottom stays there
  useLayoutEffect(() => {
    const el = scroller.current;
    if (!el || !content.current) return;
    const pin = () => {
      if (following.current) el.scrollTop = el.scrollHeight;
    };
    const watch = new ResizeObserver(pin);
    watch.observe(el);
    watch.observe(content.current);
    return () => watch.disconnect();
  }, []);

  const toBottom = () => {
    const el = scroller.current;
    if (el) el.scrollTop = el.scrollHeight;
    setBehind(false);
  };
  const files = (e: DragEvent) => e.dataTransfer.types.includes("Files");

  return (
    <section
      className={s.column}
      aria-label={copy.VIEWS.conversation}
      data-dragging={dragging || undefined}
      onDragOver={(e) => {
        if (!files(e)) return;
        e.preventDefault(); // a file dropped here never replaces the page
        if (onDropFiles) setDragging(true);
      }}
      onDragLeave={(e) => !e.currentTarget.contains(e.relatedTarget as Node) && setDragging(false)}
      onDrop={(e) => {
        if (!files(e)) return;
        e.preventDefault();
        setDragging(false);
        onDropFiles?.([...e.dataTransfer.files]);
      }}
    >
      <div
        ref={scroller}
        className={s.scroll}
        // a scroll that comes with a change in size is the column moving under the viewer (a card closing), so a
        // viewer who was following is taken back to the foot; any other scroll is the viewer's own (a wheel, a key,
        // focus moving, find in page, a screen reader) and decides whether they follow
        onScroll={(e) => {
          const el = e.currentTarget;
          const resized = el.scrollHeight !== size.current.scroll || el.clientHeight !== size.current.client;
          size.current = { scroll: el.scrollHeight, client: el.clientHeight };
          if (resized && following.current) el.scrollTop = el.scrollHeight;
          else following.current = shouldFollow(el.scrollTop, el.scrollHeight, el.clientHeight);
          if (following.current) setBehind(false);
        }}
      >
        <div ref={content} className={s.content}>
          {entries.length === 0 ? <p className={`${s.empty} t-body`}>{empty}</p> : null}
          <div className={s.entries}>{entries}</div>
        </div>
      </div>
      <div className={s.foot}>
        {behind ? (
          <button type="button" className={`${s.behind} btn small quiet`} onClick={toBottom}>
            {copy.NEW_ACTIVITY}
          </button>
        ) : null}
        {children}
      </div>
    </section>
  );
}
