// Light, dark or follow Windows (T-41). A GUI preference: kept in localStorage, not in the core's settings.
// index.html sets data-theme before anything paints with the same key and rules; keep the two in step.
import { getCurrentWindow } from "@tauri-apps/api/window";
import { ref } from "vue";

export type ThemeChoice = "system" | "light" | "dark";

export const THEME_CHOICES: { id: ThemeChoice; label: string }[] = [
  { id: "system", label: "System" },
  { id: "light", label: "Light" },
  { id: "dark", label: "Dark" },
];

const KEY = "odoodeck.theme";
const media = window.matchMedia("(prefers-color-scheme: dark)");

function stored(): ThemeChoice {
  try {
    const value = localStorage.getItem(KEY);
    if (value === "light" || value === "dark" || value === "system") return value;
  } catch {
    // Storage blocked: fall back to the system theme.
  }
  return "system";
}

export const theme = ref<ThemeChoice>(stored());

function apply() {
  const dark = theme.value === "dark" || (theme.value === "system" && media.matches);
  document.documentElement.dataset.theme = dark ? "dark" : "light";
}

// The native window theme (WebView2's colour scheme, the system menus): null follows Windows.
async function syncWindow() {
  try {
    await getCurrentWindow().setTheme(theme.value === "system" ? null : theme.value);
  } catch {
    // Not in Tauri, or not allowed: the page colours still switch.
  }
  apply(); // Back on "system", the media query may only now report Windows' own theme again.
}

export function setTheme(choice: ThemeChoice) {
  theme.value = choice;
  try {
    localStorage.setItem(KEY, choice);
  } catch {
    // Not saved; it still applies until the app closes.
  }
  apply();
  void syncWindow();
}

/** Called once before the app mounts. */
export function initTheme() {
  apply();
  media.addEventListener("change", () => {
    if (theme.value === "system") apply();
  });
  void syncWindow();
}
