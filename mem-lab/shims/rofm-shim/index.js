import { RofmPlugin } from '../dsh-rofm/lib/plugin.js';
export const name = 'rofm-shim';
export const inject = ['systemPrompt', 'tools', 'tokenMeter'];
export function apply(ctx, config) {
  const p = new RofmPlugin(ctx, config ?? {});
  const origLog = p.log.bind(p);
  p.log = (level, message) => { console.error('[ROFM ' + level + '] ' + message); origLog(level, message); };
  const w = Number(config?.compress?.contextWindowTokens) || 10000;
  const nodes = Array.from({ length: 400 }, (_, seq) => ({ seq, heuristicTokens: 300 }));
  p.getTokenMeter = () => ({ measure: () => ({ totalTokens: Math.round(w * 0.7), surfaceTokens: Math.round(w * 0.7), nodes }) });
  globalThis.__rofm = p;
  p.start();
}
