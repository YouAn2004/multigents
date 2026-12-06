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
      const payload = (await response.json()) as { detail?: string };
      if (payload.detail) {
        message = payload.detail;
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
  onError?: (error: Event) => void
): () => void {
  const source = new EventSource(`/api/runs/${encodeURIComponent(runId)}/stream`);

  source.onmessage = (messageEvent) => {
    try {
      const parsed = JSON.parse(messageEvent.data) as TraceEvent;
      onEvent(parsed);
    } catch {
      // Ignore malformed SSE frames.
    }
  };

  source.onerror = (event) => {
    onError?.(event);
  };

  return () => {
    source.close();
  };
}
