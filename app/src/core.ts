// Connection to the Python core: Rust starts it and reports its port and session token.
import { invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import createClient, { type Client } from "openapi-fetch";
import { ref, shallowRef } from "vue";
import type { paths } from "./api/schema";

export type CoreStatus =
  | { state: "starting" }
  | { state: "ready"; port: number; token: string }
  | { state: "failed"; message: string };

export const coreStatus = ref<CoreStatus>({ state: "starting" });
export const api = shallowRef<Client<paths> | null>(null);

function apply(status: CoreStatus) {
  coreStatus.value = status;
  api.value =
    status.state === "ready"
      ? createClient<paths>({
          baseUrl: `http://127.0.0.1:${status.port}`,
          headers: { Authorization: `Bearer ${status.token}` },
        })
      : null;
}

export async function connectCore() {
  // Listen first, then read the current state, so a "ready" sent in between is never missed.
  await listen<CoreStatus>("core-status", (event) => apply(event.payload));
  apply(await invoke<CoreStatus>("core_status"));
}

export function requireApi(): Client<paths> {
  if (!api.value) throw new Error("The OdooDeck core is not ready yet");
  return api.value;
}
