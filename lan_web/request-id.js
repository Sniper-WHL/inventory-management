'use strict';

function requestId(){
  const source=globalThis.crypto;
  if(typeof source?.randomUUID==='function')return source.randomUUID();
  // LAN HTTP does not expose randomUUID, but getRandomValues is available.
  if(typeof source?.getRandomValues!=='function')throw new Error('当前浏览器无法生成操作编号，请升级浏览器后重试。');
  const bytes=new Uint8Array(16);source.getRandomValues(bytes);
  bytes[6]=(bytes[6]&15)|64;bytes[8]=(bytes[8]&63)|128;
  const hex=Array.from(bytes,value=>value.toString(16).padStart(2,'0')).join('');
  return `${hex.slice(0,8)}-${hex.slice(8,12)}-${hex.slice(12,16)}-${hex.slice(16,20)}-${hex.slice(20)}`;
}
