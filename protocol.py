"""Frozen, benchmark-independent plans. No credentials, predictions, or scores here."""
from pathlib import Path
from zipfile import ZipFile
import json, re, hashlib
from deliverables import normalize, instruction
from collections import Counter

ROOT=Path(__file__).resolve().parent
LEVELS=('easy','medium','hard')
CAPABILITIES=('模型构建','模板补全','审计修复','更新与维护','业务决策与放行')
TEAM_FIELDS={'id','difficulty','capability','prompt','resources','deliverable'}
LABELS={k:k for k in LEVELS}
LABELS.update({'简单':'easy','容易':'easy','易':'easy','中等':'medium','中':'medium','困难':'hard','难':'hard'})
DIMS=('scope','modeling','domain','implementation')
def require(ok,reason):
    if not ok:raise ValueError(reason)
def sha(b):return hashlib.sha256(b).hexdigest()
def canonical(x):
    return json.dumps(x,ensure_ascii=False,separators=(',',':'),sort_keys=True,allow_nan=False).encode()
def digest(x):return sha(canonical(x))
def unique_pairs(pairs):
    obj={}
    for k,v in pairs:
        require(k not in obj,'JSON 内出现重复字段')
        obj[k]=v
    return obj
def parse(x):
    obj=json.loads(x,object_pairs_hook=unique_pairs,parse_constant=lambda _:require(False,'非法数值'))
    canonical(obj)
    return obj
def read(f):return parse(Path(f).read_text(encoding='utf-8-sig'))
def jsonl(f):
    with open(f,encoding='utf-8-sig') as h:return [parse(x) for x in h if x.strip()]
def write(f,x):
    with open(f,'x',encoding='utf-8') as h:
        json.dump(x,h,ensure_ascii=False,allow_nan=False,indent=2)
        h.write('\n')

def inputs(path):
    f=Path(path)
    if f.is_file() and f.suffix.lower()!='.zip':return jsonl(f)
    if f.is_dir():
        return import_manifest(lambda n:read(f/n))
    with ZipFile(f) as z:
        matches=[n for n in z.namelist() if re.fullmatch(r'(?:[^/]+/)?manifest\.json',n)]
        require(len(matches)==1,'需要唯一的根目录 manifest.json')
        prefix=matches[0][:-len('manifest.json')]
        def get(name):
            require(z.getinfo(prefix+name).file_size<16*1024*1024,'单份公开资料过大')
            return parse(z.read(prefix+name).decode('utf-8-sig'))
        return import_manifest(get)

def import_manifest(get):
    tasks=[]
    for t in get('manifest.json'):
        i=t['id'];require(re.fullmatch('[A-Za-z0-9_-]+',i),'manifest id 不合法')
        r={k:get('tasks/'+i+'/'+k+'.json') for k in 'ABN'}
        prompt=t['title']+'\n'+t['question']+'\n交付单位为'+t['unit']+'。可用资源 A、B、N。'
        tasks.append({'id':i,'prompt':prompt,'resources':r,**{k:t[k] for k in ('difficulty','rubric','capability','deliverable') if k in t}})
    return tasks

