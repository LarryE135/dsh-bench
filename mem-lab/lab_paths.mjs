import { existsSync, readFileSync, realpathSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath, pathToFileURL } from 'node:url';

export const releases = new Map([
  ['0.3.0-rc.2', 'dsh-rc030-2'],
  ['0.3.0-rc.1', 'dsh-rc030-1'],
  ['0.3.0-alpha.1', 'dsh-alpha030'],
  ['0.2.2-rc.5', 'dsh-stable'],
  ['0.1.7-rc.1', 'dsh-alpha.keep-0.1.7-rc.1'],
]);
export const supportedRuntimes = [...releases.keys()];
export const version = process.env.DSH_T3_VERSION || '0.3.0-rc.2';
const local = process.env.LOCALAPPDATA || join(homedir(), 'AppData', 'Local');
export const runtime = resolve(process.env.DSH_T3_RUNTIME || join(local, releases.get(version) ?? 'dsh-unsupported'));
export const labRoot = dirname(fileURLToPath(import.meta.url));

// Only disposable lab profiles may be used. Several plugins reset a whole store.
export function isolatedHome(path) {
  const homes = join(realpathSync(labRoot), 'homes');
  const home = resolve(path);
  if (dirname(home) !== homes || realpathSync(home) !== home || !existsSync(join(home, 'profiles', 'web', 'package.json'))) {
    throw Error('Expected a dedicated, installed lab profile in ' + join(homes, '<name>', 'profiles', 'web'));
  }
  return home;
}

// Only live model adapters need this external integration.
export function loadProviders() {
  const base = process.env.DSH_T3_ACP_ROOT || resolve(labRoot, '..', '..', 'dsh-t3-acp');
  return import(pathToFileURL(resolve(base, 'src', 'providers.mjs')).href);
}
export const json = file => JSON.parse(readFileSync(file, 'utf8').replace(/^\uFEFF/, ''));
export const at = base => {
  const req = createRequire(join(base, 'package.json'));
  return name => import(pathToFileURL(req.resolve(name)).href);
};
export function checkRuntime(dir = runtime, expected = version) {
  if (!releases.has(expected)) throw Error('Unsupported DSH version: ' + expected);
  const required = ['dsh', 'dsh-base', 'dsh-app-boot', 'dsh-acp', 'dsh-acp-app', 'dsh-web-app',
    'dsh-web-frontend', 'dsh-llm', 'dsh-llm-pi-ai', 'dsh-agent', 'dsh-agent-preset',
    'dsh-agent-preset-registry', 'dsh-workflow-ptc', 'dsh-session',
    'dsh-session-persistence-jsonl', 'dsh-attachment-local', 'dsh-cordis-host-runner'];
  if (expected.startsWith('0.3.')) required.splice(12, 0, 'dsh-tool-registry-ptc');
  for (const pkg of required) {
    const name = '@deepseek-ai/' + pkg;
    const file = join(dir, 'node_modules', name, 'package.json');
    const meta = existsSync(file) ? json(file) : null;
    if (meta?.name !== name || meta.version !== expected) {
      throw Error('Need ' + name + '@' + expected + ' under DSH_T3_RUNTIME: ' + dir +
        ' (found ' + (meta ? meta.name + '@' + meta.version : 'missing') + ')');
    }
  }
}
