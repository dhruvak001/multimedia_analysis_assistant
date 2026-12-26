import type {
  AppConfig,
  Approval,
  Conversation,
  ConversationDetail,
  Evidence,
  Health,
  Media,
  Message,
  UploadItem,
} from "@/types";
import { readEvents } from "./sse";

export class ApiError extends Error {
  constructor(
    message: string,
    readonly code: string,
    readonly status: number,
  ) {
    super(message);
  }
}

function toError(status: number, body: unknown): ApiError {
  const error = (body as { error?: { code?: string; message?: string } } | null)?.error;
  return new ApiError(
    error?.message ?? `The request failed (${status}).`,
    error?.code ?? "request_failed",
    status,
  );
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`/api${path}`, {
      ...init,
      cache: "no-store",
      headers: init.body ? { "content-type": "application/json" } : undefined,
    });
  } catch {
    throw new ApiError("Could not reach the server.", "offline", 0);
  }
  const body = await response.json().catch(() => null);
  if (!response.ok) throw toError(response.status, body);
  return body as T;
}

const post = <T>(path: string, body: unknown = {}) =>
  request<T>(path, { method: "POST", body: JSON.stringify(body) });

/** XHR rather than fetch, because it reports upload progress. */
function uploadMedia(
  conversationId: string,
  files: File[],
  onProgress: (fraction: number) => void,
): Promise<UploadItem[]> {
  return new Promise((resolve, reject) => {
    const form = new FormData();
    for (const file of files) form.append("files", file, file.name);
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `/api/conversations/${conversationId}/media`);
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable) onProgress(event.loaded / event.total);
    };
    xhr.onload = () => {
      let body: unknown = null;
      try {
        body = JSON.parse(xhr.responseText);
      } catch {
        /* handled below */
      }
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve((body as { results: UploadItem[] }).results);
      } else {
        reject(toError(xhr.status, body));
      }
    };
    xhr.onerror = () => reject(new ApiError("The upload was interrupted.", "offline", 0));
    xhr.send(form);
  });
}

async function ask(
  conversationId: string,
  body: { question: string; media_ids: string[]; request_id: string },
  onStep: (label: string) => void,
): Promise<Message> {
  const response = await fetch(`/api/conversations/${conversationId}/ask/stream`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!response.ok || !response.body) {
    throw toError(response.status, await response.json().catch(() => null));
  }
  for await (const { event, data } of readEvents(response.body)) {
    const payload = JSON.parse(data);
    if (event === "step") onStep(payload.label);
    if (event === "result") return payload as Message;
    if (event === "error") throw new ApiError(payload.message, payload.code, 502);
  }
  throw new ApiError("The connection closed before an answer arrived.", "stream_closed", 0);
}

export const api = {
  config: () => request<AppConfig>("/config"),
  health: () => request<Health>("/health"),
  conversations: async () =>
    (await request<{ conversations: Conversation[] }>("/conversations")).conversations,
  createConversation: () => post<Conversation>("/conversations"),
  conversation: (id: string) => request<ConversationDetail>(`/conversations/${id}`),
  media: async (id: string) =>
    (await request<{ media: Media[] }>(`/conversations/${id}/media`)).media,
  deleteConversation: async (id: string) =>
    (await request<{ approval: Approval }>(`/conversations/${id}`, { method: "DELETE" })).approval,
  deleteMedia: async (id: string) =>
    (await request<{ approval: Approval }>(`/media/${id}`, { method: "DELETE" })).approval,
  exportConversation: async (id: string) =>
    (await post<{ approval: Approval }>(`/conversations/${id}/export`)).approval,
  decide: (approvalId: string, approved: boolean) =>
    post<{ approval: Approval; message: Message | null }>(`/approvals/${approvalId}/decision`, {
      approved,
    }),
  exportUrl: (approvalId: string) => `/api/approvals/${approvalId}/export`,
  thumbnailUrl: (id: string) => `/api/thumbnails/${id}`,
  evidence: (segmentId: string) => request<Evidence>(`/evidence/${segmentId}`),
  uploadMedia,
  ask,
};
