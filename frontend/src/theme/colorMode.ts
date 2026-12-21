// Colour-mode preference: pure helpers (no DOM, no React) so they can be unit tested.
// The hook that applies the mode lives in hooks/useColorMode.ts.

export type ColorModePreference = "system" | "light" | "dark";
export type ResolvedColorMode = "light" | "dark";

export const COLOR_MODE_STORAGE_KEY = "codekb.colorMode";

export const COLOR_MODE_PREFERENCES: readonly ColorModePreference[] = [
  "system",
  "light",
  "dark",
];

/** Read a stored value; anything unknown (or missing) means "follow the system". */
export function parsePreference(
  raw: string | null | undefined,
): ColorModePreference {
  return raw === "light" || raw === "dark" ? raw : "system";
}

/** The mode to render, given the preference and whether the OS prefers dark. */
export function resolveMode(
  preference: ColorModePreference,
  systemPrefersDark: boolean,
): ResolvedColorMode {
  if (preference === "system") return systemPrefersDark ? "dark" : "light";
  return preference;
}
