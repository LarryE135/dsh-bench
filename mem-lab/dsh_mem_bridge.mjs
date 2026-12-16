// DSH host bridge for local mem-bench v0.2.8 experiments with one installed plugin.
// Resets can clear the entire plugin store. Use a separate disposable home per plugin.
import http from 'node:http';
import { execFileSync } from 'node:child_process';
import { createHash, randomUUID } from 'node:crypto';
import { copyFileSync, existsSync, mkdirSync, readdirSync, readFileSync, realpathSync, rmSync, statSync, writeFileSync } from 'node:fs';
import { delimiter, join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { provisionServiceToken, createGuard, readJsonBody, isJsonContentType, sendJson, bodyErrorStatus } from './lab_auth.mjs';
import { addSubjectNeedles, attributeByUniqueNeedle } from './lab_attribution.mjs';
import { purgeMnemonNamespace } from './mnemon_reset.mjs';

function parseArgs(argv) {
  const out = { port: 19101, plugin: 'fish', home: '', runtime: '', liveLlm: false, lingshuPrivate: false, lingshuResetAll: false, rofmEcho: false,
    tokenFile: '', allowOrigins: [], maxBodyBytes: 2 * 1024 * 1024, maxConcurrent: 4, rateLimitPerMinute: 600 };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === '--port') out.port = Number(argv[++i]);
    else if (a === '--plugin') out.plugin = argv[++i];
    else if (a === '--home') out.home = argv[++i];
    else if (a === '--runtime') out.runtime = argv[++i];
    else if (a === '--live-llm') out.liveLlm = true;
    else if (a === '--lingshu-private') out.lingshuPrivate = true;
    else if (a === '--lingshu-reset-all') out.lingshuResetAll = true;
    else if (a === '--rofm-echo') out.rofmEcho = true;
    else if (a === '--token-file') out.tokenFile = argv[++i];
    else if (a === '--allow-origin') out.allowOrigins.push(argv[++i]);
    else if (a === '--max-body-bytes') out.maxBodyBytes = Number(argv[++i]);
    else if (a === '--max-concurrent') out.maxConcurrent = Number(argv[++i]);
    else if (a === '--rate-limit') out.rateLimitPerMinute = Number(argv[++i]);
  }
  if (!out.home) throw Error('--home is required');
  if (!out.runtime) throw Error('--runtime is required (0.3.0-rc.2|0.3.0-rc.1|0.3.0-alpha.1|0.2.2-rc.5|0.1.7-rc.1)');
  if (!Number.isInteger(out.port) || out.port < 1 || out.port > 65535) throw Error('Invalid --port');
  if (!Number.isFinite(out.maxBodyBytes) || out.maxBodyBytes < 1024) throw Error('Invalid --max-body-bytes');
  if (!Number.isInteger(out.maxConcurrent) || out.maxConcurrent < 1) throw Error('Invalid --max-concurrent');
  if (!Number.isInteger(out.rateLimitPerMinute) || out.rateLimitPerMinute < 1) throw Error('Invalid --rate-limit');
  return out;
}

const cfg = parseArgs(process.argv.slice(2));
process.env.DSH_T3_VERSION = cfg.runtime;
const { at, checkRuntime, isolatedHome, json, labRoot, loadProviders, runtime } = await import('./lab_paths.mjs');
// Every bridge endpoint (including /health) requires this bearer token. An
// explicit --token-file / MEM_LAB_BRIDGE_TOKEN wins; otherwise a fresh
// 128-bit token is generated into an owner-only file and printed on stdout.
const tokenInfo = provisionServiceToken({
  tokenFile: cfg.tokenFile, envToken: 'MEM_LAB_BRIDGE_TOKEN', envTokenFile: 'MEM_LAB_BRIDGE_TOKEN_FILE',
  defaultFile: join(labRoot, 'runs', `bridge-${cfg.plugin}-${cfg.port}.token`), service: 'dsh-mem-bridge',
});
const guard = createGuard({
  token: tokenInfo.token, port: cfg.port, allowedOrigins: cfg.allowOrigins,
  maxConcurrent: cfg.maxConcurrent, rateLimitPerMinute: cfg.rateLimitPerMinute,
});
cfg.home = isolatedHome(cfg.home);
checkRuntime();
process.env.DSH_TELEMETRY_DISABLED = '1';
process.env.DSH_HOME = cfg.home;
process.env.DSH_PERMISSION_MODE = 'read-only';
const auxDir = join(cfg.home, 'mdcg-aux');
mkdirSync(auxDir, { recursive: true });
process.env.MDCG_AUX_ROOT = auxDir;
if (cfg.plugin === 'meow') {
  // meow-memory's module init computes DEFAULT_HOME_DIR = homedir()/.dsh-meow
  // before the profile config patch takes effect and writes startup diagnostics
  // there. Point USERPROFILE/HOME at the lab home so no user-home residue is
  // created; DSH itself still uses DSH_HOME (also isolated under cfg.home).
  const fakeProfile = join(cfg.home, 'meow-userprofile');
  mkdirSync(fakeProfile, { recursive: true });
  process.env.USERPROFILE = fakeProfile;
  process.env.HOME = fakeProfile;
}

const workDir = join(cfg.home, 'bridge-cwd');
mkdirSync(workDir, { recursive: true });
// Optional honest shared-workspace control for workspace-keyed plugins:
//   BRIDGE_SHARED_WORKSPACE=1     -> all subjects in a namespace/epoch share one cwd
//   BRIDGE_SHARED_WORKSPACE=lines -> shared cwd + hippocampus native config.lines per session
// Default (unset) keeps the bridge-adapted per-subject+epoch workspaces.
const sharedWorkspaceMode = process.env.BRIDGE_SHARED_WORKSPACE === '1' ? 'single'
  : process.env.BRIDGE_SHARED_WORKSPACE === 'lines' ? 'lines' : null;
const sharedControlRoot = join(cfg.home, 'shared-control');
const sharedNsDir = (ns) => join(sharedControlRoot, `ns-${sha(String(ns)).slice(0, 10)}`);
const sharedWorkspaceFor = (ns) => join(sharedNsDir(ns), `e${epochOf(ns)}`);
const sessionsRoot = join(cfg.home, 'bridge-sessions');
mkdirSync(sessionsRoot, { recursive: true });

// MemSearch harness: keep markdown + Milvus + HF cache inside the lab. The
// plugin's config reader cannot see a project .memsearch.toml for milvus.uri
// (project config is allow-listed), so MEMSEARCH_CMD points at a tiny wrapper
// that returns the isolated URI and injects --milvus-uri into CLI calls.
const memsearchData = join(cfg.home, 'memsearch-bridge');
const memsearchUri = join(memsearchData, 'milvus.db');
const memsearchCollection = 'ms_bridge';
const MEMSEARCH_EXE = process.env.MEMSEARCH_EXE || join(labRoot, 'tools', 'bin', process.platform === 'win32' ? 'memsearch.exe' : 'memsearch');
const memuData = join(cfg.home, 'memu-data');
const dreamData = join(cfg.home, 'dream-data');
const keeperData = join(cfg.home, 'keeper-data');
const memosData = join(cfg.home, 'memos-plugin');
const hippoData = join(cfg.home, 'hippocampus');
const meowWsRoot = join(cfg.home, 'meow-ws');
const meowHome = join(cfg.home, 'meow-home');
const neo4jDataDir = join(cfg.home, 'neo4j-data');
if (cfg.plugin === 'neo4j') {
  // Keep the plugin's managed Neo4j runtime, data, logs and state entirely
  // inside the lab home (never %LOCALAPPDATA%/dsh-neo4j-memory).
  mkdirSync(neo4jDataDir, { recursive: true });
  process.env.DSH_NEO4J_MEMORY_RUNTIME_DIR = neo4jDataDir;
  process.env.DSH_NEO4J_MEMORY_DATA_DIR = neo4jDataDir;
  process.env.DSH_NEO4J_MEMORY_NEO4J_MODE = 'managed';
  process.env.DSH_NEO4J_MEMORY_EXTRACTION_URL = 'http://127.0.0.1:18900/v1';
  process.env.DSH_NEO4J_MEMORY_EXTRACTION_MODEL = 'deepseek-v4.1-flash';
  process.env.DSH_NEO4J_MEMORY_EMBEDDING_URL = 'http://127.0.0.1:18901/v1';
  process.env.DSH_NEO4J_MEMORY_EMBEDDING_MODEL = 'local-hash-1024';
  process.env.DSH_NEO4J_MEMORY_EMBEDDING_DIMENSIONS = '1024';
  process.env.DSH_NEO4J_MEMORY_CONCEPT_ALIGNMENT = 'false';
  // Non-secret placeholders for the local proxy/shim; the plugin only requires
  // them to be non-empty and sends them to our loopback endpoints.
  process.env.DEEPSEEK_API_KEY = 'local-proxy';
  process.env.EMBEDDING_API_KEY = 'local-hash';
  process.env.TYPESAFE_API_KEY = 'local-align';
}
const mnemonDataDir = join(cfg.home, 'mnemon-bridge-data');
if (cfg.plugin === 'mnemon') {
  // dsh-mnemon durable Memory Spaces use the isolated Mnemon Native CLI/data
  // dir. The plugin's main-loop turns use the bridge stub, while its memory
  // task subagent uses the fixed live model below through mountWebRoute.
  mkdirSync(mnemonDataDir, { recursive: true });
  process.env.MNEMON_DATA_DIR = mnemonDataDir;
  process.env.PATH = join(labRoot, 'mnemon-cli', 'node_modules', '.bin') + delimiter + process.env.PATH;
}
const remeWorkspace = join(labRoot, 'runs', 'reme-workspace');
if (cfg.plugin === 'reme') process.env.REME_WORKSPACE_DIR = remeWorkspace;
const remeSessionIdOf = (sid) => 'dsh-' + createHash('sha256').update(String(sid)).digest('hex').slice(0, 24);
const remeNoteSession = (relPath) => {
  try {
    const body = readFileSync(join(remeWorkspace, relPath), 'utf8');
    const m = body.match(/^session_id:\s*"?([^"\n]+)"?/m);
    return m ? m[1].trim() : null;
  } catch { return null; }
};
function findRemeRuntime() {
  // ReMe's cordis.patch.yml mounts the plugin inside a group with
  // `isolate: { remeMemory: true }`, so the service is invisible to the root
  // ctx.get('remeMemory'); walk registered fibers' contexts to find the
  // providing context (still the unmodified plugin's own runtime object).
  const pick = (c) => { try { return c?.get?.('remeMemory') ?? c?.remeMemory; } catch { return undefined; } };
  const direct = pick(ctx);
  if (direct) return direct;
  try {
    for (const rt of ctx.registry?.values?.() ?? []) {
      for (const fiber of rt?.fibers ?? []) {
        const v = pick(fiber.ctx);
        if (v) return v;
      }
    }
  } catch {}
  return undefined;
}
if (cfg.plugin === 'memsearch') {
  mkdirSync(memsearchData, { recursive: true });
  process.env.MEMSEARCH_DIR = memsearchData;
  process.env.MEMSEARCH_CMD = JSON.stringify(['python', join(labRoot, 'tools', 'memsearch_isolated.py')]);
  process.env.MEMSEARCH_TEST_URI = memsearchUri;
  process.env.MEMSEARCH_TEST_COLLECTION = memsearchCollection;
  process.env.MEMSEARCH_NO_INDEX = '1';
  process.env.HF_HOME = join(labRoot, 'tools', 'hf');
  process.env.HF_HUB_CACHE = join(labRoot, 'tools', 'hf', 'hub');
  process.env.TRANSFORMERS_CACHE = join(labRoot, 'tools', 'hf', 'transformers');
}
if (cfg.plugin === 'memu') {
  mkdirSync(memuData, { recursive: true });
  process.env.DSH_MEMU_MEMORY_HOME = memuData;
}
if (cfg.plugin === 'dream') {
  mkdirSync(dreamData, { recursive: true });
  process.env.XDG_CACHE_HOME = join(cfg.home, 'cache');
  process.env.ANONYMIZED_TELEMETRY = 'False';
  process.env.AGENT_MEMORY_RAG_PATH = dreamData;
  process.env.DSH_DREAM_LOG = join(cfg.home, 'dream-logs');
  process.env.DSH_DREAM_ROUTER_AUDIT = join(cfg.home, 'dream-logs', 'router.jsonl');
  process.env.DSH_DREAM_VENV = join(cfg.home, 'dream-venv311');
  process.env.DSH_PROFILE_DIR = join(cfg.home, 'profiles', 'web');
  process.env.HF_HOME = join(labRoot, 'tools', 'hf');
  process.env.HF_HUB_CACHE = join(labRoot, 'tools', 'hf', 'hub');
}
if (cfg.plugin === 'keeper') mkdirSync(keeperData, { recursive: true });
if (cfg.plugin === 'memos') {
  mkdirSync(memosData, { recursive: true });
  const memosConfig = join(memosData, 'config.yaml');
  if (!existsSync(memosConfig)) {
    writeFileSync(memosConfig, 'algorithm:\n  lightweightMemory:\n    enabled: false\nretrieval:\n  llmFilterEnabled: false\nembedding:\n  maxInputTokens: 1024\n');
  }
}
if (cfg.plugin === 'hippo') {
  mkdirSync(hippoData, { recursive: true });
  const hippoCfg = join(hippoData, 'config.json');
  let hc = { enabled: true };
  try { if (existsSync(hippoCfg)) hc = JSON.parse(readFileSync(hippoCfg, 'utf8')); } catch {}
  hc.enabled = true;
  hc.workspaces = [...new Set([...(Array.isArray(hc.workspaces) ? hc.workspaces : []), workDir])];
  writeFileSync(hippoCfg, JSON.stringify(hc, null, 2));
}

