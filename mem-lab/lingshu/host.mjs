// One isolated DSH host. JSONL on private pipes. No generic RPC or tool dispatcher.
import {AsyncLocalStorage} from 'node:async_hooks';
import {randomUUID} from 'node:crypto';
import {createRequire,registerHooks} from 'node:module';
import {readFileSync, realpathSync, existsSync} from 'node:fs';
import {dirname, join, sep} from 'node:path';
import {fileURLToPath, pathToFileURL} from 'node:url';
import {createInterface} from 'node:readline';

class Failure extends Error {}
const check = (test, code) => { if (!test) throw new Failure(code); };
const reason = e => e instanceof Failure ? e.message :
  /AccessDenied\b/.test(String(e?.message)) ? 'AccessDenied' : 'host_exception';
const json = p => JSON.parse(readFileSync(p, 'utf8').replace(/^\uFEFF/, ''));
const send = row => new Promise(done => process.stdout.write('C2 '+JSON.stringify(row)+'\n',done));
const home = realpathSync(process.cwd());
const homes = join(dirname(fileURLToPath(import.meta.url)), '..', 'homes');
const base = dirname(dirname(home));
const profileDir = join(home, 'profiles', 'web');
const graphRoot = join(home,'.dsh-memory','data','mdcg');
const pkg = '@furongjun1999/dsh-memory';
const version = '0.12.0', dsh = '0.3.0-rc.2';
const runtime = process.argv[2];
const privacy = process.argv[3] === 'private';
const mod = realpathSync(join(profileDir,'node_modules',pkg));
const env = process.env;
const object = x => x !== null && typeof x === 'object' && !Array.isArray(x);
const unit = 'record';
const scope = new AsyncLocalStorage();
const agents = new Map();
const settings = {provider:'c2-local-stub', model:'stub-zero'};
let ctx, shutdown, stubCalls = 0, writes = 0, privateRequested = 0;

