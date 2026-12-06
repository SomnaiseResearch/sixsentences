/**
 * A random version 4 UUID that also works outside a secure context.
 *
 * Browsers expose `crypto.randomUUID` only on HTTPS and loopback origins, so a
 * workspace opened over plain HTTP on a LAN address would throw. The fallback
 * draws the same 122 random bits from `crypto.getRandomValues`, which every
 * context provides, and sets the RFC 9562 version and variant bits.
 */
export function randomUUID(): string {
  const source = globalThis.crypto;
  if (typeof source.randomUUID === "function") return source.randomUUID();
  const hex = Array.from(source.getRandomValues(new Uint8Array(16)), (byte, index) => {
    const value = index === 6 ? (byte & 0x0f) | 0x40 : index === 8 ? (byte & 0x3f) | 0x80 : byte;
    return value.toString(16).padStart(2, "0");
  }).join("");
  return [
    hex.slice(0, 8),
    hex.slice(8, 12),
    hex.slice(12, 16),
    hex.slice(16, 20),
    hex.slice(20),
  ].join("-");
}