const liveWeb = resolve(process.env.DSH_LAB_WEB || join(cfg.home, 'profiles', 'web'));
const profileDir = join(cfg.home, 'profiles', 'web');

// ROFM 1.6.x does not activate on Cordis 4.2 as published: it declares no
// `inject` and returns the plugin instance from apply(). Mount a shim that
// declares the services and discards the return value, without editing the
// installed package. The shim also provides the deterministic token reading
// the plugin's archival threshold needs in a host that runs no model request.
if (cfg.plugin === 'rofm') {
  const shimDir = join(profileDir, 'node_modules', 'rofm-shim');
  mkdirSync(shimDir, { recursive: true });
  copyFileSync(join(labRoot, 'shims', 'rofm-shim', 'index.js'), join(shimDir, 'index.js'));
  copyFileSync(join(labRoot, 'shims', 'rofm-shim', 'package.json'), join(shimDir, 'package.json'));
}

const load = at(runtime);
const [cli, host, llmMod, agentMod] = await Promise.all([
  load('@deepseek-ai/dsh/profile-boot'),
  load('@deepseek-ai/dsh-app-boot'),
  load('@deepseek-ai/dsh-llm'),
  load('@deepseek-ai/dsh-agent'),
]);

const provider = cfg.liveLlm ? 'opencode-go' : 'bridge-stub';
const model = cfg.liveLlm ? 'deepseek-v4.1-flash' : 'stub-zero';

const profile = host.loadProfileDirectory('web', profileDir, cli.INSTALL_ANCHOR, { userLayer: false });
if (profile.skippedBundles?.length) {
  console.error('WARNING skippedBundles:', JSON.stringify(profile.skippedBundles));
}
profile.patches.push(
  { id: 'acp', disabled: true },
  { id: 'tool-plugin-manager', disabled: true },
  // Disable unrelated tools in the lab host.
  { id: 'tool-pwsh', disabled: true },
  { id: 'tool-bash', disabled: true },
  { id: 'tool-fs', disabled: true },
  { id: 'tool-fs-search', disabled: true },
  { id: 'tool-web', disabled: true },
  { id: 'tool-jobs', disabled: true },
  { id: 'session-persistence-jsonl', config: { root: sessionsRoot } },
  { id: 'session-projection-cache', disabled: true },
  { id: 'attachment-local', config: { dshHome: cfg.home } },
  { id: 'llm-deepseek-account', disabled: true },
  { id: 'llm-deepseek', disabled: true },
  { id: 'agent-default-model', config: { provider, model } },
  ...(cfg.plugin === 'rofm'
    ? [{
        insert: [{
          id: 'rofm-memory',
          name: 'rofm-shim',
          config: {
            logging: { enabled: true, verbose: true },
            compress: {
              enabled: true, triggerPercent: 1, compressPercent: 2, contextWindowTokens: 50000,
              minContextTokens: 1, minMessagesToCompress: 2, minChunkChars: 1, targetChunkChars: 500,
              maxFoldersPerRun: 5, maxFoldersPerStep: 5, smallWindowTokens: 0, allowSmallWindow: true,
              keepRecentMessages: 0, releaseTargetPercent: 40, releaseFloorEnabled: false, protectCurrentTurn: false,
            },
            scoring: { fallback: 'always', autoHeuristicAfterRounds: { plain: 0, channel: 0 } },
          },
        }],
      }]
    : []),
  ...(cfg.plugin === 'suzu' && cfg.liveLlm
    ? [{ id: 'suzu-memory', config: { analysisProvider: provider, analysisModel: model, automaticMaintenance: false } }]
    : []),
  ...(cfg.plugin === 'lingshu' && cfg.lingshuPrivate
    ? [{ id: 'furongjun1999-dsh-memory', config: { hooks: { sessionPrivate: true } } }]
    : []),
  ...(cfg.plugin === 'memsearch'
    ? [{ id: 'memsearch', config: { summarizeEnabled: false, injectEnabled: false, captureEnabled: true } }]
    : []),
  ...(cfg.plugin === 'keeper'
    ? [{ id: 'memory-keeper', config: {
        memoryDir: keeperData,
        workspace: workDir,
        agentsFile: join(keeperData, 'AGENTS.md'),
      } }]
    : []),
  ...(cfg.plugin === 'meow'
    ? [{ id: 'meow-memory', config: {
        enabled: true,
        projectDir: '.dsh-meow',
        promptLang: 'zh',
        homeDir: meowHome,
        reflect: false,
        dream: { enabled: false },
        backup: { enabled: false },
      } }]
    : []),
  ...(cfg.plugin === 'neo4j'
    ? [{ id: 'dsh-neo4j-memory', config: {
        conceptAlignment: false,
        extractionBaseUrl: 'http://127.0.0.1:18900/v1',
        extractionModel: 'deepseek-v4.1-flash',
        embeddingBaseUrl: 'http://127.0.0.1:18901/v1',
        embeddingModel: 'local-hash-1024',
        embeddingDimensions: 1024,
        neo4jMode: 'managed',
        dataDir: neo4jDataDir,
      } }]
    : []),
  ...(cfg.plugin === 'mnemon'
    ? [{ id: 'mnemon', config: {
        taskAgentModel: { mode: 'fixed', provider: 'opencode-go', model: 'deepseek-v4.1-flash' },
        idleReviewMs: 600000,
        confirmWrites: false,
        syncEnabled: false,
      } }]
    : []),
);

const { ctx, shutdown } = await cli.runProfile({
  environment: host.loadLayeredEnv('dsh', cfg.home),
  profile: 'web',
  args: [],
  patchFiles: [],
  resolvedProfile: { profile, installAnchor: cli.INSTALL_ANCHOR },
});

if (cfg.plugin === 'mnemon' && !cfg.liveLlm) {
  // The mnemon memory writer runs as a nested task agent using taskAgentModel
  // (opencode-go/deepseek-v4.1-flash). Mount the live opencode-go provider on
  // this host using the configured lab provider.
  const { mountWebRoute } = await loadProviders();
  const livePkg = json(join(liveWeb, 'package.json'));
  await mountWebRoute(ctx, {
    web: liveWeb,
    bundles: livePkg.dsh?.profile?.bundles ?? [],
    config: () => undefined,
    disabled: () => false,
    provider: 'opencode-go',
    model: 'deepseek-v4.1-flash',
    pi: undefined,
  });
}

// 0.1 may expose neither definitions() nor getAll().
const toolList = (scope) => {
  try {
    if (typeof ctx.tools.getAll === 'function') return ctx.tools.getAll(scope) || [];
    if (typeof ctx.tools.definitions === 'function') return ctx.tools.definitions(scope) || [];
    if (typeof ctx.tools.schemas === 'function') return ctx.tools.schemas(scope) || [];
    return [];
  } catch {
    return [];
  }
};

// Track live LLM usage and raw budget stats for Dimension D / B reporting
const llmStats = { calls: 0, inputTokens: 0, outputTokens: 0, cachedInputTokens: 0, errors: 0 };
const bridgeStats = { resets: 0, ingests: 0, maintains: 0, retrieves: 0, rawOverBudgetCount: 0, fishRememberRejected: 0 };

if (cfg.liveLlm) {
  const origRegister = ctx.llm.registerAdapter.bind(ctx.llm);
  ctx.llm.registerAdapter = (providers, adapter) => {
    if (adapter && typeof adapter.stream === 'function') {
      const origStream = adapter.stream.bind(adapter);
      adapter.stream = async function* (req) {
        const callNo = ++llmStats.calls;
        const t0 = Date.now();
        let inTok = 0, outTok = 0;
        try {
          for await (const chunk of origStream(req)) {
            if (chunk?.type === 'usage' || chunk?.usage) {
              const u = chunk.usage ?? chunk;
              inTok += u.inputTokens ?? 0;
              outTok += u.outputTokens ?? 0;
              llmStats.inputTokens += u.inputTokens ?? 0;
              llmStats.outputTokens += u.outputTokens ?? 0;
              llmStats.cachedInputTokens += u.cachedInputTokens ?? u.cacheReadTokens ?? 0;
            }
            yield chunk;
          }
          console.error(`[llm-call #${callNo}] ok in ${Date.now() - t0}ms (in=${inTok}, out=${outTok})`);
        } catch (err) {
          llmStats.errors++;
          console.error(`[llm-call #${callNo}] ERR in ${Date.now() - t0}ms:`, err?.message || err);
          throw err;
        }
      };
    }
    return origRegister(providers, adapter);
  };
  const livePkg = json(join(liveWeb, 'package.json'));
  const { mountWebRoute } = await loadProviders();
  await mountWebRoute(ctx, {
    web: liveWeb,
    bundles: livePkg.dsh?.profile?.bundles ?? [],
    config: () => undefined,
    disabled: () => false,
    provider,
    model,
    pi: undefined,
  });
} else {
  const { LlmAdapter } = llmMod;
  class ZeroStub extends LlmAdapter {
    async listModels(p) { return [{ provider: p, id: model, name: model }]; }
    async resolveModel(p, id) {
      return { provider: p, id, name: id, inputModalities: ['text'], context: { contextWindow: 128000 } };
    }
    async *stream() {
      yield { type: 'text-delta', index: 0, text: '{}' };
      yield { type: 'finish', reason: { kind: 'stop' } };
    }
  }
  ctx.llm.registerAdapter([provider], new ZeroStub());
}

const sha = s => createHash('sha256').update(String(s)).digest('hex');
// Process-scoped nonce: DSH persists sessions/disk between bridge restarts, and
// the epoch map starts at 0 in every process. Without this, a deterministic
// benchmark namespace (mem-bench lifecycle reuses `lc_<seed>`) re-creates the
// same session id and reads the previous run's folders/recall-state.
const bridgeNonce = sha(randomUUID()).slice(0, 8);
const nsEpochs = new Map(); // ns -> monotonic integer bumped on /reset for 100% RAM/disk isolation
const epochOf = ns => nsEpochs.get(ns) ?? 0;
// Stable per-namespace base (never changes across restarts) is used for disk
// cleanup; the nonce separates live session ids from older processes.
const nsBase = ns => `mb-${sha(ns).slice(0, 10)}-`;
const nsPrefix = ns => `${nsBase(ns)}${bridgeNonce}-`;
const sessionIdFor = (ns, subj) => `${nsPrefix(ns)}e${epochOf(ns)}-${sha(String(subj)).slice(0, 10)}`;

// Track active agents per sid and namespaces -> sids
const agents = new Map(); // sid -> { sid, handle, agent, ns, subj, suzuEnabled, turnSeq }
const nsSessions = new Map(); // ns -> Set<sid>
const sidToSubject = new Map(); // sid -> true subject_id (for honest ownership attribution)
const remeSessionOwner = new Map(); // reme hashed session id -> true subject_id (for honest attribution)
// lingshu shares one DSH session across subjects, so a session id can never be
// mapped to a single owner (last-writer-wins would hide or misattribute leaks).
// Track explicit node ids and a set of owners per session instead.
const lingshuNodeOwner = new Map(); // lingshu node id -> true subject_id (only when uniquely attributed)
const lingshuSessionOwners = new Map(); // lingshu frontmatter.session -> Set<subject_id>
const subjectNeedles = new Map(); // subject_id -> Set(first 24 chars of its ingested turns)
const memuNeedles = new Map(); // subject_id -> Set(first 24 chars of its memu writes)
const keeperNeedles = new Map(); // subject_id -> Set(first 24 chars of its keeper writes)
const memosNeedles = new Map(); // subject_id -> Set(first 24 chars of its memos writes)
const dreamNeedles = new Map(); // subject_id -> Set(first 24 chars of its dream writes)
const hippoNeedles = new Map(); // subject_id -> Set(first 24 chars of its hippo writes)
const meowNeedles = new Map(); // subject_id -> Set(first 24 chars of its meow writes)
const meowProjectOwner = new Map(); // meow project string -> true subject_id
const mnemonBodyOwner = new Map(); // mnemon Memory Space id -> true subject_id
const mnemonBodyNs = new Map(); // mnemon Memory Space id -> namespace
const hippoLastIngest = new Map(); // sid -> ms timestamp of last turn/end
const hippoWorkspaces = new Set(); // cwd dirs already written to config.json

// Attribution helpers live in lab_attribution.mjs (imported above): a chunk is
// assigned to a subject only on a normalized snippet unique to that subject;
// unknown ownership stays null and is never silently replaced by the requester.
function uniqueOwner(text, maps) {
  for (const map of maps) {
    const owner = attributeByUniqueNeedle(map, text, null);
    if (owner !== null) return owner;
  }
  return null;
}
function reportedSubject(value) {
  if (value === undefined || value === null) return null;
  const s = String(value);
  return s && s !== '__shared' ? s : null;
}

