// History sync can replay old commands after the in-memory dedup cache expires.
export function liveMessages(event) {
  if (event?.type !== 'notify' || !Array.isArray(event.messages)) return [];
  return event.messages.filter(msg => typeof msg?.key?.id === 'string' && msg.key.id.trim());
}

export function canProbeAfterTimeout(failures, authFailed) {
  return !authFailed && failures.length > 0 && failures.every(f => f.reason === 'close_408');
}
