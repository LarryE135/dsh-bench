// Real reset for the mnemon plugin: remove the namespace's Memory Spaces via
// the plugin management tool when available, then wipe the bridge-dedicated
// MNEMON_DATA_DIR and verify that nothing remains on disk. Old spaces must not
// survive a /reset just because they are no longer queried.
import { existsSync, mkdirSync, readdirSync, rmSync } from 'node:fs';

export async function purgeMnemonNamespace({ dataDir, bodyIds = [], deleteBody = null } = {}) {
  if (!dataDir) throw Error('mnemon reset: data directory unavailable');
  const toolDeleted = [];
  const toolFailed = [];
  const ids = [...new Set((bodyIds || []).map(String).filter(Boolean))];
  for (const id of ids) {
    if (typeof deleteBody !== 'function') {
      toolFailed.push({ id, error: 'delete_tool_unavailable' });
      continue;
    }
    try {
      await deleteBody(id);
      toolDeleted.push(id);
    } catch (err) {
      toolFailed.push({ id, error: String(err?.message || err).slice(0, 200) });
    }
  }
  let diskCleared = false;
  let failure = null;
  try {
    rmSync(dataDir, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 });
    mkdirSync(dataDir, { recursive: true });
    diskCleared = true;
  } catch (err) {
    failure = String(err?.message || err);
  }
  let remaining = null;
  try { remaining = existsSync(dataDir) ? readdirSync(dataDir) : null; } catch {}
  if (failure || !diskCleared || !existsSync(dataDir) || remaining === null || remaining.length > 0) {
    throw Error('mnemon namespace purge could not be verified: ' + JSON.stringify({
      failure, diskCleared, remaining: remaining === null ? null : remaining.length,
    }));
  }
  return { toolDeleted, toolFailed, diskCleared: true, remaining: 0 };
}
