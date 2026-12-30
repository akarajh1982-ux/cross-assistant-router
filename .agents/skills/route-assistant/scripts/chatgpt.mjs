// Optional local public client. No inference, model listing, automatic retry or refresh.
import {createHash, randomBytes, randomUUID, createPublicKey, verify} from 'node:crypto';
import * as fs from 'node:fs';
import {homedir} from 'node:os';
import {join} from 'node:path';
import {fileURLToPath} from 'node:url';
import {createServer} from 'node:http';
import {request} from 'node:https';
import {execFile} from 'node:child_process';
import {createInterface} from 'node:readline/promises';

const ISSUER = 'https://auth.openai.com';
const DISCOVERY = '/.well-known/openid-configuration';
const JWKS = ISSUER + '/.well-known/jwks.json';
const AUTHORIZE = ISSUER + '/api/accounts/authorize';
const TOKEN = '/api/accounts/oauth/token';
const RESOURCE = 'https://api.openai.com/v1';
const ENTRY = 'dynamic_agent_client';
const DIR = '.route-assistant-chatgpt';
const END = '/auth/callback';
export const SCOPES = 'openid profile email offline_access resource.invoke chatgpt.tokens.use.direct';
const directory = () => join(homedir(), DIR);
const bearer = value => text(value) && /^[A-Za-z0-9._~+/-]+=*$/.test(value) &&
  !/^(sk-|gh[pousr]_|github_pat_)/i.test(value);
const validAlias = a => typeof a === 'string' && !/^(sk-|github_pat_|gh[pousr]_)/.test(a) && /^[a-z][a-z0-9_-]{0,31}$/.test(a);
const text = s => typeof s === 'string' && s.length > 0 && s.length <= 65536 && !/[\s\x00-\x1f]/.test(s);
const clientOK = id => text(id) && id !== ENTRY && /^[a-zA-Z0-9_.-]{1,256}$/.test(id);
const now = () => Math.floor(Date.now() / 1000);
const fresh = () => randomBytes(32).toString('base64url');
const hash = s => createHash('sha256').update(s, 'ascii').digest('base64url');

class Halt extends Error {}
function check(ok, message = 'Invalid or incomplete authorization. Stop and check app access in ChatGPT.') {
  if (!ok) throw new Halt(message);
}

