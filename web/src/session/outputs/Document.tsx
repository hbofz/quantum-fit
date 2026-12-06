import "katex/dist/katex.min.css";
import Markdown, { type Components } from "react-markdown";
import rehypeKatex from "rehype-katex";
import remarkGfm from "remark-gfm";
import remarkMath from "remark-math";
import { normalise } from "../../format";
import s from "./outputs.module.css";

type Node = { type: string; value?: string; children?: Node[] };

/** Prose set like the rest of the interface: dashes as commas and typographic quotes, code and maths left alone. */
function remarkTidy() {
  const walk = (n: Node) => {
    if (n.type === "text" && n.value) n.value = normalise(n.value);
    n.children?.forEach(walk);
  };
  return walk;
}

const components: Components = {
  table: ({ node: _, ...props }) => (
    <div className="table-wrap">
      <table className="table" {...props} />
    </div>
  ),
  a: ({ node: _, ...props }) => <a {...props} target="_blank" rel="noreferrer" />,
};

/** A published Markdown document, set as a document. Raw HTML in it is dropped, never rendered. */
export function Document({ markdown }: { markdown: string }) {
  return (
    <div className={s.page}>
      <article className={`t-doc ${s.doc}`}>
        <Markdown remarkPlugins={[remarkGfm, remarkMath, remarkTidy]} rehypePlugins={[rehypeKatex]} skipHtml components={components}>
          {markdown}
        </Markdown>
      </article>
    </div>
  );
}
