import type { SVGProps } from "react";

// Hand-drawn 16 px glyphs on a 16 unit grid, stroked at 1.5 in the current text colour.

type Props = SVGProps<SVGSVGElement>;

function Glyph({ children, ...props }: Props) {
  return (
    <svg
      width={16}
      height={16}
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.5}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden={props["aria-label"] ? undefined : true}
      {...props}
    >
      {children}
    </svg>
  );
}

export const Check = (p: Props) => (
  <Glyph {...p}>
    <path d="M3.5 8.5 6.5 11.5 12.5 4.5" />
  </Glyph>
);

/** A notice's mark: a filled circle in the current colour, holding an exclamation mark in the page colour. */
export const Alert = (p: Props) => (
  <Glyph {...p}>
    <circle cx="8" cy="8" r="8" fill="currentColor" stroke="none" />
    <path d="M8 4v5.2" strokeWidth={1.75} style={{ stroke: "var(--bg)" }} />
    <circle cx="8" cy="11.85" r="1.05" stroke="none" style={{ fill: "var(--bg)" }} />
  </Glyph>
);

/** A step that stopped with an error: a hollow circle holding an exclamation mark, in the current colour. */
export const AlertHollow = (p: Props) => (
  <Glyph {...p}>
    <circle cx="8" cy="8" r="6.25" />
    <path d="M8 4.9v3.6" />
    <circle cx="8" cy="11.1" r="0.9" fill="currentColor" stroke="none" />
  </Glyph>
);

/** A step that was run again: an arrow turning back on itself. */
export const Loop = (p: Props) => (
  <Glyph {...p}>
    <path d="M12.5 6A5 5 0 1 0 13 9" />
    <path d="M12.8 2.8v3.4H9.4" />
  </Glyph>
);

export const Ring = (p: Props) => (
  <Glyph {...p}>
    <circle cx="8" cy="8" r="4.25" />
  </Glyph>
);

export const Paperclip = (p: Props) => (
  <Glyph {...p}>
    <path d="M13 7.6 8.15 12.45a3.1 3.1 0 0 1-4.4-4.4l5.1-5.1a2.05 2.05 0 0 1 2.9 2.9L6.8 10.8a1 1 0 0 1-1.4-1.4l4.4-4.4" />
  </Glyph>
);

export const Sun = (p: Props) => (
  <Glyph {...p}>
    <circle cx="8" cy="8" r="2.75" />
    <path d="M8 1.75v1.5M8 12.75v1.5M1.75 8h1.5M12.75 8h1.5M3.6 3.6l1.05 1.05M11.35 11.35l1.05 1.05M3.6 12.4l1.05-1.05M11.35 4.65l1.05-1.05" />
  </Glyph>
);

export const Moon = (p: Props) => (
  <Glyph {...p}>
    <path d="M13.25 9.6A5.5 5.5 0 1 1 6.4 2.75a4.4 4.4 0 0 0 6.85 6.85Z" />
  </Glyph>
);

export const Close = (p: Props) => (
  <Glyph {...p}>
    <path d="M4.25 4.25 11.75 11.75M11.75 4.25 4.25 11.75" />
  </Glyph>
);

/** A download: a stroke down onto a tray. */
export const Download = (p: Props) => (
  <Glyph {...p}>
    <path d="M8 2.75v7.5M4.75 7 8 10.25 11.25 7M3 13.25h10" />
  </Glyph>
);

/** A group's disclosure mark: a solid triangle on a 10 unit grid, pointing right; rotated a quarter turn when open. */
export const Caret = (p: Props) => (
  <svg width={10} height={10} viewBox="0 0 10 10" fill="currentColor" aria-hidden="true" {...p}>
    <path d="M3 1.5L7.5 5 3 8.5z" />
  </svg>
);

/** A disclosure mark, pointing right; rotated a quarter turn when open. */
export const Chevron = (p: Props) => (
  <Glyph {...p}>
    <path d="M6.25 4.25 10 8l-3.75 3.75" />
  </Glyph>
);

/** A window with a pane on its right: the workspace beside the conversation. */
export const Panel = (p: Props) => (
  <Glyph {...p}>
    <rect x="1.75" y="2.75" width="12.5" height="10.5" rx="1" />
    <path d="M9.75 2.75v10.5" />
  </Glyph>
);

/** The same window with a chevron pushing the pane away to the right: closes the workspace. */
export const PanelClose = (p: Props) => (
  <Glyph {...p}>
    <rect x="1.75" y="2.75" width="12.5" height="10.5" rx="1" />
    <path d="M9.75 2.75v10.5M5 6.25 6.75 8 5 9.75" />
  </Glyph>
);

export const Folder = (p: Props) => (
  <Glyph {...p}>
    <path d="M2 4.5V12a1 1 0 0 0 1 1h10a1 1 0 0 0 1-1V6a1 1 0 0 0-1-1H8L6.5 3.5H3A1 1 0 0 0 2 4.5Z" />
  </Glyph>
);

/** The way into an output: a stroke ending in an open head, pointing right, on a 14 unit grid. */
export const Arrow = (p: Props) => (
  <Glyph width={14} height={14} viewBox="0 0 14 14" strokeWidth={1.6} {...p}>
    <path d="M2 7h9.5M8 3.5 11.5 7 8 10.5" />
  </Glyph>
);

/** A written document: a page with lines of text. */
export const DocumentLines = (p: Props) => (
  <Glyph {...p}>
    <path d="M3.75 1.75h6l2.5 2.5v10h-8.5Z" />
    <path d="M6 7h4M6 9.5h4M6 12h2.5" />
  </Glyph>
);

/** A file such as a workbook or deck: a page with its corner folded, holding a grid. */
export const FileSheet = (p: Props) => (
  <Glyph {...p}>
    <path d="M3.75 1.75h5.5l3 3v9.5h-8.5Z" />
    <path d="M9.25 1.75v3h3" />
    <path d="M6 8h4.5M6 11h4.5M8.25 8v4.5" />
  </Glyph>
);

/** An image: a frame with a hill and a sun. */
export const Picture = (p: Props) => (
  <Glyph {...p}>
    <rect x="1.75" y="2.75" width="12.5" height="10.5" rx="1" />
    <path d="m1.75 11 3.75-3.75 3 3 2-2 3.75 3.75" />
    <circle cx="10.5" cy="6" r="1.1" />
  </Glyph>
);

/** A web page: a window with its title bar. */
export const Page = (p: Props) => (
  <Glyph {...p}>
    <rect x="1.75" y="2.75" width="12.5" height="10.5" rx="1" />
    <path d="M1.75 5.75h12.5" />
  </Glyph>
);

/** A new thing: a plus. */
export const Plus = (p: Props) => (
  <Glyph {...p}>
    <path d="M8 3v10M3 8h10" />
  </Glyph>
);

/** A list to open: three lines. */
export const Menu = (p: Props) => (
  <Glyph {...p}>
    <path d="M2.75 4.25h10.5M2.75 8h10.5M2.75 11.75h10.5" />
  </Glyph>
);