// All protected storage operations are confined to a private, non-symlink directory.
// One lock per host prevents concurrent registration and record replacement.
export function localStore(dir, create, io = fs) {
  const inspect = (path, mode, isDir = false, fd = undefined) => {
    const stat = fd === undefined ? io.lstatSync(path, {throwIfNoEntry:false}) : io.fstatSync(fd);
    if (!stat) return false;
    check(stat.uid === process.getuid() && (stat.mode & 0o7777) === mode &&
          (isDir ? stat.isDirectory() : stat.isFile() && stat.nlink === 1 && stat.size < 524288),
          'Unsafe local storage. Stopped without changing permissions.');
    return true;
  };
  if (io === fs && dir === directory()) {
    const home = io.lstatSync(homedir());
    check(home.isDirectory() && home.uid === process.getuid() && !(home.mode & 0o022),
          'Use a private home directory owned by the current user.');
  }
  if (!inspect(dir, 0o700, true)) {
    check(create, 'No local store.');
    io.mkdirSync(dir, {mode:0o700});
    check(inspect(dir, 0o700, true));
    // A home folder can itself be a Git working tree.
    io.writeFileSync(join(dir,'.gitignore'), '*\n', {flag:'wx',mode:0o600});
  }
  function readPrivate(file) {
    const fd = io.openSync(file, fs.constants.O_RDONLY | fs.constants.O_NOFOLLOW | fs.constants.O_NONBLOCK);
    try {
      check(inspect(file,0o600,false,fd));
      return io.readFileSync(fd,'utf8');
    } finally { io.closeSync(fd); }
  }
  // Missing Git exclusions must block new secrets, never prevent local deletion.
  if (create) check(readPrivate(join(dir,'.gitignore')) === '*\n');
  const lock = join(dir,'.lock');
  io.mkdirSync(lock,{mode:0o700});
  function path(alias) {
    check(validAlias(alias));
    return join(dir, 'account-' + alias + '.json');
  }
  function read(file) {
    if (!inspect(file,0o600)) return null;
    const obj = JSON.parse(readPrivate(file));
    check(obj && typeof obj === 'object' && !Array.isArray(obj), 'Malformed local record.');
    return obj;
  }
  function write(file, obj) {
    check(create && inspect(lock,0o700,true));
    inspect(file,0o600);
    const tmp = join(lock,'new');
    try {
      io.writeFileSync(tmp, JSON.stringify(obj), {flag:'wx',mode:0o600,flush:true});
      check(inspect(tmp,0o600));
      io.renameSync(tmp,file);
    } finally {
      io.rmSync(tmp,{force:true});
    }
  }
  return {
    get: alias => read(path(alias)),
    host(factory) {
      const file = join(dir,'host.json');
      let host = read(file);
      if (!host) {
        check(!io.readdirSync(dir).some(n => n.startsWith('account-')), 'Missing original host ID.');
        host = {id: 'urn:uuid:' + factory()};
        write(file, host);
      }
      check(typeof host.id === 'string' && /^urn:uuid:[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/.test(host.id));
      return host.id;
    },
    save(alias, record) {
      for (const name of io.readdirSync(dir)) {
        if (name.startsWith('account-') && name !== 'account-' + alias + '.json') {
          check(read(join(dir,name)).client_id !== record.client_id, 'Client already saved under another alias.');
        }
      }
      write(path(alias),record);
    },
    forget(alias) {
      const file = path(alias);
      check(inspect(file,0o600), 'No saved record for this alias.');
      io.unlinkSync(file);
    },
    close() {
      io.rmdirSync(lock);
    }
  };
}

// Only the fixed discovery, signing-key and code-exchange URLs are reachable.
export function provider(path, form, transport=request) {
  check(form ? path === TOKEN && form.grant_type === 'authorization_code' :
              path === DISCOVERY || path === JWKS);
  const url = new URL(path, ISSUER);
  const body = form && new URLSearchParams(form).toString();
  return new Promise((ok,fail) => {
    const req = transport(url, {method:body ? 'POST':'GET', agent:false, rejectUnauthorized:true,
      signal:AbortSignal.timeout(20000),
      headers:body ? {'Content-Type':'application/x-www-form-urlencoded'} : {}}, res => {
      if (res.statusCode !== 200 || !/^application\/json(?:;|$)/i.test(res.headers['content-type'] || '')) {res.destroy(); fail(new Error()); return;}
      const parts = [];
      let size=0;
      res.on('error',()=>fail(new Error()));
      res.on('data', p => {
        size += p.length;
        if (size > 524288) {res.destroy(); fail(new Error());}
        else parts.push(p);
      });
      res.on('end', () => {
        try {check(res.complete); ok(JSON.parse(Buffer.concat(parts).toString('utf8')));}
        catch {fail(new Error());}
      });
    });
    req.on('error',()=>fail(new Error()));
    req.end(body);
  });
}

function rsa(key, signed, signature) {
  const pub = createPublicKey({key, format:'jwk'});
  return pub.asymmetricKeyType === 'rsa' && pub.asymmetricKeyDetails.modulusLength >= 2048 &&
    verify('RSA-SHA256', Buffer.from(signed,'ascii'), pub, signature);
}

async function identity(jwt, client, nonce, access, io) {
  const parts = jwt.split('.');
  check(parts.length === 3 && parts.every(p => /^[A-Za-z0-9_-]+$/.test(p)));
  const [h,p,s] = parts;
  const decode = segment => JSON.parse(new TextDecoder('utf-8',{fatal:true}).decode(Buffer.from(segment,'base64url')));
  const header = decode(h);
  check(header.alg === 'RS256' && text(header.kid) &&
        !['crit','jku','jwk','x5u','b64'].some(field=>Object.hasOwn(header,field)));
  const {keys} = await io.provider(JWKS);
  const matches = keys.filter(k => k.kid === header.kid && k.kty === 'RSA' &&
    (!k.alg || k.alg === 'RS256') && (!k.use || k.use === 'sig') &&
    (k.key_ops === undefined || Array.isArray(k.key_ops) && k.key_ops.includes('verify')));
  check(matches.length === 1 && io.rsa(matches[0],h+'.'+p,Buffer.from(s,'base64url')) === true);
  const c = decode(p);
  const aud = Array.isArray(c.aud) ? c.aud : [c.aud];
  const t = io.now();
  check(c.iss === ISSUER && aud.length === 1 && aud[0] === client &&
        (c.azp === undefined || c.azp === client) && text(c.sub) && c.nonce === nonce &&
        Number.isSafeInteger(c.exp) && c.exp > t && Number.isSafeInteger(c.iat) && c.iat <= t+60 && c.iat < c.exp &&
        (c.nbf === undefined || Number.isSafeInteger(c.nbf) && c.nbf <= t));
  // OIDC Core §3.1.3.8, for RS256 only.
  if (c.at_hash !== undefined) {
    check(c.at_hash === createHash('sha256').update(access,'ascii').digest().subarray(0,16).toString('base64url'));
  }
  return c.sub;
}

export function callback(raw, state, prior) {
  const q = new URLSearchParams(raw);
  check(new Set(q.keys()).size === [...q.keys()].length && q.get('state') === state,
        'Unexpected or duplicate callback fields.');
  check(!q.has('iss') || q.get('iss') === ISSUER, 'Wrong callback issuer.');
  check(!q.has('access_token') && !q.has('id_token') && !q.has('refresh_token'));
  check(!q.has('error'), 'Authorization declined or failed. No code exchanged.');
  const client = q.has('client_id') ? q.get('client_id') : prior;
  check(clientOK(client) && (!prior || client === prior) && text(q.get('code')));
  return {client, code:q.get('code'), hasIssuer:q.has('iss')};
}

// Browser gets a short-lived local launch URL only. Never print OAuth URLs or request data.
export async function loopback(buildURL, state, driver = {fresh, createServer, execFile, exists:fs.existsSync}) {
  const start = '/start/' + driver.fresh();
  const host = '127.0.0.1';
  const opener = process.platform === 'darwin' ? '/usr/bin/open' : '/usr/bin/xdg-open';
  check(driver.exists(opener), 'No supported system browser launcher.');
  return new Promise((ok,fail) => {
    let address, authURL, opened=false, done=false;
    const server = driver.createServer({
      maxHeaderSize:16384, headersTimeout:10000, requestTimeout:10000, keepAliveTimeout:1000
    },(req,res) => {
      const headers = {'Cache-Control':'no-store','Referrer-Policy':'no-referrer','Content-Type':'text/plain'};
      const hosts = req.headersDistinct?.host;
      if (!done && (!hosts || hosts.length === 1) && req.method === 'GET' && req.headers.host === address && !req.headers['transfer-encoding'] && !req.headers['content-length']) {
        if (!opened && req.url === start) {
          opened=true;
          res.writeHead(302,{...headers,Location:authURL}); res.end(); return;
        }
        // A stray request must not consume the one pending attempt.
        if (opened && req.url.startsWith(END+'?') &&
            new URLSearchParams(req.url.slice(END.length+1)).get('state') === state) {
          res.writeHead(200,headers); res.end('Return to Route Assistant to check the outcome.');
          finish(req.url.slice(END.length+1)); return;
        }
      }
      res.writeHead(404,headers); res.end();
    });
    function finish(raw) {
      if (done) return;
      done=true;
      clearTimeout(timer);
      server.close();
      server.closeAllConnections();
      if (raw) ok(raw); else fail(new Halt('Sign-in interrupted or timed out. Review ChatGPT app access.'));
    }
    const timer=(driver.schedule || setTimeout)(()=>finish(),180000);
    server.on('error',()=>finish());
    server.listen(0,host,()=>{
      if (done) return;
      try {
        address=host+':'+server.address().port;
        authURL=buildURL('http://'+address+END);
        const env = {PATH:'/usr/bin:/bin', HOME:homedir()};
        for (const key of ['DISPLAY','WAYLAND_DISPLAY','XDG_RUNTIME_DIR','DBUS_SESSION_BUS_ADDRESS','LANG']) {
          if (process.env[key]) env[key]=process.env[key];
        }
        driver.execFile(opener,['http://'+address+start], {timeout:15000, env},err=>{if(err) finish();});
      } catch {finish();}
    });
  });
}

export async function connect(alias, io) {
  check(validAlias(alias), 'Choose a non-secret lowercase alias.');
  // No store access, IDs, sockets or browser until all local approvals pass.
  const gates = [
    ['REGISTER', 'Continue with ChatGPT. Open the system browser and loopback listener. Register Route Assistant if new, otherwise reauthorize the saved registration.'],
    ['SCOPES', 'Request '+SCOPES+' for '+RESOURCE+'. Includes identity, renewable access and spending plan usage or credits. No task sent.'],
    ['STORE', 'Read/create '+directory()+' (including checking existing records for duplicate clients) and store the stable host UUID, alias, issued client, subject, scopes, expiry and ID/access/refresh tokens in owner-only plaintext files. Replace only this matching registration.']
  ];
  for (const [action,message] of gates) {
    check(await io.ask(message,action+' '+alias), 'Cancelled before sign-in.');
  }
  const store = io.store(true);
  try {
    const old = store.get(alias);
    if (old) check(old.alias === alias && old.issuer === ISSUER && clientOK(old.client_id) && text(old.subject));
    const host = store.host(io.uuid);
    if (old) check(old.ext_agent_host_id === host);
    const state=io.fresh(), nonce=io.fresh(), verifier=io.fresh();
    check([state,nonce,verifier].every(text) && new Set([state,nonce,verifier]).size === 3 &&
          /^[A-Za-z0-9._~-]{43,128}$/.test(verifier));
    let redirect;
    const raw = await io.loopback(uri=>{
      check(!redirect && /^http:\/\/127\.0\.0\.1:[0-9]+\/auth\/callback$/.test(uri));
      check(new URL(uri).port && Number(new URL(uri).port)>0);
      redirect=uri;
      const params = new URLSearchParams({
        client_id:old ? old.client_id : ENTRY, ext_agent_host_id:host,
        response_type:'code',redirect_uri:uri,scope:SCOPES,resource:RESOURCE,
        state,nonce,code_challenge_method:'S256',code_challenge:hash(verifier)
      });
      if (!old) params.set('agent_name_hint','Route Assistant');
      return AUTHORIZE+'?'+params;
    },state);
    const {client,code,hasIssuer} = callback(raw,state,old?.client_id);
    check(redirect);
    const meta = await io.provider(DISCOVERY);
    check([undefined, true, false].includes(meta.authorization_response_iss_parameter_supported) &&
          meta.issuer === ISSUER && meta.authorization_endpoint === AUTHORIZE &&
          meta.token_endpoint === ISSUER+TOKEN && meta.jwks_uri === JWKS &&
          (!meta.authorization_response_iss_parameter_supported || hasIssuer),
          'Unexpected discovery metadata or missing required callback issuer.');
    const saved_at=io.now();
    const tokens = await io.provider(TOKEN,{
      grant_type:'authorization_code',client_id:client,code,code_verifier:verifier,
      redirect_uri:redirect,resource:RESOURCE
    });
    check(!tokens.error && tokens.token_type?.toLowerCase() === 'bearer' && text(tokens.id_token) &&
      bearer(tokens.access_token) && text(tokens.refresh_token) &&
      new Set([tokens.access_token,tokens.id_token,tokens.refresh_token]).size === 3 &&
      Number.isSafeInteger(tokens.expires_in) && tokens.expires_in>0 && typeof tokens.scope==='string');
    const scopes=[...new Set(tokens.scope.split(/ +/))].sort();
    check(scopes.join(' ')===SCOPES.split(' ').sort().join(' '), 'Granted scopes differ. No session saved. Review access in ChatGPT.');
    const subject = await identity(tokens.id_token,client,nonce,tokens.access_token,io);
    check(!old || old.subject === subject, 'Account changed. Saved account untouched.');
    check(Number.isSafeInteger(saved_at+tokens.expires_in) && saved_at+tokens.expires_in > io.now()+60);
    store.save(alias, {alias, issuer:ISSUER, subject, client_id:client, ext_agent_host_id:host,
      saved_at,expires_at:saved_at+tokens.expires_in,scopes,token_type:'Bearer',
      access_token:tokens.access_token,id_token:tokens.id_token,refresh_token:tokens.refresh_token});
    return 'Validated registration saved locally. No inference request made.';
  } finally {store.close();}
}

export async function forget(alias,io) {
  check(validAlias(alias) && await io.ask('Delete only this local registration. Revoke the app in ChatGPT separately.','FORGET '+alias), 'Cancelled.');
  const store=io.store(false);
  try {store.forget(alias);} finally {store.close();}
  return 'Local registration removed. Remote revocation NOT confirmed. Host ID retained.';
}

export async function main(args) {
  if (!args.length || args.length===1 && args[0]==='preview') {
    console.log('Offline preview only. No account check. Setup requires REGISTER, SCOPES and STORE.\n'+SCOPES+
      '\nStorage in ~/.route-assistant-chatgpt/ uses owner-only plaintext.'+
      '\nThe single-request runner requires approval for each request.'+
      '\nAssistant Relay asks you to approve each turn by default. Automatic forwarding requires '+
      'separate approval for that session only.');
    return;
  }
  check(args.length===2 && ['connect','forget'].includes(args[0]) && validAlias(args[1]),
        'Usage: node chatgpt.mjs preview | connect alias | forget alias');
  check(['darwin','linux'].includes(process.platform) && process.stdin.isTTY && process.stdout.isTTY &&
    process.stderr.isTTY && !process.env.NODE_DEBUG && !process.env.NODE_DEBUG_NATIVE && !process.env.NODE_OPTIONS &&
    !process.env.SSLKEYLOGFILE &&
    !process.env.NODE_TLS_REJECT_UNAUTHORIZED && !process.execArgv.length,
    'Use a private, interactive, unmodified Node terminal on macOS or Linux.');
  const rl=createInterface({input:process.stdin,output:process.stdout});
  // No pending work may continue after an interactive cancellation. All disk writes
  // are synchronous. An abrupt kill can still leave a stale lock for manual review.
  let active;
  function interrupt() {
    try {active?.close();} catch { /* leave unexpected files untouched */ }
    console.error('Stopped. Check local storage and revoke unwanted app access in ChatGPT.');
    process.exit(130);
  }
  process.once('SIGINT', interrupt);
  process.once('SIGTERM', interrupt);
  rl.once('SIGINT', interrupt);
  rl.once('close', interrupt);
  const io={provider,loopback,now,rsa,uuid:randomUUID,fresh,store:create=>(active=localStore(directory(),create)),
    ask:async(message,phrase)=>(await rl.question(message+'\nType '+phrase+' to approve or press Return to stop: '))===phrase};
  try {console.log(await (args[0]==='connect'?connect:forget)(args[1],io));}
  finally {
    process.off('SIGINT', interrupt);
    process.off('SIGTERM', interrupt);
    rl.off('close', interrupt);
    rl.close();
  }
}

if (process.argv[1] && fs.existsSync(process.argv[1]) && fs.realpathSync(process.argv[1])===fileURLToPath(import.meta.url)) {
  main(process.argv.slice(2)).catch(error=>{
    console.error(error instanceof Halt ? error.message : 'Bootstrap failed. No automatic retry.');
    console.error('If you approved access in the browser, revoke unwanted grants in ChatGPT '+
      'Settings > Security and login > Login connections. Review activity under Settings > Usage.');
    process.exitCode=2;
  });
}
