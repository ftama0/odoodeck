// What the palette and the global shortcuts ask a project screen to do. The project screen runs it with its own
// flows (gitignore question, error banners), so an action behaves the same from a button, a key or the palette.
import { defineStore } from "pinia";
import { ref } from "vue";

export type IntentKind = "start" | "stop" | "restart" | "upgrade" | "snapshot";
export type Intent = { kind: IntentKind; projectId: number; at: number };

export const useCommands = defineStore("commands", () => {
  const paletteOpen = ref(false);
  const intent = ref<Intent | null>(null);

  function request(kind: IntentKind, projectId: number) {
    intent.value = { kind, projectId, at: Date.now() };
  }

  /** The pending intent for this project, cleared once taken. */
  function take(projectId: number): Intent | null {
    const pending = intent.value;
    if (!pending || pending.projectId !== projectId) return null;
    intent.value = null;
    return pending;
  }

  return { paletteOpen, intent, request, take };
});
