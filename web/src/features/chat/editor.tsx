/**
 * The composer's text, a TipTap editor: plain paragraphs, and executors named with `@` as tags that are one piece
 * (the executor's mark and name), deleted at once. Typing `@` offers the executors plugged in; the arrows choose,
 * Enter or Tab writes the tag, Escape closes. Enter sends, Shift+Enter goes to the line. What is sent is the text,
 * each tag written back as `@name`.
 */
import { useQuery } from "@tanstack/react-query";
import { Extension, type JSONContent } from "@tiptap/core";
import Document from "@tiptap/extension-document";
import HardBreak from "@tiptap/extension-hard-break";
import MentionNode from "@tiptap/extension-mention";
import Paragraph from "@tiptap/extension-paragraph";
import Text from "@tiptap/extension-text";
import { Placeholder } from "@tiptap/extensions";
import {
  EditorContent,
  type NodeViewProps,
  NodeViewWrapper,
  ReactNodeViewRenderer,
  useEditor,
  useEditorState,
} from "@tiptap/react";
import type { SuggestionKeyDownProps, SuggestionProps } from "@tiptap/suggestion";
import { type Ref, useImperativeHandle, useRef, useState } from "react";
import { type Mention, mentionsQuery } from "@/api";
import { find, MentionList, MentionTag, matching, NAMED } from "./mentions";

export interface EditorHandle {
  text: () => string;
  clear: () => void;
  focus: () => void;
  mention: () => void; // writes `@`, which opens the list
  write: (text: string) => void; // at the end, keeping the focus there
}

interface Offer {
  items: Mention[];
  command: (item: { id: string }) => void;
}

/** A saved draft as the editor's document: the `@name`s it knows back as tags. */
function documentOf(text: string, known: Mention[]): JSONContent {
  return {
    type: "doc",
    content: text.split("\n").map((line) => ({
      type: "paragraph",
      content: line
        ? line
            .split(NAMED)
            .filter(Boolean)
            .map((part) => {
              const mention = part.startsWith("@") ? find(known, part.slice(1)) : undefined;
              return mention ? { type: "mention", attrs: { id: mention.handle } } : { type: "text", text: part };
            })
        : undefined,
    })),
  };
}

function Tag({ node }: NodeViewProps) {
  const { data: mentions = [] } = useQuery(mentionsQuery);
  const id = String(node.attrs.id);
  const mention = mentions.find((m) => m.handle === id) ?? {
    kind: "person",
    handle: id,
    label: id,
    aliases: [],
    detail: "",
    brand: null,
  };
  return (
    <NodeViewWrapper as="span" className="inline">
      <MentionTag mention={mention} />
    </NodeViewWrapper>
  );
}

export function ChatEditor({
  ref,
  initial,
  placeholder,
  onChange,
  onSubmit,
  onFiles,
  onFocusChange,
}: {
  ref?: Ref<EditorHandle>;
  initial: string;
  placeholder: string;
  onChange: (text: string) => void;
  onSubmit: () => void;
  onFiles: (files: File[]) => void;
  onFocusChange?: (focused: boolean) => void;
}) {
  const { data: mentions = [] } = useQuery(mentionsQuery);
  const known = useRef(mentions);
  known.current = mentions;
  const submit = useRef(onSubmit);
  submit.current = onSubmit;
  const [offer, setOffer] = useState<Offer | null>(null);
  const [active, setActive] = useState(0);
  const picking = useRef<{ offer: Offer | null; active: number }>({ offer: null, active: 0 });
  picking.current = { offer, active };

  const offerOf = (props: SuggestionProps<Mention>) => {
    setActive(0);
    setOffer({ items: props.items, command: props.command });
  };

  const editor = useEditor({
    extensions: [
      Document,
      Paragraph,
      Text,
      HardBreak,
      Placeholder.configure({ placeholder }),
      MentionNode.extend({ addNodeView: () => ReactNodeViewRenderer(Tag, { as: "span" }) }).configure({
        renderText: ({ node }) => `@${node.attrs.id}`,
        deleteTriggerWithBackspace: true,
        suggestion: {
          items: ({ query }) => matching(known.current, query),
          render: () => ({
            onStart: offerOf,
            onUpdate: offerOf,
            onKeyDown: ({ event }: SuggestionKeyDownProps) => choose(event),
            onExit: () => setOffer(null),
          }),
        },
      }),
      // Enter sends, unless an executor is being chosen: the list's own keys take it then
      Extension.create({
        name: "send",
        priority: 1000,
        addKeyboardShortcuts: () => ({
          Enter: () => {
            if (picking.current.offer?.items.length) return false;
            submit.current();
            return true;
          },
        }),
      }),
    ],
    content: documentOf(initial, mentions),
    autofocus: "end",
    editorProps: {
      attributes: {
        "aria-label": placeholder,
        "aria-multiline": "true",
        role: "textbox",
        class:
          // one line is as tall as the composer's buttons (2rem, 2.75rem under a finger), so they sit on its middle
          "chat-editor max-h-48 min-h-8 overflow-y-auto py-1 text-body leading-6 text-ink outline-none [overflow-wrap:anywhere] pointer-coarse:min-h-11 pointer-coarse:py-2.5",
      },
      handlePaste: (_view, event) => {
        const files = [...(event.clipboardData?.files ?? [])];
        if (!files.length) return false;
        onFiles(files);
        return true;
      },
    },
    onUpdate: ({ editor }) => onChange(editor.getText({ blockSeparator: "\n" })),
    onFocus: () => onFocusChange?.(true),
    onBlur: () => onFocusChange?.(false),
  });

  /** The list's keys while it is open; true when the key was its. */
  function choose(event: KeyboardEvent): boolean {
    const { offer: open, active: current } = picking.current;
    if (!open?.items.length) return false;
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      const step = event.key === "ArrowDown" ? 1 : -1;
      setActive((current + step + open.items.length) % open.items.length);
      return true;
    }
    if ((event.key === "Enter" || event.key === "Tab") && !event.shiftKey) {
      const item = open.items[current];
      if (item) open.command({ id: item.handle });
      return true;
    }
    return event.key === "Escape";
  }

  // re-render on every change of the document: the placeholder and the list follow it
  useEditorState({ editor, selector: ({ editor }) => editor?.state.doc.content.size });

  useImperativeHandle(ref, () => ({
    text: () => editor?.getText({ blockSeparator: "\n" }) ?? "",
    clear: () => {
      editor?.commands.clearContent(true);
    },
    focus: () => {
      editor?.commands.focus("end");
    },
    write: (text) => {
      editor?.chain().focus("end").insertContent(text).run();
    },
    mention: () => {
      if (!editor) return;
      const { from } = editor.state.selection;
      const before = editor.state.doc.textBetween(Math.max(0, from - 1), from, "\n", " ");
      editor
        .chain()
        .focus()
        .insertContent(before && !/\s/.test(before) ? " @" : "@")
        .run();
    },
  }));

  return (
    <>
      {offer?.items.length ? (
        <MentionList
          options={offer.items}
          active={Math.min(active, offer.items.length - 1)}
          onChoose={(item) => offer.command({ id: item.handle })}
        />
      ) : null}
      <EditorContent editor={editor} />
    </>
  );
}
