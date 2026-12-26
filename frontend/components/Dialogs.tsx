"use client";

import type { AppConfig, Approval, Health } from "@/types";
import { Button, Dialog } from "./ui";

export function ApprovalDialog({
  approval,
  busy,
  onDecide,
  onClose,
}: {
  approval: Approval | null;
  busy: boolean;
  onDecide: (approved: boolean) => void;
  onClose: () => void;
}) {
  const destructive = approval?.action.startsWith("delete");
  return (
    <Dialog open={approval !== null} title="Approval needed" onClose={onClose}>
      {approval && (
        <>
          <p className="text-sm">{approval.summary}.</p>
          <p className="mt-2 text-sm text-muted">
            {destructive
              ? "This cannot be undone."
              : "The exported file will contain your questions, answers and evidence excerpts."}
            {approval.source === "mcp" && " The request came from a connected MCP client."}
          </p>
          <div className="mt-4 flex justify-end gap-2">
            <Button data-autofocus disabled={busy} onClick={() => onDecide(false)}>
              Reject
            </Button>
            <Button
              variant={destructive ? "danger" : "primary"}
              disabled={busy}
              onClick={() => onDecide(true)}
            >
              Approve
            </Button>
          </div>
        </>
      )}
    </Dialog>
  );
}

export function SettingsDialog({
  open,
  config,
  health,
  onClose,
}: {
  open: boolean;
  config: AppConfig | null;
  health: Health | null;
  onClose: () => void;
}) {
  return (
    <Dialog open={open} title="Settings and privacy" onClose={onClose}>
      {config && (
        <div className="max-h-[70vh] space-y-4 overflow-y-auto text-sm">
          <section>
            <h3 className="font-semibold">Where your media goes</h3>
            <p className="mt-1 text-muted">{config.privacy_notice}</p>
          </section>
          <section>
            <h3 className="font-semibold">Models</h3>
            <dl className="mt-1 grid grid-cols-[8rem_1fr] gap-y-1">
              {Object.entries(config.models).map(([capability, model]) => (
                <div key={capability} className="contents">
                  <dt className="capitalize text-muted">{capability}</dt>
                  <dd className="break-all">
                    {model}
                  </dd>
                </div>
              ))}
            </dl>
          </section>
          <section>
            <h3 className="font-semibold">Limits</h3>
            <p className="mt-1 text-muted">
              {config.limits.max_files_per_upload} files per upload, {config.limits.max_upload_mb} MB
              each. Videos up to {config.limits.max_video_seconds / 60} minutes, audio up to{" "}
              {config.limits.max_audio_seconds / 60} minutes.
            </p>
          </section>
          <section>
            <h3 className="font-semibold">System</h3>
            <p className="mt-1 text-muted">
              {health
                ? Object.entries(health.checks)
                    .map(([name, ok]) => `${name}: ${ok ? "ok" : "down"}`)
                    .join(" · ")
                : "Checking…"}
            </p>
          </section>
        </div>
      )}
    </Dialog>
  );
}
