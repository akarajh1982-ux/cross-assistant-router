// Inert protocol examples. No sockets, listeners, browser, signatures, keys or user storage.
import test from 'node:test';
import {EventEmitter} from 'node:events';
import fs from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import assert from 'node:assert/strict';
import {SCOPES,connect,forget,localStore,loopback,provider} from '../.agents/skills/route-assistant/scripts/chatgpt.mjs';

const issuer = 'https://auth.openai.com';
const discovery = '/.well-known/openid-configuration';
const jwks = issuer+'/.well-known/jwks.json';
const metadata = {issuer, jwks_uri:jwks, authorization_endpoint:issuer+'/api/accounts/authorize',
  token_endpoint:issuer+'/api/accounts/oauth/token'};
// Public example from RFC 7636 Appendix B, never used for live authentication.
const exampleVerifier = 'dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk';
const redirect = 'http://127.0.0.1:12345/auth/callback';
const hostID = 'urn:uuid:00000000-0000-4000-8000-000000000000';
const encode = value => Buffer.from(JSON.stringify(value)).toString('base64url');

function fixture() {
  const logs={asks:[],calls:[],open:0,closed:0,store:0,verified:0};
  const values=['fixture-state','fixture-nonce',exampleVerifier];
  const state={
    query:'code=fixture&state=fixture-state&client_id=fixture-client',
    scopes:SCOPES,signature:true,header:{alg:'RS256',kid:'sample'},
    claims:{aud:'fixture-client',iss:issuer,sub:'synthetic-user',iat:950,exp:1100,nonce:'fixture-nonce'},
    jwks
  };
  const io={
    ask:async (_,phrase)=>{logs.asks.push(phrase);return phrase!==state.decline;},
    fresh:()=>values.shift(), now:()=>1000,
    store:()=>{logs.store++;return {
      host:()=>hostID,get:()=>state.old,
      save:(alias,record)=>{logs.saved=record;},close:()=>{logs.closed++;},
      forget:alias=>{logs.forgot=alias;}
    };},
    loopback:async build=>{logs.open++;logs.url=new URL(build(redirect));return state.query;},
    provider:async (path,form)=>{
      logs.calls.push(path);
      if(path==='/api/accounts/oauth/token'){
        logs.form=form;
        return {token_type:'Bearer',access_token:'fixture-only',refresh_token:'mock-only',
          id_token:[encode(state.header),encode(state.claims),'invalidSignature'].join('.'),
          scope:state.scopes,expires_in:600,...state.override};
      }
      if(path==='/.well-known/openid-configuration')return {...metadata,jwks_uri:state.jwks,...state.meta};
      if(path===jwks)return {keys:[{kid:'sample',kty:'RSA',use:'sig'}]};
      throw Error('Unexpected transport');
    },
    rsa:()=>{logs.verified++;return state.signature;}
  };
  return {io,state,logs};
}

test('all three consents are independently required before any I/O',async()=>{
  for (const gate of ['REGISTER','SCOPES','STORE']){
    const {io,state,logs}=fixture();
    state.decline=gate+' demo';
    await assert.rejects(connect('demo',io),/Cancelled/);
    assert.equal(logs.asks.at(-1),state.decline);
    assert.equal(logs.open+logs.store+logs.calls.length,0);
  }
});

test('registration uses S256, resource, issued client, identical callback and no client secret',async()=>{
  const {io,logs}=fixture();
  const summary=await connect('demo',io);
  assert.deepEqual(logs.asks,['REGISTER demo','SCOPES demo','STORE demo']);
  assert.equal(logs.url.origin+logs.url.pathname,issuer+'/api/accounts/authorize');
  const q=logs.url.searchParams;
  assert.equal(q.get('scope'),SCOPES);
  assert.equal(q.get('resource'),'https://api.openai.com/v1');
  assert.equal(q.get('ext_agent_host_id'),hostID);
  assert.equal(q.get('agent_name_hint'),'Route Assistant');
  assert.equal(q.get('client_id'),'dynamic_agent_client');
  assert.equal(q.get('nonce'),'fixture-nonce');
  assert.equal(q.get('redirect_uri'),redirect);
  assert.equal(q.get('code_challenge_method'),'S256');
  assert.equal(q.get('code_challenge'),'E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM');
  assert.ok(!logs.url.href.includes(exampleVerifier));
  assert.deepEqual(logs.form,{grant_type:'authorization_code',client_id:'fixture-client',
    code:'fixture',code_verifier:exampleVerifier,redirect_uri:redirect,resource:q.get('resource')});
  assert.deepEqual(logs.calls,[discovery,'/api/accounts/oauth/token',jwks]);
  assert.equal(logs.saved.client_id,'fixture-client');
  assert.equal(logs.saved.subject,'synthetic-user');
  assert.equal(logs.saved.expires_at,1600);
  assert.equal(logs.closed,1);
  assert.equal(logs.verified,1);
  assert.doesNotMatch(summary,/fixture|synthetic-user|mock-only/);
});

