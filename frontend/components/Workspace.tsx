"use client";

import { Files, Loader2, Menu, ShieldAlert, Upload, X } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { useLocalFiles } from "@/hooks/useLocalFiles";
import { useWorkspace } from "@/hooks/useWorkspace";
import { api } from "@/lib/api";
import { problemWith } from "@/lib/files";
import type { AppConfig, Citation, Health } from "@/types";
import { Composer } from "./Composer";
import { ApprovalDialog, SettingsDialog } from "./Dialogs";
import { EvidenceViewer } from "./EvidenceViewer";
import { MediaPanel } from "./MediaPanel";
import { MessageView } from "./MessageView";
import { SetupCard } from "./SetupCard";
import { Sidebar } from "./Sidebar";
import { Button, IconButton } from "./ui";

const SUGGESTIONS = [
  "Summarise everything across these files.",
  "What is discussed in the recordings?",
  "Compare what appears in each file.",
];

type Drawer = "sidebar" | "files" | null;

export function Workspace() {
  const local = useLocalFiles();
  const work = useWorkspace(local.register);
  const [config, setConfig] = useState<AppConfig | null>(null);
  const [health, setHealth] = useState<Health | null>(null);
  const [staged, setStaged] = useState<File[]>([]);
  const [notices, setNotices] = useState<string[]>([]);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [citation, setCitation] = useState<Citation | null>(null);
  const [drawer, setDrawer] = useState<Drawer>(null);
  const [settings, setSettings] = useState(false);
  const [dismissed, setDismissed] = useState<Set<string>>(new Set());
  const [deciding, setDeciding] = useState(false);
  const [dragging, setDragging] = useState(false);
  const picker = useRef<HTMLInputElement>(null);
  const reselect = useRef<HTMLInputElement>(null);
  const bottom = useRef<HTMLDivElement>(null);

  useEffect(() => {
    api.config().then(setConfig).catch(() => work.setError("Could not reach the server."));
    api.health().then(setHealth).catch(() => undefined);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Everything tied to one conversation resets when another is opened.
  const previous = useRef<string | null>(null);
  useEffect(() => {
    if (previous.current !== null && previous.current !== work.activeId) {
      setSelected(new Set());
      setCitation(null);
      setNotices([]);
      setStaged([]);
    }
    previous.current = work.activeId;
  }, [work.activeId]);

  useEffect(() => {
    bottom.current?.scrollIntoView({ block: "end" });
  }, [work.messages.length, work.step]);

  const ready = work.media.filter((m) => m.status === "ready");
  const processing = work.media.filter((m) => m.status === "queued" || m.status === "processing");
  const scope = ready.filter((m) => selected.has(m.id));
  const pending = work.approvals.filter((a) => a.status === "pending");
  const approval = pending.find((a) => !dismissed.has(a.id)) ?? null;
  const available = useMemo(() => new Set(local.files.keys()), [local.files]);

  const setupProblem = health?.problems[0] ?? null;
  const pick = () => picker.current?.click();

  function stage(files: File[]) {
    if (!files.length) return;
    setNotices([]);
    setStaged((current) => [...current, ...files]);
    setDrawer("files");
  }

  async function uploadStaged() {
    if (!config) return;
    const valid = staged.filter((file) => !problemWith(file, config));
    const batch = valid.slice(0, config.limits.max_files_per_upload);
    setStaged(staged.filter((file) => !batch.includes(file)));
    setNotices(await work.addFiles(batch));
  }

  async function onReselected(files: File[]) {
    const expected = new Set([
      ...work.media.map((m) => m.sha256),
      ...work.messages.flatMap((m) => m.citations.map((c) => c.sha256)),
    ]);
    const matched = await local.rematch(files, expected);
    setNotices([
      matched === files.length
        ? `Matched ${matched} file${matched === 1 ? "" : "s"}.`
        : `Matched ${matched} of ${files.length}. A file must be byte-for-byte the one added before.`,
    ]);
  }

  async function decide(approved: boolean) {
    if (!approval) return;
    setDeciding(true);
    await work.decide(approval, approved);
    setDeciding(false);
  }

  function openCitation(next: Citation) {
    setCitation(next);
    setDrawer("files");
  }

  const reviewApproval = (id: string) =>
    setDismissed((current) => new Set([...current].filter((x) => x !== id)));

  const placeholder = processing.length
    ? "Files are processing. You can ask once they are ready."
    : ready.length
      ? "Ask about your files…"
      : "Add files, then ask a question…";

  return (
    <div
      className="flex h-dvh overflow-hidden"
      onDragOver={(event) => {
        if (!event.dataTransfer.types.includes("Files")) return;
        event.preventDefault();
        setDragging(true);
      }}
      onDragLeave={(event) => {
        if (!event.relatedTarget) setDragging(false);
      }}
      onDrop={(event) => {
        event.preventDefault();
        setDragging(false);
        stage(Array.from(event.dataTransfer.files));
      }}
    >
      <input
        ref={picker}
        type="file"
        multiple
        hidden
        data-testid="file-input"
        accept={config ? Object.values(config.formats).flat().map((e) => `.${e}`).join(",") : undefined}
        onChange={(event) => {
          stage(Array.from(event.target.files ?? []));
          event.target.value = "";
        }}
      />
      <input
        ref={reselect}
        type="file"
        multiple
        hidden
        data-testid="reselect-input"
        onChange={(event) => {
          void onReselected(Array.from(event.target.files ?? []));
          event.target.value = "";
        }}
      />

      {drawer && (
        <button
          type="button"
          aria-label="Close panel"
          className="fixed inset-0 z-20 bg-black/40 lg:hidden"
          onClick={() => setDrawer(null)}
        />
      )}

      <aside
        className={`fixed inset-y-0 left-0 z-30 w-72 border-r border-line md:static md:block md:w-56 xl:w-64 ${drawer === "sidebar" ? "block" : "hidden"}`}
      >
        <Sidebar
          conversations={work.conversations}
          activeId={work.activeId}
          onOpen={(id) => {
            setDrawer(null);
            void work.open(id);
          }}
          onDelete={(id) => void work.removeConversation(id)}
          onExport={(id) => void work.exportConversation(id)}
          onSettings={() => {
            setSettings(true);
            api.health().then(setHealth).catch(() => undefined);
          }}
        />
      </aside>

      <main className="flex min-w-0 flex-1 flex-col">
        <header className="flex items-center gap-2 border-b border-line px-3 py-2">
          <IconButton label="Show conversations" className="md:hidden" onClick={() => setDrawer("sidebar")}>
            <Menu className="size-4" />
          </IconButton>
          <h1 className="min-w-0 flex-1 truncate text-sm font-semibold">
            {work.conversations.find((c) => c.id === work.activeId)?.title ?? "New conversation"}
          </h1>
          <Button className="lg:hidden" onClick={() => setDrawer("files")}>
            <Files className="size-4" aria-hidden /> Files ({work.media.length})
          </Button>
        </header>

        {config?.mock && (
          <p className="bg-warn-soft px-4 py-1.5 text-center text-xs font-medium text-warn">
            Demo mode: no AI model is connected, so answers are placeholders.
          </p>
        )}

        <div className="min-h-0 flex-1 overflow-y-auto">
          <div className="mx-auto w-full max-w-3xl px-4 py-6">
            {setupProblem && <SetupCard problem={setupProblem} />}

            {!setupProblem && work.messages.length === 0 && !work.loading && (
              <div className="pt-[8vh] text-center">
                <h2 className="text-2xl font-semibold tracking-tight">
                  Ask about your images, video and audio
                </h2>
                <p className="mx-auto mt-2 max-w-md text-muted">
                  Every answer links to the picture, frame or timestamp it came from.
                </p>
                {work.media.length === 0 ? (
                  <Button variant="primary" className="mt-6" onClick={pick}>
                    <Upload className="size-4" aria-hidden /> Choose files
                  </Button>
                ) : (
                  <div className="mt-6 flex flex-wrap justify-center gap-2">
                    {SUGGESTIONS.map((text) => (
                      <Button
                        key={text}
                        disabled={!ready.length || processing.length > 0 || !!work.step}
                        onClick={() => void work.ask(text, scope.map((m) => m.id))}
                      >
                        {text}
                      </Button>
                    ))}
                  </div>
                )}
                {config && <p className="mx-auto mt-6 max-w-md text-xs text-muted">{config.privacy_notice}</p>}
              </div>
            )}

            <div className="space-y-6" aria-live="polite">
              {work.messages.map((message, index) => (
                <MessageView
                  key={message.id}
                  message={message}
                  isLatest={index === work.messages.length - 1}
                  pendingApprovals={new Set(pending.map((a) => a.id))}
                  selected={citation?.evidence_id ?? null}
                  onSelect={openCitation}
                  onReply={(text) => void work.ask(text, scope.map((m) => m.id))}
                  onReviewApproval={reviewApproval}
                />
              ))}
              {work.step && (
                <p role="status" className="flex items-center gap-2 text-sm text-muted">
                  <Loader2 className="size-4 animate-spin" aria-hidden /> {work.step}…
                </p>
              )}
            </div>
            <div ref={bottom} />
          </div>
        </div>

        <div className="mx-auto w-full max-w-3xl px-4 pb-3">
          {work.error && (
            <div role="alert" className="mb-2 flex items-center gap-2 rounded-lg bg-bad-soft p-2 text-sm text-bad">
              <span className="flex-1">{work.error}</span>
              <IconButton label="Dismiss" onClick={() => work.setError(null)}>
                <X className="size-4" />
              </IconButton>
            </div>
          )}
          {pending.length > 0 && !approval && (
            <button
              type="button"
              onClick={() => setDismissed(new Set())}
              className="mb-2 flex w-full items-center gap-2 rounded-lg bg-warn-soft p-2 text-sm text-warn"
            >
              <ShieldAlert className="size-4" aria-hidden />
              {pending.length} request{pending.length === 1 ? "" : "s"} waiting for your approval
            </button>
          )}
          <Composer
            busy={!!work.step || processing.length > 0}
            maxLength={config?.limits.question_chars ?? 2000}
            placeholder={placeholder}
            scopeLabel={
              scope.length
                ? `Asking about ${scope.length} selected file${scope.length === 1 ? "" : "s"}`
                : ready.length
                  ? `Asking about all ${ready.length} file${ready.length === 1 ? "" : "s"}`
                  : ""
            }
            onAttach={pick}
            onSend={(question) => work.ask(question, scope.map((m) => m.id))}
          />
        </div>
      </main>

      <aside
        aria-label="Files and evidence"
        className={`fixed inset-y-0 right-0 z-30 w-[min(26rem,100vw)] flex-col border-l border-line bg-panel lg:static lg:flex lg:w-80 xl:w-[26rem] ${drawer === "files" ? "flex" : "hidden"}`}
      >
        <div className="flex justify-end px-2 pt-2 lg:hidden">
          <IconButton label="Close files" onClick={() => setDrawer(null)}>
            <X className="size-4" />
          </IconButton>
        </div>
        {citation && (
          <EvidenceViewer
            key={citation.evidence_id}
            citation={citation}
            local={local.files.get(citation.sha256)}
            onReselect={() => reselect.current?.click()}
            onClose={() => setCitation(null)}
          />
        )}
        <MediaPanel
          config={config}
          blocked={setupProblem !== null}
          media={work.media}
          staged={staged}
          upload={work.upload}
          notices={notices}
          selected={selected}
          available={available}
          onPick={pick}
          onUnstage={(index) => setStaged(staged.filter((_, i) => i !== index))}
          onClearStaged={() => setStaged([])}
          onUpload={() => void uploadStaged()}
          onToggle={(id) =>
            setSelected((current) => {
              const next = new Set(current);
              if (!next.delete(id)) next.add(id);
              return next;
            })
          }
          onRemove={(id) => void work.removeMedia(id)}
          onReconnect={() => reselect.current?.click()}
        />
      </aside>

      {dragging && (
        <div className="pointer-events-none fixed inset-0 z-50 flex items-center justify-center bg-accent/15">
          <p className="rounded-2xl border-2 border-dashed border-accent bg-raised px-8 py-5 font-medium">
            Drop files to add them
          </p>
        </div>
      )}

      <ApprovalDialog
        approval={approval}
        busy={deciding}
        onDecide={(approved) => void decide(approved)}
        onClose={() => approval && setDismissed((current) => new Set(current).add(approval.id))}
      />
      <SettingsDialog open={settings} config={config} health={health} onClose={() => setSettings(false)} />
    </div>
  );
}
