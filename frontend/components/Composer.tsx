"use client";

import { ArrowUp, Paperclip } from "lucide-react";
import { useState } from "react";
import { IconButton } from "./ui";

interface Props {
  busy: boolean;
  maxLength: number;
  scopeLabel: string;
  placeholder: string;
  onAttach: () => void;
  onSend: (question: string) => Promise<boolean>;
}

export function Composer({ busy, maxLength, scopeLabel, placeholder, onAttach, onSend }: Props) {
  const [text, setText] = useState("");

  async function send() {
    const question = text.trim();
    if (!question || busy) return;
    setText("");
    // Put the question back if it failed, so it is not lost.
    // Never overwrite something typed while waiting.
    if (!(await onSend(question))) setText((current) => current || question);
  }

  return (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        void send();
      }}
      className="rounded-2xl border border-line bg-raised p-2 shadow-sm focus-within:border-accent"
    >
      <label htmlFor="question" className="sr-only">
        Your question
      </label>
      <textarea
        id="question"
        value={text}
        rows={Math.min(6, Math.max(1, text.split("\n").length))}
        maxLength={maxLength}
        placeholder={placeholder}
        onChange={(event) => setText(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
            event.preventDefault();
            void send();
          }
        }}
        className="block max-h-40 w-full resize-none bg-transparent px-2 py-1.5 text-[15px] outline-none placeholder:text-muted"
      />
      <div className="flex items-center gap-2">
        <IconButton label="Add files" onClick={onAttach}>
          <Paperclip className="size-4" />
        </IconButton>
        <span className="min-w-0 flex-1 truncate text-xs text-muted">{scopeLabel}</span>
        <button
          type="submit"
          aria-label="Send question"
          disabled={busy || !text.trim()}
          className="flex size-8 items-center justify-center rounded-lg bg-accent text-on-accent disabled:opacity-35"
        >
          <ArrowUp className="size-4" />
        </button>
      </div>
    </form>
  );
}
