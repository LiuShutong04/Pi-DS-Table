import {accountStopped,classify,readError} from './response.mjs';
import {createHash} from 'node:crypto';
export const hash=x=>createHash('sha256').update(JSON.stringify(x)).digest('hex');
export const byteSize=x=>Buffer.byteLength(JSON.stringify(x),'utf8');
export class Stop extends Error {constructor(state,reason=state){super(reason);this.state=state}}
export function compact(messages,defs,budget,used) {
  // Drop only complete, old assistant+tool groups. Never orphan a tool call,
  // drop the initial instructions, a read observation, or the latest group.
  const prefix=[],groups=[];
  for(const message of messages){
    if(message.role==='assistant')groups.push([message]);
    else if(message.role==='tool'){
      if(!groups.length)throw new Stop('environment_error','orphan tool');
      groups.at(-1).push(message);
    }else prefix.push(message);
  }
  const dropped=[];
  for(;;) {
    const list=[...prefix,...groups.flat()],size=byteSize({messages:list,tools:defs});
    if(size<=budget.context_bytes && size+used<=budget.input_bytes) return {list,size,dropped};
    const i=groups.findIndex((g,n)=>n<groups.length-1 && !(g[0].tool_calls??[]).some(c=>c.function.name==='read'));
    if(i<0)throw new Stop('context_limit',size>budget.context_bytes?'single_context':'cumulative_input');
    const group=groups.splice(i,1)[0];dropped.push(hash(group));
  }
}
export function makeProvider(base,key) {
  if(typeof base!=='string'||!/^https:\/\/[a-z0-9-]+\.cn-beijing\.maas\.aliyuncs\.com\/compatible-mode\/v1$/.test(base)
      ||typeof key!=='string'||!key.trim()||/\s/.test(key))throw new Stop('environment_error','connection');
  return async (body,timeout)=>{
    const res=await fetch(base+'/chat/completions',{method:'POST',headers:{'Content-Type':'application/json',Authorization:'Bearer '+key},
      body:JSON.stringify(body),redirect:'error',signal:AbortSignal.timeout(timeout)});
    return {status:res.status,request_id:res.headers.get('x-request-id')||res.headers.get('x-acs-request-id'),
      payload:res.ok?await res.json():await readError(res)};
  };
}
export function envelope(modelId,s,p,mode,tools,history,stats) {
  const c=compact(history,tools,p,stats.input_bytes);
  const available=Math.min(p.max_output,p.output_total-stats.output_tokens);
  if(available<1)throw new Stop('output_limit');
  return {body:{model:modelId,temperature:s.temperature,enable_thinking:s.enable_thinking,stream:s.stream,
    max_tokens:available,messages:c.list,...(mode==='text'?{}:{tools,tool_choice:s.tool_choice})},size:c.size,dropped:c.dropped};
}
export async function dispatch(send,body,shared,remaining,stats,log,httpLeft) {
  for(;;){
    const time=remaining();
    if(time<1)throw new Stop('deadline');
    if(stats.http_requests>=httpLeft)throw new Stop('interrupted','batch_http_cap');
    log.http.push({at:new Date().toISOString(),seq:++stats.http_requests});
    const timeout=Math.min(shared.http_timeout_ms,time);
    let res;
    try{res=await send(body,timeout)}
    catch(err){
      stats.usage_unknown=true;
      if(remaining()<=0 || (timeout===time && err.name==='TimeoutError'))throw new Stop('deadline');
      throw new Stop('provider_error',err.name==='TimeoutError'?'http_timeout':'transport');
    }
    const d=classify(res);
    Object.assign(log.http.at(-1),{status:res.status,...d});
    if(d.action==='accept')return res.payload;
    if(d.action==='policy_blocked'||d.action==='model_refusal'){
      // Preserve any usage already incurred, without passing a partial response to Pi.
      accountStopped(res.payload,stats,log);
      if(res.status===200&&res.payload?.choices?.length){
        stats.turns++;stats.input_bytes+=log.size;stats.peak_bytes=Math.max(stats.peak_bytes,log.size);
        stats.dropped_groups+=log.dropped.length;
      }
      throw new Stop(d.action,d.code||d.action);
    }
    if(d.action!=='rate'||stats.retries>=shared.retries_429||remaining()<=shared.retry_wait_ms){
      accountStopped(res.payload,stats,log);
      throw new Stop('provider_error','HTTP '+res.status+(d.code?' '+d.code:''));
    }
    if(res.payload?.usage)accountStopped(res.payload,stats,log);
    stats.retries++;await new Promise(resolve=>setTimeout(resolve,shared.retry_wait_ms));
  }
}
