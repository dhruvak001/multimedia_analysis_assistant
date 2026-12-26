"use client";

import { AlertTriangle, CircleHelp, SearchX, ShieldAlert } from "lucide-react";
import { seconds } from "@/lib/format";
import type { Citation, Message } from "@/types";
import { citationLabel, CitationList } from "./CitationList";
import { Button } from "./ui";

interface Props {
  message: Message;
  selected: string | null;
  isLatest: boolean;
  /** Approval requests still waiting for a decision. */
  pendingApprovals?: Set<string>;
  onSelect: (citation: Citation) => void;
  onReply: (text: string) => void;
  onReviewApproval: (approvalId: string) => void;
}

const BADGES = {
  partial: { icon: AlertTriangle, text: "Partial answer" },
  abstained: { icon: SearchX, text: "Not enough evidence" },
  clarification: { icon: CircleHelp, text: "Needs clarification" },
  approval_required: { icon: ShieldAlert, text: "Approval needed" },
};

export function MessageView({
  message,
  selected,
  isLatest,
  pendingApprovals,
  onSelect,
  onReply,
  onReviewApproval,
}: Props) {
  if (message.role === "user") {
    return (
      <div className="flex justify-end">
        <p className="max-w-[85%] whitespace-pre-wrap break-words rounded-2xl bg-accent-soft px-4 py-2.5 text-[15px]">
          {message.content}
        </p>
      </div>
    );
  }

  const badge = BADGES[message.status as keyof typeof BADGES];
  const byRef = new Map(message.citations.map((c) => [c.ref, c]));
  const blocks = message.blocks.length ? message.blocks : [{ text: message.content, refs: [] }];
  const total = message.timings_ms.total;

  return (
    <article className="max-w-full text-[15px] leading-relaxed">
      {badge && (
        <p className="mb-1.5 inline-flex items-center gap-1.5 rounded-full bg-warn-soft px-2.5 py-0.5 text-xs font-medium text-warn">
          <badge.icon className="size-3.5" aria-hidden /> {badge.text}
        </p>
      )}
      <div className="space-y-2">
        {blocks.map((block, index) => (
          <p key={index} className="break-words">
            {block.text}
            {block.refs.map((ref) => {
              const citation = byRef.get(ref);
              if (!citation) return null;
              return (
                <button
                  key={ref}
                  type="button"
                  onClick={() => onSelect(citation)}
                  aria-label={`Open source ${ref}: ${citationLabel(citation)}`}
                  title={citationLabel(citation)}
                  className="ml-1 rounded bg-accent-soft px-1.5 align-text-top text-xs font-semibold text-accent hover:bg-accent hover:text-on-accent"
                >
                  {ref}
                </button>
              );
            })}
          </p>
        ))}
      </div>

      {isLatest && message.clarification_options.length > 0 && (
        <div className="mt-3 flex flex-wrap gap-2">
          {message.clarification_options.map((option) => (
            <Button key={option} onClick={() => onReply(option)}>
              {option}
            </Button>
          ))}
        </div>
      )}

      {message.status === "approval_required" &&
        message.approval_id &&
        pendingApprovals?.has(message.approval_id) && (
        <Button className="mt-3" onClick={() => onReviewApproval(message.approval_id!)}>
          Review request
        </Button>
      )}

      <CitationList citations={message.citations} selected={selected} onSelect={onSelect} />

      {total !== undefined && !message.status?.startsWith("action_") && (
        <p className="mt-2 text-xs text-muted">
          {seconds(total)}
          {message.cached && " · reused an earlier answer"}
          {message.timings_ms.retrieval !== undefined &&
            ` · search ${seconds(message.timings_ms.retrieval)}`}
          {message.timings_ms.generation !== undefined &&
            ` · writing ${seconds(message.timings_ms.generation)}`}
          {` · ${message.model_calls} model call${message.model_calls === 1 ? "" : "s"}`}
        </p>
      )}
    </article>
  );
}