test('missing client, denied, duplicate, placeholder or wrong state cannot exchange',async()=>{
  for(const query of ['error=access_denied&state=fixture-state','code=x&state=bad&client_id=c',
    'code=x&state=fixture-state','code=x&state=fixture-state&client_id=dynamic_agent_client',
    'code=x&state=fixture-state&client_id=a&client_id=b']){
    const {io,state,logs}=fixture();
    state.query=query;
    await assert.rejects(connect('demo',io));
    assert.deepEqual(logs.calls,[]);
    assert.equal(logs.closed,1);
    assert.equal(logs.saved,undefined);
  }
});

test('callback scopes cannot override actual grant, extras and wrong token type fail closed',async()=>{
  for (const override of [{scope:'openid email profile'},{scope:SCOPES+' unknown'},
      {scope:SCOPES.replace('chatgpt.tokens.use.direct','')},{token_type:'unknown'},
      {expires_in:-1},{access_token:'sk-fixture'},{refresh_token:''}]) {
    const {io,state,logs}=fixture();
    state.query+='&scope='+encodeURIComponent(SCOPES);
    state.override=override;
    await assert.rejects(connect('demo',io));
    assert.equal(logs.saved,undefined);
  }
});

test('bad identity or signature never replaces trusted record',async()=>{
  for(const change of [{nonce:'other'},{iss:'other'},{aud:'other'},{sub:''},{azp:'other'},
    {exp:999},{iat:2000},{nbf:1100},{aud:['fixture-client','other']},{sub:'another-account'}]){
    const {io,state,logs}=fixture();
    state.old={alias:'demo',subject:'synthetic-user',issuer,client_id:'fixture-client',ext_agent_host_id:hostID};
    Object.assign(state.claims,change);
    await assert.rejects(connect('demo',io));
    assert.equal(logs.saved,undefined);
  }
  for(const change of [{signature:false},{header:{alg:'none',kid:'sample'}},{header:{alg:'RS256',kid:'wrong'}},
      {jwks:'https://other.invalid/jwks'}]){
    const {io,state,logs}=fixture();
    Object.assign(state,change);
    await assert.rejects(connect('demo',io));
    assert.equal(logs.saved,undefined);
    assert.ok(!logs.calls.some(s=>s.includes('other.invalid')));
  }
});

test('returning account uses bound client even when absent from callback',async()=>{
  for(const id of ['', '&client_id=changed']){
    const {io,state,logs}=fixture();
    state.old={alias:'demo',subject:'synthetic-user',issuer,client_id:'fixture-client',ext_agent_host_id:hostID};
    state.query='state=fixture-state&code=fixture'+id;
    if(id){
      await assert.rejects(connect('demo',io));
      assert.equal(logs.calls.length,0);
    }else{
      await connect('demo',io);
      assert.equal(logs.saved.client_id,state.old.client_id);
    }
    assert.equal(logs.url.searchParams.get('client_id'),'fixture-client');
    for(const hint of ['agent_name_hint','id_token_hint','login_hint']){
      assert.ok(!logs.url.searchParams.has(hint));
    }
  }
});

test('invalid alias or non-loopback redirect cannot start exchange',async()=>{
  const {io,logs}=fixture();
  await assert.rejects(connect('../demo',io));
  await assert.rejects(connect('sk-fixture',io));
  assert.equal(logs.asks.length,0);
  io.loopback=async build=>build('http://localhost:12345/auth/callback');
  await assert.rejects(connect('demo',io));
  assert.equal(logs.calls.length,0);
});

test('local deletion requires approval, never claims remote revocation',async()=>{
  const {io,state,logs}=fixture();
  state.decline='FORGET demo';
  await assert.rejects(forget('demo',io));
  assert.equal(logs.store,0);
  state.decline='';
  assert.match(await forget('demo',io),/NOT confirmed/);
  assert.equal(logs.forgot,'demo');
  assert.deepEqual(logs.calls,[]);
});