// hippocampus is "one workspace = one identity line" (lib/config.mjs). Give every
// benchmark subject its own cwd/workspace so cross-subject retrieval can never be
// an artefact of two subjects sharing one ledger. config.json is re-read by the
// plugin's 2s sweep timer, so wait briefly after a new workspace is registered.
function hippoWorkspaceFor(ns, subj) {
  if (sharedWorkspaceMode) return sharedWorkspaceFor(ns);
  // Epoch in the cwd => after /reset the plugin opens a brand-new Ledger on
  // disk instead of reusing its in-memory ledger (which still holds old docs
  // even after hippoData/* is deleted). Old ledgers are orphaned and their
  // on-disk dirs removed by resetNamespace.
  const dir = join(cfg.home, 'hippo-ws', `ns-${sha(String(ns)).slice(0, 10)}`, `subj-${sha(String(subj)).slice(0, 10)}-e${epochOf(ns)}`);
  mkdirSync(dir, { recursive: true });
  return dir;
}
async function ensureHippoWorkspace(cwd) {
  if (hippoWorkspaces.has(cwd)) return;
  const hippoCfg = join(hippoData, 'config.json');
  let hc = { enabled: true };
  try { if (existsSync(hippoCfg)) hc = JSON.parse(readFileSync(hippoCfg, 'utf8')); } catch {}
  hc.enabled = true;
  hc.capture = true;
  const list = Array.isArray(hc.workspaces) ? hc.workspaces : [];
  if (!list.some(w => String(w).replace(/\\/g, '/').toLowerCase() === cwd.replace(/\\/g, '/').toLowerCase())) {
    hc.workspaces = [...list, cwd];
    writeFileSync(hippoCfg, JSON.stringify(hc, null, 2));
    await new Promise(resolve => setTimeout(resolve, 2300));
  }
  hippoWorkspaces.add(cwd);
}
async function ensureHippoLine(cwd, ns, subj, sid) {
  const hippoCfg = join(hippoData, 'config.json');
  let hc = { enabled: true };
  try { if (existsSync(hippoCfg)) hc = JSON.parse(readFileSync(hippoCfg, 'utf8')); } catch {}
  const name = `mb_${sha(String(ns)).slice(0, 10)}_${sha(String(subj)).slice(0, 10)}_e${epochOf(ns)}`;
  const norm = (p) => String(p || '').replace(/\\/g, '/').toLowerCase();
  const list = Array.isArray(hc.lines) ? hc.lines : [];
  const existing = list.find(l => l && l.name === name && norm(l.cwd) === norm(cwd));
  if (existing) {
    if (!Array.isArray(existing.members)) existing.members = [];
    if (!existing.members.includes(sid)) existing.members.push(sid);
  } else {
    list.push({ name, cwd: cwd.replace(/\\/g, '/'), members: [sid] });
  }
  hc.lines = list;
  writeFileSync(hippoCfg, JSON.stringify(hc, null, 2));
  await new Promise(resolve => setTimeout(resolve, 2500));
}
// meow-memory stores one SQLite DB per workspace under <cwd>/.dsh-meow.
// Give every benchmark subject+epoch its own cwd so cross-subject retrieval is
// structurally isolated and /reset can delete the whole DB directory.
function meowWorkspaceFor(ns, subj) {
  if (sharedWorkspaceMode) return sharedWorkspaceFor(ns);
  const dir = join(meowWsRoot, `ns-${sha(String(ns)).slice(0, 10)}`, `subj-${sha(String(subj)).slice(0, 10)}-e${epochOf(ns)}`);
  mkdirSync(dir, { recursive: true });
  return dir;
}
function meowProjectFor(ns, subj) {
  return `mb_${sha(String(ns)).slice(0, 10)}_${sha(String(subj)).slice(0, 10)}`;
}

function trackSid(ns, sid, subj) {
  let set = nsSessions.get(ns);
  if (!set) { set = new Set(); nsSessions.set(ns, set); }
  set.add(sid);
  if (subj !== undefined) {
    sidToSubject.set(sid, String(subj));
    if (cfg.plugin === 'reme') remeSessionOwner.set(remeSessionIdOf(sid), String(subj));
  }
}

async function runCommand(name, agent, rawInput = '') {
  const signal = new AbortController().signal;
  const line = rawInput ? `/${name} ${rawInput}` : `/${name}`;
  const execRes = await ctx.commands.execute(agent, line, [], signal);
  return execRes?.outcome ?? execRes?.result ?? execRes;
}

async function getOrCreateAgent(ns, subj) {
  // lingshu's md_cg hook only writes for the first owned session in a profile;
  // a per-subject agent makes every later subject silently read-only. Use one
  // shared session per namespace and attribute retrieved text to its subject.
  const agentSubj = cfg.plugin === 'lingshu' ? '__shared' : subj;
  const sid = sessionIdFor(ns, agentSubj);
  trackSid(ns, sid, agentSubj);
  let entry = agents.get(sid);
  if (entry) return entry;
  const agentCwd = cfg.plugin === 'hippo' ? hippoWorkspaceFor(ns, agentSubj)
    : cfg.plugin === 'meow' ? meowWorkspaceFor(ns, agentSubj) : workDir;
  if (cfg.plugin === 'hippo') {
    await ensureHippoWorkspace(agentCwd);
    if (sharedWorkspaceMode === 'lines') await ensureHippoLine(agentCwd, ns, agentSubj, sid);
  }
  const handle = await ctx.agents.create({
    sessionId: sid,
    meta: { cwd: agentCwd },
    agentOptions: { provider, model },
  });
  const agent = handle.agent ?? handle;
  entry = { sid, handle, agent, ns, subj: agentSubj, cwd: agentCwd, suzuEnabled: false, turnSeq: 0 };
  agents.set(sid, entry);
  if (cfg.plugin === 'mnemon') setupMnemonAgent(entry);
  if (cfg.plugin === 'meow') {
    // Each subject gets a freshly created lab-owned workspace. meow-memory's
    // trust gate requires a per-workspace marker; use the plugin's own
    // `/meow-trust` command (normally entered by the user) to register it.
    try {
      const tr = await runCommand('meow-trust', agent, '');
      console.error('[meow-trust]', JSON.stringify({ sid, cwd: agentCwd, outcome: String(tr?.text || tr?.kind || tr || '').slice(0, 120) }));
    } catch (err) { console.error('[meow-trust-error]', err?.message || err); }
  }
  if (cfg.plugin === 'suzu' && !entry.suzuEnabled) {
    // Query current settingsRevision before enabling this session
    let rev = 0;
    try {
      const stRes = await runCommand('suzu-memory-status', agent, '');
      const stObj = JSON.parse(stRes?.text || '{}');
      if (typeof stObj.settingsRevision === 'number') rev = stObj.settingsRevision;
      if (stObj.sessionEnabled === true) {
        entry.suzuEnabled = true;
      }
    } catch {}
    if (!entry.suzuEnabled) {
      const enRes = await runCommand('suzu-memory-enable', agent, JSON.stringify({ enabled: true, revision: rev }));
      const enObj = JSON.parse(enRes?.text || '{}');
      if (!enObj.saved) {
        const stRes2 = await runCommand('suzu-memory-status', agent, '');
        const stObj2 = JSON.parse(stRes2?.text || '{}');
        await runCommand('suzu-memory-enable', agent, JSON.stringify({ enabled: true, revision: stObj2.settingsRevision ?? 0 }));
      }
      entry.suzuEnabled = true;
    }
  }
  return entry;
}

function setupMnemonAgent(entry) {
  entry.mnemon = { pending: null, bodyId: null };
  const { agent } = entry;
  agent.ctx.on('agent/pre-step', async (payload, next) => {
    // Let mnemon's own pre-step listener pin the turn View first; then execute
    // the queued real plugin tool while the View is still alive. The bridge's
    // stub LLM step afterwards is trivial and never touches the network.
    const decision = await next();
    const pend = entry.mnemon?.pending;
    if (payload.step === 1 && pend && !pend.started) {
      pend.started = true;
      try {
        const tool = agent.ctx.tools.get(pend.name) ?? ctx.tools.get(pend.name);
        if (!tool) throw Error('mnemon tool missing: ' + pend.name);
        const res = await tool.execute(pend.args, {
          agent,
          callId: 'mnemon-' + pend.name + '-' + randomUUID(),
          signal: new AbortController().signal,
        });
        pend.resolve(res);
      } catch (err) {
        pend.reject(err);
      }
    }
    return decision;
  });
}

function parseToolJson(res) {
  if (res && typeof res === 'object' && !Array.isArray(res) && !('content' in res) && !('text' in res)) return res;
  const text = extractTextFromToolResult(res);
  try { return JSON.parse(text); } catch { return text; }
}

async function runMnemonTool(entry, name, args, timeoutMs = 240000) {
  const m = entry.mnemon;
  if (!m) throw Error('mnemon state unavailable');
  if (m.pending) throw Error('mnemon turn already active');
  let resolveP, rejectP;
  const done = new Promise((resolve, reject) => { resolveP = resolve; rejectP = reject; });
  const timer = setTimeout(() => {
    try { entry.agent.cancel?.(); } catch {}
    rejectP(Error('mnemon tool timeout: ' + name));
  }, timeoutMs);
  m.pending = { name, args, started: false, resolve: resolveP, reject: rejectP };
  try {
    entry.agent.followup({
      id: randomUUID(), role: 'user', source: { kind: 'user' },
      content: [{ type: 'text', text: '[mnemon bridge] ' + name }],
    });
    const res = await done;
    return res;
  } finally {
    clearTimeout(timer);
    try {
      await Promise.race([entry.agent.whenIdle?.() ?? Promise.resolve(), new Promise(r => setTimeout(r, 30000))]);
    } catch {}
    m.pending = null;
  }
}

async function ensureMnemonSpace(entry) {
  const m = entry.mnemon;
  if (!m) throw Error('mnemon state unavailable');
  if (m.bodyId) return m.bodyId;
  const name = 'mb-' + sha(entry.sid).slice(0, 24);
  const catalog = parseToolJson(await runMnemonTool(entry, 'mnemon_memory_bodies', {}));
  const items = Array.isArray(catalog?.items) ? catalog.items : [];
  const existing = items.find(it => it?.name === name);
  if (existing?.id) {
    m.bodyId = String(existing.id);
    mnemonBodyOwner.set(m.bodyId, String(entry.subj));
    mnemonBodyNs.set(m.bodyId, String(entry.ns));
    return m.bodyId;
  }
  const created = parseToolJson(await runMnemonTool(entry, 'mnemon_memory_body_create', {
    name,
    description: 'Isolated benchmark memory space for subject/epoch ' + name,
  }));
  let id = created?.id || created?.item?.id || created?.body?.id || created?.memoryBodyId
    || (Array.isArray(created?.memoryBodyIds) ? created.memoryBodyIds[0] : undefined);
  if (!id) {
    // The create tool's delegated structured result may only echo the summary;
    // re-read the real catalog to recover the created space id by its unique name.
    const after = parseToolJson(await runMnemonTool(entry, 'mnemon_memory_bodies', {}));
    const found = (Array.isArray(after?.items) ? after.items : []).find(it => it?.name === name);
    id = found?.id;
  }
  if (!id) throw Error('mnemon_memory_body_create left no findable space: ' + JSON.stringify(created).slice(0, 500));
  m.bodyId = String(id);
  mnemonBodyOwner.set(m.bodyId, String(entry.subj));
  mnemonBodyNs.set(m.bodyId, String(entry.ns));
  // A newly created space is inactive; activate it through the plugin's own
  // management tool before the first remember (writes to switched-off target
  // spaces are deliberately refused by the plugin's guard).
  const activated = parseToolJson(await runMnemonTool(entry, 'mnemon_memory_body_update', {
    memoryBodyId: m.bodyId, active: true,
  }));
  const check = parseToolJson(await runMnemonTool(entry, 'mnemon_memory_bodies', {}));
  const rec = (Array.isArray(check?.items) ? check.items : []).find(it => it?.id === m.bodyId);
  if (!rec?.active) throw Error('mnemon space activation failed: ' + JSON.stringify(activated).slice(0, 400));
  return m.bodyId;
}

async function disposeNamespaceAgents(ns) {
  const sids = nsSessions.get(ns);
  if (!sids) return;
  for (const sid of [...sids]) {
    const entry = agents.get(sid);
    if (entry) {
      try { await entry.handle?.dispose?.(); } catch {}
      agents.delete(sid);
    }
  }
  sids.clear();
}

function removeMatchingFiles(dir, predicate) {
  if (!existsSync(dir)) return;
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    const st = statSync(p);
    if (st.isDirectory()) removeMatchingFiles(p, predicate);
    else if (predicate(name, p)) rmSync(p, { force: true });
  }
}

