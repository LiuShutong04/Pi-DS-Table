// Interpret explicit machine-readable signals. Never classify ordinary answer text.
// Only compact metadata may cross the boundary into a run log.
const safe=x=>typeof x==='string'&&/^[a-zA-Z0-9_.:-]{1,128}$/.test(x)&&!/^sk-/i.test(x)?x:null;
const normalize=x=>String(safe(x)??'').toLowerCase().replace(/[_.:-]/g,'');
const filters=new Set(['datainspectionfailed','inputdatainspectionfailed','outputdatainspectionfailed','faqruleblocked','customroleblocked','contentfilter','contentpolicyviolation']);
const rate=new Set(['throttling','throttlingratequota','ratelimitexceeded','throttlingdatainspection','throttlingrequests','throttlingapplimit','throttlingrequestrate']);
const quota=new Set(['allocationquotafreetieronly','arrearage','accountoverdue','servicequotaexhausted','isvoutofservice','quotaexhausted','insufficientbalance']);
function stage(code,msg){
  if(code==='inputdatainspectionfailed'||/^input data may contain inappropriate content\b/i.test(msg))return 'input';
  if(code==='outputdatainspectionfailed'||/^output data may contain inappropriate content\b/i.test(msg))return 'output';
  return 'unknown';
}
export function classify(res){
  const data=res.payload??{}, e=data.error??data,choice=data.choices?.[0],status=res.status;
  const raw=safe(e.code)??safe(data.code)??(data.error||status!==200?safe(e.type):null),code=normalize(raw);
  const message=typeof e.message==='string'?e.message.trim():'';
  const request_id=safe(res.request_id)??safe(data.request_id)??safe(e.request_id)??safe(data.id);
  const metadata={status,code:raw,request_id};
  const decision=(action,extra={})=>({action,...metadata,...extra});
  if(status===401||status===402||quota.has(code)||/^Free allocated quota exceeded\b/i.test(message))
    return decision('fatal');
  if([200,400,403,422].includes(status)&&filters.has(code))
    return decision('policy_blocked',{block_stage:stage(code,message)});
  if(status===200 && choice?.finish_reason==='content_filter')
    return decision('policy_blocked',{code:'content_filter',block_stage:'output'});
  const refusal=choice?.message?.refusal;
  if(status===200 && (choice?.finish_reason==='refusal'||(typeof refusal==='string'&&refusal.trim())||
       (Array.isArray(refusal)&&refusal.length>0)))
    return decision('model_refusal',{code:'structured_refusal'});
  if(status===200 && !data.error && !raw)return {action:'accept'};
  // AllocationQuota and insufficient_quota can mean either capacity or exhaustion.
  // A missing/ambiguous code should not trigger an extra potentially billable request.
  if(status===429 && (rate.has(code)||(['throttlingallocationquota','insufficientquota'].includes(code)
      && /\b(?:TPM|TPS|RPM|RPS|per minute|per second)\b/i.test(message))))return decision('rate');
  return decision('fatal');
}
export function accountStopped(payload,stats,log){
  const u=payload?.usage;
  if(![u?.prompt_tokens,u?.completion_tokens,u?.total_tokens].every(v=>Number.isSafeInteger(v)&&v>=0)
      ||u.total_tokens!==u.prompt_tokens+u.completion_tokens){stats.usage_unknown=true;return}
  stats.input_tokens+=u.prompt_tokens;stats.output_tokens+=u.completion_tokens;
  log.usage={prompt_tokens:u.prompt_tokens,completion_tokens:u.completion_tokens,total_tokens:u.total_tokens};
}
// Limit the size of a gateway error page; no error message or body is logged.
export async function readError(res){
  if(!res.body)return {};
  const reader=res.body.getReader(),chunks=[];let size=0;
  try{
    for(;;){
      const {done,value}=await reader.read();
      if(done)break;
      size+=value.byteLength;
      if(size>65536){await reader.cancel();return {}}
      chunks.push(Buffer.from(value));
    }
    return JSON.parse(Buffer.concat(chunks).toString('utf8'))??{};
  }catch{return {}}
  finally{reader.releaseLock()}
}
