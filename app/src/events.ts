// Live events from the core's /events socket (spec: Local API). Screens wait on these instead of polling.
import { watch } from "vue";
import type { components } from "./api/schema";
import { coreStatus, requireApi } from "./core";

export type Job = components["schemas"]["JobOut"];
export type CoreEvent = { type: string; data: unknown };
type Listener = (event: CoreEvent) => void;

const listeners = new Set<Listener>();
let socket: WebSocket | null = null;
let retry: ReturnType<typeof setTimeout> | undefined;

function open(port: number, token: string) {
  socket = new WebSocket(`ws://127.0.0.1:${port}/api/v1/events?token=${encodeURIComponent(token)}`);
  socket.onmessage = (message) => {
    const event = JSON.parse(String(message.data)) as CoreEvent;
    listeners.forEach((listener) => listener(event));
  };
  socket.onclose = () => {
    socket = null;
    const status = coreStatus.value;
    if (status.state === "ready") retry = setTimeout(() => open(status.port, status.token), 1000);
  };
}

export function connectEvents() {
  watch(
    coreStatus,
    (status) => {
      clearTimeout(retry);
      socket?.close();
      socket = null;
      if (status.state === "ready") open(status.port, status.token);
    },
    { immediate: true },
  );
}

export function onEvent(listener: Listener): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

const FINISHED = new Set(["done", "failed", "cancelled"]);

/** Resolves when the job finishes; `onProgress` gets each update before that. */
export function waitForJob(id: string, onProgress?: (job: Job) => void): Promise<Job> {
  return new Promise((resolve, reject) => {
    const stop = onEvent((event) => {
      if (!event.type.startsWith("job.")) return;
      const job = event.data as Job;
      if (job.id !== id) return;
      if (FINISHED.has(job.state)) {
        stop();
        resolve(job);
      } else {
        onProgress?.(job);
      }
    });
    // The job may have finished before we subscribed: read it once.
    requireApi()
      .GET("/api/v1/jobs/{job_id}", { params: { path: { job_id: id } } })
      .then(({ data }) => {
        if (data && FINISHED.has(data.state)) {
          stop();
          resolve(data);
        }
      })
      .catch((error: unknown) => {
        stop();
        reject(error instanceof Error ? error : new Error(String(error)));
      });
  });
}