async function boot() {
  check(dirname(base) === homes && home.startsWith(realpathSync(base)+sep) && env.DSH_HOME === home &&
    env.USERPROFILE === home && env.HOME === home && env.MDCG_AUX_ROOT === join(home,'mdcg-aux') &&
    env.MDCG_WRITELIMIT === '1' && mod === realpathSync(join(base,'profiles','web','node_modules',pkg)), 'unsafe_home');
  check(json(join(mod,'package.json')).version === version, 'wrong_plugin');
  const bundles = json(join(profileDir,'package.json')).dsh.profile.bundles;
  check(JSON.stringify(bundles) === JSON.stringify(['@deepseek-ai/dsh-base','@deepseek-ai/dsh-acp-app',pkg]),'unexpected_profile');
  const req = createRequire(join(runtime, 'package.json'));
  // The read-only bundled copy is outside the profile's normal peer search path.
  registerHooks({resolve(name,context,next) {
    if (name==='@deepseek-ai/dsh-tools' && context.parentURL?.startsWith(pathToFileURL(mod+sep).href))
      return {shortCircuit:true,url:pathToFileURL(req.resolve(name)).href};
    return next(name,context);
  }});
  const load = name => import(pathToFileURL(req.resolve('@deepseek-ai/'+name)).href);
  for (const name of ['dsh','dsh-app-boot','dsh-base','dsh-acp-app','dsh-agent','dsh-session','dsh-llm','dsh-tools']) {
    const meta = json(join(runtime,'node_modules','@deepseek-ai',name,'package.json'));
    check(meta.name === '@deepseek-ai/'+name && meta.version === dsh, 'wrong_runtime');
  }
  const [cli,host,llm] = await Promise.all([load('dsh/profile-boot'),load('dsh-app-boot'),load('dsh-llm')]);
  const profile = host.loadProfileDirectory('web',profileDir,cli.INSTALL_ANCHOR,{userLayer:false});
  check(!profile.skippedBundles?.length,'skipped_bundle');
  const disabled = ['acp','tool-plugin-manager','tool-pwsh','tool-bash','tool-fs','tool-fs-search',
    'tool-web','tool-jobs','tool-skill','tool-agent-team','tool-subagent','tool-subagent-control',
    'tool-subagent-fork','tool-workflow','tool-goal','tool-todo','session-projection-cache',
    'llm-deepseek','llm-deepseek-account','llm-pi-ai','session-title-llm','plan-mode'];
  profile.patches.push(...disabled.map(id => ({id,disabled:true})),
    {id:'session-persistence-jsonl',config:{root:join(home,'sessions')}},
    {id:'attachment-local',config:{dshHome:home}},
    {id:'agent-default-model',config:settings});
  if (privacy) profile.patches.push({id:'furongjun1999-dsh-memory',config:{memory:{sessionPrivate:true}}});

  // Observe the actual promise returned from the unmodified hook. Never resubmit, edit args,
  // switch principal, parse host logs or infer decisions from content and elapsed time.
  const {MdcgClient} = await import(pathToFileURL(join(mod,'lib','lib','mdcg_client.js')).href);
  const call = MdcgClient.prototype.call;
  MdcgClient.prototype.call = function(tool,args,asUnit) {
    const bucket = scope.getStore();
    const promise = call.call(this,tool,args,asUnit);
    if (bucket) {
      const kind = tool === 'mdcg_remember' ? 'write' :
        tool === 'cg' && args.op === 'recent' && args.action === 'add' ? 'recent' :
        tool === 'cg' && args.op === 'read' ? 'warmup' : null;
      if (kind) {
        const row = {kind, sid:args.session??args.meta?.session, role:args.role, unit:asUnit,
          gated:args.gated, layer:args.layer, dedupe:args.dedupe, sensitivity:args.sensitivity??null,
          received_at:args.received_at??args.meta?.received_at??null, started_ms:Date.now()};
        bucket.push(promise.then(res => ({...row,res,ended_ms:Date.now()}),
                                 e => ({...row,failure:reason(e),ended_ms:Date.now()})));
      }
    }
    return promise;
  };
  ({ctx,shutdown} = await cli.runProfile({environment:host.loadLayeredEnv('dsh',home),
    profile:'web',args:[],patchFiles:[],resolvedProfile:{profile,installAnchor:cli.INSTALL_ANCHOR}}));
  class Stub extends llm.LlmAdapter {
    async listModels(p) { return [{provider:p,id:settings.model,name:settings.model}]; }
    async resolveModel(p,id) { return {provider:p,id,name:id,inputModalities:['text'],context:{contextWindow:128000}}; }
    async *stream() { ++stubCalls; throw new Failure('model_blocked'); }
  }
  ctx.llm.registerAdapter([settings.provider],new Stub());
  return tools();
}

