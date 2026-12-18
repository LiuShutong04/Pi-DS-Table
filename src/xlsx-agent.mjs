// Excel variant of frozen 2.2 agent.mjs. Keep the Pi loop, fees and limits in sync.
import {Agent} from '@earendil-works/pi-agent-core';
import {createAssistantMessageEventStream} from '@earendil-works/pi-ai';
import {makeSession,validateTasks} from './xlsx-tools.mjs';
import {dispatch,envelope,hash,makeProvider,Stop} from './budget.mjs';

const str=x=>typeof x==='string'?x:x.filter(i=>i.type==='text').map(i=>i.text).join('\n');
const now=()=>new Date().toISOString();
function messages(ctx){
  return ctx.messages.map(m=>{
    if(m.role==='toolResult')return {role:'tool',tool_call_id:m.toolCallId,content:str(m.content)};
    if(m.role==='assistant'){
      const tc=m.content.filter(c=>c.type==='toolCall').map(c=>({id:c.id,type:'function',function:{name:c.name,arguments:JSON.stringify(c.arguments)}}));
      return {role:m.role,content:str(m.content)||'',...(tc.length?{tool_calls:tc}:{})};
    }
    return {role:m.role,content:str(m.content)};
  });
}
export async function solve(job, injectedSend) {
  const {task,mode,budget:p,shared:s,model:id,system,plan_id,task_hash}=job;
  validateTasks([task],mode);
  const send=injectedSend??makeProvider(job.base,job.key);
  const start=performance.now(),left=()=>Math.floor(p.seconds*1000-(performance.now()-start));
  const stats={turns:0,tools:0,tools_failed:0,http_requests:0,retries:0,input_tokens:0,
    output_tokens:0,input_bytes:0,peak_bytes:0,dropped_groups:0};
  const trail={start:now(),calls:[],events:[]};
  const session=makeSession(task,mode,()=>Math.max(1,Math.min(s.calc_timeout_ms,left())),system,job.file_mode,p);
  const {prompt,sys,tools}=session;
  const defs=tools.map(({name,description,parameters})=>({type:'function',function:{name,description,parameters}}));
  const model={id,name:id,api:'openai-completions',provider:'bailian',baseUrl:'https://bailian.invalid',
    reasoning:false,input:['text'],cost:{input:0,output:0,cacheRead:0,cacheWrite:0},contextWindow:s.provider_context_tokens,maxTokens:p.max_output};
  let stop=null,last='',finish='';
  for(const t of tools){
    const original=t.execute;
    t.execute=async(...args)=>{
      if(stop || left()<1){stop??=new Stop('deadline');throw stop}
      try{return await original(...args)}catch(e){
        if(e.message?.startsWith('Python 运行异常'))stop=left()<1?new Stop('deadline'):new Stop('environment_error',e.message.includes('XLSX')?'xlsx':'calculator');
        throw e;
      }
    };
  }
  const streamFn=(m,ctx)=>{
    const stream=createAssistantMessageEventStream();
    const reply={role:'assistant',content:[],api:m.api,provider:m.provider,model:m.id,timestamp:Date.now(),stopReason:'stop',
      usage:{input:0,output:0,cacheRead:0,cacheWrite:0,totalTokens:0,cost:{input:0,output:0,cacheRead:0,cacheWrite:0,total:0}}};
    (async()=>{
      try{
        if(stop)throw stop;
        if(left()<1)throw new Stop('deadline');
        if(stats.turns>=p.turns)throw new Stop('turn_limit');
        if(mode!=='text'&&stats.tools>=p.tools)throw new Stop('tool_limit');
        const {body,size,dropped}=envelope(id,s,p,mode,defs,messages(ctx),stats);
        if(!body.messages.some(x=>x.role==='system'&&x.content===sys))throw new Stop('environment_error','system missing');
        const {model:ignored,...noModel}=body;
        const log={turn:stats.turns+1,start:now(),http:[],body_sha256:hash(body),comparable_sha256:hash(noModel),
          size,dropped,max_tokens:body.max_tokens,...(job.trace?{messages:body.messages}:{})};
        trail.calls.push(log);
        const data=await dispatch(send,body,s,left,stats,log,job.http_left??Number.MAX_SAFE_INTEGER);
        const u=data?.usage,choice=data?.choices?.[0],msg=choice?.message;
        if(![u?.prompt_tokens,u?.completion_tokens,u?.total_tokens].every(v=>Number.isSafeInteger(v)&&v>=0)
           ||u.total_tokens!==u.completion_tokens+u.prompt_tokens)throw new Stop('provider_error','invalid usage');
        stats.turns++;stats.input_tokens+=u.prompt_tokens;stats.output_tokens+=u.completion_tokens;
        stats.input_bytes+=size;stats.peak_bytes=Math.max(stats.peak_bytes,size);stats.dropped_groups+=dropped.length;
        Object.assign(log,{end:now(),usage:u,provider_model:data.model,request_id:data.id,finish:choice?.finish_reason});
        if(!msg || (msg.content!=null&&typeof msg.content!=='string') || (msg.tool_calls!=null&&!Array.isArray(msg.tool_calls)))
          throw new Stop('provider_error','malformed response');
        if(msg.reasoning_content || u.completion_tokens_details?.reasoning_tokens>0)
          throw new Stop('provider_error','thinking enabled');
        if(u.completion_tokens>body.max_tokens || u.total_tokens>s.provider_context_tokens)
          throw new Stop('provider_error','provider limit violation');
        if(left()<1)throw new Stop('deadline');
        if(job.trace)log.output={content:msg.content,tool_calls:msg.tool_calls};
        finish=choice.finish_reason;
        Object.assign(reply.usage,{input:u.prompt_tokens,output:u.completion_tokens,totalTokens:u.total_tokens});
        last=msg.content||'';
        if(last) reply.content.push({type:'text',text:last});
        const list=msg.tool_calls??[];
        // Admission is atomic for a multi-call turn. Invalid calls also cost a slot.
        if(list.length+stats.tools>p.tools){log.rejected_tools=list.length;throw new Stop('tool_limit')}
        stats.tools+=list.length;
        const ids=new Set();
        for(const t of list){
          if(!t?.id||!t.function?.name||ids.has(t.id))throw new Stop('provider_error','invalid tool id');
          ids.add(t.id);
          let args={},argumentsError;
          try{args=JSON.parse(t.function.arguments)}catch{argumentsError='参数不是有效 JSON'}
          reply.content.push({type:'toolCall',id:t.id,name:t.function.name,arguments:args,...(argumentsError?{argumentsError}:{})});
        }
        if(list.length)reply.stopReason='toolUse';
        stream.push({type:'start',partial:{...reply,content:[]}});
        stream.push({type:'done',reason:reply.stopReason,message:reply});stream.end(reply);
      }catch(e){
        stop=e instanceof Stop?e:new Stop('environment_error','adapter');
        reply.stopReason='error';reply.errorMessage=stop.message;
        stream.push({type:'error',reason:'error',error:reply});stream.end(reply);
      }
    })();
    return stream;
  };
  const agent=new Agent({initialState:{model,systemPrompt:sys,thinkingLevel:'off',tools},streamFn,
    toolExecution:s.tool_execution,finishTurn:async()=>stop||stats.turns>=p.turns||session.result||left()<1||
      (mode!=='text'&&stats.tools>=p.tools)?{action:'end'}:undefined});
  agent.subscribe(e=>{
    if(e.type==='tool_execution_end'&&e.isError)stats.tools_failed++;
    if(['turn_start','tool_execution_start','tool_execution_end','turn_end','agent_end'].includes(e.type)){
      trail.events.push({at:now(),type:e.type,tool:e.toolName,callId:e.toolCallId,error:e.isError,
        stop:e.message?.stopReason,...(job.trace?{args:e.args,result:e.result}:{})});
    }
  });
  try{await agent.prompt(prompt)}catch{stop??=new Stop('environment_error','pi')}
  if(!stop&&left()<1)stop=new Stop('deadline');
  if(!stop&&agent.state.messages.at(-1)?.stopReason==='error')stop=new Stop('environment_error','pi');
  const value=stop?null:mode==='text'?(last.trim() && finish!=='length'?{answer:last}:null):session.result;
  const state=stop?.state??(value?(mode==='text'?'answered':'submitted'):
    stats.output_tokens>=p.output_total||finish==='length'?'output_limit':
    mode!=='text'&&stats.tools>=p.tools?'tool_limit':stats.turns>=p.turns?'turn_limit':'no_submission');
  const decision=trail.calls.at(-1)?.http.at(-1);
  const row={...(decision && decision.action!=='accept'?{provider_event:decision,block_stage:decision.block_stage}:{}),
    plan_id,task_hash,model:id,id:task.id,state,result:value,loaded:session.loaded,...stats,
    elapsed_ms:Math.round(performance.now()-start),reason:stop?.message,initial_request_hash:trail.calls[0]?.comparable_sha256};
  trail.end=now();if(job.trace)Object.assign(trail,{prompt,system:sys,tools:defs,messages:agent.state.messages});
  return {row,trail};
}
