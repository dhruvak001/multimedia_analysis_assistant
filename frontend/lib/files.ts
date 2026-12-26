/** Client-side checks. The server validates again; these only give faster feedback. */
import type { AppConfig } from "@/types";
import { bytes } from "./format";

export function extension(name: string): string {
  return name.includes(".") ? name.split(".").pop()!.toLowerCase() : "";
}

export function problemWith(file: File, config: AppConfig): string | null {
  const supported = Object.values(config.formats).flat();
  if (!supported.includes(extension(file.name))) return "Unsupported format";
  if (file.size === 0) return "The file is empty";
  if (file.size > config.limits.max_upload_mb * 1024 * 1024) {
    return `Larger than ${config.limits.max_upload_mb} MB (${bytes(file.size)})`;
  }
  return null;
}

export async function sha256(file: File): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", await file.arrayBuffer());
  return Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, "0")).join("");
}
