#!/usr/bin/env python3
"""Single entry point for a shareable benchmark plan, execution and scoring."""
import sys
sys.dont_write_bytecode=True
import argparse, datetime, getpass, json, os, re, subprocess, tempfile, warnings
from pathlib import Path
from attempts import Meter, run_one, RESTRICTED
from deliverables import require_runtime
from protocol import ROOT, LEVELS, build, verify, read, write, inputs, jsonl, canonical, require, sha, parse
from reporting import summarize

def configuration(a):
    config=read(a.config)
    for k in ('mode','policy','fallback'):
        if getattr(a,k,None):config[k]=getattr(a,k)
    if a.models:config['models']=[m.strip() for m in a.models.split(',')]
    if a.max_attempts is not None:
        for b in config['tiers'].values():b['attempts']=a.max_attempts
    return config

def plan_command(a):
    cfg=configuration(a)
    plan=build(inputs(a.input),cfg,read(a.ratings) if a.ratings else None,
               Path(a.system).read_text(encoding='utf-8-sig').strip() if a.system else None,team=a.team)
    verify(plan)
    write(a.out,plan)
    summary=plan['summary']
    print(json.dumps({'plan_id':plan['plan_id'],'protocol_id':plan['protocol_id'],'file':str(a.out),'models':plan['models'],'policy':plan['policy'],
        **summary},ensure_ascii=False,indent=2))
    if summary['max_http_including_429']>cfg['shared']['max_http_requests']:
        print('注意：最坏请求数高于批次保护线，提前停止时不出完整排名。',file=sys.stderr)

def connection():
    local=ROOT/'config/connection.local.json'
    base=os.environ.get('BAILIAN_BASE_URL','').strip()
    if not base and local.exists():
        v=read(local);require(set(v)=={'base_url'},'连接文件只允许 base_url')
        base=v['base_url']
    if not base and sys.stdin.isatty():base=input('北京工作空间 Base URL > ').strip()
    base=base.rstrip('/')
    require(re.fullmatch(r'https://[a-z0-9-]+\.cn-beijing\.maas\.aliyuncs\.com/compatible-mode/v1',base),'请提供百炼北京工作空间地址')
    secret=os.environ.get('DASHSCOPE_API_KEY','').strip()
    if not secret and sys.stdin.isatty():
        with warnings.catch_warnings():
            warnings.simplefilter('error',getpass.GetPassWarning)
            secret=getpass.getpass('请输入自己的百炼 API Key（不回显）> ').strip()
    require(secret and not any(ch.isspace() for ch in secret),'缺少合法的 DASHSCOPE_API_KEY')
    return dict(base=base,key=secret)

def node(job,timeout):
    env={k:v for k,v in os.environ.items() if k not in ('BAILIAN_BASE_URL','DASHSCOPE_API_KEY','NODE_OPTIONS','NODE_PATH')}
    env['PIDS_PYTHON']=sys.executable
    try:
        r=subprocess.run(['node',str(ROOT/'src/worker.mjs')],input=canonical(job),capture_output=True,env=env,timeout=timeout)
    except subprocess.TimeoutExpired:raise RuntimeError('运行环境超时') from None
    if r.returncode:
        if job.get('check') and r.stderr.startswith(b'Input '):raise ValueError(r.stderr.decode()[:180])
        raise RuntimeError('Pi 启动失败，检查 node 版本和 npm ci 安装状态')
    return parse(r.stdout)

def preflight(plan):
    version=subprocess.check_output(['node','-v'],text=True).strip()
    require(tuple(int(i) for i in version.lstrip('v').split('.')[:2])>=(22,19),'Node 版本至少 22.19.0')
    lock=read(ROOT/'package-lock.json')['packages']
    for name in read(ROOT/'package.json')['dependencies']:
        item='node_modules/'+name
        require((ROOT/item/'package.json').is_file(),'请先 npm ci --ignore-scripts --no-audit --no-fund')
        require(read(ROOT/item/'package.json')['version']==lock[item]['version'],'Pi 依赖与锁文件不一致')
    for entry in plan['tasks']:require_runtime(entry['deliverable'])
    checks=[{'task':e['task'],'file_mode':e['deliverable'] is not None,'budget':e['budget'],'system':e['system']} for e in plan['tasks']]
    check=node({'check':True,'checks':checks,'mode':plan['mode']},60)
    return {'node':version,'python':sys.version.split()[0],**check}

