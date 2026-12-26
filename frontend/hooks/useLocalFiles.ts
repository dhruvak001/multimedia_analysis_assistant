"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { sha256 } from "@/lib/files";

export interface LocalFile {
  file: File;
  url: string;
}

/**
 * Originals live only in this browser tab, keyed by content hash. After a reload
 * the user picks the files again and they are matched to the saved citations.
 */
export function useLocalFiles() {
  const [files, setFiles] = useState<Map<string, LocalFile>>(new Map());
  const urls = useRef<Set<string>>(new Set());

  useEffect(() => {
    const created = urls.current;
    return () => created.forEach((url) => URL.revokeObjectURL(url));
  }, []);

  const register = useCallback((entries: Array<[string, File]>) => {
    if (!entries.length) return;
    setFiles((current) => {
      const next = new Map(current);
      for (const [hash, file] of entries) {
        if (next.has(hash)) continue;
        const url = URL.createObjectURL(file);
        urls.current.add(url);
        next.set(hash, { file, url });
      }
      return next;
    });
  }, []);

  /** Returns how many of the picked files matched something in `expected`. */
  const rematch = useCallback(
    async (picked: File[], expected: Set<string>): Promise<number> => {
      const matches: Array<[string, File]> = [];
      for (const file of picked) {
        const hash = await sha256(file);
        if (expected.has(hash)) matches.push([hash, file]);
      }
      register(matches);
      return matches.length;
    },
    [register],
  );

  return { files, register, rematch };
}
