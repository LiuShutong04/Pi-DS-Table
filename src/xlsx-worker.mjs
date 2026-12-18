import fs from 'node:fs';
import {solve as plainSolve} from './agent.mjs';
import {solve as excelSolve} from './xlsx-agent.mjs';
import {byteSize} from './budget.mjs';
import {validateTasks,makeSession,isWorkbook} from './xlsx-tools.mjs';
function mock(job,book){
  const keys=Object.keys(job.task.resources||{});
  let turn=0;
  return async body=>{
    turn++;
    if(job.simulate_fail)return {status:200,payload:{model:body.model,usage:{prompt_tokens:1,completion_tokens:1,total_tokens:2},
      choices:[{message:{content:''},finish_reason:'stop'}]}};
    const name=book&&turn===1?'list_sheets':keys.length&&turn===1?'read':job.mode==='text'?null:'submit';
    const formula=Object.values(job.task.resources||{}).flat().find(x=>x?.cell)?.cell??'1';
    let args=name==='list_sheets'?{}:name==='read'?{sources:keys.slice(0,3)}:
      job.mode==='formula'?{formula}:{answer:job.mock_answer||'SIMULATION'};
    if(name==='submit'&&book&&Object.keys(book.write_ranges).length){
      const [sheet,ranges]=Object.entries(book.write_ranges)[0];
      args=job.mock_answer?JSON.parse(job.mock_answer):
        {edits:[{sheet,range:ranges[0].split(':')[0],values:[['SIMULATION']]}]};
    }
    const msg=name?{tool_calls:[{id:'sim_'+turn,function:{name,arguments:JSON.stringify(args)}}]}:{content:'SIMULATION'};
    return {status:200,payload:{model:body.model,usage:{prompt_tokens:1,completion_tokens:1,total_tokens:2},
      choices:[{message:msg,finish_reason:name?'tool_calls':'stop'}]}};
  };
}
try {
  const job=JSON.parse(fs.readFileSync(0,'utf8'));
  if(job.check){
    validateTasks(job.checks.map(c=>c.task),job.mode);
    let maxBytes=0;
    for(const [i,c] of job.checks.entries()){
      const {sys,prompt,tools}=makeSession(c.task,job.mode,1000,c.system,c.file_mode,c.budget);
      const defs=tools.map(({name,description,parameters})=>({type:'function',function:{name,description,parameters}}));
      const messages=[{role:'system',content:sys},{role:'user',content:prompt}];
      const initial=byteSize({messages,tools:defs});
      maxBytes=Math.max(maxBytes,initial);
      if(initial>c.budget.context_bytes)throw Error('Input '+(i+1)+': initial context too large');
      if(Object.values(c.task.resources??{}).some(isWorkbook)&&initial+512>c.budget.context_bytes)
        throw Error('Input '+(i+1)+': insufficient room for workbook observations');
      // A read response is pinned. Flag unsplittable inputs before a paid run.
      for(const [name,source] of Object.entries(c.task.resources??{})){
        if(isWorkbook(source))continue; // only an explicit range enters history
        const observed=JSON.stringify({tables:{[name]:source}});
        const size=byteSize({messages:[...messages,{role:'tool',content:observed}],tools:defs});
        if(size+96>c.budget.context_bytes)throw Error('Input '+(i+1)+': one resource cannot fit; split or change the common protocol');
      }
    }
    console.log(JSON.stringify({checked:job.checks.length,largest_initial_bytes:maxBytes}))
  }
  else{
    if(job.simulate)globalThis.fetch=async()=>{throw Error('network disabled')};
    const book=Object.values(job.task.resources??{}).find(isWorkbook)?.__workbook__;
    const solve=book?excelSolve:plainSolve;
    const result=await solve(job,job.simulate?mock(job,book):undefined);
    if(job.simulate){
      result.row.simulated_requests=result.row.http_requests;
      result.row.http_requests=result.row.input_tokens=result.row.output_tokens=0;
    }
    process.stdout.write(JSON.stringify(result));
  }
}catch(e){
  const msg=String(e.message);
  process.stderr.write(/^Input \d+:/.test(msg)?msg:'Pi initialization or execution failed');
  process.exitCode=1;
}