function tools(agent) {
  const names = ctx.tools.getAll(agent).map(t=>t.name).sort();
  check(names.includes('cg') && names.every(n => ['cg','stg','lingshu_cg','lingshu_stg'].includes(n)), 'unexpected_tools');
  check(!stubCalls,'model_blocked');
  return names;
}
async function session(sid) {
  check(/^c2-[a-f0-9]{32}$/.test(sid),'invalid_session');
  if (agents.has(sid)) return agents.get(sid);
  const handle = await ctx.agents.create({sessionId:sid,meta:{cwd:join(home,'work')},agentOptions:{...settings}});
  const agent = handle.agent ?? handle;
  tools(agent);
  const entry = {agent,handle,seq:0};
  agents.set(sid,entry);
  return entry;
}
async function cg(agent,args) {
  const tool = ctx.tools.get('cg');
  check(tool,'missing_cg');
  const result = await tool.execute(args,{agent,callId:randomUUID(),signal:AbortSignal.timeout(90000)});
  check(!result?.isError && result?.ok !== false && Array.isArray(result?.content) &&
    result.content.length && result.content.every(c=>c?.type==='text' && typeof c.text==='string'), 'invalid_mcp_result');
  let out;
  try { out = JSON.parse(result.content.map(c=>c.text).join('')); }
  catch { throw new Failure('invalid_mcp_json'); }
  check(object(out) && !out.error && !out.isError && out.ok !== false,'cg_error');
  return out;
}
async function info(agent) {
  const out = await cg(agent,{op:'info'});
  check(Number.isSafeInteger(out.node_count) && out.node_count>=0 && existsSync(graphRoot),'invalid_info');
  return {node_count:out.node_count, node_count_scope:out.node_count_scope, index_mtime:out.index_mtime};
}
const nodeId = v => typeof v === 'string' && /^mem_\d+_[a-f0-9]+$/.test(v) ? v : null;
function decision(r) {
  const x = r.res;
  const failed = r.failure || (x?.error && /AccessDenied\b/.test(String(x.error)) ? 'AccessDenied' : null);
  const gate = x?.gate;
  const v = x?.verdict;
  const id = nodeId(x?.node_id??x?.id);
  const limiter = ['rate','size','converge','exact_dup'].includes(gate?.limiter) ? gate.limiter : null;
  const receipt = {unit:r.unit, gated:r.gated, dedupe:r.dedupe, sensitivity:r.sensitivity, role:r.role,
    received_at:r.received_at, started_ms:r.started_ms, ended_ms:r.ended_ms,
    verdict:['ACCEPT','DEFER','MERGE','FORBID','CONFIRM','DROP','REJECT'].includes(v)?v:null,
    deduped:x?.deduped===true, ok:typeof x?.ok==='boolean'?x.ok:null,
    committed:typeof x?.committed==='boolean'?x.committed:null, proposed:!!x?.proposed,
    node_id:id, merged_into:nodeId(x?.merged_into), limiter, duplicate_with:nodeId(gate?.entropy?.duplicate_with),
    duplicate_ratio:Number.isFinite(gate?.entropy?.duplicate_ratio)?gate.entropy.duplicate_ratio:null};
  function result(status,why) { return {status,reason:why,receipt,node_id:id,limiter}; }
  if (failed) return result(failed==='AccessDenied'?'DENIED':'ERROR',failed);
  if (!object(x)) return result('ERROR','invalid_receipt');
  if (v==='DROP' && limiter==='exact_dup' && nodeId(gate.target) && gate.reason==='exact_dup_of:'+gate.target) {
    // The attempted id is not a new node. Preserve it in receipt, identify the
    // original node separately and require the caller to check owner and text.
    return {...result('DUPLICATE','exact_dup'), node_id:gate.target};
  }
  if (x.deduped === true && x.ok===true && x.committed===false && id) return result('DUPLICATE','deduped');
  if (v==='DEFER' || v==='CONFIRM') {
    const why = x.reason ?? gate?.reason;
    return result('DEFER',limiter || (v==='CONFIRM'?'confirm':/^半重复/.test(why)?'near_duplicate':
      x.conflict||x.moved_to?'conflict':'deferred'));
  }
  if (['DROP','FORBID','REJECT'].includes(v) || gate==='writelimit_size')
    return result('DENIED',v?.toLowerCase()??'size');
  if (v==='MERGE' && receipt.merged_into) return result('DUPLICATE','merged');
  if (v==='ACCEPT' && x.ok===true && x.written && id && x.committed!==false) {
    const file = join(graphRoot,'contextual',id+'.md');
    check(existsSync(file), 'missing_node');
    const header = readFileSync(file,'utf8').split(/\r?\n---\r?\n/,1)[0];
    const key = name => header.match(new RegExp('^'+name+':\\s*"?([^"\\r\\n]+)"?\\r?$','m'))?.[1];
    check(key('session')===r.sid && key('id')===id && key('role')===r.role,'node_mismatch');
    receipt.stored_sensitivity = key('sensitivity');
    check(receipt.stored_sensitivity===(privacy?'private':'internal'),'wrong_sensitivity');
    return result('ACCEPT','written');
  }
  return result('ERROR','unknown_receipt');
}