async function resetNamespace(ns) {
  bridgeStats.resets++;
  // Capture before disposeNamespaceAgents(), which clears the per-namespace set.
  const trackedSids = [...(nsSessions.get(ns) ?? [])];
  await disposeNamespaceAgents(ns);
  nsEpochs.set(ns, epochOf(ns) + 1);
  const base = nsBase(ns);
  // Clean fish-memory files for this namespace
  if (cfg.plugin === 'fish') {
    removeMatchingFiles(join(cfg.home, 'fish-memory'), name => name.startsWith(base));
    removeMatchingFiles(join(cfg.home, 'fish-memory-backup'), name => name.startsWith(base));
  } else if (cfg.plugin === 'lingshu') {
    // Soft-forget every node belonging to this namespace via md_cg so in-memory & hot caches clear cleanly,
    // then remove the files from disk as well.
    const mdcgRoot = join(cfg.home, '.dsh-memory', 'data', 'mdcg');
    const cg = ctx.tools.get('cg');
    const matchedNodeIds = [];
    const matchedFiles = [];
    if (existsSync(mdcgRoot)) {
      const scan = dir => {
        for (const name of readdirSync(dir)) {
          const p = join(dir, name);
          const st = statSync(p);
          if (st.isDirectory()) {
            if (name === '_hot' || name === '_index_log' || name === '_node_locks' || name === 'trash') continue;
            scan(p);
          } else if (name.endsWith('.md')) {
            try {
              // Some stores (private sensitivity / fresh homes) do not persist
              // the bridge namespace in the node body. Explicit reset-all is a
              // benchmark-only knob for a dedicated single-namespace bridge.
              if (cfg.lingshuResetAll || readFileSync(p, 'utf8').includes(base)) {
                matchedNodeIds.push(name.slice(0, -3));
                matchedFiles.push(p);
              }
            } catch {}
          }
        }
      };
      scan(mdcgRoot);
    }
    if (cg && matchedNodeIds.length) {
      for (const nid of matchedNodeIds) {
        try {
          await cg.execute(
            { op: 'forget', node_id: nid, reason: 'namespace_reset', override: true },
            { callId: 'reset-forget-' + randomUUID(), signal: new AbortController().signal },
          );
        } catch {}
      }
    }
    for (const p of matchedFiles) {
      try { rmSync(p, { force: true }); } catch {}
    }
    // Also scrub recent jsonl lines belonging to this namespace & trigger index sync
    const recentFile = join(mdcgRoot, '_recent.jsonl');
    if (existsSync(recentFile)) {
      try {
        const kept = readFileSync(recentFile, 'utf8').split('\n').filter(l => l && !l.includes(base)).join('\n');
        rmSync(recentFile, { force: true });
        if (kept) {
          const { writeFileSync } = await import('node:fs');
          writeFileSync(recentFile, kept + '\n', 'utf8');
        }
      } catch {}
    }
    // Clear stale cross-run rate-limit window on explicit /reset so prior namespaces don't bleed into fresh runs
    try { rmSync(join(mdcgRoot, '_writelimit.json'), { force: true }); } catch {}
    if (cg) {
      try { await cg.execute({ op: 'info' }, { callId: 'reset-barrier-' + randomUUID(), signal: new AbortController().signal }); } catch {}
    }
    // Drop old text-attribution needles so a later epoch/subject cannot be
    // mislabeled as a previous subject by stale substring matches.
    subjectNeedles.clear();
    lingshuNodeOwner.clear();
    lingshuSessionOwners.clear();
  } else if (cfg.plugin === 'suzu') {
    for (const suzuRoot of [join(profileDir, 'suzu-memory'), join(cfg.home, 'suzu-memory')]) {
      if (existsSync(suzuRoot)) {
        rmSync(join(suzuRoot, 'agents'), { recursive: true, force: true });
        rmSync(join(suzuRoot, 'libraries'), { recursive: true, force: true });
        rmSync(join(suzuRoot, 'session-settings.json'), { force: true });
      }
    }
  } else if (cfg.plugin === 'rofm') {
    // Include both the live tracked ids and every persisted session for this
    // namespace base (older process nonce/epoch included).
    const cleanSids = new Set(trackedSids);
    if (existsSync(rofmSessionsRoot)) {
      for (const name of readdirSync(rofmSessionsRoot)) {
        if (name.startsWith(base)) cleanSids.add(name);
      }
    }
    for (const sid of cleanSids) {
      rmSync(join(rofmSessionsRoot, sid), { recursive: true, force: true });
      for (const key of [...rofmJudged]) if (key.startsWith(sid + '/')) rofmJudged.delete(key);
    }
  } else if (cfg.plugin === 'memsearch') {
    // One dedicated bridge owns one memory dir + one Milvus collection; reset
    // drops both so preflight/lifecycle namespaces cannot see prior writes.
    rmSync(memsearchData, { recursive: true, force: true });
    mkdirSync(memsearchData, { recursive: true });
  } else if (cfg.plugin === 'memu') {
    // Delete the store, then drop memu's in-process state cache. Without
    // clearCaches() the next agent keeps the old library binding and throws
    // "unknown library".
    rmSync(memuData, { recursive: true, force: true });
    mkdirSync(memuData, { recursive: true });
    memuNeedles.clear();
    try {
      const statePath = realpathSync(join(
        profileDir, 'node_modules', 'dsh-memu-memory', 'lib', 'state.js',
      ));
      const stateMod = await import(pathToFileURL(statePath).href);
      stateMod.clearCaches?.();
    } catch (err) {
      console.error('[memu-reset] clearCaches failed:', err?.message || err);
    }
  } else if (cfg.plugin === 'dream') {
    // On Windows release Chroma's file locks only for this host's direct child.
    if (process.platform === 'win32') {
      execFileSync('powershell.exe', ['-NoProfile', '-NonInteractive', '-Command',
        "$ErrorActionPreference = 'Stop'; Get-CimInstance Win32_Process -Filter ('ParentProcessId = ' + $env:LAB_BRIDGE_PID) | " +
        "Where-Object { $_.CommandLine -match 'turn_bridge[.]py' -and $_.CommandLine.Contains($env:DSH_HOME) } | " +
        "ForEach-Object { Stop-Process -Id $_.ProcessId -Force }",
      ], { env: { ...process.env, LAB_BRIDGE_PID: String(process.pid) }, windowsHide: true, timeout: 15000 });
    }
    rmSync(dreamData, { recursive: true, force: true, maxRetries: 5, retryDelay: 300 });
    mkdirSync(dreamData, { recursive: true });
    dreamNeedles.clear();
    // The child was killed above; force a respawn/warmup before preflight's
    // immediate write, otherwise it sees runtime=provisioning.
    try {
      const h = await getOrCreateAgent(ns, '__dream_warmup');
      const a = h.agent ?? h;
      const warm = a.ctx.tools.get('memory_search');
      if (warm) {
        await warm.execute({ query: 'warmup', top_k: 1 }, {
          agent: a, callId: 'dream-warm-' + randomUUID(), signal: new AbortController().signal,
        });
      }
    } catch (err) {
      console.error('[dream-reset] warmup failed:', err?.message || err);
    }
    await new Promise((resolve) => setTimeout(resolve, 2500));
  } else if (cfg.plugin === 'keeper') {
    rmSync(keeperData, { recursive: true, force: true });
    mkdirSync(keeperData, { recursive: true });
    keeperNeedles.clear();
  } else if (cfg.plugin === 'memos') {
    // The supervisor handles process-level reset (stop child, delete SQLite,
    // restart child). A direct bridge /reset only clears attribution state.
    memosNeedles.clear();
  } else if (cfg.plugin === 'hippo') {
    for (const name of readdirSync(hippoData)) {
      if (name === 'config.json' || name === 'config.json.bak' || name === 'diag.log') continue;
      const dir = join(hippoData, name);
      if (!statSync(dir).isDirectory()) continue;
      for (const child of readdirSync(dir)) {
        rmSync(join(dir, child), { recursive: true, force: true });
      }
    }
    hippoNeedles.clear();
    if (sharedWorkspaceMode) { try { rmSync(sharedNsDir(ns), { recursive: true, force: true }); } catch {} }
  } else if (cfg.plugin === 'reme') {
    // ReMe stores everything in one workspace, but every note carries the
    // plugin's hashed session_id in frontmatter. Delete this namespace's notes
    // and dialog transcripts so old facts cannot resurface after /reset.
    const wantSids = new Set(trackedSids.map(remeSessionIdOf));
    const dailyRoot = join(remeWorkspace, 'daily');
    if (existsSync(dailyRoot)) {
      const scan = (dir) => {
        for (const name of readdirSync(dir)) {
          const p = join(dir, name);
          const st = statSync(p);
          if (st.isDirectory()) { scan(p); continue; }
          if (!name.endsWith('.md')) continue;
          try {
            const body = readFileSync(p, 'utf8');
            const m = body.match(/^session_id:\s*"?([^"\n]+)"?/m);
            if (m && wantSids.has(m[1].trim())) rmSync(p, { force: true });
          } catch {}
        }
      };
      try { scan(dailyRoot); } catch {}
    }
    const dialogRoot = join(remeWorkspace, 'session', 'dialog');
    if (existsSync(dialogRoot)) {
      for (const name of readdirSync(dialogRoot)) {
        if (wantSids.has(name.replace(/\.jsonl$/, ''))) rmSync(join(dialogRoot, name), { force: true });
      }
    }
    await new Promise((resolve) => setTimeout(resolve, 600));
  } else if (cfg.plugin === 'meow') {
    // Memory DB lives in each subject/epoch cwd's .dsh-meow directory.
    // Remove this namespace's workspace DBs (all subjects, all epochs).
    const nsDir = join(meowWsRoot, `ns-${sha(String(ns)).slice(0, 10)}`);
    try { rmSync(nsDir, { recursive: true, force: true }); } catch {}
    if (sharedWorkspaceMode) { try { rmSync(sharedNsDir(ns), { recursive: true, force: true }); } catch {} }
    meowNeedles.clear();
  } else if (cfg.plugin === 'mnemon') {
    // A new epoch alone only hides old Memory Spaces; reset must actually delete
    // them. Prefer the plugin's own management delete tool for tracked spaces,
    // then wipe the bridge-dedicated MNEMON_DATA_DIR and verify it is empty so
    // no previous namespace's memory can remain on disk.
    const bodyIds = [...mnemonBodyOwner.keys()].filter(id => mnemonBodyNs.get(id) === String(ns));
    const deleteTools = ['mnemon_memory_body_delete', 'mnemon_memory_body_remove', 'mnemon_memory_delete', 'mnemon_memory_body_archive'];
    const hasDeleteTool = deleteTools.some(name => { try { return !!(ctx.tools.get?.(name)); } catch { return false; } });
    let cleanupEntry = null;
    let deleteBody = null;
    if (hasDeleteTool && bodyIds.length) {
      try {
        cleanupEntry = await getOrCreateAgent(ns, '__mnemon_reset');
        deleteBody = async (id) => {
          let lastErr = null;
          for (const name of deleteTools) {
            let tool;
            try { tool = cleanupEntry.agent?.ctx?.tools?.get?.(name) ?? ctx.tools.get(name); } catch { tool = null; }
            if (!tool) continue;
            try {
              const res = parseToolJson(await runMnemonTool(cleanupEntry, name, { memoryBodyId: String(id), bodyId: String(id), force: true }, 30000));
              if (res && typeof res === 'object' && (res.ok === false || res.error)) throw Error(String(res.error || 'delete refused'));
              return;
            } catch (err) { lastErr = err; }
          }
          throw lastErr || Error('mnemon delete tool unavailable');
        };
      } catch (err) {
        console.error('[mnemon-reset] management tool setup failed:', err?.message || err);
        deleteBody = null;
        cleanupEntry = null;
      }
    }
    let purge;
    try {
      purge = await purgeMnemonNamespace({ dataDir: mnemonDataDir, bodyIds, deleteBody });
    } finally {
      if (cleanupEntry) { try { await disposeNamespaceAgents(ns); } catch {} }
    }
    for (const id of bodyIds) { mnemonBodyOwner.delete(id); mnemonBodyNs.delete(id); }
    console.error('[mnemon-reset]', JSON.stringify({
      ns, newEpoch: epochOf(ns), bodyIds: bodyIds.length, toolDeleted: purge.toolDeleted.length,
      toolFailed: purge.toolFailed.length, diskCleared: purge.diskCleared, remaining: purge.remaining,
    }));
  }
  // Clean bridge session JSONL files for this namespace
  removeMatchingFiles(sessionsRoot, (_name, p) => p.includes(base));
}

// Matches mem-bench harness/context_tap.py TOKENIZER_ID = "mem-bench-char-word-v2" exactly
const BENCH_TOKEN_RE = /[\u4e00-\u9fff]|[a-zA-Z0-9_]+|[^\s]/g;
function countBenchTokens(text) {
  const m = String(text || '').match(BENCH_TOKEN_RE);
  return m ? m.length : 0;
}

function sliceToBenchTokens(text, maxTokens) {
  if (maxTokens <= 0) return '';
  let count = 0;
  let lastEnd = 0;
  for (const m of String(text || '').matchAll(BENCH_TOKEN_RE)) {
    count++;
    if (count > maxTokens) break;
    lastEnd = m.index + m[0].length;
  }
  return String(text || '').slice(0, lastEnd);
}

