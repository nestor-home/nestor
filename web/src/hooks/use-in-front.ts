import { useEffect, useState } from "react";

const inFront = () => document.visibilityState === "visible" && document.hasFocus();

/** Whether the page is in front of the person: visible, and the window focused. */
export function useInFront(): boolean {
  const [front, setFront] = useState(inFront);
  useEffect(() => {
    const changed = () => setFront(inFront());
    document.addEventListener("visibilitychange", changed);
    window.addEventListener("focus", changed);
    window.addEventListener("blur", changed);
    return () => {
      document.removeEventListener("visibilitychange", changed);
      window.removeEventListener("focus", changed);
      window.removeEventListener("blur", changed);
    };
  }, []);
  return front;
}
