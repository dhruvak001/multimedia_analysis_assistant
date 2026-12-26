"use client";

import { FolderSearch, X } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import { span } from "@/lib/format";
import type { LocalFile } from "@/hooks/useLocalFiles";
import type { Citation, Evidence, Segment } from "@/types";
import { Button, IconButton } from "./ui";

interface Props {
  citation: Citation;
  local: LocalFile | undefined;
  onReselect: () => void;
  onClose: () => void;
}

function Player({ citation, local }: { citation: Citation; local: LocalFile }) {
  const player = useRef<HTMLVideoElement & HTMLAudioElement>(null);
  const [failed, setFailed] = useState(false);
  const start = citation.start ?? 0;

  const seek = useCallback(() => {
    const element = player.current;
    if (!element || element.readyState < 1) return;
    element.currentTime = start;
    void element.play()?.catch(() => undefined); // autoplay may be blocked; the position is set
  }, [start]);

  useEffect(seek, [seek, citation.evidence_id]);

  if (citation.type === "image" || (citation.type === "file" && local.file.type.startsWith("image"))) {
    return (
      // eslint-disable-next-line @next/next/no-img-element
      <img src={local.url} alt={citation.snippet} className="max-h-72 w-full object-contain" />
    );
  }
  if (failed) {
    return (
      <p className="p-4 text-sm text-muted">
        This browser cannot play this format. The evidence text below is still accurate.
      </p>
    );
  }
  const shared = {
    ref: player,
    src: local.url,
    controls: true,
    onLoadedMetadata: seek,
    onError: () => setFailed(true),
    "aria-label": `${citation.filename} from ${span(citation.start, citation.end)}`,
  };
  return local.file.type.startsWith("audio") || citation.type === "audio" ? (
    <audio {...shared} className="w-full" />
  ) : (
    <video {...shared} playsInline className="max-h-72 w-full bg-black" />
  );
}

export function EvidenceViewer({ citation, local, onReselect, onClose }: Props) {
  const [evidence, setEvidence] = useState<Evidence | null>(null);
  const [gone, setGone] = useState(false);
  const list = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const box = list.current;
    const cited = box?.querySelector<HTMLElement>("[data-cited]");
    // Scroll only this box, not the page around it.
    if (box && cited) box.scrollTop += cited.getBoundingClientRect().top - box.getBoundingClientRect().top - 8;
  }, [evidence]);

  useEffect(() => {
    let current = true;
    setEvidence(null);
    setGone(false);
    if (citation.type === "file") return;
    api
      .evidence(citation.evidence_id)
      .then((result) => current && setEvidence(result))
      .catch(() => current && setGone(true));
    return () => {
      current = false;
    };
  }, [citation.evidence_id, citation.type]);

  const moment = span(citation.start, citation.end);
  const around: Segment[] = evidence
    ? [...evidence.context, evidence.segment].sort((a, b) => (a.start ?? 0) - (b.start ?? 0))
    : [];

  return (
    <section aria-label="Evidence" className="border-b border-line bg-raised">
      <div className="flex items-center gap-2 px-3 py-2">
        <span className="rounded bg-accent px-1.5 text-xs font-semibold text-on-accent">
          {citation.ref}
        </span>
        <h2 className="min-w-0 flex-1 truncate text-sm font-semibold">{citation.filename}</h2>
        {moment && <span className="text-sm tabular-nums text-muted">{moment}</span>}
        <IconButton label="Close evidence" onClick={onClose}>
          <X className="size-4" />
        </IconButton>
      </div>

      {local ? (
        <Player citation={citation} local={local} />
      ) : (
        <div className="px-3">
          {citation.thumbnail_id && !gone && (
            // eslint-disable-next-line @next/next/no-img-element
            <img
              src={api.thumbnailUrl(citation.thumbnail_id)}
              alt={`Saved preview from ${citation.filename}`}
              className="max-h-56 w-full rounded-lg bg-panel object-contain"
            />
          )}
          <div className="mt-2 rounded-lg bg-warn-soft p-3 text-sm text-warn">
            <p>
              The original file is not available in this browser. Select it again to{" "}
              {citation.type === "image" ? "view it" : "play it from this moment"}.
            </p>
            <Button className="mt-2" onClick={onReselect}>
              <FolderSearch className="size-4" aria-hidden /> Select original file
            </Button>
          </div>
        </div>
      )}

      <div ref={list} className="max-h-44 overflow-y-auto px-3 py-2 text-sm">
        {gone && (
          <p className="mb-2 text-bad">
            The source was removed. This is the excerpt saved with the answer.
          </p>
        )}
        {around.length > 1 ? (
          <ul className="space-y-1">
            {around.map((segment) => (
              <li
                key={segment.id}
                data-cited={segment.id === citation.evidence_id || undefined}
                className={`rounded-md px-2 py-1 ${
                  segment.id === citation.evidence_id ? "bg-accent-soft" : "text-muted"
                }`}
              >
                <span className="mr-1.5 text-xs font-medium tabular-nums">
                  {span(segment.start, segment.end)}
                  {segment.kind.includes("transcript") ? " said" : " seen"}
                </span>
                {segment.text}
              </li>
            ))}
          </ul>
        ) : (
          <p className="text-muted">{evidence?.segment.text ?? citation.snippet}</p>
        )}
      </div>
    </section>
  );
}
