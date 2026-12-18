"""Attempt controller. No answer key or grader is reachable from this module."""
import time
from collections import Counter
from pathlib import Path
from protocol import digest, write, require
from deliverables import validate_and_save

DELIVERED={'submitted','answered'}
INFRA={'provider_error','environment_error','interrupted'}
RESTRICTED={'policy_blocked','model_refusal'}
SUM_FIELDS=('turns','tools','tools_failed','http_requests','retries','input_tokens','output_tokens','input_bytes','dropped_groups','elapsed_ms','simulated_requests')

class Meter:
    def __init__(self,shared):
        self.shared=shared
        self.tokens=0
        self.http=0
        self.reason=None
    def room(self):
        return self.shared['max_http_requests']-self.http
    def update(self,row):
        self.http+=row['http_requests']
        self.tokens+=row['input_tokens']+row['output_tokens']
        if row['state'] in INFRA:self.reason=row.get('reason') or row['state']
        elif self.room()<=0:self.reason='batch_http_cap'
        elif self.tokens>=self.shared['stop_after_reported_tokens']:self.reason='batch_token_guard'

def run_one(plan,entry,model,root,meter,execute,trace=False):
    """All retries start from the same public input and a brand-new Pi session."""
    who={'id':entry['id'],'task_hash':entry['task_hash'],'model':model,'plan_id':plan['plan_id']}
    shared=plan['protocol']['shared'];cap=entry['budget']['attempts']
    folder=Path(root)/'attempts'/digest([model,entry['id']])[:24]
    folder.mkdir(parents=True,exist_ok=False)
    records=[];failures=Counter();first=None;artifact=None;initial=None
    for number in range(1,cap+1):
        if meter.reason:break
        work=folder/str(number);work.mkdir()
        job={'task':entry['task'],'file_mode':entry['deliverable'] is not None,'system':entry['system'],'mode':plan['mode'],'budget':entry['budget'],
             'shared':shared,'attempt_number':number,'trace':trace,'http_left':meter.room(),**who}
        start=time.monotonic()
        row=None;trail={}
        try:
            report=execute(job)
            row=report['row'];trail=report['trail']
            require(all(row[k]==v for k,v in who.items()),'worker identity mismatch')
            h=row.get('initial_request_hash')
            if h:
                if initial is None:initial=h
                require(h==initial,'retry changed first prompt')
            if row['state'] in DELIVERED:
                result=row.get('result')
                if plan['mode']=='formula':
                    if not isinstance(result,dict) or not str(result.get('formula') or '').strip() or type(result.get('value')) not in (float,int):
                        row.update(state='invalid_output',reason='empty_formula')
                else:
                    answer=result.get('answer') if isinstance(result,dict) else None
                    if not isinstance(answer,str) or not answer.strip():
                        row.update(state='invalid_output',reason='empty_answer')
                    elif entry['deliverable'] is not None:
                        try:
                            artifact=validate_and_save(entry['deliverable'],answer,work/'artifacts')
                            artifact['path']=str((work/'artifacts'/artifact['name']).relative_to(root))
                        except ValueError as exc:
                            row.update(state='invalid_artifact',reason=str(exc))
            if row['state'] in DELIVERED:first=number
            elif row['state'] not in INFRA | RESTRICTED:failures[row['state']]+=1
        except (RuntimeError,OSError,ValueError,KeyError,TypeError) as exc:
            if not isinstance(row,dict) or not {'http_requests','input_tokens','output_tokens'}<=set(row):
                row={**who,'http_requests':0,'input_tokens':0,'output_tokens':0,'usage_unknown':True}
            row.update(state='environment_error',reason=type(exc).__name__)
            first=None;artifact=None
        row.update(attempt=number,validated=first is not None,controller_ms=round((time.monotonic()-start)*1000))
        if artifact:row['artifact']=artifact
        write(work/'outcome.json',row);write(work/'trace.json',trail)
        records.append(row);meter.update(row)
        if first is not None or row['state'] in RESTRICTED or meter.reason:break
    require(records,'no attempts scheduled')
    last=records[-1]
    state=last['state']
    if first is None and len(records)<cap and meter.reason and state not in INFRA | RESTRICTED:state='interrupted'
    total={k:sum(r.get(k,0) for r in records) for k in SUM_FIELDS}
    final={**who,**total,'state':state,'difficulty':entry['difficulty'],'band':entry['band'],
           'attempt_cap':cap,'attempts_used':len(records),'failed_attempts':sum(failures.values()),
           'failure_counts':dict(failures),'first_valid_attempt':first,'attempt_history':[
               {'n':r['attempt'],'state':r['state'],'reason':r.get('reason')} for r in records],
           'initial_request_hash':initial,'peak_bytes':max(r.get('peak_bytes',0) for r in records),
           'result':last.get('result') if first else None,'loaded':last.get('loaded',[]) if first else [],
           'artifact':artifact,'attempt_dir':str(folder.relative_to(root)),
           'usage_unknown':any(r.get('usage_unknown',False) for r in records)}
    if 'capability' in entry:final['capability']=entry['capability']
    if last.get('provider_event'):
        final['provider_event']=last['provider_event']
        final['block_stage']=last.get('block_stage')
    if plan['mode']=='formula':final['formula']=(final['result'] or {}).get('formula','')
    return final
