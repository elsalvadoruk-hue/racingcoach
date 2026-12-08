let knownAsset;

// Record the running production bundle, without origins, URLs or user paths.
export function runningClientAsset() {
  if (knownAsset) return knownAsset;
  if (typeof document === 'undefined') return null;
  for (const script of document.scripts) {
    const match = script.src?.match(/\/(main\.[a-f0-9]{8,64}\.js)(?:[?#]|$)/i);
    if (match) { knownAsset = match[1]; return knownAsset; }
  }
  return null;
}
