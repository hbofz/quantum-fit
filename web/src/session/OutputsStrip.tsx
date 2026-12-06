import { useEffect, useLayoutEffect, useRef, useState, type KeyboardEvent } from "react";
import * as copy from "../copy";
import { Chevron } from "../ui/glyphs";
import { useDismiss } from "./focus";
import s from "./Shell.module.css";
import type { Tab } from "./select";

type Props = {
  tabs: Tab[];
  /** The tab the row is laid out around and Back returns to. */
  selected?: string;
  /** Whether its content is what the workspace shows; while Files or the inspector shows, no tab reads as chosen. */
  showing: boolean;
  onSelect: (id: string) => void;
  /** Whether a rising count shows it; off while the page replays the session's history. */
  counting?: boolean;
};

const t = copy.site.workspace;
/** The gap between tabs in .tabs (base.css). */
const GAP = 4;
/** The widest a tab's title runs before its ellipsis (.tabLabel). */
const LABEL_MAX = 220;
/** How narrow a tab may shrink before it moves to the list after the row; a tab narrower than this keeps its width. */
const TAB_MIN = 120;

/** The width a tab would take with room to spare, read even while the row has shrunk it. */
function fullWidth(tab: HTMLElement) {
  const label = tab.querySelector<HTMLElement>(`.${s.tabLabel}`);
  if (!label) return tab.offsetWidth;
  return tab.offsetWidth - label.offsetWidth + Math.min(label.scrollWidth, LABEL_MAX);
}

/** How long a count shows in the signal colour after it rises. */
const ROSE_MS = 1200;

/** Whether `n` rose in the last moment, so its count can show it; a rise while not `counting` is taken quietly. */
export function useRose(n: number, counting = true): boolean {
  const last = useRef(n);
  const [rose, setRose] = useState(false);
  useEffect(() => {
    const up = counting && n > last.current;
    last.current = n;
    setRose(up);
    if (!up) return;
    const timer = setTimeout(() => setRose(false), ROSE_MS);
    return () => clearTimeout(timer);
  }, [n]);
  return rose;
}

/** A tab's title, with the Quantum tab's count after it. */
function Label({ tab, rose }: { tab: Tab; rose: boolean }) {
  const title = <span className={s.tabLabel}>{tab.title}</span>;
  if (tab.count === undefined) return title;
  return (
    <>
      {title}{" "}
      <span className={`num ${s.count}`} data-rose={rose || undefined}>
        {tab.count}
      </span>
    </>
  );
}

/** A tab's name: the Quantum tab's says how many runs it holds. */
const tabName = (tab: Tab) => (tab.count === undefined ? undefined : copy.site.quantum.tabLabel(tab.count) + (tab.unseen ? `, ${copy.NEW_CONTENT}` : ""));

function Unseen() {
  return (
    <>
      <span className={s.dot} aria-hidden="true" />
      <span className={s.hidden}>, {copy.NEW_CONTENT}</span>
    </>
  );
}

/**
 * The workspace's tabs, in order, with a dot on any not yet looked at. The row holds whole tabs only: the open one,
 * then as many of the others, in order, as fit. A list of every tab follows the row when some are left out.
 */
