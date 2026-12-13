// The local server and browser share a wall clock. Date.now has integer-ms
// precision: use the sender's lower quantum and the receiver's upper quantum.
// This bounds age; it cannot prove ordering within the same millisecond.
export function localTransportAge(sentAtS, receivedMs) {
  if (!Number.isSafeInteger(receivedMs) || receivedMs < 0
    || !Number.isFinite(sentAtS) || sentAtS < 0) return null;
  const sentMs = Math.floor(sentAtS * 1000);
  if (!Number.isSafeInteger(sentMs) || sentMs < 0 || sentMs > receivedMs) return null;
  const upperMs = receivedMs - sentMs + 1;
  return Number.isSafeInteger(upperMs) ? upperMs / 1000 : null;
}
