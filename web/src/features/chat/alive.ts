/**
 * The agent's face in the thread, alive: one talks to someone. It looks at the composer and follows the caret while
 * the person writes, follows the pointer a little when nothing happens, perks up when a message is sent, looks up and
 * away while it thinks, down toward its words while it writes them, and reacts when a message of its arrives. Its own
 * life (breath, blinks, small glances) comes from the character. Under reduced motion it holds its pose and follows
 * nothing.
 */
import type { NestorController } from "@nestor-home/character";
import { type RefObject, useCallback, useEffect, useRef } from "react";
import type { FigureState } from "@/components/agent-figure";

/** How far it turns toward what it follows: a little, its head stays with the thread. */
const FOLLOW = 0.45;

function reduced(): boolean {
  return typeof matchMedia === "function" && matchMedia("(prefers-reduced-motion: reduce)").matches;
}

function centreOf(controller: NestorController): { x: number; y: number } {
  const box = controller.element.getBoundingClientRect();
  return { x: box.left + box.width / 2, y: box.top + box.height / 2 };
}

/** Toward a point, but only part of the way. */
function glance(controller: NestorController, x: number, y: number): void {
  const centre = centreOf(controller);
  controller.lookAt(centre.x + (x - centre.x) * FOLLOW, centre.y + (y - centre.y) * FOLLOW);
}

/** Where the caret stands in `box`, if the selection is there. */
function caretIn(box: HTMLElement): { x: number; y: number } | null {
  const selection = document.getSelection();
  if (!selection?.rangeCount || !box.contains(selection.anchorNode)) return null;
  const rect = selection.getRangeAt(0).getBoundingClientRect();
  if (!rect.width && !rect.height && !rect.x && !rect.y) return null;
  return { x: rect.left, y: rect.top + rect.height / 2 };
}

export function useAlive({
  figure,
  composer,
  sent,
  arrived,
}: {
  figure: FigureState;
  /** what the person writes in */
  composer: RefObject<HTMLElement | null>;
  /** messages sent from this page, counted: each one perks it up */
  sent: number;
  /** its messages in the thread, counted: a new one makes it react */
  arrived: number;
}): (controller: NestorController) => void {
  const controller = useRef<NestorController | null>(null);
  const onReady = useCallback((ready: NestorController) => {
    controller.current = ready;
  }, []);

  // a pose for each state
  useEffect(() => {
    const face = controller.current;
    if (!face) return;
    const centre = centreOf(face);
    switch (figure) {
      case "listening": {
        const box = composer.current;
        const caret = box ? caretIn(box) : null;
        if (caret) glance(face, caret.x, caret.y);
        else if (box) face.lookAt(box);
        face.lean(0);
        break;
      }
      case "thinking": // up and away, its head tilted
        face.lookAt(centre.x + 240, centre.y - 200).lean(-6);
        break;
      case "working": // down at its work
        face.lookAt(centre.x - 200, centre.y + 120).lean(3);
        break;
      case "speaking": // toward the words it writes, below
        face.lookAt(centre.x, centre.y + 360).lean(0);
        break;
      case "concerned":
        face.center().lean(-4);
        break;
      default:
        face.center().lean(0);
    }
  }, [figure, composer]);

  // while the person writes, its eyes follow the caret; at rest, the pointer, a little
  useEffect(() => {
    if (reduced() || (figure !== "listening" && figure !== "idle")) return;
    let frame = 0;
    const later = (run: () => void) => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(run);
    };
    const onCaret = () =>
      later(() => {
        const face = controller.current;
        const box = composer.current;
        const caret = box ? caretIn(box) : null;
        if (face && caret) glance(face, caret.x, caret.y);
      });
    const onPointer = (event: PointerEvent) =>
      later(() => {
        if (controller.current) glance(controller.current, event.clientX, event.clientY);
      });
    const onLeave = () => later(() => controller.current?.center());
    const fine = typeof matchMedia === "function" && matchMedia("(pointer: fine)").matches;
    if (figure === "listening") {
      document.addEventListener("selectionchange", onCaret);
      document.addEventListener("input", onCaret);
    } else if (fine) {
      window.addEventListener("pointermove", onPointer, { passive: true });
      document.documentElement.addEventListener("pointerleave", onLeave);
    }
    return () => {
      cancelAnimationFrame(frame);
      document.removeEventListener("selectionchange", onCaret);
      document.removeEventListener("input", onCaret);
      window.removeEventListener("pointermove", onPointer);
      document.documentElement.removeEventListener("pointerleave", onLeave);
    };
  }, [figure, composer]);

  // a message sent: it perks up
  const sentBefore = useRef(sent);
  useEffect(() => {
    if (sent > sentBefore.current) controller.current?.gesture("bob");
    sentBefore.current = sent;
  }, [sent]);

  // a message of its arrives: a blink and a nod of the head
  const arrivedBefore = useRef(arrived);
  useEffect(() => {
    const face = controller.current;
    const before = arrivedBefore.current;
    arrivedBefore.current = arrived;
    if (!face || arrived <= before || before === 0) return;
    face.blink().lean(5);
    const back = setTimeout(() => face.lean(0), 420);
    return () => clearTimeout(back);
  }, [arrived]);

  return onReady;
}
