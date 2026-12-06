import * as copy from "../copy";
import { bytes } from "../format";
import { Frame } from "../ui/Frame";
import type { FilesListing } from "./actions";
import s from "./Shell.module.css";

const t = copy.site;

type Props = {
  files?: FilesListing;
  /** Opens the step that last used a file the agent made. */
  onFile: (path: string) => void;
  /** Opens a file the person attached. */
  onInput: (name: string) => void;
};

/** The files the person brought, which open to be read, and the files the agent made, which open the step that last used them. */
export function FilesPanel({ files, onFile, onInput }: Props) {
  const inputs = files?.inputs ?? [];
  const outputs = files?.outputs ?? [];
  return (
    <div className={s.filesPane}>
      <Frame title={t.workspace.files}>
        <div className={s.filesBody}>
          {inputs.length || outputs.length ? (
            <>
              <FileList title={t.files.inputs} files={inputs.map((f) => ({ name: f.name, bytes: f.bytes, open: () => onInput(f.name) }))} />
              <FileList title={t.files.made} files={outputs.map((f) => ({ name: f.path, bytes: f.bytes, open: () => onFile(`/workspace/outputs/${f.path}`) }))} />
            </>
          ) : (
            <p className={`${s.quiet} t-small`}>{t.files.noFiles}</p>
          )}
        </div>
      </Frame>
    </div>
  );
}

function FileList({ title, files }: { title: string; files: { name: string; bytes: number; open: () => void }[] }) {
  if (!files.length) return null;
  return (
    <div className={s.fileGroup}>
      <h4 className={`${s.fileGroupTitle} t-caption`}>{title}</h4>
      <ul className={s.files}>
        {files.map((f) => (
          <li key={f.name}>
            <button type="button" className={`${s.fileRow} t-small`} onClick={f.open}>
              <span className={s.fileName}>{f.name}</span>
              <span className={`${s.fileSize} num`}>{bytes(f.bytes)}</span>
            </button>
          </li>
        ))}
      </ul>
    </div>
  );
}
