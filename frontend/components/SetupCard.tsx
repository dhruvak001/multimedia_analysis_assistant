import { KeyRound } from "lucide-react";

/** Shown until a working model key is configured. The key is never typed into the browser. */
export function SetupCard({ problem }: { problem: string }) {
  return (
    <section
      aria-label="Setup needed"
      className="mx-auto mt-[6vh] max-w-lg rounded-2xl border border-line bg-raised p-5"
    >
      <h2 className="flex items-center gap-2 text-lg font-semibold">
        <KeyRound className="size-5 text-accent" aria-hidden /> Connect your Gemini key
      </h2>
      <p role="alert" className="mt-2 text-sm text-bad">
        {problem}
      </p>
      <ol className="mt-3 list-decimal space-y-2 pl-5 text-sm">
        <li>
          Get a free key from{" "}
          <a
            className="text-accent underline"
            href="https://aistudio.google.com/apikey"
            target="_blank"
            rel="noreferrer"
          >
            Google AI Studio
          </a>
          .
        </li>
        <li>
          Put it after <code className="rounded bg-panel px-1">GEMINI_API_KEY=</code> in the{" "}
          <code className="rounded bg-panel px-1">.env</code> file of the project.
        </li>
        <li>
          Run <code className="rounded bg-panel px-1">docker compose up -d</code> again and reload
          this page.
        </li>
      </ol>
      <p className="mt-3 text-xs text-muted">
        The key stays on the server. It is never sent to this browser.
      </p>
    </section>
  );
}
