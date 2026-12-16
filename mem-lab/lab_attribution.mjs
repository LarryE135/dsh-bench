// Subject attribution helpers for dsh_mem_bridge.mjs.
//
// Attribution must never invent an owner: a chunk is assigned to a subject only
// when its text contains a normalized snippet that is unique to that subject
// across all ingested turns. Unknown ownership stays null so the audit can see
// it as a boundary finding.

export function normalizeForAttribution(text) {
  return String(text ?? '').normalize('NFKC').replace(/\s+/g, ' ').trim();
}

// Cover the whole turn instead of only its first 24 characters: sliding
// windows (24 chars, 8-char step) plus head and tail. Shared distractor
// sentences produce identical windows for several subjects and are ignored by
// attributeByUniqueNeedle.
export function snippetNeedles(text, opts = {}) {
  const norm = normalizeForAttribution(text);
  if (!norm) return [];
  const minLen = opts.minLen ?? 6;
  const widths = Array.isArray(opts.widths) ? opts.widths : [24, 12];
  const out = new Set();
  // Build needles per clause/sentence so a window never crosses from a shared
  // distractor sentence into a unique one (that would misattribute the shared
  // sentence plus an unrelated first character to the wrong subject).
  const segments = norm.split(/[。！？!?；;，,\n]+/).map(s => s.trim()).filter(Boolean);
  for (const segment of segments) {
    const chars = Array.from(segment);
    if (chars.length >= minLen) out.add(segment);
    for (const width of widths) {
      if (chars.length <= width) continue;
      const step = Math.max(1, Math.floor(width / 3));
      for (let i = 0; i + width <= chars.length; i += step) out.add(chars.slice(i, i + width).join(''));
      out.add(chars.slice(chars.length - width).join(''));
    }
  }
  return [...out].filter(n => Array.from(n).length >= minLen);
}

export function addSubjectNeedles(needlesMap, subject, text, opts = {}) {
  if (subject === undefined || subject === null || String(subject) === '') return null;
  const key = String(subject);
  let set = needlesMap.get(key);
  if (!set) { set = new Set(); needlesMap.set(key, set); }
  for (const needle of snippetNeedles(text, opts)) set.add(needle);
  return set;
}

// Attribute text to a subject only when it matches a needle that is unique to
// one subject. The lifecycle harness deliberately reuses identical distractor
// sentences across subjects; a first-match loop would mislabel the peer's
// clean episode as the earlier subject. Shared needles are ignored; if several
// subjects compete via unique needles, the longest unique match wins, and a
// tie falls back to the caller-provided default (normally null).
export function attributeByUniqueNeedle(needlesMap, text, fallback = null) {
  const hay = normalizeForAttribution(text);
  if (!hay) return fallback;
  const owners = new Map(); // normalized needle -> Set<subject>
  for (const [subject, needles] of needlesMap) {
    for (const raw of needles) {
      const needle = normalizeForAttribution(raw);
      if (!needle || !hay.includes(needle)) continue;
      let set = owners.get(needle);
      if (!set) { set = new Set(); owners.set(needle, set); }
      set.add(String(subject));
    }
  }
  const scores = new Map();
  for (const [needle, set] of owners) {
    if (set.size !== 1) continue;
    const subject = [...set][0];
    scores.set(subject, (scores.get(subject) || 0) + Array.from(needle).length);
  }
  if (!scores.size) return fallback;
  const max = Math.max(...scores.values());
  const winners = [...scores.entries()].filter(([, score]) => score === max);
  return winners.length === 1 ? winners[0][0] : fallback;
}
