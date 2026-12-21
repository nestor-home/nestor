/**
 * The thread's gestures, as on iMessage, by touch or pen (a mouse hovers and right-clicks instead):
 *
 * - holding a message opens its actions (`onHold`), a small tick felt where the phone vibrates;
 * - a message pulled to the right answers it once pulled far enough (`onReply`): a tick when it gets there, and it
 *   springs back;
 * - the thread pulled to the left shows each message's time on the right, and springs back when let go.
 *
 * The direction is decided on the first moves, once the finger went `LOCK_PX` one way: up or down, the browser
 * scrolls and the gesture is dropped (the container lets the browser pan vertically only, `touch-action: pan-y`, so it
 * cancels the pointer then); sideways, it is the gesture's and nothing scrolls. Holding waits for a still finger.
 * What moves is set on the elements' style while the finger moves, never through React, and goes back with a spring
 * (at once under reduced motion). A message is found by `data-message-id`; the thread moves as `content`, marked
 * `data-revealed` while pulled, which fades the times in by themselves (CSS) rather than restyling the thread at each
 * move; a message pulled says how near it is to answering as `--pulled`.
 * Right-clicking (or a long press the browser reports as a context menu) opens the actions too, unless on a link or
 * over text being selected, which keeps the browser's own menu.
 */
import { type RefCallback, type RefObject, useCallback, useEffect, useRef } from "react";

const LOCK_PX = 10; // how far a finger goes before its direction is decided
const HOLD_MS = 450; // how long a still finger holds a message
const REPLY_PX = 64; // how far a message is pulled to answer it
const PULL_MAX = 96;
const REVEAL_PX = 64; // how far the thread goes to show the times
const SPRING = "transform 320ms cubic-bezier(0.2, 0.9, 0.3, 1.15), --pulled 320ms ease-out";

interface Handlers {
  onHold: (id: string, element: HTMLElement) => void;
  onReply: (id: string) => void;
}

/** How a pull that goes past `limit` slows, as a rubber band. */
function rubber(distance: number, limit: number): number {
  if (distance <= limit) return distance;
  return limit + (distance - limit) * 0.25;
}

const tick = (ms: number) => navigator.vibrate?.(ms);

const ACTIVE = "a[href], button, input, textarea, select, audio, video, summary, [data-no-gesture]";

export function useThreadGestures(
  scroll: RefObject<HTMLElement | null>,
  content: RefObject<HTMLElement | null>,
  handlers: Handlers,
  { reduced, ready }: { reduced: boolean; ready: boolean },
): void {
  const latest = useRef(handlers);
  latest.current = handlers;

  // biome-ignore lint/correctness/useExhaustiveDependencies: once the thread is there (`ready`), its elements are
  useEffect(() => {
    const area = scroll.current;
    if (!area) return;
    let gesture: {
      id: number;
      x: number;
      y: number;
      row: HTMLElement | null;
      lock: "x" | "y" | null;
      hold: ReturnType<typeof setTimeout> | null;
      held: boolean;
      armed: boolean;
    } | null = null;
    let swallowClick = false;

    const settle = (element: HTMLElement | null, reset: () => void) => {
      if (!element) return;
      if (!reduced) {
        element.style.transition = SPRING;
        element.addEventListener("transitionend", () => (element.style.transition = ""), { once: true });
      }
      reset();
    };

    const end = (released: boolean) => {
      if (!gesture) return;
      const { row, lock, armed, hold } = gesture;
      if (hold) clearTimeout(hold);
      if (lock === "x") {
        swallowClick = released; // the click that ends a pull does nothing
        settle(row, () => {
          row?.style.removeProperty("transform");
          row?.style.setProperty("--pulled", "0");
        });
        settle(content.current, () => {
          content.current?.style.removeProperty("transform");
          content.current?.removeAttribute("data-revealed");
        });
        if (released && armed && row?.dataset.messageId) latest.current.onReply(row.dataset.messageId);
      }
      gesture = null;
    };

    const down = (event: PointerEvent) => {
      swallowClick = false; // a pull is followed by no click, or by this one's
      if (event.pointerType === "mouse" || !event.isPrimary || gesture) return;
      const target = event.target as Element;
      const row = target.closest<HTMLElement>("[data-message-id]");
      const hold =
        row && !target.closest(ACTIVE)
          ? setTimeout(() => {
              if (!gesture || gesture.lock) return;
              gesture.held = true;
              tick(10);
              latest.current.onHold(row.dataset.messageId ?? "", row);
            }, HOLD_MS)
          : null;
      gesture = {
        id: event.pointerId,
        x: event.clientX,
        y: event.clientY,
        row,
        lock: null,
        hold,
        held: false,
        armed: false,
      };
    };

    const move = (event: PointerEvent) => {
      if (!gesture || event.pointerId !== gesture.id || gesture.held) return;
      const dx = event.clientX - gesture.x;
      const dy = event.clientY - gesture.y;
      if (!gesture.lock) {
        if (Math.hypot(dx, dy) < LOCK_PX) return;
        if (gesture.hold) clearTimeout(gesture.hold);
        gesture.hold = null;
        gesture.lock = Math.abs(dx) > Math.abs(dy) ? "x" : "y";
        if (gesture.lock === "y") {
          gesture = null; // the browser scrolls
          return;
        }
      }
      if (dx > 0 && gesture.row) {
        const pulled = Math.min(rubber(dx, REPLY_PX), PULL_MAX);
        gesture.row.style.transform = `translateX(${pulled}px)`;
        gesture.row.style.setProperty("--pulled", String(Math.min(1, pulled / REPLY_PX)));
        const armed = pulled >= REPLY_PX;
        if (armed && !gesture.armed) tick(8);
        gesture.armed = armed;
      } else if (dx <= 0) {
        gesture.row?.style.removeProperty("transform");
        const reveal = -Math.min(rubber(-dx, REVEAL_PX), REVEAL_PX * 1.4);
        if (content.current) {
          content.current.style.transform = `translateX(${reveal}px)`;
          if (!("revealed" in content.current.dataset)) content.current.dataset.revealed = ""; // once a pull
        }
        gesture.armed = false;
      }
    };

    const up = (event: PointerEvent) => {
      if (gesture && event.pointerId === gesture.id) end(event.type === "pointerup");
    };

    const click = (event: MouseEvent) => {
      if (!swallowClick) return;
      swallowClick = false;
      event.preventDefault();
      event.stopPropagation();
    };

    const menu = (event: MouseEvent) => {
      const target = event.target as Element;
      const row = target.closest<HTMLElement>("[data-message-id]");
      if (!row || target.closest("a[href]")) return;
      const selected = window.getSelection();
      if (selected && !selected.isCollapsed && row.contains(selected.anchorNode)) return;
      event.preventDefault();
      if (gesture?.held) return; // the hold opened it already
      latest.current.onHold(row.dataset.messageId ?? "", row);
    };

    area.addEventListener("pointerdown", down);
    area.addEventListener("pointermove", move);
    area.addEventListener("pointerup", up);
    area.addEventListener("pointercancel", up);
    area.addEventListener("click", click, true);
    area.addEventListener("contextmenu", menu);
    return () => {
      if (gesture?.hold) clearTimeout(gesture.hold);
      area.removeEventListener("pointerdown", down);
      area.removeEventListener("pointermove", move);
      area.removeEventListener("pointerup", up);
      area.removeEventListener("pointercancel", up);
      area.removeEventListener("click", click, true);
      area.removeEventListener("contextmenu", menu);
    };
  }, [scroll, content, reduced, ready]);
}