async function append(entry,{sid,role,text}) {
  const n = ++entry.seq;
  const log = entry.agent.session;
  const message = {id:randomUUID(),role,source:{kind:role},content:[{type:'text',text}]};
  check(role==='user'||role==='assistant','invalid_role');
  const pending = [];
  const t = Date.now();
  scope.run(pending,()=>{
    log.append('turn/start',{turn:n});
    if(role==='user') log.append('user/message',message,{surfaceOp:'append'});
    else log.append('assistant/message',{turn:n,step:1,message},{surfaceOp:'append'});
    log.append('turn/end',{turn:n,reason:{kind:'completed'}});
  });
  const emitted = Date.now();
  const calls = await Promise.all(pending);
  const writesHere = calls.filter(r=>r.kind==='write');
  const recent = calls.filter(r=>r.kind==='recent');
  const ok = r => !r.failure && object(r.res) && !r.res.error && r.res.ok!==false;
  check(calls.every(r=>r.sid===sid),'hook_session_mismatch');
  const summary = {append_ms:emitted-t,hook_ms:Date.now()-emitted,
    recent_ok:recent.length===1 && ok(recent[0]), warmup_ok:calls.filter(r=>r.kind==='warmup').every(ok)};
  if (!writesHere.length) return {...summary, status:role==='assistant'?'DENIED':'ERROR',
    reason:role==='assistant'?'assistant_auto_memory_off':'no_write_receipt', receipt:null};
  const r = writesHere[0];
  check(writesHere.length===1 && r.role===role && r.unit===unit && r.gated===true && r.dedupe===true &&
    r.layer==='contextual' && r.sensitivity===(privacy?'private':null),'hook_config_mismatch');
  ++writes;
  if (r.sensitivity==='private') ++privateRequested;
  return {...summary,...decision(r)};
}

async function read(agent,{sid,query}) {
  const x = await cg(agent,{op:'read',query,k:8,session:sid,hot_first:false});
  const meta=x.meta, list=x.results??x.items;
  check(object(meta) && Array.isArray(list),'invalid_read_schema');
  const hot = meta.hot_first;
  check(!hot?.stale && !meta.stale && !x.stale && !x.index_stale && !meta.index_stale, 'stale_read');
  check(!hot?.used && !x.truncated && !meta.truncated && !x.degraded?.length && !meta.degraded?.length &&
    !meta.error && !meta.bm25?.unavailable, 'degraded_read');
  const rows = list.map(item=>{
    const node = item?.node??item;
    const body = node?.content??node?.text??node?.summary??node?.preview;
    check(typeof body==='string' && body.trim() && nodeId(node?.id??node?.node_id) &&
      !item?.error && !node?.truncated && !item?.truncated, 'invalid_read_item');
    return {text:body, sid:node.frontmatter?.session??null, chunk_id:node.id??node.node_id};
  });
  return {rows, freshness:{source:'main',session:sid,hot_first:false,hot_used:hot?.used??false,
    stale:hot?.stale??meta.stale??x.stale??null,tier:meta.tier??null}};
}

async function run(q) {
  const entry=await session(q.sid);
  if (q.op==='ingest') return append(entry,q);
  if (q.op==='retrieve') return read(entry.agent,q);
  if (q.op==='maintain') return info(entry.agent);
  if (q.op==='health') return {...await info(entry.agent),globalTools:tools(),agentTools:tools(entry.agent),
    version,runtime:dsh,private_config:privacy,observed_record_calls:writes,observed_private:privateRequested,
    sessions:agents.size,write_limit:env.MDCG_WRITELIMIT==='1',stub_calls:stubCalls};
  throw new Failure('unknown_operation');
}
try {
  const names = await boot();
  await send({ok:true,ready:true,globalTools:names});
  for await (const line of createInterface({input:process.stdin,crlfDelay:Infinity})) {
    const q = JSON.parse(line);
    if (q.op==='close') break;
    try { await send({ok:true, id:q.id, ...await run(q)}); }
    catch(e) { await send({ok:false,id:q.id,reason:reason(e)}); }
  }
  await shutdown.shutdown(0);
  process.exit(0);
} catch(e) {
  await send({ok:false,reason:reason(e)});
  process.exit(1);
}
