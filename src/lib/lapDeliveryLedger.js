export function rememberLapStart(ledger, event, status) {
  const token = event?.lap_delivery_key;
  if (status !== 'started' || typeof token !== 'string' || !token || token.length > 200
    || typeof event.id !== 'string' || !event.id) return;
  ledger.set(token, event.id);
  while (ledger.size > 128) ledger.delete(ledger.keys().next().value);
}

export function lapAlreadyStarted(ledger, event, includeSelf = false) {
  return Boolean(typeof event?.lap_delivery_key === 'string'
    && ledger.has(event.lap_delivery_key) && (includeSelf || ledger.get(event.lap_delivery_key) !== event.id));
}
