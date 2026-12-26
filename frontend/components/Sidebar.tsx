"use client";

import { Download, MessageSquare, Plus, Settings, Trash2 } from "lucide-react";
import type { Conversation } from "@/types";
import { Button, IconButton } from "./ui";

interface Props {
  conversations: Conversation[];
  activeId: string | null;
  onOpen: (id: string | null) => void;
  onDelete: (id: string) => void;
  onExport: (id: string) => void;
  onSettings: () => void;
}

export function Sidebar({ conversations, activeId, onOpen, onDelete, onExport, onSettings }: Props) {
  return (
    <div className="flex h-full flex-col bg-panel">
      <div className="p-3">
        <Button variant="primary" className="w-full" onClick={() => onOpen(null)}>
          <Plus className="size-4" aria-hidden /> New conversation
        </Button>
      </div>
      <nav aria-label="Conversations" className="min-h-0 flex-1 overflow-y-auto px-2">
        {conversations.length === 0 && (
          <p className="px-2 py-3 text-sm text-muted">No conversations yet.</p>
        )}
        <ul className="space-y-0.5">
          {conversations.map((item) => {
            const active = item.id === activeId;
            return (
              <li
                key={item.id}
                className={`group flex items-center rounded-lg ${active ? "bg-accent-soft" : "hover:bg-line/50"}`}
              >
                <button
                  type="button"
                  onClick={() => onOpen(item.id)}
                  aria-current={active ? "page" : undefined}
                  className="flex min-w-0 flex-1 items-center gap-2 px-2 py-2 text-left text-sm"
                >
                  <MessageSquare className="size-4 shrink-0 text-muted" aria-hidden />
                  <span className="truncate">{item.title}</span>
                </button>
                <div
                  className={`flex ${active ? "" : "opacity-0 group-focus-within:opacity-100 group-hover:opacity-100"}`}
                >
                  {active && (
                    <IconButton label="Export conversation" onClick={() => onExport(item.id)}>
                      <Download className="size-3.5" />
                    </IconButton>
                  )}
                  <IconButton
                    label={`Delete conversation ${item.title}`}
                    onClick={() => onDelete(item.id)}
                  >
                    <Trash2 className="size-3.5" />
                  </IconButton>
                </div>
              </li>
            );
          })}
        </ul>
      </nav>
      <div className="border-t border-line p-2">
        <Button variant="ghost" className="w-full justify-start" onClick={onSettings}>
          <Settings className="size-4" aria-hidden /> Settings and privacy
        </Button>
      </div>
    </div>
  );
}