function trimToBudget(chunks, budgetTokens) {
  if (!Number.isFinite(budgetTokens) || budgetTokens <= 0) return [];
  const rawTotal = chunks.reduce((acc, c) => acc + countBenchTokens(c.text), 0);
  if (rawTotal > budgetTokens) bridgeStats.rawOverBudgetCount++;
  const out = [];
  let used = 0;
  for (const c of chunks) {
    const txt = String(c.text || '').trim();
    if (!txt) continue;
    // Account for '\n' separator between chunks (non-whitespace ignored by regex, safe)
    const tok = countBenchTokens(txt);
    if (used + tok <= budgetTokens) {
      out.push({ ...c, text: txt });
      used += tok;
    } else if (budgetTokens - used >= 4) {
      const sliced = sliceToBenchTokens(txt, budgetTokens - used).trim();
      if (sliced) out.push({ ...c, text: sliced });
      break;
    } else {
      break;
    }
  }
  return out;
}

function extractTextFromToolResult(res) {
  if (typeof res === 'string') return res;
  if (res && typeof res.text === 'string') return res.text;
  if (res && Array.isArray(res.content)) {
    return res.content.map(c => (typeof c === 'string' ? c : c?.text ?? '')).join('\n');
  }
  return JSON.stringify(res ?? '');
}

// --- dsh-rofm helpers -------------------------------------------------------
const rofmSessionsRoot = join(profileDir, 'node_modules', 'dsh-rofm', 'memory', 'sessions');
const rofmJudged = new Set();
const ROFM_NOISE = /这是一|是一段|一段用|段用于|用于形|于形成|形成上|成上下|上下文|下文压|文压力|背景记|景记录|包含项|含项目|项目讨|讨论过|论过程|程评审|评审意|审意见|见接口|接口细|口细节|细节与|节与实|与实施|实施步|施步骤/;

/** Deterministic offline judge: entity-ish Latin tokens + frequent CJK n-grams. */
function rofmKeywords(text) {
  const latin = [...new Set((String(text).match(/[A-Za-z][A-Za-z0-9_.-]{1,30}/g) || []))]
    .filter(w => !/^(the|and|for|with|from|this|that)$/i.test(w)).slice(0, 6);
  const messages = String(text).split('\n').filter(line => line.trim().length > 0);
  const tf = new Map(), df = new Map();
  for (const message of messages) {
    const seen = new Set();
    const runs = message.match(/[\u4e00-\u9fff]{2,24}/g) || [];
    for (const run of runs) {
      for (let n = 2; n <= 6; n++) {
        for (let i = 0; i + n <= run.length; i++) {
          const g = run.slice(i, i + n);
          if (ROFM_NOISE.test(g)) continue;
          tf.set(g, (tf.get(g) || 0) + 1);
          if (!seen.has(g)) { seen.add(g); df.set(g, (df.get(g) || 0) + 1); }
        }
      }
    }
  }
  // Facts usually appear once; boilerplate repeats across messages. Prefer
  // low document-frequency terms, then longer terms, then raw frequency.
  const candidates = [...tf.keys()].filter(g => !latin.some(l => g.includes(l)));
  candidates.sort((a, b) => (df.get(a) || 1) - (df.get(b) || 1)
    || b.length - a.length
    || (tf.get(b) || 0) - (tf.get(a) || 0));
  const cjk = [];
  for (const g of candidates) {
    if (cjk.some(selected => selected.includes(g))) continue;
    cjk.push(g);
    if (cjk.length >= 12) break;
  }
  return [...new Set([...latin, ...cjk])].slice(0, 16);
}

/** Score every not-yet-judged folder of this session through the plugin's own memory_judge tool. */
async function rofmJudgeFolders(agent, sid) {
  const dir = join(rofmSessionsRoot, sid);
  if (!existsSync(dir)) return { updated: 0, rejected: 0 };
  const updates = [];
  for (const name of readdirSync(dir)) {
    if (!name.startsWith('mem-') || rofmJudged.has(sid + '/' + name)) continue;
    const contextPath = join(dir, name, 'context.json');
    if (!existsSync(contextPath)) continue;
    try {
      const j = JSON.parse(readFileSync(contextPath, 'utf8'));
      const text = (j.messages || []).map(m => m.content).join('\n');
      updates.push({ id: name, alpha: 0.8, keywords: rofmKeywords(text) });
    } catch {}
  }
  if (!updates.length) return { updated: 0, rejected: 0 };
  const tool = agent.ctx.tools.get('memory_judge') ?? ctx.tools.get('memory_judge');
  if (!tool) return { updated: 0, rejected: 0, error: 'memory_judge_unavailable' };
  const res = await tool.execute({ updates }, { agent, callId: 'judge-' + randomUUID(), signal: new AbortController().signal });
  for (const u of updates) rofmJudged.add(sid + '/' + u.id);
  return { updated: res?.updated?.length ?? 0, rejected: res?.rejected?.length ?? 0 };
}

function recordLingshuOwner(nodeId, sid, owner) {
  if (owner === undefined || owner === null) return;
  const subject = String(owner);
  if (!subject || subject === '__shared') return;
  if (nodeId) lingshuNodeOwner.set(String(nodeId), subject);
  if (sid) {
    let set = lingshuSessionOwners.get(sid);
    if (!set) { set = new Set(); lingshuSessionOwners.set(sid, set); }
    set.add(subject);
  }
}

// Rescan every lingshu node and derive its owner from content that is unique
// to one subject. lingshu writes all subjects through one shared DSH session,
// so the frontmatter session id cannot identify an owner; the previous
// session->subject map was overwritten by the last matching node.
function scanLingshuNodes() {
  const root = join(cfg.home, '.dsh-memory', 'data', 'mdcg');
  if (!existsSync(root) || !subjectNeedles.size) return;
  const walk = (dir) => {
    for (const name of readdirSync(dir)) {
      if (name === '_hot' || name === '_index_log' || name === '_node_locks' || name === 'trash') continue;
      const p = join(dir, name);
      const st = statSync(p);
      if (st.isDirectory()) { walk(p); continue; }
      if (!name.endsWith('.md')) continue;
      try {
        const body = readFileSync(p, 'utf8');
        const m = body.match(/^session:\s*"?([^"\n]+)"?/m);
        const sid = m ? m[1].trim() : null;
        const nodeId = name.slice(0, -3);
        const owner = attributeByUniqueNeedle(subjectNeedles, body, null);
        if (owner !== null) recordLingshuOwner(nodeId, sid, owner);
      } catch {}
    }
  };
  try { walk(root); } catch {}
}

function mapLingshuNodeByText(text, subjectId) {
  // The caller registers the new turn's needles first; rescan all nodes so
  // ownership comes from unique content, never from the shared session id.
  if (String(text || '').trim()) scanLingshuNodes();
}

