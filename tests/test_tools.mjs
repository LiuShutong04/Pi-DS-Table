import test from 'node:test';
import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import {makeSession,validateTasks} from '../src/xlsx-tools.mjs';
import {makeSession as plainSession} from '../src/tools.mjs';

const book=JSON.parse(execFileSync(process.env.PIDS_PYTHON||'python3',['-B','-c',`
import json
from deliverables import normalize,_xlsx
from xlsx_io import pack
fixture=_xlsx({"sheets":{"原始数据":[[4,5,"=A1+B1"],["a"*9000]],"模型":[[1]]}},
   normalize({"type":"xlsx","name":"fixture.xlsx"}))
print(json.dumps(pack(fixture,{"模型":["A1:B1"]})))
`],{cwd:new URL('../',import.meta.url),encoding:'utf8'}));

const plain={id:'one',prompt:'test',resources:{N:[{cell:'N1',label:'rate',value:12}]}};
const build=(editable=true)=>({...plain,resources:{...plain.resources,
  x:{__workbook__:{...book,write_ranges:editable?book.write_ranges:{}}}}});
const session=(editable=true)=>makeSession(build(editable),'general',20000,'system',true);
const call=async(s,name,args={})=>(await s.tools.find(t=>t.name===name).execute('id',args)).details;
const patch={sheet:'模型',range:'A1',values:[["='原始数据'!C1+2"]]};
const target={sheet:'模型',range:'A1:B1'};

test('large fills split into replayable blocks and fail atomically',async()=>{
  const task=build();
  task.resources.x.__workbook__.write_ranges={'模型':['A1:B300']};
  const s=makeSession(task,'general',20000,'system',true,{context_bytes:55000});
  const fill={sheet:'模型',range:'A1:B300',formula:"='原始数据'!A$1+1"};
  assert.deepEqual(await call(s,'fill_formula',fill),{applied:2,cells:600});
  await assert.rejects(()=>call(s,'fill_formula',{...fill,range:'A1:B301',formula:'=0'}),/not_writable/);
  assert.deepEqual((await call(s,'recalculate',{sheet:'模型',range:'A300:B300'})).values,[[5,6]]);
  await call(s,'fill_formula',{sheet:'模型',range:'B300',formula:'=B300'});
  const report=await call(s,'check_errors');
  assert.equal(report.checked,600);
  assert.deepEqual(report.examples,[{sheet:'模型',cell:'B300',issue:'circular_reference'}]);
});

test('fill, copy, multi-sheet reads and error checks respect the session',async()=>{
  const s=session();
  assert.equal((await call(s,'inspect_workbook')).sheets[0].formulas,1);
  assert.equal((await call(s,'check_errors')).issue_count,1);
  const formula="='原始数据'!A$1+'原始数据'!$B$1";
  await call(s,'fill_formula',{...target,formula});
  await assert.rejects(()=>call(s,'fill_formula',{...target,range:'B1:C1',formula:'=0'}),/not_writable/);
  const ranges=[target,{sheet:'原始数据',range:'C1'}];
  assert.deepEqual((await call(s,'recalculate_ranges',{ranges})).ranges.map(r=>r.values),[[[9,10]],[[9]]]);
  assert.equal((await call(s,'read_ranges',{ranges})).ranges[0].values[0][0],formula);
  await call(s,'copy_range',{sheet:'模型',range:'B1',source:{sheet:'模型',range:'A1'}});
  assert.equal((await call(s,'check_errors')).issue_count,0);
  await call(s,'submit');
  assert.equal(JSON.parse(s.result.answer).edits.at(-1).values[0][0],"='原始数据'!B$1+'原始数据'!$B$1");
  assert.ok(!session(false).tools.some(t=>['copy_range','fill_formula','check_errors'].includes(t.name)));
});

test('legacy session and validation',()=>{
  const args=[plain,'general',1000,'system',true];
  assert.equal(JSON.stringify(makeSession(...args)),JSON.stringify(plainSession(...args)));
  validateTasks([build()],'general');
  assert.throws(()=>validateTasks([{...plain,resources:{x:build().resources.x,y:build().resources.x}}],'general'));
});

test('public metadata only and inline delivery',async()=>{
  const s=session();
  assert.equal(JSON.stringify(s).includes(book.data),false);
  await assert.rejects(()=>call(s,'read',{sources:['x']}));
  assert.deepEqual((await call(s,'read',{sources:['N']})).tables.N,plain.resources.N);
  assert.equal((await call(s,'list_sheets')).sheets[0].name,'原始数据');
  assert.equal((await call(s,'read_range',{sheet:'原始数据',range:'C1'})).values[0][0],'=A1+B1');
  await assert.rejects(()=>call(s,'read_range',{sheet:'原始数据',range:'A2'}),/范围/);
  await assert.rejects(()=>call(s,'submit'));
  await call(s,'submit',{edits:[patch]});
  assert.deepEqual(JSON.parse(s.result.answer),{edits:[patch]});
  assert.deepEqual(s.loaded,['N','x']);
  assert.ok(!JSON.stringify(s).includes(book.data));
});

test('atomic edit validation, recalc, reset between attempts',async()=>{
  const s=session();
  await call(s,'write_range',patch);
  await assert.rejects(()=>call(s,'submit',{edits:[{...patch,values:[[7]]},{...patch,range:'C1'}]}),/not_writable/);
  assert.equal(s.result,null);
  assert.equal((await call(s,'recalculate',target)).values[0][0],11);
  await call(s,'submit');
  assert.deepEqual(JSON.parse(s.result.answer),{edits:[patch]});
  assert.equal((await call(session(),'read_range',target)).values[0][0],1);
});

test('read-only attachment, ordinary file submission',async()=>{
  const s=session(false);
  assert.ok(!s.tools.some(t=>t.name==='write_range'));
  assert.equal((await call(s,'recalculate',{sheet:'原始数据',range:'C1'})).values[0][0],9);
  await call(s,'append',{part:'OK'});
  await call(s,'submit',{answer:'!'});
  assert.equal(s.result.answer,'OK!');
});
