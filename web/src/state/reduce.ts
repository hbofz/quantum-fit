// Helpers that edit a session's conversation in place of the old one, so unchanged parts keep their identity. Each one
// replaces what it changes on `n` and never writes into an object `n` shares with the old state.

import type { GroupItem, Item, Turn } from "./types";

/** Anything holding a conversation. */
type Conversation = { turns: Turn[] };

/** A copy of the current turn, put in place of the old one; a turn with no message of its own if none exists. */
export function editTurn(n: Conversation, at: number): Turn {
  const prev = n.turns.at(-1);
  const t: Turn = prev ? { ...prev, items: [...prev.items] } : { text: "", files: [], at, items: [] };
  n.turns = [...n.turns.slice(0, -1), t];
  return t;
}

export const push = (n: Conversation, at: number, item: Item) => void editTurn(n, at).items.push(item);

const openGroup = (t: Turn | undefined) =>
  t ? t.items.findLastIndex((i) => i.kind === "group" && i.finishedAt === undefined) : -1;

/** Applies `fn` to the specialist group still open in the current turn; false when there is none. */
export function editGroup(n: Conversation, fn: (g: GroupItem) => GroupItem): boolean {
  const i = openGroup(n.turns.at(-1));
  if (i < 0) return false;
  const t = editTurn(n, 0);
  t.items[i] = fn(t.items[i] as GroupItem);
  return true;
}

/** Closes every group and step still open, as the session ends with them unfinished. */
export function closeAll(n: Conversation, at: number) {
  const open = (i: Item) => i.kind === "group" && (i.finishedAt === undefined || i.steps.some((st) => st.finishedAt === undefined));
  if (!n.turns.some((t) => t.items.some(open))) return;
  n.turns = n.turns.map((t) =>
    !t.items.some(open)
      ? t
      : {
          ...t,
          items: t.items.map((i) =>
            i.kind === "group" && open(i)
              ? { ...i, finishedAt: i.finishedAt ?? at, steps: i.steps.map((st) => (st.finishedAt === undefined ? { ...st, finishedAt: at } : st)) }
              : i,
          ),
        },
  );
}