def validate_protocol(c):
    require(set(c)=={'version','models','mode','policy','fallback','shared','tiers'},'控制文件字段不匹配')
    models=c['models']
    require(isinstance(models,list) and models and all(isinstance(m,str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._/-]{0,119}',m) for m in models) and len(models)==len(set(models)),'模型必须是无重复的明确 ID')
    require(c['mode'] in ('formula','general','text') and c['policy'] in ('tiered','fixed') and c['fallback'] in ('error','public'),'模式、预算或缺失标签策略无效')
    s=c['shared']
    require(set(s)=={'temperature','enable_thinking','stream','tool_choice','tool_execution','retries_429','retry_wait_ms','http_timeout_ms','calc_timeout_ms','context_policy','provider_context_tokens','max_http_requests','stop_after_reported_tokens','order_seed'},'共享参数有缺失或未支持的字段')
    require(s['enable_thinking'] is False and s['stream'] is False and s['tool_choice']=='auto' and s['tool_execution']=='sequential'
            and s['context_policy']=='pin-read-drop-oldest-pair' ,
            '协议 v2 仅支持关闭思考与原生顺序工具')
    require(type(s['temperature']) in (float,int) and 0<=s['temperature']<=1,'temperature 不合法')
    for k in ('retry_wait_ms','http_timeout_ms','calc_timeout_ms','provider_context_tokens','max_http_requests','stop_after_reported_tokens','order_seed','retries_429'):
        require(type(s[k]) is int and (0 if k in ('retries_429','order_seed') else 1)<=s[k]<=2147483647,'无效共享上限 '+k)
    require(s['retries_429']<=1,'每题最多重传一次 429')
    require(set(c['tiers'])==set(LEVELS),'必须定义 easy / medium / hard')
    prev={}
    for level in LEVELS:
        b=c['tiers'][level]
        require(set(b)=={'turns','tools','max_output','output_total','context_bytes','input_bytes','seconds','attempts'},'预算字段不匹配')
        for k,v in b.items():require(type(v) is int and prev.get(k,1)<=v<=100000000,'预算须为正整数且逐档不降 '+k)
        require(b['max_output']<=b['output_total']<=b['turns']*b['max_output'] and b['context_bytes']<=b['input_bytes'],'单轮与总预算不匹配')
        require(b['context_bytes']+b['max_output']+1024<=s['provider_context_tokens'],'共同上下文规格不足，请缩小容量或核对共同窗口')
        prev=b

def label(x):
    require(isinstance(x,str) and x.strip().lower() in LABELS,'未识别难度标签，请显式映射')
    return LABELS[x.strip().lower()]
def rubric(o):
    require(isinstance(o,dict) and set(DIMS)<=set(o)<=set(DIMS)|{'reason'},'四维标签字段不完整')
    vals=[o[k] for k in DIMS]
    require(all(type(v) is int and 1<=v<=6 for v in vals),'四维评分必须是 1–6 整数')
    rank=(sum(v*w for v,w in zip(vals,(2,2,1,1)))+3)//6
    return LEVELS[(rank-1)//2],{'source':'rubric','axes':vals,'rank':rank}
def resolve(t,external,fallback):
    key=t['id'];obs=[]
    if 'difficulty' in t:obs.append((label(t['difficulty']),{'source':'label'}))
    if 'rubric' in t:obs.append(rubric(t['rubric']))
    if key in external:
        x=external[key]
        obs.append(rubric(x) if isinstance(x,dict) else (label(x),{'source':'sidecar'}))
    if obs:
        require(len({r[0] for r in obs})==1,'难度标签冲突 '+key)
        return obs[0]
    require(fallback=='public','缺少难度标签 '+key+'。请提供 --ratings 或显式选择 --fallback public 粗分')
    # Exploratory estimates only. No reference solution, model output or score is used.
    r=t.get('resources',{});q=t['prompt'].lower()
    features=[len(r)>=2,len(r)>=4,len(canonical(r))>=1800,len(canonical(r))>=7000,
              bool(re.search(r'分段|上限|门槛|至少|若|否则|unless|threshold|if\b',q)),
              bool(re.search(r'跨表|匹配|合并|对账|勾稽|勘误|更正|join|reconcil|adjustment',q)),
              bool(re.search(r'回归|加权|复利|折现|逐期|滚动|方差|相关系数|regression|compound|discount',q)),
              len(q)>=160]
    total=sum(features)
    return LEVELS[0 if total<2 else 1 if total<4 else 2],{'source':'public-proxy','points':total}

def fingerprint():
    names=['bench.py','protocol.py','reporting.py','deliverables.py','attempts.py','package.json','package-lock.json','config/formula-tools.json',
           'config/general.txt','config/formula.txt','src/agent.mjs','src/budget.mjs','src/response.mjs','src/tools.mjs','src/calc.py','src/worker.mjs']
    return {n:sha((ROOT/n).read_bytes()) for n in names}
def check_team(t):
    i=t['id']
    missing=TEAM_FIELDS-set(t)
    extra=set(t)-TEAM_FIELDS
    require(not missing, f'{i} 缺少团队字段 {sorted(missing)}')
    require(not extra, f'{i} 含额外字段 {sorted(extra)}，请将答案和评分资料单独保存')
    require(t['difficulty'] in LEVELS, f'{i} 请用 easy、medium 或 hard')
    require(isinstance(t['resources'],dict) and t['resources'] and
            all(isinstance(k,str) and k.strip() for k in t['resources']), f'{i} 需要具名的公开资源')
    require(isinstance(t['deliverable'],dict), f'{i} 需要声明单文件产物')

def build(raw,config,ratings=None,system=None,*,team=False):
    validate_protocol(config)
    mode=config['mode'];models=config['models'];side={} if ratings is None else ratings
    if team:
        require(models==['deepseek-v4.1-flash-1017'] and mode=='general' and config['policy']=='tiered'
                and config['fallback']=='error' and ratings is None and system is None,
                '团队模式使用单一 DS、general、tiered、显式难度及统一提示词')
    require(isinstance(side,dict) and isinstance(raw,list) and raw,'空输入或难度清单类型错误')
    template=system if system is not None else ('按用户要求直接给出最终答案。' if mode=='text' else (ROOT/'config'/(mode+'.txt')).read_text(encoding='utf8').strip())
    require(isinstance(template,str) and template.strip(),'系统提示词为空')
    require(mode=='text' or '{turns}' in template,'工具模式自定义提示须使用 {turns}，避免写死旧轮数')
    rows=[];ids=set()
    for t in raw:
        require(isinstance(t,dict),'每条输入必须是 JSON 对象')
        i=t.get('id')
        require(isinstance(i,str) and i.strip() and i not in ids,'题号需要唯一且非空')
        ids.add(i)
        if team:check_team(t)
        if 'capability' in t:
            require(t['capability'] in CAPABILITIES, f'{i} 的 capability 必须是以下五类之一 {", ".join(CAPABILITIES)}')
        require(isinstance(t.get('prompt'),str) and t['prompt'].strip() and isinstance(t.get('resources',{}),dict),'指令或资料无效 '+i)
        tdata={k:t[k] for k in ('id','prompt','resources') if k in t}
        # Canonical key order makes model-visible JSON and its digest unambiguous.
        tdata=parse(canonical(tdata))
        diff,why=resolve(t,side,config['fallback'])
        band=diff if config['policy']=='tiered' else 'medium'
        b=config['tiers'][band].copy()
        if mode=='text':b.update(turns=1,tools=0,input_bytes=b['context_bytes'],output_total=b['max_output'])
        spec=normalize(t.get('deliverable'))
        require(spec is None or mode=='general','文件任务要使用 general 模式')
        if spec is not None:
            tdata['prompt']+='\n'+instruction(spec)+'\n长内容可用 append(part) 按顺序暂存片段，不自动换行，再用 submit(answer) 提交剩余片段，最后一段可为空。'
        sys=template.replace('{turns}',str(b['turns']))
        require(len(canonical([sys,tdata['prompt']]))<b['context_bytes'],'初始指令过长 '+i)
        task={'id':i,'difficulty':diff,'assignment':why,'band':band,'budget':b,'system':sys,'task':tdata,'deliverable':spec}
        if 'capability' in t:task['capability']=t['capability']
        task['task_hash']=digest(task)
        rows.append(task)
    require(set(side)<=ids,'外部标注包含未知题号')
    # Fixed schedule shared by all models. Rotate first model to reduce time/order bias.
    rows.sort(key=lambda x:digest([config['shared']['order_seed'],x['id']]))
    for n,row in enumerate(rows):
        shift=n%len(models);row['order']=models[shift:]+models[:shift]
    counts=dict(Counter(t['difficulty'] for t in rows))
    summary={'count':len(rows),'by_difficulty':counts,'by_source':dict(Counter(t['assignment']['source'] for t in rows)),
             'max_logical_calls':len(models)*sum(t['budget']['turns']*t['budget']['attempts'] for t in rows),
             'max_generated_tokens':len(models)*sum(t['budget']['output_total']*t['budget']['attempts'] for t in rows)}
    counts_by_cell=Counter((t.get('capability'),t['difficulty']) for t in rows)
    summary['capability_matrix']={c:{d:counts_by_cell[c,d] for d in LEVELS} for c in CAPABILITIES}
    summary['untagged']=sum('capability' not in t for t in rows)
    summary['team']=team
    summary['max_http_including_429']=summary['max_logical_calls']+len(models)*sum(t['budget']['attempts'] for t in rows)*config['shared']['retries_429']
    plan={'schema':2,'protocol':config,'policy':config['policy'],'mode':mode,'models':models,'files':fingerprint(),
          'summary':summary,'tasks':rows}
    plan['protocol_id']=digest({'protocol':config,'files':plan['files'],'template':template})
    return {'plan_id':digest(plan),**plan}

def verify(plan,code=True):
    require(plan['plan_id']==digest({k:v for k,v in plan.items() if k!='plan_id'}),'计划摘要不匹配，请重新 plan')
    if code:require(plan['files']==fingerprint(),'运行代码或工具模板已变，需重新冻结')
    cfg=plan['protocol'];validate_protocol(cfg)
    require(plan['models']==cfg['models'] and plan['mode']==cfg['mode'] and plan['policy']==cfg['policy'],'计划与协议不一致')
    for n,r in enumerate(plan['tasks']):
        b=cfg['tiers'][r['difficulty'] if plan['policy']=='tiered' else 'medium'].copy()
        if plan['mode']=='text':b.update(turns=1,tools=0,input_bytes=b['context_bytes'],output_total=b['max_output'])
        require(r['budget']==b and r['task_hash']==digest({k:v for k,v in r.items() if k not in ('task_hash','order')})
                and r['id']==r['task']['id'] and sorted(r['order'])==sorted(plan['models']),'题目预算或任务摘要不匹配')
    return plan
