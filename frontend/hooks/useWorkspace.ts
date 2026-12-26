"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError } from "@/lib/api";
import type { Approval, Conversation, Media, Message } from "@/types";

const POLL_MS = 1200;

const message = (error: unknown) =>
  error instanceof ApiError ? error.message : "Something went wrong.";

export interface Upload {
  names: string[];
  fraction: number;
}

/** Progress is kept per conversation, so it never shows up in the one you switch to. */
type ByConversation<T> = Record<string, T>;

function without<T>(map: ByConversation<T>, id: string): ByConversation<T> {
  const next = { ...map };
  delete next[id];
  return next;
}

/** State and actions for the conversation list and the open conversation. */
export function useWorkspace(onUploaded: (entries: Array<[string, File]>) => void) {
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [activeId, setActiveId] = useState<string | null>(null);
  const [messages, setMessages] = useState<Message[]>([]);
  const [media, setMedia] = useState<Media[]>([]);
  const [approvals, setApprovals] = useState<Approval[]>([]);
  const [steps, setSteps] = useState<ByConversation<string>>({});
  const [uploads, setUploads] = useState<ByConversation<Upload>>({});
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const active = useRef<string | null>(null);

  const refreshList = useCallback(async () => {
    setConversations(await api.conversations());
  }, []);

  const clear = () => {
    setMessages([]);
    setMedia([]);
    setApprovals([]);
  };

  const open = useCallback(async (id: string | null) => {
    active.current = id;
    setActiveId(id);
    setError(null);
    clear();
    const url = id ? `?c=${encodeURIComponent(id)}` : window.location.pathname;
    window.history.replaceState(null, "", url);
    if (!id) return;
    setLoading(true);
    try {
      const detail = await api.conversation(id);
      if (active.current !== id) return;
      setMessages(detail.messages);
      setMedia(detail.media);
      setApprovals(detail.approvals);
    } catch (cause) {
      if (active.current !== id) return;
      setError(message(cause));
      active.current = null;
      setActiveId(null);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    const requested = new URLSearchParams(window.location.search).get("c");
    refreshList()
      // Unless the user already picked a conversation while the list was loading.
      .then(() => (active.current === null ? open(requested) : undefined))
      .catch((cause) => setError(message(cause)))
      .finally(() => setLoading(false));
  }, [open, refreshList]);

  // Poll while anything is processing; also picks up approvals raised by MCP clients.
  const busy = media.some((m) => m.status === "queued" || m.status === "processing");
  useEffect(() => {
    if (!activeId) return;
    const timer = window.setInterval(
      async () => {
        try {
          const detail = await api.conversation(activeId);
          if (active.current !== activeId) return;
          setMedia(detail.media);
          // Keep requests raised for other conversations, e.g. from the sidebar.
          setApprovals((current) => [
            ...current.filter((a) => a.conversation_id !== activeId),
            ...detail.approvals,
          ]);
        } catch {
          /* a transient failure; the next tick retries */
        }
      },
      busy ? POLL_MS : POLL_MS * 5,
    );
    return () => window.clearInterval(timer);
  }, [activeId, busy]);

  const ensureConversation = useCallback(async () => {
    if (active.current) return active.current;
    const created = await api.createConversation();
    active.current = created.id;
    setActiveId(created.id);
    window.history.replaceState(null, "", `?c=${created.id}`);
    await refreshList();
    return created.id;
  }, [refreshList]);

  const addFiles = useCallback(
    async (files: File[]): Promise<string[]> => {
      setError(null);
      const notices: string[] = [];
      let id: string;
      try {
        id = await ensureConversation();
      } catch (cause) {
        setError(message(cause));
        return notices;
      }
      const total = files.reduce((sum, f) => sum + f.size, 0) || 1;
      let sent = 0;
      const show = (fraction: number) =>
        setUploads((current) => ({
          ...current,
          [id]: { names: files.map((f) => f.name), fraction },
        }));
      // One request per file keeps each within the server's size limit, and one
      // failure does not lose the others.
      for (const file of files) {
        show(sent / total);
        try {
          const [result] = await api.uploadMedia(id, [file], (fraction) =>
            show((sent + fraction * file.size) / total),
          );
          if (result?.media) onUploaded([[result.media.sha256, file]]);
          if (result?.error) notices.push(result.error);
          if (result?.duplicate) notices.push(`${result.filename} is already added.`);
          if (active.current === id) {
            const latest = await api.media(id);
            if (active.current === id) setMedia(latest);
          }
        } catch (cause) {
          notices.push(`${file.name}: ${message(cause)}`);
        }
        sent += file.size;
      }
      setUploads((current) => without(current, id));
      return active.current === id ? notices : [];
    },
    [ensureConversation, onUploaded],
  );

  const ask = useCallback(
    /** Resolves to false only if the question should be put back in the input box. */
    async (question: string, mediaIds: string[]): Promise<boolean> => {
      setError(null);
      let id: string;
      try {
        id = await ensureConversation();
      } catch (cause) {
        setError(message(cause));
        return false;
      }
      const setStep = (label: string) => setSteps((current) => ({ ...current, [id]: label }));
      const pending: Message = {
        id: "pending",
        conversation_id: id,
        seq: Number.MAX_SAFE_INTEGER,
        role: "user",
        content: question,
        created_at: new Date().toISOString(),
        status: null,
        blocks: [],
        citations: [],
        clarification_options: [],
        approval_id: null,
        media_ids: mediaIds,
        timings_ms: {},
        model_calls: 0,
        cached: false,
      };
      try {
        setMessages((current) => [...current, pending]);
        setStep("Starting");
        const reply = await api.ask(
          id,
          { question, media_ids: mediaIds, request_id: crypto.randomUUID() },
          setStep,
        );
        if (active.current === id) {
          const detail = await api.conversation(id);
          // Checked again: the user may have switched while this was loading.
          if (active.current === id) {
            setMessages(detail.messages.length ? detail.messages : [pending, reply]);
            setApprovals(detail.approvals);
          }
        }
        await refreshList();
        return true;
      } catch (cause) {
        if (active.current !== id) return true;
        setMessages((current) => current.filter((m) => m.id !== "pending"));
        setError(message(cause));
        return false;
      } finally {
        setSteps((current) => without(current, id));
      }
    },
    [ensureConversation, refreshList],
  );

  const request = useCallback(async (start: () => Promise<Approval>) => {
    setError(null);
    try {
      const approval = await start();
      setApprovals((current) => [...current.filter((a) => a.id !== approval.id), approval]);
      return approval.id;
    } catch (cause) {
      setError(message(cause));
      return null;
    }
  }, []);

  const decide = useCallback(
    async (approval: Approval, approved: boolean) => {
      setError(null);
      const settled = () => setApprovals((current) => current.filter((a) => a.id !== approval.id));
      try {
        const result = await api.decide(approval.id, approved);
        settled();
        if (approval.action === "delete_conversation" && result.approval.status === "executed") {
          if (active.current === approval.conversation_id) await open(null);
          await refreshList();
          return;
        }
        if (approval.action === "export_conversation" && approved) {
          window.location.assign(api.exportUrl(approval.id));
        }
        if (active.current !== approval.conversation_id) return;
        const detail = await api.conversation(approval.conversation_id);
        if (active.current === approval.conversation_id) {
          setMessages(detail.messages);
          setMedia(detail.media);
          setApprovals(detail.approvals);
        }
      } catch (cause) {
        // Already decided elsewhere, or expired: it is no longer ours to answer.
        if (cause instanceof ApiError && cause.status === 409) settled();
        setError(message(cause));
      }
    },
    [open, refreshList],
  );

  return {
    conversations,
    activeId,
    messages,
    media,
    approvals,
    step: (activeId && steps[activeId]) || null,
    upload: (activeId && uploads[activeId]) || null,
    loading,
    error,
    setError,
    open,
    addFiles,
    ask,
    decide,
    removeMedia: (id: string) => request(() => api.deleteMedia(id)),
    removeConversation: (id: string) => request(() => api.deleteConversation(id)),
    exportConversation: (id: string) => request(() => api.exportConversation(id)),
  };
}