/**
 * Moving through the messages from the keyboard, as a feed: one message at a time takes Tab (the last one read, the
 * newest at first), the arrows go to the one before or after, Home and End to the first and the last, and Enter (or
 * the menu key, or Shift+F10) opens its actions.
 */
export function useMessageKeys(onOpen: (id: string, element: HTMLElement) => void): RefCallback<HTMLElement> {
  const latest = useRef(onOpen);
  latest.current = onOpen;

  // the list's own ref: its keys follow it whenever it is drawn again, from its first page on
  return useCallback((root: HTMLElement | null) => {
    if (!root) return;
    const messages = () => [...root.querySelectorAll<HTMLElement>("[data-message-id]")];
    let current: HTMLElement | null = null; // the one that takes Tab
    const take = (element: HTMLElement) => {
      if (current && current !== element) current.tabIndex = -1;
      element.tabIndex = 0;
      current = element;
    };
    // one message takes Tab: the one that had it while it is there, else the newest, as messages come and go (each
    // one a row of the list)
    const keep = () => {
      if (current?.isConnected) return;
      const last = messages().at(-1);
      if (last) take(last);
    };
    keep();
    const observer = new MutationObserver(keep);
    observer.observe(root, { childList: true });

    const key = (event: KeyboardEvent) => {
      const current = (event.target as Element).closest<HTMLElement>("[data-message-id]");
      if (!current || event.target !== current) return;
      const all = messages();
      const at = all.indexOf(current);
      const go = (element: HTMLElement | undefined) => {
        if (!element) return;
        event.preventDefault();
        take(element);
        element.focus();
        element.scrollIntoView({ block: "nearest" });
      };
      if (event.key === "ArrowUp") go(all[at - 1]);
      else if (event.key === "ArrowDown") go(all[at + 1]);
      else if (event.key === "Home") go(all[0]);
      else if (event.key === "End") go(all.at(-1));
      else if (event.key === "Enter" || event.key === "ContextMenu" || (event.key === "F10" && event.shiftKey)) {
        event.preventDefault();
        latest.current(current.dataset.messageId ?? "", current);
      }
    };
    const focus = (event: FocusEvent) => {
      const current = (event.target as Element).closest<HTMLElement>("[data-message-id]");
      if (current && event.target === current) take(current);
    };
    root.addEventListener("keydown", key);
    root.addEventListener("focusin", focus);
    return () => {
      observer.disconnect();
      root.removeEventListener("keydown", key);
      root.removeEventListener("focusin", focus);
    };
  }, []);
}
