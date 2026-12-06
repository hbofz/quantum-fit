import type { ReactNode } from "react";
import s from "./Frame.module.css";

type Props = { title: string; meta?: string; tools?: ReactNode; later?: string; className?: string; children?: ReactNode };

/** A titled panel; before its content exists it says, quietly, what will appear and when. */
export function Frame({ title, meta, tools, later, className, children }: Props) {
  return (
    <section className={`panel ${s.frame} ${className ?? ""}`} aria-label={title}>
      <div className="panel-head">
        <h3 className="panel-title">{title}</h3>
        {meta ? <span className="panel-meta">{meta}</span> : null}
        {tools ? <div className="panel-tools">{tools}</div> : null}
      </div>
      <div className={s.body}>
        {children}
        {later ? <p className={`${s.later} t-small`} data-later>{later}</p> : null}
      </div>
    </section>
  );
}
