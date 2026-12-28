/**
 * The text to show for an API error response's `detail`.
 *
 * A string is shown as is. FastAPI answers a request-validation failure (422)
 * with a list of `{loc, msg, ...}` items, shown as `field: message` joined by
 * "; ". An object with a string `message` shows that. Anything else falls back
 * to `HTTP <status>`.
 *
 * No imports and only erasable TypeScript syntax, so Node can run it directly.
 */
export function errorDetailMessage(detail: unknown, status: number): string {
  if (typeof detail === "string" && detail) return detail;
  if (Array.isArray(detail)) {
    const parts: string[] = [];
    for (const item of detail) {
      if (!item || typeof item !== "object" || typeof item.msg !== "string" || !item.msg) continue;
      const loc: unknown[] = Array.isArray(item.loc) ? item.loc : [];
      const path = (loc[0] === "body" ? loc.slice(1) : loc).join(".");
      parts.push(path ? `${path}: ${item.msg}` : item.msg);
    }
    if (parts.length > 0) return parts.join("; ");
  } else if (detail && typeof detail === "object") {
    const message = (detail as { message?: unknown }).message;
    if (typeof message === "string" && message) return message;
  }
  return `HTTP ${status}`;
}
