"use client";

import { AudioLines, FileText, Film, Image as ImageIcon } from "lucide-react";
import { api } from "@/lib/api";
import { span } from "@/lib/format";
import type { Citation } from "@/types";

const ICONS = { image: ImageIcon, video: Film, audio: AudioLines, file: FileText };

export function citationLabel(citation: Citation): string {
  const at = span(citation.start, citation.end);
  return at ? `${citation.filename} at ${at}` : citation.filename;
}

export function CitationList({
  citations,
  selected,
  onSelect,
}: {
  citations: Citation[];
  selected: string | null;
  onSelect: (citation: Citation) => void;
}) {
  if (!citations.length) return null;
  return (
    <ul aria-label="Sources" className="mt-3 grid grid-cols-1 gap-2 sm:grid-cols-2">
      {citations.map((citation) => {
        const Icon = ICONS[citation.type];
        const active = selected === citation.evidence_id;
        return (
          <li key={citation.ref}>
            <button
              type="button"
              onClick={() => onSelect(citation)}
              aria-pressed={active}
              aria-label={`Source ${citation.ref}: ${citationLabel(citation)}`}
              className={`flex w-full items-center gap-2.5 rounded-xl border p-2 text-left transition ${
                active ? "border-accent bg-accent-soft" : "border-line bg-raised hover:border-accent"
              }`}
            >
              {citation.thumbnail_id ? (
                // eslint-disable-next-line @next/next/no-img-element
                <img
                  src={api.thumbnailUrl(citation.thumbnail_id)}
                  alt=""
                  className="h-11 w-16 shrink-0 rounded-md bg-panel object-cover"
                />
              ) : (
                <span className="flex h-11 w-16 shrink-0 items-center justify-center rounded-md bg-panel">
                  <Icon className="size-5 text-muted" aria-hidden />
                </span>
              )}
              <span className="min-w-0 flex-1">
                <span className="flex items-center gap-1.5 text-xs font-medium">
                  <span className="rounded bg-accent px-1 text-on-accent">{citation.ref}</span>
                  <span className="truncate">{citation.filename}</span>
                </span>
                <span className="mt-0.5 block truncate text-xs text-muted">
                  {citation.start !== null && (
                    <span className="font-medium tabular-nums">
                      {span(citation.start, citation.end)}{" "}
                    </span>
                  )}
                  {citation.snippet}
                </span>
              </span>
            </button>
          </li>
        );
      })}
    </ul>
  );
}