test('mock private store persists stable host, refuses unsafe permissions, separates aliases',()=>{
  const files=new Map();
  const fake={
    lstatSync:p=>files.get(p),
    mkdirSync:(p,opt)=>{assert.ok(!files.has(p)); files.set(p,{mode:opt.mode,uid:process.getuid(),isDirectory:()=>true});},
    writeFileSync:(p,data,opt)=>{
      assert.equal(opt.flag,'wx'); assert.equal(opt.mode,0o600); assert.ok(!files.has(p));
      files.set(p,{mode:opt.mode,uid:process.getuid(),nlink:1,size:data.length,isFile:()=>true,data});
    },
    renameSync:(p,q)=>{files.set(q,files.get(p));files.delete(p);},
    openSync:p=>p, fstatSync:p=>files.get(p), closeSync:()=>{},
    readFileSync:p=>files.get(p).data,
    readdirSync:p=>[...files.keys()].map(n=>n.split('/').at(-1)),
    unlinkSync:p=>files.delete(p),rmSync:p=>files.delete(p),rmdirSync:p=>files.delete(p)
  };
  const store=localStore('/mock',true,fake);
  assert.equal(store.host(()=>hostID.slice(9)),hostID);
  assert.equal(store.host(()=>assert.fail('host must be stable')),hostID);
  store.save('a',{client_id:'one'});
  assert.throws(()=>store.save('b',{client_id:'one'}));
  store.save('b',{client_id:'two'});
  store.forget('b');
  assert.equal(store.get('a').client_id,'one');
  files.get('/mock/account-a.json').mode=0o644;
  assert.throws(()=>store.get('a'));
  store.close();
  files.get('/mock').isDirectory=()=>false;
  assert.throws(()=>localStore('/mock',true,fake));
});

test('mock listener binds IPv4 loopback before browser launch, checks host, path and one-use callback',async()=>{
  let handler,closed=0,ready=false;
  const driver={
    fresh:()=> 'fixture-only',exists:()=>true,
    createServer:(_,fn)=>{
      handler=fn;
      return {
        on(){},address:()=>({port:12345}),
        listen(port,ip,cb){
          assert.equal(ip,'127.0.0.1');
          assert.equal(port,0);
          ready=true; cb();
        },
        close(){closed++;},closeAllConnections(){}
      };
    },
    execFile:(_,args,options)=>{
      assert.equal(options.timeout,15000);
      assert.ok(ready);
      assert.deepEqual(args,['http://127.0.0.1:12345/start/fixture-only']);
    }
  };
  function request(url,host='127.0.0.1:12345',hosts=[host]){
    let response;
    handler({method:'GET',headers:{host},headersDistinct:{host:hosts},url},{
      writeHead(status,headers){response={status,headers};},
      end(body){assert.ok(!body?.includes('private-value'));}
    });
    return response;
  }
  const result=loopback(uri=>{assert.equal(uri,redirect);return 'https://auth.openai.com/example';},'example',driver);
  const callback='/auth/callback?code=private-value&state=example';
  assert.equal(request(callback).status,404);
  assert.equal(request('/start/fixture-only').status,302);
  assert.equal(request('/start/fixture-only').status,404);
  assert.equal(request(callback,'other.invalid').status,404);
  assert.equal(request(callback,undefined,['127.0.0.1:12345','other.invalid']).status,404);
  assert.equal(request('/other?code=private-value').status,404);
  assert.equal(request('/auth/callback?state=unrelated').status,404);
  assert.equal(closed,0);
  assert.equal(request(callback).status,200);
  assert.equal(await result,'code=private-value&state=example');
  assert.equal(closed,1);
  assert.equal(request(callback).status,404);
});

test('provider failure leaves the previous registration intact and does not retry',async()=>{
  const {io,state,logs}=fixture();
  state.old={alias:'demo',subject:'synthetic-user',issuer,client_id:'fixture-client',ext_agent_host_id:hostID};
  let calls=0;
  io.provider=async path=>{if(path===discovery)return metadata;calls++;throw Error('mock failure');};
  await assert.rejects(connect('demo',io));
  assert.equal(logs.closed,1);
  assert.equal(logs.saved,undefined);
  assert.equal(calls,1);
});

test('mismatched callback issuer and token-bearing callback stop before provider access',async()=>{
  for(const extra of ['iss=https%3A%2F%2Fother.invalid','access_token=fixture','id_token=fixture','state=fixture-state']){
    const {io,state,logs}=fixture();
    state.query+='&'+extra;
    await assert.rejects(connect('demo',io));
    assert.equal(logs.calls.length,0);
  }
});

test('check discovery contract before releasing the code or verifier',async()=>{
  for(const meta of [{issuer:issuer+'/'},{authorization_endpoint:'https://other.invalid'},
      {authorization_response_iss_parameter_supported:'false'}, {token_endpoint:issuer+'/wrong'},{jwks_uri:issuer+'/other'},{authorization_response_iss_parameter_supported:true}]){
    const {io,state,logs}=fixture();
    state.meta=meta;
    await assert.rejects(connect('demo',io));
    assert.deepEqual(logs.calls,[discovery]);
    assert.equal(logs.form,undefined);
  }
  const {io,state,logs}=fixture();
  state.meta={authorization_response_iss_parameter_supported:true};
  state.query+='&iss='+encodeURIComponent(issuer);
  await connect('demo',io);
  assert.equal(logs.verified,1);
});