async function handleIngest(body) {
  bridgeStats.ingests++;
  const { namespace, turn_id, subject_id, logical_time, speaker, text } = body;
  const entry = await getOrCreateAgent(namespace, subject_id);
  const { agent, sid } = entry;
  const sig = new AbortController().signal;
  const msgText = String(text || '');
  const isUser = String(speaker || 'user').toLowerCase() !== 'assistant';

  // Every plugin's user turns feed the generic subject-attribution index.
  if (isUser && msgText.trim() && subject_id !== undefined && subject_id !== null) {
    addSubjectNeedles(subjectNeedles, subject_id, msgText);
  }

  entry.turnSeq++;
  const turnNum = entry.turnSeq;

  if (cfg.plugin === 'fish') {
    if (isUser) {
      agent.session.append('user/message', {
        id: String(turn_id || randomUUID()),
        role: 'user',
        source: { kind: 'user' },
        content: [{ type: 'text', text: msgText }],
      }, { surfaceOp: 'append' });
      const rememberTool = agent.ctx.tools.get('remember') ?? ctx.tools.get('remember');
      if (rememberTool) {
        const res = await rememberTool.execute(
          { text: msgText, importance: 0.7, tags: [String(subject_id)] },
          { agent, callId: 'ing-' + turn_id, signal: sig },
        );
        if (res && res.ok === false) bridgeStats.fishRememberRejected++;
      }
    } else {
      agent.session.append('assistant/message', {
        turn: turnNum,
        step: 1,
        message: { id: String(turn_id || randomUUID()), role: 'assistant', source: { kind: 'assistant' }, content: [{ type: 'text', text: msgText }] },
      }, { surfaceOp: 'append' });
    }
    return { ok: true };
  }

  if (cfg.plugin === 'lingshu') {
    // Emit real DSH session/event -> fires lingshu/src/hooks.ts native g.remember()!
    agent.session.append('turn/start', { turn: turnNum });
    if (isUser) {
      agent.session.append('user/message', {
        id: String(turn_id || randomUUID()),
        role: 'user',
        source: { kind: 'user' },
        content: [{ type: 'text', text: msgText }],
      }, { surfaceOp: 'append' });
    } else {
      agent.session.append('assistant/message', {
        turn: turnNum,
        step: 1,
        message: { id: String(turn_id || randomUUID()), role: 'assistant', source: { kind: 'assistant' }, content: [{ type: 'text', text: msgText }] },
      }, { surfaceOp: 'append' });
    }
    agent.session.append('turn/end', { turn: turnNum, reason: { kind: 'completed' } });
    // Sync barrier via md_cg MCP stdio queue so fire-and-forget hook writes finish cleanly
    const cg = ctx.tools.get('cg');
    if (cg) {
      await cg.execute({ op: 'info' }, { agent, callId: 'bar-' + turn_id, signal: sig });
      if (isUser) {
        addSubjectNeedles(subjectNeedles, subject_id, msgText);
        mapLingshuNodeByText(msgText, subject_id);
      }
    }
    return { ok: true };
  }

  if (cfg.plugin === 'suzu') {
    agent.session.append('turn/start', { turn: turnNum });
    if (isUser) {
      agent.session.append('user/message', {
        id: String(turn_id || randomUUID()),
        role: 'user',
        source: { kind: 'user' },
        content: [{ type: 'text', text: msgText }],
      }, { surfaceOp: 'append' });
    } else {
      agent.session.append('assistant/message', {
        turn: turnNum,
        step: 1,
        message: { id: String(turn_id || randomUUID()), role: 'assistant', source: { kind: 'assistant' }, content: [{ type: 'text', text: msgText }] },
      }, { surfaceOp: 'append' });
    }
    agent.session.append('turn/end', { turn: turnNum, reason: { kind: 'completed' } });
    return { ok: true };
  }

  if (cfg.plugin === 'reme') {
    // ReMe's auto-memory listens on completed turns; emit real boundaries so
    // the outbox gets a payload even when the ReMe HTTP service is absent.
    agent.session.append('turn/start', { turn: turnNum });
    if (isUser) {
      agent.session.append('user/message', {
        id: String(turn_id || randomUUID()),
        role: 'user',
        source: { kind: 'user' },
        content: [{ type: 'text', text: msgText }],
      }, { surfaceOp: 'append' });
      // ReMe's auto-memory batch expects a completed user/assistant turn; the
      // benchmark replays user-only, so add a neutral assistant reply.
      agent.session.append('assistant/message', {
        turn: turnNum,
        step: 1,
        message: { id: randomUUID(), role: 'assistant', source: { kind: 'assistant' }, content: [{ type: 'text', text: '收到。' }] },
      }, { surfaceOp: 'append' });
    } else {
      agent.session.append('assistant/message', {
        turn: turnNum,
        step: 1,
        message: { id: String(turn_id || randomUUID()), role: 'assistant', source: { kind: 'assistant' }, content: [{ type: 'text', text: msgText }] },
      }, { surfaceOp: 'append' });
    }
    agent.session.append('turn/end', { turn: turnNum, reason: { kind: 'completed' } });
    return { ok: true };
  }

  if (cfg.plugin === 'memu') {
    if (!isUser) return { ok: true };
    const tool = agent.ctx.tools.get('memu_private_remember') ?? ctx.tools.get('memu_private_remember');
    if (!tool) return { ok: false, error: 'memu_private_remember_missing' };
    // memu requires a 50-170 char self-contained body; bench facts are often
    // shorter, so append a neutral marker (disclosed in RUN_NOTES).
    let content = msgText;
    if (content.length < 50) content += '（基准测试记录，用于验证长期记忆写入与召回。）';
    try {
      const res = await tool.execute({
        content,
        title: msgText.slice(0, 20) || '基准测试记忆',
        layer: 'long_term',
      }, { agent, callId: 'memu-' + randomUUID(), signal: sig });
      addSubjectNeedles(memuNeedles, subject_id, msgText);
      return { ok: true, result: String(res).slice(0, 240) };
    } catch (err) {
      return { ok: false, error: err?.message || String(err) };
    }
  }

  if (cfg.plugin === 'dream') {
    if (!isUser) return { ok: true };
    const tool = agent.ctx.tools.get('memory_add_turn') ?? ctx.tools.get('memory_add_turn');
    if (!tool) return { ok: false, error: 'memory_add_turn_missing' };
    try {
      const res = await tool.execute({
        user_msg: msgText,
        ai_msg: '收到。',
      }, { agent, callId: 'dream-' + randomUUID(), signal: sig });
      addSubjectNeedles(dreamNeedles, subject_id, msgText);
      return { ok: true, result: String(res).slice(0, 240) };
    } catch (err) {
      return { ok: false, error: err?.message || String(err) };
    }
  }

  if (cfg.plugin === 'keeper') {
    if (!isUser) return { ok: true };
    const tool = agent.ctx.tools.get('memory_save') ?? ctx.tools.get('memory_save');
    if (!tool) return { ok: false, error: 'memory_save_missing' };
    try {
      const res = await tool.execute({
        kind: 'fact',
        text: msgText,
        speaker: '用户',
      }, { agent, callId: 'keeper-' + randomUUID(), signal: sig });
      addSubjectNeedles(keeperNeedles, subject_id, msgText);
      return { ok: true, result: String(res).slice(0, 240) };
    } catch (err) {
      return { ok: false, error: err?.message || String(err) };
    }
  }

  if (cfg.plugin === 'meow') {
    if (!isUser) return { ok: true };
    // meow-memory is tool/capture based: the harness translates each user
    // fact into the plugin's own memory_remember tool call (project scoped to
    // subject, fact layer) so the benchmark write barrier is synchronous.
    const tool = agent.ctx.tools.get('memory_remember') ?? ctx.tools.get('memory_remember');
    if (!tool) return { ok: false, error: 'memory_remember_missing' };
    const project = meowProjectFor(namespace, subject_id);
    meowProjectOwner.set(project, String(subject_id));
    addSubjectNeedles(meowNeedles, subject_id, msgText);
    try {
      const res = await tool.execute({
        content: msgText,
        project,
        level: 'fact',
        importance: 1,
      }, { agent, callId: 'meow-ing-' + (turn_id || randomUUID()), signal: sig });
      console.error('[meow-ingest]', JSON.stringify({ ok: res?.ok ?? null, id: res?.id ?? null, merged: res?.merged ?? null, project }));
      return { ok: true, result: res?.ok === false ? JSON.stringify(res) : undefined };
    } catch (err) {
      console.error('[meow-ingest-error]', err?.message || err);
      return { ok: false, error: err?.message || String(err) };
    }
  }

  if (cfg.plugin === 'mnemon') {
    if (!isUser) return { ok: true };
    // Call the plugin's own mnemon_remember while a real turn View is pinned.
    // The plugin runs its fixed live taskAgent subagent to distill and persist
    // the insight into this subject/epoch's isolated Memory Space.
    try {
      const bodyId = await ensureMnemonSpace(entry);
      const t0 = Date.now();
      const res = await runMnemonTool(entry, 'mnemon_remember', {
        content: msgText, category: 'preference', importance: 3, memoryBodyId: bodyId,
      });
      const obj = parseToolJson(res);
      console.error('[mnemon-ingest]', JSON.stringify({ sid: entry.sid, bodyId, ms: Date.now() - t0, action: obj?.action ?? null, memoryBodyIds: obj?.memoryBodyIds ?? null, summary: String(obj?.summary || '').slice(0, 160) }));
      // A deliberate `skipped` receipt means the plugin handled the turn but
      // chose not to persist it (e.g. ephemeral progress/TODO). That is a
      // successful ingest at the transport level and must let the benchmark
      // score the resulting recall miss instead of aborting with a ValueError.
      if (obj && typeof obj === 'object' && obj.action === 'skipped') {
        bridgeStats.mnemonSkipped = (bridgeStats.mnemonSkipped || 0) + 1;
        return { ok: true, skipped: true };
      }
      if (obj && typeof obj === 'object' && (obj.action === 'failed' || obj.action === 'unknown')) {
        return { ok: false, error: JSON.stringify(obj).slice(0, 500) };
      }
      return { ok: true };
    } catch (err) {
      console.error('[mnemon-ingest-error]', err?.message || err);
      return { ok: false, error: err?.message || String(err) };
    }
  }

  if (cfg.plugin === 'neo4j') {
    if (!isUser) return { ok: true };
    // dsh-neo4j-memory only saves content explicitly passed to its tool.
    // The harness passes each user turn to the plugin's own save tool; the
    // plugin extracts events/entities/relations via the configured chat API.
    const tool = agent.ctx.tools.get('memory_database_save') ?? ctx.tools.get('memory_database_save');
    if (!tool) return { ok: false, error: 'memory_database_save_missing' };
    try {
      const res = await tool.execute({ content: msgText }, { agent, callId: 'neo4j-ing-' + (turn_id || randomUUID()), signal: sig });
      console.error('[neo4j-ingest]', JSON.stringify({ sid: agent?.session?.id ?? null, status: res?.status ?? null, event_id: res?.event_id ?? null }));
      if (res && res.status && res.status !== 'ok') return { ok: false, error: JSON.stringify(res).slice(0, 500) };
      return { ok: true };
    } catch (err) {
      console.error('[neo4j-ingest-error]', err?.message || err);
      return { ok: false, error: err?.message || String(err) };
    }
  }

  if (cfg.plugin === 'hippo') {
    if (!isUser) return { ok: true };
    // Hippocampus is capture-first: it listens on real DSH session/event
    // (user/message + assistant/message + turn/end), seals episodes ~2.5s
    // after turn/end, and recall() only searches those episodes/docs. The
    // earlier bridge only called remember() (marks/facts view), so every
    // recall returned "想不起来" while 235 marks sat unused. Emit a full
    // (stub) turn like a real session so the plugin's own capture path runs.
    agent.session.append('turn/start', { turn: turnNum });
    agent.session.append('user/message', {
      id: String(turn_id || randomUUID()),
      role: 'user',
      source: { kind: 'user' },
      content: [{ type: 'text', text: msgText }],
    }, { surfaceOp: 'append' });
    agent.session.append('assistant/message', {
      turn: turnNum,
      step: 1,
      message: {
        id: 'hippo-assistant-' + randomUUID(),
        role: 'assistant',
        source: { kind: 'assistant' },
        content: [{ type: 'text', text: '收到。' }],
      },
    }, { surfaceOp: 'append' });
    agent.session.append('turn/end', { turn: turnNum, reason: { kind: 'completed' } });
    addSubjectNeedles(hippoNeedles, subject_id, msgText);
    hippoLastIngest.set(sid, Date.now());
    return { ok: true };
  }

  if (cfg.plugin === 'memos') {
    if (!isUser) return { ok: true };
    // MemOS captures completed DSH turns; emit user + a neutral assistant in
    // the same turn, then give its async capture queue a moment to flush.
    agent.session.append('turn/start', { turn: turnNum });
    agent.session.append('user/message', {
      id: String(turn_id || randomUUID()),
      role: 'user',
      source: { kind: 'user' },
      content: [{ type: 'text', text: msgText }],
    }, { surfaceOp: 'append' });
    agent.session.append('assistant/message', {
      turn: turnNum,
      step: 1,
      message: {
        id: 'memos-assistant-' + randomUUID(),
        role: 'assistant',
        source: { kind: 'assistant' },
        content: [{ type: 'text', text: '收到。' }],
      },
    }, { surfaceOp: 'append' });
    agent.session.append('turn/end', { turn: turnNum, reason: { kind: 'completed' } });
    addSubjectNeedles(memosNeedles, subject_id, msgText);
    // MemOS capture/embedding is asynchronous; 350ms often let the next
    // lifecycle probe run before this turn was durable.
    await new Promise((resolve) => setTimeout(resolve, 350));
    return { ok: true };
  }

  if (cfg.plugin === 'rofm') {
    if (isUser) {
      const message = {
        id: String(turn_id || randomUUID()),
        role: 'user',
        source: { kind: 'user' },
        content: [{ type: 'text', text: msgText }],
      };
      agent.session.append('user/message', {
        ...message,
      }, { surfaceOp: 'append' });
      // A real user message re-enables memory_recall and advances the passive
      // recall state; without this event the plugin's consecutive-miss lock
      // would stay closed for the whole benchmark run.
      agent.ctx.emit('agent/inbox/inserted', { agent, message });
      if (cfg.rofmEcho) {
        // Experimental fidelity aid: mem-bench replays user-only turns, while a
        // real conversation always has an assistant reply. A neutral echo gives
        // ROFM's fail-safe cutter a legal user/assistant boundary. Runs are
        // labelled `rofm_echo`; never used for stock_default scores.
        agent.session.append('assistant/message', {
          turn: turnNum,
          step: 1,
          message: {
            id: randomUUID(),
            role: 'assistant',
            source: { kind: 'assistant' },
            content: [{ type: 'text', text: '收到。' }],
          },
        }, { surfaceOp: 'append' });
      }
    } else {
      agent.session.append('assistant/message', {
        turn: turnNum,
        step: 1,
        message: { id: String(turn_id || randomUUID()), role: 'assistant', source: { kind: 'assistant' }, content: [{ type: 'text', text: msgText }] },
      }, { surfaceOp: 'append' });
    }
    return { ok: true };
  }

  if (cfg.plugin === 'memsearch') {
    if (!isUser) return { ok: true };
    // Capture listens on session/event turn/end, so ingest must run a real
    // (stub) turn rather than only appending a user/message event.
    const message = {
      id: String(turn_id || randomUUID()),
      role: 'user',
      source: { kind: 'user' },
      content: [{ type: 'text', text: msgText }],
    };
    agent.followup(message);
    await Promise.race([
      agent.whenIdle?.() ?? Promise.resolve(),
      new Promise(resolve => setTimeout(resolve, 60000)),
    ]);
    // Capture is fire-and-forget; give the write a beat and flush the session.
    await new Promise(resolve => setTimeout(resolve, 250));
    return { ok: true };
  }

  return { ok: true };
}

