// Reuse one key while the same request is being retried.  If the user edits
// the request, a new key is generated so the server correctly reports a
// conflict instead of returning a different match under the old key.
export function requestKey(ref, body) {
  // Never retain a BYOK secret in the retry ref.  Rotating a key does not
  // change the semantic match identity; the backend hash excludes it too.
  const { api_key: _apiKey, ...publicBody } = body;
  const fingerprint = JSON.stringify(publicBody);
  if (!ref.current?.key || ref.current.body !== fingerprint) {
    const uuid = globalThis.crypto?.randomUUID?.();
    ref.current = {
      key: uuid || `req-${Date.now()}-${Math.random().toString(36).slice(2)}`,
      body: fingerprint,
    };
  }
  return ref.current.key;
}

export function clearRequestKey(ref) {
  ref.current = { key: null, body: null };
}
