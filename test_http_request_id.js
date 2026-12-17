'use strict';
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const crypto=require('node:crypto');
const code=fs.readFileSync('lan_web/request-id.js','utf8');
// Model a LAN HTTP page: randomUUID is missing, but secure random bytes exist.
let calls=0;
const context=vm.createContext({crypto:{getRandomValues(bytes){calls++;return crypto.webcrypto.getRandomValues(bytes);}}});
vm.runInContext(code,context);
const ids=new Set();
for(let i=0;i<1000;i++){
  const id=context.requestId();
  assert.match(id,/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
  ids.add(id);
}
assert.equal(calls,1000);assert.equal(ids.size,1000);
const https=vm.createContext({crypto:{randomUUID:()=> 'native-uuid'}});vm.runInContext(code,https);
assert.equal(https.requestId(),'native-uuid');
const unsupported=vm.createContext({});vm.runInContext(code,unsupported);
assert.throws(()=>unsupported.requestId(),/浏览器/);
console.log('HTTP UUID fallback, uniqueness, native HTTPS and unsupported browser: passed');
