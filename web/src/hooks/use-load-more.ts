import { type RefObject, useEffect, useRef } from "react";

/**
 * Calls `load` whenever the element it returns comes within `margin` of the view (of `root`, or the window), while
 * `more` holds: a list read page by page as one scrolls to its end. Looked at again each time `more` comes back (false
 * while a page loads): still in view, the next page loads too.
 */
export function useLoadMore<T extends Element>(
  load: () => void,
  { more, margin, root }: { more: boolean; margin: string; root?: RefObject<Element | null> },
): RefObject<T | null> {
  const sentinel = useRef<T>(null);
  const latest = useRef(load);
  latest.current = load;
  useEffect(() => {
    const node = sentinel.current;
    if (!node || !more || typeof IntersectionObserver === "undefined") return;
    const observer = new IntersectionObserver((entries) => entries.some((e) => e.isIntersecting) && latest.current(), {
      root: root?.current ?? null,
      rootMargin: margin,
    });
    observer.observe(node);
    return () => observer.disconnect();
  }, [more, margin, root]);
  return sentinel;
}
