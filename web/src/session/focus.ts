import { useEffect, useRef, type FocusEvent, type RefObject } from "react";

/**
 * For a sheet or drawer: while `open`, focus moves to its first control (Back or Close), and goes back to whatever
 * opened it when it closes.
 */
export function useSheetFocus<T extends HTMLElement>(open: boolean) {
  const ref = useRef<T>(null);
  useEffect(() => {
    if (!open) return;
    const opener = document.activeElement as HTMLElement | null;
    ref.current?.querySelector<HTMLElement>("button, a[href]")?.focus();
    return () => {
      if (opener?.isConnected) opener.focus();
    };
  }, [open]);
  return ref;
}

/**
 * For a menu that opens from a button: while `open`, a press outside `box`, the focus moving out of it, or the window
 * losing the focus (a click into an output's frame) calls `close`. The returned handler is the wrapper's onBlur.
 */
export function useDismiss(open: boolean, box: RefObject<HTMLElement | null>, close: () => void) {
  useEffect(() => {
    if (!open) return;
    // a press elsewhere leaves the focus where the press put it
    const away = (e: PointerEvent) => !box.current?.contains(e.target as Node) && close();
    document.addEventListener("pointerdown", away);
    addEventListener("blur", close);
    return () => {
      document.removeEventListener("pointerdown", away);
      removeEventListener("blur", close);
    };
  }, [open]);
  // a press on the menu's own padding moves the focus nowhere, and keeps it open
  return (e: FocusEvent) => {
    if (open && e.relatedTarget && !box.current?.contains(e.relatedTarget)) close();
  };
}
