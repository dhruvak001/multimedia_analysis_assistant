import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { useWorkspace } from "@/hooks/useWorkspace";
import { api } from "@/lib/api";
import type { Message } from "@/types";

const detail = (id: string) => ({
  conversation: { id, title: id, created_at: "", updated_at: "" },
  messages: [],
  media: [],
  approvals: [],
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("switching conversations while a question is running", () => {
  it("shows neither its progress nor its failure in the other one", async () => {
    vi.spyOn(api, "conversations").mockResolvedValue([]);
    vi.spyOn(api, "conversation").mockImplementation(async (id) => detail(id));
    let fail: (error: Error) => void = () => undefined;
    vi.spyOn(api, "ask").mockImplementation((_id, _body, onStep) => {
      onStep("Searching your files");
      return new Promise<Message>((_resolve, reject) => (fail = reject));
    });

    const { result } = renderHook(() => useWorkspace(() => undefined));
    await act(() => result.current.open("a"));
    let outcome: Promise<boolean> | undefined;
    act(() => {
      outcome = result.current.ask("question for a", []);
    });
    await waitFor(() => expect(result.current.step).toBe("Searching your files"));

    await act(() => result.current.open("b"));
    expect(result.current.step).toBeNull();
    expect(result.current.messages).toEqual([]);

    await act(async () => fail(new Error("boom")));
    // true: do not put a's question into b's input box.
    expect(await outcome).toBe(true);
    expect(result.current.error).toBeNull();
  });
});