export function OutputsStrip({ tabs, selected, showing, onSelect, counting = true }: Props) {
  const strip = useRef<HTMLDivElement>(null);
  const more = useRef<HTMLDivElement>(null);
  /** Which tabs are left out of the row. */
  const [out, setOut] = useState<boolean[]>([]);
  const [menu, setMenu] = useState(false);
  const overflows = out.some(Boolean);
  /** Set by a key that moved the selection, so the focus follows it once the row has made room for its tab. */
  const follow = useRef(false);
  const rose = useRose(tabs.find((o) => o.count !== undefined)?.count ?? 0, counting);

  useLayoutEffect(() => {
    const el = strip.current;
    if (!el) return;
    // a tab left out is still laid out, out of the flow, so its width can be read. The row holds as many tabs as fit
    // with their full titles; only when that is fewer than three does it shrink them, down to TAB_MIN, to show three
    const check = () => {
      const tabEls = [...el.querySelectorAll<HTMLElement>('[role="tab"]')];
      const open = tabs.findIndex((o) => o.id === selected);
      const pack = (widths: number[], cap: number) => {
        let room = el.clientWidth + GAP - (widths[open] ?? 0);
        let shown = 1;
        let full = false;
        return widths.map((w, i) => {
          if (i === open) return false;
          full ||= w > room || shown >= cap;
          if (!full) (room -= w), shown++;
          return full;
        });
      };
      const whole = pack(tabEls.map((tab) => fullWidth(tab) + GAP), Infinity);
      const want = Math.min(3, tabEls.length);
      const next = whole.filter((x) => !x).length >= want ? whole : pack(tabEls.map((tab) => Math.min(fullWidth(tab), TAB_MIN) + GAP), want);
      setOut((had) => (had.length === next.length && had.every((x, i) => x === next[i]) ? had : next));
    };
    check();
    const watch = new ResizeObserver(check);
    watch.observe(el);
    return () => watch.disconnect();
  }, [tabs.length, selected]);

  useEffect(() => {
    const tab = strip.current?.querySelector<HTMLElement>('[tabindex="0"]');
    if (!follow.current || !tab || tab.dataset.out) return; // still out of the row: the next layout brings it in
    follow.current = false;
    tab.focus();
  }, [selected, out]);

  const leave = useDismiss(menu, more, () => setMenu(false));

  /** Arrow keys, Home and End move between the tabs, which are one stop in the Tab order. */
  const move = (e: KeyboardEvent<HTMLDivElement>) => {
    const i = tabs.findIndex((o) => o.id === selected);
    // with no tab chosen, the arrows start from either end
    const to = ({ ArrowRight: i + 1, ArrowLeft: i < 0 ? tabs.length - 1 : i - 1, Home: 0, End: tabs.length - 1 } as Record<string, number>)[e.key];
    if (to === undefined || e.altKey || e.ctrlKey || e.metaKey) return;
    e.preventDefault();
    follow.current = true;
    onSelect(tabs[(to + tabs.length) % tabs.length].id);
  };

  return (
    <div className={s.outputs}>
      <div ref={strip} className={`tabs ${s.strip}`} role="tablist" aria-label={t.outputs} onKeyDown={move}>
        {tabs.map((o, i) => (
          <button
            key={o.id}
            type="button"
            role="tab"
            aria-selected={showing && o.id === selected}
            tabIndex={o.id === selected || (!selected && i === 0) ? 0 : -1}
            data-out={out[i] || undefined}
            aria-label={tabName(o)}
            title={o.title}
            onClick={() => onSelect(o.id)}
          >
            <Label tab={o} rose={rose} />
            {o.unseen ? <Unseen /> : null}
          </button>
        ))}
      </div>
      {overflows ? (
        <div
          ref={more}
          className={s.more}
          onBlur={leave}
          onKeyDown={(e) => {
            if (e.key !== "Escape" || !menu) return;
            e.preventDefault(); // the shell's own Escape is not for this
            setMenu(false);
            more.current?.querySelector("button")?.focus();
          }}
        >
          <button type="button" className={`btn small quiet ${s.moreButton}`} aria-expanded={menu} onClick={() => setMenu(!menu)}>
            {t.moreOutputs(tabs.length)}
            <Chevron className={s.progressMore} />
          </button>
          {menu ? (
            <ul className={`popover ${s.menu}`}>
              {tabs.map((o) => (
                <li key={o.id}>
                  <button
                    type="button"
                    className="t-small"
                    aria-current={(showing && o.id === selected) || undefined}
                    aria-label={tabName(o)}
                    autoFocus={o.id === selected}
                    onClick={() => {
                      onSelect(o.id);
                      setMenu(false);
                    }}
                  >
                    <span>
                      <Label tab={o} rose={rose} />
                    </span>
                    {o.unseen ? <Unseen /> : null}
                  </button>
                </li>
              ))}
            </ul>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
