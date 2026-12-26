import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Composer } from "@/components/Composer";
import { EvidenceViewer } from "@/components/EvidenceViewer";
import { MessageView } from "@/components/MessageView";
import { SetupCard } from "@/components/SetupCard";
import { problemWith } from "@/lib/files";
import { clock, span } from "@/lib/format";
import { parseEvent, readEvents } from "@/lib/sse";
import type { AppConfig, Citation, Message } from "@/types";

afterEach(cleanup);

const citation: Citation = {
  ref: 1,
  evidence_id: "file:med_1",
  type: "audio",
  media_id: "med_1",
  filename: "rec.mp3",
  sha256: "abc",
  start: 73,
  end: 77,
  thumbnail_id: null,
  snippet: "The project deadline is Friday.",
  speaker: null,
};

const reply: Message = {
  id: "msg_1",
  conversation_id: "con_1",
  seq: 2,
  role: "assistant",
  content: "The deadline is Friday.",
  created_at: "2026-01-01T00:00:00Z",
  status: "answered",
  blocks: [{ text: "The deadline is Friday.", refs: [1] }],
  citations: [citation],
  clarification_options: [],
  approval_id: null,
  media_ids: [],
  timings_ms: { total: 1500 },
  model_calls: 2,
  cached: false,
};

const noop = () => undefined;

describe("formatting", () => {
  it("renders timestamps the way people read them", () => {
    expect(clock(5)).toBe("0:05");
    expect(clock(3725)).toBe("1:02:05");
    expect(span(73, 77)).toBe("1:13–1:17");
    expect(span(73, 73.4)).toBe("1:13");
    expect(span(null, null)).toBe("");
  });
});

describe("file validation", () => {
  const config = {
    formats: { image: ["png"], video: ["mp4"], audio: ["mp3"] },
    limits: { max_upload_mb: 1 },
  } as AppConfig;

  it("flags unsupported, empty and oversized files before upload", () => {
    expect(problemWith(new File(["x"], "a.exe"), config)).toMatch(/Unsupported/);
    expect(problemWith(new File([], "a.png"), config)).toMatch(/empty/);
    expect(problemWith(new File([new Uint8Array(2 ** 21)], "a.mp4"), config)).toMatch(/Larger/);
    expect(problemWith(new File(["x"], "A.MP3"), config)).toBeNull();
  });
});

describe("server-sent events", () => {
  it("parses events and ignores keep-alive comments", () => {
    expect(parseEvent('event: step\ndata: {"label":"x"}')).toEqual({
      event: "step",
      data: '{"label":"x"}',
    });
    expect(parseEvent(": keep-alive")).toBeNull();
  });

  it("reassembles events split across network chunks", async () => {
    const encoder = new TextEncoder();
    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(encoder.encode("event: step\nda"));
        controller.enqueue(encoder.encode("ta: 1\n\nevent: result\ndata: 2\n\n"));
        controller.close();
      },
    });
    const seen = [];
    for await (const event of readEvents(stream)) seen.push(`${event.event}:${event.data}`);
    expect(seen).toEqual(["step:1", "result:2"]);
  });
});

describe("answers", () => {
  it("opens the cited evidence from the marker and the source card", () => {
    const onSelect = vi.fn();
    render(
      <MessageView message={reply} selected={null} isLatest onSelect={onSelect} onReply={noop} onReviewApproval={noop} />,
    );
    fireEvent.click(screen.getByRole("button", { name: /Open source 1: rec.mp3 at 1:13/ }));
    fireEvent.click(screen.getByRole("button", { name: /^Source 1: rec.mp3/ }));
    expect(onSelect).toHaveBeenCalledTimes(2);
    expect(onSelect).toHaveBeenCalledWith(citation);
  });

  it("offers clarification choices only on the latest message", () => {
    const onReply = vi.fn();
    const asking = { ...reply, status: "clarification" as const, clarification_options: ["a.mp4"], citations: [], blocks: [] };
    const { rerender } = render(
      <MessageView message={asking} selected={null} isLatest onSelect={noop} onReply={onReply} onReviewApproval={noop} />,
    );
    fireEvent.click(screen.getByRole("button", { name: "a.mp4" }));
    expect(onReply).toHaveBeenCalledWith("a.mp4");
    rerender(
      <MessageView message={asking} selected={null} isLatest={false} onSelect={noop} onReply={onReply} onReviewApproval={noop} />,
    );
    expect(screen.queryByRole("button", { name: "a.mp4" })).toBeNull();
  });
});

describe("approval requests", () => {
  it("can be reviewed only while still pending", () => {
    const waiting = { ...reply, status: "approval_required" as const, approval_id: "apr_1", citations: [] };
    const view = (pending: string[]) => (
      <MessageView message={waiting} selected={null} isLatest pendingApprovals={new Set(pending)} onSelect={noop} onReply={noop} onReviewApproval={noop} />
    );
    const { rerender } = render(view(["apr_1"]));
    expect(screen.getByRole("button", { name: "Review request" })).toBeTruthy();
    rerender(view([]));
    expect(screen.queryByRole("button", { name: "Review request" })).toBeNull();
  });
});

describe("evidence without the original file", () => {
  it("explains what is missing and asks to reselect it", () => {
    const onReselect = vi.fn();
    render(<EvidenceViewer citation={{ ...citation, type: "file" }} local={undefined} onReselect={onReselect} onClose={noop} />);
    expect(screen.getByText(/original file is not available/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /Select original file/ }));
    expect(onReselect).toHaveBeenCalled();
  });
});

describe("setup", () => {
  it("says what is wrong and how to fix it, without asking for the key", () => {
    render(<SetupCard problem="No Gemini API key is set." />);
    expect(screen.getByRole("alert").textContent).toContain("No Gemini API key");
    expect(screen.getByRole("link", { name: "Google AI Studio" })).toBeTruthy();
    expect(screen.queryByRole("textbox")).toBeNull();
  });
});

describe("composer", () => {
  it("sends on Enter, keeps Shift+Enter, and restores a failed question", async () => {
    const onSend = vi.fn().mockResolvedValue(false);
    render(<Composer busy={false} maxLength={100} scopeLabel="" placeholder="Ask" onAttach={noop} onSend={onSend} />);
    const box = screen.getByRole("textbox") as HTMLTextAreaElement;
    fireEvent.change(box, { target: { value: "What happened?" } });
    fireEvent.keyDown(box, { key: "Enter", shiftKey: true });
    expect(onSend).not.toHaveBeenCalled();
    fireEvent.keyDown(box, { key: "Enter" });
    expect(onSend).toHaveBeenCalledWith("What happened?");
    await vi.waitFor(() => expect(box.value).toBe("What happened?"));
  });
});