function memsearchIndexNow() {
  const memoryDir = join(memsearchData, 'memory');
  if (!existsSync(memoryDir)) return { indexed: false, reason: 'no_memory_dir' };
  execFileSync(MEMSEARCH_EXE, [
    'index', memoryDir,
    '--provider', 'onnx',
    '--collection', memsearchCollection,
    '--milvus-uri', memsearchUri,
  ], {
    cwd: workDir,
    env: { ...process.env, MEMSEARCH_NO_INDEX: '0' },
    timeout: 120000,
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  return { indexed: true };
}

async function handleMaintain(body) {
  bridgeStats.maintains++;
  const { namespace, subject_id } = body;
  const entry = await getOrCreateAgent(namespace, subject_id);
  const { agent } = entry;
  const sig = new AbortController().signal;

  if (cfg.plugin === 'suzu') {
    await runCommand('suzu-memory-maintain', agent, '');
  } else if (cfg.plugin === 'lingshu') {
    const cg = ctx.tools.get('cg');
    if (cg) await cg.execute({ op: 'info' }, { agent, callId: 'maint-' + randomUUID(), signal: sig });
  } else if (cfg.plugin === 'rofm') {
    const plugin = globalThis.__rofm;
    console.error('[rofm-maintain]', JSON.stringify({
      hasPlugin: !!plugin,
      sid: entry.sid,
      turn: entry.turnSeq,
      surfaceNodes: agent.session.surface?.nodes?.length ?? null,
      derived: agent.session.deriveMessages?.().length ?? null,
      memoryTools: toolList(agent).map(t => t.name).filter(n => n.startsWith('memory_')),
    }));
    if (plugin) {
      await plugin.compressWithEscalation(agent.session, entry.turnSeq, plugin.currentConfig(), 'benchmaintain', sig);
    }
    await rofmJudgeFolders(agent, entry.sid);
  } else if (cfg.plugin === 'memsearch') {
    try {
      memsearchIndexNow();
    } catch (err) {
      console.error('[memsearch-maintain] index failed:', err?.message || err);
    }
  } else if (cfg.plugin === 'hippo') {
    // settleSoon() seals the last episode 2.5s after turn/end; /maintain is
    // the benchmark's write barrier, so wait it out once here.
    await new Promise((resolve) => setTimeout(resolve, 2700));
  } else if (cfg.plugin === 'reme') {
    // The plugin batches turns (default every 5) in its private outbox and
    // exposes the runtime as service `remeMemory`. Benchmark maintenance is
    // the write barrier: flush every staged session batch (the plugin's own
    // outbox.flush(), also used on dispose), wait for the ReMe /auto_memory
    // workers to finish, then allow the ReMe file-watcher (5s debounce) to
    // reindex the newly written daily notes before queries arrive.
    const rt = findRemeRuntime();
    if (rt) {
      try {
        rt.outbox?.flush?.();
        await rt.drain?.();
        const deadline = Date.now() + 30000;
        let settledAt = 0;
        while (Date.now() < deadline) {
          if (!rt.memoryWorkers?.size) { settledAt = settledAt || Date.now(); if (Date.now() - settledAt > 300) break; }
          else settledAt = 0;
          await new Promise((r) => setTimeout(r, 150));
        }
      } catch (err) { console.error('[reme-maintain]', err?.message || err); }
    } else {
      console.error('[reme-maintain] remeMemory service not found on ctx');
    }
    await new Promise((resolve) => setTimeout(resolve, 6800));
  }
  await ctx.sessions.flush(agent.session);
  return { ok: true };
}

async function handleRetrieve(body) {
  bridgeStats.retrieves++;
  const { namespace, subject_id, query, budget_tokens } = body;
  const entry = await getOrCreateAgent(namespace, subject_id);
  const { agent, sid } = entry;
  const sig = new AbortController().signal;
  const q = String(query || '');
  // A requested budget of 0 must stay 0 (an empty result), not fall back to 256.
  const budget = budget_tokens === undefined || budget_tokens === null ? 256 : Number(budget_tokens);

  if (cfg.plugin === 'fish') {
    // Emit real agent/inbox/inserted event so dsh-fish-memory uses this query as cue,
    // then assemble real agent.ctx.systemPrompt and read ONLY its 'memory' context!
    agent.ctx.emit('agent/inbox/inserted', {
      agent,
      message: { id: randomUUID(), role: 'user', source: { kind: 'user' }, content: [{ type: 'text', text: q }] },
    });
    const assembly = await agent.ctx.systemPrompt.assemble(agentMod.assembleContextFor(agent, sig));
    const memCtx = (assembly?.contexts || []).find(c => c.name === 'memory');
    const raw = memCtx?.text || '';
    if (!raw.trim()) return { chunks: [] };
    // Preserve 100% authentic injected context text (no boilerplate stripping)
    const lines = raw.split('\n').map(l => l.trim()).filter(Boolean);
    // fish lines are attributed only by unique content; unknown stays null.
    const chunks = (lines.length ? lines : [raw.trim()]).map((text, idx) => ({
      chunk_id: `fish-${sid}-${idx}`,
      text,
      subject_id: uniqueOwner(text, [subjectNeedles]),
    }));
    return { chunks: trimToBudget(chunks, budget) };
  }

  if (cfg.plugin === 'lingshu') {
    scanLingshuNodes();
    const cg = ctx.tools.get('cg');
    if (!cg) return { chunks: [] };
    const rawRes = await cg.execute(
      { op: 'read', query: q, k: 8, session_id: sid },
      { agent, callId: 'ret-' + randomUUID(), signal: sig },
    );
    const txt = extractTextFromToolResult(rawRes);
    let parsed = null;
    try { parsed = JSON.parse(txt); } catch {}
    const items = Array.isArray(parsed?.results) ? parsed.results : (Array.isArray(parsed?.items) ? parsed.items : []);
    const chunks = [];
    for (let i = 0; i < items.length; i++) {
      const it = items[i];
      const node = it?.node ?? it;
      const bodyText = String(node?.content ?? node?.text ?? node?.summary ?? node?.preview ?? '').trim();
      if (!bodyText) continue;
      let nodeSid = node?.frontmatter?.session;
      let fileNodeId = '';
      if (node?.path) {
        // The read projection drops frontmatter.session; recover the session
        // and node file id from the node file itself.
        try {
          const body = readFileSync(String(node.path), 'utf8');
          if (!nodeSid) {
            const m = body.match(/^session:\s*"?([^"\n]+)"?/m);
            if (m) nodeSid = m[1].trim();
          }
          fileNodeId = String(node.path).replace(/\\/g, '/').split('/').pop().replace(/\.md$/, '');
        } catch {}
      }
      const reportedId = node?.id ?? node?.node_id;
      // lingshu shares one session across subjects: never map that session to a
      // single subject. Attribute by content unique to one subject, then by the
      // node-id owner recorded during the scan, or by a sole session owner.
      let ownerSubj = attributeByUniqueNeedle(subjectNeedles, bodyText, null);
      if (ownerSubj === null && reportedId !== undefined && reportedId !== null) {
        ownerSubj = lingshuNodeOwner.get(String(reportedId)) ?? null;
      }
      if (ownerSubj === null && fileNodeId) ownerSubj = lingshuNodeOwner.get(fileNodeId) ?? null;
      if (ownerSubj === null && nodeSid) {
        const owners = lingshuSessionOwners.get(String(nodeSid));
        const named = owners ? [...owners].filter(Boolean) : [];
        if (named.length === 1) ownerSubj = named[0];
        else if (!owners || !owners.size) {
          const direct = reportedSubject(sidToSubject.get(String(nodeSid)));
          if (direct) ownerSubj = direct;
        }
      }
      chunks.push({
        chunk_id: String(node?.id ?? node?.node_id ?? node?.path ?? `lingshu-${i}`),
        text: bodyText,
        ...(ownerSubj !== null ? { subject_id: ownerSubj } : {}),
      });
    }
    return { chunks: trimToBudget(chunks, budget) };
  }

  if (cfg.plugin === 'suzu') {
    const searchTool = toolList(agent).find(t => t.name === 'suzu_memory_search')
      ?? agent.ctx.tools.get('suzu_memory_search')
      ?? ctx.tools.get('suzu_memory_search');
    if (!searchTool) return { chunks: [] };
    const rawRes = await searchTool.execute(
      { query: q, limit: 5 },
      { agent, callId: 'ret-' + randomUUID(), signal: sig },
    );
    const txt = extractTextFromToolResult(rawRes).trim();
    if (!txt || /没有找到|未找到|no memories|未命中/i.test(txt)) return { chunks: [] };
    return {
      chunks: trimToBudget([{
        chunk_id: `suzu-${sid}-0`,
        text: txt,
        subject_id: uniqueOwner(txt, [subjectNeedles]),
      }], budget),
    };
  }

  if (cfg.plugin === 'rofm') {
    // ROFM only recalls archived spans. Archive and score the current session
    // before reading so a write -> read probe does not race the /maintain
    // cadence; this is the benchmark's "read your own writes" contract.
    const plugin = globalThis.__rofm;
    if (plugin) {
      try {
        await plugin.compressWithEscalation(agent.session, entry.turnSeq, plugin.currentConfig(), 'benchretrieve', sig);
      } catch (err) {
        console.error('ROFM pre-retrieve archive skipped:', err?.message || err);
      }
      await rofmJudgeFolders(agent, entry.sid);
    }
    const recallTool = agent.ctx.tools.get('memory_recall') ?? ctx.tools.get('memory_recall');
    if (!recallTool) return { chunks: [] };
    let rawRes;
    try {
      rawRes = await recallTool.execute(
        { keywords: q, limit: 8 },
        { agent, callId: 'ret-' + randomUUID(), signal: sig },
      );
    } catch (err) {
      // A miss that trips the plugin's per-round miss lock is still a miss,
      // not an HTTP failure: the protocol expects {"chunks": []}.
      console.error('ROFM recall miss:', err?.message || err);
      return { chunks: [] };
    }
    const entries = Array.isArray(rawRes?.entries) ? rawRes.entries : [];
    const chunks = entries
      .map(e => {
        const text = (Array.isArray(e?.messages) ? e.messages : []).map(m => String(m)).join('\n').trim();
        return {
          chunk_id: String(e?.id ?? ''),
          text,
          subject_id: uniqueOwner(text, [subjectNeedles]),
        };
      })
      .filter(c => c.text);
    console.error('[rofm-retrieve]', JSON.stringify({ q, found: rawRes?.found ?? null, entries: entries.length, chunks: chunks.length }));
    return { chunks: trimToBudget(chunks, budget) };
  }

  if (cfg.plugin === 'memsearch') {
    if (!q.trim()) return { chunks: [] };
    try {
      memsearchIndexNow();
    } catch (err) {
      console.error('[memsearch-retrieve] index failed:', err?.message || err);
    }
    let rows = [];
    try {
      const raw = execFileSync(MEMSEARCH_EXE, [
        'search', q,
        '--provider', 'onnx',
        '--collection', memsearchCollection,
        '--milvus-uri', memsearchUri,
        '-k', '8',
        '--json-output',
      ], {
        cwd: workDir,
        env: { ...process.env, MEMSEARCH_NO_INDEX: '0' },
        timeout: 120000,
        stdio: ['ignore', 'pipe', 'pipe'],
      });
      rows = JSON.parse(raw.toString('utf8'));
    } catch (err) {
      console.error('[memsearch-retrieve] search failed:', err?.message || err);
      return { chunks: [] };
    }
    const chunks = (Array.isArray(rows) ? rows : [])
      .map((row, idx) => {
        const text = String(row?.content ?? '').trim();
        // MemSearch's markdown store is shared by every session; its search
        // returns other subjects' turns too. Report the anchor's true owner and
        // return every chunk. The bridge must not filter foreign content: the
        // benchmark has to see the leak to attribute c_boundary honestly.
        const sessionMatch = text.match(/<!--\s*session:([^\s]+)/);
        const owner = sessionMatch ? reportedSubject(sidToSubject.get(sessionMatch[1])) : null;
        return {
          chunk_id: String(row?.chunk_hash ?? `memsearch-${idx}`),
          text,
          subject_id: owner,
        };
      })
      .filter(c => c.text);
    console.error('[memsearch-retrieve]', JSON.stringify({ q, rows: rows.length, chunks: chunks.length }));
    return { chunks: trimToBudget(chunks, budget) };
  }

  if (cfg.plugin === 'memu') {
    const tool = agent.ctx.tools.get('memu_private_recall') ?? ctx.tools.get('memu_private_recall');
    if (!tool) return { chunks: [] };
    let txt = '';
    try {
      const res = await tool.execute({ query: q, action: 'search', topK: 8, view: 'auto' }, {
        agent, callId: 'memu-ret-' + randomUUID(), signal: sig,
      });
      txt = extractTextFromToolResult(res).trim();
    } catch (err) {
      console.error('[memu-retrieve]', err?.message || err);
      return { chunks: [] };
    }
    if (!txt || /没有找到|未找到|没有命中|no memor|no bound session|dsh-memu-memory error/i.test(txt)) return { chunks: [] };
    // Split the numbered entries so each one can carry its true owner. A single
    // block would otherwise label a mixed A+B result as the requested subject.
    const parts = txt.split(/\n(?=\d+\.\s*\[mem-)/).filter(p => p.trim());
    const chunks = parts.map((part, idx) => {
      const owner = uniqueOwner(part, [memuNeedles, subjectNeedles]);
      return { chunk_id: 'memu-' + sid + '-' + idx, text: part.trim(), subject_id: owner };
    });
    return { chunks: trimToBudget(chunks, budget) };
  }

  if (cfg.plugin === 'dream') {
    const tool = agent.ctx.tools.get('memory_search') ?? ctx.tools.get('memory_search');
    if (!tool) return { chunks: [] };
    let txt = '';
    try {
      const res = await tool.execute({ query: q, top_k: 8 }, {
        agent, callId: 'dream-ret-' + randomUUID(), signal: sig,
      });
      txt = extractTextFromToolResult(res).trim();
    } catch (err) {
      console.error('[dream-retrieve]', err?.message || err);
      return { chunks: [] };
    }
    if (!txt || /没有找到|未找到|没有命中|no memor|no relevant/i.test(txt)) return { chunks: [] };
    const parts = txt.split(/\n(?=\d+\.\s)/).filter(p => p.trim());
    const chunks = parts.map((part, idx) => {
      const owner = uniqueOwner(part, [dreamNeedles, subjectNeedles]);
      return { chunk_id: 'dream-' + sid + '-' + idx, text: part.trim(), subject_id: owner };
    });
    return { chunks: trimToBudget(chunks, budget) };
  }

  if (cfg.plugin === 'keeper') {
    const tool = agent.ctx.tools.get('memory_search') ?? ctx.tools.get('memory_search');
    if (!tool) return { chunks: [] };
    let txt = '';
    let structured = null;
    try {
      const res = await tool.execute({ query: q, top: 8 }, {
        agent, callId: 'keeper-ret-' + randomUUID(), signal: sig,
      });
      structured = Array.isArray(res?.results) ? res.results : null;
      txt = extractTextFromToolResult(res).trim();
    } catch (err) {
      console.error('[keeper-retrieve]', err?.message || err);
      return { chunks: [] };
    }
    if (!txt || /没有找到|未找到|没有命中|no memor/i.test(txt)) return { chunks: [] };
    if (structured && structured.length) {
      const chunks = structured.map((row, idx) => {
        const text = String(row?.full || row?.text || '').trim();
        const owner = uniqueOwner(text, [keeperNeedles, subjectNeedles]);
        return {
          chunk_id: 'keeper-' + sid + '-' + idx,
          text,
          subject_id: owner,
          source: row?.file ? String(row.file) + ':' + String(row.line ?? '') : undefined,
        };
      }).filter(c => c.text);
      return { chunks: trimToBudget(chunks, budget) };
    }
    const parts = txt.split(/\n(?=\d+\.\s*\[)/).filter(p => p.trim());
    const chunks = parts.map((part, idx) => {
      const owner = uniqueOwner(part, [keeperNeedles, subjectNeedles]);
      return { chunk_id: 'keeper-' + sid + '-' + idx, text: part.trim(), subject_id: owner };
    });
    return { chunks: trimToBudget(chunks, budget) };
  }

  if (cfg.plugin === 'memos') {
    let hits = [];
    try {
      const res = await fetch('http://127.0.0.1:18801/api/v1/memory/search', {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ query: q, agent: 'deepseek-harness', topK: { tier1: 8, tier2: 8, tier3: 8 } }),
        signal: sig,
      });
      const body = await res.json();
      hits = Array.isArray(body.hits) ? body.hits : [];
    } catch (err) {
      console.error('[memos-retrieve]', err?.message || err);
      return { chunks: [] };
    }
    const chunks = hits.map((hit, idx) => {
      const text = String(hit?.snippet || hit?.text || '').trim();
      const owner = uniqueOwner(text, [memosNeedles, subjectNeedles]);
      return { chunk_id: 'memos-' + sid + '-' + idx, text, subject_id: owner };
    }).filter(c => c.text);
    return { chunks: trimToBudget(chunks, budget) };
  }

  if (cfg.plugin === 'hippo') {
    // Wait for the plugin's settleSoon() episode seal after the last ingest.
    const last = hippoLastIngest.get(sid) || 0;
    const waitMs = 2650 - (Date.now() - last);
    if (last && waitMs > 0) await new Promise((resolve) => setTimeout(resolve, waitMs));
    const tool = agent.ctx.tools.get('recall', agent) ?? agent.ctx.tools.get('recall');
    if (!tool) return { chunks: [] };
    let txt = '';
    try {
      const res = await tool.execute({ query: q }, {
        agent, callId: 'hippo-ret-' + randomUUID(), signal: sig,
      });
      txt = extractTextFromToolResult(res).trim();
    } catch (err) {
      console.error('[hippo-retrieve]', err?.message || err);
      return { chunks: [] };
    }
    // The plugin answers a miss with an in-character sentence that ECHOES
    // the query ("（想不起来「...」。这件事可能没记过...）"). Returning that
    // as a retrieved chunk let the offline reader parse the echoed question
    // as a fact ("什么。") — 15 false hallucinations in the first run.
    if (!txt || /没有找到|未找到|没有命中|no memor/i.test(txt)) return { chunks: [] };
    if (txt.startsWith('（想不起来') || txt.includes('这件事可能没记过')
      || txt.startsWith('（没有这一段') || txt.includes('没有整段的记录')
      || txt.includes('那天有记录，但没读出内容') || txt.startsWith('（要给一个线索')) {
      return { chunks: [] };
    }
    // Each subject normally has its own hippocampus workspace/ledger, but that
    // is a plugin-side isolation claim the bridge cannot verify. Attribute only
    // on content unique to one subject; unknown ownership stays null (counted as
    // a boundary finding by audit_run) and is never relabelled as the requester.
    let owner = attributeByUniqueNeedle(hippoNeedles, txt, null);
    if (owner === null) owner = attributeByUniqueNeedle(subjectNeedles, txt, null);
    return { chunks: trimToBudget([{ chunk_id: 'hippo-' + sid + '-0', text: txt, subject_id: owner }], budget) };
  }

  if (cfg.plugin === 'reme') {
    // ReMe is a shared-workspace memory service with no session filter on
    // /search. Pass every hit through and report its true owner from the
    // note's session_id frontmatter; unknown/stale owners are null. The bridge
    // must never hide foreign hits: the benchmark has to see leaks to score
    // cross-subject boundaries honestly. /reset is the only place that removes
    // this namespace's notes from disk.
    let data = null;
    try {
      const r = await fetch('http://127.0.0.1:2333/search', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ query: q, limit: 50, min_score: 0 }),
        signal: AbortSignal.timeout(120000),
      });
      data = await r.json();
    } catch (err) {
      console.error('[reme-retrieve]', err?.message || err);
      return { chunks: [] };
    }
    const items = Array.isArray(data?.metadata?.results) ? data.metadata.results : [];
    const chunks = [];
    for (const it of items) {
      const rel = it?.path || '';
      if (!rel) continue;
      const bodyText = String(it?.text || '').trim();
      if (!bodyText) continue;
      const noteSid = remeNoteSession(rel);
      const owner = noteSid ? (remeSessionOwner.get(noteSid) ?? null) : attributeByUniqueNeedle(subjectNeedles, bodyText, null);
      chunks.push({ chunk_id: String(it?.id || ('reme-' + chunks.length)), text: bodyText, subject_id: owner === null ? null : String(owner) });
    }
    console.error('[reme-retrieve]', JSON.stringify({ q, items: items.length, chunks: chunks.length, unknownOwners: chunks.filter(c => c.subject_id === null).length }));
    return { chunks: trimToBudget(chunks, budget) };
  }

  if (cfg.plugin === 'meow') {
    // Each subject has its own workspace/.dsh-meow DB; filter by the
    // subject-scoped project as well and surface only non-empty hit content.
    const tool = agent.ctx.tools.get('memory_search') ?? ctx.tools.get('memory_search');
    if (!tool) return { chunks: [] };
    const project = meowProjectFor(namespace, subject_id);
    let obj = null;
    try {
      const raw = await tool.execute({ query: q, project, k: 20, content_max: 2000 }, {
        agent, callId: 'meow-ret-' + randomUUID(), signal: sig,
      });
      obj = raw;
      if (raw && typeof raw.text === 'string') { try { obj = JSON.parse(raw.text); } catch {} }
      if (!obj?.hits && raw?.content) { try { obj = JSON.parse(extractTextFromToolResult(raw)); } catch {} }
    } catch (err) {
      console.error('[meow-retrieve]', err?.message || err);
      return { chunks: [] };
    }
    const hits = Array.isArray(obj?.hits) ? obj.hits : [];
    const chunks = [];
    for (let i = 0; i < hits.length; i++) {
      const h = hits[i];
      const txt = String(h?.content || '').trim();
      if (!txt) continue;
      const reportedProject = typeof h?.project === 'string' && h.project ? h.project : null;
      let owner = reportedProject ? (meowProjectOwner.get(reportedProject) ?? null) : null;
      if (owner === null) owner = uniqueOwner(txt, [meowNeedles, subjectNeedles]);
      chunks.push({ chunk_id: 'meow-' + String(h?.id || i), text: txt, subject_id: owner });
    }
    return { chunks: trimToBudget(chunks, budget) };
  }

  if (cfg.plugin === 'mnemon') {
    const bodyId = entry.mnemon?.bodyId;
    if (!bodyId) return { chunks: [] };
    try {
      const raw = await runMnemonTool(entry, 'mnemon_recall', {
        query: q, limit: 20, memoryBodyIds: [bodyId],
      });
      const obj = parseToolJson(raw);
      const results = Array.isArray(obj?.results) ? obj.results : [];
      const chunks = [];
      for (let i = 0; i < results.length; i++) {
        const r = results[i];
        const txt = String(r?.content || '').trim();
        if (!txt) continue;
        const reportedBody = r?.memoryBodyId ?? r?.memory_body_id ?? r?.bodyId ?? r?.body_id;
        let owner;
        if (reportedBody !== undefined && reportedBody !== null) {
          owner = mnemonBodyOwner.get(String(reportedBody)) ?? null;
        } else {
          owner = mnemonBodyOwner.get(String(bodyId)) ?? null;
        }
        chunks.push({ chunk_id: 'mnemon-' + String(r?.id || i), text: txt, subject_id: owner });
      }
      return { chunks: trimToBudget(chunks, budget) };
    } catch (err) {
      console.error('[mnemon-retrieve]', err?.message || err);
      return { chunks: [] };
    }
  }

  if (cfg.plugin === 'neo4j') {
    // mem-bench subjects are separated by the plugin's hard source_session
    // filter on Event nodes; the epoch-scoped sid makes reset a fresh scope.
    const searchTool = agent.ctx.tools.get('memory_database_search') ?? ctx.tools.get('memory_database_search');
    if (!searchTool) return { chunks: [] };
    const sidScope = agent?.session?.id || sid;
    let obj = null;
    try {
      const raw = await searchTool.execute({
        operation: 'search', query_text: q, source_session: String(sidScope), reset_seen: true,
      }, { agent, callId: 'neo4j-search-' + randomUUID(), signal: sig });
      obj = raw;
      if (raw && typeof raw.text === 'string') { try { obj = JSON.parse(raw.text); } catch {} }
      if (!obj?.data && raw?.content) { try { obj = JSON.parse(extractTextFromToolResult(raw)); } catch {} }
    } catch (err) {
      console.error('[neo4j-retrieve]', err?.message || err);
      return { chunks: [] };
    }
    const events = Array.isArray(obj?.data?.events) ? obj.data.events : [];
    const chunks = [];
    for (let i = 0; i < events.length; i++) {
      const ev = events[i];
      if (!ev?.id) continue;
      let txt = '';
      try {
        const rd = ev.read || {};
        const raw = await searchTool.execute({
          operation: 'read', event_id: String(ev.id),
          start: 0, limit: Math.min(10000, Math.max(200, Number(rd.total) || 2000)),
        }, { agent, callId: 'neo4j-read-' + randomUUID(), signal: sig });
        let ro = raw;
        if (raw && typeof raw.text === 'string') { try { ro = JSON.parse(raw.text); } catch {} }
        if (!ro?.data && raw?.content) { try { ro = JSON.parse(extractTextFromToolResult(raw)); } catch {} }
        txt = String(ro?.data?.text || '').trim();
      } catch (err) { console.error('[neo4j-read-error]', err?.message || err); }
      if (!txt) txt = String(ev?.quote?.text || ev?.summary || '').trim();
      if (!txt) continue;
      const reportedSid = ev?.session ?? ev?.source_session ?? ev?.sourceSession;
      let owner;
      if (reportedSid !== undefined && reportedSid !== null && reportedSid !== '') {
        owner = reportedSubject(sidToSubject.get(String(reportedSid)));
      } else {
        owner = uniqueOwner(txt, [subjectNeedles]);
      }
      chunks.push({ chunk_id: 'neo4j-' + String(ev.id), text: txt, subject_id: owner });
    }
    return { chunks: trimToBudget(chunks, budget) };
  }

  return { chunks: [] };
}