test('reject invalid signing key hints, access hash, time order and unsuitable grants',async()=>{
  for(const changes of [{claims:{at_hash:'wrong'}},{claims:{exp:1020,iat:1030}},
      {header:{jku:'https://other.invalid'}},{header:{b64:false}},
      {override:{expires_in:59}},{override:{error:'access_denied'}},
      {override:{access_token:'mock-only'}}]){
    const {io,state,logs}=fixture();
    for (const [key,patch] of Object.entries(changes)) state[key]={...state[key],...patch};
    await assert.rejects(connect('demo',io));
    assert.equal(logs.saved,undefined);
    assert.equal(logs.closed,1);
  }
});

test('HTTPS transport rejects refresh, arbitrary destinations and redirects without retry',async()=>{
  let calls=0;
  const fake=(url,options,listener)=>{
    calls++;
    assert.equal(url.href,metadata.token_endpoint);
    assert.equal(options.method,'POST');
    assert.equal(options.rejectUnauthorized,true);
    assert.ok(options.signal);
    const req=new EventEmitter();
    req.end=body=>{
      assert.equal(body,'grant_type=authorization_code&code=mock%2Bonly');
      listener({statusCode:302,destroy(){}});
    };
    return req;
  };
  const path='/api/accounts/oauth/token';
  assert.throws(()=>provider(path,{grant_type:'refresh_token'},fake));
  assert.throws(()=>provider('https://other.invalid/',undefined,fake));
  assert.throws(()=>provider('/v1/responses',undefined,fake));
  assert.equal(calls,0);
  await assert.rejects(provider(path,{grant_type:'authorization_code',code:'mock+only'},fake));
  assert.equal(calls,1);
});

test('mock timeout releases loopback listener exactly once',async()=>{
  let timeout,closed=0,listening;
  const driver={fresh:()=> 'fixture',exists:()=>true,
    schedule:(fn,ms)=>{assert.equal(ms,180000);timeout=fn;},
    createServer:()=>({on(){},listen(port,ip,ready){listening=ready;},close(){closed++;},
      closeAllConnections(){},address:()=>({port:12345})}),
    execFile:()=>assert.fail('browser must stay closed after timeout')};
  const result=loopback(()=>assert.fail(), 'state', driver);
  timeout();listening();
  await assert.rejects(result,/timed out/);
  assert.equal(closed,1);
});

test('temporary store with inert metadata checks file modes, lock exclusion and failed-write cleanup',()=>{
  const scratch=fs.mkdtempSync(join(tmpdir(),'empty-store-'));
  const dir=join(scratch,'mock');
  const path=join(dir,'account-demo.json');
  try {
    const store=localStore(dir,true);
    store.save('demo',{client_id:'example'});
    assert.equal(fs.statSync(dir).mode&0o777,0o700);
    assert.equal(fs.statSync(path).mode&0o777,0o600);
    assert.throws(()=>localStore(dir,true));
    store.close();
    const broken=localStore(dir,true,{...fs,renameSync(){throw Error('simulated failure');}});
    assert.throws(()=>broken.save('demo',{client_id:'other'}));
    assert.equal(broken.get('demo').client_id,'example');
    assert.deepEqual(fs.readdirSync(join(dir,'.lock')),[]);
    broken.close();
    fs.unlinkSync(join(dir,'.gitignore'));
    assert.throws(()=>localStore(dir,true));
    const cleanup=localStore(dir,false);
    cleanup.forget('demo');
    cleanup.close();
    assert.deepEqual(fs.readdirSync(dir),[]);
  } finally {fs.rmSync(scratch,{recursive:true,force:true});}
});

test('provider withholds oversized, incomplete or invalid metadata, including errors',async()=>{
  for (const mode of ['size','incomplete','type','invalid','abort']) {
    let calls=0;
    const transport=(url,options,listen)=>{
      assert.equal(url.origin,issuer);
      assert.equal(options.method,'GET');
      const req=new EventEmitter();
      req.end=()=>{
        calls++;
        if (mode==='abort') {req.emit('error',new Error('mock abort'));return;}
        const res=Object.assign(new EventEmitter(),{
          statusCode:200, complete:mode!=='incomplete',destroy(){},
          headers:{'content-type':mode==='type'?'text/plain':'application/json'}
        });
        listen(res);
        res.emit('data',mode==='size'?Buffer.alloc(524289):Buffer.from(mode==='invalid'?'?':'{}'));
        res.emit('end');
      };
      return req;
    };
    await assert.rejects(provider(discovery,undefined,transport));
    assert.equal(calls,1);
  }
});
