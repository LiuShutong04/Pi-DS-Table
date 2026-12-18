import fs from 'node:fs';
import {fileURLToPath} from 'node:url';
import {spawnSync} from 'node:child_process';
const baseDefs=JSON.parse(fs.readFileSync(new URL('../config/formula-tools.json',import.meta.url),'utf8'));
const calcPath=fileURLToPath(new URL('./calc.py', import.meta.url));
const system=name=>fs.readFileSync(new URL('../config/'+name+'.txt',import.meta.url),'utf8').trim();

function compute(formula, data, timeout) {
  if (typeof timeout==='function') timeout=timeout();
  const p=spawnSync(process.env.PIDS_PYTHON || 'python3',
    ['-I','-B',calcPath],{input:JSON.stringify({f:formula,v:data}),encoding:'utf8',timeout,
    env:{PATH:process.env.PATH, SystemRoot:process.env.SystemRoot}});
  if(p.error || p.status!==0 && p.status!==2) throw Error('Python 运行异常，请检查版本与路径');
  if(p.status!==0) throw Error('无效公式，检查运算符、单元格和函数用法');
  const [value,cells]=JSON.parse(p.stdout);
  return {value,cells};
}

export function makeSession(task, mode, timeout, customPrompt, fileMode=false) {
  if(!['general','formula','text'].includes(mode)) throw Error('Unknown mode');
  const sources=task.resources ?? {};
  const keys=Object.keys(sources);
  const data=Object.create(null), loaded=new Set();
  let result=null,parts="";
  const defs=structuredClone(baseDefs).map(d=>d.function);
  const isFormula=mode==='formula';
  if(!isFormula) {
    defs[0].description='按名称批量读取本任务提供的资料，返回原始 JSON。';
    defs[0].parameters.properties.sources={type:'array',items:{type:'string',enum:keys},minItems:1,maxItems:Math.max(1,keys.length)};
    defs[1].description='按已读资料中的数字变量或常数试算。支持四则运算、乘方、min、max、abs、sqrt、sum、mean、median、stdev、pstdev、corr、slope。';
    defs[2].description='交付最终答案字符串，成功后结束。结构化答案需先序列化为 JSON 字符串。';
    defs[2].parameters={type:'object',properties:{answer:{type:'string',minLength:1}},required:['answer'],additionalProperties:false};
  }
  if(fileMode && mode==='general'){
    defs.push({name:'append',description:'可选。按顺序缓存文件正文片段，不加换行。最后用 submit.answer 提交余下文本。',parameters:{
      type:'object',properties:{part:{type:'string',minLength:1}},required:['part'],additionalProperties:false}});
    defs[2].description='交付完整文件正文或追加最后一段并交付。已使用 append 时可传空字符串。';
    defs[2].parameters.properties.answer.minLength=0;
  }
  function read({sources:names}) {
    const tables=Object.create(null);
    for(const k of names) {
      if(!Object.hasOwn(sources,k)) throw Error('未知资料');
      const rows=sources[k];
      tables[k]=rows;
      loaded.add(k);
      if(Array.isArray(rows)) {
        for(const r of rows) if(r && typeof r.cell==='string' && typeof r.value==='number') data[r.cell]=r.value;
      } else if(rows && typeof rows==='object') {
        for(const [key,v] of Object.entries(rows)) if(typeof v==='number') data[key]=v;
      } else if(typeof rows==='number') data[k]=rows;
    }
    return {tables};
  }
  const methods={
    read,
    append:({part})=>{
      if(typeof part!=='string'||!part.length||Buffer.byteLength(parts+part)>4194304)throw Error('无效文件片段');
      parts+=part;return {received_bytes:Buffer.byteLength(parts)};
    },
    calc:({formula})=>compute(formula,data,timeout),
    submit:({formula,answer})=>{
      if(isFormula) {
        const r=compute(formula,data,timeout);
        result={formula,...r};
        return {submitted:true,...r};
      }
      if(fileMode && typeof answer==='string')answer=parts+answer;
      if(typeof answer!=='string'||!answer.trim()) throw Error('请提交非空答案');
      result={answer};
      return {submitted:true};
    }
  };
  function wrap({name,description,parameters}) {
    return {name,label:name,description,parameters,execute:async(_id,p)=>{
      if(result) return {content:[{type:'text',text:'已提交'}],details:{},terminate:true};
      const details=methods[name](p);
      return {content:[{type:'text',text:JSON.stringify(details)}],details,terminate:!!result};
    }};
  }
  const tools=mode==='text'?[]:defs.filter(d=>keys.length||d.name!=='read').map(wrap);
  const sys=customPrompt || (mode==='text'?'按用户要求直接给出最终答案。':system(mode));
  const prompt=task.prompt+(keys.length && !isFormula?'\n可用资料名（使用 read 获取） '+JSON.stringify(keys):'');
  return {tools,sys,prompt,get result(){return result},get loaded(){return [...loaded]}};
}

export function validateTasks(tasks,mode) {
  if(!['text','general','formula'].includes(mode)) throw Error('Unknown mode');
  if(!Array.isArray(tasks)||!tasks.length) throw Error('Empty input');
  const ids=new Set();
  for(const [j,t] of tasks.entries()) {
    function check(ok,reason) {if(!ok) throw Error('Input '+(j+1)+': '+reason);}
    check(t && typeof t==='object' && !Array.isArray(t),'expected object');
    check(typeof t.id==='string' && t.id.trim() && !ids.has(t.id),'need unique non-empty string id');
    ids.add(t.id);
    check(typeof t.prompt==='string' && t.prompt.trim(),'missing prompt');
    const r=t.resources===undefined?{}:t.resources;
    check(r && typeof r==='object'&&!Array.isArray(r)&&Object.keys(r).every(x=>x.trim()),'resources must be an object with named keys');
    if(mode==='text')check(!Object.keys(r).length,'text mode requires self-contained prompt');
    const names=new Set();
    const add=(k,v)=>{
      check(typeof k==='string'&&/^[a-zA-Z][a-zA-Z0-9_]*$/.test(k)&&!names.has(k)&&Number.isFinite(v),'invalid or duplicate numeric variable');
      names.add(k);
    };
    if(mode==='formula')check(Object.keys(r).sort().join(',')==='A,B,N','formula mode requires A, B and N');
    for(const [key,rows] of Object.entries(r)) {
      if(mode==='formula') {
        check(Array.isArray(rows),'formula resources must be arrays');
        for(const row of rows){
          check(row && new RegExp('^'+key+'[0-9]+$').test(row.cell) && typeof row.label==='string','expected cell, label, value');
          add(row.cell,row.value);
        }
      } else if(Array.isArray(rows)){
        for(const row of rows) if(row && typeof row.cell==='string' && typeof row.value==='number')add(row.cell,row.value);
      } else if(rows && typeof rows==='object'){
        for(const [k,x] of Object.entries(rows)) if(typeof x==='number' && /^[a-zA-Z][a-zA-Z0-9_]*$/.test(k))add(k,x);
      } else if(typeof rows==='number' && /^[a-zA-Z][a-zA-Z0-9_]*$/.test(key))add(key,rows);
    }
  }
}