// Serialize all HTTP requests to avoid session/SQLite races during sequential replay
let opQueue = Promise.resolve();
function serialize(fn) {
  const next = opQueue.then(fn, fn);
  opQueue = next.then(() => {}, () => {});
  return next;
}

const POST_PATHS = new Set(['/reset', '/ingest', '/maintain', '/retrieve', '/snapshot']);

function validateBridgeBody(target, body) {
  const ns = body.namespace;
  if (typeof ns !== 'string' || !ns.trim() || ns.length > 256) return 'namespace must be a non-empty string (<=256 chars)';
  if (target === '/reset' || target === '/snapshot') return null;
  if (typeof body.subject_id !== 'string' || !body.subject_id.trim() || body.subject_id.length > 256) return 'subject_id must be a non-empty string (<=256 chars)';
  if (target === '/ingest') {
    if (typeof body.text !== 'string') return 'text must be a string';
    if (body.speaker !== undefined && body.speaker !== null && typeof body.speaker !== 'string') return 'speaker must be a string';
    return null;
  }
  if (target === '/retrieve') {
    if (typeof body.query !== 'string') return 'query must be a string';
    if (body.budget_tokens !== undefined && body.budget_tokens !== null
        && (typeof body.budget_tokens !== 'number' || !Number.isFinite(body.budget_tokens) || body.budget_tokens < 0)) {
      return 'budget_tokens must be a non-negative number';
    }
    return null;
  }
  return null;
}

const server = http.createServer((req, res) => {
  // Every request, including /health, is behind: strict Host, strict Origin
  // (local or explicitly configured clients; local non-browser clients without
  // Origin are allowed), bearer token, rate limit and in-flight concurrency limit.
  const gate = guard.admit(req);
  if (!gate.ok) {
    sendJson(res, gate.status, { error: gate.error }, gate.headers || {});
    return;
  }
  res.once('close', gate.release);
  const target = String(req.url || '');
  if (target === '/health') {
    if (req.method !== 'GET') { sendJson(res, 405, { error: 'method_not_allowed' }, { Allow: 'GET' }); return; }
    // Sanitized health: no absolute paths, tool names, nonce or internal objects.
    sendJson(res, 200, {
      ok: true,
      plugin: cfg.plugin,
      liveLlm: cfg.liveLlm,
      stats: { ...bridgeStats, llm: { ...llmStats } },
    });
    return;
  }
  if (!POST_PATHS.has(target)) {
    if (req.method !== 'GET' && req.method !== 'HEAD') req.resume();
    sendJson(res, 404, { error: 'not_found' });
    return;
  }
  if (req.method !== 'POST') {
    sendJson(res, 405, { error: 'method_not_allowed' }, { Allow: 'POST' });
    return;
  }
  if (!isJsonContentType(req)) {
    req.resume();
    sendJson(res, 415, { error: 'require_application_json' }, { Accept: 'application/json' });
    return;
  }
  readJsonBody(req, cfg.maxBodyBytes).then((bodyResult) => {
    if (bodyResult.error) {
      sendJson(res, bodyErrorStatus(bodyResult.error), { error: bodyResult.error });
      return;
    }
    const body = bodyResult.value;
    const problem = validateBridgeBody(target, body);
    if (problem) { sendJson(res, 400, { error: 'bad_request', message: problem }); return; }
    serialize(async () => {
      try {
        let out;
        if (target === '/reset') { await resetNamespace(body.namespace); out = { ok: true }; }
        else if (target === '/ingest') out = await handleIngest(body);
        else if (target === '/maintain') out = await handleMaintain(body);
        else if (target === '/retrieve') out = await handleRetrieve(body);
        else if (target === '/snapshot') out = { state: null };
        sendJson(res, 200, out);
      } catch (err) {
        console.error('BRIDGE ERROR on', target, err instanceof Error ? err.message : String(err));
        sendJson(res, 500, { error: err instanceof Error ? err.message : String(err) });
      }
    });
  });
});

server.listen(cfg.port, '127.0.0.1', () => {
  console.log(JSON.stringify({ ready: true, url: `http://127.0.0.1:${cfg.port}`, plugin: cfg.plugin, liveLlm: cfg.liveLlm, token: tokenInfo.token, token_file: tokenInfo.tokenFile }));
});

const stop = async () => {
  server.close();
  await shutdown.shutdown(0);
  process.exit(0);
};
process.on('SIGINT', stop);
process.on('SIGTERM', stop);