def simulated_answer(spec):
    if not spec:return 'SIMULATION'
    if spec['type']=='json':
        return json.dumps({k:'SIMULATION' for k in spec.get('required_keys',[])} or {'test':'ok'},ensure_ascii=False)
    if spec['type']=='csv':
        import io,csv
        out=io.StringIO();w=csv.writer(out);keys=spec.get('columns') or ['test'];w.writerow(keys)
        for _ in range(max(1,spec.get('min_rows',1))):w.writerow(['ok']*len(keys))
        return out.getvalue()
    if spec['type']=='xlsx':
        from openpyxl.utils.cell import range_boundaries
        names=list(dict.fromkeys([*spec.get('sheets',[]),*spec.get('required_cells',{}),*spec.get('required_ranges',{})]))
        result={}
        for name in names or ['Sheet1']:
            addresses=spec.get('required_cells',{}).get(name,[])+spec.get('required_ranges',{}).get(name,[])
            limits=[range_boundaries(x) for x in addresses or ['A1']]
            rows=max(x[3] for x in limits);cols=max(x[2] for x in limits)
            if rows*cols>10000:return 'SIMULATION'
            result[name]=[['test']*cols for _ in range(rows)]
        return json.dumps({'sheets':result},ensure_ascii=False)
    return 'SIMULATION'

def run_command(a):
    plan=verify(read(a.plan))
    runtime=preflight(plan)
    if a.command=='check':
        print(json.dumps({'plan_id':plan['plan_id'],'runtime':runtime,'api_calls':0},ensure_ascii=False,indent=2))
        return 0
    mock=a.command=='simulate'
    conn={} if mock else connection()
    root=Path(a.out);root.mkdir(parents=True,exist_ok=True)
    stamp=datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    folder=Path(tempfile.mkdtemp(prefix=('simulation-' if mock else 'live-')+stamp+'-',dir=root))
    print('输出目录',folder,flush=True)
    write(folder/'plan.json',plan)
    write(folder/'run.json',{'runtime':runtime,'plan_id':plan['plan_id'],'simulation':mock,'trace':a.trace,'utc':stamp})
    meter=Meter(plan['protocol']['shared']);rows=[];seen={}
    def execute(job):
        # No validation rules, answer keys, difficulty labels or scores go to the provider.
        req={**job,**conn,'simulate':mock}
        if mock:
            req['simulate_fail']=job['attempt_number']<=a.fail_first
            req['mock_answer']=simulated_answer(entry['deliverable'])
        return node(req,job['budget']['seconds']+30)
    with open(folder/'predictions.jsonl','x',encoding='utf8') as out:
        for entry in plan['tasks']:
            for model in entry['order']:
                if meter.reason:break
                row=run_one(plan,entry,model,folder,meter,execute,a.trace)
                row['simulation']=mock
                h=row.get('initial_request_hash')
                if h:require(seen.setdefault(row['id'],h)==h,'同题首请求在模型间不一致')
                rows.append(row)
                if row['state'] in RESTRICTED:
                    event={k:row.get(k) for k in ('plan_id','model','id','difficulty','capability','state','attempts_used','failed_attempts','block_stage','provider_event','usage_unknown')}
                    with open(folder/'policy_events.jsonl','a',encoding='utf8') as journal:
                        journal.write(json.dumps(event,ensure_ascii=False)+'\n')
                out.write(json.dumps(row,ensure_ascii=False,allow_nan=False)+'\n');out.flush()
                print(json.dumps({k:row.get(k) for k in ('id','model','capability','difficulty','state','attempts_used','failed_attempts','first_valid_attempt')},ensure_ascii=False),flush=True)
            if meter.reason:break
    summary=summarize(plan,rows)
    summary.update(protocol_id=plan['protocol_id'],simulation=mock,stop_reason=meter.reason,http_requests=meter.http,reported_tokens=meter.tokens)
    summary['unknown_usage_rows']=sum(bool(r.get('usage_unknown')) for r in rows)
    write(folder/'summary.json',summary)
    print('批次结束',summary['status'],'|',meter.http,'HTTP |',meter.tokens,'tokens |',meter.reason or 'done')
    return 0 if summary['complete'] else 2

