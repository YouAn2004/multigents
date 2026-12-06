import type {
  BenchmarkCase,
  CreateRunResponse,
  HealthResponse,
  HumanAction,
  RunConfig,
  RunDetailResponse,
  RunRecord,
  TraceEvent,
} from "./types";

function formatErrorDetail(detail: unknown): string | null {
  if (typeof detail === "string" && detail.trim()) {
    return detail;
  }

  if (Array.isArray(detail)) {
    const parts = detail
      .map((item) => {
        if (typeof item === "string") {
          return item;
        }
        if (item && typeof item === "object") {
          const record = item as { msg?: unknown; loc?: unknown };
          const msg = typeof record.msg === "string" ? record.msg : "";
          const loc = Array.isArray(record.loc)
            ? record.loc.map(String).join(".")
            : "";
          if (loc && msg) {
            return `${loc}: ${msg}`;
          }
          if (msg) {
            return msg;
          }
        }
        return null;
      })
      .filter((entry): entry is string => Boolean(entry));

    if (parts.length > 0) {
      return parts.join("; ");
    }
  }

  return null;
}

async function requestJson<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await fetch(url, {
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers ?? {}),
    },
    ...init,
  });

  if (!response.ok) {
    let message = `Request failed with status ${response.status}`;
    try {
      const payload = (await response.json()) as { detail?: unknown };
      const formatted = formatErrorDetail(payload.detail);
      if (formatted) {
        message = formatted;
      }
    } catch {
      // Ignore non-JSON error responses.
    }
    throw new Error(message);
  }

  return (await response.json()) as T;
}

export function createRun(config: RunConfig): Promise<CreateRunResponse> {
  return requestJson<CreateRunResponse>("/api/runs", {
    method: "POST",
    body: JSON.stringify(config),
  });
}

export function listRuns(limit = 50): Promise<RunRecord[]> {
  return requestJson<RunRecord[]>(`/api/runs?limit=${limit}`);
}

export function getRunDetail(runId: string): Promise<RunDetailResponse> {
  return requestJson<RunDetailResponse>(`/api/runs/${encodeURIComponent(runId)}`);
}

export function submitDecision(runId: string, action: HumanAction): Promise<RunRecord> {
  return requestJson<RunRecord>(`/api/runs/${encodeURIComponent(runId)}/decision`, {
    method: "POST",
    body: JSON.stringify(action),
  });
}

export function getHealth(): Promise<HealthResponse> {
  return requestJson<HealthResponse>("/api/health");
}

export function listBenchmarks(): Promise<BenchmarkCase[]> {
  return requestJson<BenchmarkCase[]>("/api/benchmarks");
}

export function subscribeRunEvents(
  runId: string,
  onEvent: (event: TraceEvent) => void,
  onError?: (error: Event) => void,
  onStreamEnd?: () => void
): () => void {
  const source = new EventSource(`/api/runs/${encodeURIComponent(runId)}/stream`);
  let closed = false;

  const handleStreamEnd = () => {
    if (closed) {
      return;
    }
    closed = true;
    source.close();
    onStreamEnd?.();
  };

  source.onmessage = (messageEvent) => {
    try {
      const parsed = JSON.parse(messageEvent.data) as TraceEvent;
      onEvent(parsed);
    } catch {
      // Ignore malformed SSE frames.
    }
  };

  if (typeof source.addEventListener === "function") {
    source.addEventListener("stream_end", handleStreamEnd);
  }

  source.onerror = (event) => {
    if (!closed) {
      onError?.(event);
    }
  };

  return () => {
    closed = true;
    if (typeof source.removeEventListener === "function") {
      source.removeEventListener("stream_end", handleStreamEnd);
    }
    source.close();
  };
}
