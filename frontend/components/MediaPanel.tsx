"use client";

import { AudioLines, Film, FolderSearch, Image as ImageIcon, Trash2, Upload, X } from "lucide-react";
import type { Upload as UploadState } from "@/hooks/useWorkspace";
import { api } from "@/lib/api";
import { bytes, clock, seconds } from "@/lib/format";
import { problemWith } from "@/lib/files";
import type { AppConfig, Media } from "@/types";
import { Button, IconButton, Progress } from "./ui";

interface Props {
  config: AppConfig | null;
  /** True while setup is incomplete: uploading would only fail. */
  blocked?: boolean;
  media: Media[];
  staged: File[];
  upload: UploadState | null;
  notices: string[];
  selected: Set<string>;
  available: Set<string>;
  onPick: () => void;
  onUnstage: (index: number) => void;
  onClearStaged: () => void;
  onUpload: () => void;
  onToggle: (id: string) => void;
  onRemove: (id: string) => void;
  onReconnect: () => void;
}

const ICONS = { image: ImageIcon, video: Film, audio: AudioLines };

export function MediaPanel({
  config,
  blocked,
  media,
  staged,
  upload,
  notices,
  selected,
  available,
  onPick,
  onUnstage,
  onClearStaged,
  onUpload,
  onToggle,
  onRemove,
  onReconnect,
}: Props) {
  const problems = config ? staged.map((file) => problemWith(file, config)) : [];
  const valid = staged.length - problems.filter(Boolean).length;
  const missing = media.filter((m) => m.status === "ready" && !available.has(m.sha256)).length;

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="flex items-center justify-between px-3 py-2">
        <h2 className="text-sm font-semibold">
          Files {media.length > 0 && <span className="text-muted">({media.length})</span>}
        </h2>
        <Button onClick={onPick}>
          <Upload className="size-4" aria-hidden /> Add files
        </Button>
      </div>

      <div className="min-h-0 flex-1 space-y-2 overflow-y-auto px-3 pb-3">
        {staged.length > 0 && (
          <div className="rounded-xl border border-dashed border-accent p-2.5">
            <p className="mb-1 text-sm font-medium">
              {valid ? "Ready to upload" : "These files can't be uploaded"}
            </p>
            <ul className="space-y-1">
              {staged.map((file, index) => (
                <li key={`${file.name}-${index}`} className="flex items-center gap-2 text-sm">
                  <span className="min-w-0 flex-1">
                    <span className="block truncate">{file.name}</span>
                    <span className={`text-xs ${problems[index] ? "text-bad" : "text-muted"}`}>
                      {problems[index] ?? bytes(file.size)}
                    </span>
                  </span>
                  <IconButton label={`Remove ${file.name}`} onClick={() => onUnstage(index)}>
                    <X className="size-4" />
                  </IconButton>
                </li>
              ))}
            </ul>
            {config && valid > 0 && (
              <p className="mt-2 text-xs text-muted">{config.privacy_notice}</p>
            )}
            <div className="mt-2 flex gap-2">
              {valid > 0 && (
                <Button variant="primary" disabled={!!upload || blocked} onClick={onUpload}>
                  Upload {valid} file{valid === 1 ? "" : "s"}
                </Button>
              )}
              <Button variant="ghost" onClick={onClearStaged}>
                Clear
              </Button>
            </div>
          </div>
        )}

        {upload && (
          <div className="rounded-xl border border-line p-2.5 text-sm" role="status">
            <p className="mb-1.5">
              Uploading {upload.names.length} file{upload.names.length === 1 ? "" : "s"} ·{" "}
              {Math.round(upload.fraction * 100)}%
            </p>
            <Progress value={upload.fraction} label="Upload progress" />
          </div>
        )}

        {notices.map((notice) => (
          <p key={notice} role="alert" className="rounded-lg bg-warn-soft p-2 text-sm text-warn">
            {notice}
          </p>
        ))}

        {media.length === 0 && staged.length === 0 && !upload && (
          <p className="rounded-xl border border-dashed border-line p-6 text-center text-sm text-muted">
            Drop images, videos or audio anywhere in the window.
          </p>
        )}

        {missing > 0 && (
          <div className="rounded-xl border border-line bg-raised p-2.5 text-sm">
            <p className="text-muted">
              {missing === 1 ? "One original is" : `${missing} originals are`} not loaded in this
              browser. Answers still work; select the files again to open or play them.
            </p>
            <Button className="mt-2" onClick={onReconnect}>
              <FolderSearch className="size-4" aria-hidden /> Select original files
            </Button>
          </div>
        )}

        <ul className="space-y-2">
          {media.map((item) => {
            const Icon = ICONS[item.kind];
            const working = item.status === "queued" || item.status === "processing";
            return (
              <li key={item.id} className="rounded-xl border border-line bg-raised p-2">
                <div className="flex items-center gap-2.5">
                  <input
                    type="checkbox"
                    checked={selected.has(item.id)}
                    disabled={item.status !== "ready"}
                    onChange={() => onToggle(item.id)}
                    aria-label={`Ask only about ${item.filename}`}
                    className="size-4 accent-[var(--accent)]"
                  />
                  {item.thumbnail_id ? (
                    // eslint-disable-next-line @next/next/no-img-element
                    <img
                      src={api.thumbnailUrl(item.thumbnail_id)}
                      alt=""
                      className="h-10 w-14 shrink-0 rounded-md bg-panel object-cover"
                    />
                  ) : (
                    <span className="flex h-10 w-14 shrink-0 items-center justify-center rounded-md bg-panel">
                      <Icon className="size-5 text-muted" aria-hidden />
                    </span>
                  )}
                  <div className="min-w-0 flex-1">
                    <p className="truncate text-sm font-medium" title={item.filename}>
                      {item.filename}
                    </p>
                    <p className="flex flex-wrap items-center gap-x-1 text-xs text-muted">
                      <Icon className="size-3" aria-hidden />
                      <span className="capitalize">{item.kind}</span>
                      {item.duration ? ` · ${clock(item.duration)}` : ""}
                      <span aria-hidden>·</span>
                      <span
                        className={
                          item.status === "ready"
                            ? "text-ok"
                            : item.status === "failed"
                              ? "text-bad"
                              : ""
                        }
                      >
                        {working ? item.stage : item.status === "ready" ? "Ready" : "Failed"}
                      </span>
                      {item.status === "ready" && item.timings_ms.processing !== undefined && (
                        <span>in {seconds(item.timings_ms.processing)}</span>
                      )}
                    </p>
                  </div>
                  <IconButton label={`Remove ${item.filename}`} onClick={() => onRemove(item.id)}>
                    <Trash2 className="size-3.5" />
                  </IconButton>
                </div>
                {working && (
                  <div className="mt-2">
                    <Progress value={item.progress} label={`Processing ${item.filename}`} />
                  </div>
                )}
                {item.error && <p className="mt-1.5 text-xs text-bad">{item.error}</p>}
                {item.warnings.map((warning) => (
                  <p key={warning} className="mt-1.5 text-xs text-muted">
                    {warning}
                  </p>
                ))}
              </li>
            );
          })}
        </ul>
      </div>
    </div>
  );
}
