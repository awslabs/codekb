import { applyMode, Mode } from "@cloudscape-design/global-styles";
import { useSyncExternalStore } from "react";
import {
  COLOR_MODE_STORAGE_KEY,
  type ColorModePreference,
  parsePreference,
  type ResolvedColorMode,
  resolveMode,
} from "../theme/colorMode";

// A tiny external store: the preference (localStorage) and the OS setting
// (prefers-color-scheme) decide the mode; every subscriber re-renders when either changes.

const DARK_QUERY = "(prefers-color-scheme: dark)";
const listeners = new Set<() => void>();

function systemPrefersDark(): boolean {
  return typeof window !== "undefined" && window.matchMedia(DARK_QUERY).matches;
}

function readPreference(): ColorModePreference {
  try {
    return parsePreference(window.localStorage.getItem(COLOR_MODE_STORAGE_KEY));
  } catch {
    return "system"; // storage blocked (private mode, policy): follow the system
  }
}

function currentMode(): ResolvedColorMode {
  return resolveMode(readPreference(), systemPrefersDark());
}

function apply(): void {
  applyMode(currentMode() === "dark" ? Mode.Dark : Mode.Light);
  // Native controls (scrollbars, form fields) follow the same choice.
  document.documentElement.style.colorScheme = currentMode();
}

function notify(): void {
  apply();
  for (const listener of listeners) listener();
}

let started = false;

/** Apply the saved mode before the first render (no flash) and follow OS changes. */
export function initColorMode(): void {
  if (started) return;
  started = true;
  apply();
  window.matchMedia(DARK_QUERY).addEventListener("change", notify);
  window.addEventListener("storage", (event) => {
    if (event.key === COLOR_MODE_STORAGE_KEY) notify(); // another tab changed it
  });
}

export function setColorModePreference(preference: ColorModePreference): void {
  try {
    if (preference === "system")
      window.localStorage.removeItem(COLOR_MODE_STORAGE_KEY);
    else window.localStorage.setItem(COLOR_MODE_STORAGE_KEY, preference);
  } catch {
    // Not persisted, but still applied for this page view.
  }
  notify();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** The saved preference ("system" until the user picks one). */
export function useColorModePreference(): ColorModePreference {
  return useSyncExternalStore(subscribe, readPreference, () => "system");
}

/** The mode actually shown, for components that paint with their own colours. */
export function useResolvedColorMode(): ResolvedColorMode {
  return useSyncExternalStore(subscribe, currentMode, () => "light");
}

export function useIsDark(): boolean {
  return useResolvedColorMode() === "dark";
}