def report_command(a):
    root=Path(a.run)
    plan=verify(read(root/'plan.json'),code=False);meta=read(root/'run.json')
    require(meta['plan_id']==plan['plan_id'],'运行记录不匹配')
    rows=jsonl(root/'predictions.jsonl')
    require(not meta['simulation'] or not a.scores,'模拟结果不可参与正式评分')
    for row in rows:
        require(row['simulation']==meta['simulation'],'实测和模拟不可合并')
        if row.get('artifact'):
            file=(root/row['artifact']['path']).resolve()
            require(root.resolve() in file.parents and file.is_file() and sha(file.read_bytes())==row['artifact']['sha256'],'交付物缺失或摘要已变')
    summary=summarize(plan,rows,jsonl(a.scores) if a.scores else None)
    summary['simulation']=meta['simulation']
    summary['unknown_usage_rows']=sum(bool(r.get('usage_unknown')) for r in rows)
    summary['protocol_id']=plan['protocol_id']
    if a.out:write(a.out,summary)
    else:print(json.dumps(summary,ensure_ascii=False,indent=2))
    return 0 if summary['complete'] else 2

def main():
    os.umask(0o077)
    p=argparse.ArgumentParser(description='Pi 表格任务统一入口。仅 run 访问百炼。')
    sub=p.add_subparsers(dest='command',required=True)
    f=sub.add_parser('plan',help='冻结输入、难度、模型、验收与预算，不请求 API')
    f.add_argument('--input',required=True,help='JSONL 或含 manifest.json 的目录/ZIP')
    f.add_argument('--team',action='store_true',help='检查团队六个公开字段、五类能力、三档难度及单 DS 实验配置')
    f.add_argument('--config',default=ROOT/'config/protocol.json')
    f.add_argument('--models',help='模型 ID，以英文逗号分隔')
    f.add_argument('--mode',choices=('general','formula','text'))
    f.add_argument('--policy',choices=('tiered','fixed'))
    f.add_argument('--max-attempts',type=int,help='各档最大尝试次数，含第一次')
    f.add_argument('--fallback',choices=('error','public'))
    f.add_argument('--system');f.add_argument('--ratings',help='ID 到难度标签或四维量表的 JSON')
    f.add_argument('--out',default='plan.json')
    for cmd,title in [('check','离线检查配置和运行时'),('simulate','模拟回复验证 Pi 和产物验收，不调用模型'),('run','使用本人百炼账号执行冻结计划，会产生真实用量')]:
        f=sub.add_parser(cmd,help=title);f.add_argument('--plan',default='plan.json')
        if cmd!='check':
            f.add_argument('--trace',action='store_true',help='保留完整消息和工具内容，注意数据权限')
            f.add_argument('--out',default='outputs',help='每次新建独立目录')
        if cmd=='simulate':f.add_argument('--fail-first',type=int,default=0,help='在前 N 次注入无效交付')
    f=sub.add_parser('report',help='汇总运行与外部评分，模拟数据禁止评分')
    f.add_argument('--run',required=True);f.add_argument('--scores');f.add_argument('--out')
    a=p.parse_args()
    if a.command=='plan':return plan_command(a)
    if a.command=='report':return report_command(a)
    if a.command=='simulate':require(a.fail_first>=0,'--fail-first 不能为负')
    return run_command(a)

if __name__=='__main__':
    try:sys.exit(main())
    except (ValueError,RuntimeError,OSError,KeyError,TypeError,getpass.GetPassWarning) as e:
        sys.exit('终止  '+str(e))
    except KeyboardInterrupt:sys.exit(130)
