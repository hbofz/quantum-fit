import { useEffect, useLayoutEffect, useRef, useState, type Dispatch, type SetStateAction } from "react";
import type { Refusal } from "../api";
import { composerCopy as c } from "../copy";
import { bytes } from "../format";
import s from "./Composer.module.css";
import { AlertHollow, Close, Paperclip } from "./glyphs";

export const ACCEPT = ".csv,.tsv,.txt,.xlsx,.pdf,.docx,.json";

type Props = {
  files: File[];
  setFiles: Dispatch<SetStateAction<File[]>>;
  onSend: (text: string, files: File[]) => Promise<Refusal>;
  /** Why the composer is off, shown as its placeholder; undefined when it is on. */
  disabled?: string;
  /** The text it opens with; remount it (a new key) to fill it again. */
  initialText?: string;
  placeholder?: string;
  /** Given while the agent works: Stop shows in the row, enabled or not, and interrupts the turn. */
  onStop?: () => Promise<Refusal>;
};

/** Adds files by name; a file with the name of one already attached replaces it. */
export const addFiles = (have: File[], add: File[]) => [...have.filter((f) => !add.some((a) => a.name === f.name)), ...add];

export function Composer({ files, setFiles, onSend, disabled, initialText = "", placeholder = c.placeholder, onStop }: Props) {
  const [text, setText] = useState(initialText);
  const [sending, setSending] = useState(false);
  const [refusal, setRefusal] = useState<{ word: string; text: string }>();
  /** Stop reads as pressed at once, while the call runs (it can take a minute) and after, until the turn ends. */
  const [stopping, setStopping] = useState(false);
  const area = useRef<HTMLTextAreaElement>(null);
  const picker = useRef<HTMLInputElement>(null);
  const off = !!disabled || sending;

  // grows with its text up to the cap set in CSS, then scrolls
  useLayoutEffect(() => {
    const el = area.current;
    if (!el) return;
    el.style.height = "";
    if (text) el.style.height = `${el.scrollHeight}px`; // empty, CSS sizes it to the placeholder where it can
  }, [text]);

  // the next turn offers Stop afresh, and a refused stop goes with the turn it was about
  const stoppable = !!onStop;
  useEffect(() => {
    if (stoppable) return;
    setStopping(false);
    setRefusal((r) => (r?.word === c.notStopped ? undefined : r));
  }, [stoppable]);

  const send = async () => {
    if (off || (!text.trim() && !files.length)) return;
    setSending(true);
    setRefusal(undefined);
    const r = await onSend(text, files);
    setSending(false);
    if (r) return setRefusal({ word: c.notSent, text: r });
    setText("");
    setFiles([]);
  };

  const interrupt = async () => {
    if (!onStop) return;
    setStopping(true);
    setRefusal(undefined);
    const r = await onStop();
    if (!r) return;
    setStopping(false);
    setRefusal({ word: c.notStopped, text: r });
  };

  return (
    <form
      className={s.composer}
      onSubmit={(e) => {
        e.preventDefault();
        void send();
      }}
    >
      {refusal ? (
        <p className="error t-small" role="alert">
          <AlertHollow />
          <strong>{refusal.word}</strong>
          <span>{refusal.text}</span>
        </p>
      ) : null}
      <div className={s.box} data-disabled={off || undefined}>
        {files.length ? (
          <ul className={s.files} aria-label={c.attach}>
            {files.map((f) => (
              <li key={f.name} className={`${s.file} t-small`}>
                <span className={s.name}>{f.name}</span>
                <span className={`${s.size} num`}>{bytes(f.size)}</span>
                <button
                  type="button"
                  className={s.remove}
                  aria-label={c.remove(f.name)}
                  onClick={() => setFiles((have) => have.filter((x) => x !== f))}
                >
                  <Close width={14} height={14} />
                </button>
              </li>
            ))}
          </ul>
        ) : null}
        <div className={s.row}>
          <textarea
            ref={area}
            rows={1}
            className={s.text}
            aria-label={c.label}
            placeholder={disabled ?? placeholder}
            value={text}
            disabled={!!disabled}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                e.preventDefault();
                void send();
              }
            }}
          />
          {onStop ? (
            <button type="button" className="btn small" disabled={stopping} onClick={() => void interrupt()}>
              {stopping ? c.stopping : c.stop}
            </button>
          ) : null}
          {disabled ? null : (
            <>
              <button type="button" className={`btn small quiet ${s.attach}`} onClick={() => picker.current?.click()}>
                <Paperclip />
                {c.attach}
              </button>
              <input
                ref={picker}
                type="file"
                multiple
                accept={ACCEPT}
                hidden
                onChange={(e) => {
                  const picked = [...(e.target.files ?? [])];
                  setFiles((have) => addFiles(have, picked));
                  e.target.value = "";
                }}
              />
              <button type="submit" className="btn small primary" disabled={sending || (!text.trim() && !files.length)}>
                {c.send}
              </button>
            </>
          )}
        </div>
      </div>
    </form>
  );
}
