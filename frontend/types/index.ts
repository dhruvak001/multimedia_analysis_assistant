// Mirrors backend/app/models/domain.py and schemas/api.py.

export type MediaKind = "image" | "video" | "audio";
export type MediaStatus = "queued" | "processing" | "ready" | "failed";

export interface Media {
  id: string;
  conversation_id: string;
  filename: string;
  kind: MediaKind;
  mime_type: string;
  size_bytes: number;
  sha256: string;
  status: MediaStatus;
  stage: string;
  progress: number;
  error: string | null;
  duration: number | null;
  summary: string;
  warnings: string[];
  thumbnail_id: string | null;
  segment_count: number;
  timings_ms: Record<string, number>;
  model_calls: number;
  reused: boolean;
}

export interface Citation {
  ref: number;
  evidence_id: string;
  type: "image" | "video" | "audio" | "file";
  media_id: string;
  filename: string;
  sha256: string;
  start: number | null;
  end: number | null;
  thumbnail_id: string | null;
  snippet: string;
  speaker: string | null;
}

export interface AnswerBlock {
  text: string;
  refs: number[];
}

export type MessageStatus =
  | "answered"
  | "partial"
  | "abstained"
  | "clarification"
  | "approval_required"
  | "action_completed"
  | "action_cancelled"
  | "info";

export interface Message {
  id: string;
  conversation_id: string;
  seq: number;
  role: "user" | "assistant";
  content: string;
  created_at: string;
  status: MessageStatus | null;
  blocks: AnswerBlock[];
  citations: Citation[];
  clarification_options: string[];
  approval_id: string | null;
  media_ids: string[];
  timings_ms: Record<string, number>;
  model_calls: number;
  cached: boolean;
}

export interface Conversation {
  id: string;
  title: string;
  created_at: string;
  updated_at: string;
}

export interface Approval {
  id: string;
  conversation_id: string;
  action: "delete_conversation" | "delete_media" | "export_conversation";
  summary: string;
  source: "chat" | "web" | "mcp";
  status: "pending" | "approved" | "rejected" | "executed" | "failed";
}

export interface ConversationDetail {
  conversation: Conversation;
  messages: Message[];
  media: Media[];
  approvals: Approval[];
}

export interface UploadItem {
  filename: string;
  media: Media | null;
  duplicate: boolean;
  error: string | null;
}

export interface AppConfig {
  provider: string;
  models: Record<string, string>;
  mock: boolean;
  privacy_notice: string;
  limits: {
    max_upload_mb: number;
    max_files_per_upload: number;
    max_video_seconds: number;
    max_audio_seconds: number;
    question_chars: number;
  };
  formats: Record<MediaKind, string[]>;
  store_thumbnails: boolean;
}

export interface Health {
  status: string;
  checks: Record<string, boolean>;
  problems: string[];
}

export interface Segment {
  id: string;
  kind: string;
  start: number | null;
  end: number | null;
  text: string;
  speaker: string | null;
}

export interface Evidence {
  segment: Segment;
  filename: string;
  context: Segment[];
}
